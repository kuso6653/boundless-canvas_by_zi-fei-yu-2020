"""在 Colab 机器上运行：开机准备和单条生成。由 colab_backend.py 上传并启动。

每次运行都是独立进程，和内核连接断不断无关；进度写进状态文件，服务器来问就能接着看。
    python colab_remote.py boot
    python colab_remote.py job <任务号>
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("H3_REMOTE_ROOT", "/content/h3"))
COMFY = Path(os.environ.get("H3_REMOTE_COMFY", "/content/ComfyUI"))
HOST = os.environ.get("H3_REMOTE_HOST", "127.0.0.1:18000")
COMFY_TAG = "v0.49.0"
os.environ["HF_HUB_DISABLE_XET"] = "1"     # 默认的下载方式卡死过，普通方式 20 GB 约 110 秒
HF_REV = "7361244d1a5a44bb6d1b3e72b9b2fe3d7bba968e"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import h3core


class Status:
    """整份覆盖写，读的人不会看到半截内容。"""

    def __init__(self, name):
        self.path = ROOT / "status" / f"{name}.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data = {"pid": os.getpid(), "state": "running"}

    def set(self, **kw):
        self.data.update(kw, at=time.time())
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)


def sh(*cmd):
    r = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if r.returncode:
        raise RuntimeError(f"命令失败 {cmd[0]}：{r.stdout[-2000:]}")


def alive():
    try:
        h3core.Comfy(HOST).get("/system_stats", timeout=3)
        return True
    except Exception:
        return False


def start_comfy():
    if alive():
        return
    subprocess.run("fuser -k 18000/tcp", shell=True, capture_output=True)
    flags = os.environ.get("H3_COMFY_FLAGS", "").split()
    log = ROOT / "comfy.log"
    proc = subprocess.Popen([sys.executable, "main.py", "--listen", "127.0.0.1", "--port", "18000",
                             "--disable-auto-launch", "--disable-all-custom-nodes", "--offline",
                             "--disable-metadata", *flags],
                            cwd=COMFY, stdout=open(log, "a"), stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(180):
        if proc.poll() is not None:
            break
        if alive():
            return
        time.sleep(1)
    raise RuntimeError("ComfyUI 没有启动成功：" + log.read_text(errors="replace")[-1500:])


def boot(status):
    status.set(phase="install")
    if not (COMFY / "main.py").exists():
        sh("git", "clone", "-q", "--depth", "1", "--branch", COMFY_TAG,
           "https://github.com/comfyanonymous/ComfyUI", str(COMFY))
    keep = [line for line in (COMFY / "requirements.txt").read_text().splitlines()
            if not re.match(r"\s*(torch|torchvision|torchaudio)\s*([<>=~!].*)?$", line)]
    (ROOT / "reqs.txt").write_text("\n".join(keep))
    sh(sys.executable, "-m", "pip", "install", "-q", "-r", str(ROOT / "reqs.txt"), "websocket-client", "huggingface_hub")

    status.set(phase="download")
    from huggingface_hub import snapshot_download

    files = [*h3core.FILES.values(), *h3core.REF_FILES.values()]
    snapshot_download("Comfy-Org/MiniMax-H3", revision=HF_REV, allow_patterns=files,
                      local_dir=str(COMFY / "models"))
    missing = [f for f in files if not (COMFY / "models" / f).is_file()]
    if missing:
        raise RuntimeError(f"缺少模型文件：{missing}")

    status.set(phase="start")
    start_comfy()


def job(status, job_id):
    spec = json.loads((ROOT / "jobs" / f"{job_id}.json").read_text(encoding="utf-8"))
    start_comfy()
    source, target = ROOT / "jobs" / f"{job_id}.png", COMFY / "input" / f"h3_{job_id}.png"
    target.write_bytes(source.read_bytes())
    refs = []
    for i in range(1, spec["refs"] + 1):
        refs.append(target.with_name(f"h3_{job_id}.r{i}.jpg"))
        refs[-1].write_bytes((ROOT / "jobs" / f"{job_id}.r{i}.jpg").read_bytes())
    status.set(step=0)
    comfy = h3core.Comfy(HOST)
    try:
        wf = h3core.build_workflow(target.name, spec["prompt"], spec["width"], spec["height"], spec["seconds"],
                                   spec["seed"], spec["turbo"], f"h3/{job_id}", [r.name for r in refs])
        try:
            result = comfy.run(wf, lambda v, n, t: status.set(step=v, steps=n, elapsed=t), timeout=spec["timeout"])
        except Exception:
            try:
                comfy.post("/interrupt", {}, timeout=5)     # 不停掉的话会一直占着显卡
            except Exception:
                pass
            raise
        files = [f for f in result["files"] if f["filename"].lower().endswith(".mp4")]
        if not files:
            raise RuntimeError("ComfyUI 没有产出 MP4")
        made = COMFY / "output" / files[0].get("subfolder", "") / files[0]["filename"]
        out = ROOT / "jobs" / f"{job_id}.mp4"
        os.replace(made, out)
        data = out.read_bytes()
        status.set(size=len(data), sha256=hashlib.sha256(data).hexdigest(), step_s=result["step_s"])
    finally:
        for path in (target, *refs):
            path.unlink(missing_ok=True)


def main(kind, *args):
    status = Status(args[0] if args else kind)
    status.set()
    try:
        boot(status) if kind == "boot" else job(status, args[0])
    except BaseException as e:
        status.set(state="failed", error=f"{type(e).__name__}：{e}"[:2000])
        raise
    status.set(state="done")


if __name__ == "__main__":
    main(*sys.argv[1:])
