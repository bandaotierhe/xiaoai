/* 小艾 · 前端。零框架零依赖：SSE 流式渲染 + 交付件卡片 + 能力面板。 */
const $ = (s, r = document) => r.querySelector(s);
const stream = $("#stream"), input = $("#input"), atts = $("#atts");
function lsGet(k, d = null) { const v = localStorage.getItem("xiaoai." + k); if (v !== null) return v; const old = localStorage.getItem("cxy." + k); if (old !== null) { localStorage.setItem("xiaoai." + k, old); localStorage.removeItem("cxy." + k); } return old ?? d; }
function lsSet(k, v) { localStorage.setItem("xiaoai." + k, v); }
let sessions = JSON.parse(lsGet("sessions") || "{}");
let sid = lsGet("sid") || newSid();
let busy = false, pending = [], aborter = null;
let brand = { name: "小艾", mark: "艾" };
let liveNodes = {};   // sid -> 正在生成的回复节点；切走再切回来时原样接回，生成过程不丢
let filesNow = [];    // 当前对话输出目录里的文件（右侧「会话文件」抽屉）
let filesOpen = lsGet("filesOpen") === "1";

function newSid() { const s = "s" + Date.now().toString(36); lsSet("sid", s); return s; }
function cur() { return sessions[sid] || (sessions[sid] = { title: "新对话", msgs: [] }); }
function save() { lsSet("sessions", JSON.stringify(sessions)); lsSet("sid", sid); renderConvList(); }
function brandName() { return brand.name || "小艾"; }
function brandMark() { return brand.mark || brandName().slice(0, 1); }

