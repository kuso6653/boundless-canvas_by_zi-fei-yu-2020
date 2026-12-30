"""「我的配置」：个人供应商、模型和默认选择。"""
from fastapi import Depends, Request

import personal
import providers
import suppliers
from basics import Fail
from httpkit import read_body


def register(app, ctx):
    studio = ctx.studio

    def ensure_idle(user):
        if any(j.owner == user.name and j.channel == "personal" and j.status == "running"
               for j in studio.jobs.values()):
            raise Fail(409, "个人接口还有任务在制作，完成后再修改或删除。")

    def model_settings(user):
        user = studio.latest_user(user)
        studio.require_personal(user)
        return studio.personal.read(user)

    @app.get("/api/my-config/state")
    def config_state(request: Request, user=Depends(ctx.current)):
        with studio.cond:
            user = studio.latest_user(user)
            live = ctx.live_state(request, user, summary=True)
            live["models"] = studio.model_view(user, editor=True)
            return live

    @app.post("/api/my-config/suppliers/discover")
    async def discover(request: Request, user=Depends(ctx.writer)):
        body = await read_body(request, 8192)
        with studio.cond:
            account = providers.discovery_account(suppliers.workspace(model_settings(user)), body)
        return await ctx.slots.run(user, providers.discover, account, studio.personal_http)

    @app.post("/api/my-config/suppliers/{action}")
    async def change_supplier(action: str, request: Request, user=Depends(ctx.writer)):
        if action not in ("save", "delete"):
            raise Fail(400, "不支持的供应商操作。")
        body = await read_body(request, 8192)
        with studio.cond:
            settings = suppliers.workspace(model_settings(user))
            ident, changes = suppliers.update(settings, body, action == "delete")
            if any(j.owner == user.name and j.status == "running"
                   and j.channel in settings["bindings"]
                   and changes["bindings"].get(j.channel) != settings["bindings"][j.channel]
                   for j in studio.jobs.values()):
                raise Fail(409, "此供应商有视频正在生成，请稍后修改连接。")
            suppliers.persist(studio.personal, user, settings, changes)
        return {"id": ident}

    @app.get("/api/my-config/connections")
    def connections(user=Depends(ctx.current)):
        with studio.cond:
            user = studio.latest_user(user)
            result = studio.model_view(user, editor=True)
            if result is None:
                studio.require_personal(user)
            return result

    @app.post("/api/my-config/catalog")
    async def catalog(request: Request, user=Depends(ctx.writer)):
        body = await read_body(request, 8192)
        with studio.cond:
            row = providers.prepare(suppliers.workspace(model_settings(user)), body, discovery=True)
        found = await ctx.slots.run(user, providers.catalog, row, studio.personal_http)
        return {"models": list(found)[:2000]}

    @app.post("/api/my-config/connections/{action}")
    async def change_connection(action: str, request: Request, user=Depends(ctx.writer)):
        body = await read_body(request, 8192)
        if action not in ("save", "delete", "default") or not isinstance(body.get("id", ""), str):
            raise Fail(400, "请检查配置操作。")
        with studio.cond:
            if action == "default" and body.get("id", "").startswith("shared-"):
                row = studio.content_model(user, body["id"])
                if row["revision"] != body.get("revision"):
                    raise Fail(409, "共享模型已变更，请刷新。")
                defaults = dict(studio.personal.read(user).get("defaults", {}))
                defaults[row["category"]] = row["id"]
                studio.personal.update(user, defaults=defaults)
                return {"ok": True}
            original = model_settings(user)
            managed = "supplier_id" in body or body.get("id") == "personal"
            settings = suppliers.workspace(original) if managed else original
            if action == "save":
                row = providers.prepare(settings, body)
            else:
                row = providers.resolve(settings, body.get("id"))
                if not row or row["revision"] != body.get("revision"):
                    raise Fail(409, "配置已变更，请刷新页面。")
        if action == "save" and row["category"] == "video":
            await ctx.slots.run(user, providers.video_capabilities, row, studio.personal_http)
        with studio.cond:
            if model_settings(user) != original:
                raise Fail(409, "配置已变更，请刷新页面。")
            if action != "default" and any(j.owner == user.name and j.channel == row["id"]
                    and j.status == "running" for j in studio.jobs.values()):
                raise Fail(409, "该模型有进行中的视频，请先切换默认模型，等任务结束后再编辑或删除。")
            changes = providers.change(settings, row, action)
            if managed:
                suppliers.persist(studio.personal, user, settings, changes)
            else:
                studio.personal.update(user, **changes)
        return {"ok": True}

    # --- 单一视频网关（旧版接口，保留兼容） ---

    @app.get("/api/my-config")
    def personal_config(user=Depends(ctx.current)):
        with studio.cond:
            studio.require_personal(user)
            return personal.editor(studio.personal.read(user).get("channel"))

    @app.post("/api/my-config/default")
    async def personal_default(request: Request, user=Depends(ctx.writer)):
        channel = (await read_body(request)).get("channel")
        with studio.cond:
            user = studio.latest_user(user)
            if not isinstance(channel, str) or not channel or not studio._channel(user, channel):
                raise Fail(400, "请选择已开放的出片方式。")
            studio.personal.update(user, default=channel)
        return {"default_channel": channel}

    @app.post("/api/my-config/models")
    async def personal_models(request: Request, user=Depends(ctx.writer)):
        body = await read_body(request)
        studio.require_personal(user)
        url = personal.clean_url(body.get("base_url"))
        return {"models": await ctx.slots.run(user, personal.choices, url, studio.personal_http)}

    async def verify_personal(request, user, save):
        body = await read_body(request, 8192)
        with studio.cond:
            user = studio.latest_user(user)
            studio.require_personal(user)
            if save:
                ensure_idle(user)
            old = studio.personal.read(user).get("channel")
            row = personal.candidate(body, old)
        result = await ctx.slots.run(user, personal.verify, row, studio.personal_http)
        if not save:
            return result
        if not result["ok"]:
            raise Fail(400, result["detail"])
        with studio.cond:
            user = studio.latest_user(user)
            studio.require_personal(user)
            ensure_idle(user)
            if studio.personal.read(user).get("channel") != old:
                raise Fail(409, "配置已在其他页面更新，请刷新。")
            row["checked"] = result
            studio.personal.update(user, channel=row, default="personal")
        return personal.editor(row)

    @app.post("/api/my-config/test")
    async def personal_test(request: Request, user=Depends(ctx.writer)):
        return await verify_personal(request, user, False)

    @app.post("/api/my-config")
    async def personal_save(request: Request, user=Depends(ctx.writer)):
        return await verify_personal(request, user, True)

    @app.post("/api/my-config/delete")
    def personal_delete(user=Depends(ctx.writer)):
        with studio.cond:
            user = studio.latest_user(user)
            studio.require_personal(user)
            ensure_idle(user)
            default = studio.personal.read(user).get("default")
            studio.personal.update(user, channel=None, default=None if default == "personal" else default)
        return {"ok": True}
