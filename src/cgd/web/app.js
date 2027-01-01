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
let active = null; // { id, text, box, answer, note }
let unsent = null; // { text, typed, files }: sent, but not yet confirmed by the service
let attached = []; // { file, path }: files added to the next message; path once uploaded
let uploading = false;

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

function addQuestion(text, id) {
  document.querySelector(".empty")?.remove();
  const question = el("div", "question", withoutFiles(text));
  question.dataset.turn = id;
  const names = [...(text.match(ATTACHED)?.[0] ?? "").matchAll(/\[Anhang: (?:[^\]]*\/)?([^\]]+)\]/g)];
  if (names.length) {
    const files = el("div", "files");
    for (const [, name] of names) files.append(fileChip(name));
    question.append(files);
  }
  $("messages").append(question);
}

// Attached files are named at the end of a message, where the model reads them as well.
const ATTACHED = /(?:\s*\[Anhang: [^\]\n]+\])+$/;
const withoutFiles = (text) => text.replace(ATTACHED, "");

function fileChip(name) {
  const chip = el("span", "file");
  chip.append(el("span", "", name));
  chip.title = name;
  return chip;
}

function addAnswer(steps) {
  const box = el("div", "steps");
  const answer = el("div", "answer");
  const note = el("p", "note");
  $("messages").append(box, answer, note);
  for (const step of steps ?? []) showStep(box, step);
  return { box, answer, note };
}

// Reading aloud

let readButton = null; // of the answer that is read aloud on request
const speaker = new Speaker(() => {
  $("quiet").hidden = !speaker.isActive;
  if (speaker.isSounding) wasHeard = true;
  showListening();
  if (speaker.isActive || !readButton) return;
  readButton.textContent = "Vorlesen";
  readButton = null;
}, (message) => { $("error").textContent = message; }, (part) => listener.expect(part));

function offerReading(answer, text) {
  if (!text.trim()) return;
  const button = el("button", "read", "Vorlesen");
  button.type = "button";
  button.addEventListener("click", () => {
    const isStop = readButton === button;
    speaker.stop();
    if (isStop || recording) return; // the microphone would hear the voice
    $("error").textContent = "";
    readButton = button;
    button.textContent = "Stopp";
    speaker.start();
    speaker.add(text);
    speaker.finish();
  });
  answer.after(button);
}

$("quiet").addEventListener("click", () => speaker.stop());
$("aloud").addEventListener("change", () => {
  if ($("aloud").checked) readActive();
  else speaker.stop();
});
function readActive() {
  if (!active || speaker.isActive || recording) return;
  speaker.start();
  speaker.add(active.text);
}

// Conversation mode

// The conversation happens by voice alone, so entering the stage opens the microphone and turns
// reading aloud on. Leaving it restores what was set before.
let chatSettings = null; // { listens, aloud } while the stage is open
const stage = new Stage(glow, (isOpen) => {
  $("error").textContent = "";
  isCalled = false;
  if (isOpen) {
    openMenu(false);
    chatSettings = { listens: listener.isActive, aloud: $("aloud").checked };
    if (recording) stopRecording(true); // the text waits in the input field
    $("aloud").checked = true;
    readActive();
  } else {
    $("aloud").checked = chatSettings.aloud; // what is being said now is still finished
  }
  listener.setDirect(isOpen);
  isHeard = false;
  const listens = isOpen || chatSettings.listens;
  if (listens && !listener.isActive) listener.start();
  else if (!listens) listener.stop();
  speaker.lower(false);
  speaker.hold(false);
  if (!isOpen) chatSettings = null;
  $("stage-toggle").textContent = isOpen ? "Zurück zur Chat-Ansicht" : "Gesprächsmodus";
  $("stage-toggle").title = isOpen ? "Auch mit Escape" : "Freihändig sprechen";
  showListening();
  fitInput();
  scrollToEnd();
});
$("stage-toggle").addEventListener("click", () => {
  stage.toggle();
  if (!stage.isOpen) $("input").focus();
});

/** How bright the face glows, from 0 to 1: with the voice, or pulsing slowly while working. */
function glow() {
  if (speaker.isSounding) return speaker.level;
  return isWorking() ? 0.35 + 0.35 * Math.sin(performance.now() / 450) : 0;
}
const isWorking = () => (active !== null || unsent !== null) && !document.querySelector(".step.waiting");

// Calling the assistant by its name

let isCalled = false; // the name was said, the question is not finished
let nextQuestion = null; // asked by voice while another answer was still being written
let wasHeard = false; // whether any of the current answer has been said
const listener = new NameListener((event) => {
  // In case the microphone hears the loudspeaker, "Ich bin CGD" must not count as a call.
  if (!stage.isOpen && !event.is_stop && speaker.isSaying(assistantName)) return void forgetSpeech();
  isCalled = event.called && !event.command;
  if (!isCalled) isHeard = false;
  if (event.called && asked) asked.isAnswered = true;
  if (event.called) speaker.stop(); // whoever calls wants to be heard, whatever comes next
  if (event.is_name_alone) signal();
  if (event.is_stop) {
    nextQuestion = null;
    stop();
  } else if (event.command && !isDialogOpen()) askNext(event.command);
  showListening();
}, (isSpeech, isLong) => {
  if (isSpeech && !isHeard) {
    // An answer only counts for the request that was there before the user began to speak.
    if (!isCalled) spokenTo = shownRequest();
    else if (spokenTo !== shownRequest()) spokenTo = "";
  }
  isHeard = isSpeech;
  speaker.lower(isSpeech);
  speaker.hold(isLong);
}, (message) => {
  isCalled = false;
  speaker.hold(false);
  speaker.lower(false);
  showListening();
  $("error").textContent = message;
}, () => showListening());

/** Asks at once, or as soon as the answer that is being written has been cancelled. */
function askNext(question) {
  if (asked) answerAloud(question);
  else if (active || unsent) {
    // In a conversation, whoever goes on after a pause continues the same question.
    const begun = nextQuestion ?? unsent?.text ?? active.question;
    nextQuestion = stage.isOpen && !wasHeard ? `${begun} ${question}` : question;
    stop();
  } else ask(question);
}

// Answering approval requests by voice

let asked = null; // the request on the screen: { step, since, heard, problem, isAnswered, hasSpoken }
let spokenTo = ""; // the request that was shown when the user began to speak
let isHeard = false; // whether somebody is speaking
let voiceCritical = false;
let understood = ""; // the last answer, shown for a moment
const answers = new Map(); // what was said to which step, as long as the page is open
const SEEN_MS = 700; // whoever speaks earlier than this has not answered the request

const shownRequest = () => (asked && Date.now() - asked.since > SEEN_MS ? asked.step.approval : "");

function forgetSpeech() {
  listener.forget();
  isHeard = false;
}

/** The service decides whether this was a clear answer, and whether it is enough. */
function answerAloud(text) {
  asked.heard = text;
  asked.problem = "";
  if (spokenTo !== asked.step.approval) {
    return void refuseAnswer("Da war die Frage noch nicht zu sehen. Bitte antworte noch einmal.");
  }
  if (!isOpen()) return;
  asked.isSent = true;
  send({ type: "approval.say", step_id: asked.step.id, approval: asked.step.approval, text: text.slice(0, 2000) });
  showVoice();
}

/** The request stays open. Said aloud only once, as a television could go on talking. */
function refuseAnswer(problem) {
  asked.isSent = false;
  asked.problem = problem;
  showVoice();
  if (asked.hasSpoken) return;
  asked.hasSpoken = true;
  speaker.start();
  speaker.add(problem);
  speaker.finish();
}

function showVoice() {
  const line = document.querySelector(".step.waiting .step-voice");
  if (!line || !asked) return;
  const isOn = listener.isActive;
  line.hidden = !isOn && !asked.heard;
  const isListening = isOn && listener.isReady && recording === null && !speechBusy;
  line.classList.toggle("on", isListening);
  const { voice, grantable, for_session } = asked.step;
  const say = (words) => `„${stage.isOpen ? "" : `Hey ${assistantName}, `}${words}“`;
  let hint = `Sag zum Beispiel ${say("ja, mach das")}, ${say("du darfst das")}${grantable ? `, ${say(`für diese ${for_session ? "Sitzung" : "Aufgabe"} erlauben`)}` : ""} oder ${say("ablehnen")}.`;
  if (voice === "never") hint = `Erlauben geht hier nur per Klick, ${say("ablehnen")} auch per Stimme.`;
  else if (voice === "critical") {
    hint = voiceCritical ? `Kritische Aktion: Sag ausdrücklich ${say("erlauben")} oder ${say("ablehnen")}.`
      : `Kritische Aktion: Erlauben geht nur per Klick, ${say("ablehnen")} auch per Stimme.`;
  }
  const status = isListening ? "Wartet auf deine Antwort. " : isOn ? "Moment … " : "";
  const heard = asked.heard ? `Erkannt: „${asked.heard.slice(0, 120)}“${asked.problem ? ` – ${asked.problem}` : ""}` : "";
  // Only touched when it changes, so that a screen reader does not repeat it.
  for (const [name, text] of [["voice-hint", isOn ? status + hint : ""], ["voice-heard", heard]]) {
    const node = line.querySelector(`.${name}`);
    if (node.textContent !== text) node.textContent = text;
  }
}

/** What is said when a request appears. Critical ones are to be looked at. */
function announcement({ voice, title }) {
  if (!listener.isActive) return "Dafür brauche ich deine Freigabe.\n";
  if (voice === "yes") return `Dafür brauche ich deine Freigabe: ${title.slice(0, 120)}. Soll ich das tun?\n`;
  if (voice === "critical" && voiceCritical) {
    return "Das ist eine kritische Aktion. Prüfe sie auf dem Bildschirm. Zum Fortfahren musst du ausdrücklich „Erlauben“ sagen.\n";
  }
  return "Dafür brauche ich deinen Klick.\n";
}

