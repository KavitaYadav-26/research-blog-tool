"""Real lip-sync: a talking-head clip made from the presenter's picture and the voice, with a local install of
SadTalker or Wav2Lip (both free, both run on your own computer; a graphics card makes them fast).

SadTalker (recommended: the head moves, the eyes blink, the face shows expression; no hands):
    LIPSYNC_PROVIDER=sadtalker
    SADTALKER_DIR=C:\\tools\\SadTalker                          (the folder that holds inference.py and checkpoints/)
    SADTALKER_PYTHON=C:\\tools\\SadTalker\\venv\\Scripts\\python.exe   (the python of that separate environment)
  Optional:  SADTALKER_SIZE=256 or 512 (512 is sharper and slower)   SADTALKER_ENHANCER=gfpgan (sharper face, slower)
             SADTALKER_STILL=1 (less head movement)   SADTALKER_EXTRA="--pose_style 3"   SADTALKER_TIMEOUT=1800

Wav2Lip (only the lips move):
    LIPSYNC_PROVIDER=wav2lip
    WAV2LIP_DIR=C:\\tools\\Wav2Lip                   (the folder that holds inference.py)
    WAV2LIP_PYTHON=C:\\tools\\Wav2Lip\\venv\\Scripts\\python.exe
    WAV2LIP_CHECKPOINT=C:\\tools\\Wav2Lip\\checkpoints\\wav2lip_gan.pth   (optional, this is the default)

Everything is optional: when it is off, or a scene fails, the video falls back to the normal presenter.
A clip is made once per (picture + voice + settings) and reused, so building again is fast.
"""
import hashlib
import logging
import os
import shlex
import shutil
import subprocess
from pathlib import Path

from blogs.video import voice

logger = logging.getLogger(__name__)
PROVIDERS = ("sadtalker", "wav2lip")


class LipsyncError(Exception):
    pass


def provider():
    return os.environ.get("LIPSYNC_PROVIDER", "").strip().lower()


def enabled():
    return provider() in PROVIDERS


def _timeout():
    name = "SADTALKER_TIMEOUT" if provider() == "sadtalker" else "WAV2LIP_TIMEOUT"
    try:
        return int(os.environ.get(name, "1800" if provider() == "sadtalker" else "900"))
    except ValueError:
        return 900


def _dir():
    name = "SADTALKER_DIR" if provider() == "sadtalker" else "WAV2LIP_DIR"
    return Path(os.environ.get(name, "")).expanduser()


def _python():
    name = "SADTALKER_PYTHON" if provider() == "sadtalker" else "WAV2LIP_PYTHON"
    return os.environ.get(name) or "python"


def _checkpoint():
    return os.environ.get("WAV2LIP_CHECKPOINT") or str(_dir() / "checkpoints" / "wav2lip_gan.pth")


def _ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg") or "ffmpeg"


def problem():
    """Why it cannot run, or None when it looks ready."""
    if not enabled():
        return "off"
    if not (_dir() / "inference.py").is_file():
        return f"{'SADTALKER_DIR' if provider() == 'sadtalker' else 'WAV2LIP_DIR'} does not hold inference.py"
    if provider() == "sadtalker":
        ck = _dir() / "checkpoints"
        if not ck.is_dir() or not any(ck.iterdir()):
            return "the SadTalker checkpoints folder is empty (download the models, see the SadTalker readme)"
    elif not Path(_checkpoint()).is_file():
        return "the Wav2Lip checkpoint file was not found"
    return None


def _cache_dir(job):
    d = voice.voice_dir(job) / "lipsync"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _settings_key():
    names = ("SADTALKER_SIZE", "SADTALKER_ENHANCER", "SADTALKER_STILL", "SADTALKER_EXTRA") if provider() == "sadtalker" else ()
    return provider() + "|" + "|".join(os.environ.get(n, "") for n in names)


def _to_wav(mp3, wav):
    r = subprocess.run([_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(mp3), "-ac", "1", "-ar", "16000", str(wav)],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if r.returncode != 0 or not Path(wav).is_file():
        raise LipsyncError("could not convert the voice to wav: " + (r.stderr or "").strip()[-200:])


def _command(mp3_or_wav, portrait, tmp_out, result_dir):
    if provider() == "sadtalker":
        cmd = [_python(), "inference.py", "--driven_audio", str(mp3_or_wav), "--source_image", str(portrait),
               "--result_dir", str(result_dir), "--size", os.environ.get("SADTALKER_SIZE", "256") or "256",
               "--preprocess", "crop"]
        if os.environ.get("SADTALKER_STILL", "").strip().lower() in ("1", "true", "yes"):
            cmd.append("--still")
        if os.environ.get("SADTALKER_ENHANCER", "").strip():
            cmd += ["--enhancer", os.environ["SADTALKER_ENHANCER"].strip()]
        extra = os.environ.get("SADTALKER_EXTRA", "").strip()
        if extra:
            cmd += shlex.split(extra, posix=(os.name != "nt"))
        return cmd
    return [_python(), "inference.py", "--checkpoint_path", _checkpoint(), "--face", str(portrait),
            "--audio", str(mp3_or_wav), "--outfile", str(tmp_out), "--resize_factor", "1", "--pads", "0", "10", "0", "0", "--nosmooth"]


def clip_for(job, mp3, portrait):
    """Path of a talking-head mp4 for this voice + picture. Raises LipsyncError."""
    why = problem()
    if why:
        raise LipsyncError(why)
    mp3, portrait = Path(mp3), Path(portrait)
    key = hashlib.sha1(mp3.read_bytes() + portrait.read_bytes() + _settings_key().encode("utf-8")).hexdigest()[:16]
    out = _cache_dir(job) / f"{key}.mp4"
    if out.is_file() and out.stat().st_size > 0:
        return out
    tmp = _cache_dir(job) / f"{key}.part.mp4"
    work = _cache_dir(job) / f"{key}.work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    name = "SadTalker" if provider() == "sadtalker" else "Wav2Lip"
    try:
        audio = mp3
        if provider() == "sadtalker":
            audio = work / "voice.wav"
            _to_wav(mp3, audio)
        cmd = _command(audio, portrait, tmp, work / "result")
        try:
            r = subprocess.run(cmd, cwd=str(_dir()), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=_timeout())
        except subprocess.TimeoutExpired:
            raise LipsyncError(f"{name} took longer than {_timeout()} seconds") from None
        except OSError as e:
            raise LipsyncError(f"could not start {name}: {e}") from None
        if provider() == "sadtalker":                    # it writes <result_dir>/<date and time>.mp4: take the newest
            found = sorted((p for p in (work / "result").rglob("*.mp4") if p.stat().st_size > 0), key=lambda p: p.stat().st_mtime)
            if r.returncode == 0 and found:
                shutil.move(str(found[-1]), str(tmp))
        if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
            tail = (r.stderr or r.stdout or "").strip().splitlines()[-4:]
            raise LipsyncError("%s failed (exit %s): %s" % (name, r.returncode, " | ".join(tail)))
        os.replace(tmp, out)
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if tmp.exists() and not out.exists():
            tmp.unlink(missing_ok=True)