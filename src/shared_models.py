"""站点授权与连接。使用现有数据卷密钥，凭据与个人配置分开保存。"""
import json
import uuid

import providers
from basics import Fail, write_json


def allowed(user, category):
    return user.admin or (category == "text" and user.shared_text) or (category == "image" and user.shared_image)


class Shared:
    # 由 Studio.cond 串行保护，与权限变更同一把锁。
    def __init__(self, folder, cipher):
        self.path = folder / "shared-models.json"
        self.cipher = cipher
        self.settings = {}
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf8"))
            self.settings = json.loads(cipher.decrypt(data["data"].encode()))

    def resolve(self, user, ident):
        row = providers.resolve(self.settings, ident)
        if not row or not row["enabled"]:
            raise Fail(409, "共享模型已停用或删除，请重新选择。")
        if not allowed(user, row["category"]):
            raise Fail(403, "请联系管理员开通此类共享模型。")
        return row

    def view(self, user, prefs, personal, editor=False):
        result = providers.view(prefs, editor) if personal else {"models": [], "defaults": {}}
        for row in providers.view(self.settings)["models"]:
            if not self.settings["bindings"][row["id"]]["enabled"] or not allowed(user, row["category"]):
                continue
            result["models"].append({**row, "shared": True, "name": "共享 · " + row["name"]})
        ids = {row["id"] for row in result["models"]}
        for category in ("text", "image"):
            selected = prefs.get("defaults", {}).get(category)
            if selected is None:
                selected = self.settings.get("defaults", {}).get(category)
            if selected in ids:
                result["defaults"][category] = selected
            else:
                result["defaults"].pop(category, None)
        return result if personal or result["models"] else None

    def admin(self):
        result = providers.view(self.settings, True)
        for row in result["models"]:
            row["enabled"] = self.settings["bindings"][row["id"]]["enabled"]
        return result

    def prepare(self, body, discovery=False):
        if body.get("category") not in ("text", "image"):
            raise Fail(400, "请选择文字或图片，视频请在视频接口中配置。")
        row = providers.prepare(self.settings, body, discovery)
        if not body.get("id"):
            row["id"] = "shared-" + uuid.uuid4().hex
        else:
            row["enabled"] = self.settings["bindings"][row["id"]]["enabled"]
        return row

    def change(self, body, action):
        if action == "save":
            row = self.prepare(body)
        else:
            ident = body.get("id")
            row = providers.resolve(self.settings, ident) if isinstance(ident, str) else None
            if not row or body.get("revision") != row["revision"]:
                raise Fail(409, "配置已变更，请刷新页面。")
            if action == "toggle":
                row.update(enabled=not row["enabled"], revision=uuid.uuid4().hex)
                action = "save"
            elif action not in ("delete", "default") or (action == "default" and not row["enabled"]):
                raise Fail(400, "不支持此操作。")
        settings = providers.change(self.settings, row, action)
        if not row["enabled"] and settings["defaults"].get(row["category"]) == row["id"]:
            settings["defaults"].pop(row["category"])
        data = self.cipher.encrypt(json.dumps(settings).encode()).decode()
        write_json(self.path, {"data": data})
        self.settings = settings
        return self.admin()
