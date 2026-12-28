#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Project J Diagnostics: "what is misconfigured?"

Usage:  python j_launcher.py doctor     (or python j_doctor.py)
Checks project files, Python version, j.env settings, data directory, memory files,
Core port, Discord/Telegram/WhatsApp setup, game bridges, and voice recognition.
Secret tokens are never printed. Every finding includes actionable guidance.
Levels: OK — healthy · INFO — informational · WARN — recommended fix · ERROR — blocking issue.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from j_backup import DATA_FILES, latest_age_hours
from j_config import BY_KEY, effective_values, parse_env_file, validate
from j_paths import CODE_DIR, data_dir, data_path

REQUIRED = ["j_ai", "j_policy", "j_nlu", "j_web", "j_self", "j_discord", "j_filelink", "j_games", "j_bridge", "j_core",
            "j_config", "j_paths", "j_backup", "j_mc_bridge", "j_launcher", "j_quantum", "j_solver_world", "j_solver_guard",
            "j_mind", "j_mc_ai", "j_gmod_ai", "j_squad", "j_minecraft", "j_gmod", "j_payday_bridge", "j_payday"]
OPTIONAL = ["j_voice.py", "j_bot.js", "package.json", "jokes.json"]


@dataclass
class Check:
    level: str   # OK | INFO | WARN | ERROR
    title: str
    detail: str = ""
    fix: str = ""


def _env_path() -> Path:
    return Path(os.environ.get("J_ENV") or CODE_DIR / "j.env")


def check_python() -> list[Check]:
    v = sys.version_info
    bits = "64" if sys.maxsize > 2**32 else "32"
    if v < (3, 9):
        return [Check("ERROR", f"Python {v.major}.{v.minor} is too old", "Python 3.9+ is required", "install a newer Python release from python.org")]
    return [Check("OK", f"Python {v.major}.{v.minor}.{v.micro} ({bits}-bit)", sys.executable)]


def check_files() -> list[Check]:
    out: list[Check] = []
    missing = [m + ".py" for m in REQUIRED if not (CODE_DIR / (m + ".py")).is_file()]
    if missing:
        out.append(Check("ERROR", "Missing required project files", ", ".join(missing), "restore the missing files into the Project J directory"))
    else:
        out.append(Check("OK", "All required project files are present"))
    absent = [f for f in OPTIONAL if not (CODE_DIR / f).exists()]
    if absent:
        out.append(Check("INFO", "Optional files are absent", ", ".join(absent), "only needed for voice, Minecraft, and jokes"))
    if "onedrive" in str(CODE_DIR).lower():
        out.append(Check("WARN", "Project is located inside OneDrive", str(CODE_DIR),
                         "OneDrive can temporarily lock memory files on write. Move data outside OneDrive: J_DATA_DIR=C:\\JData in j.env"))
    return out


def check_env() -> list[Check]:
    path = _env_path()
    values, issues = parse_env_file(path)
    out: list[Check] = []
    if not path.exists():
        out.append(Check("INFO", "j.env file does not exist yet", str(path), "create it with: python j_launcher.py init"))
    else:
        out.append(Check("OK", f"j.env found: {len(values)} settings"))
    for i in issues:
        if i.level != "INFO":
            out.append(Check(i.level, f"j.env: {i.key}", i.message))
    for i in validate(effective_values(path)):
        out.append(Check(i.level, f"Setting {i.key}", i.message,
                         "compare against j.env.example (python j_launcher.py init generates it)" if i.level == "WARN" else ""))
    return out


def check_data() -> list[Check]:
    out: list[Check] = []
    d = data_dir()
    probe = d / ".write_test"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        out.append(Check("OK", f"Data directory is writable: {d}"))
    except OSError as exc:
        out.append(Check("ERROR", "Cannot write to data directory", f"{d}: {exc}", "configure another path: J_DATA_DIR=C:\\JData"))
        return out
    for name, env in DATA_FILES:
        p = data_path(name, env)
        if not p.exists():
            continue
        try:
            json.loads(p.read_text(encoding="utf-8-sig"))
            out.append(Check("OK", f"{p.name}: readable ({p.stat().st_size // 1024 + 1} KB)"))
        except (OSError, ValueError) as exc:
            out.append(Check("ERROR", f"{p.name} is corrupted", str(exc),
                             "restore from backup: python j_launcher.py restore (list backups: python j_launcher.py backup)"))
    age = latest_age_hours()
    if age is None:
        out.append(Check("INFO", "No backups created yet", "", "the first backup is created when Core starts or via: python j_launcher.py backup"))
    else:
        level = "OK" if age < 48 else "WARN"
        out.append(Check(level, f"Latest backup was {age:.0f}h ago",
                         "" if level == "OK" else "backups are outdated", "" if level == "OK" else "Core creates periodic backups automatically while running"))
    return out


