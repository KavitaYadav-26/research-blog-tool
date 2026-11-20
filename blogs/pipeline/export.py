"""Write a finished blog to outputs/<slug>.md so it shows up in the saved-blogs list."""
from django.conf import settings
from django.utils.text import slugify

OUTPUT_DIR = settings.BASE_DIR / "outputs"


def blog_markdown(blog):
    """The saved text: the title as H1, then the blog body."""
    title = blog.title or blog.job.topic
    return f"# {title}\n\n{blog.content.strip()}\n"


def filename_for(blog):
    stem = blog.slug or slugify(blog.title or blog.job.topic)[:80] or f"blog-{blog.job_id}"
    return f"{stem}.md"


def export_blog(blog):
    """Save the blog to the outputs folder and return the file name."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    name = filename_for(blog)
    (OUTPUT_DIR / name).write_text(blog_markdown(blog), encoding="utf-8")
    return name