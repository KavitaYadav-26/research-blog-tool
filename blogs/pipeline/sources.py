from urllib.parse import urlparse

from blogs.models import Source
from blogs.pipeline.utils import credibility_score


def domain_of(url):
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def source_row(job, page, cache):
    """Get or create the Source row for a fetched page. `cache` avoids repeat queries."""
    if page["url"] not in cache:
        domain = domain_of(page["url"])
        row, _ = Source.objects.get_or_create(
            job=job,
            url=page["url"],
            defaults={
                "title": page["title"],
                "domain": domain,
                "credibility_score": credibility_score(domain),
                "content": page["text"],
            },
        )
        cache[page["url"]] = row
    return cache[page["url"]]