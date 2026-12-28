"""网页和健康检查。首屏数据直接写进页面。"""
import re

from fastapi import Request
from fastapi.responses import RedirectResponse

from httpkit import web_page


def register(app, ctx):
    studio, boards = ctx.studio, ctx.boards

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/")
    def home(request: Request):
        user = ctx.viewer(request)
        if not user:
            return RedirectResponse("/login", 303)
        number = request.query_params.get("page", "")
        page = int(number) if re.fullmatch(r"[1-9][0-9]{0,7}", number) else 1
        return web_page("index.html", ctx.live_state(request, user, page=page))

    @app.get("/board")
    def board_page(request: Request):
        user = ctx.viewer(request)
        if not user:
            return RedirectResponse("/login", 303)
        live = ctx.live_state(request, user, summary=True)
        with boards.lock:
            listing = boards.listing(user)
            live["first_board"] = boards.full(listing[0]["id"], user) if listing else None
        return web_page("board.html", live)

    @app.get("/my-config")
    def my_config_page(request: Request):
        user = ctx.viewer(request)
        if not user:
            return RedirectResponse("/login", 303)
        with studio.cond:
            live = ctx.live_state(request, user, summary=True)
            live["models"] = studio.model_view(user, editor=True)
        return web_page("my-config.html", live)

    @app.get("/usage")
    @app.get("/admin/models")
    def model_page(request: Request):
        user = ctx.viewer(request)
        if not user:
            return RedirectResponse("/login", 303)
        if request.url.path == "/admin/models" and not user.admin:
            return RedirectResponse("/", 303)
        return web_page("usage.html", {"me": ctx.identity(request, user)})

    @app.get("/admin/users")
    @app.get("/admin")
    def admin_page(request: Request):
        user = ctx.viewer(request)
        if not user:
            return RedirectResponse("/login", 303)
        if not user.admin:
            return RedirectResponse("/", 303)
        if request.url.path.endswith("/users"):
            return web_page("users.html", {"me": ctx.identity(request, user), "directory": ctx.directory()})
        live = ctx.live_state(request, user, summary=True)
        live["directory"] = ctx.directory()
        with studio.cond:
            live["admin_directory"] = studio.shared_models.listing()
        live["tasks"] = studio.listing(user)
        return web_page("admin.html", live)
