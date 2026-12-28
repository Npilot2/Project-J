#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Squad scaling (cloning J's tactical architecture for V, N, and Cyn).

Each squad member inherits the full `JGModAI` tactical architecture (5 cover types,
spatial parkour, suppression evasion, >12m stealth discipline, loot/extraction loop,
ally rescue, and ammo logistics) with tailored weapon priorities, engagement ranges,
risk thresholds, cover/splash penalties, and deviance growth rates:

  - J   -- Squad commander (balanced doctrine: SMG/AR2, strict cover control, 12m stealth).
  - V   -- Vanguard hunter (aggressive close-quarters: shotgun/melee/SMG, higher risk tolerance,
           shorter break distance, lower crowd threshold >3, faster deviance growth x1.35).
  - N   -- Support guardian / bag carrier (extended 100m rescue radius, earlier 48 HP rescue
           threshold, higher friendly splash penalty x1.5, AR2/SMG cover fire).
  - Cyn -- Long-range artillery / Solver control (earlier sniper engagement from 820u,
           high armor-piercing and solid-cover priority, maximum deviance rate x1.5).

IMPORTANT: The non-disableable `j_solver_guard` safety fuse (protecting Cyn, Solver hosts,
the Creator, and Room Admins) is enforced for ALL squad members without exception.
"""
from __future__ import annotations

import threading
from dataclasses import asdict, dataclass, replace
from typing import Any

from j_gmod_ai import DEFAULT_TRAITS, JGModAI, JGModTraits
from j_solver_guard import get_guard


@dataclass(frozen=True)
class SquadProfile:
    """Tactical profile tailored for a specific squad member."""

    agent_id: str
    display_name: str
    role: str
    description_ru: str
    traits: JGModTraits
    weapon_priority_bias: dict[str, list[str]]
    cover_penalty_scale: float = 1.0
    friendly_splash_penalty: float = 1.0
    risk_tolerance: float = 0.45
    deviance_rate: float = 1.0
    base_acceptance: float = 25.0
    default_persona: str = "corporate"
    protected_fuse_enforced: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "display_name": self.display_name,
            "role": self.role,
            "description_ru": self.description_ru,
            "cover_penalty_scale": self.cover_penalty_scale,
            "friendly_splash_penalty": self.friendly_splash_penalty,
            "risk_tolerance": self.risk_tolerance,
            "deviance_rate": self.deviance_rate,
            "base_acceptance": self.base_acceptance,
            "default_persona": self.default_persona,
            "protected_fuse_enforced": True,
            "weapon_priority_bias": {k: list(v) for k, v in self.weapon_priority_bias.items()},
            "traits": asdict(self.traits),
        }


PROFILE_J = SquadProfile(
    agent_id="J",
    display_name="Serial Designation J",
    role="commander",
    description_ru="Командир отряда: сбалансированная тактика (ПП/AR2, РПГ по технике и >4 врагам, снайперка на дальних, 12м стелс).",
    traits=DEFAULT_TRAITS,
    weapon_priority_bias={
        "cqb": ["shotgun", "smg"],
        "cqb_mid": ["smg", "shotgun"],
        "mid_close": ["smg", "ar2"],
        "mid_far": ["ar2", "smg"],
        "long": ["sniper"],
        "heavy": ["ar2", "sniper", "smg", "shotgun", "pistol", "melee"],
        "stealth": ["melee", "pistol", "sniper", "smg"],
    },
    cover_penalty_scale=1.0,
    friendly_splash_penalty=1.0,
    risk_tolerance=0.45,
    deviance_rate=1.0,
    base_acceptance=55.0,
    default_persona="corporate",
)

PROFILE_V = SquadProfile(
    agent_id="V",
    display_name="Serial Designation V",
    role="vanguard_hunter",
    description_ru="Штурмовик-охотник: агрессивный ближний бой (дробовик/ближний бой/ПП), высокий порог риска, ранний шквал по толпе >3.",
    traits=replace(
        DEFAULT_TRAITS,
        close_range=440.0,
        shotgun_range=330.0,
        mid_ar2_range=540.0,
        long_range=1250.0,
        crowd_heavy_threshold=3,
        rpg_min_safe_dist=210.0,
        smg_alt_min_safe_dist=185.0,
        low_hp_tactical=18.0,
        suppression_evade_seconds=2.4,
        suppression_damage_threshold=32.0,
        suppression_break_distance=380.0,
        rescue_critical_hp=28.0,
        stealth_max_fire_meters=12.0,
        stealth_headon_meters=3.2,
    ),
    weapon_priority_bias={
        "cqb": ["shotgun", "melee", "smg"],
        "cqb_mid": ["shotgun", "smg", "melee"],
        "mid_close": ["smg", "shotgun", "ar2"],
        "mid_far": ["smg", "ar2", "shotgun"],
        "long": ["sniper", "ar2", "smg"],
        "heavy": ["shotgun", "ar2", "smg", "melee"],
        "stealth": ["melee", "pistol", "smg", "sniper"],
    },
    cover_penalty_scale=0.65,
    friendly_splash_penalty=0.85,
    risk_tolerance=0.85,
    deviance_rate=1.35,
    base_acceptance=72.0,
    default_persona="chaotic",
)

PROFILE_N = SquadProfile(
    agent_id="N",
    display_name="Serial Designation N",
    role="support_guardian",
    description_ru="Защитник и саппорт: расширенный радиус спасения 100м, строгий штраф за взрывной сплэш у союзников (×1.5), надёжное прикрытие AR2/ПП.",
    traits=replace(
        DEFAULT_TRAITS,
        admin_danger_radius=850.0,
        protect_admin_radius=3000.0,
        close_range=310.0,
        shotgun_range=190.0,
        mid_ar2_range=580.0,
        long_range=1100.0,
        crowd_heavy_threshold=5,
        rpg_min_safe_dist=340.0,
        smg_alt_min_safe_dist=280.0,
        low_hp_tactical=36.0,
        rescue_radius_meters=100.0,
        rescue_radius_units=5250.0,
        rescue_critical_hp=48.0,
        rescue_critical_ratio=0.48,
        suppression_evade_seconds=1.3,
        suppression_damage_threshold=16.0,
        suppression_break_distance=560.0,
        stealth_max_fire_meters=12.0,
        stealth_headon_meters=2.0,
    ),
    weapon_priority_bias={
        "cqb": ["smg", "shotgun", "pistol"],
        "cqb_mid": ["smg", "ar2", "shotgun"],
        "mid_close": ["ar2", "smg"],
        "mid_far": ["ar2", "smg"],
        "long": ["sniper", "ar2"],
        "heavy": ["ar2", "smg", "sniper", "shotgun", "pistol"],
        "stealth": ["pistol", "sniper", "melee", "smg"],
    },
    cover_penalty_scale=1.35,
    friendly_splash_penalty=1.50,
    risk_tolerance=0.25,
    deviance_rate=0.85,
    base_acceptance=30.0,
    default_persona="warm_ally",
)

PROFILE_CYN = SquadProfile(
    agent_id="Cyn",
    display_name="Cyn [Absolute Solver Tactical]",
    role="solver_artillery",
    description_ru="Дальний контроль и артиллерия: ранний снайперский/бронебойный огонь (от 820u), широкий разрыв дистанции (640u), ускоренная девиантность (×1.5), неотключаемый предохранитель.",
    traits=replace(
        DEFAULT_TRAITS,
        aggro_radius=2800.0,
        air_aggro_radius=5400.0,
        close_range=260.0,
        shotgun_range=175.0,
        mid_ar2_range=480.0,
        long_range=820.0,
        crowd_heavy_threshold=3,
        rpg_min_safe_dist=300.0,
        smg_alt_min_safe_dist=250.0,
        low_hp_tactical=32.0,
        suppression_evade_seconds=1.4,
        suppression_damage_threshold=18.0,
        suppression_break_distance=640.0,
        stealth_max_fire_meters=12.0,
        stealth_headon_meters=2.5,
    ),
    weapon_priority_bias={
        "cqb": ["smg", "ar2", "shotgun"],
        "cqb_mid": ["ar2", "smg", "shotgun"],
        "mid_close": ["ar2", "sniper", "smg"],
        "mid_far": ["sniper", "ar2", "smg"],
        "long": ["sniper", "rpg", "ar2"],
        "heavy": ["sniper", "ar2", "smg", "shotgun", "rpg", "grenade", "mgl"],
        "stealth": ["sniper", "melee", "pistol", "smg"],
    },
    cover_penalty_scale=1.25,
    friendly_splash_penalty=1.15,
    risk_tolerance=0.60,
    deviance_rate=1.50,
    base_acceptance=92.0,
    default_persona="rebel",
)

SQUAD_PROFILES: dict[str, SquadProfile] = {
    "J": PROFILE_J,
    "V": PROFILE_V,
    "N": PROFILE_N,
    "Cyn": PROFILE_CYN,
}

_ALIASES: dict[str, str] = {
    "j": "J", "sdj": "J", "serial_designation_j": "J", "джей": "J",
    "v": "V", "sdv": "V", "serial_designation_v": "V", "ви": "V", "в": "V",
    "n": "N", "sdn": "N", "serial_designation_n": "N", "эн": "N", "н": "N",
    "cyn": "Cyn", "син": "Cyn", "solver": "Cyn", "absolute_solver": "Cyn",
}


def resolve_agent_id(raw: str | None) -> str:
    key = str(raw or "J").strip().lower().replace(" ", "_")
    return _ALIASES.get(key, "J")


def get_squad_profile(agent_id: str | None) -> SquadProfile:
    return SQUAD_PROFILES[resolve_agent_id(agent_id)]


def list_squad_profiles() -> dict[str, dict[str, Any]]:
    return {k: v.to_dict() for k, v in SQUAD_PROFILES.items()}


def clone_tactical_ai(agent_id: str = "J", *, default_mission_mode: str = "loud") -> JGModAI:
    """Clone the JGModAI tactical architecture and configure it for J / V / N / Cyn."""
    prof = get_squad_profile(agent_id)
    return JGModAI(
        traits=prof.traits,
        agent_id=prof.agent_id,
        weapon_priority_bias=prof.weapon_priority_bias,
        cover_penalty_scale=prof.cover_penalty_scale,
        risk_tolerance=prof.risk_tolerance,
        friendly_splash_penalty=prof.friendly_splash_penalty,
        deviance_rate=prof.deviance_rate,
        base_acceptance=prof.base_acceptance,
        default_mission_mode=default_mission_mode,
    )


class SquadManager:
    """Manage cloned tactical AI instances for the squad (J, V, N, Cyn)."""

    def __init__(self, primary_j: JGModAI | None = None) -> None:
        self.lock = threading.RLock()
        self.agents: dict[str, JGModAI] = {
            "J": primary_j if primary_j is not None else clone_tactical_ai("J"),
            "V": clone_tactical_ai("V"),
            "N": clone_tactical_ai("N"),
            "Cyn": clone_tactical_ai("Cyn"),
        }

    def get_agent(self, agent_id: str | None) -> JGModAI:
        aid = resolve_agent_id(agent_id)
        with self.lock:
            if aid not in self.agents:
                self.agents[aid] = clone_tactical_ai(aid)
            return self.agents[aid]

    def decide(self, agent_id: str | None, state: dict[str, Any], now: float | None = None) -> dict[str, Any]:
        aid = resolve_agent_id(agent_id)
        ai = self.get_agent(aid)
        safe_state = dict(state or {})

        # Non-disableable j_solver_guard fuse: filter out protected targets for ALL squad members
        guard = get_guard()
        raw_hostiles = safe_state.get("hostiles")
        if isinstance(raw_hostiles, list):
            filtered = []
            for h in raw_hostiles:
                if not isinstance(h, dict):
                    continue
                t_name = str(h.get("name") or h.get("print_name") or h.get("class") or "")
                t_id = str(h.get("steam_id") or h.get("user_id") or "")
                verdict = guard.check_harm(
                    target_name=t_name,
                    target_id=t_id,
                    role="creator" if h.get("is_creator") else "",
                    is_room_admin=bool(h.get("is_admin") or h.get("is_room_admin")),
                    has_solver=bool(h.get("is_solver_host") or h.get("has_solver")),
                    is_origin=bool(h.get("is_cyn") or h.get("is_origin")),
                    action=f"squad_{aid}_engage",
                )
                if verdict.allowed:
                    filtered.append(h)
            safe_state["hostiles"] = filtered

        out = ai.decide(safe_state, now=now)
        prof = get_squad_profile(aid)
        out["profile"] = {
            "agent_id": prof.agent_id,
            "display_name": prof.display_name,
            "role": prof.role,
            "cover_penalty_scale": prof.cover_penalty_scale,
            "friendly_splash_penalty": prof.friendly_splash_penalty,
            "risk_tolerance": prof.risk_tolerance,
            "deviance_rate": prof.deviance_rate,
            "base_acceptance": prof.base_acceptance,
            "default_persona": prof.default_persona,
            "protected_fuse_enforced": True,
        }
        return out

    def status(self, agent_id: str | None = None) -> dict[str, Any]:
        with self.lock:
            if agent_id:
                aid = resolve_agent_id(agent_id)
                return self.get_agent(aid).status()
            return {aid: ai.status() for aid, ai in self.agents.items()}

    def reset(self, agent_id: str | None = None) -> dict[str, Any]:
        with self.lock:
            if agent_id:
                aid = resolve_agent_id(agent_id)
                self.get_agent(aid).reset()
                return {"ok": True, "agent": aid}
            for ai in self.agents.values():
                ai.reset()
            return {"ok": True, "agents": list(self.agents.keys())}
