#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Launcher and management CLI for J's tactical AI (Serial Designation J) in Garry's Mod.

Usage:
  python j_gmod.py                 -- sync the j_gmod addon into the game folder and start the bridge
  python j_gmod.py --install-addon -- install/update the j_gmod addon in Garry's Mod and exit
  python j_gmod.py --demo          -- simulate J's tactical GMod scenarios in Python without running the game
  python j_gmod.py --check         -- verify Garry's Mod data directory and installed addon
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

from j_bridge import Bridge, make_handler
from j_core import HOST as CORE_HOST, is_core_running, port as core_port
from j_discord import load_env
from j_filelink import (
    FileLink,
    GMOD_SQUAD_PROFILES,
    dispatch_gmod_command,
    find_gmod_data,
    gmod_bot_identity,
    handle_gmod_chat_command,
    normalize_gmod_bot_id,
    parse_gmod_command,
)
from j_gmod_ai import JGModAI
from j_paths import CODE_DIR
from j_squad import SquadManager


def sync_gmod_addon(gmod_data: Path | None = None) -> tuple[bool, str]:
    """Copy addons/j_gmod from the source tree into <GarrysMod>/garrysmod/addons/j_gmod."""
    src = CODE_DIR / "addons" / "j_gmod"
    if not src.is_dir():
        return False, f"Addon source directory not found: {src}"
    gm = gmod_data or find_gmod_data()
    if not gm or not gm.is_dir():
        return False, "garrysmod/data directory not found. Set GMOD_DATA in j.env."
    dst = gm.parent / "addons" / "j_gmod"
    try:
        if src.resolve() != dst.resolve():
            updated = 0
            for item in src.rglob("*"):
                rel = item.relative_to(src)
                target = dst / rel
                if item.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                data = item.read_bytes()
                if not target.is_file() or target.read_bytes() != data:
                    target.write_bytes(data)
                    updated += 1
            if updated == 0:
                return True, f"Garry's Mod addon is already up to date: {dst}"
        return True, f"Garry's Mod addon synchronized: {dst}"
    except OSError as exc:
        return False, f"Failed to copy addon to {dst}: {exc}"


def start_embedded_bridge(listen_host: str, listen_port: int) -> tuple[ThreadingHTTPServer, Bridge]:
    """Start an embedded Python bridge (J core + JGModAI) if j_core.py is not already running."""
    bridge = Bridge()
    server = ThreadingHTTPServer((listen_host, listen_port), make_handler(bridge))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.4}, daemon=True)
    thread.start()
    return server, bridge


def _std_arsenal(with_sr: bool = True) -> list[dict]:
    arsenal = [
        {"class": "weapon_smg1", "name": "SMG1", "clip1": 45, "max_clip1": 45, "ammo1": 225, "ammo2": 5, "sec_ammo_name": "SMG1_Grenade", "has_alt_fire": True},
        {"class": "weapon_shotgun", "name": "Shotgun", "clip1": 6, "max_clip1": 6, "ammo1": 36},
        {"class": "weapon_ar2", "name": "AR2 Pulse Rifle", "clip1": 30, "max_clip1": 30, "ammo1": 150, "ammo2": 3},
        {"class": "weapon_crossbow", "name": "Crossbow", "clip1": 1, "max_clip1": 1, "ammo1": 12},
        {"class": "weapon_rpg", "name": "RPG", "clip1": -1, "max_clip1": -1, "ammo1": 8},
        {"class": "weapon_pistol", "name": "Pistol", "clip1": 18, "max_clip1": 18, "ammo1": 120},
    ]
    if with_sr:
        arsenal.append({
            "class": "weapon_mod_awp",
            "name": "Tactical AWP Rifle",
            "category": "Modded Rifles",
            "desc": "High caliber sniper_rifle (sr) for extreme range",
            "clip1": 10,
            "max_clip1": 10,
            "ammo1": 40,
        })
    return arsenal


