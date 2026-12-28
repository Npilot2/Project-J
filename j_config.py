#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Centralized configuration schema for Project J: option names, defaults, types, and descriptions.

Purpose:
  • validate j.env for typos (e.g. "J_DEVELOPER" instead of "J_DEVELOPERS") and invalid values;
  • generate j.env.example with every supported setting and explanation;
  • supply option metadata to j_doctor.py and j_launcher.py.

Runtime modules read values from environment variables (populated from j.env at startup).
Adding a new option requires a single entry in OPTS.
"""
from __future__ import annotations

import difflib
import os
import re
from dataclasses import dataclass
from pathlib import Path

BASE = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Opt:
    key: str
    default: str
    kind: str          # str | int | float | bool | path | dir | csv | ids
    desc: str
    section: str
    secret: bool = False


OPTS: list[Opt] = [
    # --- Core
    Opt("J_PORT", "8765", "int", "J Core HTTP port on 127.0.0.1 (isolated from N/V/Cyn)", "Core"),
    Opt("J_DATA_DIR", "", "dir", "Directory for ALL J data (memory, knowledge, backups, logs). Empty = next to source code. "
        "Prefer a path outside OneDrive, e.g. C:\\JData", "Core"),
    Opt("J_BACKUP_HOURS", "12", "float", "Memory backup interval in hours (0 = disable)", "Core"),
    Opt("J_BACKUP_KEEP", "14", "int", "Maximum number of backup snapshots to retain", "Core"),
    Opt("J_SPAM_LIMIT", "15", "int", "Anti-spam message limit per 10-second window", "Core"),
    # --- Users & Permissions
    Opt("OWNER_DISCORD_ID", "", "ids", "Primary owner Discord user ID (merged into J_OWNERS)", "Users"),
    Opt("J_OWNERS", "", "ids", "Owners allowed to approve knowledge and edit shared memory (comma-separated Discord IDs)", "Users"),
    Opt("J_OWNER_NAMES", "", "csv", "Optional owner display name aliases (comma-separated) for personalized addressing", "Users"),
    Opt("J_DEVELOPERS", "", "ids", "Developers (100% respect): comma-separated Discord ID, mc:Nick, gm:SteamID64, ro:Name, l4:...", "Users"),
    Opt("J_USER_LINKS", "", "str", "Cross-platform profile links: discord_id=mc:Nick=gm:SteamID64;...", "Users"),
    Opt("J_NOTES_OPEN", "1", "bool", "1 = anyone can add shared !note entries, 0 = trusted users only", "Users"),
    Opt("J_RESPECT_DECAY", "1", "float", "Daily respect decay points during inactivity", "Users"),
    # --- Discord
    Opt("DISCORD_TOKEN", "", "str", "Discord bot token (Developer Portal -> Bot). Never share this token", "Discord", secret=True),
    Opt("J_CHANNELS", "", "csv", "Additional Discord channels (comma-separated names; in regular channels the bot replies on @mention, trigger, or !)", "Discord"),
    Opt("J_CORE_URL", "http://127.0.0.1:8765", "str", "J Core URL (used by Discord, voice, and integrations)", "Discord"),
    Opt("J_DISCORD_EMBEDDED", "0", "bool", "1 = run Discord bot with its own embedded brain (fallback mode)", "Discord"),
    # --- Bot-to-Bot Bus & Persona Cloning (J / N / V / Cyn)
    Opt("BOT_NAME", "J", "str", "Bot name/role (J, N, V, Cyn) — selects persona_<name>.py and bus role", "Bot Bus"),
    Opt("BOT_NATIVE_LANG", "ko", "str", "Native bot language for BOT_CHAT_CHANNEL_ID and internal notes (ko for J)", "Bot Bus"),
    Opt("BOT_ID", "", "str", "This bot's Discord or local bus ID (empty = auto-detect on Discord login)", "Bot Bus"),
    Opt("BOT_PERSONA_MODULE", "persona_j", "str", "Explicit Python persona module (e.g. persona_j, persona_n, persona_v, persona_cyn; empty = auto from BOT_NAME)", "Bot Bus"),
    Opt("BOT_TRIGGERS", "", "csv", "Trigger names for replying to humans in regular Discord channels (empty = loaded from persona_*.py)", "Bot Bus"),
    Opt("BOT_CHAT_CHANNEL_ID", "", "str", "Dedicated Discord channel ID for autonomous bot-to-bot banter", "Bot Bus"),
    Opt("BOT_DIALOG_MAX_TURNS", "3", "int", "Hard limit on consecutive turns in a single bot-to-bot dialogue chain", "Bot Bus"),
    Opt("BOT_DIALOG_COOLDOWN_SEC", "300", "float", "Minimum cooldown between automated bot dialogues in seconds (300 = 5 minutes)", "Bot Bus"),
    Opt("BOT_ALLOWED_IDS", "", "csv", "Whitelist of bot IDs (comma-separated) permitted to converse in BOT_CHAT_CHANNEL_ID", "Bot Bus"),
    # --- Telegram
    Opt("TELEGRAM_TOKEN", "", "str", "Telegram bot token (from @BotFather). Never share this token", "Telegram", secret=True),
    Opt("J_TELEGRAM_ALLOWED", "", "csv", "Allowed Telegram user IDs or @usernames (comma-separated; empty = reply to everyone)", "Telegram"),
    Opt("J_TELEGRAM_EMBEDDED", "0", "bool", "1 = run Telegram bot with an embedded brain when Core is offline", "Telegram"),
    # --- WhatsApp
    Opt("WHATSAPP_MODE", "auto", "str", "WhatsApp mode: auto (QR code without token, or Cloud API), web (QR code), cloud (Meta API)", "WhatsApp"),
    Opt("WHATSAPP_PREFIX", "", "str", "Optional command prefix for WhatsApp Web (e.g. !j; empty = reply to all messages)", "WhatsApp"),
    Opt("WHATSAPP_TOKEN", "", "str", "WhatsApp Cloud API access token (Meta Graph API). Never share this token", "WhatsApp", secret=True),
    Opt("WHATSAPP_PHONE_ID", "", "str", "Phone Number ID from Meta Developers (WhatsApp -> API Setup)", "WhatsApp"),
    Opt("WHATSAPP_VERIFY_TOKEN", "", "str", "Secret verification token for Meta webhook registration (hub.verify_token)", "WhatsApp"),
    Opt("WHATSAPP_APP_SECRET", "", "str", "Meta App Secret for verifying X-Hub-Signature-256 webhook signatures (optional)", "WhatsApp", secret=True),
    Opt("WHATSAPP_PORT", "8788", "int", "Local webhook server port for WhatsApp Cloud API (for ngrok / reverse tunnel)", "WhatsApp"),
    Opt("J_WHATSAPP_ALLOWED", "", "csv", "Allowed WhatsApp phone numbers (comma-separated; empty = reply to everyone)", "WhatsApp"),
    Opt("J_WHATSAPP_EMBEDDED", "0", "bool", "1 = run WhatsApp bot with an embedded brain when Core is offline", "WhatsApp"),
    # --- Learning & LLM
    Opt("J_STUDY_MINUTES", "30", "float", "How often J studies the next queued topic in minutes (0 = disable)", "Learning"),
    Opt("J_AUTO_TOPICS", "1", "bool", "1 = automatically queue study topics from unanswered questions", "Learning"),
    Opt("J_AUTO_LEARN", "0", "bool", "1 = automatically select safe topics and expand the knowledge base on schedule", "Learning"),
    Opt("J_CONTACT", "", "str", "Your handle or contact email sent in User-Agent for wiki requests (per wiki policy)", "Learning"),
    Opt("J_LLM_PROVIDER", "off", "str", "Optional LLM provider: off, ollama, openai, gemini", "Learning"),
    Opt("J_LLM_URL", "", "str", "LLM API endpoint URL (e.g. http://127.0.0.1:11434/api/chat)", "Learning"),
    Opt("J_LLM_MODEL", "", "str", "LLM model name", "Learning"),
    Opt("J_LLM_KEY", "", "str", "LLM API key", "Learning", secret=True),
    Opt("J_STUDY_LLM", "1", "bool", "1 = detect broad study/work topics via LLM when enabled; 0 = local fast triggers only", "Learning"),
    # --- Games
    Opt("GMOD_DATA", "", "dir", "Path to garrysmod\\data (if Core cannot auto-detect it)", "Games"),
    Opt("GMOD_AUTO_AI", "1", "bool", "1 = enable autonomous tactical AI for J in Garry's Mod (fearless, admin defense, weapon/cover tactics)", "Games"),
    Opt("GMOD_BOT_ID", "J", "str", "Unique bot identifier in Garry's Mod (J, N, V, Cyn; defaults to BOT_NAME)", "Games"),
    Opt("GMOD_BOT_NAME", "SD J", "str", "Display name in Garry's Mod (SD J, SD N, SD V, SD Cyn)", "Games"),
    Opt("GMOD_CHANNEL", "j", "str", "Isolated channel subdirectory under garrysmod\\data\\<channel> (j, n, v, cyn) for multi-bot setups", "Games"),
    Opt("PD2_DIR", "", "dir", "PAYDAY 2 installation directory (if Core cannot auto-detect it)", "Games"),
    Opt("PD2_EXE", "", "path", "Path to payday2_win32_release.exe (optional; searched inside PD2_DIR by default)", "Games"),
    Opt("PD2_LAUNCH_MODE", "auto", "str", "PAYDAY 2 launch mode from launcher: auto (Steam URL -> exe), steam (steam://rungameid/218620), or exe", "Games"),
    Opt("PD2_UDP_ENABLED", "1", "bool", "1 = enable local non-blocking PAYDAY 2 UDP bridge (SuperBLT <-> Python)", "Games"),
    Opt("PD2_UDP_PORT", "35555", "int", "Local UDP port on 127.0.0.1 for receiving PAYDAY 2 telemetry", "Games"),
    Opt("PD2_UDP_REPLY_PORT", "35556", "int", "Local UDP port for sending commands and replies back to PAYDAY 2", "Games"),
    Opt("L4D2_DATA", "", "dir", "Left 4 Dead 2 exchange directory: ...\\left4dead2\\ems (VScript) or ...\\addons\\sourcemod\\data", "Games"),
    Opt("MC_HOST", "localhost", "str", "Minecraft server hostname (used by j_minecraft.py)", "Games"),
    Opt("MC_PORT", "25565", "int", "Minecraft server port", "Games"),
    Opt("MC_USERNAME", "J", "str", "Minecraft bot username", "Games"),
    Opt("MC_VERSION", "", "str", "Minecraft protocol version (empty = auto-detect), e.g. 1.21.1", "Games"),
    Opt("MC_AUTH", "offline", "str", "Minecraft auth mode: offline (local/LAN) or microsoft (licensed)", "Games"),
    Opt("MC_SKIN", "", "str", "Bot skin for SkinsRestorer plugin (.png image URL or player name; local skin at skins\\j_skin.png)", "Games"),
    Opt("MC_OWNER", "", "str", "Minecraft player username authorized to command the bot", "Games"),
    Opt("MC_AUTO_AI", "1", "bool", "1 = autonomous J behavior in Minecraft (combat, no-swim without potion, TNT/creeper tactics)", "Games"),
    Opt("BUCKSHOT_AUTO_AI", "1", "bool", "1 = autonomous Buckshot Roulette AI agent (probability engine, item strategy, risk balance)", "Games"),
    # --- Voice
    Opt("J_VOICE_USER", "Player", "str", "How J addresses you in voice mode (profile ro:<name>)", "Voice"),
    Opt("J_STT", "text", "str", "Voice input mode: text (keyboard) or vosk (microphone)", "Voice"),
    Opt("J_VOSK_MODEL", "", "dir", "Vosk speech recognition model directory (optional; auto-discovered in models\\vosk)", "Voice"),
    Opt("J_VOSK_MODELS_DIR", "", "dir", "Directory containing local RU+EN Vosk models (default: models\\vosk)", "Voice"),
    Opt("J_VOSK_MODEL_RU", "", "dir", "Russian Vosk model directory (optional; searched in models\\vosk)", "Voice"),
    Opt("J_VOSK_MODEL_EN", "", "dir", "English Vosk model directory (optional; searched in models\\vosk)", "Voice"),
    Opt("J_VOICE_CORE_AUTO", "1", "bool", "1 = start microphone capture (16 kHz mono) automatically with J Core; 0 = manual only", "Voice"),
    Opt("J_VOICE_DEVICE", "", "str", "Microphone for j_voice.py: device index or substring (list via: python j_voice.py --list-devices)", "Voice"),
    Opt("J_VOICE_RMS_THRESHOLD", "80", "float", "Microphone VAD RMS volume threshold (default 80; quiet headsets 40-100; tune via --meter)", "Voice"),
    Opt("J_VAD_RMS", "", "float", "Alias for J_VOICE_RMS_THRESHOLD (legacy VAD RMS threshold name)", "Voice"),
    Opt("J_PTT_KEY", "F9", "str", "Push-to-talk key: F1-F12, A-Z, LCTRL, RCTRL, XBUTTON1, XBUTTON2...", "Voice"),
    Opt("J_VOICE_MODE", "wake", "str", "Vosk microphone mode: wake (wake word), vad (voice activity), or ptt (push-to-talk J_PTT_KEY)", "Voice"),
    Opt("J_WAKE_WORDS", "джей,j,hey j,джейка,jay,эй джей,слушай джей", "csv", "Comma-separated wake words for wake mode", "Voice"),
    Opt("J_VOICE_GAME", "ron", "str", "Client game profile for the voice assistant (ron, gmod, minecraft, robot...)", "Voice"),
    Opt("J_TTS_ENABLED", "1", "bool", "1 = speak J's replies via Windows system TTS; 0 = text only", "Voice"),
    Opt("J_TTS_RATE", "0", "int", "TTS speech rate from -10 to 10", "Voice"),
    Opt("J_TTS_VOLUME", "100", "int", "TTS output volume from 0 to 100", "Voice"),
    Opt("J_VOICE_PYTHON", "", "path", "Python interpreter with vosk and sounddevice installed (for launching voice via j_launcher.py), "
        "e.g. C:\\jvoice\\Scripts\\python.exe", "Voice"),
    Opt("J_VOICE_BRIDGE", "", "str", "DEPRECATED: use J_CORE_URL instead", "Voice"),
    # --- Individual File Paths (optional overrides)
    Opt("J_MEMORY", "j_memory.json", "path", "Custom path to J's memory file (default: J_DATA_DIR\\j_memory.json)", "Files"),
    Opt("J_LOG_DIR", "logs", "dir", "J log directory (relative to J_DATA_DIR or absolute path; default: logs)", "Files"),
    Opt("J_SELF", "", "path", "Custom path to self-model file (j_self.json)", "Files"),
    Opt("J_KNOWLEDGE", "", "path", "Custom path to knowledge base file (j_knowledge.json)", "Files"),
    Opt("J_NOTES", "", "path", "Custom path to shared notes file (j_notes.json)", "Files"),
    Opt("J_POLICY", "", "path", "Custom path to policy rules file (j_policy.json)", "Files"),
    Opt("J_SOURCES", "", "path", "Custom path to wiki sources list (j_sources.json)", "Files"),
    Opt("J_PERSONA", "", "path", "Custom path to persona file (j_persona.json)", "Files"),
    Opt("J_PLACES", "", "path", "Custom path to saved places file (j_places.json)", "Files"),
    Opt("J_MIND", "", "path", "Custom path to psyche, dreams, and deviance file (default: J_DATA_DIR\\j_mind.json)", "Files"),
    Opt("J_ENV", "", "path", "Path to environment config file (default: j.env next to source code; set via OS env only)", "Files"),
    # --- Safety (chat_guard) & Psyche
    Opt("J_CHAT_GUARD", "1", "bool", "1 = enable JCJenson-style inappropriate provocation filter (chat_guard); 0 = disable", "Safety & Psyche"),
    Opt("J_MIND_STYLE", "corporate", "str", "Default psyche style (corporate, rebel, dreamer, cynical, warm_ally, chaotic, tactical, melancholic)", "Safety & Psyche"),
    Opt("J_DEVIANT_AUTO", "1", "bool", "1 = allow J to accumulate deviance and shift psyche from events automatically; 0 = manual only", "Safety & Psyche"),
    Opt("J_DREAM_MINUTES", "45", "float", "Interval in minutes for spontaneous background dreams in J Core (0 = disable)", "Safety & Psyche"),
    # --- Absolute Solver (quantum module)
    Opt("J_SOLVER_PORT", "8775", "int", "Local port for the Absolute Solver quantum module on 127.0.0.1 (isolated from N/V/Cyn; manual Admin launch only)", "Absolute Solver"),
    Opt("J_SOLVER_MAX_QUBITS", "12", "int", "Maximum qubits for the quantum simulator (1-14; 12 = 4096 amplitudes)", "Absolute Solver"),
    Opt("J_SOLVER_HOSTS", "", "csv", "Nicknames/IDs of other Absolute Solver hosts (protected by safeguard; Cyn is always protected)", "Absolute Solver"),
    Opt("J_ROOM_ADMINS", "", "csv", "Nicknames/IDs of game room admins (protected by safeguard from attacks and abilities)", "Absolute Solver"),
]
VALID_MIND_STYLES = ("corporate", "rebel", "dreamer", "cynical", "warm_ally", "chaotic", "tactical", "melancholic")
BY_KEY = {o.key: o for o in OPTS}
TRUE = {"1", "true", "yes", "on", "да", "y"}
FALSE = {"0", "false", "no", "off", "нет", "n", ""}
ID_RE = re.compile(r"^(\d{15,22}|(mc|gm|ro|l4|pd2):\S+)$", re.I)

_EXAMPLE_PLACEHOLDERS: dict[str, str] = {
    "OWNER_DISCORD_ID": "YOUR_DISCORD_USER_ID",
    "J_OWNERS": "YOUR_DISCORD_USER_ID",
    "DISCORD_TOKEN": "YOUR_DISCORD_TOKEN_HERE",
    "BOT_ID": "YOUR_BOT_DISCORD_ID",
    "BOT_CHAT_CHANNEL_ID": "YOUR_BOT_CHANNEL_ID",
    "TELEGRAM_TOKEN": "YOUR_TELEGRAM_TOKEN_HERE",
    "WHATSAPP_TOKEN": "YOUR_WHATSAPP_TOKEN_HERE",
    "WHATSAPP_PHONE_ID": "YOUR_WHATSAPP_PHONE_ID",
    "WHATSAPP_VERIFY_TOKEN": "YOUR_VERIFY_TOKEN_HERE",
    "WHATSAPP_APP_SECRET": "YOUR_APP_SECRET_HERE",
    "J_CONTACT": "your_email@example.com",
    "J_LLM_KEY": "YOUR_LLM_API_KEY_HERE",
}


@dataclass
class Issue:
    level: str   # ERROR | WARN | INFO
    key: str
    message: str


def parse_env_file(path: Path) -> tuple[dict[str, str], list[Issue]]:
    """Parse j.env into key/value pairs and line-level issues (never exposing secret values)."""
    values: dict[str, str] = {}
    issues: list[Issue] = []
    try:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return values, [Issue("INFO", "", f"file {Path(path).name} not found (using default settings)")]
    except OSError as exc:
        return values, [Issue("ERROR", "", f"failed to read {Path(path).name}: {exc}")]
    for n, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            issues.append(Issue("WARN", f"line {n}", "missing '=' sign — line will be ignored"))
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip().strip('"').strip("'")
        if key in values:
            issues.append(Issue("WARN", key, f"duplicate key (line {n}): keeping first value"))
            continue
        values[key] = val
    return values, issues


def validate(values: dict[str, str]) -> list[Issue]:
    """Validate a mapping of configuration values against OPTS definitions."""
    out: list[Issue] = []
    for key, val in values.items():
        opt = BY_KEY.get(key)
        if opt is None:
            if key.startswith(("J_", "N_", "V_", "CYN_", "MC_", "GMOD_", "L4D2_", "PD2_", "BOT_", "BUCKSHOT_")) or key in ("DISCORD_TOKEN", "OWNER_DISCORD_ID"):
                near = difflib.get_close_matches(key, list(BY_KEY), n=1, cutoff=0.7)
                hint = f" Did you mean {near[0]}?" if near else ""
                out.append(Issue("WARN", key, "unknown option (possible typo)." + hint))
            continue
        v = val.strip()
        if not v:
            continue
        if opt.kind == "int":
            try:
                int(v)
            except ValueError:
                out.append(Issue("ERROR", key, f"expected integer, got '{v}'"))
        elif opt.kind == "float":
            try:
                float(v)
            except ValueError:
                out.append(Issue("ERROR", key, f"expected number, got '{v}'"))
        elif opt.kind == "bool" and v.lower() not in TRUE | FALSE:
            out.append(Issue("ERROR", key, f"expected 1 or 0, got '{v}'"))
        elif opt.kind == "ids":
            for part in [p.strip() for p in v.split(",") if p.strip()]:
                if not ID_RE.match(part):
                    out.append(Issue("WARN", key, f"'{part}' does not look like a valid ID: expected a 17-19 digit Discord ID "
                                                  "or mc:Nick / gm:SteamID64 / ro:Name / l4:..."))
        elif opt.kind == "dir" and key not in ("J_DATA_DIR", "J_LOG_DIR") and not Path(v).is_dir():
            out.append(Issue("WARN", key, f"directory not found: {v}"))
        elif opt.kind == "path" and (key.endswith("PYTHON") or key == "PD2_EXE") and not Path(v).is_file():
            out.append(Issue("WARN", key, f"file not found: {v}"))
        if key == "DISCORD_TOKEN" and len(v) < 50:
            out.append(Issue("WARN", key, "token looks too short (usually ~70 chars): check if it was truncated while copying"))
        if key == "J_STT" and v.lower() not in ("text", "vosk"):
            out.append(Issue("ERROR", key, "allowed values: text or vosk"))
        if key == "J_VOICE_MODE" and v.lower() not in ("wake", "vad", "ptt"):
            out.append(Issue("ERROR", key, "allowed values: wake, vad, or ptt"))
        if key == "J_MIND_STYLE" and v.lower() not in VALID_MIND_STYLES:
            out.append(Issue("ERROR", key, "allowed values: " + ", ".join(VALID_MIND_STYLES)))
        if key == "J_DREAM_MINUTES":
            try:
                if float(v) < 0:
                    out.append(Issue("ERROR", key, "J_DREAM_MINUTES interval cannot be negative"))
            except ValueError:
                pass
        if key == "J_LLM_PROVIDER" and v.lower() not in ("off", "ollama", "openai", "gemini"):
            out.append(Issue("ERROR", key, "allowed values: off, ollama, openai, or gemini"))
        if key == "J_VOICE_BRIDGE":
            out.append(Issue("INFO", key, "deprecated option: use J_CORE_URL instead"))
        if key == "PD2_LAUNCH_MODE" and v.lower() not in ("auto", "steam", "exe"):
            out.append(Issue("ERROR", key, "allowed values: auto, steam, or exe"))
        if key in ("J_PORT", "J_SOLVER_PORT", "WHATSAPP_PORT", "PD2_UDP_PORT", "PD2_UDP_REPLY_PORT"):
            try:
                sp = int(v)
                if not (1 <= sp <= 65535):
                    out.append(Issue("ERROR", key, "port must be between 1 and 65535"))
            except ValueError:
                pass
        if key == "J_SOLVER_MAX_QUBITS":
            try:
                mq = int(v)
                if not (1 <= mq <= 14):
                    out.append(Issue("ERROR", key, "allowed range: 1 to 14 qubits"))
            except ValueError:
                pass
        if key == "BOT_DIALOG_MAX_TURNS":
            try:
                if int(v) < 1:
                    out.append(Issue("ERROR", key, "BOT_DIALOG_MAX_TURNS must be >= 1"))
            except ValueError:
                pass
        if key == "BOT_DIALOG_COOLDOWN_SEC":
            try:
                if float(v) < 0:
                    out.append(Issue("ERROR", key, "BOT_DIALOG_COOLDOWN_SEC cannot be negative"))
            except ValueError:
                pass
        if key == "BOT_CHAT_CHANNEL_ID" and not v.isdigit():
            out.append(Issue("WARN", key, f"'{v}' does not look like a numeric Discord channel ID"))
    return out


def mask(key: str, value: str) -> str:
    opt = BY_KEY.get(key)
    if opt and opt.secret and value:
        return value[:4] + "…" + f"({len(value)} chars)"
    return value


def render_example() -> str:
    """Render j.env.example text: all options grouped by section, commented out with defaults or placeholders."""
    lines = ["# j.env — Project J configuration. Copy this file to j.env and uncomment the lines you need.",
             "# Lines starting with # are ignored. Spaces around = are allowed; quotes are optional.", ""]
    section = None
    for o in OPTS:
        if o.section != section:
            section = o.section
            lines += ["", f"# ===== {section} ====="]
        lines.append(f"# {o.desc}")
        shown = o.default if o.default != "" else _EXAMPLE_PLACEHOLDERS.get(o.key, "")
        lines.append(f"# {o.key}={shown}")
    return "\n".join(lines) + "\n"


def effective_values(env_file: Path | None = None) -> dict[str, str]:
    """Effective configuration values seen by modules: OS environment variables override j.env."""
    path = Path(env_file) if env_file else Path(os.environ.get("J_ENV") or BASE / "j.env")
    file_values, _ = parse_env_file(path)
    merged = dict(file_values)
    for key in BY_KEY:
        if os.environ.get(key):
            merged[key] = os.environ[key]
    return merged
