"""画布：图片素材、卡片摆放、从视频取一帧、把多段拼成一条。

画布只记卡片的位置和来历。图片是素材，视频是网关里的任务；移出画布或删掉画布都不会删作品。
"""
import json
from contextlib import contextmanager
import logging
import math
import os
import queue
import re
import secrets
import threading
import time
from datetime import datetime

from PIL import Image

import board_graph
import board_shots
import media
from library import profile_version
from basics import BEIJING, Fail, file_words, save_backup, write_json

log = logging.getLogger("h3")

MAX_BOARDS, MAX_CARDS, MAX_STORY, MAX_ASSETS = 20, 200, 40, 500
THUMB_SIDE = 800
CARD_ID = re.compile(r"[a-z0-9]{6,16}")
RATE = 48000


def grab_frame(path, at=None):
    """视频在 at 秒时的画面；at 为空取最后一帧。"""
    import av

    with av.open(str(path)) as box:
        last = None
        for frame in box.decode(video=0):
            if last is not None and at is not None and frame.time > at + 0.001:
                break
            last = frame
        if last is None:
            raise ValueError("视频里没有画面")
        return last.to_image().convert("RGB")


def join_videos(paths, out, on_clip=lambda n: None):
    """按顺序拼成一条。尺寸取最大的一段，其余等比缩放、补边；每段的声音都对齐到自己的画面长度。"""
    import av
    import numpy as np

    sizes = []
    for path in paths:
        with av.open(str(path)) as box:
            sizes.append((box.streams.video[0].width, box.streams.video[0].height))
    size = max(sizes, key=lambda s: s[0] * s[1])
    with av.open(str(out), "w", format="mp4", options={"movflags": "+faststart"}) as made:
        video = made.add_stream("libx264", rate=media.FPS, options={"crf": "17", "preset": "fast"})
        video.width, video.height, video.pix_fmt = *size, "yuv420p"
        audio = made.add_stream("aac", rate=RATE, layout="stereo")
        audio.bit_rate = 192000
        rest, at = np.zeros((2, 0), np.float32), 0

        def send(samples):
            nonlocal at
            frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(samples), format="fltp", layout="stereo")
            frame.sample_rate, frame.pts = RATE, at
            at += samples.shape[1]
            made.mux(audio.encode(frame))

        for n, path in enumerate(paths, 1):
            shown, parts = 0, []
            with av.open(str(path)) as box:
                stream = box.streams.video[0]
                interval = 1 / float(stream.average_rate or media.FPS)
                elapsed = 0.0
                sound = box.streams.audio[0] if box.streams.audio else None
                to_stereo = av.AudioResampler(format="fltp", layout="stereo", rate=RATE)
                for frame in box.decode(*[s for s in (box.streams.video[0], sound) if s]):
                    if isinstance(frame, av.VideoFrame):
                        # 服务商可能返回不同帧率。累计时间后取整，避免逐帧取整导致音画漂移。
                        duration = getattr(frame, "duration", 0)
                        step = float(duration * frame.time_base) if duration and duration > 0 and frame.time_base else interval
                        if not 0 < step <= 60:
                            raise ValueError("视频帧时长异常，无法导出。")
                        elapsed += step
                        target = round(elapsed * media.FPS)
                        while shown < target:
                            if (frame.width, frame.height) == size:
                                picture = av.VideoFrame.from_ndarray(frame.to_ndarray(format="yuv420p"), format="yuv420p")
                            else:
                                picture = av.VideoFrame.from_image(contain(frame.to_image(), size))
                            made.mux(video.encode(picture))
                            shown += 1
                    else:
                        parts += [f.to_ndarray() for f in to_stereo.resample(frame)]
                if sound:
                    parts += [f.to_ndarray() for f in to_stereo.resample(None)]
            want = round(shown / media.FPS * RATE)
            clip = np.concatenate(parts, 1)[:, :want] if parts else np.zeros((2, 0), np.float32)
            clip = np.pad(clip, ((0, 0), (0, want - clip.shape[1])))
            rest = np.concatenate([rest, clip.astype(np.float32)], 1)
            while rest.shape[1] >= 1024:
                send(rest[:, :1024])
                rest = rest[:, 1024:]
            on_clip(n)
        if rest.shape[1]:
            send(rest)
        made.mux(video.encode())
        made.mux(audio.encode())


