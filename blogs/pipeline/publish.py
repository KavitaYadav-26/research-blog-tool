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
from blogs.pipeline import languages

try:
    import nh3
except ImportError:  # the page is still safe: raw HTML in the text is escaped instead
    nh3 = None

PAGE = """<!DOCTYPE html>
<html lang="{lang}">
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
{hero}{video}{body}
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




def _vtt_time(x):
    h, rest = divmod(max(0.0, x), 3600)
    m, s = divmod(rest, 60)
    return f"{int(h):02d}:{int(m):02d}:{s:06.3f}"


def _iso_duration(seconds):
    s = int(round(seconds))
    return "PT" + (f"{s // 3600}H" if s >= 3600 else "") + f"{s % 3600 // 60}M{s % 60}S"


def _video_extras(job, blog, out_dir, site, slug, keywords, published):
    """Copy the approved video, thumbnail and subtitles into the package. None when there is no published video."""
    from blogs.models import Video
    from blogs.video import assemble, thumbnail
    video = Video.objects.filter(job=job, status=Video.Status.VIDEO_READY).first()
    render = (video.render or {}) if video else {}
    if not render.get("published"):
        return None
    source = assemble.video_path(job, render.get("file"))
    if not source.exists():
        return None
    folder = out_dir / "video"
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    shutil.copyfile(source, folder / "video.mp4")
    thumbnail.make(job, blog.title, folder / "thumbnail.jpg")

    cues, offset, lines = [], 0.0, []
    scene_seconds = render.get("scene_seconds") or []
    for i, s in enumerate(video.script.get("scenes", [])):
        audio = s.get("audio") or {}
        total = scene_seconds[i] if i < len(scene_seconds) else float(audio.get("seconds") or 0) + assemble.TAIL
        for c in assemble.caption_chunks(audio.get("sentences", []), total):
            cues.append(f"{len(cues) + 1}\n{_vtt_time(offset + c['start'])} --> {_vtt_time(offset + c['end'])}\n{c['text']}\n")
        lines.append(s.get("narration", ""))
        offset += total
    (folder / "captions.vtt").write_text("WEBVTT\n\n" + "\n".join(cues), encoding="utf-8")
    (folder / "transcript.txt").write_text("\n\n".join(lines) + "\n", encoding="utf-8")

    seconds = float(render.get("seconds") or offset)
    base = f"{site}/{slug}/video" if site else "video"
    info = {
        "title": blog.title, "description": blog.meta_description, "tags": keywords,
        "duration_seconds": round(seconds), "upload_date": published.date().isoformat(),
        "video_file": "video/video.mp4", "thumbnail": "video/thumbnail.jpg", "captions": "video/captions.vtt",
        "transcript": "video/transcript.txt",
    }
    (folder / "video.json").write_text(json.dumps(info, indent=2, ensure_ascii=False), encoding="utf-8")
    jsonld = {"@type": "VideoObject", "name": blog.title, "description": blog.meta_description,
              "thumbnailUrl": f"{base}/thumbnail.jpg", "contentUrl": f"{base}/video.mp4",
              "uploadDate": info["upload_date"], "duration": _iso_duration(seconds)}
    html_block = ('<section class="video"><h2>Watch the video</h2>'
                  '<video controls preload="metadata" poster="video/thumbnail.jpg" style="width:100%;border-radius:6px;background:#000">'
                  '<source src="video/video.mp4" type="video/mp4">'
                  f'<track kind="captions" src="video/captions.vtt" srclang="{languages.html_code(job.language)}" label="{html.escape(languages.info(job.language)["native"])}" default>'
                  '</video></section>\n')
    return {"info": info, "jsonld": jsonld, "html": html_block, "thumb": f"{base}/thumbnail.jpg"}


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
    keywords = []
    topic = job.stages.filter(stage_name="topic", status="done").first()
    plan = job.stages.filter(stage_name="plan", status="done").first()
    for k in [topic.output.get("subject") if topic else "", *((plan.output.get("items") or [])[:5] if plan else [])]:
        if k and k.lower() not in [x.lower() for x in keywords]:
            keywords.append(k)
    video_extra = None
    try:
        video_extra = _video_extras(job, blog, out_dir, site, slug, keywords, published)
    except Exception as e:  # the blog must still publish; the person is told
        warnings.append(f"The video was left out of the package: {e}")
        shutil.rmtree(out_dir / "video", ignore_errors=True)
    if not video_extra:
        shutil.rmtree(out_dir / "video", ignore_errors=True)     # a video that is no longer approved must not stay in the package
    else:
        jsonld["video"] = video_extra["jsonld"]

    page = PAGE.format(
        title=html.escape(blog.title), description=html.escape(blog.meta_description, quote=True),
        canonical=f'<link rel="canonical" href="{html.escape(canonical_url)}">\n' if canonical_url else "",
        og_image=f'<meta property="og:image" content="{html.escape(hero_url)}">\n' if hero_url else "",
        jsonld=json.dumps(jsonld).replace("</", "<\\/"), reading=reading, lang=languages.html_code(job.language),
        hero=_figure(hero) if hero else "", video=video_extra["html"] if video_extra else "", body=body_html,
    )
    (out_dir / "index.html").write_text(page, encoding="utf-8")
    (out_dir / "blog.md").write_text(f"# {blog.title}\n\n{blog.content}\n", encoding="utf-8")

    seo = {
        "title": blog.title, "slug": slug, "meta_description": blog.meta_description,
        "keywords": keywords, "word_count": words, "reading_minutes": reading,
        "canonical": canonical_url, "overlap_with_sources_percent": blog.plagiarism_score,
        "has_video": bool(video_extra), "title_length_ok": len(blog.title) <= 60, "meta_length_ok": 50 <= len(blog.meta_description) <= 160,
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
    return {"dir": out_dir, "slug": slug, "pictures": len(images), "warnings": warnings, "video": bool(video_extra)}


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