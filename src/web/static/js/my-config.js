"use strict";

const form = $("config-form");
const preset = ["minimax-h3", "minimax-h3-time"].map((id) => ({ id, label: id.endsWith("time") ? "MiniMax H3 Time" : "MiniMax H3" }));
let saved = null;
let busy = false;
let reading = 0;

function result(message = "", bad = false) {
  const node = $("check-result");
  node.hidden = !message;
  node.classList.toggle("bad", bad);
  node.textContent = message;
}

const symbols = {
  gpu: "M6 4h12a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM9 9h6v6H9zM9 2v2m6-2v2M9 20v2m6-2v2M2 9h2m-2 6h2M20 9h2m-2 6h2",
  shared: "M9 17H7a5 5 0 0 1-1-10 6 6 0 0 1 11 1 4.5 4.5 0 0 1 0 9h-2M12 21V11m-4 4 4-4 4 4",
  personal: "M14 13A6 6 0 1 0 11 10L3 18v3h4v-3h3v-2h1zM17 7h.01"
};

function route(id, type, name, detail, status) {
  const selected = id !== null && id === defaultEngine();
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "icon");
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", symbols[type]);
  svg.append(path);
  const button = el("button", { type: "button", className: "route", disabled: id === null },
    el("span", { className: "symbol", ariaHidden: "true" }, svg),
    el("span", {}, el("strong", { textContent: name }), el("small", { textContent: detail })),
    el("span", { className: "status", textContent: selected ? "默认" : status }));
  if (selected) $("chosen").textContent = name;
  if (id !== null) {
    button.setAttribute("aria-pressed", String(selected));
    button.addEventListener("click", () => run(async () => {
      await send("/api/my-config/default", { channel: id });
      state.default_channel = id;
      state.needs_choice = false;
      drawRoutes();
      $("notice").textContent = "已设为默认，下一条视频将使用" + name + "。";
      document.querySelector('.route[aria-pressed="true"]')?.focus();
    }, true));
  }
  return button;
}

function drawRoutes() {
  const shared = channelList().filter((c) => c.id !== "personal");
  const enabled = state.use_gpu;
  const blocked = state.access.gpu_enabled && !state.access.gpu;
  const gpu = blocked ? "站内显卡已开启，请联系管理员授权" : !enabled ? "管理员已关闭显卡" : !state.online ? "已开放 · 生成服务暂不可用" :
    state.queue.hold === "off" ? "可先排队，等待管理员开机" :
    state.queue.hold === "grabbing" ? "正在申请显卡，可先排队" : "已开放 · MiniMax H3 · 按顺序生成";
  $("chosen").textContent = !state.access.personal && !enabled && !shared.length ? "暂无可用方式" : "待选择";
  const rows = [el("h3", { textContent: "管理员提供" }),
    route(enabled ? "" : null, "gpu", "站内显卡", gpu, blocked ? "未授权" : enabled ? "设为默认" : "未开放")];
  for (const c of shared) rows.push(route(c.id, "shared", c.name, [c.model, "共享接口 · 直接提交"].filter(Boolean).join(" · "), "设为默认"));
  if (!shared.length) {
    const exists = state.shared_channels.configured;
    if (state.shared_channels.enabled && !state.access.shared) {
      rows.push(route(null, "shared", "共享视频接口", "管理员已配置地址和密钥，请联系管理员授权", "未授权"));
    } else rows.push(route(null, "shared", "共享视频接口", exists ? "已配置地址和密钥，暂未启用" : "管理员还没有添加接口", exists ? "未启用" : "未配置"));
  }
  if (state.access.personal) rows.push(el("h3", { textContent: "个人专用" }), saved ?
    route("personal", "personal", "我的接口", saved.model + " · 个人付费", "设为默认") :
    route(null, "personal", "我的接口", "填写自己的地址和密钥后可用", "未配置"));
  $("resource-list").replaceChildren(...rows);
  if (!state.access.personal) {
    $("notice").textContent = enabled || shared.length ?
      "个人接口已关闭，可将上方已授权的方式设为默认。" : "暂无可用的出片方式，请联系管理员开通显卡或共享接口。";
    return;
  }
  $("notice").textContent = defaultEngine() === null ? "请选择可用的方式，或添加自己的视频接口。" :
    "点击可用选项设为默认。生成时也可以临时切换。";
}

function models(rows, current, hint) {
  const list = rows.length ? [...rows] : [...preset];
  if (current && !list.some((m) => m.id === current) && !rows.length) list.push({ id: current, label: current });
  $("model").replaceChildren(...list.map((m) => el("option", { value: m.id,
    textContent: m.label === m.id ? m.id : m.label + "  ·  " + m.id })));
  if (list.some((m) => m.id === current)) $("model").value = current;
  $("model-note").textContent = hint;
}

function authLabel() {
  $("auth-label").textContent = form.elements.auth.value === "bearer" ? "Bearer" : "X-API-Key";
}

function edit(row) {
  saved = row.configured ? row : null;
  state.channels = channelList().filter((c) => c.id !== "personal");
  if (saved) state.channels.push({ id: "personal" });
  $("url").value = saved?.base_url || "";
  $("key").value = "";
  $("key").type = "password";
  $("reveal").textContent = "显示";
  $("key").required = !saved;
  $("key").placeholder = saved ? "已保存 " + saved.api_key + "，留空保留原密钥" : "粘贴服务商提供的密钥";
  $("key-note").textContent = saved ? "更换网关地址时，请重新填写密钥。" : "密钥加密保存在服务器，保存后只显示末尾四位。";
  form.elements.auth.value = saved?.auth || "bearer";
  authLabel();
  $("delete-config").hidden = !saved;
  $("saved").textContent = saved ? "已保存 · 仅本人可用" : "仅本人可用";
  models([], saved?.model, "可选预设模型，或读取网关支持的图生视频模型。");
  result(saved?.checked?.detail);
  drawRoutes();
}

