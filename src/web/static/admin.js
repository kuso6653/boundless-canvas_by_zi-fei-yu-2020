"use strict";
// 管理页：显卡开关、外部视频接口、大家的任务。朋友面板在 friends.js。
let timer = 0, misses = 0, channels = [], listed = false;

function say(text) {
  const node = $("problem");
  node.textContent = text || "";
  node.hidden = !text;
}

async function poll() {
  clearTimeout(timer);
  try {
    const reply = await fetch("/api/state?everyone=1", { signal: AbortSignal.timeout(15000) });
    if (reply.status === 401) return location.replace("/login");
    if (reply.status === 403) return location.replace("/");
    if (!reply.ok) throw new Error();
    state = await reply.json();
    stateAt = performance.now();
    misses = 0;
  } catch { misses++; }
  render();
  clearTimeout(timer);
  timer = setTimeout(poll, document.hidden ? 15000 : 3000);
}

function render() {
  const lost = misses > 1;
  $("offline").hidden = !(lost || (state && state.use_gpu !== false && !state.online));
  $("offline").textContent = lost ? "连不上服务，正在重试。" : (state?.offline_reason || "显卡还没准备好。");
  if (!state) return;
  if (!state.me.admin) return location.replace("/");
  $("me").textContent = state.me.name;
  const gpuSwitch = $("use-gpu");
  if (gpuSwitch && document.activeElement !== gpuSwitch) gpuSwitch.checked = state.use_gpu !== false;
  $("mode-note").textContent = state.use_gpu === false
    ? "现在不用显卡。创作页只走接口，不排队，也不会出现显卡。"
    : "现在用显卡。选显卡的任务要排队；选接口的任务直接开始，不排队。显卡状态只在这个页面。";
  drawGpu(poll, say);
  drawJobs();
  if (!listed) { listed = true; loadChannels().catch((e) => say(e.message)); }
}

const STATUS = { queued: "排队", running: "正在做", done: "做好了", failed: "没做成", cancelled: "已取消" };

function drawJobs() {
  const box = $("jobs");
  const rows = state.jobs.filter((j) => !j.gone);
  if (!rows.length) {
    box.replaceChildren(el("p", { className: "fact", textContent: "还没有任务。" }));
    return;
  }
  const key = rows.map((j) => `${j.id}${j.status}${j.stopping || ""}`).join();
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.className = "jobs";
  box.replaceChildren(...rows.slice(0, 40).map((j) => {
    const acts = el("div", { className: "acts" });
    if (j.status === "queued" || j.status === "running") {
      acts.append(el("button", { type: "button", className: "quiet", textContent: "取消", onclick: async (e) => {
        const node = e.currentTarget;
        if (!sure(node, "确定取消？")) return;
        try { await send(`/api/jobs/${j.id}/cancel`); box.dataset.key = ""; await poll(); } catch (err) { say(err.message); }
      } }));
    } else if (j.status === "done" || j.status === "failed") {
      acts.append(el("button", { type: "button", className: "quiet", textContent: "删除", onclick: async (e) => {
        const node = e.currentTarget;
        if (!sure(node, "确定删除？")) return;
        try { await send(`/api/jobs/${j.id}/delete`); box.dataset.key = ""; await poll(); } catch (err) { say(err.message); }
      } }));
    }
    const where = j.channel_name ? `，${j.channel_name}` : "，显卡";
    return el("article", { className: "job" },
      el("p", {}, el("strong", { textContent: `${j.owner} · ${STATUS[j.status] || j.status}` }), el("small", { textContent: where })),
      el("p", { title: j.prompt, textContent: j.prompt || "（没有要求）" }),
      acts);
  }));
}

function field(label, input) {
  return el("label", {}, label, input);
}

function channelCard(c) {
  const name = el("input", { value: c.name, maxlength: 40, ariaLabel: "名称" });
  const url = el("input", { type: "url", value: c.base_url, ariaLabel: "地址" });
  const key = el("input", { type: "password", placeholder: "留空表示不改密钥", autocomplete: "off", ariaLabel: "密钥" });
  const model = el("input", { value: c.model || "", maxlength: 80, placeholder: "留空就不传", ariaLabel: "模型名" });
  const auth = el("select", { ariaLabel: "密钥放在" },
    el("option", { value: "bearer", textContent: "Authorization: Bearer" }),
    el("option", { value: "x-api-key", textContent: "X-API-Key" }));
  auth.value = c.auth || "bearer";
  const enabled = el("input", { type: "checkbox" });
  enabled.checked = !!c.enabled;
  const note = el("p", { className: "fact" });
  const save = el("button", { type: "button", className: "calm", textContent: "保存" });
  const test = el("button", { type: "button", className: "quiet", textContent: "测试连接" });
  const del = el("button", { type: "button", className: "quiet", textContent: "删除" });
  save.addEventListener("click", async () => {
    say("");
    save.disabled = true;
    try {
      const body = { name: name.value, base_url: url.value, model: model.value, auth: auth.value, enabled: enabled.checked };
      if (key.value) body.api_key = key.value;
      await send(`/api/admin/channels/${c.id}`, body);
      key.value = "";
      await loadChannels();
    } catch (e) { say(e.message); }
    save.disabled = false;
  });
  test.addEventListener("click", async () => {
    note.textContent = "正在连接…";
    try {
      const got = await send(`/api/admin/channels/${c.id}/test`);
      note.textContent = got.detail || (got.ok ? "连上了。" : "没连上。");
    } catch (e) { note.textContent = e.message; }
  });
  del.addEventListener("click", async () => {
    if (!sure(del, "确定删除？")) return;
    try { await send(`/api/admin/channels/${c.id}/delete`); await loadChannels(); } catch (e) { say(e.message); }
  });
  return el("article", { className: "channel" },
    el("header", {}, el("strong", { textContent: c.name }), el("span", { textContent: c.api_key })),
    field("名称", name), field("地址", url), field("密钥", key), field("模型名", model), field("密钥放在", auth),
    el("label", { className: "check" }, enabled, "启用"),
    el("div", { className: "row" }, save, test, del), note);
}

async function loadChannels() {
  const reply = await fetch("/api/admin/channels", { signal: AbortSignal.timeout(15000) });
  if (reply.status === 401) return location.replace("/login");
  if (!reply.ok) throw new Error("没读到接口列表。");
  channels = (await reply.json()).channels;
  const box = $("channel-list");
  box.replaceChildren(...(channels.length ? channels.map(channelCard) : [el("p", { className: "fact", textContent: "还没有外部接口。上面填一个就会出现在创作页。" })]));
}

$("use-gpu").addEventListener("change", async () => {
  say("");
  try { await send("/api/admin/settings", { use_gpu: $("use-gpu").checked }); await poll(); }
  catch (e) { say(e.message); }
});
$("channel-new").addEventListener("submit", async (event) => {
  event.preventDefault();
  say("");
  const form = event.currentTarget;
  const body = Object.fromEntries(new FormData(form).entries());
  body.enabled = form.enabled.checked;
  const go = form.querySelector("button");
  go.disabled = true;
  try {
    await send("/api/admin/channels", body);
    form.reset();
    form.enabled.checked = true;
    await loadChannels();
  } catch (e) { say(e.message); }
  go.disabled = false;
});

$("logout").addEventListener("click", async () => {
  try { await send("/api/logout"); location.replace("/login"); } catch (e) { say(e.message); }
});
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
poll();
