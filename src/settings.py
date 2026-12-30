"""启动参数（环境变量）和账号配置文件。"""
import hashlib
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from friends import User

log = logging.getLogger("h3")

TIERS = {
    # 档位顺序就是网页上的顺序，第一个是默认。canvas 是 media.CANVAS 里的画布
    "standard": {"label": "标准", "note": "画面大", "canvas": "standard", "preview": False},
    "fast": {"label": "快速", "note": "画面小，先看效果", "canvas": "fast", "preview": True},
}
# 旧版本做过的作品仍按原来的名字显示
OLD_TIERS = {"saver": "均衡"}


@dataclass
class Settings:
    config: Path
    data: Path
    output: Path = None
    backup: Path = None
    host: str = "127.0.0.1"
    port: int = 8000
    insecure_cookie: bool = False
    client_ip_header: str = ""
    public_url: str = ""

    def __post_init__(self):
        self.output = self.output or self.data / "outputs"

    @classmethod
    def from_env(cls, env=os.environ):
        def path(key):
            return Path(env[key]) if env.get(key) else None

        if not env.get("H3_CONFIG") or not env.get("H3_DATA"):
            raise SystemExit("请设置 H3_CONFIG（账号配置 JSON）和 H3_DATA（数据目录）")
        return cls(config=path("H3_CONFIG"), data=path("H3_DATA"), output=path("H3_OUTPUT"), backup=path("H3_BACKUP"),
                   host=env.get("H3_HOST", "127.0.0.1"), port=int(env.get("H3_PORT", 8000)),
                   insecure_cookie=env.get("H3_INSECURE_COOKIE") == "1",
                   public_url=env.get("CANVAS_PUBLIC_URL", "").strip().rstrip("/"),
                   client_ip_header=env.get("H3_CLIENT_IP_HEADER", "").strip().lower())


class Config:
    """账号配置。文件改动后 1 秒内自动生效；改坏了就继续用上一份。"""

    def __init__(self, path, friends=None):
        self.path, self._lock, self.friends = Path(path), threading.Lock(), friends
        self._mtime, self._checked = None, 0
        self._load()

    @property
    def users(self):
        return self.friends.users(self.fixed) if self.friends else self.fixed

    def _load(self):
        mtime = self.path.stat().st_mtime_ns
        raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
        limits = raw.get("limits") or {}
        default_daily = limits.get("daily", 10)
        users = {}
        for u in raw.get("users") or []:
            name, password = str(u.get("name") or "").strip(), u.get("password")
            if not name or name in users:
                raise ValueError("配置里的名字为空或重复")
            if (not isinstance(password, str) or not 8 <= len(password) <= 128
                    or not password.strip() or "请改" in password):
                raise ValueError(f"请为「{name}」设置 8 到 128 位的 password，不能使用占位值或全空格")
            digest = hashlib.sha256(password.encode()).digest()
            users[name] = User(name, digest, bool(u.get("disabled")), u.get("daily", default_daily),
                               bool(u.get("admin")), id="fixed-" + hashlib.sha256(name.encode()).hexdigest()[:24])
        if not users:
            raise ValueError("配置里没有任何用户")
        allowed = raw.get("tiers", list(TIERS))
        tiers = [t for t in TIERS if t in allowed]
        if "standard" not in tiers:
            raise ValueError("tiers 里必须有 standard")
        self.fixed, self.tiers, self.default_daily = users, tiers, default_daily
        self._mtime = mtime

    def refresh(self):
        with self._lock:
            if time.monotonic() - self._checked < 1:
                return
            self._checked = time.monotonic()
            try:
                if self.path.stat().st_mtime_ns != self._mtime:
                    self._load()
                    log.info("配置已重新读取，共 %d 人", len(self.users))
            except Exception as e:
                log.error("配置读取失败，继续用上一份：%s", e)
