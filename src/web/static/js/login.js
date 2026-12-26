"use strict";
const $ = (id) => document.getElementById(id);
let joining = false;

function peek(visible) {
  $("password").type = visible ? "text" : "password";
  $("show").title = visible ? "隐藏密码" : "显示密码";
  $("show").ariaPressed = String(visible);
}

function setMode(register) {
  if ($("enter").disabled || register === joining) return;
  joining = register;
  $("title").textContent = joining ? "创建账号" : "欢迎回来";
  $("intro").textContent = joining ? "注册后可在「我的配置」查看可用的出片方式。" : "登录后，继续你的创作。";
  $("signin").ariaPressed = String(!joining);
  $("signup").ariaPressed = String(joining);
  $("name").placeholder = joining ? "最多 12 个字" : "输入用户名";
  $("password").value = "";
  $("password").minLength = joining ? 8 : 1;
  $("password").autocomplete = joining ? "new-password" : "current-password";
  $("password").placeholder = joining ? "至少 8 个字符" : "输入密码";
  $("enter").textContent = joining ? "注册并登录" : "登录";
  $("problem").hidden = true;
  peek(false);
  $("name").focus();
}

$("show").onclick = () => { peek($("password").type === "password"); $("password").focus(); };
$("signin").onclick = () => setMode(false);
$("signup").onclick = () => setMode(true);

$("login").onsubmit = async (event) => {
  event.preventDefault();
  if ($("enter").disabled) return;
  $("problem").hidden = true;
  $("enter").disabled = true;
  peek(false);
  const body = { name: $("name").value.trim(), password: $("password").value };
  try {
    const reply = await fetch(joining ? "/api/register" : "/api/login", {
      method: "POST", signal: AbortSignal.timeout(20000),
      headers: { "Content-Type": "application/json", "X-CSRF-Token": "login" },
      body: JSON.stringify(body),
    });
    if (reply.ok) return location.replace(joining ? "/my-config" : "/");
    $("problem").textContent = (await reply.json()).error || "提交失败，请重试。";
  } catch {
    $("problem").textContent = "连不上服务，请稍后再试。";
  }
  $("enter").disabled = false;
  $("problem").hidden = false;
};

async function registration() {
  try {
    const reply = await fetch("/api/registration", { signal: AbortSignal.timeout(10000) });
    if (!reply.ok) throw new Error();
    const open = (await reply.json()).enabled;
    $("modes").hidden = !open;
    $("closed").hidden = open;
  } catch {
    $("closed").textContent = "暂时无法读取注册状态，请刷新重试。";
    $("closed").hidden = false;
  }
}
registration();
