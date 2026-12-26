"use strict";
// 单张页和画布页共用。
const $ = (id) => document.getElementById(id);
const TYPES = ["image/jpeg", "image/png", "image/webp"];
const MAX_SIDE = 2688;      // 和网关存底图的尺寸一致，再大也用不上

let state = null;           // 最近一次 /api/state
let stateAt = 0;            // 收到它的时刻，用来在两次轮询之间走秒
let tier = "standard";
let secs = 5;               // 视频多长
let engine = "";            // 空着走显卡，否则是接口编号
let enginePicked = false;   // 自己选过出片方式，就不再替他选

// ---------- 小工具 ----------

function el(tag, props = {}, ...kids) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...kids);
  return node;
}

const iconSheet = document.querySelector('use[href^="/static/icons.svg"]')?.getAttribute("href").split("#")[0] || "/static/icons.svg";

function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  const use = document.createElementNS(ns, "use");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", `${iconSheet}#${name}`);
  svg.append(use);
  return svg;
}

const swapIcon = (node, name) => node.querySelector("use").setAttribute("href", `${iconSheet}#${name}`);
const calmly = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

function span(seconds, exact) {
  let s = Math.max(1, Math.round(seconds));
  if (!exact) s = s < 60 ? Math.ceil(s / 5) * 5 : Math.round(s / 10) * 10;
  if (s < 60) return `${s} 秒`;
  if (s >= 600) return `${Math.round(s / 60)} 分钟`;
  return s % 60 ? `${Math.floor(s / 60)} 分 ${s % 60} 秒` : `${s / 60} 分钟`;
}

function clock(ms) {
  return new Date(ms).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
}

function day(ms) {
  const d = new Date(ms);
  const today = d.toDateString() === new Date().toDateString();
  return (today ? "今天 " : `${d.getMonth() + 1} 月 ${d.getDate()} 日 `) + clock(ms);
}

// 点第一下先问一句，4 秒内再点一下才算数。返回真就是可以做了；连点两下不算确认
function tally(box, note) {      // 快到上限才报字数；超了就说超多少，不偷偷截掉
  const max = state?.limits.prompt || 5000, n = [...box.value.trim()].length;
  box.classList.toggle("tall", n > 100);
  note.hidden = n < max * 0.8;
  note.classList.toggle("much", n > max);
  note.textContent = n > max ? `超了 ${n - max} 字，最多 ${max} 字，删掉一些再提交` : `已写 ${n} 字，最多 ${max} 字`;
  return n <= max;
}

function sure(node, ask) {
  if (node.disarm) {
    if (performance.now() - node.armedAt < 350) return false;
    node.disarm();
    return true;
  }
  const kids = [...node.childNodes], { ariaLabel, title } = node;
  node.disarm = () => {
    clearTimeout(timer);
    node.disarm = null;
    node.classList.remove("armed");
    node.replaceChildren(...kids);
    Object.assign(node, { ariaLabel, title });
  };
  const timer = setTimeout(() => node.disarm?.(), 4000);
  node.armedAt = performance.now();
  node.classList.add("armed");
  node.replaceChildren(ask);
  Object.assign(node, { ariaLabel: null, title: "" });
  return false;
}

const left = (seconds) => seconds - (performance.now() - stateAt) / 1000;
const active = (job) => job.status === "queued" || job.status === "running";
function initialState() {
  const node = $("initial");
  if (!node) return null;
  node.remove();
  return JSON.parse(node.textContent);
}
const media = (job, kind) => `/api/jobs/${job.id}/${kind}`;

// ---------- 和网关通信 ----------

function send(path, body, onProgress) {    // body 是表单，或会转成 JSON 的普通对象
  // 用 XHR 是为了拿上传进度
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("POST", path);
    x.setRequestHeader("X-CSRF-Token", state.me.csrf);
    x.timeout = 95000;
    x.responseType = "json";
    if (onProgress) x.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    x.onload = () => {
      if (x.status === 401) return location.replace("/login");
      if (x.status < 300) return resolve(x.response || {});
      reject(new Error((x.response && x.response.error) || "服务没有正常回应，请稍后重试。"));
    };
    x.onerror = () => reject(new Error("连不上服务，请检查网络后重试。"));
    x.ontimeout = () => reject(new Error("上传太慢，超时了，请换小一点的图。"));
    if (body && !(body instanceof FormData)) {
      x.setRequestHeader("Content-Type", "application/json");
      body = JSON.stringify(body);
    }
    x.send(body || null);
  });
}