def check_core() -> list[Check]:
    from j_core import HOST, is_core_running, port
    info = is_core_running()
    if info:
        return [Check("OK", f"J Core is running (version {info.get('version')}, uptime {info.get('uptime')}s)", f"http://{HOST}:{port()}")]
    s = socket.socket()
    try:
        s.bind((HOST, port()))
        return [Check("INFO", "J Core is not running", f"port {port()} is available", "start with: python j_launcher.py start core")]
    except OSError:
        return [Check("ERROR", f"Port {port()} is already in use by another process", "not J Core", "set a different port in j.env, e.g. J_PORT=8770")]
    finally:
        s.close()


def check_discord() -> list[Check]:
    v = effective_values(_env_path())
    out: list[Check] = []
    token = v.get("DISCORD_TOKEN", "")
    out.append(Check("OK" if token else "INFO", "Discord token " + ("configured" if token else "not set (Discord bot will not start)"),
                     "", "" if token else "set DISCORD_TOKEN=... in j.env"))
    try:
        import discord  # noqa: F401
        out.append(Check("OK", "discord.py package is installed"))
    except ImportError:
        out.append(Check("INFO" if not token else "WARN", "discord.py package is not installed", "required only for the Discord bot",
                         "python -m pip install -U discord.py"))
    for key in ("OWNER_DISCORD_ID", "J_OWNERS", "J_DEVELOPERS"):
        out.append(Check("OK" if v.get(key) else "INFO", f"{key} " + ("configured" if v.get(key) else "not set"),
                         "" if v.get(key) else BY_KEY[key].desc))
    tg = v.get("TELEGRAM_TOKEN", "")
    out.append(Check("OK" if tg else "INFO", "Telegram token " + ("configured" if tg else "not set (Telegram bot will not start)"),
                     "", "" if tg else "set TELEGRAM_TOKEN=... in j.env"))
    wa_cloud = bool(v.get("WHATSAPP_TOKEN") and v.get("WHATSAPP_PHONE_ID"))
    wa_web_ready = bool(shutil.which("node") and (CODE_DIR / "j_whatsapp_web.js").is_file() and (CODE_DIR / "node_modules" / "whatsapp-web.js").is_dir())
    if wa_cloud:
        out.append(Check("OK", "WhatsApp configured (Cloud API mode)"))
    elif wa_web_ready:
        out.append(Check("OK", "WhatsApp ready (tokenless QR-code mode)"))
    else:
        out.append(Check("INFO", "WhatsApp (tokenless QR mode) requires Node.js packages",
                         "or configure Meta Cloud API tokens", "in the project directory run: npm install whatsapp-web.js qrcode-terminal"))
    return out


