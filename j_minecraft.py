#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Launcher for J (Serial Designation J) in Minecraft.

All personality, combat, survival, no-swimming without Water Breathing, boat transit,
fearless rain/thunder/explosion handling, and tactical retreats from primed TNT and
ignited creepers run in Python (j_mc_ai.py + j_bridge.py).
The thin Minecraft protocol driver (j_bot.js / Mineflayer) is managed directly by
this script via the core HTTP endpoints (/chat, /event, /mc/decide).

Usage:
  python j_minecraft.py                       -- connect J to Minecraft (using j.env)
  python j_minecraft.py --port 54321          -- connect to a local LAN world
  python j_minecraft.py --host 127.0.0.1 --port 25565 --owner YourNick
  python j_minecraft.py --demo                -- run J's Minecraft AI demo without launching the game
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

from j_bridge import Bridge, make_handler
from j_core import HOST as CORE_HOST, is_core_running, port as core_port
from j_discord import load_env
from j_mc_ai import JMinecraftAI
from j_paths import CODE_DIR


def check_tcp(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def ensure_node_dependencies(auto_install: bool = True) -> tuple[bool, str]:
    node = shutil.which("node")
    if not node:
        return False, "Node.js not found (required as the Minecraft protocol transport). Install Node.js LTS from nodejs.org."
    mf_dir = CODE_DIR / "node_modules" / "mineflayer"
    if mf_dir.is_dir():
        return True, node
    if not auto_install:
        return False, f"Mineflayer packages are not installed. Run in {CODE_DIR}: npm install"
    npm = shutil.which("npm")
    if not npm:
        return False, "npm not found to install Minecraft transport packages (mineflayer)."
    print("Installing Minecraft transport packages (npm install --omit=optional)...")
    rc = subprocess.call([npm, "install", "--omit=optional", "--no-audit", "--no-fund"], cwd=CODE_DIR)
    if rc != 0 or not mf_dir.is_dir():
        return False, f"npm install exited with code {rc}. Check your connection and run npm install --omit=optional in {CODE_DIR}."
    return True, node


def start_embedded_bridge(listen_host: str, listen_port: int) -> tuple[ThreadingHTTPServer, Bridge]:
    """Start an embedded Python bridge (J core + JMinecraftAI) if j_core.py is not already running."""
    bridge = Bridge()
    server = ThreadingHTTPServer((listen_host, listen_port), make_handler(bridge))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.4}, daemon=True)
    thread.start()
    return server, bridge


