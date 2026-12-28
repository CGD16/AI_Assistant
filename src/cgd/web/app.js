"use strict";

const $ = (id) => document.getElementById(id);
const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};

let socket = null;
let retryDelay = 500;
let sessionId = null; // the session shown by the last snapshot
let active = null; // { id, text, answer, note }
let unsent = null; // sent, but not yet confirmed by the service

// Model output may contain text from anywhere, so it is reduced to harmless formatting.
// Images are excluded because loading one would send its address to another server.
const ALLOWED = {
  ALLOWED_TAGS: ["p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "em", "del", "code",
    "pre", "blockquote", "ul", "ol", "li", "table", "thead", "tbody", "tr", "th", "td", "a"],
  ALLOWED_ATTR: ["href", "start"],
  ALLOWED_URI_REGEXP: /^https?:/i,
};
DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A") {
    node.target = "_blank";
    node.rel = "noopener noreferrer";
  }
});
function showMarkdown(node, text) {
  node.innerHTML = DOMPurify.sanitize(marked.parse(text), ALLOWED);
}

// Messages

function addQuestion(text) {
  document.querySelector(".empty")?.remove();
  $("messages").append(el("div", "question", text));
}

function addAnswer() {
  const answer = el("div", "answer");
  const note = el("p", "note");
  $("messages").append(answer, note);
  return { answer, note };
}

function setNote(note, state, notice) {
  const parts = { cancelled: ["Abgebrochen."], failed: ["Unvollständig."] }[state] ?? [];
  if (notice) parts.push(notice);
  note.textContent = parts.join(" ");
  note.classList.toggle("bad", state === "failed");
}

function startTask(task) {
  addQuestion(task.question);
  active = { id: task.task_id, text: task.text, ...addAnswer() };
  active.note.textContent = "wartet auf das Modell …";
  if (task.thinking !== "no") showThinking(task.thinking);
  if (task.text) renderActive();
  if (unsent === task.question) {
    unsent = null;
    if ($("input").value.trim() === task.question) setInput("");
  }
  updateControls();
  scrollToEnd(true);
}

function showThinking(thinking) {
  active.note.textContent = thinking === "limit"
    ? "Denklimit erreicht, antwortet jetzt direkt …" : "denkt nach …";
}

let renderPending = false;
function renderActive() {
  if (renderPending) return;
  renderPending = true;
  requestAnimationFrame(() => {
    renderPending = false;
    if (!active) return;
    const follow = isAtEnd();
    showMarkdown(active.answer, active.text);
    active.note.textContent = "";
    if (follow) scrollToEnd();
  });
}

function finishTask(event) {
  const follow = isAtEnd();
  showMarkdown(active.answer, active.text);
  setNote(active.note, event.state, event.notice);
  active = null;
  if (event.stats) {
    const { first_text_s, tokens_per_second, context_tokens } = event.stats;
    $("s-speed").textContent = `${number(tokens_per_second)} Tok/s`;
    $("s-start").textContent = `nach ${number(first_text_s, 1)} s`;
    $("s-context").textContent = `${number(context_tokens)} Token`;
  }
  updateControls();
  if (follow) scrollToEnd();
  refreshStatus();
}

function showSnapshot(event) {
  sessionId = event.session_id;
  active = null;
  $("messages").replaceChildren();
  $("s-context").textContent = "–";
  for (const turn of event.turns) {
    addQuestion(turn.question);
    const { answer, note } = addAnswer();
    showMarkdown(answer, turn.answer);
    setNote(note, turn.state, null);
  }
  const wanted = sessionId === null ? "#neu" : `#${sessionId}`;
  if (location.hash !== wanted) history.replaceState(null, "", wanted);
  if (event.active) startTask(event.active);
  else if (!event.turns.length) $("messages").append(el("p", "empty", "Womit kann ich dir helfen?"));
  updateControls();
  markCurrent();
  scrollToEnd(true);
}

const isAtEnd = () => $("scroll").scrollHeight - $("scroll").scrollTop - $("scroll").clientHeight < 60;
const scrollToEnd = () => { $("scroll").scrollTop = $("scroll").scrollHeight; };
const number = (value, digits = 0) =>
  value.toLocaleString("de-DE", { minimumFractionDigits: digits, maximumFractionDigits: digits });

// Connection

const isOpen = () => socket?.readyState === WebSocket.OPEN;
const send = (event) => socket.send(JSON.stringify(event));

