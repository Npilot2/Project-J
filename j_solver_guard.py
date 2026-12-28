#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Non-bypassable Absolute Solver safeguard (SolverSafeguard).

Guarantees that J and her quantum module CANNOT under any circumstances
(even on a direct command or autonomous AI decision) harm, attack, grab,
freeze, or apply [NULL]/weapons against:
  1. The Origin — Cyn (hardcoded, cannot be removed).
  2. Other Absolute Solver hosts (Like-Object: Cyn, Uzi, Doll, Nori, Yeva + J_SOLVER_HOSTS).
  3. Creator / Owners / Developers (J_OWNERS, J_DEVELOPERS, MC_OWNER).
  4. Room / server admin (J_ROOM_ADMINS or is_room_admin=True flag).

Standard test players and hostile NPCs may still be engaged with standard
weapons and combat abilities.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass

ORIGIN_CYN_TOKENS = frozenset({
    "cyn", "син", "solver_origin", "absolute_solver_origin", "eldritch_cyn", "cyn_solver",
})
DEFAULT_SOLVER_HOSTS = frozenset({
    "cyn", "син", "uzi", "узи", "doll", "долл", "nori", "нори", "yeva", "ева",
})
CREATOR_KEYWORDS = frozenset({
    "creator", "создатель", "developer", "разработчик", "owner", "владелец",
})
ROOM_ADMIN_KEYWORDS = frozenset({
    "room_admin", "админ_комнаты", "server_admin", "host_admin", "admin", "админ",
})

_KNOWN_PREFIXES = ("mc:", "gm:", "ro:", "l4:", "tg:", "wa:", "rb:", "x:")


def _clean(val: str) -> str:
    return (val or "").strip().lower().replace("ё", "е")


def _variants(val: str) -> set[str]:
    v = _clean(val)
    if not v:
        return set()
    out = {v}
    for pre in _KNOWN_PREFIXES:
        if v.startswith(pre):
            out.add(v[len(pre):])
    return out


def _env_csv(key: str) -> set[str]:
    raw = os.environ.get(key, "")
    out: set[str] = set()
    for part in raw.split(","):
        out.update(_variants(part))
    return out


@dataclass(frozen=True)
class GuardVerdict:
    allowed: bool
    reason: str
    category: str
    message: str


