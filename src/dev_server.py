"""本机预览。首次运行生成随机登录密码，视频调用使用页面中明确配置的接口。"""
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
gateway.serve(gateway.Settings(config=config, data=home / "data", backup=home / "backup",
                               port=port, insecure_cookie=True))
