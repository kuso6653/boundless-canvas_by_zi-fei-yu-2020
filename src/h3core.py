"""MiniMax H3 图生视频的公共逻辑：画布、裁切、工作流、提交与计时。

不依赖 Colab，本机可直接测试。单条验证和以后的网关都用这一份。
"""
import copy
import json
import math
import re
import threading
import time
import urllib.error
import urllib.request
import uuid

FPS = 24
STEP = 32

FILES = {
    "unet": "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors",
    "clip": "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
    "vae": "vae/minimax_h3_video_vae_int8_convrot.safetensors",
    "audio_vae": "vae/minimax_h3_audio_vae_fp32.safetensors",
    "turbo": "loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
}
# 放了参考图就换成这一套，其余文件共用
REF_FILES = {
    "unet": "diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors",
    "turbo": "loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors",
}
REFS_MAX = 8        # 模型最多收 9 张，首帧占掉 1 张

# 每档的画布，横屏写法；竖屏时宽高对调
CANVAS = {
    "fast": {"wide": (864, 480), "square": (640, 640)},
    "standard": {"wide": (1344, 768), "square": (768, 768)},
}


def frames_for(seconds):
    """官方模板的公式：向上取到 17k+5 帧。"""
    n = max(5, round(seconds * FPS))
    return n + (5 - (n % 17)) % 17


def pick_canvas(img_w, img_h, tier):
    """按图片比例选横、竖、方三种画布里裁得最少的一种。"""
    wide = CANVAS[tier]["wide"]
    options = [wide, wide[::-1], CANVAS[tier]["square"]]
    ratio = math.log(img_w / img_h)
    return min(options, key=lambda c: abs(math.log(c[0] / c[1]) - ratio))


def fit_image(img, size):
    """居中裁切到画布比例。节点本身会直接拉伸，不裁会变形。"""
    from PIL import Image, ImageOps

    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        base = Image.new("RGBA", img.size, "white")
        img = Image.alpha_composite(base, img)
    return ImageOps.fit(img.convert("RGB"), size, Image.LANCZOS)


def steps_for(turbo, refs=0):
    """加速权重不一样：首尾帧版走 8 步，多参考版走 4 步。"""
    return (4 if refs else 8) if turbo else 20


def ref_prompt(prompt, refs):
    """多参考版要先说明每张图是干什么的，格式取自官方的提示词指南。首帧是 Picture 1，参考图从 2 开始。"""
    tags = [f"<Picture {i + 2}>" for i in range(refs)]
    text = re.sub(r"参考图\s*([1-9])(?!\d)", lambda m: tags[int(m[1]) - 1] if int(m[1]) <= refs else m[0], prompt)
    names = ", ".join(tags)
    return (
        "subject_definitions:\n"
        "<Picture 1> is the first frame of [Shot 1].\n"
        f"<Subject 1> is the main subject in <Picture 1>. {names} define its complete appearance, including the sides not "
        f"visible in <Picture 1>, and the look of any other person, clothing or object they show.\n\n"
        "summary:\n"
        f"[keyframe completion + reference generation] The target video starts exactly from <Picture 1> and keeps the "
        f"appearance shown in {names}.\n\n"
        "retention_analysis:\n"
        "<Picture 1> ([Shot 1] first frame): fully_preserved - framing, setting and subject state are retained.\n"
        f"<Subject 1> (appears in [Shot 1]): fully_preserved - identity, shape, colors, clothing and accessories match {names}.\n\n"
        "detailed_description:\n"
        f"[Shot 1] The shot begins from <Picture 1> with <Subject 1>. {text}")


def build_workflow(image_name, prompt, width, height, seconds, seed, turbo, prefix, refs=()):
    """ComfyUI API 格式工作流，节点和参数取自官方 I2V 模板；refs 是参考图文件名，有就换成官方多参考模板的接法。"""
    if width % STEP or height % STEP:
        raise ValueError("宽高必须是 32 的倍数")
    if len(refs) > REFS_MAX:
        raise ValueError(f"参考图最多 {REFS_MAX} 张")
    name = {k: v.split("/", 1)[1] for k, v in {**FILES, **(REF_FILES if refs else {})}.items()}
    wf = {
        "unet": {"class_type": "UNETLoader",
                 "inputs": {"unet_name": name["unet"], "weight_dtype": "default"}},
        "clip": {"class_type": "CLIPLoader",
                 "inputs": {"clip_name": name["clip"], "type": "minimax", "device": "default"}},
        "vae": {"class_type": "VAELoader", "inputs": {"vae_name": name["vae"]}},
        "avae": {"class_type": "VAELoader", "inputs": {"vae_name": name["audio_vae"]}},
        "image": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "cond": {"class_type": "MiniMaxH3ImageToVideo",
                 "inputs": {"clip": ["clip", 0], "vae": ["vae", 0], "prompt": prompt,
                            "width": width, "height": height, "length": frames_for(seconds),
                            "first_frame": ["image", 0]}},
        "noise": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
        "sampler": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "res_multistep"}},
        "sigmas": {"class_type": "BasicScheduler",
                   "inputs": {"model": ["unet", 0], "scheduler": "simple",
                              "steps": steps_for(turbo, len(refs)), "denoise": 1}},
        "guider": {"class_type": "BasicGuider",
                   "inputs": {"model": ["unet", 0], "conditioning": ["cond", 0]}},
        "sample": {"class_type": "SamplerCustomAdvanced",
                   "inputs": {"noise": ["noise", 0], "guider": ["guider", 0],
                              "sampler": ["sampler", 0], "sigmas": ["sigmas", 0],
                              "latent_image": ["cond", 1]}},
        "frames": {"class_type": "VAEDecode", "inputs": {"samples": ["sample", 0], "vae": ["vae", 0]}},
        "sound": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["sample", 0], "vae": ["avae", 0]}},
        "video": {"class_type": "CreateVideo",
                  "inputs": {"images": ["frames", 0], "audio": ["sound", 0], "fps": FPS,
                             "bit_depth": 8, "color_space": "sRGB", "codec": "none"}},
        "save": {"class_type": "SaveVideo",
                 "inputs": {"video": ["video", 0], "filename_prefix": prefix,
                            "format": "mp4", "format.codec": "h264"}},
    }
    if refs:
        images = {"ref_images.ref_image_0": ["image", 0]}
        for i, ref in enumerate(refs, 1):
            wf[f"ref{i}"] = {"class_type": "LoadImage", "inputs": {"image": ref}}
            images[f"ref_images.ref_image_{i}"] = [f"ref{i}", 0]
        wf["refs"] = {"class_type": "MiniMaxH3ReferenceToVideo",
                      "inputs": {"clip": ["clip", 0], "vae": ["vae", 0], "audio_vae": ["avae", 0],
                                 "prompt": ref_prompt(prompt, len(refs)), "width": width, "height": height,
                                 "length": frames_for(seconds), "ref_image_size": "match", **images}}
        # 参考图只管长相，开头那一帧要另外钉住
        wf["cond"] = {"class_type": "MiniMaxH3AddGuide",
                      "inputs": {"positive": ["refs", 0], "latent": ["refs", 1], "vae": ["vae", 0],
                                 "image": ["image", 0], "frame_idx": 0}}
        wf["sample"]["inputs"]["latent_image"] = ["refs", 1]
    if turbo:
        wf["lora"] = {"class_type": "LoraLoaderModelOnly",
                      "inputs": {"model": ["unet", 0], "lora_name": name["turbo"], "strength_model": 1}}
        wf["sigmas"]["inputs"]["model"] = ["lora", 0]
        wf["guider"]["inputs"]["model"] = ["lora", 0]
    return copy.deepcopy(wf)


