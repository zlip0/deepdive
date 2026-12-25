/* The orb at the top of the screen, which glows with the sound it hears (in text mode, a small text box), and below it the bubble with
   what OpenDive says and the card with a question. It never tells what is being done. Driven only by engine events (fastcu/ui/events.py). What an action does is seen in the app it
   acts on, and as a ring at its target (ring.js).

     window.fastcu.onEvent(e)     every event arrives here
     window.fastcu.send(cmd)      the only way out: one command, through window.webkit.messageHandlers.fastcu (or fastcu.bridge)
     window.fastcu.tick(ms)       time, for what is delayed; real time unless fastcu.noAutoClock is set (tests)

   Nothing here goes to the network, and nothing is confirmed by a timer: only the person answers a card. */
(function () {
  "use strict";
  var fastcu = (window.fastcu = window.fastcu || {});
  var V = 1;

  // ------------------------------------------------------------------ time
  var tasks = [];
  var nowMs = 0;
  fastcu.now = function () { return nowMs; };
  fastcu.later = function (ms, fn) { var t = { at: nowMs + ms, fn: fn }; tasks.push(t); return t; };
  fastcu.cancel = function (t) { if (t) t.fn = null; };
  fastcu.tick = function (ms) {             // each due task runs at its own time: what it schedules follows from there
    for (var guard = 0; guard < 1000; guard++) {
      var due = null, k = -1;
      for (var i = 0; i < tasks.length; i++) {
        if (tasks[i].at <= ms && (due === null || tasks[i].at < due.at)) { due = tasks[i]; k = i; }
      }
      if (!due) break;
      tasks.splice(k, 1);
      if (due.at > nowMs) nowMs = due.at;
      if (due.fn) due.fn();
    }
    if (ms > nowMs) nowMs = ms;
  };
  function realClock() {
    var t0 = performance.now() - nowMs;
    setInterval(function () { fastcu.tick(performance.now() - t0); }, 30);
  }

  // ------------------------------------------------------------------ bridge
  fastcu.send = function (cmd) {
    var c = Object.assign({ v: V }, cmd);
    try {
      if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.fastcu) {
        window.webkit.messageHandlers.fastcu.postMessage(c);
      } else if (typeof fastcu.bridge === "function") {
        fastcu.bridge(c);
      }
    } catch (err) { /* the bridge is gone: nothing else to do */ }
    return c;
  };
  fastcu.onEvent = function (e) {
    if (typeof e === "string") e = JSON.parse(e);
    if (!e || e.v !== V || !e.type) return;
    if (hud) hud.handle(e);
  };

  // ------------------------------------------------------------------ helpers
  function el(tag, cls, html) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (html !== undefined) n.innerHTML = html;
    return n;
  }
  function text(tag, cls, s) { var n = el(tag, cls); n.textContent = s; return n; }
  var HIDE_MS = 260;
  // how long the bubble stays: time to notice it, plus time to read it
  function readingMs(s) { return Math.min(16000, 2600 + 62 * s.length); }

  // ------------------------------------------------------------------ the HUD
  function HUD(mount) {
    this.mount = mount;
    this.state = "idle";
    this.actions = {};
    this.card = null;
    this.typing = false;                   // text mode
    this.inCommand = false;
    this.lastEsc = -1e9;
    this.bubble = null;                    // what OpenDive says now
    this.shown = false;                    // on screen (the shell hides its panel when false)
    this.capShown = false;                 // the orb or the box itself (the bubble can be there without it)
    this.seen = {};                        // errors already shown (the shell repeats its notices)
    this.build();
  }

  HUD.prototype.build = function () {
    var root = el("div", "fc-hud");
    root.setAttribute("role", "group");
    root.setAttribute("aria-label", "OpenDive");
    root.setAttribute("data-visible", "false");
    root.innerHTML =
      '<div class="fc-cap">' +
      '  <div class="fc-orb" aria-hidden="true"></div>' +
      '  <textarea class="fc-input" rows="1" maxlength="20000" aria-label="Tell OpenDive what to do" placeholder="Tell OpenDive what to do"></textarea>' +
      '  <button class="fc-stop" type="button" title="Stop and forget" aria-label="Stop"><i></i></button>' +
      '  <div class="fc-sr" aria-live="polite"></div>' +
      '</div>' +
      '<div class="fc-card-wrap"><div class="fc-card fc-surface" role="alertdialog" aria-modal="false"></div></div>' +
      '<div class="fc-bubble-wrap"><div class="fc-bubble fc-surface" role="status" aria-live="polite"></div></div>';
    this.mount.appendChild(root);
    var q = function (s) { return root.querySelector(s); };
    this.root = root;
    this.cap = q(".fc-cap");
    this.input = q(".fc-input");
    this.stopBtn = q(".fc-stop");
    this.live = q(".fc-sr");
    this.cardWrap = q(".fc-card-wrap");
    this.cardEl = q(".fc-card");
    this.bubbleWrap = q(".fc-bubble-wrap");
    this.bubbleEl = q(".fc-bubble");
    var self = this;
    this.stopBtn.addEventListener("click", function () { fastcu.send({ cmd: "stop" }); });
    this.bubbleEl.addEventListener("click", function () { self.closeBubble(); self.sync(); });
    this.bubbleEl.addEventListener("mouseenter", function () { fastcu.cancel(self.bubbleTask); });       // being read: it stays
    this.bubbleEl.addEventListener("mouseleave", function () { if (self.bubble) self.bubbleFor(1600); });
    this.input.addEventListener("input", function () {
      var some = self.input.value !== "";
      if (some && !self.drafting) fastcu.send({ cmd: "draft" });
      self.drafting = some;
      self.growInput();
    });
    this.cap.addEventListener("mousedown", function (ev) {      // anywhere on the pill is in the box
      if (!self.typing || ev.target === self.input || self.stopBtn.contains(ev.target)) return;
      ev.preventDefault();
      self.input.focus();
    });
    document.addEventListener("keydown", function (ev) { self.onKey(ev); });
    this.sync();
    if (window.ResizeObserver) {
      new ResizeObserver(function () { self.reportLayout(); }).observe(root);
    }
  };

  // -- for the Mac shell: the size and rounded shapes of what is drawn, and whether anything is on screen
  HUD.prototype.reportLayout = function () {
    if (!document.documentElement.classList.contains("fc-native")) return;
    var root = this.root, surfaces = [];
    // (the orb and the bubble draw their own material, so that it can move and fade as one: the shell only makes room for it)
    var parts = [this.capShown && this.typing ? this.cap : null, this.cardWrap.classList.contains("open") ? this.cardEl : null];
    parts.forEach(function (n) {             // layout boxes (offset*), not the boxes of a transition in flight
      if (!n || n.offsetHeight <= 1) return;
      var rad = Math.min(parseFloat(getComputedStyle(n).borderTopLeftRadius) || 0, n.offsetHeight / 2);   // the glass piece's corner radius
      surfaces.push([n.offsetLeft - root.offsetLeft, n.offsetTop - root.offsetTop, n.offsetWidth, n.offsetHeight, rad]);
    });
    var r = { width: root.offsetWidth, height: root.offsetHeight };
    fastcu.send({ cmd: "layout", width: Math.ceil(r.width), height: Math.ceil(r.height), surfaces: this.shown ? surfaces : [],
                  visible: this.shown, touch: !!(this.typing || this.card || this.bubble), fading: !!(this.shown && this.hideTask) });
  };

  HUD.prototype.onKey = function (ev) {
    if (ev.repeat || ev.isComposing) {
      if (ev.key === "Enter" && !ev.isComposing && this.typing && !ev.shiftKey) ev.preventDefault();
      return;
    }
    if (this.typing && ev.key === "Escape") {      // the keyboard goes back to the app in front; what was written stays
      ev.preventDefault();
      if (this.card) this.answer("no"); else fastcu.send({ cmd: "leave" });
    } else if (this.typing && ev.key === "Enter") {
      if (ev.shiftKey) return;                     // a new line
      ev.preventDefault();
      if (this.input.value.trim()) this.submit(); else this.answer("yes");       // (to a card, if there is one)
    } else if (ev.key === "Escape") {
      var t = fastcu.now();
      if (this.card) this.answer("no");
      if (t - this.lastEsc < 500) { fastcu.send({ cmd: "stop" }); this.lastEsc = -1e9; } else this.lastEsc = t;
      ev.preventDefault();
    } else if (ev.key === "Enter" && this.card && this.card.armed) {
      ev.preventDefault();
      this.answer("yes");
    }
  };

  // ------------------------------------------------------------------ text mode
  HUD.prototype.on_typing = function (e) {
    this.typing = e.on;
    this.cap.classList.toggle("typing", e.on);
    this.cap.classList.toggle("fc-surface", e.on);
    this.reportLayout();
    if (e.on) { this.input.focus({ preventScroll: true }); return; }
    this.input.blur();
    this.setInput("");
  };

  HUD.prototype.submit = function () {
    fastcu.send({ cmd: "say", text: this.input.value });
    this.setInput("");
  };

  HUD.prototype.setInput = function (s) {
    this.input.value = s;
    this.drafting = false;
    this.growInput();
  };

  HUD.prototype.growInput = function () {          // as high as what is written in it (hud.css says how high at most)
    this.input.style.height = "";
    if (this.input.value) this.input.style.height = this.input.scrollHeight + "px";
    this.reportLayout();
  };

  // ------------------------------------------------------------------ events
  HUD.prototype.handle = function (e) {
    var f = this["on_" + e.type];
    if (f) { f.call(this, e); this.sync(); }
  };

  HUD.prototype.on_hello = function () {
    this.closeCard();
    this.actions = {};
    this.inCommand = false;
    if (this.typing) this.on_typing({ on: false });
    this.closeBubble();
    this.seen = {};
  };

  HUD.prototype.on_state = function (e) {
    this.state = e.state;
    if (e.state !== "stopped") return;
    this.inCommand = false;
    this.closeCard();
    this.closeBubble();
  };

  // the glow follows the sound
  HUD.prototype.on_level = function (e) {
    var self = this;
    this.glow((this.lvl || 0) * 0.35 + Math.max(0, Math.min(1, e.level)) * 0.65);
    fastcu.cancel(this.levelTask);
    this.levelTask = fastcu.later(700, function () { self.glow(0); });
  };
  HUD.prototype.glow = function (level) {
    this.lvl = level;
    this.cap.style.setProperty("--lvl", level.toFixed(3));
  };

  HUD.prototype.on_command = function (e) {
    this.inCommand = e.phase === "start";
    if (this.inCommand && this.bubble && this.bubble.kind !== "question") this.closeBubble();      // a question stays until it is answered
  };

  // what it does is seen in the app it acts on; only "Show me", which does nothing, has to say what it would do
  HUD.prototype.on_action = function (e) { this.actions[e.id] = e; };
  HUD.prototype.on_result = function (e) {
    var a = this.actions[e.action] || {};
    delete this.actions[e.action];
    if (e.status === "dry_run" && !a.rect) this.openBubble({ kind: "answer", text: e.label });      // (else the ring's label says it)
  };

  HUD.prototype.on_confirm = function (e) { this.openCard(e); };

  HUD.prototype.on_confirm_result = function (e) {
    if (!this.card || this.card.id !== e.id) return;
    var self = this, b = this.cardEl.querySelector(e.answer === "yes" ? "button.primary" : "button.cancel");
    if (b && !this.card.answered) b.classList.add("pressed");      // answered elsewhere (voice, a replay)
    this.card.answered = true;
    fastcu.later(160, function () { self.closeCard(); self.sync(); });
  };

  HUD.prototype.on_error = function (e) {
    var k = e.where + "|" + e.message, shell = /^ui:/.test(e.where);
    if (this.seen[k]) return;
    this.seen[k] = true;
    this.openBubble({ kind: "problem", text: shell ? e.message : "Something went wrong.", sub: shell ? "" : e.message });
  };

  // ------------------------------------------------------------------ the bubble: what OpenDive says
  HUD.prototype.on_reply = function (e) {
    if (e.text) this.openBubble(e);
    else if (this.bubble && this.bubble.kind === e.kind) this.closeBubble();
  };

  HUD.prototype.openBubble = function (e) {
    var b = this.bubbleEl, w = this.bubbleWrap;
    fastcu.cancel(this.bubbleGone);
    this.bubble = { kind: e.kind };
    b.textContent = "";
    b.setAttribute("data-kind", e.kind);
    b.appendChild(text("div", "say", e.text));
    if (e.sub) b.appendChild(text("div", "sub", e.sub));
    w.classList.remove("open", "closing");
    void w.offsetWidth;                    // a new reply comes in anew
    w.classList.add("open");
    b.scrollTop = 0;
    fastcu.cancel(this.bubbleTask);
    if (e.kind !== "question") this.bubbleFor(readingMs(e.text + (e.sub || "")));
    this.reportLayout();
  };

  HUD.prototype.bubbleFor = function (ms) {
    var self = this;
    fastcu.cancel(this.bubbleTask);
    if (this.bubble.kind === "question") return;
    this.bubbleTask = fastcu.later(ms, function () { self.closeBubble(); self.sync(); });
  };

  HUD.prototype.closeBubble = function () {
    var w = this.bubbleWrap, self = this;
    fastcu.cancel(this.bubbleTask);
    if (!this.bubble) return;
    this.bubble = null;
    w.classList.remove("open");
    w.classList.add("closing");
    this.bubbleGone = fastcu.later(HIDE_MS, function () { w.classList.remove("closing"); self.reportLayout(); });
  };

  // ------------------------------------------------------------------ what is on screen now
  HUD.prototype.capWanted = function () {
    return this.typing || !!this.card || this.inCommand || !/^(idle|stopped)$/.test(this.state);
  };
  HUD.prototype.wanted = function () { return !!this.bubble || this.capWanted(); };

  HUD.prototype.sync = function () {
    var self = this;
    // on screen or not
    var want = this.wanted(), capsule = this.capWanted() || !want;      // (when all of it goes, it goes together)
    this.root.setAttribute("data-capsule", String(capsule));
    if (this.capShown !== capsule) { this.capShown = capsule; if (this.shown && want) this.reportLayout(); }
    if (want) {
      var wasFading = !!this.hideTask;
      fastcu.cancel(this.hideTask);
      this.hideTask = null;
      this.root.setAttribute("data-visible", "true");
      if (!this.shown) { this.shown = true; this.reportLayout(); }
      else if (wasFading) this.reportLayout();   // back before it was gone: the shell's panel fades back in
    } else if (this.shown && !this.hideTask) {
      this.root.setAttribute("data-visible", "false");
      this.hideTask = fastcu.later(HIDE_MS, function () {
        self.hideTask = null;
        if (self.wanted()) return;
        self.shown = false;
        self.reportLayout();
      });
      this.reportLayout();                     // fading: the shell fades its material and shadow with the capsule
    }
  };

  // ------------------------------------------------------------------ the confirmation card
  HUD.prototype.openCard = function (e) {
    var self = this, c = this.cardEl;
    c.innerHTML = "";
    c.appendChild(text("div", "what", e.what));
    if (e.reason) c.appendChild(text("div", "why", e.reason));
    var row = el("div", "actions");
    var no = el("button", "cancel"), yes = el("button", "primary");
    no.appendChild(document.createTextNode("Cancel"));
    no.appendChild(text("kbd", "", "esc"));
    yes.appendChild(document.createTextNode("Confirm"));
    yes.appendChild(text("kbd", "", "return"));
    no.type = yes.type = "button";
    no.setAttribute("aria-label", "Cancel (Esc)");
    yes.setAttribute("aria-label", "Confirm (Return)");
    no.disabled = yes.disabled = true;      // armed after a moment: a key already on its way never answers it
    row.appendChild(no);
    row.appendChild(yes);
    c.appendChild(row);
    c.setAttribute("aria-label", "Confirm: " + e.what);
    no.addEventListener("click", function () { self.answer("no"); });
    yes.addEventListener("click", function () { self.answer("yes"); });
    this.card = { id: e.id, armed: false, answered: false };
    var card = this.card;
    fastcu.later(300, function () { if (self.card === card) { card.armed = true; no.disabled = yes.disabled = false; } });
    this.cardWrap.classList.remove("closing");
    this.cardWrap.classList.add("open");
    this.say("Confirm: " + e.what + ". " + e.reason);
    this.reportLayout();
  };

  HUD.prototype.answer = function (a) {
    var card = this.card;
    if (!card || card.answered || (a === "yes" && !card.armed)) return;
    card.answered = true;
    var b = this.cardEl.querySelector(a === "yes" ? "button.primary" : "button.cancel");
    if (b) b.classList.add("pressed");
    fastcu.send({ cmd: "confirm", id: card.id, answer: a });
  };

  HUD.prototype.closeCard = function () {
    var w = this.cardWrap, self = this;
    this.card = null;
    if (!w.classList.contains("open")) return;
    w.classList.remove("open");
    w.classList.add("closing");
    fastcu.later(150, function () { if (!w.classList.contains("open")) { w.classList.remove("closing"); self.reportLayout(); } });
  };

  HUD.prototype.say = function (s) { this.live.textContent = s; };

  // ------------------------------------------------------------------ start
  var hud = null;
  fastcu.mountHUD = function (mount) {
    hud = new HUD(mount);
    fastcu.hud = hud;
    return hud;
  };
  // no transparent web view on this Mac (the shell says so): the page draws its own solid material
  function boot() {
    if (fastcu.opaque) document.documentElement.classList.add("fc-opaque");
    var m = document.getElementById("fastcu-hud");
    if (m && !hud) fastcu.mountHUD(m);
    if (!fastcu.noAutoClock) realClock();
    if (!fastcu.noReady) fastcu.send({ cmd: "ready" });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot); else boot();
})();
