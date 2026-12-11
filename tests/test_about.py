"""Who I am page (web/pages_about.py + content/about/joey-sanchez.yaml)."""
import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("pages_about", ROOT / "web" / "pages_about.py")
PA = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(PA)

# Joey's rule: name accomplishments, never products, and don't link his personal site.
BANNED = ["AIVitar", "NAUVI", "Nameless Interactions", "Agentic Flowcharts", "Smartest Man", "Meeting Genius",
          "QuantSwarms", "Quant Swarms", "Custody Commander", "CourtBriefly", "Firmbinder", "Valux", "Civic Watch",
          "Mecca Gecko", "ECHO Brawlers", "PlanIt", "joey-sanchez.com", "codecreations"]


def test_content_loads_and_has_every_section():
    c = PA.load_content(ROOT)
    assert c["name"] == "Joey Sanchez"
    firsts = c["firsts"]["items"]
    assert len(firsts) >= 7 and all(f["badge"] and f["title"] and f["text"] for f in firsts)
    assert c["fidelity"]["paragraphs"] and c["why"]["cards"]


def test_no_product_names_or_personal_site():
    text = (ROOT / PA.SRC).read_text(encoding="utf-8") + (ROOT / "web/templates/about_joey.html").read_text()
    for word in BANNED:
        assert not re.search(re.escape(word), text, re.I), word


def test_photos_exist():
    for webp, jpg, _w, _h in PA.PHOTOS.values():
        for rel in (webp, jpg):
            assert (ROOT / "web" / rel.lstrip("/")).stat().st_size > 5_000, rel
    assert (ROOT / "web/static/img/og-joey.jpg").exists()
