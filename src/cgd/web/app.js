"use strict";

const $ = (id) => document.getElementById(id);
const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};

// The published page talks to the service on this computer; the local page to its own server.
const online = document.querySelector("meta[name='cgd-online']") !== null;
let access = null; // { port, token }, only used online
if (online) {
  try {
    access = JSON.parse(localStorage.getItem("cgd-access"));
  } catch { /* unreadable, so connect again */ }
}
const host = () => (online ? `127.0.0.1:${access.port}` : location.host);

let socket = null;
let retryDelay = 500;
let sessionId = null; // the session shown by the last snapshot
let active = null; // { id, text, box, answer, note }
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

function addAnswer(steps) {
  const box = el("div", "steps");
  const answer = el("div", "answer");
  const note = el("p", "note");
  $("messages").append(box, answer, note);
  for (const step of steps ?? []) showStep(box, step);
  return { box, answer, note };
}

const STATES = {
  waiting: "Freigabe nötig", running: "läuft …", ok: "erledigt", error: "fehlgeschlagen",
  denied: "nicht ausgeführt", unknown: "unterbrochen",
};

function showStep(box, step) {
  const id = `step-${step.id}`;
  const card = el("section", `step ${step.state}`);
  card.id = id;
  const head = el("div", "step-head");
  head.append(el("span", "step-title", step.title),
    el("span", "step-state", step.undone ? "rückgängig gemacht" : STATES[step.state]));
  card.append(head);
  const waiting = step.state === "waiting";
  const old = document.getElementById(id);
  if (step.detail) {
    const details = el("details");
    details.open = waiting || (old?.querySelector("details")?.open && old.dataset.state !== "waiting");
    details.append(el("summary", "", "Inhalt"), showDetail(step.detail));
    card.append(details);
  }
  if (step.result && step.state !== "ok") card.append(el("p", "step-result", step.result));
  else if (step.result && !step.can_undo && !step.undone) {
    const details = el("details");
    details.append(el("summary", "", "Ergebnis"), el("pre", "", step.result));
    card.append(details);
  }
  const actions = el("div", "step-actions");
  const action = (label, className, event) => {
    const button = el("button", className, label);
    button.type = "button";
    button.addEventListener("click", () => {
      if (!isOpen()) return;
      $("error").textContent = "";
      for (const b of actions.children) b.disabled = true;
      send({ ...event, step_id: step.id });
    });
    actions.append(button);
  };
  if (step.warning) card.append(el("p", "step-warning", step.warning));
  if (waiting) {
    action("Erlauben", "primary", { type: "approval.decide", decision: "once" });
    if (step.grantable) {
      action("Für diese Aufgabe erlauben", "", { type: "approval.decide", decision: "task" });
    }
    action("Ablehnen", "", { type: "approval.decide", decision: "deny" });
  } else if (step.can_undo) action("Rückgängig", "", { type: "step.undo" });
  if (actions.children.length) card.append(actions);
  card.dataset.state = step.state;

  if (old) old.replaceWith(card);
  else {
    if (step.text_before) {
      const text = el("div", "answer");
      showMarkdown(text, step.text_before);
      box.append(text);
    }
    box.append(card);
  }
  showWaiting();
}

function showDetail(text) {
  const pre = el("pre");
  const isChange = text.startsWith("--- vorher");
  for (const line of text.split("\n")) {
    const kind = isChange ? { "+": "added", "-": "removed" }[line[0]] ?? "" : "";
    pre.append(el("span", kind, `${line}\n`));
  }
  return pre;
}

function stepChanged(event) {
  const follow = isAtEnd();
  const known = document.getElementById(`step-${event.step.id}`);
  if (active && event.task_id === active.id) {
    showStep(active.box, event.step);
    if (!known) {
      active.text = "";
      active.answer.replaceChildren();
    }
    active.note.textContent = event.step.state === "waiting" ? "" : "arbeitet …";
  } else if (known) showStep(null, event.step);
  if (follow) scrollToEnd();
}

let assistantName = "CGD";
function showWaiting() {
  const waiting = document.querySelector(".step.waiting") !== null;
  document.title = waiting ? `Freigabe nötig – ${assistantName}` : assistantName;
}

function setNote(note, state, notice) {
  const parts = { cancelled: ["Abgebrochen."], failed: ["Unvollständig."] }[state] ?? [];
  if (notice) parts.push(notice);
  note.textContent = parts.join(" ");
  note.classList.toggle("bad", state === "failed");
}

function startTask(task) {
  addQuestion(task.question);
  active = { id: task.task_id, text: task.text, ...addAnswer(task.steps) };
  if (task.steps?.at(-1)?.state !== "waiting") active.note.textContent = "wartet auf das Modell …";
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
    const { answer, note } = addAnswer(turn.steps);
    showMarkdown(answer, turn.answer);
    setNote(note, turn.state, null);
  }
  const wanted = sessionId === null ? "#neu" : `#${sessionId}`;
  if (location.hash !== wanted) history.replaceState(null, "", wanted);
  if (event.active) startTask(event.active);
  else if (!event.turns.length) $("messages").append(showStart());
  updateControls();
  showWaiting();
  markCurrent();
  scrollToEnd(true);
}

