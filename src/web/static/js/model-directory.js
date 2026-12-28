"use strict";

// 个人配置和管理员共享配置共用列表、默认选择及两个弹窗。两端只通过各自的接口读取凭据。
function modelDirectory({ site = false, data, rows, refresh, invalidate }) {
  const root = site ? "/api/admin" : "/api/my-config";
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
  const suppliers = () => data()?.suppliers || [];
  const supplierById = (id) => suppliers().find((s) => s.id === id);
  const selected = (category) => !site && category === "video" ? defaultEngine() : data()?.defaults?.[category];
  const titleOf = (m) => m.name && m.name !== m.model ? [m.name, m.model].filter(Boolean).join(" · ") : m.model || m.name || categories[m.category];
  const kindIcon = { text: "edit", image: "image", video: "film" };
  let editingSupplier = null, editingModel = null, nextCategory = "video", modelSuppliers = [];
  let busy = false, catalog = null;

  function report(id, message = "") {
    $(id).textContent = message;
    $(id).hidden = !message;
  }
  function diagnostics(item) {
    const result = checks.get(item.id);
    const got = result?.revision === item.revision ? result : item.checked;
    const line = el("div", { className: "check-line", role: "status" });
    const video = item.category === "video";
    const generated = video && (item.last_success || item.learned);
    const add = (text, tone = "") => {
      const part = el("span", { textContent: text });
      if (tone) part.dataset.tone = tone;
      line.append(part);
      return part;
    };
    // 旧版未区分目录缺失与模型未列出，不能凭旧结果推断具体原因。
    const legacy = got?.ok === null && !got.catalog;
    const detail = legacy ? "上次未能确认模型，请重新测试。" : got?.detail || "尚未测试";
    const tone = got?.ok === false ? "bad" : got?.catalog === "unavailable" || got?.ok === null ? "warn" :
      got?.ok === true ? "good" : "";
    const test = add(detail, tone);
    if (got?.at) test.title = "上次测试 " + day(got.at * 1000);
    if (generated) {
      add(item.last_success ? "上次生成成功 · " + day(item.last_success * 1000) : "曾成功生成视频", "good");
    } else if (got?.catalog === "unlisted") {
      add("可尝试生成，费用以服务商为准。");
    } else if (video && got?.catalog === "matched") {
      add("尚无成功出片记录");
    }
    return line;
  }

  function draw() {
    const canEdit = site || state.access.personal;
    const all = site ? data().models : rows();
    const groups = suppliers().map((s) => ({ ...s, items: all.filter((m) => m.supplier === s.id) }));
    const shared = all.filter((m) => m.shared);
    if (shared.length) groups.push({ id: "shared", name: "管理员共享", items: shared, shared: true });
    const picks = [], list = [];
    let count = 0;
    for (const [kind, label] of Object.entries(categories)) {
      const current = all.find((m) => m.category === kind && selected(kind) === m.id);
      const select = el("select", { id: "pick-" + kind, ariaLabel: label + "默认模型" });
      for (const group of groups) {
        const items = group.items.filter((m) => m.category === kind && m.enabled !== false);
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
      if (canEdit && empty) header.append(button("＋ 添加", (e) => {
        e.preventDefault();
        suppliers().length ? openModel(suppliers()[0], kind) : openSupplier(null, kind);
      }));
      picks.push(el("div", { className: "pick" }, header, select));
    }
    if (!site) $("chosen").textContent = count + " / 3 已配置";
    $("model-picks").replaceChildren(...picks);
    for (const group of groups) {
      const tools = el("div", { className: "actions" });
      if (!group.shared) {
        const edit = button("", () => openSupplier(group), "quiet");
        edit.title = edit.ariaLabel = "编辑供应商 " + group.name;
        edit.append(icon("edit"));
        tools.append(button("＋ 模型", () => openModel(group, "video"), "link"), edit);
      }
      const details = group.shared ? el("small", {}, "按管理员授权使用") :
        el("small", { className: "supplier-origin" },
          el("span", { textContent: new URL(group.base_url).host, title: group.base_url }),
          el("span", { textContent: group.masked }));
      const block = el("section", { className: "vendor" },
        el("header", {}, el("span", { className: "monogram", ariaHidden: "true", textContent: Array.from(group.name)[0].toUpperCase() }),
          el("div", {}, el("h3", { textContent: group.name }), details), tools));
      if (!group.items.length) block.append(el("small", { className: "empty", textContent: "还没有模型，点击「＋ 模型」开始配置。" }));
      for (const item of group.items) {
        const current = selected(item.category) === item.id;
        const tools = el("div", { className: "actions" });
        if (item.enabled !== false) tools.append(current ?
          el("span", { className: "current" }, icon("check"), "默认") : button("设为默认", () => makeDefault(item)));
        if (site) {
          const test = button("测试", () => checkModel(item), "quiet");
          test.ariaLabel = "测试 " + titleOf(item);
          test.title = "仅检查接口，不提交生成任务";
          test.disabled = !!checks.get(item.id)?.pending;
          tools.append(test);
        }
        if (!group.shared) {
          const edit = button("编辑", () => openModel(group, item.category, item), "quiet");
          edit.ariaLabel = "编辑配置 " + titleOf(item);
          tools.append(edit);
        }
        const extra = [];
        const facts = [protocols[item.category]?.[item.protocol], item.price && modelFee(item)];
        if (site) {
          const toggle = el("input", { type: "checkbox", role: "switch", checked: item.enabled,
            ariaLabel: "启用 " + titleOf(item) });
          toggle.onchange = () => run(async () => {
            await send("/api/admin/directory/toggle", { id: item.id, revision: item.revision });
            await refresh(true);
          });
          tools.append(el("label", { className: "switch" }, toggle, item.enabled ? "已启用" : "已停用"));
          if (item.category === "video") {
            if (item.balance != null && !item.checked?.detail?.includes("余额")) facts.push("余额 " + item.balance);
            if (item.learned) facts.push("平时约 " + span(item.typical_s));
          }
          extra.push(diagnostics(item));
        }
        const note = facts.filter(Boolean).join(" · ");
        block.append(el("div", { className: "binding" },
          el("span", { className: "kind " + item.category, textContent: categories[item.category] }),
          el("div", {}, el("strong", { textContent: titleOf(item) }), el("small", { textContent: note })), ...extra, tools));
      }
      list.push(block);
    }
    if (!list.length) list.push(el("p", { className: "empty", textContent: canEdit ?
      "点击「添加供应商」保存接口地址和密钥，再为它添加模型。" : "尚无可用模型，请联系管理员授权。" }));
    $("supplier-list").replaceChildren(...list);
    if (site) $("notice").textContent = "用户已选择的默认模型优先。";
  }

  async function run(action, dialog = "") {
    if (busy) return;
    busy = true;
    invalidate();
    const err = dialog ? dialog + "-error" : "problem";
    report(err);
    const form = dialog && $(dialog + "-dialog");
    const area = form || document.querySelector(site ? ".channels" : ".config-page");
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
  const checks = new Map();
  async function checkModel(item) {
    const { id, revision } = item;
    if (checks.get(id)?.pending) return;
    checks.set(id, { revision, pending: true, detail: "正在测试…" });
    draw();
    try {
      const result = await send("/api/admin/directory/test", { id, revision });
      checks.set(id, { ...result, revision, at: Date.now() / 1000 });
      if (item.category === "video") {
        checks.delete(id);
        await refresh(true);
      }
    } catch (e) { checks.set(id, { revision, ok: false, detail: e.message }); }
    draw();
  }

  function makeDefault(m) {
    if (!m) return;
    run(async () => {
      if (site) await send("/api/admin/directory/default", { id: m.id, revision: m.revision });
      else if (m.category === "video" && m.shared) await send("/api/my-config/default", { channel: m.id });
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
    $("supplier-title").textContent = (row ? "编辑" : "添加") + (site ? "共享供应商" : "供应商");
    if (site) $("endpoint-hint").textContent = "文字和图片需公网 HTTPS 地址。自建视频接口也支持 HTTP。";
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
      const { id } = await send(root + "/suppliers/" + action, body);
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
    $("model-title").textContent = (row ? "编辑" : "添加") + (site ? "共享模型" : "模型");
    $("model-id").value = row?.model || "";
    $("nickname").value = row?.name === row?.model ? "" : row?.name || "";
    $("remove-model").hidden = !row;
    $("save-model").textContent = row ? "保存修改" : site ? "保存并设为共享默认" : "保存并设为默认";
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
    const simple = site && p === "simple";
    $("model-id").required = !simple;
    $("model-id").placeholder = simple ? "可留空，使用服务端默认模型" : "选择下方模型或填写完整 ID";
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
    const preset = known.filter((id) => !catalog?.includes(id) && matchesInput(id));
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
          catalog = (await send(site ? "/api/admin/directory/catalog" : "/api/my-config/catalog", body)).models;
        } finally { renderCatalog(); }
        return;
      }
      const saved = await send((site ? "/api/admin/directory/" : "/api/my-config/connections/") + action, body);
      $("model-dialog").close();
      await refresh(true);
      if (site && action === "save" && body.category === "video") {
        const m = data().models.find((m) => m.id === saved.id && m.revision === saved.revision);
        if (m?.enabled) checkModel(m);
      }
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

  return { draw, run, report, get busy() { return busy; } };
}
