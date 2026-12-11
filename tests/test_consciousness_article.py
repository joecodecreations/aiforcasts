"""One-idea articles under /consciousness/ (content/essays/<slug>.yaml, built by web/pages_consciousness.py)."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("pages_consciousness_t", ROOT / "web" / "pages_consciousness.py")
PC = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(PC)


def _essay():
    return PC.load_content()


def test_every_article_loads_with_known_figures_and_sources():
    essay = _essay()
    for slug in PC.ARTICLES:
        a = PC.load_content(PC.CONTENT.with_name(f"{slug}.yaml"))
        for key in ("title", "dek", "description", "intro", "sections", "conclusion"):
            assert a.get(key), (slug, key)
        ids = [s["id"] for s in a["sections"]]
        assert len(ids) == len(set(ids)), slug
        for s in a["sections"]:
            assert s.get("title") and s.get("body"), (slug, s.get("id"))
            if s.get("figure"):
                assert s["figure"] in PC.ARTICLE_FIGS and s["figure"] in essay["figures"], (slug, s["figure"])
            for k in s.get("sources") or []:
                assert k in essay["sources"], (slug, k)
        assert all(f.get("q") and f.get("a") for f in a.get("faq") or []), slug


def test_article_stays_a_hedged_hypothesis():
    """Joey's rule for the theory: never present it as settled science."""
    for slug in PC.ARTICLES:
        text = PC.CONTENT.with_name(f"{slug}.yaml").read_text(encoding="utf-8").lower()
        for phrase in ("scientists have proven", "it is proven", "science proves", "ai is conscious", "will definitely"):
            assert phrase not in text, (slug, phrase)
        assert "might" in text or "could" in text or "may" in text, slug


def test_shared_figure_macros_are_imported_by_both_pages():
    for name in ("consciousness.html", "consciousness_article.html"):
        t = (ROOT / "web" / "templates" / name).read_text(encoding="utf-8")
        assert '{% from "_cx_figs.html" import' in t, name
        assert "{% macro fig_" not in t, name
