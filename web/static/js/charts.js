/* AIForcasts charts: a small vanilla SVG chart kit. No dependencies, no CDN.
 *
 *   AIFC.trend(el, {buckets, label})      good-up / bad-down bars + 100% good-share panel, one shared crosshair
 *   AIFC.swarm(el, {items, t0, t1})       timeline beeswarm of notable stories (good above the line, bad below)
 *   AIFC.calendar(el, {days, href})       GitHub-style calendar of the daily net outlook
 *   AIFC.metric(el, metric)               time series / model scatter on a log or linear axis, trend + dashed extrapolation
 *   AIFC.spark(el, values)                sparkline
 *   AIFC.tips(root)                       hover + focus tooltips for server-rendered marks with data-tip
 *   AIFC.table(details, head, rows)       (re)build the <details> data table that backs a chart
 *   AIFC.fmt(format, v)                   numbers: sci | pct | usd | hours | int | float (mirrors web/pages_si.py)
 *
 * Every chart: hover/tap tooltip, keyboard focus (arrows, Home/End, Enter opens, Esc hides),
 * an aria-label summary, an aria-live readout, and a <details> table next to it in the page.
 * Colors come from CSS custom properties in charts.css (light + dark selected separately).
 */
(function (w) {
  "use strict";
  var NS = "http://www.w3.org/2000/svg", doc = document, DAY = 864e5, YEAR = 365.25 * DAY;
  var MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var WD = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

  /* ---------- tiny DOM helpers */
  function S(tag, a, p) {
    var e = doc.createElementNS(NS, tag);
    for (var k in a) if (a[k] != null) e.setAttribute(k, a[k]);
    if (p) p.appendChild(e);
    return e;
  }
  function H(tag, cls, p, txt) {
    var e = doc.createElement(tag);
    if (cls) e.className = cls;
    if (txt != null) e.textContent = txt;
    if (p) p.appendChild(e);
    return e;
  }
  function T(p, x, y, txt, a) { var t = S("text", Object.assign({ x: x, y: y }, a || {}), p); t.textContent = txt; return t; }
  function max(a, f) { var m = -Infinity; a.forEach(function (d) { var v = f ? f(d) : d; if (v > m) m = v; }); return m; }
  function min(a, f) { var m = Infinity; a.forEach(function (d) { var v = f ? f(d) : d; if (v < m) m = v; }); return m; }
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }

  /* ---------- dates (UTC everywhere) */
  function pd(d) {
    if (typeof d === "number") { var y = Math.floor(d); return Date.UTC(y, 0, 1) + (d - y) * YEAR; }
    var s = String(d);
    if (/^\d{4}\.\d+$/.test(s)) return pd(parseFloat(s));
    var m = s.match(/^(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?/);
    return m ? Date.UTC(+m[1], m[2] ? m[2] - 1 : 0, m[3] ? +m[3] : 1) : NaN;
  }
  function fd(t, style) {
    var d = new Date(t), m = MON[d.getUTCMonth()], y = d.getUTCFullYear(), dd = d.getUTCDate();
    if (style === "m") return m + " " + y;
    if (style === "y") return String(y);
    if (style === "wd") return WD[d.getUTCDay()] + ", " + m + " " + dd + ", " + y;
    if (style === "s") return m + " " + dd;
    return m + " " + dd + ", " + y;
  }
  /* date as precise as the source gave it: "2024" / "Mar 2024" / "Mar 5, 2024" */
  function fsrc(d) { var s = String(d); return /^\d{4}$/.test(s) ? s : /^\d{4}-\d{1,2}$/.test(s) ? fd(pd(s), "m") : fd(pd(s)); }

  /* ---------- numbers */
  var SUP = "⁰¹²³⁴⁵⁶⁷⁸⁹";
  function sup(n) { return String(n).replace(/-/g, "⁻").replace(/\d/g, function (c) { return SUP[c]; }); }
  function sig(v, n) { return +(+v).toPrecision(n || 3); }
  function num(v, dp) { return (+v).toLocaleString("en-US", { maximumFractionDigits: dp == null ? 1 : dp }); }
  function compact(v) {
    var a = Math.abs(v), u = [[1e12, "T"], [1e9, "B"], [1e6, "M"], [1e3, "K"]];
    for (var i = 0; i < 4; i++) if (a >= u[i][0]) return num(sig(v / u[i][0], 3), 2) + u[i][1];
    return num(sig(v, 3), 2);
  }
  function sci(v, short) {
    var e = Math.floor(Math.log10(Math.abs(v))), m = sig(v / Math.pow(10, e), 2);
    if (Math.abs(m) >= 10) { m /= 10; e++; }
    return (short && m === 1 ? "" : m + "×") + "10" + sup(e);
  }
  function fmt(f, v, short) {
    if (v == null || isNaN(v)) return "–";
    var a = Math.abs(v);
    switch (f) {
      case "sci": return a && (a < 0.01 || a >= 1e4) ? sci(v, short) : num(sig(v, 3), 2);
      case "pct": return num(sig(v, 3), 1) + "%";
      case "usd": return (v < 0 ? "-$" : "$") + (a >= 1e3 ? compact(a) : a >= 1 ? num(sig(a, 3), 2) : a >= 1e-4 ? String(sig(a, 2)) : sci(a, short));
      case "hours": return a < 1 / 60 ? num(sig(v * 3600, 2), 0) + " s" : a < 1 ? num(sig(v * 60, 2), 0) + " min" : num(sig(v, 3), 1) + " h";
      case "int": return a >= 1e6 ? compact(v) : num(Math.round(v), 0);
      default: return a >= 1e6 ? compact(v) : a && a < 0.01 ? sci(v, short) : num(sig(v, 3), 2);
    }
  }
  function signed(v) { return (v > 0 ? "+" : v < 0 ? "−" : "±") + num(Math.abs(v), 1); }

  /* ---------- scales & ticks */
  function scale(d0, d1, r0, r1, log) {
    var f = log ? Math.log10 : function (v) { return v; }, a = f(d0), b = f(d1), k = (r1 - r0) / ((b - a) || 1);
    var s = function (v) { return r0 + (f(v) - a) * k; };
    s.inv = function (p) { var x = a + (p - r0) / k; return log ? Math.pow(10, x) : x; };
    return s;
  }
  function nice(lo, hi, n) {
    var span = hi - lo || Math.abs(hi) || 1, step = Math.pow(10, Math.floor(Math.log10(span / n))), err = span / n / step;
    step *= err >= 7.5 ? 10 : err >= 3.5 ? 5 : err >= 1.5 ? 2 : 1;
    var out = [], v = Math.floor(lo / step + 1e-9) * step, end = Math.ceil(hi / step - 1e-9) * step;
    for (; v <= end + step * 1e-6; v += step) out.push(+v.toFixed(10));
    return out;
  }
  function logTicks(lo, hi, n) {
    var a = Math.floor(Math.log10(lo) + 1e-9), b = Math.ceil(Math.log10(hi) - 1e-9), out = [];
    if (b - a <= 1) { [1, 2, 5, 10].forEach(function (k) { var v = k * Math.pow(10, a); if (v >= lo * 0.999 && v <= hi * 1.001) out.push(v); }); return out; }
    var k = Math.max(1, Math.ceil((b - a) / n));
    for (var e = a; e <= b; e += k) out.push(Math.pow(10, e));
    return out;
  }
  function timeTicks(t0, t1, n) {
    var span = (t1 - t0) / DAY, out = [], d0 = new Date(t0), y, m, k;
    if (span > 365 * 2.2) {
      k = Math.max(1, Math.ceil(span / 365.25 / n));
      for (y = d0.getUTCFullYear(); Date.UTC(y, 0, 1) <= t1; y++) if (Date.UTC(y, 0, 1) >= t0 && y % k === 0) out.push([Date.UTC(y, 0, 1), String(y)]);
    } else if (span > 45) {
      k = [1, 2, 3, 4, 6, 12].filter(function (s) { return span / 30.44 / s <= n; })[0] || 12;
      for (y = d0.getUTCFullYear(), m = d0.getUTCMonth(); Date.UTC(y, m, 1) <= t1; m++) {
        var t = Date.UTC(y, m, 1), dm = new Date(t), mm = dm.getUTCMonth();
        if (t >= t0 && mm % k === 0) out.push([t, mm === 0 || !out.length ? MON[mm] + " " + dm.getUTCFullYear() : MON[mm]]);
      }
    } else {
      k = [1, 2, 7, 14].filter(function (s) { return span / s <= n; })[0] || 14;
      for (var t2 = Date.UTC(d0.getUTCFullYear(), d0.getUTCMonth(), d0.getUTCDate()); t2 <= t1; t2 += DAY) {
        if (t2 < t0) continue;
        var dd = new Date(t2);
        if (k >= 7 ? dd.getUTCDay() === 1 && (k === 7 || Math.round(t2 / DAY / 7) % 2 === 0) : Math.round(t2 / DAY) % k === 0) out.push([t2, fd(t2, "s")]);
      }
    }
    return out;
  }

  /* ---------- tooltip (one for the page) + aria-live readout */
  var tip, live;
  function tipEl() {
    if (!tip) {
      tip = H("div", "viz-tip", doc.body); tip.setAttribute("aria-hidden", "true");
      live = H("div", "visually-hidden", doc.body); live.setAttribute("aria-live", "polite");
    }
    return tip;
  }
  /* c = {title, rows: [[color, value, label, keyKind]], text, foot} — all inserted as text, never HTML */
  function showTip(c, x, y) {
    var t = tipEl(), said = [];
    t.textContent = "";
    if (c.title) { H("div", "viz-tip-t", t, c.title); said.push(c.title); }
    (c.rows || []).forEach(function (r) {
      var row = H("div", "viz-tip-r", t), k = H("i", "viz-key viz-key-" + (r[3] || "line"), row);
      if (r[0]) k.style.background = r[0]; else k.style.visibility = "hidden";
      H("b", null, row, r[1]); if (r[2]) H("span", null, row, r[2]);
      said.push(r[1] + (r[2] ? " " + r[2] : ""));
    });
    if (c.text) { H("div", "viz-tip-x", t, c.text); said.push(c.text); }
    if (c.foot) H("div", "viz-tip-f", t, c.foot);
    t.style.display = "block";
    var tw = t.offsetWidth, th = t.offsetHeight, vw = doc.documentElement.clientWidth, vh = w.innerHeight;
    var left = x + 14 + tw > vw - 6 ? x - tw - 14 : x + 14, top = y - th - 12 < 6 ? y + 16 : y - th - 12;
    t.style.left = clamp(left, 6, Math.max(6, vw - tw - 6)) + "px";
    t.style.top = clamp(top, 6, Math.max(6, vh - th - 6)) + "px";
    live.textContent = said.join(". ");
  }
  function hideTip() { if (tip) tip.style.display = "none"; }

  /* Pointer + keyboard layer. pts: [{x, y, tip, href}] in SVG units (1 unit = 1 css px). */
  function interact(svg, pts, o) {
    var cur = -1, touch = false, lastTap = -1;
    svg.setAttribute("tabindex", "0");
    function show(i, ev) {
      if (!pts[i]) return;
      cur = i; if (o.hl) o.hl(i);
      var r = svg.getBoundingClientRect(), p = pts[i], k = r.width / (o.W || r.width), ptr = o.mode === "x" && ev && ev.clientX != null;
      showTip(p.tip, ptr ? ev.clientX : r.left + p.x * k, ptr ? ev.clientY : r.top + p.y * k);
    }
    function clear() { cur = -1; hideTip(); if (o.hl) o.hl(-1); }
    function near(ev) {
      var r = svg.getBoundingClientRect(), k = (o.W || r.width) / r.width, x = (ev.clientX - r.left) * k, y = (ev.clientY - r.top) * k, best = -1, bd = Infinity;
      for (var i = 0; i < pts.length; i++) {
        var dx = pts[i].x - x, dy = o.mode === "x" ? 0 : pts[i].y - y, d = dx * dx + dy * dy;
        if (d < bd) { bd = d; best = i; }
      }
      var lim = o.radius || (o.mode === "x" ? 1e9 : 26);
      return bd <= lim * lim ? best : -1;
    }
    svg.addEventListener("pointerdown", function (ev) { touch = ev.pointerType !== "mouse"; });
    svg.addEventListener("pointermove", function (ev) { if (ev.pointerType === "mouse") { var i = near(ev); if (i < 0) clear(); else show(i, ev); } });
    svg.addEventListener("pointerleave", function (ev) { if (ev.pointerType === "mouse") clear(); });
    svg.addEventListener("click", function (ev) {
      var i = near(ev);
      if (i < 0) { clear(); return; }
      if (pts[i].href && (!touch || i === lastTap)) { location.href = pts[i].href; return; }
      lastTap = i; show(i, ev);
    });
    svg.addEventListener("keydown", function (ev) {
      var n = pts.length, s = o.step || 1, i = cur < 0 ? n - 1 : cur, k = ev.key;
      if (k === "ArrowRight") i += 1; else if (k === "ArrowLeft") i -= 1;
      else if (k === "ArrowDown") i += s; else if (k === "ArrowUp") i -= s;
      else if (k === "Home") i = 0; else if (k === "End") i = n - 1;
      else if (k === "Enter" && cur >= 0 && pts[cur].href) { location.href = pts[cur].href; return; }
      else if (k === "Escape") { clear(); return; } else return;
      ev.preventDefault(); show(clamp(i, 0, n - 1));
    });
    svg.addEventListener("focus", function () { if (pts.length) show(cur < 0 ? pts.length - 1 : cur); });
    svg.addEventListener("blur", clear);
  }

  /* ---------- mounting: draw at the container's pixel width, redraw on resize */
  function chart(draw) {
    return function (el, o) {
      el._o = o;
      if (el._m) { el._m.redraw(); return el._m; }
      var lastW = 0;
      function go(force) {
        var W = Math.round(el.clientWidth);
        if (!W || (W === lastW && !force)) return;
        lastW = W; el.textContent = ""; hideTip();
        try { draw(el, el._o, W); } catch (e) { el.textContent = ""; if (w.console) console.error("chart", e); }
      }
      el._m = { redraw: function () { go(true); } };
      go(true);
      if (w.ResizeObserver) new ResizeObserver(function () { clearTimeout(el._t); el._t = setTimeout(go, 120); }).observe(el);
      return el._m;
    };
  }
  function svgFor(el, W, h, label) {
    return S("svg", { class: "viz-svg", width: W, height: h, viewBox: "0 0 " + W + " " + h, role: "img", "aria-label": label || "" }, el);
  }
  function grid(g, x0, x1, y, cls) { S("line", { x1: x0, x2: x1, y1: y, y2: y, class: cls || "viz-grid" }, g); }
  function xAxis(g, ticks, xs, y, x0, x1) {
    var lastR = -1e9;
    ticks.forEach(function (t) {
      var x = xs(t[0]), wd = t[1].length * 6.4;
      if (x - wd / 2 < lastR + 8 || x < x0 - 2 || x > x1 + 2) return;
      var anchor = x - wd / 2 < x0 - 4 ? "start" : x + wd / 2 > x1 + 4 ? "end" : "middle";
      S("line", { x1: x, x2: x, y1: y - 4, y2: y, class: "viz-axis" }, g);
      T(g, x, y + 14, t[1], { class: "viz-tick", "text-anchor": anchor });
      lastR = anchor === "start" ? x + wd : anchor === "end" ? x : x + wd / 2;
    });
  }
  /* bar with a 4px rounded data-end and a square baseline end; up=true grows upward */
  function bar(g, x, w2, y0, y1, cls) {
    var hgt = Math.abs(y1 - y0); if (hgt < 0.5) return null;
    var r = Math.min(4, w2 / 2, hgt), up = y1 < y0, sgn = up ? 1 : -1;
    var d = "M" + x + "," + y0 + "V" + (y1 + sgn * r) + "A" + r + "," + r + " 0 0 " + (up ? 1 : 0) + " " + (x + r) + "," + y1 +
      "H" + (x + w2 - r) + "A" + r + "," + r + " 0 0 " + (up ? 1 : 0) + " " + (x + w2) + "," + (y1 + sgn * r) + "V" + y0 + "Z";
    return S("path", { d: d, class: cls }, g);
  }
  function linePath(pts, xs, ys) {
    var d = "", pen = false;
    pts.forEach(function (p) {
      if (p == null || p.v == null || isNaN(p.v)) { pen = false; return; }
      d += (pen ? "L" : "M") + xs(p.t).toFixed(1) + "," + ys(p.v).toFixed(1); pen = true;
    });
    return d;
  }
  var GOOD = "var(--viz-good)", BAD = "var(--viz-bad)";

  /* ---------- 1. trend: diverging bars (good up, bad down) + 100% share panel */
  var trend = chart(function (el, o, W) {
    var B = o.buckets || [], mob = W < 560;
    if (!B.length) { H("p", "viz-empty", el, "No stories in this range yet."); return; }
    var ml = mob ? 36 : 46, mr = mob ? 30 : 40, mt = 22, h1 = mob ? 170 : 230, gap = 40, h2 = o.share === false ? 0 : mob ? 96 : 120, mb = 28;
    var Ht = mt + h1 + (h2 ? gap + h2 : 0) + mb, x0 = ml, x1 = W - mr;
    var svg = svgFor(el, W, Ht, o.label);
    var xs = scale(B[0].t0, B[B.length - 1].t1, x0, x1);
    var yt = nice(-Math.max(1, max(B, function (b) { return b.bad; })), Math.max(1, max(B, function (b) { return b.good; })), mob ? 4 : 6);
    var ys = scale(yt[0], yt[yt.length - 1], mt + h1, mt), y0 = ys(0);
    var g = S("g", null, svg), hl = S("rect", { class: "viz-hl", y: mt - 6, height: Ht - mt - mb + 6, width: 0 }, g);
    T(g, 0, 12, o.title1 || "Stories per period: Good AI up, Bad AI down", { class: "viz-ptitle" });
    yt.forEach(function (v) {
      grid(g, x0, x1, ys(v), v === 0 ? "viz-base" : "viz-grid");
      T(g, x0 - 6, ys(v) + 4, compact(Math.abs(v)), { class: "viz-tick", "text-anchor": "end" });
    });
    var pts = [];
    B.forEach(function (b) {
      var bx0 = xs(b.t0), bx1 = xs(b.t1), band = bx1 - bx0, bw = band >= 4 ? Math.min(24, Math.max(1.5, band * 0.72), band - 2) : Math.max(0.8, band - 0.4), bx = (bx0 + bx1) / 2 - bw / 2;
      var cls = b.partial ? " is-partial" : "";
      if (b.good) bar(g, bx, bw, y0 - 1, ys(b.good), "viz-bar-good" + cls);
      if (b.bad) bar(g, bx, bw, y0 + 1, ys(-b.bad), "viz-bar-bad" + cls);
      b._x = (bx0 + bx1) / 2; b._b = [bx0, band];
      var n = b.good + b.bad;
      b.pct = n ? 100 * b.good / n : null;
      pts.push({
        x: b._x, y: y0, tip: {
          title: b.label + (b.partial ? " (partial)" : ""),
          rows: [[GOOD, num(b.good, 0), "Good AI", "rect"], [BAD, num(b.bad, 0), "Bad AI", "rect"],
            [null, n ? num(b.pct, 1) + "%" : "–", "good share"]],
          foot: "n = " + num(n, 0) + " stories" + (n && n < 10 ? " · small sample" : "") + (b.note ? " · " + b.note : ""),
        },
      });
    });
    var dot;
    if (h2) {
      var top2 = mt + h1 + gap, ys2 = scale(0, 100, top2 + h2, top2);
      T(g, 0, top2 - 12, o.title2 || "Good share of stories", { class: "viz-ptitle" });
      [0, 50, 100].forEach(function (v) {
        grid(g, x0, x1, ys2(v), v === 0 ? "viz-base" : "viz-grid");
        T(g, x0 - 6, ys2(v) + 4, v + "%", { class: "viz-tick", "text-anchor": "end" });
      });
      var segs = [[]];
      B.forEach(function (b) { if (b.pct == null) { if (segs[segs.length - 1].length) segs.push([]); } else segs[segs.length - 1].push(b); });
      segs.forEach(function (sg) {
        if (!sg.length) return;
        if (sg.length === 1) sg = [Object.assign({}, sg[0], { _x: sg[0]._b[0] + 1 }), Object.assign({}, sg[0], { _x: sg[0]._b[0] + sg[0]._b[1] - 1 })];
        var top = sg.map(function (b) { return b._x.toFixed(1) + "," + ys2(b.pct).toFixed(1); });
        var x_a = sg[0]._x.toFixed(1), x_b = sg[sg.length - 1]._x.toFixed(1);
        S("path", { d: "M" + x_a + "," + ys2(0) + "L" + top.join("L") + "L" + x_b + "," + ys2(0) + "Z", class: "viz-area-good" }, g);
        S("path", { d: "M" + x_a + "," + ys2(100) + "L" + top.join("L") + "L" + x_b + "," + ys2(100) + "Z", class: "viz-area-bad" }, g);
        S("path", { d: "M" + top.join("L"), class: "viz-line-good" }, g);
      });
      var last = B.filter(function (b) { return b.pct != null; }).pop();
      if (last) {
        S("circle", { cx: last._x, cy: ys2(last.pct), r: 4, class: "viz-dot-good" }, g);
        T(g, Math.min(last._x + 7, W - 2), ys2(last.pct) + 4, Math.round(last.pct) + "%", { class: "viz-dlabel", "text-anchor": last._x + 34 > W ? "end" : "start" });
      }
      pts.forEach(function (p, i) { p.y2 = B[i].pct == null ? null : ys2(B[i].pct); });
      dot = S("circle", { r: 4.5, class: "viz-dot-good viz-hot", cx: -99, cy: -99 }, g);
    }
    xAxis(g, timeTicks(B[0].t0, B[B.length - 1].t1 - DAY / 2, mob ? 4 : 8), xs, Ht - mb + 2, x0, x1);
    interact(svg, pts, {
      mode: "x", W: W, hl: function (i) {
        if (i < 0) { hl.setAttribute("width", 0); if (dot) dot.setAttribute("cx", -99); return; }
        var b = B[i]; hl.setAttribute("x", b._b[0]); hl.setAttribute("width", Math.max(2, b._b[1]));
        if (dot) { dot.setAttribute("cx", pts[i].y2 == null ? -99 : b._x); dot.setAttribute("cy", pts[i].y2 == null ? -99 : pts[i].y2); }
      },
    });
  });

  /* ---------- 2. swarm: notable stories on a time axis, good above the line, bad below */
  var swarm = chart(function (el, o, W) {
    var items = (o.items || []).slice().sort(function (a, b) { return a.t - b.t; }), mob = W < 560;
    if (!items.length) { H("p", "viz-empty", el, "No notable stories in this range yet."); return; }
    var x0 = 10, x1 = W - 10, xs = scale(o.t0, o.t1, x0, x1), cap = mob ? 120 : 150, k = mob ? 0.8 : 1, lay;
    function rad(it) { return (2.5 + clamp((it.imp - 20) / 60, 0, 1) * 4.5) * k; }
    function place() {
      var hi = { good: 0, bad: 0 }, done = { good: [], bad: [] };
      items.slice().sort(function (a, b) { return b.imp - a.imp; }).forEach(function (it) {
        var x = xs(it.t), r = rad(it), side = it.side === "bad" ? "bad" : "good", P = done[side], off = r + 3, moved = true;
        while (moved) {
          moved = false;
          for (var j = 0; j < P.length; j++) {
            var q = P[j], dx = q.x - x, rr = r + q.r + 1;
            if (dx * dx < rr * rr && Math.abs(off - q.off) < rr) {
              var need = q.off + Math.sqrt(rr * rr - dx * dx) + 0.01;
              if (need > off) { off = need; moved = true; }
            }
          }
        }
        it._x = x; it._r = r; it._off = off; P.push({ x: x, r: r, off: off });
        hi[side] = Math.max(hi[side], off + r);
      });
      return hi;
    }
    for (var tries = 0; tries < 4; tries++) { lay = place(); if (Math.max(lay.good, lay.bad) <= cap) break; k *= 0.78; }
    var up = Math.max(28, lay.good) + 8, dn = Math.max(28, lay.bad) + 8, Ht = up + dn + 28, mid = up;
    var svg = svgFor(el, W, Ht, o.label), g = S("g", null, svg);
    grid(g, x0, x1, mid, "viz-base");
    T(g, x0, 12, "▲ Good AI", { class: "viz-ptitle" });
    T(g, x0, Ht - 32, "▼ Bad AI", { class: "viz-ptitle" });
    var ring = S("circle", { r: 0, class: "viz-ring", cx: -99, cy: -99 }, g);
    items.slice().sort(function (a, b) { return b._r - a._r; }).forEach(function (it) {
      it._y = it.side === "bad" ? mid + it._off : mid - it._off;
      S("circle", { cx: it._x.toFixed(1), cy: it._y.toFixed(1), r: it._r.toFixed(1), class: it.side === "bad" ? "viz-dot-bad" : "viz-dot-good" }, g);
    });
    g.appendChild(ring);
    xAxis(g, timeTicks(o.t0, o.t1, mob ? 4 : 8), xs, Ht - 14, x0, x1);
    var pts = items.map(function (it) {
      return {
        x: it._x, y: it._y, href: it.u, tip: {
          title: it.title,
          rows: [[it.side === "bad" ? BAD : GOOD, signed(it.score), (it.side === "bad" ? "Bad AI" : "Good AI") + " · " + fd(it.t) + (it.cat ? " · " + it.cat : ""), "dot"]],
          text: it.why || "", foot: touchy() ? "Tap again to open the story" : "Click to open the story",
        },
      };
    });
    interact(svg, pts, {
      mode: "xy", W: W, radius: 24, hl: function (i) {
        if (i < 0) { ring.setAttribute("cx", -99); return; }
        ring.setAttribute("cx", items[i]._x); ring.setAttribute("cy", items[i]._y); ring.setAttribute("r", items[i]._r + 3);
      },
    });
  });
  function touchy() { return w.matchMedia && w.matchMedia("(hover: none)").matches; }

  /* ---------- 3. calendar: one cell per day, colored by the average outlook score */
  var calendar = chart(function (el, o, W) {
    var days = o.days || [], mob = W < 560;
    if (!days.length) return;
    var bins = o.bins || [-25, -12, -4, 4, 12, 25];
    var dow0 = (new Date(days[0].t).getUTCDay() + 6) % 7, nW = Math.ceil((dow0 + days.length) / 7), ml = 30;
    var per = Math.max(8, Math.floor((W - ml) / (mob ? 13 : 11))), bands = Math.ceil(nW / per);
    per = Math.ceil(nW / bands);
    var cs = Math.min(22, Math.floor((W - ml) / per)), cell = cs - 2, bh = 16 + 7 * cs + 10, Ht = bands * bh;
    var svg = svgFor(el, W, Ht, o.label), g = S("g", null, svg), pts = [];
    for (var b = 0; b < bands; b++) [0, 2, 4].forEach(function (r) { T(g, 0, b * bh + 16 + r * cs + cell - 1, ["Mon", "", "Wed", "", "Fri"][r], { class: "viz-tick" }); });
    var ring = S("rect", { class: "viz-cellring", width: cell + 2, height: cell + 2, rx: 3, x: -99, y: -99 }, g);
    days.forEach(function (d, i) {
      var kk = dow0 + i, wk = Math.floor(kk / 7), dw = kk % 7, band = Math.floor(wk / per), col = wk % per;
      var x = ml + col * cs, y = band * bh + 16 + dw * cs, n = d.g + d.b, avg = n ? d.s / n : null, bin = 0;
      if (avg != null) { while (bin < bins.length && avg > bins[bin]) bin++; }
      S("rect", { x: x, y: y, width: cell, height: cell, rx: 2, class: n ? "viz-cal c" + bin : "viz-cal c-e" }, g);
      if (d.d.slice(8) === "01" || (i === 0 && +d.d.slice(8) < 20)) T(g, x, band * bh + 11, MON[+d.d.slice(5, 7) - 1], { class: "viz-tick" });
      d._x = x; d._y = y;
      pts.push({
        x: x + cell / 2, y: y + cell / 2, href: n && o.href ? o.href(d.d) : null, tip: {
          title: fd(d.t, "wd"),
          rows: n ? [[GOOD, num(d.g, 0), "Good AI", "rect"], [BAD, num(d.b, 0), "Bad AI", "rect"], [null, signed(avg), "average outlook score"]] : [[null, "0", "stories collected"]],
          foot: n ? (touchy() ? "Tap again to see that day" : "Click to see that day's stories") : "",
        },
      });
    });
    g.appendChild(ring);
    interact(svg, pts, {
      mode: "xy", W: W, radius: cs, step: 7, hl: function (i) {
        if (i < 0) { ring.setAttribute("x", -99); return; }
        ring.setAttribute("x", days[i]._x - 1); ring.setAttribute("y", days[i]._y - 1);
      },
    });
  });

  /* ---------- 4. metric: points (models) + series on log/linear y, fitted trend, dashed extrapolation */
  var clipN = 0;
  var metric = chart(function (el, m, W) {
    var log = m.scale === "log", mob = W < 560, today = m._today ? pd(m._today) : Date.now();
    function prep(arr) {
      return (arr || []).map(function (p) { return { t: pd(p.d), v: +p.v, p: p }; })
        .filter(function (q) { return !isNaN(q.t) && isFinite(q.v) && (!log || q.v > 0); }).sort(function (a, b) { return a.t - b.t; });
    }
    var P = prep(m.points), hasF = P.some(function (q) { return q.p.frontier; });
    var hide = m._hide || (m._hide = {});
    var SER = (m.series || []).map(function (s, i) { return { key: s.key || s.name, name: s.name || s.key, c: "var(--viz-s" + (i % 8 + 1) + ")", P: prep(s.points) }; })
      .filter(function (s) { return s.P.length && (!m._only || s.key === m._only); });
    var all = P.concat.apply(P, SER.map(function (s) { return s.P; }));
    if (!all.length) { H("p", "viz-empty", el, "No data points yet."); return; }
    var mul = m.format === "pct" && max(all, function (q) { return Math.abs(q.v); }) <= 1.5 ? 100 : 1;
    var F = function (v, s) { return fmt(m.format, v * mul, s); };
    var lastT = max(all, function (q) { return q.t; }), dlo = min(all, function (q) { return q.v; }), dhi = max(all, function (q) { return q.v; });
    var tr = null, MS = [];
    if (m.trend && m.trend.line && m.trend.line.length >= 2) {
      tr = m.trend.line.map(function (q) { return { t: pd(q[0]), v: +q[1] }; }).filter(function (q) { return !isNaN(q.t) && (!log || q.v > 0); });
      if (tr.length < 2) tr = null;
    }
    if (m._milestones !== false) MS = (m.milestones || []).filter(function (x) { return x.eta && +x.v > 0; }).map(function (x) { return { t: pd(x.eta), v: +x.v, x: x }; }).filter(function (x) { return !isNaN(x.t); });
    var REF = tr ? [] : MS; if (!tr) MS = [];   /* without a trend a milestone is a reference level, not an "if the trend holds" date */
    if (tr && log && m.trend.per_year > 0 && MS.length) {
      var tE = max(MS, function (x) { return x.t; }), L = tr[tr.length - 1];
      if (tE > L.t) tr.push({ t: tE, v: L.v * Math.pow(m.trend.per_year, (tE - L.t) / YEAR) });
    }
    /* the y range follows the data and milestones; an extrapolated trend may add at most 2 decades (it is clipped beyond) */
    var tv = tr ? tr.map(function (q) { return log ? clamp(q.v, dlo / 100, dhi * 100) : q.v; }) : [];
    var ts = all.map(function (q) { return q.t; }).concat(tr ? tr.map(function (q) { return q.t; }) : [], MS.map(function (q) { return q.t; }));
    var vs = all.map(function (q) { return q.v; }).concat(tv, MS.concat(REF).map(function (q) { return q.v; }));
    var t0 = Math.min(min(ts), m._x0 ? pd(m._x0) : Infinity), t1 = max(ts), pad = (t1 - t0 || YEAR) * 0.03; t0 -= pad; t1 += pad;
    var lo = min(vs), hi = max(vs), yt;
    if (log) {
      lo = Math.pow(10, Math.floor(Math.log10(lo) + 1e-9)); hi = Math.pow(10, Math.ceil(Math.log10(hi) - 1e-9)); if (hi <= lo) hi = lo * 10;
      yt = logTicks(lo, hi, mob ? 4 : 6);
      if (m.format === "hours") {
        yt = [1 / 3600, 10 / 3600, 1 / 60, 10 / 60, 1, 10, 100, 1000, 1e4, 1e5].filter(function (v) { return v >= lo * 0.999 && v <= hi * 1.001; });
        while (yt.length > (mob ? 5 : 7)) yt = yt.filter(function (v, i) { return i % 2 === 0; });
      }
    } else if (m.format === "pct" && mul === 1 && hi <= 100) { yt = [0, 20, 40, 60, 80, 100]; lo = 0; hi = 100; }
    else { yt = nice(lo, hi, mob ? 4 : 5); lo = yt[0]; hi = yt[yt.length - 1]; }
    var rising = !tr || tr[tr.length - 1].v >= tr[0].v;
    var VIS = SER.filter(function (s) { return !hide[s.key]; });
    var ends = !mob && SER.length && SER.length <= 4 && SER.every(function (s) { return s.name.length <= 16; });
    /* legend (inside el, so a redraw replaces it) */
    var items = SER.map(function (s) { return { label: s.name, color: s.c, kind: "line" }; });
    if (P.length) items = items.concat(hasF ? [{ label: "Frontier", color: "var(--viz-accent)", kind: "dot" }, { label: "Others", color: "var(--viz-muted)", kind: "dot" }] : SER.length ? [{ label: "Points", color: "var(--viz-accent)", kind: "dot" }] : []);
    var ext = tr && tr[tr.length - 1].t > Math.min(lastT, today) + DAY;
    if (tr) items.push({ label: ext ? "Fitted trend" : "Fitted trend (fit period only)", color: "var(--viz-ink2)", kind: "line" });
    if (ext) items.push({ label: "Extrapolation", color: "transparent", kind: "dash" });
    REF.forEach(function (x) { items.push({ label: x.x.label, color: "transparent", kind: "hdot" }); });
    if (MS.length) items.push({ label: "Milestone, if the trend holds", color: "transparent", kind: "ms" });
    if (m._legend !== false) {
      var ul = H("ul", "viz-legend" + (m._toggle ? " viz-legend-toggle" : ""), el);
      items.forEach(function (it, i) {
        var s = m._toggle && SER[i], li = H("li", null, ul), hold = s ? H("button", null, li) : li, k = H("i", "viz-key viz-key-" + it.kind, hold);
        k.style.background = it.color; H("span", null, hold, it.label);
        if (s) {
          hold.type = "button"; hold.setAttribute("aria-pressed", hide[s.key] ? "false" : "true");
          hold.setAttribute("aria-label", (hide[s.key] ? "Show " : "Hide ") + s.name);
          hold.addEventListener("click", function () {
            if (!hide[s.key] && VIS.length < 2) return;
            hide[s.key] = !hide[s.key]; var f = s.key; el._m.redraw();
            var b = el.querySelectorAll(".viz-legend-toggle button")[i]; if (b && f) b.focus();
          });
        }
      });
    }
    if (m.axis_label && m._atitle !== false) H("p", "viz-atitle", el, m.axis_label);
    var labW = Math.min(mob ? 58 : 80, 10 + max(yt, function (v) { return F(v, true).length; }) * 6.6);
    var ml = labW, mr = ends ? 120 : 14, mt = 10, mb = 28, ph = m._ph || (mob ? 220 : 300), Ht = mt + ph + mb;
    var x0 = ml, x1 = W - mr, xs = scale(t0, t1, x0, x1), ys = scale(lo, hi, mt + ph, mt, log);
    var svg = svgFor(el, W, Ht, m._label || m.title), g = S("g", null, svg), cid = "viz-clip-" + (++clipN);
    S("rect", { x: x0, y: mt, width: x1 - x0, height: ph }, S("clipPath", { id: cid }, S("defs", null, svg)));
    if (today < t1) {
      var xf = Math.max(x0, xs(today));
      S("rect", { x: xf, y: mt, width: x1 - xf, height: ph, class: "viz-future" }, g);
      if (x1 - xf > 80) T(g, x1 - 4, rising ? mt + ph - 6 : mt + 13, "After today: extrapolation", { class: "viz-tick", "text-anchor": "end" });
    }
    yt.forEach(function (v) { grid(g, x0, x1, ys(v), "viz-grid"); T(g, x0 - 6, ys(v) + 4, F(v, true), { class: "viz-tick", "text-anchor": "end" }); });
    grid(g, x0, x1, mt + ph, "viz-base");
    var cg = S("g", { "clip-path": "url(#" + cid + ")" }, g);
    if (tr) {
      var cut = Math.min(lastT, today), solid = [], dash = [];
      for (var i = 0; i < tr.length - 1; i++) {
        var a = tr[i], b = tr[i + 1];
        if (b.t <= cut) solid.push([a, b]);
        else if (a.t >= cut) dash.push([a, b]);
        else {
          var f = (cut - a.t) / (b.t - a.t), mv = log ? Math.pow(10, Math.log10(a.v) + f * (Math.log10(b.v) - Math.log10(a.v))) : a.v + f * (b.v - a.v), c = { t: cut, v: mv };
          solid.push([a, c]); dash.push([c, b]);
        }
      }
      solid.forEach(function (s) { S("path", { d: linePath(s, xs, ys), class: "viz-trend" }, cg); });
      dash.forEach(function (s) { S("path", { d: linePath(s, xs, ys), class: "viz-trend viz-dash" }, cg); });
    }
    REF.forEach(function (x) {
      var y = ys(x.v); S("line", { x1: x0, x2: x1, y1: y, y2: y, class: "viz-refline" }, g);
      T(g, x0 + 4, y - 5, x.x.label, { class: "viz-tick viz-mslabel" });
    });
    var lastLab = -1e9;
    MS.slice().sort(function (a, b) { return ys(b.v) - ys(a.v); }).forEach(function (x) {
      var y = ys(x.v);
      S("line", { x1: x0, x2: x1, y1: y, y2: y, class: "viz-ms" }, g);
      if (lastLab - y >= 13) { T(g, x0 + 4, y - 4, x.x.label, { class: "viz-tick viz-mslabel" }); lastLab = y; }
      else if (lastLab < -1e8) { T(g, x0 + 4, y - 4, x.x.label, { class: "viz-tick viz-mslabel" }); lastLab = y; }
      S("circle", { cx: xs(x.t), cy: y, r: 4.5, class: "viz-msdot" }, g);
    });
    var pts = [];
    P.forEach(function (q) { if (hasF && !q.p.frontier) S("circle", { cx: xs(q.t), cy: ys(q.v), r: 3, class: "viz-dot-muted" }, g); });
    var FR = hasF ? P.filter(function (q) { return q.p.frontier; }) : P;
    var mono = 0;
    for (var k2 = 1; k2 < FR.length; k2++) if ((FR[k2].v >= FR[k2 - 1].v) === rising) mono++;
    if (hasF && FR.length > 1 && FR.length <= 40 && mono >= 0.8 * (FR.length - 1)) S("path", { d: linePath(FR, xs, ys), class: "viz-line-accent" }, g);
    FR.forEach(function (q) { S("circle", { cx: xs(q.t), cy: ys(q.v), r: 4, class: "viz-dot-accent" }, g); });
    P.forEach(function (q) {
      var p = q.p, org = p.org && p.org.length > 60 ? p.org.slice(0, 58) + "…" : p.org;
      pts.push({ x: xs(q.t), y: ys(q.v), t: q.t, tip: { title: p.label || m.title, rows: [[hasF && !p.frontier ? "var(--viz-muted)" : "var(--viz-accent)", F(q.v), org || "", "dot"]], foot: fsrc(p.d) + (hasF && p.frontier ? " · frontier" : "") } });
    });
    var endL = [];
    VIS.forEach(function (s) {
      var LP = s.P;
      if (m._step && s.P.every(function (q, j) { return !j || q.v >= s.P[j - 1].v; })) { /* records only: each holds until the next (step), drawn on to today */
        LP = []; s.P.forEach(function (q, j) { if (j) LP.push({ t: q.t, v: s.P[j - 1].v }); LP.push(q); });
        LP.push({ t: Math.max(lastT, Math.min(today, t1)), v: s.P[s.P.length - 1].v });
      }
      S("path", { d: linePath(LP, xs, ys), class: "viz-sline", style: "stroke:" + s.c }, g);
      s.P.forEach(function (q) {
        S("circle", { cx: xs(q.t), cy: ys(q.v), r: 2.6, class: "viz-sdot", style: "fill:" + s.c }, g);
        pts.push({ x: xs(q.t), y: ys(q.v), t: q.t, tip: { title: q.p.label || s.name, rows: [[s.c, F(q.v), s.name, "line"]], foot: fsrc(q.p.d) + (q.p.org ? " · " + q.p.org : "") } });
      });
      var e = s.P[s.P.length - 1];
      S("circle", { cx: xs(e.t), cy: ys(e.v), r: 4, class: "viz-enddot", style: "fill:" + s.c }, g);
      endL.push({ y: ys(e.v), name: s.name });
    });
    if (ends) {
      endL.sort(function (a, b) { return a.y - b.y; });
      if (endL.every(function (e, i) { return !i || e.y - endL[i - 1].y >= 13; })) endL.forEach(function (e) { T(g, x1 + 8, e.y + 4, e.name, { class: "viz-dlabel" }); });
    }
    if (!SER.length && FR.length && !(mob && MS.length) && m._dlabel !== false) {
      var hl = m.headline && m.headline.latest, top = null;
      if (hl) P.forEach(function (q) { if (q.p.label === hl.label && (!hl.d || String(q.p.d) === String(hl.d))) top = q; });
      top = top || FR.reduce(function (a, b) { return (rising ? b.v >= a.v : b.v <= a.v) ? b : a; });
      var same = P.every(function (q) { return q.p.label === P[0].p.label; });
      var nm = same ? fsrc(top.p.d) : top.p.label || "", tx = xs(top.t), right = tx > W * 0.55;
      var lbl = (nm ? (nm.length > 24 ? nm.slice(0, 23).replace(/[\s(\-–·,]+\S*$/, "") + "…" : nm) + " · " : "") + F(top.v);
      T(g, right ? tx - 9 : tx + 9, ys(top.v) + (rising ? -9 : 16), lbl, { class: "viz-dlabel", "text-anchor": right ? "end" : "start" });
    }
    MS.forEach(function (x) {
      pts.push({ x: xs(x.t), y: ys(x.v), t: x.t, tip: { title: x.x.label, rows: [["var(--viz-ink2)", fd(x.t, "m"), "if the trend holds", "dot"]], text: x.x.note || "", foot: "Extrapolation, not a prediction" } });
    });
    pts.sort(function (a, b) { return a.t - b.t; });
    var ring = S("circle", { r: 0, cx: -99, cy: -99, class: "viz-ring" }, g);
    xAxis(g, timeTicks(t0, t1, mob ? 4 : 7), xs, Ht - mb + 2, x0, x1);
    interact(svg, pts, {
      mode: "xy", W: W, radius: 26, hl: function (i) {
        if (i < 0) { ring.setAttribute("cx", -99); return; }
        ring.setAttribute("cx", pts[i].x); ring.setAttribute("cy", pts[i].y); ring.setAttribute("r", 7);
      },
    });
  });

  /* ---------- 5. sparkline (values may contain null gaps) */
  function spark(el, vals, o) {
    o = o || {};
    var W = o.w || 120, Hh = o.h || 28, ok = vals.filter(function (v) { return v != null; });
    if (ok.length < 2) return;
    var lo = o.min != null ? o.min : min(ok), hi = o.max != null ? o.max : max(ok), xs = scale(0, vals.length - 1, 2, W - 4), ys = scale(lo, hi === lo ? lo + 1 : hi, Hh - 3, 3);
    var svg = S("svg", { class: "viz-spark", width: W, height: Hh, viewBox: "0 0 " + W + " " + Hh, "aria-hidden": "true" }, el);
    S("path", { d: linePath(vals.map(function (v, i) { return { t: i, v: v }; }), xs, ys), class: "viz-spark-line" }, svg);
    var li = vals.length - 1; while (li > 0 && vals[li] == null) li--;
    S("circle", { cx: xs(li), cy: ys(vals[li]), r: 2.5, class: "viz-spark-dot" }, svg);
    return svg;
  }

  /* ---------- lazy metric charts: <div data-metric="/data/metrics/x.json" data-opts='{"ph":200}'> */
  function autoload(root, today) {
    function load(box) {
      if (box._loading) return; box._loading = 1;
      var o = {}; try { o = JSON.parse(box.getAttribute("data-opts") || "{}"); } catch (e) { }
      fetch(box.getAttribute("data-metric")).then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); }).then(function (m) {
        m._today = today; m._label = box.getAttribute("data-label");
        Object.keys(o).forEach(function (k) { m["_" + k] = o[k]; });
        metric(box, m);
      }).catch(function () { box.textContent = ""; H("p", "viz-empty", box, "The chart could not load. The data table has every number."); });
    }
    var boxes = (root || doc).querySelectorAll("[data-metric]");
    if ("IntersectionObserver" in w) {
      var io = new IntersectionObserver(function (es) { es.forEach(function (e) { if (e.isIntersecting) { io.unobserve(e.target); load(e.target); } }); }, { rootMargin: "700px 0px" });
      boxes.forEach(function (b) { io.observe(b); });
    } else boxes.forEach(load);
  }

  /* ---------- 6. tooltips for server-rendered marks: data-tip='{"title":..,"rows":[[color,value,label]]}' or plain text */
  function tips(root) {
    (root || doc).querySelectorAll("[data-tip]").forEach(function (e) {
      if (e._tip) return; e._tip = 1;
      var c; try { c = JSON.parse(e.getAttribute("data-tip")); } catch (x) { c = { title: e.getAttribute("data-tip") }; }
      function at(ev) { var r = e.getBoundingClientRect(); showTip(c, ev && ev.clientX != null ? ev.clientX : r.left + r.width / 2, ev && ev.clientY != null ? ev.clientY : r.top); }
      e.addEventListener("pointermove", function (ev) { if (ev.pointerType === "mouse") at(ev); });
      e.addEventListener("pointerleave", hideTip);
      e.addEventListener("focus", function () { at(); });
      e.addEventListener("blur", hideTip);
    });
  }

  /* ---------- 7. data tables + legends */
  function table(details, head, rows) {
    if (!details) return;
    var tb = details.querySelector("table") || H("table", "viz-table", H("div", "viz-table-wrap", details));
    tb.textContent = "";
    var tr = H("tr", null, H("thead", null, tb));
    head.forEach(function (h, i) { var th = H("th", i ? "num" : null, tr, h); th.scope = "col"; });
    var body = H("tbody", null, tb);
    rows.forEach(function (r) {
      var row = H("tr", null, body);
      r.forEach(function (c, i) {
        var link = c && typeof c === "object", e = H(i ? "td" : "th", i && !link ? "num" : null, row, link ? null : c == null ? "–" : String(c));
        if (link) { var a = H("a", null, e, c.text); if (/^(\/|https?:)/.test(c.href || "")) a.href = c.href; }
        if (!i) e.scope = "row";
      });
    });
  }
  function legend(el, items) {
    var ul = H("ul", "viz-legend", null);
    items.forEach(function (it) { var li = H("li", null, ul), k = H("i", "viz-key viz-key-" + (it.kind || "rect"), li); k.style.background = it.color; H("span", null, li, it.label); });
    el.parentNode.insertBefore(ul, el);
    return ul;
  }

  w.AIFC = {
    trend: trend, swarm: swarm, calendar: calendar, metric: metric, spark: spark, tips: tips, table: table, legend: legend, autoload: autoload,
    fmt: fmt, fd: fd, pd: pd, num: num, signed: signed, DAY: DAY, hideTip: hideTip,
  };
})(window);
