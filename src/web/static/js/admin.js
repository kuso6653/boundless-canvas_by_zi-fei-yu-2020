"use strict";
// 管理页：概况、视频接口、出片方式、大家的任务。
let timer = 0, misses = 0, channels = null, channelsAt = -Infinity, members = null, membersAt = -Infinity;
let show = "all", owner = "";
const checks = {};          // 这个页面里刚测的，没有就用服务器记着的上一次

function say(text) {        // 哪里出错都显示在最上面这一处
  const node = $("problem");
  node.textContent = text || "";
  node.hidden = !text;
  if (text) node.scrollIntoView({ block: "nearest" });
}

async function read(url) {
  const reply = await fetch(url, { signal: AbortSignal.timeout(15000) });
  if (reply.status === 401) location.replace("/login");
  if (reply.status === 403) location.replace("/");
  if (!reply.ok) throw new Error("没读到内容，请稍后再试。");
  return reply.json();
}

async function poll() {
  clearTimeout(timer);
  try {
    state = initialState() || await read("/api/state?everyone=1");
    stateAt = performance.now();
    misses = 0;
    if (state.admin_channels) {
      channels = state.admin_channels;
      members = state.directory.users.filter((u) => !u.admin);
      channelsAt = membersAt = stateAt;
      drawChannels();
    } else {
      if (!channels || performance.now() - channelsAt > 20000) { await loadChannels(); channelsAt = performance.now(); }
      if (performance.now() - membersAt > 15000) { members = (await read("/api/admin/users")).users.filter((u) => !u.admin); membersAt = performance.now(); }
    }
  } catch { misses++; }
  render();
  clearTimeout(timer);
  timer = setTimeout(poll, document.hidden ? 15000 : 3000);
}

function render() {
  const lost = misses > 1, gpu = state?.use_gpu !== false, personal = state?.access.personal_enabled;
  const note = lost ? "连不上服务，正在重试。" : state && gpu && !state.online ? state.offline_reason || "显卡还没准备好。"
    : state && !gpu && channels && !channels.some((c) => c.enabled) ?
      (personal ? "显卡和共享接口均未开放，用户仍可使用个人接口。" : "普通用户暂无可用的出片方式，请开放显卡、共享接口或个人接口。")
    : state ? gpuNote() : "";
  $("offline").hidden = !note;
  $("offline").textContent = note;
  if (!state) return;
  if (!state.me.admin) return location.replace("/");
  $("me").textContent = state.me.name;
  for (const [id, value] of [["use-gpu", gpu], ["allow-personal", personal]]) {
    const toggle = $(id);
    if (!toggle.dataset.saving) {
      toggle.checked = value;
      toggle.disabled = false;
    }
  }
  $("personal-note").textContent = personal ? "普通用户可在「我的配置」填写自己的地址和密钥，费用由个人承担。" :
    "普通用户只能使用已授权的显卡和共享接口。已保存的个人配置会保留。";
  $("mode-note").textContent = gpu ? "选显卡的任务要排队，选接口的直接开始。"
    : state.gpu ? "显卡正在关闭。关好之前不再接新的显卡任务。"
    : "创作页只走接口，提交后直接开始，不排队。";
  drawGpu(poll, say);
  drawStats();
  drawMembers();
  drawJobs();
}

function repaint(box, facts, make) {      // 内容没变就不动；正等着点第二下确认时也不动
  const key = JSON.stringify(facts);
  if (box.dataset.key === key || box.querySelector(".armed")) return;
  const all = [...box.querySelectorAll("button, a, input")], at = all.indexOf(document.activeElement);
  box.dataset.key = key;
  box.replaceChildren(...make());
  if (at >= 0) box.querySelectorAll("button, a, input")[at]?.focus({ preventScroll: true });
}

