"use strict";

const protocols = {
  text: { chat: "Chat Completions", responses: "Responses", messages: "Anthropic Messages", gemini: "Gemini 原生" },
  image: { images: "Images · 文生图", "images-edit": "Images · 生成与单图编辑", "images-multi": "Images · 生成与多图编辑", gemini: "Gemini 原生生图" },
  video: { "videos-json": "视频任务 · /v1/videos JSON", gateway: "视频网关 · 上传素材", grok: "Grok Imagine · xAI", seedance: "Seedance · 方舟 / ModelArk", "fastai-video": "FastAI 视频网关", simple: "简易视频接口" }
};
const categories = { text: "文字", image: "图片", video: "视频" };
const grokIds = ["grok-imagine-video-1.5", "grok-imagine-video-1.5-lite", "grok-imagine-video"];
const miniIds = ["minimax-h3-time", "minimax-h3"];
const suggestions = {
  "videos-json": [...grokIds, "minimax-h3-time"], grok: grokIds, gateway: miniIds, "fastai-video": miniIds
};
const option = (value, textContent) => el("option", { value, textContent });
const button = (textContent, onclick, className = "link") => el("button", { type: "button", textContent, onclick, className });
const suppliers = () => state.models?.suppliers || [];
const supplierById = (id) => suppliers().find((s) => s.id === id);
const selected = (category) => category === "video" ? defaultEngine() : state.models?.defaults?.[category];
const titleOf = (m) => m.name && m.name !== m.model ? [m.name, m.model].filter(Boolean).join(" · ") : m.model || m.name || categories[m.category];
const kindIcon = { text: "edit", image: "image", video: "film" };
let editingSupplier = null, editingModel = null, nextCategory = "video", modelSuppliers = [];
let busy = false, loading = false, ticket = 0, catalog = null;

function rows() {
  // 旧版 personal 和共享视频也通过这里显示，始终保留接口返回的名称、模型和版本。
  const models = (state.models?.models || []).map((m) =>
    m.shared ? { ...m, name: (m.name || "").replace(/^共享 · /, "") } : m);
  const ids = new Set(models.map((m) => m.id));
  for (const c of channelList()) {
    if (!ids.has(c.id)) models.push({ ...c, category: "video", shared: !personalEngine(c.id),
      protocol: c.kind, name: c.name || c.model || "视频接口" });
  }
  return models;
}

