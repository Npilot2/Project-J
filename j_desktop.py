#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Desktop Mate for Serial Designation J (transparent always-on-top desktop overlay window).

Usage:
  python j_desktop.py                 — launch Desktop Mate J (connects to J_CORE_URL / 127.0.0.1:8765)
  python j_desktop.py --no-core       — run in standalone offline mode (without connecting to J Core)
  python j_desktop.py --scale 1.25    — scale character window (0.6-2.0)
  python j_desktop.py --quiet         — disable periodic ambient chatter lines
  python j_desktop.py --assets <dir>  — specify custom sprite directory (idle/focus/annoyed/alert)
  python j_desktop.py --viewer3d      — open J 3D Studio (lighting, materials, camera, PNG export)
  python j_desktop.py --check         — check environment, J Core URL, and detected sprites (headless)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from desktop_mate import VERSION
from desktop_mate.client import CoreClient, load_env_light, resolve_core_url, resolve_user_name
from desktop_mate.render3d import (
    DEFAULT_VIEWER_HOST,
    DEFAULT_VIEWER_PORT,
    create_viewer3d_server,
    discover_3d_models,
    load_scene_preset,
)
from desktop_mate.sprites import DEFAULT_ASSETS_DIR, discover_sprites, has_pillow
from desktop_mate.state import EMOTIONS
from desktop_mate.tray import has_pystray


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Lightweight Desktop Mate for Serial Designation J")
    p.add_argument("--core-url", default="", help="Local J Core URL (defaults to J_CORE_URL or 127.0.0.1:J_PORT)")
    p.add_argument("--user", default="", help="Username sent to J Core (defaults to J_VOICE_USER)")
    p.add_argument("--assets", default="", help=f"Sprite directory (default: {DEFAULT_ASSETS_DIR})")
    p.add_argument("--scale", type=float, default=1.0, help="Character window scale (0.6-2.0, default: 1.0)")
    p.add_argument("--chatter-sec", type=float, default=240.0, help="Ambient chatter interval in seconds (default: 240)")
    p.add_argument("--quiet", action="store_true", help="Disable automatic ambient chatter lines")
    p.add_argument("--no-core", action="store_true", help="Do not connect to J Core (standalone offline mode)")
    p.add_argument("--no-badge", action="store_true", help="Hide the bottom SD J · EMOTION status badge")
    p.add_argument("--mood", choices=EMOTIONS, default="idle", help="Initial emotion (idle, focus, annoyed, alert)")
    p.add_argument("--viewer3d", action="store_true", help="Open J 3D Studio (lighting, materials, camera, PNG export)")
    p.add_argument("--viewer3d-port", type=int, default=DEFAULT_VIEWER_PORT, help=f"3D Studio port (default: {DEFAULT_VIEWER_PORT})")
    p.add_argument("--check", action="store_true", help="Check J Core, sprites, and GUI/tray availability without opening a window")
    return p.parse_args(argv)


def run_check(args: argparse.Namespace) -> int:
    assets_dir = Path(args.assets) if args.assets else DEFAULT_ASSETS_DIR
    found = discover_sprites(assets_dir)
    models_3d = discover_3d_models(assets_dir=assets_dir)
    preset = load_scene_preset()
    url = resolve_core_url(args.core_url or None)
    user = resolve_user_name(args.user or None)
    client = CoreClient(base_url=url, user=user, disabled=args.no_core, timeout=1.5)
    health = None if args.no_core else client.health()

    try:
        import tkinter  # noqa: F401
        tk_ok = True
    except ImportError:
        tk_ok = False

    print(f"=== Desktop Mate J v{VERSION} ===")
    print(f"Tkinter (GUI): {'OK' if tk_ok else 'MISSING (install Tcl/Tk for Python)'}")
    print(f"Pillow (antialiasing/WebP): {'OK' if has_pillow() else 'missing (using built-in PNG/GIF and vector fallback)'}")
    print(f"System tray (pystray): {'OK' if has_pystray() else 'missing (using compact floating J mini-badge)'}")
    if args.no_core:
        print(f"J Core: disabled (--no-core), url {url}")
    elif health:
        print(f"J Core: ONLINE ({url}, v{health.get('version')}, user={user})")
    else:
        print(f"J Core: offline ({url}) — local fallback will be used")
    print(f"Sprites directory: {assets_dir} ({'exists' if assets_dir.is_dir() else 'will be created on launch'})")
    for emo in EMOTIONS:
        files = found[emo]
        print(f"  - {emo}: {len(files)} file(s)" + (f" ({', '.join(p.name for p in files[:3])})" if files else " (fallback renderer)"))
    cam = preset.get("camera", {})
    ren = preset.get("renderer", {})
    lights = preset.get("lighting", {})
    print(
        f"J 3D Studio: FOV {cam.get('fov_deg', 32)}°, {ren.get('tone_mapping', 'ACESFilmic')} "
        f"(exp={ren.get('exposure', 1.08)}), lights Key={lights.get('key', {}).get('intensity', 1.65)} / "
        f"Rim={lights.get('rim', {}).get('intensity', 1.4)}"
    )
    print(
        f"3D models (.glb/.gltf/.vrm/.obj): {len(models_3d)} file(s)"
        + (f" ({', '.join(p.name for p in models_3d[:3])})" if models_3d else " (using built-in J 3D scene)")
    )
    return 0 if tk_ok else 1


def run_viewer3d(args: argparse.Namespace) -> int:
    import webbrowser

    assets_dir = Path(args.assets) if args.assets else DEFAULT_ASSETS_DIR
    assets_dir.mkdir(parents=True, exist_ok=True)
    srv = create_viewer3d_server(
        host=DEFAULT_VIEWER_HOST,
        port=int(args.viewer3d_port),
        assets_dir=assets_dir,
    )
    url = f"http://{DEFAULT_VIEWER_HOST}:{srv.server_port}/"
    print(f"[Desktop Mate 3D] J 3D Studio running at: {url}")
    print(f"[Desktop Mate 3D] Export PNG sprites -> {assets_dir}")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

    load_env_light()
    args = parse_args(argv)
    if args.check:
        return run_check(args)
    if args.viewer3d:
        return run_viewer3d(args)

    try:
        from desktop_mate.app import DesktopMateApp
        app = DesktopMateApp(
            assets_dir=Path(args.assets) if args.assets else None,
            scale=args.scale,
            core_url=args.core_url or None,
            user=args.user or None,
            no_core=args.no_core,
            chatter_sec=args.chatter_sec,
            quiet=args.quiet,
            show_badge=not args.no_badge,
            start_emotion=args.mood,
        )
    except ImportError as exc:
        print(f"Failed to load Desktop Mate J (check tkinter availability): {exc}")
        return 1
    return app.run()


if __name__ == "__main__":
    sys.exit(main())