function press(text, action, ask) {
  const node = el("button", { type: "button", className: "quiet", textContent: text });
  node.addEventListener("click", async () => {
    if (ask && !sure(node, ask)) return;
    say("");
    node.disabled = true;
    try { await action(node); } catch (e) { say(e.message); }
    node.disabled = false;
  });
  return node;
}

// ---------- 概况 ----------

const jobsNow = () => state.jobs.filter((j) => !j.gone);

function drawStats() {
  const jobs = jobsNow(), midnight = new Date().setHours(0, 0, 0, 0) / 1000;
  const today = jobs.filter((j) => j.created >= midnight), count = (list, status) => list.filter((j) => j.status === status).length;
  const on = (channels || []).filter((c) => c.enabled).length, online = (members || []).filter((f) => !f.disabled && Date.now() / 1000 - (f.seen || 0) < 75).length;
  const many = state.jobs.length >= 60 && today.length === jobs.length ? "起" : "";
  const bals = (channels || []).map((c) => c.balance).filter((v) => v != null);
  const rows = [["正在做", count(jobs, "running"), `${count(jobs, "queued")} 条排队`], ["今天做好", count(today, "done") + many, `共提交 ${today.length} 条`],
    ["今天没做成", count(today, "failed"), ""], ["启用的接口", on, bals.length ? `余额 ${bals[0]}` : `共 ${(channels || []).length} 个`], ["用户在线", online, `共 ${(members || []).length} 人`]];
  repaint($("stats"), rows, () => rows.map(([name, value, more]) => el("div", {}, el("dt", { textContent: name }), el("dd", {}, String(value), el("small", { textContent: more })))));
}

// ---------- 用户 ----------

function drawMembers() {
  if (!members) return;
  const now = Date.now() / 1000, rows = [...members].sort((a, b) => a.disabled - b.disabled || (b.seen || 0) - (a.seen || 0)).slice(0, 6)
    .map((f) => ({ name: f.name, off: f.disabled, on: !f.disabled && now - (f.seen || 0) < 75, note: f.disabled ? "已停用" : `今天 ${f.today}/${f.daily ?? "不限"} 条` }));
  repaint($("member-list"), [rows, members.length], () => (rows.length ? [
    el("ul", {}, ...rows.map((f) => el("li", { className: f.off ? "off" : f.on ? "on" : "" }, el("b", { textContent: f.name }), el("span", { textContent: f.on ? `在线，${f.note}` : f.note })))),
    ...(members.length > rows.length ? [el("p", { className: "fact", textContent: `还有 ${members.length - rows.length} 人` })] : []),
  ] : [el("p", { className: "fact", textContent: "暂无普通用户，可在用户管理中添加。" })]));
}

// ---------- 任务 ----------

const STATUS = { queued: "排队", running: "正在做", done: "做好了", failed: "没做成", cancelled: "已取消" };
const FILTERS = [["all", "全部"], ["active", "进行中"], ["done", "做好了"], ["failed", "没做成"]];
const PHASES = { preparing: "正在提交", remote: "对方正在做", fetching: "正在取回成片" };
const fits = (j, what) => what === "all" || (what === "active" ? active(j) : j.status === what);

function progress(j) {
  if (j.stopping) return "正在取消";
  const rest = j.remaining_s ? `，还要约 ${span(left(j.remaining_s))}` : j.status === "running" ? "，比平时久一些" : "";
  if (j.status === "queued") return j.error || (j.hold ? HOLD[j.hold].why : `前面 ${j.ahead} 条${rest}`);
  const percent = j.steps ? Math.round((j.step / j.steps) * 100) : 0;
  return `${j.channel ? PHASES[j.phase] || "正在做" : percent ? "正在生成" : "正在准备"}${percent ? ` ${percent}%` : ""}${rest}`;
}