function report(id, message = "") {
  $(id).textContent = message;
  $(id).hidden = !message;
}
function draw() {
  const personal = state.access.personal;
  markAdmin();
  $("me").textContent = state.me.name;
  showToday($("today"));
  $("change-password").hidden = state.me.admin;
  $("account-note").textContent = state.me.admin ? "管理员的密码在服务器的 config.json 里修改。" :
    "忘记密码请联系管理员重置，重置会清除你保存的个人接口。";
  $("new-supplier").hidden = $("banner").hidden = !personal;
  const all = rows();
  const groups = suppliers().map((s) => ({ ...s, items: all.filter((m) => m.supplier === s.id) }));
  const shared = all.filter((m) => m.shared);
  if (shared.length) groups.push({ id: "shared", name: "管理员共享", items: shared, shared: true });
  const picks = [], list = [];
  let count = 0;
  for (const [kind, label] of Object.entries(categories)) {
    const current = all.find((m) => m.category === kind && selected(kind) === m.id);
    const select = el("select", { id: "pick-" + kind, ariaLabel: label + "默认模型" });
    for (const group of groups) {
      const items = group.items.filter((m) => m.category === kind);
      if (!items.length) continue;
      const section = el("optgroup", { label: group.name });
      for (const m of items) {
        const title = m.name || m.model || label;
        const duplicate = items.some((other) => other.id !== m.id && (other.name || other.model) === title);
        const detail = duplicate ? [titleOf(m), protocols[kind][m.protocol]].filter(Boolean).join(" · ") : title;
        section.append(option(m.id, group.name + " / " + detail));
      }
      select.append(section);
    }
    const empty = !select.options.length;
    if (current) count++;
    else select.prepend(el("option", { textContent: empty ? "未配置" : "请选择模型", value: "", disabled: true }));
    select.value = current?.id || "";
    select.disabled = empty;
    select.title = select.selectedOptions[0]?.textContent || "";
    select.onchange = () => makeDefault(all.find((m) => m.id === select.value));
    const header = el("label", { htmlFor: select.id }, icon(kindIcon[kind]), label);
    if (personal && empty) header.append(button("＋ 添加", (e) => {
      e.preventDefault();
      suppliers().length ? openModel(suppliers()[0], kind) : openSupplier(null, kind);
    }));
    picks.push(el("div", { className: "pick" }, header, select));
  }
  $("chosen").textContent = count + " / 3 已配置";
  $("model-picks").replaceChildren(...picks);
  for (const group of groups) {
    const tools = el("div", { className: "actions" });
    if (!group.shared) {
      const edit = button("", () => openSupplier(group), "quiet");
      edit.title = edit.ariaLabel = "编辑供应商 " + group.name;
      edit.append(icon("edit"));
      tools.append(button("＋ 模型", () => openModel(group, "video"), "link"), edit);
    }
    const details = group.shared ? "按管理员授权使用" : new URL(group.base_url).host + " · " + group.masked;
    const block = el("section", { className: "vendor" },
      el("header", {}, el("span", { className: "monogram", ariaHidden: "true", textContent: Array.from(group.name)[0].toUpperCase() }),
        el("div", {}, el("h3", { textContent: group.name }), el("small", { textContent: details })), tools));
    if (!group.items.length) block.append(el("small", { className: "empty", textContent: "还没有模型，点击「＋ 模型」开始配置。" }));
    for (const item of group.items) {
      const current = selected(item.category) === item.id;
      const tools = el("div", { className: "actions" }, current ?
        el("span", { className: "current" }, icon("check"), "默认") : button("设为默认", () => makeDefault(item)));
      if (!group.shared) {
        const edit = button("编辑", () => openModel(group, item.category, item), "quiet");
        edit.ariaLabel = "编辑配置 " + titleOf(item);
        tools.append(edit);
      }
      const note = [protocols[item.category]?.[item.protocol], item.price && modelFee(item)].filter(Boolean).join(" · ");
      block.append(el("div", { className: "binding" },
        el("span", { className: "kind " + item.category, textContent: categories[item.category] }),
        el("div", {}, el("strong", { textContent: titleOf(item) }), el("small", { textContent: note })), tools));
    }
    list.push(block);
  }
  if (!list.length) list.push(el("p", { className: "empty", textContent: personal ?
    "点击「添加供应商」保存接口地址和密钥，再为它添加模型。" : "尚无可用模型，请联系管理员授权。" }));
  $("supplier-list").replaceChildren(...list);
  const permissions = !personal ? "管理员已关闭个人配置，仅可使用授权的共享模型。" : "个人模型使用自己的账户付费，切换默认模型不会影响已提交的任务。";
  const available = state.shared_channels;
  const status = !available.configured ? "管理员尚未配置共享视频接口。" : !available.enabled ? "共享视频接口暂未启用。" :
    !state.access.shared ? "共享视频接口未授权。" : "";
  $("access-note").textContent = permissions + status;
  $("notice").textContent = !channelList().length ?
    (personal ? "添加视频模型后即可生成视频。" : "暂无视频模型，请联系管理员授权。") :
    !validEngine(defaultEngine()) ? "请选择默认视频模型。" : "切换后自动保存，下次创作时生效。";
}