function connect() {
  socket = new WebSocket(`ws://${location.host}/ws`);
  socket.onopen = () => {
    retryDelay = 500;
    $("offline").hidden = true;
    attachFromAddress();
    refreshSessions();
    refreshStatus();
  };
  socket.onclose = () => {
    unsent = null; // The next snapshot shows whether it was accepted.
    $("offline").hidden = false;
    updateControls();
    setTimeout(connect, retryDelay);
    retryDelay = Math.min(retryDelay * 2, 5000);
  };
  socket.onmessage = ({ data }) => receive(JSON.parse(data));
}

function receive(event) {
  const mine = active && event.task_id === active.id;
  switch (event.type) {
    case "session.snapshot": showSnapshot(event); break;
    case "task.started": startTask(event.task); break;
    case "task.thinking": if (mine) showThinking(event.thinking); break;
    case "text.delta": if (mine) { active.text += event.text; renderActive(); } break;
    case "task.finished": if (mine) finishTask(event); break;
    case "sessions.changed": refreshSessions(); break;
    case "error":
      unsent = null;
      $("error").textContent = event.message;
      updateControls();
      break;
  }
}

function attachFromAddress() {
  const id = Number(location.hash.slice(1));
  if (Number.isInteger(id) && id > 0) send({ type: "session.attach", session_id: id });
  else if (location.hash === "#neu") send({ type: "session.attach", session_id: null });
  else api("/api/sessions").then((list) =>
    send({ type: "session.attach", session_id: list?.[0]?.id ?? null }));
}

async function api(path) {
  try {
    const response = await fetch(path);
    return response.ok ? await response.json() : null;
  } catch {
    return null;
  }
}

// Sidebar

let sessions = [];
async function refreshSessions() {
  const list = await api("/api/sessions");
  if (!list) return;
  sessions = list;
  $("sessions").replaceChildren(...list.map((s) => {
    const link = el("a", "", s.title);
    link.href = `#${s.id}`;
    link.title = s.title;
    link.append(el("time", "", new Date(s.last_active).toLocaleString("de-DE",
      { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" })));
    return link;
  }));
  markCurrent();
}

function markCurrent() {
  for (const link of $("sessions").children) {
    if (link.hash === `#${sessionId}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  $("title").textContent = sessions.find((s) => s.id === sessionId)?.title ?? "Neues Gespräch";
}

async function refreshStatus() {
  if (document.hidden) return;
  const status = await api("/api/status");
  if (!status) return;
  $("name").textContent = document.title = status.assistant_name;
  const share = status.model_gpu_share;
  const onGpu = share === null || share > 0.999;
  $("s-model").textContent = status.model +
    (share === null ? " (nicht geladen)" : onGpu ? "" : ` (nur ${number(share * 100)} % auf der GPU)`);
  $("s-model").classList.toggle("bad", !onGpu);
  const gpu = status.gpu;
  $("s-memory").textContent = gpu
    ? `${number(gpu.used_mib / 1024, 1)} von ${number(gpu.total_mib / 1024, 1)} GiB` : "nicht lesbar";
  $("s-meter").value = gpu ? gpu.used_mib / gpu.total_mib : 0;
  $("s-load").textContent = gpu ? `${gpu.utilisation} %` : "–";
}
setInterval(refreshStatus, 3000);

// Input

function updateControls() {
  $("send").disabled = !isOpen() || active !== null || unsent !== null;
  $("stop").hidden = active === null;
}

function setInput(text) {
  $("input").value = text;
  fitInput();
}

function fitInput() {
  $("input").style.height = "auto";
  $("input").style.height = `${$("input").scrollHeight + 2}px`;
}

function openMenu(open) {
  $("sidebar").classList.toggle("open", open);
  $("menu").setAttribute("aria-expanded", open);
}

$("form").addEventListener("submit", (event) => {
  event.preventDefault();
  const text = $("input").value.trim();
  if (!text || $("send").disabled) return;
  $("error").textContent = "";
  unsent = text;
  send({ type: "input.text", text, profile: $("reason").checked ? "reason" : "chat" });
  updateControls();
});
$("input").addEventListener("input", fitInput);
$("input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("form").requestSubmit();
  }
});
const stop = () => { if (active && isOpen()) send({ type: "task.cancel", task_id: active.id }); };
$("stop").addEventListener("click", stop);
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if ($("sidebar").classList.contains("open")) openMenu(false);
  else stop();
});
$("new").addEventListener("click", () => { location.hash = "#neu"; openMenu(false); $("input").focus(); });
$("menu").addEventListener("click", () => openMenu(!$("sidebar").classList.contains("open")));
$("sessions").addEventListener("click", () => openMenu(false));
document.querySelector("main").addEventListener("click", (event) => {
  if (!$("menu").contains(event.target)) openMenu(false);
});
window.addEventListener("hashchange", () => {
  $("error").textContent = "";
  if (isOpen()) attachFromAddress();
});

updateControls();
connect();
