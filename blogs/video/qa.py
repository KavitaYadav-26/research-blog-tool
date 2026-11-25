"""Quality check of a built video. Everything here is measured from the real file, nothing is guessed.

check(...) returns a list of {"name", "ok", "blocking", "note"}. A failed *blocking* check stops the final approval.
"""
import re
import subprocess

from blogs.pipeline import languages
from blogs.video import assemble, voice


def _probe(exe, path):
    done = subprocess.run([exe, "-hide_banner", "-nostdin", "-i", str(path)], capture_output=True, text=True)
    return done.stderr or ""


def _mean_volume(exe, path):
    done = subprocess.run([exe, "-hide_banner", "-nostdin", "-i", str(path), "-vn", "-af", "volumedetect", "-f", "null", "-"],
                          capture_output=True, text=True)
    m = re.search(r"mean_volume:\s*(-?[\d.]+|-inf) dB", done.stderr or "")
    if not m:
        return None
    return -99.0 if m.group(1) == "-inf" else float(m.group(1))


def _item(name, ok, note, blocking=True):
    return {"name": name, "ok": bool(ok), "blocking": blocking, "note": note}


def check(job, scenes, render):
    path = assemble.video_path(job, render.get("file"))
    if not path.exists():
        return [_item("Video file", False, "The video file is missing. Build it again.")]
    exe = assemble.ffmpeg_exe()
    info = _probe(exe, path)
    out = [_item("Video file", path.stat().st_size > 100_000, f"{round(path.stat().st_size / 1_000_000, 1)} MB")]

    has_video, has_audio = bool(re.search(r"Stream #.*Video:", info)), bool(re.search(r"Stream #.*Audio:", info))
    out.append(_item("Picture and sound", has_video and has_audio,
                     "Both are in the file." if has_video and has_audio else "The file is missing its " + ("picture." if not has_video else "sound.")))

    m = re.search(r"Video:.*?,\s*(\d{3,4})x(\d{3,4})", info)
    size_ok = bool(m) and (int(m[1]), int(m[2])) == (assemble.W, assemble.H)
    out.append(_item("Size", size_ok, f"{m[1]}x{m[2]}" if m else "Could not read the size."))

    spoken = sum(float((s.get("audio") or {}).get("seconds") or 0) for s in scenes)
    real = assemble._duration(exe, path) or 0
    expected = spoken + assemble.TAIL * len(scenes)
    out.append(_item("Length matches the voice", abs(real - expected) <= max(2.0, 0.03 * expected),
                     f"video {real:.0f}s, voice {spoken:.0f}s (+{assemble.TAIL * len(scenes):.0f}s pauses)"))

    gender = voice.gender_of(job)
    stale = [s["n"] for s in scenes if assemble.voice_state(job, s, gender) != "ready"]
    out.append(_item("Voice matches the script", not stale,
                     "Every scene voice matches its text." if not stale else "Scene(s) " + ", ".join(map(str, stale)) + " changed after the voice was made."))

    no_caption = [s["n"] for s in scenes if not (s.get("audio") or {}).get("sentences")]
    out.append(_item("Subtitles", not no_caption,
                     "Every scene has timed subtitles." if not no_caption else "No subtitle timing for scene(s) " + ", ".join(map(str, no_caption)) + "."))

    if assemble.needs_shaping(" ".join(s.get("narration", "") for s in scenes)):
        shaped = assemble.complex_text_ok()
        out.append(_item("Subtitle letters", shaped,
                         "Subtitle letters are joined correctly." if shaped else
                         "This Pillow cannot join Indian letters (no libraqm), so subtitles may look broken. Watch the video; see the note about libraqm.",
                         blocking=False))

    level = _mean_volume(exe, path)
    out.append(_item("Sound is not silent", level is not None and level > -45,
                     f"average level {level:.0f} dB" if level is not None else "Could not measure the sound."))

    issues = sum(len(s.get("issues", [])) for s in scenes)
    out.append(_item("Facts in the script", not issues,
                     "Every sentence matches the verified facts." if not issues else f"{issues} sentence(s) use a number or name the facts do not contain. Check them before approving.",
                     blocking=False))
    return out


def passed(checks):
    """True only when the checks really ran. An empty list means "never checked", which is not a pass."""
    return bool(checks) and all(c["ok"] or not c["blocking"] for c in checks)