// ---------- 图片 ----------

function shapeFor(ratio, id = tier) {
  // 和 h3core.pick_canvas 相同：选裁得最少的画布
  const t = state && state.tiers.find((x) => x.id === id);
  if (!t) return null;
  const off = (s) => Math.abs(Math.log(s.width / s.height) - Math.log(ratio));
  return t.shapes.reduce((a, b) => (off(b) < off(a) ? b : a));
}

const timeFor = (ratio, id = tier, s = secs, refs = 0) => { const f = shapeFor(ratio, id); return (refs ? f.ref_times : f.times)?.[s] ?? f.seconds; };      // 这样做一条要多久

const lengths = () => {
  const c = channelList().find((x) => x.id === engine);
  if (c && c.kind === "gateway" && c.min_s && c.max_s) {
    const lo = Math.ceil(c.min_s), hi = Math.floor(c.max_s);
    if (hi >= lo) return Array.from({ length: hi - lo + 1 }, (_, i) => lo + i);
  }
  return state?.limits.lengths || [5];
};
const canDo = (s) => (lengths().includes(s) ? s : lengths()[0]);

function lengthRow(onPick) {      // 选视频多长。档位一多就换成下拉，免得一排按钮溢出去
  const list = lengths();
  if (list.length > 3) {
    const pick = el("select", { ariaLabel: "视频时长" }, ...list.map((s) => el("option", { value: s, textContent: `${s} 秒` })));
    pick.value = String(secs);
    pick.addEventListener("change", () => { secs = +pick.value; onPick(); });
    return el("div", { className: "long-pick" }, pick);
  }
  return el("fieldset", { className: "seg lengths" }, el("legend", { className: "sr", textContent: "视频时长" }), ...list.map((s) => {
    const radio = el("input", { type: "radio", name: "seconds", value: s, checked: s === secs });
    radio.addEventListener("change", () => { secs = s; onPick(); });
    return el("label", {}, radio, `${s} 秒`);
  }));
}

function lengthNote(count = 1) {  // 长的占几条额度，只有限条数的人才用知道
  const each = Math.ceil(secs / (state.limits.seconds || 5));
  return state.today.limit === null || each === 1 ? "" : `${count > 1 ? "每条" : "这条"}算 ${each} 条`;
}

const channelList = () => (state && state.channels) || [];
const usingApi = () => !!engine;
// 交给接口的任务：对方只报个进度，说不出在加载模型还是在画
const API_STEPS = [["preparing", "提交图片和要求"], ["remote", "对方正在做"], ["fetching", "取回成片"]];
const quitAsk = (job) => (job.sent ? "对方仍会扣费，取消？" : "确定取消？");
function ratioValue(text) {
  const [a, b] = String(text).split(":").map(Number);
  return a > 0 && b > 0 ? a / b : 1;
}
function linesOf(text) {
  const t = String(text).toLowerCase();
  return t === "2k" ? 1440 : t === "4k" ? 2160 : parseInt(t, 10) || 0;
}
let pictureSize = "";

function sizeList() {
  const c = channelList().find((x) => x.id === engine);
  return c?.kind === "gateway" && c.resolutions?.length ? c.resolutions : [];
}
function pickedSize() {
  const list = sizeList();
  if (!list.length) return "";
  if (list.includes(pictureSize)) return pictureSize;
  return list.includes("768p") ? "768p" : list[0];
}
function sizeRow(onPick) {
  const list = sizeList();
  if (list.length < 2) return null;
  pictureSize = pickedSize();
  return el("fieldset", { className: "seg lengths" }, el("legend", { className: "sr", textContent: "分辨率" }), ...list.map((s) => {
    const radio = el("input", { type: "radio", name: "resolution", value: s, checked: s === pictureSize });
    radio.addEventListener("change", () => { pictureSize = s; onPick(); });
    return el("label", {}, radio, s);
  }));
}
function appendSize(form) {
  const s = pickedSize();
  if (s) form.append("resolution", s);
}
function outputLook(ratio = 16 / 9) {
  const c = channelList().find((x) => x.id === engine);
  if (!c || c.kind !== "gateway") return "";
  const ratios = c.ratios?.length ? c.ratios : ["16:9", "9:16", "1:1"];
  // 网关收到的是先裁到画布尺寸的首帧，和服务端 gateway_plan 使用同一比例。
  const frame = shapeFor(ratio);
  const shape = frame ? frame.width / frame.height : ratio || 16 / 9;
  const ratioPick = ratios.reduce((a, b) => Math.abs(Math.log(ratioValue(b)) - Math.log(shape)) < Math.abs(Math.log(ratioValue(a)) - Math.log(shape)) ? b : a);
  const size = pickedSize();
  return size ? `${ratioPick} · ${size}` : ratioPick;
}
function billNote(ratio) {
  if (!usingApi()) return "";
  const c = channelList().find((x) => x.id === engine);
  const size = pickedSize();
  const rate = size && c?.prices ? c.prices[size] : null;
  const cost = rate != null ? `预估 $${(rate * secs).toFixed(2)}` : "";
  const parts = [c?.name, c?.model !== c?.name && c?.model, c?.id === "personal" ? "个人账户付费" : "共享接口", outputLook(ratio), cost, "直接提交，不排队"].filter(Boolean);
  return parts.join("，");
}