function taskRow(j) {
  const doing = j.status === "running", percent = doing && j.steps ? (j.step / j.steps) * 100 : 0;
  const how = el("div", { className: "how" }, el("span", { className: `pill ${j.status}`, textContent: STATUS[j.status] || j.status }));
  if (active(j)) how.append(el("small", { className: "live", textContent: progress(j), title: progress(j) }));
  if (doing) how.append(el("div", { className: "ruler" })), how.lastChild.style.setProperty("--done", percent);
  if (j.status === "failed" && j.error) how.append(el("p", { className: "why", textContent: j.error, title: j.error }));
  if (j.status === "done") how.append(el("small", { textContent: `用了 ${span(j.took_s || 1, true)}${j.silent ? "，没有声音" : ""}` }));
  const shot = el(j.video ? "a" : "div", { className: "shot" }, el("img", { src: media(j, "frame"), alt: "", loading: "lazy" }));
  if (j.video) Object.assign(shot, { href: media(j, "video"), target: "_blank", rel: "noopener", ariaLabel: "看这条" });
  const acts = el("div", { className: "acts" });
  if (j.video) acts.append(el("a", { className: "quiet", href: `${media(j, "video")}?download=1`, textContent: "下载" }));
  if (j.sent && j.status === "running") how.append(el("small", { textContent: "已经提交，不能中断" }));
  else if (active(j) && !j.stopping) acts.append(press("取消", async () => { await send(`/api/jobs/${j.id}/cancel`); await poll(); }, "确定取消？"));
  else if (!active(j)) acts.append(press("删除", async () => { await send(`/api/jobs/${j.id}/delete`); await poll(); }, "确定删除？"));
  return el("article", {}, shot,
    el("div", {}, el("p", { className: "words", textContent: j.prompt || "（没有写要求）", title: j.prompt })),
    how, el("div", {}, el("strong", { textContent: j.owner }), el("small", { textContent: day(j.created * 1000) })),
    el("div", {}, el("span", { className: "sub", textContent: j.channel_name || "显卡" }), el("small", { textContent: `${j.seconds} 秒，${j.out_label || `${j.width}×${j.height}`}` })), acts);
}

function drawJobs() {
  const all = jobsNow(), owners = [...new Set(all.map((j) => j.owner))];
  if (owner && !owners.includes(owner)) owner = "";
  const mine = all.filter((j) => !owner || j.owner === owner), rows = mine.filter((j) => fits(j, show));
  const filter = $("job-filter");
  if (!filter.querySelector("label")) {
    filter.append(...FILTERS.map(([id, name]) => {
      const radio = el("input", { type: "radio", name: "show", value: id, checked: id === show });
      radio.addEventListener("change", () => { show = id; drawJobs(); });
      return el("label", {}, radio, el("span", {}, name, el("b")));
    }));
  }
  filter.querySelectorAll("b").forEach((node, i) => { node.textContent = mine.filter((j) => fits(j, FILTERS[i][0])).length; });
  const pick = $("job-owner");
  if (pick !== document.activeElement) repaint(pick, owners, () => [el("option", { value: "", textContent: "所有人" }), ...owners.map((o) => el("option", { value: o, textContent: o }))]);
  pick.value = owner;
  const facts = rows.map((j) => [j.id, j.status, j.stopping, j.step, j.phase, j.ahead, j.hold, j.error, j.sent, j.video, !!j.remaining_s]);
  repaint($("jobs"), [show, owner, facts], () => (rows.length ? [
    el("div", { className: "head" }, ...["画面", "要求", "进展", "谁做的", "怎么做的", ""].map((t) => el("span", { textContent: t }))), ...rows.map(taskRow),
  ] : [el("div", { className: "empty" }, el("strong", { textContent: all.length ? "没有符合的任务" : "还没有任务" }), all.length ? "换一个筛选看看。" : "有人提交以后会出现在这里，能看进展、取消和下载。")]));
  const live = rows.filter(active);
  $("jobs").querySelectorAll(".live").forEach((node, i) => { if (live[i]) node.textContent = progress(live[i]); });
}

$("job-owner").addEventListener("change", (e) => { owner = e.target.value; drawJobs(); });