def run_demo() -> int:
    """Pure Python simulation of all tactical J rules in Garry's Mod."""
    ai = JGModAI()
    admins = [{"name": "HostAdmin", "pos": {"x": 100, "y": 0, "z": 0}, "alive": True}]
    cover_spots = [
        {"pos": {"x": -180, "y": -90, "z": 0}, "blocked": True, "crouch": True, "dist": 201},
        {"pos": {"x": 50, "y": 240, "z": 0}, "blocked": False, "crouch": False, "dist": 245},
    ]

    scenarios = [
        ("1. Rain and thunder (weather ignored, zero fear)", {
            "hp": 100, "armor": 100, "pos": {"x": 0, "y": 0, "z": 0},
            "is_raining": True, "is_thundering": True, "weapons": _std_arsenal(), "admins": admins,
        }),
        ("2. Modded NPC threatens room admin/host (admin protection, SMG/AR2)", {
            "hp": 100, "armor": 100, "pos": {"x": 0, "y": 0, "z": 0},
            "weapons": _std_arsenal(), "admins": admins,
            "hostiles": [
                {"id": 10, "class": "npc_citizen", "dist": 450, "pos": {"x": 450, "y": 0, "z": 0}, "hostile": True, "is_npc": True},
                {"id": 11, "class": "npc_vj_custom_raider", "print_name": "VJ Raider", "dist": 560,
                 "pos": {"x": 200, "y": 120, "z": 0}, "is_modded_npc": True, "damaged_admin": True, "targeting_admin": True},
            ],
        }),
        ("3. Long range with modded 'sr' / 'sniper_rifle' weapon", {
            "hp": 100, "armor": 100, "pos": {"x": 0, "y": 0, "z": 0},
            "weapons": _std_arsenal(with_sr=True), "admins": admins,
            "hostiles": [{"id": 12, "class": "npc_combine_s", "dist": 1350, "pos": {"x": 1350, "y": 0, "z": 0}, "is_npc": True, "hostile": True}],
        }),
        ("4. Long range without modded SR -> crossbow", {
            "hp": 100, "armor": 100, "pos": {"x": 0, "y": 0, "z": 0},
            "weapons": _std_arsenal(with_sr=False), "admins": admins,
            "hostiles": [{"id": 13, "class": "npc_combine_s", "dist": 1300, "pos": {"x": 1300, "y": 0, "z": 0}, "is_npc": True, "hostile": True}],
        }),
        ("5. Close quarters -> shotgun and SMG", {
            "hp": 100, "armor": 100, "pos": {"x": 0, "y": 0, "z": 0},
            "weapons": _std_arsenal(), "admins": admins,
            "hostiles": [{"id": 14, "class": "npc_zombie", "dist": 170, "pos": {"x": 170, "y": 0, "z": 0}, "is_npc": True, "hostile": True}],
        }),
        ("6. More than 4 enemies (5 targets) -> SMG alt-fire / RPG", {
            "hp": 100, "armor": 100, "pos": {"x": 0, "y": 0, "z": 0},
            "weapons": _std_arsenal(), "admins": admins,
            "hostiles": [
                {"id": 20 + i, "class": "npc_combine_s", "dist": 460 + i * 25, "pos": {"x": 460 + i * 25, "y": 0, "z": 0}, "is_npc": True, "hostile": True}
                for i in range(5)
            ],
        }),
        ("7. Vehicle target detected by model/appearance (mech/tank, mech blood) -> RPG", {
            "hp": 100, "armor": 100, "pos": {"x": 0, "y": 0, "z": 0},
            "weapons": _std_arsenal(), "admins": admins,
            "hostiles": [{
                "id": 30, "class": "npc_unknown_boss", "print_name": "Heavy Walker",
                "model": "models/custom/armored_mech_walker.mdl", "blood_color": 3, "size": 160,
                "dist": 700, "pos": {"x": 700, "y": 0, "z": 0}, "is_modded_npc": True, "hostile": True,
            }],
        }),
        ("8. Empty magazine under fire -> tactical retreat to cover for reload", {
            "hp": 90, "armor": 80, "pos": {"x": 0, "y": 0, "z": 0},
            "active_weapon": "weapon_smg1",
            "weapons": [
                {"class": "weapon_smg1", "name": "SMG1", "clip1": 0, "max_clip1": 45, "ammo1": 180, "ammo2": 4, "active": True},
                {"class": "weapon_ar2", "name": "AR2", "clip1": 30, "max_clip1": 30, "ammo1": 120},
            ],
            "admins": admins, "cover_candidates": cover_spots,
            "hostiles": [{"id": 31, "class": "npc_combine_s", "dist": 420, "pos": {"x": 420, "y": 0, "z": 0}, "is_npc": True, "hostile": True}],
        }),
        ("9. Nearby grenade / low HP -> fearless tactical evade while staying combat-ready", {
            "hp": 22, "armor": 0, "pos": {"x": 0, "y": 0, "z": 0},
            "weapons": _std_arsenal(), "admins": admins, "cover_candidates": cover_spots,
            "hostiles": [{"id": 32, "class": "npc_combine_s", "dist": 480, "pos": {"x": 480, "y": 0, "z": 0}, "is_npc": True, "hostile": True}],
            "explosives": [{"id": 99, "class": "npc_grenade_frag", "pos": {"x": 90, "y": 0, "z": 0}, "dist": 90}],
        }),
        ("10. Cover classification: chainlink mesh rejected vs bullets/helicopter, concrete/armored glass chosen", {
            "hp": 20, "armor": 40, "pos": {"x": 0, "y": 0, "z": 0},
            "weapons": _std_arsenal(),
            "hostiles": [{"id": 40, "class": "npc_helicopter", "dist": 2200, "pos": {"x": 1600, "y": 0, "z": 600}, "is_npc": True, "is_air": True}],
            "cover_candidates": [
                {"pos": {"x": -120, "y": 0, "z": 0}, "blocked": True, "crouch": False, "dist": 120, "material": "chainlink_fence", "mat_type": 71},
                {"pos": {"x": -240, "y": 80, "z": 0}, "blocked": True, "crouch": True, "dist": 253, "material": "concrete", "mat_type": 67, "overhead_cover": True},
            ],
        }),
        ("11. Critical ammo (<20%) -> seek item_ammo_crate", {
            "hp": 90, "pos": {"x": 0, "y": 0, "z": 0},
            "weapons": [{"class": "weapon_smg1", "clip1": 5, "max_clip1": 45, "ammo1": 10, "max_ammo1": 225, "ammo2": 0, "active": True}],
            "ammo_sources": [{"id": 77, "class": "item_ammo_crate", "kind": "crate", "pos": {"x": 260, "y": 40, "z": 0}, "dist": 263}],
            "hostiles": [{"id": 41, "class": "npc_combine_s", "dist": 700, "pos": {"x": 700, "y": 0, "z": 0}, "is_npc": True}],
        }),
        ("12. Heavy armor (SMG ineffective) -> RPG / explosives", {
            "hp": 100, "pos": {"x": 0, "y": 0, "z": 0},
            "weapons": _std_arsenal(),
            "hostiles": [{"id": 42, "class": "npc_vj_heavy_juggernaut", "dist": 550, "pos": {"x": 550, "y": 0, "z": 0}, "is_modded_npc": True, "std_shots": 5, "avg_std_dmg": 1.0}],
        }),
        ("13. Rescue injured player within 80m + parkour (crouch-jump over barricade)", {
            "hp": 100, "pos": {"x": 0, "y": 0, "z": 0},
            "weapons": _std_arsenal(),
            "allies": [{"id": 1, "name": "HostAdmin", "hp": 22, "max_hp": 100, "pos": {"x": 1800, "y": 0, "z": 0}, "dist": 1800, "alive": True}],
            "nav_probe": {"obstacle_height": 52, "obstacle_dist": 45, "top_clear": True},
            "hostiles": [{"id": 43, "class": "npc_combine_s", "dist": 2100, "pos": {"x": 2100, "y": 0, "z": 0}, "is_npc": True}],
        }),
        ("14. Stealth discipline (PAYDAY 2): target >12m (18m) -> hard fire block + bag pickup", {
            "hp": 100, "unit_scale": "meters", "mission_mode": "stealth", "pos": {"x": 0, "y": 0, "z": 0},
            "weapons": _std_arsenal(),
            "hostiles": [{"id": 50, "class": "npc_guard", "dist": 18.0, "pos": {"x": 18.0, "y": 0, "z": 0}, "is_npc": True}],
            "loot_bags": [{"id": 1, "kind": "gold_bag", "pos": {"x": 3.0, "y": 2.0, "z": 0}, "value": 500}],
            "drop_zone": {"pos": {"x": -10.0, "y": 0, "z": 0}},
        }),
        ("15. Stealth -> instant reset on loud assault + extraction on extract order", {
            "hp": 100, "unit_scale": "meters", "mission_mode": "stealth", "player_order": "уходим",
            "assault_active": True, "pos": {"x": 0, "y": 0, "z": 0}, "carrying_bag": True, "bag_kind": "gold_bag",
            "weapons": _std_arsenal(),
            "extraction_zone": {"pos": {"x": -15.0, "y": 0, "z": 0}, "radius": 4.0},
            "hostiles": [{"id": 51, "class": "npc_swat", "dist": 18.0, "pos": {"x": 18.0, "y": 0, "z": 0}, "is_npc": True}],
        }),
        ("16. Resting mode !relax out of combat (weapon holstered, crouch in place, slower scan)", {
            "hp": 100, "pos": {"x": 0, "y": 0, "z": 0}, "player_order": "!relax",
            "weapons": _std_arsenal(),
            "cover_candidates": cover_spots,
            "chaos": 60.0, "acceptance": 85.0,
        }),
    ]

    print("=== Tactical AI Demo for J in Garry's Mod (Python: j_gmod_ai.py) ===")
    ts = 2000.0
    for title, state in scenarios:
        ts += 20.0
        res = ai.decide(state, now=ts)
        acts = ", ".join(
            f"{a.get('type', '?')}({a.get('class') or a.get('fire_mode') or a.get('reason')})"
            if (a.get("class") or a.get("fire_mode") or a.get("reason")) else str(a.get("type", "?"))
            for a in res["actions"]
        ) or "none (continuing duty)"
        w = res.get("weapon_choice")
        w_line = f"{w['class']} [{w['fire_mode']}] ({w['reason']})" if w else "-"
        print(f"\n[{title}]")
        print(f"  Mode: {res['mode']} | Fear: {res['fear_active']} | Tactics only: {res['tactics_only']} | Protect admin: {res['protect_admin']}")
        print(f"  Weapon: {w_line}")
        print(f"  Actions: {acts}")
        if res["reply"]:
            print(f"  J: {res['reply']}")

    print("\n=== Cloned Squad Profiles (J / V / N / Cyn) at 900u Range ===")
    squad = SquadManager()
    sample_state = {
        "hp": 100, "pos": {"x": 0, "y": 0, "z": 0}, "weapons": _std_arsenal(),
        "hostiles": [{"id": 88, "class": "npc_combine_s", "dist": 900, "pos": {"x": 900, "y": 0, "z": 0}, "is_npc": True}],
    }
    for aid in ("J", "V", "N", "Cyn"):
        sr = squad.decide(aid, sample_state, now=ts + 100.0)
        wc = sr.get("weapon_choice") or {}
        print(f"  [{aid}] role={sr['profile']['role']} | weapon={wc.get('class')} ({wc.get('role')}) | risk={sr['profile']['risk_tolerance']} | deviance x{sr['deviance_rate']}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Launch and configure J in Garry's Mod (Python: j_gmod_ai.py)")
    p.add_argument("--demo", action="store_true", help="Run J's GMod tactical simulation without launching the game")
    p.add_argument("--install-addon", action="store_true", help="Copy the j_gmod addon into Garry's Mod and exit")
    p.add_argument("--no-sync", action="store_true", help="Skip addon sync before starting the bridge")
    p.add_argument("--check", action="store_true", help="Check Garry's Mod data directory and installed addon")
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

    gmod_data = find_gmod_data()
    if args.install_addon:
        ok, msg = sync_gmod_addon(gmod_data)
        print(msg)
        return 0 if ok else 1

    if args.check:
        if not gmod_data:
            print("Garry's Mod: garrysmod/data directory not found (check GMOD_DATA in j.env).")
            return 1
        addon_dir = gmod_data.parent / "addons" / "j_gmod"
        print(f"Data directory: {gmod_data}")
        print(f"Addon j_gmod: {'installed' if addon_dir.is_dir() else 'NOT installed'} ({addon_dir})")
        return 0 if addon_dir.is_dir() else 1

    if not gmod_data:
        print("garrysmod/data directory not found. Set GMOD_DATA=...\\garrysmod\\data in j.env.")
        return 1

    if not args.no_sync:
        ok, msg = sync_gmod_addon(gmod_data)
        print(("[OK] " if ok else "[!] ") + msg)

    ident = gmod_bot_identity()
    core_url = (os.environ.get("J_CORE_URL") or f"http://{CORE_HOST}:{core_port()}").rstrip("/")
    running = is_core_running(core_url)
    if running:
        print(
            f"Core for {ident['bot_name']} is already running ({core_url}, version {running.get('version')}) -- "
            f"it is already serving {gmod_data / str(ident['channel'])} (bot_id={ident['bot_id']})."
        )
        print("Open Garry's Mod -> Start New Game -> Multiplayer (5+ slots for the full squad) and run: j_ping / j_spawn / j_spawn_squad / j_tactics_info.")
        return 0

    listen_port = core_port()
    try:
        server, bridge = start_embedded_bridge(CORE_HOST, listen_port)
    except OSError as exc:
        print(f"Failed to start embedded J bridge on port {listen_port}: {exc}")
        return 2

    link = FileLink(bridge, gmod_data, game="gmod", channel=str(ident["channel"]))
    stop_ev = threading.Event()

    def _stop(*_args):
        stop_ev.set()

    for sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None)):
        if sig is not None:
            try:
                signal.signal(sig, _stop)
            except (ValueError, OSError):
                pass

    print(f"=== Starting {ident['bot_name']} (bot_id={ident['bot_id']}) for Garry's Mod (Python brain: j_gmod_ai.py) ===")
    print(f"Addon exchange directory: {link.dir} (channel data/{link.channel})")
    print(f"Embedded HTTP bridge: http://{CORE_HOST}:{listen_port} (GMOD_AUTO_AI={os.environ.get('GMOD_AUTO_AI', '1') or '1'})")
    print("J's GMod doctrine: zero fear | ignore rain/thunder | react to all NPCs (including modded) |")
    print("  priority admin/host protection | cover reload |")
    print("  RPG vs vehicles and >4 enemies (+ SMG alt-fire) | SR/crossbow at long range | shotgun/SMG close | SMG/AR2 standard.")
    print("In GMod: Start New Game -> Multiplayer (5+ slots for the full squad) -> console: j_ping / j_spawn [J|N|V|Cyn|all] / j_spawn_squad. Ctrl+C to exit.")

    try:
        while not stop_ev.is_set():
            try:
                link.poll_once()
            except Exception as exc:
                print("GMod: exchange loop error:", exc)
            stop_ev.wait(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
