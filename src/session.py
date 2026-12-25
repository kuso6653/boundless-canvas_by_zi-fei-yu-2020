"""显卡开关：管理员点按钮抢显卡，抢到后一直开着，点「关闭显卡」就做完手上那条再关。

状态：off 没开，grabbing 正在抢，open 开着，closing 正在关。只存在内存里，服务重启后一律是 off。

后端要有：prepare(on_phase, stop) 开机到能用，返回 True，被 stop() 叫停返回 False；
ready 显卡是否还在（每 0.3 秒问一次，不能联网）；release() 关显卡，返回 False 表示还在忙，抛异常表示没确认关掉。
"""
import json
import logging
import threading
import time
import urllib.error
import urllib.request

from basics import Fail

log = logging.getLogger("h3")


class GpuLost(RuntimeError):
    user_message = "显卡中途被收回了，这条没做完。下次开机后点重试就行。"


class Bark:
    """推送到手机。地址等于密钥，任何日志和报错里都不能出现。"""

    def __init__(self, address="", site=""):
        self._address, self.site = address.strip().rstrip("/"), site
        if self._address and not self._address.startswith(("https://", "http://")):
            log.error("H3_BARK_URL 的格式不对，应以 https:// 开头，推送已停用")
            self._address = ""

    def __call__(self, title, body):
        if self._address:
            threading.Thread(target=self._send, args=(title, body), daemon=True, name="h3-bark").start()

    def _send(self, title, body):
        note = {"title": title, "body": body, "group": "让图动起来", "level": "timeSensitive"}
        if self.site:
            note["url"] = self.site
        try:
            request = urllib.request.Request(self._address, json.dumps(note, ensure_ascii=False).encode(),
                                             {"Content-Type": "application/json; charset=utf-8"})
            with urllib.request.urlopen(request, timeout=10):
                log.info("已推送：%s", title)
        except urllib.error.HTTPError as e:
            log.warning("推送失败：HTTP %d", e.code)
        except Exception as e:      # 有些异常的文字里带着完整地址，只记类型
            log.warning("推送失败：%s", type(e).__name__)


