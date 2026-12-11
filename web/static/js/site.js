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
