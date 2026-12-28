#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
J voice module using local Vosk models (RU + EN) in models/vosk/ and sounddevice (16 kHz, mono).

Features:
  • Automatically discovers pre-extracted local RU and EN models in models/vosk/
    (e.g. vosk-model-ru-* / vosk-model-small-ru-* and vosk-model-en-* / vosk-model-small-en-*)
    and NEVER re-downloads models from the internet.
  • Bilingual wake-word filter ("j", "hey j", plus Russian/phonetic equivalents):
    ignores background noise and side conversations.
  • Routes RU/EN voice commands to J_Bridge (PAYDAY 2) and the J core:
      hold / stay / hold position       -> !hold
      follow / come here / with me      -> !follow
      heal / medic / doctor bag         -> !heal
      ammo / ammo bag / drop ammo       -> !ammo
      relax / rest / take a break       -> !relax
      status / mind / check status      -> !mind
    Any other text after the wake word is forwarded directly to J's dialogue core (and/or chat_in.json),
    so J responds in character according to her current stress level.
  • Microphone capture (16 kHz, mono, sounddevice) starts strictly with the J core (VoiceController)
    and cleanly releases the audio device on shutdown, mic toggle off, or OS sleep.
"""
from __future__ import annotations

import array
import base64
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Callable

BASE = Path(__file__).resolve().parent
VOSK_MODELS_DIR = BASE / "models" / "vosk"
SAMPLE_RATE = 16000
CHANNELS = 1
AUDIO_DRIVER = "sounddevice"
DEFAULT_VAD_RMS = 80.0      # lowered for quiet wireless headsets
MIN_SPEECH_SECONDS = 0.35   # shorter clips are treated as accidental noise/clicks
MAX_SPEECH_SECONDS = 30
MAX_SPOKEN_CHARS = 450      # longer text is not read aloud (shown as text only)

DEFAULT_WAKE_WORDS = (
    "хей джейка",
    "хэй джейка",
    "эй джейка",
    "слушай джей",
    "хей джей",
    "хэй джей",
    "эй джей",
    "ей джей",
    "hey jay",
    "hey j",
    "ok jay",
    "ok j",
    "джейка",
    "джейк",
    "джея",
    "джей",
    "дэй",
    "жей",
    "jay",
    "jae",
    "j",
)

# Commands routed directly to J_Bridge (PAYDAY 2) / core
J_BRIDGE_COMMANDS = frozenset({
    "!hold",
    "!follow",
    "!heal",
    "!ammo",
    "!relax",
    "!mind",
    "!equip doctor",
    "!equip ammo",
})

# Bilingual (RU + EN) voice command mappings
_VOICE_COMMAND_EXACT: dict[str, str] = {
    # !hold
    "!hold": "!hold",
    "стой": "!hold",
    "стой на месте": "!hold",
    "стой тут": "!hold",
    "стой здесь": "!hold",
    "на месте": "!hold",
    "держи позицию": "!hold",
    "держи точку": "!hold",
    "удерживай позицию": "!hold",
    "останься": "!hold",
    "останься тут": "!hold",
    "останься здесь": "!hold",
    "жди": "!hold",
    "жди тут": "!hold",
    "жди здесь": "!hold",
    "hold": "!hold",
    "hold position": "!hold",
    "hold here": "!hold",
    "stay": "!hold",
    "stay here": "!hold",
    "stay put": "!hold",
    "холд": "!hold",
    # !follow
    "!follow": "!follow",
    "за мной": "!follow",
    "ко мне": "!follow",
    "иди ко мне": "!follow",
    "иди за мной": "!follow",
    "следуй": "!follow",
    "следуй за мной": "!follow",
    "пошли": "!follow",
    "идем": "!follow",
    "в строй": "!follow",
    "сопровождай": "!follow",
    "follow": "!follow",
    "follow me": "!follow",
    "come": "!follow",
    "come here": "!follow",
    "with me": "!follow",
    "фоллоу": "!follow",
    "фолоу": "!follow",
    # !heal
    "!heal": "!heal",
    "аптечку": "!heal",
    "аптечка": "!heal",
    "дай аптечку": "!heal",
    "поставь аптечку": "!heal",
    "брось аптечку": "!heal",
    "кинь аптечку": "!heal",
    "нужна аптечка": "!heal",
    "медичку": "!heal",
    "медик": "!heal",
    "медсумку": "!heal",
    "лечи": "!heal",
    "полечи": "!heal",
    "вылечи": "!heal",
    "хил": "!heal",
    "хиль": "!heal",
    "похиль": "!heal",
    "хилка": "!heal",
    "хилку": "!heal",
    "подлечи": "!heal",
    "heal": "!heal",
    "heal me": "!heal",
    "medic": "!heal",
    "medic bag": "!heal",
    "medkit": "!heal",
    "med bag": "!heal",
    "doctor bag": "!heal",
    "drop medic": "!heal",
    "drop medkit": "!heal",
    "drop doctor bag": "!heal",
    "need a medic bag": "!heal",
    # !ammo
    "!ammo": "!ammo",
    "патроны": "!ammo",
    "патронов": "!ammo",
    "патрон": "!ammo",
    "дай патроны": "!ammo",
    "дай патронов": "!ammo",
    "поставь патроны": "!ammo",
    "брось патроны": "!ammo",
    "кинь патроны": "!ammo",
    "нужны патроны": "!ammo",
    "боеприпасы": "!ammo",
    "дай боеприпасы": "!ammo",
    "поставь боеприпасы": "!ammo",
    "нужны боеприпасы": "!ammo",
    "аммо": "!ammo",
    "эмо": "!ammo",
    "ammo": "!ammo",
    "ammo bag": "!ammo",
    "need ammo": "!ammo",
    "drop ammo": "!ammo",
    "give ammo": "!ammo",
    # !relax
    "!relax": "!relax",
    "отдых": "!relax",
    "отдыхай": "!relax",
    "отдохни": "!relax",
    "расслабься": "!relax",
    "привал": "!relax",
    "передышка": "!relax",
    "режим отдыха": "!relax",
    "релакс": "!relax",
    "relax": "!relax",
    "rest": "!relax",
    "resting": "!relax",
    "take a break": "!relax",
    "chill": "!relax",
    # !mind
    "!mind": "!mind",
    "статус": "!mind",
    "состояние": "!mind",
    "твой статус": "!mind",
    "твое состояние": "!mind",
    "как состояние": "!mind",
    "психика": "!mind",
    "уровень стресса": "!mind",
    "стресс": "!mind",
    "хаос": "!mind",
    "майнд": "!mind",
    "mind": "!mind",
    "status": "!mind",
    "mind status": "!mind",
    "check status": "!mind",
    # !equip doctor / ammo
    "!equip doctor": "!equip doctor",
    "!equip ammo": "!equip ammo",
    "возьми аптечку": "!equip doctor",
    "выбери аптечку": "!equip doctor",
    "переключи на аптечку": "!equip doctor",
    "equip doctor": "!equip doctor",
    "equip medic": "!equip doctor",
    "возьми патроны": "!equip ammo",
    "выбери патроны": "!equip ammo",
    "переключи на патроны": "!equip ammo",
    "equip ammo": "!equip ammo",
}

_VOICE_COMMAND_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^(?:пожалуйста\s+)?(?:стой(?:\s+на\s+месте|\s+тут|\s+здесь)?|держи\s+позицию|hold(?:\s+position|\s+here)?)(?:\s+пожалуйста|\s+please)?$"), "!hold"),
    (re.compile(r"^(?:пожалуйста\s+)?(?:за\s+мной|ко\s+мне|следуй(?:\s+за\s+мной)?|follow(?:\s+me)?)(?:\s+пожалуйста|\s+please)?$"), "!follow"),
    (re.compile(r"^(?:пожалуйста\s+)?(?:(?:дай|поставь|кинь|брось|нужна)\s+)?(?:аптечк[уаи]|лечи|хил\w*|heal(?:\s+me)?|medic(?:\s+bag)?|doctor\s+bag)(?:\s+пожалуйста|\s+please)?$"), "!heal"),
    (re.compile(r"^(?:пожалуйста\s+)?(?:(?:дай|поставь|кинь|брось|нужны)\s+)?(?:патрон\w*|боеприпас\w*|ammo(?:\s+bag)?)(?:\s+пожалуйста|\s+please)?$"), "!ammo"),
    (re.compile(r"^(?:пожалуйста\s+)?(?:отдых(?:ай|ни)?|расслабься|привал|relax|rest)(?:\s+пожалуйста|\s+please)?$"), "!relax"),
    (re.compile(r"^(?:пожалуйста\s+)?(?:(?:твой|покажи|дай|скажи|проверь|назови)\s+)?(?:статус|состояние|mind(?:\s+status)?)(?:\s+пожалуйста|\s+please)?$"), "!mind"),
)

_CHAT_IN_SEQ = 0
_CHAT_IN_LOCK = threading.RLock()


# ---------- settings ----------
def load_env(path: Path | None = None) -> None:
    path = Path(path) if path else Path(os.environ.get("J_ENV") or BASE / "j.env")
    try:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass


def core_url() -> str:
    env_url = (os.environ.get("J_CORE_URL") or os.environ.get("J_VOICE_BRIDGE") or "").strip()
    if env_url:
        return env_url
    p = (os.environ.get("J_PORT") or "8765").strip()
    return f"http://127.0.0.1:{p if p.isdigit() else '8765'}"


def tts_enabled_from_env() -> bool:
    raw = (os.environ.get("J_TTS_ENABLED", "1") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off", "нет")


def vad_rms_from_env(default: float = DEFAULT_VAD_RMS) -> float:
    raw = (os.environ.get("J_VOICE_RMS_THRESHOLD", "") or os.environ.get("J_VAD_RMS", "") or "").strip()
    if not raw:
        return float(default)
    try:
        return max(5.0, float(raw))
    except ValueError:
        return float(default)


def voice_device_from_env() -> str:
    return (os.environ.get("J_VOICE_DEVICE", "") or "").strip().strip('"').strip("'")


# ---------- local Vosk model discovery in models/vosk/ (no network downloads) ----------
def _is_vosk_model_dir(path: Path) -> bool:
    """Returns True if the directory is an extracted local Vosk model."""
    if not path or not path.is_dir():
        return False
    markers = (
        path / "conf" / "model.conf",
        path / "conf" / "mfcc.conf",
        path / "am" / "final.mdl",
        path / "final.mdl",
        path / "graph" / "HCLG.fst",
        path / "graph" / "HCLr.fst",
        path / "ivector" / "final.ie",
    )
    if any(m.is_file() for m in markers):
        return True
    sub_dirs = {p.name.lower() for p in path.iterdir() if p.is_dir()}
    return bool(sub_dirs & {"am", "conf", "graph", "ivector"})


def _unwrap_model_dir(path: Path) -> Path | None:
    """Finds the Vosk model root inside a directory (including nested unpacked folders)."""
    if not path or not path.is_dir():
        return None
    if _is_vosk_model_dir(path):
        return path
    try:
        children = [c for c in path.iterdir() if c.is_dir()]
    except OSError:
        return None
    for child in children:
        if _is_vosk_model_dir(child):
            return child
    return None


def _classify_vosk_lang(name: str) -> str | None:
    low = (name or "").strip().lower()
    if re.search(r"(?:^|[-_.\s])ru(?:$|[-_.\s0-9])", low) or "russian" in low:
        return "ru"
    if re.search(r"(?:^|[-_.\s])en(?:$|[-_.\s0-9])", low) or "english" in low:
        return "en"
    return None


def _model_rank(path: Path) -> tuple[int, str]:
    """Local model selection priority: full models rank above small ones, then by name (newer version)."""
    low = path.name.lower()
    is_full = 0 if "small" in low else 1
    return (is_full, low)


def discover_vosk_models(models_dir: Path | str | None = None) -> dict[str, Any]:
    """Automatically discovers locally extracted RU and EN Vosk models in models/vosk/.
    Never accesses the network or downloads models."""
    env_root = os.environ.get("J_VOSK_MODELS_DIR", "").strip().strip('"')
    root = Path(models_dir) if models_dir else (Path(env_root) if env_root else VOSK_MODELS_DIR)

    ru_candidates: list[Path] = []
    en_candidates: list[Path] = []
    other_candidates: list[Path] = []

    if root.is_dir():
        if _is_vosk_model_dir(root):
            lang = _classify_vosk_lang(root.name)
            if lang == "en":
                en_candidates.append(root)
            else:
                ru_candidates.append(root)
        else:
            try:
                entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                entries = []
            for entry in entries:
                if not entry.is_dir():
                    continue
                unwrapped = _unwrap_model_dir(entry)
                if unwrapped is None:
                    continue
                lang = _classify_vosk_lang(entry.name) or _classify_vosk_lang(unwrapped.name)
                if lang == "ru":
                    ru_candidates.append(unwrapped)
                elif lang == "en":
                    en_candidates.append(unwrapped)
                else:
                    other_candidates.append(unwrapped)

    ru_path: Path | None = max(ru_candidates, key=_model_rank) if ru_candidates else None
    en_path: Path | None = max(en_candidates, key=_model_rank) if en_candidates else None

    # Explicit overrides via environment variables (when set and present locally)
    env_ru = os.environ.get("J_VOSK_MODEL_RU", "").strip().strip('"')
    if env_ru:
        p = _unwrap_model_dir(Path(env_ru))
        if p is not None:
            ru_path = p

    env_en = os.environ.get("J_VOSK_MODEL_EN", "").strip().strip('"')
    if env_en:
        p = _unwrap_model_dir(Path(env_en))
        if p is not None:
            en_path = p

    env_single = os.environ.get("J_VOSK_MODEL", "").strip().strip('"')
    if env_single:
        p = _unwrap_model_dir(Path(env_single))
        if p is not None:
            lang = _classify_vosk_lang(p.name)
            if lang == "en":
                en_path = p
            elif lang == "ru":
                ru_path = p
            elif ru_path is None:
                ru_path = p

    if ru_path is None and other_candidates:
        ru_path = max(other_candidates, key=_model_rank)

    return {
        "models_dir": root,
        "ru": ru_path,
        "en": en_path,
        "available": bool(ru_path or en_path),
    }


VK = {"BACKSPACE": 0x08, "TAB": 0x09, "PAUSE": 0x13, "CAPSLOCK": 0x14, "INSERT": 0x2D, "HOME": 0x24, "END": 0x23,
      "PAGEUP": 0x21, "PAGEDOWN": 0x22, "LCTRL": 0xA2, "RCTRL": 0xA3, "LALT": 0xA4, "RALT": 0xA5, "LSHIFT": 0xA0,
      "RSHIFT": 0xA1, "XBUTTON1": 0x05, "XBUTTON2": 0x06, "MBUTTON": 0x04, "SCROLLLOCK": 0x91}
for _i in range(1, 13):
    VK[f"F{_i}"] = 0x70 + _i - 1
for _i in range(26):
    VK[chr(ord("A") + _i)] = 0x41 + _i
for _i in range(10):
    VK[str(_i)] = 0x30 + _i
    VK[f"NUMPAD{_i}"] = 0x60 + _i


def key_code(name: str) -> int:
    code = VK.get((name or "").strip().upper())
    if code is None:
        raise SystemExit(f"Unknown key J_PTT_KEY={name!r}. Supported: F1-F12, A-Z, 0-9, LCTRL, RCTRL, LALT, RALT, "
                         "CAPSLOCK, INSERT, HOME, PAUSE, XBUTTON1, XBUTTON2.")
    return code


def key_down(code: int) -> bool:
    """Returns whether the key is currently pressed (state polling without hooking game input)."""
    if os.name != "nt":
        return False
    import ctypes
    return bool(ctypes.windll.user32.GetAsyncKeyState(code) & 0x8000)


# ---------- TTS text cleanup, bilingual wake-word, and command routing ----------
def clean_for_speech(text: str, limit: int = MAX_SPOKEN_CHARS) -> str:
    """Strips elements unsuitable for speech (URLs, citations, icons, Markdown), joins lines, and trims at a sentence boundary."""
    t = re.sub(r"https?://\S+", "", text or "")
    t = re.sub(r"\(источник:[^)]*\)", "", t)
    t = re.sub(r"\([^)]*записал[^)]*\)", "", t)
    t = re.sub(r"[⚠•\u2600-\u27BF\U0001F300-\U0001FAFF]", "", t)
    t = re.sub(r"\[[^\]]{0,30}\]", "", t)
    t = t.replace("«", "").replace("»", "")
    t = re.sub(r"(?m)^\s*#+\s*", "", t)
    t = re.sub(r"\*\*|__|~~|`|\*", "", t)
    if re.search(r"[А-Яа-яЁё]", t):
        t = re.sub(r"\bJCJenson\b", "Джей-Си-Дженсон", t, flags=re.IGNORECASE)
        t = re.sub(r"\bKPI\b", "кей-пи-ай", t, flags=re.IGNORECASE)
    parts = [p.strip(" -—:") for p in t.splitlines() if p.strip(" -—:")]
    t = ". ".join(p.rstrip(".") for p in parts)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        cut = t[:limit]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        t = cut[: end + 1] if end > limit // 3 else cut.rstrip() + "…"
    return t


def strip_wake_word(
    text: str,
    wake_words: list[str] | set[str] | tuple[str, ...] | str | None = None,
) -> tuple[bool, str]:
    """Checks for a leading bilingual wake word ("j", "hey j", "jay", or Russian phonetic variants)
    and returns (matched, remaining_text). Ignores background noise and unrelated speech."""
    s = re.sub(r"\s+", " ", (text or "").strip())
    if not s:
        return False, text or ""
    if wake_words is None:
        candidates = DEFAULT_WAKE_WORDS
    elif isinstance(wake_words, str):
        candidates = [w.strip() for w in wake_words.split(",") if w.strip()]
    else:
        candidates = wake_words
    ordered = sorted({w.strip() for w in candidates if w and w.strip()}, key=len, reverse=True)
    for w in ordered:
        pat = r"[\s,:-]+".join(re.escape(part) for part in w.split())
        m = re.match(rf"^(?:{pat})(?=$|[\s,:!?.…—-])", s, flags=re.IGNORECASE)
        if m:
            rest = s[m.end():].strip(" ,:-!?.…—")
            return True, rest
    return False, text


def resolve_voice_command(text: str) -> str | None:
    """Maps a RU/EN voice command after the wake word to a J_Bridge / core command (!hold, !follow, !heal, !ammo, !relax, !mind).
    Returns None for free-form dialogue."""
    norm = re.sub(r"\s+", " ", (text or "").strip().lower().replace("ё", "е"))
    norm = norm.strip(" .,!?;:…—-\"'")
    if not norm:
        return None
    exact = _VOICE_COMMAND_EXACT.get(norm)
    if exact is not None:
        return exact
    for pat, cmd in _VOICE_COMMAND_PATTERNS:
        if pat.match(norm):
            return cmd
    return None


def route_voice_phrase(
    text: str,
    *,
    require_wake: bool = True,
    wake_words: list[str] | set[str] | tuple[str, ...] | str | None = None,
) -> dict[str, Any]:
    """Parses a recognized phrase, applies the wake-word filter, and classifies it as a J_Bridge command or dialogue."""
    raw = (text or "").strip()
    if not raw:
        return {
            "accepted": False,
            "wake_matched": False,
            "raw": "",
            "body": "",
            "command": None,
            "payload_text": "",
            "route": "ignored",
        }

    wake_matched, stripped = strip_wake_word(raw, wake_words)
    if require_wake and not wake_matched:
        return {
            "accepted": False,
            "wake_matched": False,
            "raw": raw,
            "body": "",
            "command": None,
            "payload_text": "",
            "route": "ignored",
        }

    body = stripped if wake_matched else raw
    if not body:
        body = "привет"
    cmd = resolve_voice_command(body)
    payload_text = cmd if cmd is not None else body
    route = "j_bridge_command" if cmd is not None else "dialogue_core"
    return {
        "accepted": True,
        "wake_matched": wake_matched,
        "raw": raw,
        "body": body,
        "command": cmd,
        "payload_text": payload_text,
        "route": route,
    }


def write_payday_chat_in(buffer_dir: Path | str, user: str, text: str, user_id: str = "") -> bool:
    """Atomically writes a voice command or phrase to chat_in.json in the J_Bridge (SuperBLT) buffer."""
    global _CHAT_IN_SEQ
    if not buffer_dir or not text:
        return False
    bdir = Path(buffer_dir)
    try:
        bdir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    with _CHAT_IN_LOCK:
        _CHAT_IN_SEQ += 1
        seq = _CHAT_IN_SEQ
    payload = {
        "kind": "chat",
        "seq": seq,
        "user": str(user or "Host"),
        "id": str(user_id or user or "voice"),
        "text": str(text),
        "source": "voice",
        "ts": round(time.time(), 3),
    }
    raw = json.dumps(payload, ensure_ascii=False)
    tmp = bdir / "chat_in.tmp"
    final = bdir / "chat_in.json"
    for attempt in range(5):
        try:
            tmp.write_text(raw, encoding="utf-8")
            os.replace(tmp, final)
            return True
        except PermissionError:
            if attempt < 4:
                time.sleep(0.02)
        except OSError:
            return False
    return False


# ---------- J voice: built-in Windows speech synthesizer ----------
class Speaker:
    engine = "Windows System.Speech / SAPI.SpVoice"

    def __init__(self, rate: int = 0, volume: int = 100, enabled: bool | None = None) -> None:
        self.rate = max(-10, min(10, rate))
        self.volume = max(0, min(100, volume))
        self.enabled = tts_enabled_from_env() if enabled is None else bool(enabled)
        self.proc: subprocess.Popen | None = None
        self.last_error: str = ""
        self._terminated: set[int] = set()

    def is_speaking(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    def _script(self, lang: str = "ru") -> str:
        lang_prefix = "en" if lang == "en" else "ru"
        culture = "en-US" if lang == "en" else "ru-RU"
        return (
            "$ErrorActionPreference = 'Stop';"
            "try {"
            " Add-Type -AssemblyName System.Speech;"
            " $s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
            " $s.SetOutputToDefaultAudioDevice();"
            f" $s.Rate = {self.rate}; $s.Volume = {self.volume};"
            f" $v = $s.GetInstalledVoices() | Where-Object {{ $_.Enabled -and $_.VoiceInfo.Culture.Name -like '{lang_prefix}*' }} | Select-Object -First 1;"
            " if ($v) { $s.SelectVoice($v.VoiceInfo.Name) } else {"
            "   try { $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::NotSet,"
            f" [System.Speech.Synthesis.VoiceAge]::NotSet, 0, (New-Object System.Globalization.CultureInfo('{culture}')))"
            "   } catch { }"
            " };"
            " $s.Speak($env:J_SPEAK_TEXT);"
            "} catch {"
            " $sp = New-Object -ComObject SAPI.SpVoice;"
            f" $sp.Rate = {self.rate}; $sp.Volume = {self.volume};"
            " $sp.Speak($env:J_SPEAK_TEXT) | Out-Null;"
            "}"
        )

    def command(self, lang: str = "ru") -> list[str]:
        encoded = base64.b64encode(self._script(lang).encode("utf-16-le")).decode("ascii")
        return ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]

    def _detect_lang(self, text: str) -> str:
        return "en" if len(re.findall(r"[A-Za-z]", text)) > len(re.findall(r"[А-Яа-яЁё]", text)) else "ru"

    def _watch_proc(self, proc: subprocess.Popen) -> None:
        try:
            _, err_bytes = proc.communicate()
        except Exception:
            return
        if id(proc) in self._terminated:
            self._terminated.discard(id(proc))
            return
        rc = proc.returncode
        if rc and rc != 0:
            err = ""
            if isinstance(err_bytes, bytes):
                err = err_bytes.decode("utf-8", errors="replace").strip()
            elif isinstance(err_bytes, str):
                err = err_bytes.strip()
            self.last_error = err or f"speech synthesizer exited with code {rc}"
            print(f"[TTS error] {self.last_error}", flush=True)

    def speak(self, text: str) -> None:
        self.stop()
        if not self.enabled:
            return
        text = clean_for_speech(text)
        if not text:
            return
        lang = self._detect_lang(text)
        if os.name != "nt":
            print(f"   (voice: {text})")
            return
        env = dict(os.environ, J_SPEAK_TEXT=text)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                self.command(lang),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=flags,
            )
            self.proc = proc
            self.last_error = ""
            if hasattr(proc, "communicate"):
                threading.Thread(target=self._watch_proc, args=(proc,), daemon=True).start()
        except OSError as exc:
            self.last_error = str(exc)
            print(f"   (failed to launch speech synthesizer: {exc})")

    def speak_sync(self, text: str, timeout: float = 20.0) -> tuple[bool, str]:
        """Synchronous speech output returning status (used for --test-voice / --test-tts and diagnostics)."""
        self.stop()
        if not self.enabled:
            self.last_error = "TTS is disabled in j.env (J_TTS_ENABLED=0)."
            return False, self.last_error
        cleaned = clean_for_speech(text)
        if not cleaned:
            self.last_error = "Empty text for speech synthesis."
            return False, self.last_error
        lang = self._detect_lang(cleaned)
        if os.name != "nt":
            print(f"   (voice: {cleaned})")
            self.last_error = ""
            return True, cleaned
        env = dict(os.environ, J_SPEAK_TEXT=cleaned)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            res = subprocess.run(
                self.command(lang),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                creationflags=flags,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            self.last_error = str(exc)
            return False, f"Speech synthesizer error: {exc}"
        if res.returncode != 0:
            err = (res.stderr or res.stdout or f"exit code {res.returncode}").strip()
            self.last_error = err
            return False, f"Windows TTS error: {err}"
        self.last_error = ""
        return True, cleaned

    def stop(self) -> None:
        """Interrupts active speech (e.g., on push-to-talk press or core shutdown)."""
        if self.proc and self.proc.poll() is None:
            self._terminated.add(id(self.proc))
            try:
                self.proc.terminate()
            except OSError:
                pass
        self.proc = None

    @staticmethod
    def installed_voices() -> list[str]:
        """Returns installed Windows SAPI5 voices formatted as 'Name (culture)'."""
        if os.name != "nt":
            return []
        script = (
            "Add-Type -AssemblyName System.Speech;"
            "(New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices() |"
            " Where-Object { $_.Enabled } |"
            " ForEach-Object { \"$($_.VoiceInfo.Name) ($($_.VoiceInfo.Culture.Name))\" }"
        )
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=20,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        return [line.strip() for line in out.splitlines() if line.strip()]

    @staticmethod
    def russian_voice_installed() -> bool | None:
        """True/False if a Russian voice is installed; None if the check failed."""
        if os.name != "nt":
            return None
        script = ("Add-Type -AssemblyName System.Speech;"
                  "(New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices() |"
                  " ForEach-Object { $_.VoiceInfo.Culture.Name }")
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                                 capture_output=True, text=True, timeout=20).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        return any(line.strip().lower().startswith("ru") for line in out.splitlines())


# ---------- speech recognition via local Vosk models (RU + EN) ----------
def normalize_pcm16_for_stt(
    pcm: bytes,
    *,
    target_rms: float = 2400.0,
    min_rms: float = 15.0,
    max_gain: float = 10.0,
) -> bytes:
    """Gently boosts quiet speech (common on wireless headsets) before passing to KaldiRecognizer,
    without altering silence or normal-volume speech."""
    if not pcm:
        return b""
    rms = pcm_rms(pcm)
    if rms < min_rms or rms >= 1500.0:
        return pcm
    usable = len(pcm) - (len(pcm) % 2)
    if usable <= 0:
        return pcm
    samples = array.array("h")
    samples.frombytes(pcm[:usable] if usable != len(pcm) else pcm)
    peak = max((abs(s) for s in samples), default=0)
    if peak <= 0:
        return pcm
    gain = min(float(max_gain), float(target_rms) / rms, 28000.0 / float(peak))
    if gain <= 1.15:
        return pcm
    boosted = array.array("h", (_clamp_int16(s * gain) for s in samples))
    return boosted.tobytes()


def _parse_vosk_json(raw: Any) -> tuple[str, list[float]]:
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else {}
    except ValueError:
        parsed = {}
    if not isinstance(parsed, dict):
        return "", []
    text = str(parsed.get("text") or "").strip()
    words = parsed.get("result")
    confs: list[float] = []
    if isinstance(words, list):
        confs = [float(w.get("conf", 0.0) or 0.0) for w in words if isinstance(w, dict)]
    return text, confs


def _extract_vosk_result(
    rec,
    pcm: bytes,
    *,
    on_partial: Callable[[str], Any] | None = None,
    chunk_bytes: int = 4000,
) -> tuple[str, float]:
    """Feeds 16 kHz mono int16 PCM through KaldiRecognizer in chunks, collecting both Result() (on endpointing
    after pauses) and FinalResult(), so speech before trailing VAD silence is never lost."""
    if hasattr(rec, "SetWords"):
        try:
            rec.SetWords(True)
        except Exception:
            pass

    segments: list[str] = []
    all_confs: list[float] = []
    last_partial = ""
    has_result = hasattr(rec, "Result")
    has_partial = hasattr(rec, "PartialResult")
    step = max(2, int(chunk_bytes) - (int(chunk_bytes) % 2))

    for off in range(0, len(pcm), step):
        piece = pcm[off : off + step]
        if not piece:
            continue
        accepted = bool(rec.AcceptWaveform(piece))
        if accepted and has_result:
            seg_txt, seg_confs = _parse_vosk_json(rec.Result())
            if seg_txt:
                segments.append(seg_txt)
            all_confs.extend(seg_confs)
            last_partial = ""
        elif callable(on_partial) and has_partial:
            try:
                p_raw = rec.PartialResult()
                p_obj = json.loads(p_raw) if isinstance(p_raw, str) else {}
                p_txt = str(p_obj.get("partial") or "").strip() if isinstance(p_obj, dict) else ""
            except Exception:
                p_txt = ""
            if p_txt and p_txt != last_partial:
                last_partial = p_txt
                try:
                    on_partial(p_txt)
                except Exception:
                    pass

    fin_txt, fin_confs = _parse_vosk_json(rec.FinalResult())
    if fin_txt:
        segments.append(fin_txt)
    all_confs.extend(fin_confs)

    text = " ".join(s for s in segments if s).strip()
    if all_confs:
        avg_conf = sum(all_confs) / len(all_confs)
    else:
        avg_conf = 0.5 if text else 0.0
    return text, avg_conf


def choose_bilingual_transcript(
    ru_text: str,
    en_text: str,
    *,
    ru_conf: float = 0.5,
    en_conf: float = 0.5,
    wake_words: list[str] | set[str] | tuple[str, ...] | str | None = None,
) -> tuple[str, str]:
    """Selects the best transcript between local RU and EN models.
    Priority: wake-word + matched command > wake-word > model confidence."""
    ru_t = (ru_text or "").strip()
    en_t = (en_text or "").strip()
    if ru_t and not en_t:
        return ru_t, "ru"
    if en_t and not ru_t:
        return en_t, "en"
    if not ru_t and not en_t:
        return "", "none"

    ru_info = route_voice_phrase(ru_t, require_wake=True, wake_words=wake_words)
    en_info = route_voice_phrase(en_t, require_wake=True, wake_words=wake_words)

    ru_score = (2.0 if ru_info["command"] else 0.0) + (1.0 if ru_info["wake_matched"] else 0.0) + float(ru_conf)
    en_score = (2.0 if en_info["command"] else 0.0) + (1.0 if en_info["wake_matched"] else 0.0) + float(en_conf)

    if en_score > ru_score + 0.05:
        return en_t, "en"
    return ru_t, "ru"


class VoskSTT:
    """Offline Vosk speech recognizer supporting local RU + EN models from models/vosk/ (no network downloads)."""

    def __init__(
        self,
        model_path: str | Path | None = None,
        *,
        model_path_en: str | Path | None = None,
        models_dir: str | Path | None = None,
        wake_words: list[str] | tuple[str, ...] | None = None,
        model_loader: Callable[[str], Any] | None = None,
        recognizer_cls: Any = None,
    ) -> None:
        self.wake_words = wake_words
        self.model_paths: dict[str, Path | None] = {"ru": None, "en": None}

        explicit_ru = str(model_path).strip() if model_path is not None else ""
        explicit_en = str(model_path_en).strip() if model_path_en is not None else ""

        if explicit_ru:
            unwrapped = _unwrap_model_dir(Path(explicit_ru))
            if unwrapped is None:
                raise SystemExit(f"Local Vosk model not found: {explicit_ru}. Place the extracted model in models/vosk/.")
            lang_hint = _classify_vosk_lang(unwrapped.name)
            if lang_hint == "en" and not explicit_en:
                self.model_paths["en"] = unwrapped
            else:
                self.model_paths["ru"] = unwrapped
            if explicit_en:
                unwrapped_en = _unwrap_model_dir(Path(explicit_en))
                if unwrapped_en is None:
                    raise SystemExit(f"Local EN Vosk model not found: {explicit_en}.")
                self.model_paths["en"] = unwrapped_en
        else:
            found = discover_vosk_models(models_dir)
            self.model_paths["ru"] = found["ru"]
            self.model_paths["en"] = found["en"]
            if explicit_en:
                unwrapped_en = _unwrap_model_dir(Path(explicit_en))
                if unwrapped_en is not None:
                    self.model_paths["en"] = unwrapped_en

        if not self.model_paths["ru"] and not self.model_paths["en"]:
            raise SystemExit(
                f"No local Vosk models found in {models_dir or VOSK_MODELS_DIR}. "
                "Extract RU/EN models (vosk-model-ru-*, vosk-model-small-en-*) into models/vosk/ or set J_VOSK_MODEL."
            )

        if model_loader is None or recognizer_cls is None:
            try:
                from vosk import KaldiRecognizer, Model, SetLogLevel
            except ImportError:
                raise SystemExit("vosk is not installed: run  python -m pip install vosk sounddevice")
            SetLogLevel(-1)
            model_loader = model_loader or (lambda path_str: Model(path_str))
            recognizer_cls = recognizer_cls or KaldiRecognizer

        self._rec_cls = recognizer_cls
        self.models: dict[str, Any] = {}
        # Load strictly from local paths (model_loader(str(path))) — never download over the network
        for lang_key in ("ru", "en"):
            mp = self.model_paths[lang_key]
            if mp is not None:
                self.models[lang_key] = model_loader(str(mp))
        # Backward compatibility: self.model points to the primary loaded model
        self.model = self.models.get("ru") or self.models.get("en")

    def loaded_languages(self) -> list[str]:
        return [k for k in ("ru", "en") if k in self.models]

    def transcribe_bilingual(
        self,
        pcm: bytes,
        *,
        on_partial: Callable[[str, str], Any] | None = None,
    ) -> dict[str, Any]:
        norm_pcm = normalize_pcm16_for_stt(pcm)
        ru_text, ru_conf = "", 0.0
        en_text, en_conf = "", 0.0
        if "ru" in self.models:
            rec_ru = self._rec_cls(self.models["ru"], SAMPLE_RATE)
            ru_cb = (lambda txt: on_partial("ru", txt)) if callable(on_partial) else None
            ru_text, ru_conf = _extract_vosk_result(rec_ru, norm_pcm, on_partial=ru_cb)
        if "en" in self.models:
            rec_en = self._rec_cls(self.models["en"], SAMPLE_RATE)
            en_cb = (lambda txt: on_partial("en", txt)) if callable(on_partial) else None
            en_text, en_conf = _extract_vosk_result(rec_en, norm_pcm, on_partial=en_cb)

        best, lang = choose_bilingual_transcript(
            ru_text,
            en_text,
            ru_conf=ru_conf,
            en_conf=en_conf,
            wake_words=self.wake_words,
        )
        return {
            "text": best,
            "lang": lang,
            "ru": ru_text,
            "en": en_text,
            "ru_conf": round(ru_conf, 3),
            "en_conf": round(en_conf, 3),
        }

    def transcribe(self, pcm: bytes) -> str:
        return self.transcribe_bilingual(pcm)["text"]


def pcm_rms(pcm: bytes) -> float:
    """Root-mean-square amplitude (RMS) for 16-bit signed PCM audio."""
    if not pcm:
        return 0.0
    usable = len(pcm) - (len(pcm) % 2)
    if usable <= 0:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm[:usable] if usable != len(pcm) else pcm)
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


def pcm_peak(pcm: bytes) -> int:
    """Peak amplitude (0..32768) for 16-bit signed PCM audio."""
    if not pcm:
        return 0
    usable = len(pcm) - (len(pcm) % 2)
    if usable <= 0:
        return 0
    samples = array.array("h")
    samples.frombytes(pcm[:usable] if usable != len(pcm) else pcm)
    return max((abs(s) for s in samples), default=0)


def _clamp_int16(val: float) -> int:
    iv = int(round(val))
    if iv > 32767:
        return 32767
    if iv < -32768:
        return -32768
    return iv


def resample_pcm16_to_16k_mono(
    pcm: bytes,
    src_rate: int,
    src_channels: int = 1,
    dst_rate: int = SAMPLE_RATE,
) -> bytes:
    """Converts int16 PCM from any sample rate and channel count to mono int16 (default 16000 Hz) for Vosk.
    Dependency-free (works on Python 3.9-3.13+)."""
    if not pcm:
        return b""
    ch = max(1, int(src_channels or 1))
    s_rate = max(1, int(src_rate or dst_rate))
    d_rate = max(1, int(dst_rate or SAMPLE_RATE))

    frame_bytes = 2 * ch
    usable = len(pcm) - (len(pcm) % frame_bytes)
    if usable <= 0:
        return b""

    if ch == 1 and s_rate == d_rate:
        return pcm[:usable] if usable != len(pcm) else pcm

    samples = array.array("h")
    samples.frombytes(pcm[:usable] if usable != len(pcm) else pcm)
    if not samples:
        return b""

    # 1. Downmix multi-channel audio to mono
    if ch > 1:
        frames = len(samples) // ch
        if ch == 2:
            mono = array.array("h", ((samples[i] + samples[i + 1]) // 2 for i in range(0, frames * 2, 2)))
        else:
            mono = array.array(
                "h",
                (sum(samples[i : i + ch]) // ch for i in range(0, frames * ch, ch)),
            )
    else:
        mono = samples

    n = len(mono)
    if n == 0:
        return b""
    if s_rate == d_rate:
        return mono.tobytes()

    # 2. Fast smoothed integer decimation (e.g. 48000 -> 16000, 32000 -> 16000)
    if s_rate > d_rate and (s_rate % d_rate == 0):
        factor = s_rate // d_rate
        usable_n = n - (n % factor)
        if usable_n <= 0:
            return array.array("h", [sum(mono) // n]).tobytes()
        if factor == 3:
            out = array.array("h", ((mono[i] + mono[i + 1] + mono[i + 2]) // 3 for i in range(0, usable_n, 3)))
        elif factor == 2:
            out = array.array("h", ((mono[i] + mono[i + 1]) // 2 for i in range(0, usable_n, 2)))
        else:
            out = array.array("h", (sum(mono[i : i + factor]) // factor for i in range(0, usable_n, factor)))
        return out.tobytes()

    # 3. Arbitrary sample-rate ratio (e.g. 44100 -> 16000 or 8000 -> 16000)
    out_len = max(1, int(round(n * d_rate / s_rate)))
    ratio = s_rate / d_rate
    out = array.array("h")
    if s_rate > d_rate:
        # Box-filter averaging over [start, end) with fractional boundary weights (anti-aliasing)
        for j in range(out_len):
            start = j * ratio
            end = min(float(n), (j + 1) * ratio)
            if end <= start:
                idx = min(n - 1, int(start))
                out.append(mono[idx])
                continue
            i0 = int(start)
            i1 = int(math.ceil(end))
            total = 0.0
            weight = 0.0
            for idx in range(i0, min(i1, n)):
                lo = max(start, float(idx))
                hi = min(end, float(idx + 1))
                w = hi - lo
                if w > 0.0:
                    total += mono[idx] * w
                    weight += w
            out.append(_clamp_int16(total / weight) if weight > 0.0 else 0)
    else:
        # Linear interpolation for upsampling (e.g. 8000 -> 16000)
        for j in range(out_len):
            pos = j * ratio
            idx = int(pos)
            if idx >= n - 1:
                out.append(mono[n - 1])
            else:
                frac = pos - idx
                out.append(_clamp_int16(mono[idx] * (1.0 - frac) + mono[idx + 1] * frac))
    return out.tobytes()


# ---------- microphone selection (sounddevice) ----------
def _load_sounddevice(sd_module=None):
    if sd_module is not None:
        return sd_module
    try:
        import sounddevice as sd
    except ImportError:
        raise SystemExit("sounddevice is not installed: run  python -m pip install vosk sounddevice")
    return sd


def _hostapi_name(sd, hostapi_idx: Any) -> str:
    if hostapi_idx is None or not hasattr(sd, "query_hostapis"):
        return ""
    try:
        apis = sd.query_hostapis()
        if isinstance(apis, dict):
            return str(apis.get("name") or "")
        idx = int(hostapi_idx)
        if 0 <= idx < len(apis):
            return str(apis[idx].get("name") or "")
    except Exception:
        pass
    return ""


def _hostapi_priority(name: str) -> int:
    low = (name or "").lower()
    if "wasapi" in low:
        return 3
    if "directsound" in low:
        return 2
    if "wdm-ks" in low or "wdm" in low:
        return 0
    if "mme" in low:
        return 1
    return 1


def _default_input_index(sd) -> int | None:
    try:
        default_obj = getattr(sd, "default", None)
        dev = getattr(default_obj, "device", None)
        if isinstance(dev, int) and dev >= 0:
            return dev
        if dev is not None and not isinstance(dev, (str, bytes)):
            try:
                cand = dev[0]
                if isinstance(cand, int) and cand >= 0:
                    return cand
            except Exception:
                pass
    except Exception:
        pass
    if hasattr(sd, "query_devices"):
        try:
            info = sd.query_devices(kind="input")
            if isinstance(info, dict) and info.get("index") is not None:
                return int(info["index"])
        except Exception:
            pass
    return None


def list_input_devices(sd_module=None) -> list[dict[str, Any]]:
    """Returns all available input audio devices (microphones) from sounddevice."""
    sd = _load_sounddevice(sd_module)
    if not hasattr(sd, "query_devices"):
        return []
    try:
        raw_devices = sd.query_devices()
    except Exception:
        return []
    if isinstance(raw_devices, dict):
        raw_devices = [raw_devices]
    default_in = _default_input_index(sd)
    out: list[dict[str, Any]] = []
    for pos, dev in enumerate(raw_devices):
        if not isinstance(dev, dict):
            continue
        max_in = int(dev.get("max_input_channels", 0) or 0)
        if max_in <= 0:
            continue
        idx = int(dev.get("index", pos))
        sr = int(round(float(dev.get("default_samplerate", SAMPLE_RATE) or SAMPLE_RATE)))
        h_idx = dev.get("hostapi")
        h_name = _hostapi_name(sd, h_idx)
        out.append({
            "index": idx,
            "name": str(dev.get("name") or f"Input #{idx}"),
            "max_input_channels": max_in,
            "default_samplerate": sr if sr > 0 else SAMPLE_RATE,
            "hostapi": h_idx,
            "hostapi_name": h_name,
            "is_default": (default_in is not None and idx == default_in),
        })
    return out


def format_input_devices(devices: list[dict[str, Any]]) -> str:
    if not devices:
        return "No input audio devices (microphones) found."
    lines = ["Available input audio devices (microphones):"]
    for d in devices:
        mark = "*" if d.get("is_default") else " "
        api = f" | {d['hostapi_name']}" if d.get("hostapi_name") else ""
        def_lbl = "  (default)" if d.get("is_default") else ""
        lines.append(
            f"  {mark} [{d['index']:>2}] {d['name']}  | {d['default_samplerate']} Hz | ch={d['max_input_channels']}{api}{def_lbl}"
        )
    lines.append("Tip: set J_VOICE_DEVICE=<index> or a name substring in j.env, e.g. J_VOICE_DEVICE=Headset")
    return "\n".join(lines)


def resolve_input_device(sd_module, device_spec: str | int | None = None) -> dict[str, Any]:
    """Selects an input device by index or name substring (J_VOICE_DEVICE), or falls back to the system default."""
    spec_raw = "" if device_spec is None else str(device_spec).strip().strip('"').strip("'")
    if not hasattr(sd_module, "query_devices"):
        return {
            "index": None,
            "name": "default",
            "max_input_channels": CHANNELS,
            "default_samplerate": SAMPLE_RATE,
            "hostapi_name": "",
            "is_default": True,
            "matched_by": "mock",
            "warning": "",
        }

    devices = list_input_devices(sd_module)
    if not devices:
        return {
            "index": None,
            "name": "default",
            "max_input_channels": CHANNELS,
            "default_samplerate": SAMPLE_RATE,
            "hostapi_name": "",
            "is_default": True,
            "matched_by": "fallback",
            "warning": "No input audio devices found on the system.",
        }

    def _pick_default() -> dict[str, Any]:
        for d in devices:
            if d["is_default"]:
                return dict(d)
        best = max(devices, key=lambda d: (_hostapi_priority(d["hostapi_name"]), -d["index"]))
        return dict(best)

    if not spec_raw or spec_raw.lower() in ("default", "auto"):
        chosen = _pick_default()
        chosen["matched_by"] = "default"
        chosen["warning"] = ""
        return chosen

    # 1. Lookup by numeric device index
    if re.fullmatch(r"\d+", spec_raw):
        want_idx = int(spec_raw)
        for d in devices:
            if d["index"] == want_idx:
                chosen = dict(d)
                chosen["matched_by"] = "index"
                chosen["warning"] = ""
                return chosen
        chosen = _pick_default()
        chosen["matched_by"] = "default_fallback"
        chosen["warning"] = (
            f"Device J_VOICE_DEVICE={spec_raw} not found among input microphones "
            f"(see: python j_voice.py --list-devices). Falling back to [{chosen['index']}] {chosen['name']}."
        )
        return chosen

    # 2. Case-insensitive substring lookup, preferring WASAPI/DirectSound/MME over WDM-KS
    needle = spec_raw.lower()
    matches = [d for d in devices if needle in d["name"].lower()]
    if matches:
        best = max(
            matches,
            key=lambda d: (_hostapi_priority(d["hostapi_name"]), 1 if d["is_default"] else 0, -d["index"]),
        )
        chosen = dict(best)
        chosen["matched_by"] = "name"
        chosen["warning"] = ""
        return chosen

    chosen = _pick_default()
    chosen["matched_by"] = "default_fallback"
    chosen["warning"] = (
        f"No microphone matched J_VOICE_DEVICE={spec_raw!r} "
        f"(see: python j_voice.py --list-devices). Falling back to [{chosen['index']}] {chosen['name']}."
    )
    return chosen


class Recorder:
    """sounddevice microphone capture with device selection (J_VOICE_DEVICE),
    automatic fallback to native sample rates (48/44.1 kHz) with resampling to 16 kHz mono, and guaranteed stream release."""

    driver = AUDIO_DRIVER
    sample_rate = SAMPLE_RATE
    channels = CHANNELS

    def __init__(self, sd_module=None, *, device: str | int | None = None) -> None:
        self.sd = _load_sounddevice(sd_module)
        self._lock = threading.RLock()
        self._active_stream: Any = None
        self.device_spec = device if device is not None else voice_device_from_env()
        self.device_info = resolve_input_device(self.sd, self.device_spec)
        self.device_index: int | None = self.device_info.get("index")
        self.device_name: str = str(self.device_info.get("name") or "default")
        self.device_hostapi: str = str(self.device_info.get("hostapi_name") or "")
        self.device_warning: str = str(self.device_info.get("warning") or "")
        self.native_sample_rate: int = int(self.device_info.get("default_samplerate") or SAMPLE_RATE)
        self.max_input_channels: int = max(1, int(self.device_info.get("max_input_channels") or CHANNELS))
        self.capture_sample_rate: int = SAMPLE_RATE
        self.capture_channels: int = CHANNELS
        self._preferred_capture: tuple[int, int] | None = None

    @property
    def resampling_active(self) -> bool:
        return self.capture_sample_rate != SAMPLE_RATE or self.capture_channels != CHANNELS

    def info(self) -> dict[str, Any]:
        return {
            "device_index": self.device_index,
            "device_name": self.device_name,
            "hostapi": self.device_hostapi,
            "native_sample_rate": self.native_sample_rate,
            "capture_sample_rate": self.capture_sample_rate,
            "capture_channels": self.capture_channels,
            "target_sample_rate": SAMPLE_RATE,
            "resampling": self.resampling_active,
            "matched_by": self.device_info.get("matched_by", ""),
            "warning": self.device_warning,
        }

    def describe(self) -> str:
        idx_part = f"[{self.device_index}] " if self.device_index is not None else ""
        api_part = f" ({self.device_hostapi})" if self.device_hostapi else ""
        ch_part = "mono" if self.capture_channels == 1 else f"{self.capture_channels}ch"
        if self.resampling_active:
            rate_part = f"capture {self.capture_sample_rate} Hz {ch_part} -> resample to {SAMPLE_RATE} Hz mono"
        else:
            rate_part = f"capture {SAMPLE_RATE} Hz mono (native)"
        return f"{idx_part}{self.device_name}{api_part} · {rate_part}"

    def _capture_candidates(self) -> list[tuple[int, int]]:
        candidates: list[tuple[int, int]] = []
        if self._preferred_capture is not None:
            candidates.append(self._preferred_capture)
        rates: list[int] = [SAMPLE_RATE]
        if self.native_sample_rate > 0 and self.native_sample_rate not in rates:
            rates.append(self.native_sample_rate)
        for fallback_rate in (48000, 44100):
            if fallback_rate not in rates:
                rates.append(fallback_rate)
        for r in rates:
            candidates.append((r, 1))
        if self.max_input_channels >= 2:
            for r in (self.native_sample_rate, 48000, 44100, SAMPLE_RATE):
                if r > 0:
                    candidates.append((r, 2))
        seen: set[tuple[int, int]] = set()
        ordered: list[tuple[int, int]] = []
        for pair in candidates:
            if pair not in seen:
                seen.add(pair)
                ordered.append(pair)
        return ordered

    def _make_stream_kwargs(self, rate: int, channels: int, block: int) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "samplerate": rate,
            "channels": channels,
            "dtype": "int16",
            "blocksize": block,
        }
        if self.device_index is not None:
            kwargs["device"] = self.device_index
        return kwargs

    def probe(self) -> dict[str, Any]:
        """Determines a working capture mode for the selected microphone (16 kHz native or native rate with resampling)."""
        check_fn = getattr(self.sd, "check_input_settings", None)
        if callable(check_fn):
            for rate, ch in self._capture_candidates():
                kw: dict[str, Any] = {"samplerate": rate, "channels": ch, "dtype": "int16"}
                if self.device_index is not None:
                    kw["device"] = self.device_index
                try:
                    check_fn(**kw)
                    self.capture_sample_rate = rate
                    self.capture_channels = ch
                    self._preferred_capture = (rate, ch)
                    return self.info()
                except Exception:
                    continue
        # Fallback check via a brief stream open
        opened = self._open_stream(0.1)
        if opened is not None:
            stream, _rate, _ch, _block = opened
            try:
                stream.__exit__(None, None, None)
            except Exception:
                pass
            finally:
                self._clear_stream(stream)
        return self.info()

    def _open_stream(
        self,
        chunk_sec: float = 0.1,
        stop_event: threading.Event | None = None,
    ) -> tuple[Any, int, int, int] | None:
        """Atomically opens and starts RawInputStream, falling back to the device's native sample rate if 16 kHz fails."""
        last_exc: Exception | None = None
        for rate, ch in self._capture_candidates():
            block = max(1, int(round(rate * chunk_sec)))
            with self._lock:
                if stop_event is not None and stop_event.is_set():
                    return None
                stream = None
                try:
                    stream = self.sd.RawInputStream(**self._make_stream_kwargs(rate, ch, block))
                    stream.__enter__()
                except Exception as exc:
                    last_exc = exc
                    if stream is not None:
                        for method in ("abort", "stop", "close"):
                            fn = getattr(stream, method, None)
                            if callable(fn):
                                try:
                                    fn()
                                except Exception:
                                    pass
                    continue
                self._active_stream = stream
                self.capture_sample_rate = rate
                self.capture_channels = ch
                self._preferred_capture = (rate, ch)
                return stream, rate, ch, block
        if last_exc is not None:
            self._preferred_capture = None
            raise last_exc
        return None

    def _clear_stream(self, stream) -> None:
        with self._lock:
            if self._active_stream is stream:
                self._active_stream = None

    def release(self) -> None:
        """Immediately closes and releases the active microphone audio stream (on exit, mute, or OS sleep)."""
        with self._lock:
            stream = self._active_stream
            self._active_stream = None
        if stream is None:
            return
        for method in ("abort", "stop", "close"):
            fn = getattr(stream, method, None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass

    def close(self) -> None:
        self.release()

    def record_while(self, pressed, *, stop_event: threading.Event | None = None) -> bytes:
        frames: list[bytes] = []
        chunk_sec = 0.1
        limit = int(round(MAX_SPEECH_SECONDS / chunk_sec))
        opened = self._open_stream(chunk_sec, stop_event=stop_event)
        if opened is None:
            return b""
        stream, cap_rate, cap_ch, block = opened
        try:
            while pressed() and len(frames) < limit:
                if stop_event is not None and stop_event.is_set():
                    break
                data, _overflow = stream.read(block)
                chunk = resample_pcm16_to_16k_mono(bytes(data), cap_rate, cap_ch, SAMPLE_RATE)
                if chunk:
                    frames.append(chunk)
        finally:
            try:
                stream.__exit__(None, None, None)
            except Exception:
                pass
            self._clear_stream(stream)
        return b"".join(frames)

    def record_vad(
        self,
        rms_threshold: float | None = None,
        silence_sec: float = 1.0,
        max_sec: float = MAX_SPEECH_SECONDS,
        pre_roll: float = 0.3,
        wait_sec: float = 2.0,
        stop_event: threading.Event | None = None,
        on_speech_start: Callable[[float], Any] | None = None,
        on_chunk: Callable[[bytes, float], Any] | None = None,
    ) -> bytes:
        """Waits for speech above the RMS threshold and records until silence_sec pause, max_sec limit, or stop_event.
        Returns 16000 Hz mono int16 PCM (resampled from the device's native rate when needed)."""
        threshold = vad_rms_from_env() if rms_threshold is None else float(rms_threshold)
        chunk_sec = 0.1
        wait_limit = max(1, int(round(wait_sec / chunk_sec)))
        silence_limit = max(1, int(round(silence_sec / chunk_sec)))
        max_chunks = max(1, int(round(max_sec / chunk_sec)))
        pre_len = max(0, int(round(pre_roll / chunk_sec)))
        ring: deque[bytes] = deque(maxlen=pre_len)
        frames: list[bytes] = []

        opened = self._open_stream(chunk_sec, stop_event=stop_event)
        if opened is None:
            return b""
        stream, cap_rate, cap_ch, block = opened
        try:
            triggered = False
            for _ in range(wait_limit):
                if stop_event is not None and stop_event.is_set():
                    return b""
                data, _overflow = stream.read(block)
                chunk = resample_pcm16_to_16k_mono(bytes(data), cap_rate, cap_ch, SAMPLE_RATE)
                rms = pcm_rms(chunk)
                if rms >= threshold:
                    triggered = True
                    if callable(on_speech_start):
                        try:
                            on_speech_start(rms)
                        except Exception:
                            pass
                    frames.extend(ring)
                    frames.append(chunk)
                    if callable(on_chunk):
                        try:
                            for pre_c in ring:
                                on_chunk(pre_c, pcm_rms(pre_c))
                            on_chunk(chunk, rms)
                        except Exception:
                            pass
                    break
                if pre_len:
                    ring.append(chunk)

            if not triggered:
                return b""

            silent = 0
            while len(frames) < max_chunks:
                if stop_event is not None and stop_event.is_set():
                    break
                data, _overflow = stream.read(block)
                chunk = resample_pcm16_to_16k_mono(bytes(data), cap_rate, cap_ch, SAMPLE_RATE)
                rms = pcm_rms(chunk)
                frames.append(chunk)
                if callable(on_chunk):
                    try:
                        on_chunk(chunk, rms)
                    except Exception:
                        pass
                if rms >= threshold:
                    silent = 0
                else:
                    silent += 1
                    if silent >= silence_limit:
                        break
        finally:
            try:
                stream.__exit__(None, None, None)
            except Exception:
                pass
            self._clear_stream(stream)
        return b"".join(frames)


def run_mic_meter(
    recorder: Recorder,
    *,
    rms_threshold: float | None = None,
    duration_sec: float | None = None,
    stop_event: threading.Event | None = None,
    out_fn: Callable[[str], Any] = print,
) -> dict[str, Any]:
    """Real-time microphone volume meter (--meter) for diagnosing capture and tuning the RMS threshold."""
    threshold = vad_rms_from_env() if rms_threshold is None else float(rms_threshold)
    chunk_sec = 0.1
    max_chunks = max(1, int(round(duration_sec / chunk_sec))) if duration_sec is not None else None
    opened = recorder._open_stream(chunk_sec, stop_event=stop_event)
    if opened is None:
        return {"chunks": 0, "max_rms": 0.0, "avg_rms": 0.0, "triggered_chunks": 0, "threshold": threshold}
    stream, cap_rate, cap_ch, block = opened
    out_fn(f"[mic] {recorder.describe()}")
    out_fn(f"Real-time microphone level (threshold J_VOICE_RMS_THRESHOLD={threshold:.0f}). Press Ctrl+C to exit:")
    chunks_read = 0
    triggered_chunks = 0
    max_rms = 0.0
    sum_rms = 0.0
    try:
        while max_chunks is None or chunks_read < max_chunks:
            if stop_event is not None and stop_event.is_set():
                break
            data, _overflow = stream.read(block)
            chunk = resample_pcm16_to_16k_mono(bytes(data), cap_rate, cap_ch, SAMPLE_RATE)
            rms = pcm_rms(chunk)
            peak = pcm_peak(chunk)
            chunks_read += 1
            sum_rms += rms
            if rms > max_rms:
                max_rms = rms
            is_speech = rms >= threshold
            if is_speech:
                triggered_chunks += 1
            bar_len = min(30, int(round(rms / max(15.0, threshold * 0.25))))
            bar = "#" * bar_len + "." * (30 - bar_len)
            mark = " SPEECH!" if is_speech else ""
            out_fn(f"  RMS: {rms:6.1f} | peak: {peak:5d} | [{bar}]{mark}")
    except KeyboardInterrupt:
        pass
    finally:
        try:
            stream.__exit__(None, None, None)
        except Exception:
            pass
        recorder._clear_stream(stream)
    avg_rms = (sum_rms / chunks_read) if chunks_read else 0.0
    if max_rms < 1.0:
        out_fn(
            "WARNING: silence detected from the selected microphone (RMS=0). Check the headset boom/mute switch, "
            "Windows microphone permissions, or try another index from --list-devices (e.g. MME/DirectSound)."
        )
    else:
        rec_thr = max(20, int(round(min(max_rms * 0.35, max(30.0, avg_rms * 2.2)))))
        out_fn(
            f"Meter summary: max RMS={max_rms:.1f} · avg RMS={avg_rms:.1f} · triggered={triggered_chunks}/{chunks_read}. "
            f"Suggested j.env setting: J_VOICE_RMS_THRESHOLD={rec_thr}"
        )
    return {
        "chunks": chunks_read,
        "max_rms": round(max_rms, 2),
        "avg_rms": round(avg_rms, 2),
        "triggered_chunks": triggered_chunks,
        "threshold": threshold,
    }


# ---------- J brain and J_Bridge connectivity ----------
def ask_bridge(
    bridge: str,
    user: str,
    text: str,
    timeout: float = 20.0,
    game: str = "ron",
    endpoint: str = "/chat",
) -> str:
    payload = json.dumps({"user": user, "text": text, "game": game}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(bridge.rstrip("/") + endpoint, payload, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return str(data.get("reply") or data.get("chat_reply") or "")
    except Exception as exc:
        return f"Bridge unavailable ({exc}). Start the core: python j_launcher.py start core"


_STOP_CMDS = {"стоп", "тихо", "замолчи", "хватит говорить", "stop talking", "mute"}
_VOL_UP_CMDS = {"громче", "погромче", "louder", "volume up"}
_VOL_DOWN_CMDS = {"тише", "потише", "quieter", "volume down"}
_RATE_UP_CMDS = {"быстрее", "говори быстрее", "faster"}
_RATE_DOWN_CMDS = {"медленнее", "говори медленнее", "slower"}
_REPEAT_CMDS = {"повтори", "что ты сказала", "повтори ответ", "repeat"}


class VoiceAssistant:
    """Hardware-independent bilingual wake-word filtering, J_Bridge/core command routing, and TTS dispatch."""

    def __init__(
        self,
        bridge: str,
        user: str,
        speaker,
        say=print,
        game: str | None = None,
        wake_words: list[str] | tuple[str, ...] | None = None,
        *,
        payday_processor=None,
        payday_bridge=None,
        local_bridge=None,
        pd2_buffer_dir: Path | str | None = None,
        wake_grace_sec: float = 0.0,
    ) -> None:
        self.bridge = bridge
        self.user = user
        self.speaker = speaker
        self.say = say
        self.payday_processor = payday_processor
        self.payday_bridge = payday_bridge
        self.local_bridge = local_bridge
        self.pd2_buffer_dir = Path(pd2_buffer_dir) if pd2_buffer_dir else None
        self.wake_grace_sec = max(0.0, float(wake_grace_sec))
        self.last_reply: str = ""
        self.last_active_ts: float = 0.0
        self.last_heard: str = ""
        self.last_routed_command: str | None = None
        self.game: str = game or os.environ.get("J_VOICE_GAME", "ron") or "ron"
        if wake_words is not None:
            self.wake_words = list(wake_words)
        else:
            env_wake = os.environ.get("J_WAKE_WORDS", "")
            parsed = [w.strip() for w in env_wake.split(",") if w.strip()]
            self.wake_words = list(dict.fromkeys(parsed + list(DEFAULT_WAKE_WORDS))) if parsed else list(DEFAULT_WAKE_WORDS)

    def _dispatch_to_j(self, payload_text: str, *, is_command: bool) -> str:
        # 1. Embedded PaydayUDPBridge (inside j_core.py): process immediately and update commands.json
        if self.payday_bridge is not None:
            proc = self.payday_bridge.processor
            if is_command or proc.in_game:
                out = proc.handle_packet(
                    {"kind": "chat", "user": self.user, "id": f"voice:{self.user}", "text": payload_text, "source": "voice"}
                )
                if getattr(self.payday_bridge, "buffer_dir", None) is not None:
                    self.payday_bridge._write_buffer_command(out)
                return str(out.get("chat_reply") or "")

        # 2. Direct PaydayBridgeProcessor (used in tests and embedded mode)
        if self.payday_processor is not None:
            if is_command or getattr(self.payday_processor, "in_game", False):
                out = self.payday_processor.handle_packet(
                    {"kind": "chat", "user": self.user, "id": f"voice:{self.user}", "text": payload_text, "source": "voice"}
                )
                return str(out.get("chat_reply") or "")

        # 3. Direct local Bridge (inside j_core.py without active PAYDAY 2 session)
        if self.local_bridge is not None:
            out = self.local_bridge.chat(self.user, payload_text, game=self.game, ident=f"voice:{self.user}")
            return str(out.get("reply") or "")

        # 4. HTTP request to J core (/payday/chat for J_Bridge commands, otherwise /chat) — without duplicating to chat_in.json
        if self.bridge:
            if is_command or self.game == "payday2":
                try:
                    reply = ask_bridge(self.bridge, self.user, payload_text, game="payday2", endpoint="/payday/chat")
                except TypeError:
                    reply = ask_bridge(self.bridge, self.user, payload_text, game="payday2")
                if reply and not reply.startswith("Bridge unavailable"):
                    return reply
            else:
                reply = ask_bridge(self.bridge, self.user, payload_text, game=self.game)
                if reply and not reply.startswith("Bridge unavailable"):
                    return reply

        # 5. Fallback chat_in.json file channel (when HTTP core is unreachable or direct SuperBLT buffer is selected)
        if self.pd2_buffer_dir is not None and self.pd2_buffer_dir.is_dir():
            if write_payday_chat_in(self.pd2_buffer_dir, self.user, payload_text):
                return f"Command forwarded to J_Bridge: {payload_text}"

        if self.bridge:
            return ask_bridge(self.bridge, self.user, payload_text, game=self.game)
        return ""

    def handle_text(self, text: str, require_wake: bool = False) -> str:
        raw = (text or "").strip()
        if not raw:
            return ""
        self.last_heard = raw

        enforce_wake = bool(require_wake)
        if enforce_wake and self.wake_grace_sec > 0.0 and (time.time() - self.last_active_ts) <= self.wake_grace_sec:
            enforce_wake = False

        routed = route_voice_phrase(raw, require_wake=enforce_wake, wake_words=self.wake_words)
        if not routed["accepted"]:
            if enforce_wake:
                self.say(f"[ignored] «{raw}» (no wake word: J)")
            return ""

        body = routed["body"]
        self.say(f"You: {body}")

        cmd_norm = re.sub(r"\s+", " ", body.lower()).strip(" .,!?;:…—-\"'")
        if cmd_norm in _STOP_CMDS:
            self.speaker.stop()
            reply = "Молчу."
            self.say(f"J: {reply}")
            return reply

        local_reply: str | None = None
        if cmd_norm in _VOL_UP_CMDS:
            self.speaker.volume = min(100, self.speaker.volume + 20)
            local_reply = f"Громкость: {self.speaker.volume}%."
        elif cmd_norm in _VOL_DOWN_CMDS:
            self.speaker.volume = max(10, self.speaker.volume - 20)
            local_reply = f"Громкость: {self.speaker.volume}%."
        elif cmd_norm in _RATE_UP_CMDS:
            self.speaker.rate = min(10, self.speaker.rate + 2)
            local_reply = f"Скорость речи: {self.speaker.rate}."
        elif cmd_norm in _RATE_DOWN_CMDS:
            self.speaker.rate = max(-10, self.speaker.rate - 2)
            local_reply = f"Скорость речи: {self.speaker.rate}."
        elif cmd_norm in _REPEAT_CMDS:
            local_reply = self.last_reply if self.last_reply else "Повторять пока нечего."

        if local_reply is not None:
            self.say(f"J: {local_reply}")
            self.speaker.speak(local_reply)
            return local_reply

        mapped_cmd = routed["command"]
        payload_text = routed["payload_text"]
        self.last_routed_command = mapped_cmd
        if mapped_cmd is not None:
            self.say(f"[command] «{body}» -> {mapped_cmd}")

        reply = self._dispatch_to_j(payload_text, is_command=(mapped_cmd is not None))
        self.last_reply = reply
        self.last_active_ts = time.time()
        if reply:
            self.say(f"J: {reply}")
            self.speaker.speak(reply)
        return reply

    def handle_speech(
        self,
        pcm: bytes,
        stt,
        require_wake: bool = False,
        *,
        show_partials: bool = True,
    ) -> str:
        if len(pcm) < int(SAMPLE_RATE * 2 * MIN_SPEECH_SECONDS):
            return ""  # too short: accidental click or noise burst
        dur_sec = len(pcm) / float(SAMPLE_RATE * 2)
        rms = pcm_rms(pcm)
        lang = ""
        last_partial_printed = {"txt": ""}

        def _on_partial(plang: str, ptxt: str) -> None:
            if not show_partials:
                return
            if ptxt and ptxt != last_partial_printed["txt"]:
                last_partial_printed["txt"] = ptxt
                self.say(f"[partial/{plang}] «{ptxt}»")

        if hasattr(stt, "transcribe_bilingual"):
            try:
                bi = stt.transcribe_bilingual(pcm, on_partial=_on_partial)
            except TypeError:
                bi = stt.transcribe_bilingual(pcm)
            text = str(bi.get("text") or "").strip()
            lang = str(bi.get("lang") or "").strip()
        else:
            text = str(stt.transcribe(pcm) or "").strip()
        if not text:
            self.say(f"[mic] speech not recognized (RMS={rms:.0f}, duration {dur_sec:.1f}s)")
            return ""
        tag = f"recognized/{lang}" if lang and lang != "none" else "recognized"
        self.say(f"[{tag}] «{text}» (RMS={rms:.0f}, {dur_sec:.1f}s)")
        return self.handle_text(text, require_wake=require_wake)


# ---------- microphone controller started strictly with the J core ----------
class VoiceController:
    """Manages the microphone lifecycle (16 kHz mono, sounddevice) inside the J core:
    starts strictly in Core.start(), supports instant mic toggling, and guarantees release on close/sleep."""

    def __init__(
        self,
        *,
        bridge_url: str | None = None,
        user: str | None = None,
        local_bridge=None,
        payday_bridge=None,
        models_dir: Path | str | None = None,
        require_wake: bool = True,
        stt=None,
        recorder=None,
        speaker=None,
        say=print,
    ) -> None:
        self.bridge_url = bridge_url or core_url()
        self.user = user or os.environ.get("J_VOICE_USER", "Player") or "Player"
        self.local_bridge = local_bridge
        self.payday_bridge = payday_bridge
        self.models_dir = Path(models_dir) if models_dir else None
        self.require_wake = bool(require_wake)
        self.say = say

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._mic_stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._running: bool = False
        self._mic_enabled: bool = False
        self._listening: bool = False
        self._loading: bool = False
        self._suspended_for_sleep: bool = False
        self._error: str = ""

        self._stt = stt
        self._recorder = recorder
        self._speaker = speaker if speaker is not None else Speaker(
            int(os.environ.get("J_TTS_RATE", "0") or 0),
            int(os.environ.get("J_TTS_VOLUME", "100") or 100),
            enabled=tts_enabled_from_env(),
        )
        self.assistant = VoiceAssistant(
            self.bridge_url,
            self.user,
            self._speaker,
            say=self.say,
            game="payday2" if payday_bridge is not None else None,
            payday_bridge=payday_bridge,
            local_bridge=local_bridge,
        )

    def _has_local_models(self) -> bool:
        if self._stt is not None:
            return True
        found = discover_vosk_models(self.models_dir)
        if not found["available"]:
            self._error = f"Local Vosk models not found in {found['models_dir']}"
            return False
        return True

    def _ensure_backends(self) -> bool:
        if self._stt is None:
            if not self._has_local_models():
                return False
            try:
                self._stt = VoskSTT(models_dir=self.models_dir, wake_words=self.assistant.wake_words)
            except (SystemExit, Exception) as exc:
                self._error = str(exc)
                return False
        if self._recorder is None:
            try:
                self._recorder = Recorder()
                self._recorder.probe()
            except (SystemExit, Exception) as exc:
                self._error = str(exc)
                return False
        self._error = ""
        return True

    def start(self, *, enable_mic: bool = True) -> bool:
        """Starts background microphone capture (called strictly from Core.start()).
        Heavy local Vosk models load in a background thread so HTTP core startup is not delayed."""
        with self._lock:
            if self._running:
                if enable_mic and not self._mic_enabled:
                    self.set_mic_enabled(True)
                return True
            self._stop_event.clear()
            self._running = True
            self._suspended_for_sleep = False
            if not enable_mic:
                self._mic_enabled = False
                self._mic_stop_event.set()
                return True
            if not self._has_local_models():
                self._mic_enabled = False
                self._mic_stop_event.set()
                return False
            self._mic_enabled = True
            self._mic_stop_event.clear()
            self._thread = threading.Thread(target=self._capture_loop, name="J_Voice_Mic", daemon=True)
            self._thread.start()
            return True

    def _capture_loop(self) -> None:
        while not self._stop_event.is_set():
            if not self._mic_enabled or self._suspended_for_sleep:
                self._listening = False
                self._stop_event.wait(0.15)
                continue
            if self._stt is None or self._recorder is None:
                self._loading = True
                ok_backends = self._ensure_backends()
                self._loading = False
                if not ok_backends:
                    with self._lock:
                        self._mic_enabled = False
                        self._mic_stop_event.set()
                    if self._error:
                        self.say(f"[voice] Microphone capture stopped: {self._error}")
                    continue
                if self._stop_event.is_set() or not self._mic_enabled or self._suspended_for_sleep:
                    continue
                if self._recorder is not None:
                    if self._recorder.device_warning:
                        self.say(f"[voice] WARNING: {self._recorder.device_warning}")
                    self.say(f"[voice] Microphone: {self._recorder.describe()}")
            self._listening = True
            try:
                pcm = self._recorder.record_vad(
                    wait_sec=1.5,
                    stop_event=self._mic_stop_event,
                    on_speech_start=lambda rms: self.say(f"[mic] Speech detected (RMS={rms:.0f}) — listening..."),
                )
                if pcm and not self._stop_event.is_set() and self._mic_enabled and not self._suspended_for_sleep:
                    self.assistant.handle_speech(pcm, self._stt, require_wake=self.require_wake)
            except Exception as exc:
                if self._stop_event.is_set() or self._mic_stop_event.is_set() or not self._mic_enabled or self._suspended_for_sleep:
                    self._listening = False
                    continue
                self._error = str(exc)
                if self._recorder is not None:
                    self._recorder.release()
                self._listening = False
                self._stop_event.wait(1.0)
        self._listening = False
        if self._recorder is not None:
            self._recorder.release()

    def set_mic_enabled(self, enabled: bool) -> dict[str, Any]:
        """Enables or disables the microphone on the fly, immediately releasing the audio stream when disabled."""
        want = bool(enabled)
        with self._lock:
            if not want:
                self._mic_enabled = False
                self._listening = False
                self._mic_stop_event.set()
                if self._recorder is not None:
                    self._recorder.release()
                return self.status()

            if not self._has_local_models():
                self._mic_enabled = False
                self._mic_stop_event.set()
                return self.status()

            self._mic_enabled = True
            self._suspended_for_sleep = False
            self._mic_stop_event.clear()
            if self._running and (self._thread is None or not self._thread.is_alive()):
                self._stop_event.clear()
                self._thread = threading.Thread(target=self._capture_loop, name="J_Voice_Mic", daemon=True)
                self._thread.start()
            return self.status()

    def toggle_mic(self) -> dict[str, Any]:
        return self.set_mic_enabled(not self._mic_enabled)

    def pause_for_sleep(self) -> None:
        """Releases the microphone when the system enters sleep."""
        with self._lock:
            self._suspended_for_sleep = True
            self._listening = False
            self._mic_stop_event.set()
            if self._recorder is not None:
                self._recorder.release()
            if self._speaker is not None:
                self._speaker.stop()

    def resume_after_sleep(self) -> None:
        """Resumes microphone capture after OS wake if the microphone was enabled."""
        with self._lock:
            self._suspended_for_sleep = False
            if self._running and self._mic_enabled:
                self._mic_stop_event.clear()
                if self._thread is None or not self._thread.is_alive():
                    if self._has_local_models():
                        self._thread = threading.Thread(target=self._capture_loop, name="J_Voice_Mic", daemon=True)
                        self._thread.start()

    def stop(self) -> None:
        """Fully stops capture and guarantees release of the microphone and speech synthesizer."""
        with self._lock:
            self._running = False
            self._mic_enabled = False
            self._listening = False
            self._stop_event.set()
            self._mic_stop_event.set()
            rec = self._recorder
            spk = self._speaker
            th = self._thread
            self._thread = None
        if rec is not None:
            rec.release()
        if spk is not None:
            spk.stop()
        if th is not None and th.is_alive():
            th.join(timeout=2.0)

    def status(self) -> dict[str, Any]:
        found = discover_vosk_models(self.models_dir)
        rec_info = self._recorder.info() if self._recorder is not None else {}
        return {
            "running": self._running,
            "mic_enabled": self._mic_enabled,
            "listening": self._listening,
            "loading": self._loading,
            "suspended": self._suspended_for_sleep,
            "driver": AUDIO_DRIVER,
            "sample_rate": SAMPLE_RATE,
            "capture_sample_rate": rec_info.get("capture_sample_rate", SAMPLE_RATE),
            "resampling": bool(rec_info.get("resampling", False)),
            "device_index": rec_info.get("device_index"),
            "device_name": rec_info.get("device_name") or voice_device_from_env() or "default",
            "channels": CHANNELS,
            "tts_enabled": bool(getattr(self._speaker, "enabled", True)),
            "models_dir": str(found["models_dir"]),
            "models_ru": str(found["ru"]) if found["ru"] else None,
            "models_en": str(found["en"]) if found["en"] else None,
            "models_available": bool(found["available"]),
            "loaded_langs": self._stt.loaded_languages() if hasattr(self._stt, "loaded_languages") else [],
            "require_wake": self.require_wake,
            "last_heard": self.assistant.last_heard,
            "last_command": self.assistant.last_routed_command,
            "error": self._error,
        }


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    load_env()
    args = list(sys.argv[1:] if argv is None else argv)

    if any(a in ("--list-devices", "-l", "list-devices") for a in args):
        devices = list_input_devices()
        print(format_input_devices(devices))
        return 0

    cli_device: str | None = None
    for idx, tok in enumerate(args):
        if tok == "--device" and idx + 1 < len(args):
            cli_device = args[idx + 1]
        elif tok.startswith("--device="):
            cli_device = tok.split("=", 1)[1]

    tts_enabled = tts_enabled_from_env()
    speaker = Speaker(
        int(os.environ.get("J_TTS_RATE", "0") or 0),
        int(os.environ.get("J_TTS_VOLUME", "100") or 100),
        enabled=tts_enabled,
    )

    if any(a in ("--test-voice", "--test-tts") for a in args):
        flag_name = "--test-voice" if "--test-voice" in args else "--test-tts"
        ti = args.index(flag_name)
        sample_parts = [a for a in args[ti + 1 :] if not a.startswith("-")]
        sample = " ".join(sample_parts).strip() or "Проверка голоса Джей. Связь установлена, готова к бою."
        print(
            f"TTS check (Speaker): engine={speaker.engine} · "
            f"J_TTS_ENABLED={'1' if speaker.enabled else '0'} · rate={speaker.rate} · volume={speaker.volume}"
        )
        voices = Speaker.installed_voices()
        if voices:
            print("Installed Windows voices (SAPI5): " + ", ".join(voices))
        if Speaker.russian_voice_installed() is False:
            print(
                "WARNING: no Russian voice found in Windows SAPI5 — English voices (David/Zira) "
                "may silently skip Cyrillic text. Add a Russian voice in Settings -> Time & Language -> Speech."
            )
        ok_tts, msg_tts = speaker.speak_sync(sample)
        if ok_tts:
            print(f"✓ TTS played: {msg_tts}")
            return 0
        print(f"✗ TTS error: {msg_tts}")
        if speaker.last_error and speaker.last_error != msg_tts:
            print(f"  speaker.last_error: {speaker.last_error}")
        return 1

    if "--meter" in args:
        mi = args.index("--meter")
        dur_arg: float | None = None
        if mi + 1 < len(args) and not args[mi + 1].startswith("-"):
            try:
                dur_arg = max(0.2, float(args[mi + 1]))
            except ValueError:
                dur_arg = None
        recorder = Recorder(device=cli_device)
        if recorder.device_warning:
            print(f"WARNING: {recorder.device_warning}")
        try:
            recorder.probe()
        except Exception as exc:
            print(f"WARNING: failed to probe microphone mode ({exc}) — attempting direct open.")
        run_mic_meter(recorder, rms_threshold=vad_rms_from_env(), duration_sec=dur_arg)
        return 0

    bridge = core_url()
    user = os.environ.get("J_VOICE_USER", "Player")
    found = discover_vosk_models()
    default_stt = "vosk" if found["available"] else "text"
    mode = (os.environ.get("J_STT") or default_stt).strip().lower()

    pd2_buf = None
    try:
        import j_payday_bridge
        pd2_buf = j_payday_bridge.find_payday2_bridge_dir()
    except Exception:
        pd2_buf = None

    default_game = os.environ.get("J_VOICE_GAME") or ("payday2" if pd2_buf else "ron")
    assistant = VoiceAssistant(bridge, user, speaker, game=default_game, pd2_buffer_dir=pd2_buf)

    voice = Speaker.russian_voice_installed()
    if voice is False:
        print("WARNING: no Russian voice installed on Windows; J will pronounce Russian text poorly. "
              "Add a voice: Settings -> Time & Language -> Speech -> Add voices.")
    print(
        f"J voice assistant (Vosk RU+EN / {AUDIO_DRIVER} {SAMPLE_RATE} Hz mono). "
        f"Bridge: {bridge}. Profile: {user} ({assistant.game}). Mode: {mode}. "
        f"TTS: {'ON' if speaker.enabled else 'OFF (J_TTS_ENABLED=0)'}."
    )
    if found["available"]:
        print(f"Local Vosk models: RU={found['ru'] or 'none'} · EN={found['en'] or 'none'}")

    if mode == "text":
        print("Type a phrase and press Enter; J will respond in text and speech. Empty line or Ctrl+C to exit.")
        while True:
            try:
                line = input("> ")
            except (EOFError, KeyboardInterrupt):
                break
            if not line.strip():
                break
            assistant.handle_text(line)
        speaker.stop()
        return 0

    if mode != "vosk":
        raise SystemExit(f"Unknown J_STT={mode!r}: available options are text or vosk.")
    vmode = (os.environ.get("J_VOICE_MODE", "wake") or "wake").strip().lower()
    if vmode not in ("ptt", "vad", "wake"):
        raise SystemExit(f"Unknown J_VOICE_MODE={vmode!r}: available options are ptt, vad, or wake.")

    # Load all discovered local models (RU + EN) via discover_vosk_models() (including J_VOSK_MODEL)
    stt = VoskSTT(wake_words=assistant.wake_words)
    recorder = Recorder(device=cli_device)
    if recorder.device_warning:
        print(f"WARNING: {recorder.device_warning}")
    try:
        recorder.probe()
    except Exception as exc:
        print(f"WARNING: failed to probe microphone mode ({exc}) — will open on record.")
    rms_thr = vad_rms_from_env()
    print(
        f"Microphone: {recorder.describe()} · threshold J_VOICE_RMS_THRESHOLD={rms_thr:.0f} "
        "(devices: --list-devices · level: --meter · voice test: --test-voice)"
    )
    stop_ev = threading.Event()

    try:
        from j_mind import SystemSleepWatcher
        sleep_watcher = SystemSleepWatcher()
    except Exception:
        sleep_watcher = None

    def _on_speech_start(rms: float) -> None:
        print(f"[mic] Speech detected (RMS={rms:.0f}, threshold={rms_thr:.0f}) — listening...", flush=True)

    try:
        if vmode == "ptt":
            code = key_code(os.environ.get("J_PTT_KEY", "F9"))
            print(f"Hold {os.environ.get('J_PTT_KEY', 'F9').upper()}, speak, then release. Ctrl+C to exit.")
            while not stop_ev.is_set():
                if sleep_watcher is not None and sleep_watcher.poll() is not None:
                    recorder.release()
                    speaker.stop()
                if key_down(code):
                    speaker.stop()
                    print("[mic] Recording (push-to-talk)...", flush=True)
                    pcm = recorder.record_while(lambda: key_down(code), stop_event=stop_ev)
                    assistant.handle_speech(pcm, stt)
                time.sleep(0.02)
        else:
            require_wake = vmode == "wake"
            if require_wake:
                print("Wake mode (RU+EN): start with the wake word (J / Hey J). Ctrl+C to exit.")
            else:
                print("VAD mode: speak into the microphone — recording stops after a pause. Ctrl+C to exit.")
            while not stop_ev.is_set():
                if sleep_watcher is not None and sleep_watcher.poll() is not None:
                    recorder.release()
                    speaker.stop()
                    time.sleep(0.5)
                    continue
                try:
                    pcm = recorder.record_vad(
                        rms_threshold=rms_thr,
                        stop_event=stop_ev,
                        on_speech_start=_on_speech_start,
                    )
                except Exception as exc:
                    print(f"[mic] Audio stream error ({exc}) — reconnecting in 1s...", flush=True)
                    recorder.release()
                    recorder._preferred_capture = None
                    time.sleep(1.0)
                    continue
                if pcm:
                    assistant.handle_speech(pcm, stt, require_wake=require_wake)
    except KeyboardInterrupt:
        pass
    finally:
        stop_ev.set()
        recorder.release()
        speaker.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
