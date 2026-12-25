"use strict";
// 邀请朋友和管理朋友的面板，放在管理页，只有管理员看得到。公共函数在 common.js。
// 面板开着时每 3 秒自己刷新：谁进来了、谁在做、谁在排队。
(() => {
  const opener = $("friends");
  if (!opener) return;
  const LATER = [[1, "1 天"], [7, "7 天"], [30, "30 天"]];
  const want = { people: 5, days: 7, daily: 10 };
  let data = null, jobs = [], got = 0, timer = 0;
  let fresh = "", codes = {};      // fresh 是刚生成的链接编号；codes 是刚换的口令，关掉面板就忘

  const now = el("section", { className: "now" }), people = el("section"), links = el("section", { className: "links" });
  const none = el("p", { className: "none" });
  const body = el("div", { className: "friends-body" }, none);
  const oops = el("p", { className: "problem", role: "alert", hidden: true });
  const shut = el("button", { type: "button", className: "quiet", ariaLabel: "关闭", title: "关闭（Esc）" }, icon("x"));
  const box = el("dialog", { className: "friends-box" },
    el("header", {}, el("h2", { id: "friends-title", textContent: "朋友" }), shut), oops, body);
  box.setAttribute("aria-labelledby", "friends-title");
  document.body.append(box);

  const complain = (text) => { oops.textContent = text || ""; oops.hidden = !text; delete oops.dataset.lost; };
  const link = (invite) => `${location.origin}/invite#${invite.token}`;

  async function load() {
    const [list, all] = await Promise.all(["/api/friends", "/api/state?everyone=1"].map((url) => fetch(url, { signal: AbortSignal.timeout(15000) })));
    if (list.status === 401) return location.replace("/login");
    if (!list.ok || !all.ok) throw new Error("没读到朋友名单，请稍后再试。");
    [data, { jobs }] = await Promise.all([list.json(), all.json()]);
    got = performance.now();
    draw();
  }

  async function tick() {        // 断网时留着上次的内容，连上了自己恢复
    clearTimeout(timer);
    if (!box.open) return;
    if (!document.hidden) {
      try { await load(); if (oops.dataset.lost) complain(""); }
      catch { if (oops.hidden) { complain("暂时连不上，正在重试。"); oops.dataset.lost = "yes"; } }
    }
    clearTimeout(timer);
    if (box.open) timer = setTimeout(tick, 3000);
  }

  async function copy(text, node) {
    const before = node.textContent;
    try {
      await navigator.clipboard.writeText(text);
      node.textContent = "复制好了";
    } catch {
      const field = node.parentElement.querySelector("input");
      field?.select();
      node.textContent = "请按 Ctrl+C";
    }
    setTimeout(() => { node.textContent = before; }, 1800);
  }

  function press(text, action, { look = "calm", ask } = {}) {
    const node = el("button", { type: "button", className: look, textContent: text });
    node.addEventListener("click", async () => {
      if (ask && !sure(node, ask)) return;
      complain("");
      node.disabled = true;
      try { await action(node); } catch (e) { complain(e.message); }
      node.disabled = false;
    });
    return node;
  }

  const field = (value, label) => {
    const node = el("input", { type: "text", readOnly: true, value, ariaLabel: label });
    node.addEventListener("focus", () => node.select());
    return node;
  };

  function pick(label, value, options, change) {
    const node = el("select", {}, ...options.map(([v, text]) => el("option", { value: v, textContent: text })));
    node.value = value;
    node.addEventListener("change", () => change(Number(node.value)));
    return el("label", {}, el("span", { textContent: label }), node);
  }

  function maker() {
    const go = press("生成邀请链接", async () => {
      fresh = (await send("/api/invites", { ...want })).id;
      await load();
      links.querySelector(".invite.fresh input")?.focus();
    }, { look: "main" });
    return el("section", { className: "maker" },
      el("p", { textContent: "生成一个链接发给朋友，对方填个昵称就能进来用。朋友能传图出片，不能开关显卡，也看不到别人的作品。" }),
      el("div", { className: "maker-row" },
        pick("能进几个人", want.people, [1, 2, 3, 5, 10, 20].map((n) => [n, `${n} 人`]), (v) => { want.people = v; }),
        pick("链接多久失效", want.days, LATER, (v) => { want.days = v; }),
        pick("每人每天", want.daily, [3, 5, 10, 20, 50].map((n) => [n, `${n} 条`]), (v) => { want.daily = v; }), go));
  }

  function inviteRow(i) {
    return el("li", { className: i.id === fresh ? "invite fresh" : "invite" },
      el("div", { className: "copy" }, field(link(i), "邀请链接"), press("复制链接", (n) => copy(link(i), n), { look: i.id === fresh ? "main" : "calm" })),
      el("p", {}, `已进来 ${i.used} 人，还能进 ${i.people - i.used} 人，${day(i.expires * 1000)} 失效`,
        press("停用", async () => { await send(`/api/invites/${i.id}/stop`); await load(); }, { look: "quiet", ask: "确定停用？" })));
  }

  // ---------- 谁在做，谁在排队 ----------

  const who = (j) => (j.mine ? "你" : j.owner);
  const soon = (s) => span(Math.max(1, s - (performance.now() - got) / 1000));

  function jobRow(j) {
    const doing = j.status === "running", done = doing && j.steps ? Math.round((j.step / j.steps) * 100) : 0;
    const when = j.stopping ? "正在取消" : doing ? (done ? `做到 ${done}%，还要约 ${soon(j.remaining_s)}` : `正在准备，还要约 ${soon(j.remaining_s)}`)
      : j.remaining_s ? `前面 ${j.ahead} 条，约 ${soon(j.remaining_s)} 后做好` : "等显卡开机";
    const row = el("li", { className: doing ? "job doing" : "job" }, el("img", { src: media(j, "frame"), alt: "" }),
      el("div", { className: "who" }, el("strong", { textContent: `${who(j)}${doing ? "，正在做" : "，排队中"}` }),
        el("p", { textContent: j.prompt, title: j.prompt }), el("span", { textContent: when })));
    if (!j.stopping) row.append(press("取消", async () => { await send(`/api/jobs/${j.id}/cancel`); await load(); }, { look: "quiet", ask: "确定取消？" }));
    if (doing) row.append(el("div", { className: "ruler" })), row.lastChild.style.setProperty("--done", done);
    return row;
  }

  function doings(f) {       // 名字下面那行：现在在干什么
    const mine = jobs.filter((j) => j.owner === f.name), wait = mine.filter((j) => j.status === "queued").length;
    const bits = [];
    if (f.disabled) bits.push("已停用");
    else if (f.seen && Date.now() / 1000 - f.seen < 75) bits.push("现在在线");
    if (mine.some((j) => j.status === "running")) bits.push("正在做 1 条");
    if (wait) bits.push(`${wait} 条在排队`);
    bits.push(f.total ? `今天 ${f.today} 条，一共 ${f.total} 条，最近 ${day(f.last * 1000)}` : `${day(f.joined * 1000)} 进来，还没做过`);
    return bits.join("，");
  }

  function strip(f) {        // 最近做好的几条，点开在新标签页看
    const made = jobs.filter((j) => j.owner === f.name && j.status === "done" && j.video).slice(0, 5);
    return made.length ? [el("div", { className: "strip" }, ...made.map((j) => el("div", {}, el("a", { href: media(j, "video"), target: "_blank", rel: "noopener", title: j.prompt, ariaLabel: `看这条：${j.prompt}` },
      el("img", { src: media(j, "frame"), alt: "" })), press("删除", async () => { await send(`/api/jobs/${j.id}/delete`); await load(); }, { look: "quiet", ask: "确定删除？" }))))] : [];
  }

  function friendRow(f) {
    const change = async (what) => { await send(`/api/friends/${f.id}`, what); if (people.contains(document.activeElement)) document.activeElement.blur(); await load(); };
    const steps = [...new Set([3, 5, 10, 20, 50, f.daily])].sort((a, b) => a - b);
    const daily = pick(`${f.name} 每天能做几条`, f.daily, steps.map((n) => [n, `每天 ${n} 条`]), (v) => change({ daily: v }).catch((e) => complain(e.message)));
    daily.querySelector("span").className = "sr";
    const row = el("li", { className: f.disabled ? "friend off" : "friend" },
      el("div", { className: "who" }, el("strong", { textContent: f.name }),
        el("span", { textContent: doings(f) })),
      daily,
      press("重发口令", async () => { codes[f.id] = (await send(`/api/friends/${f.id}/code`)).code; draw(); },
        { look: "quiet", ask: "旧口令会失效，确定？" }),
      f.disabled ? press("恢复", () => change({ disabled: false }), { look: "quiet" })
        : press("停用", () => change({ disabled: true }), { look: "quiet", ask: "确定停用？" }), ...strip(f));
    if (codes[f.id]) {
      row.append(el("div", { className: "copy" }, field(codes[f.id], `${f.name} 的新口令`), press("复制口令", (n) => copy(codes[f.id], n), { look: "main" }),
        el("p", { textContent: "只显示这一次，发给对方在登录页输入。" })));
    }
    return row;
  }

  function draw() {
    if (!body.contains(people)) {      // 有朋友了就先看人，没有就先发邀请；打开之后不再换位置
      const make = maker();
      body.replaceChildren(...(data.friends.length ? [now, people, make, links] : [make, links, now, people]));
    }
    const busy = jobs.filter(active).sort((a, b) => (a.status === "queued") - (b.status === "queued") || a.ahead - b.ahead);
    paint(now, busy.map((j) => [j.id, j.status, j.stopping, j.step, j.ahead, j.remaining_s]), () => [el("h3", { textContent: "现在" }),
      busy.length ? el("ul", {}, ...busy.map(jobRow)) : el("p", { className: "none", textContent: "没有人在做视频。" })]);
    paint(people, [data.friends.map((f) => [f.id, f.daily, codes[f.id], doings(f)]), jobs.map((j) => [j.id, j.video])], () => [
      el("h3", { textContent: data.friends.length ? `朋友 ${data.friends.length} 人` : "朋友" }),
      data.friends.length ? el("ul", {}, ...data.friends.map(friendRow))
        : el("p", { className: "none", textContent: "还没有人进来。朋友打开链接、填好昵称后，会出现在这里。" })]);
    paint(links, [data.invites, fresh], () => (data.invites.length ? [el("h3", { textContent: "能用的链接" }), el("ul", {}, ...data.invites.map(inviteRow))] : []));
  }

  function paint(part, facts, make) {      // 内容没变就不动；正在选、正等确认的时候也不动，下一轮再说
    const key = JSON.stringify(facts), using = part.contains(document.activeElement) && document.activeElement.matches("select");
    if (part.dataset.key === key || (part.dataset.key && (using || part.querySelector(".armed")))) return;      // 正等着点第二下确认时不重画
    const all = [...part.querySelectorAll("button, a, input")], at = all.indexOf(document.activeElement), top = body.scrollTop;
    part.dataset.key = key;
    part.replaceChildren(...make());
    if (at >= 0) part.querySelectorAll("button, a, input")[at]?.focus({ preventScroll: true });
    body.scrollTop = top;
  }

  opener.addEventListener("click", async () => {
    complain("");
    fresh = "";
    codes = {};
    for (const part of [now, people, links]) delete part.dataset.key;
    none.textContent = "正在读取";
    body.replaceChildren(none);
    box.showModal();
    tick();
  });
  shut.addEventListener("click", () => box.close());
  box.addEventListener("close", () => { clearTimeout(timer); codes = {}; opener.focus(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) tick(); });
  box.addEventListener("pointerdown", (e) => { if (e.target === box) box.close(); });
  // 面板开着时，按键、粘贴和拖放不要传到后面的页面
  for (const kind of ["keydown", "keyup", "paste", "copy", "cut", "drop", "dragenter", "dragover", "wheel"]) box.addEventListener(kind, (e) => e.stopPropagation());

  const waiting = setInterval(() => {     // 页面第一次拿到状态后才知道是不是管理员
    if (!state) return;
    clearInterval(waiting);
    opener.hidden = !state.me.admin;
  }, 150);
})();
