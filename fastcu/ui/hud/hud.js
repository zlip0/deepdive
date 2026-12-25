/* The capsule at the bottom of the screen (a level meter and one line of text; in text mode, a text box) and, above it, the bubble with what OpenDive says
   and the card with a question. Driven only by engine events (fastcu/ui/events.py). What an action does is seen in the app it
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
  // an address, a URL or a path keeps its case ("sam@example.com" is not "Sam@example.com")
  function cap(s) { return s && !/[@/]|^[a-z0-9-]+\.[a-z]{2,}\b/.test(s) ? s.charAt(0).toUpperCase() + s.slice(1) : s; }
  var MSG_MS = 3000, MSG_MIN_MS = 1400, MSG_BEAT_MS = 1400, HIDE_MS = 260, CAPTION_HOLD_MS = 1600;
  var AGENT_END = { done: "Done", shown: "Shown, nothing done", stopped: "Stopped", failed: "Couldn’t finish" };
  // how long the bubble stays: time to notice it, plus time to read it
  function readingMs(s) { return Math.min(16000, 2600 + 62 * s.length); }

  // ------------------------------------------------------------------ the HUD
  function HUD(mount) {
    this.mount = mount;
    this.mode = "act";
    this.state = "idle";
    this.shownState = "idle";
    this.words = [];
    this.actions = {};
    this.card = null;
    this.typing = false;                   // text mode
    this.inCommand = false;
    this.lastEsc = -1e9;
    this.msg = null;                       // the one-line message that has the caption's place now
    this.queue = [];                       // messages waiting for it
    this.sticky = null;                    // what the reasoning model does now (stays until it is done)
    this.agent = null;
    this.bubble = null;                    // what OpenDive says now
    this.shown = false;                    // on screen (the shell hides its panel when false)
    this.capShown = false;                 // the capsule itself (the bubble can be there without it)
    this.seen = {};                        // errors already shown (the shell repeats its notices)
    this.build();
  }

  HUD.prototype.build = function () {
    var root = el("div", "fc-hud");
    root.setAttribute("role", "group");
    root.setAttribute("aria-label", "OpenDive");
    root.setAttribute("data-visible", "false");
    root.innerHTML =
      '<div class="fc-bubble-wrap"><div class="fc-bubble fc-surface" role="status" aria-live="polite"></div></div>' +
      '<div class="fc-card-wrap"><div class="fc-card fc-surface" role="alertdialog" aria-modal="false"></div></div>' +
      '<div class="fc-cap fc-surface" data-state="idle" data-line="caption">' +
      '  <div class="fc-orb" aria-hidden="true"><i></i><i></i><i></i><i></i></div>' +
      '  <div class="fc-line"><div class="fc-words"></div><div class="fc-ph"></div><div class="fc-msg"></div></div>' +
      '  <textarea class="fc-input" rows="1" maxlength="20000" aria-label="Tell OpenDive what to do"></textarea>' +
      '  <span class="fc-tag" hidden></span>' +
      '  <button class="fc-stop" type="button" title="Stop" aria-label="Stop"><i></i></button>' +
      '  <div class="fc-sr" aria-live="polite"></div>' +
      '</div>';
    this.mount.appendChild(root);
    var q = function (s) { return root.querySelector(s); };
    this.root = root;
    this.cap = q(".fc-cap");
    this.orb = q(".fc-orb");
    this.line = q(".fc-line");
    this.wordsEl = q(".fc-words");
    this.phEl = q(".fc-ph");
    this.msgEl = q(".fc-msg");
    this.input = q(".fc-input");
    this.tagEl = q(".fc-tag");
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
    this.cap.addEventListener("mousedown", function (ev) {      // anywhere on the capsule is in the box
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
    // (the bubble draws its own material, so that it can move and fade as one: the shell only makes room for it)
    var parts = [this.capShown ? this.cap : null, this.cardWrap.classList.contains("open") ? this.cardEl : null];
    parts.forEach(function (n) {             // layout boxes (offset*), not the boxes of a transition in flight
      if (!n || n.offsetHeight <= 1) return;
      var rad = Math.min(parseFloat(getComputedStyle(n).borderTopLeftRadius) || 0, n.offsetHeight / 2);   // the glass piece's corner radius
      surfaces.push([n.offsetLeft - root.offsetLeft, n.offsetTop - root.offsetTop, n.offsetWidth, n.offsetHeight, rad]);
    });
    var r = { width: root.offsetWidth, height: root.offsetHeight };
    fastcu.send({ cmd: "layout", width: Math.ceil(r.width), height: Math.ceil(r.height), surfaces: this.shown ? surfaces : [],
                  visible: this.shown, fading: !!(this.shown && this.hideTask) });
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
    this.stopBtn.title = e.on ? "Stop and forget" : "Stop";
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

  HUD.prototype.on_hello = function (e) {
    this.clearWords();
    this.closeCard();
    this.actions = {};
    this.queue = [];
    this.endMsg(true);
    this.sticky = this.agent = null;
    this.inCommand = false;
    this.mode = e.mode;
    if (this.typing) this.on_typing({ on: false });
    this.closeBubble();
    this.seen = {};
  };

  HUD.prototype.on_state = function (e) {
    var self = this, prev = this.state;
    this.state = e.state;
    fastcu.cancel(this.stateTask);
    if (e.state === "stopped") {
      var busy = this.inCommand || this.card || this.agent || this.msg || /acting|thinking|confirming/.test(prev);
      this.queue = [];
      this.endMsg(true);
      this.sticky = this.agent = null;
      this.closeCard();
      this.closeBubble();
      this.clearWords();
      if (busy) this.message("Stopped", { ms: MSG_MIN_MS });
      this.showState("stopped");
    } else if (e.state === "thinking") {   // shown only if it lasts: no flicker for quick calls
      this.stateTask = fastcu.later(120, function () { self.thinkingSince = fastcu.now(); self.showState("thinking"); self.sync(); });
    } else if (this.shownState === "thinking" && fastcu.now() - (this.thinkingSince || 0) < 300) {
      this.stateTask = fastcu.later(300 - (fastcu.now() - this.thinkingSince), function () { self.showState(self.state); self.sync(); });
    } else if (e.state === "idle" && this.findMsg("stopped")) {
      /* the stop square stays while the line says "Stopped" */
    } else {
      this.showState(e.state);
    }
  };

  HUD.prototype.showState = function (s) {
    this.shownState = s;
    this.cap.setAttribute("data-state", s);
  };

  HUD.prototype.on_level = function (e) {
    var self = this;
    this.lvl = (this.lvl || 0) * 0.35 + Math.max(0, Math.min(1, e.level)) * 0.65;
    this.orb.style.setProperty("--lvl", this.lvl.toFixed(3));
    this.cap.classList.add("has-level");
    fastcu.cancel(this.levelTask);
    this.levelTask = fastcu.later(700, function () { self.cap.classList.remove("has-level"); self.lvl = 0; });
  };

  HUD.prototype.on_command = function (e) {
    var self = this;
    fastcu.cancel(this.clearTask);
    if (e.phase === "start") {
      this.clearWords();
      this.inCommand = true;
      if (this.bubble && this.bubble.kind !== "question") this.closeBubble();      // a question stays until it is answered
    } else {
      this.inCommand = false;
      if (e.stopped) { this.clearWords(); return; }
      this.clearTask = fastcu.later(CAPTION_HOLD_MS, function () {
        self.wordsEl.classList.add("fading");
        self.clearTask = fastcu.later(330, function () { self.clearWords(); self.sync(); });
      });
    }
  };

  HUD.prototype.on_word = function (e) {
    // the person is speaking again: the line is theirs. A message that is still up gives way once it has had
    // its minimum time (its second beat, the detail, is dropped; the tooltip keeps it)
    if (this.msg && e.i === 0 && !this.msg.hurried) { this.msg.hurried = true; this.hurryMsg(MSG_MIN_MS); }
    var w = this.words[e.i];
    if (e.revised && w) { w.el.textContent = e.text; w.text = e.text; this.fitLine(); return; }
    w = { i: e.i, text: e.text, el: text("span", "fc-w new", e.text) };
    this.words[e.i] = w;
    this.wordsEl.appendChild(w.el);
    fastcu.later(700, function () { w.el.classList.remove("new"); });
    this.fitLine();
  };

  // the caption is one line: when it is full the row slides left (the left edge fades out)
  HUD.prototype.fitLine = function () {
    var over = Math.max(0, Math.ceil(this.wordsEl.offsetWidth + 8 - this.line.clientWidth));
    this.wordsEl.style.transform = over ? "translateX(" + (-over) + "px)" : "";
    this.line.classList.toggle("overflow", over > 0 && !this.msg && !this.sticky);
  };

  HUD.prototype.clearWords = function () {
    fastcu.cancel(this.clearTask);
    this.wordsEl.innerHTML = "";
    this.wordsEl.classList.remove("fading");
    this.wordsEl.style.transform = "";
    this.words = [];
    this.line.classList.remove("overflow");
  };

  HUD.prototype.on_action = function (e) {
    var self = this;
    this.actions[e.id] = e;
    this.orb.classList.remove("fire");
    void this.orb.offsetWidth;             // restart the pulse
    this.orb.classList.add("fire");
    fastcu.cancel(this.fireTask);
    this.fireTask = fastcu.later(540, function () { self.orb.classList.remove("fire"); });
    if (this.agent) this.step(e.label);
  };

  HUD.prototype.on_result = function (e) {
    var a = this.actions[e.action] || {}, st = e.status;
    delete this.actions[e.action];
    if (st === "done") return;                       // the computer shows it
    if (st === "dry_run") { if (!this.agent && !a.rect) this.message(e.label); return; }     // (else the ring's label says it)
    if (e.why === "you stopped it") return;          // the "Stopped" line says it
    this.message(e.label, { tone: "warn", sub: e.why });
  };

  HUD.prototype.on_confirm = function (e) { this.openCard(e); };

  HUD.prototype.on_confirm_result = function (e) {
    if (!this.card || this.card.id !== e.id) return;
    var self = this, b = this.cardEl.querySelector(e.answer === "yes" ? "button.primary" : "button.cancel");
    if (b && !this.card.answered) b.classList.add("pressed");      // answered elsewhere (voice, a replay)
    this.card.answered = true;
    fastcu.later(160, function () { self.closeCard(); self.sync(); });
  };

  // -- the reasoning model: its name in the tag, what it does now in the caption's place, one last line
  HUD.prototype.on_agent = function (e) {
    if (e.phase === "start") {
      this.agent = { label: e.label };
      this.step("Looking at the screen");
      this.say(e.label + " works on it");
    }
    if (e.phase === "plan" && e.text) { this.step(e.text); this.say(e.text); }
    if (e.phase === "end") {
      this.agent = this.sticky = null;
      if (e.status === "stopped" || this.bubble) return;       // "Stopped" is on the line already; or the bubble says it
      this.message(AGENT_END[e.status], { tone: e.status === "failed" ? "warn" : "" });
    }
  };

  HUD.prototype.step = function (s) {
    this.sticky = { text: s };
    if (!this.msg) this.renderMsg();
  };

  HUD.prototype.on_note = function (e) { this.message(e.text, { sub: e.sub }); };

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

  // ------------------------------------------------------------------ the one-line message
  HUD.prototype.message = function (s, opt) {
    opt = opt || {};
    var m = { text: s, sub: opt.sub || "", tone: opt.tone || "", ms: opt.ms || MSG_MS, key: opt.key || (s === "Stopped" ? "stopped" : ""),
              title: opt.title || "" };
    this.queue.push(m);
    this.say(s + (m.sub ? ": " + m.sub : ""));
    if (!this.msg) { this.nextMsg(); return; }
    this.hurryMsg(MSG_MIN_MS + (this.msg.split ? MSG_BEAT_MS : 0));                       // someone is waiting: make room
  };

  // The message on the line ends as soon as it has been there for `least` ms (at once if it already has).
  HUD.prototype.hurryMsg = function (least) {
    var self = this, left = Math.max(0, least - (fastcu.now() - this.msg.since));
    fastcu.cancel(this.msgTask);
    this.msgTask = fastcu.later(left, function () { self.nextMsg(); self.sync(); });
  };

  HUD.prototype.findMsg = function (key) {
    if (this.msg && this.msg.key === key) return this.msg;
    for (var i = 0; i < this.queue.length; i++) if (this.queue[i].key === key) return this.queue[i];
    return null;
  };

  HUD.prototype.nextMsg = function () {
    var self = this;
    fastcu.cancel(this.msgTask);
    fastcu.cancel(this.beatTask);
    var m = this.msg = this.queue.shift() || null;
    if (m) m.since = fastcu.now();
    this.renderMsg();
    if (!m) return;
    // a detail that does not fit beside the line gets the line's second beat to itself
    if (m.split) this.beatTask = fastcu.later(MSG_BEAT_MS, function () { if (self.msg === m) { m.beat = 2; self.renderMsg(); } });
    this.msgTask = fastcu.later(m.ms + (m.split ? MSG_BEAT_MS - 400 : 0), function () { self.nextMsg(); self.sync(); });
  };

  HUD.prototype.endMsg = function (silent) {
    fastcu.cancel(this.msgTask);
    fastcu.cancel(this.beatTask);
    this.msg = null;
    if (!silent) this.renderMsg();
  };

  HUD.prototype.renderMsg = function () {
    var m = this.msg || this.sticky, n = this.msgEl;
    if (!m) return;                        // keeps its last text while it fades out
    var second = m.beat === 2 && !!m.sub;     // the second beat: the detail alone
    n.textContent = "";
    n.appendChild(text("span", "main" + (second ? " more" : ""), second ? cap(m.sub) : m.text));
    if (m.sub && !second) n.appendChild(text("span", "sub", m.sub));
    n.classList.toggle("step", !this.msg);
    n.title = m.title || (m.text + (m.sub ? ": " + m.sub : ""));
    if (m.sub && !second) {                  // beside the line only when all of it fits; else it follows (nextMsg)
      m.split = n.scrollWidth > n.clientWidth + 1;
      if (m.split) n.removeChild(n.lastChild);
    }
    n.classList.remove("swap");
    void n.offsetWidth;
    n.classList.add("swap");
  };

  // ------------------------------------------------------------------ what is on screen now
  HUD.prototype.capWanted = function () {
    return this.typing || this.state !== "idle" || !!this.msg || this.queue.length > 0 || !!this.card || !!this.sticky || this.inCommand;
  };
  HUD.prototype.wanted = function () { return !!this.bubble || this.capWanted(); };

  HUD.prototype.sync = function () {
    var self = this, c = this.cap;
    // the line
    var line = (this.msg || this.sticky) ? "message" : this.words.length ? "caption" :
      (this.shownState === "listening" ? "placeholder" : "caption");
    if (c.getAttribute("data-line") !== line) c.setAttribute("data-line", line);
    this.phEl.textContent = "Listening";
    var now = this.msg || this.sticky;       // in text mode it is told in the empty box
    this.input.placeholder = now ? now.text + (now.sub ? ": " + now.sub : "") : "Tell OpenDive what to do";
    c.setAttribute("data-tone", this.msg ? this.msg.tone : "");
    // the tag
    var tag = this.agent ? this.agent.label : this.mode === "show" ? "Show me" : "";
    if (tag) { this.tagEl.textContent = tag; this.tagEl.className = "fc-tag" + (this.agent ? " online" : ""); }
    if (this.tagEl.hidden !== !tag) {
      this.tagEl.hidden = !tag;
      if (this.typing) this.growInput();       // the box has another width now
    }
    this.fitLine();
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
        self.clearWords();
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
