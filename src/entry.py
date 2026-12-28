"""容器入口：把数据目录交给普通账号，再以它的身份运行网站。

旧版本以 root 运行，数据卷里的文件归 root，这里启动时改一次归属。改不了、或普通账号读不到
配置文件时，继续用原来的身份运行并写明原因，不让升级把站点弄挂。
"""
import os
import sys
from pathlib import Path

UID = 10001


def hand_over(folder):
    folder.mkdir(parents=True, exist_ok=True)
    for path in (folder, *folder.rglob("*")):
        if path.lstat().st_uid != UID:
            os.lchown(path, UID, UID)


def blocked(env):
    """换成普通账号后还缺什么。返回空字符串表示可以切换。"""
    os.setegid(UID)
    os.seteuid(UID)
    try:
        def can(path, mode):
            return os.access(path, mode, effective_ids=True)

        if not can(env["H3_CONFIG"], os.R_OK):
            return f"读不到配置文件 {env['H3_CONFIG']}"
        backup = env.get("H3_BACKUP")
        if backup:      # 备份目录可能是挂载的云盘，只检查，不改归属
            target = Path(backup) if Path(backup).exists() else Path(backup).parent
            if target.exists() and not can(target, os.W_OK | os.X_OK):
                return f"写不进备份目录 {backup}"
        return ""
    finally:
        os.seteuid(0)
        os.setegid(0)


def drop(env=os.environ):
    if os.getuid() != 0:
        return
    try:
        os.setgroups([])
        for key in ("H3_DATA", "H3_OUTPUT"):
            if env.get(key):
                hand_over(Path(env[key]))
        reason = blocked(env)
    except OSError as e:
        reason = str(e)
    if reason:
        print(f"继续以 root 运行：{reason}。让账号 {UID} 有权限后重启，即可改用普通账号。", file=sys.stderr, flush=True)
        return
    os.setgid(UID)
    os.setuid(UID)


if __name__ == "__main__":
    drop()
    os.execv(sys.executable, [sys.executable, str(Path(__file__).with_name("gateway.py"))])