function validEngine(id) {
  return id === "" ? state.use_gpu : channelList().some((c) => c.id === id);
}

function defaultEngine() {
  if (state.needs_choice) return null;
  if (state.default_channel != null) return validEngine(state.default_channel) ? state.default_channel : null;
  if (state.use_gpu && state.online) return "";
  return channelList()[0]?.id ?? (state.use_gpu ? "" : null);
}

let lastDefault;
function syncEngine() {
  if (!state) return;
  if (lastDefault !== state.default_channel) enginePicked = false;
  lastDefault = state.default_channel;
  if (!enginePicked) engine = defaultEngine();
  else if (!validEngine(engine)) engine = null;
}

function canSubmit() {
  return validEngine(engine) && (usingApi() || state.online);
}

function routeNotice(node, lost) {
  syncEngine();
  const missing = state && !validEngine(engine);
  const message = lost ? "连不上服务，正在自动重连。" : !state ? "" :
    missing ? (channelList().length || state.use_gpu ? "原来的出片方式已停用，请重新选择。" : state.offline_reason || "还没有可用的视频接口。") :
    engine ? "" : !state.online ? state.offline_reason || "显卡当前不可用。" : gpuNote();
  node.hidden = !message;
  node.replaceChildren(message || "");
  if (!lost && state && (missing || (!engine && !state.online))) {
    node.append(el("a", { href: "/my-config", textContent: " 前往我的配置" }));
  }
}

function engineOptions(onPick) {
  syncEngine();
  const list = channelList();
  if (engine !== null && list.length + Number(state.use_gpu) < 2) return [];
  const options = [...(state.use_gpu === false ? [] : [{ id: "", name: "显卡" }]), ...list.map((c) => ({ id: c.id, name: c.name }))];
  return options.map((c) => {
    const radio = el("input", { type: "radio", name: "engine", value: c.id, checked: c.id === engine });
    radio.addEventListener("change", () => { engine = c.id; enginePicked = true; onPick(); });
    return el("label", { className: "tier" }, radio, el("strong", { textContent: c.name }));
  });
}

function appendEngine(form, id = engine) {
  if (!validEngine(id)) throw new Error("请先选择可用的出片方式。");
  form.append("channel", id || "gpu");
  if (id === "personal") form.append("revision", channelList().find((c) => c.id === id).revision);
}

function retryOptions(form, job) {
  const id = job.channel || "";
  const target = channelList().find((c) => c.id === id);
  if (!validEngine(id) || (id === "personal" && (!job.mine || job.revision !== target.revision))) {
    throw new Error("原来的出片方式已变更，请重新选择后生成。");
  }
  appendEngine(form, id);
  form.append("seconds", job.seconds);
  if (job.resolution) form.append("resolution", job.resolution);
}

function markAdmin() {
  const show = !!(state && state.me && state.me.admin);
  document.querySelectorAll("[data-admin]").forEach((node) => { node.hidden = !show; });
}

function loadImage(url) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = reject;
    img.src = url;
  });
}

async function slim(file, img, side = MAX_SIDE) {
  // 大图先在浏览器里缩小，省得慢网络上传超时
  const k = side / Math.max(img.naturalWidth, img.naturalHeight);
  if (file.size < 3 * 2 ** 20 && k > 0.5) return file;
  const canvas = el("canvas", {
    width: Math.round(img.naturalWidth * Math.min(1, k)), height: Math.round(img.naturalHeight * Math.min(1, k)),
  });
  const pen = canvas.getContext("2d");
  pen.fillStyle = "#fff";
  pen.fillRect(0, 0, canvas.width, canvas.height);
  pen.drawImage(img, 0, 0, canvas.width, canvas.height);
  const blob = await new Promise((done) => canvas.toBlob(done, "image/jpeg", 0.94));
  return blob || file;
}

