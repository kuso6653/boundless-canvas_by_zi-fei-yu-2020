"use strict";

const directory = "/api/admin/users";
const editor = $("editor");
let roster = [], defaultDaily = 10, selected = null, deleting = false, requestId = 0;

function feedback(text, bad = false) {
  $("feedback").hidden = !text;
  $("feedback").textContent = text;
  $("feedback").classList.toggle("problem", bad);
}

function displayGate(open) {
  $("registration").checked = open;
  $("gate-label").textContent = open ? "已开放" : "已关闭";
  $("policy").textContent = open ? "新用户可自行注册，共享接口需要单独授权。" : "仅管理员可以添加用户。已有账号可正常登录。";
}

function accountRow(user) {
  const { name, admin, disabled, shared, daily, today, seen } = user;
  const initial = Array.from(name)[0];
  const hue = admin ? "boss" : "tone" + (Array.from(name).reduce((sum, c) => sum + c.codePointAt(0), 0) % 4);
  const avatar = el("span", { className: "avatar " + hue, ariaHidden: "true" }, initial.toUpperCase());
  const identity = el("div", { className: "identity" }, avatar, el("div", {},
    el("strong", { textContent: name }), el("small", { textContent: admin ? "管理员" : "普通用户" })));
  const status = el("span", { className: "status" }, disabled ? "已停用" : "已启用");
  const rights = el("div", { className: "grants", ariaLabel: "站内授权" });
  for (const [key, title] of [["shared_text","文字"], ["shared_image","图片"], ["shared","视频"]]) {
    if (user[key]) rights.append(el("span", {}, title));
  }
  if (!shared && !user.shared_text && !user.shared_image) rights.append(el("small", {}, "未授权站内资源"));
  const quota = el("div", { className: "usage" }, el("span", { className: "mobile" }, "今日额度 "),
    String(today), el("small", {}, " / " + (daily ?? "不限")));
  if (daily) quota.append(el("progress", { max: daily, value: today, ariaLabel: "今日已用额度" }));
  const activity = el("small", { className: "activity" },
    seen ? (Date.now() / 1000 - seen < 75 && !disabled ? "刚刚" : day(seen * 1000)) : "暂无记录");
  const actions = el("div", { className: "actions" });
  if (admin) actions.append(el("small", {}, "配置文件管理"));
  else {
    const edit = el("button", { className: "quiet edit", ariaLabel: "编辑 " + name }, "编辑");
    const remove = el("button", { className: "quiet remove", title: "删除用户", ariaLabel: "删除 " + name }, icon("bin"));
    edit.onclick = () => showEditor(user);
    remove.onclick = () => showEditor(user, true);
    actions.append(edit, remove);
  }
  return el("article", { className: "line" + (disabled ? " disabled" : ""), ariaLabel: name }, identity, status, rights, quota, activity, actions);
}

function drawUsers() {
  const query = $("search").value.normalize("NFKC").trim().toLowerCase();
  const key = $("filter").value;
  const list = roster.filter((u) => u.name.normalize("NFKC").toLowerCase().includes(query) &&
    (key === "all" || (key === "enabled" && !u.disabled) || (key === "unassigned" && !u.shared && !u.shared_text && !u.shared_image ) || u[key] === true));
  $("count").textContent = list.length === roster.length ? roster.length : list.length + " / " + roster.length;
  $("empty").hidden = !!list.length;
  $("list").replaceChildren(...list.map(accountRow));
}

async function read(url) {
  const res = await fetch(url, { signal: AbortSignal.timeout(15000) });
  if (res.status === 401) location.replace("/login");
  if (res.status === 403) location.replace("/");
  if (!res.ok) throw new Error();
  return res.json();
}

async function refresh(initial) {
  const current = ++requestId;
  const info = initial || await read(directory);
  if (current !== requestId) return;
  defaultDaily = info.default_daily;
  roster = info.users.sort((a, b) => b.admin - a.admin || a.disabled - b.disabled || (b.joined || 0) - (a.joined || 0));
  displayGate(info.registration);
  drawUsers();
  $("add").disabled = $("registration").disabled = false;
}