function showListening() {
  // A recording is meant for the input field.
  const isPaused = recording !== null || speechBusy;
  if (isPaused) isCalled = isHeard = false;
  listener.pause(isPaused);
  listener.setBusy(((active !== null || unsent !== null) && !asked) || speaker.isActive);
  listener.setAsking(asked !== null);
  showVoice();
  const isOn = listener.isActive;
  $("listen").checked = isOn;
  $("listening").classList.toggle("on", isOn && !isPaused);
  $("listening").classList.toggle("called", isCalled);
  if (stage.isOpen) {
    $("listen-text").textContent = understood ? `Verstanden: „${understood.slice(0, 40)}“` : isCalled ? "Ich höre …" : speaker.isSounding ? "Spricht …"
      : isWorking() ? "Denkt nach …" : !isOn ? "Mikrofon ist aus" : isPaused || !listener.isReady ? "Moment …" : "Hört zu";
  } else $("listen-text").textContent = isCalled ? "Ich höre …" : !isOn ? `Auf „Hey ${assistantName}“ hören`
    : isPaused ? "Hört gerade nicht zu" : !listener.isReady ? "Moment …" : `Hört auf „Hey ${assistantName}“`;
}

/** A short sound, because the user may not be looking at the screen. */
function signal() {
  const context = new AudioContext();
  const tone = context.createOscillator();
  const volume = context.createGain();
  tone.frequency.setValueAtTime(660, 0);
  tone.frequency.setValueAtTime(880, context.currentTime + 0.1);
  volume.gain.setValueAtTime(0.12, context.currentTime);
  volume.gain.linearRampToValueAtTime(0, context.currentTime + 0.22);
  tone.connect(volume).connect(context.destination);
  tone.onended = () => context.close();
  tone.start();
  tone.stop(context.currentTime + 0.23);
}

function sendText(text) {
  const profile = $("reason").checked ? "reason" : "chat";
  send({ type: "input.text", text, profile, agent: isAgent() });
}

// Planning takes time, so the switch is only meant for one request.
const isAgent = () => $("agent").getAttribute("aria-pressed") === "true";
const setAgent = (on) => $("agent").setAttribute("aria-pressed", String(on));

$("agent").addEventListener("click", () => {
  setAgent(!isAgent());
  $("input").focus();
});

/** Sends a spoken question at once. What is in the input field stays there. */
function ask(text) {
  if ($("send").disabled) return false;
  $("error").textContent = "";
  unsent = { text, typed: null, files: [], spoken: true };
  wasHeard = false;
  sendText(text);
  updateControls();
  return true;
}

$("listen").addEventListener("change", () => {
  $("error").textContent = "";
  isCalled = false;
  if ($("listen").checked) listener.start();
  else listener.stop();
  showListening();
});

const STATES = {
  waiting: "Freigabe nötig", running: "läuft …", ok: "erledigt", error: "fehlgeschlagen",
  denied: "nicht ausgeführt", unknown: "unterbrochen", interrupted: "durch dich unterbrochen",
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
  let secret = null;
  const action = (label, className, event) => {
    const button = el("button", className, label);
    button.type = "button";
    button.addEventListener("click", () => {
      if (!isOpen()) return;
      $("error").textContent = "";
      const isEntered = secret && event.decision !== "deny";
      if (isEntered && !secret.value) { secret.focus(); return; }
      for (const b of actions.children) b.disabled = true;
      send({ ...event, step_id: step.id, ...(waiting && { approval: step.approval }), ...(isEntered && { secret: secret.value }) });
      if (secret) secret.value = "";
    });
    actions.append(button);
    return button;
  };
  if (step.warning) card.append(el("p", "step-warning", step.warning));
  if (waiting) {
    if (asked?.step.approval !== step.approval) asked = { step, since: Date.now(), heard: "", problem: "" };
    const line = el("p", "step-voice");
    const icon = el("span", "voice-icon", "🎤");
    icon.setAttribute("aria-hidden", "true");
    const heard = el("strong", "voice-heard");
    heard.setAttribute("role", "status");
    line.append(icon, el("span", "voice-hint"), heard);
    card.append(line);
  } else if (asked?.step.id === step.id) {
    // Listening to the answer has silenced the voice, which now goes on.
    if (asked.isAnswered && active && !recording && !speechBusy) speaker.start();
    if (asked.isSent) {
      answers.set(step.id, asked.heard);
      understood = asked.heard;
      setTimeout(() => { understood = ""; showListening(); }, 3000);
    }
    asked = null;
  }
  if (!waiting && answers.has(step.id)) card.append(el("p", "step-result", `Per Stimme beantwortet: „${answers.get(step.id)}“`));
  if (waiting && step.plugin) {
    action("Einschalten und fortfahren", "primary", { type: "approval.decide", decision: "enable" });
    action("Nicht einschalten", "", { type: "approval.decide", decision: "deny" });
  } else if (waiting && step.needs_secret) {
    secret = el("input", "secret");
    secret.type = "password";
    secret.maxLength = 500;
    secret.autocomplete = "off";
    secret.setAttribute("aria-label", "Passwort");
    secret.placeholder = "Passwort, nur für dieses eine Mal";
    card.append(secret);
    const enter = action("Eintragen", "primary", { type: "approval.decide", decision: "once" });
    secret.addEventListener("keydown", (event) => { if (event.key === "Enter") enter.click(); });
    action("Ablehnen", "", { type: "approval.decide", decision: "deny" });
  } else if (waiting) {
    // Which program is in front stays unknown, so asking for every single step would be no use.
    if (step.is_blind && step.grantable) {
      action("Für diese Aufgabe erlauben", "primary", { type: "approval.decide", decision: "task" });
      action("Nur diesen Schritt", "", { type: "approval.decide", decision: "once" });
    } else {
      action("Erlauben", "primary", { type: "approval.decide", decision: "once" });
      if (step.grantable) {
        action("Für diese Aufgabe erlauben", "", { type: "approval.decide", decision: "task" });
      }
    }
    if (step.for_session) {
      action("Für diese Sitzung erlauben", "", { type: "approval.decide", decision: "session" });
    }
    action("Ablehnen", "", { type: "approval.decide", decision: "deny" });
  } else if (step.can_undo) action("Rückgängig", "", { type: "step.undo" });
  if (waiting && step.is_blind) {
    const open = el("button", "", "Plugins öffnen");
    open.type = "button";
    open.title = "Dort lässt sich das Erkennen der Fenster einschalten. Die Frage bleibt offen.";
    open.addEventListener("click", () => openSettings("plugin-control"));
    actions.append(open);
  }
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
      if (!readButton) speaker.flush();
      active.text = "";
      active.answer.replaceChildren();
    }
    const waits = event.step.state === "waiting";
    active.note.textContent = waits ? "" : active.goal || "arbeitet …";
    if (waits && !readButton) speaker.add(announcement(event.step));
  } else if (known) showStep(null, event.step);
  if (follow) scrollToEnd();
}

let assistantName = "CGD";
function showWaiting() {
  const waiting = document.querySelector(".step.waiting") !== null;
  document.title = waiting ? `Freigabe nötig – ${assistantName}` : assistantName;
  showListening();
}

function setNote(note, state, notice) {
  const parts = { cancelled: ["Abgebrochen."], failed: ["Unvollständig."] }[state] ?? [];
  if (notice) parts.push(notice);
  note.textContent = parts.join(" ");
  note.classList.toggle("bad", state === "failed");
}

function startTask(task) {
  addQuestion(task.question, task.task_id);
  active = { id: task.task_id, question: task.question, text: task.text, ...addAnswer(task.steps) };
  if (task.steps?.at(-1)?.state !== "waiting") active.note.textContent = "wartet auf das Modell …";
  if (task.thinking !== "no") showThinking(task.thinking, task.detail);
  if (task.text) renderActive();
  if (unsent?.text === task.question) {
    // Only here: a second window with the same conversation should not speak as well.
    speaker.stop();
    // Whoever asks by voice may not be looking at the screen.
    if (($("aloud").checked || unsent.spoken) && !recording && !speechBusy) speaker.start();
    if ($("input").value.trim() === unsent.typed) setInput("");
    attached = attached.filter((entry) => !unsent.files.includes(entry));
    setAgent(false);
    unsent = null;
    showAttached();
  }
  updateControls();
  scrollToEnd(true);
  if (nextQuestion) stop(); // asked before this one had started
}

function showThinking(thinking, detail) {
  if (thinking === "working") active.goal = detail;
  active.note.textContent = {
    limit: "Denklimit erreicht, antwortet jetzt direkt …",
    planning: "plant …",
    checking: "prüft die Antwort …",
    working: detail || "schließt ab …",
  }[thinking] ?? "denkt nach …";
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
  if (stage.isOpen && event.state !== "cancelled") $("error").textContent = active.note.textContent;
  offerReading(active.answer, active.text);
  if (!readButton) {
    if (event.state === "cancelled") speaker.stop();
    else speaker.finish();
  }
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
  if (nextQuestion) {
    const question = nextQuestion;
    nextQuestion = null;
    ask(question);
  }
}

/** Visible as long as sensitive data are open, so that it is clear why they may be read aloud. */
function showGrant(grant) {
  $("project-open").hidden = Boolean(grant?.project);
  $("grant").hidden = !grant;
  if (!grant) return void ($("grant").firstElementChild.textContent = "");
  const time = grant.until && new Date(grant.until).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
  const what = grant.project
    ? `Projekt „${grant.project.split("/").pop()}“ offen`
    : "Sitzungs-Freigabe für sensible Daten: aktiv";
  $("grant").firstElementChild.textContent = `${what}${time ? ` bis ${time}` : ""}`;
  $("grant").title = `CGD darf in diesem Gespräch: ${grant.label}. Gespeichert wird davon nichts.`;
}
$("grant").querySelector("button").addEventListener("click", () => {
  if (isOpen()) send({ type: "grant.revoke" });
});

