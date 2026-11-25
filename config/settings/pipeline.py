"""Pipeline settings.

Every value here can be overridden from the environment (.env). Only the LLM
settings are required; everything else has a default. A blank value in .env
(for example `MAX_DISCOVERY_ROUNDS=`) means "use the default".
"""
from django.core.exceptions import ImproperlyConfigured

from .base import env


def _int(name, default):
    raw = env(name)
    if raw in (None, ""):
        return default
    try:
        return int(raw)
    except ValueError:
        raise ImproperlyConfigured(f"{name} must be a whole number, got {raw!r}.") from None


def _list(name, default):
    raw = env(name)
    if raw in (None, ""):
        raw = default
    return [v.strip().lower() for v in raw.split(",") if v.strip()]


# --- LLM ---
XKIRO_API_KEY = env("XKIRO_API_KEY")
LLM_BASE_URL = env("LLM_BASE_URL", required=True)
LLM_MODEL = env("LLM_MODEL", required=True)
LLM_TIMEOUT = _int("LLM_TIMEOUT", 120)
LLM_MAX_TOKENS = _int("LLM_MAX_TOKENS", 4000)
LLM_RETRIES = _int("LLM_RETRIES", 5)
LLM_RETRY_DELAY = _int("LLM_RETRY_DELAY", 20)
JSON_RETRIES = _int("JSON_RETRIES", 2)

# --- Web search and page reading ---
SEARCH_RETRIES = _int("SEARCH_RETRIES", 3)
SEARCH_RETRY_DELAY = _int("SEARCH_RETRY_DELAY", 3)
SEARCH_RESULTS_PER_QUERY = _int("SEARCH_RESULTS_PER_QUERY", 5)
SEARCH_MAX_PAGES = _int("SEARCH_MAX_PAGES", 6)
SEARCH_MAX_PAGES_DEEP = _int("SEARCH_MAX_PAGES_DEEP", 10)
PAGE_MAX_CHARS = _int("PAGE_MAX_CHARS", 3000)
BLOCKED_DOMAINS = _list(
    "BLOCKED_DOMAINS",
    "facebook.com,instagram.com,youtube.com,pinterest.com,quora.com,reddit.com,tiktok.com,twitter.com,x.com",
)

# --- Source credibility (0 to 100) ---
CREDIBILITY_HIGH = _int("CREDIBILITY_HIGH", 90)
CREDIBILITY_MEDIUM = _int("CREDIBILITY_MEDIUM", 65)
CREDIBILITY_DEFAULT = _int("CREDIBILITY_DEFAULT", 40)
CREDIBLE_SUFFIXES = _list("CREDIBLE_SUFFIXES", ".gov,.gov.in,.nic.in,.edu,.ac.in,.ac.uk")
CREDIBLE_DOMAINS = _list("CREDIBLE_DOMAINS", "unesco.org,archive.org,britannica.com,jstor.org")
MEDIUM_DOMAINS = _list("MEDIUM_DOMAINS", "wikipedia.org")
MIN_SOURCE_CREDIBILITY = _int("MIN_SOURCE_CREDIBILITY", 65)
MIN_INDEPENDENT_SOURCES = _int("MIN_INDEPENDENT_SOURCES", 2)

# --- Topic and item discovery ---
DEFAULT_ITEM_COUNT = _int("DEFAULT_ITEM_COUNT", 5)
MIN_ITEM_COUNT = _int("MIN_ITEM_COUNT", 2)
MAX_ITEM_COUNT = _int("MAX_ITEM_COUNT", 20)
ANCIENT_CANDIDATE_MULTIPLIER = _int("ANCIENT_CANDIDATE_MULTIPLIER", 2)
MIN_CANDIDATES = _int("MIN_CANDIDATES", 5)
MAX_CANDIDATES = _int("MAX_CANDIDATES", 20)
MAX_DISCOVERY_ROUNDS = _int("MAX_DISCOVERY_ROUNDS", 2)
REFILL_BATCH_MULTIPLIER = _int("REFILL_BATCH_MULTIPLIER", 2)
REFILL_MIN_BATCH = _int("REFILL_MIN_BATCH", 4)
REFILL_MAX_BATCH = _int("REFILL_MAX_BATCH", 10)
REFILL_QUERY_COUNT = _int("REFILL_QUERY_COUNT", 3)
EXAMINED_CONTEXT_LIMIT = _int("EXAMINED_CONTEXT_LIMIT", 30)

