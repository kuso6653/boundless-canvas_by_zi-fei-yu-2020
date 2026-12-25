"use strict";
const form = document.getElementById("login");
const code = document.getElementById("code");
const show = document.getElementById("show");
const enter = document.getElementById("enter");
const problem = document.getElementById("problem");

function peek(open) {
  code.type = open ? "text" : "password";
  show.textContent = open ? "隐藏" : "显示";
  show.ariaLabel = open ? "隐藏口令" : "显示口令";
  show.ariaPressed = String(open);
}
show.addEventListener("click", () => { peek(code.type === "password"); code.focus(); });

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  problem.hidden = true;
  if (!code.value.trim()) return code.focus();
  enter.disabled = true;
  let text = "连不上服务，请稍后再试。";
  try {
    const reply = await fetch("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": "login" },
      body: JSON.stringify({ code: code.value }),
    });
    if (reply.ok) {
      peek(false);      // 换回密码框再离开，浏览器才会问要不要记住
      return location.replace("/");
    }
    text = (await reply.json()).error || text;
  } catch { /* 用上面的默认提示 */ }
  enter.disabled = false;
  problem.textContent = text;
  problem.hidden = false;
  code.select();
});