async function refresh(force = false) {
  if (!force && (busy || loading || document.hidden)) return;
  const seq = ++ticket;
  loading = true;
  try {
    let live = initialState();
    if (!live) {
      const reply = await fetch("/api/my-config/state", { signal: AbortSignal.timeout(15000), cache: "no-store" });
      if (reply.status === 401) return location.replace("/login");
      if (!reply.ok) throw new Error("暂时无法刷新配置，请稍后重试。");
      live = await reply.json();
    }
    if (seq !== ticket || (!force && busy)) return;
    if (state && state.me.name !== live.me.name) return location.reload();
    if (!live.access.personal) {
      $("supplier-dialog").close();
      $("model-dialog").close();
    }
    const signature = (s) => JSON.stringify([s.access,s.today,s.channels,s.models,s.shared_channels,s.default_channel,s.needs_choice]);
    if (force || !state || signature(live) !== signature(state)) {
      state = live;
      draw();
    }
  } finally { if (seq === ticket) loading = false; }
}

async function run(action, dialog = "") {
  if (busy) return;
  busy = true;
  ticket++;
  loading = false;
  const err = dialog ? dialog + "-error" : "problem";
  report(err);
  const form = dialog && $(dialog + "-dialog");
  const area = form || document.querySelector(".config-page");
  area.inert = true;
  try { await action(); }
  catch (error) {
    if (!dialog) draw();
    const target = form?.open ? err : "problem";
    report(target, error.message);
    $(target).scrollIntoView({ block: "nearest" });
  } finally {
    area.inert = false;
    busy = false;
  }
}
function makeDefault(m) {
  if (!m) return;
  run(async () => {
    if (m.category === "video" && m.shared) await send("/api/my-config/default", { channel: m.id });
    else await send("/api/my-config/connections/default", { id: m.id, revision: m.revision });
    await refresh(true);
    $("notice").textContent = categories[m.category] + "默认模型已更新。";
    requestAnimationFrame(() => $("pick-" + m.category)?.focus({ preventScroll: true }));
  });
}

function openSupplier(row = null, kind = "video") {
  editingSupplier = row;
  nextCategory = kind;
  $("supplier-form").reset();
  $("supplier-title").textContent = row ? "编辑供应商" : "添加供应商";
  $("supplier-name").value = row?.name || "";
  $("endpoint").value = row?.base_url || "";
  $("secret").placeholder = row ? "留空保留现有密钥 " + row.masked : "粘贴服务商提供的密钥";
  $("remove-supplier").hidden = !row;
  $("save-supplier").textContent = row ? "保存修改" : "保存并添加模型";
  $("endpoint").oninput();
  report("supplier-error");
  $("supplier-dialog").showModal();
  $("supplier-dialog").scrollTop = 0;
  $("supplier-name").focus();
}
$("endpoint").oninput = () => {
  const moved = editingSupplier && $("endpoint").value.trim() !== editingSupplier.base_url;
  $("secret").required = !editingSupplier || moved;
  $("secret-note").textContent = moved ? "更换地址需重新填写密钥，会更新该供应商下所有模型。" :
    editingSupplier ? "更换密钥会更新该供应商下所有模型。" : "密钥加密保存，同一供应商的模型共用这把密钥。";
};
function submitSupplier(action) {
  const old = editingSupplier;
  const body = { id: old?.id || "", revision: old?.revision || "" };
  if (action === "save") Object.assign(body, { name: $("supplier-name").value.trim(), base_url: $("endpoint").value.trim(), api_key: $("secret").value });
  run(async () => {
    const { id } = await send("/api/my-config/suppliers/" + action, body);
    $("supplier-dialog").close();
    await refresh(true);
    if (!old && supplierById(id)) openModel(supplierById(id), nextCategory);
  }, "supplier");
}
$("new-supplier").onclick = () => openSupplier();
$("supplier-form").onsubmit = (e) => { e.preventDefault(); submitSupplier("save"); };
$("supplier-dialog").onclose = () => { $("secret").value = ""; };
$("remove-supplier").onclick = () => {
  if (editingSupplier.items.length) return report("supplier-error", "请先移走或删除此供应商下的模型。");
  if (confirm("删除这个供应商和密钥？")) submitSupplier("delete");
};

