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
  const shared = channelList().filter((c) => !personalEngine(c.id));
  $("chosen").textContent = "选择视频接口";
  const rows = [el("h3", { textContent: "管理员提供的视频接口" })];
  for (const c of shared) rows.push(route(c.id, "shared", c.name, [c.model, "共享接口 · 直接提交"].filter(Boolean).join(" · "), "设为默认"));
  if (!shared.length) {
    const exists = state.shared_channels.configured;
    if (state.shared_channels.enabled && !state.access.shared) {
      rows.push(route(null, "shared", "共享视频接口", "管理员已配置地址和密钥，请联系管理员授权", "未授权"));
    } else rows.push(route(null, "shared", "共享视频接口", exists ? "已配置地址和密钥，暂未启用" : "管理员还没有添加接口", exists ? "未启用" : "未配置"));
  }
  if (saved) rows.push(el("h3", { textContent: "个人专用" }),
    route("personal", "personal", "原有视频接口", saved.model + " · 个人付费", "设为默认"));
  drawModelPicks();
  $("resource-list").replaceChildren(...rows);
  if (!state.access.personal) {
    $("notice").textContent = shared.length || state.models?.models.length ?
      "个人接口已关闭，可将上方已授权的方式设为默认。" : "暂无可用的出片方式，请联系管理员授权共享视频接口。";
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
  $("legacy").hidden = !saved;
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
    // 即使自配开关没变，管理员也可能单独授权了共享接口。
    const routes = (s) => JSON.stringify([s.access, s.channels, s.shared_channels,
      s.default_channel, s.needs_choice, s.online, s.queue.hold, s.models?.defaults.text, s.models?.defaults.image, s.models?.models.map((m) => m.revision)]);
    if (live.access.personal && routes(live) !== routes(state)) {
      const models = await get("/api/my-config/connections");
      if (busy) return;
      state = live;
      state.models = models;
      drawRoutes();
    } else if (!live.access.personal && routes(live) !== routes(state)) {
      state = live;
      document.querySelector("aside").hidden = !channelList().length;
      drawRoutes();
    }
    return;
  }
  const mine = live.access.personal ? live.editor || await get("/api/my-config") : { configured: false };
  if (live.access.personal && !live.editor) live.models = await get("/api/my-config/connections");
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
  openModel("text");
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

const protocols = {
  text: { chat: "Chat Completions", responses: "Responses", messages: "Anthropic Messages", gemini: "Gemini 原生" },
  image: { images: "Images · 文生图", gemini: "Gemini · 原生生图", "images-edit": "Images · 生成与单图编辑", "images-multi": "Images · 生成与多图编辑" },
  video: { gateway: "视频网关", "videos-json": "视频任务 · /v1/videos JSON", grok: "Grok Imagine · xAI", seedance: "Seedance · 方舟 / ModelArk", "fastai-video": "FastAI 视频网关", simple: "简易视频接口" }
};
const categories = { text: "文字", image: "图片", video: "视频" };
let editing = null;