class Session:
    HOURS = (0, 1, 3, 6)        # 最多抢多久，0 是抢到为止
    RETRY = 15                  # 没确认关掉时，隔几秒再试
    TICK = 0.3

    def __init__(self, studio, push):
        self.studio, self.backend, self.cond = studio, studio.backend, studio.cond
        self.push = push
        self.mode, self.note, self.trouble = "off", None, False
        self.after = None       # 确认关掉以后要推送的话
        self.phase, self.cancelled, self.timed_out = None, False, False
        self.since = self.limit = self.got = self.retry_at = 0      # got：拿到显卡、开始扣单元的时刻

    def run(self):
        threading.Thread(target=self._loop, daemon=True, name="h3-session").start()

    # --- 管理员的三个按钮 ---

    def start(self, hours):
        if hours not in self.HOURS or isinstance(hours, bool):
            raise Fail(400, "请选最多抢几小时。")
        with self.cond:
            if self.mode == "open":
                raise Fail(409, "显卡已经开着了。")
            if self.mode == "closing" or self.cancelled:
                raise Fail(409, "上一次还没停好，稍等一会儿再抢。")
            if self.mode == "grabbing":     # 连点两下
                return
            if not self.studio.online:
                raise Fail(503, getattr(self.backend, "offline_reason", None) or "生成服务还没准备好，请稍后再试。")
            self.mode, self.note, self.phase, self.got = "grabbing", None, "waiting_gpu", 0
            self.timed_out, self.since, self.limit = False, time.monotonic(), hours * 3600
        log.info("开始抢显卡，%s", f"最多 {hours} 小时" if hours else "抢到为止")
        threading.Thread(target=self._grab, daemon=True, name="h3-grab").start()

    def cancel(self):
        with self.cond:
            if self.mode == "open":
                raise Fail(409, "已经抢到了。不想用的话，点「关闭显卡」。")
            if self.mode == "grabbing":
                self.cancelled = True

    def close(self):
        with self.cond:
            if self.mode == "grabbing":
                raise Fail(409, "还没抢到。不想抢了的话，点「取消」。")
            if self.mode == "open":
                self._close("管理员点了关闭")

    # --- 抢 ---

    def _on_phase(self, key):
        with self.cond:
            if key == "booting" and self.phase != key:
                self.got = time.monotonic()
            self.phase = key

    def _give_up(self):
        """后端隔一会儿问一次。拿到显卡、正在开机时，不再因为超时放弃。"""
        if self.limit and self.phase != "booting" and time.monotonic() - self.since > self.limit:
            self.timed_out = True
        return self.cancelled or self.timed_out or self.studio.stopping

    def _grab(self):
        ok = error = None
        try:
            ok = self.backend.prepare(self._on_phase, self._give_up)
        except Exception as e:
            log.exception("开显卡失败")
            error = getattr(e, "user_message", None) or "开显卡时出错了，这次没开成，可以再抢一次。"
        with self.cond:
            if self.studio.stopping:
                return
            if ok and not self.cancelled:
                self.mode, self.got = "open", self.got or time.monotonic()
                self.cond.notify_all()
                log.info("显卡能用了")
                waiting = len(self.studio.queue)
                self.push("可以玩了", "显卡开好了，" + (f"排队的 {waiting} 条先开始做。" if waiting else "")
                                  + "玩完记得点「关闭显卡」，不关会一直扣单元。")
                return
            if not self.cancelled:
                self.note = error or (f"抢了 {self.limit // 3600} 小时没抢到显卡，已经停了。" if self.timed_out else
                                      "这次没有抢到显卡，可以再抢一次。")
                self.push("没抢到显卡" if not error else "显卡没开成", self.note)
            self._close("没有开成")      # 没拿到也走一遍关机，确认没有显卡留着

    # --- 开着和关掉 ---

    def _close(self, why):
        log.info("准备关显卡：%s", why)
        self.mode, self.retry_at = "closing", 0

    def present(self):
        try:
            return bool(self.backend.ready)
        except Exception as e:
            log.warning("查不到显卡还在不在：%s", type(e).__name__)
            return True

    def usable(self):
        """现在能不能开始做新的一条。"""
        return self.mode == "open" and self.present() and not getattr(self.backend, "offline_reason", None)

    def _loop(self):
        while not self.studio.stopping:
            try:
                self._tick()
            except Exception:
                log.exception("显卡开关线程出错，继续运行")
            time.sleep(self.TICK)

    def _tick(self):
        if self.mode == "open":
            here = self.present()
            with self.cond:
                if self.mode != "open":
                    return
                if not here:
                    reason = getattr(self.backend, "offline_reason", None)
                    if reason and "额度" in reason:     # 后端到每日上限自己关的，确认关掉再说
                        self.after = ("今天额度用完，显卡已关", reason)
                        return self._close("今天的额度用完")
                    self.note = reason or "显卡中途被 Colab 收回了，要玩的话再抢一次。"
                    self.push("显卡没了", self.note)
                    self._close("显卡被收回")
        elif self.mode == "closing":
            if self.studio.running or time.monotonic() < self.retry_at:
                return
            try:
                done = self.backend.release()
            except Exception as e:
                log.error("显卡没有确认关掉，%d 秒后再试：%s", self.RETRY, type(e).__name__)
                self.trouble, self.retry_at = True, time.monotonic() + self.RETRY
                return
            if done is False:           # 还在忙
                self.retry_at = time.monotonic() + min(2, self.RETRY)
                return
            with self.cond:
                self.mode, self.trouble, self.cancelled, self.phase = "off", False, False, None
                self.backend.warm = False
                after, self.after = self.after, None
            log.info("显卡已关")
            if after:
                self.push(*after)

    # --- 给网页 ---

    def hold(self):
        """排队的在等什么：off 等下次开机，grabbing 等抢到，None 正常排队。"""
        if self.mode == "grabbing" and not self.cancelled:
            return "grabbing"
        return None if self.mode == "open" else "off"

    def view(self, admin):
        now, out = time.monotonic(), {"state": self.mode}
        if self.mode == "grabbing":
            out.update(stopping=self.cancelled, phase=self.phase, waited_s=round(now - self.since), limit_s=self.limit)
        elif self.mode == "closing":
            out["busy"] = bool(self.studio.running)
        if admin:
            out.update(hours=self.HOURS, note=self.note, trouble=self.trouble)
            if self.mode == "open":
                out["on_s"] = round(now - self.got)
        return out
