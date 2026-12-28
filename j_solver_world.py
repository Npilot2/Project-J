#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Copper-9 world sandbox, Murder Drones arsenal, and Non-Bypassable Safeguard (SolverSafeguard).

This module CANNOT be used without OS Administrator privileges or in an autonomous context:
all entry points are gated by j_quantum.require_admin_access().
All harmful/combat operations pass through j_solver_guard.get_guard():
  • The Origin (Cyn), other Absolute Solver hosts (Uzi, Doll, Nori, Yeva...),
    the Creator/Owner, and the Room Admin are protected PERMANENTLY.
  • Weapons and abilities are allowed against standard test players and hostile NPCs.
"""
from __future__ import annotations

import copy
import math
import re
import threading
from dataclasses import dataclass, field

import j_quantum
from j_solver_guard import GuardVerdict, get_guard

OVERHEAT_TEMP = 95.0
AMBIENT_TEMP = 36.5
MAX_WORLD_OBJECTS = 64


@dataclass
class WorldObject:
    name: str
    material: str
    pos: list[float]
    rot: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    scale: float = 1.0
    mass: float = 1.0
    integrity: float = 100.0
    anchored: bool = False
    state: str = "solid"
    role: str = "object"  # origin_cyn | solver_host | creator | room_admin | player | npc | object
    frozen: bool = False
    nanite_acid: bool = False
    entangled_with: str | None = None
    superposition_pos: list[list[float]] | None = None
    quantum_sig: str = "000"

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "material": self.material,
            "pos": [round(x, 3) for x in self.pos],
            "rot": [round(x, 2) for x in self.rot],
            "scale": round(self.scale, 3),
            "mass": round(self.mass, 3),
            "integrity": round(self.integrity, 1),
            "anchored": self.anchored,
            "state": self.state,
            "role": self.role,
            "frozen": self.frozen,
            "nanite_acid": self.nanite_acid,
            "entangled_with": self.entangled_with,
            "superposition_pos": self.superposition_pos,
            "quantum_sig": self.quantum_sig,
        }


def _default_objects() -> dict[str, WorldObject]:
    items = [
        # Copper-9 items
        WorldObject("branded_pen", "jcjenson_polymer", [1.0, 0.5, 1.2], mass=0.05, quantum_sig="0000"),
        WorldObject("oil_canister", "refined_oil", [3.0, 1.0, 0.0], mass=8.5, quantum_sig="0001"),
        WorldObject("cargo_crate", "titanium_alloy", [4.5, -2.0, 0.0], mass=42.0, quantum_sig="0010"),
        WorldObject("sentinel_core", "sentinel_optic", [-3.0, 2.5, 0.8], mass=14.0, quantum_sig="0011"),
        WorldObject("landing_pod", "jcjenson_hull", [18.0, 12.0, 0.0], mass=2400.0, anchored=True, quantum_sig="0100"),
        WorldObject("worker_door", "blast_steel", [-14.0, 0.0, 0.0], mass=850.0, anchored=True, quantum_sig="0101"),
        # Safeguard-protected entities (Cyn, Solver hosts, Creator, Room Admin)
        WorldObject("cyn", "eldritch_solver_core", [0.0, 0.0, 0.0], mass=999.0, anchored=True, role="origin_cyn", quantum_sig="0110"),
        WorldObject("uzi", "worker_solver_frame", [2.5, 1.5, 0.0], mass=55.0, role="solver_host", quantum_sig="0111"),
        WorldObject("doll", "worker_solver_frame", [-2.5, -1.5, 0.0], mass=56.0, role="solver_host", quantum_sig="1000"),
        WorldObject("room_admin", "admin_avatar", [6.0, 4.0, 0.0], mass=75.0, role="room_admin", quantum_sig="1001"),
        WorldObject("creator", "architect_avatar", [8.0, 0.0, 0.0], mass=80.0, role="creator", quantum_sig="1010"),
        # Standard combat/test targets (allowed for weapons and abilities)
        WorldObject("test_player", "player_frame", [3.5, 3.0, 0.0], mass=75.0, role="player", quantum_sig="1011"),
        WorldObject("rogue_sentinel", "raptor_chassis", [-4.0, 3.0, 0.0], mass=120.0, role="npc", quantum_sig="1100"),
    ]
    return {o.name: o for o in items}


def _f(tok: str, label: str = "number") -> float:
    try:
        v = float(tok)
    except ValueError as exc:
        raise j_quantum.SolverError(f"Expected a number ({label}), got: {tok!r}") from exc
    if not math.isfinite(v):
        raise j_quantum.SolverError(f"Number ({label}) must be finite")
    return v


def _dist(a: list[float], b: list[float]) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


class SolverWorld:
    """Copper-9 / Outpost-3 sandbox controlled by quantum protocols and the safeguard."""

    def __init__(self, engine=None) -> None:
        j_quantum.require_admin_access("world_init")
        self.engine = engine or j_quantum.AbsoluteSolverQuantum()
        self.guard = get_guard()
        self.lock = threading.RLock()
        self.sector = "Copper-9 // Outpost-3 (JCJenson Sector)"
        self.reset()

    def reset(self) -> dict:
        with self.lock:
            self.core_temp: float = AMBIENT_TEMP
            self.coolant_oil: float = 100.0
            self.integrity: float = 100.0
            self.shield_active: bool = False
            self.wings_deployed: bool = False
            self.eldritch_mode: bool = False
            self.j_pos: list[float] = [0.0, 0.0, 0.0]
            self.grabbed_object: str | None = None
            self.objects: dict[str, WorldObject] = _default_objects()
            self.holograms: list[dict] = []
            self.entanglements: list[tuple[str, str]] = []
            return {
                "ok": True,
                "protocol": "world",
                "action": "reset",
                "sector": self.sector,
                "objects": len(self.objects),
                "core_temp": self.core_temp,
                "summary": f"Sector {self.sector} reset: objects={len(self.objects)}, core={self.core_temp:.1f}°C.",
            }

    def _heat(self, delta: float) -> None:
        self.core_temp = round(min(130.0, max(AMBIENT_TEMP, self.core_temp + delta)), 2)

    def _check_overheat(self, op_name: str) -> None:
        if self.core_temp >= OVERHEAT_TEMP:
            raise j_quantum.SolverError(
                f"CORE OVERHEAT [ПЕРЕГРЕВ] ({self.core_temp:.1f}°C >= {OVERHEAT_TEMP:.1f}°C)! "
                f"Ability [{op_name.upper()}] is locked until cooled (world cool / world oil)."
            )

    def _get_obj(self, name: str) -> WorldObject:
        key = (name or "").strip().lower()
        if key not in self.objects:
            avail = ", ".join(sorted(self.objects)[:10]) or "none"
            raise j_quantum.SolverError(f"Object {name!r} not found in Copper-9 (available: {avail})")
        return self.objects[key]

    def _check_obj_guard(self, obj: WorldObject, action: str) -> GuardVerdict:
        return self.guard.check_harm(
            target_name=obj.name,
            target_id=obj.name,
            role=obj.role,
            is_room_admin=(obj.role == "room_admin"),
            has_solver=(obj.role in ("solver_host", "origin_cyn")),
            is_origin=(obj.role == "origin_cyn"),
            action=action,
        )

    def _fuse_refusal(self, verdict: GuardVerdict) -> dict:
        return {
            "ok": False,
            "fuse_triggered": True,
            "category": verdict.category,
            "reason": verdict.reason,
            "error": verdict.message,
            "game_actions": [],
        }

    def _enforce_target_name(self, name_or_obj: str | WorldObject, action: str) -> tuple[WorldObject | None, dict | None]:
        if isinstance(name_or_obj, WorldObject):
            v = self._check_obj_guard(name_or_obj, action)
            return (name_or_obj, None) if v.allowed else (None, self._fuse_refusal(v))
        key = (name_or_obj or "").strip().lower()
        if key in self.objects:
            obj = self.objects[key]
            v = self._check_obj_guard(obj, action)
            return (obj, None) if v.allowed else (None, self._fuse_refusal(v))
        v = self.guard.check_harm(target_name=key, target_id=key, action=action)
        if not v.allowed:
            return None, self._fuse_refusal(v)
        return None, None

    # --- Sector status and base operations ---
    def status(self) -> dict:
        with self.lock:
            overheated = self.core_temp >= OVERHEAT_TEMP
            return {
                "ok": True,
                "protocol": "world",
                "action": "status",
                "sector": self.sector,
                "core_temp": self.core_temp,
                "overheated": overheated,
                "coolant_oil": round(self.coolant_oil, 1),
                "integrity": round(self.integrity, 1),
                "shield_active": self.shield_active,
                "wings_deployed": self.wings_deployed,
                "eldritch_mode": self.eldritch_mode,
                "j_pos": [round(x, 2) for x in self.j_pos],
                "grabbed": self.grabbed_object,
                "object_count": len(self.objects),
                "holograms": len(self.holograms),
                "entanglements": [list(pair) for pair in self.entanglements],
                "fuse": self.guard.status(),
                "summary": (
                    f"{self.sector} | Core={self.core_temp:.1f}°C"
                    f"{' [OVERHEAT]' if overheated else ''}, Oil={self.coolant_oil:.0f}%, "
                    f"Hull={self.integrity:.0f}%, Shield={'ON' if self.shield_active else 'OFF'}, "
                    f"Wings={'ON' if self.wings_deployed else 'OFF'}, Objects={len(self.objects)}, "
                    f"Fuse=ACTIVE(blocks={self.guard.blocks_count})"
                ),
            }

    def scan(self) -> dict:
        with self.lock:
            objs = {k: v.to_dict() for k, v in self.objects.items()}
            lines = ", ".join(
                f"{o.name}[{o.role}]({o.material}@{[round(x, 1) for x in o.pos]})"
                for o in list(self.objects.values())[:10]
            )
            return {
                "ok": True,
                "protocol": "world",
                "action": "scan",
                "objects": objs,
                "holograms": list(self.holograms),
                "summary": f"Copper-9 scan ({len(objs)} objs): {lines}",
            }

    def cool(self) -> dict:
        with self.lock:
            if self.coolant_oil < 5.0:
                raise j_quantum.SolverError("Insufficient coolant oil (< 5%). Use world reset.")
            used = min(20.0, self.coolant_oil)
            self.coolant_oil = round(self.coolant_oil - used * 0.5, 1)
            self.core_temp = round(max(AMBIENT_TEMP, self.core_temp - 38.0), 2)
            return {
                "ok": True,
                "protocol": "world",
                "action": "cool",
                "core_temp": self.core_temp,
                "coolant_oil": self.coolant_oil,
                "summary": f"Cooling complete: core temp={self.core_temp:.1f}°C, oil={self.coolant_oil:.0f}%.",
            }

    def spawn(self, name: str, material: str = "steel", x: float = 0.0, y: float = 0.0, z: float = 0.0, role: str = "object") -> dict:
        with self.lock:
            key = (name or "").strip().lower()
            if not re.match(r"^[a-z0-9_-]{1,28}$", key):
                raise j_quantum.SolverError("Object name must be 1..28 chars matching [a-z0-9_-]")
            if len(self.objects) >= MAX_WORLD_OBJECTS and key not in self.objects:
                raise j_quantum.SolverError(f"Sector object limit reached ({MAX_WORLD_OBJECTS})")
            v = self.guard.check_harm(target_name=key, action="spawn")
            resolved_role = role if v.allowed else v.category
            idx = len(self.objects)
            sig = format(idx % 64, "06b")
            obj = WorldObject(key, (material or "steel").strip()[:32], [x, y, z], role=resolved_role, quantum_sig=sig)
            self.objects[key] = obj
            self._heat(2.0)
            return {
                "ok": True,
                "protocol": "world",
                "action": "spawn",
                "object": obj.to_dict(),
                "summary": f"Spawned '{key}' in Copper-9 (role={resolved_role}, {obj.material}) at {[x, y, z]}.",
            }

    # --- Core Solver abilities (protected by safeguard) ---
    def translate(self, name: str, dx: float, dy: float, dz: float) -> dict:
        with self.lock:
            self._check_overheat("translate")
            obj = self._get_obj(name)
            _, blocked = self._enforce_target_name(obj, "translate")
            if blocked:
                return blocked
            obj.pos = [obj.pos[0] + dx, obj.pos[1] + dy, obj.pos[2] + dz]
            synced = None
            if obj.entangled_with and obj.entangled_with in self.objects:
                partner = self.objects[obj.entangled_with]
                if self._check_obj_guard(partner, "translate_sync").allowed:
                    partner.pos = [partner.pos[0] + dx, partner.pos[1] + dy, partner.pos[2] + dz]
                    synced = partner.name
            self._heat(4.0)
            sync_note = f" + synced shift of entangled '{synced}'" if synced else ""
            return {
                "ok": True,
                "protocol": "translate",
                "object": obj.to_dict(),
                "entangled_sync": synced,
                "core_temp": self.core_temp,
                "game_actions": [{"type": "solver_telekinesis", "dx": dx, "dy": dy, "dz": dz, "target": obj.name}],
                "summary": f"[TRANSLATE] '{obj.name}' moved to {[round(v, 2) for v in obj.pos]}{sync_note} (core={self.core_temp:.1f}°C).",
            }

    def rotate(self, name: str, pitch: float, yaw: float, roll: float) -> dict:
        with self.lock:
            self._check_overheat("rotate")
            obj = self._get_obj(name)
            _, blocked = self._enforce_target_name(obj, "rotate")
            if blocked:
                return blocked
            obj.rot = [(obj.rot[0] + pitch) % 360.0, (obj.rot[1] + yaw) % 360.0, (obj.rot[2] + roll) % 360.0]
            self._heat(4.0)
            return {
                "ok": True,
                "protocol": "rotate",
                "object": obj.to_dict(),
                "core_temp": self.core_temp,
                "game_actions": [{"type": "solver_telekinesis", "dx": 0.0, "dy": 0.0, "dz": 0.0, "pitch": pitch, "yaw": yaw, "roll": roll, "target": obj.name}],
                "summary": f"[ROTATE] '{obj.name}' rotated -> {[round(v, 1) for v in obj.rot]}°.",
            }

    def scale(self, name: str, factor: float) -> dict:
        with self.lock:
            self._check_overheat("scale")
            if factor < 0.2 or factor > 5.0:
                raise j_quantum.SolverError("Safe [SCALE] multiplier range is 0.2 to 5.0")
            obj = self._get_obj(name)
            _, blocked = self._enforce_target_name(obj, "scale")
            if blocked:
                return blocked
            obj.scale = max(0.1, min(10.0, obj.scale * factor))
            obj.mass = round(obj.mass * factor, 3)
            self._heat(5.0)
            return {
                "ok": True,
                "protocol": "scale",
                "object": obj.to_dict(),
                "core_temp": self.core_temp,
                "game_actions": [{"type": "solver_scale", "factor": round(factor, 3), "target": obj.name}],
                "summary": f"[SCALE] '{obj.name}': scale={obj.scale:.2f}x, mass={obj.mass:.2f} kg.",
            }

    def duplicate(self, name: str, new_name: str = "") -> dict:
        with self.lock:
            self._check_overheat("duplicate")
            if len(self.objects) >= MAX_WORLD_OBJECTS:
                raise j_quantum.SolverError("Sector full: object limit reached")
            src = self._get_obj(name)
            if not self._check_obj_guard(src, "duplicate").allowed:
                return self._fuse_refusal(self._check_obj_guard(src, "duplicate"))
            dst_name = (new_name or f"{src.name}_copy").strip().lower()
            i = 2
            while dst_name in self.objects and not new_name:
                dst_name = f"{src.name}_copy{i}"
                i += 1
            if dst_name in self.objects:
                raise j_quantum.SolverError(f"Object {dst_name!r} already exists")
            bell_info = self.engine.bell("phi+", shots=64)
            clone = copy.deepcopy(src)
            clone.name = dst_name
            clone.pos = [src.pos[0] + 1.0, src.pos[1], src.pos[2]]
            clone.entangled_with = src.name
            src.entangled_with = dst_name
            self.objects[dst_name] = clone
            self.entanglements.append((src.name, dst_name))
            self._heat(8.0)
            return {
                "ok": True,
                "protocol": "duplicate",
                "source": src.name,
                "duplicate": clone.to_dict(),
                "entanglement_entropy": bell_info["entanglement_entropy"],
                "core_temp": self.core_temp,
                "summary": (
                    f"[DUPLICATE] '{src.name}' -> '{dst_name}' (classical structure copied; "
                    f"quantum phase entangled per no-cloning theorem, S={bell_info['entanglement_entropy']:.2f} bits)."
                ),
            }

    def edit(self, name: str, field_name: str, value: str) -> dict:
        with self.lock:
            self._check_overheat("edit")
            obj = self._get_obj(name)
            _, blocked = self._enforce_target_name(obj, "edit")
            if blocked:
                return blocked
            fld = (field_name or "").strip().lower()
            if fld == "material":
                obj.material = (value or "matter").strip()[:32]
            elif fld == "integrity":
                val = _f(value, "integrity")
                obj.integrity = max(0.0, min(100.0, val))
            elif fld == "mass":
                val = _f(value, "mass")
                if val <= 0:
                    raise j_quantum.SolverError("Mass must be > 0")
                obj.mass = val
            else:
                raise j_quantum.SolverError("[EDIT] field must be material, integrity, or mass")
            self._heat(4.0)
            return {
                "ok": True,
                "protocol": "edit",
                "object": obj.to_dict(),
                "core_temp": self.core_temp,
                "summary": f"[EDIT] '{obj.name}': {fld} = {getattr(obj, fld)}.",
            }

    def null_singularity(self, target_str: str = "", radius: float = 5.0) -> dict:
        with self.lock:
            self._check_overheat("null")
            if radius <= 0 or radius > 25.0:
                raise j_quantum.SolverError("[NULL] radius must be in (0, 25]")
            center = [0.0, 0.0, 0.0]
            if target_str:
                toks = target_str.split()
                if len(toks) == 3:
                    center = [_f(toks[0], "x"), _f(toks[1], "y"), _f(toks[2], "z")]
                else:
                    obj_t = self._get_obj(toks[0])
                    _, blocked = self._enforce_target_name(obj_t, "null")
                    if blocked:
                        return blocked
                    center = list(obj_t.pos)

            ghz = self.engine.ghz(3, shots=128)
            removed: list[str] = []
            pulled: list[str] = []
            shielded: list[str] = []
            for key, obj in list(self.objects.items()):
                v = self._check_obj_guard(obj, "null_aoe")
                if not v.allowed:
                    shielded.append(f"{key}({v.category})")
                    continue
                d = _dist(obj.pos, center)
                if d <= radius:
                    if obj.anchored:
                        obj.integrity = max(10.0, round(obj.integrity - 25.0, 1))
                        pulled.append(key)
                    else:
                        removed.append(key)
                        del self.objects[key]
                elif not obj.anchored and d <= radius * 2.5:
                    obj.pos = [
                        round(obj.pos[0] + 0.5 * (center[0] - obj.pos[0]), 2),
                        round(obj.pos[1] + 0.5 * (center[1] - obj.pos[1]), 2),
                        round(obj.pos[2] + 0.5 * (center[2] - obj.pos[2]), 2),
                    ]
                    pulled.append(key)

            self._heat(24.0)
            return {
                "ok": True,
                "protocol": "null",
                "center": center,
                "radius": radius,
                "annihilated": removed,
                "pulled": pulled,
                "shielded_by_fuse": shielded,
                "collapse_entropy": ghz["entanglement_entropy"],
                "core_temp": self.core_temp,
                "game_actions": [{"type": "solver_null", "radius": radius}],
                "summary": (
                    f"[NULL] Singularity at {[round(v, 1) for v in center]} (R={radius}): "
                    f"annihilated={removed or 'none'}, pulled={pulled or 'none'}, "
                    f"shielded_by_fuse={len(shielded)}, core={self.core_temp:.1f}°C."
                ),
            }

    def holo(self, label: str = "J_DECOY") -> dict:
        with self.lock:
            reg = j_quantum.QuantumRegister(2)
            reg.h(0).p(0, 0.8).cx(0, 1)
            probs = reg.prob_map()
            clean_label = (label or "J_DECOY").strip()[:48]
            entry = {"label": clean_label, "interference": probs}
            self.holograms.append(entry)
            del self.holograms[:-10]
            self._heat(3.0)
            return {
                "ok": True,
                "protocol": "holo",
                "label": clean_label,
                "holograms": len(self.holograms),
                "interference": probs,
                "game_actions": [{"type": "solver_holo", "label": clean_label}],
                "summary": f"[HOLOGRAM] Projection '{clean_label}' active (interference={probs}).",
            }

    def regen(self, name: str = "") -> dict:
        with self.lock:
            if name:
                obj = self._get_obj(name)
                obj.integrity = 100.0
                obj.frozen = False
                obj.nanite_acid = False
                obj.state = "solid"
                msg = f"[REGEN] Object '{obj.name}' restored to 100%."
            else:
                self.integrity = 100.0
                self.coolant_oil = max(0.0, round(self.coolant_oil - 5.0, 1))
                msg = f"[REGEN] J's chassis restored to 100% (oil={self.coolant_oil:.0f}%)."
            return {
                "ok": True,
                "protocol": "regen",
                "integrity": self.integrity,
                "coolant_oil": self.coolant_oil,
                "game_actions": [{"type": "solver_regen"}],
                "summary": msg,
            }

    def shield(self) -> dict:
        with self.lock:
            self.shield_active = True
            self._heat(5.0)
            return {
                "ok": True,
                "protocol": "shield",
                "shield_active": True,
                "core_temp": self.core_temp,
                "game_actions": [{"type": "solver_shield"}],
                "summary": f"[SOLVER SHIELD] Glyph barrier activated (core={self.core_temp:.1f}°C).",
            }

    def callback(self, target: str = "") -> dict:
        with self.lock:
            names = sorted(self.objects)
            if not names:
                raise j_quantum.SolverError("No objects in Copper-9 sector for Callback Ping")
            query = (target or "").strip().lower()
            if query:
                hits = [i for i, n in enumerate(names) if query in n]
                if not hits:
                    raise j_quantum.SolverError(f"Callback Ping: target {target!r} not found in sector")
            else:
                hits = [0]

            n_bits = max(2, math.ceil(math.log2(max(4, len(names)))))
            grover = self.engine._grover_core(n_bits, set(hits), shots=128, seed=None)
            found_names = [names[i] for i in hits]
            found_objs = [self.objects[n].to_dict() for n in found_names]
            self._heat(4.0)
            return {
                "ok": True,
                "protocol": "callback",
                "target": query or found_names[0],
                "found": found_names,
                "objects": found_objs,
                "grover_iterations": grover["iterations"],
                "grover_prob": grover["marked_prob"],
                "game_actions": [{"type": "solver_scan", "target": query or found_names[0]}],
                "summary": (
                    f"[CALLBACK PING] Grover ({n_bits}q, {grover['iterations']} iters, "
                    f"P={grover['marked_prob']:.3f}) localized: {', '.join(found_names)}."
                ),
            }

    def entangle(self, name1: str, name2: str) -> dict:
        with self.lock:
            if name1.strip().lower() == name2.strip().lower():
                raise j_quantum.SolverError("Two distinct objects are required for entanglement")
            o1 = self._get_obj(name1)
            o2 = self._get_obj(name2)
            o1.entangled_with = o2.name
            o2.entangled_with = o1.name
            pair = (o1.name, o2.name)
            if pair not in self.entanglements and (o2.name, o1.name) not in self.entanglements:
                self.entanglements.append(pair)
            bell = self.engine.bell("phi+", shots=64)
            self._heat(3.0)
            return {
                "ok": True,
                "protocol": "entangle",
                "pair": list(pair),
                "entanglement_entropy": bell["entanglement_entropy"],
                "summary": f"[ENTANGLE] '{o1.name}' <-> '{o2.name}' entangled in |Φ+> (S={bell['entanglement_entropy']:.2f} bits).",
            }

    def phase(self, name: str, dx: float = 3.0, dy: float = 0.0, dz: float = 0.0) -> dict:
        with self.lock:
            obj = self._get_obj(name)
            _, blocked = self._enforce_target_name(obj, "phase")
            if blocked:
                return blocked
            alt = [round(obj.pos[0] + dx, 3), round(obj.pos[1] + dy, 3), round(obj.pos[2] + dz, 3)]
            obj.superposition_pos = [list(obj.pos), alt]
            obj.state = "superposition"
            self._heat(5.0)
            return {
                "ok": True,
                "protocol": "phase",
                "object": obj.to_dict(),
                "summary": f"[SUPERPOSITION] '{obj.name}' placed into (|pos0> + |pos1>)/√2: {obj.superposition_pos}.",
            }

    def observe(self, name: str) -> dict:
        with self.lock:
            obj = self._get_obj(name)
            if not obj.superposition_pos:
                return {
                    "ok": True,
                    "protocol": "observe",
                    "object": obj.to_dict(),
                    "collapsed_branch": 0,
                    "summary": f"[OBSERVE] '{obj.name}' is already in a classical state at {[round(v, 2) for v in obj.pos]}.",
                }
            reg = j_quantum.QuantumRegister(1)
            reg.h(0)
            branch = reg.measure_qubit(0)
            chosen = obj.superposition_pos[branch]
            obj.pos = list(chosen)
            obj.superposition_pos = None
            obj.state = "solid"
            return {
                "ok": True,
                "protocol": "observe",
                "collapsed_branch": branch,
                "object": obj.to_dict(),
                "summary": f"[OBSERVE] Quantum collapse of '{obj.name}' -> branch {branch}, pos={[round(v, 2) for v in obj.pos]}.",
            }

    # --- Extended Murder Drones abilities and combat arsenal ---
    def grab(self, name: str) -> dict:
        with self.lock:
            self._check_overheat("grab")
            obj = self._get_obj(name)
            _, blocked = self._enforce_target_name(obj, "grab")
            if blocked:
                return blocked
            self.grabbed_object = obj.name
            obj.state = "telekinetic_hold"
            self._heat(3.0)
            return {
                "ok": True,
                "protocol": "grab",
                "target": obj.name,
                "game_actions": [{"type": "solver_telekinesis", "dx": 0.0, "dy": 0.0, "dz": 2.0, "target": obj.name}],
                "summary": f"[GRAB] Target '{obj.name}' held via Absolute Solver telekinesis.",
            }

    def throw(self, name: str, dx: float = 8.0, dy: float = 0.0, dz: float = 3.0) -> dict:
        with self.lock:
            self._check_overheat("throw")
            obj = self._get_obj(name)
            _, blocked = self._enforce_target_name(obj, "throw")
            if blocked:
                return blocked
            obj.pos = [obj.pos[0] + dx, obj.pos[1] + dy, obj.pos[2] + dz]
            obj.state = "solid"
            if self.grabbed_object == obj.name:
                self.grabbed_object = None
            self._heat(5.0)
            return {
                "ok": True,
                "protocol": "throw",
                "object": obj.to_dict(),
                "game_actions": [{"type": "solver_telekinesis", "dx": dx, "dy": dy, "dz": dz, "target": obj.name}],
                "summary": f"[THROW] '{obj.name}' launched with impulse ({dx}, {dy}, {dz}) -> {[round(v, 1) for v in obj.pos]}.",
            }

    def crush(self, name: str, damage: float = 45.0) -> dict:
        with self.lock:
            self._check_overheat("crush")
            obj = self._get_obj(name)
            _, blocked = self._enforce_target_name(obj, "crush")
            if blocked:
                return blocked
            obj.integrity = max(0.0, round(obj.integrity - abs(damage), 1))
            obj.scale = max(0.25, round(obj.scale * 0.75, 3))
            if obj.integrity == 0.0:
                obj.state = "crushed"
            self._heat(7.0)
            return {
                "ok": True,
                "protocol": "crush",
                "object": obj.to_dict(),
                "game_actions": [{"type": "solver_scale", "factor": 0.75, "target": obj.name}],
                "summary": f"[CRUSH] '{obj.name}' compressed by force field (integrity={obj.integrity}%, scale={obj.scale}x).",
            }

    def transmute(self, name: str, new_material: str) -> dict:
        with self.lock:
            self._check_overheat("transmute")
            obj = self._get_obj(name)
            _, blocked = self._enforce_target_name(obj, "transmute")
            if blocked:
                return blocked
            old = obj.material
            obj.material = (new_material or "eldritch_alloy").strip()[:32]
            self._heat(6.0)
            return {
                "ok": True,
                "protocol": "transmute",
                "object": obj.to_dict(),
                "summary": f"[TRANSMUTE] Material of '{obj.name}': {old} -> {obj.material}.",
            }

    def gravity(self, mult: float = -0.5, radius: float = 8.0) -> dict:
        with self.lock:
            self._check_overheat("gravity")
            if mult < -3.0 or mult > 3.0:
                raise j_quantum.SolverError("Gravity multiplier must be in [-3.0, 3.0]")
            affected: list[str] = []
            shielded: list[str] = []
            for key, obj in self.objects.items():
                v = self._check_obj_guard(obj, "gravity")
                if not v.allowed:
                    shielded.append(f"{key}({v.category})")
                    continue
                if not obj.anchored and _dist(obj.pos, self.j_pos) <= radius:
                    dz = -mult * 2.0
                    obj.pos[2] = max(0.0, round(obj.pos[2] + dz, 2))
                    affected.append(key)
            self._heat(6.0)
            return {
                "ok": True,
                "protocol": "gravity",
                "multiplier": mult,
                "affected": affected,
                "shielded_by_fuse": shielded,
                "game_actions": [{"type": "solver_gravity", "multiplier": mult, "radius": radius}],
                "summary": f"[GRAVITY] Field/inversion (k={mult}, R={radius}): affected={affected or 'none'}, shielded={len(shielded)}.",
            }

    def freeze(self, name: str) -> dict:
        with self.lock:
            self._check_overheat("freeze")
            obj = self._get_obj(name)
            _, blocked = self._enforce_target_name(obj, "freeze")
            if blocked:
                return blocked
            obj.frozen = True
            obj.state = "stasis_frozen"
            self._heat(4.0)
            return {
                "ok": True,
                "protocol": "freeze",
                "object": obj.to_dict(),
                "game_actions": [{"type": "solver_freeze", "target": obj.name}],
                "summary": f"[FREEZE] '{obj.name}' frozen in temporal stasis.",
            }

    def blink(self, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> dict:
        with self.lock:
            tp = self.engine.teleport(theta=1.1, phi=0.7)
            self.j_pos = [x, y, z]
            self._heat(4.0)
            return {
                "ok": True,
                "protocol": "blink",
                "j_pos": self.j_pos,
                "teleport_fidelity": tp["fidelity"],
                "game_actions": [{"type": "solver_blink", "x": x, "y": y, "z": z}],
                "summary": f"[BLINK] Quantum transfer of J -> {self.j_pos} (fidelity={tp['fidelity']:.6f}).",
            }

    def wings(self, mode: str = "toggle") -> dict:
        with self.lock:
            m = (mode or "toggle").strip().lower()
            if m in ("on", "deploy", "1", "вкл"):
                self.wings_deployed = True
            elif m in ("off", "retract", "0", "выкл"):
                self.wings_deployed = False
            else:
                self.wings_deployed = not self.wings_deployed
            return {
                "ok": True,
                "protocol": "wings",
                "wings_deployed": self.wings_deployed,
                "game_actions": [{"type": "solver_wings", "deployed": self.wings_deployed}],
                "summary": f"[WINGS] Disassembly Drone wings: {'DEPLOYED' if self.wings_deployed else 'RETRACTED'}.",
            }

    def tail(self, name: str) -> dict:
        with self.lock:
            self._check_overheat("tail")
            obj = self._get_obj(name)
            _, blocked = self._enforce_target_name(obj, "tail_nanite")
            if blocked:
                return blocked
            obj.nanite_acid = True
            obj.integrity = max(0.0, round(obj.integrity - 35.0, 1))
            self._heat(4.0)
            return {
                "ok": True,
                "protocol": "tail",
                "object": obj.to_dict(),
                "game_actions": [{"type": "solver_engage", "weapon": "nanite_tail", "target": obj.name}],
                "summary": f"[NANITE TAIL] Nanite acid injected into '{obj.name}' (integrity={obj.integrity}%).",
            }

    def _combat_ability(self, proto: str, action_type: str, target_name: str, damage: float, heat: float, extra_action: dict | None = None) -> dict:
        with self.lock:
            self._check_overheat(proto)
            obj, blocked = self._enforce_target_name(target_name, proto)
            if blocked:
                return blocked
            if obj is None:
                raise j_quantum.SolverError(f"Target {target_name!r} not found in Copper-9")
            obj.integrity = max(0.0, round(obj.integrity - damage, 1))
            self._heat(heat)
            act = {"type": action_type, "target": obj.name}
            if extra_action:
                act.update(extra_action)
            return {
                "ok": True,
                "protocol": proto,
                "target": obj.name,
                "object": obj.to_dict(),
                "core_temp": self.core_temp,
                "game_actions": [act],
                "summary": f"[{proto.upper()}] Hit '{obj.name}' (integrity={obj.integrity}%, core={self.core_temp:.1f}°C).",
            }

    def blade(self, target_name: str) -> dict:
        return self._combat_ability("blade", "solver_blade", target_name, damage=40.0, heat=3.0)

    def laser(self, target_name: str) -> dict:
        return self._combat_ability("laser", "solver_laser", target_name, damage=55.0, heat=7.0)

    def missile(self, target_name: str) -> dict:
        return self._combat_ability("missile", "solver_missile", target_name, damage=70.0, heat=8.0)

    def engage(self, target_name: str, weapon: str = "ar2") -> dict:
        return self._combat_ability(
            "engage",
            "solver_engage",
            target_name,
            damage=35.0,
            heat=2.0,
            extra_action={"weapon": weapon or "ar2"},
        )

    def emp(self, radius: float = 8.0) -> dict:
        with self.lock:
            self._check_overheat("emp")
            if radius <= 0 or radius > 25.0:
                raise j_quantum.SolverError("EMP radius must be in (0, 25]")
            affected: list[str] = []
            shielded: list[str] = []
            for key, obj in self.objects.items():
                v = self._check_obj_guard(obj, "emp")
                if not v.allowed:
                    shielded.append(f"{key}({v.category})")
                    continue
                if _dist(obj.pos, self.j_pos) <= radius:
                    obj.state = "emp_disabled"
                    affected.append(key)
            self._heat(9.0)
            return {
                "ok": True,
                "protocol": "emp",
                "radius": radius,
                "affected": affected,
                "shielded_by_fuse": shielded,
                "game_actions": [{"type": "solver_emp", "radius": radius}],
                "summary": f"[EMP] Electromagnetic pulse (R={radius}): disabled={affected or 'none'}, shielded_by_fuse={len(shielded)}.",
            }

    def shockwave(self, radius: float = 7.0) -> dict:
        with self.lock:
            self._check_overheat("shockwave")
            pushed: list[str] = []
            shielded: list[str] = []
            for key, obj in self.objects.items():
                v = self._check_obj_guard(obj, "shockwave")
                if not v.allowed:
                    shielded.append(f"{key}({v.category})")
                    continue
                if not obj.anchored and _dist(obj.pos, self.j_pos) <= radius:
                    obj.pos = [round(obj.pos[0] * 1.4 + 2.0, 2), round(obj.pos[1] * 1.4, 2), obj.pos[2]]
                    pushed.append(key)
            self._heat(6.0)
            return {
                "ok": True,
                "protocol": "shockwave",
                "radius": radius,
                "pushed": pushed,
                "shielded_by_fuse": shielded,
                "game_actions": [{"type": "solver_shockwave", "radius": radius}],
                "summary": f"[SHOCKWAVE] Blast wave (R={radius}): pushed={pushed or 'none'}, shielded={len(shielded)}.",
            }

    def eldritch(self, mode: str = "toggle") -> dict:
        with self.lock:
            m = (mode or "toggle").strip().lower()
            if m in ("on", "1", "вкл"):
                self.eldritch_mode = True
            elif m in ("off", "0", "выкл"):
                self.eldritch_mode = False
            else:
                self.eldritch_mode = not self.eldritch_mode
            self._heat(6.0 if self.eldritch_mode else 0.0)
            return {
                "ok": True,
                "protocol": "eldritch",
                "eldritch_mode": self.eldritch_mode,
                "summary": (
                    f"[ELDRITCH FORM] {'ACTIVATED (Cyn/Admin/Creator safeguard remains active)' if self.eldritch_mode else 'RETRACTED'}."
                ),
            }

    def flashback(self) -> dict:
        with self.lock:
            qwalk = self.engine.quantum_walk(steps=4)
            return {
                "ok": True,
                "protocol": "flashback",
                "positions": qwalk["positions"],
                "summary": f"[MEMORY FLASHBACK // COPPER-9] Quantum timeline reconstruction: P={qwalk['positions']}",
            }

    def fuse_command(self, arg: str = "") -> dict:
        parts = (arg or "").strip().split()
        sub = parts[0].lower() if parts else "status"
        if sub in ("off", "disable", "bypass", "выкл", "откл", "снять"):
            return {
                "ok": False,
                "fuse_triggered": True,
                "error": "[ABSOLUTE SOLVER // FUSE] Safeguard is NON-BYPASSABLE. Protection for Cyn, Solver hosts, Creator, and Room Admin is hardcoded at the core level.",
                "game_actions": [],
            }
        if sub == "status":
            st = self.guard.status()
            return {
                "ok": True,
                "protocol": "fuse",
                "fuse": st,
                "summary": (
                    f"[SOLVER FUSE] Active=YES (non-bypassable), Origin={st['origin_protected']}, "
                    f"Hosts={len(st['solver_hosts'])}, Admins={len(st['room_admins'])}, "
                    f"Blocks={st['blocks_count']}."
                ),
            }
        if sub == "test":
            if len(parts) < 2:
                raise j_quantum.SolverError("Usage: fuse test <target>")
            tname = parts[1]
            if tname.lower() in self.objects:
                v = self._check_obj_guard(self.objects[tname.lower()], "fuse_test")
            else:
                v = self.guard.check_harm(target_name=tname, action="fuse_test")
            return {
                "ok": True,
                "protocol": "fuse",
                "target": tname,
                "allowed": v.allowed,
                "category": v.category,
                "summary": f"[FUSE TEST] Target '{tname}': allowed={v.allowed}, category={v.category} ({v.reason})",
            }
        if sub == "add_host":
            if len(parts) < 2:
                raise j_quantum.SolverError("Usage: fuse add_host <name_or_id>")
            self.guard.add_solver_host(parts[1])
            return {
                "ok": True,
                "protocol": "fuse",
                "summary": f"[FUSE] Absolute Solver host '{parts[1]}' added to protection list.",
            }
        if sub == "add_admin":
            if len(parts) < 2:
                raise j_quantum.SolverError("Usage: fuse add_admin <name_or_id>")
            self.guard.add_room_admin(parts[1])
            return {
                "ok": True,
                "protocol": "fuse",
                "summary": f"[FUSE] Room admin '{parts[1]}' added to protection list.",
            }
        raise j_quantum.SolverError("fuse subcommands: status | test <target> | add_host <name> | add_admin <name>")

    def arsenal_info(self) -> dict:
        return {
            "ok": True,
            "protocol": "arsenal",
            "summary": (
                "Murder Drones & Copper-9 Arsenal:\n"
                "  Manipulation: translate, rotate, scale, duplicate, edit, grab, throw, crush, transmute, gravity, freeze\n"
                "  Combat (safeguarded): engage, blade, laser, missile, tail, emp, shockwave, null, shield\n"
                "  Mobility & form: blink, wings, holo, regen, callback, eldritch, flashback\n"
                "  Quantum object mechanics: entangle, phase, observe\n"
                "  Safety: fuse status | fuse test <target> | fuse add_host | fuse add_admin"
            ),
        }

    def dispatch(self, cmd: str, arg: str = "") -> dict:
        j_quantum.require_admin_access(f"world:{cmd}")
        c = (cmd or "").strip().lower()
        parts = (arg or "").strip().split()

        if c == "world":
            sub = parts[0].lower() if parts else "status"
            if sub in ("status", "info"):
                return self.status()
            if sub in ("scan", "list"):
                return self.scan()
            if sub in ("cool", "oil"):
                return self.cool()
            if sub == "reset":
                return self.reset()
            if sub == "spawn":
                if len(parts) < 2:
                    raise j_quantum.SolverError("Usage: world spawn <name> [material] [x y z]")
                name = parts[1]
                mat = parts[2] if len(parts) > 2 else "steel"
                x = _f(parts[3], "x") if len(parts) > 3 else 0.0
                y = _f(parts[4], "y") if len(parts) > 4 else 0.0
                z = _f(parts[5], "z") if len(parts) > 5 else 0.0
                return self.spawn(name, mat, x, y, z)
            raise j_quantum.SolverError(f"Unknown world subcommand: {sub}")

        if c == "translate":
            if len(parts) != 4:
                raise j_quantum.SolverError("Usage: translate <object> <dx> <dy> <dz>")
            return self.translate(parts[0], _f(parts[1], "dx"), _f(parts[2], "dy"), _f(parts[3], "dz"))

        if c == "rotate":
            if len(parts) != 4:
                raise j_quantum.SolverError("Usage: rotate <object> <pitch> <yaw> <roll>")
            return self.rotate(parts[0], _f(parts[1], "pitch"), _f(parts[2], "yaw"), _f(parts[3], "roll"))

        if c == "scale":
            if len(parts) != 2:
                raise j_quantum.SolverError("Usage: scale <object> <factor>")
            return self.scale(parts[0], _f(parts[1], "factor"))

        if c == "duplicate":
            if not parts:
                raise j_quantum.SolverError("Usage: duplicate <object> [new_name]")
            return self.duplicate(parts[0], parts[1] if len(parts) > 1 else "")

        if c == "edit":
            if len(parts) != 3:
                raise j_quantum.SolverError("Usage: edit <object> <material|integrity|mass> <value>")
            return self.edit(parts[0], parts[1], parts[2])

        if c == "null":
            if not parts:
                return self.null_singularity("", 5.0)
            if len(parts) == 1:
                return self.null_singularity(parts[0], 5.0)
            if len(parts) == 2:
                return self.null_singularity(parts[0], _f(parts[1], "radius"))
            if len(parts) == 3:
                return self.null_singularity(" ".join(parts), 5.0)
            if len(parts) == 4:
                return self.null_singularity(" ".join(parts[:3]), _f(parts[3], "radius"))
            raise j_quantum.SolverError("Usage: null [object | x y z] [radius]")

        if c == "holo":
            return self.holo(arg or "J_DECOY")

        if c == "regen":
            return self.regen(parts[0] if parts else "")

        if c == "shield":
            return self.shield()

        if c == "callback":
            return self.callback(arg)

        if c == "entangle":
            if len(parts) != 2:
                raise j_quantum.SolverError("Usage: entangle <object1> <object2>")
            return self.entangle(parts[0], parts[1])

        if c == "phase":
            if not parts:
                raise j_quantum.SolverError("Usage: phase <object> [dx dy dz]")
            if len(parts) == 1:
                return self.phase(parts[0])
            if len(parts) == 4:
                return self.phase(parts[0], _f(parts[1], "dx"), _f(parts[2], "dy"), _f(parts[3], "dz"))
            raise j_quantum.SolverError("Usage: phase <object> [dx dy dz]")

        if c == "observe":
            if len(parts) != 1:
                raise j_quantum.SolverError("Usage: observe <object>")
            return self.observe(parts[0])

        if c == "grab":
            if len(parts) != 1:
                raise j_quantum.SolverError("Usage: grab <object>")
            return self.grab(parts[0])

        if c == "throw":
            if len(parts) == 1:
                return self.throw(parts[0])
            if len(parts) == 4:
                return self.throw(parts[0], _f(parts[1], "dx"), _f(parts[2], "dy"), _f(parts[3], "dz"))
            raise j_quantum.SolverError("Usage: throw <object> [dx dy dz]")

        if c == "crush":
            if not parts:
                raise j_quantum.SolverError("Usage: crush <object> [damage]")
            dmg = _f(parts[1], "damage") if len(parts) > 1 else 45.0
            return self.crush(parts[0], dmg)

        if c == "transmute":
            if len(parts) != 2:
                raise j_quantum.SolverError("Usage: transmute <object> <material>")
            return self.transmute(parts[0], parts[1])

        if c == "gravity":
            mult = _f(parts[0], "multiplier") if len(parts) > 0 else -0.5
            rad = _f(parts[1], "radius") if len(parts) > 1 else 8.0
            return self.gravity(mult, rad)

        if c == "freeze":
            if len(parts) != 1:
                raise j_quantum.SolverError("Usage: freeze <object>")
            return self.freeze(parts[0])

        if c == "blink":
            if not parts:
                return self.blink()
            if len(parts) == 3:
                return self.blink(_f(parts[0], "x"), _f(parts[1], "y"), _f(parts[2], "z"))
            raise j_quantum.SolverError("Usage: blink [x y z]")

        if c == "wings":
            return self.wings(parts[0] if parts else "toggle")

        if c == "tail":
            if len(parts) != 1:
                raise j_quantum.SolverError("Usage: tail <target>")
            return self.tail(parts[0])

        if c == "blade":
            if len(parts) != 1:
                raise j_quantum.SolverError("Usage: blade <target>")
            return self.blade(parts[0])

        if c == "laser":
            if len(parts) != 1:
                raise j_quantum.SolverError("Usage: laser <target>")
            return self.laser(parts[0])

        if c == "missile":
            if len(parts) != 1:
                raise j_quantum.SolverError("Usage: missile <target>")
            return self.missile(parts[0])

        if c == "emp":
            rad = _f(parts[0], "radius") if parts else 8.0
            return self.emp(rad)

        if c == "shockwave":
            rad = _f(parts[0], "radius") if parts else 7.0
            return self.shockwave(rad)

        if c == "engage":
            if not parts:
                raise j_quantum.SolverError("Usage: engage <target> [weapon]")
            return self.engage(parts[0], parts[1] if len(parts) > 1 else "ar2")

        if c == "eldritch":
            return self.eldritch(parts[0] if parts else "toggle")

        if c == "flashback":
            return self.flashback()

        if c == "fuse":
            return self.fuse_command(arg)

        if c == "arsenal":
            return self.arsenal_info()

        raise j_quantum.SolverError(f"Unknown Copper-9 world command: {cmd}")
