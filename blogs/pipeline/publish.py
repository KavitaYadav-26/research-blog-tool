"""Build the publish package for an approved blog: web page, SEO file, image credits, pictures.

Used by the review page (Publish button) and by manage.py publish_job.
"""
import html
import json
import re
import io
import shutil
import zipfile

import markdown
from django.conf import settings
from django.utils import timezone

from blogs.models import ImageAsset

try:
    import nh3
except ImportError:  # the page is still safe: raw HTML in the text is escaped instead
    nh3 = None

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="{description}">
{canonical}<meta property="og:type" content="article">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{description}">
{og_image}<meta name="twitter:card" content="summary_large_image">
<script type="application/ld+json">{jsonld}</script>
<style>
body{{font-family:Georgia,serif;line-height:1.7;max-width:720px;margin:0 auto;padding:1.5rem;color:#222}}
h1,h2{{font-family:system-ui,sans-serif;line-height:1.25}}
img{{max-width:100%;height:auto;border-radius:6px}}
figure{{margin:1.5rem 0}}
figcaption{{font-size:.85rem;color:#666}}
.meta{{color:#666;font-size:.9rem}}
</style>
</head>
<body>
<article>
<h1>{title}</h1>
<p class="meta">{reading} min read</p>
{hero}{body}
</article>
</body>
</html>
"""


def _figure(img):
    credit = "AI-generated illustration"
    return (f'<figure><img src="images/{html.escape(img["file"])}" alt="{html.escape(img["caption"])}" loading="lazy">'
            f'<figcaption>{credit}</figcaption></figure>\n')


def _insert_after_heading(body_html, heading, figure):
    for m in re.finditer(r"<h2[^>]*>(.*?)</h2>", body_html, re.S):
        text = html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
        if text == heading.strip():
            return body_html[:m.end()] + "\n" + figure + body_html[m.end():], True
    return body_html, False




class PublishError(Exception):
    """The package could not be built; the message is safe to show."""


def package_dir(blog):
    return settings.BASE_DIR / "published" / (blog.slug or f"job-{blog.job_id}")


def build_package(job, blog, site_url=None, author=None):
    """Write published/<slug>/ and return a summary dict. Only APPROVED pictures are used."""
    site = (settings.SITE_URL if site_url is None else site_url).rstrip("/")
    author = settings.AUTHOR_NAME if author is None else author
    slug = blog.slug or f"job-{job.pk}"
    out_dir = package_dir(blog)
    (out_dir / "images").mkdir(parents=True, exist_ok=True)
    for old in (out_dir / "images").iterdir():  # a re-publish must not keep pictures that were removed
        if old.is_file():
            old.unlink()

    stage = job.stages.filter(stage_name="images", status="done").first()
    placement = {i["image_id"]: i["section"] for i in (stage.output.get("images", []) if stage else [])}
    images, hero, warnings = [], None, []
    for n, asset in enumerate(ImageAsset.objects.filter(job=job, approved=True).order_by("id"), 1):
        source = settings.BASE_DIR / asset.image_url
        ext = source.suffix.lower().lstrip(".") or "jpg"
        name = f"{n}-{slug[:40].strip('-')}.{ext}"
        if not source.exists():
            warnings.append(f"Picture {asset.pk} was skipped: its file is missing.")
            continue
        shutil.copyfile(source, out_dir / "images" / name)
        img = {"id": asset.pk, "file": name, "caption": asset.caption, "author": asset.author,
               "license": asset.license, "source_page": asset.source_page,
               "section": placement.get(asset.pk, "")}
        images.append(img)
        if img["section"] == "hero" and hero is None:
            hero = img

    # Text -> HTML. The tool's own sources list is kept; anything unsafe is removed.
    text = blog.content if nh3 else blog.content.replace("<", "&lt;")
    body_html = markdown.markdown(text, extensions=["extra"])
    if nh3:
        body_html = nh3.clean(body_html)
    leftover = []
    for img in images:
        if img is hero:
            continue
        if not img["section"]:
            leftover.append(img)
            continue
        body_html, ok = _insert_after_heading(body_html, img["section"], _figure(img))
        if not ok:
            leftover.append(img)
    if leftover:
        body_html += "\n<h2>More pictures</h2>\n" + "".join(_figure(i) for i in leftover)

    words = len(re.sub(r"\s+", " ", blog.content).split())
    reading = max(1, round(words / 200))
    canonical_url = f"{site}/{slug}" if site else ""
    hero_url = f"{site}/{slug}/images/{hero['file']}" if (hero and site) else (f"images/{hero['file']}" if hero else "")
    published = blog.published_at or timezone.now()
    jsonld = {
        "@context": "https://schema.org", "@type": "Article", "headline": blog.title,
        "description": blog.meta_description, "datePublished": published.date().isoformat(),
        "dateModified": timezone.now().date().isoformat(),
        "mainEntityOfPage": canonical_url or None, "image": hero_url or None,
        "author": {"@type": "Person", "name": author} if author else None,
    }
    jsonld = {k: v for k, v in jsonld.items() if v}

    page = PAGE.format(
        title=html.escape(blog.title), description=html.escape(blog.meta_description, quote=True),
        canonical=f'<link rel="canonical" href="{html.escape(canonical_url)}">\n' if canonical_url else "",
        og_image=f'<meta property="og:image" content="{html.escape(hero_url)}">\n' if hero_url else "",
        jsonld=json.dumps(jsonld).replace("</", "<\\/"), reading=reading,
        hero=_figure(hero) if hero else "", body=body_html,
    )
    (out_dir / "index.html").write_text(page, encoding="utf-8")
    (out_dir / "blog.md").write_text(f"# {blog.title}\n\n{blog.content}\n", encoding="utf-8")

    topic = job.stages.filter(stage_name="topic", status="done").first()
    plan = job.stages.filter(stage_name="plan", status="done").first()
    keywords = []
    for k in [topic.output.get("subject") if topic else "", *((plan.output.get("items") or [])[:5] if plan else [])]:
        if k and k.lower() not in [x.lower() for x in keywords]:
            keywords.append(k)
    seo = {
        "title": blog.title, "slug": slug, "meta_description": blog.meta_description,
        "keywords": keywords, "word_count": words, "reading_minutes": reading,
        "canonical": canonical_url, "overlap_with_sources_percent": blog.plagiarism_score,
        "title_length_ok": len(blog.title) <= 60, "meta_length_ok": 50 <= len(blog.meta_description) <= 160,
    }
    (out_dir / "seo.json").write_text(json.dumps(seo, indent=2, ensure_ascii=False), encoding="utf-8")

    credits = ["Image credits", ""] + [
        f"{i['file']}: {i['license']} - {i['author']}. Prompt-based illustration, not a photograph." for i in images
    ]
    (out_dir / "image_credits.txt").write_text("\n".join(credits) + "\n", encoding="utf-8")

    if not seo["title_length_ok"]:
        warnings.append("The title is over 60 characters; search results may cut it.")
    if not seo["meta_length_ok"]:
        warnings.append("The meta description should be 50 to 160 characters.")
    return {"dir": out_dir, "slug": slug, "pictures": len(images), "warnings": warnings}


def package_zip(blog):
    """The published folder as one ZIP (bytes), or None if it has not been built."""
    folder = package_dir(blog)
    if not (folder / "index.html").exists():
        return None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                z.write(path, path.relative_to(folder).as_posix())
    return buf.getvalue()
