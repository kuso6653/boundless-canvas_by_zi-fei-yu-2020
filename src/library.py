"""账号素材库。图片和视频使用已有文件，角色和场景按修订引用图片。"""
import secrets
import time

from basics import Fail

PROFILES = {"character", "scene"}
KINDS = PROFILES | {"image", "video"}


def field(body, key, limit, required=False):
    value = body.get(key, "")
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise Fail(400, "请检查名称、描述和标签长度。")
    return value.strip()


def profile_version(profiles, owner, ident, revision):
    item = profiles.get(ident) if isinstance(ident, str) else None
    if not item or item["owner"] != owner or type(revision) is not int or not 1 <= revision <= item["rev"]:
        raise Fail(404, "找不到此版本的角色或场景。")
    return item["versions"][revision - 1]


class Library:
    def __init__(self, boards):
        self.boards = boards
        self.studio = boards.studio
        self.lock = boards.lock

    def _item(self, user, kind, ident):
        if kind == "image":
            asset = self.boards.asset(ident, user)
            return {**self.boards.asset_view(asset), "kind": kind, "name": asset.get("name", ""),
                    "folder": asset.get("folder", ""), "tags": asset.get("tags", []),
                    "favorite": asset.get("favorite", False), "rev": asset.get("meta_rev", 0)}
        if kind == "video":
            job = self.studio.jobs.get(ident)
            if (not job or job.owner != user.name or job.deleted or job.status != "done"
                    or not self.studio.video_path(job).is_file()):
                raise Fail(404, "找不到这条视频。")
            return {"kind": kind, "id": ident, "created": job.created, "prompt": job.prompt,
                    "width": job.width, "height": job.height, "seconds": job.actual_seconds or job.seconds,
                    "name": "", "folder": "", "tags": [], "favorite": False, "rev": 0, **job.library}
        entry = self.boards.profiles.get(ident)
        if not entry or entry["owner"] != user.name or entry["kind"] != kind:
            raise Fail(404, "找不到这个角色或场景。")
        return {"kind": kind, "id": ident, "created": entry["updated"], "rev": entry["rev"],
                "favorite": entry["favorite"], **entry["versions"][-1]}

    def list_items(self, user, kind, page, q, folder, project, favorite):
        if kind and kind not in KINDS:
            raise Fail(400, "请选择素材类型。")
        with self.lock:
            used = set()
            if project:
                for c in self.boards.board(project, user)["cards"]:
                    used.update(c.get(k) for k in ("job", "asset", "profile"))
                    if c["type"] in PROFILES:
                        used.update(profile_version(self.boards.profiles, user.name, c["profile"], c["profile_rev"])["refs"])
            refs = [(a["id"], "image") for a in self.boards.assets.values() if a["owner"] == user.name]
            refs.extend((p["id"], p["kind"]) for p in self.boards.profiles.values() if p["owner"] == user.name)
            with self.studio.cond:
                refs.extend((j.id, "video") for j in self.studio.jobs.values()
                            if j.owner == user.name and j.status == "done" and not j.deleted)
                rows = []
                folders = set()
                search = q.strip().casefold()
                for ident, key in refs:
                    if project and ident not in used:
                        continue
                    try:
                        row = self._item(user, key, ident)
                    except Fail:
                        continue
                    if row["folder"]:
                        folders.add(row["folder"])
                    if (kind and key != kind) or (favorite and not row["favorite"]) or (folder and row["folder"] != folder):
                        continue
                    text = [row.get(k, "") for k in ("name", "description", "prompt", "model", "folder")]
                    if search and search not in " ".join(text + row["tags"]).casefold():
                        continue
                    rows.append(row)
            projects = self.boards.listing(user)
        rows.sort(key=lambda r: (-r["created"], r["id"]))
        pages = max(1, (len(rows) + 11) // 12)
        page = min(pages, max(1, page))
        return {"items": rows[(page - 1) * 12:page * 12], "page": page, "pages": pages,
                "total": len(rows), "folders": sorted(folders), "projects": projects}

    def save(self, user, body):
        kind, ident = field(body, "kind", 16), field(body, "id", 40)
        if kind not in KINDS or (not ident and kind not in PROFILES):
            raise Fail(400, "请检查素材类型和编号。")
        favorite = body.get("favorite")
        if not isinstance(favorite, bool):
            raise Fail(400, "请检查收藏状态。")
        with self.lock, self.studio.cond:
            self.studio.latest_user(user)
            old = self._item(user, kind, ident) if ident else None
            if old and (type(body.get("rev")) is not int or body["rev"] != old["rev"]):
                raise Fail(409, "素材已变更，请刷新素材库。")
            rev = (old["rev"] if old else 0) + 1
            if old and set(body) <= {"kind", "id", "rev", "favorite"}:
                info = {k: old[k] for k in ("name", "tags", "folder")}
                if kind in PROFILES:
                    entry = {**self.boards.profiles[ident], "favorite": favorite}
                    self.boards._save("profiles", entry)
                    self.boards.profiles[ident] = entry
                    return self._item(user, kind, ident)
            else:
                tags = body.get("tags", [])
                if not isinstance(tags, list) or len(tags) > 16 or any(
                        not isinstance(t, str) or not 1 <= len(t.strip()) <= 30 for t in tags):
                    raise Fail(400, "最多 16 个标签，每个标签 1 至 30 字。")
                info = {"name": field(body, "name", 64, kind in PROFILES),
                        "folder": field(body, "folder", 48), "tags": list(dict.fromkeys(t.strip() for t in tags))}
            if kind == "image":
                asset = {**self.boards.asset(ident, user), **info, "favorite": favorite, "meta_rev": rev}
                self.boards._save("assets", asset)
                self.boards.assets[ident] = asset
            elif kind == "video":
                job = self.studio.jobs[ident]
                previous = job.library
                job.library = {**info, "favorite": favorite, "rev": rev}
                try:
                    self.studio._save(job)
                except OSError:
                    job.library = previous
                    raise
            else:
                refs = body.get("refs", [])
                if (not isinstance(refs, list) or len(refs) > 8 or not all(isinstance(i, str) for i in refs)
                        or len(refs) != len(set(refs))):
                    raise Fail(400, "最多使用 8 张不同的参考图。")
                for aid in refs:
                    self.boards.asset(aid, user)
                info.update(description=field(body, "description", 5000), refs=refs)
                if not refs and not info["description"]:
                    raise Fail(400, "请填写设定或选择参考图。")
                versions = self.boards.profiles[ident]["versions"] if old else []
                ident = ident or secrets.token_hex(12)
                entry = {"id": ident, "owner": user.name, "kind": kind, "rev": rev, "favorite": favorite,
                         "updated": time.time(), "versions": [*versions, info]}
                self.boards._save("profiles", entry)
                self.boards.profiles[ident] = entry
            return self._item(user, kind, ident)

    def delete(self, user, body):
        """删掉图片、角色或场景。还在画布或设定里用着的先不删，说清楚在哪用着。"""
        kind, ident = field(body, "kind", 16), field(body, "id", 40)
        if kind not in ("image", *PROFILES) or not ident:
            raise Fail(400, "请选择要删除的图片、角色或场景。")
        with self.lock, self.studio.cond:
            self.studio.latest_user(user)
            item = self._item(user, kind, ident)
            if body.get("rev") != item["rev"]:
                raise Fail(409, "素材已变更，请刷新素材库。")
            uses = self.boards.uses(user, kind, ident)
            if uses:
                more = f" 等 {len(uses)} 处" if len(uses) > 4 else ""
                raise Fail(409, "还在使用：" + "、".join(uses[:4]) + more + "。先从这些地方移除，再删除。")
            (self.boards.delete_asset if kind == "image" else self.boards.delete_profile)(ident)
        return {"ok": True}

    def place(self, user, body):
        kind, ident = field(body, "kind", 16), field(body, "id", 40)
        target = field(body, "board", 40)
        with self.lock, self.studio.cond:
            self.studio.latest_user(user)
            item = self._item(user, kind, ident)
            if item["rev"] != body.get("rev"):
                raise Fail(409, "素材已变更，请重新选择。")
            board = self.boards.board(target, user) if target else None
            existing = board["cards"] if board else []
            x = max((card["x"] for card in existing), default=-420) + 420
            cards = []
            for ref in item.get("refs", [ident]):
                if kind != "video":
                    self.boards.asset(ref, user)
                media = {"type": "video", "job": ref} if kind == "video" else {"type": "image", "asset": ref}
                if kind in PROFILES:
                    media.update(profile=ident, profile_rev=item["rev"])
                if any(all(c.get(k) == v for k, v in media.items()) for c in existing):
                    continue
                cards.append({**media, "id": secrets.token_hex(6), "x": x, "y": 0, "from": None})
                x += 420
            if not item.get("refs", [ident]):
                raise Fail(400, "请先为这个设定添加参考图。")
            if not board:
                target = self.boards.create(user, body.get("name"), initial=cards)
            elif cards:
                self.boards.save(target, user, {**board, "cards": existing + cards})
            return {"id": target, "added": len(cards)}