# --- Dating ---
ANCIENT_CUTOFF_YEAR = _int("ANCIENT_CUTOFF_YEAR", 600)
LATER_SECTION_MAX = _int("LATER_SECTION_MAX", 3)
DATE_YEAR_MIN = _int("DATE_YEAR_MIN", -10000)
DATE_YEAR_MAX = _int("DATE_YEAR_MAX", 2100)



# --- Research plan ---
# Safety ceiling only (protects time and token quota). The AI decides the real number of sections from the topic.
# The old .env name PLAN_MAX_ASPECTS (often left at 3) is ignored on purpose: the topic decides the section count.
PLAN_MAX_ASPECTS = _int("PLAN_ASPECT_CEILING", 12)
PLAN_QUERIES_PER_ASPECT = _int("PLAN_QUERIES_PER_ASPECT", 2)


# --- Research ---
RESEARCH_MAX_FACTS = _int("RESEARCH_MAX_FACTS", 8)
RESEARCH_MIN_VERIFIED = _int("RESEARCH_MIN_VERIFIED", 2)
RESEARCH_MAX_ROUNDS = _int("RESEARCH_MAX_ROUNDS", 2)
RESEARCH_FOLLOWUP_QUERY_COUNT = _int("RESEARCH_FOLLOWUP_QUERY_COUNT", 2)

RESEARCH_CORROBORATE_MAX = _int("RESEARCH_CORROBORATE_MAX", 4)
RESEARCH_CORROBORATE_QUERY_WORDS = _int("RESEARCH_CORROBORATE_QUERY_WORDS", 12)

# --- Outline ---
OUTLINE_MIN_FACTS_PER_ITEM = _int("OUTLINE_MIN_FACTS_PER_ITEM", 2)
OUTLINE_MAX_FACTS_PER_ITEM = _int("OUTLINE_MAX_FACTS_PER_ITEM", 12)
OUTLINE_MAX_SECTIONS = _int("OUTLINE_MAX_SECTIONS", 12)

# --- Writing ---
WRITE_WORDS_SHORT = _int("WRITE_WORDS_SHORT", 120)   # words per section when job.length is "short"
WRITE_WORDS_LONG = _int("WRITE_WORDS_LONG", 250)     # words per section when job.length is "long"
WRITE_INTRO_WORDS = _int("WRITE_INTRO_WORDS", 80)
WRITE_CONCLUSION_WORDS = _int("WRITE_CONCLUSION_WORDS", 80)
WRITE_MAX_RETRIES = _int("WRITE_MAX_RETRIES", 1)     # rewrites when a section breaks the rules



# --- Images ---
IMAGE_RETRIES = _int("IMAGE_RETRIES", 2)
IMAGE_MAX_WAIT = _int("IMAGE_MAX_WAIT", 60)

# --- Publish package (SEO page) ---
SITE_URL = (env("SITE_URL") or "").rstrip("/")   # where you will upload it, e.g. https://example.com/blog (optional)
AUTHOR_NAME = env("AUTHOR_NAME") or ""           # shown in the page's structured data (optional)


# --- Video (Phase 2) ---
VIDEO_WORDS_PER_SCENE = _int("VIDEO_WORDS_PER_SCENE", 60)   # spoken words per scene (about 25 seconds)
VIDEO_MAX_RETRIES = _int("VIDEO_MAX_RETRIES", 1)            # rewrites of a scene that breaks the fact rules
# The voice behind the Female / Male choice on the page (any Edge voice name; list them: py -m edge_tts --list-voices).
# .env can still override them. The old VIDEO_VOICE name is read for the female voice.
VIDEO_VOICE_FEMALE = env("VIDEO_VOICE_FEMALE") or env("VIDEO_VOICE") or "en-IN-NeerjaNeural"
VIDEO_VOICE_MALE = env("VIDEO_VOICE_MALE") or "en-IN-PrabhatNeural"
VIDEO_WORDS_PER_SECOND = 2.5                                 # used only to estimate the length