async function refsOf(job) {      // 取回那条作品用过的参考图，再做一条时一起交上去
  return Promise.all(Array.from({ length: job.refs || 0 }, async (_, i) => {
    const reply = await fetch(media(job, `ref/${i + 1}`));
    if (!reply.ok) throw new Error("原来的参考图没取到，请重新放。");
    return reply.blob();
  }));
}

// ---------- 显卡开关 ----------

let grabHours = 0;          // 最多抢几小时，0 是抢到为止

function roughly(seconds) {     // 开了多久、抢了多久，精确到分钟就够
  const m = Math.max(1, Math.floor(seconds / 60));
  return m < 60 ? `${m} 分钟` : `${Math.floor(m / 60)} 小时${m % 60 ? ` ${m % 60} 分` : ""}`;
}

function gpuStatus(g) {
  if (g.state === "off") return "显卡已关";
  if (g.state === "open") return g.on_s === undefined ? "显卡开着" : `显卡已开 ${roughly(g.on_s)}，一直在扣单元`;
  if (g.state === "closing") return g.busy ? "正在关闭，先做完手上这条" : "正在关闭";
  if (g.stopping) return "正在停止";
  if (g.phase === "booting") return "抢到了，正在准备";
  return g.waited_s < 60 ? "正在抢显卡" : `正在抢显卡，已经 ${roughly(g.waited_s)}`;
}

function drawGpu(refresh, complain) {
  markAdmin();
  const box = $("gpu");
  if (!box || !state) return;
  const g = state.gpu, boss = state.me.admin;
  box.hidden = !g;
  if (!g) return;
  const key = `${g.state} ${g.stopping} ${boss} ${state.online}`;
  if (box.dataset.key !== key) {      // 状态没变就不重建，免得正在选时长时被打断
    const had = box.contains(document.activeElement);
    box.dataset.key = key;
    box.dataset.state = g.state;
    const press = (text, what, look, sure) => {
      const node = el("button", { type: "button", className: look, textContent: text });
      let armed = 0;
      node.addEventListener("click", async () => {
        if (sure && !armed) {       // 抢一次要很久，误点一下不能就关掉
          node.textContent = sure;
          armed = setTimeout(() => { armed = 0; node.textContent = text; }, 4000);
          return;
        }
        node.disabled = true;
        try { await send(`/api/gpu/${what}`, what === "start" ? { hours: grabHours } : null); await refresh(); } catch (e) { complain(e.message); }
        node.disabled = false;
      });
      return node;
    };
    const parts = [el("p", { role: "status" })];
    if (boss && g.state === "off") {
      const pick = el("select", { ariaLabel: "最多抢多久" }, ...g.hours.map((h) => el("option", { value: h, textContent: h ? `最多抢 ${h} 小时` : "抢到为止" })));
      pick.value = grabHours;
      pick.addEventListener("change", () => { grabHours = Number(pick.value); });
      const go = press("开始抢显卡", "start", "main");
      go.disabled = !state.online;      // 比如今天的额度用完了，上方通知里有原因
      parts.push(pick, go);
    }
    if (boss && g.state === "grabbing" && !g.stopping) parts.push(press("取消", "cancel", "calm"));
    if (boss && g.state === "open") parts.push(press("关闭显卡", "close", "calm", "确定关闭？"));
    box.replaceChildren(...parts);
    if (had) box.querySelector("button")?.focus();
  }
  const line = box.firstChild, text = gpuStatus(g);
  if (line.textContent !== text) line.textContent = text;
  box.title = g.state !== "grabbing" ? "" : g.phase === "booting" ? "已经开始扣单元" : `${g.limit_s ? `最多抢 ${roughly(g.limit_s)}` : "抢到为止"}，抢的时候不扣单元`;
}

function gpuNote() {        // 只有管理员收得到
  const g = state?.gpu;
  if (g?.trouble) return "显卡还没确认关掉，正在继续重试，这期间可能还在扣单元。也可以去 Colab 的「管理会话」里手动关。";
  return g?.note || "";
}

