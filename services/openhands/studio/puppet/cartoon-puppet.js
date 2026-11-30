/*
 * Cartoon Puppet: one character drawn from its kit (character.json) as SVG parts (round head, eyes with lids,
 * brows, nine lip-sync mouths, hair, shirt, stick arms and legs, mitt hands, shoes) and performed on a
 * HyperFrames GSAP timeline. Every frame is a pure function of film time, so seeking and rendering are exact.
 *
 *   var hero = CartoonPuppet.create(svgGroup, KIT, {x: 540, y: 1330, scale: 1});
 *   CartoonPuppet.perform(tl, hero, PERFORMANCE, {start: 0});
 *
 * PERFORMANCE (written by `jai-puppet perform`, see the kit README):
 *   duration                     seconds
 *   mouth:  [{start, end, value}]   Rhubarb Lip Sync mouth cues (A-H, X)
 *   expressions: [{t, expr}]        names in CartoonPuppet.EXPRESSIONS
 *   gestures: [{t, pose}]           names in CartoonPuppet.POSES
 *   looks: [{t, x, y}]              where the eyes and face point, -1..1
 *   base: [{t, base}]               "sit" or "stand"
 *   seed                            blink timing
 */
(function (root) {
  "use strict";
  var NS = "http://www.w3.org/2000/svg";
  var uid = 0;

  function el(tag, a, parent) {
    var n = document.createElementNS(NS, tag);
    if (a) for (var k in a) n.setAttribute(k, a[k]);
    if (parent) parent.appendChild(n);
    return n;
  }
  function clamp(v, a, b) { return v < a ? a : v > b ? b : v; }
  function lerp(a, b, k) { return a + (b - a) * k; }
  function smooth(k) { k = clamp(k, 0, 1); return k * k * (3 - 2 * k); }
  function r1(v) { return Math.round(v * 10) / 10; }
  function pt(x, y) { return r1(x) + " " + r1(y); }
  function mixObj(a, b, k) {
    var o = {};
    for (var key in b) o[key] = (typeof b[key] === "number" && typeof a[key] === "number") ? lerp(a[key], b[key], k) : (k < 0.5 ? a[key] : b[key]);
    for (var key2 in a) if (!(key2 in o)) o[key2] = a[key2];
    return o;
  }

  // Face settings. bIn/bOut: inner and outer brow raise; lid: upper lid closed 0..1; tilt: + lowers the inner lid
  // corners (cross), - the outer ones (sad); low: lower lid raised (smiling eyes); smile: mouth corners -1..1;
  // open: resting mouth opening; round: resting mouth is an O; pup: pupil size; sweat, tear: 0..1.
  var BASE_FACE = { bIn: 0, bOut: 0, lid: 0.1, tilt: 0, low: 0, smile: 0, open: 0, round: 0, pup: 1, sweat: 0, tear: 0, teeth: 0 };
  function face(o) { var f = {}; for (var k in BASE_FACE) f[k] = BASE_FACE[k]; for (var j in o) f[j] = o[j]; return f; }
  var EXPRESSIONS = {
    neutral: face({}),
    happy: face({ bIn: 0.35, bOut: 0.45, lid: 0.02, low: 0.3, smile: 1, open: 0.4, teeth: 1 }),
    laughing: face({ bIn: 0.5, bOut: 0.6, lid: 0.0, low: 0.6, smile: 1, open: 0.75, teeth: 1 }),
    sad: face({ bIn: 1, bOut: -0.5, lid: 0.42, tilt: -0.6, smile: -0.85, pup: 0.9 }),
    crying: face({ bIn: 1, bOut: -0.6, lid: 0.55, tilt: -0.7, smile: -1, open: 0.2, pup: 0.85, tear: 1 }),
    angry: face({ bIn: -1, bOut: 0.45, lid: 0.32, tilt: 0.9, low: 0.12, smile: -0.7, open: 0.18, teeth: 1, pup: 0.85 }),
    surprised: face({ bIn: 0.95, bOut: 0.95, lid: 0, smile: 0, open: 0.55, round: 1, pup: 0.7 }),
    smug: face({ bIn: -0.25, bOut: 0.55, lid: 0.5, low: 0.2, smile: 0.65, pup: 1 }),
    worried: face({ bIn: 0.85, bOut: -0.25, lid: 0.15, tilt: -0.35, smile: -0.45, open: 0.12, teeth: 1, pup: 0.8, sweat: 1 }),
    tired: face({ bIn: 0.2, bOut: -0.35, lid: 0.62, tilt: -0.2, low: 0.15, smile: -0.25, pup: 0.95 }),
    determined: face({ bIn: -0.65, bOut: 0.25, lid: 0.28, tilt: 0.45, low: 0.18, smile: 0.2, pup: 1 }),
    hopeful: face({ bIn: 0.6, bOut: 0.2, lid: 0.08, tilt: -0.2, low: 0.28, smile: 0.55, pup: 1.05 }),
    thinking: face({ bIn: 0.55, bOut: -0.1, lid: 0.3, tilt: 0.1, smile: -0.15, pup: 0.95 })
  };

  // Rhubarb Lip Sync mouth shapes (A-H, X), drawn by the same parametric mouth: o opening, w width,
  // round (an O), teeth, tongue. X (rest) uses the expression's own mouth.
  var MOUTHS = {
    A: { o: 0, w: 0.48, round: 0, teeth: 0, tongue: 0 },
    B: { o: 0.24, w: 0.72, round: 0, teeth: 1, tongue: 0 },
    C: { o: 0.46, w: 0.72, round: 0, teeth: 1, tongue: 0.3 },
    D: { o: 0.88, w: 0.82, round: 0, teeth: 1, tongue: 0.7 },
    E: { o: 0.52, w: 0.5, round: 0.55, teeth: 0, tongue: 0.3 },
    F: { o: 0.34, w: 0.28, round: 1, teeth: 0, tongue: 0 },
    G: { o: 0.2, w: 0.62, round: 0, teeth: 1, tongue: 0 },
    H: { o: 0.5, w: 0.62, round: 0, teeth: 1, tongue: 1 }
  };

  // Hand targets (character space: origin between the hips, y up is negative), [left hand, right hand] as seen on screen.
  var POSES = {
    rest_sit: [[-74, 22], [74, 22]],
    rest_stand: [[-96, -20], [96, -20]],
    open_palms: [[-158, -118], [158, -118]],
    explain: [[-74, 22], [150, -185]],
    explain_left: [[-150, -185], [74, 22]],
    point_self: [[-74, 22], [12, -140]],
    hand_on_heart: [[-74, 22], [-14, -160]],
    head_in_hands: [[-86, -262], [86, -262]],
    chin: [[-74, 22], [30, -205]],
    facepalm: [[-74, 22], [22, -320]],
    fist_up: [[-74, 22], [128, -305]],
    shrug: [[-168, -172], [168, -172]],
    count: [[-74, 22], [118, -250]],
    arms_crossed: [[52, -128], [-52, -118]],
    hands_together: [[-20, -95], [20, -95]],
    wave: [[-74, 22], [150, -330]]
  };
  var FIST = { fist_up: 1, arms_crossed: 1 };
  var FRONT = { head_in_hands: 1, facepalm: 1, chin: 1 };

  // Legs for each base: hip, knee and foot per side (left side; the right side mirrors).
  var BASES = {
    sit: { hip: [-30, -4], knee: [-74, 34], foot: [-72, 188], lean: 0 },
    stand: { hip: [-28, -4], knee: [-34, 112], foot: [-38, 226], lean: 0 }
  };

  var DEFAULT_KIT = {
    name: "character", line: "#141414", skin: "#ffffff", shirt: "#aafb44", shirtLine: "#141414",
    outfit: "tee", under: "#1b1b1b", sleeves: "short", trousers: null, shoes: "#ffffff", hair: "tuft", hat: null, headR: 125, lineW: 9, limbW: 12
  };

  function create(mount, kit, opts) {
    opts = opts || {};
    var K = {}; var k;
    for (k in DEFAULT_KIT) K[k] = DEFAULT_KIT[k];
    for (k in (kit || {})) K[k] = kit[k];
    var id = "cp" + (++uid);
    var R = K.headR, LW = K.lineW;
    var outer = el("g", {}, mount);
    var body = el("g", {}, outer);
    var defs = el("defs", {}, outer);

    function stroke(c, w) { return { fill: "none", stroke: c || K.line, "stroke-width": w || LW, "stroke-linecap": "round", "stroke-linejoin": "round" }; }

    // legs and shoes
    var legs = el("g", {}, body);
    var legOutL = el("path", stroke(K.line, K.trousers ? K.limbW + 30 : K.limbW), legs);
    var legOutR = el("path", stroke(K.line, K.trousers ? K.limbW + 30 : K.limbW), legs);
    var legInL = K.trousers ? el("path", stroke(K.trousers, K.limbW + 18), legs) : null;
    var legInR = K.trousers ? el("path", stroke(K.trousers, K.limbW + 18), legs) : null;
    var shoeL = el("path", { fill: K.shoes, stroke: K.line, "stroke-width": 7, "stroke-linejoin": "round" }, legs);
    var shoeR = el("path", { fill: K.shoes, stroke: K.line, "stroke-width": 7, "stroke-linejoin": "round" }, legs);
    var soleL = el("path", stroke(K.line, 6), legs);
    var soleR = el("path", stroke(K.line, 6), legs);

    // torso group (leans from the hips)
    var torsoG = el("g", {}, body);
    var hood = K.outfit === "hoodie_open" ? el("path", { fill: K.shirt, stroke: K.shirtLine, "stroke-width": LW, "stroke-linejoin": "round" }, torsoG) : null;
    var shirt = el("path", { fill: K.shirt, stroke: K.shirtLine, "stroke-width": LW, "stroke-linejoin": "round" }, torsoG);
    var collar = el("path", stroke(K.shirtLine, 7), torsoG);
    var under = K.outfit === "hoodie_open" ? el("path", { fill: K.under || "#1b1b1b", stroke: K.shirtLine, "stroke-width": 7, "stroke-linejoin": "round" }, torsoG) : null;
    var strings = K.outfit === "hoodie_open" ? el("path", stroke(K.shirtLine, 5), torsoG) : null;
    var pockets = K.outfit === "hoodie_open" ? el("path", stroke(K.shirtLine, 6), torsoG) : null;
    var armL = el("path", stroke(K.line, K.limbW), torsoG);
    var armR = el("path", stroke(K.line, K.limbW), torsoG);
    // Long sleeves are one thick stroke along shoulder, elbow and cuff over an outline stroke, so they stay whole at any
    // bend (30 November: a single outline polygon crossed itself when the elbow bent and the forearm vanished).
    function longSleeve() {
      var out = el("path", { fill: "none", stroke: K.shirtLine, "stroke-width": 56, "stroke-linejoin": "round", "stroke-linecap": "butt" }, torsoG);
      var s = el("path", { fill: "none", stroke: K.shirt, "stroke-width": 44, "stroke-linejoin": "round", "stroke-linecap": "butt" }, torsoG);
      s.outline = out;
      return s;
    }
    var sleeveL = K.sleeves === "long" ? longSleeve() : el("path", { fill: K.shirt, stroke: K.shirtLine, "stroke-width": 8, "stroke-linejoin": "round" }, torsoG);
    var sleeveR = K.sleeves === "long" ? longSleeve() : el("path", { fill: K.shirt, stroke: K.shirtLine, "stroke-width": 8, "stroke-linejoin": "round" }, torsoG);
    var handL = el("g", {}, torsoG), handR = el("g", {}, torsoG);
    function hand(g) {
      return {
        palm: el("circle", { r: 22, fill: K.skin, stroke: K.line, "stroke-width": 6 }, g),
        thumb: el("ellipse", { rx: 9, ry: 12, fill: K.skin, stroke: K.line, "stroke-width": 5 }, g),
        knuckle: el("path", stroke(K.line, 4), g)
      };
    }
    var hL = hand(handL), hR = hand(handR);

    // head
    var neck = el("path", stroke(K.line, K.limbW), torsoG);
    var headG = el("g", {}, torsoG);
    var faceG = el("g", {}, headG);
    var hairG = el("g", {}, headG);
    var hatG = null;
    var skull = el("circle", { cx: 0, cy: 0, r: R, fill: K.skin, stroke: K.line, "stroke-width": LW + 1 }, faceG);
    var shade = el("path", { fill: "rgba(0,0,0,0.06)" }, faceG);
    shade.setAttribute("d", "M " + pt(-R * 0.86, R * 0.5) + " A " + R + " " + R + " 0 0 0 " + pt(R * 0.86, R * 0.5) + " A " + (R * 1.25) + " " + (R * 0.9) + " 0 0 1 " + pt(-R * 0.86, R * 0.5) + " Z");
    if (K.hat === "beanie") {
      // A beanie (30 November, Richard): pulled down to just above the brows, so the hair is under it. Drawn over the
      // face, in the head's group, so it turns with the head; the ribbed cuff and a soft highlight keep a black hat
      // readable against its own black outline.
      var hat = K.hatColor || "#1a1a1a", rib = K.hatRib || "#4a4a4a";
      hatG = el("g", {}, headG);
      el("path", { fill: hat, stroke: K.line, "stroke-width": LW, "stroke-linejoin": "round" }, hatG).setAttribute("d",
        "M " + pt(-R * 0.97, -R * 0.86) + " C " + pt(-R * 1.0, -R * 1.62) + " " + pt(R * 1.0, -R * 1.62) + " " + pt(R * 0.97, -R * 0.86) + " Z");
      el("path", { fill: "none", stroke: "rgba(255,255,255,0.14)", "stroke-width": 12, "stroke-linecap": "round" }, hatG).setAttribute("d",
        "M " + pt(-R * 0.62, -R * 1.2) + " Q " + pt(-R * 0.3, -R * 1.42) + " " + pt(R * 0.1, -R * 1.43));
      el("path", { fill: hat, stroke: K.line, "stroke-width": LW, "stroke-linejoin": "round" }, hatG).setAttribute("d",
        "M " + pt(-R * 1.0, -R * 0.9) + " Q " + pt(0, -R * 1.02) + " " + pt(R * 1.0, -R * 0.9) + " L " + pt(R * 0.92, -R * 0.62)
        + " Q " + pt(0, -R * 0.84) + " " + pt(-R * 0.92, -R * 0.62) + " Z");
      for (var ri = -7; ri <= 7; ri++) {
        var u = ri / 7.6, rx0 = u * R * 0.95;
        var yt = -R * (0.97 - 0.07 * u * u), yb = -R * (0.82 - 0.17 * u * u);
        el("path", { fill: "none", stroke: rib, "stroke-width": 4, "stroke-linecap": "round" }, hatG).setAttribute("d",
          "M " + pt(rx0, yt + 6) + " L " + pt(rx0 * 0.97, yb - 6));
      }
    } else if (K.hat === "cap") {
      // A baseball cap seen from the front (30 November, Richard: a black cap with the Plexecute logo on the front):
      // the crown over the top of the head, its peak curving towards the camera just above the brows, the logo
      // (kit "hatLogo", an image) on the front panel. In the head's group so it turns with him; the hair is under it.
      var cap = K.hatColor || "#1a1a1a", peak = K.hatPeak || "#2b2b2b";
      hatG = el("g", {}, headG);
      el("path", { fill: cap, stroke: K.line, "stroke-width": LW, "stroke-linejoin": "round" }, hatG).setAttribute("d",
        "M " + pt(-R * 0.97, -R * 0.78) + " C " + pt(-R * 1.06, -R * 2.05) + " " + pt(R * 1.06, -R * 2.05) + " " + pt(R * 0.97, -R * 0.78) + " Z");
      el("path", { fill: "none", stroke: "rgba(255,255,255,0.12)", "stroke-width": 11, "stroke-linecap": "round" }, hatG).setAttribute("d",
        "M " + pt(-R * 0.78, -R * 1.2) + " Q " + pt(-R * 0.6, -R * 1.5) + " " + pt(-R * 0.3, -R * 1.6));
      el("path", { fill: "none", stroke: "#3a3a3a", "stroke-width": 4, "stroke-linecap": "round" }, hatG).setAttribute("d",
        "M " + pt(-R * 0.52, -R * 0.92) + " Q " + pt(-R * 0.48, -R * 1.42) + " " + pt(-R * 0.06, -R * 1.62)
        + " M " + pt(R * 0.52, -R * 0.92) + " Q " + pt(R * 0.48, -R * 1.42) + " " + pt(R * 0.06, -R * 1.62));
            if (K.hatLogo) {
        var lh = R * 0.56, lw = lh * 0.88;
        el("image", { href: K.hatLogo, x: r1(-lw / 2), y: r1(-R * 1.56), width: r1(lw), height: r1(lh),
                      preserveAspectRatio: "xMidYMid meet" }, hatG);
      }
      el("path", { fill: peak, stroke: K.line, "stroke-width": LW, "stroke-linejoin": "round" }, hatG).setAttribute("d",
        "M " + pt(-R * 1.08, -R * 0.8) + " Q " + pt(0, -R * 0.96) + " " + pt(R * 1.08, -R * 0.8)
        + " Q " + pt(0, -R * 0.44) + " " + pt(-R * 1.08, -R * 0.8) + " Z");
      el("path", { fill: "none", stroke: "rgba(255,255,255,0.12)", "stroke-width": 6, "stroke-linecap": "round" }, hatG).setAttribute("d",
        "M " + pt(-R * 0.6, -R * 0.8) + " Q " + pt(0, -R * 0.84) + " " + pt(R * 0.6, -R * 0.8));
    } else if (K.hair === "tuft") {
      [[-30, -0.97, -1], [-4, -1, 0], [24, -0.98, 1], [44, -0.92, 1.4]].forEach(function (h) {
        var x = h[0] * R / 125, y = h[1] * R, s = h[2];
        el("path", stroke(K.line, 7), hairG).setAttribute("d", "M " + pt(x, y + 6) + " C " + pt(x + s * 4, y - 26) + " " + pt(x + s * 14 + 6, y - 40) + " " + pt(x + s * 20 + 10, y - 30));
      });
    } else if (K.hair === "spiky") {
      el("path", { fill: K.line, stroke: K.line, "stroke-width": 4, "stroke-linejoin": "round" }, hairG).setAttribute("d",
        "M " + pt(-R * 0.8, -R * 0.55) + " L " + pt(-R * 0.75, -R * 1.12) + " L " + pt(-R * 0.4, -R * 0.92) + " L " + pt(-R * 0.25, -R * 1.25) + " L " + pt(0, -R * 0.98) + " L " + pt(R * 0.28, -R * 1.22) + " L " + pt(R * 0.42, -R * 0.92) + " L " + pt(R * 0.8, -R * 1.08) + " L " + pt(R * 0.8, -R * 0.55) + " A " + R + " " + R + " 0 0 0 " + pt(-R * 0.8, -R * 0.55) + " Z");
    }

    var features = el("g", {}, faceG);
    function eye(side) {
      var g = el("g", {}, features);
      var cid = id + "eye" + side;
      var clip = el("clipPath", { id: cid }, defs);
      var clipE = el("ellipse", {}, clip);
      var white = el("ellipse", { fill: "#fff" }, g);
      var inner = el("g", { "clip-path": "url(#" + cid + ")" }, g);
      var pupil = el("circle", { fill: K.line }, inner);
      var glint = el("circle", { fill: "#fff" }, inner);
      var lid = el("path", { fill: K.skin, stroke: K.line, "stroke-width": 10, "stroke-linejoin": "round" }, inner);
      var lower = el("path", { fill: K.skin, stroke: K.line, "stroke-width": 9, "stroke-linejoin": "round" }, inner);
      var rim = el("ellipse", { fill: "none", stroke: K.line, "stroke-width": 7 }, g);
      var brow = el("path", stroke(K.line, 13), features);
      return { side: side, clipE: clipE, white: white, pupil: pupil, glint: glint, lid: lid, lower: lower, rim: rim, brow: brow };
    }
    var eyeL = eye(-1), eyeR = eye(1);
    var mclip = el("clipPath", { id: id + "mouth" }, defs);
    var mclipP = el("path", {}, mclip);
    var mouthG = el("g", {}, features);
    var mouthFill = el("path", { fill: "#3a0d10" }, mouthG);
    var mouthInner = el("g", { "clip-path": "url(#" + id + "mouth)" }, mouthG);
    var teeth = el("rect", { fill: "#fff" }, mouthInner);
    var tongue = el("ellipse", { fill: "#e8606e" }, mouthInner);
    var mouthLine = el("path", { fill: "none", stroke: K.line, "stroke-width": 8, "stroke-linecap": "round", "stroke-linejoin": "round" }, mouthG);
    var frontG = el("g", {}, torsoG);
    var sweat = el("path", { fill: "#8fd3ff", stroke: K.line, "stroke-width": 5 }, headG);
    var tearL = el("path", { fill: "#8fd3ff", stroke: K.line, "stroke-width": 4 }, features);
    var tearR = el("path", { fill: "#8fd3ff", stroke: K.line, "stroke-width": 4 }, features);

    function drop(path, x, y, s, op) {
      path.setAttribute("d", "M " + pt(x, y - 22 * s) + " C " + pt(x + 4 * s, y - 10 * s) + " " + pt(x + 13 * s, y) + " " + pt(x + 13 * s, y + 7 * s) + " A " + r1(13 * s) + " " + r1(13 * s) + " 0 0 1 " + pt(x - 13 * s, y + 7 * s) + " C " + pt(x - 13 * s, y) + " " + pt(x - 4 * s, y - 10 * s) + " " + pt(x, y - 22 * s) + " Z");
      path.setAttribute("opacity", r1(op));
    }

    function drawEye(e, f, look, blink, t) {
      var turn = look.x * e.side;
      var size = 1 - 0.1 * turn;
      var rx = 41 * size * R / 125, ry = 52 * size * R / 125;
      var ex = e.side * 41 * R / 125 + look.x * 24, ey = -20 * R / 125 + look.y * 6;
      [e.clipE, e.white, e.rim].forEach(function (n) { n.setAttribute("cx", r1(ex)); n.setAttribute("cy", r1(ey)); n.setAttribute("rx", r1(rx)); n.setAttribute("ry", r1(ry)); });
      var pr = 14 * f.pup * R / 125;
      var px = ex + look.x * rx * 0.42 - e.side * 3, py = ey + look.y * ry * 0.35 + ry * 0.08;
      e.pupil.setAttribute("cx", r1(px)); e.pupil.setAttribute("cy", r1(py)); e.pupil.setAttribute("r", r1(pr));
      e.glint.setAttribute("cx", r1(px - pr * 0.35)); e.glint.setAttribute("cy", r1(py - pr * 0.38)); e.glint.setAttribute("r", r1(pr * 0.3));
      var lid = Math.max(f.lid, blink);
      var top = ey - ry, span = ry * 2;
      var innerX = ex - e.side * rx * 1.1, outerX = ex + e.side * rx * 1.1;
      var lidY = top + span * lid;
      var tiltAmt = f.tilt * ry * 0.55 * (1 - blink);
      var innerY = lidY + tiltAmt, outerY = lidY - tiltAmt;
      if (lid < 0.04 && Math.abs(tiltAmt) < 2) { e.lid.setAttribute("d", ""); }
      else e.lid.setAttribute("d", "M " + pt(outerX, top - 20) + " L " + pt(innerX, top - 20) + " L " + pt(innerX, innerY) + " Q " + pt(ex, (innerY + outerY) / 2 + 6 * (1 - blink)) + " " + pt(outerX, outerY) + " Z");
      var low = f.low * (1 - blink);
      if (low < 0.04) e.lower.setAttribute("d", "");
      else {
        var lowY = ey + ry - span * 0.5 * low;
        e.lower.setAttribute("d", "M " + pt(outerX, ey + ry + 20) + " L " + pt(outerX, lowY + 10) + " Q " + pt(ex, lowY - 16 * low) + " " + pt(innerX, lowY + 10) + " L " + pt(innerX, ey + ry + 20) + " Z");
      }
      var base = ey - ry - 18 * R / 125;
      var bx1 = ex - e.side * rx * 0.75, bx2 = ex + e.side * rx * 0.95;
      var by1 = base - f.bIn * 24 + 4, by2 = base - f.bOut * 15 + 6;
      e.brow.setAttribute("d", "M " + pt(bx1, by1) + " Q " + pt((bx1 + bx2) / 2, Math.min(by1, by2) - 9) + " " + pt(bx2, by2));
      return { ex: ex, ey: ey, rx: rx, ry: ry };
    }

    function drawMouth(f, cue, look, t, jaw) {
      if (jaw === undefined) jaw = null;
      var m;
      if (cue && MOUTHS[cue]) {
        var s = MOUTHS[cue];
        m = { o: s.o, w: s.w, round: s.round, teeth: s.teeth, tongue: s.tongue };
        // The jaw (performance "jaw", from the voice's loudness every 20 ms) opens the shape with each syllable;
        // A (lips together) and X (rest) stay as they are.
        if (jaw !== null && cue !== "A" && cue !== "X") m.o = clamp(s.o * (0.4 + 1.2 * jaw) + 0.26 * jaw, 0, 1);
      } else m = { o: f.open, w: f.round > 0.5 ? 0.3 : 0.55 + 0.2 * Math.max(0, f.smile), round: f.round, teeth: f.teeth, tongue: f.open > 0.3 ? 0.6 : 0 };
      var cx = look.x * 30, cy = 70 * R / 125;
      var hw = (22 + 72 * m.w) * R / 125;
      var openPx = m.o * 70 * R / 125;
      var corner = -f.smile * 13;
      mouthG.setAttribute("transform", "translate(" + r1(cx) + "," + r1(cy) + ")");
      if (openPx < 4) {
        var mid = f.smile * 15;
        mouthLine.setAttribute("d", "M " + pt(-hw, corner) + " Q " + pt(0, mid * 1.4) + " " + pt(hw, corner));
        mouthFill.setAttribute("d", ""); mclipP.setAttribute("d", "");
        teeth.setAttribute("height", 0); tongue.setAttribute("ry", 0);
        return;
      }
      var d;
      if (m.round > 0.5) {
        var rr = Math.max(hw * 0.75, openPx * 0.42), ry = openPx * 0.55;
        d = "M " + pt(-rr, 0) + " A " + r1(rr) + " " + r1(ry) + " 0 1 0 " + pt(rr, 0) + " A " + r1(rr) + " " + r1(ry) + " 0 1 0 " + pt(-rr, 0) + " Z";
        hw = rr;
      } else {
        var topC = -openPx * 0.22 + f.smile * 6, botC = openPx * 1.05 + Math.max(0, f.smile) * 10;
        d = "M " + pt(-hw, corner) + " Q " + pt(0, topC) + " " + pt(hw, corner) + " Q " + pt(0, botC) + " " + pt(-hw, corner) + " Z";
      }
      mouthFill.setAttribute("d", d); mclipP.setAttribute("d", d); mouthLine.setAttribute("d", d);
      var th = m.teeth ? Math.min(15, openPx * 0.32) : 0;
      teeth.setAttribute("x", r1(-hw)); teeth.setAttribute("width", r1(hw * 2));
      teeth.setAttribute("y", r1(Math.min(corner, -openPx * 0.3) - 4)); teeth.setAttribute("height", r1(th + Math.max(0, -Math.min(corner, -openPx * 0.3)) + 4));
      tongue.setAttribute("cx", 0); tongue.setAttribute("cy", r1(openPx * 0.85)); tongue.setAttribute("rx", r1(hw * 0.55)); tongue.setAttribute("ry", r1(openPx * 0.32 * (m.tongue ? 1 : 0.6)));
    }

    function ik(a, t, l1, l2, bend) {
      var dx = t[0] - a[0], dy = t[1] - a[1], d = Math.min(Math.hypot(dx, dy), l1 + l2 - 0.01), ang = Math.atan2(dy, dx);
      var c = (l1 * l1 + d * d - l2 * l2) / (2 * l1 * Math.max(d, 0.01)), a1 = Math.acos(clamp(c, -1, 1)) * bend;
      var elb = [a[0] + l1 * Math.cos(ang + a1), a[1] + l1 * Math.sin(ang + a1)];
      var reach = Math.hypot(dx, dy), k = reach > l1 + l2 ? (l1 + l2) / reach : 1;
      return { elbow: elb, hand: [a[0] + dx * k, a[1] + dy * k] };
    }

    function drawArm(arm, sleeve, hg, hp, sh, target, side, fist) {
      // Elbows point outward when the hand reaches down and hang below the arm when it reaches out or up; the two
      // bends are blended by the reach direction so the elbow never jumps between them mid-gesture.
      var s1 = ik(sh, target, 108, 102, -side), s2 = ik(sh, target, 108, 102, side);
      var down = s1.elbow[1] >= s2.elbow[1] ? s1 : s2;
      var dl = Math.hypot(target[0] - sh[0], target[1] - sh[1]) || 1;
      var w = smooth(((target[1] - sh[1]) / dl - 0.05) / 0.5);
      var r = { hand: s1.hand, elbow: [lerp(down.elbow[0], s1.elbow[0], w), lerp(down.elbow[1], s1.elbow[1], w)] };
      arm.setAttribute("d", "M " + pt(sh[0], sh[1]) + " L " + pt(r.elbow[0], r.elbow[1]) + " L " + pt(r.hand[0], r.hand[1]));
      var ux = r.elbow[0] - sh[0], uy = r.elbow[1] - sh[1], ul = Math.hypot(ux, uy) || 1;
      ux /= ul; uy /= ul;
      var nx = -uy, ny = ux, L = K.sleeves === "long" ? 1 : 0.5, w = 27;
      if (K.sleeves === "long") {
        var fx = r.hand[0] - r.elbow[0], fy = r.hand[1] - r.elbow[1], fl = Math.hypot(fx, fy) || 1;
        fx /= fl; fy /= fl;
        var fnx = -fy, fny = fx, cuffX = r.elbow[0] + fx * fl * 0.82, cuffY = r.elbow[1] + fy * fl * 0.82;
        var top = pt(sh[0] - ux * 14, sh[1] - uy * 14), elbow = pt(r.elbow[0], r.elbow[1]);
        sleeve.setAttribute("d", "M " + top + " L " + elbow + " L " + pt(cuffX, cuffY));
        sleeve.outline.setAttribute("d", "M " + pt(sh[0] - ux * 10, sh[1] - uy * 10) + " L " + elbow + " L " + pt(cuffX + fx * 6, cuffY + fy * 6));
      } else {
        var ex = sh[0] + ux * 108 * L, ey = sh[1] + uy * 108 * L;
        sleeve.setAttribute("d", "M " + pt(sh[0] + nx * w - ux * 10, sh[1] + ny * w - uy * 10) + " L " + pt(ex + nx * 25, ey + ny * 25) + " L " + pt(ex - nx * 25, ey - ny * 25) + " L " + pt(sh[0] - nx * w - ux * 10, sh[1] - ny * w - uy * 10) + " Z");
      }
      hg.setAttribute("transform", "translate(" + pt(r.hand[0], r.hand[1]).replace(" ", ",") + ")");
      var fx2 = r.hand[0] - r.elbow[0], fy2 = r.hand[1] - r.elbow[1], fl2 = Math.hypot(fx2, fy2) || 1;
      var tx = -fy2 / fl2 * side * 16, ty = fx2 / fl2 * side * 16;
      hp.thumb.setAttribute("cx", r1(tx)); hp.thumb.setAttribute("cy", r1(ty - 4));
      hp.knuckle.setAttribute("d", fist ? "M -10 -6 Q 0 -12 10 -6 M -12 4 Q 0 -2 12 4" : "");
    }

    var pup = {
      kit: K, outer: outer, x: opts.x || 0, y: opts.y || 0, scale: opts.scale || 1, flip: !!opts.flip,
      render: function (s) {
        var f = s.face, look = s.look, base = s.base;
        outer.setAttribute("transform", "translate(" + r1(pup.x + (s.dx || 0)) + "," + r1(pup.y + (s.dy || 0)) + ") scale(" + (pup.flip ? -pup.scale : pup.scale) + "," + pup.scale + ")");
        // legs
        [[legOutL, legInL, shoeL, soleL, -1], [legOutR, legInR, shoeR, soleR, 1]].forEach(function (L) {
          var sgn = L[4] === -1 ? 1 : -1;
          var hip = [base.hip[0] * sgn, base.hip[1]], knee = [base.knee[0] * sgn, base.knee[1]], foot = [base.foot[0] * sgn, base.foot[1]];
          var d = "M " + pt(hip[0], hip[1]) + " L " + pt(knee[0], knee[1]) + " L " + pt(foot[0], foot[1] - 8);
          L[0].setAttribute("d", d); if (L[1]) L[1].setAttribute("d", d);
          var fx = foot[0] + L[4] * 10, fy = foot[1];
          L[2].setAttribute("d", "M " + pt(fx - 30, fy + 14) + " C " + pt(fx - 32, fy - 14) + " " + pt(fx - 14, fy - 20) + " " + pt(fx, fy - 20) + " C " + pt(fx + 18, fy - 20) + " " + pt(fx + 34, fy - 8) + " " + pt(fx + 34, fy + 14) + " Z");
          L[3].setAttribute("d", "M " + pt(fx - 30, fy + 15) + " L " + pt(fx + 34, fy + 15));
        });
        // torso, breathing and lean
        var br = s.breath;
        torsoG.setAttribute("transform", "rotate(" + r1(s.lean) + ") scale(1," + (1 + br * 0.014).toFixed(4) + ")");
        var shY = -186;
        shirt.setAttribute("d", "M " + pt(-24, -197) + " Q " + pt(0, -188) + " " + pt(24, -197) + " L " + pt(60, shY) + " Q " + pt(70, shY + 6) + " " + pt(64, shY + 34) + " L " + pt(58, -40) + " Q " + pt(64, -12) + " " + pt(64, -2) + " Q " + pt(0, 10) + " " + pt(-64, -2) + " Q " + pt(-64, -12) + " " + pt(-58, -40) + " L " + pt(-64, shY + 34) + " Q " + pt(-70, shY + 6) + " " + pt(-60, shY) + " Z");
        if (K.outfit === "hoodie_open") {
          hood.setAttribute("d", "M " + pt(-66, -178) + " Q " + pt(-78, -246) + " " + pt(0, -244) + " Q " + pt(78, -246) + " " + pt(66, -178) + " Z");
          under.setAttribute("d", "M " + pt(-22, -195) + " Q " + pt(0, -182) + " " + pt(22, -195) + " L " + pt(26, 2) + " Q " + pt(0, 8) + " " + pt(-26, 2) + " Z");
          strings.setAttribute("d", "M " + pt(-30, -190) + " L " + pt(-33, -128) + " M " + pt(30, -190) + " L " + pt(33, -128));
          pockets.setAttribute("d", "M " + pt(-58, -70) + " L " + pt(-36, -40) + " M " + pt(58, -70) + " L " + pt(36, -40));
          collar.setAttribute("d", "M " + pt(-40, -200) + " Q " + pt(-34, -176) + " " + pt(-24, -192) + " M " + pt(40, -200) + " Q " + pt(34, -176) + " " + pt(24, -192));
        } else collar.setAttribute("d", "M " + pt(-22, -195) + " Q " + pt(0, -174) + " " + pt(22, -195));
        var shL = [-54, shY + 12], shR = [54, shY + 12];
        var front = !!FRONT[s.pose];
        if (front && handL.parentNode !== frontG) { frontG.appendChild(handL); frontG.appendChild(handR); }
        if (!front && handL.parentNode === frontG) { torsoG.insertBefore(handL, neck); torsoG.insertBefore(handR, neck); }
        var wob = s.talk * Math.sin(s.t * 6.3) * 5;
        var hl = [s.hands[0][0], s.hands[0][1] + (s.pose === "rest_sit" ? 0 : wob)];
        var hr = [s.hands[1][0], s.hands[1][1] + (s.pose === "rest_sit" ? 0 : -wob)];
        drawArm(armL, sleeveL, handL, hL, shL, hl, -1, s.fist);
        drawArm(armR, sleeveR, handR, hR, shR, hr, 1, s.fist);
        // head
        var hy = -190 - R * 0.95;
        neck.setAttribute("d", "M 0 -196 L 0 " + r1(hy + R * 0.9));
        headG.setAttribute("transform", "translate(" + r1(s.headDx) + "," + r1(hy + s.headDy) + ") rotate(" + r1(s.headRot) + ")");
        var blink = s.blink;
        var eL = drawEye(eyeL, f, look, blink, s.t), eR = drawEye(eyeR, f, look, blink, s.t);
        drawMouth(f, s.mouth, look, s.t, s.jaw);
        drop(sweat, R * 0.78 + look.x * 10, -R * 0.42, 1.25, f.sweat);
        var fall = (s.t * 0.9) % 1;
        drop(tearL, eL.ex - 4, eL.ey + eL.ry + 8 + fall * 38, 0.75, f.tear * (1 - fall * 0.6));
        drop(tearR, eR.ex + 4, eR.ey + eR.ry + 8 + ((fall + 0.5) % 1) * 38, 0.75, f.tear * (1 - ((fall + 0.5) % 1) * 0.6));
      }
    };
    pup.render(stateAt(null, 0));
    return pup;
  }

  // ---- performance ----
  function channel(keys, t, dur, mix) {
    if (!keys.length) return null;
    if (t < keys[0].t) return keys[0].v;
    var from = keys[0].v, to = keys[0].v, start = keys[0].t;
    for (var i = 1; i < keys.length; i++) {
      if (keys[i].t > t) break;
      from = mix(from, to, smooth((keys[i].t - start) / dur));
      to = keys[i].v; start = keys[i].t;
    }
    return mix(from, to, smooth((t - start) / dur));
  }
  function mixPair(a, b, k) { return [[lerp(a[0][0], b[0][0], k), lerp(a[0][1], b[0][1], k)], [lerp(a[1][0], b[1][0], k), lerp(a[1][1], b[1][1], k)]]; }
  function mixBase(a, b, k) { return { hip: [lerp(a.hip[0], b.hip[0], k), lerp(a.hip[1], b.hip[1], k)], knee: [lerp(a.knee[0], b.knee[0], k), lerp(a.knee[1], b.knee[1], k)], foot: [lerp(a.foot[0], b.foot[0], k), lerp(a.foot[1], b.foot[1], k)] }; }

  function rng(seed) { var s = (seed >>> 0) || 1; return function () { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; }; }

  function compile(perf) {
    perf = perf || {};
    var dur = perf.duration || 10;
    var ex = (perf.expressions && perf.expressions.length ? perf.expressions : [{ t: 0, expr: "neutral" }]).map(function (e) {
      if (!EXPRESSIONS[e.expr]) console.warn("[CartoonPuppet] unknown expression " + e.expr + "; known: " + Object.keys(EXPRESSIONS).join(", "));
      return { t: e.t, v: EXPRESSIONS[e.expr] || EXPRESSIONS.neutral };
    });
    var bases = (perf.base && perf.base.length ? perf.base : [{ t: 0, base: "sit" }]);
    var restName = function (t) { var b = bases[0].base; for (var i = 0; i < bases.length; i++) if (bases[i].t <= t) b = bases[i].base; return b === "stand" ? "rest_stand" : "rest_sit"; };
    var ge = (perf.gestures && perf.gestures.length ? perf.gestures : [{ t: 0, pose: "rest" }]).map(function (g) {
      var name = g.pose === "rest" ? restName(g.t) : g.pose;
      if (!POSES[name]) console.warn("[CartoonPuppet] unknown pose " + g.pose + "; known: rest, " + Object.keys(POSES).join(", "));
      return { t: g.t, name: name, v: POSES[name] || POSES[restName(g.t)] };
    });
    var lo = (perf.looks && perf.looks.length ? perf.looks : [{ t: 0, x: 0, y: 0 }]).map(function (l) { return { t: l.t, v: { x: l.x || 0, y: l.y || 0 } }; });
    var ba = bases.map(function (b) { return { t: b.t, v: BASES[b.base] || BASES.sit }; });
    var mouth = (perf.mouth || []).slice().sort(function (a, b) { return a.start - b.start; });
    var jaw = perf.jaw && perf.jaw.v && perf.jaw.v.length ? perf.jaw : null;
    var blinks = [], r = rng(perf.seed || 7), bt = 0.9 + r() * 1.2;
    while (bt < dur) { blinks.push(bt); bt += 2.2 + r() * 2.6; }
    return { dur: dur, ex: ex, ge: ge, lo: lo, ba: ba, mouth: mouth, jaw: jaw, blinks: blinks };
  }

  function cueAt(mouth, t) {
    var lo = 0, hi = mouth.length - 1, found = null;
    while (lo <= hi) { var mid = (lo + hi) >> 1; if (mouth[mid].start <= t) { found = mouth[mid]; lo = mid + 1; } else hi = mid - 1; }
    return found && t < found.end ? found.value : null;
  }
  function talkAt(mouth, t) {
    var n = 0, c = 0;
    for (var d = -0.2; d <= 0.2001; d += 0.1) { var v = cueAt(mouth, t + d); c++; if (v && v !== "X" && v !== "A") n++; }
    return n / c;
  }

  function stateAt(c, t) {
    if (!c) c = compile({});
    var f = channel(c.ex, t, 0.28, mixObj);
    var hands = channel(c.ge.map(function (g) { return { t: g.t, v: g.v }; }), t, 0.42, mixPair);
    var pose = c.ge[0].name; for (var i = 0; i < c.ge.length; i++) if (c.ge[i].t <= t) pose = c.ge[i].name;
    var look = channel(c.lo, t, 0.22, function (a, b, k) { return { x: lerp(a.x, b.x, k), y: lerp(a.y, b.y, k) }; });
    var base = channel(c.ba, t, 0.6, mixBase);
    var blink = 0;
    for (var j = 0; j < c.blinks.length; j++) { var dt = t - c.blinks[j]; if (dt >= 0 && dt < 0.17) blink = 1 - Math.abs(dt - 0.085) / 0.085; }
    var mouth = cueAt(c.mouth, t);
    var talk = talkAt(c.mouth, t);
    var jaw = null;
    if (c.jaw) {  // between the 20 ms values, linearly, so it is smooth at 60 fps
      var jp = t * c.jaw.fps, ji = Math.floor(jp), jv = c.jaw.v;
      jaw = ji >= jv.length - 1 ? (jv[jv.length - 1] || 0) : ji < 0 ? 0 : lerp(jv[ji], jv[ji + 1], jp - ji);
    }
    var breath = Math.sin(t * 2 * Math.PI / 3.4);
    var headRot = Math.sin(t * 0.83) * 1.6 + talk * Math.sin(t * 5.1) * 2.4 + (f.bIn > 0.7 && f.smile < -0.4 ? 3 : 0);
    return {
      t: t, face: f, hands: hands, pose: pose, fist: !!FIST[pose], look: look, base: base, blink: clamp(blink, 0, 1), mouth: mouth, talk: talk, jaw: jaw,
      breath: breath, lean: Math.sin(t * 0.61) * 0.8 + talk * 0.6, headRot: headRot,
      headDx: talk * Math.sin(t * 3.7) * 2, headDy: -breath * 2 + talk * Math.abs(Math.sin(t * 7.4)) * 3
    };
  }

  function perform(tl, pup, perf, opts) {
    opts = opts || {};
    var start = opts.start || 0;
    var c = compile(perf);
    var proxy = { t: 0 };
    pup.render(stateAt(c, 0));
    tl.to(proxy, { t: c.dur, duration: c.dur, ease: "none", onUpdate: function () { pup.render(stateAt(c, proxy.t)); } }, start);
    return start + c.dur;
  }

  // A still: one expression, mouth and pose, for character sheets and approvals.
  function pose(pup, o) {
    o = o || {};
    var c = compile({ duration: 1, expressions: [{ t: 0, expr: o.expr || "neutral" }], gestures: [{ t: 0, pose: o.pose || "rest" }], looks: [{ t: 0, x: o.lookX || 0, y: o.lookY || 0 }], base: [{ t: 0, base: o.base || "sit" }], mouth: o.mouth ? [{ start: 0, end: 1, value: o.mouth }] : [] });
    var s = stateAt(c, 0.5); s.blink = 0; s.talk = 0; s.headRot = o.headRot || 0; s.headDy = 0; s.lean = 0; s.breath = 0;
    pup.render(s);
  }

  root.CartoonPuppet = { create: create, perform: perform, pose: pose, EXPRESSIONS: EXPRESSIONS, POSES: POSES, MOUTHS: MOUTHS, BASES: BASES };
})(window);
