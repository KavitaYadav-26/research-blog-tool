"""Phase 2, step 5: assemble the video from the approved script, its voice and its pictures.

For every scene: the scene's picture slowly zooms in or out for exactly as long as the voice
lasts, the voice plays, and the words appear as subtitles at the times the voice speaks them.
The scene clips are then joined into one MP4 (1280x720). Needs ffmpeg and Pillow.

There is a "presenter" slot reserved for later: a talking avatar clip can be laid over the
picture in one corner (see PRESENTER_BOX) without changing the rest.
"""
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from array import array
from pathlib import Path

from django.conf import settings

from blogs.pipeline import languages
from blogs.pipeline.stages import images as img
from blogs.video import lipsync, presenter, voice
from blogs.video import presenter as presenter_mod

logger = logging.getLogger(__name__)

W, H, FPS = 1280, 720, 25
TAIL = 0.4                  # seconds of silence after each scene
CAPTION_WORDS = 12          # at most this many words on screen at once
ZOOM = 0.10                 # the picture grows or shrinks by 10% during a scene
SCENE_TIMEOUT = 600
AVATAR_SIZE = int(os.environ.get("VIDEO_AVATAR_SIZE", "250") or 250)   # width and height of the presenter in the corner, in pixels
MARGIN = 28


class AssemblyError(Exception):
    """The video could not be built. The message is safe to show."""


def ffmpeg_exe():
    configured = os.environ.get("FFMPEG_PATH")
    if configured and Path(configured).exists():
        return configured
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise AssemblyError("ffmpeg was not found. Run: pip install imageio-ffmpeg")


def video_dir(job):
    return settings.BASE_DIR / "generated_video" / str(job.pk)


def video_path(job, name=None):
    """The built video. Every build writes a NEW file name: on Windows a video that the browser still has
    open cannot be replaced, so we never overwrite one."""
    return video_dir(job) / (name or "video.mp4")


def _remove_old_videos(job, keep):
    for old in video_dir(job).glob("*.mp4"):
        if old.name != keep:
            try:
                old.unlink()
            except OSError:          # still open in the browser: it is removed by a later build
                pass


def voice_state(job, scene, gender=None):
    """'ready', 'missing' (never recorded) or 'outdated' (text or the chosen voice changed after recording)."""
    audio = scene.get("audio")
    if not audio or not (voice.voice_dir(job) / audio.get("file", "?")).exists():
        return "missing"
    return "ready" if audio.get("digest") == voice._digest(voice.speakable(scene["narration"], job.language), gender or voice.gender_of(job), job.language) else "outdated"


# ---------- subtitles ----------

def _group_words(sentences):
    """Some engine versions send one entry per word. Join them back into short phrases."""
    if not sentences or sum(len(s["text"].split()) for s in sentences) / len(sentences) >= 3:
        return sentences
    out, buf = [], []
    for s in sentences:
        buf.append(s)
        text = " ".join(b["text"] for b in buf)
        if len(buf) >= 8 or re.search(r"[.!?]$", s["text"]):
            out.append({"text": text, "start": buf[0]["start"], "end": s["end"]})
            buf = []
    if buf:
        out.append({"text": " ".join(b["text"] for b in buf), "start": buf[0]["start"], "end": buf[-1]["end"]})
    return out


