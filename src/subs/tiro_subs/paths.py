"""Where Tiro's files are. Program files come from this package's own location; user files from the user's home.

In a portable Tiro folder, everything lives together under <root>:
    <root>\\Tiro.exe, <root>\\app\\python, <root>\\app\\subs\\tiro_subs, <root>\\app\\lang, <root>\\app\\ffmpeg.exe,
    <root>\\models\\whisper-large-v3-turbo, <root>\\models\\diarization
In a source checkout (<root>\\src\\subs\\tiro_subs), PYTHON falls back to sys.executable, FFMPEG to PATH, and LANG to
<root>\\share\\lang. User data (settings, key, cache, logs): TIRO_HOME if set, else <app>\\data.
"""
import os
import shutil
import sys

APP = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # <root>\app (or <repo>\src)
ROOT = os.path.dirname(APP)
_BUNDLED_PYTHON = os.path.join(APP, 'python', 'python.exe')
PYTHON = _BUNDLED_PYTHON if os.path.isfile(_BUNDLED_PYTHON) else sys.executable
_BUNDLED_FFMPEG = os.path.join(APP, 'ffmpeg.exe')
FFMPEG = _BUNDLED_FFMPEG if os.path.isfile(_BUNDLED_FFMPEG) else (shutil.which('ffmpeg') or _BUNDLED_FFMPEG)
_BUNDLED_LANG = os.path.join(APP, 'lang')
_REPO_LANG = os.path.join(ROOT, 'share', 'lang')
LANG = _BUNDLED_LANG if os.path.isdir(_BUNDLED_LANG) else (_REPO_LANG if os.path.isdir(_REPO_LANG) else _BUNDLED_LANG)
MODELS = os.path.join(ROOT, 'models')
WHISPER = os.path.join(MODELS, 'whisper-large-v3-turbo')


def home():
    path = os.environ.get('TIRO_HOME') or os.path.join(APP, 'data')
    return os.path.abspath(path)


def settings_file():
    return os.path.join(home(), 'settings.json')


def provider_file():
    return os.path.join(home(), 'provider.json')


def cache_dir():
    return os.path.join(home(), 'cache')


def log_file():
    return os.path.join(home(), 'logs', 'tiro.log')
