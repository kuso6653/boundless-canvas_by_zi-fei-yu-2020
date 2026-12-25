"""邀请链接和朋友账号。存在数据目录的 friends.json，和手写的口令配置分开，互不改动。

链接形如 /invite#<token>：token 在 # 后面，浏览器不会发给服务器，也就不会进访问日志。
口令只存摘要，发出去那一次之后谁都看不到原文，忘了就重发一个。
"""
import hashlib
import json
import re
import secrets
import threading
import time
import unicodedata

from basics import Fail, write_json

NAME_MAX = 12
MAX_FRIENDS = 50
MAX_INVITES = 20            # 同时有效的链接
PEOPLE_MAX, DAYS_MAX, DAILY_MAX = 20, 30, 100


def digest(code):
    return hashlib.sha256(code.encode()).digest()


def clean_name(raw):
    if not isinstance(raw, str):
        raise Fail(400, "请填一个昵称。")
    # 去掉看不见的字符，免得两个名字看着一样
    name = "".join(c for c in unicodedata.normalize("NFKC", raw) if c == " " or unicodedata.category(c)[0] not in "CZ")
    name = re.sub(" +", " ", name).strip()
    if not name:
        raise Fail(400, "请填一个昵称。")
    if len(name) > NAME_MAX:
        raise Fail(400, f"昵称最多 {NAME_MAX} 个字。")
    return name


def whole(value, low, high, message):
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise Fail(400, message)
    return value


class Friends:
    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()
        self.invites, self.rows = [], []
        if path.exists():       # 坏了就让服务起不来，不能悄悄当成没有朋友再覆盖掉
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.invites, self.rows = raw["invites"], raw["friends"]

    def _save(self, invites, rows):
        """先写盘再换内存，写失败时两边都还是旧的。"""
        write_json(self.path, {"invites": invites, "friends": rows})
        self.invites, self.rows = invites, rows

    @staticmethod
    def _open(invite):
        return not invite["stopped"] and invite["expires"] > time.time() and invite["used"] < invite["people"]

    # --- 邀请链接 ---

    def invite(self, host, people, days, daily):
        whole(people, 1, PEOPLE_MAX, f"人数要在 1 到 {PEOPLE_MAX} 之间。")
        whole(days, 1, DAYS_MAX, f"有效期要在 1 到 {DAYS_MAX} 天之间。")
        whole(daily, 1, DAILY_MAX, f"每天条数要在 1 到 {DAILY_MAX} 之间。")
        with self.lock:
            if sum(map(self._open, self.invites)) >= MAX_INVITES:
                raise Fail(409, "有效的链接太多了，先停用几个。")
            now = time.time()
            row = {"id": secrets.token_hex(6), "token": secrets.token_urlsafe(16), "host": host, "people": people,
                   "used": 0, "daily": daily, "created": now, "expires": now + days * 86400, "stopped": False}
            # 失效一个月以上的旧链接顺手清掉
            keep = [i for i in self.invites if self._open(i) or i["expires"] > now - 30 * 86400]
            self._save([*keep, row], self.rows)
        return row

    def stop(self, invite_id):
        with self.lock:
            if not any(i["id"] == invite_id for i in self.invites):
                raise Fail(404, "没有找到这个链接。")
            self._save([{**i, "stopped": True} if i["id"] == invite_id else i for i in self.invites], self.rows)

    def look(self, token):
        found = None
        if isinstance(token, str):
            for i in self.invites:
                if secrets.compare_digest(i["token"].encode(), token.encode("utf-8", "replace")):
                    found = i
        if not found:
            raise Fail(404, "这个链接不对，请找邀请你的人重新要一个。")
        if not self._open(found):
            full = not found["stopped"] and found["used"] >= found["people"]
            raise Fail(410, "这个链接的名额已经用完了，请找邀请你的人再要一个。" if full
                       else "这个链接已经失效了，请找邀请你的人再要一个。")
        return found

    def accept(self, token, raw_name, taken):
        """taken 是别处已经用掉的名字：作品按名字归属，重名会看到别人的东西。"""
        with self.lock:
            invite = self.look(token)
            name = clean_name(raw_name)
            used = {clean_key(n) for n in taken} | {clean_key(r["name"]) for r in self.rows}
            if clean_key(name) in used:
                raise Fail(409, "这个昵称已经有人用了，换一个吧。")
            if len(self.rows) >= MAX_FRIENDS:
                raise Fail(409, "这里的人已经满了，请联系邀请你的人。")
            code = secrets.token_urlsafe(9)
            row = {"id": secrets.token_hex(6), "name": name, "code": digest(code).hex(), "daily": invite["daily"],
                   "disabled": False, "joined": time.time(), "invite": invite["id"]}
            self._save([{**i, "used": i["used"] + 1} if i["id"] == invite["id"] else i for i in self.invites],
                       [*self.rows, row])
        return name, code

    # --- 朋友 ---

    def _change(self, friend_id, **new):
        with self.lock:
            if not any(r["id"] == friend_id for r in self.rows):
                raise Fail(404, "没有找到这个朋友。")
            self._save(self.invites, [{**r, **new} if r["id"] == friend_id else r for r in self.rows])

    def edit(self, friend_id, body):
        new = {}
        if "daily" in body:
            new["daily"] = whole(body["daily"], 1, DAILY_MAX, f"每天条数要在 1 到 {DAILY_MAX} 之间。")
        if "disabled" in body:
            if not isinstance(body["disabled"], bool):
                raise Fail(400, "提交的内容不正确。")
            new["disabled"] = body["disabled"]
        if not new or set(body) - set(new):
            raise Fail(400, "提交的内容不正确。")
        self._change(friend_id, **new)

    def new_code(self, friend_id):
        """换新口令，旧口令和已登录的设备一起失效。"""
        code = secrets.token_urlsafe(9)
        self._change(friend_id, code=digest(code).hex())
        return code

    def listing(self, stats):
        """stats(名字) 给出这个人的用量。"""
        return {"invites": [{**{k: i[k] for k in ("id", "token", "people", "used", "daily", "created", "expires")}}
                            for i in reversed(self.invites) if self._open(i)],
                "friends": [{**{k: r[k] for k in ("id", "name", "daily", "disabled", "joined")}, **stats(r["name"])}
                            for r in reversed(self.rows)],
                "limits": {"people": PEOPLE_MAX, "days": DAYS_MAX, "daily": DAILY_MAX}}


def clean_key(name):
    return unicodedata.normalize("NFKC", name).casefold().replace(" ", "")
