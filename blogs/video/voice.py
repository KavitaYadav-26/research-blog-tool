"""Phase 2, step 4: turn each approved scene's narration into a voice recording.

Uses the free Microsoft Edge neural voices through the `edge-tts` package (no account, no key).
One MP3 per scene is saved to generated_video/<job id>/scene-<n>.mp3, together with the time of every
sentence, which the video step will use to place the pictures and the subtitles.

A scene is only recorded again when its text (or the voice) changed, so running this twice is cheap.
The client chooses the language of the blog and, on the video page, Female or Male. The voice is the one of that
language and gender, set in config/settings/pipeline.py (LANGUAGES; the English ones also by VIDEO_VOICE_FEMALE / _MALE).
List all voices:  py -m edge_tts --list-voices
"""
import asyncio
import hashlib
import logging
import os
import re
import time

from django.conf import settings

from blogs.models import Video
from blogs.pipeline import languages

logger = logging.getLogger(__name__)

GENDERS = ("female", "male")
DEFAULT_GENDER = "female"                               # the voices of every language are set in config/settings/pipeline.py
RATE = os.environ.get("VIDEO_VOICE_RATE", "+0%")      # for example -10% is slower, +10% is faster
TICKS_PER_SECOND = 10_000_000                           # edge-tts gives times in units of 100 nanoseconds
MP3_BYTES_PER_SECOND = 48_000 / 8                       # the service sends 48 kbps mono MP3
TRIES = 3

# Written form -> how it should be spoken. Add words here when the voice says one wrongly.
PRONUNCIATION = {
    r"\bBCE\b": "B C E",
    r"\bCE\b": "C E",
    r"\bAD\b": "A D",
    r"\bUNESCO\b": "Unesco",
    r"&": " and ",
}


class VoiceError(Exception):
    """The voice could not be made. The message is safe to show."""


def clean_gender(gender):
    """'female' or 'male'. Anything else becomes the default."""
    g = str(gender or "").strip().lower()
    return g if g in GENDERS else DEFAULT_GENDER


def voice_name(gender=None, language=None):
    """The Edge voice for this gender in this language (the language of the blog)."""
    return languages.info(language)["voices"].get(clean_gender(gender), "")


def voices_for(language):
    return {g: voice_name(g, language) for g in GENDERS}


def gender_of(job):
    """The voice the client picked for this job's video."""
    value = Video.objects.filter(job=job).values_list("voice_gender", flat=True).first()
    return clean_gender(value)


def voice_dir(job):
    return settings.BASE_DIR / "generated_video" / str(job.pk)


def speakable(text, language=None):
    out = text
    if languages.is_english(language):                  # the word list below is English only
        for pattern, spoken in PRONUNCIATION.items():
            out = re.sub(pattern, spoken, out)
    else:
        out = out.replace("&", " ")
    return re.sub(r"\s+", " ", out).strip()


async def _synthesize(text, voice):
    import edge_tts
    audio, sentences = bytearray(), []
    async for chunk in edge_tts.Communicate(text, voice, rate=RATE).stream():
        if chunk["type"] == "audio":
            audio += chunk["data"]
        elif chunk["type"] in ("SentenceBoundary", "WordBoundary"):
            start = chunk["offset"] / TICKS_PER_SECOND
            sentences.append({"text": chunk["text"], "start": round(start, 2),
                              "end": round(start + chunk["duration"] / TICKS_PER_SECOND, 2)})
    if not audio:
        raise VoiceError("The voice service returned no sound.")
    return bytes(audio), sentences


def synthesize(text, voice=None):
    """Returns (mp3 bytes, [{text, start, end}]). Tries a few times because the free service sometimes drops."""
    voice = voice or voice_name()
    try:
        import edge_tts  # noqa: F401
    except ImportError:
        raise VoiceError("The voice package is missing. Run: pip install edge-tts") from None
    last = None
    for attempt in range(1, TRIES + 1):
        try:
            return asyncio.run(_synthesize(text, voice))
        except VoiceError:
            raise
        except Exception as e:
            last = e
            logger.warning("Voice attempt %s failed: %s", attempt, e)
            if attempt < TRIES:
                time.sleep(3)
    raise VoiceError(f"Could not reach the voice service ({str(last)[:160]}). Check the internet and the voice name.")


def _digest(text, gender=None, language=None):
    return hashlib.md5(f"{voice_name(gender, language)}|{RATE}|{text}".encode("utf-8")).hexdigest()


def make_voice(job, force=False, allow_unapproved=False, progress=None):
    """Record every scene that needs it. Returns a list of {n, heading, seconds, state}."""
    video = Video.objects.filter(job=job).first()
    if not video or not (video.script or {}).get("scenes"):
        raise VoiceError("There is no script yet. Write the script on the page first.")
    if video.status != Video.Status.SCRIPT_APPROVED and not allow_unapproved:
        raise VoiceError("Approve the script on the page first (or add --allow-unapproved to test).")

    gender = clean_gender(video.voice_gender)
    language = languages.clean(job.language)
    voice_id = voice_name(gender, language)
    if not voice_id:
        raise VoiceError(f"There is no {gender} voice for {languages.info(language)['name']}. The blog is fine, but the video needs a voice: "
                         "run 'python manage.py refresh_languages', or give it a close language's voice in VOICE_FALLBACKS in config/settings/pipeline.py "
                         "(for example \"tulu\": \"kn\"), or add its voice names to LANGUAGES.")
    folder = voice_dir(job)
    folder.mkdir(parents=True, exist_ok=True)
    scenes = video.script["scenes"]
    report = []
    for s in scenes:
        text = speakable(s["narration"], language)
        digest = _digest(text, gender, language)
        old = s.get("audio") or {}
        if not force and old.get("digest") == digest and (folder / old.get("file", "?")).exists():
            report.append({"n": s["n"], "heading": s["heading"], "seconds": old["seconds"], "state": "already done"})
            continue
        if progress:
            progress(f"Recording scene {s['n']} ({s['heading']})...")
        audio, sentences = synthesize(text, voice_id)
        name = f"scene-{s['n']}.mp3"
        (folder / name).write_bytes(audio)
        seconds = round(len(audio) / MP3_BYTES_PER_SECOND, 1)
        s["audio"] = {"file": name, "seconds": seconds, "voice": voice_id, "gender": gender, "digest": digest, "sentences": sentences}
        video.script = {**video.script, "scenes": scenes}
        video.save(update_fields=["script", "updated_at"])  # saved scene by scene, so a failure keeps the finished ones
        report.append({"n": s["n"], "heading": s["heading"], "seconds": seconds, "state": "recorded"})
    return report