// Only a click opens a project. What was said or written at most fills in the folder.
function askForProject(folder = "") {
  $("project-error").textContent = "";
  if (folder) $("project-folder").value = folder;
  if (!$("project").open) $("project").showModal();
  $("project-folder").focus();
}

$("project-open").addEventListener("click", () => askForProject());
$("project-close").addEventListener("click", () => $("project").close());
$("project-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!isOpen()) return void ($("project-error").textContent = "Keine Verbindung zum Dienst.");
  $("project-error").textContent = "";
  const folder = $("project-folder").value.trim();
  if (folder) send({ type: "project.open", folder, minutes: Number($("project-minutes").value) });
});

function showSnapshot(event) {
  showGrant(event.grant);
  speaker.stop();
  nextQuestion = null;
  sessionId = event.session_id;
  active = null;
  asked = null;
  $("messages").replaceChildren();
  $("s-context").textContent = "–";
  for (const turn of event.turns) {
    addQuestion(turn.question, turn.id);
    const { answer, note } = addAnswer(turn.steps);
    showMarkdown(answer, turn.answer);
    offerReading(answer, turn.answer);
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
  if (jump?.id === sessionId) showPlace(jump);
  jump = null;
}

// What the assistant can do. "…" marks the part that the user fills in.
const FEATURES = [
  ["Im Internet suchen", "Aktuelles mit Quellen", "Suche im Internet nach …"],
  ["Webseite lesen", "Zusammenfassen oder befragen", "Fass mir diese Seite zusammen: …"],
  ["Ordner ansehen", "Was liegt wo?", "Welche Dateien liegen in meinen Downloads?"],
  ["Datei lesen", "Oder ins Fenster ziehen", "Lies die Datei … und fass sie zusammen."],
  ["Dateien durchsuchen", "Nach Namen oder Inhalt", "Suche in meinen Dokumenten nach …"],
  ["Programmieren", "Speichern und im Editor zeigen", "Programmiere … im Ordner Dokumente."],
  ["Dokument oder Tabelle", "Word, Excel, PDF oder Notiz", "Schreibe einen Brief: …"],
  ["Ordner aufräumen", "Verschieben und umbenennen", "Räum den Ordner … auf."],
  ["Dateien löschen", "In den Papierkorb, mit Freigabe", "Lösche …"],
  ["Programm ausführen", "In einer Sandbox", "Schreibe ein Python-Programm und führe es aus: …"],
  ["App oder Webseite öffnen", "Zum Beispiel den Browser", "Öffne …"],
  ["Datei öffnen", "Im passenden Programm", "Zeig mir die Datei …"],
  ["Computer prüfen", "Speicher, Akku, Auslastung", "Wie viel Speicherplatz habe ich noch frei?"],
  ["Etwas merken", "Gilt in jedem Gespräch", "Merk dir, dass …"],
  ["Erinnern oder planen", "Einmal oder regelmäßig", "Erinnere mich morgen um 8 Uhr an …"],
  ["Gründlich nachdenken", "Langsamer, für schwierige Fragen", "Denke gründlich nach: …", true],
];

function showStart() {
  const cards = el("div", "cards");
  for (const [title, hint, text, reason] of FEATURES) {
    const card = el("button", "card");
    card.type = "button";
    card.append(el("strong", "", title), el("span", "", hint));
    card.addEventListener("click", () => {
      setInput(text);
      $("reason").checked = Boolean(reason);
      const gap = text.indexOf("…");
      $("input").focus();
      if (gap >= 0) $("input").setSelectionRange(gap, gap + 1);
    });
    cards.append(card);
  }
  const start = el("div", "empty");
  start.append(el("p", "", "Womit kann ich dir helfen?"), cards);
  return start;
}

const isDialogOpen = () => document.querySelector("dialog[open]") !== null;
const isAtEnd = () => $("scroll").scrollHeight - $("scroll").scrollTop - $("scroll").clientHeight < 60;
const scrollToEnd = () => { $("scroll").scrollTop = $("scroll").scrollHeight; };
const number = (value, digits = 0) =>
  value.toLocaleString("de-DE", { minimumFractionDigits: digits, maximumFractionDigits: digits });

// Connection

const isOpen = () => socket?.readyState === WebSocket.OPEN;
const send = (event) => socket.send(JSON.stringify(event));

// CGD must never use mouse and keyboard in its own window, where the user grants permissions.
function reportFocus() {
  if (isOpen()) send({ type: "window.focus", has_focus: document.hasFocus() });
}
window.addEventListener("focus", reportFocus);
window.addEventListener("blur", reportFocus);

function connect() {
  socket = new WebSocket(`ws://${location.host}/ws`);
  socket.onopen = () => {
    if (restartTimer) return void reloadPage();
    retryDelay = 500;
    $("offline").hidden = true;
    attachFromAddress();
    refreshSessions();
    refreshSchedule();
    refreshStatus();
    reportFocus();
  };
  socket.onclose = () => {
    unsent = null; // The next snapshot shows whether it was accepted.
    nextQuestion = null;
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
    case "task.thinking": if (mine) showThinking(event.thinking, event.detail); break;
    case "text.delta": if (mine) {
      active.text += event.text;
      renderActive();
      if (!readButton) speaker.add(event.text);
    } break;
    case "task.step": stepChanged(event); break;
    case "task.finished": if (mine) finishTask(event); break;
    case "grant.changed":
      if (!event.grant) speaker.stop(); // it could be reading something out
      showGrant(event.grant);
      if (event.grant?.project) $("project").close();
      break;
    case "project.wanted": askForProject(event.folder); break;
    case "sessions.changed": refreshSessions(); break;
    case "schedule.changed": refreshSchedule(); break;
    case "error":
      if ($("project").open) $("project-error").textContent = event.message;
      else if (asked?.isSent) refuseAnswer(event.message);
      else {
        unsent = null;
        $("error").textContent = event.message;
      }
      for (const button of document.querySelectorAll(".step-actions button")) button.disabled = false;
      updateControls();
      break;
  }
}

function attachFromAddress() {
  const id = Number(location.hash.slice(1));
  // Without an address, the app has just been started, which begins a new conversation.
  send({ type: "session.attach", session_id: Number.isInteger(id) && id > 0 ? id : null });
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
let archived = [];
let groups = []; // sections and projects
let isArchiveOpen = false;
const known = new Map(); // also older ones that only the search has shown
let renaming = false; // then the list waits, as the field is in it

const ICONS = {
  pin: "M9 3h6l-1 6 3 3v2H7v-2l3-3zM12 14v7",
  pencil: "M4 20l1-4L16 5l3 3L8 19z",
  folder: "M3 6h6l2 2h10v11H3z",
};
function icon(name, isFull) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("class", isFull ? "icon full" : "icon");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", ICONS[name]);
  svg.append(path);
  return svg;
}

async function refreshSessions() {
  const [list, put, sorted] = await Promise.all(
    [api("/api/sessions"), api("/api/sessions?archived=true"), api("/api/groups")]);
  if (!list || !put || !sorted) return;
  [sessions, archived, groups] = [list, put, sorted];
  for (const s of [...list, ...put]) remember(s);
  if ($("search-text").value.trim()) search(0); // a deleted one must not stay in the results
  else listSessions(list);
  markCurrent();
}

function remember(session) {
  if (!session.title_is_custom) session.title = session.title.replace(/\s*\[Anhang:.*$/s, "");
  known.set(session.id, session);
}

function listSessions(list) {
  if (renaming) return; // the list is fetched again afterwards
  list.forEach(remember);
  const rows = () => [...$("sessions").querySelectorAll("[data-id]")];
  const used = document.activeElement?.closest?.("#sessions [data-id]");
  const place = rows().indexOf(used);
  const action = document.activeElement?.className;
  // Search results stay in the order in which they fit.
  $("sessions").replaceChildren(...($("search-text").value.trim()
    ? list.map((s) => sessionRow(s)) : grouped(list)));
  if (!used) return;
  const row = rows().find((r) => r.dataset.id === used.dataset.id);
  const next = row ?? rows()[Math.min(place, rows().length - 1)]; // it was deleted or put away
  (row && action ? row.getElementsByClassName(action)[0] : next?.querySelector("a"))?.focus({ preventScroll: true });
}

/** Each chat once: at the top if it is pinned, else in its project, its section or the rest. */
function grouped(list) {
  const pinned = list.filter((s) => s.is_pinned)
    .sort((a, b) => new Date(b.pinned_at) - new Date(a.pinned_at));
  const nodes = pinned.length ? [el("h2", "", "Angepinnt"), ...pinned.map((s) => sessionRow(s))] : [];
  let rest = list.filter((s) => !s.is_pinned);
  for (const kind of ["project", "section"]) {
    for (const group of groups.filter((g) => g.kind === kind)) {
      const inside = rest.filter((s) => s[`${kind}_id`] === group.id);
      rest = rest.filter((s) => !inside.includes(s));
      nodes.push(groupHeading(group), ...inside.map((s) => sessionRow(s, group)));
    }
  }
  if (nodes.length && rest.length) nodes.push(el("h2", "", "Gespräche"));
  nodes.push(...rest.map((s) => sessionRow(s)));
  if (archived.length) {
    const toggle = el("button", "", `Archiv (${archived.length})`);
    toggle.id = "archive-open";
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", isArchiveOpen);
    toggle.addEventListener("click", (event) => {
      event.stopPropagation();
      isArchiveOpen = !isArchiveOpen;
      listSessions(sessions);
      markCurrent();
      $("archive-open").focus();
    });
    nodes.push(toggle, ...(isArchiveOpen ? archived.map((s) => sessionRow(s)) : []));
  }
  return nodes;
}

function addTools(node, subject, entries) {
  const tools = el("span", "tools");
  for (const [name, label, content, action] of entries) {
    const button = el("button", name);
    button.type = "button";
    button.title = label;
    button.setAttribute("aria-label", `${label}: ${subject}`);
    button.append(content);
    button.addEventListener("click", action);
    tools.append(button);
  }
  tools.addEventListener("click", (event) => event.stopPropagation());
  node.append(tools);
  return tools;
}

function groupHeading(group) {
  const heading = el("h2");
  const name = el("span", "", group.name);
  heading.title = group.kind === "project" ? `Projekt: ${group.name}` : `Abschnitt: ${group.name}`;
  if (group.kind === "project") heading.append(icon("folder"));
  heading.append(name);
  const tools = addTools(heading, heading.title, [
    ["edit", "Umbenennen", icon("pencil"), () => edit({
      value: group.name, label: "Neuer Name", replaced: [name, tools], length: 60,
      save: (text) => text && change("PATCH", `/api/groups/${group.id}`, { name: text }),
    })],
    ["remove", "Auflösen, die Chats bleiben", "×", () => removeGroup(group)],
  ]);
  return heading;
}

async function removeGroup(group) {
  const key = `${group.kind}_id`;
  const inside = [...sessions, ...archived].filter((s) => s[key] === group.id);
  if (!await change("DELETE", `/api/groups/${group.id}`)) return;
  const what = group.kind === "project" ? "Projekt" : "Abschnitt";
  showToast(`${what} „${group.name}“ aufgelöst`, async () => {
    const again = await change("POST", "/api/groups", { kind: group.kind, name: group.name });
    if (!again) return;
    for (const s of inside) await change("PATCH", `/api/sessions/${s.id}`, { [key]: again.id });
  });
}

function sessionRow(s, heading) {
  const link = el("a", "", s.title);
  link.href = `#${s.id}`;
  link.title = s.title;
  const time = el("time", "", new Date(s.last_active).toLocaleString("de-DE",
    { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" }));
  if (s.is_pinned) time.prepend(icon("pin", true));
  const isResult = Boolean(s.kind);
  const places = groups.filter((g) => [s.project_id, s.section_id].includes(g.id) && g.id !== heading?.id)
    .map((g) => g.name);
  if (isResult && s.is_archived) places.push("Archiv");
  if (places.length) time.append(` · ${places.join(" · ")}`);
  link.append(time);
  const marks = [s.is_pinned && "Angepinnt", s.is_unread && "Ungelesen"].filter(Boolean);
  if (marks.length) link.setAttribute("aria-description", marks.join(", "));
  if (isResult) showMatch(link, s);
  link.addEventListener("click", (event) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (s.is_unread) changeSession(s.id, { is_unread: false });
    // Whoever clicks goes on typing, which must not be taken for the keys of the list.
    if (event.detail) $("input").focus();
  });
  const row = el("div", s.is_unread ? "unread" : "");
  row.dataset.id = s.id;
  row.append(link);
  addTools(row, s.title, [
    ["pin", s.is_pinned ? "Lösen" : "Anpinnen", icon("pin", s.is_pinned), () => pin(s)],
    ["edit", "Umbenennen", icon("pencil"), () => renameInList(s)],
    ["more", "Weitere Aktionen", "⋯", (event) => {
      const { left, bottom } = event.currentTarget.getBoundingClientRect();
      openMenuOf(s, left, bottom);
    }],
  ]);
  row.querySelector(".more").setAttribute("aria-haspopup", "menu");
  row.addEventListener("contextmenu", (event) => {
    if (event.target.matches("input")) return;
    event.preventDefault();
    const { left, bottom } = row.getBoundingClientRect();
    // From the keyboard, there is no place of the mouse.
    openMenuOf(s, ...(event.button === 2 ? [event.clientX, event.clientY] : [left + 12, bottom]));
  });
  return row;
}

/** The answer of the service, or null after showing what went wrong. */
async function change(method, path, body) {
  let problem = "Keine Verbindung zum Dienst.", answer = null;
  try {
    const response = await fetch(path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body && JSON.stringify(body),
    });
    answer = await response.json();
    problem = response.ok ? "" : answer.detail;
  } catch { /* the message above fits */ }
  $("error").textContent = typeof problem === "string" ? problem : "Das ließ sich nicht ändern.";
  await refreshSessions();
  return problem ? null : answer;
}
const changeSession = (id, changes) => change("PATCH", `/api/sessions/${id}`, changes);
const pin = (s) => changeSession(s.id, { is_pinned: !s.is_pinned });

/** Shows a field in place of a text. Enter or leaving it saves, Escape does not. */
function edit({ value, label, placeholder = "", replaced, length, save, then }) {
  if (renaming) return;
  renaming = true;
  const before = value.slice(0, length);
  const field = el("input", "rename");
  field.value = before;
  field.maxLength = length;
  field.placeholder = placeholder;
  field.autocomplete = "off";
  field.setAttribute("aria-label", label);
  for (const node of replaced) node.hidden = true;
  replaced[0].after(field);
  field.focus();
  field.select();
  const finish = async (isSaved, isFocused) => {
    if (!renaming) return;
    renaming = false;
    const text = field.value.trim();
    for (const node of replaced) node.hidden = false;
    field.remove(); // also leaves the field, which is no second time to save
    if (isSaved && text !== before) await save(text);
    else await refreshSessions();
    if (isFocused) then?.();
  };
  field.addEventListener("click", (event) => event.stopPropagation());
  field.addEventListener("blur", () => finish(true, false));
  field.addEventListener("keydown", (event) => {
    if (event.isComposing || !["Enter", "Escape"].includes(event.key)) return;
    event.preventDefault();
    event.stopPropagation(); // Escape would also close the search or stop the answer
    finish(event.key === "Enter", true);
  });
}

const rename = (s, replaced, then) => edit({
  value: s.title, label: "Neuer Titel, leer für den automatischen", length: 200, replaced, then,
  placeholder: "Leer: automatischer Titel", save: (title) => changeSession(s.id, { title }),
});
const rowOf = (s) => $("sessions").querySelector(`[data-id="${s.id}"]`);
const focusRow = (s) => rowOf(s)?.querySelector("a").focus({ preventScroll: true });
function renameInList(s) {
  const row = rowOf(s);
  if (row) rename(s, [row.querySelector("a"), row.querySelector(".tools")], () => focusRow(s));
}

// Deleting hides a chat at once. The service removes it for good a little after the message has
// gone, also if this window is closed before.

const UNDO_MS = 10_000;
function showToast(text, undo, choice) {
  const toast = el("div", "toast");
  const button = el("button", "", "Rückgängig");
  button.type = "button";
  const timer = setTimeout(() => toast.remove(), UNDO_MS);
  button.addEventListener("click", () => {
    clearTimeout(timer);
    toast.remove();
    undo();
  });
  toast.append(el("span", "", text), button);
  if (choice) toast.append(choice);
  $("toasts").append(toast);
}

async function removeSession(s) {
  const wasOpen = s.id === sessionId;
  const answer = await change("POST", `/api/sessions/${s.id}/trash`);
  if (!answer) return;
  let choice = null;
  if (answer.files.length) {
    choice = el("label");
    const box = el("input");
    box.type = "checkbox";
    box.addEventListener("change", () =>
      change("PUT", `/api/sessions/${s.id}/trash`, { with_files: box.checked }));
    const names = answer.files.map((path) => path.split("/").at(-1)).join(", ");
    choice.append(box, ` Auch die angehängten Kopien löschen: ${names}`);
  }
  showToast("Chat gelöscht", async () => {
    if (await change("DELETE", `/api/sessions/${s.id}/trash`) && wasOpen) location.hash = `#${s.id}`;
  }, choice);
}

// The menu of a chat

const ACTIONS = {
  p: pin,
  u: (s) => changeSession(s.id, { is_unread: !s.is_unread }),
  r: renameInList,
  a: (s) => changeSession(s.id, { is_archived: !s.is_archived }),
  backspace: removeSession,
  delete: removeSession,
};
let menu = null; // { session, main, sub }

function menuEntries(s) {
  return [
    { label: s.is_pinned ? "Lösen" : "Anpinnen", key: "P", action: ACTIONS.p },
    { label: s.is_unread ? "Als gelesen markieren" : "Als ungelesen markieren", key: "U", action: ACTIONS.u },
    { label: "Umbenennen", key: "R", action: ACTIONS.r },
    null,
    { label: "In Abschnitt verschieben", sub: "section" },
    { label: "In Projekt verschieben", sub: "project" },
    null,
    { label: s.is_archived ? "Aus dem Archiv holen" : "Archivieren", key: "A", action: ACTIONS.a },
    null,
    { label: "Löschen", key: "Rücktaste", action: removeSession, isFinal: true },
  ];
}

function groupEntries(s, kind) {
  const key = `${kind}_id`;
  const [none, add] = kind === "project"
    ? ["Kein Projekt", "Neues Projekt…"] : ["Kein Abschnitt", "Neuer Abschnitt…"];
  const move = (id) => (session) => changeSession(session.id, { [key]: id });
  return [
    { label: none, isChecked: s[key] === null, action: move(null) },
    ...groups.filter((g) => g.kind === kind)
      .map((g) => ({ label: g.name, isChecked: s[key] === g.id, action: move(g.id) })),
    null,
    { label: add, create: kind },
  ];
}

function buildMenu(label, entries) {
  const node = el("div", "menu");
  node.setAttribute("role", "menu");
  node.setAttribute("aria-label", label);
  node.tabIndex = -1;
  for (const entry of entries) {
    if (!entry) {
      node.append(el("hr"));
      continue;
    }
    const item = el("button", entry.isFinal ? "final" : "");
    item.type = "button";
    item.tabIndex = -1;
    item.setAttribute("role", entry.isChecked === undefined ? "menuitem" : "menuitemradio");
    if (entry.isChecked !== undefined) item.setAttribute("aria-checked", entry.isChecked);
    item.append(el("span", "", entry.label));
    const hint = entry.sub ? "›" : entry.isChecked ? "✓" : entry.key;
    if (hint) item.append(el("kbd", "", hint));
    if (entry.key) item.setAttribute("aria-keyshortcuts", entry.key === "Rücktaste" ? "Backspace" : entry.key);
    if (entry.sub) {
      item.dataset.sub = entry.sub;
      item.setAttribute("aria-haspopup", "menu");
      item.setAttribute("aria-expanded", false);
    }
    item.addEventListener("pointerenter", () => {
      if (entry.sub) openSub(item, false);
      else if (node === menu?.main) closeSub();
      item.focus({ preventScroll: true });
    });
    item.addEventListener("click", () => {
      if (entry.sub) openSub(item, true);
      else if (entry.create) askForGroup(node, entry.create);
      else {
        const { session } = menu;
        closeMenu(true);
        entry.action(session);
      }
    });
    node.append(item);
  }
  return node;
}

/** Shows a menu as close to a point as the window allows. */
function placeMenu(node, x, y, otherX = x) {
  document.body.append(node);
  const { width, height } = node.getBoundingClientRect();
  const left = x + width > innerWidth - 8 ? otherX - width : x;
  node.style.left = `${Math.max(8, Math.min(left, innerWidth - width - 8))}px`;
  node.style.top = `${Math.max(8, Math.min(y, innerHeight - height - 8))}px`;
}

function openMenuOf(session, x, y) {
  closeMenu(false);
  const main = buildMenu(`Aktionen für ${session.title}`, menuEntries(session));
  menu = { session, main, sub: null };
  placeMenu(main, x, y);
  main.querySelector("button").focus({ preventScroll: true });
}

function openSub(item, isFocused) {
  if (menu.sub?.dataset.kind !== item.dataset.sub) {
    closeSub();
    const kind = item.dataset.sub;
    menu.sub = buildMenu(item.textContent, groupEntries(menu.session, kind));
    menu.sub.dataset.kind = kind;
    const { left, right, top } = item.getBoundingClientRect();
    placeMenu(menu.sub, right + 2, top - 5, left - 2);
    item.setAttribute("aria-expanded", true);
  }
  if (isFocused) menu.sub.querySelector("button, input").focus({ preventScroll: true });
}

function closeSub() {
  menu?.sub?.remove();
  if (menu) menu.sub = null;
  menu?.main.querySelector("[aria-expanded=true]")?.setAttribute("aria-expanded", false);
}

function closeMenu(isFocused) {
  if (!menu) return;
  const { session, main } = menu;
  closeSub();
  menu = null;
  main.remove();
  if (isFocused) focusRow(session);
}

function askForGroup(node, kind) {
  const field = el("input");
  const label = kind === "project" ? "Name des Projekts" : "Name des Abschnitts";
  field.maxLength = 60;
  field.placeholder = label;
  field.setAttribute("aria-label", `${label}, Enter legt an`);
  field.autocomplete = "off";
  node.replaceChildren(field);
  field.focus();
  field.addEventListener("keydown", async (event) => {
    if (event.key !== "Enter" || event.isComposing || !field.value.trim()) return;
    event.preventDefault();
    const { session } = menu;
    const name = field.value;
    closeMenu(true);
    const group = await change("POST", "/api/groups", { kind, name });
    if (group) changeSession(session.id, { [`${kind}_id`]: group.id });
  });
}

const hasModifier = (event) => event.ctrlKey || event.metaKey || event.altKey || event.isComposing;
document.addEventListener("keydown", (event) => {
  if (!menu) return;
  const isTyping = event.target.matches(".menu input");
  const inSub = menu.sub?.contains(event.target);
  const items = [...(inSub ? menu.sub : menu.main).querySelectorAll("button")];
  const place = items.indexOf(event.target);
  const key = event.key;
  if (key === "Escape" || key === "Tab") closeMenu(true);
  else if (isTyping || hasModifier(event)) return;
  else if (key === "ArrowDown") items[(place + 1) % items.length].focus();
  else if (key === "ArrowUp") items.at(place <= 0 ? -1 : place - 1).focus();
  else if (key === "Home") items[0].focus();
  else if (key === "End") items.at(-1).focus();
  else if (key === "ArrowRight" && event.target.dataset.sub) openSub(event.target, true);
  else if (key === "ArrowLeft" && inSub) {
    const opener = menu.main.querySelector("[aria-expanded=true]");
    closeSub();
    opener.focus();
  } else if (ACTIONS[key.toLowerCase()]) {
    if (event.repeat) return;
    const { session } = menu;
    closeMenu(true);
    ACTIONS[key.toLowerCase()](session);
  } else return;
  event.preventDefault();
  event.stopImmediatePropagation();
}, true);
document.addEventListener("pointerdown", (event) => {
  if (!event.target.closest?.(".menu")) closeMenu(false);
}, true);
window.addEventListener("resize", () => closeMenu(false));
window.addEventListener("blur", () => closeMenu(false));
$("sessions").addEventListener("scroll", () => closeMenu(false));
$("sessions").addEventListener("keydown", (event) => {
  const row = event.target.closest("[data-id]");
  if (!row || event.target.matches("input") || hasModifier(event) || event.repeat) return;
  const action = ACTIONS[event.key === "F2" ? "r" : event.key.toLowerCase()];
  const session = known.get(Number(row.dataset.id));
  if (!action || !session) return;
  event.preventDefault();
  event.stopPropagation();
  action(session);
});

function markCurrent() {
  for (const link of $("sessions").querySelectorAll("a")) {
    if (link.hash === `#${sessionId}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  const session = known.get(sessionId);
  $("title").textContent = session?.title ?? "Neues Gespräch";
  $("title").title = session ? "Zum Umbenennen klicken" : "";
  $("title").classList.toggle("named", Boolean(session));
  $("pin").hidden = !session;
  const label = session?.is_pinned ? "Gespräch lösen" : "Gespräch anpinnen";
  $("pin").title = label;
  $("pin").setAttribute("aria-label", "Gespräch anpinnen");
  $("pin").setAttribute("aria-pressed", Boolean(session?.is_pinned));
  $("pin").replaceChildren(icon("pin", session?.is_pinned));
}
$("title").addEventListener("click", () => {
  if (known.has(sessionId)) rename(known.get(sessionId), [$("title")]);
});
$("pin").addEventListener("click", () => {
  if (known.has(sessionId)) pin(known.get(sessionId));
});

// Searching the conversations. What was typed literally is found at once, the rest follows.

let jump = null; // { id, turn_id, pieces }: the place to show once the conversation is there
let searching = 0; // the number of the latest search; older answers are ignored
let searchTimer = 0;
let hadSidebar = true; // before the search opened it

const searchMode = () => document.querySelector("#search-mode :checked").value;

function openSearch() {
  if ($("search").hidden) {
    hadSidebar = !document.body.classList.contains("collapsed");
  }
  document.body.classList.remove("collapsed"); // only for now, so it is not saved
  if (narrow.matches) openMenu(true);
  showMenuState();
  $("search").hidden = false;
  $("search-open").setAttribute("aria-expanded", true);
  $("search-text").focus();
  $("search-text").select();
}

function closeSearch() {
  $("search").hidden = true;
  $("search-open").setAttribute("aria-expanded", false);
  $("search-text").value = "";
  search(0);
  document.body.classList.toggle("collapsed", !hadSidebar);
  showMenuState();
  (hadSidebar ? $("search-open") : $("input")).focus();
}

function search(delay) {
  clearTimeout(searchTimer);
  const number = ++searching;
  const query = $("search-text").value.trim();
  if (!query) {
    $("search-note").textContent = "";
    listSessions(sessions);
    markCurrent();
    return;
  }
  const find = async (mode, isLast) => {
    const found = await api(`/api/search?${new URLSearchParams({ q: query, mode, archived: $("with-archive").checked })}`);
    if (number !== searching) return;
    if (!found) return void ($("search-note").textContent = "Die Suche ging nicht. Versuch es noch einmal.");
    listSessions(found.chats);
    markCurrent();
    const count = found.chats.length;
    const result = count ? `${count} ${count === 1 ? "Chat" : "Chats"} gefunden` : "Keine passenden Chats gefunden";
    $("search-note").textContent = count || isLast ? [result, found.note].filter(Boolean).join(". ") : "Sucht …";
  };
  searchTimer = setTimeout(async () => {
    const mode = searchMode();
    if (mode !== "hybrid") return void find(mode, true);
    await find("words", false);
    if (number === searching) searchTimer = setTimeout(() => find("hybrid", true), delay);
  }, delay);
}

function showMatch(link, { id, kind, turn_id, pieces }) {
  if (pieces.length) {
    const snippet = el("span", "snippet");
    pieces.forEach((piece, i) => snippet.append(i % 2 ? el("mark", "", piece) : piece));
    link.append(snippet);
  }
  if (kind === "meaning") link.append(el("span", "similar", "Sinngemäßer Treffer"));
  link.addEventListener("click", (event) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey) return;
    jump = turn_id ? { id, turn_id, pieces } : null;
    if (id !== sessionId || !jump) return;
    event.preventDefault(); // it is open already
    showPlace(jump);
    jump = null;
  });
}

/** Scrolls to the part of a question or answer that has most in common with the snippet. */
function showPlace({ turn_id, pieces }) {
  const question = $("messages").querySelector(`[data-turn="${turn_id}"]`);
  if (!question) return;
  const parts = [question];
  for (let node = question.nextElementSibling; node && !node.matches(".question"); node = node.nextElementSibling) {
    if (node.matches(".answer")) parts.push(...node.querySelectorAll("p, li, tr, pre, h1, h2, h3, h4, h5, h6"));
  }
  const wanted = [...new Set(pieces.join("").toLowerCase().match(/[\p{L}\p{N}]{3,}/gu) ?? [])];
  const marked = pieces.filter((_, i) => i % 2).map((piece) => piece.toLowerCase());
  let best = question, most = 0;
  for (const part of parts) {
    const text = part.textContent.toLowerCase();
    const points = wanted.filter((word) => text.includes(word)).length
      + 5 * marked.filter((word) => text.includes(word)).length;
    if (points > most) [best, most] = [part, points];
  }
  best.scrollIntoView({ block: "center" });
  best.classList.add("found");
  setTimeout(() => best.classList.remove("found"), 2500);
}

$("search-open").addEventListener("click", () => ($("search").hidden ? openSearch() : closeSearch()));
$("search-text").addEventListener("input", () => search(180));
$("search-mode").addEventListener("change", () => search(0));
$("with-archive").addEventListener("change", () => search(0));
$("sidebar").addEventListener("keydown", (event) => {
  if ($("search").hidden || event.isComposing) return;
  const links = [...$("sessions").querySelectorAll("a")];
  const place = links.indexOf(document.activeElement);
  const isTyping = document.activeElement === $("search-text");
  if (event.key === "Escape") closeSearch();
  else if (event.key === "Enter" && isTyping) {
    if ($("search-text").value.trim()) links[0]?.click();
  } else if (event.key === "ArrowDown" && (isTyping || place >= 0)) links[place + 1]?.focus();
  else if (event.key === "ArrowUp" && place >= 0) (links[place - 1] ?? $("search-text")).focus();
  else return;
  event.preventDefault();
  event.stopPropagation(); // Escape would also stop the answer
});
document.addEventListener("keydown", (event) => {
  if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey || isDialogOpen() || stage.isOpen) return;
  const key = event.key.toLowerCase();
  if (key !== "k" && !(key === "f" && $("sidebar").contains(event.target))) return;
  event.preventDefault();
  openSearch();
});

// Memory

async function openMemory() {
  $("memory-error").textContent = "";
  $("fact-new").value = "";
  $("facts").replaceChildren();
  openMenu(false);
  $("memory").showModal();
  await refreshFacts();
}

async function refreshFacts() {
  const facts = await api("/api/memory");
  if (!facts) $("memory-error").textContent = "Das Gedächtnis konnte nicht geladen werden.";
  else if (facts.length) $("facts").replaceChildren(...facts.map(showFact));
  else $("facts").replaceChildren(el("li", "hint", "Noch nichts gemerkt."));
}

function showFact(fact) {
  const row = el("li");
  const button = (label, action, className) => {
    const node = el("button", className, label);
    node.type = "button";
    node.addEventListener("click", action);
    return node;
  };
  const source = el("span", "", { manual: "von dir eingetragen", chat: "aus einem Gespräch" }[fact.source]);
  if (fact.session_id !== null) {
    const link = el("a", "", "zum Gespräch");
    link.href = `#${fact.session_id}`;
    link.addEventListener("click", () => $("memory").close());
    source.replaceChildren(link);
  }
  source.append(`, ${new Date(fact.created_at).toLocaleDateString("de-DE")}`);
  const foot = el("div", "fact-foot");
  const show = () => {
    foot.replaceChildren(source, button("Ändern", edit), button("Löschen", confirm));
    row.replaceChildren(el("span", "fact", fact.text), foot);
  };
  const edit = () => {
    const form = el("form");
    const input = el("input");
    input.value = fact.text;
    input.maxLength = 400;
    input.setAttribute("aria-label", "Eintrag ändern");
    const save = el("button", "", "Speichern");
    form.append(input, save, button("Abbrechen", show));
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      changeMemory("PUT", `/${fact.id}`, input.value);
    });
    row.replaceChildren(form);
    input.focus();
  };
  const confirm = () => {
    const remove = button("Endgültig löschen", () => changeMemory("DELETE", `/${fact.id}`), "danger");
    foot.replaceChildren(source, remove, button("Behalten", show));
    remove.focus();
  };
  show();
  return row;
}

async function changeMemory(method, path, text) {
  let problem = "Keine Verbindung zum Dienst.";
  try {
    const response = await fetch(`/api/memory${path}`, {
      method,
      headers: { "Content-Type": "application/json" },
      body: text === undefined ? undefined : JSON.stringify({ text }),
    });
    const { detail } = await response.json();
    // Anything but a sentence is a list of technical details about invalid input.
    problem = response.ok ? "" : typeof detail === "string" ? detail : "Das ist kein gültiger Eintrag.";
  } catch { /* the message above fits */ }
  $("memory-error").textContent = problem;
  if (!problem) await refreshFacts();
  return !problem;
}

$("memory-open").addEventListener("click", openMemory);
$("memory-close").addEventListener("click", () => $("memory").close());
$("fact-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (await changeMemory("POST", "", $("fact-new").value)) $("fact-new").value = "";
});

// Reminders and scheduled tasks

const WHEN = { weekday: "short", day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" };
const moment = (time) => `${new Date(time).toLocaleString("de-DE", WHEN)} Uhr`;

async function refreshSchedule() {
  const entries = await api("/api/schedule");
  if (!entries) {
    $("schedule-error").textContent = "Das Geplante konnte nicht geladen werden.";
    return;
  }
  const rows = entries.map(showScheduled);
  $("scheduled").replaceChildren(...(rows.length ? rows : [el("li", "hint", "Noch nichts geplant.")]));
  showDue(entries.filter((entry) => entry.told_at));
}

/** What was due stays in view until the user has confirmed it, also after a restart. */
function showDue(entries) {
  const shown = new Map([...$("toasts").querySelectorAll("[data-due]")].map((node) => [node.dataset.due, node]));
  for (const entry of entries) {
    const key = `${entry.id} ${entry.told_at}`;
    if (shown.delete(key)) continue;
    const toast = el("div", "toast");
    toast.dataset.due = key;
    const title = entry.is_missed ? "Geplante Aufgabe verpasst" : "Erinnerung";
    const text = el("span");
    text.append(el("strong", "", `${title}: `), entry.text, el("small", "", ` (${moment(entry.told_at)})`));
    const button = el("button", "", entry.is_missed ? "OK" : "Erledigt");
    button.type = "button";
    button.addEventListener("click", () => changeSchedule("POST", `/${entry.id}/seen`));
    toast.append(text, button);
    $("toasts").append(toast);
  }
  for (const node of shown.values()) node.remove();
}

function showScheduled(entry) {
  const row = el("li");
  const button = (label, action, className) => {
    const node = el("button", className, label);
    node.type = "button";
    node.addEventListener("click", action);
    return node;
  };
  const kind = entry.kind === "task" ? "Aufgabe" : "Erinnerung";
  const state = entry.is_paused ? "pausiert"
    : entry.next_at ? `nächstes Mal ${moment(entry.next_at)}`
      : entry.is_missed ? "verpasst" : "war fällig";
  const about = el("span", "", `${kind}, ${entry.when} · ${state}`);
  if (entry.session_id !== null) {
    const link = el("a", "", "zum Gespräch");
    link.href = `#${entry.session_id}`;
    link.addEventListener("click", () => $("schedule").close());
    about.append(" · ", link);
  }
  const foot = el("div", "fact-foot");
  const show = () => {
    foot.replaceChildren(about);
    if (entry.kind === "task") {
      foot.append(button("Jetzt ausführen", async () => {
        if (await changeSchedule("POST", `/${entry.id}/run`)) $("schedule").close();
      }));
    }
    if (entry.next_at || entry.is_paused) {
      foot.append(button(entry.is_paused ? "Fortsetzen" : "Pausieren", () =>
        changeSchedule("PUT", `/${entry.id}`, { is_paused: !entry.is_paused })));
    }
    foot.append(button("Löschen", () => {
      const remove = button("Endgültig löschen", () => changeSchedule("DELETE", `/${entry.id}`), "danger");
      foot.replaceChildren(about, remove, button("Behalten", show));
      remove.focus();
    }));
  };
  show();
  row.append(el("span", "fact", entry.text), foot);
  return row;
}

async function changeSchedule(method, path, body) {
  let problem = "Keine Verbindung zum Dienst.";
  try {
    const response = await fetch(`/api/schedule${path}`, {
      method,
      headers: { "Content-Type": "application/json" },
      body: body && JSON.stringify(body),
    });
    problem = response.ok ? "" : (await response.json()).detail;
  } catch { /* the message above fits */ }
  $($("schedule").open ? "schedule-error" : "error").textContent = problem;
  refreshSchedule();
  return !problem;
}

$("schedule-open").addEventListener("click", () => {
  $("schedule-error").textContent = "";
  openMenu(false);
  $("schedule").showModal();
  refreshSchedule().then(() => { $("schedule").scrollTop = 0; }); // the focus is at the end
});
$("schedule-close").addEventListener("click", () => $("schedule").close());

// Settings

let savingPreferences = false; // meanwhile, the status may still contain the old ones
function showPreferences({ avatar, voice_critical }) {
  if (savingPreferences) return;
  $("voice-critical").checked = voiceCritical = voice_critical;
  stage.showFace(avatar);
  $("avatars").querySelector(`[value="${avatar}"]`).checked = true;
}

async function openSettings(place) {
  $("settings-error").textContent = "";
  openMenu(false);
  $("traces").open = false; // opening it loads the newest
  $("settings").showModal();
  api("/api/autostart").then(showAutostart);
  await refreshPlugins();
  if (!place) return;
  await showChecks(); // they would push away what is to be seen
  $(place).scrollIntoView({ block: "start" });
}
$("settings-open").addEventListener("click", () => openSettings());

function showAutostart(state) {
  $("background").hidden = !state?.is_possible;
  $("autostart").checked = Boolean(state?.is_on);
  $("restart-row").hidden = !state?.can_restart;
}

// The service ends and comes back, and with it the newest version of this page.
const RESTART_MS = 30_000;
let restartTimer = null;
function showRestart(isRunning, problem = "") {
  clearTimeout(restartTimer);
  restartTimer = null;
  $("restart").disabled = isRunning;
  $("restart").textContent = isRunning ? "Startet neu …" : "Neu starten";
  $("settings-error").textContent = problem;
}

$("restart").addEventListener("click", async () => {
  showRestart(true);
  restartTimer = setTimeout(() => showRestart(false,
    "CGD ist noch nicht wieder da. „journalctl --user -u cgd“ im Terminal zeigt den Grund."), RESTART_MS);
  try {
    const response = await fetch("/api/autostart/restart", { method: "POST" });
    if (!response.ok) showRestart(false, (await response.json()).detail);
  } catch { /* it may have ended before it could answer */ }
});

const DRAFT = "draft";
function reloadPage() {
  sessionStorage.setItem(DRAFT, $("input").value);
  location.reload();
}

$("autostart").addEventListener("change", async () => {
  const box = $("autostart");
  box.disabled = true;
  let problem = "Keine Verbindung zum Dienst.";
  try {
    const response = await fetch("/api/autostart", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ is_on: box.checked }),
    });
    problem = response.ok ? "" : (await response.json()).detail;
  } catch { /* the message above fits */ }
  box.disabled = false;
  $("settings-error").textContent = problem;
  showAutostart(await api("/api/autostart")); // what is really set
});
$("settings-close").addEventListener("click", () => $("settings").close());
$("avatars").addEventListener("change", savePreferences);
$("voice-critical").addEventListener("change", savePreferences);
async function savePreferences() {
  const chosen = {
    avatar: $("avatars").querySelector(":checked").value,
    voice_critical: $("voice-critical").checked,
  };
  savingPreferences = true;
  let problem = "Keine Verbindung zum Dienst.";
  try {
    const response = await fetch("/api/preferences", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(chosen),
    });
    problem = response.ok ? "" : (await response.json()).detail;
  } catch { /* the message above fits */ }
  savingPreferences = false;
  $("settings-error").textContent = problem;
  if (problem) refreshStatus(); // shows again what is really saved
  else showPreferences(chosen);
}

