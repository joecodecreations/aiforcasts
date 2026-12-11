"""/about/joey-sanchez/ — the "Who I am" page. Prose lives in content/about/joey-sanchez.yaml."""
from datetime import date
from pathlib import Path

import yaml

PATH = "/about/joey-sanchez/"
SRC = Path("content") / "about" / "joey-sanchez.yaml"
PHOTOS = {
    "headshot": ("/static/img/joey/headshot.webp", "/static/img/joey/headshot.jpg", 795, 653),
    "stage": ("/static/img/joey/stage-fidelity.webp", "/static/img/joey/stage-fidelity.jpg", 1170, 654),
}


def load_content(root) -> dict:
    data = yaml.safe_load((Path(root) / SRC).read_text(encoding="utf-8")) or {}
    for key in ("name", "title", "description", "hero", "fidelity", "firsts", "range", "why"):
        if not data.get(key):
            raise ValueError(f"{SRC}: missing {key!r}")
    return data


def build(ctx) -> None:
    c = load_content(ctx.root)
    for webp, jpg, *_ in PHOTOS.values():
        for rel in (webp, jpg):
            if not (Path(ctx.web) / rel.lstrip("/")).exists():
                raise FileNotFoundError(f"about page photo missing: {rel}")
    updated = c.get("updated") or ctx.build_time.date()
    upd = updated if isinstance(updated, date) else date.fromisoformat(str(updated))
    page_url = ctx.abs_url(ctx.u(PATH))
    desc = " ".join(str(c["description"]).split())
    person = {
        "@type": "Person", "@id": page_url + "#person", "name": c["name"], "alternateName": c.get("alternate_name"),
        "jobTitle": c.get("role"), "description": desc, "url": page_url,
        "image": ctx.abs_url(ctx.u(PHOTOS["headshot"][1])),
        "knowsAbout": ["Artificial intelligence", "AI forecasting", "Agentic AI", "Conversational AI",
                       "Software engineering", "Automation"],
    }
    profile = {"@type": "ProfilePage", "@id": page_url + "#page", "url": page_url, "name": c["title"],
               "description": desc, "dateModified": upd.isoformat(), "mainEntity": {"@id": page_url + "#person"},
               "isPartOf": {"@id": f"{ctx.site_url}/#org"}}
    jsonld = ctx.ld(ctx.org_ld(), profile, person,
                    ctx.breadcrumbs_ld([("Home", "/"), ("About", "/about/"), ("Who I am", PATH)]))
    ctx.render("about_joey.html", PATH, title=c["title"], description=desc, og_type="profile",
               og_image=ctx.abs_url(ctx.u("/static/img/og-joey.jpg")), jsonld=jsonld, c=c, photos=PHOTOS,
               upd=upd, ab_css_v=ctx.asset_hash(Path(ctx.web) / "static/css/about.css"))
    ctx.sitemap.append((PATH, ctx.build_time, "monthly"))
    ctx.llms.append(f"- [Who I am: {c['name']}]({page_url}): {desc}")
