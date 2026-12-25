/* The orb's picture: a glass ball with light flowing in it, drawn by the graphics chip (WebGL) into a canvas a little larger than the orb.
   Quiet, it drifts slowly. Sound makes the light run faster and hotter, the ball swell and lose its roundness, a corona flare
   around it, and each burst of sound (a syllable, a clap) sends a ripple outwards.

     var orb = fastcu.Orb(element)      null when there is no WebGL: hud.css then draws a plain orb that glows
     orb.level(x)                       the sound now, 0..1; what is drawn glides there
     orb.run(on)                        draw or not: nothing is drawn while the orb is not on screen
     orb.step(ms) / orb.draw()          one step of the movement / one picture (the page does both itself; tests call them) */
(function () {
  "use strict";
  var fastcu = (window.fastcu = window.fastcu || {});
  var ROOM = 28;                           // points around the orb that the canvas covers (hud.css): its room in the page, and the panel's margin
  var RIPPLES = 3, RIPPLE_MS = 850, RIPPLE_GAP_MS = 170;
  var CALM_MS = 40;                        // between two pictures while it is quiet (with sound: every frame)

  var VERTEX = "attribute vec2 a; void main() { gl_Position = vec4(a, 0.0, 1.0); }";
  var FRAGMENT = [
    "precision highp float;",
    "uniform float size, rest, flow, level;",      // the canvas in pixels; the orb's radius at rest (1 = the canvas's edge); movement; sound
    "uniform float ripples[" + RIPPLES + "];",     // the age of each ripple, 0..1 (1: gone)
    "float hash(vec2 p) { p = fract(p * vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x * p.y); }",
    "float noise(vec2 p) {",
    "  vec2 i = floor(p), f = fract(p); f = f * f * (3.0 - 2.0 * f);",
    "  return mix(mix(hash(i), hash(i + vec2(1, 0)), f.x), mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), f.x), f.y);",
    "}",
    "float fbm(vec2 p) { return 0.57 * noise(p) + 0.29 * noise(p * 2.03 + 17.0) + 0.14 * noise(p * 4.1 + 5.0); }",
    "vec3 hues(float x) {",                        // around the ball: cyan, blue, violet, pink and back
    "  float a = 0.5 + 0.5 * cos(6.2832 * x), b = 0.5 + 0.5 * sin(6.2832 * x);",
    "  return mix(mix(vec3(0.20, 0.38, 1.0), vec3(0.10, 0.85, 1.0), a), mix(vec3(0.95, 0.25, 0.85), vec3(0.52, 0.28, 1.0), a), b);",
    "}",
    "void main() {",
    "  vec2 p = (gl_FragCoord.xy / size) * 2.0 - 1.0;",
    "  float d = length(p), px = 2.0 / size;",
    "  vec2 dir = p / max(d, 0.0001);",
    // the outline: round when quiet, alive with sound
    "  float a = atan(p.y, p.x);",
    "  float wave = 0.42 * sin(2.0 * a + flow * 1.1) + 0.34 * sin(3.0 * a - flow * 1.7 + 1.3) + 0.24 * sin(5.0 * a + flow * 2.3 + 4.0);",
    "  float R = rest * (1.0 + level * 0.16 + wave * (0.008 + level * 0.15));",
    "  float body = smoothstep(R + px, R - px, d);",
    // inside: light flowing in a ball of glass
    "  float k = min(d / R, 1.0), z = sqrt(1.0 - k * k);",
    "  vec2 q = p / R * (1.25 - 0.5 * z);",
    "  float s = sin(flow * 0.35), c = cos(flow * 0.35);",
    "  q = mat2(c, -s, s, c) * q;",
    "  vec2 w = vec2(fbm(q * 1.5 + flow * 0.42), fbm(q * 1.5 + 9.0 - flow * 0.36));",
    "  float n = fbm(q * 1.25 + w * 2.3 + vec2(flow * 0.2, 0.0));",
    "  vec3 col = mix(vec3(0.10, 0.08, 0.62), vec3(0.12, 0.42, 1.0), smoothstep(0.22, 0.62, n));",
    "  col = mix(col, vec3(0.86, 0.20, 0.95), smoothstep(0.50, 0.82, w.x) * (0.62 + 0.38 * level));",
    "  col = mix(col, vec3(0.16, 0.92, 1.0), smoothstep(0.50, 0.84, w.y) * (0.66 + 0.34 * level));",
    // threads of light, white-hot with sound
    "  float thread = pow(1.0 - abs(2.0 * fbm(q * 1.9 - w * 1.8 + flow * 0.3) - 1.0), 9.0);",
    "  col += thread * mix(vec3(0.35, 0.55, 1.0), vec3(1.0, 0.92, 1.0), level) * (0.30 + 0.75 * level);",
    "  col += vec3(0.75, 0.70, 1.0) * level * exp(-k * k * 5.0) * 0.38;",
    // the glass: darker towards the edge, a bright rim, a window's reflection, light from below
    "  col *= 0.62 + 0.5 * z;",
    "  col += mix(vec3(0.45, 0.72, 1.0), hues(a / 6.2832 + flow * 0.06), 0.55) * pow(1.0 - z, 2.6) * (0.75 + 0.6 * level);",
    "  vec2 g = p / R - vec2(-0.34, 0.48);",
    "  col += vec3(1.0) * exp(-dot(g * vec2(1.0, 1.55), g * vec2(1.0, 1.55)) * 13.0) * 0.8;",
    "  vec2 b = p / R - vec2(0.22, -0.66);",
    "  col += vec3(0.4, 0.75, 1.0) * exp(-dot(b, b) * 7.0) * 0.28;",
    // around it: a corona, longer where the noise is high
    "  float out_ = max(d - R, 0.0);",
    "  float flare = fbm(dir * 2.4 + vec2(-flow * 0.8, flow * 0.7));",
    "  float reach = 0.055 + level * (0.05 + 0.27 * flare * flare * 1.6);",
    "  float glow = exp(-out_ / reach) * (0.34 + 0.56 * level);",
    "  vec3 light = mix(vec3(0.25, 0.50, 1.0), hues(a / 6.2832 + flow * 0.09), 0.35 + 0.65 * level);",
    "  for (int i = 0; i < " + RIPPLES + "; i++) {",
    "    float age = ripples[i], fade = (1.0 - age) * (1.0 - age);",
    "    float at = rest + (0.93 - rest) * (1.0 - (1.0 - age) * (1.0 - age));",
    "    float line = (d - at) / (0.022 + 0.03 * age);",
    "    glow += exp(-line * line) * fade * 0.85 * step(age, 0.999);",
    "  }",
    "  glow = min(glow, 1.0) * smoothstep(1.0, 0.80, d);",         // nothing is cut off at the panel's edge
    "  float alpha = body + (1.0 - body) * glow;",
    "  gl_FragColor = vec4(min(col, 1.0) * body + light * glow * (1.0 - body), alpha);",   // premultiplied
    "}"
  ].join("\n");

  function program(gl) {
    var p = gl.createProgram();
    [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]].forEach(function (x) {
      var s = gl.createShader(x[0]);
      gl.shaderSource(s, x[1]);
      gl.compileShader(s);
      gl.attachShader(p, s);
    });
    gl.linkProgram(p);
    return gl.getProgramParameter(p, gl.LINK_STATUS) ? p : null;
  }

  function Orb(el, canvas, gl) {
    this.el = el;
    this.canvas = canvas;
    this.gl = gl;
    this.target = this.now = this.usual = 0;       // the sound; what is drawn; the sound of the last moments (a burst stands out from it)
    this.flow = 4;
    this.ripples = [1, 1, 1];
    this.sinceRipple = 1e9;
    this.on = false;
    this.still = !!(window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  Orb.prototype.setup = function () {
    var gl = this.gl, p = program(gl), self = this;
    if (!p) return false;
    gl.useProgram(p);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    var a = gl.getAttribLocation(p, "a");
    gl.enableVertexAttribArray(a);
    gl.vertexAttribPointer(a, 2, gl.FLOAT, false, 0, 0);
    this.at = {};
    ["size", "rest", "flow", "level", "ripples"].forEach(function (n) { self.at[n] = gl.getUniformLocation(p, n); });
    return true;
  };

  // a quiet room is not silent: the lowest levels count as nothing, and speech reaches the top
  Orb.prototype.level = function (x) {
    var t = Math.max(0, Math.min(1, (x - 0.12) / 0.6));
    this.target = t * t * (3 - 2 * t);
  };

  Orb.prototype.step = function (ms) {
    var up = this.target > this.now;
    this.now += (this.target - this.now) * (1 - Math.exp(-ms / (up ? 55 : 240)));
    if (this.now < 0.002) this.now = 0;
    if (this.still) return;                        // reduced motion: it only gets brighter and larger
    this.flow += ms / 1000 * (0.5 + 3.4 * this.now);
    this.sinceRipple += ms;
    for (var i = 0; i < RIPPLES; i++) this.ripples[i] = Math.min(1, this.ripples[i] + ms / RIPPLE_MS);
    if (this.target > this.usual + 0.16 && this.sinceRipple > RIPPLE_GAP_MS) {
      this.ripples[this.ripples.indexOf(Math.max.apply(null, this.ripples))] = 0;      // the oldest starts anew
      this.sinceRipple = 0;
      this.usual = this.target;
    }
    this.usual += (this.target - this.usual) * (1 - Math.exp(-ms / 160));
  };

  Orb.prototype.draw = function () {
    var gl = this.gl, side = this.el.offsetWidth + 2 * ROOM, px = Math.round(side * (window.devicePixelRatio || 1));
    if (this.canvas.width !== px) this.canvas.width = this.canvas.height = px;      // (also when it moves to another screen)
    gl.viewport(0, 0, px, px);
    gl.uniform1f(this.at.size, px);
    gl.uniform1f(this.at.rest, this.el.offsetWidth / side);
    gl.uniform1f(this.at.flow, this.flow);
    gl.uniform1f(this.at.level, this.now);
    gl.uniform1fv(this.at.ripples, this.ripples);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };

  Orb.prototype.run = function (on) {
    var self = this;
    if (on === this.on) return;
    this.on = on;
    if (!on) return;
    var last = null, turn = (this.turn = {});      // (a frame still on its way from before is not of this turn)
    requestAnimationFrame(function frame(t) {
      if (!self.on || self.turn !== turn) return;
      requestAnimationFrame(frame);
      var busy = self.target > 0 || self.now > 0 || Math.min.apply(null, self.ripples) < 1;
      if (last !== null && !busy && t - last < CALM_MS) return;
      self.step(last === null ? 0 : Math.min(100, t - last));
      last = t;
      if (!self.gl.isContextLost()) self.draw();
    });
  };

  fastcu.Orb = function (el) {
    var canvas = document.createElement("canvas"), gl = null;
    try { gl = canvas.getContext("webgl", { alpha: true, premultipliedAlpha: true, antialias: false, depth: false }); } catch (err) { /* none */ }
    if (!gl) return null;
    var orb = new Orb(el, canvas, gl);
    if (!orb.setup()) return null;
    canvas.addEventListener("webglcontextlost", function (e) { e.preventDefault(); el.classList.remove("live"); });   // the plain orb meanwhile
    canvas.addEventListener("webglcontextrestored", function () { if (orb.setup()) el.classList.add("live"); });
    el.appendChild(canvas);
    el.classList.add("live");
    return orb;
  };
})();
