"""本机试用：模拟后端，不需要显卡。密码首次运行时随机生成，写在 work/local/config.json。同时开几份时用 H3_DEV_HOME 换目录、PORT 换端口。"""
import json
import os
import secrets
import sys
from pathlib import Path

import gateway

for stream in (sys.stdout, sys.stderr):
    stream.reconfigure(encoding="utf-8", errors="replace")
home = Path(__file__).resolve().parent.parent / "work" / os.environ.get("H3_DEV_HOME", "local")
home.mkdir(parents=True, exist_ok=True)
config = home / "config.json"
if not config.exists():
    users = [{"name": "我", "admin": True, "daily": None}, {"name": "小明", "daily": 10}, {"name": "小红", "daily": 2}]
    for u in users:
        u["password"] = secrets.token_urlsafe(9)
    config.write_text(json.dumps({"users": users}, ensure_ascii=False, indent=2), encoding="utf-8")
port = int(os.environ.get("PORT", 18017))
print(f"打开 http://127.0.0.1:{port} ，用户名和密码见 {config}")
gateway.serve(gateway.Settings(config=config, data=home / "data", backup=home / "backup", backend="mock",
                               mock_speed=float(os.environ.get("H3_MOCK_SPEED", 10)), port=port, insecure_cookie=True,
                               idle_minutes=float(os.environ.get("H3_IDLE_MINUTES", 10)),
                               manual_gpu=os.environ.get("H3_MANUAL_GPU", "1") == "1"))
