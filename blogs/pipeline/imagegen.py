"""AI image generation with free providers.

Pick one in .env:
  IMAGE_PROVIDER=cloudflare   needs CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID (free account, FLUX.1 schnell)
  IMAGE_PROVIDER=pollinations no signup at all, but quality and speed vary (last resort)
If IMAGE_PROVIDER is empty, Cloudflare is used when both Cloudflare values exist, otherwise Pollinations.
"""
import base64
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings

logger = logging.getLogger(__name__)

TIMEOUT = 150
WIDTH, HEIGHT = 1280, 720
CLOUDFLARE_MODEL = "@cf/black-forest-labs/flux-1-schnell"


class ImageGenError(Exception):
    """The image could not be generated."""


def provider_name():
    choice = os.environ.get("IMAGE_PROVIDER", "").strip().lower()
    if choice in ("cloudflare", "pollinations"):
        return choice
    if os.environ.get("CLOUDFLARE_API_TOKEN") and os.environ.get("CLOUDFLARE_ACCOUNT_ID"):
        return "cloudflare"
    return "pollinations"


def _extension(data):
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _request(req):
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.read(), (r.headers.get("Content-Type") or "")
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read()[:300].decode("utf-8", "replace")
        except Exception:
            pass
        raise ImageGenError(f"HTTP {e.code}: {body}") from e
    except Exception as e:
        raise ImageGenError(f"Could not reach the image service: {e}") from e


def _cloudflare(prompt):
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "")
    account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")
    if not token or not account:
        raise ImageGenError("Set CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID in .env.")
    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{CLOUDFLARE_MODEL}"
    body = json.dumps({"prompt": prompt[:2000], "steps": 4}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    raw, ctype = _request(req)
    if ctype.startswith("image/"):
        return raw, "Cloudflare FLUX.1 schnell"
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as e:
        raise ImageGenError("Cloudflare gave an unreadable answer.") from e
    if not data.get("success", True):
        raise ImageGenError(f"Cloudflare error: {str(data.get('errors'))[:300]}")
    image = (data.get("result") or {}).get("image")
    if not image:
        raise ImageGenError("Cloudflare returned no image.")
    return base64.b64decode(image), "Cloudflare FLUX.1 schnell"


def _pollinations(prompt):
    url = ("https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt[:800], safe="")
           + f"?width={WIDTH}&height={HEIGHT}&model=flux&nologo=true")
    raw, _ = _request(urllib.request.Request(url, headers={"User-Agent": "ResearchBlogTool/1.0"}))
    return raw, "Pollinations (flux)"


def _retry_after(error):
    """Seconds the image service asks us to wait ("Retry after 39s"), or None."""
    m = re.search(r"retry after (\d+)\s*s", str(error), re.I)
    return int(m.group(1)) if m else None


def generate(prompt):
    """Returns (image_bytes, file_extension, model_label). Raises ImageGenError.

    The free services allow only a few pictures per minute. When one says how long
    to wait, wait that long and try again (up to IMAGE_RETRIES times)."""
    name = provider_name()
    attempts = max(0, settings.IMAGE_RETRIES) + 1
    for attempt in range(1, attempts + 1):
        try:
            data, label = _cloudflare(prompt) if name == "cloudflare" else _pollinations(prompt)
            break
        except ImageGenError as e:
            wait = _retry_after(e)
            if wait is None or attempt == attempts or wait > settings.IMAGE_MAX_WAIT:
                raise
            logger.info("Image service asked to wait %ss; waiting (attempt %s of %s).", wait, attempt, attempts)
            time.sleep(wait + 1)
    ext = _extension(data)
    if not ext:
        raise ImageGenError("The service did not return a valid picture.")
    return data, ext, label