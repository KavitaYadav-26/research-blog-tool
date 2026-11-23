"""The talking presenter in the corner of the video.

One portrait is used for every video, so the channel keeps the same face:
  * AI made   - the first time, the image generator draws a front-facing presenter and the picture is
                kept in generated_video/presenter.jpg. "New presenter" on the page draws another one.
  * your own  - put a front-facing photo or drawing in .env:  AVATAR_IMAGE=C:\\path\\me.jpg
  * cartoon   - the built-in drawing (VIDEO_AVATAR=cartoon), no image needed
  * off       - VIDEO_AVATAR=off

Lip movement: from the loudness of the voice, the mouth of the portrait opens in four steps. The jaw is
dropped (the chin area is stretched down) and a dark mouth opening is drawn in the gap. It follows the
speech, but it is not phoneme-exact like a heavy GPU model (Wav2Lip, SadTalker) would be.

If the mouth lands in the wrong place on your face, tell it where the mouth is (fractions of the picture):
  AVATAR_MOUTH=0.50,0.62,0.15     (x of the middle, y of the lips, width of the mouth)
Optional: AVATAR_PROMPT="a young Indian woman news presenter" describes who the AI should draw.
"""
import logging
import os
from pathlib import Path

from django.conf import settings

from blogs.pipeline import imagegen

logger = logging.getLogger(__name__)

SIZE = 512                                   # the working size of the portrait
OPENING = (0.0, 0.10, 0.22, 0.38)            # how far the jaw drops, as a share of the mouth width
ACCENT = (194, 65, 12, 255)


def portrait_file():
    return settings.BASE_DIR / "generated_video" / "presenter.jpg"


def mode():
    """'off', 'cartoon' or 'portrait' (AI made or your own photo)."""
    m = os.environ.get("VIDEO_AVATAR", "ai").strip().lower()
    if m in ("off", "0", "false", "no"):
        return "off"
    return "cartoon" if m == "cartoon" else "portrait"


def own_photo():
    value = os.environ.get("AVATAR_IMAGE", "").strip().strip('"')
    path = Path(value) if value else None
    return path if path and path.is_file() else None


def source():
    """'photo' (your own file), 'ai' or None."""
    if mode() != "portrait":
        return None
    return "photo" if own_photo() else "ai"


def current_portrait():
    """The portrait file that would be used now, or None if it has not been made yet."""
    s = source()
    if s == "photo":
        return own_photo()
    return portrait_file() if s == "ai" and portrait_file().exists() else None


def prompt():
    who = os.environ.get("AVATAR_PROMPT", "").strip() or "a friendly young presenter"
    return (f"Front-facing head and shoulders portrait of {who}, looking straight at the camera, face centered, "
            "mouth closed with a gentle neutral expression, plain soft light background, clean digital illustration, "
            "even lighting, no text, no logo, no watermark")


def _square(im):
    from PIL import ImageOps
    return ImageOps.fit(im.convert("RGB"), (SIZE, SIZE), method=3, centering=(0.5, 0.38))


def draw_new_portrait():
    """Ask the image generator for a presenter and keep the picture. Raises ImageGenError on failure."""
    import io
    from PIL import Image
    data, _ext, label = imagegen.generate(prompt())
    im = _square(Image.open(io.BytesIO(data)))
    path = portrait_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    im.save(tmp, format="JPEG", quality=93)
    try:
        os.replace(tmp, path)
    except PermissionError:                  # Windows: the old picture is still open in the browser
        import shutil
        shutil.copyfile(tmp, path)
        tmp.unlink()
    logger.info("A new presenter was drawn (%s)", label)
    return path


def ensure_portrait():
    path = current_portrait()
    return path if path else draw_new_portrait()


def mouth_geometry(im):
    """(x, y, width) in pixels of the closed mouth."""
    override = os.environ.get("AVATAR_MOUTH", "").strip()
    if override:
        try:
            x, y, w = (float(v) for v in override.split(","))
            return x * im.width, y * im.height, w * im.width
        except ValueError:
            logger.warning("AVATAR_MOUTH must look like 0.50,0.62,0.15 - using the automatic place")
    try:                                                   # a face finder, when OpenCV is installed
        import cv2
        import numpy as np
        gray = cv2.cvtColor(np.array(im.convert("RGB")), cv2.COLOR_RGB2GRAY)
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        faces = cascade.detectMultiScale(gray, 1.1, 5, minSize=(im.width // 5, im.width // 5))
        if len(faces):
            x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
            return x + w / 2, y + 0.78 * h, 0.34 * w
    except Exception:
        pass
    return 0.50 * im.width, 0.62 * im.height, 0.15 * im.width    # a centred head-and-shoulders portrait


def _opened(im, geometry, drop):
    """The portrait with the jaw dropped by `drop` pixels and a mouth opening drawn in the gap."""
    from PIL import Image, ImageDraw, ImageFilter
    drop = int(round(drop))
    if drop <= 0:
        return im.copy()
    mx, my, mw = geometry
    n, y = im.width, int(my)
    warped = Image.new("RGB", (n, n))
    warped.paste(im.crop((0, 0, n, y)), (0, 0))
    warped.paste(im.crop((0, y, n, y + 1)).resize((n, drop)), (0, y))   # the stretched gap
    warped.paste(im.crop((0, y, n, n - drop)), (0, y + drop))           # chin, neck and shoulders move down
    mask = Image.new("L", (n, n), 0)                                    # only the middle of the face moves
    ImageDraw.Draw(mask).ellipse((mx - 0.30 * n, my - 0.20 * n, mx + 0.30 * n, n * 1.6), fill=255)
    out = Image.composite(warped, im, mask.filter(ImageFilter.GaussianBlur(0.035 * n))).convert("RGBA")

    k = 4                                                               # the opening, drawn big for smooth edges
    layer = Image.new("RGBA", (n * k, n * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = mx * k, (my + drop * 0.5) * k
    rx, ry = mw * 0.5 * k, max(drop * 0.62, 2) * k
    d.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=(60, 18, 20, 255))
    if drop >= 0.2 * mw:
        d.rectangle((cx - rx * 0.62, cy - ry * 0.95, cx + rx * 0.62, cy - ry * 0.45), fill=(245, 245, 240, 255))
        d.ellipse((cx - rx * 0.55, cy + ry * 0.2, cx + rx * 0.55, cy + ry * 0.95), fill=(200, 96, 100, 255))
    layer = layer.resize((n, n), Image.LANCZOS)
    out.alpha_composite(layer)
    return out


def photo_sprites(portrait, work, size):
    """{(mouth step, eyes open): png path}. The same four pictures serve both eye states."""
    from PIL import Image, ImageDraw
    im = _square(Image.open(portrait))
    geometry = mouth_geometry(im)
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    mask = mask.resize((size, size), Image.LANCZOS)
    sprites = {}
    for step, share in enumerate(OPENING):
        frame = _opened(im, geometry, share * geometry[2]).resize((size, size), Image.LANCZOS).convert("RGBA")
        disc = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        disc.paste(frame, (0, 0), mask)
        ring = Image.new("RGBA", (size * 4, size * 4), (0, 0, 0, 0))
        ImageDraw.Draw(ring).ellipse((6, 6, size * 4 - 7, size * 4 - 7), outline=ACCENT, width=size * 4 // 60)
        disc.alpha_composite(ring.resize((size, size), Image.LANCZOS))
        path = work / f"portrait-{step}.png"
        disc.save(path)
        sprites[(step, True)] = sprites[(step, False)] = path
    return sprites