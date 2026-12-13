/* Liquid glass for the Osmon theme (SPEC §41): the rim of every glass panel bends the sky
   behind it towards the panel's centre, then a light frost; the look of GlassCard from
   github.com/bilalgursen/liquid-glass (MIT, Copyright (c) 2026 Bilal Abdullah Gürşen).
   `refractionMap` is a port of that repository's src/components/liquid-glass/controls/glass/
   refractionMap.ts; its licence is in glass.LICENSE.txt next to this file.

   Only where a backdrop-filter can take an SVG filter (Chromium: Chrome, Edge, Android,
   Yandex). Elsewhere (Safari, Firefox) the panels keep the plain frosted glass of app.css.
   The bend is drawn into a small displacement image per panel size, so a page of cards costs
   a few images, not a canvas per card. Nothing runs outside the Osmon theme. */
(function () {
  "use strict";
  var SELECTOR =
    ".card, .page-header, .rail, .topbar, .pager, .search-pill, .icon-dot, .seg, .btn-secondary, " +
    ".chip:not([aria-current='page']):not([aria-pressed='true']):not(.chip-on)";
  var STRENGTH = 0.065; // the rim moves the backdrop by up to 6.5% of the viewport, as GlassCard
  var STEP = 2; // the image is drawn at half size and stretched: the bend is smooth
  var root = document.documentElement;
  var svg = null;
  var filters = {}; // "w×h×r" -> filter id
  var count = 0;

  function supported() {
    if (!window.CSS || !CSS.supports) return false;
    if (!CSS.supports("backdrop-filter", "url(#a) blur(1px)")) return false;
    // Safari and Firefox parse url() here but draw nothing: only Chromium bends.
    var brands = (navigator.userAgentData && navigator.userAgentData.brands) || [];
    return brands.some(function (b) { return /Chromium/.test(b.brand); });
  }

  function reduced() {
    return matchMedia("(prefers-reduced-transparency: reduce)").matches;
  }

  function smoothstep(a, b, x) {
    var t = Math.min(Math.max((x - a) / (b - a), 0), 1);
    return t * t * (3 - 2 * t);
  }

  function sdBox(px, py, bx, by) {
    var dx = Math.abs(px) - bx;
    var dy = Math.abs(py) - by;
    return Math.hypot(Math.max(dx, 0), Math.max(dy, 0)) + Math.min(Math.max(dx, dy), 0);
  }

  // R/G of each pixel hold the x/y offset (around 0.5) the backdrop is read from; `scale`
  // decodes them back to pixels in feDisplacementMap.
  function refractionMap(width, height, radius) {
    var w = Math.max(1, Math.round(width / STEP));
    var h = Math.max(1, Math.round(height / STEP));
    var canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    var ctx = canvas.getContext("2d");
    if (!ctx) return null;
    var hx = width / 2, hy = height / 2;
    var minHalf = Math.min(hx, hy);
    var r = Math.min(radius, minHalf);
    var bw = window.innerWidth, bh = window.innerHeight;
    var offsets = new Float32Array(w * h * 2);
    var max = 0;
    for (var y = 0; y < h; y++) {
      for (var x = 0; x < w; x++) {
        var px = (x + 0.5) * STEP - hx;
        var py = (y + 0.5) * STEP - hy;
        var d = sdBox(px, py, hx - r, hy - r) - r;
        var ratio = Math.min(Math.max(1 - Math.abs(d) / minHalf, 0), 1);
        var len = Math.max(Math.hypot(px, py), 0.0001);
        var k = STRENGTH * Math.pow(ratio, 8) * smoothstep(1.5, -0.5, d);
        var ox = (-px / len) * k * bw;
        var oy = (-py / len) * k * bh;
        offsets[(y * w + x) * 2] = ox;
        offsets[(y * w + x) * 2 + 1] = oy;
        max = Math.max(max, Math.abs(ox), Math.abs(oy));
      }
    }
    var scale = Math.max(max * 2, 1);
    var image = ctx.createImageData(w, h);
    for (var i = 0; i < w * h; i++) {
      image.data[i * 4] = Math.round((offsets[i * 2] / scale + 0.5) * 255);
      image.data[i * 4 + 1] = Math.round((offsets[i * 2 + 1] / scale + 0.5) * 255);
      image.data[i * 4 + 2] = 128;
      image.data[i * 4 + 3] = 255;
    }
    ctx.putImageData(image, 0, 0);
    return { href: canvas.toDataURL(), scale: scale };
  }

  function el(name, attrs) {
    var n = document.createElementNS("http://www.w3.org/2000/svg", name);
    for (var k in attrs) n.setAttribute(k, attrs[k]);
    return n;
  }

  function filterFor(width, height, radius) {
    var key = width + "x" + height + "x" + radius;
    if (filters[key]) return filters[key];
    var map = refractionMap(width, height, radius);
    if (!map) return null;
    if (!svg) {
      svg = el("svg", { width: "0", height: "0", "aria-hidden": "true", style: "position:absolute" });
      svg.appendChild(el("defs", {}));
      document.body.appendChild(svg);
    }
    var id = "lg-" + ++count;
    var f = el("filter", {
      id: id, x: "0", y: "0", width: String(width), height: String(height),
      filterUnits: "userSpaceOnUse", "color-interpolation-filters": "sRGB",
    });
    f.appendChild(el("feImage", {
      href: map.href, x: "0", y: "0", width: String(width), height: String(height),
      preserveAspectRatio: "none", result: "map",
    }));
    f.appendChild(el("feDisplacementMap", {
      in: "SourceGraphic", in2: "map", scale: String(map.scale),
      xChannelSelector: "R", yChannelSelector: "G",
    }));
    svg.firstChild.appendChild(f);
    filters[key] = id;
    return id;
  }

  function dress(node) {
    var box = node.getBoundingClientRect();
    var w = Math.round(box.width), h = Math.round(box.height);
    if (w < 8 || h < 8) return;
    var radius = Math.round(parseFloat(getComputedStyle(node).borderTopLeftRadius) || 0);
    var id = filterFor(w, h, radius);
    if (id) node.style.setProperty("--glass-bend", "url(#" + id + ") ");
  }

  var sizes = typeof ResizeObserver === "function" ? new ResizeObserver(function (entries) {
    entries.forEach(function (e) { dress(e.target); });
  }) : null;

  function apply(scope) {
    if (root.getAttribute("data-skin") !== "sky" || reduced()) return;
    var nodes = (scope || document).querySelectorAll(SELECTOR);
    for (var i = 0; i < nodes.length; i++) {
      if (sizes) sizes.observe(nodes[i]);
      else dress(nodes[i]);
    }
  }

  function clear() {
    if (sizes) sizes.disconnect();
    document.querySelectorAll("[style*='--glass-bend']").forEach(function (n) {
      n.style.removeProperty("--glass-bend");
    });
  }

  if (!supported()) return;
  root.setAttribute("data-glass", "bend");
  document.addEventListener("DOMContentLoaded", function () { apply(); });
  document.addEventListener("htmx:load", function (e) { apply(e.target); });
  // The theme switch flips data-skin without a reload.
  new MutationObserver(function () {
    if (root.getAttribute("data-skin") === "sky") apply(); else clear();
  }).observe(root, { attributes: true, attributeFilter: ["data-skin"] });
  var resized;
  window.addEventListener("resize", function () {
    clearTimeout(resized);
    resized = setTimeout(function () { filters = {}; if (svg) svg.firstChild.textContent = ""; clear(); apply(); }, 300);
  });
})();