# --- Languages (the client picks one for each blog; the video follows it) ---
# Each entry: name in English, name in its own script, three fixed headings, the script (used to find a font for the
# subtitles) and the two Edge voices. To add a language, add one entry. Voices: py -m edge_tts --list-voices
DEFAULT_LANGUAGE = "en"
LANGUAGES = {
    "en": {"name": "English", "native": "English", "script": "", "intro": "Introduction", "conclusion": "Conclusion", "sources": "Sources",
           "voices": {"female": VIDEO_VOICE_FEMALE, "male": VIDEO_VOICE_MALE}},
    "hi": {"name": "Hindi", "native": "हिन्दी", "script": "Devanagari", "intro": "परिचय", "conclusion": "निष्कर्ष", "sources": "स्रोत",
           "voices": {"female": "hi-IN-SwaraNeural", "male": "hi-IN-MadhurNeural"}},
    "mr": {"name": "Marathi", "native": "मराठी", "script": "Devanagari", "intro": "परिचय", "conclusion": "निष्कर्ष", "sources": "स्रोत",
           "voices": {"female": "mr-IN-AarohiNeural", "male": "mr-IN-ManoharNeural"}},
    "gu": {"name": "Gujarati", "native": "ગુજરાતી", "script": "Gujarati", "intro": "પરિચય", "conclusion": "નિષ્કર્ષ", "sources": "સ્ત્રોત",
           "voices": {"female": "gu-IN-DhwaniNeural", "male": "gu-IN-NiranjanNeural"}},
    "bn": {"name": "Bengali", "native": "বাংলা", "script": "Bengali", "intro": "ভূমিকা", "conclusion": "উপসংহার", "sources": "সূত্র",
           "voices": {"female": "bn-IN-TanishaaNeural", "male": "bn-IN-BashkarNeural"}},
    "ta": {"name": "Tamil", "native": "தமிழ்", "script": "Tamil", "intro": "அறிமுகம்", "conclusion": "முடிவுரை", "sources": "ஆதாரங்கள்",
           "voices": {"female": "ta-IN-PallaviNeural", "male": "ta-IN-ValluvarNeural"}},
    "te": {"name": "Telugu", "native": "తెలుగు", "script": "Telugu", "intro": "పరిచయం", "conclusion": "ముగింపు", "sources": "మూలాలు",
           "voices": {"female": "te-IN-ShrutiNeural", "male": "te-IN-MohanNeural"}},
    "kn": {"name": "Kannada", "native": "ಕನ್ನಡ", "script": "Kannada", "intro": "ಪರಿಚಯ", "conclusion": "ತೀರ್ಮಾನ", "sources": "ಮೂಲಗಳು",
           "voices": {"female": "kn-IN-SapnaNeural", "male": "kn-IN-GaganNeural"}},
    "ml": {"name": "Malayalam", "native": "മലയാളം", "script": "Malayalam", "intro": "ആമുഖം", "conclusion": "ഉപസംഹാരം", "sources": "ഉറവിടങ്ങൾ",
           "voices": {"female": "ml-IN-SobhanaNeural", "male": "ml-IN-MidhunNeural"}},
}

# A language that Edge has no voice for reads with the voice of a close language instead (the words are read with that
# language's sounds, so it is near but not perfect). Left side: what the client typed, in lower case. Right side: a code
# from LANGUAGES or from the downloaded list. Add your own, for example "tulu": "kn".
VOICE_FALLBACKS = {
    "bhojpuri": "hi", "maithili": "hi", "awadhi": "hi", "magahi": "hi", "haryanvi": "hi", "rajasthani": "hi",
    "marwari": "hi", "chhattisgarhi": "hi", "garhwali": "hi", "kumaoni": "hi", "bundeli": "hi", "braj": "hi",
    "konkani": "mr", "tulu": "kn", "kashmiri": "ur", "sindhi": "ur", "assamese": "bn", "odia": "bn", "oriya": "bn",
}