#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Unified CLI and GUI launcher for Project J (replaces scattered .bat scripts that Windows often blocks).

  python j_launcher.py                 — interactive console menu
  python j_launcher.py gui             — desktop GUI launcher (buttons, PAYDAY 2 bridge toggle, game launch)
  python j_launcher.py install [--yes] — initial setup (j.env, data files, dependencies, GMod/PD2 addons, doctor)
  python j_launcher.py doctor          — diagnostics check
  python j_launcher.py init            — create j.env.example (and j.env if missing)
  python j_launcher.py start [core|discord|voice|payday2|all]   — start component(s) (all = Core + configured bots)
  python j_launcher.py stop  [core|discord|voice|payday2|all]   — stop component(s)
  python j_launcher.py payday [status|on|off|toggle|sync|launch] [--steam|--exe] — PAYDAY 2 bridge & game launch
  python j_launcher.py launch payday2 [--steam|--exe]           — start J bridge and launch PAYDAY 2
  python j_launcher.py voice [status|start|stop|toggle|mic]     — control j_voice.py and microphone
  python j_launcher.py mic [on|off|toggle]                      — enable/disable J microphone
  python j_launcher.py status          — show running components
  python j_launcher.py logs core [N]   — show last N lines of a component log
  python j_launcher.py backup          — create a memory backup / list existing backups
  python j_launcher.py restore [name]  — restore memory from a backup (Core must be stopped)
  python j_launcher.py env             — show effective configuration (secrets masked)
  python j_launcher.py learn [N|topic] — run J self-learning
  python j_launcher.py test            — run project test suite

Use --window to open a component in its own console window (Windows). Voice always launches in a console window.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import j_payday_bridge
import j_voice
from j_backup import list_backups, make_backup, restore
from j_config import BY_KEY, effective_values, mask, render_example
from j_discord import load_env
from j_paths import CODE_DIR, atomic_write_json, data_dir, data_path, logs_dir

COMPONENTS = {
    "core": ("j_core.py", "J Core"),
    "discord": ("j_discord.py", "Discord Bot"),
    "telegram": ("j_telegram.py", "Telegram Bot"),
    "whatsapp": ("j_whatsapp.py", "WhatsApp Bot"),
    "voice": ("j_voice.py", "Voice Assistant"),
    "minecraft": ("j_minecraft.py", "Minecraft Bot J"),
    "gmod": ("j_gmod.py", "Garry's Mod Bot J"),
    "payday2": ("j_payday.py", "PAYDAY 2 Bot J (SuperBLT UDP Bridge)"),
    "desktop": ("j_desktop.py", "Desktop Mate J (desktop overlay window)"),
    "solver": ("j_quantum.py", "Absolute Solver (quantum module, Admin only)"),
}
ORDER = ["core", "discord", "telegram", "whatsapp"]  # started by 'all' (solver is NEVER included)
ALL_STOP_ORDER = ORDER + ["voice", "desktop", "minecraft", "gmod", "payday2", "solver"]


# ---------- process management ----------
def run_dir() -> Path:
    d = data_dir() / "run"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_path(name: str) -> Path:
    d = logs_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{name}.log"