// 排着队但现在不会开始的，说清楚在等什么，不给假的时间
const HOLD = {
  off: { short: "等开机", why: "下次开机会自动开始做" },
  grabbing: { short: "等显卡", why: "正在抢显卡，抢到就自动开始做" },
};

function holdNote() {
  const { hold, count } = state.queue;
  const reason = hold === "grabbing" ? "正在申请显卡" : state.gpu?.state === "closing" ? "显卡正在关闭" : "显卡暂未开启";
  return reason + (count ? `，前面有 ${count} 条` : "") + "，排队后将在显卡就绪时自动生成";
}

// ---------- 创作页和画布共用的生成设置 ----------

function drawOptions(duration, sizes, onPick) {
  secs = canDo(secs);
  const key = lengths().join();
  if (duration.dataset.ids !== key) {
    duration.dataset.ids = key;
    duration.replaceChildren(lengthRow(onPick));
  }
  duration.querySelectorAll("input").forEach((r) => { r.checked = +r.value === secs; });
  const pick = duration.querySelector("select");
  if (pick) pick.value = String(secs);

  const list = sizeList();
  sizes.hidden = list.length < 2;
  if (sizes.dataset.ids !== list.join()) {
    sizes.dataset.ids = list.join();
    sizes.replaceChildren();
    if (!sizes.hidden) sizes.append(el("strong", {}, "分辨率"), sizeRow(onPick));
  }
  sizes.querySelectorAll("input").forEach((r) => { r.checked = r.value === pickedSize(); });
}

const modeNotes = { standard: "画质优先", saver: "性能均衡", fast: "速度优先" };

function drawModes(ratio, refs, copies, onPick, autoFast, lost) {
  const box = $("modes"), api = channelList().find((c) => c.id === engine);
  // 网关直接选分辨率，简单接口仍可通过画布尺寸选择输出画质。
  const simple = api?.kind === "simple";
  const tiers = !api ? state.tiers : state.tiers.filter((t) => simple ? api.tiers.includes(t.id) : t.id === "standard");
  if (!tiers.some((t) => t.id === tier)) tier = tiers[0].id;
  const timed = !api && canSubmit() && !lost && !state.queue.hold;
  box.hidden = !validEngine(engine) || (tiers.length < 2 && !timed);
  const note = $("eased");
  note.hidden = box.hidden || !!api || !autoFast || tier !== "fast";
  if (!note.hidden) note.textContent = `${state.queue.suggest ? "现在" : "刚才"}人多，已选快速模式，画面较小，可切换。`;
  if (box.hidden) return;

  const key = [simple, ...tiers.map((t) => t.id)].join();
  if (box.dataset.ids !== key) {
    box.dataset.ids = key;
    const title = simple ? "输出画质" : "生成模式";
    const heading = el("div", { className: "mode-head" }, el("strong", {}, title),
      el("span", { className: "mode-time", hidden: true }, icon("clock"), el("span", { ariaLive: "polite" })));
    const cards = el("fieldset", { className: "tiers", ariaLabel: title, hidden: tiers.length < 2 });
    for (const t of tiers) {
      const radio = el("input", { type: "radio", name: "tier", value: t.id });
      radio.addEventListener("change", () => onPick(t.id));
      const detail = simple ? (t.id === "fast" ? "小尺寸" : "大尺寸") : modeNotes[t.id];
      cards.append(el("label", { className: "tier", title: simple ? detail : t.note }, radio,
        el("strong", {}, t.label), el("span", {}, detail)));
    }
    box.replaceChildren(heading, cards);
  }
  box.querySelectorAll("input").forEach((r) => { r.checked = r.value === tier; });
  const eta = box.querySelector(".mode-time");
  eta.hidden = !timed;
  if (timed) {
    const text = `${copies > 1 ? "每条" : ""}预计耗时 ${span(timeFor(ratio, tier, secs, refs))}`;
    if (eta.lastChild.textContent !== text) eta.lastChild.textContent = text;
  }
}

function goText() {
  if (!validEngine(engine)) return "生成视频";
  const queue = !usingApi() && state.online && state.queue.hold;
  return `${queue ? "排队" : ""}生成 ${secs} 秒视频`;
}

