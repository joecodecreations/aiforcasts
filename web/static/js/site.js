// AIForcasts: image fallbacks, outbound-source analytics and the static search page.
(function () {
  "use strict";

  // Publisher images are hot-linked; if one fails, show the category-colored fallback.
  function markBroken(img) {
    var box = img.closest(".thumb, .story-figure");
    if (box) box.classList.add("is-broken");
  }
  document.querySelectorAll("img[data-fallback]").forEach(function (img) {
    if (img.complete && img.naturalWidth === 0) markBroken(img);
    img.addEventListener("error", function () { markBroken(img); }, { once: true });
    img.addEventListener("load", function () {
      // Tiny tracking pixels / logos aren't real photos.
      if (img.naturalWidth > 0 && img.naturalWidth < 80) markBroken(img);
    }, { once: true });
  });

  // GA4 event for clicks through to the original reporting.
  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest("a[data-source]");
    if (a && typeof window.gtag === "function") {
      window.gtag("event", "source_click", { source_domain: a.getAttribute("data-source"), link_url: a.href });
    }
  });

  // Good AI / Bad AI: the header switch remembers a side; list pages then show only that side.
  var KEY = "aif-side";
  var root = document.documentElement;
  var sidePage = document.body.getAttribute("data-side-page");
  function getPick() { return root.getAttribute("data-pick"); }
  function setPick(p) {
    try { if (p === "good" || p === "bad") localStorage.setItem(KEY, p); else localStorage.removeItem(KEY); } catch (e) {}
    if (p === "good" || p === "bad") root.setAttribute("data-pick", p); else root.removeAttribute("data-pick");
    updateNote();
  }
  function updateNote() {
    var note = document.querySelector(".pick-note");
    if (!note) return;
    var p = getPick();
    var items = document.querySelectorAll("main [data-side]");
    if (!p || sidePage || !items.length) { note.hidden = true; return; }
    var shown = 0;
    items.forEach(function (el) { if (el.getAttribute("data-side") === p) shown++; });
    var label = p === "good" ? "Good AI" : "Bad AI";
    note.querySelector(".pick-note-txt").textContent =
      "Showing " + label + " stories only (" + shown + " of " + items.length + " on this page).";
    note.hidden = false;
  }
  if (sidePage) { try { localStorage.setItem(KEY, sidePage); } catch (e) {} root.setAttribute("data-pick", sidePage); }
  document.addEventListener("click", function (e) {
    var el = e.target.closest && e.target.closest("[data-pick]");
    if (!el) return;
    var p = el.getAttribute("data-pick");
    if (el.tagName === "BUTTON" || (p === "all" && !sidePage && location.pathname !== el.pathname)) {
      // "Show all" keeps you on this page.
      if (el.tagName === "BUTTON") { setPick("all"); return; }
    }
    setPick(p);
    if (typeof window.gtag === "function") window.gtag("event", "pick_side", { side: p });
    // On a category page, jump to that field's page for the side.
    var m = location.pathname.match(/\/category\/([a-z0-9-]+)\//);
    if (m && (p === "good" || p === "bad") && el.tagName === "A") {
      e.preventDefault();
      location.href = el.getAttribute("href") + m[1] + "/";
    }
  });
  updateNote();

  // Search page.
  var list = document.getElementById("search-results");
  if (!list) return;
  var input = document.getElementById("q");
  var status = document.getElementById("search-status");
  var base = list.getAttribute("data-base") || "";
  var params = new URLSearchParams(location.search);
  var data = null;

  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function highlight(text, terms) {
    var out = esc(text);
    terms.forEach(function (t) {
      if (t.length < 2) return;
      var re = new RegExp("(" + t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + ")", "ig");
      out = out.replace(re, "<mark>$1</mark>");
    });
    return out;
  }
  function run(q) {
    var terms = q.toLowerCase().split(/\s+/).filter(Boolean);
    if (!terms.length) { list.innerHTML = ""; status.textContent = data.length + " stories indexed."; return; }
    var hits = [];
    for (var i = 0; i < data.length; i++) {
      var d = data[i];
      var hay = (d.t + " " + d.s + " " + d.c + " " + (d.g || "")).toLowerCase();
      var ok = true, score = 0;
      for (var j = 0; j < terms.length; j++) {
        var at = hay.indexOf(terms[j]);
        if (at < 0) { ok = false; break; }
        score += d.t.toLowerCase().indexOf(terms[j]) >= 0 ? 3 : 1;
      }
      if (ok) hits.push([score, d]);
    }
    hits.sort(function (a, b) { return b[0] - a[0] || (a[1].d < b[1].d ? 1 : -1); });
    status.textContent = hits.length + (hits.length === 1 ? " result" : " results") + " for “" + q + "”";
    list.innerHTML = hits.slice(0, 80).map(function (h) {
      var d = h[1];
      return '<li><p class="meta"><span class="cat">' + esc(d.c) + "</span><span>" + esc(d.d) + "</span></p>" +
        '<h2><a href="' + base + esc(d.u) + '">' + highlight(d.t, terms) + "</a></h2><p>" + highlight(d.s, terms) + "</p></li>";
    }).join("");
  }
  fetch(list.getAttribute("data-index")).then(function (r) { return r.json(); }).then(function (j) {
    data = j;
    var q = params.get("q") || "";
    input.value = q;
    run(q);
    input.addEventListener("input", function () {
      var v = input.value.trim();
      history.replaceState(null, "", v ? "?q=" + encodeURIComponent(v) : location.pathname);
      run(v);
    });
  });
})();
