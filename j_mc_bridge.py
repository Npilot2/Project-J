#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Legacy entry point: the bridge is now part of J core (j_core.py), and game definitions live in j_games.py.
Kept for backwards compatibility with older launch commands (python j_mc_bridge.py) and imports.
"""
from j_bridge import Bridge, SafeDict, make_handler  # noqa: F401  (legacy import compatibility)
from j_core import main, prepare  # noqa: F401
from j_games import GAMES, get_game  # noqa: F401

if __name__ == "__main__":
    raise SystemExit(main())
