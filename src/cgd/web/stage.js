"use strict";

// The conversation mode: a dark stage with a face, for talking without hands. The chat goes on
// behind it; style.css hides everything but the sidebar, the way back and requests for approval.

const QUIET_GLOW = 0.45;

class Stage {
  #level;
  #changed;
  #glow = QUIET_GLOW;
  #frame = 0;

  /** `level` returns how bright the face should glow right now, from 0 to 1. */
  constructor(level, changed) {
    this.#level = level;
    this.#changed = changed;
  }

  get isOpen() { return document.body.classList.contains("stage"); }

  toggle(open = !this.isOpen) {
    if (open === this.isOpen) return;
    const apply = () => {
      document.body.classList.toggle("stage", open);
      document.getElementById("stage").hidden = !open;
      cancelAnimationFrame(this.#frame);
      if (open) this.#follow();
      this.#changed(open);
    };
    const isCalm = matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (isCalm || !document.startViewTransition) return void apply();
    // Cross-fades the whole page. Being skipped, for example in a hidden window, does no harm.
    document.startViewTransition(apply).ready.catch(() => {});
  }

  showFace(avatar) {
    for (const image of document.querySelectorAll("#stage img")) {
      const source = `/static/avatars/${avatar}.jpeg`;
      if (image.getAttribute("src") !== source) image.src = source;
    }
  }

  /** Lets the glow follow the level, slowly enough not to flicker. */
  #follow() {
    const wanted = QUIET_GLOW + (1 - QUIET_GLOW) * this.#level();
    const next = this.#glow + (wanted - this.#glow) * 0.08;
    if (Math.abs(next - this.#glow) > 0.0005) {
      this.#glow = next;
      document.getElementById("glow").style.opacity = next.toFixed(3);
    }
    this.#frame = requestAnimationFrame(() => this.#follow());
  }
}
