#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Behavioral and tactical AI for J (Serial Designation J) in Minecraft.

Reimagined companion priority loop (inspired by priority-based survival tasks for threats,
explosions, water, weather, and hunger), rewritten specifically for Serial Designation J:
  1. General fear (darkness, combat, hiding, burrows, bunkers) is COMPLETELY DISABLED.
  2. ONLY two self-preservation instincts remain active:
     - hunger fear (critically low saturation -> eat immediately / hunt on land / request food);
     - death fear (critical health, lava, suffocation, fire, void -> survive and withdraw).
  3. On hostile mob encounters, COMBAT AGGRESSION activates instead of fear:
     equip armor/weapons and engage immediately (including defending the player).
  4. FULL SWIMMING BAN in water unless J has an active Water Breathing potion effect
     (water_breathing / effect ID 13). Water crossings without it are BOAT-ONLY.
  5. ZERO FEAR of rain, thunderstorms, or completed TNT explosions -- work and combat continue.
  6. TACTICAL RETREATS (without panic) during primed TNT fuse or hissing/swelling creepers:
     move outside the blast radius (avoiding water without Water Breathing) and resume afterward.
"""
from __future__ import annotations

import math
import random
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any

# Water Breathing effect IDs and names across Minecraft 1.8 - 1.21+
WATER_BREATHING_EFFECT_IDS: frozenset[int] = frozenset({13})
WATER_BREATHING_NAMES: frozenset[str] = frozenset({
    "water_breathing",
    "minecraft:water_breathing",
    "waterbreathing",
    "подводное дыхание",
})

HOSTILE_MOBS: frozenset[str] = frozenset({
    "zombie", "husk", "drowned", "zombie_villager",
    "skeleton", "stray", "bogged", "wither_skeleton",
    "spider", "cave_spider", "witch", "slime", "magma_cube",
    "pillager", "vindicator", "evoker", "ravager", "vex",
    "phantom", "blaze", "ghast", "piglin_brute", "hoglin", "zoglin",
    "guardian", "elder_guardian", "silverfish", "endermite", "breeze",
    "creeper", "warden", "wither", "ender_dragon",
})

# Neutral mobs that J attacks only if provoked against J or the player
NEUTRAL_IF_ANGRY: frozenset[str] = frozenset({
    "enderman", "zombified_piglin", "zombie_pigman", "piglin", "wolf",
    "iron_golem", "polar_bear", "bee", "llama", "panda", "goat", "spider", "cave_spider",
})

PASSIVE_FOOD_MOBS: frozenset[str] = frozenset({
    "cow", "pig", "sheep", "chicken", "rabbit", "mooshroom",
})

# State priorities (higher value = higher preemption priority)
PRIORITY_DEATH_FEAR = 100
PRIORITY_BLAST_RETREAT = 95
PRIORITY_WATER_PROTOCOL = 90
PRIORITY_HUNGER_FEAR = 80
PRIORITY_COMBAT_AGGRESSION = 70
PRIORITY_WEATHER_NOTE = 10
PRIORITY_RESUME = 5
PRIORITY_IDLE = 0


@dataclass(frozen=True)
class JTraits:
    """Personality traits and behavioral thresholds for J in Minecraft."""

    # Disabled fears
    fear_combat: bool = False
    fear_rain: bool = False
    fear_thunder: bool = False
    fear_explosion: bool = False
    fear_creeper: bool = False
    fear_darkness: bool = False

    # Preserved survival instincts
    fear_hunger: bool = True
    fear_death: bool = True

    # J's combat and water protocols
    combat_aggression: bool = True
    forbid_swimming_without_water_breathing: bool = True
    water_transport_boat_only: bool = True
    tactical_retreat_on_tnt_fuse: bool = True
    tactical_retreat_on_creeper_fuse: bool = True

    # Thresholds (Minecraft units: 20 HP = 10 hearts, 20 food = 10 drumsticks)
    critical_hp: float = 6.0
    critical_food: int = 6
    hungry_food: int = 12
    aggro_radius: float = 16.0
    defend_owner_radius: float = 20.0
    tnt_retreat_radius: float = 10.5
    tnt_safe_radius: float = 12.5
    creeper_retreat_radius: float = 9.0
    creeper_safe_radius: float = 10.5
    boat_board_radius: float = 12.0
    boat_emergency_radius: float = 5.0


DEFAULT_TRAITS = JTraits()


# J's autonomous tactical and survival lines (RU / EN)
TACTICAL_LINES: dict[str, dict[str, list[str]]] = {
    "death_fear": {
        "ru": [
            "Критическое повреждение корпуса ({hp}/20 HP)! Отхожу и восстанавливаюсь — умирать в мои планы не входит!",
            "Опасность гибели! Прочность критическая ({hp}/20 HP) — срочно выхожу из-под удара и чинюсь!",
            "Я не собираюсь здесь погибнуть! Здоровье {hp}/20 — экстренное отступление и лечение.",
        ],
        "en": [
            "Critical hull integrity ({hp}/20 HP)! Disengaging to survive—dying is not in my quarterly plan!",
            "Lethal danger ({hp}/20 HP)! Tactical survival withdrawal and emergency healing now!",
        ],
    },
    "death_fire": {
        "ru": [
            "Я горю! Риск гибели — немедленно сбиваю пламя без нарушения водного регламента!",
            "Возгорание корпуса! Погибать от огня я не намерена — срочно тушусь!",
        ],
        "en": [
            "I'm on fire! Lethal hazard—extinguishing immediately without breaking water protocol!",
        ],
    },
    "tnt_fuse_retreat": {
        "ru": [
            "Динамит активирован — фитиль горит. Выполняю тактическое отступление за радиус взрыва.",
            "Засекла активный TNT. Без паники: отхожу на безопасный периметр до детонации.",
            "Фитиль динамита запущен. Расчётный тактический отход на {dist} блоков.",
        ],
        "en": [
            "Primed TNT detected. Executing calm tactical retreat outside blast radius.",
            "Active TNT fuse—stepping back to safe perimeter ({dist} blocks), zero panic.",
        ],
    },
    "creeper_fuse_retreat": {
        "ru": [
            "Крипер пошёл на детонацию! Тактический отход из зоны поражения — потом продолжу зачистку.",
            "Крипер шипит и раздувается. Спокойно отхожу за радиус взрыва.",
            "Фиксирую подрыв крипера — тактическое отступление на {dist} блоков.",
        ],
        "en": [
            "Creeper swelling for detonation! Tactical retreat outside blast radius, then re-engaging.",
            "Creeper fuse active—clearing blast zone ({dist} blocks) cleanly.",
        ],
    },
    "explosion_calm": {
        "ru": [
            "Динамит рванул? Громко, но меня это не пугает. Продолжаю выполнение задачи.",
            "Взрыв зафиксирован. Угрозы нет, страха ноль — работаем дальше.",
        ],
        "en": [
            "Explosion logged. Loud, not scary—continuing operations.",
        ],
    },
    "water_forbidden": {
        "ru": [
            "Вода без Зелья подводного дыхания под полным запретом! Немедленно выбираюсь на сушу!",
            "Плавать без Подводного дыхания я не буду — выхожу на берег по регламенту!",
        ],
        "en": [
            "Swimming without Water Breathing is strictly forbidden! Getting back on dry land immediately!",
        ],
    },
    "water_boat_board": {
        "ru": [
            "Переправа через воду — строго на лодке. Сажусь в лодку.",
            "Без Зелья подводного дыхания вплавь не пойду: использую лодку.",
        ],
        "en": [
            "Water crossing is boat-only without Water Breathing. Boarding boat.",
        ],
    },
    "boat_crafted": {
        "ru": [
            "Скрафтила лодку для переправы: вплавь без Зелья подводного дыхания не полезу.",
        ],
        "en": [
            "Crafted a boat for water transit—no swimming without Water Breathing.",
        ],
    },
    "water_boat_need": {
        "ru": [
            "Впереди вода. Плавать без Зелья подводного дыхания запрещено — дай мне лодку, доски или зелье, иначе жду на берегу.",
            "Стоп у берега: без лодки или Зелья подводного дыхания я в воду не зайду.",
        ],
        "en": [
            "Water ahead. Swimming is forbidden without Water Breathing—give me a boat, planks, or a potion, otherwise I hold shore.",
        ],
    },
    "water_breathing_on": {
        "ru": [
            "Эффект Зелья подводного дыхания активен — ограничение на плавание временно снято.",
        ],
        "en": [
            "Water Breathing potion active—swimming restriction temporarily lifted.",
        ],
    },
    "water_breathing_off": {
        "ru": [
            "Эффект Зелья подводного дыхания закончился! Полный запрет на плавание снова в силе.",
        ],
        "en": [
            "Water Breathing expired! Full swimming ban is back in effect.",
        ],
    },
    "hunger_fear": {
        "ru": [
            "Критически низкая сытость ({food}/20)! Я рискую обессилеть и погибнуть от голода — срочно нужна еда!",
            "Уровень энергии падает из-за голода ({food}/20)! Срочно нужно поесть!",
        ],
        "en": [
            "Critical hunger ({food}/20)! Risking starvation—I need food immediately!",
        ],
    },
    "hunger_hunt": {
        "ru": [
            "Голод критический ({food}/20), припасов нет — выхожу на охоту по суше за провизией!",
        ],
        "en": [
            "Critical hunger ({food}/20) and no supplies—hunting land prey for food now!",
        ],
    },
    "hostile_aggro": {
        "ru": [
            "Обнаружен враждебный контакт: {target}. Страха нет — перехожу в агрессивную зачистку!",
            "Вижу цель ({target})! Оформляю принудительную утилизацию!",
            "Враг в периметре ({target}). Включаю боевой протокол JCJenson — атакую!",
        ],
        "en": [
            "Hostile contact spotted: {target}. Zero fear—engaging aggressively!",
            "Target acquired ({target}). Switching to JCJenson combat protocol!",
        ],
    },
    "rain_calm": {
        "ru": [
            "Пошёл дождь. Прятаться под крышу, как перепуганный кот, я не стану — продолжаю работу.",
        ],
        "en": [
            "Rain started. Unlike some frightened cat, I don't hide under roofs—continuing work.",
        ],
    },
    "thunder_calm": {
        "ru": [
            "Гроза и молнии? Для меня это не повод бояться. Остаюсь в строю.",
        ],
        "en": [
            "Thunderstorm? Doesn't faze me at all. Staying on duty.",
        ],
    },
    "tactical_resume": {
        "ru": [
            "Угроза взрыва миновала. Возвращаюсь к выполнению задачи.",
        ],
        "en": [
            "Blast threat cleared. Resuming operations.",
        ],
    },
}


def has_water_breathing(effects: Any) -> bool:
    """Return True if an active Water Breathing effect is present (by name or ID=13)."""
    if not effects:
        return False
    if isinstance(effects, dict):
        items = list(effects.keys()) + list(effects.values())
    elif isinstance(effects, (list, tuple, set)):
        items = list(effects)
    else:
        items = [effects]

    for item in items:
        if isinstance(item, bool):
            continue
        if isinstance(item, int):
            if item in WATER_BREATHING_EFFECT_IDS:
                return True
        elif isinstance(item, str):
            norm_s = item.strip().lower().replace(" ", "_")
            if norm_s in WATER_BREATHING_NAMES or norm_s == "13":
                return True
        elif isinstance(item, dict):
            eid = item.get("id")
            name = str(item.get("name") or item.get("effect") or "").strip().lower().replace(" ", "_")
            duration = item.get("duration", 1)
            try:
                if duration is not None and float(duration) <= 0:
                    continue
            except (TypeError, ValueError):
                pass
            if isinstance(eid, int) and eid in WATER_BREATHING_EFFECT_IDS:
                return True
            if name in WATER_BREATHING_NAMES:
                return True
    return False


def _pos_tuple(raw: Any) -> tuple[float, float, float]:
    if isinstance(raw, dict):
        return (
            float(raw.get("x", 0.0) or 0.0),
            float(raw.get("y", 64.0) or 64.0),
            float(raw.get("z", 0.0) or 0.0),
        )
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        return (float(raw[0]), float(raw[1]), float(raw[2]))
    return (0.0, 64.0, 0.0)


def _dist3(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def _dist2(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return math.hypot(a[0] - b[0], a[2] - b[2])


def _is_water_point(x: float, z: float, water_cells: list[tuple[float, float]]) -> bool:
    for wx, wz in water_cells:
        if math.hypot(x - wx, z - wz) <= 1.75:
            return True
    return False


def compute_retreat_target(
    me: tuple[float, float, float],
    threats: list[tuple[float, float, float]],
    safe_distance: float,
    *,
    avoid_water: bool = True,
    water_cells: list[tuple[float, float]] | None = None,
) -> dict[str, float]:
    """Compute a tactical retreat target away from all threats while avoiding water."""
    mx, my, mz = me
    if not threats:
        return {"x": round(mx + safe_distance, 2), "y": round(my, 2), "z": round(mz, 2)}

    # Weighted repulsion vector (closer threats carry higher weight)
    vx, vz = 0.0, 0.0
    for tx, _, tz in threats:
        dx, dz = mx - tx, mz - tz
        d = math.hypot(dx, dz)
        if d < 0.05:
            dx, dz, d = 1.0, 0.0, 1.0
        weight = 1.0 / max(0.5, d)
        vx += (dx / d) * weight
        vz += (dz / d) * weight

    mag = math.hypot(vx, vz)
    if mag < 1e-6:
        base_angle = 0.0
    else:
        base_angle = math.atan2(vz, vx)

    w_cells = water_cells or []
    best_cand: tuple[float, float, float] | None = None
    best_score = -1e18

    # Test the primary repulsion vector and lateral offsets to avoid stepping into water
    for deg in (0, 25, -25, 50, -50, 75, -75, 105, -105, 140, -140, 180):
        ang = base_angle + math.radians(deg)
        ux, uz = math.cos(ang), math.sin(ang)
        cx = mx + ux * safe_distance
        cz = mz + uz * safe_distance

        min_threat_d = min(math.hypot(cx - tx, cz - tz) for tx, _, tz in threats)
        hits_water = False
        if avoid_water and w_cells:
            for frac in (0.25, 0.5, 0.75, 1.0):
                px = mx + ux * safe_distance * frac
                pz = mz + uz * safe_distance * frac
                if _is_water_point(px, pz, w_cells):
                    hits_water = True
                    break

        score = min_threat_d - abs(deg) * 0.015 - (1000.0 if hits_water else 0.0)
        if score > best_score:
            best_score = score
            best_cand = (cx, my, cz)

    assert best_cand is not None
    return {"x": round(best_cand[0], 2), "y": round(best_cand[1], 2), "z": round(best_cand[2], 2)}


def _is_creeper_ignited(ent: dict) -> bool:
    name = str(ent.get("name") or "").strip().lower()
    if name != "creeper":
        return False
    if ent.get("ignited") or ent.get("swelling") or ent.get("exploding"):
        return True
    try:
        if int(ent.get("fuse_state", -1)) > 0:
            return True
    except (TypeError, ValueError):
        pass
    try:
        fuse = ent.get("fuse")
        if fuse is not None and 0 < float(fuse) < 30:
            return True
    except (TypeError, ValueError):
        pass
    return False


def _is_hostile_entity(ent: dict) -> bool:
    name = str(ent.get("name") or "").strip().lower()
    if not name:
        return False
    if name in HOSTILE_MOBS:
        return True
    if name in NEUTRAL_IF_ANGRY and (ent.get("angry") or ent.get("targeting_us")):
        return True
    return bool(ent.get("hostile"))


class JMinecraftAI:
    """
    Pure Python decision engine for J in Minecraft.
    Maintains short-term tactical memory (speech cooldowns, weather/effect transitions,
    interrupted task reason) and returns concrete actions on each telemetry tick.
    """

    def __init__(self, traits: JTraits | None = None) -> None:
        self.traits = traits or DEFAULT_TRAITS
        self.lock = threading.RLock()
        self._last_say: dict[str, float] = {}
        self._prev_water_breathing: bool | None = None
        self._prev_raining: bool | None = None
        self._prev_thundering: bool | None = None
        self._paused_reason: str | None = None
        self._last_mode: str = "idle"
        self._stats: dict[str, int] = {
            "ticks": 0,
            "combat_engagements": 0,
            "tnt_retreats": 0,
            "creeper_retreats": 0,
            "water_blocks": 0,
            "boat_crossings": 0,
            "hunger_alerts": 0,
            "death_alerts": 0,
        }

    def reset(self) -> None:
        with self.lock:
            self._last_say.clear()
            self._prev_water_breathing = None
            self._prev_raining = None
            self._prev_thundering = None
            self._paused_reason = None
            self._last_mode = "idle"

    def status(self) -> dict[str, Any]:
        with self.lock:
            return {
                "last_mode": self._last_mode,
                "paused_reason": self._paused_reason,
                "water_breathing": bool(self._prev_water_breathing),
                "traits": asdict(self.traits),
                "stats": dict(self._stats),
            }

    def _say(self, key: str, lang: str, now: float, cooldown: float = 10.0, **fmt) -> str:
        if cooldown > 0 and (now - self._last_say.get(key, -1e9)) < cooldown:
            return ""
        self._last_say[key] = now
        entry = TACTICAL_LINES.get(key) or {}
        pool = entry.get(lang) or entry.get("ru") or []
        if not pool:
            return ""
        tmpl = random.choice(pool)
        try:
            return tmpl.format(**fmt)
        except (KeyError, ValueError):
            return tmpl

    def decide(self, state: dict[str, Any], now: float | None = None) -> dict[str, Any]:
        with self.lock:
            return self._decide_locked(state or {}, time.time() if now is None else float(now))

    def _decide_locked(self, state: dict[str, Any], now: float) -> dict[str, Any]:
        self._stats["ticks"] += 1
        tr = self.traits
        lang = "en" if str(state.get("lang") or "ru").lower().startswith("en") else "ru"

        me = _pos_tuple(state.get("pos"))
        hp = float(state.get("hp", 20.0) if state.get("hp") is not None else 20.0)
        food = int(state.get("food", 20) if state.get("food") is not None else 20)
        oxygen = int(state.get("oxygen", 20) if state.get("oxygen") is not None else 20)
        is_burning = bool(state.get("is_burning", False))
        in_lava = bool(state.get("in_lava", False))
        suffocating = bool(state.get("suffocating", False))
        falling_void = bool(state.get("falling_void", False))

        in_water = bool(state.get("in_water", False))
        in_boat = bool(state.get("in_boat", False))
        water_crossing = bool(state.get("water_crossing_needed", False) or state.get("water_ahead", False))

        effects = state.get("effects")
        allow_swim = (not tr.forbid_swimming_without_water_breathing) or has_water_breathing(effects)

        is_raining = bool(state.get("is_raining", False))
        is_thundering = bool(state.get("is_thundering", False))
        explosion_heard = bool(state.get("explosion_heard", False))

        has_food = bool(state.get("has_food", False))
        has_gapple = bool(state.get("has_golden_apple", False))
        has_boat_item = bool(state.get("has_boat_item", False))
        can_craft_boat = bool(state.get("can_craft_boat", False))
        has_bow = bool(state.get("has_bow_and_arrows", False))
        has_shield = bool(state.get("has_shield", False))
        has_water_bucket = bool(state.get("has_water_bucket", False))
        nearby_boat = state.get("nearby_boat") if isinstance(state.get("nearby_boat"), dict) else None

        water_cells_raw = state.get("water_cells") or []
        water_cells: list[tuple[float, float]] = []
        for wc in water_cells_raw:
            if isinstance(wc, dict):
                water_cells.append((float(wc.get("x", 0.0)), float(wc.get("z", 0.0))))
            elif isinstance(wc, (list, tuple)) and len(wc) >= 2:
                water_cells.append((float(wc[0]), float(wc[-1])))

        hostiles_raw = [e for e in (state.get("hostiles") or []) if isinstance(e, dict)]
        primed_tnt_raw = [e for e in (state.get("primed_tnt") or []) if isinstance(e, dict)]
        passives_raw = [e for e in (state.get("passive_mobs") or []) if isinstance(e, dict)]
        owner = state.get("owner") if isinstance(state.get("owner"), dict) else None
        current_task = str(state.get("current_task") or "")

        movement_policy = {
            "allow_swim": allow_swim,
            "avoid_water": not allow_swim,
            "boat_only_water": tr.water_transport_boat_only and (not allow_swim),
            "ignore_weather": True,
            "ignore_darkness": True,
        }

        # Track Water Breathing potion effect transitions
        wb_note = ""
        wb_event: str | None = None
        if self._prev_water_breathing is not None and self._prev_water_breathing != allow_swim:
            wb_event = "water_breathing_on" if allow_swim else "water_breathing_off"
            wb_note = self._say(wb_event, lang, now, cooldown=2.0)
        self._prev_water_breathing = allow_swim

        def _result(
            mode: str,
            priority: int,
            reason: str,
            actions: list[dict[str, Any]],
            *,
            fear_active: bool = False,
            fear_kind: str | None = None,
            aggression_active: bool = False,
            event: str | None = None,
            reply: str = "",
            interrupt_task: bool = False,
            resume_task: bool = False,
        ) -> dict[str, Any]:
            self._last_mode = mode
            final_reply = reply
            if wb_note and wb_note not in final_reply:
                final_reply = f"{wb_note} {final_reply}".strip() if final_reply else wb_note
            return {
                "mode": mode,
                "priority": priority,
                "reason": reason,
                "fear_active": fear_active,
                "fear_kind": fear_kind,
                "aggression_active": aggression_active,
                "actions": actions,
                "movement_policy": movement_policy,
                "event": event or wb_event,
                "reply": final_reply,
                "interrupt_task": interrupt_task,
                "resume_task": resume_task,
                "traits": asdict(tr),
            }

        def _ent_dist(ent: dict) -> float:
            if ent.get("dist") is not None:
                try:
                    return float(ent["dist"])
                except (TypeError, ValueError):
                    pass
            return _dist3(me, _pos_tuple(ent.get("pos")))

        # ==================================================================
        # PRIORITY 100: DEATH FEAR (sole physical fear alongside hunger)
        # ==================================================================
        drowning_risk = in_water and (not allow_swim) and oxygen <= 6
        lethal_danger = tr.fear_death and (
            (0 < hp <= tr.critical_hp) or in_lava or suffocating or falling_void or drowning_risk
        )
        if lethal_danger:
            self._stats["death_alerts"] += 1
            self._paused_reason = "death_fear"
            actions: list[dict[str, Any]] = [{"type": "equip_armor"}]
            if drowning_risk:
                actions.append({"type": "exit_water"})
            if has_gapple:
                actions.append({"type": "eat", "prefer": "golden_apple"})
            elif has_food and food < 20:
                actions.append({"type": "eat"})

            threat_pts = [_pos_tuple(e.get("pos")) for e in hostiles_raw if _ent_dist(e) <= 14.0]
            threat_pts += [_pos_tuple(t.get("pos")) for t in primed_tnt_raw if _ent_dist(t) <= 12.0]
            retreat_pos = compute_retreat_target(
                me,
                threat_pts,
                safe_distance=10.0,
                avoid_water=not allow_swim,
                water_cells=water_cells,
            )
            actions.append({
                "type": "survival_retreat",
                "target": retreat_pos,
                "reason": "lava" if in_lava else ("drowning" if drowning_risk else "low_hp"),
                "avoid_water": not allow_swim,
            })
            reason = (
                "in_lava" if in_lava else
                "suffocating" if suffocating else
                "falling_void" if falling_void else
                "drowning" if drowning_risk else
                "critical_hp"
            )
            reply = self._say("death_fear", lang, now, cooldown=12.0, hp=int(round(hp)))
            return _result(
                "death_fear",
                PRIORITY_DEATH_FEAR,
                reason,
                actions,
                fear_active=True,
                fear_kind="death",
                event="death_fear",
                reply=reply,
                interrupt_task=True,
            )

        if tr.fear_death and is_burning:
            self._stats["death_alerts"] += 1
            self._paused_reason = "death_fear"
            actions = []
            if is_raining:
                # Rain is not feared -- safely use it to extinguish fire
                actions.append({"type": "extinguish_in_rain"})
            elif allow_swim:
                # With Water Breathing active, jumping into water is allowed
                actions.append({"type": "extinguish_in_water"})
            elif has_water_bucket:
                # Place water bucket at feet on dry land without swimming
                actions.append({"type": "use_water_bucket_feet"})
            else:
                # Without Water Breathing do not swim: escape fire and heal with food
                actions.append({"type": "escape_fire", "avoid_water": True})
                if has_food and food < 20:
                    actions.append({"type": "eat"})
            reply = self._say("death_fire", lang, now, cooldown=8.0)
            return _result(
                "death_fear",
                PRIORITY_DEATH_FEAR,
                "burning",
                actions,
                fear_active=True,
                fear_kind="death",
                event="burning",
                reply=reply,
                interrupt_task=True,
            )

        # ==================================================================
        # PRIORITY 95: TACTICAL RETREAT (primed TNT fuse / hissing creeper)
        # Note: NOT fear (fear_active=False), purely calculated tactics.
        # ==================================================================
        active_tnt = [
            e for e in primed_tnt_raw
            if tr.tactical_retreat_on_tnt_fuse and _ent_dist(e) <= tr.tnt_retreat_radius
        ]
        ignited_creepers = [
            e for e in hostiles_raw
            if tr.tactical_retreat_on_creeper_fuse and _is_creeper_ignited(e) and _ent_dist(e) <= tr.creeper_retreat_radius
        ]
        if active_tnt or ignited_creepers:
            blast_sources = active_tnt + ignited_creepers
            pts = [_pos_tuple(e.get("pos")) for e in blast_sources]
            is_tnt = bool(active_tnt)
            safe_r = tr.tnt_safe_radius if is_tnt else tr.creeper_safe_radius
            target_pos = compute_retreat_target(
                me,
                pts,
                safe_distance=safe_r,
                avoid_water=not allow_swim,
                water_cells=water_cells,
            )
            min_d = min(_ent_dist(e) for e in blast_sources)
            ev_key = "tnt_fuse_retreat" if is_tnt else "creeper_fuse_retreat"
            if is_tnt:
                self._stats["tnt_retreats"] += 1
            else:
                self._stats["creeper_retreats"] += 1
            self._paused_reason = ev_key
            actions = [{
                "type": "tactical_retreat",
                "reason": "tnt_fuse" if is_tnt else "creeper_fuse",
                "target": target_pos,
                "safe_distance": safe_r,
                "avoid_water": not allow_swim,
                "use_shield": bool(has_shield and min_d <= 4.0),
                "sources": [e.get("id") for e in blast_sources if e.get("id") is not None],
            }]
            reply = self._say(ev_key, lang, now, cooldown=5.0, dist=int(round(safe_r)))
            return _result(
                "tactical_retreat",
                PRIORITY_BLAST_RETREAT,
                "tnt_fuse" if is_tnt else "creeper_fuse",
                actions,
                fear_active=False,
                fear_kind=None,
                event=ev_key,
                reply=reply,
                interrupt_task=True,
            )

        # ==================================================================
        # PRIORITY 90: WATER PROTOCOL (no swimming without Water Breathing + boat)
        # ==================================================================
        if not allow_swim:
            if in_water and not in_boat:
                self._stats["water_blocks"] += 1
                self._paused_reason = "water_exit"
                boat_dist = _ent_dist(nearby_boat) if nearby_boat else 1e9
                if nearby_boat and boat_dist <= tr.boat_emergency_radius:
                    self._stats["boat_crossings"] += 1
                    reply = self._say("water_boat_board", lang, now, cooldown=8.0)
                    return _result(
                        "water_protocol",
                        PRIORITY_WATER_PROTOCOL,
                        "water_emergency_boat",
                        [{"type": "board_boat", "boat_id": nearby_boat.get("id"), "pos": nearby_boat.get("pos")}],
                        event="water_boat_board",
                        reply=reply,
                        interrupt_task=True,
                    )
                if has_boat_item:
                    self._stats["boat_crossings"] += 1
                    reply = self._say("water_boat_board", lang, now, cooldown=8.0)
                    return _result(
                        "water_protocol",
                        PRIORITY_WATER_PROTOCOL,
                        "water_place_boat",
                        [{"type": "place_and_board_boat"}],
                        event="water_boat_board",
                        reply=reply,
                        interrupt_task=True,
                    )
                reply = self._say("water_forbidden", lang, now, cooldown=8.0)
                return _result(
                    "water_protocol",
                    PRIORITY_WATER_PROTOCOL,
                    "forbid_swimming_exit_water",
                    [{"type": "exit_water"}],
                    event="water_forbidden",
                    reply=reply,
                    interrupt_task=True,
                )

            if water_crossing:
                if self._paused_reason in ("tnt_fuse_retreat", "creeper_fuse_retreat"):
                    self._paused_reason = "water_crossing"
                if in_boat:
                    target_pt = owner.get("pos") if owner and owner.get("pos") else state.get("goal_pos")
                    return _result(
                        "water_protocol",
                        PRIORITY_WATER_PROTOCOL,
                        "boat_crossing",
                        [{"type": "row_boat", "target": target_pt}],
                        event=None,
                        reply="",
                        interrupt_task=False,
                    )
                self._stats["water_blocks"] += 1
                boat_dist = _ent_dist(nearby_boat) if nearby_boat else 1e9
                if nearby_boat and boat_dist <= tr.boat_board_radius:
                    self._stats["boat_crossings"] += 1
                    reply = self._say("water_boat_board", lang, now, cooldown=10.0)
                    return _result(
                        "water_protocol",
                        PRIORITY_WATER_PROTOCOL,
                        "board_boat_for_crossing",
                        [{"type": "board_boat", "boat_id": nearby_boat.get("id"), "pos": nearby_boat.get("pos")}],
                        event="water_boat_board",
                        reply=reply,
                        interrupt_task=False,
                    )
                if has_boat_item:
                    self._stats["boat_crossings"] += 1
                    reply = self._say("water_boat_board", lang, now, cooldown=10.0)
                    return _result(
                        "water_protocol",
                        PRIORITY_WATER_PROTOCOL,
                        "place_boat_for_crossing",
                        [{"type": "place_and_board_boat"}],
                        event="water_boat_board",
                        reply=reply,
                        interrupt_task=False,
                    )
                if can_craft_boat:
                    self._stats["boat_crossings"] += 1
                    reply = self._say("boat_crafted", lang, now, cooldown=15.0)
                    return _result(
                        "water_protocol",
                        PRIORITY_WATER_PROTOCOL,
                        "craft_boat_for_crossing",
                        [{"type": "craft", "item": "boat", "count": 1, "label": "лодка"}, {"type": "place_and_board_boat"}],
                        event="boat_crafted",
                        reply=reply,
                        interrupt_task=True,
                    )
                reply = self._say("water_boat_need", lang, now, cooldown=15.0)
                return _result(
                    "water_protocol",
                    PRIORITY_WATER_PROTOCOL,
                    "need_boat_or_water_breathing",
                    [{"type": "hold_at_shore"}],
                    event="water_boat_need",
                    reply=reply,
                    interrupt_task=True,
                )

        # ==================================================================
        # PRIORITY 80: HUNGER FEAR (preserved food survival instinct)
        # ==================================================================
        if tr.fear_hunger:
            if food <= tr.critical_food:
                self._stats["hunger_alerts"] += 1
                self._paused_reason = "hunger_fear"
                if has_food:
                    reply = self._say("hunger_fear", lang, now, cooldown=15.0, food=food)
                    return _result(
                        "hunger_fear",
                        PRIORITY_HUNGER_FEAR,
                        "critical_hunger_eat",
                        [{"type": "eat"}],
                        fear_active=True,
                        fear_kind="hunger",
                        event="hunger_fear",
                        reply=reply,
                        interrupt_task=True,
                    )
                # No food available: hunt land prey ONLY (unless Water Breathing is active)
                land_prey = [
                    m for m in passives_raw
                    if str(m.get("name") or "").lower() in PASSIVE_FOOD_MOBS
                    and (allow_swim or not m.get("in_water"))
                    and _ent_dist(m) <= 24.0
                ]
                if land_prey:
                    prey = min(land_prey, key=_ent_dist)
                    reply = self._say("hunger_hunt", lang, now, cooldown=20.0, food=food)
                    return _result(
                        "hunger_fear",
                        PRIORITY_HUNGER_FEAR,
                        "critical_hunger_hunt",
                        [{"type": "hunt_food", "target_id": prey.get("id"), "name": prey.get("name"), "avoid_water": not allow_swim}],
                        fear_active=True,
                        fear_kind="hunger",
                        event="hunger_hunt",
                        reply=reply,
                        interrupt_task=True,
                    )
                reply = self._say("hunger_fear", lang, now, cooldown=20.0, food=food)
                return _result(
                    "hunger_fear",
                    PRIORITY_HUNGER_FEAR,
                    "critical_hunger_request_food",
                    [{"type": "request_food"}],
                    fear_active=True,
                    fear_kind="hunger",
                    event="hunger_fear",
                    reply=reply,
                    interrupt_task=True,
                )
            if food <= tr.hungry_food and has_food and current_task not in ("attack", "engage_hostile"):
                return _result(
                    "hunger_fear",
                    PRIORITY_HUNGER_FEAR - 5,
                    "proactive_eat",
                    [{"type": "eat"}],
                    fear_active=False,
                    fear_kind=None,
                    event=None,
                    reply="",
                    interrupt_task=False,
                )

        # ==================================================================
        # PRIORITY 70: COMBAT AGGRESSION ON HOSTILE ENCOUNTERS (instead of fear)
        # ==================================================================
        if tr.combat_aggression and hostiles_raw:
            candidates: list[tuple[float, dict]] = []
            owner_pos = _pos_tuple(owner.get("pos")) if owner and owner.get("pos") else None
            for h in hostiles_raw:
                if not _is_hostile_entity(h):
                    continue
                if _is_creeper_ignited(h):
                    continue  # Already handled by tactical blast retreat
                d = _ent_dist(h)
                targeting_owner = bool(h.get("targeting_owner")) or (
                    owner_pos is not None and _dist3(owner_pos, _pos_tuple(h.get("pos"))) <= 7.0
                )
                max_r = tr.defend_owner_radius if (targeting_owner or h.get("targeting_us")) else tr.aggro_radius
                if d > max_r:
                    continue
                mob_in_water = bool(h.get("in_water", False))
                if mob_in_water and not allow_swim and not has_bow:
                    continue  # Never enter water without Water Breathing
                # Priority: nearest hostile, boosted if attacking the owner or J
                score = d - (4.0 if targeting_owner else 0.0) - (3.0 if h.get("targeting_us") else 0.0)
                candidates.append((score, h))

            if candidates:
                candidates.sort(key=lambda item: item[0])
                target = candidates[0][1]
                t_name = str(target.get("name") or "hostile").lower()
                t_in_water = bool(target.get("in_water", False))
                self._stats["combat_engagements"] += 1
                self._paused_reason = "combat"

                actions = [{"type": "equip_armor"}]
                if t_in_water and not allow_swim:
                    actions.append({"type": "ranged_attack", "target_id": target.get("id"), "name": t_name, "avoid_water": True})
                elif t_name == "creeper":
                    if has_bow:
                        actions.append({"type": "ranged_attack", "target_id": target.get("id"), "name": "creeper", "avoid_water": not allow_swim})
                    else:
                        actions.append({"type": "creeper_kite", "target_id": target.get("id"), "name": "creeper", "avoid_water": not allow_swim})
                else:
                    actions.append({
                        "type": "engage_hostile",
                        "target_id": target.get("id"),
                        "name": t_name,
                        "avoid_water": not allow_swim,
                    })

                reply = self._say("hostile_aggro", lang, now, cooldown=12.0, target=t_name)
                return _result(
                    "combat_aggression",
                    PRIORITY_COMBAT_AGGRESSION,
                    f"engage_{t_name}",
                    actions,
                    fear_active=False,
                    fear_kind=None,
                    aggression_active=True,
                    event="hostile_aggro",
                    reply=reply,
                    interrupt_task=True,
                )

        # ==================================================================
        # ZERO FEAR OF EXPLOSIONS, RAIN, AND THUNDER + TASK RESUME
        # ==================================================================
        calm_reply = ""
        calm_event: str | None = None

        if explosion_heard and not tr.fear_explosion:
            calm_event = "explosion_calm"
            calm_reply = self._say("explosion_calm", lang, now, cooldown=10.0)

        if is_thundering and not self._prev_thundering and not tr.fear_thunder:
            if not calm_reply:
                calm_event = "thunder_calm"
                calm_reply = self._say("thunder_calm", lang, now, cooldown=60.0)
        elif is_raining and not self._prev_raining and not is_thundering and not tr.fear_rain:
            if not calm_reply:
                calm_event = "rain_calm"
                calm_reply = self._say("rain_calm", lang, now, cooldown=60.0)

        self._prev_raining = is_raining
        self._prev_thundering = is_thundering

        if self._paused_reason:
            prev = self._paused_reason
            self._paused_reason = None
            res_reply = calm_reply or (
                self._say("tactical_resume", lang, now, cooldown=8.0)
                if prev in ("tnt_fuse_retreat", "creeper_fuse_retreat")
                else ""
            )
            return _result(
                "resume",
                PRIORITY_RESUME,
                f"cleared_{prev}",
                [],
                fear_active=False,
                fear_kind=None,
                event=calm_event or ("tactical_resume" if prev in ("tnt_fuse_retreat", "creeper_fuse_retreat") else None),
                reply=res_reply,
                interrupt_task=False,
                resume_task=True,
            )

        return _result(
            "idle",
            PRIORITY_IDLE,
            "nominal",
            [],
            fear_active=False,
            fear_kind=None,
            event=calm_event,
            reply=calm_reply,
            interrupt_task=False,
            resume_task=False,
        )