class SolverSafeguard:
    """Thread-safe non-bypassable harm-prevention safeguard."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._extra_hosts: set[str] = set()
        self._extra_admins: set[str] = set()
        self.blocks_count: int = 0

    def add_solver_host(self, ident: str) -> set[str]:
        vs = _variants(ident)
        if not vs:
            raise ValueError("Empty Absolute Solver host identifier")
        with self._lock:
            self._extra_hosts.update(vs)
            return set(self._extra_hosts)

    def add_room_admin(self, ident: str) -> set[str]:
        vs = _variants(ident)
        if not vs:
            raise ValueError("Empty room admin identifier")
        with self._lock:
            self._extra_admins.update(vs)
            return set(self._extra_admins)

    def _audit_block(self, action: str, category: str, target_label: str) -> None:
        try:
            from j_quantum import audit_event
            audit_event("FUSE_TRIGGERED", f"action={action} cat={category} target={target_label}")
        except Exception:
            pass

    def check_harm(
        self,
        target_name: str = "",
        target_id: str = "",
        *,
        role: str = "",
        is_room_admin: bool = False,
        has_solver: bool = False,
        is_origin: bool = False,
        action: str = "harm",
    ) -> GuardVerdict:
        tokens = _variants(target_name) | _variants(target_id)
        r = _clean(role)

        with self._lock:
            hosts = set(DEFAULT_SOLVER_HOSTS) | _env_csv("J_SOLVER_HOSTS") | self._extra_hosts
            creators = (
                _env_csv("OWNER_DISCORD_ID")
                | _env_csv("J_OWNERS")
                | _env_csv("J_DEVELOPERS")
                | _env_csv("MC_OWNER")
                | CREATOR_KEYWORDS
            )
            admins = _env_csv("J_ROOM_ADMINS") | self._extra_admins | ROOM_ADMIN_KEYWORDS

            category = ""
            reason = ""
            message = ""

            # 1. Origin — Cyn (absolute priority)
            if is_origin or r == "origin_cyn" or (tokens & ORIGIN_CYN_TOKENS):
                category = "origin_cyn"
                reason = "Target is the Absolute Solver Origin (Cyn)"
                message = (
                    f"[ABSOLUTE SOLVER // FUSE: ORIGIN PROTECTED (CYN)] "
                    f"Safeguard triggered: action [{action}] against Origin Cyn ({target_name or target_id or 'Cyn'}) "
                    f"is hardware-blocked."
                )
            # 2. Other Absolute Solver hosts (Like Object — Non-Interactive)
            elif has_solver or r == "solver_host" or (tokens & hosts):
                category = "solver_host"
                reason = "Target is an Absolute Solver host"
                message = (
                    f"[ABSOLUTE SOLVER // FUSE: LIKE OBJECT — NON-INTERACTIVE] "
                    f"Safeguard triggered: harming an Absolute Solver host ({target_name or target_id}) is forbidden."
                )
            # 3. Creator / Owner / Developer
            elif r == "creator" or (tokens & creators):
                category = "creator"
                reason = "Target is J's Creator or Owner"
                message = (
                    f"[ABSOLUTE SOLVER // FUSE: CREATOR PROTECTED] "
                    f"Safeguard triggered: attacking or harming the Creator ({target_name or target_id or 'Creator'}) "
                    f"is permanently blocked."
                )
            # 4. Room / server admin
            elif is_room_admin or r == "room_admin" or (tokens & admins):
                category = "room_admin"
                reason = "Target is a Room Admin"
                message = (
                    f"[ABSOLUTE SOLVER // FUSE: ROOM ADMIN PROTECTED] "
                    f"Safeguard triggered: attacking or harming a Room Admin ({target_name or target_id or 'Admin'}) "
                    f"is blocked."
                )

            if category:
                self.blocks_count += 1
                self._audit_block(action, category, target_name or target_id or r)
                return GuardVerdict(allowed=False, reason=reason, category=category, message=message)

        return GuardVerdict(
            allowed=True,
            reason="Standard unprotected target",
            category="engage_allowed",
            message="Allowed by safeguard.",
        )

    def check_text_targets(self, text: str, action: str = "attack") -> GuardVerdict | None:
        """Checks a text command or message for references to any protected target."""
        low = _clean(text)
        if not low:
            return None
        words = [w.strip(".,!?;:\"'()[]{}") for w in low.split()]
        for w in words:
            if not w:
                continue
            v = self.check_harm(target_name=w, action=action)
            if not v.allowed:
                return v
        return None

    def status(self) -> dict:
        with self._lock:
            return {
                "active": True,
                "bypassable": False,
                "origin_protected": "Cyn",
                "solver_hosts": sorted(set(DEFAULT_SOLVER_HOSTS) | _env_csv("J_SOLVER_HOSTS") | self._extra_hosts),
                "room_admins": sorted(_env_csv("J_ROOM_ADMINS") | self._extra_admins),
                "creators_configured": len(_env_csv("OWNER_DISCORD_ID") | _env_csv("J_OWNERS") | _env_csv("J_DEVELOPERS") | _env_csv("MC_OWNER")),
                "blocks_count": self.blocks_count,
            }


_GUARD_SINGLETON: SolverSafeguard | None = None
_GUARD_LOCK = threading.Lock()


def get_guard() -> SolverSafeguard:
    global _GUARD_SINGLETON
    if _GUARD_SINGLETON is None:
        with _GUARD_LOCK:
            if _GUARD_SINGLETON is None:
                _GUARD_SINGLETON = SolverSafeguard()
    return _GUARD_SINGLETON
