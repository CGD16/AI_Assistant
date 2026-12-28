"use strict";

// Keeps the microphone open and passes the sound on to the local service, which answers when
// somebody says the name of the assistant.

const PIECE = 4800; // samples, 0.3 seconds

class NameListener {
  #run = null; // { stream, context, socket, piece, filled }
  #paused = false;
  #heard;
  #ended;

  /** `heard` gets { called, command, is_name_alone }, `ended` a message if listening stopped by itself. */
  constructor(heard, ended) {
    this.#heard = heard;
    this.#ended = ended;
  }

  get isActive() { return this.#run !== null; }

  async start() {
    const run = { piece: new Int16Array(PIECE), filled: 0 };
    this.#run = run;
    try {
      const ready = await fetch("/api/speech/prepare", { method: "POST" });
      if (!ready.ok) throw new Error((await ready.json()).detail);
      run.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 } })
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
        if (this.#run === run && !this.#paused) this.#heard(JSON.parse(data));
      };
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
  forget() {
    if (this.#run?.socket?.readyState === WebSocket.OPEN) this.#run.socket.send("reset");
  }

  #collect(run, samples) {
    if (this.#paused || this.#run !== run) return;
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
