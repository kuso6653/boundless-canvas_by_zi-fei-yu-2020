"""网关和画布共用的小东西。"""
import json
import os
import re
import shutil
from datetime import timedelta, timezone

BEIJING = timezone(timedelta(hours=8))


class Fail(Exception):
    """直接给用户看的错误。"""

    def __init__(self, status, message, retry_after=None):
        super().__init__(message)
        self.status, self.message, self.retry_after = status, message, retry_after


def write_json(path, data):
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False))
        f.flush()
        os.fsync(f.fileno())        # 断电时不留下半截文件
    os.replace(tmp, path)


def file_words(text, limit=16):
    """从文字里取一小段能当文件名的。"""
    return re.sub(r'[\\/:*?"<>|\s\x00-\x1f]+', " ", text).strip(" .")[:limit].strip(" .")


def save_backup(folder, name, source):
    # 只建最后一层：云盘没挂上时上级不存在，应当报错而不是在本地建个假目录
    folder.mkdir(exist_ok=True)
    target = folder / name
    tmp = target.with_suffix(".part")
    shutil.copyfile(source, tmp)
    if tmp.stat().st_size != source.stat().st_size:
        raise OSError("备份大小不一致")
    os.replace(tmp, target)
