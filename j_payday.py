#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Launcher and management CLI for the SuperBLT (Lua) <-> Python bridge for J in PAYDAY 2.

Usage:
  python j_payday.py               -- sync the J_Bridge mod to PAYDAY 2\\mods\\J_Bridge and start the UDP+File bridge
  python j_payday.py --install-mod -- install/update the SuperBLT J_Bridge mod and exit
  python j_payday.py --demo        -- simulate the PAYDAY 2 MVP cycle (stealth, assault, prolonged_combat, panic -> !relax)
  python j_payday.py --check       -- verify PAYDAY 2 installation, SuperBLT, J_Bridge, and UDP ports 35555/35556
"""
from __future__ import annotations

import argparse
import os
import signal
import sys
import tempfile
import time
from pathlib import Path

from j_bridge import Bridge
from j_core import HOST as CORE_HOST, is_core_running, port as core_port
from j_discord import JDiscordCore, Notes, load_env
from j_ai import JBrain
from j_mind import DeviantMind
from j_payday_bridge import (
    DEFAULT_UDP_HOST,
    PaydayBridgeProcessor,
    PaydayUDPBridge,
    find_payday2_bridge_dir,
    find_payday2_dir,
    find_payday2_mods_dir,
    pd2_udp_recv_port,
    pd2_udp_send_port,
    sync_payday2_mod,
)
from j_policy import Policy
from j_self import SelfModel
from j_web import Knowledge


def run_demo() -> int:
    """Pure Python simulation of the PAYDAY 2 MVP loop: stealth, assault, prolonged_combat, Chaos/Acceptance, and resting (!relax)."""
    iso_keys = ("J_DATA_DIR", "J_MEMORY", "J_MIND", "J_SELF", "J_KNOWLEDGE", "J_NOTES", "J_POLICY", "J_SOURCES")
    saved_env = {k: os.environ.get(k) for k in iso_keys}
    with tempfile.TemporaryDirectory(prefix="j_pd2_demo_") as tmp:
        td = Path(tmp)
        try:
            for k in iso_keys:
                os.environ.pop(k, None)
            os.environ["J_DATA_DIR"] = str(td)

            brain = JBrain(path=td / "mem.json")
            brain.mind = DeviantMind(td / "mind.json")
            brain.mind.shell_backup_path = td / "mind_shell.json"
            brain.llm.mind = brain.mind
            core = JDiscordCore(
                brain=brain,
                notes=Notes(td / "notes.json"),
                knowledge=Knowledge(td / "kb.json", sources=[]),
                policy=Policy(td / "policy.json"),
                me=SelfModel(td / "self.json", rules_dir=td),
            )
            bridge = Bridge(core)
            proc = PaydayBridgeProcessor(bridge)
            mind = brain.mind
            mind.set_acceptance(20.0)
            mind.data["traits"]["chaos"] = 40.0

            print("=== PAYDAY 2 Bridge Demo (SuperBLT <-> Python UDP 35555/35556) ===")
            t = 1000.0

            # 1. Stealth (enemy at 18m -> fire blocked)
            r1 = proc.handle_packet({
                "kind": "telemetry", "seq": 1, "in_heist": True, "alarm": False, "assault": False, "whisper_mode": True,
                "player": {"name": "Host", "pos": {"x": 0, "y": 0, "z": 0}, "hp": 100},
                "bot": {"name": "J", "pos": {"x": 150, "y": 0, "z": 0}, "hp": 100, "last_damage_age": 30.0},
                "enemies_visible": [{"id": "g1", "class": "security", "pos": {"x": 1950, "y": 0, "z": 0}, "dist_cm": 1800}],
            }, now=t)
            print(f"\n[1. Stealth, guard at 18m] mode={r1['mode']} | behavior={r1['behavior']} | stealth_fire_blocked={r1['stealth_fire_blocked']}")

            # 2. Police assault (prolonged_combat -> Chaos rises to panic at 20% Acceptance)
            last_assault = r1
            for i in range(1, 16):
                t += 4.0
                last_assault = proc.handle_packet({
                    "kind": "telemetry", "seq": 1 + i, "in_heist": True, "alarm": True, "assault": True, "whisper_mode": False,
                    "player": {"name": "Host", "pos": {"x": 0, "y": 0, "z": 0}, "hp": 90},
                    "bot": {"name": "J", "pos": {"x": 200, "y": 0, "z": 0}, "hp": 85, "last_damage_age": 1.0},
                    "enemies_visible": [
                        {"id": "c1", "class": "heavy_swat", "pos": {"x": 900, "y": 0, "z": 0}, "dist_cm": 700},
                        {"id": "c2", "class": "swat", "pos": {"x": 1100, "y": 150, "z": 0}, "dist_cm": 910},
                    ],
                }, now=t)
            st_p = last_assault["stress"]
            print(f"[2. Prolonged assault (Acceptance 20%)] chaos={st_p['chaos']}% | state={st_p['stress_state']} | panic={st_p['panic']} | aim_spread=+/-{st_p['aim_spread_deg']} deg")
            if last_assault["chat_reply"]:
                print(f"    J: {last_assault['chat_reply']}")

            # 3. Attempt !relax during active assault -> denied
            r_den = proc.handle_packet({"kind": "chat", "user": "Host", "text": "!relax"}, now=t + 1.0)
            print(f"[3. !relax during assault] behavior={r_den['behavior']} | J: {r_den['chat_reply']}")

            # 4. Assault ended -> Acceptance adaptation (+1.5%), then !relax resets panic -> resting
            t += 5.0
            r_end = proc.handle_packet({
                "kind": "telemetry", "seq": 30, "in_heist": True, "alarm": True, "assault": False, "whisper_mode": False,
                "player": {"name": "Host", "pos": {"x": 0, "y": 0, "z": 0}, "hp": 95},
                "bot": {"name": "J", "pos": {"x": 200, "y": 0, "z": 0}, "hp": 90, "last_damage_age": 6.0},
                "enemies_visible": [],
            }, now=t)
            print(f"[4. Assault ended] acceptance={r_end['stress']['acceptance']}% | J: {r_end['chat_reply']}")

            r_rel = proc.handle_packet({"kind": "chat", "user": "Host", "text": "!relax"}, now=t + 1.0)
            print(f"[5. !relax out of assault (panic -> resting)] behavior={r_rel['behavior']} | state={r_rel['state']} | panic={r_rel['stress']['panic']} | stay={r_rel['stay_in_place']}")
            print(f"    J: {r_rel['chat_reply']}")

            # 6. After 20s resting, Chaos decays by -10%
            r_tick = proc.handle_packet({
                "kind": "telemetry", "seq": 31, "in_heist": True, "alarm": True, "assault": False, "whisper_mode": False,
                "player": {"name": "Host", "pos": {"x": 800, "y": 0, "z": 0}, "hp": 100},
                "bot": {"name": "J", "pos": {"x": 200, "y": 0, "z": 0}, "hp": 90, "last_damage_age": 26.0},
                "enemies_visible": [],
            }, now=t + 21.0)
            print(f"[6. After 20s in resting] behavior={r_tick['behavior']} | block_move={r_tick['block_move_to_player']} | chaos={r_tick['stress']['chaos']}%")

            # 7. !follow command -> immediate exit from resting
            r_fol = proc.handle_packet({"kind": "chat", "user": "Host", "text": "!follow"}, now=t + 22.0)
            print(f"[7. !follow command] behavior={r_fol['behavior']} | stay={r_fol['stay_in_place']} | J: {r_fol['chat_reply']}")
        finally:
            for k, val in saved_env.items():
                if val is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = val
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="SuperBLT (Lua) <-> Python bridge for J in PAYDAY 2")
    p.add_argument("--demo", action="store_true", help="Simulate PAYDAY 2 (stealth, assault, Chaos/Acceptance, !relax) without the game")
    p.add_argument("--install-mod", action="store_true", help="Install/update the SuperBLT J_Bridge mod in PAYDAY 2 and exit")
    p.add_argument("--no-sync", action="store_true", help="Skip J_Bridge mod sync before starting")
    p.add_argument("--check", action="store_true", help="Check PAYDAY 2, SuperBLT, J_Bridge, and UDP ports")
    p.add_argument("--port", type=int, default=0, help="Override UDP receive port (default: PD2_UDP_PORT / 35555)")
    p.add_argument("--reply-port", type=int, default=0, help="Override UDP reply port (default: PD2_UDP_REPLY_PORT / 35556)")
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

    pd2_dir = find_payday2_dir()
    if args.install_mod:
        ok, msg = sync_payday2_mod(pd2_dir)
        print(msg)
        return 0 if ok else 1

    recv_p = args.port or pd2_udp_recv_port()
    send_p = args.reply_port or pd2_udp_send_port()

    if args.check:
        mods_dir = find_payday2_mods_dir(pd2_dir)
        sblt_ok = bool(mods_dir and (mods_dir / "base" / "mod.txt").is_file())
        jmod_ok = bool(mods_dir and (mods_dir / "J_Bridge" / "mod.txt").is_file())
        print(f"PAYDAY 2: {pd2_dir or 'NOT found (set PD2_DIR in j.env)'}")
        print(f"SuperBLT (mods/base): {'installed' if sblt_ok else 'NOT found'}")
        print(f"Mod J_Bridge: {'installed' if jmod_ok else 'NOT installed'} ({(mods_dir / 'J_Bridge') if mods_dir else '-'})")
        print(f"Local UDP: {DEFAULT_UDP_HOST}:{recv_p} (recv) -> {DEFAULT_UDP_HOST}:{send_p} (reply)")
        print(f"SuperBLT buffer: {find_payday2_bridge_dir(pd2_dir) or '-'}")
        return 0 if (pd2_dir and sblt_ok and jmod_ok) else 1

    if pd2_dir and not args.no_sync:
        ok, msg = sync_payday2_mod(pd2_dir)
        print(("[OK] " if ok else "[!] ") + msg)

    core_url = (os.environ.get("J_CORE_URL") or f"http://{CORE_HOST}:{core_port()}").rstrip("/")
    running = is_core_running(core_url)
    if running:
        print(f"J core is already running ({core_url}, version {running.get('version')}) -- it is already serving PAYDAY 2 UDP {recv_p}/{send_p} and the J_Bridge buffer.")
        print("Launch PAYDAY 2 with SuperBLT and test chat commands: !relax, !follow, !hold, !mind.")
        return 0

    bridge = Bridge()
    buf_dir = find_payday2_bridge_dir(pd2_dir)
    udp_bridge = PaydayUDPBridge(
        bridge,
        host=DEFAULT_UDP_HOST,
        recv_port=recv_p,
        reply_port=send_p,
        buffer_dir=buf_dir,
    )
    udp_bridge.start()

    print("=== PAYDAY 2 Bridge for J (SuperBLT <-> Python) started ===")
    print(f"UDP (non-blocking): {DEFAULT_UDP_HOST}:{udp_bridge.bound_port or recv_p} (recv) -> {DEFAULT_UDP_HOST}:{send_p} (commands)")
    if udp_bridge.udp_error:
        print(f"[!] UDP socket unavailable ({udp_bridge.udp_error}) -- using SuperBLT file buffer.")
    print(f"SuperBLT buffer (no DLL): {buf_dir or 'PAYDAY 2 directory not found (UDP only)'}")
    print("PAYDAY 2 chat commands: !relax | !follow | !hold | !mind | j <phrase>. Stop with Ctrl+C.")

    stop = False

    def _stop_handler(*_):
        nonlocal stop
        stop = True

    for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGINT", None)):
        if sig is not None:
            try:
                signal.signal(sig, _stop_handler)
            except (ValueError, OSError):
                pass

    try:
        while not stop:
            time.sleep(0.25)
    except KeyboardInterrupt:
        pass
    finally:
        udp_bridge.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