/* ---------- 渲染 ---------- */
function esc(s) { return String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
function md(s) {
  let h = esc(s);
  h = h.replace(/```([\s\S]*?)```/g, (_, c) => `<pre>${c.replace(/^\n/, "")}</pre>`);
  h = h.replace(/`([^`\n]+)`/g, "<code>$1</code>");
  h = h.replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>");
  h = h.replace(/^###\s*(.+)$/gm, "<b>$1</b>").replace(/^##\s*(.+)$/gm, "<b>$1</b>");
  return h;
}
function el(html) { const d = document.createElement("div"); d.innerHTML = html; return d.firstElementChild; }

function bubble(role, text, thinking) {
  const m = el(`<div class="msg ${role}"><div class="av">${role === "user" ? "我" : esc(brandMark())}</div>
    <div class="bub"><div class="body"></div><div class="tools"></div><div class="cards"></div></div></div>`);
  m.querySelector(".body").innerHTML = text ? md(text) : "";
  if (thinking) thoughtBlock(m, thinking);
  m.querySelector(".av").textContent = role === "user" ? "我" : brandMark();
  stream.appendChild(m);
  return m;
}
function avatarOf(m) { const a = m.querySelector(".av"); a.textContent = m.classList.contains("user") ? "我" : brandMark(); }
/* 思考过程块：默认展开，可点标题折叠；历史回放也保留 */
function thoughtBlock(parent, text) {
  const t = el(`<details class="think" open><summary><span>💭 思考过程</span><em></em></summary><div class="tw"></div></details>`);
  setThought(t, text || "", false);
  parent.querySelector(".bub").insertBefore(t, parent.querySelector(".body"));
  return t;
}
function setThought(t, text, streaming) {
  t.classList.toggle("streaming", !!streaming);
  t.querySelector(".tw").textContent = text || "";
  t.querySelector("em").textContent = streaming ? "思考中…" : (text ? "点此折叠/展开" : "");
}
function renderHistory() {
  const welcome = $("#welcome");
  stream.innerHTML = "";
  const c = cur(), live = liveNodes[sid];
  if (!c.msgs.length && !live) { stream.appendChild(welcome || el('<div class="welcome" id="welcome"><h1>我是小艾</h1><p>说点什么开始。</p></div>')); return; }
  c.msgs.forEach(m => {
    if (m.role === "system") return;
    const shown = (typeof m.content === "string" ? m.content : "")
      + (m.attachments && m.attachments.length ? ((m.content ? "\n" : "") + "📎 " + m.attachments.map(a => a.name).join("、")) : "");
    const b = bubble(m.role === "user" ? "user" : "bot", shown, m.reasoning || "");
    renderDeliverables(b, m);          // 历史回放也带上图卡和文件卡，切回来不丢成果
  });
  if (live) stream.appendChild(live);   // 这个对话还在生成：把实时节点接回来，过程继续可见
  restoreDeliverables(sid);             // 旧对话消息里没存图：从 outputs 目录把历史产物补显出来
}
async function restoreDeliverables(k) {
  try {
    const j = await (await fetch(`/api/session/${encodeURIComponent(k)}/files`)).json();
    const files = (j && j.files) || [];
    if (!files.length || k !== sid) return;
    const have = new Set();
    (cur().msgs || []).forEach(m => {
      [].concat(m.images || [], m.deliverables || []).forEach(ev => have.add(ev.url || ev.name));
    });
    const missing = files.filter(f => !have.has(f.url) && !have.has(f.name));
    if (!missing.length) return;
    const live = liveNodes[sid];
    const bubs = [...stream.querySelectorAll(".msg.bot")].filter(b => b !== live);
    const cards = bubs.length ? bubs[bubs.length - 1].querySelector(".cards") : null;
    if (!cards) return;
    missing.forEach(f => {
      cards.appendChild(f.is_image ? picCard({ url: f.url }) : fileCard({ url: f.url, name: f.name, kind: f.name.split(".").pop() }));
    });
  } catch (e) { /* 补显失败不打扰，消息本身还在 */ }
}
function renderDeliverables(b, m) {
  const cards = b.querySelector(".cards");
  (m.images || []).forEach(ev => cards.appendChild(picCard(ev)));
  (m.deliverables || []).forEach(ev => cards.appendChild(fileCard(ev)));
}
function renderConvList() {
  const nav = $("#convs"); nav.innerHTML = "";
  Object.entries(sessions).sort((a, b) => (b[1].at || 0) - (a[1].at || 0)).forEach(([k, v]) => {
    const row = el(`<div class="conv ${k === sid ? "on" : ""}" data-k="${k}">
      <span class="ctitle">${esc(v.title || "新对话")}</span>
      <button class="cbtn open" title="打开这条对话的文件目录">📂</button>
      <button class="cbtn ren" title="重命名">✎</button>
      <button class="cbtn del" title="删除这条对话">🗑</button></div>`);
    row.querySelector(".ctitle").onclick = () => openConv(k);
    row.querySelector(".open").onclick = e => { e.stopPropagation(); openSessionDir(k); };
    row.querySelector(".ren").onclick = e => { e.stopPropagation(); renameConv(k); };
    row.querySelector(".del").onclick = e => { e.stopPropagation(); deleteConv(k); };
    nav.appendChild(row);
  });
}
function openConv(k) { sid = k; save(); renderHistory(); loadSessionFiles(); const c = sessions[k]; $("#chatTitle").textContent = c ? (c.title || "新对话") : "新对话"; input.focus(); }
function renameConv(k) {
  const c = sessions[k]; if (!c) return;
  const name = prompt("给这条对话起个新名字：", c.title || "");
  if (name === null) return;
  const t = name.trim(); if (!t) return;
  c.title = t.slice(0, 60); save();
  if (k === sid) $("#chatTitle").textContent = c.title;
}
function deleteConv(k) {
  const c = sessions[k]; if (!c) return;
  if (busy && k === sid) { alert("当前对话正在回复，等它结束或先点停止再删。"); return; }
  if (!confirm(`删除对话「${c.title || "新对话"}」？删了就找不回来了。`)) return;
  delete sessions[k]; delete liveNodes[k];
  if (k === sid) {
    const rest = Object.entries(sessions).sort((a, b) => (b[1].at || 0) - (a[1].at || 0));
    sid = rest.length ? rest[0][0] : newSid();
    if (!sessions[sid]) sessions[sid] = { title: "新对话", msgs: [], at: Date.now() };
    renderConvList(); renderHistory(); $("#chatTitle").textContent = sessions[sid].title || "新对话";
    lsSet("sessions", JSON.stringify(sessions)); lsSet("sid", sid);
  } else { save(); }
}

/* ---------- 收发 ---------- */
async function send(text) {
  text = (text ?? input.value).trim();
  if (busy) return;
  if (!text && !pending.length) return;               // 只粘了图/文件不写字也能直接发
  busy = true; setBusy(true);
  if ($("#welcome")) $("#welcome").remove();
  const c = cur();
  const att = pending.map(p => ({ name: p.name, path: p.path }));
  c.msgs.push({ role: "user", content: text, attachments: att });
  if (c.msgs.length <= 2) { c.title = (text || (att[0] && att[0].name) || "新对话").slice(0, 22); $("#chatTitle").textContent = c.title; }
  c.at = Date.now(); save(); pending = []; atts.innerHTML = "";
  const ub = bubble("user", (text || "") + (att.length ? (text ? "\n" : "") + "📎 " + att.map(a => a.name).join("、") : ""));
  const bot = bubble("bot", "");
  const mySid = sid;                                   // 生成中途用户可能切到别的对话，节点要记在自己名下
  liveNodes[mySid] = bot;
  const body = bot.querySelector(".body"), tools = bot.querySelector(".tools"), cards = bot.querySelector(".cards");
  const caret = el('<span class="caret"></span>'); body.appendChild(caret);
  let answer = "", toolsLog = [], imgEvs = [], think = "", thinkEl = null;
  input.value = ""; input.style.height = "auto";
  try {
    aborter = new AbortController();
    const res = await fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session: sid, messages: c.msgs.map(strip), attachments: att }), signal: aborter.signal });
    const reader = res.body.getReader(), dec = new TextDecoder();
    let buf = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const parts = buf.split("\n\n"); buf = parts.pop();
      for (const p of parts) {
        if (!p.startsWith("data:")) continue;
        let ev; try { ev = JSON.parse(p.slice(5)); } catch { continue; }
        route(ev);
      }
    }
  } catch (e) {
    if (e && e.name === "AbortError")
      tools.appendChild(el('<div class="tl done"><span class="sp"></span><em>已停止</em><b>后台也已收到中断指令（ComfyUI 会在当前步骤边界停下）</b></div>'));
    else tools.appendChild(el(`<div class="tl err">连接中断：${esc(e.message || e)}</div>`));
  } finally { aborter = null; }
  if (thinkEl) { thinkEl.classList.remove("streaming"); setThought(thinkEl, think, false); }
  if (answer.trim() || think.trim() || imgEvs.length)
    c.msgs.push({ role: "assistant", content: answer, reasoning: think, images: imgEvs, deliverables: toolsLog });
  delete liveNodes[mySid];                             // 生成结束：之后切回来走持久化回放，不再挂实时节点
  c.at = Date.now(); save();
  loadSessionFiles();                               // 出图/PPT/文档可能刚落盘，刷新右侧文件抽屉
  caret.remove(); busy = false; setBusy(false); input.focus();
  function route(ev) {
    if (ev.type === "reasoning") {
      if (!thinkEl) thinkEl = thoughtBlock(bot, "");
      think += ev.v; setThought(thinkEl, think, true); scroll();
    }
    else if (ev.type === "text") {
      if (thinkEl) { thinkEl.classList.remove("streaming"); setThought(thinkEl, think, false); }
      answer += ev.v; caret.remove(); body.innerHTML = md(answer); body.appendChild(caret); scroll();
    }
    else if (ev.type === "tool" || ev.type === "gpu" || ev.type === "status" || ev.type === "progress") {
      toolLine(ev); scroll();
    } else if (ev.type === "image") { cards.appendChild(picCard(ev)); imgEvs.push(ev); scroll(); }
    else if (ev.type === "file") { cards.appendChild(fileCard(ev)); toolsLog.push(ev); scroll(); }
    else if (ev.type === "done") { tools.querySelectorAll(".tl").forEach(x => x.classList.add("done")); }
    else if (ev.type === "error") { cards.appendChild(el(`<div class="err">${esc(ev.v)}</div>`)); }
  }
  function toolLine(ev) {
    const label = { draw_image: "生图处理中", make_ppt: "生成 PPT", save_document: "存成交付文档",
      gpu: "显存交接", status: brandName(), progress: "出图中", strata: "对话模型" }[ev.name || ev.type] || ev.name || "状态";
    if (ev.type === "progress") { updateLine(label, ev.detail, false); return; }
    if (ev.type === "status") { updateLine(label, ev.msg, false); return; }
    if (ev.type === "gpu") {
      // 显存交接的文案在 msg 里；ok:false = 该让的没让成，看上去就不一样，且不再转圈
      updateLine(label, (ev.ok === false ? "⚠ " : "") + (ev.msg || ""), ev.state !== "yielding", true);
      return;
    }
    if (ev.state === "start") { updateLine(label, (ev.detail || "") + " · 进行中", false, ev.type === "gpu"); return; }
    updateLine(label, `${ev.detail || ""}${ev.seconds ? "（" + ev.seconds + "s）" : ""}`, ev.state === "done", ev.type === "gpu");
  }
  function updateLine(label, detail, done, gpu) {
    let line = tools.querySelector(`[k="${css(label)}"]`);
    if (!line) { line = el(`<div class="tl ${gpu ? "gpu" : ""}" k="${css(label)}"><span class="sp"></span><em></em><b></b></div>`);
      line.querySelector("em").textContent = label; tools.appendChild(line); }
    line.querySelector("b").textContent = (detail || "").slice(0, 160);
    if (done === true) line.classList.add("done");
    if (done === false && line.classList.contains("done")) line.classList.remove("done");
  }
  function scroll() { stream.scrollTop = stream.scrollHeight; }
}
function css(s) { return s.replace(/[^\w\u4e00-\u9fa5]/g, ""); }
function setBusy(on) {
  busy = !!on;
  const b = $("#send");
  b.textContent = on ? "■ 停止" : "发送 ↑";
  b.classList.toggle("stop", !!on);
  b.disabled = false;
}
async function stopRun() {
  setBusy(false);                                    // 按钮立即回位，不等后台回音
  try {                                              // 叫后端：让 LLM 收手 + 中断 ComfyUI
    await fetch("/api/interrupt", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
  } catch (e) { }
  if (aborter) aborter.abort();                      // 再本地断流
}
function strip(m) {
  const content = m.attachments && m.content && typeof m.content === "string"
    ? m.content : (typeof m.content === "string" ? m.content : "");
  const out = { role: m.role, content };
  if (m.role === "user" && m.attachments && m.attachments.length)
    out.attachments = m.attachments.map(a => ({ name: a.name || "" }));
  if (m.role === "assistant") {
    const imgs = (m.images || []).map(im => ({
      name: im.name || "", size: (im.meta && im.meta.size) || "",
      workflow: (im.meta && im.meta.workflow) || "", prompt: ((im.meta && im.meta.prompt) || "").slice(0, 1500),
    })).filter(im => im.prompt || im.name);
    const files = (m.deliverables || []).map(d => ({ name: d.name || "", kind: d.kind || "" }))
      .filter(d => d.name);
    if (imgs.length) out.images = imgs;
    if (files.length) out.deliverables = files;
  }
  return out;
}
function picCard(ev) {
  const m = ev.meta || {};
  const f = el(`<figure class="pic"><img src="${ev.url}" alt=""><figcaption></figcaption></figure>`);
  f.querySelector("figcaption").textContent = ev.meta
    ? `${m.size || ""} · ${m.seconds || "?"}s · ` + (m.workflow
        ? `工作流 ${m.workflow}`
        : `${m.slg ? "SLG on" : "SLG off"} · ${(m.model || "").split(/[\\/]/).pop()}`)
    : "历史图片 · 点开看大图";
  f.querySelector("img").onerror = function () { this.remove(); f.querySelector("figcaption").textContent = "图没取到：文件可能被清了，或者服务重启过"; };
  if (m.prompt) f.title = "提示词：" + m.prompt;    // 鼠标悬停缩略图可看实际用的提示词
  f.onclick = () => openLightbox(ev.url, m.prompt ? "提示词：" + m.prompt : (ev.name || ""));
  return f;
}
function openLightbox(url, cap) {
  const box = $("#lightbox");
  box.querySelector("span").textContent = cap || "";   // 全文展示，样式里限高可滚动
  box.querySelector("img").src = url;
  box.className = "lightbox on";
}

/* ---------- 右侧会话文件抽屉 ---------- */
async function loadSessionFiles() {
  const k = sid;
  try {
    const j = await (await fetch(`/api/session/${encodeURIComponent(k)}/files`)).json();
    if (k !== sid) return;                            // 中途切了对话，旧结果丢掉
    filesNow = (j && j.files) || [];
  } catch (e) { filesNow = []; }
  renderFilesDrawer();
}
function fmtBytes(n) {
  n = Number(n) || 0;
  return n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB";
}
function fmtMtime(ts) {
  const d = new Date((Number(ts) || 0) * 1000), p = n => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
function renderFilesDrawer() {
  const n = filesNow.length;
  $("#fileCount").textContent = n;
  $("#fileCountTxt").textContent = n ? `${n} 个文件` : "";
  const list = $("#filesList");
  if (!n) {
    list.innerHTML = '<div class="fdempty">这条对话还没有生成文件。<br>出图、做 PPT、存文档后会出现在这里。</div>';
    return;
  }
  list.innerHTML = "";
  [...filesNow].sort((a, b) => (b.mtime || 0) - (a.mtime || 0)).forEach(f => {
    const tag = f.is_image ? "IMG" : String(f.ext || "FILE").toUpperCase().slice(0, 5);
    const it = el(`<div class="fditem">
      <div class="fdthumb">${f.is_image ? `<img src="${esc(f.url)}" alt="" loading="lazy">` : `<span class="ext">${esc(tag)}</span>`}</div>
      <div class="fdmeta"><b></b><span></span></div>
      <div class="fdacts">
        <button class="dl" title="${f.is_image ? "查看大图" : "下载 / 打开"}">${f.is_image ? "🔍" : "⬇"}</button>
        <button class="loc" title="在资源管理器里定位这个文件">📍</button>
        <button class="del" title="删除（真删磁盘文件）">🗑</button>
      </div></div>`);
    it.querySelector("b").textContent = f.name;
    it.querySelector(".fdmeta span").textContent = `${fmtBytes(f.bytes)} · ${fmtMtime(f.mtime)}`;
    const thumb = it.querySelector(".fdthumb");
    if (f.is_image) {
      thumb.onclick = () => openLightbox(f.url, f.name);
      const img = thumb.querySelector("img");
      img.onerror = () => { thumb.innerHTML = '<span class="ext">⚠</span>'; };
    } else {
      thumb.onclick = () => window.open(f.url + "?dl=1", "_blank");
    }
    it.querySelector(".dl").onclick = () => f.is_image ? openLightbox(f.url, f.name) : window.open(f.url + "?dl=1", "_blank");
    it.querySelector(".loc").onclick = () => openSessionDir(sid, f.name);
    it.querySelector(".del").onclick = () => deleteSessionFile(f);
    list.appendChild(it);
  });
}
function setFilesOpen(on) {
  filesOpen = !!on;
  $("#filesDrawer").classList.toggle("on", filesOpen);
  $("#filesBtn").classList.toggle("on", filesOpen);
  lsSet("filesOpen", filesOpen ? "1" : "0");
  loadSessionFiles();                              // 不管展开与否都刷新数量徽标
}
async function openSessionDir(k, name) {
  try {
    const j = await (await fetch(`/api/session/${encodeURIComponent(k)}/open`, { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(name ? { name } : {}) })).json();
    if (!j.ok) alert((name ? "定位文件失败：" : "打开目录失败：") + (j.error || "未知错误"));
  } catch (e) { alert("请求失败：" + (e.message || e)); }
}
async function deleteSessionFile(f) {
  if (!confirm(`删除「${f.name}」？\n会真的从磁盘删掉，删了就找不回来。`)) return;
  try {
    const j = await (await fetch(`/api/session/${encodeURIComponent(sid)}/file/delete`, { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: f.name }) })).json();
    if (!j.ok) { alert("删除失败：" + (j.error || "未知错误")); return; }
  } catch (e) { alert("删除请求失败：" + (e.message || e)); return; }
  loadSessionFiles();
}
function fileCard(ev) {
  const kb = ev.kind === "pptx" ? "PPTX" : (ev.name.split(".").pop() || "FILE").toUpperCase();
  const a = el(`<a class="file" href="${ev.url}?dl=1"><span class="ext">${kb}</span><div><b></b><span></span></div></a>`);
  a.querySelector("b").textContent = ev.name;
  a.querySelector("span:last-child").textContent = `${(ev.slides || 0) ? ev.slides + " 页 · " : ""}${Math.round((ev.bytes || 0) / 1024)} KB`;
  return a;
}

/* ---------- 附件 ---------- */
function pastedFiles(e) {
  const cd = e.clipboardData || window.clipboardData;
  if (!cd) return [];
  let files = [...(cd.files || [])];
  if (!files.length && cd.items) {
    for (const it of cd.items) {
      if (it.kind === "file") { const f = it.getAsFile(); if (f) files.push(f); }
    }
  }
  return files;
}
function namePasted(f, i) {
  let name = String(f.name || "").trim();
  const mime = f.type || "";
  if (!name || /^image\.(png|jpe?g|webp|gif)$/i.test(name)) {
    const ext = mime.includes("jpeg") ? "jpg" : mime.includes("webp") ? "webp" : mime.includes("gif") ? "gif"
      : mime.includes("png") ? "png" : mime.includes("pdf") ? "pdf" : mime.includes("plain") ? "txt"
      : (mime.split("/")[1] || "bin").slice(0, 8);
    const d = new Date(), p = n => String(n).padStart(2, "0");
    name = `粘贴-${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}${i ? "-" + (i + 1) : ""}.${ext}`;
  }
  return new File([f], name, { type: mime || "application/octet-stream" });
}
async function attach(files) {
  for (const f of files) {
    if (f.size > 8 * 1024 * 1024) { alert("文件太大（>8MB），先压缩一下"); continue; }
    const b64 = await new Promise(r => { const fr = new FileReader(); fr.onload = () => r(fr.result.split(",")[1]); fr.readAsDataURL(f); });
    const j = await (await fetch("/api/upload", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: f.name, data_base64: b64 }) })).json();
    if (j.ok) { pending.push(j); atts.appendChild(chip(j)); }
  }
}
function chip(j) {
  const c = el(`<div class="att">${j.is_image ? `<img src="${j.url}" style="height:20px;border-radius:4px">` : "📎"}${esc(j.name)}<button>×</button></div>`);
  c.querySelector("button").onclick = () => { pending = pending.filter(p => p.path !== j.path); c.remove(); };
  return c;
}

/* ---------- 模型切换 ---------- */
async function loadModels() {
  const sel = $("#modelSel"); if (!sel) return;
  try {
    const j = await (await fetch("/api/models")).json();
    sel.innerHTML = '<option value="">对话模型</option>' + (j.models || []).map(m => {
      const st = String(m.state || "");
      const need = /needed|未下载|缺少|缺失/.test(st);
      const tag = m.selected ? " · 当前" : (need ? " · 未下载文件" : "");
      return `<option value="${esc(m.id)}"${m.selected ? " selected" : ""}${need ? " disabled" : ""}>${esc(m.title)}${tag}</option>`;
    }).join("");
  } catch { /* 服务没起来就算了，轮询会再救回来 */ }
}
$("#modelSel").onchange = async e => {
  const sel = e.target, id = sel.value;
  if (!id) return;
  const opt = sel.options[sel.selectedIndex], keep = opt.textContent;
  sel.disabled = true; opt.textContent = keep + " · 切换中…";
  try {
    const j = await (await fetch("/api/model/switch", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ model: id }) })).json();
    if (!j.ok) alert("切换失败：" + (j.error || "未知错误") + "\n（Strata 可能正在启动中，稍等再试）");
  } catch (err) { alert("切换请求断了：" + (err.message || err)); }
  finally { sel.disabled = false; loadModels(); poll(); }
};

/* ---------- 状态 ---------- */
async function poll() {
  try {
    const s = await (await fetch("/api/status")).json();
    brand = { name: s.name || "小艾", mark: (s.brand && s.brand.mark) || (s.name || "小艾").slice(0, 1) };
    $("#brandName").textContent = brand.name;
    $(".mark").textContent = brand.mark;
    document.title = brand.name + " · 本地智能助理";
    stream.querySelectorAll(".msg.bot").forEach(avatarOf);
    const w = $("#welcome h1"); if (w) w.textContent = `我是${brand.name}`;
    dot("#dLlm", s.strata.alive, s.strata.loaded ? "已加载" : "未加载");
    dot("#dComfy", s.comfy.alive, s.comfy.alive ? "在线" : "未启动");
    const v = s.vram || {};
    if (v.available) { $("#vramBar").style.width = Math.round(v.used / v.total * 100) + "%";
      $("#vramTxt").textContent = `显存 ${Math.round(v.used / 1024)} / ${Math.round(v.total / 1024)} GB`; }
  } catch { dot("#dLlm", false); dot("#dComfy", false); }
}
function dot(sel, ok, t) { const d = $(sel); d.className = "dot " + (ok ? "ok" : "no"); if (t) d.title = t; }
async function skills() {
  const s = await (await fetch("/api/skills")).json();
  $("#capScore").textContent = `${s.passed}/${s.total}`;
  $("#capList").innerHTML = s.rows.map(r => `<div class="cap ${r.ok ? "ok" : "no"}"><i></i>
    <div><b>${esc(r.skill)}</b><p>${esc(r.need)} · ${esc(r.detail || "")}</p></div></div>`).join("");
}

/* ---------- 出图工作流 ---------- */
function wfMsg(text, cls) {
  const m = $("#wfMsg");
  if (!m) return;
  m.textContent = text || "";
  m.className = "wfmsg" + (cls ? " " + cls : "");
}
async function postWf(path, body) {
  return await (await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}) })).json();
}
async function loadWorkflows() {
  try {
    const j = await (await fetch("/api/workflows")).json();
    $("#wfNow").textContent = (j.active_name || "内置").slice(0, 14);
    const list = $("#wfList");
    if (!list) return;
    list.innerHTML = "";
    (j.workflows || []).forEach(w => {
      const row = el(`<div class="wfrow${w.active ? " on" : ""}"><div class="wfmeta"><b></b><span></span></div><div class="wfbtns"></div></div>`);
      const kind = w.kind === "builtin" ? "" : (w.kind === "ui" ? " · 界面工作流" : (w.kind === "api" ? " · API 工作流" : " · 无效"));
      row.querySelector("b").textContent = (w.name || "") + kind;
      row.querySelector(".wfmeta span").textContent = (w.summary || "") + (w.error ? "（" + w.error + "）" : "");
      const btns = row.querySelector(".wfbtns");
      if (w.active) {
        const em = document.createElement("em"); em.textContent = "正在使用"; btns.appendChild(em);
      } else if (w.kind !== "invalid") {
        const b = document.createElement("button"); b.textContent = "使用";
        b.onclick = () => selectWorkflow(w.id, w.name); btns.appendChild(b);
      }
      if (w.deletable) {
        const b = document.createElement("button"); b.className = "del"; b.textContent = "删除";
        b.onclick = () => deleteWorkflow(w); btns.appendChild(b);
      }
      list.appendChild(row);
    });
  } catch (e) { wfMsg("读取工作流列表失败：" + (e.message || e), "err"); }
}
async function selectWorkflow(id, name) {
  const j = await postWf("/api/workflows/select", { id });
  if (!j.ok) { wfMsg("切换失败：" + (j.error || "未知错误"), "err"); return; }
  wfMsg("已切换到「" + (name || id) + "」，下一张图开始使用。", "ok");
  loadWorkflows();
}
async function deleteWorkflow(w) {
  if (!confirm(`删除工作流「${w.name}」？\n只删小艾 workflows 目录里的这份 JSON。`)) return;
  const j = await postWf("/api/workflows/delete", { id: w.id });
  if (!j.ok) { wfMsg("删除失败：" + (j.error || "未知错误"), "err"); return; }
  wfMsg("已删除「" + w.name + "」", "ok");
  loadWorkflows();
}
async function loadComfyWorkflows() {
  const sel = $("#wfComfySel");
  if (!sel) return;
  try {
    const j = await (await fetch("/api/workflows/comfy")).json();
    const rows = j.workflows || [];
    if (!rows.length) { sel.innerHTML = '<option value="">（没找到 ComfyUI 保存的工作流）</option>'; return; }
    sel.innerHTML = '<option value="">从 ComfyUI 已保存工作流导入…</option>' +
      rows.map(r => `<option value="${esc(r.name)}">${esc(r.title)}</option>`).join("");
  } catch { sel.innerHTML = '<option value="">读取 ComfyUI 工作流失败</option>'; }
}

/* ---------- ComfyUI 官方模板 ---------- */
let wfoTimer = null;
async function loadOfficialTemplates() {
  const box = $("#wfoList");
  if (!box) return;
  const q = ($("#wfoSearch") && $("#wfoSearch").value.trim()) || "";
  const typ = $("#wfoType") ? $("#wfoType").value : "image";
  const lo = $("#wfoLocalOnly") ? $("#wfoLocalOnly").checked : true;
  try {
    const params = new URLSearchParams({ q, type: typ, local_only: lo ? "1" : "0", limit: "80" });
    const j = await (await fetch("/api/workflows/official?" + params.toString())).json();
    if (!j.ok) { box.innerHTML = ""; wfoMsg(j.error || "读取官方模板失败", "err"); return; }
    const rows = j.templates || [];
    if (!rows.length) { box.innerHTML = '<div class="mhint">没有匹配的官方模板；可以换个关键词或类型</div>'; wfoMsg("共 0 个结果", ""); return; }
    box.innerHTML = "";
    rows.forEach(t => {
      const row = el(`<div class="wfrow"><div class="wfmeta"><b></b><span></span></div><div class="wfbtns"><button>使用</button></div></div>`);
      row.querySelector("b").textContent = t.title || t.name;
      const bits = [];
      if (t.models && t.models.length) bits.push("模型：" + t.models.slice(0, 3).join(" / "));
      if (t.description) bits.push(t.description);
      if (t.tags && t.tags.length) bits.push("标签：" + t.tags.slice(0, 4).join("、"));
      row.querySelector(".wfmeta span").textContent = bits.join(" · ");
      row.title = t.name + (t.description ? " — " + t.description : "");
      row.querySelector("button").onclick = () => importOfficial(t, row);
      box.appendChild(row);
    });
    const shown = rows.length, total = j.total || shown;
    wfoMsg(`共 ${total} 个结果` + (total > shown ? `，显示前 ${shown} 个（输入关键词缩小范围）` : ""), "");
  } catch (e) { box.innerHTML = ""; wfoMsg("读取官方模板失败：" + (e.message || e), "err"); }
}
function wfoMsg(text, cls) {
  const m = $("#wfoMsg");
  if (!m) return;
  m.textContent = text || "";
  m.className = "wfmsg" + (cls ? " " + cls : "");
}
async function importOfficial(t, row) {
  const btn = row.querySelector("button");
  if (btn) { btn.disabled = true; btn.textContent = "转换中…"; }
  wfoMsg(`正在转换官方模板《${t.title || t.name}》…`);
  try {
    const j = await postWf("/api/workflows/official/import", { name: t.name });
    if (!j.ok) { wfoMsg("导入失败：" + (j.error || "未知错误"), "err"); return; }
    const extra = (j.models && j.models.length) ? `（所需模型：${j.models.join("、")}）` : "";
    wfoMsg(`已切换使用官方模板《${j.title || j.name}》${extra}`, "ok");
    loadWorkflows();
  } catch (e) { wfoMsg("导入失败：" + (e.message || e), "err"); }
  finally { if (btn) { btn.disabled = false; btn.textContent = "使用"; } }
}

/* ---------- 设置（Strata / ComfyUI 目录） ---------- */
let setupInfo = null;
function setupPayload() {
  return {
    strata_root: $("#setStrataDir").value.trim(),
    strata_base: $("#setStrataBase").value.trim(),
    comfy_root: $("#setComfyDir").value.trim(),
    comfy_base: $("#setComfyBase").value.trim(),
  };
}
function setSetupMsg(text, cls) {
  const m = $("#setupMsg");
  if (!m) return;
  m.textContent = text || "";
  m.className = "mmsg" + (cls ? " " + cls : "");
}
function updateSetupBadge(j) {
  const em = $("#setupDot");
  if (!em) return;
  if (j && j.ok) { em.textContent = "已就绪"; em.className = "ok"; }
  else { em.textContent = "待配置"; em.className = "warn"; }
}
function setupBits(item, kind) {
  const bits = [];
  if (kind === "strata") {
    if (item.launch) {
      const launcher = item.launcher || (item.layout === "portable" ? "portable.py" : "launch.py");
      bits.push(launcher + " ✓");
    }
    if (item.layout === "portable") bits.push("Strata-T8 便携版");
    if (item.python) bits.push("runtime Python ✓");
    if (item.selected) bits.push("当前模型 " + item.selected);
    if (item.profiles) bits.push(item.profiles + (item.layout === "portable" ? " 个模型配置" : " 个模型档案"));
  } else {
    if (item.main) bits.push("main.py ✓");
    if (item.python) bits.push("Python ✓");
    if (item.layout) bits.push(item.layout === "portable" ? "便携包" : item.layout === "venv" ? "venv" : "仓库版");
  }
  return bits;
}
function renderHint(el, item, kind) {
  if (!el) return;
  const root = item.root !== undefined ? item.root : item.path;
  if (!root) { el.className = "mhint"; el.textContent = "还没填写目录"; return; }
  const ok = item.valid !== undefined ? item.valid : item.ok;
  const errs = item.errors || (item.error ? [item.error] : []);
  if (!ok) { el.className = "mhint err"; el.textContent = "✗ " + (errs.join("；") || "目录无效"); return; }
  const bits = setupBits(item, kind);
  if (item.alive !== undefined) bits.push(item.alive ? "服务在线" : "服务未启动（小艾会自动拉起）");
  if (item.note) bits.push(item.note);
  el.className = "mhint ok";
  el.textContent = "✓ " + (bits.join(" · ") || "目录可用");
}
function fillSetup(j) {
  setupInfo = j;
  $("#setStrataDir").value = (j.strata && j.strata.root) || "";
  $("#setStrataBase").value = (j.strata && j.strata.base) || "http://127.0.0.1:18080";
  $("#setComfyDir").value = (j.comfy && j.comfy.root) || "";
  $("#setComfyBase").value = (j.comfy && j.comfy.base) || "http://127.0.0.1:8188";
  renderHint($("#strataHint"), j.strata || {}, "strata");
  renderHint($("#comfyHint"), j.comfy || {}, "comfy");
  updateSetupBadge(j);
}
async function openSetup(preset) {
  setSetupMsg("");
  $("#strataCand").innerHTML = ""; $("#comfyCand").innerHTML = "";
  $("#setupModal").classList.add("on");
  if (preset) { fillSetup(preset); return; }
  try {
    const j = await (await fetch("/api/setup")).json();
    fillSetup(j);
  } catch (e) { setSetupMsg("读取配置失败：" + (e.message || e), "err"); }
}
async function detectSetup(what) {
  const box = $(what === "strata" ? "#strataCand" : "#comfyCand");
  box.innerHTML = "";
  const wait = document.createElement("div");
  wait.className = "mhint";
  wait.textContent = "正在扫描磁盘和运行中的进程…";
  box.appendChild(wait);
  try {
    const j = await postWf("/api/setup/detect", { what });
    box.innerHTML = "";
    const rows = j[what] || [];
    if (!rows.length) {
      box.appendChild(el('<div class="mhint">没自动找到，请点「浏览…」或手动粘贴目录路径</div>'));
      return;
    }
    rows.forEach(r => {
      const row = el('<div class="mcandrow"><div><b></b><span></span></div><button>使用</button></div>');
      row.querySelector("b").textContent = r.path + (r.running ? "（正在运行）" : "");
      const bits = setupBits(r, what);
      row.querySelector("span").textContent = bits.join(" · ") || "可用";
      row.querySelector("button").onclick = () => {
        $(what === "strata" ? "#setStrataDir" : "#setComfyDir").value = r.path;
        if (r.base) $(what === "strata" ? "#setStrataBase" : "#setComfyBase").value = r.base;
        renderHint($(what === "strata" ? "#strataHint" : "#comfyHint"),
          { root: r.path, valid: r.ok, ...r, alive: !!r.running }, what);
        setSetupMsg("已填入，点「保存并应用」生效", "ok");
      };
      box.appendChild(row);
    });
  } catch (e) {
    box.innerHTML = "";
    const errBox = document.createElement("div");
    errBox.className = "mhint err";
    errBox.textContent = "检测失败：" + (e.message || e);
    box.appendChild(errBox);
  }
}
async function browseFor(inputSel, kind, title) {
  setSetupMsg("已弹出选择框，请在弹出的窗口里选择目录…");
  try {
    const j = await postWf("/api/setup/browse", { title });
    if (j.cancelled) { setSetupMsg(""); return; }
    if (!j.ok) { setSetupMsg(j.error || "打开选择框失败", "err"); return; }
    $(inputSel).value = j.path;
    setSetupMsg("已选择，点「检测」或「保存并应用」", "");
  } catch (e) { setSetupMsg("打开选择框失败：" + (e.message || e), "err"); }
}
function renderSetupCheck(item, kind) {
  const box = $(kind === "strata" ? "#strataHint" : "#comfyHint");
  renderHint(box, {
    root: item.path, valid: item.ok, errors: item.errors, python: item.python, selected: item.selected,
    profiles: item.profiles, layout: item.layout, launcher: item.launcher,
    main: item.main, alive: item.alive, note: item.note,
  }, kind);
}
async function checkSetup() {
  setSetupMsg("检测中…");
  try {
    const j = await postWf("/api/setup/check", setupPayload());
    if (j.strata && j.strata.base) $("#setStrataBase").value = j.strata.base;
    if (j.comfy && j.comfy.base) $("#setComfyBase").value = j.comfy.base;
    renderSetupCheck(j.strata || {}, "strata");
    renderSetupCheck(j.comfy || {}, "comfy");
    if (j.ok) {
      const text = [];
      text.push(j.strata.alive ? "Strata 在线" : "Strata 未启动（小艾会自动拉起）");
      text.push(j.comfy.alive ? "ComfyUI 在线" : "ComfyUI 未启动（小艾会自动拉起）");
      setSetupMsg("检查通过：" + text.join(" · "), "ok");
    } else setSetupMsg("还没配置好：请看上面每一项的提示", "err");
  } catch (e) { setSetupMsg("检测失败：" + (e.message || e), "err"); }
}
async function saveSetup() {
  const btn = $("#setupSave");
  btn.disabled = true;
  setSetupMsg("正在保存并应用…");
  try {
    const j = await postWf("/api/setup/save", setupPayload());
    if (!j.ok) { setSetupMsg(j.error || "保存失败", "err"); return; }
    fillSetup(j);
    setSetupMsg("已保存并生效，模型和出图服务地址已更新。", "ok");
    loadModels(); poll(); skills(); loadWorkflows();
  } catch (e) { setSetupMsg("保存失败：" + (e.message || e), "err"); }
  finally { btn.disabled = false; }
}
async function initSetup() {
  try {
    const j = await (await fetch("/api/setup")).json();
    updateSetupBadge(j);
    if (!j.ok) {
      await openSetup(j);
      setSetupMsg("欢迎使用小艾！首次运行请先选择 Strata 与 ComfyUI 的安装目录（可以点「自动检测」）", "");
    }
  } catch (e) { /* 服务没起来就算了 */ }
}

/* ---------- 事件 ---------- */
$("#send").onclick = () => { busy ? stopRun() : send(); };
input.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); if (!busy) send(); } });
input.addEventListener("input", () => { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 230) + "px"; });
$("#newConv").onclick = () => { sid = newSid(); sessions[sid] = { title: "新对话", msgs: [], at: Date.now() }; renderConvList(); renderHistory(); loadSessionFiles(); $("#chatTitle").textContent = "新对话"; input.focus(); lsSet("sessions", JSON.stringify(sessions)); lsSet("sid", sid); };
document.querySelectorAll(".asks button").forEach(b => b.onclick = () => { input.value = b.textContent; send(); });
document.querySelectorAll(".skills [data-pre]").forEach(b => b.onclick = () => { input.value = b.dataset.pre; input.focus(); });
$("#fileInput").onchange = e => attach(e.target.files);
addEventListener("paste", e => {
  const files = pastedFiles(e);
  if (!files.length) return;                           // 纯文本粘贴照常进输入框
  e.preventDefault();
  attach(files.map(namePasted));
});
addEventListener("dragover", e => e.preventDefault());
addEventListener("drop", e => { e.preventDefault(); if (e.dataTransfer.files.length) attach(e.dataTransfer.files); });
$("#wfBtn").onclick = () => {
  const p = $("#wfPanel"), on = !p.classList.contains("on");
  p.classList.toggle("on", on);
  if (on) { $("#capPanel").classList.remove("on"); wfMsg(""); wfoMsg(""); loadWorkflows(); loadComfyWorkflows(); loadOfficialTemplates(); }
};
$("#wfClose").onclick = () => $("#wfPanel").classList.remove("on");
$("#wfoSearch").addEventListener("input", () => { clearTimeout(wfoTimer); wfoTimer = setTimeout(loadOfficialTemplates, 250); });
$("#wfoType").onchange = () => loadOfficialTemplates();
$("#wfoLocalOnly").onchange = () => loadOfficialTemplates();
$("#wfOpenDir").onclick = async () => {
  const j = await postWf("/api/workflows/open", {});
  if (!j.ok) wfMsg("打开目录失败：" + (j.error || "未知错误"), "err");
};
$("#wfFile").onchange = async e => {
  const f = e.target.files && e.target.files[0]; e.target.value = "";
  if (!f) return;
  wfMsg("正在解析并导入 " + f.name + "…");
  try {
    const txt = await f.text();
    const j = await postWf("/api/workflows/upload", { name: f.name, content: txt });
    if (!j.ok) { wfMsg("导入失败：" + (j.error || "未知错误"), "err"); return; }
    wfMsg("已导入「" + j.name + "」，点「使用」即可切换。", "ok");
    loadWorkflows();
  } catch (err) { wfMsg("上传失败：" + (err.message || err), "err"); }
};
$("#wfImportBtn").onclick = async () => {
  const sel = $("#wfComfySel"), name = sel.value;
  if (!name) { wfMsg("先选一个 ComfyUI 已保存的工作流", "err"); return; }
  wfMsg("正在导入并转换 " + name + "…");
  try {
    const j = await postWf("/api/workflows/import", { name });
    if (!j.ok) { wfMsg("导入失败：" + (j.error || "未知错误"), "err"); return; }
    wfMsg("已导入「" + j.name + "」为 API 工作流，点「使用」即可切换。", "ok");
    loadWorkflows();
  } catch (e) { wfMsg("导入失败：" + (e.message || e), "err"); }
};
$("#capBtn").onclick = () => { $("#wfPanel").classList.remove("on"); $("#capPanel").classList.toggle("on"); skills(); };
$("#capClose").onclick = () => $("#capPanel").classList.remove("on");
$("#reload").onclick = skills;
$("#startComfy").onclick = async e => {
  const btn = e.currentTarget; btn.textContent = "启动中…（首次可能要 1-2 分钟）";
  try {
    const j = await (await fetch("/api/comfy/start", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" })).json();
    btn.textContent = "拉起 ComfyUI";
    if (j && j.error) alert("拉起 ComfyUI 失败：" + j.error);
    else if (j && j.alive === false) alert("ComfyUI 没起来，看 logs/comfyui.log");
  } catch (err) { btn.textContent = "拉起 ComfyUI"; alert("拉起 ComfyUI 失败：" + (err.message || err)); }
  skills(); poll();
};
$("#wakeLlm").onclick = async () => { await fetch("/api/gpu/wake", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }); skills(); };
$("#killBtn").onclick = async () => {
  if (!confirm("关闭小艾后台？\n会停掉小艾、出图 ComfyUI 和对话模型 Strata，并释放显存。")) return;
  const btn = $("#killBtn"); btn.disabled = true; btn.textContent = "正在关闭并释放显存…";
  let j = null;
  try {
    j = await (await fetch("/api/shutdown", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" })).json();
  } catch (e) { /* 连接被关掉也说明后端退出了 */ }
  const lines = [], d = (j && j.detail) || {};
  if (j && d.comfyui) {
    const c = d.comfyui;
    if (c.stopped) lines.push("ComfyUI：已停止（PID " + (c.killed || []).map(x => x.pid).join(", ") + "）");
    else if (c.freed) lines.push("ComfyUI：权重已从显存卸载");
    else lines.push("ComfyUI：" + (c.note || c.error || "未在运行"));
  }
  if (j && d.strata && Object.keys(d.strata).length) {
    const s = d.strata;
    if (s.ok) lines.push("Strata：" + (s.killed && s.killed.length ? "已停止（PID " + s.killed.map(x => x.pid).join(", ") + "）" : "模型已卸载"));
    else lines.push("Strata：" + (s.error || s.note || "未能停止") + (s.unloaded ? "（已卸载模型释放显存）" : ""));
  }
  const v = (j && j.vram_after) || {};
  if (v.available) lines.push(`显存：当前 ${Math.round(v.used / 1024)} / ${Math.round(v.total / 1024)} GB` + (j.freed_mib ? `（本次释放约 ${(j.freed_mib / 1024).toFixed(1)} GB）` : ""));
  const html = lines.length ? lines.map(esc).join("<br>") : "后台已关闭";
  document.body.innerHTML = `<div class="dead"><div><h2>${esc(brandName())}已收工</h2><p>${html}<br>再用请双击「小艾 启动.bat」</p></div></div>`;
};
$("#setupBtn").onclick = () => openSetup();
$("#setupClose").onclick = () => $("#setupModal").classList.remove("on");
$("#setupCheck").onclick = checkSetup;
$("#setupSave").onclick = saveSetup;
$("#detectStrata").onclick = () => detectSetup("strata");
$("#detectComfy").onclick = () => detectSetup("comfy");
$("#browseStrata").onclick = () => browseFor("#setStrataDir", "strata", "选择 Strata 安装目录（含 launch.py 或 portable.py）");
$("#browseComfy").onclick = () => browseFor("#setComfyDir", "comfy", "选择 ComfyUI 安装目录（含 main.py）");
$("#lightbox").onclick = () => $("#lightbox").className = "lightbox";
addEventListener("keydown", e => {
  if (e.key === "Escape") {
    $("#lightbox").className = "lightbox";
    $("#setupModal").classList.remove("on");
  }
});
$("#filesBtn").onclick = () => setFilesOpen(!filesOpen);
$("#filesClose").onclick = () => setFilesOpen(false);
$("#refreshFiles").onclick = loadSessionFiles;
$("#openDir").onclick = () => openSessionDir(sid);

renderConvList(); renderHistory(); loadModels(); poll(); skills(); loadWorkflows(); setInterval(poll, 8000);
setFilesOpen(filesOpen); initSetup();
input.focus();