function generationNote(ratio, copies = 1) {
  const notes = [lengthNote(copies)];
  if (usingApi()) notes.push(billNote(ratio));
  else if (state.online) {
    const { wait_s, count, cold_s, boot, hold, people } = state.queue;
    if (hold) notes.push(holdNote());
    else {
      if (count) notes.push(`前面有 ${count} 条`);
      const wait = Math.max(0, left(wait_s));
      if (wait > 0) notes.push(`排队约 ${span(wait)}`);
      if (cold_s) notes.push(`${boot ? "显卡启动" : "模型加载"}另需约 ${span(cold_s)}`);
      if (copies > 1) notes.push(people ? "多人任务将轮流生成" : "多条视频将依次生成");
    }
  }
  const line = notes.filter(Boolean).join("，");
  return line ? line + "。" : "";
}

// ---------- 播放器 ----------

let loud = false;           // 用户开过声音，后面的作品就带声音放

const validDuration = (n) => Number.isFinite(n) && n > 0;
const clipTime = (s) => `${Number(s.toFixed(2))} 秒`;
const playedPercent = (v) => validDuration(v.duration) ? Math.min(100, v.currentTime / v.duration * 100) : 0;

function player(src, poster, { silent, origin, once, wait } = {}) {
  const video = el("video", { src, poster, loop: !once, playsInline: true, preload: "auto", muted: !loud || !!silent });
  const box = el("div", { className: "player still" }, video);
  const play = el("button", { type: "button" }, icon("play"));
  const mute = el("button", { type: "button" }, icon("mute"));
  const full = el("button", { type: "button", ariaLabel: "全屏", title: "全屏" }, icon("full"));
  const seek = el("input", { type: "range", className: "seek", min: 0, max: 100, step: 0.1, value: 0, ariaLabel: "播放位置" });
  const time = el("time");
  const hear = el("button", { type: "button", className: "hear" }, icon("sound"), "听声音");
  const toggle = () => (video.paused ? video.play().catch(() => {}) : video.pause());
  const sound = (on) => { loud = on; video.muted = !on; };
  const paint = () => {
    const at = playedPercent(video);
    seek.disabled = !validDuration(video.duration);
    seek.value = at;
    seek.style.setProperty("--at", at);
    time.textContent = `${video.currentTime.toFixed(1)} / ${seek.disabled ? "--" : video.duration.toFixed(1)} 秒`;
  };
  const dress = () => {
    box.classList.toggle("still", video.paused);
    swapIcon(play, video.paused ? "play" : "pause");
    play.ariaLabel = play.title = video.paused ? "播放（空格）" : "暂停（空格）";
    swapIcon(mute, video.muted ? "mute" : "sound");
    mute.ariaLabel = mute.title = video.muted ? "打开声音" : "静音";
    hear.hidden = !video.muted || !!silent;
  };
  for (const kind of ["timeupdate", "loadedmetadata", "durationchange", "emptied"]) video.addEventListener(kind, paint);
  for (const kind of ["play", "pause", "volumechange"]) video.addEventListener(kind, dress);
  video.addEventListener("click", toggle);
  play.addEventListener("click", toggle);
  mute.addEventListener("click", () => sound(video.muted));
  hear.addEventListener("click", () => { sound(true); video.currentTime = 0; video.play().catch(() => {}); });
  full.addEventListener("click", () => {
    if (document.fullscreenElement) document.exitFullscreen();
    else if (box.requestFullscreen) box.requestFullscreen().catch(() => {});
    else video.webkitEnterFullscreen?.();       // 苹果手机只能让视频自己全屏
  });
  seek.addEventListener("input", () => {
    if (validDuration(video.duration)) video.currentTime = (seek.value / 100) * video.duration;
  });
  if (origin) box.append(el("figure", { className: "origin" }, el("img", { src: poster, alt: "" }), el("figcaption", { textContent: "原来只是这张照片" })));
  box.append(hear, el("div", { className: "controls" }, play, seek, time, mute, full));
  dress();
  paint();
  if (!calmly() && !wait) video.play().catch(() => { video.muted = true; video.play().catch(() => {}); });
  return box;
}

function previewOnHover(node, holder, src) {    // 悬停一会儿才静音预览，扫过去不加载
  let wait = 0;
  node.addEventListener("pointerenter", (e) => {
    if (e.pointerType !== "mouse" || calmly()) return;
    wait = setTimeout(() => {
      const clip = el("video", { src, muted: true, loop: true, playsInline: true });
      holder.querySelector("img").after(clip);
      clip.play().catch(() => clip.remove());
    }, 200);
  });
  node.addEventListener("pointerleave", () => {
    clearTimeout(wait);
    holder.querySelector("video")?.remove();
  });
}
