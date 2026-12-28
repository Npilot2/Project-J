#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Local non-blocking UDP + file-buffer bridge between SuperBLT (Lua) and Python for PAYDAY 2.

Architecture:
  1. Non-blocking UDP server on 127.0.0.1:35555 (receives telemetry/chat/events from PAYDAY 2)
     and sends control commands and chat replies back to 127.0.0.1:35556 (or packet reply_port).
  2. Parallel lightweight file-buffer exchange (<PAYDAY 2>/mods/saves/j_bridge/:
     telemetry.json + chat_in.json -> commands.json via atomic os.replace) for stock
     SuperBLT setups without external LuaSocket DLLs, preventing game freezes when Python is off.
  3. Connects to the tactical AI (j_gmod_ai.py / j_squad.py) and psyche matrix (j_mind.py):
     Chaos/Acceptance (DeltaChaos = Base_Stress * (1 - Acceptance/100)), prolonged police
     assaults (prolonged_combat), combat adaptation (+1.5% Acceptance after surviving an assault),
     and resting (!relax outside assault) taking priority over panic.
"""
from __future__ import annotations

import json
import math
import os
import select
import socket
import threading
import time
from pathlib import Path
from typing import Any

from j_filelink import _steam_roots
from j_mind import RELAX_DAMAGE_WINDOW_SEC, SYSTEM_SLEEP_GAP_SEC, SystemSleepWatcher, evaluate_stress_impact
from j_paths import CODE_DIR

DEFAULT_UDP_HOST = "127.0.0.1"
DEFAULT_UDP_RECV_PORT = 35555
DEFAULT_UDP_SEND_PORT = 35556
PD2_STEAM_APP_ID = "218620"
PD2_STEAM_URI = f"steam://rungameid/{PD2_STEAM_APP_ID}"
PD2_EXE_NAME = "payday2_win32_release.exe"
MAX_UDP_BYTES = 65507
PD2_UNITS_PER_METER = 100.0  # Diesel Engine (PAYDAY 2): 100 cm = 1 meter
ASSAULT_PROLONGED_SEC = 18.0
ASSAULT_PROLONGED_TICKS = 5
TELEMETRY_TTL_SEC = 4.0  # Telemetry older than 4s is considered stale (game closed/crashed/frozen)
_EPOCH_THRESHOLD = 1_000_000_000.0

EQUIPMENT_DEFAULT_TYPE = "doctor_bag"
EQUIPMENT_VALID_TYPES = ("doctor_bag", "ammo_bag")
EQUIPMENT_MAX_CHARGES = 2
EQUIPMENT_DEPLOY_COOLDOWN_SEC = 15.0
EQUIPMENT_PENDING_TIMEOUT_SEC = 4.0
EQUIPMENT_FAIL_BACKOFF_SEC = 5.0
EQUIPMENT_AUTO_HP_THRESHOLD = 0.35
EQUIPMENT_AUTO_DOWNS_THRESHOLD = 2
EQUIPMENT_AUTO_AMMO_THRESHOLD = 0.25
SNIPER_STRESS_BASE = 12.0
SNIPER_STRESS_COOLDOWN_SEC = 15.0
SNIPER_CHAT_COOLDOWN_SEC = 18.0
EQUIPMENT_LABELS_RU: dict[str, str] = {
    "doctor_bag": "медицинская сумка (doctor_bag)",
    "ammo_bag": "сумка с патронами (ammo_bag)",
}

HOLD_CHAT_WORDS = frozenset({
    "!hold", "hold", "stay", "стой", "держи позицию", "жди", "на месте", "останься",
})
FOLLOW_CHAT_WORDS = frozenset({
    "!follow", "follow", "следуй", "за мной", "сопровождай", "ко мне",
})


def _normalize_equipment_type(raw: Any) -> str | None:
    key = str(raw or "").strip().lower().replace("ё", "е")
    if key in ("doctor", "doctor_bag", "med", "medic", "medkit", "heal", "аптечка", "аптечки", "медичка", "доктор"):
        return "doctor_bag"
    if key in ("ammo", "ammo_bag", "patrons", "bullets", "патроны", "боеприпасы"):
        return "ammo_bag"
    return None


def pd2_udp_recv_port() -> int:
    try:
        v = int(os.environ.get("PD2_UDP_PORT", str(DEFAULT_UDP_RECV_PORT)) or DEFAULT_UDP_RECV_PORT)
        return v if 1 <= v <= 65535 else DEFAULT_UDP_RECV_PORT
    except ValueError:
        return DEFAULT_UDP_RECV_PORT


def pd2_udp_send_port() -> int:
    try:
        v = int(os.environ.get("PD2_UDP_REPLY_PORT", str(DEFAULT_UDP_SEND_PORT)) or DEFAULT_UDP_SEND_PORT)
        return v if 1 <= v <= 65535 else DEFAULT_UDP_SEND_PORT
    except ValueError:
        return DEFAULT_UDP_SEND_PORT


def pd2_udp_enabled() -> bool:
    return os.environ.get("PD2_UDP_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")


def pd2_launch_mode() -> str:
    mode = os.environ.get("PD2_LAUNCH_MODE", "auto").strip().lower()
    return mode if mode in ("auto", "steam", "exe") else "auto"


def find_payday2_exe(pd2_dir: Path | None = None) -> Path | None:
    """Locate payday2_win32_release.exe (via PD2_EXE or the PAYDAY 2 installation directory)."""
    custom = os.environ.get("PD2_EXE", "").strip().strip('"')
    if custom:
        p = Path(custom)
        if p.is_file():
            return p
        if p.is_dir() and (p / PD2_EXE_NAME).is_file():
            return p / PD2_EXE_NAME
    base = pd2_dir or find_payday2_dir()
    if base and (base / PD2_EXE_NAME).is_file():
        return base / PD2_EXE_NAME
    return None


def find_payday2_dir() -> Path | None:
    """Locate the PAYDAY 2 root installation directory (via PD2_DIR or Steam libraries)."""
    custom = os.environ.get("PD2_DIR", "").strip().strip('"')
    if custom:
        p = Path(custom)
        if p.name.lower() == "mods":
            p = p.parent
        return p if p.is_dir() else None
    for root in _steam_roots():
        cand = root / "steamapps" / "common" / "PAYDAY 2"
        if cand.is_dir():
            return cand
    return None


def find_payday2_mods_dir(pd2_dir: Path | None = None) -> Path | None:
    """Return the PAYDAY 2/mods directory, or None if not found."""
    custom = os.environ.get("PD2_MODS", "").strip().strip('"')
    if custom:
        p = Path(custom)
        return p if p.is_dir() else None
    base = pd2_dir or find_payday2_dir()
    if not base or not base.is_dir():
        return None
    mods = base / "mods"
    return mods if mods.is_dir() else None


def find_payday2_bridge_dir(pd2_dir: Path | None = None) -> Path | None:
    """Return the SuperBLT exchange buffer path: <PAYDAY 2>/mods/saves/j_bridge."""
    mods = find_payday2_mods_dir(pd2_dir)
    if not mods:
        return None
    return mods / "saves" / "j_bridge"


def _vec3_meters(raw: Any, *, already_meters: bool = False) -> dict[str, float]:
    """Convert PAYDAY 2 coordinates (centimeters) into meters."""
    scale = 1.0 if already_meters else PD2_UNITS_PER_METER
    if isinstance(raw, dict):
        x = float(raw.get("x", 0.0) or 0.0) / scale
        y = float(raw.get("y", 0.0) or 0.0) / scale
        z = float(raw.get("z", 0.0) or 0.0) / scale
        return {"x": round(x, 3), "y": round(y, 3), "z": round(z, 3)}
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        return {
            "x": round(float(raw[0]) / scale, 3),
            "y": round(float(raw[1]) / scale, 3),
            "z": round(float(raw[2]) / scale, 3),
        }
    return {"x": 0.0, "y": 0.0, "z": 0.0}


def _default_pd2_weapons() -> list[dict[str, Any]]:
    return [
        {"class": "weapon_ar2", "name": "Штурмовая винтовка", "clip1": 30, "max_clip1": 30, "ammo1": 150, "active": True},
        {"class": "weapon_smg1", "name": "ПП", "clip1": 40, "max_clip1": 40, "ammo1": 180, "silenced": True},
    ]


class PaydayBridgeProcessor:
    """Processor for PAYDAY 2 telemetry, chat, and events layered over Bridge + JGModAI + DeviantMind."""

    def __init__(self, bridge, *, telemetry_ttl: float = TELEMETRY_TTL_SEC) -> None:
        self.bridge = bridge
        self.telemetry_ttl: float = max(0.5, float(telemetry_ttl))
        self.lock = threading.RLock()
        self._cmd_seq: int = 0
        self._last_telemetry_seq: int = -1
        self._assault_active: bool = False
        self._alarm_active: bool = False
        self._assault_started_at: float | None = None
        self._assault_ticks: int = 0
        self._prolonged_fired_in_wave: bool = False
        self._hold_position: bool = False
        self._last_behavior: str = "follow"
        self._last_state: str = "idle"
        self._last_chat_at: dict[str, float] = {}
        self._last_panic_state: bool = False
        self._last_bot_alive: bool = True
        self._last_telemetry_ts: float = 0.0
        self._last_telemetry_wall_ts: float = 0.0
        self._nearest_enemy_dist: float = 999.0
        self._under_attack: bool = False
        self._in_game: bool = False
        self._telemetry_stale: bool = False
        self._packets_in: int = 0
        self._packets_out: int = 0
        self._last_snapshot: dict[str, Any] = {}

        # Virtual deployable equipment slot for J per heist (doctor_bag / ammo_bag, max 2 charges, 15s cooldown)
        self._equipment_type: str = EQUIPMENT_DEFAULT_TYPE
        self._equipment_max_charges: int = EQUIPMENT_MAX_CHARGES
        self._equipment_charges: int = EQUIPMENT_MAX_CHARGES
        self._equipment_cooldown_sec: float = EQUIPMENT_DEPLOY_COOLDOWN_SEC
        self._equipment_last_deploy_at: float = -1e9
        self._equipment_fail_at: float = -1e9
        self._equipment_req_seq: int = 0
        self._equipment_pending_id: int = 0
        self._equipment_pending_type: str = ""
        self._equipment_pending_reason: str = ""
        self._equipment_pending_at: float = -1e9
        self._last_confirmed_deploy_id: int = 0
        self._equipment_deployed_count: int = 0
        self._mission_active: bool = False
        self._left_heist: bool = False
        self._mission_id: str | None = None

        # Local player vitals and sniper metrics from PAYDAY 2 telemetry
        self._player_hp_ratio: float = 1.0
        self._player_downs: int = 0
        self._player_ammo_ratio: float = 1.0
        self._player_in_vehicle: bool = False
        self._sniper_detected: bool = False
        self._sniper_count: int = 0
        self._nearest_sniper_dist: float = 999.0
        self._last_sniper_stress_at: float = -1e9

        reg_fn = getattr(bridge, "register_freshness_checker", None)
        if callable(reg_fn):
            reg_fn(self.check_freshness)

    @property
    def equipment_type(self) -> str:
        return self._equipment_type

    @property
    def equipment_charges(self) -> int:
        return self._equipment_charges

    @property
    def equipment_max_charges(self) -> int:
        return self._equipment_max_charges

    @property
    def player_hp_ratio(self) -> float:
        return self._player_hp_ratio

    @property
    def player_downs(self) -> int:
        return self._player_downs

    @property
    def player_ammo_ratio(self) -> float:
        return self._player_ammo_ratio

    @property
    def player_in_vehicle(self) -> bool:
        return self._player_in_vehicle

    @property
    def sniper_detected(self) -> bool:
        return self._sniper_detected

    @property
    def sniper_count(self) -> int:
        return self._sniper_count

    @property
    def nearest_sniper_dist(self) -> float:
        return self._nearest_sniper_dist

    @property
    def assault(self) -> bool:
        return self._assault_active

    @property
    def nearest_enemy_dist(self) -> float:
        return self._nearest_enemy_dist

    @property
    def under_attack(self) -> bool:
        return self._under_attack

    @property
    def in_game(self) -> bool:
        return self._in_game

    @property
    def telemetry_stale(self) -> bool:
        return self._telemetry_stale

    def _mind(self):
        return getattr(self.bridge.core.brain, "mind", None)

    def _next_cmd_seq(self) -> int:
        self._cmd_seq += 1
        return self._cmd_seq

    def _say_once(self, key: str, text: str, now: float, cooldown: float = 12.0) -> str:
        if not text:
            return ""
        if cooldown > 0 and (now - self._last_chat_at.get(key, -1e9)) < cooldown:
            return ""
        self._last_chat_at[key] = now
        return text

    def _stress_dict(self) -> dict[str, Any]:
        mind = self._mind()
        if mind is not None:
            return mind.stress_profile()
        return evaluate_stress_impact(15.0, 25.0, resting=self.bridge.gmod_ai._relax_active)

    # ---------- Virtual equipment slot for J (doctor_bag / ammo_bag, max 2 charges per heist, 15s cooldown) ----------
    def reset_mission_equipment(self, *, keep_type: bool = True, mission_id: str | None = None) -> dict[str, Any]:
        """Reset equipment charges (2/2) and deploy timers when a new heist starts."""
        with self.lock:
            if not keep_type:
                self._equipment_type = EQUIPMENT_DEFAULT_TYPE
            self._equipment_charges = self._equipment_max_charges
            self._equipment_last_deploy_at = -1e9
            self._equipment_fail_at = -1e9
            self._equipment_pending_id = 0
            self._equipment_pending_type = ""
            self._equipment_pending_reason = ""
            self._equipment_pending_at = -1e9
            self._equipment_deployed_count = 0
            self._player_hp_ratio = 1.0
            self._player_downs = 0
            self._player_ammo_ratio = 1.0
            if mission_id is not None:
                self._mission_id = str(mission_id)
            return self._equipment_dict()

    def set_equipment_type(self, raw_type: str) -> tuple[bool, str]:
        """Switch J's equipment type (doctor_bag / ammo_bag) before or during a heist without resetting spent charges."""
        norm = _normalize_equipment_type(raw_type)
        if norm is None:
            return False, "Неизвестный тип снаряжения. Используй: !equip doctor или !equip ammo."
        with self.lock:
            self._equipment_type = norm
            label = EQUIPMENT_LABELS_RU.get(norm, norm)
            return True, f"Снаряжение J переключено: {label} (зарядов: {self._equipment_charges}/{self._equipment_max_charges})."

    def _clear_expired_pending_deploy(self, now: float) -> None:
        if self._equipment_pending_id <= 0:
            return
        dt = now - self._equipment_pending_at
        if dt < 0.0 or dt >= EQUIPMENT_PENDING_TIMEOUT_SEC:
            self._equipment_pending_id = 0
            self._equipment_pending_type = ""
            self._equipment_pending_reason = ""
            self._equipment_pending_at = -1e9

    def _equipment_cooldown_remaining(self, now: float) -> float:
        dt = now - self._equipment_last_deploy_at
        if 0.0 <= dt < self._equipment_cooldown_sec:
            return round(self._equipment_cooldown_sec - dt, 2)
        return 0.0

    def _equipment_dict(self, now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        self._clear_expired_pending_deploy(ts)
        return {
            "type": self._equipment_type,
            "charges": self._equipment_charges,
            "max_charges": self._equipment_max_charges,
            "cooldown_sec": self._equipment_cooldown_sec,
            "cooldown_remaining": self._equipment_cooldown_remaining(ts),
            "pending": self._equipment_pending_id > 0,
            "pending_request_id": self._equipment_pending_id,
            "deployed_count": self._equipment_deployed_count,
        }

    def _pending_deploy_command(self, now: float) -> dict[str, Any] | None:
        self._clear_expired_pending_deploy(now)
        if self._equipment_pending_id <= 0 or not self._equipment_pending_type:
            return None
        return {
            "action": "deploy_equipment",
            "request_id": self._equipment_pending_id,
            "equipment_type": self._equipment_pending_type,
            "type": self._equipment_pending_type,
            "reason": self._equipment_pending_reason or "pending",
            "charges_remaining": self._equipment_charges,
            "max_charges": self._equipment_max_charges,
        }

    def _request_deploy_equipment(
        self,
        eq_type: str,
        reason: str,
        now: float,
        *,
        manual: bool = False,
    ) -> tuple[dict[str, Any] | None, str]:
        self._clear_expired_pending_deploy(now)
        if eq_type not in EQUIPMENT_VALID_TYPES:
            return None, "Неизвестный тип снаряжения."
        label = EQUIPMENT_LABELS_RU.get(eq_type, eq_type)
        if self._in_game and not self._last_bot_alive:
            return None, ("Я сейчас не в строю — не могу поставить сумку." if manual else "")
        if self._equipment_charges <= 0:
            return None, (f"Заряды снаряжения ({label}) на эту миссию исчерпаны (0/{self._equipment_max_charges})." if manual else "")
        if self._equipment_pending_id > 0:
            return None, ("Уже ставлю сумку у своей позиции, секунду..." if manual else "")
        cd_rem = self._equipment_cooldown_remaining(now)
        if cd_rem > 0.0:
            return None, (f"Перезарядка установки снаряжения: подожди ещё {cd_rem:.0f}с." if manual else "")
        if not manual:
            dt_fail = now - self._equipment_fail_at
            if 0.0 <= dt_fail < EQUIPMENT_FAIL_BACKOFF_SEC:
                return None, ""

        self._equipment_req_seq += 1
        req_id = self._equipment_req_seq
        self._equipment_pending_id = req_id
        self._equipment_pending_type = eq_type
        self._equipment_pending_reason = reason
        self._equipment_pending_at = now

        after_left = max(0, self._equipment_charges - 1)
        if eq_type == "doctor_bag":
            if reason == "auto_downs":
                msg = f"Ты уже падал {self._player_downs} раз — ставлю медицинскую сумку у своей позиции! (останется {after_left}/{self._equipment_max_charges})"
            elif reason == "auto_low_hp":
                msg = f"Критическое здоровье ({int(round(self._player_hp_ratio * 100))}%) — ставлю медицинскую сумку! (останется {after_left}/{self._equipment_max_charges})"
            else:
                msg = f"Ставлю медицинскую сумку у своих ног! (останется {after_left}/{self._equipment_max_charges})"
        else:
            if reason == "auto_low_ammo":
                msg = f"Боезапас на исходе ({int(round(self._player_ammo_ratio * 100))}%) — ставлю сумку с патронами! (останется {after_left}/{self._equipment_max_charges})"
            else:
                msg = f"Ставлю сумку с патронами у своих ног! (останется {after_left}/{self._equipment_max_charges})"

        cmd = {
            "action": "deploy_equipment",
            "request_id": req_id,
            "equipment_type": eq_type,
            "type": eq_type,
            "reason": reason,
            "charges_remaining": self._equipment_charges,
            "max_charges": self._equipment_max_charges,
        }
        return cmd, msg

    def _confirm_equipment_deployed(self, data: dict[str, Any], now: float) -> dict[str, Any]:
        req_id = int(data.get("request_id", 0) or 0)
        if req_id > 0 and req_id <= self._last_confirmed_deploy_id:
            return {"confirmed": False, "duplicate": True, "equipment": self._equipment_dict(now)}
        if req_id > 0:
            self._last_confirmed_deploy_id = req_id
        if self._equipment_charges > 0:
            self._equipment_charges -= 1
        self._equipment_deployed_count += 1
        self._equipment_last_deploy_at = now
        self._equipment_pending_id = 0
        self._equipment_pending_type = ""
        self._equipment_pending_reason = ""
        self._equipment_pending_at = -1e9
        return {"confirmed": True, "duplicate": False, "equipment": self._equipment_dict(now)}

    def _fail_equipment_deploy(self, data: dict[str, Any], now: float) -> dict[str, Any]:
        self._equipment_pending_id = 0
        self._equipment_pending_type = ""
        self._equipment_pending_reason = ""
        self._equipment_pending_at = -1e9
        self._equipment_fail_at = now
        return {"confirmed": False, "reason": str(data.get("reason") or "deploy_failed"), "equipment": self._equipment_dict(now)}

    def _evaluate_auto_equipment(self, *, bot_alive: bool, player_alive: bool, now: float) -> tuple[dict[str, Any] | None, str]:
        if not bot_alive or not player_alive or self._player_in_vehicle or self._equipment_charges <= 0:
            return None, ""
        if self._equipment_type == "doctor_bag":
            if self._player_downs >= EQUIPMENT_AUTO_DOWNS_THRESHOLD:
                return self._request_deploy_equipment("doctor_bag", "auto_downs", now, manual=False)
            if self._player_hp_ratio < EQUIPMENT_AUTO_HP_THRESHOLD:
                return self._request_deploy_equipment("doctor_bag", "auto_low_hp", now, manual=False)
        elif self._equipment_type == "ammo_bag":
            if self._player_ammo_ratio < EQUIPMENT_AUTO_AMMO_THRESHOLD:
                return self._request_deploy_equipment("ammo_bag", "auto_low_ammo", now, manual=False)
        return None, ""

    def reset_combat_cache(self, *, reason: str = "stale_telemetry") -> dict[str, Any]:
        """Clear stale combat flags and cached enemies when PAYDAY 2 exits, crashes, or stalls."""
        with self.lock:
            self._assault_active = False
            self._alarm_active = False
            self._assault_started_at = None
            self._assault_ticks = 0
            self._prolonged_fired_in_wave = False
            self._nearest_enemy_dist = 999.0
            self._under_attack = False
            self._in_game = False
            self._player_in_vehicle = False
            self._sniper_detected = False
            self._sniper_count = 0
            self._nearest_sniper_dist = 999.0
            self._telemetry_stale = True
            self._last_panic_state = False

            gmod_ai = getattr(self.bridge, "gmod_ai", None)
            if gmod_ai is not None:
                clear_fn = getattr(gmod_ai, "clear_combat_cache", None)
                if callable(clear_fn):
                    clear_fn()
                else:
                    gmod_ai._last_enemy_count = 0
                    gmod_ai._closest_enemy_meters = 999.0
                    gmod_ai._last_damage_at = -1e9

            mind = self._mind()
            if mind is not None:
                with mind.lock:
                    mind._last_damage_at = -1e9
                    mind._combat_ticks = 0
                    mind._combat_started_at = None
                    mind._last_combat_tick_at = 0.0

            stress = self._stress_dict()
            if self._last_behavior == "combat":
                self._last_behavior = "relax" if stress.get("resting") else ("hold" if self._hold_position else "follow")
            self._last_state = "resting" if stress.get("resting") else stress["stress_state"]
            self._last_snapshot.update({
                "assault": False,
                "alarm": False,
                "enemies_visible": 0,
                "nearest_enemy_dist": 999.0,
                "under_attack": False,
                "in_game": False,
                "stale": True,
                "stale_reason": reason,
            })
            return {
                "reset": True,
                "reason": reason,
                "assault": False,
                "nearest_enemy_dist": 999.0,
                "under_attack": False,
                "in_game": False,
            }

    def is_telemetry_stale(
        self,
        msg: dict[str, Any] | None = None,
        *,
        file_mtime: float | None = None,
        now: float | None = None,
    ) -> tuple[bool, float]:
        """Check telemetry freshness using file mtime (os.path.getmtime) and/or packet timestamps."""
        wall_now = time.time() if (now is None or float(now) < _EPOCH_THRESHOLD) else float(now)
        max_age = 0.0

        if file_mtime is not None:
            try:
                f_age = wall_now - float(file_mtime)
                if f_age > max_age:
                    max_age = f_age
                if f_age > self.telemetry_ttl:
                    return True, round(f_age, 3)
            except (TypeError, ValueError):
                pass

        if isinstance(msg, dict):
            raw_age = msg.get("telemetry_age")
            if raw_age is not None:
                try:
                    p_age = float(raw_age)
                    if p_age > max_age:
                        max_age = p_age
                    if p_age > self.telemetry_ttl:
                        return True, round(p_age, 3)
                except (TypeError, ValueError):
                    pass

            for key in ("unix_ts", "wall_ts", "timestamp", "ts"):
                raw_ts = msg.get(key)
                if raw_ts is None:
                    continue
                try:
                    val = float(raw_ts)
                except (TypeError, ValueError):
                    continue
                if val >= _EPOCH_THRESHOLD:
                    age = wall_now - val
                    if age > max_age:
                        max_age = age
                    if age > self.telemetry_ttl:
                        return True, round(age, 3)
                elif key == "timestamp" and now is not None and float(now) < _EPOCH_THRESHOLD:
                    age = float(now) - val
                    if age > max_age:
                        max_age = age
                    if age > self.telemetry_ttl:
                        return True, round(age, 3)

        return False, round(max_age, 3)

    def check_freshness(self, *, now: float | None = None) -> bool:
        """Reset the combat cache and return True if the last telemetry exceeds telemetry_ttl."""
        with self.lock:
            gmod_ai = getattr(self.bridge, "gmod_ai", None)
            has_combat_state = bool(
                self._in_game
                or self._assault_active
                or self._alarm_active
                or self._under_attack
                or self._nearest_enemy_dist < 999.0
                or (gmod_ai is not None and gmod_ai.has_close_enemy())
            )
            if not has_combat_state or self._last_telemetry_ts <= 0.0:
                return False

            if now is not None:
                ts = float(now)
                same_domain = (ts >= _EPOCH_THRESHOLD) == (self._last_telemetry_ts >= _EPOCH_THRESHOLD)
                if same_domain:
                    age = ts - self._last_telemetry_ts
                elif self._last_telemetry_wall_ts > 0.0:
                    age = time.time() - self._last_telemetry_wall_ts
                else:
                    age = 0.0
            elif self._last_telemetry_wall_ts > 0.0:
                age = time.time() - self._last_telemetry_wall_ts
            else:
                age = 0.0

            if age > self.telemetry_ttl:
                self.reset_combat_cache(reason="telemetry_timeout")
                return True
            return False

    def read_telemetry_file(self, path: Path, *, now: float | None = None) -> dict[str, Any] | None:
        """Read telemetry.json with freshness checks on os.path.getmtime and timestamp; stale data resets combat cache."""
        p = Path(path)
        if not p.is_file():
            self.check_freshness(now=now)
            return None
        try:
            mtime = os.path.getmtime(p)
        except OSError:
            return None
        stale_file, _ = self.is_telemetry_stale(file_mtime=mtime, now=now)
        if stale_file:
            self.reset_combat_cache(reason="stale_telemetry_file")
            return None
        try:
            raw = p.read_text(encoding="utf-8-sig").strip()
            if not raw:
                return None
            msg = json.loads(raw)
        except (OSError, ValueError):
            return None
        if not isinstance(msg, dict):
            return None
        msg.setdefault("kind", "telemetry")
        return self.handle_packet(msg, now=now, file_mtime=mtime)

    def status(self, *, now: float | None = None) -> dict[str, Any]:
        with self.lock:
            self.check_freshness(now=now)
            return {
                "packets_in": self._packets_in,
                "packets_out": self._packets_out,
                "cmd_seq": self._cmd_seq,
                "assault": self._assault_active,
                "assault_active": self._assault_active,
                "alarm_active": self._alarm_active,
                "nearest_enemy_dist": round(self._nearest_enemy_dist, 2),
                "under_attack": self._under_attack,
                "in_game": self._in_game,
                "telemetry_stale": self._telemetry_stale,
                "telemetry_ttl": self.telemetry_ttl,
                "hold_position": self._hold_position,
                "behavior": self._last_behavior,
                "state": self._last_state,
                "last_telemetry_ts": self._last_telemetry_ts,
                "player_hp_ratio": round(self._player_hp_ratio, 3),
                "player_downs": self._player_downs,
                "player_ammo_ratio": round(self._player_ammo_ratio, 3),
                "player_in_vehicle": self._player_in_vehicle,
                "sniper_detected": self._sniper_detected,
                "sniper_count": self._sniper_count,
                "nearest_sniper_dist": round(self._nearest_sniper_dist, 2),
                "equipment": self._equipment_dict(now),
                "stress": self._stress_dict(),
                "last_snapshot": dict(self._last_snapshot),
            }

    def handle_packet(
        self,
        msg: dict[str, Any],
        *,
        now: float | None = None,
        file_mtime: float | None = None,
    ) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        with self.lock:
            self._packets_in += 1
            kind = str(msg.get("kind") or msg.get("type") or "telemetry").strip().lower()
            if kind == "ping":
                res = self._handle_ping(msg, ts)
            elif kind == "chat":
                self.check_freshness(now=ts)
                res = self._handle_chat(msg, ts)
            elif kind == "event":
                self.check_freshness(now=ts)
                res = self._handle_event(msg, ts)
            else:
                res = self._handle_telemetry(msg, ts, file_mtime=file_mtime)
            self._packets_out += 1
            return res

    def _handle_ping(self, msg: dict[str, Any], now: float) -> dict[str, Any]:
        return {
            "kind": "pong",
            "ok": True,
            "seq": int(msg.get("seq", 0) or 0),
            "cmd_seq": self._next_cmd_seq(),
            "behavior": self._last_behavior,
            "state": self._last_state,
            "stress": self._stress_dict(),
            "ts": round(now, 3),
        }

    def _handle_event(self, msg: dict[str, Any], now: float) -> dict[str, Any]:
        etype = str(msg.get("event") or msg.get("etype") or "").strip().lower()
        user = str(msg.get("user") or "")
        data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
        mind = self._mind()

        if etype in ("damage_taken", "bot_hurt", "hurt"):
            dmg = float(data.get("damage", msg.get("damage", 1.0)) or 1.0)
            if mind is not None:
                mind.record_damage(dmg, now=now)
            self.bridge.gmod_ai.record_damage(dmg, now=now)
            return {
                "kind": "command",
                "ok": True,
                "seq": int(msg.get("seq", 0) or 0),
                "cmd_seq": self._next_cmd_seq(),
                "behavior": "vehicle" if self._player_in_vehicle else ("follow" if not self._hold_position else "hold"),
                "state": self._stress_dict()["stress_state"],
                "player_in_vehicle": self._player_in_vehicle,
                "stay_in_place": (not self._player_in_vehicle) and self._hold_position,
                "block_move_to_player": (not self._player_in_vehicle) and self._hold_position,
                "deploy_equipment": self._pending_deploy_command(now),
                "equipment": self._equipment_dict(now),
                "chat_reply": "",
                "chat_messages": [],
                "stress": self._stress_dict(),
                "ts": round(now, 3),
            }

        if etype == "equipment_deployed":
            conf = self._confirm_equipment_deployed(data, now)
            stress = self._stress_dict()
            behavior = "relax" if stress.get("resting") else ("hold" if self._hold_position else self._last_behavior)
            return {
                "kind": "command",
                "ok": True,
                "seq": int(msg.get("seq", 0) or 0),
                "cmd_seq": self._next_cmd_seq(),
                "behavior": behavior,
                "state": stress["stress_state"],
                "stay_in_place": behavior in ("relax", "hold"),
                "block_move_to_player": behavior in ("relax", "hold"),
                "equipment_confirmed": bool(conf.get("confirmed")),
                "equipment": conf["equipment"],
                "chat_reply": "",
                "chat_messages": [],
                "stress": stress,
                "ts": round(now, 3),
            }

        if etype == "equipment_deploy_failed":
            fail = self._fail_equipment_deploy(data, now)
            stress = self._stress_dict()
            behavior = "relax" if stress.get("resting") else ("hold" if self._hold_position else self._last_behavior)
            return {
                "kind": "command",
                "ok": True,
                "seq": int(msg.get("seq", 0) or 0),
                "cmd_seq": self._next_cmd_seq(),
                "behavior": behavior,
                "state": stress["stress_state"],
                "stay_in_place": behavior in ("relax", "hold"),
                "block_move_to_player": behavior in ("relax", "hold"),
                "equipment_confirmed": False,
                "equipment_error": fail["reason"],
                "equipment": fail["equipment"],
                "chat_reply": "",
                "chat_messages": [],
                "stress": stress,
                "ts": round(now, 3),
            }

        if etype in ("heist_start", "mission_start") or (etype == "spawn" and bool(data.get("heist"))):
            mid = data.get("heist_id") or data.get("level_id")
            self.reset_mission_equipment(keep_type=True, mission_id=str(mid) if mid else None)
            self._mission_active = True
            self._left_heist = False
        elif etype in ("heist_end", "mission_end"):
            self._mission_active = False
            self._left_heist = True
            self._mission_id = None

        reply = self.bridge.event(etype, user, data, game="payday2") if etype else ""
        if etype == "assault_start":
            self._assault_active = True
            self._alarm_active = True
        elif etype == "assault_end":
            self._assault_active = False
        stress = self._stress_dict()
        behavior = "vehicle" if self._player_in_vehicle else ("relax" if stress.get("resting") else ("hold" if self._hold_position else self._last_behavior))
        return {
            "kind": "command",
            "ok": True,
            "seq": int(msg.get("seq", 0) or 0),
            "cmd_seq": self._next_cmd_seq(),
            "behavior": behavior,
            "state": stress["stress_state"],
            "player_in_vehicle": self._player_in_vehicle,
            "stay_in_place": behavior in ("relax", "hold"),
            "block_move_to_player": behavior in ("relax", "hold"),
            "deploy_equipment": self._pending_deploy_command(now),
            "chat_reply": reply,
            "chat_messages": [reply] if reply else [],
            "equipment": self._equipment_dict(now),
            "stress": stress,
            "ts": round(now, 3),
        }

    def _handle_chat(self, msg: dict[str, Any], now: float) -> dict[str, Any]:
        user = str(msg.get("user") or "Host")
        ident = str(msg.get("id") or msg.get("steam_id") or user)
        text = str(msg.get("text") or "").strip()
        low = text.lower().replace("ё", "е")
        mind = self._mind()

        # Strip leading name prefix ("j ..." / localized J alias) when addressed by name
        clean = low
        for pre in ("джей ", "джей, ", "джей: ", "j ", "j, ", "j: "):
            if clean.startswith(pre):
                clean = clean[len(pre):].strip()
                break

        chat_reply = ""
        behavior = self._last_behavior
        deploy_cmd: dict[str, Any] | None = None

        # 0. Equipment commands for J: !equip doctor | !equip ammo | !heal | !ammo
        if clean == "!equip" or clean.startswith("!equip "):
            _, _, eq_arg = clean.partition(" ")
            eq_arg = eq_arg.strip()
            if not eq_arg or eq_arg in ("status", "статус", "info"):
                eq_st = self._equipment_dict(now)
                label = EQUIPMENT_LABELS_RU.get(eq_st["type"], eq_st["type"])
                cd_txt = f" · КД {eq_st['cooldown_remaining']:.0f}с" if eq_st["cooldown_remaining"] > 0 else ""
                chat_reply = (
                    f"Снаряжение J: {label} · зарядов: {eq_st['charges']}/{eq_st['max_charges']}{cd_txt}. "
                    "Сменить: !equip doctor | !equip ammo · Поставить: !heal | !ammo."
                )
            else:
                _, chat_reply = self.set_equipment_type(eq_arg)
        elif clean in ("!heal", "!med", "!medkit", "!doctor"):
            if self._equipment_type != "doctor_bag":
                label = EQUIPMENT_LABELS_RU.get(self._equipment_type, self._equipment_type)
                chat_reply = f"В слоте сейчас {label}, а не аптечка. Переключи: !equip doctor (или поставь патроны: !ammo)."
            else:
                deploy_cmd, chat_reply = self._request_deploy_equipment("doctor_bag", "manual_heal", now, manual=True)
        elif clean in ("!ammo", "!ammobag"):
            if self._equipment_type != "ammo_bag":
                label = EQUIPMENT_LABELS_RU.get(self._equipment_type, self._equipment_type)
                chat_reply = f"В слоте сейчас {label}, а не патроны. Переключи: !equip ammo (или поставь аптечку: !heal)."
            else:
                deploy_cmd, chat_reply = self._request_deploy_equipment("ammo_bag", "manual_ammo", now, manual=True)
        # 1. Direct !relax command in PAYDAY 2: allowed outside assault (and with no recent damage in 3s / enemy <10m);
        #    forces panic -> resting; repeating !relax toggles resting off.
        elif clean == "!relax" or clean.startswith("!relax ") or clean in ("отдохни", "расслабься", "привал", "relax"):
            _, _, r_arg = clean.partition(" ")
            r_arg = r_arg.strip()
            if r_arg in ("status", "статус", "info", "log", "лог"):
                chat_reply = mind.relax_status() if mind is not None else "Модуль психики недоступен."
            elif r_arg in ("off", "stop", "выкл", "отмена"):
                if mind is not None:
                    chat_reply = mind.stop_relax("manual", now=now)["reply"]
                self.bridge.gmod_ai.set_relax(False)
                self._hold_position = False
                behavior = "follow"
            elif (mind is not None and mind.relax_active) or self.bridge.gmod_ai._relax_active:
                # Repeated !relax -> toggle OFF
                if mind is not None:
                    chat_reply = mind.stop_relax("toggle_relax", now=now)["reply"]
                else:
                    chat_reply = "Повторная команда !relax — выхожу из resting."
                self.bridge.gmod_ai.set_relax(False)
                self._hold_position = False
                behavior = "follow"
            elif self._assault_active:
                chat_reply = "Идёт полицейский штурм — режим отдыха !relax доступен вне штурма!"
                behavior = self._last_behavior
            else:
                can_ok, block_reason = self.bridge.can_enter_relax(now=now)
                if not can_ok:
                    if mind is not None:
                        chat_reply = mind.start_relax(
                            recent_damage=(block_reason == "recent_damage"),
                            close_enemy=(block_reason == "enemy_close_lt_10m"),
                            now=now,
                        )["reply"]
                    else:
                        chat_reply = "Нельзя перейти в resting: урон за последние 3с или враг в упор (<10 м)!"
                else:
                    if mind is not None:
                        res_r = mind.start_relax(in_combat=False, recent_damage=False, close_enemy=False, now=now)
                        chat_reply = res_r["reply"]
                    else:
                        chat_reply = "Перехожу в resting (!relax): остаюсь на точке, сбрасываю Хаос (-5% каждые 10с)."
                    self.bridge.gmod_ai.set_relax(True, in_combat=False, recent_damage=False, close_enemy=False, now=now)
                    self._hold_position = True
                    behavior = "relax"
        # 2. Hold position command (!hold / stay / hold position)
        elif clean in HOLD_CHAT_WORDS:
            if mind is not None and mind.relax_active:
                mind.stop_relax("move_command", now=now)
            self.bridge.gmod_ai.set_relax(False)
            self._hold_position = True
            behavior = "hold"
            chat_reply = "Принято. Удерживаю текущую позицию и прикрываю сектор."
        # 3. Follow command (!follow) -- immediately exits resting/hold
        elif clean in FOLLOW_CHAT_WORDS:
            was_relax = bool((mind is not None and mind.relax_active) or self.bridge.gmod_ai._relax_active)
            if mind is not None and mind.relax_active:
                chat_reply = mind.stop_relax("follow_command", now=now)["reply"]
            else:
                chat_reply = "Принято. Следую за тобой, держу строй."
            self.bridge.gmod_ai.set_relax(False)
            self._hold_position = False
            behavior = "follow"
            if not was_relax and text.startswith("!follow"):
                chat_reply = "Принято. Следую за тобой."
        else:
            # Other commands (!mind, !persona, !dream, stealth/loud/extract, or regular chat)
            out = self.bridge.chat(user, text, game="payday2", ident=ident)
            chat_reply = str(out.get("reply") or "")
            act_types = {a.get("type") for a in (out.get("actions") or []) if isinstance(a, dict)}
            if "relax" in act_types:
                if self._assault_active:
                    if mind is not None and mind.relax_active:
                        mind.stop_relax("assault_active", now=now)
                    self.bridge.gmod_ai.set_relax(False)
                    chat_reply = "Идёт полицейский штурм — режим отдыха !relax доступен вне штурма!"
                else:
                    self._hold_position = True
                    behavior = "relax"
            elif "relax_off" in act_types or "follow" in act_types or "come" in act_types or "extract" in act_types:
                self._hold_position = False
                behavior = "follow"
            elif "stop" in act_types:
                self._hold_position = True
                behavior = "hold"

        self._last_behavior = behavior
        stress = self._stress_dict()
        is_resting = bool(stress.get("resting")) or behavior == "relax"
        self._last_state = "resting" if is_resting else stress["stress_state"]
        actions_out: list[dict[str, Any]] = []
        if deploy_cmd is not None:
            actions_out.append({
                "type": "deploy_equipment",
                "request_id": deploy_cmd["request_id"],
                "equipment_type": deploy_cmd["equipment_type"],
                "reason": deploy_cmd["reason"],
            })
        return {
            "kind": "command",
            "ok": True,
            "seq": int(msg.get("seq", 0) or 0),
            "cmd_seq": self._next_cmd_seq(),
            "behavior": "relax" if is_resting else behavior,
            "state": self._last_state,
            "mission_mode": "loud" if (self._alarm_active or self._assault_active) else self.bridge.gmod_ai._mission_mode,
            "stay_in_place": is_resting or self._hold_position,
            "block_move_to_player": is_resting or self._hold_position,
            "crouch": is_resting,
            "holster_weapon": is_resting,
            "deploy_equipment": deploy_cmd,
            "equipment": self._equipment_dict(now),
            "actions": actions_out,
            "chat_reply": chat_reply,
            "chat_messages": [chat_reply] if chat_reply else [],
            "stress": stress,
            "ts": round(now, 3),
        }

    def _handle_telemetry(self, msg: dict[str, Any], now: float, *, file_mtime: float | None = None) -> dict[str, Any]:
        seq = int(msg.get("seq", 0) or 0)
        stale, age_sec = self.is_telemetry_stale(msg, file_mtime=file_mtime, now=now)
        if stale:
            self.reset_combat_cache(reason="stale_telemetry")
            stress = self._stress_dict()
            is_resting = bool(stress.get("resting"))
            behavior = "relax" if is_resting else ("hold" if self._hold_position else "follow")
            return {
                "kind": "command",
                "ok": True,
                "stale": True,
                "telemetry_age": age_sec,
                "seq": seq,
                "cmd_seq": self._next_cmd_seq(),
                "agent": str(msg.get("agent") or "J"),
                "mode": "resting" if is_resting else "idle",
                "behavior": behavior,
                "state": "resting" if is_resting else stress["stress_state"],
                "mission_mode": "stealth",
                "assault_active": False,
                "nearest_enemy_dist": 999.0,
                "under_attack": False,
                "in_game": False,
                "stay_in_place": is_resting or self._hold_position,
                "block_move_to_player": is_resting or self._hold_position,
                "crouch": is_resting,
                "holster_weapon": is_resting,
                "stealth_fire_blocked": False,
                "aim_spread_deg": float(stress.get("aim_spread_deg", 0.0)),
                "chat_reply": "",
                "chat_messages": [],
                "stress": stress,
                "actions": [],
                "ts": round(now, 3),
            }

        if msg.get("in_heist") is False or msg.get("in_game") is False:
            self._mission_active = False
            self._left_heist = True
            self._mission_id = None
            self._equipment_pending_id = 0
            self._equipment_pending_type = ""
            self._equipment_pending_reason = ""
            self._equipment_pending_at = -1e9
            self.reset_combat_cache(reason="not_in_game")
            stress = self._stress_dict()
            is_resting = bool(stress.get("resting"))
            return {
                "kind": "command",
                "ok": True,
                "stale": False,
                "seq": seq,
                "cmd_seq": self._next_cmd_seq(),
                "agent": str(msg.get("agent") or "J"),
                "mode": "resting" if is_resting else "idle",
                "behavior": "relax" if is_resting else "follow",
                "state": "resting" if is_resting else stress["stress_state"],
                "mission_mode": "stealth",
                "assault_active": False,
                "nearest_enemy_dist": 999.0,
                "under_attack": False,
                "in_game": False,
                "stay_in_place": is_resting,
                "block_move_to_player": is_resting,
                "crouch": is_resting,
                "holster_weapon": is_resting,
                "stealth_fire_blocked": False,
                "aim_spread_deg": float(stress.get("aim_spread_deg", 0.0)),
                "deploy_equipment": None,
                "equipment": self._equipment_dict(now),
                "chat_reply": "",
                "chat_messages": [],
                "stress": stress,
                "actions": [],
                "ts": round(now, 3),
            }

        heist_id_raw = msg.get("heist_id") or msg.get("level_id") or msg.get("job_id")
        heist_id = str(heist_id_raw).strip() if heist_id_raw else None
        is_new_heist = bool(
            msg.get("new_heist")
            or self._left_heist
            or (heist_id and self._mission_id and heist_id != self._mission_id)
        )
        if is_new_heist:
            self.reset_mission_equipment(keep_type=True, mission_id=heist_id)
            self._left_heist = False
        self._mission_active = True
        if heist_id and not self._mission_id:
            self._mission_id = heist_id

        prev_tel_ts = self._last_telemetry_ts
        if prev_tel_ts > 0.0 and now >= _EPOCH_THRESHOLD and (now - prev_tel_ts) >= SYSTEM_SLEEP_GAP_SEC:
            sleep_gap = now - prev_tel_ts
            self.reset_combat_cache(reason="system_sleep_wake")
            mind_w = self._mind()
            if mind_w is not None:
                mind_w.handle_system_wake(sleep_gap, enter_resting=mind_w.relax_active, now=now)

        self._last_telemetry_seq = seq
        self._last_telemetry_ts = now
        self._last_telemetry_wall_ts = time.time()
        self._in_game = True
        self._telemetry_stale = False
        mind = self._mind()

        already_m = str(msg.get("unit_scale") or "").strip().lower() in ("m", "meter", "meters", "metric")
        player_raw = msg.get("player") if isinstance(msg.get("player"), dict) else {}
        bot_raw = msg.get("bot") if isinstance(msg.get("bot"), dict) else {}

        bot_pos = _vec3_meters(bot_raw.get("pos"), already_meters=already_m)
        player_pos = _vec3_meters(player_raw.get("pos"), already_meters=already_m)

        bot_hp = float(bot_raw.get("hp", 100.0) if bot_raw.get("hp") is not None else 100.0)
        bot_max_hp = max(1.0, float(bot_raw.get("max_hp", 100.0) or 100.0))
        bot_hp_pct = round(max(0.0, min(100.0, (bot_hp / bot_max_hp) * 100.0)), 1) if bot_max_hp > 100.0 else bot_hp
        bot_alive = bool(bot_raw.get("alive", True) is not False and not bot_raw.get("custody", False))
        bot_armor = float(bot_raw.get("armor", 0.0) or 0.0)

        # Track J bot custody/death and respawn lifecycle (personality and !dream backup/restore)
        lifecycle_reply = ""
        if self._last_bot_alive and not bot_alive:
            lifecycle_reply = self.bridge.event("death", "", {}, game="payday2")
            self._assault_ticks = 0
            self._assault_started_at = None
            self._prolonged_fired_in_wave = False
        elif (not self._last_bot_alive) and bot_alive:
            lifecycle_reply = self.bridge.event("respawn", "", {}, game="payday2")
        self._last_bot_alive = bot_alive

        whisper_mode = msg.get("whisper_mode")
        assault = bool(msg.get("assault") or msg.get("assault_active") or msg.get("police_assault"))
        alarm = bool(
            msg.get("alarm")
            or msg.get("alarm_triggered")
            or assault
            or (whisper_mode is False)
            or str(msg.get("mission_mode") or "").strip().lower() == "loud"
        )
        mission_mode = "loud" if alarm else "stealth"

        prev_assault = self._assault_active
        prev_alarm = self._alarm_active
        self._assault_active = assault
        self._alarm_active = alarm

        # Parse visible enemies and snipers separately (tweak_table == "sniper", distance in meters)
        enemies_in = msg.get("enemies_visible")
        if not isinstance(enemies_in, list):
            enemies_in = msg.get("hostiles") if isinstance(msg.get("hostiles"), list) else []
        snipers_in = msg.get("snipers") if isinstance(msg.get("snipers"), list) else []

        hostiles: list[dict[str, Any]] = []
        seen_hostile_ids: set[str] = set()
        sniper_dists: list[float] = []
        sniper_visible_any = False

        def _parse_enemy_entry(e: dict[str, Any], idx: int, *, force_sniper: bool = False) -> dict[str, Any]:
            epos = _vec3_meters(e.get("pos"), already_meters=already_m)
            if e.get("dist_meters") is not None:
                dist_m = float(e["dist_meters"])
            elif e.get("dist_cm") is not None:
                dist_m = float(e["dist_cm"]) / PD2_UNITS_PER_METER
            elif e.get("dist") is not None:
                dist_m = float(e["dist"]) if already_m else (float(e["dist"]) / PD2_UNITS_PER_METER)
            else:
                dist_m = math.sqrt(
                    (epos["x"] - bot_pos["x"]) ** 2
                    + (epos["y"] - bot_pos["y"]) ** 2
                    + (epos["z"] - bot_pos["z"]) ** 2
                )
            tweak = str(e.get("tweak_table") or e.get("tweak") or e.get("class") or ("sniper" if force_sniper else "swat")).strip().lower()
            cls = str(e.get("class") or tweak or "swat").strip().lower()
            is_sniper = bool(force_sniper or e.get("is_sniper") or tweak == "sniper" or "sniper" in tweak or "sniper" in cls)
            is_heavy = bool(e.get("is_heavy") or any(k in cls for k in ("tank", "dozer", "shield", "phalanx", "turret", "mech")))
            return {
                "id": e.get("id", f"{'sniper_' if is_sniper else ''}{idx + 1}"),
                "class": "sniper" if is_sniper else cls,
                "tweak_table": tweak,
                "print_name": str(e.get("name") or ("Sniper" if is_sniper else cls)),
                "pos": epos,
                "dist": round(dist_m, 2),
                "dist_meters": round(dist_m, 2),
                "is_npc": True,
                "is_sniper": is_sniper,
                "high_priority": is_sniper or is_heavy,
                "hostile": True,
                "visible": bool(e.get("visible", True)),
                "heavy_armor": is_heavy,
            }

        for idx, e in enumerate(enemies_in):
            if not isinstance(e, dict):
                continue
            item = _parse_enemy_entry(e, idx, force_sniper=False)
            eid = str(item["id"])
            seen_hostile_ids.add(eid)
            hostiles.append(item)
            if item["is_sniper"]:
                sniper_dists.append(float(item["dist_meters"]))
                if item["visible"]:
                    sniper_visible_any = True

        for idx, s in enumerate(snipers_in):
            if not isinstance(s, dict):
                continue
            item = _parse_enemy_entry(s, idx, force_sniper=True)
            eid = str(item["id"])
            if eid not in seen_hostile_ids:
                seen_hostile_ids.add(eid)
                hostiles.append(item)
                sniper_dists.append(float(item["dist_meters"]))
                if item["visible"]:
                    sniper_visible_any = True

        raw_sniper_dist = msg.get("nearest_sniper_dist")
        if raw_sniper_dist is not None:
            try:
                sd_val = float(raw_sniper_dist)
                if 0.0 <= sd_val < 999.0:
                    sniper_dists.append(sd_val)
            except (TypeError, ValueError):
                pass
        raw_sniper_count = int(msg.get("sniper_count", 0) or 0)
        sniper_count = max(sum(1 for h in hostiles if h.get("is_sniper")), raw_sniper_count)
        sniper_detected = bool(msg.get("sniper_detected") or sniper_count > 0)
        if sniper_detected and sniper_count == 0:
            sniper_count = 1
        nearest_sniper_dist = round(min(sniper_dists), 2) if sniper_dists else 999.0
        self._sniper_detected = sniper_detected
        self._sniper_count = sniper_count
        self._nearest_sniper_dist = nearest_sniper_dist

        allies: list[dict[str, Any]] = []
        player_alive = True
        player_in_vehicle = bool(msg.get("player_in_vehicle") or player_raw.get("in_vehicle"))
        self._player_in_vehicle = player_in_vehicle
        if player_raw:
            p_hp = float(player_raw.get("hp", 100.0) if player_raw.get("hp") is not None else 100.0)
            p_max = max(1.0, float(player_raw.get("max_hp", 100.0) or 100.0))
            player_alive = bool(player_raw.get("alive", True) is not False)
            allies.append({
                "id": player_raw.get("id", "player_1"),
                "name": str(player_raw.get("name") or "Host"),
                "pos": player_pos,
                "hp": round((p_hp / p_max) * 100.0, 1) if p_max > 100.0 else p_hp,
                "max_hp": 100.0,
                "alive": player_alive,
                "in_vehicle": player_in_vehicle,
                "downed": bool(player_raw.get("downed", False) or player_raw.get("bleed_out", False)),
                "is_admin": True,
            })

        # Update local player survival and ammo telemetry: player_hp_ratio, player_downs, player_ammo_ratio
        raw_hp_ratio = msg.get("player_hp_ratio", player_raw.get("hp_ratio"))
        if raw_hp_ratio is not None:
            try:
                self._player_hp_ratio = round(max(0.0, min(1.0, float(raw_hp_ratio))), 3)
            except (TypeError, ValueError):
                pass
        elif player_raw and player_raw.get("hp") is not None:
            try:
                p_hp_val = float(player_raw.get("hp", 100.0))
                p_max_val = max(1.0, float(player_raw.get("max_hp", 100.0) or 100.0))
                self._player_hp_ratio = round(max(0.0, min(1.0, p_hp_val / p_max_val)), 3)
            except (TypeError, ValueError):
                pass

        raw_downs = msg.get("player_downs", player_raw.get("downs"))
        if raw_downs is not None:
            try:
                self._player_downs = max(0, int(raw_downs))
            except (TypeError, ValueError):
                pass

        raw_ammo_ratio = msg.get("player_ammo_ratio", player_raw.get("ammo_ratio"))
        if raw_ammo_ratio is not None:
            try:
                self._player_ammo_ratio = round(max(0.0, min(1.0, float(raw_ammo_ratio))), 3)
            except (TypeError, ValueError):
                pass

        taking_damage = bool(bot_raw.get("taking_damage") or msg.get("taking_damage") or msg.get("damage_taken"))
        last_damage_age = bot_raw.get("last_damage_age", msg.get("last_damage_age"))
        if taking_damage and mind is not None:
            mind.record_damage(float(bot_raw.get("recent_damage", 1.0) or 1.0), now=now)

        nearest_enemy_dist = min((float(h["dist_meters"]) for h in hostiles), default=999.0)
        if sniper_detected and nearest_sniper_dist < nearest_enemy_dist:
            nearest_enemy_dist = nearest_sniper_dist
        self._nearest_enemy_dist = round(nearest_enemy_dist, 2)
        self._under_attack = bool(
            taking_damage
            or (last_damage_age is not None and float(last_damage_age) <= RELAX_DAMAGE_WINDOW_SEC)
            or (assault and bool(hostiles))
            or (sniper_detected and (sniper_visible_any or alarm))
        )

        pd2_state: dict[str, Any] = {
            "agent": str(msg.get("agent") or "J"),
            "unit_scale": "meters",
            "mission_mode": mission_mode,
            "assault_active": assault,
            "alarm_triggered": alarm,
            "police_assault": assault,
            "pos": bot_pos,
            "hp": bot_hp_pct,
            "armor": bot_armor,
            "taking_damage": taking_damage,
            "weapons": msg.get("weapons") if isinstance(msg.get("weapons"), list) and msg.get("weapons") else _default_pd2_weapons(),
            "hostiles": hostiles,
            "allies": allies,
            "admins": allies,
        }
        if last_damage_age is not None:
            pd2_state["last_damage_age"] = float(last_damage_age)
        if msg.get("order"):
            pd2_state["player_order"] = str(msg["order"])
        if isinstance(msg.get("loot_bags"), list):
            pd2_state["loot_bags"] = msg["loot_bags"]
        if isinstance(msg.get("extraction_zone"), dict):
            pd2_state["extraction_zone"] = msg["extraction_zone"]

        # Run PAYDAY 2 tactical AI and synchronize psyche state
        decision = self.bridge.payday_decide(pd2_state, now=now)
        chat_messages: list[str] = []
        if lifecycle_reply:
            chat_messages.append(lifecycle_reply)

        # Prolonged police assault (prolonged_combat) -> Chaos/Acceptance matrix
        # (resting disables background Chaos growth and takes priority over panic)
        mind_trig = decision.get("mind_trigger") if isinstance(decision.get("mind_trigger"), dict) else {}
        is_resting = bool(decision.get("mode") == "resting" or (mind is not None and mind.relax_active))
        if assault and bot_alive and not is_resting:
            if not prev_assault:
                self._assault_started_at = now
                self._assault_ticks = 0
                self._prolonged_fired_in_wave = False
                if not prev_alarm:
                    line = self._say_once(
                        "assault_start",
                        "Тревога! Начался полицейский штурм — стелс снят, работаю на подавление!",
                        now,
                        cooldown=15.0,
                    )
                    if line:
                        chat_messages.append(line)
            self._assault_ticks += 1
            if self._assault_started_at is None:
                self._assault_started_at = now
            assault_dur = now - self._assault_started_at
            if mind_trig.get("event") == "prolonged_combat":
                self._prolonged_fired_in_wave = True
                self._assault_started_at = now
                self._assault_ticks = 0
            elif (self._assault_ticks >= ASSAULT_PROLONGED_TICKS or assault_dur >= ASSAULT_PROLONGED_SEC) and mind is not None:
                if (not self._prolonged_fired_in_wave) or assault_dur >= ASSAULT_PROLONGED_SEC:
                    mind.observe_event("prolonged_combat", urgent=True, game="payday2")
                    self._prolonged_fired_in_wave = True
                    self._assault_started_at = now
                    self._assault_ticks = 0
        elif (not assault) and prev_assault:
            # Assault ended: surviving prolonged_combat alive grants Acceptance adaptation (+1.5%)
            self._assault_started_at = None
            self._assault_ticks = 0
            self._prolonged_fired_in_wave = False
            adapt_info: dict[str, Any] | None = None
            if mind_trig.get("adapted"):
                adapt_info = mind_trig
            elif mind is not None and bot_alive and getattr(mind, "_survived_prolonged_combat", False):
                adapt_info = mind.adapt_after_combat(survived=True)
            if adapt_info and adapt_info.get("adapted"):
                line = self._say_once(
                    "acceptance_up",
                    f"Волна штурма пережита! Принятие выросло до {adapt_info['acceptance']:.1f}% — входящий стресс теперь переносится спокойнее.",
                    now,
                    cooldown=20.0,
                )
                if line:
                    chat_messages.append(line)

        # While resting, tick gradual Chaos decay (-5% every 10s)
        if is_resting and mind is not None:
            mind.tick_relax(now=now, damage_taken=False, close_enemy=False, in_combat=False, move_command=False)

        # Sniper detection (tweak_table == "sniper"): chat alert and stress/Chaos impact
        if sniper_detected and bot_alive:
            if sniper_count > 1 and nearest_sniper_dist < 999.0:
                sniper_txt = f"Осторожно, снайперы ({sniper_count})! Ближайший в {nearest_sniper_dist:.0f} м — опасность снайперского огня, держись за укрытием!"
            elif nearest_sniper_dist < 999.0:
                sniper_txt = f"Внимание, снайпер на дистанции {nearest_sniper_dist:.0f} м! Опасность снайперского огня — уйди с линии обстрела!"
            else:
                sniper_txt = "Внимание, замечен снайпер! Опасность снайперского огня — держись за укрытием!"
            s_line = self._say_once("sniper_warning", sniper_txt, now, cooldown=SNIPER_CHAT_COOLDOWN_SEC)
            if s_line:
                chat_messages.append(s_line)
            if mind is not None and not is_resting:
                dt_sn = now - self._last_sniper_stress_at
                if dt_sn < 0.0 or dt_sn >= SNIPER_STRESS_COOLDOWN_SEC:
                    self._last_sniper_stress_at = now
                    mind.apply_stress(SNIPER_STRESS_BASE, reason="sniper_threat", now=now)

        stress = self._stress_dict()
        # Panic alert line at low Acceptance (only outside resting)
        is_panic_now = bool(stress.get("panic") and not stress.get("resting"))
        if is_panic_now and not self._last_panic_state:
            p_line = self._say_once(
                "stress_panic",
                f"Хаос {stress['chaos']:.0f}% (Принятие {stress['acceptance']:.0f}%) — стрессовая перегрузка! Нужна передышка !relax после волны!",
                now,
                cooldown=25.0,
            )
            if p_line:
                chat_messages.append(p_line)
        self._last_panic_state = is_panic_now

        dec_reply = str(decision.get("reply") or "").strip()
        if dec_reply:
            ev_key = str(decision.get("event") or decision.get("mode") or "reply")
            gated = self._say_once(f"dec:{ev_key}", dec_reply, now, cooldown=12.0)
            if gated:
                chat_messages.append(gated)

        # Autonomous equipment deployment (doctor_bag at hp_ratio < 0.35 / downs >= 2; ammo_bag at ammo_ratio < 0.25)
        deploy_cmd, deploy_line = self._evaluate_auto_equipment(
            bot_alive=bot_alive,
            player_alive=player_alive,
            now=now,
        )
        if deploy_cmd is not None:
            if deploy_line:
                chat_messages.insert(0, deploy_line)
        else:
            # Re-emit pending deploy command with the same request_id until Lua confirms (e.g., after !heal/!ammo)
            deploy_cmd = self._pending_deploy_command(now)

        actions_out = list(decision.get("actions") or [])
        if deploy_cmd is not None:
            actions_out.append({
                "type": "deploy_equipment",
                "request_id": deploy_cmd["request_id"],
                "equipment_type": deploy_cmd["equipment_type"],
                "reason": deploy_cmd["reason"],
            })

        # Final TeamAIMovement behavior trigger for PAYDAY 2
        mode = str(decision.get("mode") or "idle")
        if player_in_vehicle:
            behavior = "vehicle"
            stay_in_place = False
            block_move = False
        elif is_resting or mode == "resting":
            behavior = "relax"
            stay_in_place = True
            block_move = True
        elif self._hold_position or mode == "stealth_hold_fire":
            behavior = "hold"
            stay_in_place = True
            block_move = True
        elif mode in ("combat_tactical", "tactical_reposition", "suppression_evade", "rescue_ally", "mission_extract"):
            behavior = "combat"
            stay_in_place = False
            block_move = False
        else:
            behavior = "follow"
            stay_in_place = False
            block_move = False

        eq_state = self._equipment_dict(now)
        self._last_behavior = behavior
        self._last_state = "resting" if behavior == "relax" else stress["stress_state"]
        self._last_snapshot = {
            "seq": seq,
            "mission_mode": mission_mode,
            "assault": assault,
            "alarm": alarm,
            "bot_hp": bot_hp_pct,
            "bot_pos_m": bot_pos,
            "player_pos_m": player_pos,
            "player_in_vehicle": player_in_vehicle,
            "player_hp_ratio": self._player_hp_ratio,
            "player_downs": self._player_downs,
            "player_ammo_ratio": self._player_ammo_ratio,
            "sniper_detected": sniper_detected,
            "sniper_count": sniper_count,
            "nearest_sniper_dist": nearest_sniper_dist,
            "equipment": eq_state,
            "enemies_visible": len(hostiles),
            "nearest_enemy_dist": self._nearest_enemy_dist,
            "under_attack": self._under_attack,
            "in_game": self._in_game,
            "stale": False,
            "behavior": behavior,
            "mode": mode,
        }

        return {
            "kind": "command",
            "ok": True,
            "stale": False,
            "seq": seq,
            "cmd_seq": self._next_cmd_seq(),
            "agent": str(decision.get("agent") or "J"),
            "mode": mode,
            "behavior": behavior,
            "state": self._last_state,
            "mission_mode": mission_mode,
            "assault_active": assault,
            "nearest_enemy_dist": self._nearest_enemy_dist,
            "under_attack": self._under_attack,
            "in_game": self._in_game,
            "player_in_vehicle": player_in_vehicle,
            "vehicle_boarding": player_in_vehicle,
            "player_hp_ratio": self._player_hp_ratio,
            "player_downs": self._player_downs,
            "player_ammo_ratio": self._player_ammo_ratio,
            "sniper_detected": sniper_detected,
            "sniper_count": sniper_count,
            "nearest_sniper_dist": nearest_sniper_dist,
            "stay_in_place": stay_in_place,
            "block_move_to_player": block_move,
            "crouch": (not player_in_vehicle) and (behavior == "relax" or mode == "stealth_hold_fire"),
            "holster_weapon": (not player_in_vehicle) and (behavior == "relax"),
            "stealth_fire_blocked": bool(decision.get("stealth_fire_blocked", False)),
            "aim_spread_deg": float(stress.get("aim_spread_deg", 0.0)),
            "deploy_equipment": deploy_cmd,
            "equipment": eq_state,
            "chat_reply": chat_messages[0] if chat_messages else "",
            "chat_messages": chat_messages,
            "stress": stress,
            "actions": actions_out,
            "ts": round(now, 3),
        }


class PaydayUDPBridge:
    """Non-blocking local UDP server (127.0.0.1:35555 -> 35556) with SuperBLT file-buffer fallback."""

    def __init__(
        self,
        bridge,
        *,
        host: str = DEFAULT_UDP_HOST,
        recv_port: int | None = None,
        reply_port: int | None = None,
        buffer_dir: Path | None = None,
        enable_udp: bool = True,
        telemetry_ttl: float = TELEMETRY_TTL_SEC,
        clear_stale_on_start: bool = True,
        sleep_watcher: SystemSleepWatcher | None = None,
    ) -> None:
        self.bridge = bridge
        self.processor = PaydayBridgeProcessor(bridge, telemetry_ttl=telemetry_ttl)
        self.host = host
        self.recv_port = DEFAULT_UDP_RECV_PORT if recv_port is None else int(recv_port)
        self.reply_port = DEFAULT_UDP_SEND_PORT if reply_port is None else int(reply_port)
        self.buffer_dir = Path(buffer_dir) if buffer_dir is not None else None
        self.enable_udp = bool(enable_udp)
        self.clear_stale_on_start = bool(clear_stale_on_start)

        self._sock: socket.socket | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._sleep_watcher = sleep_watcher if sleep_watcher is not None else SystemSleepWatcher()
        self._last_file_seq: int = -1
        self._last_file_mtime: float = 0.0
        self.bound_port: int | None = None
        self.udp_error: str = ""

        if self.buffer_dir is not None:
            try:
                self.buffer_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            if self.clear_stale_on_start:
                self.cleanup_stale_buffer(force=True)

    def cleanup_stale_buffer(self, *, force: bool = False, now: float | None = None) -> int:
        """Delete stale (or all when force=True) telemetry.json / chat_in.json files and reset combat cache."""
        removed = 0
        if self.buffer_dir is not None and self.buffer_dir.is_dir():
            targets = ("telemetry.json", "chat_in.json", "event_in.json", "commands.json") if force else ("telemetry.json", "chat_in.json", "event_in.json")
            for fname in targets:
                fp = self.buffer_dir / fname
                if not fp.is_file():
                    continue
                try:
                    mtime = os.path.getmtime(fp)
                except OSError:
                    continue
                is_stale, _ = self.processor.is_telemetry_stale(file_mtime=mtime, now=now)
                if force or is_stale:
                    try:
                        fp.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        pass
        if force or removed > 0:
            self._last_file_seq = -1
            self._last_file_mtime = 0.0
            self.processor.reset_combat_cache(reason="buffer_cleanup")
        return removed

    def bind_udp(self) -> bool:
        """Open a local non-blocking UDP socket on 127.0.0.1."""
        if not self.enable_udp:
            return False
        if self._sock is not None:
            return True
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self.host, self.recv_port))
            sock.setblocking(False)
            self._sock = sock
            self.bound_port = int(sock.getsockname()[1])
            self.udp_error = ""
            return True
        except OSError as exc:
            self.udp_error = str(exc)
            try:
                sock.close()
            except OSError:
                pass
            self._sock = None
            self.bound_port = None
            return False

    def _send_udp(self, payload: dict[str, Any], addr: tuple[str, int], reply_port: int | None = None) -> bool:
        if self._sock is None:
            return False
        target_port = int(reply_port) if reply_port else (self.reply_port or addr[1])
        target = (addr[0], target_port)
        try:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if len(raw) > MAX_UDP_BYTES:
                compact = {k: v for k, v in payload.items() if k != "actions"}
                raw = json.dumps(compact, ensure_ascii=False).encode("utf-8")[:MAX_UDP_BYTES]
            self._sock.sendto(raw, target)
            return True
        except OSError:
            return False

    def _write_buffer_command(self, payload: dict[str, Any]) -> bool:
        if self.buffer_dir is None:
            return False
        try:
            self.buffer_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.buffer_dir / "commands.tmp"
            final = self.buffer_dir / "commands.json"
            raw = json.dumps(payload, ensure_ascii=False)
            for attempt in range(5):
                try:
                    tmp.write_text(raw, encoding="utf-8")
                    os.replace(tmp, final)
                    return True
                except PermissionError:
                    if attempt < 4:
                        time.sleep(0.02)
            return False
        except OSError:
            return False

    def _poll_udp_once(self, *, timeout: float = 0.0, now: float | None = None) -> int:
        if self._sock is None:
            return 0
        handled = 0
        try:
            readable, _, _ = select.select([self._sock], [], [], max(0.0, timeout))
        except (OSError, ValueError):
            return 0
        if not readable:
            return 0
        while handled < 32:
            try:
                raw, addr = self._sock.recvfrom(MAX_UDP_BYTES)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                break
            try:
                msg = json.loads(raw.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            reply_port = msg.get("reply_port")
            try:
                rp = int(reply_port) if reply_port is not None else self.reply_port
            except (TypeError, ValueError):
                rp = self.reply_port
            out = self.processor.handle_packet(msg, now=now)
            self._send_udp(out, addr, reply_port=rp)
            if self.buffer_dir is not None:
                self._write_buffer_command(out)
            handled += 1
        return handled

    def _poll_buffer_once(self, *, now: float | None = None) -> int:
        if self.buffer_dir is None or not self.buffer_dir.is_dir():
            return 0
        handled = 0
        # 1. Prioritize incoming in-game chat/commands (chat_in.json)
        chat_path = self.buffer_dir / "chat_in.json"
        if chat_path.is_file():
            try:
                raw = chat_path.read_text(encoding="utf-8-sig").strip()
                if raw:
                    msg = json.loads(raw)
                    if isinstance(msg, dict):
                        msg.setdefault("kind", "chat")
                        out = self.processor.handle_packet(msg, now=now)
                        self._write_buffer_command(out)
                        handled += 1
                chat_path.unlink(missing_ok=True)
            except (OSError, ValueError):
                pass

        # 1b. In-game events and confirmations (event_in.json: equipment_deployed, heist_start, damage_taken)
        ev_path = self.buffer_dir / "event_in.json"
        if ev_path.is_file():
            try:
                raw = ev_path.read_text(encoding="utf-8-sig").strip()
                if raw:
                    msg = json.loads(raw)
                    if isinstance(msg, dict):
                        msg.setdefault("kind", "event")
                        out = self.processor.handle_packet(msg, now=now)
                        self._write_buffer_command(out)
                        handled += 1
                ev_path.unlink(missing_ok=True)
            except (OSError, ValueError):
                pass

        # 2. In-game telemetry (telemetry.json) with TTL freshness check via os.path.getmtime
        tel_path = self.buffer_dir / "telemetry.json"
        if tel_path.is_file():
            try:
                mtime = os.path.getmtime(tel_path)
                is_stale_file, _ = self.processor.is_telemetry_stale(file_mtime=mtime, now=now)
                if is_stale_file:
                    self._last_file_mtime = mtime
                    self._last_file_seq = -1
                    self.processor.reset_combat_cache(reason="stale_telemetry_file")
                    try:
                        tel_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                elif mtime != self._last_file_mtime or self._last_file_seq < 0:
                    raw = tel_path.read_text(encoding="utf-8-sig").strip()
                    if raw:
                        msg = json.loads(raw)
                        if isinstance(msg, dict):
                            seq = int(msg.get("seq", 0) or 0)
                            if seq != self._last_file_seq or mtime > self._last_file_mtime:
                                self._last_file_seq = seq
                                self._last_file_mtime = mtime
                                msg.setdefault("kind", "telemetry")
                                out = self.processor.handle_packet(msg, now=now, file_mtime=mtime)
                                if not out.get("stale"):
                                    self._write_buffer_command(out)
                                    handled += 1
            except (OSError, ValueError):
                pass
        return handled

    def poll_once(self, *, timeout: float = 0.0, now: float | None = None) -> int:
        """Run one non-blocking poll cycle for UDP, file buffer, OS sleep detection, and resting decay."""
        if now is None:
            sleep_gap = self._sleep_watcher.poll()
            if sleep_gap is not None:
                self.cleanup_stale_buffer(force=True)
                self.processor.reset_combat_cache(reason="system_sleep_wake")
                mind_w = self.processor._mind()
                if mind_w is not None:
                    wake = mind_w.handle_system_wake(sleep_gap, enter_resting=True)
                    if wake.get("relax_active"):
                        self.bridge.gmod_ai.set_relax(True, in_combat=False, recent_damage=False, close_enemy=False)
        n = self._poll_udp_once(timeout=timeout, now=now)
        n += self._poll_buffer_once(now=now)
        if n == 0:
            self.processor.check_freshness(now=now)
            mind = self.processor._mind()
            if mind is not None and mind.relax_active and not self.processor.assault:
                if (not mind._relax_uses_explicit_clock) or (now is not None and float(now) < _EPOCH_THRESHOLD):
                    mind.tick_relax(now=now, damage_taken=False, close_enemy=False, in_combat=False, move_command=False)
        return n

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.poll_once(timeout=0.05)
            except Exception as exc:
                print("[PAYDAY 2 UDP] loop error:", exc)
            if self._sock is None:
                self._stop_event.wait(0.05)

    def start(self) -> bool:
        """Start the background non-blocking PAYDAY 2 bridge thread (cleaning stale telemetry.json first)."""
        if self.clear_stale_on_start:
            self.cleanup_stale_buffer(force=True)
        self.bind_udp()
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="J_Payday2_UDP", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        self.cleanup_stale_buffer(force=True)

    def status(self) -> dict[str, Any]:
        st = self.processor.status()
        st.update({
            "host": self.host,
            "udp_enabled": self.enable_udp,
            "udp_online": self._sock is not None,
            "udp_recv_port": self.bound_port or self.recv_port,
            "udp_send_port": self.reply_port,
            "udp_error": self.udp_error,
            "buffer_dir": str(self.buffer_dir) if self.buffer_dir else None,
        })
        return st


def is_payday2_mod_synced(pd2_dir: Path | None = None) -> tuple[bool, bool, Path | None]:
    """Check whether the SuperBLT J_Bridge mod is installed and up to date: (installed, up_to_date, dst_dir)."""
    src = CODE_DIR / "addons" / "payday2" / "J_Bridge"
    base = pd2_dir or find_payday2_dir()
    if not base or not base.is_dir():
        return False, False, None
    dst = base / "mods" / "J_Bridge"
    installed = (dst / "mod.txt").is_file()
    if not installed or not src.is_dir():
        return installed, False, dst
    try:
        if src.resolve() == dst.resolve():
            return True, True, dst
        for item in src.rglob("*"):
            if item.is_dir():
                continue
            target = dst / item.relative_to(src)
            if not target.is_file() or target.read_bytes() != item.read_bytes():
                return True, False, dst
        return True, True, dst
    except OSError:
        return installed, False, dst


def sync_payday2_mod(pd2_dir: Path | None = None) -> tuple[bool, str]:
    """Copy the SuperBLT mod addons/payday2/J_Bridge into <PAYDAY 2>/mods/J_Bridge."""
    src = CODE_DIR / "addons" / "payday2" / "J_Bridge"
    if not src.is_dir():
        return False, f"PAYDAY 2 mod source directory not found: {src}"
    base = pd2_dir or find_payday2_dir()
    if not base or not base.is_dir():
        return False, "PAYDAY 2 directory not found. Set PD2_DIR in j.env."
    dst = base / "mods" / "J_Bridge"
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
                return True, f"PAYDAY 2 mod (J_Bridge) is already up to date: {dst}"
        return True, f"PAYDAY 2 mod (J_Bridge) synchronized: {dst}"
    except OSError as exc:
        return False, f"Failed to copy PAYDAY 2 mod to {dst}: {exc}"