def caption_chunks(sentences, total):
    """[{text, start, end}] where each piece is short enough to read on screen."""
    chunks = []
    for s in _group_words(sentences):
        words = s["text"].split()
        if not words:
            continue
        parts, i = [], 0
        while i < len(words):
            take = words[i:i + CAPTION_WORDS]
            if len(words) - i > CAPTION_WORDS:          # not the last piece: prefer to break after a comma
                commas = [k for k, w in enumerate(take) if w.endswith((",", ";", ":")) and k >= 4]
                if commas:
                    take = take[:commas[-1] + 1]
            parts.append(take)
            i += len(take)
        if len(parts) > 1 and len(parts[-1]) <= 3:      # do not leave a lonely word
            tail = parts.pop()
            parts[-1] += tail
        chars = sum(len(" ".join(p)) for p in parts)
        t, span = s["start"], max(0.05, s["end"] - s["start"])
        for p in parts:
            text = " ".join(p)
            share = span * len(text) / chars
            chunks.append({"text": text, "start": t, "end": t + share})
            t += share
    for a, b in zip(chunks, chunks[1:]):                 # no blink between two captions
        a["end"] = max(a["end"], min(b["start"], a["end"] + 0.4))
    if chunks:
        chunks[-1]["end"] = max(chunks[-1]["end"], min(total, chunks[-1]["end"] + 0.4))
    return chunks


COMPLEX_SCRIPTS = {"DEVANAGARI", "GUJARATI", "BENGALI", "TAMIL", "TELUGU", "KANNADA", "MALAYALAM", "GURMUKHI", "ORIYA",
                   "SINHALA", "THAI", "KHMER", "LAO", "MYANMAR", "TIBETAN", "ARABIC", "HEBREW", "SYRIAC", "THAANA"}
_NIRMALA = ["Nirmala.ttf", "Nirmala.ttc", "NirmalaUI.ttf"]     # Windows: one font for all Indian scripts
SCRIPT_FONTS = {   # script -> (system font files, name used by Noto Sans fonts)
    "DEVANAGARI": (_NIRMALA, "Devanagari"), "GUJARATI": (_NIRMALA, "Gujarati"), "BENGALI": (_NIRMALA, "Bengali"),
    "TAMIL": (_NIRMALA, "Tamil"), "TELUGU": (_NIRMALA, "Telugu"), "KANNADA": (_NIRMALA, "Kannada"),
    "MALAYALAM": (_NIRMALA, "Malayalam"), "GURMUKHI": (_NIRMALA, "Gurmukhi"), "ORIYA": (_NIRMALA, "Oriya"),
    "SINHALA": (_NIRMALA, "Sinhala"), "ARABIC": (["segoeui.ttf", "arial.ttf", "tahoma.ttf"], "Arabic"),
    "HEBREW": (["segoeui.ttf", "arial.ttf"], "Hebrew"), "THAI": (["LeelawUI.ttf", "tahoma.ttf"], "Thai"),
    "KHMER": (["LeelawUI.ttf", "KhmerUI.ttf"], "Khmer"), "LAO": (["LeelawUI.ttf", "LaoUI.ttf"], "Lao"),
    "MYANMAR": (["mmrtext.ttf"], "Myanmar"), "CJK": (["msyh.ttc", "YuGothM.ttc", "meiryo.ttc", "simsun.ttc"], "CJK"),
    "HANGUL": (["malgun.ttf"], "CJK"),
}
PLAIN_SCRIPTS = {"LATIN", "CYRILLIC", "GREEK"}                  # the normal fonts below already have these letters
NO_SPACE_SCRIPTS = {"CJK", "THAI", "KHMER", "LAO", "MYANMAR"}   # words are not separated by spaces: wrap by letters


def complex_text_ok():
    """True when Pillow can shape complex scripts (letters joined and reordered correctly). That needs libraqm."""
    try:
        from PIL import features
        return bool(features.check("raqm"))
    except Exception:
        return False


def needs_shaping(text):
    return languages.script_of(text) in COMPLEX_SCRIPTS


