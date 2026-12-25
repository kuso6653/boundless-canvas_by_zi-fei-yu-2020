"use strict";
// 邀请页。链接是 /invite#<token>，token 只放进请求正文，不进标题、地址参数和日志。
const $ = (id) => document.getElementById(id);
const LEDE = $("lede").textContent;
const NAME_MAX = 12;
let token = "";
let turn = 0;               // 换了链接后，旧请求的结果作废

async function ask(what, body) {
  let reply;
  try {
    reply = await fetch(`/api/invite/${what}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": "invite" },
      body: JSON.stringify(body),
    });
  } catch {
    return { status: 0, error: "网络好像断了，连上后再试一次。" };
  }
  const data = await reply.json().catch(() => null);
  if (reply.ok && data) return { status: 200, ...data };
  return { status: reply.ok ? 500 : reply.status, error: data?.error || "服务没有正常回应，请稍后再试。" };
}

// ---------- 画面 ----------

function head(text) {      // 只在逗号后面换行
  $("title").replaceChildren(...text.match(/[^，]+，?/g).map((part) => Object.assign(document.createElement("span"), { textContent: part })));
}

function show(which, title, lede) {     // which：join、done、other
  for (const id of ["join", "done", "other"]) $(id).hidden = id !== which;
  $("back").hidden = which !== "join";
  head(title);
  $("lede").textContent = lede;
}

function offer({ title, lede, retry, inside }) {
  show("other", title, lede);
  $("again").hidden = !retry;
  $("inside").hidden = !inside;
  $("inside").textContent = inside || "";
  $("inside").className = retry ? "calm" : "main";
}

function refuse({ status, error }) {
  const title = { 0: "连不上网络", 404: "打不开这份邀请", 410: "这份邀请结束了", 429: "试得太多次了" }[status] || "暂时打不开";
  offer({ title, lede: error, retry: ![404, 410].includes(status), inside: "加入过了，直接进去" });
}

const welcome = (name) => offer({ title: `${name}，你已经登录了`, lede: "不用再填昵称，直接进去就行。", inside: "进去" });

function complain(text) {
  $("problem").textContent = text;
  $("problem").hidden = !text;
  $("name").ariaInvalid = String(!!text);
}

function terms({ left, expires, daily }) {
  const d = new Date(expires * 1000);
  const clock = d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
  $("terms").textContent = `还能加入 ${left} 人，${d.getMonth() + 1} 月 ${d.getDate()} 日 ${clock} 前有效。`;
  if (daily) $("daily").textContent = `每天最多做 ${daily} 条`;
}

// ---------- 看邀请 ----------

async function look() {
  const mine = ++turn;
  token = location.hash.slice(1);
  if (!token) {
    return offer({ title: "链接不完整", lede: "请让邀请你的人把整条链接再发一次，复制时别漏掉后半截。", inside: "加入过了，直接进去" });
  }
  show("join", "朋友邀请你，让一张图动起来", LEDE);
  complain("");
  $("enter").disabled = true;
  $("enter").textContent = "正在看邀请";
  const got = await ask("look", { token });
  if (mine !== turn) return;
  if (got.status !== 200) return refuse(got);
  if (got.daily) terms(got);
  if (got.me) return welcome(got.me);
  terms(got);
  head(`${got.host}邀请你，让一张图动起来`);
  $("enter").disabled = false;
  $("enter").textContent = "进去";
  if (matchMedia("(hover: hover) and (pointer: fine)").matches) $("name").focus({ preventScroll: true });
}

// ---------- 加入 ----------

$("join").addEventListener("submit", async (event) => {
  event.preventDefault();
  if ($("enter").disabled) return;
  const name = $("name").value.trim();
  const stop = (text) => { complain(text); $("name").focus(); };
  if (!name) return stop("先填一个昵称。");
  if ([...name].length > NAME_MAX) return stop(`昵称最多 ${NAME_MAX} 个字。`);
  complain("");
  const mine = ++turn;
  $("enter").disabled = true;
  $("enter").textContent = "正在进去";
  const got = await ask("accept", { token, name });
  if (mine !== turn) return;
  if (got.status === 200) return joined(got);
  if (got.status === 404 || got.status === 410) { refuse(got); return $("title").focus(); }
  $("enter").disabled = false;
  $("enter").textContent = "进去";
  stop(got.error);
  if (got.status === 409) {     // 也可能是上一次其实成功了，只是没收到回信
    const now = await ask("look", { token });
    if (mine === turn && now.me) { welcome(now.me); $("title").focus(); }
  }
});

function joined({ name, code }) {
  history.replaceState(null, "", location.pathname);
  token = "";
  $("code").textContent = code;
  show("done", `${name}，欢迎`, "换手机或电脑登录时，要用下面这个口令。它只显示这一次，请先存好。");
  $("title").focus();
  scrollTo(0, 0);
}

// ---------- 复制口令 ----------

function pick() {
  const range = document.createRange();
  range.selectNodeContents($("code"));
  getSelection().removeAllRanges();
  getSelection().addRange(range);
}

$("copy").addEventListener("click", async () => {
  let ok = false;
  try {
    await navigator.clipboard.writeText($("code").textContent);
    ok = true;
  } catch {             // 微信里常常没有这个接口，退回老办法
    pick();
    try { ok = document.execCommand("copy"); } catch { /* 下面请用户自己长按 */ }
  }
  if (!ok) pick();
  $("copied").textContent = ok ? "复制好了。可以粘到微信的「文件传输助手」里存着。" : "这里不能自动复制，请长按口令，选「复制」。";
  if (ok) {
    $("copy").textContent = "已复制";
    $("copy").className = "calm";
    $("go").className = "main";
  }
});
$("code").addEventListener("click", pick);

// ---------- 其他 ----------

$("again").addEventListener("click", look);
$("up").addEventListener("click", () => {
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  $("name").focus({ preventScroll: true });
  scrollTo({ top: 0, behavior: calm ? "auto" : "smooth" });
});
$("hold").addEventListener("click", () => {
  const still = $("stage").parentElement.classList.toggle("still");
  $("hold").ariaLabel = $("hold").title = still ? "播放示意动画" : "暂停示意动画";
});
addEventListener("hashchange", look);
look();