def contain(image, size):
    k = min(size[0] / image.width, size[1] / image.height)
    small = image.resize((max(1, round(image.width * k)), max(1, round(image.height * k))), Image.LANCZOS)
    base = Image.new("RGB", size, "black")
    base.paste(small, ((size[0] - small.width) // 2, (size[1] - small.height) // 2))
    return base


class Boards:
    def __init__(self, data, backup, studio):
        self.studio, self.backup = studio, backup
        self.dirs = {k: data / k for k in ("assets", "boards", "films", "profiles", "batches")}
        for d in self.dirs.values():
            d.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.reserved = {}
        self.profiles = self._load("profiles")
        self.assets, self.boards, self.films = (self._load(k) for k in ("assets", "boards", "films"))
        for film in list(self.films.values()):
            if film["status"] == "running":
                film.update(status="failed", error="服务重启，导出被打断了，请重新导出。")
                self._save("films", film)
            # 画布已经删掉的成片在网页上再也打不开。只看文件在不在，读坏的画布记录不算删除
            elif not (self.dirs["boards"] / f"{film.get('board')}.json").exists():
                self._drop_film(film["id"])
        self._todo = queue.Queue()
        threading.Thread(target=self._loop, daemon=True, name="h3-films").start()

    def _load(self, kind):
        rows = {}
        for path in self.dirs[kind].glob("*.json"):
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
                rows[row["id"]] = row
            except (OSError, ValueError, KeyError, TypeError) as e:
                log.error("读不出来，跳过 %s：%s", path.name, e)
        return rows

    def _save(self, kind, row):
        write_json(self.dirs[kind] / f"{row['id']}.json", row)

    def owners(self):
        with self.lock:
            return {r["owner"] for rows in (self.assets, self.boards, self.films, self.profiles) for r in rows.values()}

    @staticmethod
    def _own(rows, key, user, what):
        row = rows.get(key)
        if not row or row["owner"] != user.name:
            raise Fail(404, f"没有找到这{what}。")
        return row

    # --- 素材 ---

    def asset(self, asset_id, user):
        return self._own(self.assets, asset_id, user, "张图")

    def asset_path(self, asset_id, thumb=False):
        suffix = ".t.jpg" if thumb else ".png" if self.assets.get(asset_id, {}).get("png") else ".jpg"
        return self.dirs["assets"] / (asset_id + suffix)

    def check_assets(self, user):
        with self.lock:
            count = sum(a["owner"] == user.name for a in self.assets.values())
            if count + self.reserved.get(user.name, 0) >= MAX_ASSETS:
                raise Fail(429, f"图片素材最多存 {MAX_ASSETS} 张，已达到上限。到素材库删掉不用的图片后再试。")

    @contextmanager
    def reserve_asset(self, user):
        # 下单前占用一个素材位置，避免并发生成在付款后才发现容量不足。
        with self.lock:
            self.check_assets(user)
            self.reserved[user.name] = self.reserved.get(user.name, 0) + 1
        try:
            yield
        finally:
            with self.lock:
                self.reserved[user.name] -= 1
                if not self.reserved[user.name]:
                    del self.reserved[user.name]

    def add_asset(self, user, image):
        with self.reserve_asset(user):
            row = self.store_asset(user, image)
        return {k: row[k] for k in ("id", "width", "height")}

    def store_asset(self, user, image, *, creation=None, png=False):
        """调用者已预留位置。先落原图和缩略图，最后发布元数据。"""
        aid = secrets.token_hex(12)
        row = {"id": aid, "owner": user.name, "width": image.width, "height": image.height,
               "created": time.time(), "png": png}
        if creation:
            row.update(creation)
        full = self.dirs["assets"] / (aid + (".png" if png else ".jpg"))
        thumb = self.asset_path(aid, True)
        pending = [path.with_suffix(".part") for path in (full, thumb)]
        try:
            if png:
                image.save(pending[0], "PNG")
            else:
                image.save(pending[0], "JPEG", quality=95, subsampling=0)
            small = image.copy()
            small.thumbnail((THUMB_SIDE, THUMB_SIDE))
            media.fit_image(small, small.size).save(pending[1], "JPEG", quality=86)
            os.replace(pending[0], full)
            os.replace(pending[1], thumb)
            with self.lock:
                self._save("assets", row)
                self.assets[aid] = row
        except Exception:
            for path in (*pending, full, thumb, self.dirs["assets"] / (aid + ".json.tmp")):
                path.unlink(missing_ok=True)
            raise
        return self.asset_view(row)

    def asset_view(self, row):
        out = {k: row[k] for k in ("id", "width", "height", "created", "png", "prompt", "model",
                                   "sources", "favorite", "operation", "meta_rev") if k in row}
        if "sources" in out:        # 删掉的原图不再给链接
            out["sources"] = [i for i in out["sources"] if i in self.assets]
        return out

    def uses(self, user, kind, ident):
        """这个素材还被哪些画布和设定用着。调用方拿着 lock。"""
        found = []
        for b in self.boards.values():
            if b["owner"] != user.name:
                continue
            for c in b["cards"]:
                if kind == "image":
                    hit = c.get("asset") == ident
                    if not hit and "profile" in c:
                        hit = ident in profile_version(self.profiles, user.name, c["profile"], c["profile_rev"])["refs"]
                else:
                    hit = c.get("profile") == ident
                if hit:
                    found.append(f"画布「{b['name']}」")
                    break
        if kind == "image":
            for p in self.profiles.values():
                if p["owner"] == user.name and ident in p["versions"][-1]["refs"]:
                    found.append(("角色" if p["kind"] == "character" else "场景") + f"「{p['versions'][-1]['name']}」")
        return found

    def delete_asset(self, aid):
        """调用方拿着 lock，并且已经确认没有引用。"""
        files = [self.asset_path(aid), self.asset_path(aid, True), self.dirs["assets"] / (aid + ".json")]
        self.assets.pop(aid)
        for path in reversed(files):        # 先删记录，中途断掉最多留下没人引用的图片文件
            path.unlink(missing_ok=True)

    def delete_profile(self, ident):
        (self.dirs["profiles"] / f"{ident}.json").unlink(missing_ok=True)
        self.profiles.pop(ident)

    def pictures(self, user, page, favorites):
        with self.lock:
            rows = [r for r in self.assets.values() if r["owner"] == user.name and r.get("operation")
                    and (not favorites or r.get("favorite"))]
        rows.sort(key=lambda r: -r["created"])
        pages = max(1, (len(rows) + 5) // 6)
        page = min(max(page, 1), pages)
        return {"items": [self.asset_view(r) for r in rows[(page - 1) * 6:page * 6]],
                "page": page, "pages": pages, "total": len(rows),
                "stored": sum(a["owner"] == user.name for a in self.assets.values()), "limit": MAX_ASSETS}

    def favorite(self, user, aid, value):
        with self.lock:
            old = self.asset(aid, user)
            if not old.get("operation") or not isinstance(value, bool):
                raise Fail(400, "请选择图片作品。")
            row = {**old, "favorite": value, "meta_rev": old.get("meta_rev", 0) + 1}
            self._save("assets", row)
            self.assets[aid] = row
            return self.asset_view(row)

    def place_picture(self, user, aid, target, name):
        with self.lock:
            self.asset(aid, user)
            if not isinstance(target, str):
                raise Fail(400, "请选择画布。")
            card = {"id": secrets.token_hex(6), "type": "image", "asset": aid, "x": 0, "y": 0, "from": None}
            if not target:
                return self.create(user, name, initial=card)
            board = self.board(target, user)
            if any(c.get("asset") == aid for c in board["cards"]):
                return target
            if board["cards"]:
                last = max(board["cards"], key=lambda c: c["x"])
                card.update(x=last["x"] + 420, y=last["y"])
            self.save(target, user, {**board, "cards": board["cards"] + [card]})
            return target

    def asset_from_job(self, user, job, at):
        """at 为 "source" 取原图，为数字取那一秒的画面，为空取最后一帧。"""
        self.check_assets(user)
        if at == "source":
            path = self.studio.image_path(job)
        else:
            if not (at is None or isinstance(at, (int, float)) and math.isfinite(at) and at >= 0):
                raise Fail(400, "时间不对。")
            path = self.studio.video_path(job)
        if not path.is_file():
            raise Fail(410, "原来的文件已经不在了。")
        try:
            image = Image.open(path).convert("RGB") if at == "source" else grab_frame(path, at)
        except ImportError:
            raise Fail(501, "这台机器没装视频组件，取不了画面。") from None
        return self.add_asset(user, image)

    # --- 画布 ---

    def listing(self, user):
        rows = sorted((b for b in self.boards.values() if b["owner"] == user.name), key=lambda b: -b["updated"])
        return [{"id": b["id"], "name": b["name"], "count": len(b["cards"])} for b in rows]

    @staticmethod
    def _name(name):
        name = " ".join(str(name or "").split())
        if not 1 <= len(name) <= 40:
            raise Fail(400, "画布名字要 1 到 40 个字。")
        return name

    def create(self, user, name, initial=None):
        with self.lock:
            if len(self.listing(user)) >= MAX_BOARDS:
                raise Fail(429, f"最多 {MAX_BOARDS} 张画布，先删掉不用的。")
            now = time.time()
            row = {"id": secrets.token_hex(12), "owner": user.name, "name": self._name(name), "rev": 1,
                   "created": now, "updated": now, "cards": initial if isinstance(initial, list) else [initial] if initial else [], "story": [], "film": None}
            self._save("boards", row)
            self.boards[row["id"]] = row
        return row["id"]

    def board(self, board_id, user):
        return self._own(self.boards, board_id, user, "张画布")

    def full(self, board_id, user):
        with self.lock:
            b = self.board(board_id, user)
            used = {c["asset"] for c in b["cards"] if c["type"] == "image"}
            profiles = {}
            for c in b["cards"]:
                if "profile" in c:
                    version = profile_version(self.profiles, user.name, c["profile"], c["profile_rev"])
                    profiles[c["id"]] = {k: version[k] for k in ("name", "description", "refs")}
            return {"schema": 2, "shots": b.get("shots", []), "settings": b.get("settings", {}), "links": b.get("links", []),
                    "cast": b.get("cast", []), "profiles": profiles, **{k: b[k] for k in ("id", "name", "cards", "story")}, **self.live(board_id, user),
                    "assets": {i: [self.assets[i]["width"], self.assets[i]["height"]] for i in used if i in self.assets}}

    def live(self, board_id, user):
        """轮询用：版本号、卡片对应的任务进度、导出进度。"""
        with self.lock:
            b = self.board(board_id, user)
            jobs = {c["job"] for c in b["cards"] if c["type"] == "video"}
            def summary(key):
                film = self.films.get(b.get(key))
                return film and {k: film[k] for k in ("id", "status", "error", "jobs", "done", "name")}
            rev, film, shot_film = b["rev"], summary("film"), summary("shotFilm")
        return {"rev": rev, "jobs": self.studio.views(jobs, user), "film": film, "shotFilm": shot_film}

    def plan(self, board_id, user, body):
        with self.lock:
            b = self.board(board_id, user)
            if b["rev"] != body.get("rev"):
                raise Fail(409, "画布已变化，请重新确认输入。")
            if "shot" in body:
                return board_shots.plan(b, self.profiles, body["shot"], body.get("operation"))
            return board_graph.plan(b, self.profiles, body.get("node"), body.get("operation"), body.get("draft", ""))

    def save(self, board_id, user, body, *, receipts=None):
        cards, story = self._check(user, body)
        name = self._name(body.get("name"))
        with self.lock:
            b = self.board(board_id, user)
            if body.get("rev") != b["rev"]:
                raise Fail(409, "这张画布在别的窗口改过，当前修改尚未保存。")
            if b.get("shots") and "shots" not in body:
                raise Fail(409, "画布已包含分镜，请刷新页面后再保存。")
            if b.get("schema") == 2 and (body.get("schema") != 2 or not all(k in body for k in ("settings", "links", "cast"))):
                raise Fail(409, "画布格式已升级，请刷新后再保存。")
            advanced = body.get("schema") == 2 or "shots" in body or any(k in body for k in ("links", "cast", "settings")) or any(
                c["type"] not in ("image", "video") or "config" in c or "group" in c for c in cards)
            extra = board_graph.validate(cards, body) if advanced else {}
            if "shots" in body:
                extra["shots"] = board_shots.validate(body["shots"], cards, MAX_STORY)
            new = {**b, **extra, "name": name, "cards": cards, "story": story, "rev": b["rev"] + 1, "updated": time.time()}
            if receipts:
                new["receipts"] = {**b.get("receipts", {}), **receipts}
            self._save("boards", new)
            self.boards[board_id] = new
            return new["rev"]

    def _check(self, user, body):
        bad = Fail(400, "画布内容不正确，请刷新页面。")
        raw, story = body.get("cards"), body.get("story")
        if not isinstance(raw, list) or not isinstance(story, list):
            raise bad
        if len(raw) > MAX_CARDS:
            raise Fail(400, f"一张画布最多放 {MAX_CARDS} 张卡片。")
        if len(story) > MAX_STORY:
            raise Fail(400, f"一个故事最多 {MAX_STORY} 段。")
        cards = {}
        for c in raw:
            if not isinstance(c, dict) or not isinstance(c.get("id"), str) or not CARD_ID.fullmatch(c["id"]) \
                    or c["id"] in cards:
                raise bad
            place = [c.get("x"), c.get("y")]
            if not all(type(v) in (int, float) and abs(v) < 1e6 for v in place):
                raise bad
            row = {"id": c["id"], "type": c.get("type"), "x": round(place[0], 1), "y": round(place[1], 1),
                   "from": c.get("from")}
            if not isinstance(row["type"], str) or not (row["from"] is None or isinstance(row["from"], str)):
                raise bad
            if "group" in c:
                if not isinstance(c["group"], str) or not CARD_ID.fullmatch(c["group"]):
                    raise bad
                row["group"] = c["group"]
            if c.get("config") is not None:
                row["config"] = board_graph.config(c["config"])
            if row["type"] in ("text", "generate"):
                if not isinstance(c.get("text"), str) or len(c["text"]) > 5000:
                    raise bad
                row["text"] = c["text"]
            elif row["type"] in board_graph.PROFILES:
                version = profile_version(self.profiles, user.name, c.get("profile"), c.get("profile_rev"))
                if self.profiles[c["profile"]]["kind"] != row["type"]:
                    raise bad
                for ident in version["refs"]:
                    self.asset(ident, user)
                row.update(profile=c["profile"], profile_rev=c["profile_rev"])
            elif row["type"] == "image":
                row["asset"] = self.asset(str(c.get("asset")), user)["id"]
                if "profile" in c:
                    version = profile_version(self.profiles, user.name, c["profile"], c.get("profile_rev"))
                    if row["asset"] not in version["refs"]:
                        raise Fail(400, "参考图不属于这个版本。")
                    row.update(profile=c["profile"], profile_rev=c["profile_rev"])
            elif row["type"] == "video":
                job = self.studio.jobs.get(str(c.get("job")))
                if not job or job.owner != user.name:
                    raise Fail(404, "没有找到这条作品。")
                if job.deleted:         # 撤销或旧窗口带回来的，不再放回去
                    continue
                row["job"] = job.id
            else:
                raise bad
            cards[row["id"]] = row
        for row in cards.values():
            if row["from"] == row["id"] or row["from"] not in cards:
                row["from"] = None
        kept = [i for i in dict.fromkeys(i for i in story if isinstance(i, str))
                if i in cards and cards[i]["type"] == "video"]
        return list(cards.values()), kept

    def forget(self, job_id):
        """作品删掉了，画布和故事里的那一格也一起拿走，不然故事永远差一段、导不出来。"""
        with self.lock:
            for b in list(self.boards.values()):
                gone = {c["id"] for c in b["cards"] if c.get("job") == job_id}
                if not gone:
                    continue
                cards = [{**c, "from": None if c["from"] in gone else c["from"]} for c in b["cards"] if c["id"] not in gone]
                new = {**b, "cards": cards, "story": [i for i in b["story"] if i not in gone], "rev": b["rev"] + 1}
                if b.get("shots"):
                    new["shots"] = board_shots.remove_cards(b["shots"], gone)
                self._save("boards", new)
                self.boards[b["id"]] = new

    def delete(self, board_id, user):
        with self.lock:
            self.board(board_id, user)
            (self.dirs["boards"] / f"{board_id}.json").unlink(missing_ok=True)
            del self.boards[board_id]
            for film in [f for f in self.films.values() if f.get("board") == board_id and f["status"] != "running"]:
                self._drop_film(film["id"])

    # --- 导出 ---

    def film(self, film_id, user):
        return self._own(self.films, film_id, user, "条成片")

    def exporting(self, job_id):
        with self.lock:
            return any(f["status"] == "running" and job_id in f["jobs"] for f in self.films.values())

    def film_path(self, film_id):
        return self.dirs["films"] / f"{film_id}.mp4"

    def _drop_film(self, film_id):
        for path in (self.film_path(film_id), self.dirs["films"] / f"{film_id}.json",
                     self.film_path(film_id).with_suffix(".part")):
            path.unlink(missing_ok=True)
        self.films.pop(film_id, None)

    def _retire(self, film):
        """新成片做好后，清掉同一画布同一时间线的旧成片。网页上只能打开最新的一条。"""
        with self.lock:
            if film.get("board") not in self.boards:
                return self._drop_film(film["id"])
            old = [f["id"] for f in self.films.values() if f["id"] != film["id"] and f["status"] != "running"
                   and f.get("board") == film["board"] and f.get("timeline", "story") == film.get("timeline", "story")
                   and f["created"] <= film["created"]]
            for ident in old:
                self._drop_film(ident)

    def export(self, board_id, user, timeline="story", rev=None, reviewed=False):
        try:
            import av  # noqa: F401
        except ImportError:
            raise Fail(501, "这台机器没装视频组件，导出不了。") from None
        with self.lock:
            b = self.board(board_id, user)
            if any(f["owner"] == user.name and f["status"] == "running" for f in self.films.values()):
                raise Fail(409, "上一条还在导出，等它做完。")
            by_id = {c["id"]: c for c in b["cards"]}
            if timeline not in ("story", "shots"):
                raise Fail(400, "请选择故事条或分镜时间线。")
            if (timeline == "shots" or rev is not None) and rev != b["rev"]:
                raise Fail(409, "画布已变化，请核对时间线后再导出。")
            order = board_shots.timeline(b, reviewed) if timeline == "shots" else b["story"]
            jobs = [by_id[i]["job"] for i in order]
            if not jobs:
                raise Fail(400, "故事里还没有片段。")
            for i in jobs:
                job = self.studio.jobs[i]
                if job.status != "done" or not self.studio.video_path(job).is_file():
                    raise Fail(400, "故事里有还没做好的片段，等它做完或先移出去。")
            stamp = datetime.now(BEIJING)
            row = {"id": secrets.token_hex(12), "owner": user.name, "board": board_id, "jobs": jobs, "done": 0,
                   "name": f"{stamp:%m%d-%H%M} {file_words(b['name'], 40) or '故事'}.mp4", "status": "running",
                   "error": None, "created": time.time()}
            row["timeline"] = timeline
            if timeline == "shots":
                row["name"] = "分镜 " + row["name"]
            self._save("films", row)
            self.films[row["id"]] = row
            key = "shotFilm" if timeline == "shots" else "film"
            self.boards[board_id] = {**b, key: row["id"]}
            self._save("boards", self.boards[board_id])
        self._todo.put(row)
        return row["id"]

    def _loop(self):
        while True:
            film = self._todo.get()
            out = self.film_path(film["id"])
            part = out.with_suffix(".part")
            try:
                join_videos([self.studio.video_path(self.studio.jobs[i]) for i in film["jobs"]], part,
                            lambda n: film.update(done=n))
                os.replace(part, out)
                film["status"] = "done"
                log.info("成片 %s 导出完成，共 %d 段", film["id"], len(film["jobs"]))
            except Exception:
                log.exception("成片 %s 导出失败", film["id"])
                part.unlink(missing_ok=True)
                film.update(status="failed", error="拼接时出错了，请重试。")
            try:
                self._save("films", film)
                if self.backup and film["status"] == "done":
                    save_backup(self.backup, f"{film['name'][:-4]} {film['id'][:6]}.mp4", out)
                if film["status"] == "done":
                    self._retire(film)
            except Exception as e:
                log.error("成片 %s 没存好或备份失败：%s", film["id"], e)