def _script_fonts(script):
    """Font files that hold the letters of this script: the project's fonts/ folder first, then the system."""
    system, noto = SCRIPT_FONTS.get(script, ([], script.title()))
    names = []
    folder = settings.BASE_DIR / "fonts"
    if folder.is_dir():
        keys = {script.lower(), noto.lower()}
        found = [p for p in folder.iterdir() if p.suffix.lower() in (".ttf", ".otf", ".ttc")
                 and any(k in p.name.lower() for k in keys)]
        names += [str(p) for p in sorted(found, key=lambda p: ("regular" not in p.name.lower(), p.name))]
    custom = os.environ.get("VIDEO_FONT_FILE", "").strip().strip('"')   # one font file for every language, if you prefer
    if custom:
        names.append(custom)
    names += system
    names += [f"NotoSans{noto}-Regular.ttf", f"NotoSerif{noto}-Regular.ttf", f"NotoSans{noto}UI-Regular.ttf"]
    if noto == "CJK":
        names += ["NotoSansCJK-Regular.ttc", "NotoSansSC-Regular.otf", "NotoSansJP-Regular.otf", "NotoSansKR-Regular.otf"]
    if script == "DEVANAGARI":
        names += ["Mukta-Regular.ttf", "Lohit-Devanagari.ttf"]
    return names


def _font(size, text=""):
    """The font for this text. It is chosen from the letters of the text, so any language works if a font for it exists."""
    from PIL import ImageFont
    script = languages.script_of(text) if text else "LATIN"
    if script not in PLAIN_SCRIPTS:
        kind = {"layout_engine": ImageFont.Layout.RAQM} if (script in COMPLEX_SCRIPTS and complex_text_ok()) else {}
        for name in _script_fonts(script):
            try:
                return ImageFont.truetype(name, size, **kind)
            except OSError:
                continue
        noto = SCRIPT_FONTS.get(script, ([], script.title()))[1]
        raise AssemblyError(
            f"No font with {script.title()} letters was found for the subtitles. Download Noto Sans {noto} "
            f"(for example NotoSans{noto}-Regular.ttf) from fonts.google.com and put it in the 'fonts' folder of the project.")
    for name in ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf", "NotoSans-Regular.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:                     # an older Pillow cannot choose the size of the built-in font
        return ImageFont.load_default()