// ---------- 视频接口 ----------

async function loadChannels() {
  channels = (await read("/api/admin/channels")).channels;
  drawChannels();
}

async function check(id) {
  checks[id] = { detail: "正在测试…" };
  drawChannels();
  try {
    checks[id] = await send(`/api/admin/channels/${id}/test`);
    const row = (channels || []).find((c) => c.id === id);
    if (row && checks[id].balance != null) row.balance = checks[id].balance;
  } catch (e) { checks[id] = { ok: false, detail: e.message }; }
  drawChannels();
  drawStats();
}

function channelRow(c) {
  const flip = el("input", { type: "checkbox", checked: c.enabled, ariaLabel: `启用 ${c.name}` });
  flip.setAttribute("role", "switch");
  flip.addEventListener("change", async () => {
    say("");
    flip.disabled = true;
    try { await send(`/api/admin/channels/${c.id}`, { enabled: flip.checked }); } catch (e) { say(e.message); }
    await loadChannels().catch((e) => say(e.message));
    poll();
  });
  const got = checks[c.id] || c.checked, line = el("p", { className: "check-line", textContent: got?.detail || "还没测过" });
  if (c.checked) line.title = `${day(c.checked.at * 1000)} 测的`;
  if (got && "ok" in got) line.dataset.ok = got.ok ? "yes" : "no";
  return el("article", { className: c.enabled ? "" : "off" },
    el("div", {}, el("strong", { textContent: c.name, title: c.name }), el("small", { textContent: new URL(c.base_url).host, title: c.base_url })),
    el("div", {}, el("span", { className: "model", textContent: c.model || "没有填模型" }), el("small", { textContent: `密钥 ${c.api_key}` })),
    el("span", { className: "sub", textContent: `约 ${span(c.typical_s)}` }), line,
    el("label", { className: "switch" }, flip),
    el("div", { className: "acts" }, press("测试", () => check(c.id)), press("修改", () => openSheet(c)),
      press("删除", async () => { await send(`/api/admin/channels/${c.id}/delete`); await loadChannels(); }, "确定？")));
}

function drawChannels() {
  repaint($("channel-list"), [channels, checks], () => (channels.length ? [
    el("div", { className: "head" }, ...["名称", "模型", "平时一条", "连接", "启用", ""].map((t) => el("span", { textContent: t }))), ...channels.map(channelRow),
  ] : [el("div", { className: "empty" }, el("strong", { textContent: "还没有接口" }), "没有显卡也能出片：点「添加接口」，填服务商给的地址和密钥。")]));
}

// ---------- 添加和修改 ----------

const sheet = $("channel-sheet"), form = $("channel-form"), f = form.elements;
let editing = null, found = [], looked = "", looking = 0;

function sheetSay(text) { $("sheet-problem").textContent = text || ""; $("sheet-problem").hidden = !text; }

function dressSheet() {
  const gateway = f.kind.value === "gateway", list = gateway && found.length > 0;
  $("model-pick").hidden = !list;
  $("model-type").hidden = list;
  f.model.placeholder = gateway ? "例如 minimax-h3-time" : "可以不填";
  const m = list && found.find((x) => x.id === f.model_pick.value);
  $("model-note").textContent = m ? `能做 ${m.min_s === m.max_s ? m.min_s : `${m.min_s} 到 ${m.max_s}`} 秒，${m.resolutions.join("、")}，${m.refs ? "可以放参考图" : "不能放参考图"}。按对方的价格扣费。` : "";
}

