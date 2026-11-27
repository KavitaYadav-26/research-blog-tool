import concurrent.futures
import json
import logging
import os
import re
import time
import urllib.request
from urllib.parse import urlparse

import trafilatura
from ddgs import DDGS
from django.conf import settings
from openai import OpenAI

logger = logging.getLogger(__name__)


class PipelineError(Exception):
    """Expected pipeline failure with a message safe to show to the user."""


_client = None


def _get_client():
    global _client
    if _client is None:
        if not settings.XKIRO_API_KEY:
            raise PipelineError("XKIRO_API_KEY is missing. Add it to the .env file.")
        _client = OpenAI(
            base_url=settings.LLM_BASE_URL,
            api_key=settings.XKIRO_API_KEY,
            timeout=settings.LLM_TIMEOUT,
        )
    return _client


def to_bool(value):
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return bool(value)


def ask(prompt, max_tokens=None):
    """Send a prompt to the LLM. Retries on failure."""
    attempts = max(1, settings.LLM_RETRIES)
    for attempt in range(1, attempts + 1):
        try:
            response = _get_client().chat.completions.create(
                model=settings.LLM_MODEL,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=max_tokens or settings.LLM_MAX_TOKENS,
            )
            return response.choices[0].message.content
        except Exception as e:
            # A daily quota will not clear in 20 seconds, so do not retry: fail now with a clear message.
            if getattr(e, "status_code", None) == 429 and "quota" in str(e).lower():
                raise PipelineError(
                    "LLM token quota reached. Run the same job again after the quota resets "
                    "(python manage.py run_job --job-id <id>)."
                ) from e
            logger.warning("LLM attempt %s failed: %s", attempt, str(e)[:120])
            if attempt == attempts:
                raise
            time.sleep(settings.LLM_RETRY_DELAY)


def _parse_json(raw):
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I).strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    starts = [i for i in (text.find("{"), text.find("[")) if i != -1]
    end = max(text.rfind("}"), text.rfind("]"))
    if not starts or end <= min(starts):
        raise ValueError("no JSON found in reply")
    return json.loads(text[min(starts):end + 1])


def ask_json(prompt, retries=None, max_tokens=None):
    """Ask the LLM for JSON and parse it. Re-asks if the reply is not valid JSON."""
    if retries is None:
        retries = settings.JSON_RETRIES
    last_error = None
    for _ in range(retries + 1):
        raw = ask(prompt, max_tokens=max_tokens)
        try:
            return _parse_json(raw)
        except ValueError as e:
            last_error = e
            prompt += "\n\nYour previous reply was not valid JSON. Reply with ONLY valid JSON, no extra text."
    raise PipelineError(f"Model did not return valid JSON: {last_error}")


# Optional: a real search API (Tavily). Without a key the old multi-engine search is used, unchanged.
TAVILY_KEY = os.environ.get("TAVILY_API_KEY", "")


def _own_site(url):
    """Tavily sometimes returns its own pages (tavily.com/knowledge/...). They are not research sources."""
    host = urlparse(url).netloc.lower().split(":")[0]
    return host == "tavily.com" or host.endswith(".tavily.com")


def _tavily(query, max_results):
    req = urllib.request.Request(
        "https://api.tavily.com/search",
        data=json.dumps({"query": query, "max_results": max_results, "search_depth": "basic"}).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {TAVILY_KEY}"},
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode())
    return [{"href": x["url"], "title": x.get("title", ""), "body": x.get("content", "")}
            for x in data.get("results", []) if x.get("url") and not _own_site(x["url"])]


def search_web(query, max_results=None):
    max_results = max_results or settings.SEARCH_RESULTS_PER_QUERY
    if TAVILY_KEY:
        try:
            results = _tavily(query, max_results)
            if results:
                return results
            logger.warning("Tavily returned no results for %r; using fallback search", query)
        except Exception as e:
            logger.warning("Tavily search failed: %s; using fallback search", str(e)[:120])
    attempts = max(1, settings.SEARCH_RETRIES)
    for attempt in range(1, attempts + 1):
        try:
            return DDGS().text(query, max_results=max_results)
        except Exception as e:
            logger.warning("Search attempt %s failed: %s", attempt, str(e)[:120])
            if attempt < attempts:
                time.sleep(settings.SEARCH_RETRY_DELAY)
    return []