def read_pid(name: str) -> int | None:
    try:
        return int((run_dir() / f"{name}.pid").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        import ctypes
        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def is_running(name: str) -> bool:
    return pid_alive(read_pid(name))


def _python_for(name: str) -> str:
    if name == "voice":
        return effective_values().get("J_VOICE_PYTHON") or sys.executable
    return sys.executable


def start_component(name: str, window: bool = False) -> tuple[bool, str]:
    script, title = COMPONENTS[name]
    if name == "solver":
        from j_quantum import is_autonomous_launch, is_os_admin, solver_health
        if is_autonomous_launch():
            return False, f"{title}: autonomous launch is forbidden"
        if not is_os_admin():
            return False, f"{title}: OS Administrator privileges required (open an elevated terminal)"
        if solver_health():
            return True, f"{title}: already running"
    if name == "payday2":
        st_pd2 = payday2_bridge_status()
        if st_pd2["core_running"] and st_pd2["core_payday_online"]:
            return True, f"{title}: already active inside J Core (UDP {st_pd2['udp_recv_port']}->{st_pd2['udp_send_port']})"
    if is_running(name):
        return True, f"{title}: already running (PID {read_pid(name)})"
    if not (CODE_DIR / script).is_file():
        return False, f"{title}: file not found: {script}"
    v = effective_values()
    if name == "discord" and not v.get("DISCORD_TOKEN"):
        return False, "Discord Bot: DISCORD_TOKEN is not set in j.env"
    if name == "telegram" and not v.get("TELEGRAM_TOKEN"):
        return False, "Telegram Bot: TELEGRAM_TOKEN is not set in j.env"
    if name == "whatsapp":
        wa_mode = (v.get("WHATSAPP_MODE") or "auto").strip().lower()
        has_cloud = bool(v.get("WHATSAPP_TOKEN") and v.get("WHATSAPP_PHONE_ID"))
        if wa_mode == "cloud" and not has_cloud:
            return False, "WhatsApp Bot (cloud): WHATSAPP_TOKEN or WHATSAPP_PHONE_ID is missing in j.env"
        if (wa_mode == "web" or not has_cloud) and not shutil.which("node"):
            return False, "WhatsApp Web: Node.js not found (install Node.js LTS and run: npm install whatsapp-web.js qrcode-terminal)"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    cmd = [_python_for(name), "-u", str(CODE_DIR / script)]
    if name == "solver":
        cmd.append("serve")
    flags = 0
    stdout = None
    if os.name == "nt":
        wa_qr = name == "whatsapp" and ((v.get("WHATSAPP_MODE") or "auto").strip().lower() == "web" or not (v.get("WHATSAPP_TOKEN") and v.get("WHATSAPP_PHONE_ID")))
        window = window or name in ("voice", "minecraft", "gmod") or wa_qr
        flags = subprocess.CREATE_NEW_CONSOLE if window else subprocess.CREATE_NO_WINDOW
    if not (os.name == "nt" and window):
        lp = log_path(name)
        if lp.exists() and lp.stat().st_size > 2_000_000:  # simple log rotation
            lp.replace(lp.with_suffix(".log.1"))
        stdout = open(lp, "ab")
    try:
        proc = subprocess.Popen(cmd, cwd=CODE_DIR, env=env, stdin=subprocess.DEVNULL if name != "voice" else None,
                                stdout=stdout, stderr=subprocess.STDOUT if stdout else None, creationflags=flags)
    except OSError as exc:
        return False, f"{title}: failed to start ({exc})"
    (run_dir() / f"{name}.pid").write_text(str(proc.pid), encoding="utf-8")
    time.sleep(0.8)
    if proc.poll() is not None:
        return False, f"{title}: exited immediately (code {proc.returncode}). Check: python j_launcher.py logs {name}"
    return True, f"{title}: started (PID {proc.pid})"


def wait_core(timeout: float = 25.0) -> bool:
    from j_core import is_core_running
    end = time.time() + timeout
    while time.time() < end:
        if is_core_running():
            return True
        time.sleep(0.5)
    return False


def stop_component(name: str) -> str:
    title = COMPONENTS[name][1]
    if name == "solver":
        from j_quantum import solver_health, solver_shutdown
        if solver_health():
            res = solver_shutdown()
            if res.get("ok"):
                time.sleep(0.3)
    pid = read_pid(name)
    if not pid_alive(pid):
        (run_dir() / f"{name}.pid").unlink(missing_ok=True)
        return f"{title}: not running"
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        import signal
        os.kill(pid, signal.SIGTERM)
        for _ in range(50):
            if not pid_alive(pid):
                break
            time.sleep(0.1)
        if pid_alive(pid):
            os.kill(pid, signal.SIGKILL)
    (run_dir() / f"{name}.pid").unlink(missing_ok=True)
    return f"{title}: stopped"


def status_lines(pd2_st: dict[str, Any] | None = None, v_st: dict[str, Any] | None = None) -> list[str]:
    from j_core import is_core_running
    from j_quantum import solver_health
    pd2_st = pd2_st if pd2_st is not None else payday2_bridge_status()
    v_st = v_st if v_st is not None else voice_status()
    lines = []
    for name, (_, title) in COMPONENTS.items():
        pid = read_pid(name)
        alive = pid_alive(pid)
        extra = ""
        if name == "core":
            info = is_core_running()
            extra = f", healthy (v{info.get('version')}, uptime {info.get('uptime')}s)" if info else (", NOT responding" if alive else "")
        elif name == "voice":
            ru_txt = Path(v_st["models_ru"]).name if v_st["models_ru"] else "none"
            en_txt = Path(v_st["models_en"]).name if v_st["models_en"] else "none"
            mic_txt = "mic ON" if v_st["mic_enabled"] else "mic OFF"
            v_detail = f"{mic_txt}, RU={ru_txt}, EN={en_txt}"
            if alive:
                extra = f", {v_detail}"
            elif v_st["core_running"] and v_st["core_voice_running"]:
                lines.append(f"{'●' if v_st['mic_enabled'] else '○'} {title}: inside J Core ({v_detail})")
                continue
            else:
                extra = f" ({v_detail})"
        elif name == "payday2":
            mod_txt = (
                "J_Bridge up to date" if pd2_st["mod_up_to_date"]
                else ("J_Bridge needs sync" if pd2_st["mod_installed"] else "J_Bridge not installed")
            )
            udp_txt = f"UDP {pd2_st['udp_recv_port']}->{pd2_st['udp_send_port']}, {mod_txt}"
            if alive:
                extra = f", {udp_txt}"
            elif pd2_st["core_running"] and pd2_st["core_payday_online"]:
                lines.append(f"● {title}: active inside J Core ({udp_txt})")
                continue
            else:
                extra = f" ({udp_txt})"
        elif name == "solver":
            sinfo = solver_health()
            if sinfo:
                alive = True
                pid = pid or sinfo.get("pid")
                extra = f", ACTIVE (Administrator, port {sinfo.get('port')})"
            else:
                extra = ", LOCKED (manual Administrator launch only)"
        lines.append(f"{'●' if alive else '○'} {title}: {'running (PID ' + str(pid) + ')' if alive else 'stopped'}{extra}")
    return lines


# ---------- PAYDAY 2 (SuperBLT bridge and game launch) ----------
def _core_status(url: str | None = None) -> dict[str, Any] | None:
    from j_core import HOST, port
    target = (url or f"http://{HOST}:{port()}").rstrip("/") + "/status"
    try:
        with urllib.request.urlopen(target, timeout=1.2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def payday2_bridge_status() -> dict[str, Any]:
    """Return detailed PAYDAY 2 integration status (bridge, UDP ports, SuperBLT, J_Bridge, exe)."""
    from j_core import is_core_running

    pd2_dir = j_payday_bridge.find_payday2_dir()
    mods_dir = j_payday_bridge.find_payday2_mods_dir(pd2_dir)
    buf_dir = j_payday_bridge.find_payday2_bridge_dir(pd2_dir)
    mod_installed, mod_up_to_date, mod_dir = j_payday_bridge.is_payday2_mod_synced(pd2_dir)
    superblt_ok = bool(mods_dir and (mods_dir / "base" / "mod.txt").is_file())

    v = effective_values()
    udp_enabled = (v.get("PD2_UDP_ENABLED") or "1").strip().lower() not in ("0", "false", "no", "off")
    try:
        recv_port = int(v.get("PD2_UDP_PORT") or j_payday_bridge.DEFAULT_UDP_RECV_PORT)
    except ValueError:
        recv_port = j_payday_bridge.DEFAULT_UDP_RECV_PORT
    try:
        send_port = int(v.get("PD2_UDP_REPLY_PORT") or j_payday_bridge.DEFAULT_UDP_SEND_PORT)
    except ValueError:
        send_port = j_payday_bridge.DEFAULT_UDP_SEND_PORT
    launch_mode = (v.get("PD2_LAUNCH_MODE") or "auto").strip().lower()
    if launch_mode not in ("auto", "steam", "exe"):
        launch_mode = "auto"

    exe_path: Path | None = None
    explicit_exe_raw = (v.get("PD2_EXE") or "").strip().strip('"')
    if explicit_exe_raw:
        cand = Path(explicit_exe_raw)
        if cand.is_file():
            exe_path = cand
        elif cand.is_dir() and (cand / j_payday_bridge.PD2_EXE_NAME).is_file():
            exe_path = cand / j_payday_bridge.PD2_EXE_NAME
    if exe_path is None:
        exe_path = j_payday_bridge.find_payday2_exe(pd2_dir)

    standalone_pid = read_pid("payday2")
    standalone_running = pid_alive(standalone_pid)

    core_pid = read_pid("core")
    core_running = bool(is_core_running())
    core_pd2: dict[str, Any] = {}
    core_payday_online = False
    if core_running:
        c_st = _core_status()
        if isinstance(c_st, dict) and isinstance(c_st.get("payday2"), dict):
            core_pd2 = c_st["payday2"]
            core_payday_online = bool(core_pd2.get("udp_online") or core_pd2.get("buffer_dir"))
            recv_port = int(core_pd2.get("udp_recv_port") or recv_port)
            send_port = int(core_pd2.get("udp_send_port") or send_port)
        else:
            core_payday_online = bool(udp_enabled or buf_dir)

    if standalone_running:
        mode = "standalone"
        active = True
    elif core_running and core_payday_online:
        mode = "core"
        active = True
    else:
        mode = "off"
        active = False

    return {
        "active": active,
        "mode": mode,
        "standalone_running": standalone_running,
        "standalone_pid": standalone_pid if standalone_running else None,
        "core_running": core_running,
        "core_pid": core_pid if pid_alive(core_pid) else None,
        "core_payday_online": core_payday_online,
        "udp_enabled": udp_enabled,
        "udp_recv_port": recv_port,
        "udp_send_port": send_port,
        "pd2_dir": str(pd2_dir) if pd2_dir else None,
        "pd2_exe": str(exe_path) if exe_path else None,
        "superblt_installed": superblt_ok,
        "mod_installed": mod_installed,
        "mod_up_to_date": mod_up_to_date,
        "mod_dir": str(mod_dir) if mod_dir else None,
        "buffer_dir": str(buf_dir) if buf_dir else None,
        "launch_mode": launch_mode,
        "packets_in": int(core_pd2.get("packets_in", 0) or 0),
        "packets_out": int(core_pd2.get("packets_out", 0) or 0),
    }


def format_payday2_status(st: dict[str, Any] | None = None) -> list[str]:
    st = st if st is not None else payday2_bridge_status()
    if st["mode"] == "standalone":
        head = f"● PAYDAY 2 Bridge: ON (standalone process, PID {st['standalone_pid']})"
    elif st["mode"] == "core":
        head = "● PAYDAY 2 Bridge: ON (embedded in running J Core)"
    else:
        head = "○ PAYDAY 2 Bridge: OFF"

    mod_txt = (
        "up to date" if st["mod_up_to_date"]
        else ("needs sync" if st["mod_installed"] else "not installed")
    )
    lines = [
        head,
        f"  UDP: 127.0.0.1:{st['udp_recv_port']} (recv) -> {st['udp_send_port']} (reply) · PD2_UDP_ENABLED={'1' if st['udp_enabled'] else '0'}",
        f"  Game: {st['pd2_dir'] or 'NOT found (set PD2_DIR in j.env)'}",
        f"  EXE: {st['pd2_exe'] or 'not found (will use Steam URL ' + j_payday_bridge.PD2_STEAM_URI + ')'}",
        f"  SuperBLT: {'installed' if st['superblt_installed'] else 'NOT found'} · J_Bridge mod: {mod_txt}",
        f"  SuperBLT buffer: {st['buffer_dir'] or '—'} · Launch mode: {st['launch_mode']}",
    ]
    if st["mode"] == "core" and (st["packets_in"] or st["packets_out"]):
        lines.append(f"  Traffic (Core): received {st['packets_in']}, sent {st['packets_out']}")
    return lines


def ensure_payday2_bridge(*, sync_mod: bool = True, window: bool = False) -> tuple[bool, list[str]]:
    """Sync the J_Bridge mod (if needed) and ensure the PAYDAY 2 bridge is running."""
    notes: list[str] = []
    st = payday2_bridge_status()

    if sync_mod:
        if st["pd2_dir"]:
            if not st["mod_installed"] or not st["mod_up_to_date"]:
                ok_sync, msg_sync = j_payday_bridge.sync_payday2_mod(Path(st["pd2_dir"]))
                notes.append(("✓ " if ok_sync else "✗ ") + msg_sync)
            else:
                notes.append(f"✓ PAYDAY 2 mod (J_Bridge) is already up to date: {st['mod_dir']}")
        else:
            notes.append("· PAYDAY 2 directory not found — skipping J_Bridge sync (UDP bridge still runs locally).")

    if st["standalone_running"]:
        notes.append(f"✓ PAYDAY 2 Bridge is already running (PID {st['standalone_pid']}, UDP {st['udp_recv_port']}->{st['udp_send_port']}).")
        return True, notes
    if st["core_running"] and st["core_payday_online"]:
        notes.append(f"✓ PAYDAY 2 Bridge is already active inside J Core (UDP {st['udp_recv_port']}->{st['udp_send_port']}).")
        return True, notes

    ok, msg = start_component("payday2", window=window)
    notes.append(("✓ " if ok else "✗ ") + msg)
    return ok, notes


def enable_payday2_bridge(*, sync_mod: bool = True, window: bool = False) -> tuple[bool, list[str]]:
    return ensure_payday2_bridge(sync_mod=sync_mod, window=window)


def disable_payday2_bridge() -> tuple[bool, list[str]]:
    st = payday2_bridge_status()
    if st["standalone_running"]:
        return True, ["○ " + stop_component("payday2")]
    if st["core_running"] and st["core_payday_online"]:
        return True, [
            "● PAYDAY 2 Bridge is currently running inside J Core — there is no standalone process.",
            "  To stop it completely, stop Core (python j_launcher.py stop core) or set PD2_UDP_ENABLED=0 in j.env.",
        ]
    return True, ["○ PAYDAY 2 Bridge is already off."]


def toggle_payday2_bridge(*, sync_mod: bool = True, window: bool = False) -> tuple[bool, list[str]]:
    """Launcher toggle for the PAYDAY 2 bridge: enable (+ sync J_Bridge) or stop the standalone bridge."""
    st = payday2_bridge_status()
    if st["standalone_running"]:
        return disable_payday2_bridge()
    if st["core_running"] and st["core_payday_online"]:
        notes: list[str] = []
        if sync_mod and st["pd2_dir"] and (not st["mod_installed"] or not st["mod_up_to_date"]):
            ok_sync, msg_sync = j_payday_bridge.sync_payday2_mod(Path(st["pd2_dir"]))
            notes.append(("✓ " if ok_sync else "✗ ") + msg_sync)
        notes.append(f"● PAYDAY 2 Bridge is already active inside J Core (UDP {st['udp_recv_port']}->{st['udp_send_port']}).")
        notes.append("  To turn it off completely, stop Core (stop core) or set PD2_UDP_ENABLED=0 in j.env.")
        return True, notes
    return ensure_payday2_bridge(sync_mod=sync_mod, window=window)


def _open_steam_uri(uri: str = j_payday_bridge.PD2_STEAM_URI) -> tuple[bool, str]:
    try:
        if os.name == "nt":
            startfile = getattr(os, "startfile", None)
            if callable(startfile):
                startfile(uri)
            else:
                subprocess.Popen(["cmd", "/c", "start", "", uri], creationflags=subprocess.CREATE_NO_WINDOW)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", uri])
        else:
            subprocess.Popen(["xdg-open", uri])
        return True, f"✓ Launching PAYDAY 2 via Steam ({uri})."
    except OSError as exc:
        return False, f"✗ Failed to open Steam URL {uri}: {exc}"


def _launch_exe(exe_path: Path) -> tuple[bool, str]:
    if not exe_path.is_file():
        return False, f"✗ PAYDAY 2 executable not found: {exe_path}"
    try:
        proc = subprocess.Popen([str(exe_path)], cwd=exe_path.parent, close_fds=True)
        return True, f"✓ PAYDAY 2 launched directly: {exe_path} (PID {proc.pid})."
    except OSError as exc:
        return False, f"✗ Failed to launch {exe_path}: {exc}"


def launch_payday2(
    *,
    mode: str | None = None,
    ensure_bridge: bool = True,
    sync_mod: bool = True,
    window: bool = False,
) -> tuple[bool, list[str]]:
    """Ensure the PAYDAY 2 bridge is up (and sync J_Bridge), then launch the game via Steam URL or payday2_win32_release.exe."""
    notes: list[str] = []
    if ensure_bridge:
        ok_bridge, b_notes = ensure_payday2_bridge(sync_mod=sync_mod, window=window)
        notes.extend(b_notes)
        if not ok_bridge:
            notes.append("✗ PAYDAY 2 launch cancelled: failed to start J bridge.")
            return False, notes

    v = effective_values()
    eff_mode = (mode or v.get("PD2_LAUNCH_MODE") or "auto").strip().lower()
    if eff_mode not in ("auto", "steam", "exe"):
        eff_mode = "auto"

    pd2_dir = j_payday_bridge.find_payday2_dir()
    explicit_exe_raw = (v.get("PD2_EXE") or "").strip().strip('"')
    exe_path: Path | None = None
    if explicit_exe_raw:
        cand = Path(explicit_exe_raw)
        if cand.is_file():
            exe_path = cand
        elif cand.is_dir() and (cand / j_payday_bridge.PD2_EXE_NAME).is_file():
            exe_path = cand / j_payday_bridge.PD2_EXE_NAME
    if exe_path is None:
        exe_path = j_payday_bridge.find_payday2_exe(pd2_dir)

    if eff_mode == "exe":
        if not exe_path:
            notes.append(
                f"✗ {j_payday_bridge.PD2_EXE_NAME} not found. Set PD2_DIR or PD2_EXE in j.env, "
                f"or launch via Steam (python j_launcher.py payday launch --steam)."
            )
            return False, notes
        ok, msg = _launch_exe(exe_path)
        notes.append(msg)
        return ok, notes

    if eff_mode == "steam":
        ok, msg = _open_steam_uri(j_payday_bridge.PD2_STEAM_URI)
        notes.append(msg)
        return ok, notes

    if explicit_exe_raw and exe_path:
        ok, msg = _launch_exe(exe_path)
        notes.append(msg)
        return ok, notes

    ok_steam, msg_steam = _open_steam_uri(j_payday_bridge.PD2_STEAM_URI)
    if ok_steam:
        notes.append(msg_steam)
        return True, notes

    if exe_path:
        notes.append(f"· Steam URL failed ({msg_steam}), trying direct launch of {exe_path.name}...")
        ok_exe, msg_exe = _launch_exe(exe_path)
        notes.append(msg_exe)
        return ok_exe, notes

    notes.append(msg_steam)
    notes.append(f"✗ {j_payday_bridge.PD2_EXE_NAME} was also not found (set PD2_DIR or PD2_EXE in j.env).")
    return False, notes


def cmd_payday(action: str | None = None, *, mode: str | None = None, window: bool = False) -> int:
    sub = (action or "status").strip().lower()
    if sub in ("status", "check", "info"):
        print("\n".join(format_payday2_status()))
        return 0
    if sub in ("on", "start", "enable"):
        ok, lines = enable_payday2_bridge(sync_mod=True, window=window)
        print("\n".join(lines))
        return 0 if ok else 1
    if sub in ("off", "stop", "disable"):
        ok, lines = disable_payday2_bridge()
        print("\n".join(lines))
        return 0 if ok else 1
    if sub == "toggle":
        ok, lines = toggle_payday2_bridge(sync_mod=True, window=window)
        print("\n".join(lines))
        return 0 if ok else 1
    if sub in ("sync", "install", "mod"):
        ok, msg = j_payday_bridge.sync_payday2_mod()
        print(("✓ " if ok else "✗ ") + msg)
        return 0 if ok else 1
    if sub in ("launch", "play", "run"):
        ok, lines = launch_payday2(mode=mode, ensure_bridge=True, sync_mod=True, window=window)
        print("\n".join(lines))
        return 0 if ok else 1
    print("Usage: python j_launcher.py payday [status|on|off|toggle|sync|launch] [--steam|--exe|--window]")
    return 1


# ---------- J Voice (j_voice.py, local models/vosk/, and microphone) ----------
def _core_voice_request(action: str = "status", url: str | None = None) -> dict[str, Any] | None:
    from j_core import HOST, port
    base = (url or f"http://{HOST}:{port()}").rstrip("/")
    act = (action or "status").strip().lower()
    try:
        if act == "status":
            with urllib.request.urlopen(base + "/voice/status", timeout=1.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data if isinstance(data, dict) else None
        payload = json.dumps({"action": act}).encode("utf-8")
        req = urllib.request.Request(base + "/voice/mic", payload, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def voice_status() -> dict[str, Any]:
    """Return status of J's voice module (local RU/EN models, microphone state, and j_voice.py process)."""
    from j_core import is_core_running

    found = j_voice.discover_vosk_models()
    standalone_pid = read_pid("voice")
    standalone_running = pid_alive(standalone_pid)

    core_running = bool(is_core_running())
    core_voice: dict[str, Any] = {}
    if core_running:
        c_st = _core_status()
        if isinstance(c_st, dict):
            if isinstance(c_st.get("voice"), dict):
                core_voice = c_st["voice"]
        else:
            v_req = _core_voice_request("status")
            if isinstance(v_req, dict):
                core_voice = v_req

    core_voice_running = bool(core_voice.get("running"))
    core_mic_enabled = bool(core_voice.get("mic_enabled"))
    core_listening = bool(core_voice.get("listening"))

    if standalone_running:
        mode = "standalone"
        mic_enabled = True
    elif core_running and core_voice_running:
        mode = "core"
        mic_enabled = core_mic_enabled
    else:
        mode = "off"
        mic_enabled = False

    return {
        "active": bool(standalone_running or (core_running and core_mic_enabled)),
        "mode": mode,
        "mic_enabled": mic_enabled,
        "listening": bool(standalone_running or core_listening),
        "standalone_running": standalone_running,
        "standalone_pid": standalone_pid if standalone_running else None,
        "core_running": core_running,
        "core_voice_running": core_voice_running,
        "core_mic_enabled": core_mic_enabled,
        "driver": j_voice.AUDIO_DRIVER,
        "sample_rate": j_voice.SAMPLE_RATE,
        "channels": j_voice.CHANNELS,
        "models_dir": str(found["models_dir"]),
        "models_ru": str(found["ru"]) if found["ru"] else None,
        "models_en": str(found["en"]) if found["en"] else None,
        "models_available": bool(found["available"]),
        "error": str(core_voice.get("error") or ""),
    }


def format_voice_status(st: dict[str, Any] | None = None) -> list[str]:
    st = st if st is not None else voice_status()
    if st["mode"] == "standalone":
        head = f"● J Voice (j_voice.py): ON (PID {st['standalone_pid']}, mic ON)"
    elif st["mode"] == "core":
        mic_txt = "ON" if st["mic_enabled"] else "OFF"
        head = f"{'●' if st['mic_enabled'] else '○'} J Voice (inside J Core): mic {mic_txt}"
    else:
        head = "○ J Voice: OFF (microphone released)"
    ru_name = Path(st["models_ru"]).name if st["models_ru"] else "not found"
    en_name = Path(st["models_en"]).name if st["models_en"] else "not found"
    lines = [
        head,
        f"  Driver: {st['driver']} ({st['sample_rate']} Hz, mono) · Models dir: {st['models_dir']}",
        f"  Local Vosk models: RU={ru_name} · EN={en_name}",
    ]
    if st.get("error"):
        lines.append(f"  Note: {st['error']}")
    return lines


def toggle_voice_process(*, window: bool = True) -> tuple[bool, list[str]]:
    """Start or stop the standalone j_voice.py process."""
    if is_running("voice"):
        return True, ["○ " + stop_component("voice")]
    ok, msg = start_component("voice", window=window)
    return ok, [("✓ " if ok else "✗ ") + msg]


def set_microphone(action: str = "toggle", *, window: bool = True) -> tuple[bool, list[str]]:
    """Enable, disable, or toggle J's microphone (inside running J Core or via j_voice.py)."""
    act = (action or "toggle").strip().lower()
    if act in ("on", "start", "enable", "unmute"):
        act = "on"
    elif act in ("off", "stop", "disable", "mute"):
        act = "off"
    elif act != "toggle":
        return False, ["Unknown microphone action. Use: on, off, or toggle."]

    st = voice_status()
    notes: list[str] = []

    if st["core_running"]:
        if act == "off" and st["standalone_running"]:
            notes.append("○ " + stop_component("voice"))
        res = _core_voice_request(act)
        if isinstance(res, dict) and res.get("ok"):
            enabled = bool(res.get("mic_enabled"))
            if enabled:
                notes.append("● J Microphone (in Core, 16 kHz mono): ENABLED.")
            else:
                notes.append("○ J Microphone (in Core): DISABLED and released.")
            if res.get("error"):
                notes.append(f"· {res['error']}")
            return True, notes

    # When J Core is offline or its voice controller is inactive, manage standalone j_voice.py
    if act == "on":
        if st["standalone_running"]:
            return True, [f"● J Microphone is already active (j_voice.py, PID {st['standalone_pid']})."]
        ok, msg = start_component("voice", window=window)
        return ok, [("✓ " if ok else "✗ ") + msg]
    if act == "off":
        if st["standalone_running"]:
            return True, ["○ " + stop_component("voice")]
        return True, ["○ J Microphone is already off."]
    return toggle_voice_process(window=window)


def cmd_voice(action: str | None = None, subarg: str | None = None, *, window: bool = True) -> int:
    sub = (action or "status").strip().lower()
    if sub in ("status", "info", "check"):
        print("\n".join(format_voice_status()))
        return 0
    if sub in ("start", "run"):
        ok, msg = start_component("voice", window=window)
        print(("✓ " if ok else "✗ ") + msg)
        return 0 if ok else 1
    if sub in ("stop",):
        notes: list[str] = []
        if is_running("voice"):
            notes.append("○ " + stop_component("voice"))
        res = _core_voice_request("off")
        if isinstance(res, dict) and res.get("ok"):
            notes.append("○ J Core microphone disabled and released.")
        if not notes:
            notes.append("○ J Voice module is not running.")
        print("\n".join(notes))
        return 0
    if sub == "toggle":
        ok, lines = toggle_voice_process(window=window)
        print("\n".join(lines))
        return 0 if ok else 1
    if sub in ("mic", "on", "off"):
        mic_act = (subarg or "toggle") if sub == "mic" else sub
        ok, lines = set_microphone(mic_act, window=window)
        print("\n".join(lines))
        return 0 if ok else 1
    print("Usage: python j_launcher.py voice [status|start|stop|toggle|mic [on|off|toggle]]")
    return 1


def targets(arg: str | None) -> list[str]:
    if not arg or arg == "all":
        return list(ORDER)
    if arg not in COMPONENTS:
        raise SystemExit(f"Unknown component {arg!r}. Available: {', '.join(COMPONENTS)}, all")
    return [arg]


# ---------- commands ----------
def cmd_init() -> int:
    example = CODE_DIR / "j.env.example"
    example.write_text(render_example(), encoding="utf-8")
    print(f"Created {example.name} with all configuration options and comments.")
    env = CODE_DIR / "j.env"
    if env.exists():
        print("j.env already exists — leaving it untouched.")
    else:
        env.write_text(render_example(), encoding="utf-8")
        print("Created j.env (all options commented out). Open it in your editor and uncomment what you need,")
        print("at minimum: DISCORD_TOKEN, J_OWNERS, J_DEVELOPERS.")
    return 0


def cmd_install(yes: bool = False) -> int:
    """Initial setup and update of Project J components."""
    cmd_init()
    load_env()

    d = data_dir()
    from j_policy import load_rules
    from j_web import load_sources
    load_rules()
    load_sources()

    persona_dst = data_path("j_persona.json", "J_PERSONA")
    code_persona = CODE_DIR / "j_persona.json"
    try:
        import j_ai
        load_persona = getattr(j_ai, "load_persona", None)
        if callable(load_persona):
            persona_data, _ = load_persona()
            if not persona_dst.exists():
                if code_persona.is_file():
                    shutil.copy2(code_persona, persona_dst)
                elif isinstance(persona_data, dict):
                    atomic_write_json(persona_dst, persona_data, backup=False)
        elif code_persona.is_file() and not persona_dst.exists():
            shutil.copy2(code_persona, persona_dst)
    except Exception as exc:
        print(f"· Failed to initialize j_persona.json: {exc}")
    print(f"✓ Starter data files ready in {d}")

    try:
        import discord  # noqa: F401
        print("✓ discord.py is installed.")
    except ImportError:
        print("· discord.py is not installed (only required for the Discord bot): python -m pip install -U discord.py")

    node = shutil.which("node")
    npm = shutil.which("npm")
    if node and (CODE_DIR / "package.json").is_file() and not (CODE_DIR / "node_modules").is_dir():
        run_npm = yes
        if not yes:
            try:
                ans = input("Minecraft bot packages are not installed (missing node_modules). Run npm install? [y/N] ")
                run_npm = ans.strip().lower() in ("y", "yes", "д", "да")
            except (EOFError, KeyboardInterrupt):
                run_npm = False
        if run_npm:
            if npm:
                print("Installing Minecraft bot packages (npm install)...")
                rc = subprocess.call([npm, "install"], cwd=CODE_DIR)
                print("✓ Minecraft bot packages installed." if rc == 0 else f"✗ npm install exited with code {rc}.")
            else:
                print("· npm not found — run manually: npm install")

    from j_filelink import find_gmod_data
    src_addon = CODE_DIR / "addons" / "j_gmod"
    gm = find_gmod_data()
    if gm and src_addon.is_dir():
        dst_addon = gm.parent / "addons" / "j_gmod"
        try:
            if src_addon.resolve() != dst_addon.resolve():
                dst_addon.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(src_addon, dst_addon, dirs_exist_ok=True)
            print(f"✓ Garry's Mod addon installed/updated: {dst_addon}")
        except OSError as exc:
            print(f"✗ Failed to install Garry's Mod addon: {exc}")
    elif gm:
        print(f"· Addon folder not found ({src_addon}) — skipping GMod installation.")

    from j_payday_bridge import find_payday2_dir, sync_payday2_mod
    pd2 = find_payday2_dir()
    if pd2:
        ok_pd2, msg_pd2 = sync_payday2_mod(pd2)
        print(("✓ " if ok_pd2 else "✗ ") + msg_pd2)

    print()
    return _doctor()


def cmd_start(arg: str | None, window: bool) -> int:
    code = 0
    v = effective_values()
    is_all = not arg or arg == "all"
    for name in targets(arg):
        if is_all and name == "telegram" and not v.get("TELEGRAM_TOKEN"):
            continue
        wa_cloud = bool(v.get("WHATSAPP_TOKEN") and v.get("WHATSAPP_PHONE_ID"))
        wa_web_explicit = (v.get("WHATSAPP_MODE") or "").strip().lower() == "web"
        if is_all and name == "whatsapp" and not (wa_cloud or wa_web_explicit):
            continue
        if is_all and name == "discord" and not v.get("DISCORD_TOKEN") and (
            v.get("TELEGRAM_TOKEN") or wa_cloud or wa_web_explicit
        ):
            continue
        if name in ("discord", "telegram", "whatsapp") and "core" in targets(arg) and not is_running("core") and not _core_up():
            print("Starting Core first...")
        ok, msg = start_component(name, window)
        print(("✓ " if ok else "✗ ") + msg)
        code |= 0 if ok else 1
        if name == "core" and ok:
            print("  waiting for Core to respond...", end=" ", flush=True)
            up = wait_core()
            print("ready" if up else "did NOT respond within 25 seconds — check logs: python j_launcher.py logs core")
            code |= 0 if up else 1
    return code


def _core_up() -> bool:
    from j_core import is_core_running
    return bool(is_core_running())


def cmd_logs(name: str | None, lines: int) -> int:
    if name not in COMPONENTS:
        print(f"Specify a component: {', '.join(COMPONENTS)}")
        return 1
    p = log_path(name)
    if not p.exists():
        print("No log file yet (the component has not been started via j_launcher.py or runs in its own console window).")
        return 0
    text = p.read_text(encoding="utf-8", errors="replace").splitlines()
    print("\n".join(text[-lines:]))
    return 0


def cmd_backup() -> int:
    dest, notes = make_backup()
    for n in notes:
        print("·", n)
    print("Backup saved:", dest.name if dest else "failed")
    print("Recent backups:", ", ".join(p.name for p in list_backups()[-5:]) or "none")
    return 0 if dest else 1


def cmd_restore(name: str | None, yes: bool) -> int:
    backups = list_backups()
    if not name:
        print("Available backups (newest last):")
        for p in backups:
            print("  ", p.name)
        print("Restore with: python j_launcher.py restore NAME")
        return 0
    if is_running("core") or _core_up():
        print("Stop J Core first: python j_launcher.py stop core (otherwise it will overwrite restored files).")
        return 1
    if not yes:
        if input(f"Restore memory from backup {name}? Current files will be saved with a .before-restore suffix. [y/N] ").strip().lower() != "y":
            print("Cancelled.")
            return 0
    try:
        done = restore(name)
    except FileNotFoundError as exc:
        print(exc)
        return 1
    print("Restored:", ", ".join(done) or "nothing")
    return 0


def cmd_env() -> int:
    values = effective_values()
    for key, opt in BY_KEY.items():
        value = values.get(key, "")
        shown = mask(key, value) if value else f"({opt.default or 'not set'})"
        print(f"{key:20} {shown}")
    return 0


def cmd_learn(arg: str | None = None) -> int:
    """Run J self-learning (via running Core or locally)."""
    load_env()
    from j_discord import JDiscordCore, ask_core
    cmd_text = f"!autolearn {arg}" if arg else "!autolearn"
    v = effective_values()
    owners = [x.strip() for x in v.get("J_OWNERS", "").split(",") if x.strip()]
    devs = [x.strip() for x in v.get("J_DEVELOPERS", "").split(",") if x.strip()]
    uid = owners[0] if owners else (devs[0] if devs else "local_owner")
    if _core_up():
        url = v.get("J_CORE_URL") or "http://127.0.0.1:8765"
        print(ask_core(url, uid, "Launcher", cmd_text))
        return 0
    core = JDiscordCore(owners=set(owners) or {uid})
    print(core.handle(uid, "Launcher", cmd_text))
    return 0


def cmd_test() -> int:
    return subprocess.call([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"], cwd=CODE_DIR)


def cmd_gui() -> int:
    """Graphical control panel for J (Tkinter): PAYDAY 2 bridge toggle, J_Bridge sync, voice controls, and game launch."""
    try:
        import tkinter as tk
    except Exception as exc:
        print(f"GUI mode unavailable (tkinter missing: {exc}). Use the console menu: python j_launcher.py")
        return 1

    try:
        root = tk.Tk()
    except Exception as exc:
        print(f"Failed to open launcher window ({exc}). Use the console menu: python j_launcher.py")
        return 1

    root.title("J — Launcher, PAYDAY 2 & Voice (Vosk)")
    root.geometry("680x650")
    root.minsize(600, 560)
    bg = "#14161c"
    card = "#1e222b"
    fg = "#eef1f6"
    muted = "#9aa4b2"
    accent = "#f5b82e"
    green = "#38b764"
    red = "#d9534f"
    root.configure(bg=bg)

    tk.Label(root, text="Serial Designation J — Control Panel", bg=bg, fg=accent,
             font=("Segoe UI", 14, "bold")).pack(anchor="w", padx=14, pady=(12, 4))

    # --- PAYDAY 2 section ---
    pd_frame = tk.LabelFrame(root, text=" PAYDAY 2 (SuperBLT <-> Python) ", bg=card, fg=accent,
                             font=("Segoe UI", 10, "bold"), bd=1, relief="groove", padx=10, pady=8)
    pd_frame.pack(fill="x", padx=14, pady=6)

    pd_badge = tk.Label(pd_frame, text="Checking status...", bg=card, fg=fg, font=("Segoe UI", 10, "bold"), anchor="w")
    pd_badge.pack(fill="x")
    pd_detail = tk.Label(pd_frame, text="", bg=card, fg=muted, font=("Segoe UI", 9), anchor="w", justify="left")
    pd_detail.pack(fill="x", pady=(2, 8))

    pd_btns = tk.Frame(pd_frame, bg=card)
    pd_btns.pack(fill="x")

    mode_var = tk.StringVar(value=effective_values().get("PD2_LAUNCH_MODE") or "auto")
    busy = {"flag": False}
    refresh_job = {"id": None}

    log_box = tk.Text(root, height=11, bg="#0d0f14", fg="#dce3ec", insertbackground=fg,
                      font=("Consolas", 9), relief="flat", state="disabled", wrap="word")

    def append_log(lines: list[str]) -> None:
        log_box.configure(state="normal")
        for ln in lines:
            log_box.insert("end", ln + "\n")
        log_box.see("end")
        log_box.configure(state="disabled")

    alive_flag = {"open": True}

    def apply_status(st: dict[str, Any], v_st: dict[str, Any], comp_lines: list[str]) -> None:
        if not alive_flag["open"]:
            return
        if st["mode"] == "standalone":
            pd_badge.configure(text=f"● PAYDAY 2 Bridge: ON (PID {st['standalone_pid']})", fg=green)
            toggle_btn.configure(text="Stop PAYDAY 2 Bridge", bg="#3b2626", fg="#ffd4d4")
        elif st["mode"] == "core":
            pd_badge.configure(text="● PAYDAY 2 Bridge: ON (embedded in J Core)", fg=green)
            toggle_btn.configure(text="Check / Sync J_Bridge (bridge in Core)", bg="#25362c", fg="#d7f7e0")
        else:
            pd_badge.configure(text="○ PAYDAY 2 Bridge: OFF", fg=red)
            toggle_btn.configure(text="Enable PAYDAY 2 Bridge (+ sync J_Bridge)", bg="#243829", fg="#d7f7e0")

        mod_txt = "up to date" if st["mod_up_to_date"] else ("needs sync" if st["mod_installed"] else "not installed")
        sblt_txt = "installed" if st["superblt_installed"] else "not found"
        pd_detail.configure(
            text=(
                f"UDP: 127.0.0.1:{st['udp_recv_port']} -> {st['udp_send_port']}  ·  "
                f"SuperBLT: {sblt_txt}  ·  J_Bridge: {mod_txt}\n"
                f"Game: {st['pd2_dir'] or 'not found (PD2_DIR)'}"
            )
        )

        # Voice and microphone status (Vosk RU + EN)
        if v_st["mic_enabled"]:
            src_lbl = f"j_voice.py PID {v_st['standalone_pid']}" if v_st["standalone_running"] else "J Core"
            voice_badge.configure(text=f"● J Microphone: ON ({src_lbl}, 16 kHz mono)", fg=green)
            mic_btn.configure(text="Mute Microphone", bg="#3b2626", fg="#ffd4d4")
        else:
            voice_badge.configure(text="○ J Microphone: OFF (released)", fg=red)
            mic_btn.configure(text="Enable Microphone", bg="#243829", fg="#d7f7e0")
        if v_st["standalone_running"]:
            voice_proc_btn.configure(text="Stop j_voice.py", bg="#3b2626", fg="#ffd4d4")
        else:
            voice_proc_btn.configure(text="Start j_voice.py", bg="#2a303c", fg=fg)
        ru_nm = Path(v_st["models_ru"]).name if v_st["models_ru"] else "not found"
        en_nm = Path(v_st["models_en"]).name if v_st["models_en"] else "not found"
        voice_detail.configure(
            text=f"Driver: {v_st['driver']} (16 kHz, mono)  ·  RU: {ru_nm}  ·  EN: {en_nm}"
        )

        comp_var.set("\n".join(comp_lines))

    def refresh() -> None:
        def _probe() -> None:
            st = payday2_bridge_status()
            v_st = voice_status()
            comp_lines = status_lines(pd2_st=st, v_st=v_st)
            if alive_flag["open"]:
                try:
                    root.after(0, apply_status, st, v_st, comp_lines)
                except Exception:
                    pass

        threading.Thread(target=_probe, daemon=True).start()

    def run_async(label: str, fn) -> None:
        if busy["flag"]:
            append_log(["· Please wait for the current operation to finish..."])
            return
        busy["flag"] = True
        append_log([f"▶ {label}..."])

        def _worker() -> None:
            try:
                out = fn()
                lines = out if isinstance(out, list) else ([str(out)] if out else ["✓ Done."])
            except Exception as exc:
                lines = [f"✗ Error: {exc}"]

            def _done() -> None:
                busy["flag"] = False
                append_log(lines)
                refresh()

            try:
                root.after(0, _done)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    toggle_btn = tk.Button(
        pd_btns, text="Toggle PAYDAY 2 Bridge", bg="#243829", fg="#d7f7e0",
        relief="flat", padx=10, pady=6, font=("Segoe UI", 9, "bold"),
        command=lambda: run_async("Toggling PAYDAY 2 Bridge", lambda: toggle_payday2_bridge(sync_mod=True, window=False)[1]),
    )
    toggle_btn.pack(side="left", padx=(0, 6))

    tk.Button(
        pd_btns, text="Sync J_Bridge", bg="#2a303c", fg=fg,
        relief="flat", padx=10, pady=6, font=("Segoe UI", 9),
        command=lambda: run_async("Syncing J_Bridge", lambda: [j_payday_bridge.sync_payday2_mod()[1]]),
    ).pack(side="left", padx=(0, 6))

    tk.Button(
        pd_btns, text="▶ Launch PAYDAY 2", bg=accent, fg="#14161c",
        relief="flat", padx=12, pady=6, font=("Segoe UI", 9, "bold"),
        command=lambda: run_async(
            f"Launching PAYDAY 2 ({mode_var.get()}) with J bridge",
            lambda: launch_payday2(mode=mode_var.get(), ensure_bridge=True, sync_mod=True, window=False)[1],
        ),
    ).pack(side="left")

    mode_row = tk.Frame(pd_frame, bg=card)
    mode_row.pack(fill="x", pady=(6, 0))
    tk.Label(mode_row, text="Game launch:", bg=card, fg=muted, font=("Segoe UI", 9)).pack(side="left", padx=(0, 6))
    for val, lbl in (("auto", "Auto"), ("steam", "Steam (218620)"), ("exe", "Direct EXE")):
        tk.Radiobutton(
            mode_row, text=lbl, variable=mode_var, value=val,
            bg=card, fg=fg, selectcolor="#2a303c", activebackground=card, activeforeground=accent,
            font=("Segoe UI", 9),
        ).pack(side="left", padx=(0, 8))

    # --- J Voice (Vosk RU + EN / Microphone) section ---
    voice_frame = tk.LabelFrame(root, text=" J Voice (Vosk RU + EN / Microphone) ", bg=card, fg=accent,
                                font=("Segoe UI", 10, "bold"), bd=1, relief="groove", padx=10, pady=8)
    voice_frame.pack(fill="x", padx=14, pady=6)

    voice_badge = tk.Label(voice_frame, text="Checking microphone...", bg=card, fg=fg, font=("Segoe UI", 10, "bold"), anchor="w")
    voice_badge.pack(fill="x")
    voice_detail = tk.Label(voice_frame, text="", bg=card, fg=muted, font=("Segoe UI", 9), anchor="w", justify="left")
    voice_detail.pack(fill="x", pady=(2, 8))

    v_btns = tk.Frame(voice_frame, bg=card)
    v_btns.pack(fill="x")

    mic_btn = tk.Button(
        v_btns, text="Enable / Mute Microphone", bg="#243829", fg="#d7f7e0",
        relief="flat", padx=10, pady=6, font=("Segoe UI", 9, "bold"),
        command=lambda: run_async("Toggling J Microphone", lambda: set_microphone("toggle", window=True)[1]),
    )
    mic_btn.pack(side="left", padx=(0, 6))

    voice_proc_btn = tk.Button(
        v_btns, text="Start j_voice.py", bg="#2a303c", fg=fg,
        relief="flat", padx=10, pady=6, font=("Segoe UI", 9),
        command=lambda: run_async("Toggling j_voice.py process", lambda: toggle_voice_process(window=True)[1]),
    )
    voice_proc_btn.pack(side="left")

    # --- General components ---
    gen_frame = tk.LabelFrame(root, text=" J Components ", bg=card, fg=fg,
                              font=("Segoe UI", 10, "bold"), bd=1, relief="groove", padx=10, pady=8)
    gen_frame.pack(fill="x", padx=14, pady=6)

    comp_var = tk.StringVar(value="")
    tk.Label(gen_frame, textvariable=comp_var, bg=card, fg=muted, font=("Consolas", 8),
             anchor="w", justify="left").pack(fill="x", pady=(0, 8))

    g_btns = tk.Frame(gen_frame, bg=card)
    g_btns.pack(fill="x")
    tk.Button(
        g_btns, text="Start Core", bg="#2a303c", fg=fg, relief="flat", padx=8, pady=5,
        command=lambda: run_async("Starting J Core", lambda: [start_component("core", False)[1]]),
    ).pack(side="left", padx=(0, 6))
    tk.Button(
        g_btns, text="J in GMod", bg="#2a303c", fg=fg, relief="flat", padx=8, pady=5,
        command=lambda: run_async("Starting J for Garry's Mod", lambda: [start_component("gmod", True)[1]]),
    ).pack(side="left", padx=(0, 6))
    tk.Button(
        g_btns, text="J in Minecraft", bg="#2a303c", fg=fg, relief="flat", padx=8, pady=5,
        command=lambda: run_async("Starting J for Minecraft", lambda: [start_component("minecraft", True)[1]]),
    ).pack(side="left", padx=(0, 6))
    tk.Button(
        g_btns, text="Desktop Mate", bg="#2a303c", fg=fg, relief="flat", padx=8, pady=5,
        command=lambda: run_async("Starting Desktop Mate J", lambda: [start_component("desktop", False)[1]]),
    ).pack(side="left", padx=(0, 6))
    tk.Button(
        g_btns, text="Stop All", bg="#3b2626", fg="#ffd4d4", relief="flat", padx=8, pady=5,
        command=lambda: run_async("Stopping all components", lambda: [stop_component(n) for n in reversed(ALL_STOP_ORDER)]),
    ).pack(side="left", padx=(0, 6))
    tk.Button(
        g_btns, text="Refresh", bg="#2a303c", fg=fg, relief="flat", padx=8, pady=5,
        command=refresh,
    ).pack(side="right")

    tk.Label(root, text="Activity log:", bg=bg, fg=muted, font=("Segoe UI", 9)).pack(anchor="w", padx=14, pady=(4, 2))
    log_box.pack(fill="both", expand=True, padx=14, pady=(0, 12))

    def _periodic() -> None:
        if not busy["flag"]:
            refresh()
        refresh_job["id"] = root.after(5000, _periodic)

    def _on_close() -> None:
        alive_flag["open"] = False
        if refresh_job["id"] is not None:
            try:
                root.after_cancel(refresh_job["id"])
            except Exception:
                pass
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", _on_close)
    append_log(["Loading PAYDAY 2 and Project J component status..."])
    refresh()
    refresh_job["id"] = root.after(5000, _periodic)
    root.mainloop()
    return 0


def _build_menu_items() -> tuple[str, list[tuple[str, Any]]]:
    pd_st = payday2_bridge_status()
    v_st = voice_status()
    mod_short = "up to date" if pd_st["mod_up_to_date"] else ("needs sync" if pd_st["mod_installed"] else "not installed")
    if pd_st["standalone_running"]:
        pd_banner = f"PAYDAY 2: ● ON (PID {pd_st['standalone_pid']}, UDP {pd_st['udp_recv_port']}->{pd_st['udp_send_port']}) | J_Bridge: {mod_short}"
        pd_toggle_title = f"PAYDAY 2 Bridge [● ON, PID {pd_st['standalone_pid']}] — stop"
    elif pd_st["core_running"] and pd_st["core_payday_online"]:
        pd_banner = f"PAYDAY 2: ● ON in J Core (UDP {pd_st['udp_recv_port']}->{pd_st['udp_send_port']}) | J_Bridge: {mod_short}"
        pd_toggle_title = "PAYDAY 2 Bridge [● ON in Core] — check / sync J_Bridge"
    else:
        pd_banner = f"PAYDAY 2: ○ OFF (UDP {pd_st['udp_recv_port']}->{pd_st['udp_send_port']}) | J_Bridge: {mod_short}"
        sync_hint = "" if pd_st["mod_up_to_date"] else " + sync J_Bridge"
        pd_toggle_title = f"PAYDAY 2 Bridge [○ OFF] — enable{sync_hint}"

    mic_title = "J Microphone [● ON] — mute" if v_st["mic_enabled"] else "J Microphone [○ OFF] — enable"
    voice_proc_title = (
        f"Voice j_voice.py [● ON, PID {v_st['standalone_pid']}] — stop"
        if v_st["standalone_running"]
        else "Voice j_voice.py [○ OFF] — start"
    )
    pd_banner = pd_banner + f" | Mic: {'● ON' if v_st['mic_enabled'] else '○ OFF'}"

    items = [
        ("Initial setup", lambda: cmd_install(False)),
        ("Diagnostics (doctor)", lambda: _doctor()),
        ("Start all (Core + configured bots)", lambda: cmd_start("all", False)),
        ("Start Core only", lambda: cmd_start("core", False)),
        ("Start Desktop Mate J", lambda: cmd_start("desktop", False)),
        ("Start J in Minecraft", lambda: cmd_start("minecraft", True)),
        ("Start J in Garry's Mod", lambda: cmd_start("gmod", True)),
        (pd_toggle_title, lambda: cmd_payday("toggle", window=False)),
        ("Launch PAYDAY 2 (with J bridge active)", lambda: cmd_payday("launch", window=False)),
        ("Sync PAYDAY 2 mod (J_Bridge) + status", lambda: (cmd_payday("sync"), cmd_payday("status"))[1]),
        (mic_title, lambda: cmd_voice("mic", "toggle", window=True)),
        (voice_proc_title, lambda: cmd_voice("toggle", window=True)),
        ("Start Absolute Solver (Admin only)", lambda: cmd_start("solver", False)),
        ("Stop all", lambda: [print(stop_component(n)) for n in reversed(ALL_STOP_ORDER)] and 0),
        ("Status of all components", lambda: print("\n".join(status_lines())) or 0),
        ("Open GUI launcher", cmd_gui),
        ("View Core logs", lambda: cmd_logs("core", 30)),
        ("Create backup", cmd_backup),
        ("Run J self-learning", lambda: cmd_learn(None)),
        ("Run tests", cmd_test),
    ]
    return pd_banner, items


def menu() -> int:
    while True:
        pd_banner, items = _build_menu_items()
        print("\n=== Project J: Launcher ===")
        print(f"[{pd_banner}]")
        for i, (title, _) in enumerate(items, 1):
            print(f" {i}) {title}")
        print(" 0) Exit")
        try:
            choice = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if choice in ("0", "q", ""):
            return 0
        if choice.isdigit() and 1 <= int(choice) <= len(items):
            print()
            items[int(choice) - 1][1]()
        else:
            print("Enter a valid number from the list.")


def _doctor() -> int:
    from j_doctor import main as doctor_main
    return doctor_main()


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    argv = list(sys.argv[1:] if argv is None else argv)
    window = "--window" in argv
    yes = "--yes" in argv
    pd2_mode = "steam" if "--steam" in argv else ("exe" if "--exe" in argv else None)
    argv = [a for a in argv if not a.startswith("--")]
    load_env()
    cmd = argv[0] if argv else ""
    arg = argv[1] if len(argv) > 1 else None
    if not cmd:
        return menu()
    if cmd == "gui":
        return cmd_gui()
    if cmd == "install":
        return cmd_install(yes)
    if cmd == "doctor":
        return _doctor()
    if cmd == "init":
        return cmd_init()
    if cmd == "start":
        return cmd_start(arg, window)
    if cmd == "stop":
        names = list(reversed(ALL_STOP_ORDER)) if not arg or arg == "all" else targets(arg)
        for n in names:
            print(stop_component(n))
        return 0
    if cmd in ("payday", "payday2", "pd2"):
        return cmd_payday(arg, mode=pd2_mode, window=window)
    if cmd in ("launch", "play") and (arg in (None, "payday", "payday2", "pd2")):
        return cmd_payday("launch", mode=pd2_mode, window=window)
    if cmd == "voice":
        sub2 = argv[2] if len(argv) > 2 else None
        return cmd_voice(arg, sub2, window=window)
    if cmd in ("mic", "microphone"):
        return cmd_voice("mic", arg or "toggle", window=window)
    if cmd in ("desktop", "mate"):
        return cmd_start("desktop", window)
    if cmd == "solver":
        import j_quantum
        return j_quantum.main(argv[1:])
    if cmd == "status":
        print("\n".join(status_lines()))
        return 0
    if cmd == "logs":
        return cmd_logs(arg, int(argv[2]) if len(argv) > 2 and argv[2].isdigit() else 40)
    if cmd == "backup":
        return cmd_backup()
    if cmd == "restore":
        return cmd_restore(arg, yes)
    if cmd == "env":
        return cmd_env()
    if cmd == "learn":
        return cmd_learn(arg)
    if cmd == "test":
        return cmd_test()
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
