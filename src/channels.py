"""后台里配置的图生视频接口。显卡那条路不动，这是按地址和密钥另接的一条。

约定（地址不要以斜杠结尾）：

    POST {地址}/v1/videos
    Content-Type: application/json
    密钥默认放在 Authorization: Bearer <密钥>，也可以改成 X-API-Key。

    {
      "model": "后台填了才有",
      "prompt": "要求",
      "seconds": 5,
      "width": 1344,
      "height": 768,
      "seed": 1,
      "image": "<底图的 base64，没有 data: 前缀>",
      "refs": ["<参考图的 base64>"]
    }

马上做完就直接给视频，否则给一个任务号，再来问：

    {"status": "succeeded", "video_b64": "..."}
    {"status": "succeeded", "video_url": "https://..."}
    {"id": "任务号"}

    GET {地址}/v1/videos/{任务号}
    {"status": "queued"|"running"|"succeeded"|"failed", "progress": 0.4,
     "video_url": "...", "error": "..."}

progress 是 0 到 1。video_url 如果还在这个地址下面，下载时会带上密钥；别的地址当公开链接。
试连通看的是 GET {地址}/health，没有这个路径也没关系。
"""
import base64
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from basics import Fail, write_json

AUTHS = {"bearer": "Authorization: Bearer", "x-api-key": "X-API-Key"}
DONE = {"succeeded", "success", "completed", "done", "ok"}
FAILED = {"failed", "error", "cancelled", "canceled"}


class ApiFail(RuntimeError):
    """给用户看的接口错误。"""

    def __init__(self, message):
        super().__init__(message)
        self.user_message = message


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ApiFail("接口返回了跳转，请把地址写成最终的那个。")


def _opener():
    return urllib.request.build_opener(_NoRedirect()).open


