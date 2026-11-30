/*
 * Puppet Captions: word-by-word captions from a performance's caption groups (jai-puppet perform). Each group of up
 * to three words shows while it is spoken; each word appears on its own start time; keywords (*word* in the script)
 * are lime. Bold, white with a black outline, centred, inside the safe area. Seek-safe on a HyperFrames timeline.
 *
 *   PuppetCaptions.add(tl, svgLayer, PERFORMANCE.captions, {y: 1400, size: 84, start: 0});
 */
(function (root) {
  "use strict";
  var NS = "http://www.w3.org/2000/svg";
  function el(tag, a, parent) { var n = document.createElementNS(NS, tag); for (var k in a) n.setAttribute(k, a[k]); if (parent) parent.appendChild(n); return n; }

  function add(tl, layer, groups, o) {
    o = o || {};
    var x = o.x || 540, y = o.y || 1400, size = o.size || 84, start = o.start || 0;
    var white = o.color || "#ffffff", key = o.key || "#aafb44", line = o.outline || "#000000";
    var font = o.font || "'Space Grotesk', sans-serif", weight = o.weight || 700, em = o.emWidth || 0.6;
    var maxW = o.maxWidth || 960;  // inside the 1080 frame with a margin each side
    (groups || []).forEach(function (g) {
      // A line never runs off the frame (30 November: "COUCH FEELS IMPOSSIBLE." at 84 px was wider than the frame):
      // its width is estimated from its letters (bold capitals measure about 0.55 em each in Space Grotesk, 0.6 allows for the outline), so it is the
      // same before and after the font loads, and a line too wide is set smaller.
      var chars = g.words.map(function (w) { return w.text; }).join(" ").length;
      var fit = Math.min(size, Math.floor(maxW / Math.max(1, chars * em)));
      var t = el("text", { x: x, y: y, "text-anchor": "middle", "font-family": font, "font-weight": weight, "font-size": fit,
        "paint-order": "stroke", stroke: line, "stroke-width": Math.round(fit * 0.16), "stroke-linejoin": "round", opacity: 0 }, layer);
      var spans = g.words.map(function (w, i) {
        var s = el("tspan", { fill: w.key ? key : white, opacity: 0 }, t);
        s.textContent = (i ? " " : "") + w.text.toUpperCase();
        return s;
      });
      tl.set(t, { opacity: 1 }, start + g.start);
      tl.set(t, { opacity: 0 }, start + g.end);
      g.words.forEach(function (w, i) {
        tl.set(spans[i], { opacity: 1 }, start + Math.max(g.start, w.start));
        tl.fromTo(t, { scale: 1.06, svgOrigin: x + " " + y }, { scale: 1, duration: 0.12, ease: "power2.out" }, start + Math.max(g.start, w.start));
      });
    });
  }

  root.PuppetCaptions = { add: add };
})(window);