const caps = ["text_daily","image_daily","video_daily","budget_cny","budget_usd"];
function showEditor(user, remove = false) {
  selected = user;
  deleting = remove;
  $("account").reset();
  $("title").textContent = user ? (remove ? "删除「" : "编辑「") + user.name + "」" : "添加用户";
  $("fields").hidden = $("fields").disabled = remove;
  $("warning").hidden = !remove;
  $("error").hidden = true;
  $("name-row").hidden = $("username").disabled = !!user;
  $("password-label").textContent = user ? "重置密码" : "登录密码";
  $("password").placeholder = user ? "留空保留原密码" : "至少 8 个字符";
  $("password").required = !user;
  $("reset-note").hidden = $("enabled-row").hidden = !user;
  $("daily").value = (user ? user.daily : defaultDaily) ?? "";
  for (const key of ["shared","shared_text","shared_image"]) $(key).checked = !!user?.[key];
  $("count_personal").checked = user?.count_personal ?? true;
  $("caps").open = false;
  for (const key of caps) Object.assign($(key), { value: user?.[key] ?? "", min: 0, max: 100000000, placeholder:"不限" });
  $("enabled").checked = !user?.disabled;
  $("save").textContent = remove ? "确认删除" : user ? "保存修改" : "添加用户";
  editor.showModal();
  (remove ? editor.querySelector("footer .close") : user ? $("daily") : $("username")).focus();
}

$("account").onsubmit = async (event) => {
  event.preventDefault();
  if ($("save").disabled) return;
  const path = selected ? directory + "/" + selected.id + (deleting ? "/delete" : "") : directory;
  const data = {};
  if (!deleting) {
    if (!selected) data.name = $("username").value.trim();
    if ($("password").value) data.password = $("password").value;
    const values = { daily: $("daily").value === "" ? null : +$("daily").value,
      shared: $("shared").checked, disabled: !$("enabled").checked };
    for (const key of ["shared_text","shared_image","count_personal"]) values[key] = $(key).checked;
    for (const key of caps) values[key] = $(key).value === "" ? null : Number($(key).value);
    for (const [key, value] of Object.entries(values)) {
      if (selected?.[key] !== value) data[key] = value;
    }
    if (!Object.keys(data).length) return editor.close();
  }
  $("error").hidden = true;
  $("save").disabled = true;
  try {
    const result = await send(path, data);
    const name = selected?.name || result.name;
    editor.close();
    if (!selected) { $("search").value = ""; $("filter").value = "all"; }
    feedback((deleting ? "已删除" : selected ? "已更新" : "已添加") + "「" + name + "」。");
    await refresh().catch(() => feedback("操作已完成，列表未能更新，请刷新页面。", true));
  } catch (err) {
    $("error").textContent = err.message;
    $("error").hidden = false;
  } finally {
    $("save").disabled = false;
  }
};

editor.oncancel = (e) => { if ($("save").disabled) e.preventDefault(); };
editor.onclose = () => { $("password").value = ""; };
editor.querySelectorAll(".close").forEach((btn) => { btn.onclick = () => { if (!$("save").disabled) editor.close(); }; });
$("add").onclick = () => showEditor(null);
$("search").oninput = $("filter").onchange = drawUsers;
$("registration").onchange = async (event) => {
  const toggle = event.target, enabled = toggle.checked;
  requestId++;
  toggle.disabled = true;
  try {
    const result = await send("/api/admin/registration", { enabled });
    displayGate(result.enabled);
    feedback("");
  } catch (err) {
    displayGate(!enabled);
    feedback(err.message, true);
  } finally {
    toggle.disabled = false;
  }
};
$("logout").onclick = async () => {
  try { await send("/api/logout"); location.replace("/login"); } catch (err) { feedback(err.message, true); }
};

async function init() {
  state = initialState() || await read("/api/state?summary=1");
  $("me").textContent = state.me.name;
  await refresh(state.directory);
  delete state.directory;
  // 从其他页面回来时更新刚注册的用户，保留正在填写的表单。
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !editor.open && !$("registration").disabled) {
      refresh().catch(() => feedback("暂时无法更新用户列表，请刷新页面。", true));
    }
  });
}

init().catch(() => feedback("用户列表加载失败，请刷新页面重试。", true));