// What the assistant can do. "…" marks the part that the user fills in.
const FEATURES = [
  ["Im Internet suchen", "Aktuelles mit Quellen", "Suche im Internet nach …"],
  ["Webseite lesen", "Zusammenfassen oder befragen", "Fass mir diese Seite zusammen: …"],
  ["Ordner ansehen", "Was liegt wo?", "Welche Dateien liegen in meinen Downloads?"],
  ["Datei lesen", "Inhalt erklären oder zusammenfassen", "Lies die Datei … und fass sie zusammen."],
  ["Dateien durchsuchen", "Nach Namen oder Inhalt", "Suche in meinen Dokumenten nach …"],
  ["Datei schreiben", "Mit Freigabe und Rückgängig", "Schreibe eine Datei notiz.md mit folgendem Inhalt: …"],
  ["Datei kopieren", "In den Arbeitsordner, mit Freigabe", "Kopiere die Datei … in den Arbeitsordner."],
  ["Verschieben, umbenennen", "Im Arbeitsordner, mit Freigabe", "Benenne im Arbeitsordner die Datei … um in "],
  ["Gründlich nachdenken", "Langsamer, für schwierige Fragen", "Denke gründlich nach: …", true],
];

function showFeatures(box, usable) {
  box.replaceChildren(...FEATURES.map(([title, hint, text, reason]) => {
    const card = el(usable ? "button" : "div", "card");
    card.append(el("strong", "", title), el("span", "", hint));
    if (usable) {
      card.type = "button";
      card.addEventListener("click", () => {
        setInput(text);
        $("reason").checked = Boolean(reason);
        const gap = text.indexOf("…");
        $("input").focus();
        if (gap >= 0) $("input").setSelectionRange(gap, gap + 1);
      });
    }
    return card;
  }));
  return box;
}

function showStart() {
  const start = el("div", "empty");
  start.append(el("p", "", "Womit kann ich dir helfen?"), showFeatures(el("div", "cards"), true));
  return start;
}

const isAtEnd = () => $("scroll").scrollHeight - $("scroll").scrollTop - $("scroll").clientHeight < 60;
const scrollToEnd = () => { $("scroll").scrollTop = $("scroll").scrollHeight; };
const number = (value, digits = 0) =>
  value.toLocaleString("de-DE", { minimumFractionDigits: digits, maximumFractionDigits: digits });

// Connection

const isOpen = () => socket?.readyState === WebSocket.OPEN;
const send = (event) => socket.send(JSON.stringify(event));

function connect() {
  socket = online
    ? new WebSocket(`ws://${host()}/ws`, ["cgd", access.token]) : new WebSocket(`ws://${host()}/ws`);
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
    if (!access && online) return;
    setTimeout(reconnect, retryDelay);
    retryDelay = Math.min(retryDelay * 2, 5000);
  };
  socket.onmessage = ({ data }) => receive(JSON.parse(data));
}

async function reconnect() {
  // A WebSocket does not say why it failed, so ask whether the access is still valid.
  if (online && await api("/api/sessions") === "denied") disconnect("Die Verbindung ist abgelaufen.");
  else connect();
}

function receive(event) {
  const mine = active && event.task_id === active.id;
  switch (event.type) {
    case "session.snapshot": showSnapshot(event); break;
    case "task.started": startTask(event.task); break;
    case "task.thinking": if (mine) showThinking(event.thinking); break;
    case "text.delta": if (mine) { active.text += event.text; renderActive(); } break;
    case "task.step": stepChanged(event); break;
    case "task.finished": if (mine) finishTask(event); break;
    case "sessions.changed": refreshSessions(); break;
    case "error":
      unsent = null;
      $("error").textContent = event.message;
      for (const button of document.querySelectorAll(".step-actions button")) button.disabled = false;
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
    const response = await fetch(online ? `http://${host()}${path}` : path,
      online ? { headers: { Authorization: `Bearer ${access.token}` } } : {});
    if (online && response.status === 401) return "denied";
    return response.ok ? await response.json() : null;
  } catch {
    return null;
  }
}

// Sidebar

let sessions = [];
async function refreshSessions() {
  const list = await api("/api/sessions");
  if (!Array.isArray(list)) return;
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
  if (document.hidden || (online && !access)) return;
  const status = await api("/api/status");
  if (!status?.model) return;
  $("name").textContent = assistantName = status.assistant_name;
  showWaiting();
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

// Connecting the published page

function showWelcome(shown) {
  $("welcome").hidden = !shown;
  $("sidebar").hidden = document.querySelector("main").hidden = shown;
}

function disconnect(message = "") {
  access = null;
  localStorage.removeItem("cgd-access");
  socket?.close();
  $("pair").hidden = true;
  $("how").hidden = false;
  $("pair-error").textContent = message;
  showWelcome(true);
}

async function pair(code, port) {
  $("connect").disabled = true;
  $("pair-error").textContent = "";
  try {
    const response = await fetch(`http://127.0.0.1:${port}/api/site-login`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code }),
    });
    if (!response.ok) return disconnect("Der Code ist abgelaufen. Starte cgd online noch einmal.");
    access = { port, token: (await response.json()).token };
    localStorage.setItem("cgd-access", JSON.stringify(access));
    showWelcome(false);
    connect();
  } catch {
    $("pair-error").textContent =
      "CGD ist nicht erreichbar. Läuft cgd online noch, und hast du den Zugriff im Browser erlaubt?";
  } finally {
    $("connect").disabled = false;
  }
}

function startOnline() {
  // Inside another website, clicks on approvals could be tricked out of the user.
  if (window.top !== window.self) return;
  showFeatures($("features"), false);
  $("disconnect").hidden = false;
  $("disconnect").addEventListener("click", () => disconnect());
  const link = new URLSearchParams(location.hash.slice(1));
  const code = link.get("code");
  const port = Number(link.get("port"));
  if (code && Number.isInteger(port) && port > 0 && port < 65536) {
    history.replaceState(null, "", location.pathname);
    $("pair").hidden = false;
    $("how").hidden = true;
    $("connect").addEventListener("click", () => pair(code, port));
    showWelcome(true);
  } else if (access) reconnect();
  else showWelcome(true);
}

if (online) startOnline();
else connect();