async function look() {       // 填完地址就去问有哪些模型，不用手打
  const url = f.base_url.value.trim();
  if (!url || url === looked) return;
  const turn = ++looking, want = f.model.value || (editing && editing.model);
  looked = url;
  $("url-note").textContent = "正在看这个地址有哪些模型…";
  let got = { models: [] }, note = "";
  try {
    got = await send("/api/admin/models", { base_url: url });
    note = got.models.length ? `找到 ${got.models.length} 个能用图片出视频的模型。` : "没有读到模型列表，模型名要自己填。";
  } catch (e) { note = e.message; }
  if (turn !== looking) return;
  found = got.models;
  $("url-note").textContent = note;
  if (got.kind && !(editing && url === editing.base_url)) f.kind.value = got.kind;
  if (want && found.length && !found.some((m) => m.id === want)) found = [{ id: want, label: want, min_s: "?", max_s: "?", resolutions: [], refs: false, gone: true }, ...found];
  f.model_pick.replaceChildren(...found.map((m) => el("option", { value: m.id, textContent: m.gone ? `${m.id}（对方没有这个模型）` : m.label === m.id ? m.id : `${m.label}（${m.id}）` })));
  if (found.length) f.model_pick.value = want || (found.find((m) => m.id === "minimax-h3-time") || found[0]).id;
  dressSheet();
}

function openSheet(c) {
  editing = c || null;
  found = [];
  looked = "";
  form.reset();
  sheetSay("");
  $("url-note").textContent = "";
  $("sheet-title").textContent = c ? "修改接口" : "添加接口";
  $("key-note").textContent = c ? `现在用的是 ${c.api_key}，留空就不改。换网站时要重新填。` : "";
  if (c) for (const key of ["base_url", "kind", "model", "name", "auth"]) f[key].value = c[key];
  dressSheet();
  sheet.showModal();
  if (c && c.kind === "gateway") look();
}

$("channel-add").addEventListener("click", () => openSheet());
$("sheet-close").addEventListener("click", () => sheet.close());
sheet.addEventListener("pointerdown", (e) => { if (e.target === sheet) sheet.close(); });
f.base_url.addEventListener("change", look);
f.kind.addEventListener("change", dressSheet);
f.model_pick.addEventListener("change", dressSheet);
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const list = !$("model-pick").hidden, body = { base_url: f.base_url.value.trim(), kind: f.kind.value, model: list ? f.model_pick.value : f.model.value.trim(), auth: f.auth.value };
  body.name = f.name.value.trim() || (list && found.find((m) => m.id === body.model)?.label.slice(0, 40)) || "";
  if (f.api_key.value.trim()) body.api_key = f.api_key.value.trim();
  const wrong = !body.base_url ? [f.base_url, "请填写地址。"] : !editing && !body.api_key ? [f.api_key, "请填写密钥。"] : !body.name ? [f.name, "请起个名字。"] : null;
  for (const node of [f.base_url, f.api_key, f.name]) node.setAttribute("aria-invalid", String(!!wrong && wrong[0] === node));
  if (wrong) { sheetSay(wrong[1]); wrong[0].focus(); return; }
  sheetSay("");
  $("sheet-save").disabled = true;
  try {
    const saved = await send(editing ? `/api/admin/channels/${editing.id}` : "/api/admin/channels", body);
    f.api_key.value = "";
    sheet.close();
    await loadChannels();
    check(saved.id);
    poll();
  } catch (e) { sheetSay(e.message); }
  $("sheet-save").disabled = false;
});

// ---------- 其他 ----------

for (const [id, key] of [["use-gpu", "use_gpu"], ["allow-personal", "allow_personal"]]) {
  $(id).addEventListener("change", async (event) => {
    const toggle = event.target;
    toggle.dataset.saving = "true";
    toggle.disabled = true;
    say("");
    try {
      const updated = await send("/api/admin/settings", { [key]: toggle.checked });
      state.use_gpu = updated.use_gpu;
      state.access.personal_enabled = updated.allow_personal;
    } catch (err) {
      say(err.message);
    } finally {
      delete toggle.dataset.saving;
      render();
      await poll();
    }
  });
}
$("logout").addEventListener("click", async () => {
  try { await send("/api/logout"); location.replace("/login"); } catch (e) { say(e.message); }
});
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
poll();