function drawModelPicks() {
  const box = $("model-picks");
  box.hidden = !state.access.personal && !state.models?.models.length;
  box.replaceChildren();
  $("library").hidden = box.hidden || !state.models?.models.length;
  $("library-list").replaceChildren();
  if (box.hidden) return;
  const { models, defaults } = state.models;
  const own = models.filter((m) => !m.shared);
  $("library").hidden = !own.length;
  $("library-title").textContent = "管理已保存的模型（" + own.length + "）";
  for (const m of own) {
    const editModel = el("button", { type: "button", textContent: "编辑", ariaLabel: "编辑配置 " + m.name });
    editModel.onclick = () => { if (!busy) openModel(m.category, m, true); };
    const title = categories[m.category] + " · " + m.name;
    const detail = m.model + " · " + m.masked;
    $("library-list").append(el("div", { className: "saved-model" },
      el("span", {}, el("strong", { textContent: title }), el("small", { textContent: detail })), editModel));
  }
  let count = 0;
  for (const [category, label] of Object.entries(categories)) {
    const video = category === "video";
    const selected = video ? defaultEngine() : defaults[category];
    const rows = models.filter((m) => m.category === category);
    const choices = rows.map((m) => el("option", { value: m.id, textContent: m.name + " · " + m.model + " · " + modelFee(m) }));
    if (video) {
      for (const c of channelList().filter((item) => !item.id.startsWith("model-"))) {
        choices.push(el("option", { value: c.id, textContent: c.name + (c.model ? " · " + c.model : "") }));
      }
    }
    const valid = choices.some((o) => o.value === selected);
    if (valid) count++;
    else choices.unshift(el("option", { disabled: true, value: "none", textContent: choices.length ? "请选择" : "未配置" }));
    const select = el("select", { ariaLabel: label + "默认模型", disabled: !valid && choices.length === 1 }, ...choices);
    select.value = valid ? selected : "none";
    select.addEventListener("change", () => run(async () => {
      const row = rows.find((m) => m.id === select.value);
      try {
        if (row) await send("/api/my-config/connections/default", { id: row.id, revision: row.revision });
        else await send("/api/my-config/default", { channel: select.value });
        if (video) { state.default_channel = select.value; state.needs_choice = false; }
        else defaults[category] = select.value;
        drawRoutes();
        $("notice").textContent = "已更新" + label + "默认模型，其他用途保持不变。";
      } catch (error) { select.value = valid ? selected : "none"; throw error; }
    }, true));
    const row = rows.find((m) => m.id === selected);
    const editable = row?.shared ? null : row;
    const action = el("button", { type: "button", hidden: !state.access.personal, textContent: editable ? "编辑" : "添加", ariaLabel: (editable ? "编辑" : "添加") + label + "模型" });
    action.onclick = () => { if (!busy) openModel(category, editable, true); };
    box.append(el("div", { className: "model-pick" }, el("strong", { textContent: label }), select, action));
  }
  $("chosen").textContent = count ? "已选 " + count + " 类模型" : "选择创作模型";
}

function protocolNote() {
  const p = $("protocol").value;
  $("text-tools").hidden = $("category").value !== "text";
  $("image-tools").hidden = !["images-edit", "images-multi"].includes(p);
  const native = videoProtocol(p);
  $("model-id").placeholder = native?.example || "从目录选择或手动填写";
  $("address-note").textContent = native ? native.note : p === "fastai-video" ? "FastAI 主站地址会转到 video.fastaitoken.com。" :
    p === "images-edit" || p === "images-multi" ? "需支持 /v1/images/edits，单图用 image，多图用 image[]。请按服务商文档选择。" :
    p === "gateway" ? "需要支持素材上传和 /v1/videos/generations。" :
    p === "simple" ? "使用 /v1/videos，图片按 Base64 提交。" :
    p === "gemini" ? "填写服务根地址，自动补全 /v1beta。" : "填写服务根地址，可包含 /v1。";
  $("scheme").options[2].hidden = p !== "gemini";
  $("scheme-name").textContent = $("scheme").selectedOptions[0].textContent;
}

function openModel(category, row = null, focus = false) {
  editing = row;
  $("connection").reset();
  $("connection").querySelector("details").open = false;
  $("category").value = category;
  $("category").disabled = !!row;
  $("personal-title").textContent = (row ? "编辑" : "添加") + categories[category] + "模型";
  $("remove-model").hidden = !row;
  $("save-model").textContent = row ? "保存修改" : "保存并设为默认";
  $("protocol").replaceChildren(...Object.entries(protocols[category]).map(([value, textContent]) => el("option", { value, textContent })));
  if (row) $("protocol").value = row.protocol;
  $("nickname").value = row?.name || "";
  $("unit-price").value = row?.price || "";
  $("currency").value = row?.currency || "CNY";
  $("price-title").textContent = "预估单价 · 每" + ({text:"次",image:"张",video:"秒"})[category];
  $("endpoint").value = row?.base_url || "";
  $("scheme").value = row?.auth || "bearer";
  $("model-id").value = row?.model || "";
  for (const input of document.querySelectorAll("#text-tools input, #image-tools input")) {
    input.checked = (row?.tools || "").split(",").includes(input.value);
  }
  const others = (state.models?.models || []).filter((m) => !m.shared && m.id !== row?.id);
  $("reuse-field").hidden = !others.length;
  $("reuse").replaceChildren(el("option", { value: "", textContent: row ? "保留当前连接" : "填写新地址和密钥" }),
    ...others.map((m) => el("option", { value: m.id, textContent: m.name + " · " + m.masked })));
  refreshSecret();
  clearCatalog();
  protocolNote();
  if (focus) {
    $("personal-title").scrollIntoView({ block: "center" });
    $("nickname").focus({ preventScroll: true });
  }
}