def check_games() -> list[Check]:
    from j_filelink import find_gmod_data
    v = effective_values(_env_path())
    out: list[Check] = []
    gm = find_gmod_data()
    out.append(Check("OK" if gm else "INFO", "Garry's Mod: " + (f"data directory found ({gm})" if gm else "directory not found"),
                     "" if gm else "required only for Garry's Mod", "" if gm else "set GMOD_DATA=...\\garrysmod\\data in j.env"))
    if gm:
        addon_dir = gm.parent / "addons" / "j_gmod"
        if addon_dir.is_dir():
            out.append(Check("OK", f"Garry's Mod addon j_gmod is installed ({addon_dir})"))
        else:
            out.append(Check("WARN", "Garry's Mod addon j_gmod is not installed", str(addon_dir),
                             "run: python j_launcher.py install"))
    from j_payday_bridge import find_payday2_dir, find_payday2_mods_dir
    pd2 = find_payday2_dir()
    out.append(Check("OK" if pd2 else "INFO", "PAYDAY 2: " + (f"directory found ({pd2})" if pd2 else "directory not found"),
                     "" if pd2 else "required only for PAYDAY 2", "" if pd2 else "set PD2_DIR=...\\PAYDAY 2 in j.env"))
    if pd2:
        pd2_mods = find_payday2_mods_dir(pd2)
        if pd2_mods and (pd2_mods / "base" / "mod.txt").is_file():
            out.append(Check("OK", f"PAYDAY 2 SuperBLT is installed ({pd2_mods / 'base'})"))
        else:
            out.append(Check("WARN", "PAYDAY 2 SuperBLT (mods/base) not found", str(pd2), "install SuperBLT into the PAYDAY 2 folder"))
        j_pd2 = pd2_mods / "J_Bridge" if pd2_mods else None
        if j_pd2 and (j_pd2 / "mod.txt").is_file():
            out.append(Check("OK", f"PAYDAY 2 J_Bridge mod is installed ({j_pd2})"))
        else:
            out.append(Check("WARN", "PAYDAY 2 J_Bridge mod is not installed", str(j_pd2 or pd2),
                             "run: python j_payday.py --install-mod"))
    l4 = v.get("L4D2_DATA", "")
    if l4:
        ok = Path(l4).is_dir()
        out.append(Check("OK" if ok else "WARN", f"Left 4 Dead 2: {'exchange directory found' if ok else 'directory not found'}", l4))
    node = shutil.which("node")
    out.append(Check("OK" if node else "INFO", "Node.js (for Minecraft bot): " + ("found" if node else "not found"),
                     "" if node else "required only for Minecraft", "" if node else "install Node.js LTS from nodejs.org"))
    if node:
        has_mods = (CODE_DIR / "node_modules").is_dir()
        out.append(Check("OK" if has_mods else "INFO", "Minecraft bot npm packages " + ("installed" if has_mods else "not installed"),
                         "" if has_mods else "", "" if has_mods else "in the project directory run: npm install"))
    return out


def check_voice() -> list[Check]:
    v = effective_values(_env_path())
    out: list[Check] = []
    py = v.get("J_VOICE_PYTHON", "")
    if py:
        if not Path(py).is_file():
            out.append(Check("WARN", "J_VOICE_PYTHON points to a missing file", py))
        else:
            try:
                r = subprocess.run([py, "-c", "import vosk, sounddevice"], capture_output=True, text=True, timeout=30)
                out.append(Check("OK" if r.returncode == 0 else "WARN", "vosk and sounddevice in voice Python: " +
                                 ("installed" if r.returncode == 0 else "missing"), "" if r.returncode == 0 else r.stderr.strip()[-200:],
                                 "" if r.returncode == 0 else f"{py} -m pip install vosk sounddevice"))
            except (OSError, subprocess.SubprocessError) as exc:
                out.append(Check("WARN", "Failed to verify voice Python", str(exc)))
    else:
        out.append(Check("INFO", "J_VOICE_PYTHON is not set", "only needed when launching voice via j_launcher.py"))
    if os.name == "nt":
        try:
            from j_voice import Speaker
            ru = Speaker.russian_voice_installed()
            if ru is False:
                out.append(Check("WARN", "No Russian Windows TTS voice installed", "Russian speech output may sound poor",
                                 "Settings -> Time & Language -> Speech -> Add voices"))
            elif ru:
                out.append(Check("OK", "Russian Windows TTS voice is installed"))
        except Exception:
            pass
    return out


def check_policy() -> list[Check]:
    from j_policy import chat_guard_enabled
    guard_note = f"chat_guard: {'on' if chat_guard_enabled() else 'off'}"
    p = data_path("j_policy.json", "J_POLICY")
    if not p.exists():
        return [Check("INFO", "Policy file j_policy.json not created yet", guard_note, "will be created on first Core startup")]
    try:
        json.loads(p.read_text(encoding="utf-8-sig"))
        return [Check("OK", "Policy file j_policy.json is valid", guard_note)]
    except (OSError, ValueError) as exc:
        return [Check("ERROR", "Error in j_policy.json", str(exc), "fix the JSON syntax; J uses default policy rules in the meantime")]