class Http:
    """只发 http/https。测试时换掉 opener 和 sleep。"""

    def __init__(self, opener=None, sleep=None):
        self.opener = opener or _opener()
        self.sleep = sleep or time.sleep

    def request(self, method, url, headers, body=None, timeout=60):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("https", "http") or not parts.netloc:
            raise ApiFail("接口地址不对。")
        data = None if body is None else json.dumps(body).encode()
        sent = dict(headers)
        if body is not None:
            sent["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=sent, method=method)
        try:
            with self.opener(req, timeout=timeout) as response:
                raw, code, ctype = response.read(), response.status, response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            raw, code = e.read(), e.code
            ctype = e.headers.get("Content-Type", "") if e.headers else ""
        except ApiFail:
            raise
        except (urllib.error.URLError, TimeoutError, OSError):
            raise ApiFail("连不上这个接口，请检查地址。") from None
        if "json" in ctype.lower() or (raw[:1] in (b"{", b"[") if raw else False):
            try:
                return code, json.loads(raw.decode())
            except ValueError:
                pass
        return code, raw


def masked(key):
    return "••••" if len(key) <= 4 else "••••" + key[-4:]


def clean_url(url):
    url = (url or "").strip()
    if not url or len(url) > 300:
        raise Fail(400, "请填写接口地址，不要超过 300 字。")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.netloc or parts.username or parts.password:
        raise Fail(400, "地址要以 http:// 或 https:// 开头，密钥单独填，不要写在地址里。")
    path = parts.path.rstrip("/")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def clean_name(name):
    name = re.sub(r"[\x00-\x1f]", "", str(name or "")).strip()
    if not name or len(name) > 40:
        raise Fail(400, "请给接口起个名字，最多 40 字。")
    return name


def clean_key(key, required):
    key = str(key or "").strip()
    if not key:
        if required:
            raise Fail(400, "请填写密钥，至少 8 位。")
        return ""
    if len(key) < 8 or len(key) > 500 or key.startswith("••"):
        raise Fail(400, "密钥至少 8 位。留空表示不修改。")
    return key


def clean_model(model):
    model = str(model or "").strip()
    if len(model) > 80:
        raise Fail(400, "模型名太长了。")
    return model


def clean_auth(auth):
    auth = str(auth or "bearer")
    if auth not in AUTHS:
        raise Fail(400, "密钥方式只能是 Bearer 或 X-API-Key。")
    return auth


def headers_for(row):
    key = row["api_key"]
    if row.get("auth") == "x-api-key":
        return {"X-API-Key": key, "Accept": "application/json", "User-Agent": "h3-video"}
    return {"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": "h3-video"}


def _ok(code, data):
    if 200 <= code < 300 and isinstance(data, dict):
        return
    detail = ""
    if isinstance(data, dict):
        detail = str(data.get("error") or data.get("message") or "")[:200]
    raise ApiFail(detail or f"接口返回了 {code}。")


def _status(data):
    return str(data.get("status") or "").lower()


def _ready(data):
    if _status(data) in FAILED:
        return False
    if not (data.get("video_b64") or data.get("video_url")):
        return False
    return _status(data) in DONE or _status(data) == ""


class Prefs:
    """全站怎么出片。关掉显卡以后，只走下面配的接口，也不再排队。"""

    def __init__(self, path):
        self.path, self._lock = Path(path), threading.Lock()
        self.use_gpu = True
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if "use_gpu" in raw:
                self.use_gpu = bool(raw["use_gpu"])
        except (OSError, ValueError):
            pass

    def set_use_gpu(self, value):
        with self._lock:
            self.use_gpu = bool(value)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_json(self.path, {"use_gpu": self.use_gpu})
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass


class Channels:
    """存在数据目录的 channels.json。密钥只在这里，给网页时打码。"""

    LIMIT = 12

    def __init__(self, path):
        self.path, self._lock = Path(path), threading.Lock()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.rows = raw if isinstance(raw, list) else []
        except (OSError, ValueError):
            self.rows = []

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_json(self.path, self.rows)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _copy(self, row, hide):
        out = {k: row.get(k) for k in ("id", "name", "base_url", "model", "auth", "enabled", "typical_s")}
        out["auth"] = out["auth"] or "bearer"
        out["enabled"] = bool(out["enabled"])
        out["typical_s"] = out["typical_s"] or 180
        if hide:
            out["api_key"] = masked(row.get("api_key") or "")
        return out

    def public(self):
        """创作页用：开着的接口，没有密钥，也没有地址。"""
        with self._lock:
            rows = []
            for row in self.rows:
                if not row.get("enabled"):
                    continue
                item = self._copy(row, False)
                item.pop("base_url", None)
                rows.append(item)
            return rows

    def admin(self):
        with self._lock:
            return [self._copy(r, True) for r in self.rows]

    def get(self, channel_id):
        with self._lock:
            for row in self.rows:
                if row["id"] == channel_id:
                    return dict(row)
        return None

    def usable(self, channel_id):
        row = self.get(channel_id)
        return bool(row and row.get("enabled"))

    def label(self, channel_id):
        row = self.get(channel_id)
        return row["name"] if row else "接口"

    def typical(self, channel_id):
        row = self.get(channel_id)
        return (row or {}).get("typical_s") or 180

    def add(self, body):
        row = {"id": os.urandom(8).hex(), "name": clean_name(body.get("name")), "base_url": clean_url(body.get("base_url")),
               "api_key": clean_key(body.get("api_key"), True), "model": clean_model(body.get("model")),
               "auth": clean_auth(body.get("auth")), "enabled": bool(body.get("enabled", True)), "typical_s": 180}
        with self._lock:
            if len(self.rows) >= self.LIMIT:
                raise Fail(400, f"最多添加 {self.LIMIT} 个接口。")
            self.rows.append(row)
            self._save()
        return self._copy(row, True)

    def update(self, channel_id, body):
        with self._lock:
            for row in self.rows:
                if row["id"] != channel_id:
                    continue
                if "name" in body:
                    row["name"] = clean_name(body.get("name"))
                if "base_url" in body:
                    row["base_url"] = clean_url(body.get("base_url"))
                if "model" in body:
                    row["model"] = clean_model(body.get("model"))
                if "auth" in body:
                    row["auth"] = clean_auth(body.get("auth"))
                if "enabled" in body:
                    row["enabled"] = bool(body.get("enabled"))
                key = clean_key(body.get("api_key"), False) if "api_key" in body else ""
                if key:
                    row["api_key"] = key
                self._save()
                return self._copy(row, True)
        raise Fail(404, "没有这个接口。")

    def delete(self, channel_id):
        with self._lock:
            kept = [r for r in self.rows if r["id"] != channel_id]
            if len(kept) == len(self.rows):
                raise Fail(404, "没有这个接口。")
            self.rows = kept
            self._save()

    def learn(self, channel_id, seconds):
        with self._lock:
            for row in self.rows:
                if row["id"] == channel_id and seconds > 0:
                    prev = row.get("typical_s") or seconds
                    row["typical_s"] = round(prev * 0.7 + seconds * 0.3, 1)
                    self._save()
                    return


def probe(row, http):
    """看地址通不通。401/403 算密钥不对；404 只说明没有 /health。"""
    try:
        code, data = http.request("GET", row["base_url"] + "/health", headers_for(row), timeout=10)
    except ApiFail as e:
        return {"ok": False, "detail": e.user_message}
    if code in (401, 403):
        return {"ok": False, "status": code, "detail": "地址是通的，但密钥被拒绝了。"}
    if code == 404:
        return {"ok": True, "status": code, "detail": "地址能打开。对方没有 /health，提交时才会走到真正的出片接口。"}
    if code >= 500:
        return {"ok": False, "status": code, "detail": f"对方服务器出错了（HTTP {code}）。"}
    return {"ok": True, "status": code, "detail": f"连上了（HTTP {code}）。"}


def _fail(data):
    if _status(data) not in FAILED:
        return
    detail = str(data.get("error") or data.get("message") or "接口没有做成这条视频。")[:200]
    raise ApiFail(detail)


def _video(row, data, http):
    if data.get("video_b64"):
        try:
            raw = base64.b64decode(data["video_b64"], validate=False)
        except (ValueError, TypeError):
            raise ApiFail("接口返回的视频解不开。") from None
    else:
        url = str(data.get("video_url") or "")
        if url.startswith("/"):
            url = row["base_url"] + url
        headers = headers_for(row) if url.startswith(row["base_url"]) else {"User-Agent": "h3-video"}
        try:
            code, raw = http.request("GET", url, headers, timeout=120)
        except ApiFail:
            raise ApiFail("视频地址打不开。") from None
        if code >= 400 or isinstance(raw, dict):
            raise ApiFail("视频没有下载下来。")
    if not raw or len(raw) < 32:
        raise ApiFail("接口返回的视频是空的。")
    return raw


def run(row, spec, out, on_step, on_phase, http):
    """按上面的约定提交并等到成片写进 out。spec['stop']() 变真就停。"""
    on_phase("preparing")
    body = {"prompt": spec["prompt"], "seconds": spec["seconds"], "width": spec["width"], "height": spec["height"],
            "seed": spec["seed"], "image": base64.b64encode(Path(spec["image"]).read_bytes()).decode(),
            "refs": [base64.b64encode(Path(p).read_bytes()).decode() for p in spec["refs"]]}
    if row.get("model"):
        body["model"] = row["model"]
    code, data = http.request("POST", row["base_url"] + "/v1/videos", headers_for(row), body, timeout=120)
    _ok(code, data)
    _fail(data)
    steps, start, seen, told = spec["steps"] or 20, time.monotonic(), 0, False

    def take(payload):
        on_phase("fetching")
        Path(out).write_bytes(_video(row, payload, http))

    if _ready(data):
        return take(data)
    task = str(data.get("id") or "").strip()
    if not task or "/" in task or len(task) > 200:
        raise ApiFail("接口没有返回任务号。")
    deadline = time.monotonic() + spec["timeout"]
    while time.monotonic() < deadline:
        if spec["stop"]():
            raise ApiFail("这条已经取消。")
        code, data = http.request("GET", f"{row['base_url']}/v1/videos/{urllib.parse.quote(task)}", headers_for(row), timeout=60)
        _ok(code, data)
        _fail(data)
        if _ready(data):
            return take(data)
        if not told:
            on_phase("sampling")
            told = True
        progress = data.get("progress")
        if isinstance(progress, (int, float)) and not isinstance(progress, bool):
            step = max(seen, min(steps, round(float(progress) * steps)))
            if step > seen:
                seen = step
                on_step(step, steps, time.monotonic() - start)
        http.sleep(2)
    raise ApiFail("接口太久没有返回视频，已经停止。")
