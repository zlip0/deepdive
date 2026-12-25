/* OpenDive Settings: the page. It draws the state the host sends (window.opendive.update(state)) and sends one
   small command per change (send({cmd: ...})); the host (fastcu/ui/prefs.py, through the Mac shell) applies it at
   once and sends the new state back. Nothing is decided here; no key is ever in the state. */
(function () {
  "use strict";

  var S = null;                 // the last state
  var drafts = {};              // what is typed into fields, kept across redraws
  var recording = null;         // the shortcut being recorded: "ui.shortcut" | "ui.text" | null
  var toastTimer = null;
  var app = document.getElementById("app");

  // ------------------------------------------------------------------ the host
  function send(c) {
    var h = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.opendive;
    if (h) h.postMessage(c);
  }
  window.opendive = {
    update: function (state) { S = state; render(); },
    pane: function (p) { if (S) { S.pane = p; render(); } send({ cmd: "pane", pane: p }); }
  };

  // ------------------------------------------------------------------ small helpers
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function attr(o) {
    var out = "";
    for (var k in o) if (o[k] !== undefined && o[k] !== null && o[k] !== false) out += " " + k + '="' + esc(o[k] === true ? "" : o[k]) + '"';
    return out;
  }
  var SYM = { ctrl: "⌃", control: "⌃", opt: "⌥", option: "⌥", alt: "⌥", cmd: "⌘", command: "⌘", shift: "⇧" };
  var KEYNAME = { space: "Space", "return": "↩", tab: "⇥", esc: "Esc", "delete": "⌫", comma: ",", period: ".",
    slash: "/", semicolon: ";", quote: "'", minus: "-", equal: "=", left_bracket: "[", right_bracket: "]",
    backslash: "\\", grave: "`", left: "←", right: "→", up: "↑", down: "↓" };
  function keycaps(s) {
    if (!s || s === "none") return '<span class="off">Off</span>';
    if (s === "esc-esc") return "<kbd>Esc</kbd><kbd>Esc</kbd>";
    var parts = s.toLowerCase().replace(/\+/g, "-").split("-");
    var html = "";
    parts.forEach(function (p, i) {
      var isMod = SYM[p] && (i < parts.length - 1 || recordingHold(s));
      html += "<kbd>" + esc(isMod ? SYM[p] : (KEYNAME[p] || p.toUpperCase())) + "</kbd>";
    });
    return html;
  }
  function recordingHold(s) { return s.split("-").every(function (p) { return SYM[p]; }); }
  // ------------------------------------------------------------------ icons (strokes, currentColor)
  var I = {
    // brain (after Lucide's "brain", ISC licence)
    models: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5a3 3 0 1 0-5.997.125 4 4 0 0 0-2.526 5.77 4 4 0 0 0 .556 6.588A4 4 0 1 0 12 18Z"/><path d="M12 5a3 3 0 1 1 5.997.125 4 4 0 0 1 2.526 5.77 4 4 0 0 1-.556 6.588A4 4 0 1 1 12 18Z"/><path d="M15 13a4.5 4.5 0 0 1-3-4 4.5 4.5 0 0 1-3 4"/><path d="M17.599 6.5a3 3 0 0 0 .399-1.375M6.003 5.125A3 3 0 0 0 6.401 6.5M3.477 10.896a4 4 0 0 1 .585-.396M19.938 10.5a4 4 0 0 1 .585.396M6 18a4 4 0 0 1-1.967-.516M19.967 17.484A4 4 0 0 1 18 18"/></svg>',
    shortcuts: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"><rect x="1.8" y="4" width="12.4" height="8" rx="1.8"/><path d="M4.5 6.6h.01M7 6.6h.01M9.5 6.6h.01M12 6.6h.01M5.5 9.4h5" stroke-width="1.6"/></svg>',
    accounts: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><circle cx="5.5" cy="10.5" r="3"/><path d="m7.6 8.4 5.4-5.4M11 5l1.6 1.6M9.6 6.4l1.4 1.4"/></svg>',
    cloud: '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round"><path d="M3.4 9.5h5.4a2.1 2.1 0 0 0 .2-4.2 3 3 0 0 0-5.8.6 1.8 1.8 0 0 0 .2 3.6z"/></svg>',
    mic: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><rect x="5.8" y="2" width="4.4" height="7.5" rx="2.2"/><path d="M3.6 7.8a4.4 4.4 0 0 0 8.8 0M8 12.3V14"/></svg>',
  };

  // ------------------------------------------------------------------ the frame
  var PANES = [["models", "Models", "blue"], ["accounts", "Accounts", "gray"], ["shortcuts", "Shortcuts", "slate"]];

  function saved(id) { return S.keys[id].saved; }

  function sidebar() {
    var v = S.settings, on = [["elevenlabs", "Scribe"]];
    if (v["handoff.mode"] === "online") on.push([v["handoff.provider"], providerName(v["handoff.provider"])]);
    var missing = on.filter(function (a) { return !saved(a[0]); }).map(function (a) { return a[1]; });
    var foot = missing.length ? '<span class="dot orange"></span>No key yet: ' + esc(missing.join(", "))
      : '<span class="dot cloud"></span>Online: ' + esc(on.map(function (a) { return a[1]; }).join(", "));
    return '<nav class="sidebar"><div class="drag" data-drag></div>' +
      '<div class="brand" data-drag><div class="brand-mark"><img class="app-icon" alt="" draggable="false" src="icon-64.png"></div><div><div class="brand-name">OpenDive</div>' +
      '<div class="brand-sub">' + esc(S.version || "Settings") + '</div></div></div>' +
      '<div class="nav" role="tablist" aria-orientation="vertical">' + PANES.map(function (p) {
        return '<button' + attr({ role: "tab", "data-pane": p[0], "aria-current": S.pane === p[0] ? "page" : null,
          "aria-selected": S.pane === p[0] ? "true" : "false" }) + '><span class="ico ' + p[2] + '">' + I[p[0]] + '</span>' + p[1] + '</button>';
      }).join("") + '</div><div class="sidebar-foot">' + foot + '</div></nav>';
  }

  function section(title, body, opts) {
    opts = opts || {};
    return '<section class="section"' + (opts.id ? ' id="' + opts.id + '"' : "") + '>' +
      (title ? '<div class="section-head"><div class="section-title">' + title + '</div>' +
        (opts.side ? '<div class="section-side">' + opts.side + '</div>' : "") + '</div>' : "") +
      body + (opts.note ? '<p class="section-note">' + opts.note + '</p>' : "") + '</section>';
  }
  function row(title, desc, end, cls) {
    return '<div class="row' + (cls ? " " + cls : "") + '"><div class="row-main"><div class="row-title">' + title + '</div>' +
      (desc ? '<div class="row-desc">' + desc + '</div>' : "") + '</div>' + (end ? '<div class="row-end">' + end + '</div>' : "") + '</div>';
  }
  function sw(key, on, labelText) {
    return '<button class="switch" role="switch"' + attr({ "aria-checked": on ? "true" : "false", "data-switch": key, "aria-label": labelText }) + '></button>';
  }
  function statusLine(kind, text) {
    var dot = { ok: "green", warn: "orange", err: "red", busy: "busy" }[kind] || "";
    return '<span class="status ' + kind + '"><span class="dot ' + dot + '"></span>' + esc(text) + '</span>';
  }
  function provider(id) { return S.providers.filter(function (p) { return p.id === id; })[0]; }
  function providerName(id) { return provider(id).name; }

  // ------------------------------------------------------------------ Models: what is in use, changed in a sheet
  var sheet = null;            // "speech" | "reasoning" | null
  var adding = null;           // the Accounts row whose key field is open

  function pick(name, options, value, labelText) {          // a compact menu: [[value, label], ...]
    return '<span class="select"><select' + attr({ "data-pick": name, "aria-label": labelText }) + '>' + options.map(function (o) {
      return '<option' + attr({ value: o[0], selected: o[0] === value }) + '>' + esc(o[1]) + '</option>';
    }).join("") + '</select></span>';
  }
  function status(kind, text) { return '<div class="row-status">' + statusLine(kind, text) + '</div>'; }
  function job(icon, label, value, under, btn, name) {
    return '<div class="job"><span class="job-ico" aria-hidden="true">' + icon + '</span><div class="job-main">' +
      '<div class="job-label">' + label + '</div><div class="job-value">' + value + '</div>' + under + '</div>' +
      '<div class="job-end"><button class="btn"' + attr({ "data-sheet": name, "aria-haspopup": "dialog" }) + '>' + btn + '</button></div></div>';
  }

  function trouble(st) { return st && st.error ? status("err", "Last time it couldn't be used: " + sentence(st.error)) : ""; }

  function models() {
    var v = S.settings, online = v["handoff.mode"] === "online", p = v["handoff.provider"];
    var speech = !saved("elevenlabs") ? status("warn", "Needs an ElevenLabs key. OpenDive can't hear you until then.")
      : S.speech ? trouble(S.speech) : '<div class="row-status muted">Voice is off in this run.</div>';
    var reasoning = online ? esc(provider(p).model) + ' <span class="job-sub">' + esc(providerName(p)) + '</span>' : '<span class="muted">Off</span>';
    var under = !online ? status("err", "OpenDive can't do anything while this is off.") :
      (saved(p) ? "" : status("warn", "Needs a " + providerName(p) + " key. OpenDive can't act until then.")) +
      '<div class="row-status row-check">' + check("handoff.ask_first", v["handoff.ask_first"], "Ask before each request goes to it") + '</div>';
    return '<h1 class="pane-title">Models</h1><p class="pane-lede">The models OpenDive uses for each job. When one can\'t be used, OpenDive says so and does nothing.</p>' +
      '<div class="jobs">' +
      job(I.mic, "Speech to text", "Scribe v3 Live", speech, "Details", "speech") +
      job(I.models, "Looking, acting and replying", reasoning, under, online ? "Change" : "Set Up", "reasoning") +
      '</div>';
  }

  function account(id) {
    return saved(id) ? statusLine("ok", "Connected") : '<button class="btn" data-connect="' + id + '">Add Key</button>';
  }

  function sheetBody(name) {
    if (name === "speech") return ["Speech to text", "Turns your voice into words.", '<div class="group">' +
      row("Scribe v3 Live", "ElevenLabs' live speech model.", account("elevenlabs")) + '</div>',
      "While OpenDive listens, the audio goes to ElevenLabs. Nothing is sent when it isn't listening."];
    return reasoningSheet();
  }

  // where the model is asked (or Off), and how much it thinks; what is picked applies at once
  function reasoningSheet() {
    var v = S.settings, online = v["handoff.mode"] === "online", p = v["handoff.provider"];
    var rows = row("Provider", online ? esc(provider(p).note) : "OpenDive can't do anything or talk back while this is off.", (online ? account(p) : "") +
      pick("provider", [["off", "Off"]].concat(S.providers.map(function (x) { return [x.id, x.name]; })), online ? p : "off", "Provider"));
    if (online) rows += row("Thinking", "Off is the fastest. More thinking makes every step take longer.",
      pick("handoff.thinking", [["off", "Off"], ["low", "Low"], ["high", "High"], ["max", "Max"]], v["handoff.thinking"], "Thinking"));
    return [online ? provider(p).model : "Looking, acting and replying", "Works out what to do from what's on your screen, and talks to you.", '<div class="group">' + rows + '</div>',
      !online ? "" : "Each time you pause while OpenDive listens, and again at each step, this goes to " + provider(p).to +
        ": a picture of the display you're using, with everything on it, also private windows and notifications; the picture before its last steps; the names of the menu commands of the app in front; and everything heard since you started listening, also talk that wasn't meant for OpenDive, with what it did, typed and said. OpenDive forgets all of it when you stop listening."];
  }
  function check(key, on, text) {
    return '<label class="check"><button class="checkbox' + (on ? " on" : "") + '" role="checkbox"' + attr({ "aria-checked": on ? "true" : "false", "data-switch": key }) + '></button>' + esc(text) + '</label>';
  }

  function sheetHtml() {
    if (!sheet || S.pane !== "models") return "";
    var b = sheetBody(sheet);
    return '<div class="sheet-backdrop" data-sheet-close><div class="sheet" role="dialog" aria-modal="true" aria-labelledby="sheet-title">' +
      '<div class="sheet-head"><h2 id="sheet-title">' + b[0] + '</h2><p>' + b[1] + '</p></div><div class="sheet-body">' + b[2] + '</div>' +
      '<div class="sheet-foot"><span class="sheet-note">' + esc(b[3]) + '</span><button class="btn primary" id="sheet-done" data-sheet-done>Done</button></div></div></div>';
  }

  // ------------------------------------------------------------------ Accounts
  var ACCOUNTS = [
    { id: "vercel", name: "Vercel", icon: "models", desc: "DeepSeek through the AI Gateway. Needs paid AI Gateway credit.", env: "AI_GATEWAY_API_KEY", ph: "Paste your key" },
    { id: "elevenlabs", name: "ElevenLabs", icon: "mic", desc: "For Scribe, which turns your voice into words.", env: "ELEVENLABS_API_KEY", ph: "Paste your key" }
  ];

  function acctRow(a, desc, end) {
    return '<div class="row acct" id="acct-' + a.id + '"><span class="acct-ico" aria-hidden="true">' + I[a.icon] + '</span><div class="row-main"><div class="row-title">' + esc(a.name) + '</div>' +
      '<div class="row-desc">' + desc + '</div></div>' + (end ? '<div class="row-end">' + end + '</div>' : "") + '</div>';
  }
  function keyAccount(a) {
    var k = S.keys[a.id], t = testStatus(a.id);
    var under = t ? '<div class="row-status">' + t + '</div>' : "";
    if (k.saved) {
      if (adding === a.id) adding = null;
      var src = k.where === "env" ? "from " + a.env : "in your Keychain";
      return acctRow(a, esc(a.desc) + '<div class="row-status">' + statusLine("ok", "Connected") + ' <span class="mono muted">' + esc(k.masked) + '</span> <span class="muted">· ' + src + '</span></div>' + under,
        '<button class="btn" data-test="' + a.id + '">Test</button>' + (k.where === "env" ? "" : '<button class="btn" data-remove="' + a.id + '">Remove</button>'));
    }
    if (adding === a.id) {
      var dk = "key-" + a.id;
      return acctRow(a, esc(a.desc) + ' <a data-open="' + a.id + '-keys">Get a key</a>' + under +
        '<div class="key-entry"><input class="field mono key" type="password" autocomplete="off" spellcheck="false"' +
        attr({ id: dk, "data-draft": dk, placeholder: a.ph, "aria-label": a.name + " API key" }) + '>' +
        '<button class="btn primary" data-save="' + a.id + '">Save</button><button class="btn" data-add-cancel>Cancel</button></div>', "");
    }
    return acctRow(a, esc(a.desc) + under, '<button class="btn" data-add="' + a.id + '">Add Key</button>');
  }
  function accounts() {
    var by = {}; ACCOUNTS.forEach(function (a) { by[a.id] = a; });
    return '<h1 class="pane-title">Accounts</h1><p class="pane-lede">Keys stay in your Mac\'s Keychain, never in the settings file.</p>' +
      section("Looking, acting and replying", '<div class="group">' + keyAccount(by.vercel) + '</div>') +
      section("Speech to text", '<div class="group">' + keyAccount(by.elevenlabs) + '</div>');
  }

  function sentence(s) { s = String(s || ""); s = s.charAt(0).toUpperCase() + s.slice(1); return /[.!?]$/.test(s) ? s : s + "."; }

  function testStatus(id) {
    var t = S.tests[id];
    if (!t) return "";
    return statusLine(t.busy ? "busy" : t.ok ? "ok" : "err", t.message);
  }

  // ------------------------------------------------------------------ Shortcuts
  function recorder(key) {
    var v = S.settings[key];
    if (recording === key) return '<button class="recorder recording" data-record="' + key + '">Type a shortcut…</button>';
    return '<button class="recorder" data-record="' + key + '" aria-label="Change shortcut">' + keycaps(v) + '</button>';
  }
  function shortcuts() {
    var v = S.settings;
    var holdOn = v["ui.hold"] !== "none";
    var holdSel = '<span class="keys' + (holdOn ? "" : " dim") + '">' + keycaps(holdOn ? v["ui.hold"] : "ctrl-opt") + '</span>' + sw("ui.hold", holdOn, "Hold to talk");
    return '<h1 class="pane-title">Shortcuts</h1><p class="pane-lede">These work in every app. Click a shortcut, then press the new keys.</p>' +
      section("", '<div class="group">' +
        row("Hold to talk", "Hold the keys alone, speak, and let go. OpenDive acts when you let go.", holdSel) +
        row("Listen on and off", "Press once to start, again to stop. OpenDive acts when you pause.", recorder("ui.shortcut")) +
        row("Text mode", "Type instead of talking, with the microphone off. It remembers everything until you click Stop.", recorder("ui.text")) +
        '</div>', { note: recording ? "Press the keys you want, with at least one of ⌃ ⌥ ⌘. Esc cancels." : "" }) +
      section("Always", '<div class="group">' + [["Stop", "esc-esc"], ["Menu at the pointer", "ctrl-opt-comma"]].map(function (f) {
        return row(esc(f[0]), "", '<span class="keys">' + keycaps(f[1]) + '</span>');
      }).join("") + '</div>', { note: "Clicking or typing yourself while OpenDive acts stops it too." });
  }

  // ------------------------------------------------------------------ render
  var lastView = null, lastFlash = null;
  function render() {
    if (!S) return;
    var focus = document.activeElement && document.activeElement.id;
    var sel = focus && document.activeElement.selectionStart;
    var body = { models: models, accounts: accounts, shortcuts: shortcuts }[S.pane];
    var scroll = (document.querySelector(".content") || {}).scrollTop || 0;
    var samePane = app.getAttribute("data-shown") === S.pane;
    // drawing the same view again (every click saves and the state comes back) must not replay the entrances
    var view = S.pane + "|" + (sheet || "") + "|" + (adding || "");
    var flashKey = S.flash ? S.flash.kind + ":" + S.flash.text : "";
    app.classList.toggle("steady", view === lastView);
    app.classList.toggle("steady-toast", flashKey === lastFlash);
    lastView = view; lastFlash = flashKey;
    app.innerHTML = sidebar() + '<main class="content" role="tabpanel"><div class="drag" data-drag></div><div class="content-inner"><div class="pane' +
      (samePane ? " still" : "") + '">' + body() + '</div></div></main>' + sheetHtml() + toast();
    app.setAttribute("data-shown", S.pane);
    app.removeAttribute("aria-busy");
    document.querySelectorAll("[data-draft]").forEach(function (el) {
      var k = el.getAttribute("data-draft");
      if (drafts[k] != null) el.value = drafts[k];
    });
    var c = document.querySelector(".content");
    if (c && samePane) c.scrollTop = scroll;
    if (sheet && !(focus && document.getElementById(focus) && closest(document.getElementById(focus), ".sheet"))) {
      var first = document.getElementById("sheet-done");
      if (first) first.focus();
      focus = null;
    }
    if (adding && focus !== "key-" + adding && !sheet) { var kf = document.getElementById("key-" + adding); if (kf) { kf.focus(); focus = null; } }
    if (focus) {
      var el = document.getElementById(focus);
      if (el) { el.focus(); try { if (sel != null) el.setSelectionRange(sel, sel); } catch (e) { /* not a text field */ } }
    }
  }

  function toast() {
    var f = S.flash;
    if (!f) return "";
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { var t = document.querySelector(".toast"); if (t) t.remove(); S.flash = null; }, 4200);
    return '<div class="toast ' + esc(f.kind) + '" role="status"><span class="dot"></span>' + esc(f.text) + '</div>';
  }

  // ------------------------------------------------------------------ events
  function closest(el, sel) { return el && el.closest ? el.closest(sel) : null; }

  document.addEventListener("click", function (e) {
    var t = e.target, el;
    if ((el = closest(t, "[data-pane]"))) { sheet = null; adding = null; return window.opendive.pane(el.getAttribute("data-pane")); }
    if ((el = closest(t, "[data-sheet]"))) { sheet = el.getAttribute("data-sheet"); return render(); }
    if (closest(t, "[data-sheet-done]") || (t.hasAttribute && t.hasAttribute("data-sheet-close"))) { sheet = null; return render(); }
    if ((el = closest(t, "[data-connect]"))) {
      sheet = null; adding = el.getAttribute("data-connect");
      return window.opendive.pane("accounts");
    }
    if ((el = closest(t, "[data-add]"))) { adding = el.getAttribute("data-add"); return render(); }
    if (closest(t, "[data-add-cancel]")) { if (adding) drafts["key-" + adding] = ""; adding = null; return render(); }
    if ((el = closest(t, "[data-switch]"))) {
      var on = el.getAttribute("aria-checked") !== "true";
      el.setAttribute("aria-checked", on ? "true" : "false");          // move at once; the state follows
      var key = el.getAttribute("data-switch");
      return send({ cmd: "set", key: key, value: key === "ui.hold" ? (on ? "ctrl-opt" : "none") : on });
    }
    if ((el = closest(t, "[data-save]"))) {
      var p = el.getAttribute("data-save"), v = (drafts["key-" + p] || "").trim();
      drafts["key-" + p] = "";
      return send({ cmd: "save_key", account: p, value: v });
    }
    if ((el = closest(t, "[data-remove]"))) return send({ cmd: "remove_key", account: el.getAttribute("data-remove") });
    if ((el = closest(t, "[data-test]"))) return send({ cmd: "test", account: el.getAttribute("data-test") });
    if ((el = closest(t, "[data-open]"))) { e.preventDefault(); return send({ cmd: "open", target: el.getAttribute("data-open") }); }
    if ((el = closest(t, "[data-record]"))) {
      var r = el.getAttribute("data-record");
      recording = recording === r ? null : r;
      send({ cmd: "recording", on: !!recording });
      return render();
    }
    if (recording && !closest(t, ".recorder")) { recording = null; send({ cmd: "recording", on: false }); render(); }
  });

  document.addEventListener("change", function (e) {
    var k = e.target.getAttribute("data-pick"), v = e.target.value;
    if (k === "provider") send({ cmd: "provider", provider: v });
    else if (k) send({ cmd: "set", key: k, value: v });
  });

  document.addEventListener("input", function (e) {
    var t = e.target;
    if (t.hasAttribute("data-draft")) drafts[t.getAttribute("data-draft")] = t.value;
  });

  document.addEventListener("mousedown", function (e) {
    if (e.button === 0 && e.target.hasAttribute && e.target.hasAttribute("data-drag")) send({ cmd: "drag" });
  });

  var CODE = { Space: "space", Enter: "return", Tab: "tab", Backspace: "delete", Comma: "comma", Period: "period",
    Slash: "slash", Semicolon: "semicolon", Quote: "quote", Minus: "minus", Equal: "equal", BracketLeft: "left_bracket",
    BracketRight: "right_bracket", Backslash: "backslash", Backquote: "grave", ArrowLeft: "left", ArrowRight: "right",
    ArrowUp: "up", ArrowDown: "down" };
  function keyName(e) {
    if (/^Key[A-Z]$/.test(e.code)) return e.code.slice(3).toLowerCase();
    if (/^Digit[0-9]$/.test(e.code)) return e.code.slice(5);
    if (/^F([1-9]|1[0-2])$/.test(e.code)) return e.code.toLowerCase();
    return CODE[e.code] || null;
  }

  document.addEventListener("keydown", function (e) {
    if (recording) {
      e.preventDefault();
      if (e.key === "Escape") { recording = null; send({ cmd: "recording", on: false }); return render(); }
      if (["Control", "Alt", "Meta", "Shift"].indexOf(e.key) >= 0) return;
      var k = keyName(e);
      var mods = (e.ctrlKey ? "ctrl-" : "") + (e.altKey ? "opt-" : "") + (e.metaKey ? "cmd-" : "") + (e.shiftKey ? "shift-" : "");
      if (!k || !(e.ctrlKey || e.altKey || e.metaKey)) return;     // needs a modifier besides Shift
      var key = recording;
      recording = null;
      send({ cmd: "recording", on: false });
      send({ cmd: "set", key: key, value: mods + k });
      return;
    }
    if (e.key === "Escape" && sheet) { e.preventDefault(); sheet = null; return render(); }
    if (e.key === "Escape" && adding && e.target && e.target.id === "key-" + adding) { e.preventDefault(); drafts["key-" + adding] = ""; adding = null; return render(); }
    if (e.metaKey && (e.key === "w" || e.key === "W")) { e.preventDefault(); send({ cmd: "close" }); }
    if (e.key === "Enter" && e.target && e.target.id && e.target.id.indexOf("key-") === 0) {
      var save = document.querySelector('[data-save="' + e.target.id.slice(4) + '"]');
      if (save) save.click();
    }
  });

  send({ cmd: "ready" });
})();
