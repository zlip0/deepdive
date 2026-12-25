/* A soft ring at the target of an action: one pulse while it runs. With --show-me it stays a moment longer, with a small label
   saying what would be done. The rectangle is [x, y, w, h] in this page's points (it covers the screen the target is on). */
(function () {
  "use strict";
  var fastcu = (window.fastcu = window.fastcu || {});
  var PAD = 5, HOLD_ACT = 300, HOLD_SHOW = 2200, MAX_ACT = 4000;

  function later(ms, fn) { return fastcu.later ? fastcu.later(ms, fn) : setTimeout(fn, ms); }

  function Ring(layer) {
    this.layer = layer;
    this.rings = {};
  }

  Ring.prototype.handle = function (e) {
    if (e.type === "hello") this.clear();
    else if (e.type === "action" && e.rect) this.show(e);
    else if (e.type === "result" && this.rings[e.action]) this.done(e);
    else if (e.type === "command" && e.phase === "end" && e.stopped) this.clear();
    else if (e.type === "state" && e.state === "stopped") this.clear();
  };

  Ring.prototype.show = function (e) {
    var self = this, r = e.rect, d = this.rings[e.id], show = e.mode === "show";
    if (!d) {
      d = this.rings[e.id] = { ring: document.createElement("div"), label: null, mode: e.mode };
      d.ring.className = "fc-ring";
      this.layer.appendChild(d.ring);
      if (show) {
        d.label = document.createElement("div");
        d.label.className = "fc-ring-label";
        this.layer.appendChild(d.label);
      }
    }
    var x = r[0] - PAD, y = r[1] - PAD, w = r[2] + 2 * PAD, h = r[3] + 2 * PAD;
    d.ring.style.left = x + "px";
    d.ring.style.top = y + "px";
    d.ring.style.width = w + "px";
    d.ring.style.height = h + "px";
    d.ring.style.borderRadius = Math.min(11, h / 2) + "px";
    if (d.label) {
      var H = this.layer.clientHeight || window.innerHeight, W = this.layer.clientWidth || window.innerWidth;
      d.label.textContent = e.label;
      var below = y + h + 8 + 24 < H;
      d.label.style.top = (below ? y + h + 8 : y - 32) + "px";
      if (x > W * 0.6) { d.label.style.left = "auto"; d.label.style.right = Math.max(8, W - (x + w)) + "px"; }
      else { d.label.style.right = "auto"; d.label.style.left = Math.max(8, x) + "px"; }
    }
    var ring = d.ring, label = d.label;
    function on() { if (self.rings[e.id] !== d) return; ring.classList.add("on"); if (label) label.classList.add("on"); }
    requestAnimationFrame(on);               // the next frame: the transition runs from the scaled-up start
    later(16, on);                           // (a hidden page runs no frames)
    if (!show) later(MAX_ACT, function () { if (self.rings[e.id] === d) self.remove(e.id); });   // never left behind
  };

  Ring.prototype.done = function (e) {
    var self = this, d = this.rings[e.action];
    later(d.mode === "show" ? HOLD_SHOW : HOLD_ACT, function () { if (self.rings[e.action] === d) self.remove(e.action); });
  };

  Ring.prototype.remove = function (id) {
    var d = this.rings[id];
    if (!d) return;
    delete this.rings[id];
    d.ring.classList.remove("on");
    d.ring.classList.add("off");
    if (d.label) d.label.classList.remove("on");
    later(240, function () {
      if (d.ring.parentNode) d.ring.parentNode.removeChild(d.ring);
      if (d.label && d.label.parentNode) d.label.parentNode.removeChild(d.label);
    });
  };

  Ring.prototype.clear = function () {
    for (var id in this.rings) this.remove(id);
  };

  function boot() {
    var layer = document.getElementById("fastcu-ring");
    if (!layer) return;
    var ring = (fastcu.ring = new Ring(layer));
    fastcu.onEvent = function (e) {
      if (typeof e === "string") e = JSON.parse(e);
      if (e && e.v === 1) ring.handle(e);
    };
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot); else boot();
})();
