"""Languages a blog and its video can be made in. There is no fixed limit.

* The blog itself can be written in ANY language the AI model knows: the client just types it (or picks a suggestion).
* The voice comes from Microsoft Edge's voice list. That list (about 140 languages) is downloaded once and kept in
  generated_video/edge_voices.json, so every language it covers appears as a suggestion with its voices.
  Refresh it any time:  python manage.py refresh_languages
* LANGUAGES in config/settings/pipeline.py holds the hand-checked ones (headings, voices). They win over the downloaded list.
* A language without any voice still gets a blog; only the video needs a voice (add one in LANGUAGES).
"""
import json
import logging
import re
import threading
import time
import unicodedata

from django.conf import settings

logger = logging.getLogger(__name__)

KEYS = ("intro", "conclusion", "sources")
_cache = {"mtime": None, "data": {}}
_state = {"running": False, "last_try": 0.0}


def _cache_path():
    return settings.BASE_DIR / "generated_video" / "edge_voices.json"


def refresh_voices():
    """Download Edge's voice list (needs internet and the edge-tts package). Returns how many voices were saved."""
    import asyncio
    import edge_tts
    voices = asyncio.run(edge_tts.list_voices())
    slim = [{"ShortName": v["ShortName"], "Gender": v["Gender"], "Locale": v["Locale"], "FriendlyName": v.get("FriendlyName", "")}
            for v in voices]
    path = _cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(slim, ensure_ascii=False), encoding="utf-8")
    return len(slim)


def _build(voices):
    """{code: {name, voices: {female, male}}} from Edge's list."""
    found = {}
    for v in voices:
        locale, short, gender = v.get("Locale", ""), v.get("ShortName", ""), str(v.get("Gender", "")).lower()
        if not locale or not short or gender not in ("female", "male"):
            continue
        code = locale.split("-")[0].lower()
        m = re.search(r" - ([^(]+)", v.get("FriendlyName", ""))
        entry = found.setdefault(code, {"name": (m.group(1).strip() if m else code.upper()), "options": {}})
        entry["options"].setdefault(gender, []).append((not locale.endswith("-IN"), locale, short))   # Indian voices first
    return {code: {"name": e["name"], "voices": {g: sorted(o)[0][2] for g, o in e["options"].items()}}
            for code, e in found.items()}


