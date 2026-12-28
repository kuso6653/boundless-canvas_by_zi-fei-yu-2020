"""HTTP 层的公共部分：安全响应头、压缩、请求体限制、页面模板和慢请求名额。"""
import functools
import gzip
import hashlib
import json
import os
import re
import secrets
from collections import Counter
from pathlib import Path

import anyio
from fastapi import Request
from fastapi.responses import HTMLResponse
from starlette.datastructures import Headers as RequestHeaders, MutableHeaders

from basics import Fail

WEB = Path(__file__).resolve().parent / "web"

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; "
                               "media-src 'self'; font-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; "
                               "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "X-Robots-Tag": "noindex, nofollow",
}


class Headers:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def wrapped(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for k, v in SECURITY_HEADERS.items():
                    headers[k] = v
                if not scope["path"].startswith("/static/"):
                    headers.setdefault("Cache-Control", "no-store")
                elif scope.get("query_string", b"").startswith(b"v=") and message["status"] in (200, 304):
                    # 地址里带着内容摘要，内容变了地址就变，可以一直缓存
                    headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
                else:
                    headers.setdefault("Cache-Control", "no-cache")
            await send(message)

        await self.app(scope, receive, wrapped if scope["type"] == "http" else send)


COMPRESSIBLE = ("text/", "application/json", "application/javascript", "image/svg+xml")


class Compress:
    """压缩网页、脚本、样式和接口数据。图片和视频本来就是压过的，原样流式发送。"""

    def __init__(self, app, minimum=1024):
        self.app, self.minimum = app, minimum

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        asked = RequestHeaders(scope=scope)
        if scope["method"] == "HEAD" or "gzip" not in asked.get("accept-encoding", "") or "range" in asked:
            return await self.app(scope, receive, send)
        # 静态文件要读出内容才能压缩，不让它走直接发送文件的扩展
        scope = {**scope, "extensions": {k: v for k, v in scope.get("extensions", {}).items() if k != "http.response.pathsend"}}
        start, chunks = None, []

        async def wrapped(message):
            nonlocal start
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                kind = headers.get("content-type", "")
                if message["status"] == 200 and kind.startswith(COMPRESSIBLE) and "content-encoding" not in headers:
                    start = message
                    return
                return await send(message)
            if start is None:
                return await send(message)
            chunks.append(message.get("body", b""))
            if message.get("more_body"):
                return
            body = b"".join(chunks)
            headers = MutableHeaders(scope=start)
            headers.add_vary_header("Accept-Encoding")
            if len(body) >= self.minimum:
                body = gzip.compress(body, 6)
                headers["Content-Encoding"] = "gzip"
                headers["Content-Length"] = str(len(body))
                if "etag" in headers:       # 压缩后字节不同，只能算弱校验
                    headers["ETag"] = "W/" + headers["etag"].removeprefix("W/")
                if "accept-ranges" in headers:
                    del headers["accept-ranges"]
            await send(start)
            await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, wrapped)


class Slots:
    """调用上游要等很久的请求用自己的线程和名额，不占处理页面和轮询的公共线程池。"""

    def __init__(self, total=16, per_user=6):
        self.total, self.per_user, self.busy = total, per_user, Counter()

    async def run(self, user, fn, *args, **kwargs):
        if self.busy[user.name] >= self.per_user or sum(self.busy.values()) >= self.total:
            raise Fail(429, "正在处理的生成请求太多，请等前面的完成后再试。这次没有提交，不会扣费。")
        self.busy[user.name] += 1       # 只在事件循环线程上改
        try:
            return await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs), limiter=anyio.CapacityLimiter(1))
        finally:
            self.busy[user.name] -= 1


def capped(request, limit, message):
    """限制请求体大小。不只信 Content-Length，边收边数。"""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > limit:
        raise Fail(413, message)
    seen = 0

    async def receive():
        nonlocal seen
        part = await request.receive()
        seen += len(part.get("body", b""))
        if seen > limit:
            raise Fail(413, message)
        return part

    return Request(request.scope, receive)


async def read_body(request, limit=4096):
    try:
        body = await capped(request, limit, "内容太多了。").json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise Fail(400, "提交的内容不正确。")
    return body


def load_secret(path):
    if not path.exists():
        path.write_bytes(secrets.token_bytes(32))
        os.chmod(path, 0o600)
    return path.read_bytes()


# HTML 每次重新取，脚本、样式和图标按内容摘要长期缓存。
# 只处理项目自带的静态路径，保留 SVG 引用末尾的 #符号名。
_ASSET = re.compile(r'(?P<attr>(?:src|href)=")(?P<url>/static/[\w/-]+\.(?:css|js|svg))(?=["#])')


def web_page(name, initial=None):
    versions = {}

    def versioned(match):
        url = match["url"]
        if url not in versions:
            content = (WEB / url.lstrip("/")).read_bytes()
            versions[url] = hashlib.sha256(content).hexdigest()[:16]
        return f'{match["attr"]}{url}?v={versions[url]}'

    html = (WEB / name).read_text(encoding="utf-8")
    if "<!-- creative-tools -->" in html:
        html = html.replace("<!-- creative-tools -->", (WEB / "creative-tools.html").read_text(encoding="utf-8"))
    if "<!-- model-dialogs -->" in html:
        html = html.replace("<!-- model-dialogs -->", (WEB / "model-dialogs.html").read_text(encoding="utf-8"))
    html = _ASSET.sub(versioned, html)
    if initial is not None:
        # 只在已鉴权的 no-store 页面附带首屏数据，用户输入不能结束 JSON 标签。
        data = json.dumps(initial, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
        html = html.replace("</body>", f'<script type="application/json" id="initial">{data}</script></body>', 1)
    return HTMLResponse(html)
