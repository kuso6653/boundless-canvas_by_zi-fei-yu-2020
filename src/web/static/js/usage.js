"use strict";
(() => {
  state = initialState();
  const site = location.pathname === "/admin/models";
  const api = "/api/admin/shared-models";
  const filters = $("filters"), fields = filters.elements, form = $("binding"), f = form.elements;
  const names = { text:"文字", image:"图片", video:"视频" };
  const units = { text:"次", image:"张", video:"秒" };
  const payers = { shared:"共享接口", personal:"个人接口", gpu:"历史本地任务" };
  const statuses = { reserved:"已预留", running:"进行中", done:"已完成", failed:"失败", cancelled:"已取消", unknown:"待核实" };
  const protocols = { text:{ chat:"Chat Completions", responses:"Responses", messages:"Anthropic Messages", gemini:"Gemini 原生" },
    image:{ images: "Images · 文生图", gemini: "Gemini · 原生生图", "images-edit":"Images · 单图编辑", "images-multi":"Images · 多图编辑" } };
  const tools = { vision:"图片理解", inpaint:"局部重绘", outpaint:"扩图", cutout:"去背景" };
  const options = (map) => Object.entries(map).map(([value,textContent]) => el("option",{value,textContent}));
  const group = (className,...children) => el("div",{className},...children);
  const text = (value) => el("small",{textContent:value});
  const strong = (value) => el("strong",{textContent:value});
  const empty = (value) => el("p",{className:"empty",textContent:value});
  let editing, selected, page = 1, version = 0;
  function notice(e, node = $("problem")) {
    node.hidden = !e;
    node.textContent = e?.message || "";
  }
  function guarded(fn) {
    return async (event) => {
      event?.preventDefault();
      const node = event?.currentTarget;
      const target = node?.closest("dialog")?.querySelector(".problem") || $("problem");
      const btn = node?.tagName === "FORM" ? node.querySelector("button[type=submit]") : node;
      if (btn) btn.disabled = true;
      notice(null, target);
      try { await fn(); }
      catch (e) { notice(e,target); }
      finally { if (btn) btn.disabled = false; }
    };
  }
  function action(label, fn) {
    return el("button",{className:"quiet", type:"button", textContent:label, onclick:guarded(fn)});
  }
  async function read(url) {
    const reply = await fetch(url,{cache:"no-store"});
    if (reply.status === 401) location.replace("/login");
    const result = await reply.json();
    if (!reply.ok) throw new Error(result.error);
    return result;
  }

  function connections(data) {
    const list = $("shared-list");
    list.replaceChildren();
    for (const item of data.models) {
      const current = data.defaults[item.category] === item.id;
      async function change(op) {
        if (op === "delete" && !confirm("删除「" + item.name + "」？之前的作品与用量记录会保留。")) return;
        connections(await send(api + "/" + op, {id:item.id, revision:item.revision}));
      }
      const controls = group("actions");
      if (!current && item.enabled) controls.append(action("设为默认", () => change("default")));
      controls.append(action("编辑", () => open(item)), action(item.enabled ? "停用" : "启用", () => change("toggle")),
        action("删除", () => change("delete")));
      list.append(group("connection", el("span",{className:"type " + item.category},names[item.category]),
        group("identity",strong(item.name),text(item.model + " · " + (protocols[item.category]?.[item.protocol] || item.protocol))),
        group("",strong(!item.enabled ? "已停用" : current ? "共享默认" : "已启用"),text(modelFee(item))),
        controls));
    }
    if (!data.models.length) list.append(empty("尚未配置共享文字或图片模型。添加后，请在用户管理中单独授权。"));
  }

  function capabilities() {
    const p = f.protocol.value;
    const keys = f.category.value === "text" ? ["vision"] : ["images","gemini"].includes(p) ? [] : ["inpaint","outpaint","cutout"];
    $("tools").replaceChildren(...keys.map((key) => el("label",{},el("input",{type:"checkbox",value:key,
      checked:!!editing?.tools?.split(",").includes(key)}),tools[key])));
    f.auth.options[2].hidden = p !== "gemini";
    f.auth.value = ({messages:"x-api-key", gemini:"x-goog-api-key"})[p] || "bearer";
    $("unit").textContent = "预估单价 · 每" + units[f.category.value];
    $("hint").textContent = "只勾选该模型支持的能力，读取目录不会生成内容。";
    $("catalog").replaceChildren();
  }
  function category() {
    f.protocol.replaceChildren(...options(protocols[f.category.value]));
    capabilities();
  }
  function open(item) {
    editing = item;
    form.reset();
    $("title").textContent = item ? "编辑共享模型" : "添加共享模型";
    f.category.value = item?.category || "text";
    f.category.disabled = !!item;
    category();
    if (item) {
      f.protocol.value = item.protocol;
      capabilities();
      for (const k of ["name","base_url","model","price","currency","auth"]) f[k].value = item[k] ?? "";
    }
    f.api_key.required = !item;
    f.api_key.placeholder = item ? "已保存 " + item.masked + "，留空保留" : "粘贴服务商提供的密钥";
    notice(null,form.querySelector(".problem"));
    $("editor").showModal();
  }
  function body() {
    return { ...Object.fromEntries(new FormData(form)), id:editing?.id || "", revision:editing?.revision || "",
      category:f.category.value, tools:[...$("tools").querySelectorAll("input:checked")].map((i) => i.value).join(",") };
  }
  $("editor").onclose = () => { f.api_key.value = ""; };
  $("create").onclick = () => open(null);
  f.category.onchange = category;
  f.protocol.onchange = capabilities;
  $("discover").onclick = guarded(async () => {
    $("hint").textContent = "正在读取模型目录…";
    const data = await send(api + "/catalog",body()).catch((e) => { $("hint").textContent = "没有读到目录，可以直接手填模型 ID。"; throw e; });
    $("catalog").replaceChildren(...data.models.map((value) => el("option",{value})));
    $("hint").textContent = "读取到 " + data.models.length + " 个模型，在模型 ID 中选择或手填。";
  });
  form.onsubmit = guarded(async () => {
    connections(await send(api + "/save",body()));
    $("editor").close();
  });

  const verify = $("verify");
  function reconcile(item) {
    selected = item;
    verify.reset();
    verify.elements.actual.readOnly = false;
    verify.elements.result.options[1].disabled = item.status !== "unknown";
    $("actual-title").textContent = "已核实实扣金额 · " + item.currency;
    $("audit-info").textContent = [item.owner,item.model,unitsText(item),item.id].join(" · ");
    notice(null,verify.querySelector(".problem"));
    $("audit").showModal();
  }
  verify.elements.result.onchange = () => {
    const failed = verify.elements.result.value === "failed";
    verify.elements.actual.readOnly = failed;
    verify.elements.actual.value = failed ? "0" : "";
  };
  verify.onsubmit = guarded(async () => {
    await send("/api/usage/" + selected.id + "/reconcile", { ...Object.fromEntries(new FormData(verify)),currency:selected.currency });
    $("audit").close();
    await refresh(page);
  });
  for (const node of document.querySelectorAll(".close")) node.onclick = () => node.closest("dialog").close();
  function unitsText(row) {
    return names[row.category] + " " + row.quantity + " " + units[row.category] + (row.tokens != null ? " · " + row.tokens + " tokens" : "");
  }
  async function refresh(n = 1) {
    const signal = ++version;
    const query = new URLSearchParams(new FormData(filters));
    query.set("everyone", String(site));
    query.set("page", n);
    const data = await read("/api/usage?" + query);
    if (signal !== version) return;
    page = data.page;
    fields.day.value = data.day;
    const money = (row,k) => row[k] == null ? (k === "actual" ? "待核对" : "未知") : row.currency + " " + row[k]/data.scale;
    const covered = (row) => row.payer === "shared" && !state.me.admin;      // 用共享接口的人不用管账单
    if (!site) {
      const l = data.limits;
      $("limits").hidden = false;
      $("limits").textContent = "当前每日额度   " + Object.keys(units).map((k) => names[k] + " " +
        (l[k+"_daily"] == null ? "不限" : l[k+"_daily"] + units[k])).join("  ·  ") + "  ·  视频份数 " + (l.daily ?? "不限") +
        "  ·  个人接口" + (l.count_personal ? "计入" : "不计入") + "额度" +
        ["CNY","USD"].map((k) => l["budget_"+k.toLowerCase()] == null ? "" : "  ·  " + k + " 预算 " + l["budget_"+k.toLowerCase()]).join("");
    }
    $("totals").replaceChildren(...data.totals.map((r) => group("total",
      strong(payers[r.payer] + " · " + unitsText(r)),
      ...(r.payer === "gpu" ? [text("站内额度"), text("无外部费用")] : covered(r) ? [text("费用由站点承担")] : [
        text(r.estimate == null ? "没填单价，无法预估" : "预估 " + money(r,"estimate") + (r.unknown ? "，另有 " + r.unknown + " 项没填单价" : "")),
        text([r.actual != null && "已核实 " + money(r,"actual"), r.unverified && r.unverified + " 项待核对账单"].filter(Boolean).join(" · "))]))));
    $("totals").hidden = !data.totals.length;
    const list = $("entries");
    list.replaceChildren();
    for (const r of data.items) {
      const can = r.payer === "personal" ? r.owner === state.me.name : r.payer === "shared" && state.me.admin;
      const settled = r.actual != null, ended = ["done","unknown"].includes(r.status);
      const duration = r.finished && r.started ? Math.max(0,r.finished-r.started).toFixed(1)+" 秒" : "";
      const record = group("entry",group("",strong(r.owner),text(new Date(r.created*1000).toLocaleTimeString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false}))),
        group("",strong(r.model),text(payers[r.payer] + (r.counted ? "" : " · 不计额度"))),
        group("",strong(unitsText(r)),text(duration ? "耗时 " + duration : "")),
        group("",el("span",{className:"status " + r.status},statuses[r.status]),text(r.reason)),
        covered(r) ? group("",text("费用由站点承担")) :
          group("",strong(r.payer === "gpu" ? "站内额度" : r.estimate == null ? "没填单价" : "预估 " + money(r,"estimate")),
            text(r.payer === "gpu" ? "无外部费用" : settled ? "已核实 " + money(r,"actual") : ended ? "实扣待核实" : ["running","reserved"].includes(r.status) ? "—" : "没有费用")),
        can && !settled && ended ? action("核实费用", () => reconcile(r)) : text(""));
      record.title = "任务 " + r.id;
      list.append(record);
    }
    if (!data.items.length) list.append(empty("这一天没有符合条件的调用记录。"));
    $("count").textContent = "共 " + data.count + " 项任务";
    $("page").textContent = page + " / " + data.pages;
    $("prev").disabled = page <= 1;
    $("next").disabled = page >= data.pages;
  }
  markAdmin();
  $("me").textContent = state.me.name;
  if (!site) document.querySelector('.tabs [href="/my-config"]').setAttribute("aria-current", "page");
  if (site) {
    $("heading").textContent = "共享模型与全站用量";
    document.querySelector(".tabs [data-admin]").setAttribute("aria-current", "page");
    $("connections").hidden = fields.owner.hidden = false;
    $("back").textContent = "返回管理";
    $("back").href = "/admin";
    read(api).then(connections).catch((e) => notice(e));
  }
  for (const [key,map] of Object.entries({category:names,status:statuses,payer:payers})) fields[key].append(...options(map));
  fields.payer.querySelector('option[value="gpu"]')?.remove();
  $("logout").onclick = guarded(signOut);
  filters.onsubmit = guarded(() => refresh());
  fields.day.onchange = () => filters.requestSubmit();
  $("reload").onclick = guarded(() => refresh(page));
  $("prev").onclick = () => refresh(page-1).catch((e) => notice(e));
  $("next").onclick = () => refresh(page+1).catch((e) => notice(e));
  refresh().catch((e) => notice(e));
})();
