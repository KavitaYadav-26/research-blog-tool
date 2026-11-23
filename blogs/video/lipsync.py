"""Real lip-sync with a local Wav2Lip install (free, runs on your own GPU).

Turn it on in .env:
    LIPSYNC_PROVIDER=wav2lip
    WAV2LIP_DIR=C:\\tools\\Wav2Lip                   (the folder that holds inference.py)
    WAV2LIP_PYTHON=C:\\tools\\Wav2Lip\\venv\\Scripts\\python.exe   (the python of that separate environment)
    WAV2LIP_CHECKPOINT=C:\\tools\\Wav2Lip\\checkpoints\\wav2lip_gan.pth   (optional, this is the default)

Everything is optional: when it is off, or a scene fails, the video falls back to the normal presenter.
A clip is made once per (picture + voice) and reused, so building again is fast.
"""
import hashlib
import logging
import os
import subprocess
from pathlib import Path

from blogs.video import voice

logger = logging.getLogger(__name__)
TIMEOUT = int(os.environ.get("WAV2LIP_TIMEOUT", "900"))          # seconds allowed for one scene


class LipsyncError(Exception):
    pass


def provider():
    return os.environ.get("LIPSYNC_PROVIDER", "").strip().lower()


def enabled():
    return provider() == "wav2lip"


def _dir():
    return Path(os.environ.get("WAV2LIP_DIR", "")).expanduser()


def _python():
    return os.environ.get("WAV2LIP_PYTHON") or "python"


def _checkpoint():
    return os.environ.get("WAV2LIP_CHECKPOINT") or str(_dir() / "checkpoints" / "wav2lip_gan.pth")


def problem():
    """Why it cannot run, or None when it looks ready."""
    if not enabled():
        return "off"
    if not (_dir() / "inference.py").is_file():
        return "WAV2LIP_DIR does not hold inference.py"
    if not Path(_checkpoint()).is_file():
        return "the Wav2Lip checkpoint file was not found"
    return None


def _cache_dir(job):
    d = voice.voice_dir(job) / "lipsync"
    d.mkdir(parents=True, exist_ok=True)
    return d


def clip_for(job, mp3, portrait):
    """Path of a talking-head mp4 for this voice + picture. Raises LipsyncError."""
    why = problem()
    if why:
        raise LipsyncError(why)
    mp3, portrait = Path(mp3), Path(portrait)
    key = hashlib.sha1(mp3.read_bytes() + portrait.read_bytes()).hexdigest()[:16]
    out = _cache_dir(job) / f"{key}.mp4"
    if out.is_file() and out.stat().st_size > 0:
        return out
    tmp = _cache_dir(job) / f"{key}.part.mp4"
    cmd = [_python(), "inference.py", "--checkpoint_path", _checkpoint(), "--face", str(portrait),
           "--audio", str(mp3), "--outfile", str(tmp), "--resize_factor", "1", "--pads", "0", "10", "0", "0", "--nosmooth"]
    try:
        r = subprocess.run(cmd, cwd=str(_dir()), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise LipsyncError(f"Wav2Lip took longer than {TIMEOUT} seconds") from None
    except OSError as e:
        raise LipsyncError(f"could not start Wav2Lip: {e}") from None
    if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
        tail = (r.stderr or r.stdout or "").strip().splitlines()[-4:]
        raise LipsyncError("Wav2Lip failed (exit %s): %s" % (r.returncode, " | ".join(tail)))
    os.replace(tmp, out)
    return out