def _domain_match(host, names):
    return any(host == n or host.endswith("." + n) for n in names)


def good_result(r):
    host = urlparse(r["href"]).netloc.lower()
    return not _domain_match(host, settings.BLOCKED_DOMAINS)


def clean_title(title):
    return re.sub(r"\s+", " ", title).strip()[:90]


def _env_int(name, default, minimum):
    try:
        return max(minimum, int(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return default


_PAGE_TIMEOUT = _env_int("PAGE_DOWNLOAD_TIMEOUT", 10, 2)    # seconds one download may wait for a site (it used to be 30)
_FETCH_WORKERS = _env_int("PAGE_FETCH_WORKERS", 8, 1)       # pages downloaded at the same time
_FETCH_DEADLINE = _env_int("PAGE_FETCH_DEADLINE", 25, 5)    # seconds to wait for all pages of one search together
_fetch_config = None


def _fetch_cfg():
    global _fetch_config
    if _fetch_config is None:
        from trafilatura.settings import use_config
        cfg = use_config()
        cfg.set("DEFAULT", "DOWNLOAD_TIMEOUT", str(_PAGE_TIMEOUT))
        _fetch_config = cfg
    return _fetch_config


def read_page(url, max_chars=None):
    max_chars = max_chars or settings.PAGE_MAX_CHARS
    try:
        html = trafilatura.fetch_url(url, config=_fetch_cfg())
        if not html:
            return ""
        text = trafilatura.extract(html)
        return text[:max_chars] if text else ""
    except Exception:
        return ""


def _read_pages(urls, max_chars):
    """Download the pages at the same time instead of one by one. Same order as `urls`.
    A page that is too slow gives "" (the caller then uses the search snippet), so one dead site cannot stall the job."""
    if not urls:
        return []
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(len(urls), _FETCH_WORKERS))
    futures = [pool.submit(read_page, u, max_chars) for u in urls]
    done, _ = concurrent.futures.wait(futures, timeout=_FETCH_DEADLINE)
    pool.shutdown(wait=False, cancel_futures=True)
    out = []
    for u, f in zip(urls, futures):
        if f in done:
            try:
                out.append(f.result())
            except Exception:
                out.append("")
        else:
            logger.warning("Page took too long, using the search snippet instead: %s", u)
            out.append("")
    return out


def gather_sources(queries, max_pages=None, max_chars=None, per_query=None):
    """Search, dedupe, drop blocked domains, read pages. Returns [{url, title, text}]."""
    max_pages = max_pages or settings.SEARCH_MAX_PAGES
    results = []
    for q in queries:
        results += search_web(q, max_results=per_query)

    seen, unique = set(), []
    for r in results:
        if r["href"] not in seen and good_result(r):
            seen.add(r["href"])
            unique.append(r)

    chosen = unique[:max_pages]
    texts = _read_pages([r["href"] for r in chosen], max_chars)
    pages = []
    for r, page in zip(chosen, texts):
        pages.append({
            "url": r["href"],
            "title": clean_title(r["title"]),
            "text": page or r["body"],
        })
    return pages


def credibility_score(domain):
    """Rough 0-100 score from the domain. Used to break ties and as a floor."""
    d = domain.lower()
    if d.endswith(tuple(settings.CREDIBLE_SUFFIXES)) or _domain_match(d, settings.CREDIBLE_DOMAINS):
        return settings.CREDIBILITY_HIGH
    if _domain_match(d, settings.MEDIUM_DOMAINS):
        return settings.CREDIBILITY_MEDIUM
    return settings.CREDIBILITY_DEFAULT