/** Plan and checks of the last answers. Only loaded when somebody wants to see them. */
$("traces").addEventListener("toggle", async () => {
  if (!$("traces").open) return;
  const traces = await api("/api/traces");
  const items = (traces ?? []).map((trace) => {
    const item = el("li");
    item.append(
      el("time", "", new Date(trace.at).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" })),
      withoutFiles(trace.question).slice(0, 120),
      ...trace.entries.map(({ kind, text }) => el("small", "cause", `${kind}: ${text}`)),
    );
    return item;
  });
  $("traces").querySelector("ul").replaceChildren(...(items.length ? items
    : [el("li", "", traces ? "Noch nichts." : "Keine Verbindung zum Dienst.")]));
});

async function refreshPlugins() {
  const found = await api("/api/plugins");
  if (found) showPlugins(found);
  else $("settings-error").textContent = "Keine Verbindung zum Dienst.";
}

function showPlugins({ plugins, actions }) {
  const focused = document.activeElement?.id;
  $("plugins").replaceChildren(...plugins.map(pluginItem));
  if (focused?.startsWith("plugin-")) $(focused)?.focus();
  $("actions-taken").querySelector("ul").replaceChildren(...(actions.length
    ? actions.map((a) => {
      const item = el("li", "", `${a.action} · ${a.app}: ${a.outcome}${{ click: " (per Klick)", voice: " (per Stimme)" }[a.source] ?? ""}`);
      if (a.cause) item.append(el("small", "cause", a.cause));
      item.prepend(el("time", "", new Date(a.time).toLocaleString("de-DE", {
        day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit",
      })));
      return item;
    })
    : [el("li", "", "Noch nichts.")]));
  if (plugins.some((x) => x.id === "control" && x.is_on)) showChecks();
}

function pluginItem(plugin) {
  const item = el("li");
  const label = el("label");
  const toggle = el("input");
  toggle.type = "checkbox";
  toggle.id = `plugin-${plugin.id}`;
  toggle.setAttribute("role", "switch");
  toggle.checked = plugin.is_on;
  toggle.addEventListener("change", () => switchPlugin(plugin.id, toggle.checked));
  label.append(el("span", "", plugin.name), toggle);
  const rights = el("p", "rights");
  rights.append(...(plugin.rights.length ? plugin.rights : ["Kein Zugriff"])
    .map((right) => el("span", plugin.rights.length ? "right" : "", right)));
  item.append(label, el("p", "hint", plugin.hint), rights);
  if (plugin.id === "control") {
    const checks = el("div");
    checks.id = "checks";
    if (!plugin.is_on) {
      const check = el("button", "", "Systemstatus prüfen");
      check.type = "button";
      check.addEventListener("click", showChecks);
      checks.append(check);
    }
    item.append(checks);
  }
  return item;
}

async function switchPlugin(id, isOn) {
  let problem = "Keine Verbindung zum Dienst.";
  try {
    const response = await fetch(`/api/plugins/${id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ is_on: isOn }),
    });
    const answer = await response.json();
    problem = response.ok ? "" : answer.detail;
    if (response.ok) showPlugins(answer);
  } catch { /* the message above fits */ }
  if (problem) await refreshPlugins(); // shows again what really applies
  $("settings-error").textContent = problem;
}

async function showChecks() {
  $("checks").replaceChildren(el("p", "hint", "Systemstatus wird geprüft …"));
  listChecks(await api("/api/control"));
}

async function fixCheck(button, fix) {
  button.disabled = true;
  let problem = "Keine Verbindung zum Dienst.";
  try {
    const response = await fetch(`/api/control/${fix}`, { method: "POST" });
    const answer = await response.json();
    problem = response.ok ? "" : answer.detail;
    if (response.ok) listChecks(answer);
  } catch { /* the message above fits */ }
  button.disabled = false;
  $("settings-error").textContent = problem;
}

function listChecks(checks) {
  const list = el("ul");
  list.append(...(checks ?? []).map((check) => {
    const item = el("li", check.is_met ? "met" : "missing");
    item.append(el("strong", "", `${check.is_met ? "✓" : "✗"} ${check.name}`),
      el("span", "", check.hint));
    if (check.fix) {
      const fix = el("button", "", "Einschalten");
      fix.type = "button";
      fix.addEventListener("click", () => fixCheck(fix, check.fix));
      item.append(fix);
    }
    return item;
  }));
  $("checks")?.replaceChildren(checks ? list : el("p", "hint", "Der Systemstatus ist nicht lesbar."));
}

let isFirstStatus = true;
async function refreshStatus() {
  if (document.hidden) return;
  const status = await api("/api/status");
  if (!status) return;
  $("name").textContent = assistantName = status.assistant_name;
  showWaiting();
  if (isFirstStatus && status.speak_answers) $("aloud").checked = true;
  if (isFirstStatus && status.listen_for_name && !listener.isActive) listener.start();
  isFirstStatus = false;
  showPreferences(status.preferences);
  showListening();
  const share = status.model_gpu_share;
  const onGpu = share === null || share > 0.999;
  $("s-model").textContent = status.model +
    (share === null ? " (nicht geladen)" : onGpu ? "" : ` (nur ${number(share * 100)} % auf der GPU)`);
  $("s-model").classList.toggle("bad", !onGpu);
  $("s-model").title = onGpu ? "" : "Das Modell läuft ganz oder teilweise auf dem Prozessor und ist deshalb langsam. "
    + "Schließe andere Programme, die viel Grafikspeicher belegen, oder starte Ollama im Terminal neu: "
    + "sudo systemctl restart ollama. Starte danach CGD neu.";
  const gpu = status.gpu;
  $("s-memory").textContent = gpu
    ? `${number(gpu.used_mib / 1024, 1)} von ${number(gpu.total_mib / 1024, 1)} GiB` : "nicht lesbar";
  $("s-meter").value = gpu ? gpu.used_mib / gpu.total_mib : 0;
  $("s-load").textContent = gpu ? `${gpu.utilisation} %` : "–";
}
setInterval(refreshStatus, 3000);

// Input

function updateControls() {
  $("send").disabled = !isOpen() || active !== null || unsent !== null || uploading;
  $("stop").hidden = active === null;
  $("send").hidden = active !== null;
  showListening();
}

function setInput(text) {
  $("input").value = text;
  fitInput();
}

function fitInput() {
  $("input").style.height = "auto";
  $("input").style.height = `${$("input").scrollHeight + 2}px`;
}

// In narrow windows the sidebar lies above the chat for a moment. In wide ones it stands beside
// it, and whether it does so is kept.
const narrow = matchMedia("(max-width: 760px)");

function openMenu(open) {
  $("sidebar").classList.toggle("open", open);
  showMenuState();
}

function showMenuState() {
  const isShown = narrow.matches
    ? $("sidebar").classList.contains("open") : !document.body.classList.contains("collapsed");
  $("menu").setAttribute("aria-expanded", isShown);
}
narrow.addEventListener("change", () => openMenu(false));
showMenuState();

function toggleSidebar() {
  if (narrow.matches) return openMenu(!$("sidebar").classList.contains("open"));
  const sidebar = !document.body.classList.toggle("collapsed");
  showMenuState();
  fetch("/api/preferences", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sidebar }),
  }).catch(() => {}); // it is only forgotten at the next start
}

$("form").addEventListener("submit", (event) => {
  event.preventDefault();
  submit();
});

async function submit() {
  const typed = $("input").value.trim();
  if ((!typed && !attached.length) || $("send").disabled) return;
  $("error").textContent = "";
  const files = [...attached];
  const session = sessionId;
  if (files.length) {
    uploading = true;
    updateControls();
    const problem = await upload(files);
    uploading = false;
    updateControls();
    if (problem) return void ($("error").textContent = problem);
    // Meanwhile, the user may have opened another conversation or lost the connection.
    if (session !== sessionId || $("send").disabled) return;
  }
  const marks = files.map((entry) => `[Anhang: ${entry.path}]`).join("\n");
  const text = [typed || "Sieh dir das an.", marks].filter(Boolean).join("\n\n");
  unsent = { text, typed, files };
  sendText(text);
  updateControls();
}

// Attaching files

const MAX_FILES = 10;

async function upload(files) {
  for (const entry of files) {
    if (entry.path) continue;
    try {
      const response = await fetch(`/api/files?name=${encodeURIComponent(entry.file.name)}`,
        { method: "POST", body: entry.file });
      const answer = await response.json();
      if (!response.ok) return answer.detail;
      entry.path = answer.path;
    } catch {
      return `${entry.file.name} ließ sich nicht hochladen.`;
    }
  }
  return "";
}

function attach(files) {
  $("error").textContent = "";
  for (const file of files) {
    if (attached.length >= MAX_FILES) {
      $("error").textContent = `Höchstens ${MAX_FILES} Dateien pro Nachricht.`;
      break;
    }
    attached.push({ file, path: "" });
  }
  showAttached();
  $("input").focus();
}

function showAttached() {
  $("attached").hidden = !attached.length;
  $("attached").replaceChildren(...attached.map((entry) => {
    const { name, size } = entry.file;
    const chip = fileChip(name);
    const remove = el("button", "", "×");
    remove.type = "button";
    remove.setAttribute("aria-label", `${name} entfernen`);
    remove.addEventListener("click", () => {
      attached = attached.filter((other) => other !== entry);
      showAttached();
    });
    chip.append(el("small", "", size < 1e6 ? `${number(Math.ceil(size / 1e3))} KB`
      : `${number(size / 1e6, 1)} MB`), remove);
    const item = el("li");
    item.append(chip);
    return item;
  }));
}

$("attach").addEventListener("click", () => $("files").click());
$("files").addEventListener("change", () => {
  attach($("files").files);
  $("files").value = "";
});

const hasFiles = (event) => event.dataTransfer?.types.includes("Files");
let dragDepth = 0; // entering a child element is reported before leaving its parent
function showDrop(depth) {
  dragDepth = Math.max(0, depth);
  $("drop").hidden = dragDepth === 0;
}
document.addEventListener("dragenter", (event) => { if (hasFiles(event)) showDrop(dragDepth + 1); });
document.addEventListener("dragleave", (event) => { if (hasFiles(event)) showDrop(dragDepth - 1); });
document.addEventListener("dragover", (event) => {
  if (!hasFiles(event)) return;
  event.preventDefault(); // otherwise the browser would open the file
  event.dataTransfer.dropEffect = "copy";
});
document.addEventListener("drop", (event) => {
  if (!hasFiles(event)) return;
  event.preventDefault();
  showDrop(0);
  if (stage.isOpen) return void ($("error").textContent = "Dateien gehen nur in der Chat-Ansicht.");
  const items = [...event.dataTransfer.items].filter((item) => item.kind === "file");
  const files = items.filter((item) => !item.webkitGetAsEntry?.()?.isDirectory)
    .map((item) => item.getAsFile()).filter(Boolean);
  attach(files);
  if (files.length < items.length) {
    $("error").textContent = "Ordner gehen nicht. Nenne stattdessen den Pfad in deiner Frage.";
  }
});
$("input").addEventListener("paste", (event) => {
  // Office programs copy text together with a picture of it; then the text is meant.
  const { files, types } = event.clipboardData;
  if (!files.length || types.includes("text/plain")) return;
  event.preventDefault();
  attach(files);
});

$("input").addEventListener("input", fitInput);
$("input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("form").requestSubmit();
  }
});
const stop = () => { if (active && isOpen()) send({ type: "task.cancel", task_id: active.id }); };
$("stop").addEventListener("click", () => { speaker.stop(); stop(); });
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || isDialogOpen()) return;
  if (recording) return void stopRecording(false);
  if ($("sidebar").classList.contains("open")) openMenu(false);
  else if (stage.isOpen) stage.toggle(false); // what is being written or said continues
  else if (isCalled) {
    forgetSpeech();
    isCalled = false;
    showListening();
  } else if (speaker.isActive) speaker.stop();
  else stop();
});
$("new").addEventListener("click", () => { location.hash = "#neu"; openMenu(false); $("input").focus(); });
$("menu").addEventListener("click", toggleSidebar);
document.addEventListener("keydown", (event) => {
  if (event.key.toLowerCase() !== "b" || !(event.ctrlKey || event.metaKey)) return;
  if (event.altKey || event.shiftKey || event.repeat || isDialogOpen() || stage.isOpen) return;
  event.preventDefault();
  toggleSidebar();
});
$("sessions").addEventListener("click", () => openMenu(false));
document.querySelector("main").addEventListener("click", (event) => {
  if (!$("menu").contains(event.target)) openMenu(false);
});
window.addEventListener("hashchange", () => {
  $("error").textContent = "";
  if (isOpen()) attachFromAddress();
});

// Speaking instead of typing. The text appears in the input field and is not sent by itself.

let recording = null; // { stream, context, chunks, started, timer, limit }
let speechBusy = false; // while starting, and while the speech is being recognised

function showSpeak(label, title = "Sprechen statt tippen (F9)") {
  $("speak").textContent = label;
  $("speak").title = title;
  $("speak").disabled = speechBusy;
  $("speak").classList.toggle("recording", recording !== null);
  showListening();
}

async function speech(path, body) {
  let response;
  try {
    response = await fetch(path, { method: "POST", body });
  } catch {
    throw new Error("Keine Verbindung zum Dienst.");
  }
  const answer = await response.json();
  if (!response.ok) throw new Error(answer.detail);
  return answer;
}

async function startRecording() {
  if (recording || speechBusy) return;
  $("error").textContent = "";
  speaker.stop(); // the microphone would hear it
  speechBusy = true;
  showSpeak("Moment …");
  let stream = null;
  try {
    // Loading the model takes a second, but the user should be able to speak at once.
    const ready = speech("/api/speech/prepare");
    ready.catch(() => {});
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 } });
    } catch (error) {
      await ready; // a missing model is the more helpful message
      throw new Error(microphoneProblem(error));
    }
    const context = new AudioContext();
    await context.audioWorklet.addModule("/static/recorder.js");
    const node = new AudioWorkletNode(context, "recorder", { numberOfOutputs: 0 });
    const current = { stream, context, chunks: [], started: Date.now(), limit: 300 };
    node.port.onmessage = ({ data }) => {
      current.chunks.push(data);
      const level = Math.sqrt(data.reduce((sum, value) => sum + value * value, 0) / data.length);
      $("speak").style.setProperty("--level", Math.min(1, level * 8).toFixed(2));
    };
    context.createMediaStreamSource(stream).connect(node);
    recording = current;
    current.timer = setInterval(showDuration, 250);
    speechBusy = false;
    showDuration();
    ready.then(({ max_seconds }) => { current.limit = max_seconds; }, (error) => {
      if (recording !== current) return;
      stopRecording(false);
      $("error").textContent = error.message;
    });
  } catch (error) {
    for (const track of stream?.getTracks() ?? []) track.stop();
    speechBusy = false;
    showSpeak("Sprechen");
    $("error").textContent = error.message;
  }
}

function showDuration() {
  const seconds = Math.floor((Date.now() - recording.started) / 1000);
  showSpeak(`Fertig ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`,
    "Aufnahme beenden (F9), verwerfen mit Escape");
  if (seconds >= recording.limit) stopRecording(true);
}

async function stopRecording(use) {
  const { stream, context, chunks, timer } = recording;
  recording = null;
  clearInterval(timer);
  for (const track of stream.getTracks()) track.stop(); // also ends the microphone indicator
  const rate = context.sampleRate;
  context.close();
  speechBusy = use;
  showSpeak(use ? "Erkennt …" : "Sprechen");
  if (!use) return;
  try {
    const { text } = await speech("/api/speech", await toRecording(chunks, rate));
    if (text) insertText(text);
    else $("error").textContent = "Ich habe nichts verstanden.";
  } catch (error) {
    $("error").textContent = error.message;
  }
  speechBusy = false;
  showSpeak("Sprechen");
}

// 16 kHz with 16 bits per sample, which is what speech recognition works with.
async function toRecording(chunks, rate) {
  const length = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
  if (!length) return new Int16Array(0);
  const offline = new OfflineAudioContext(1, Math.ceil(length * 16000 / rate), 16000);
  const buffer = offline.createBuffer(1, length, rate);
  let position = 0;
  for (const chunk of chunks) {
    buffer.copyToChannel(chunk, 0, position);
    position += chunk.length;
  }
  const source = offline.createBufferSource();
  source.buffer = buffer;
  source.connect(offline.destination);
  source.start();
  const samples = (await offline.startRendering()).getChannelData(0);
  return Int16Array.from(samples, (value) => Math.max(-1, Math.min(1, value)) * 32767);
}

function insertText(text) {
  const input = $("input");
  const before = input.value.slice(0, input.selectionStart);
  const after = input.value.slice(input.selectionEnd);
  const space = (left, right) => (left && right && !/\s$/.test(left) && !/^\s/.test(right) ? " " : "");
  const start = before + space(before, text) + text;
  setInput(start + space(text, after) + after);
  input.focus();
  input.setSelectionRange(start.length, start.length);
}

const toggleRecording = () => (recording ? stopRecording(true) : startRecording());
$("speak").addEventListener("click", toggleRecording);
let keyDownAt = 0;
document.addEventListener("keydown", (event) => {
  if (event.key !== "F9" || event.repeat || isDialogOpen() || stage.isOpen) return;
  event.preventDefault();
  keyDownAt = recording ? 0 : Date.now();
  toggleRecording();
});
document.addEventListener("keyup", (event) => {
  // A short press switches; whoever holds the key down wants to speak as long as it is held.
  if (event.key === "F9" && keyDownAt && Date.now() - keyDownAt > 600 && recording) stopRecording(true);
});

const draft = sessionStorage.getItem(DRAFT); // written before a restart
sessionStorage.removeItem(DRAFT);
if (draft) setInput(draft);
updateControls();
connect();