async function run(action, global = false) {
  if (busy || !state) return;
  busy = true;
  reading++;
  if ($("model-note").textContent.startsWith("正在")) $("model-note").textContent = "使用当前选择的模型。";
  $("problem").hidden = true;
  $("fields").disabled = true;
  try { await action(); }
  catch (error) {
    if (global) {
      $("problem").textContent = error.message;
      $("problem").hidden = false;
    } else result(error.message, true);
  } finally {
    $("fields").disabled = !state.access.personal;
    busy = false;
  }
}

async function discover() {
  if (!state?.access.personal || busy || !$("url").reportValidity()) return;
  const ticket = ++reading;
  $("model-note").textContent = "正在读取模型…";
  try {
    const { models: rows } = await send("/api/my-config/models", { base_url: $("url").value.trim() });
    if (ticket !== reading) return;
    models(rows, $("model").value, rows.length ? "找到 " + rows.length + " 个 MiniMax 图生视频模型。" : "未读取到 MiniMax 模型，仍可用预设进行验证。");
  } catch (error) {
    if (ticket === reading) $("model-note").textContent = error.message;
  }
}

function check(save) {
  if (!form.reportValidity()) return;
  const body = { base_url: $("url").value.trim(), api_key: $("key").value, model: $("model").value, auth: form.elements.auth.value };
  run(async () => {
    result("正在验证密钥与模型，不会提交生成任务…");
    const reply = await send(save ? "/api/my-config" : "/api/my-config/test", body);
    if (!save) return result(reply.detail, !reply.ok);
    state.default_channel = "personal";
    edit(reply);
    result("已保存并设为默认。" + reply.checked.detail);
  });
}

$("url").addEventListener("input", () => {
  reading++;
  $("key").required = !saved || $("url").value.trim() !== saved.base_url;
  models([], saved?.model, "填好地址后，可从网关读取模型。");
});
$("url").addEventListener("change", () => { if ($("url").value && $("url").validity.valid) discover(); });
$("read-models").addEventListener("click", discover);
$("reveal").addEventListener("click", () => {
  const show = $("key").type === "password";
  $("key").type = show ? "text" : "password";
  $("reveal").textContent = show ? "隐藏" : "显示";
});
form.addEventListener("input", () => result());
form.elements.auth.addEventListener("change", authLabel);
$("test-config").addEventListener("click", () => check(false));
form.addEventListener("submit", (event) => { event.preventDefault(); check(true); });
$("delete-config").addEventListener("click", () => {
  if (!confirm("删除个人接口和保存的密钥？已完成的作品会保留。")) return;
  run(async () => {
    await send("/api/my-config/delete");
    if (state.default_channel === "personal") state.default_channel = null;
    edit({ configured: false });
    result("已删除个人接口。");
  });
});
$("logout").addEventListener("click", () => run(async () => {
  await send("/api/logout");
  location.replace("/login");
}, true));

async function load() {
  const get = async (url) => {
    const reply = await fetch(url, { signal: AbortSignal.timeout(15000) });
    if (reply.status === 401) location.replace("/login");
    if (!reply.ok) throw new Error();
    return reply.json();
  };
  const live = initialState() || await get("/api/state?summary=1");
  if (busy) return;
  if (state && live.me.name !== state.me.name) return location.reload();
  if (state && live.access.personal === state.access.personal) {
    // 即使自配开关没变，管理员也可能单独授权了显卡或共享接口。
    const routes = (s) => JSON.stringify([s.access, s.channels, s.shared_channels, s.use_gpu,
      s.default_channel, s.needs_choice, s.online, s.queue.hold]);
    if (!live.access.personal && routes(live) !== routes(state)) {
      state = live;
      document.querySelector("aside").hidden = !channelList().length;
      drawRoutes();
    }
    return;
  }
  const mine = live.access.personal ? live.editor || await get("/api/my-config") : { configured: false };
  delete live.editor;
  if (busy) return;
  reading++;
  state = live;
  markAdmin();
  $("me").textContent = state.me.name;
  const { used, limit } = state.today;
  $("today").textContent = limit === null ? "今天做了 " + used + " 条" : "今天还能做 " + Math.max(0, limit - used) + " 条";
  document.querySelector(".personal").hidden = !state.access.personal;
  document.querySelector("aside").hidden = !state.access.personal && !channelList().length;
  $("problem").hidden = true;
  edit(mine);
  $("fields").disabled = !state.access.personal;
}

// 权限变化时收起或恢复表单，正常编辑期间不重填用户输入。
let refreshing = false;
async function syncAccess() {
  if (document.hidden || !state || busy || refreshing) return;
  refreshing = true;
  try { await load(); }
  catch { /* 暂时掉线时保留当前输入，下次再检查。 */ }
  finally { refreshing = false; }
}
document.addEventListener("visibilitychange", syncAccess);
setInterval(syncAccess, 12000);

load().catch(() => {
  $("problem").textContent = "暂时无法读取配置，请刷新页面重试。";
  $("problem").hidden = false;
});
