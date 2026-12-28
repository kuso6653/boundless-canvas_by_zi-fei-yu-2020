"use strict";
(() => {
  state = initialState();
  const site = location.pathname === "/admin/models";
  const filters = $("filters"), fields = filters.elements;
  const names = { text:"文字", image:"图片", video:"视频" };
  const units = { text:"次", image:"张", video:"秒" };
  const payers = { shared:"共享接口", personal:"个人接口", gpu:"历史本地任务" };
  const statuses = { reserved:"已预留", running:"进行中", done:"已完成", failed:"失败", cancelled:"已取消", unknown:"待核实" };
  const options = (map) => Object.entries(map).map(([value,textContent]) => el("option",{value,textContent}));
  const group = (className,...children) => el("div",{className},...children);
  const text = (value) => el("small",{textContent:value});
  const strong = (value) => el("strong",{textContent:value});
  const empty = (value) => el("p",{className:"empty",textContent:value});
  let selected, page = 1, version = 0;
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
    $("heading").textContent = "全站用量与费用";
    document.querySelector(".tabs [data-admin]").setAttribute("aria-current", "page");
    $("connections").hidden = fields.owner.hidden = false;
    $("back").textContent = "返回管理";
    $("back").href = "/admin";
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
