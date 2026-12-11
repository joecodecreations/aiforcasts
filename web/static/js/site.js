// AIForcasts: image fallbacks, source analytics, latest-story filters and search.
(function () {
  "use strict";

  function markBroken(img) {
    var box = img.closest(".thumb, .story-figure");
    if (box) box.classList.add("is-broken");
  }
  document.querySelectorAll("img[data-fallback]").forEach(function (img) {
    if (img.complete && img.naturalWidth < 80) markBroken(img);
    img.addEventListener("error", function () { markBroken(img); }, { once: true });
    img.addEventListener("load", function () {
      if (img.naturalWidth < 80) markBroken(img);
    }, { once: true });
  });

  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest("a[data-source]");
    if (a && typeof window.gtag === "function") {
      window.gtag("event", "source_click", { source_domain: a.getAttribute("data-source"), link_url: a.href });
    }
  });

  // Outlook links navigate normally. An old preference must not silently hide news.
  document.documentElement.removeAttribute("data-pick");
  try { localStorage.removeItem("aif-side"); } catch (e) {}
  var oldNote = document.querySelector(".pick-note");
  if (oldNote) oldNote.hidden = true;

  // These filters affect only the latest-news list and reset on each visit.
  var stream = document.getElementById("latest-stream");
  if (stream) {
    var stories = stream.querySelectorAll("article[data-side]");
    var filters = document.querySelectorAll("[data-news-filter]");
    var count = document.getElementById("latest-count");
    var empty = document.getElementById("latest-empty");
    function filterLatest(side) {
      if (side !== "good" && side !== "bad") side = "all";
      var shown = 0;
      stories.forEach(function (story) {
        var visible = side === "all" || story.getAttribute("data-side") === side;
        story.hidden = !visible;
        story.style.display = visible ? "" : "none";
        if (visible) shown++;
      });
      filters.forEach(function (button) {
        button.setAttribute("aria-pressed", String(button.getAttribute("data-news-filter") === side));
      });
      var label = side === "all" ? "" : (side === "good" ? "Good AI " : "Bad AI ");
      if (count) count.textContent = shown + " " + label + (shown === 1 ? "story" : "stories");
      if (empty) {
        empty.hidden = shown !== 0;
        empty.textContent = "No " + label + "stories in this latest batch. Choose All stories or explore the archive.";
      }
    }
    filters.forEach(function (button) {
      button.addEventListener("click", function () {
        var side = button.getAttribute("data-news-filter");
        filterLatest(side);
        if (typeof window.gtag === "function") window.gtag("event", "filter_latest", { side: side });
      });
    });
    filterLatest("all");
  }

  var list = document.getElementById("search-results");
  if (!list) return;
  var input = document.getElementById("q");
  var status = document.getElementById("search-status");
  if (!input || !status) return;
  var form = input.closest("form");
  var base = list.getAttribute("data-base") || "";
  var data = null;
  var phase = "idle";
  var timer;
  var limit = 80;
  var retry = document.getElementById("search-retry");
  if (!retry) {
    retry = document.createElement("button");
    retry.id = "search-retry";
    retry.type = "button";
    retry.className = "btn search-retry";
    retry.textContent = "Try again";
    retry.hidden = true;
    status.insertAdjacentElement("afterend", retry);
  }
  retry.style.display = "none";
  input.value = new URLSearchParams(location.search).get("q") || "";

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function highlight(value, terms) {
    var text = String(value == null ? "" : value);
    var patterns = terms.filter(function (term, index) {
      return term.length >= 2 && terms.indexOf(term) === index;
    }).sort(function (a, b) { return b.length - a.length; }).map(function (term) {
      return term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    });
    if (!patterns.length) return esc(text);
    var re = new RegExp(patterns.join("|"), "gi");
    var out = "", cursor = 0, match;
    // Match the original text once, then escape each fragment independently.
    while ((match = re.exec(text))) {
      out += esc(text.slice(cursor, match.index)) + "<mark>" + esc(match[0]) + "</mark>";
      cursor = match.index + match[0].length;
    }
    return out + esc(text.slice(cursor));
  }
  function rememberQuery() {
    var params = new URLSearchParams(location.search);
    var q = input.value.trim();
    if (q) params.set("q", q); else params.delete("q");
    var search = params.toString();
    history.replaceState(null, "", location.pathname + (search ? "?" + search : "") + location.hash);
  }
  function run() {
    if (!data) return;
    var q = input.value.trim();
    var terms = q.toLowerCase().split(/\s+/).filter(Boolean);
    if (!terms.length) {
      list.innerHTML = "";
      status.textContent = "Search " + data.length.toLocaleString() + (data.length === 1 ? " story" : " stories") + " by topic, company or keyword.";
      return;
    }
    var hits = [];
    data.forEach(function (d) {
      var title = d.t.toLowerCase();
      var hay = (d.t + " " + (d.s || "") + " " + (d.c || "") + " " + (d.g || "")).toLowerCase();
      var score = 0;
      var matches = terms.every(function (term) {
        if (hay.indexOf(term) < 0) return false;
        score += title.indexOf(term) >= 0 ? 3 : 1;
        return true;
      });
      if (matches) hits.push({ score: score, story: d });
    });
    hits.sort(function (a, b) {
      return b.score - a.score || String(b.story.d || "").localeCompare(String(a.story.d || ""));
    });
    var total = hits.length;
    status.textContent = total.toLocaleString() + (total === 1 ? " result" : " results") + " for “" + q + "”." +
      (total > limit ? " Showing the " + limit + " most relevant. Add another keyword to narrow your search." : "");
    if (!total) {
      list.innerHTML = '<li class="search-empty"><h2>No stories found</h2><p>Try a broader topic, a company name, or fewer keywords.</p></li>';
      return;
    }
    list.innerHTML = hits.slice(0, limit).map(function (hit) {
      var d = hit.story;
      return '<li><p class="meta"><span class="cat">' + esc(d.c) + '</span><time>' + esc(d.d) + '</time></p>' +
        '<h2><a href="' + esc(base + d.u) + '">' + highlight(d.t, terms) + '</a></h2><p>' + highlight(d.s, terms) + '</p></li>';
    }).join("");
  }
  function loadIndex() {
    if (phase === "loading") return;
    phase = "loading";
    retry.hidden = true;
    retry.style.display = "none";
    status.textContent = "Loading the story index… You can start typing.";
    list.setAttribute("aria-busy", "true");
    fetch(list.getAttribute("data-index")).then(function (response) {
      if (!response.ok) throw new Error("Index unavailable");
      return response.json();
    }).then(function (index) {
      if (!Array.isArray(index) || index.some(function (d) {
        return !d || typeof d.t !== "string" || typeof d.u !== "string" || !d.u.startsWith("/") || d.u.startsWith("//");
      })) throw new Error("Invalid index");
      data = index;
      phase = "ready";
      list.setAttribute("aria-busy", "false");
      run(); // Keep any query the reader entered while the download was running.
    }).catch(function () {
      phase = "error";
      list.setAttribute("aria-busy", "false");
      status.textContent = "We couldn’t load search. Check your connection and try again.";
      retry.hidden = false;
      retry.style.display = "";
    });
  }
  input.addEventListener("input", function () {
    clearTimeout(timer);
    rememberQuery();
    timer = setTimeout(run, 160);
  });
  if (form) form.addEventListener("submit", function (event) {
    event.preventDefault();
    clearTimeout(timer);
    rememberQuery();
    if (phase === "error") loadIndex(); else run();
  });
  retry.addEventListener("click", loadIndex);
  window.addEventListener("popstate", function () {
    input.value = new URLSearchParams(location.search).get("q") || "";
    clearTimeout(timer);
    run();
  });
  loadIndex();
})();