def caption_png(text, path, language=None):
    """A transparent picture holding one caption (white text on a dark rounded box)."""
    from PIL import Image, ImageDraw
    font = _font(36, text)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    lines, line = [], ""
    words, glue = text.split(), " "
    if languages.script_of(text) in NO_SPACE_SCRIPTS or (len(words) < 3 and len(text) > 25):
        words, glue = list(text.replace(" ", "")), ""      # no spaces between words: wrap letter by letter
    for word in words:
        trial = (line + glue + word).strip()
        if probe.textlength(trial, font=font) > W - 220 and line:
            lines.append(line)
            line = word
        else:
            line = trial
    lines.append(line)
    line_h = 48
    box_h = line_h * len(lines) + 24
    im = Image.new("RGBA", (W, box_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    widest = max(d.textlength(l, font=font) for l in lines)
    x0 = (W - widest) / 2 - 24
    d.rounded_rectangle((x0, 0, W - x0, box_h - 1), radius=14, fill=(0, 0, 0, 165))
    for i, l in enumerate(lines):
        d.text((W / 2, 12 + i * line_h + line_h / 2), l, font=font, fill=(255, 255, 255, 255), anchor="mm")
    im.save(path)
    return box_h


# ---------- ffmpeg ----------

# ---------- the presenter (a talking character in the corner) ----------
# The mouth opens and closes with the loudness of the voice, and the eyes blink now and then.
# It is drawn here with Pillow, so it needs no GPU, no account and no download.
# This drawing is only the fallback. The normal presenter is an AI made (or your own) portrait: see presenter.py.

MOUTHS = ("closed", "small", "medium", "wide")


def _draw_presenter(mouth, eyes_open):
    from PIL import Image, ImageDraw
    S = AVATAR_SIZE * 3                                  # drawn big, then shrunk: smooth edges
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    f = lambda v: v * S                                  # position as a fraction of the size
    skin, hair, accent, dark = (240, 190, 150, 255), (52, 36, 28, 255), (194, 65, 12, 255), (92, 30, 22, 255)
    d.ellipse((0, 0, S - 1, S - 1), fill=(253, 240, 226, 255))                          # background disc
    d.ellipse((f(.16), f(.78), f(.84), f(1.30)), fill=accent)                          # shoulders
    d.rectangle((f(.43), f(.64), f(.57), f(.82)), fill=skin)                           # neck
    d.ellipse((f(.22), f(.14), f(.78), f(.66)), fill=hair)                             # hair behind the head
    d.ellipse((f(.27), f(.24), f(.73), f(.74)), fill=skin)                             # face
    d.pieslice((f(.25), f(.15), f(.75), f(.55)), 180, 360, fill=hair)                  # fringe
    d.ellipse((f(.23), f(.42), f(.29), f(.54)), fill=skin)                             # ears
    d.ellipse((f(.71), f(.42), f(.77), f(.54)), fill=skin)
    for cx in (.40, .60):                                                              # eyes and brows
        y = f(.47)
        if eyes_open:
            d.ellipse((f(cx - .045), y - f(.03), f(cx + .045), y + f(.03)), fill=(255, 255, 255, 255))
            d.ellipse((f(cx - .02), y - f(.022), f(cx + .02), y + f(.022)), fill=hair)
        else:
            d.arc((f(cx - .045), y - f(.03), f(cx + .045), y + f(.02)), 20, 160, fill=hair, width=max(3, S // 90))
        d.arc((f(cx - .05), f(.385), f(cx + .05), f(.44)), 200, 340, fill=hair, width=max(3, S // 80))
    d.arc((f(.47), f(.50), f(.53), f(.575)), 20, 160, fill=(205, 150, 115, 255), width=max(2, S // 140))   # nose
    for cx in (.34, .66):
        d.ellipse((f(cx - .035), f(.55), f(cx + .035), f(.60)), fill=(236, 156, 136, 255))                 # cheeks (solid: a see-through colour looks grey on a video)
    cx, cy = .50, .64
    if mouth == "closed":
        d.arc((f(cx - .06), f(cy - .035), f(cx + .06), f(cy + .03)), 20, 160, fill=dark, width=max(3, S // 80))
    else:
        rx, ry = {"small": (.035, .018), "medium": (.05, .032), "wide": (.056, .052)}[mouth]
        d.ellipse((f(cx - rx), f(cy - ry), f(cx + rx), f(cy + ry)), fill=dark)
        if mouth == "wide":
            d.ellipse((f(cx - rx * .6), f(cy + ry * .1), f(cx + rx * .6), f(cy + ry * .9)), fill=(220, 110, 110, 255))
            d.rectangle((f(cx - rx * .7), f(cy - ry * .9), f(cx + rx * .7), f(cy - ry * .45)), fill=(255, 255, 255, 255))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, S - 1, S - 1), fill=255)
    out = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    out.paste(im, (0, 0), mask)
    ImageDraw.Draw(out).ellipse((f(.012), f(.012), S - f(.012), S - f(.012)), outline=accent, width=S // 60)
    return out.resize((AVATAR_SIZE, AVATAR_SIZE), Image.LANCZOS)


def make_sprites(work, gender="female"):
    """(sprites, label). sprites is {(mouth step, eyes open): png path} or None when the presenter is off."""
    if presenter.mode() == "off":
        return None, "off"
    note = ""
    if presenter.mode() == "portrait":
        try:
            portrait = presenter.ensure_portrait(gender)
            return presenter.photo_sprites(portrait, work, AVATAR_SIZE, gender), ("your photo" if presenter.source(gender) == "photo" else "AI made")
        except Exception as e:           # the presenter must never stop the video
            logger.exception("The portrait presenter failed, using the cartoon instead")
            note = f" (the portrait failed: {str(e)[:120]})"
    sprites = {}
    for i, m in enumerate(MOUTHS):
        for eyes in (True, False):
            path = work / f"presenter-{m}-{'open' if eyes else 'shut'}.png"
            _draw_presenter(m, eyes).save(path)
            sprites[(i, eyes)] = path
    return sprites, "cartoon" + note


def _loudness(exe, mp3, frames):
    """How loud the voice is in each video frame (0 = silence), read from the recording."""
    done = subprocess.run([exe, "-nostdin", "-v", "error", "-i", str(mp3), "-f", "s16le", "-ac", "1", "-ar", "8000", "-"],
                          capture_output=True, stdin=subprocess.DEVNULL, timeout=SCENE_TIMEOUT)
    samples = array("h")
    samples.frombytes(done.stdout[: len(done.stdout) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    step = 8000 // FPS
    levels = []
    for f in range(frames):
        chunk = samples[f * step:(f + 1) * step]
        levels.append(math.sqrt(sum(x * x for x in chunk) / len(chunk)) if chunk else 0.0)
    return levels


def mouth_track(levels, steps=4):
    """Mouth opening per frame, 0 (closed) .. steps-1 (wide). The mouth opens quickly and closes a little slower,
    the way a real jaw moves, and it never changes shape for a single frame only."""
    if not levels:
        return []
    smooth = [(levels[max(0, i - 1)] + 2 * levels[i] + levels[min(len(levels) - 1, i + 1)]) / 4 for i in range(len(levels))]
    loud = sorted(x for x in smooth if x > 0)
    top = loud[int(len(loud) * 0.9)] if loud else 1.0
    shape, env = [], 0.0
    for x in smooth:
        r = min(1.0, (x / top) if top else 0.0)
        r = 0.0 if r < 0.10 else r ** 0.8                 # silence closes the mouth; speech opens it in proportion
        env = r if r > env else env * 0.72 + r * 0.28      # quick to open, slower to close
        shape.append(int(round(env * (steps - 1))))
    i = 0
    while i < len(shape):                                  # no shape lasts only one frame
        j = i
        while j < len(shape) and shape[j] == shape[i]:
            j += 1
        if j - i < 2 and i > 0:
            for k in range(i, j):
                shape[k] = shape[i - 1]
        i = j
    return shape


def presenter_list(exe, mp3, seconds, sprites, out):
    """Write the concat list that turns the sprites into a video track as long as the scene."""
    frames = int(math.ceil(seconds * FPS)) + 1
    mouth = mouth_track(_loudness(exe, mp3, frames), steps=max(k[0] for k in sprites) + 1)
    mouth += [0] * (frames - len(mouth))
    keys = []
    for f in range(frames):
        blink = (f % int(3.4 * FPS)) in (int(3.0 * FPS) + k for k in range(4))   # shut for 4 frames every ~3.4 s
        keys.append((mouth[f], not blink))
    lines, i = [], 0
    while i < frames:
        j = i
        while j < frames and keys[j] == keys[i]:
            j += 1
        lines.append(f"file '{sprites[keys[i]].as_posix()}'\nduration {(j - i) / FPS:.3f}\n")
        i = j
    lines.append(f"file '{sprites[keys[-1]].as_posix()}'\n")      # ffmpeg ignores the last duration
    out.write_text("".join(lines), encoding="utf-8")


def _run(cmd, what):
    cmd = [cmd[0], "-nostdin", *cmd[1:]]   # a background thread has no keyboard; ffmpeg must not wait for one
    try:
        done = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=SCENE_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise AssemblyError(f"ffmpeg took too long ({what}).") from None
    except OSError as e:
        raise AssemblyError(f"ffmpeg could not be started ({e}).") from None
    if done.returncode != 0:
        err = (done.stderr or b"").decode("utf-8", errors="replace").strip()
        logger.error("ffmpeg failed (%s), exit code %s: %s", what, done.returncode, err[-1500:])
        tail = " ".join(err.splitlines()[-3:])[:300] or "no message from ffmpeg"
        raise AssemblyError(f"ffmpeg could not build {what} (exit code {done.returncode}): {tail}")
    return done


def _prepare_image(src, dst):
    """Hand ffmpeg a plain 1280x720 RGB JPEG, whatever the original was (png, webp, odd colour modes)."""
    from PIL import Image, ImageOps
    with Image.open(src) as im:
        ImageOps.fit(im.convert("RGB"), (W, H), Image.LANCZOS).save(dst, "JPEG", quality=92)


def _scene_clip(exe, image, audio, seconds, chunks, index, out, work, zoom=True, presenter=None, language=None):
    # Slow zoom: the picture is scaled a little bigger (or smaller) every frame, then cut to the frame size.
    # This is much faster than ffmpeg's zoompan filter and looks the same.
    if zoom:
        grow = index % 2 == 0
        z = f"1+{ZOOM}*t/{seconds:.3f}" if grow else f"{1 + ZOOM}-{ZOOM}*t/{seconds:.3f}"
        first = (f"[0:v]scale=w='trunc({W}*({z})/2)*2':h=-2:eval=frame:flags=bicubic,crop={W}:{H},setsar=1,fps={FPS}[v0]")
    else:                                   # plain picture, no movement (the safe fallback)
        first = f"[0:v]setsar=1,fps={FPS}[v0]"
    graph = [first]
    cmd = [exe, "-y", "-hide_banner", "-loglevel", "error", "-loop", "1", "-framerate", str(FPS), "-i", str(image), "-i", str(audio)]
    last = "v0"
    first_caption = 2
    if presenter:                                        # input 2: the talking character, top right corner
        r = AVATAR_SIZE / 2
        if str(presenter).endswith(".mp4"):             # a real lip-synced clip: cut it to a circle
            cmd += ["-i", str(presenter)]
            graph.append(f"[2:v]fps={FPS},scale={AVATAR_SIZE}:{AVATAR_SIZE}:force_original_aspect_ratio=increase,crop={AVATAR_SIZE}:{AVATAR_SIZE},"
                         f"format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='if(lte(hypot(X-{r},Y-{r}),{r - 2}),255,0)'[pres]")
        else:
            cmd += ["-f", "concat", "-safe", "0", "-i", str(presenter)]
            graph.append("[2:v]fps=%d,format=rgba[pres]" % FPS)
        bx, by = W - AVATAR_SIZE - MARGIN, MARGIN       # a slight, slow sway so the presenter does not look frozen
        graph.append(f"[v0][pres]overlay=x='{bx}+2.5*sin(2*PI*t/3.3)':y='{by}+2*sin(2*PI*t/2.4+1)':eof_action=repeat[vp]")
        last, first_caption = "vp", 3
    for k, c in enumerate(chunks, 1):
        png = work / f"cap-{index}-{k}.png"
        h = caption_png(c["text"], png, language)
        cmd += ["-i", str(png)]
        graph.append(f"[{last}][{k + first_caption - 1}:v]overlay=x=0:y={H - h - 34}:enable='between(t,{c['start']:.2f},{c['end']:.2f})'[v{k}]")
        last = f"v{k}"
    graph.append(f"[{last}]format=yuv420p[v]")
    graph.append(f"[1:a]apad=pad_dur={TAIL}[a]")
    cmd += ["-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2", "-t", f"{seconds:.2f}", "-movflags", "+faststart", str(out)]
    try:
        _run(cmd, f"scene {index + 1}")
    except AssemblyError as first_error:
        if zoom:
            logger.warning("Scene %s failed (%s). Trying a still picture.", index + 1, first_error)
            _scene_clip(exe, image, audio, seconds, chunks, index, out, work, zoom=False, presenter=presenter, language=language)
        elif presenter:
            logger.warning("Scene %s failed (%s). Trying without the presenter.", index + 1, first_error)
            _scene_clip(exe, image, audio, seconds, chunks, index, out, work, zoom=False, presenter=None, language=language)
        else:
            raise


def _duration(exe, path):
    done = subprocess.run([exe, "-hide_banner", "-i", str(path)], capture_output=True, text=True)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", done.stderr or "")
    return round(int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]), 1) if m else None


def _pictures(job):
    _, items = img.load(job)
    ok = [i for i in items if i.get("status") == "ok" and i.get("file") and (img.image_dir(job) / i["file"]).exists()]
    if not ok:
        raise AssemblyError("There are no pictures for this blog. Make the pictures first.")
    return {i["slot"]: img.image_dir(job) / i["file"] for i in ok}, img.image_dir(job) / ok[0]["file"]


def build(job, scenes, progress=None):
    """Make generated_video/<job>/video.mp4. Returns {"file", "seconds", "bytes"}."""
    try:
        import PIL  # noqa: F401
    except ImportError:
        raise AssemblyError("Pillow is missing. Run: pip install pillow") from None
    exe = ffmpeg_exe()
    gender = voice.gender_of(job)
    for s in scenes:
        if voice_state(job, s, gender) != "ready":
            raise AssemblyError(f"Scene {s['n']} has no up-to-date voice. Make the voice first.")
    by_slot, fallback = _pictures(job)

    folder = video_dir(job)
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="blogvideo-") as tmp:
        work = Path(tmp)
        clips, scene_seconds = [], []
        sprites, presenter_label = None, "off"
        portrait, real_sync, synced, unsynced = None, lipsync.enabled(), 0, 0
        try:
            sprites, presenter_label = make_sprites(work, gender)
            if real_sync and presenter_mod.mode() == "portrait":
                portrait = presenter_mod.ensure_portrait(gender)
        except Exception:                           # the presenter is a bonus: never stop the video for it
            logger.exception("Job %s: could not make the presenter, building without it", job.pk)
        for i, s in enumerate(scenes):
            if progress:
                progress(f"Scene {i + 1} of {len(scenes)}")
            audio = s["audio"]
            mp3 = voice.voice_dir(job) / audio["file"]
            seconds = (_duration(exe, mp3) or float(audio["seconds"])) + TAIL   # the real length of the recording
            chunks = caption_chunks(audio.get("sentences", []), seconds)
            clip = work / f"scene-{i + 1}.mp4"
            still = work / f"picture-{i + 1}.jpg"
            _prepare_image(by_slot.get(s.get("image_slot"), fallback), still)
            presenter = None
            if portrait and real_sync:
                try:
                    if progress:
                        progress(f"Lip-sync, scene {i + 1} of {len(scenes)} (this takes a while)")
                    presenter = lipsync.clip_for(job, mp3, portrait)
                    synced += 1
                except Exception as e:             # fall back to the simple presenter for this scene
                    logger.warning("Job %s: lip-sync failed for scene %s: %s", job.pk, i + 1, e)
                    presenter = None
                    unsynced += 1
            if sprites and not presenter:
                try:
                    presenter = work / f"presenter-{i + 1}.txt"
                    presenter_list(exe, mp3, seconds, sprites, presenter)
                except Exception:
                    logger.exception("Job %s: presenter track for scene %s failed", job.pk, i + 1)
                    presenter = None
            _scene_clip(exe, still, mp3, seconds, chunks, i, clip, work, presenter=presenter, language=job.language)
            clips.append(clip)
            scene_seconds.append(round(seconds, 2))
        if progress:
            progress("Joining the scenes")
        listing = work / "list.txt"
        listing.write_text("".join(f"file '{c.as_posix()}'\n" for c in clips), encoding="utf-8")
        stamp = int(time.time())
        tmp_out = folder / f"build-{stamp}.tmp"
        _run([exe, "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
              "-c", "copy", "-movflags", "+faststart", "-f", "mp4", str(tmp_out)], "the final video")
        final = video_path(job, f"video-{stamp}.mp4")
        os.replace(tmp_out, final)              # a brand new name, so nothing can be holding it open
    _remove_old_videos(job, final.name)
    if synced:
        presenter_label += ", real lip-sync" + (f" on {synced} of {synced + unsynced} scenes (see the server log)" if unsynced else "")
    return {"file": final.name, "seconds": _duration(exe, final), "bytes": final.stat().st_size, "presenter": presenter_label, "scene_seconds": scene_seconds}