def _dynamic():
    path = _cache_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    if _cache["mtime"] != mtime:
        try:
            data = _build(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            data = {}
        _cache.update(mtime=mtime, data=data)
    return _cache["data"]


def _background_refresh():
    try:
        refresh_voices()
    except Exception as e:                      # no internet or no edge-tts: the built-in languages still work
        logger.info("Could not download the voice list: %s", e)
    finally:
        _state["running"] = False


def _maybe_refresh():
    """Download the voice list in the background when there is none yet or it is a week old."""
    try:
        fresh = time.time() - _cache_path().stat().st_mtime < 7 * 86400
    except OSError:
        fresh = False
    if fresh or _state["running"] or time.time() - _state["last_try"] < 600:
        return
    _state.update(running=True, last_try=time.time())
    threading.Thread(target=_background_refresh, daemon=True).start()


def table():
    """{code: info} of every known language: the downloaded Edge list, with the hand-checked ones on top."""
    t = {}
    for code, d in _dynamic().items():
        t[code] = {"name": d["name"], "native": d["name"], "script": "", "intro": None, "conclusion": None,
                   "sources": None, "voices": d["voices"]}
    t.update(settings.LANGUAGES)
    return t


def _plain(text):
    """Letters (with their vowel signs), digits, spaces, - ( ) ' only. \\w would reject the vowel signs of Indian scripts."""
    return bool(text) and all(unicodedata.category(ch)[0] in "LMN" or ch in " -()'_" for ch in text)


def resolve(value):
    """The code of a language typed by a person: 'hi', 'Hindi' or 'हिन्दी' all give 'hi'. A language we have no
    list entry for (the model may still know it) is kept as the typed text, in lower case."""
    text = str(value or "").strip().lower()
    if not text or len(text) > 40 or not _plain(text):
        return settings.DEFAULT_LANGUAGE
    t = table()
    if text in t:
        return text
    for code, i in t.items():
        if text in (i["name"].lower(), i["native"].lower()):
            return code
    return text


def clean(code):
    return resolve(code)


def valid_input(value):
    text = str(value or "").strip()
    return 0 < len(text) <= 40 and _plain(text)


def info(code):
    c = resolve(code)
    t = table()
    if c in t:
        entry = t[c]
    else:
        name = c.title()
        entry = {"name": name, "native": name, "script": "", "intro": None, "conclusion": None, "sources": None, "voices": {}}
    target = getattr(settings, "VOICE_FALLBACKS", {}).get(c)           # no voice of its own: borrow a close language's
    if target and target in t and any(g not in entry["voices"] for g in ("female", "male")):
        entry = dict(entry, voices={**t[target]["voices"], **entry["voices"]}, voice_from=t[target]["name"])
    return entry


def is_english(code):
    return resolve(code) == "en"


def html_code(code):
    """A value that is safe for lang="" and srclang="" (a real code, or 'und')."""
    c = resolve(code)
    return c if re.fullmatch(r"[a-z]{2,3}", c) else "und"


def _short(text):
    t = re.sub(r"[#\r\n\[\]]+", " ", str(text or "")).strip()
    return t[:40] if t else ""


def labels(code, outline=None):
    """The fixed headings: 'intro', 'conclusion', 'sources'. From the language entry, else the ones the AI wrote
    in the outline (for languages with no entry), else English."""
    i = info(code)
    from_outline = (outline or {}).get("labels") or {}
    return {k: i.get(k) or _short(from_outline.get(k)) or settings.LANGUAGES["en"][k] for k in KEYS}


def has_builtin_labels(code):
    i = info(code)
    return all(i.get(k) for k in KEYS)


def skip_headings(lab=None):
    """Headings (lower case, any language) of parts that are not a topic section, so no picture is drawn for them."""
    names = {i[k].strip().lower() for i in settings.LANGUAGES.values() for k in ("conclusion", "sources")}
    for k in ("conclusion", "sources"):
        if lab and lab.get(k):
            names.add(lab[k].strip().lower())
    return names


def sources_headings(lab=None):
    names = {i["sources"].strip().lower() for i in settings.LANGUAGES.values()}
    if lab and lab.get("sources"):
        names.add(lab["sources"].strip().lower())
    return names


def choices():
    """[(code, native, name)] for the suggestions in the page: the hand-checked ones, then the rest by name."""
    _maybe_refresh()
    t = table()
    first = [(c, i["native"], i["name"]) for c, i in settings.LANGUAGES.items()]
    rest = sorted(((c, i["native"], i["name"]) for c, i in t.items() if c not in settings.LANGUAGES), key=lambda r: r[2])
    return first + rest


def rule(code, outline=False):
    """The language instruction added to a prompt. Empty for English (the prompts are already English)."""
    if is_english(code):
        return ""
    i = info(code)
    who = i["name"] if i["native"] == i["name"] else f"{i['name']} ({i['native']})"
    text = (
        f"\nLANGUAGE: Write everything the reader will see or hear in {who}, in its normal script. "
        f"The facts are in English: carry their meaning over faithfully and do not add or change anything. "
        f"Write every number with the digits 0-9 (for example 1200), never with {i['name']} digits. "
        f"Write names of people and places the way {i['name']} readers know them. "
        f"Use natural, simple {i['name']} the way a good writer would, not a word-for-word translation."
    )
    if outline:
        text += (' Also add one more key "slug" to the JSON: 2 to 6 English words in lower case joined with hyphens '
                 'that describe the topic (it becomes the web address).')
        if not has_builtin_labels(code):
            text += (f' Also add the key "labels": {{"intro": ..., "conclusion": ..., "sources": ...}} with the words '
                     f'Introduction, Conclusion and Sources written in {i["name"]} (one or two words each).')
    return text + "\n"


def script_of(text):
    """The writing system most letters of this text belong to: 'LATIN', 'DEVANAGARI', 'CJK', 'ARABIC' ..."""
    counts = {}
    for ch in str(text or ""):
        if ch.isalpha():
            try:
                word = unicodedata.name(ch).split()[0]
            except ValueError:
                continue
            word = "CJK" if word in ("CJK", "HIRAGANA", "KATAKANA", "BOPOMOFO") else word
            counts[word] = counts.get(word, 0) + 1
    return max(counts, key=counts.get) if counts else "LATIN"