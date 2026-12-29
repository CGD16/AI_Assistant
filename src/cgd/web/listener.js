"use strict";

// Keeps the microphone open and passes the sound on to the local service, which answers when
// somebody says the name of the assistant.

const PIECE = 2400; // samples, 0.15 seconds

class NameListener {
  #run = null; // { stream, context, socket, piece, filled }
  #paused = false;
  #busy = false;
  #direct = false;
  #asking = false;
  #heard;
  #ended;
  #speech;
  #ready;

  /** `heard` gets { called, command, is_name_alone, is_stop }, `speech` whether somebody speaks and whether for longer than a cough, `ended` a message if listening stopped by itself; `ready` is called when listening begins. */
  constructor(heard, speech, ended, ready) {
    this.#ready = ready;
    this.#speech = speech;
    this.#heard = heard;
    this.#ended = ended;
  }

  get isActive() { return this.#run !== null; }

  /** Whether sound already arrives. Opening the microphone and loading the model takes a while. */
  get isReady() { return Boolean(this.#run?.isReady); }

  async start() {
    const run = { piece: new Int16Array(PIECE), filled: 0 };
    this.#run = run;
    try {
      const ready = await fetch("/api/speech/prepare", { method: "POST" });
      if (!ready.ok) throw new Error((await ready.json()).detail);
      run.stream = await navigator.mediaDevices.getUserMedia({
        // Without this, the assistant would hear its own voice.
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      })
        .catch((error) => { throw new Error(microphoneProblem(error)); });
      if (this.#run !== run) return void this.#close(run);
      run.stream.getTracks()[0].onended = () => this.#fail(run, "Das Mikrofon ist nicht mehr da.");
      run.context = new AudioContext({ sampleRate: 16000 });
      await run.context.audioWorklet.addModule("/static/recorder.js");
      run.socket = new WebSocket(`ws://${location.host}/api/listen`);
      await new Promise((resolve, reject) => {
        run.socket.onopen = resolve;
        run.socket.onclose = () => reject(new Error("Keine Verbindung zum Dienst."));
      });
      if (this.#run !== run) return void this.#close(run);
      run.socket.onclose = ({ reason }) =>
        this.#fail(run, reason || "Das Zuhören wurde beendet: keine Verbindung zum Dienst.");
      run.socket.onmessage = ({ data }) => {
        if (this.#run !== run || this.#paused) return;
        const event = JSON.parse(data);
        if ("is_speech" in event) this.#speech(event.is_speech, event.is_long);
        else this.#heard(event);
      };
      if (this.#busy) run.socket.send("busy");
      if (this.#direct) run.socket.send("direct");
      if (this.#asking) run.socket.send("asks");
      const node = new AudioWorkletNode(run.context, "recorder", { numberOfOutputs: 0 });
      node.port.onmessage = ({ data }) => this.#collect(run, data);
      run.context.createMediaStreamSource(run.stream).connect(node);
    } catch (error) {
      this.#fail(run, error.message);
    }
  }

  stop() {
    const run = this.#run;
    this.#run = null;
    if (run) this.#close(run);
  }

  /** While paused, nothing leaves the page, and what was heard before is forgotten. */
  pause(paused) {
    if (paused === this.#paused) return;
    this.#paused = paused;
    if (!this.#run) return;
    this.#run.filled = 0;
    if (paused) this.forget();
  }

  /** Drops a question that has not been finished. */
  forget() { this.#tell("reset"); }

  /** While the assistant works or speaks, the service pays special attention to "stopp". */
  setBusy(busy) {
    if (busy === this.#busy) return;
    this.#busy = busy;
    this.#tell(busy ? "busy" : "idle");
  }

  /** While an approval request is shown, a single "ja" is an answer as well. */
  setAsking(asking) {
    if (asking === this.#asking) return;
    this.#asking = asking;
    this.#tell(asking ? "asks" : "asked");
  }

  /** In a conversation, everything counts as a question, also without the name. */
  setDirect(direct) {
    if (direct === this.#direct) return;
    this.#direct = direct;
    this.#tell(direct ? "direct" : "named");
  }

  /** What the assistant is about to say, which must not be taken for a question. */
  expect(text) { if (this.#direct) this.#tell(`say:${text}`); }

  #tell(message) {
    if (this.#run?.socket?.readyState === WebSocket.OPEN) this.#run.socket.send(message);
  }

  #collect(run, samples) {
    if (this.#run !== run) return;
    if (!run.isReady) {
      run.isReady = true;
      this.#ready();
    }
    if (this.#paused) return;
    for (const value of samples) {
      run.piece[run.filled++] = Math.max(-1, Math.min(1, value)) * 32767;
      if (run.filled < PIECE) continue;
      run.socket.send(run.piece);
      run.filled = 0;
    }
  }

  #fail(run, message) {
    if (this.#run !== run) return void this.#close(run); // switched off meanwhile
    this.stop();
    this.#ended(message);
  }

  #close(run) {
    for (const track of run.stream?.getTracks() ?? []) track.stop();
    if (run.context && run.context.state !== "closed") run.context.close();
    if (run.socket) {
      run.socket.onclose = null;
      run.socket.close();
    }
  }
}

function microphoneProblem(error) {
  return error.name === "NotAllowedError"
    ? "Der Zugriff auf das Mikrofon wurde nicht erlaubt." : "Kein Mikrofon gefunden.";
}