function openModel(supplier, kind, row = null) {
  editingModel = row;
  $("connection").reset();
  modelSuppliers = suppliers();
  $("supplier").replaceChildren(...modelSuppliers.map((s) => option(s.id, s.name)));
  $("supplier").value = supplier.id;
  $("category").value = kind;
  $("category").disabled = !!row;
  $("model-title").textContent = row ? "编辑模型" : "添加模型";
  $("model-id").value = row?.model || "";
  $("nickname").value = row?.name === row?.model ? "" : row?.name || "";
  $("remove-model").hidden = !row;
  $("save-model").textContent = row ? "保存修改" : "保存并设为默认";
  $("unit-price").value = row?.price || "";
  $("currency").value = row?.currency || "CNY";
  $("connection").querySelector("details").open = false;
  for (const input of document.querySelectorAll("#text-tools input, #image-tools input")) {
    input.checked = (row?.tools || "").split(",").includes(input.value);
  }
  categoryChanged(row);
  $("model-dialog").showModal();
  $("model-dialog").scrollTop = 0;
}
function categoryChanged(row) {
  const kind = $("category").value;
  $("protocol").replaceChildren(...Object.entries(protocols[kind]).map(([id,title]) => option(id,title)));
  const host = new URL(modelSuppliers.find((s) => s.id === $("supplier").value).base_url).hostname;
  if (row) $("protocol").value = row.protocol;
  else if (kind === "video" && ["fastaitoken.com","www.fastaitoken.com","video.fastaitoken.com"].includes(host)) $("protocol").value = "fastai-video";
  else if (kind === "video" && host === "api.x.ai") $("protocol").value = "grok";
  $("price-title").textContent = "预估单价 · 每" + ({text:"次",image:"张",video:"秒"})[kind];
  protocolChanged(row);
}
function protocolChanged(row) {
  const p = $("protocol").value, kind = $("category").value;
  $("text-tools").hidden = kind !== "text";
  $("image-tools").hidden = !["images-edit", "images-multi"].includes(p);
  $("scheme").options[2].hidden = p !== "gemini";
  $("scheme").value = row?.auth || ({ messages: "x-api-key", gemini: "x-goog-api-key" })[p] || "bearer";
  $("address-note").textContent = videoProtocol(p)?.note || ({
    "fastai-video": "将使用此供应商的密钥访问 video.fastaitoken.com。",
    gateway: "使用素材上传接口和 /v1/videos/generations。",
    simple: "使用本站约定的 /v1/videos 格式。",
    gemini: "原生 Gemini 接口将自动补全 /v1beta。",
    "images-edit": "单图编辑需支持 /v1/images/edits。",
    "images-multi": "多图编辑需支持 /v1/images/edits 和 image[]。"
  })[p] || "";
  $("scheme").onchange();
}
function clearCatalog() {
  catalog = null;
  report("model-error");
  renderCatalog();
}
function pickModel(id) {
  $("model-id").value = id;
  renderCatalog();
  $("model-id").focus();
}
function renderCatalog() {
  const p = $("protocol").value;
  const input = $("model-id").value.trim().toLowerCase();
  const simplify = (value) => value.toLowerCase().replace(/[ _-]+/g, "");
  const query = simplify(input);
  const matchesInput = (id) => simplify(id).includes(query);
  const known = suggestions[p] || [];
  // 目录里已经有常用的那个，就不必再提示另一个没列出
  const preset = catalog && known.some((id) => catalog.includes(id)) ? [] : known.filter((id) => matchesInput(id));
  $("suggestions").replaceChildren(el("small", { textContent: "常用 ID" }), ...preset.map((id) => {
    const btn = button(id, () => pickModel(id), "preset");
    btn.setAttribute("aria-pressed", String(input === id));
    return btn;
  }));
  $("suggestions").hidden = !preset.length;
  const list = $("catalog-list");
  list.replaceChildren();
  list.hidden = !catalog?.length;
  $("catalog-note").textContent = catalog ? "供应商返回 " + catalog.length + " 个模型。输入关键词筛选，也可以手填 ID。" :
    preset.length ? "常用 ID 仅供选填，未验证当前供应商权限。" : "读取目录不会提交生成请求，也可以手填模型 ID。";
  if (catalog?.length) {
    const matches = catalog.filter(matchesInput);
    if (!matches.length && preset.length) list.hidden = true;
    else if (!matches.length) list.append(el("small", { textContent: "目录未匹配，可直接填写完整 ID。" }));
    for (const id of matches) list.append(button(id, () => pickModel(id), "catalog-item"));
  }
  if (catalog && preset.length) $("catalog-note").textContent = "供应商返回 " + catalog.length + " 个模型。上方常用 ID 未在目录中列出，请确认账号权限。";
  if (input === "grok" && $("category").value === "video") {
    $("catalog-note").textContent = "grok 通常是系列名。生成视频请确认完整 ID，例如 grok-imagine-video-1.5。";
  }
}
function modelBody() {
  const provider = modelSuppliers.find((s) => s.id === $("supplier").value);
  if (!provider || supplierById(provider.id)?.revision !== provider.revision) {
    throw new Error("供应商已变更，请重新打开配置。");
  }
  const model = $("model-id").value.trim();
  return { id: editingModel?.id || "", revision: editingModel?.revision || "",
    supplier_id: provider.id, supplier_revision: provider.revision, category: $("category").value,
    protocol: $("protocol").value, auth: $("scheme").value, model, name: $("nickname").value.trim() || Array.from(model).slice(0,40).join(""),
    price: $("unit-price").value.trim(), currency: $("currency").value,
    tools: [...document.querySelectorAll("#image-tools:not([hidden]) input:checked, #text-tools:not([hidden]) input:checked")].map((x) => x.value).join(",") };
}
function submitModel(action) {
  run(async () => {
    const body = modelBody();
    if (action === "save" && body.category === "video" && !catalog?.includes(body.model)) {
      const canonical = grokIds.find((id) => id.replaceAll("-", " ") === body.model.toLowerCase());
      if (canonical && (suggestions[body.protocol] || []).includes(canonical)) body.model = canonical;
    }
    if (action === "catalog") {
      clearCatalog();
      $("catalog-note").textContent = "正在读取模型…";
      try {
        catalog = (await send("/api/my-config/catalog", body)).models;
      } finally { renderCatalog(); }
      return;
    }
    await send("/api/my-config/connections/" + action, body);
    $("model-dialog").close();
    await refresh(true);
  }, "model");
}
$("supplier").onchange = () => categoryChanged();
$("category").onchange = () => {
  $("model-id").value = $("nickname").value = $("unit-price").value = "";
  categoryChanged();
};
$("protocol").onchange = () => protocolChanged();
$("scheme").onchange = () => {
  $("scheme-name").textContent = $("scheme").selectedOptions[0].textContent;
  clearCatalog();
};
$("model-id").oninput = renderCatalog;
$("catalog").onclick = () => submitModel("catalog");
$("connection").onsubmit = (e) => { e.preventDefault(); submitModel("save"); };
$("remove-model").onclick = () => {
  if (editingModel && confirm("删除这个模型配置？已有作品会保留。")) submitModel("delete");
};
for (const d of document.querySelectorAll("dialog")) {
  for (const btn of d.querySelectorAll(".close")) btn.onclick = () => d.close();
  d.oncancel = (e) => { if (busy) e.preventDefault(); };
}
$("logout").onclick = () => run(signOut);
$("change-password").onclick = () => {
  $("password-form").reset();
  report("password-error");
  $("password-dialog").showModal();
};
$("password-dialog").onclose = () => $("password-form").reset();
$("password-form").onsubmit = (e) => {
  e.preventDefault();
  const old = $("password-old").value, next = $("password-new").value;
  if (next !== $("password-again").value) return report("password-error", "两次输入的新密码不一样。");
  run(async () => {
    await send("/api/account/password", { old, new: next });
    $("password-dialog").close();
    await refresh(true);
    $("account-note").textContent = "密码已修改，其他设备需要重新登录。";
  }, "password");
};
const syncAccess = () => refresh().catch(() => {});
document.addEventListener("visibilitychange", syncAccess);
setInterval(syncAccess, 12000);
refresh(true).catch((e) => report("problem", e.message));