class Comfy:
    def __init__(self, host="127.0.0.1:18000"):
        self.host = host
        self.client_id = uuid.uuid4().hex

    def get(self, path, timeout=30):
        with urllib.request.urlopen(f"http://{self.host}{path}", timeout=timeout) as r:
            return json.load(r)

    def post(self, path, body, timeout=60):
        req = urllib.request.Request(f"http://{self.host}{path}", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"ComfyUI 拒绝了请求 {e.code}：{e.read().decode(errors='replace')[:3000]}") from None

    def run(self, workflow, on_step=None, timeout=3600):
        """提交并等到结束。返回各节点耗时、每步耗时和输出文件。"""
        import websocket

        ws = websocket.create_connection(f"ws://{self.host}/ws?clientId={self.client_id}", timeout=30)
        try:
            t0 = time.time()
            pid = self.post("/prompt", {"prompt": workflow, "client_id": self.client_id})["prompt_id"]
            node, node_start, nodes, steps = None, t0, {}, []
            last_step = 0
            while True:
                if time.time() - t0 > timeout:
                    raise TimeoutError(f"超过 {timeout} 秒没有完成")
                try:
                    raw = ws.recv()
                except websocket.WebSocketTimeoutException:
                    if self._finished(pid):
                        break
                    continue
                if not isinstance(raw, str):
                    continue
                msg = json.loads(raw)
                kind, data = msg.get("type"), msg.get("data") or {}
                if data.get("prompt_id") not in (None, pid):
                    continue
                now = time.time()
                if kind == "executing" and data.get("prompt_id") == pid:
                    if node:
                        nodes[node] = nodes.get(node, 0) + now - node_start
                    node, node_start = data.get("node"), now
                    if node is None:
                        break
                elif kind == "progress" and data.get("node") == "sample":
                    value, total = int(data["value"]), int(data["max"])
                    if value > last_step:
                        steps.append((value, now))
                        last_step = value
                        if on_step:
                            on_step(value, total, now - t0)
                elif kind == "execution_error":
                    raise RuntimeError(f"{data.get('node_type')} 出错：{data.get('exception_message')}")
                elif kind == "execution_interrupted":
                    raise RuntimeError("任务被中断")
                elif kind == "execution_success":
                    if node:
                        nodes[node] = nodes.get(node, 0) + now - node_start
                    break
            total = time.time() - t0
        finally:
            ws.close()
        entry = self._history(pid)
        files = [f for out in entry.get("outputs", {}).values() for v in out.values()
                 if isinstance(v, list) for f in v if isinstance(f, dict) and f.get("filename")]
        gaps = [b[1] - a[1] for a, b in zip(steps, steps[1:])]
        return {"total_s": round(total, 1),
                "nodes_s": {k: round(v, 1) for k, v in nodes.items() if v >= 0.05},
                "step_s": round(sorted(gaps)[len(gaps) // 2], 2) if gaps else None,
                "files": files}

    def _finished(self, pid):
        return bool(self.get(f"/history/{pid}").get(pid))

    def _history(self, pid):
        for _ in range(40):
            entry = self.get(f"/history/{pid}").get(pid)
            if entry:
                status = entry.get("status") or {}
                if status.get("status_str") == "error":
                    raise RuntimeError(json.dumps(status, ensure_ascii=False)[:3000])
                return entry
            time.sleep(0.25)
        raise RuntimeError("ComfyUI 没有返回任务记录")


class VramPeak:
    """后台每 0.5 秒采样一次显存，取峰值（GB）。"""

    def __init__(self, read_mb):
        self.read_mb, self.peak = read_mb, 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.peak = max(self.peak, self.read_mb())
            except Exception:
                pass
            self._stop.wait(0.5)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=5)

    @property
    def gb(self):
        return round(self.peak / 1024, 1)