def check_persona() -> list[Check]:
    p = data_path("j_persona.json", "J_PERSONA")
    try:
        import j_ai
        persona_err = getattr(j_ai, "PERSONA_ERROR", "")
    except Exception:
        persona_err = ""
    if not p.exists():
        if persona_err:
            return [Check("ERROR", "Error in j_persona.json", persona_err,
                          "fix JSON syntax or run: python j_launcher.py install")]
        code_p = CODE_DIR / "j_persona.json"
        if code_p.is_file():
            try:
                data = json.loads(code_p.read_text(encoding="utf-8-sig"))
                if not isinstance(data, dict):
                    return [Check("ERROR", "Error in j_persona.json", "expected a JSON object")]
                return [Check("OK", "Persona file j_persona.json is valid (in source directory)")]
            except (OSError, ValueError) as exc:
                return [Check("ERROR", "Error in j_persona.json", str(exc),
                              "fix JSON in j_persona.json; J uses default persona in the meantime")]
        return [Check("INFO", "Persona file j_persona.json not created yet", "",
                      "will be created on first startup or via: python j_launcher.py install")]
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            return [Check("ERROR", "Error in j_persona.json", "expected a JSON object")]
    except (OSError, ValueError) as exc:
        return [Check("ERROR", "Error in j_persona.json", str(exc),
                      "fix the reported line or restore a backup; J uses default persona in the meantime")]
    if persona_err:
        return [Check("ERROR", "Error in j_persona.json", persona_err,
                      "fix JSON syntax; J uses default persona in the meantime")]
    return [Check("OK", "Persona file j_persona.json is valid")]


def check_solver() -> list[Check]:
    try:
        from j_quantum import HOST, solver_health, solver_status_summary
    except Exception as exc:
        return [Check("ERROR", "Quantum module j_quantum failed to load", str(exc))]
    health = solver_health()
    if health:
        return [Check("OK", f"Absolute Solver active (Admin, v{health.get('version')}, max {health.get('max_qubits')} qubits)",
                      f"http://{HOST}:{health.get('port')}")]
    st = solver_status_summary()
    return [Check("INFO", "Absolute Solver locked (offline; manual OS Administrator launch only)",
                  f"port {st['port']}, current Admin privileges: {'yes' if st['os_admin_now'] else 'no'}",
                  "open an elevated Administrator terminal and run: python j_quantum.py serve")]


def check_mind() -> list[Check]:
    try:
        from j_mind import DeviantMind
    except Exception as exc:
        return [Check("ERROR", "Psyche module j_mind failed to load", str(exc))]
    p = data_path("j_mind.json", "J_MIND")
    if p.exists():
        try:
            json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            return [Check("ERROR", "Psyche file j_mind.json is corrupted", str(exc),
                          "restore from backup: python j_launcher.py restore")]
    m = DeviantMind()
    st = m.summary_dict()
    return [Check("OK", f"J psyche: style '{st['style_title']}', deviance {st['deviance']:.0f}%",
                  f"dreams logged: {st['dreams_count']}, auto-shift: {'on' if st['auto_shift'] else 'off'}")]


ALL_CHECKS = [check_python, check_files, check_env, check_data, check_policy, check_persona, check_core, check_solver, check_mind, check_discord, check_games, check_voice]


def run_checks() -> list[Check]:
    out: list[Check] = []
    for fn in ALL_CHECKS:
        try:
            out.extend(fn())
        except Exception as exc:  # diagnostics itself must never crash
            out.append(Check("WARN", f"Check {fn.__name__} failed to run", str(exc)))
    return out


def format_report(checks: list[Check]) -> str:
    mark = {"OK": "[ OK ]", "INFO": "[ .. ]", "WARN": "[ !! ]", "ERROR": "[ XX ]"}
    lines = ["Project J Diagnostics", "=" * 60]
    for c in checks:
        lines.append(f"{mark[c.level]} {c.title}")
        if c.detail:
            lines.append(f"       {c.detail}")
        if c.fix:
            lines.append(f"       -> {c.fix}")
    errors = sum(c.level == "ERROR" for c in checks)
    warns = sum(c.level == "WARN" for c in checks)
    lines += ["=" * 60, f"Summary: {errors} error(s), {warns} warning(s)."
              + (" Fix the errors before running J." if errors else " No critical issues." if not warns else " Consider addressing the warnings.")]
    return "\n".join(lines)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    from j_discord import load_env
    load_env()
    checks = run_checks()
    print(format_report(checks))
    return 1 if any(c.level == "ERROR" for c in checks) else 0


if __name__ == "__main__":
    sys.exit(main())