def run_demo() -> int:
    """Pure Python simulation of all behavioral rules for J in Minecraft."""
    ai = JMinecraftAI()
    scenarios = [
        ("1. Hostile zombie encounter (aggression and combat instead of fear)", {
            "hp": 20, "food": 18, "pos": {"x": 0, "y": 64, "z": 0},
            "hostiles": [{"id": 1, "name": "zombie", "pos": {"x": 5, "y": 64, "z": 0}, "dist": 5.0}],
        }),
        ("2. Thunderstorm and rain (zero fear, work continues)", {
            "hp": 20, "food": 18, "pos": {"x": 0, "y": 64, "z": 0},
            "is_raining": True, "is_thundering": True,
        }),
        ("3. Primed TNT with active fuse (calm tactical retreat)", {
            "hp": 20, "food": 18, "pos": {"x": 0, "y": 64, "z": 0},
            "primed_tnt": [{"id": 99, "pos": {"x": 3, "y": 64, "z": 0}, "dist": 3.0, "fuse": 40}],
        }),
        ("4. Explosion already occurred (zero fear, resume work)", {
            "hp": 20, "food": 18, "pos": {"x": -12, "y": 64, "z": 0},
            "explosion_heard": True,
        }),
        ("5. Ignited creeper hissing (tactical retreat)", {
            "hp": 20, "food": 18, "pos": {"x": 0, "y": 64, "z": 0},
            "hostiles": [{"id": 2, "name": "creeper", "pos": {"x": 2.5, "y": 64, "z": 0}, "dist": 2.5, "ignited": True}],
        }),
        ("6. Water without Water Breathing (no swimming + boat crossing)", {
            "hp": 20, "food": 18, "pos": {"x": 0, "y": 64, "z": 0},
            "water_crossing_needed": True, "has_boat_item": True, "effects": [],
        }),
        ("7. Water Breathing potion active (swimming allowed)", {
            "hp": 20, "food": 18, "pos": {"x": 0, "y": 63, "z": 0},
            "in_water": True, "effects": ["water_breathing"],
        }),
        ("8. Critical hunger (hunger survival instinct preserved)", {
            "hp": 20, "food": 4, "pos": {"x": 0, "y": 64, "z": 0}, "has_food": False,
            "passive_mobs": [{"id": 10, "name": "cow", "pos": {"x": 8, "y": 64, "z": 0}, "dist": 8.0, "in_water": False}],
        }),
        ("9. Critical health (death survival instinct preserved)", {
            "hp": 4, "food": 14, "pos": {"x": 0, "y": 64, "z": 0}, "has_food": True,
            "hostiles": [{"id": 3, "name": "skeleton", "pos": {"x": 4, "y": 64, "z": 0}, "dist": 4.0}],
        }),
    ]
    print("=== Behavioral AI Demo for J in Minecraft (Python: j_mc_ai.py) ===")
    ts = 1000.0
    for title, state in scenarios:
        ts += 20.0
        res = ai.decide(state, now=ts)
        acts = ", ".join(a.get("type", "?") for a in res["actions"]) or "none (continuing task)"
        print(f"\n[{title}]")
        print(f"  Mode: {res['mode']} | Fear: {res['fear_active']} ({res['fear_kind']}) | Aggression: {res['aggression_active']}")
        print(f"  Swimming allowed: {res['movement_policy']['allow_swim']} | Boat-only water: {res['movement_policy']['boat_only_water']}")
        print(f"  Actions: {acts}")
        if res["reply"]:
            print(f"  J: {res['reply']}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Launch J in Minecraft (Python brain j_mc_ai.py + J core)")
    p.add_argument("--host", default="", help="Minecraft server address (default: MC_HOST / localhost)")
    p.add_argument("--port", type=int, default=0, help="Minecraft server or LAN port (default: MC_PORT / 25565)")
    p.add_argument("--username", default="", help="J's Minecraft username (default: MC_USERNAME / J)")
    p.add_argument("--version", default="", help="Minecraft version (e.g. 1.21.1; empty = auto)")
    p.add_argument("--auth", default="", help="Authentication mode: offline or microsoft (default: MC_AUTH / offline)")
    p.add_argument("--owner", default="", help="Owner's Minecraft username (MC_OWNER)")
    p.add_argument("--skin", default="", help="Skin name for SkinsRestorer (MC_SKIN)")
    p.add_argument("--no-auto-core", action="store_true", help="Do not automatically start an embedded Python bridge")
    p.add_argument("--no-install", action="store_true", help="Do not run npm install automatically")
    p.add_argument("--demo", action="store_true", help="Run J's behavior simulation without connecting to the game")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

    args = parse_args(argv)
    load_env()

    if args.demo:
        return run_demo()

    host = args.host or os.environ.get("MC_HOST") or "localhost"
    try:
        mc_port = args.port or int(os.environ.get("MC_PORT") or "25565")
    except ValueError:
        mc_port = 25565
    username = args.username or os.environ.get("MC_USERNAME") or "J"
    version = args.version or os.environ.get("MC_VERSION") or ""
    auth = args.auth or os.environ.get("MC_AUTH") or "offline"
    owner = args.owner or os.environ.get("MC_OWNER") or ""
    skin = args.skin or os.environ.get("MC_SKIN") or ""
    core_url = (os.environ.get("J_CORE_URL") or f"http://{CORE_HOST}:{core_port()}").rstrip("/")

    bot_script = CODE_DIR / "j_bot.js"
    if not bot_script.is_file():
        print(f"Minecraft transport script not found: {bot_script}")
        return 1

    ok_deps, node_or_err = ensure_node_dependencies(auto_install=not args.no_install)
    if not ok_deps:
        print("Minecraft client setup failed:", node_or_err)
        return 1

    embedded_server: ThreadingHTTPServer | None = None
    if not is_core_running(core_url):
        if args.no_auto_core:
            print(f"J core is not responding at {core_url}. Run: python j_launcher.py start core")
            return 2
        listen_port = core_port()
        print(f"J core is not running -- starting embedded Python brain at http://{CORE_HOST}:{listen_port} ...")
        try:
            embedded_server, _ = start_embedded_bridge(CORE_HOST, listen_port)
            core_url = f"http://{CORE_HOST}:{listen_port}"
        except OSError as exc:
            print(f"Failed to start embedded bridge on port {listen_port}: {exc}")
            return 3
    else:
        print(f"Connecting to running J core: {core_url}")

    print("=== Launching J in Minecraft (Python brain: j_mc_ai.py) ===")
    print(f"Server: {host}:{mc_port} | Username: {username} | Version: {version or 'auto'} | Owner: {owner or 'any'}")
    print("J traits: combat aggression | fear ONLY of hunger and death | no fear of rain/thunder/explosions |")
    print("          no swimming without Water Breathing (boat-only water crossing) |")
    print("          tactical retreat from primed TNT and ignited creepers.")

    if not check_tcp(host, mc_port, timeout=2.0):
        print(f"\n[Warning] Minecraft port {host}:{mc_port} is not responding.")
        print("How to connect J to a singleplayer Minecraft world (1.12.2 - 1.21.1+):")
        print("  1. Open your world in Minecraft -> press Esc -> Open to LAN.")
        print("  2. Note the port number printed in chat (e.g. 54321).")
        print("  3. Run: python j_minecraft.py --port 54321  (or set MC_PORT=54321 in j.env).")
        print("Attempting to connect...")

    env = dict(os.environ)
    env.update({
        "MC_HOST": host,
        "MC_PORT": str(mc_port),
        "MC_USERNAME": username,
        "MC_AUTH": auth,
        "MC_AUTO_AI": os.environ.get("MC_AUTO_AI", "1") or "1",
        "J_CORE_URL": core_url,
    })
    if version:
        env["MC_VERSION"] = version
    if owner:
        env["MC_OWNER"] = owner
    if skin:
        env["MC_SKIN"] = skin

    proc = subprocess.Popen([node_or_err, str(bot_script)], cwd=CODE_DIR, env=env)

    def _stop(*_args):
        if proc.poll() is None:
            proc.terminate()

    for sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None)):
        if sig is not None:
            try:
                signal.signal(sig, _stop)
            except (ValueError, OSError):
                pass

    try:
        return proc.wait()
    except KeyboardInterrupt:
        _stop()
        return 0
    finally:
        if proc.poll() is None:
            proc.kill()
        if embedded_server is not None:
            embedded_server.shutdown()


if __name__ == "__main__":
    sys.exit(main())
