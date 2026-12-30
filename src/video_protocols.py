"""首帧视频协议。账号、下载、任务持久化与轮询退避统一由 channels 处理。"""
import base64
import re
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

NATIVE = ("grok", "seedance", "videos-json", "media-task")
PUBLIC_FRAME_MODELS = {"minimax-h3-std", "minimax-h3-turbo"}


def needs_public_frame(row):
    return row.get("kind") == "media-task" and row.get("model", "").lower() in PUBLIC_FRAME_MODELS



def configure(row):
    """接入点别名只显示保守的通用档位。"""
    kind = row["kind"]
    if kind not in NATIVE:
        return
    model = row.get("model", "").lower()
    if kind == "media-task":
        if model == "minimax-h3":
            row.update(min_s=4, max_s=15, resolutions=["768p", "2k"])
        else:
            row.update(min_s=2, max_s=15, resolutions=["720p", "480p", "1080p"])
    elif kind == "videos-json":
        row.update(min_s=1, max_s=15, resolutions=["768p"] if model.startswith("minimax-h3") else ["720p"])
    elif kind == "grok":
        row.update(min_s=1, max_s=15, resolutions=["480p", "720p"])
        if model.startswith("grok-imagine-video-1.5"):
            row["resolutions"].append("1080p")
    else:
        extended = re.search(r"seedance[-_]2[._-][56](?:[-_]|$)", model)
        sizes = ["480p", "720p"]
        if extended and "flash" not in model:
            sizes = ["720p", "1080p"] if re.search(r"seedance[-_]2[._-]6", model) else ["480p", "720p", "1080p"]
        row.update(min_s=4, max_s=30 if extended else 15, resolutions=sizes)
    row.update(ratios=[], max_refs=0)


def base(root, kind):
    if kind in ("grok", "videos-json", "media-task"):
        return root + "/v1"
    root = root.removesuffix("/contents/generations/tasks")
    path = urlsplit(root).path
    if path.endswith("/v3"):
        return root
    return root + ("/v3" if path.endswith("/api") else "/api/v3")


def task_path(kind):
    if kind == "media-task":
        return "/media/tasks"
    return "/contents/generations/tasks" if kind == "seedance" else "/videos"


# JSON 中两处携带同一张 Base64 首帧，给常见的 2 MiB 请求上限预留提示词空间。
JSON_FRAME_LIMIT = 640 * 1024


def frame_bytes(kind, path):
    raw = Path(path).read_bytes()
    if kind != "videos-json" or len(raw) <= JSON_FRAME_LIMIT:
        return raw
    from PIL import Image

    with Image.open(BytesIO(raw)) as source:
        frame = source.convert("RGB")
    while True:
        for quality in (92, 86, 80):
            buf = BytesIO()
            frame.save(buf, "JPEG", quality=quality, optimize=True)
            if buf.tell() <= JSON_FRAME_LIMIT:
                return buf.getvalue()
        frame.thumbnail(tuple(max(1, n * 3 // 4) for n in frame.size), Image.Resampling.LANCZOS)


def generate(root, row, spec):
    kind = row["kind"]
    endpoint = base(root, kind) + task_path(kind)
    if needs_public_frame(row):
        first = spec["frame_url"]
    else:
        first = "data:image/jpeg;base64," + base64.b64encode(frame_bytes(kind, spec["image"])).decode("ascii")
    payload = {"model": row["model"], "duration": spec["seconds"], "resolution": spec.get("resolution") or "720p"}
    if kind == "media-task":
        endpoint = base(root, kind) + "/media/generations"
        size = spec.get("resolution") or row["resolutions"][0]
        payload["resolution"] = size.upper() if row["model"].lower() == "minimax-h3" else size.lower()
        payload["content"] = [{"type": "image_url", "role": "first_frame", "image_url": {"url": first}},
                              {"type": "text", "text": spec["prompt"]}]
        if row["model"].lower() != "minimax-h3":
            payload["ratio"] = "adaptive"
    elif kind == "videos-json":
        width, height = spec["width"], spec["height"]
        ratio = "16:9" if width > height else "9:16" if height > width else "1:1"
        resolution = spec.get("resolution") or row["resolutions"][0]
        payload.update(prompt=spec["prompt"], seconds=str(spec["seconds"]), input_reference=first,
                       ratio=ratio, resolution=resolution.upper(),
                       content=[{"type":"text","text":spec["prompt"]},
                                {"type":"image_url","role":"first_frame","image_url":{"url":first}}])
    elif kind == "grok":
        endpoint += "/generations"
        payload.update(prompt=spec["prompt"], image={"url": first})
    else:
        payload["ratio"] = "adaptive"
        payload["content"] = [{"type": "text", "text": spec["prompt"]},
                              {"type": "image_url", "role": "first_frame", "image_url": {"url": first}}]
    return endpoint, payload


def media_result(data):
    result = data.get("result")
    if not isinstance(result, dict):
        return ""
    urls = result.get("urls")
    choices = [result.get("primary_url"), *(urls if isinstance(urls, list) else [])]
    return next((url for url in choices if isinstance(url, str) and url), "")


def normalize(kind, data):
    if kind == "media-task":
        task = data.get("task") if isinstance(data.get("task"), dict) else {}
        content = task.get("content")
        direct = content.get("url") if isinstance(content, dict) else None
        return {**data, **task, "task_id": data.get("task_id") or task.get("id"),
                "video_url": media_result(data) or direct or data.get("video_url")}
    if kind == "videos-json":
        if data.get("fail_reason") and not data.get("error_message"):
            data = {**data, "error_message": data["fail_reason"]}
        if not any(data.get(k) for k in ("video_url", "download_url", "result_url")) and isinstance(data.get("url"), str):
            return {**data, "video_url": data["url"]}
    if kind == "grok":
        video = data.get("video")
        if not isinstance(video, dict):
            video = {}
        if video.get("respect_moderation") is False:
            return {"status": "failed", "error_message": "服务商未通过内容审核。"}
        return {**data, "task_id": data.get("request_id") or data.get("task_id"),
                "video_url": video.get("url") or data.get("video_url")}
    if kind == "seedance":
        content = data.get("content")
        if isinstance(content, dict):
            return {**data, "video_url": content.get("video_url") or data.get("video_url")}
    return data
