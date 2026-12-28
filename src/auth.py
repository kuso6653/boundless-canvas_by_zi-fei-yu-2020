"""登录凭据、会话和失败限次。"""
import base64
import hashlib
import hmac
import ipaddress
import threading
import time
from collections import deque

from basics import Fail
from friends import ITERATIONS, clean_name, password_hash

SESSION_DAYS = 30
_DUMMY_SALT = "00" * 16


class Auth:
    def __init__(self, config, secret):
        self.config, self._secret = config, secret

    def _mac(self, text):
        return hmac.new(self._secret, text.encode(), hashlib.sha256).hexdigest()

    def match_password(self, name, password):
        self.config.refresh()
        users = self.config.users
        user = users.get(name) or users.get(clean_name(name))
        if user and user.password:
            record = user.password
            actual = password_hash(password, record["salt"], record["rounds"])
            ok = hmac.compare_digest(actual, record["hash"])
        else:
            # 配置文件账号和不存在的用户名也做一次同样慢的运算，不让响应时间说出账号在不在
            password_hash(password, _DUMMY_SALT, ITERATIONS)
            ok = user and hmac.compare_digest(hashlib.sha256(password.encode()).digest(), user.credential_hash)
        return user if ok and not user.disabled else None

    def issue(self, user):
        body = f"{base64.urlsafe_b64encode(user.name.encode()).decode()}.{int(time.time()) + SESSION_DAYS * 86400}"
        return f"{body}.{self._mac('password-session:' + body + ':' + user.credential_hash.hex() + user.epoch)}"

    def verify(self, token):
        """签名里含密码摘要，所以停用、删人、换密码都会让旧登录立即失效。"""
        try:
            name64, exp, mac = token.split(".")
            name = base64.urlsafe_b64decode(name64).decode()
            if int(exp) < time.time():
                return None
        except (ValueError, AttributeError):
            return None
        self.config.refresh()
        user = self.config.users.get(name)
        if not user:
            return None
        good = self._mac(f"password-session:{name64}.{exp}:{user.credential_hash.hex()}{user.epoch}")
        if not hmac.compare_digest(good.encode(), mac.encode()) or user.disabled:
            return None
        return user

    def csrf(self, token):
        return self._mac("csrf:" + token)


class LoginGuard:
    """限制尝试次数。

    带账号名时分三层：同一来源猜同一个账号、同一来源总共、全站总共。一个人输错密码只锁住
    「他的来源 + 那个账号」，反向代理没有传访客地址时也不会把所有人一起锁在门外。
    不带账号名（注册）时只看来源和全站。

    来源只认 H3_CLIENT_IP_HEADER 指定的那个请求头，由最外层代理覆盖写入；没指定就用连接地址。
    触发时只挡新登录，已经登录的人不受影响。
    """
    WINDOW = 600

    def __init__(self, header="", *, per_client=6, per_socket=20, total=40, per_name=6):
        self.lock, self._fails, self.header = threading.Lock(), {}, header
        self.per_client, self.per_socket, self.total, self.per_name = per_client, per_socket, total, per_name

    def _keys(self, request, name):
        named = request.headers.get(self.header, "").split(",")[-1].strip() if self.header else ""
        ip = named or (request.client.host if request.client else "")
        try:
            address = ipaddress.ip_address(ip)
            if address.version == 6:    # 一户人家通常拿到整段 /64，换着用也算同一个
                ip = str(ipaddress.ip_network(f"{address}/64", strict=False))
        except ValueError:
            pass
        ip = ip[:64]
        keys = [(ip, self.per_client if named else self.per_socket), ("", self.total)]
        if name:
            keys.append(((ip, name[:64].casefold()), self.per_name))
        return keys

    def wait(self, request, name=""):
        now, worst = time.monotonic(), 0
        for key in [k for k, q in self._fails.items() if now - q[-1] > self.WINDOW]:
            del self._fails[key]
        for key in self._keys(request, name):
            q = self._fails.get(key)
            while q and now - q[0] > self.WINDOW:
                q.popleft()
            if q and len(q) >= key[1]:
                worst = max(worst, self.WINDOW - (now - q[0]))
        return int(worst) + 1 if worst else 0

    def begin(self, request, name=""):
        # 先占一次尝试，防止同一时刻的并发请求全都通过检查。
        with self.lock:
            wait = self.wait(request, name)
            if wait:
                raise Fail(429, f"尝试次数太多，请 {-(-wait // 60)} 分钟后再试。", wait)
            stamp = time.monotonic()
            for key in self._keys(request, name):
                self._fails.setdefault(key, deque()).append(stamp)
            return stamp

    def success(self, request, stamp, name=""):
        with self.lock:
            for key in self._keys(request, name):
                attempts = self._fails.get(key)
                if attempts and stamp in attempts:
                    attempts.remove(stamp)
                    if not attempts:
                        del self._fails[key]