function refreshSecret() {
  const source = state.models?.models.find((m) => m.id === $("reuse").value) || editing;
  const keep = source && source.base_url === $("endpoint").value.trim();
  const fastVideo = $("protocol").value === "fastai-video";
  const changeHost = fastVideo && keep && source.base_url !== "https://video.fastaitoken.com";
  if (changeHost) {
    $("secret").required = true;
    $("secret").placeholder = "填写视频分组密钥";
    $("secret-note").textContent = "视频网关与原接口地址不同，请重新填写密钥。";
    return;
  }
  $("secret").required = !keep;
  $("secret").placeholder = keep ? "留空使用 " + source.masked : "粘贴服务商提供的密钥";
  $("secret-note").textContent = keep ? "填写新密钥只会更新当前模型。" : "仅支持公网 HTTPS，密钥加密保存。";
}

function clearCatalog() {
  $("remote-models").replaceChildren();
  $("catalog-note").textContent = "读取目录不会生成内容。手动填写的模型需自行核实权限。";
  $("model-error").hidden = true;
}

function modelBody() {
  return { id: editing?.id || "", revision: editing?.revision || "", category: $("category").value,
    price: $("unit-price").value.trim(), currency: $("currency").value, name: $("nickname").value.trim(), base_url: $("endpoint").value.trim(), api_key: $("secret").value,
    tools: [...document.querySelectorAll("#image-tools:not([hidden]) input:checked, #text-tools:not([hidden]) input:checked")].map((input) => input.value).join(","),
    protocol: $("protocol").value, auth: $("scheme").value, model: $("model-id").value.trim(), reuse: $("reuse").value };
}

function submitModel(action) {
  const body = modelBody();
  run(async () => {
    $("model-fields").disabled = true;
    $("model-error").hidden = true;
    try {
      if (action === "catalog") {
        $("catalog-note").textContent = "正在读取模型…";
        const { models } = await send("/api/my-config/catalog", body);
        $("remote-models").replaceChildren(...models.map((value) => el("option", { value })));
        $("catalog-note").textContent = "目录返回 " + models.length + " 个模型。未列出的模型也可手填 ID，实际可用性以服务商为准。";
      } else {
        await send("/api/my-config/connections/" + action, body);
        location.replace("/my-config");
      }
    } catch (error) {
      if (action === "catalog") clearCatalog();
      $("model-error").textContent = error.message;
      $("model-error").hidden = false;
    } finally { $("model-fields").disabled = false; }
  });
}

$("new-model").onclick = () => { if (!busy) openModel($("category").value, null, true); };
$("category").onchange = () => openModel($("category").value);
$("protocol").onchange = () => {
  $("scheme").value = ({ messages: "x-api-key", gemini: "x-goog-api-key" })[$("protocol").value] || "bearer";
  protocolNote();
  refreshSecret();
  clearCatalog();
};
$("scheme").onchange = () => { clearCatalog(); protocolNote(); };
$("reuse").onchange = () => {
  const row = state.models.models.find((m) => m.id === $("reuse").value) || editing;
  $("endpoint").value = row?.base_url || "";
  $("secret").value = "";
  if (row && (row.auth !== "x-goog-api-key" || $("protocol").value === "gemini")) $("scheme").value = row.auth;
  refreshSecret();
  clearCatalog();
  protocolNote();
};
$("endpoint").oninput = () => {
  $("secret").value = "";
  refreshSecret();
  clearCatalog();
};
$("secret").oninput = clearCatalog;
$("catalog").onclick = () => { if ($("endpoint").reportValidity() && $("secret").reportValidity()) submitModel("catalog"); };
$("connection").onsubmit = (event) => { event.preventDefault(); submitModel("save"); };
$("remove-model").onclick = () => { if (editing && confirm("删除这个模型配置？其他模型和已有作品会保留。")) submitModel("delete"); };

load().catch(() => {
  $("problem").textContent = "暂时无法读取配置，请刷新页面重试。";
  $("problem").hidden = false;
});
