"use strict";

// Reads an answer aloud while it is still being written. The service turns each part into sound;
// this file decides where a part ends, and plays the parts one after the other.

const CODE_HINT = "Den Code siehst du im Fenster.";
const FENCE = /^\s*(```|~~~)/;
const WHOLE_LINE = /^\s*(\||[*_]*Quelle)/; // table rows and sources are not divided
const PART_LIMIT = 1500; // characters; the service accepts slightly more
const PARTS_AHEAD = 3;
// A sentence ends before a capital letter, but not after "28." or "z. B.".
const SENTENCE_END = /(?<=[\p{L}\p{N}%)\]"“*`]{3}[.!?…]["“)*]*)\s+(?=["„(*[]*\p{Lu})/gu;
const NO_END = /(?:\d|\b(?:bzw|usw|etc|ca|vgl|ggf|evtl|inkl|exkl|zzgl|sog|Prof|Abs|Art|Std|Min|Sek|Mio|Mrd|Tel|Str|Nr))\.$/;

class Speaker {
  #run = null; // { context, volume, meter, controller, rest, inCode, parts, sources, end, complete, wake }
  #recent = []; // the last parts that were said
  #changed;
  #failed;
  #says;

  /** `changed` is called when speaking or its sound starts or ends, `failed` with a message for the user, `says` with every part before it is heard. */
  constructor(changed, failed, says) {
    this.#says = says;
    this.#changed = changed;
    this.#failed = failed;
  }

  get isActive() { return this.#run !== null; }

  /** Whether something can be heard. While an answer is prepared, only `isActive` is true. */
  get isSounding() { return Boolean(this.#run?.sources.size); }

  /** How loud the voice is right now, from 0 to 1. */
  get level() {
    if (!this.#run?.sources.size) return 0;
    const samples = new Float32Array(this.#run.meter.fftSize);
    this.#run.meter.getFloatTimeDomainData(samples);
    const power = samples.reduce((sum, sample) => sum + sample * sample, 0) / samples.length;
    return Math.min(1, Math.sqrt(power) * 6);
  }

  start() {
    this.stop();
    const context = new AudioContext();
    const volume = context.createGain();
    const meter = context.createAnalyser();
    meter.fftSize = 1024;
    volume.connect(meter).connect(context.destination);
    this.#recent = [];
    this.#run = {
      context, volume, meter, controller: new AbortController(), rest: "", inCode: false,
      parts: [], sources: new Set(), end: 0, complete: false, wake: () => {},
    };
    this.#play(this.#run);
    this.#changed();
  }

  /** The next piece of the answer, as Markdown. */
  add(text) {
    if (!this.#run) return;
    this.#run.rest += text;
    this.#divide(false);
  }

  /** Nothing more belongs to the current paragraph, so it can be said. */
  flush() { if (this.#run) this.#divide(true); }

  /** The answer is complete. Speaking ends when everything has been said. */
  finish() {
    if (!this.#run) return;
    this.#divide(true);
    this.#run.complete = true;
    this.#run.wake();
  }

  stop() {
    const run = this.#run;
    if (!run) return;
    this.#run = null;
    run.controller.abort();
    run.wake();
    run.context.close();
    this.#changed();
  }

  /** Whether the word is being said now, or was a moment ago. */
  isSaying(word) {
    return this.isActive && this.#recent.some((part) => part.includes(word));
  }

  /** While somebody else speaks, so that the microphone understands them better. */
  lower(isLow) {
    const { volume, context } = this.#run ?? {};
    volume?.gain.setTargetAtTime(isLow ? 0.15 : 1, context.currentTime, 0.05);
  }

  /** Stands still while somebody seems to interrupt, and goes on at the same place. */
  hold(isHeld) {
    const context = this.#run?.context;
    if (context && isHeld !== (context.state === "suspended")) {
      (isHeld ? context.suspend() : context.resume()).catch(() => {}); // closed meanwhile
    }
  }

  #divide(everything) {
    const run = this.#run;
    for (;;) {
      const end = run.rest.indexOf("\n") + 1;
      if (!end) break;
      this.#line(run.rest.slice(0, end));
      run.rest = run.rest.slice(end);
    }
    if (everything) {
      this.#line(run.rest);
      run.rest = "";
      run.inCode = false;
    } else if (!run.inCode && !FENCE.test(run.rest) && !WHOLE_LINE.test(run.rest)) {
      const sentences = divideSentences(run.rest);
      run.rest = sentences.pop();
      this.#say(sentences);
    }
    run.wake();
  }

  #line(line) {
    const run = this.#run;
    if (FENCE.test(line)) {
      if (!run.inCode) run.parts.push(CODE_HINT);
      run.inCode = !run.inCode;
    } else if (!run.inCode && line.trim()) {
      this.#say(WHOLE_LINE.test(line) ? [line] : divideSentences(line));
    }
  }

  #say(sentences) {
    for (const sentence of sentences) {
      for (let i = 0; i < sentence.length; i += PART_LIMIT) {
        this.#run.parts.push(sentence.slice(i, i + PART_LIMIT));
      }
    }
  }

  async #play(run) {
    const change = () => new Promise((resolve) => { run.wake = resolve; });
    try {
      while (this.#run === run) {
        if (!run.parts.length && run.complete && !run.sources.size) return void this.stop();
        if (!run.parts.length || run.sources.size >= PARTS_AHEAD) {
          await change();
          continue;
        }
        const part = run.parts.shift();
        const sound = await this.#fetch(run, part);
        if (!sound || this.#run !== run) continue;
        this.#recent = [...this.#recent, part].slice(-PARTS_AHEAD - 1);
        this.#says(part);
        this.#schedule(run, sound);
      }
    } catch (error) {
      if (this.#run !== run) return; // stopped meanwhile
      this.stop();
      this.#failed(error.message);
    }
  }

  async #fetch(run, text) {
    let response;
    try {
      response = await fetch("/api/speak",
        { method: "POST", body: text, signal: run.controller.signal });
    } catch {
      throw new Error("Keine Verbindung zum Dienst.");
    }
    if (response.status === 204) return null; // nothing worth saying, such as a line
    if (!response.ok) throw new Error((await response.json()).detail);
    return run.context.decodeAudioData(await response.arrayBuffer());
  }

  #schedule(run, sound) {
    const source = run.context.createBufferSource();
    source.buffer = sound;
    source.connect(run.volume);
    source.onended = () => {
      run.sources.delete(source);
      if (!run.sources.size && this.#run === run) this.#changed();
      run.wake();
    };
    const start = Math.max(run.context.currentTime + 0.03, run.end);
    source.start(start);
    run.end = start + sound.duration + 0.15;
    run.sources.add(source);
    if (run.sources.size === 1) this.#changed();
  }
}

/** The last element may be an unfinished sentence. */
function divideSentences(text) {
  const sentences = [];
  let start = 0;
  for (const { index, 0: space } of text.matchAll(SENTENCE_END)) {
    const sentence = text.slice(start, index);
    const inLink = sentence.lastIndexOf("[") > sentence.lastIndexOf(")");
    if (inLink || NO_END.test(sentence)) continue;
    sentences.push(sentence);
    start = index + space.length;
  }
  return [...sentences, text.slice(start)];
}
