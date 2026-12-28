#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tactical AI for J (Serial Designation J) in Garry's Mod.

Priority-driven companion decision loop (adapted from j_mc_ai.py) tailored to
Garry's Mod with J's strict combat doctrine:
  1. Zero fear -- cold tactics only (`fear_active = False` always).
  2. Complete weather immunity -- ignores rain, thunder, and weather mods (StormFox / Atmos).
  3. Engages ALL hostile NPCs, including modded ones (HL2, VJ Base SNPC, NextBot, DrGBase,
     modded turrets, and combat units). Highest combat priority is protecting the room
     host/admin (host, superadmin, admin, j_owners).
  4. Tactical withdrawal to real physical cover for reloading (and repositioning to cover
     at low HP while maintaining fire).
  5. Tactical weapon selection (vanilla and modded SWEPs):
       - vehicle/armored targets (by class OR model/appearance/size) -> RPG;
       - crowds > 4 enemies (5+) -> RPG and SMG alt-fire (`SMG1_Grenade`);
       - long range -> sniper weapons tagged `"sr"` / `"sniper_rifle"` or crossbow;
       - close quarters -> shotgun and SMG;
       - standard mid-range combat -> SMG (`smg`) or `AR2`.
"""
from __future__ import annotations

import math
import random
import re
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any

from j_mind import evaluate_stress_impact

# Source Engine / Garry's Mod constants
BLOOD_COLOR_MECH = 3
MAT_METAL_CODES: frozenset[int | str] = frozenset({77, 86, 80, "metal", "vent", "computer", "grate"})
SOURCE_UNITS_PER_METER = 52.493  # ~80 m = 4200 units

# State priorities (higher value = higher priority)
PRIORITY_BLAST_EVADE = 98
PRIORITY_RESCUE_ALLY = 95
PRIORITY_EXTRACTION = 94
PRIORITY_RESTING = 93
PRIORITY_RELAX = PRIORITY_RESTING
PRIORITY_COVER_RELOAD = 92
PRIORITY_TACTICAL_REPOSITION = 88
PRIORITY_LOW_AMMO = 86
PRIORITY_COMBAT_TACTICAL = 80
PRIORITY_LOOT_ECONOMY = 72
PRIORITY_STEALTH_HOLD = 65
PRIORITY_PARKOUR_NAV = 60
PRIORITY_RESUME = 20
PRIORITY_IDLE = 10

STEALTH_ORDERS: frozenset[str] = frozenset({
    "stealth", "quiet", "silent", "тихо", "стелс", "бесшумно", "тихий",
})
LOUD_ORDERS: frozenset[str] = frozenset({
    "loud", "assault", "go_loud", "open_fire", "громко", "штурм", "огонь", "в_бой",
})
EXTRACT_ORDERS: frozenset[str] = frozenset({
    "extract", "evac", "escape", "leave", "уходим", "эвакуация", "на_эвакуацию", "валим",
})
LOOT_ORDERS: frozenset[str] = frozenset({
    "collect_loot", "loot", "bags", "собирай_сумки", "лут", "сумки",
})
RELAX_ORDERS: frozenset[str] = frozenset({
    "relax", "!relax", "rest", "отдых", "отдохни", "расслабься", "привал",
})
RELAX_STOP_ORDERS: frozenset[str] = frozenset({
    "relax_off", "stop_relax", "wake", "вставай", "в_строй",
})
FOLLOW_ORDERS: frozenset[str] = frozenset({
    "follow", "!follow", "за_мной", "следуй", "сопровождай",
})
MOVE_INTERRUPT_ORDERS: frozenset[str] = frozenset({
    "follow", "!follow", "come", "goto_place", "attack", "extract", "collect_loot", "move",
    "уходим", "за_мной", "ко_мне", "иди", "атакуй", "штурм", "громко",
})
RE_SILENCED_WEAPON_HINT = re.compile(
    r"silenc|suppress|quiet|stealth|crossbow|knife|crowbar|melee|глушит|бесшум|арбалет|нож",
    re.I,
)

AMMO_MAX_DEFAULTS: dict[str, int] = {
    "smg": 225,
    "ar2": 150,
    "shotgun": 36,
    "sniper": 12,
    "rpg": 6,
    "pistol": 150,
    "explosive": 5,
}

RE_SR_TAG = re.compile(
    r"(?:^|[^a-z0-9])sr(?:$|[^a-z0-9])|sniper[_\s-]*rifle|sniper|снайпер|marksman|dmr|"
    r"railgun|long[_\s-]*range|дальнобой|\b(?:awp|awm|svd|barrett|m24|m98b|kar98|"
    r"dragunov|cheytac|intervention|vss)\b",
    re.I,
)
RE_RPG_TAG = re.compile(
    r"\brpg\b|weapon_rpg|rocket|launcher|bazooka|\bat4\b|javelin|panzer|\bm72\b|\blaw\b|"
    r"carl_gustav|гранатомет|гранатомёт|ракетниц|базук|anti[_-]?tank|противотанк",
    re.I,
)
RE_CROSSBOW_TAG = re.compile(r"crossbow|арбалет", re.I)
RE_SHOTGUN_TAG = re.compile(
    r"shotgun|spas|m1014|remington|mossberg|benelli|saiga|aa12|\bksg\b|ithaca|"
    r"doublebarrel|дробовик|шотган|дробаш",
    re.I,
)
RE_SMG_TAG = re.compile(
    r"(?:^|[^a-z0-9])smg1?(?:$|[^a-z0-9])|_smg|smg_|\bmp5\b|\bmp7\b|\bmp9\b|\bp90\b|\bump\b|"
    r"\buzi\b|mac10|kriss|vector|bizon|ppsh|thompson|submachine|пистолет[-_\s]*пулем|"
    r"(?:^|[^а-яa-z0-9])пп(?:$|[^а-яa-z0-9])|\bpdw\b",
    re.I,
)
RE_AR2_TAG = re.compile(
    r"\bar2\b|pulse|osipr|assault|\brifle\b|\bak47\b|\bak74\b|\bm4a1\b|\bm16\b|\bscar\b|"
    r"\bfamas\b|\baug\b|\bg36\b|\bgalil\b|импульсн|штурмов|автомат",
    re.I,
)
RE_PISTOL_TAG = re.compile(r"pistol|revolver|magnum|glock|deagle|\b357\b|пистолет|револьвер", re.I)
RE_MELEE_TAG = re.compile(r"crowbar|stunstick|knife|sword|axe|melee|монтировк|шокер|нож", re.I)
RE_EXPLOSIVE_TAG = re.compile(
    r"weapon_frag|weapon_slam|grenade|c4|detpack|satchel|pipebomb|dynamite|гранат|взрывчат",
    re.I,
)
RE_AIR_THREAT_HINT = re.compile(
    r"npc_helicopter|npc_combinegunship|npc_combinedropship|heli|chopper|gunship|dropship|"
    r"aircraft|jet|fighter|bomber|^wac_|^lfs_|^lvs_plane|^lvs_heli|вертол",
    re.I,
)
RE_HEAVY_ARMOR_HINT = re.compile(
    r"npc_helicopter|npc_combinegunship|npc_strider|npc_combinedropship|npc_antlionguard|"
    r"juggernaut|heavy_armor|armored|\bexo\b|tank|apc|btr|bmp|mech|titan|boss|броне|тяжел",
    re.I,
)
RE_MELEE_ONLY_NPC = re.compile(
    r"zombie|headcrab|antlion|manhack|fastzombie|poisonzombie|stalker|houndeye|bullsquid|"
    r"leech|barnacle|crowbar|knife|melee|зомби|хедкраб",
    re.I,
)

# Cover material / surface classification patterns
RE_COVER_MESH = re.compile(
    r"chainlink|fence|rabitz|mesh|wire|grate|grille|lattice|netting|barbed|railing|"
    r"сетк|рабиц|решетк|забор",
    re.I,
)
RE_COVER_CONCEALMENT = re.compile(
    r"foliage|bush|hedge|leaf|leaves|tree|plant|ivy|shrub|grass|cloth|curtain|tarp|"
    r"fabric|banner|flag|smoke|куст|листв|трав|ткань|дым",
    re.I,
)
RE_COVER_ARMORED_GLASS = re.compile(
    r"armored[_\s-]*glass|bulletproof|reinforced[_\s-]*glass|combine[_\s-]*glass|"
    r"thick[_\s-]*glass|бронестекл|пуленепроб",
    re.I,
)
RE_COVER_FULL = re.compile(
    r"concrete|brick|cement|stone|rock|masonry|bunker|armor|steel|бетон|кирпич|камен",
    re.I,
)
RE_COVER_DESTRUCTIBLE = re.compile(
    r"wood|crate|plank|plywood|drywall|plaster|tile|cardboard|furniture|barricade|barrel|"
    r"breakable|plastic|prop_physics|func_breakable|дерев|ящик|баррикад|бочк",
    re.I,
)

VANILLA_VEHICLE_CLASSES: frozenset[str] = frozenset({
    "npc_strider",
    "npc_combinegunship",
    "npc_helicopter",
    "npc_combinedropship",
    "npc_apcdriver",
    "prop_vehicle_apc",
})
SMALL_DRONE_CLASSES: frozenset[str] = frozenset({
    "npc_manhack",
    "npc_cscanner",
    "npc_clawscanner",
})
RE_VEHICLE_CLASS_HINT = re.compile(
    r"^(?:lvs_|lfs_|sim_fphys|gmod_sent_vehicle_fphysics|wac_|glide_|gred_|scars_|vcmod_|acf_|daktek)"
    r"|prop_vehicle_|tank|apc|btr|bmp|bradley|abrams|panzer|heli|chopper|gunship|dropship|strider|"
    r"mech|walker|titan|atst|atat|armored_car|humvee|turret_heavy|aircraft|fighter|bomber|guntruck",
    re.I,
)
RE_VEHICLE_APPEARANCE_HINT = re.compile(
    r"tank|танк|\bapc\b|бтр|бмп|heli|chopper|вертол|gunship|dropship|strider|страйдер|"
    r"mech|мех|walker|titan|armored|броне|vehicle|техник|truck|humvee|jeep|buggy|"
    r"airboat|aircraft|jet|fighter|bomber|artillery|cannon|combine_apc|combine_helicopter|"
    r"combine_strider|combine_gunship|heavy_drone|robot_boss",
    re.I,
)


@dataclass(frozen=True)
class JGModTraits:
    """Personality traits and tactical thresholds for J in Garry's Mod (fearless tactics only)."""

    # All fears disabled
    fear_rain: bool = False
    fear_thunder: bool = False
    fear_combat: bool = False
    fear_explosion: bool = False
    fear_darkness: bool = False
    fear_death: bool = False

    # Tactical behavior flags
    ignore_fear: bool = True
    tactics_only: bool = True
    ignore_weather: bool = True
    react_all_npcs: bool = True
    protect_admin_creator: bool = True
    tactical_cover_reload: bool = True
    tactical_blast_retreat: bool = True
    combat_aggression: bool = True

    # Distances and thresholds (Source units)
    aggro_radius: float = 2400.0
    protect_admin_radius: float = 2600.0
    admin_danger_radius: float = 650.0
    close_range: float = 320.0
    shotgun_range: float = 230.0
    mid_ar2_range: float = 620.0
    long_range: float = 1050.0
    crowd_heavy_threshold: int = 4  # Strictly > 4 (5+ hostiles) -> RPG + SMG alt-fire
    rpg_min_safe_dist: float = 260.0
    smg_alt_min_safe_dist: float = 220.0
    blast_evade_radius: float = 260.0
    blast_safe_radius: float = 380.0
    low_hp_tactical: float = 28.0
    reload_cover_clip_ratio: float = 0.0

    # Air threats / ammo logistics / rescue / heavy armor / suppression / parkour
    air_aggro_radius: float = 4800.0
    low_ammo_threshold: float = 0.20
    critical_ammo_threshold: float = 0.15
    ammo_search_radius: float = 1600.0
    rescue_radius_meters: float = 80.0
    rescue_radius_units: float = 4200.0
    rescue_critical_hp: float = 35.0
    rescue_critical_ratio: float = 0.35
    heavy_armor_min_shots: int = 4
    heavy_armor_max_dmg_per_shot: float = 3.0
    suppression_evade_seconds: float = 1.6
    suppression_damage_threshold: float = 20.0
    suppression_break_distance: float = 520.0
    parkour_step_height: float = 18.0
    parkour_jump_height: float = 40.0
    parkour_crouch_jump_height: float = 64.0

    # Stealth discipline and mission loot/extraction economy (shared with PAYDAY 2)
    stealth_max_fire_meters: float = 12.0
    stealth_max_fire_units: float = 630.0
    stealth_headon_meters: float = 2.5
    stealth_headon_units: float = 130.0
    stealth_prefer_silenced: bool = True
    extraction_zone_radius: float = 220.0
    extraction_zone_radius_meters: float = 4.2
    loot_interact_dist: float = 95.0
    loot_interact_dist_meters: float = 2.0

    # Resting mode !relax and scan interval settings
    normal_scan_interval_sec: float = 0.25
    relax_scan_interval_sec: float = 1.8
    relax_chaos_decay_per_10s: float = 5.0
    resting_damage_window_sec: float = 3.0
    resting_close_enemy_meters: float = 10.0
    resting_close_enemy_units: float = 525.0


DEFAULT_TRAITS = JGModTraits()

TACTICAL_LINES: dict[str, dict[str, list[str]]] = {
    "rain_calm": {
        "ru": [
            "Дождь в Garry's Mod? Погода на тактику не влияет — продолжаю дежурство.",
            "Осадки зафиксированы. Страха ноль, сенсоры и оружие в полной готовности.",
        ],
        "en": [
            "Rain detected. Weather does not affect JCJenson combat tactics—holding the line.",
        ],
    },
    "thunder_calm": {
        "ru": [
            "Гроза? Для корпуса JCJenson это лишь фоновый шум. Продолжаю работу.",
            "Молнии и гром не повод прятаться. Остаюсь на позиции.",
        ],
        "en": [
            "Thunderstorm noted. Zero fear—continuing tactical operations.",
        ],
    },
    "protect_admin": {
        "ru": [
            "Угроза безопасности создателя комнаты ({target})! Перехватываю приоритетно!",
            "Атака на админа — высший тактический приоритет. Уничтожаю {target}!",
        ],
        "en": [
            "Threat to room creator/admin ({target})! Intercepting with top tactical priority!",
        ],
    },
    "vehicle_rpg": {
        "ru": [
            "Обнаружена техника ({target}). Беру РПГ — работаю противотанковым расчётом.",
            "Цель типа техника ({target}) — перехожу на РПГ!",
        ],
        "en": [
            "Armored/vehicle target ({target}) detected. Engaging with RPG!",
        ],
    },
    "crowd_heavy": {
        "ru": [
            "Больше 4 целей в секторе ({count} врагов)! Включаю РПГ и подствольный гранатомёт ПП!",
            "Плотная группа противника ({count} шт.) — работаю осколочными и РПГ!",
        ],
        "en": [
            "Over 4 hostiles ({count}) in sector! Deploying RPG and SMG alt-fire grenades!",
        ],
    },
    "sniper_engage": {
        "ru": [
            "Дальняя дистанция — перехожу на дальнобойный ствол ({weapon}) и снимаю {target}.",
            "Цель далеко — работаю точным дальним огнём из {weapon}.",
        ],
        "en": [
            "Long-range target locked—engaging with {weapon}.",
        ],
    },
    "cqb_engage": {
        "ru": [
            "Ближний контакт с {target}! Переключаюсь на {weapon} и давлю огнём!",
            "Дистанция ближнего боя — встречаю {target} из {weapon}.",
        ],
        "en": [
            "Close-quarters contact ({target})—switching to {weapon}!",
        ],
    },
    "hostile_aggro": {
        "ru": [
            "Контакт ({target}). Перехожу в тактический огонь из {weapon}!",
            "Враждебный NPC ({target}) обнаружен. Отрабатываю по протоколу JCJenson.",
        ],
        "en": [
            "Hostile contact ({target}). Engaging with {weapon}!",
        ],
    },
    "cover_reload": {
        "ru": [
            "Магазин пуст — тактический отход за укрытие на перезарядку.",
            "Ухожу за укрытие, перезаряжаюсь и возвращаюсь в огневой контакт.",
        ],
        "en": [
            "Magazine empty—moving into cover to reload, then re-engaging.",
        ],
    },
    "tactical_reposition": {
        "ru": [
            "Броня просела ({hp} HP) — меняю позицию на укрытие, огонь не прекращаю!",
            "Занимаю укрытие на позиции ({hp} HP). Страха нет — продолжаю отстрел.",
        ],
        "en": [
            "Integrity at {hp} HP—repositioning to cover while keeping fire on target!",
        ],
    },
    "blast_evade": {
        "ru": [
            "Взрывное устройство в радиусе! Расчётный манёвр уклонения без паники.",
            "Засекла снаряд/гранату — выхожу из зоны осколков и сразу возвращаюсь в бой.",
        ],
        "en": [
            "Explosive hazard nearby—evading blast radius calmly and re-engaging.",
        ],
    },
    "tactical_resume": {
        "ru": [
            "Тактический манёвр завершён, оружие готово. Возвращаюсь в строй.",
        ],
        "en": [
            "Tactical maneuver complete—resuming duty.",
        ],
    },
    "rescue_ally": {
        "ru": [
            "Союзник ({target}) в критическом состоянии! Выдвигаюсь на прикрытие и спасение!",
            "Обнаружен раненый игрок ({target}) в 80м — приоритетное прикрытие и эвакуация!",
        ],
        "en": [
            "Ally ({target}) critically injured! Moving in for rescue and cover!",
        ],
    },
    "low_ammo_resupply": {
        "ru": [
            "Боезапас на исходе ({pct}%) — выдвигаюсь к ящику с патронами!",
            "Критически мало патронов ({pct}%). Запрашиваю и забираю пополнение в секторе.",
        ],
        "en": [
            "Critical ammunition ({pct}%)—moving to resupply crate!",
        ],
    },
    "heavy_armor_rpg": {
        "ru": [
            "Стандартный калибр не берёт броню ({target}) — переключаюсь на РПГ / взрывчатку!",
            "Тяжёлое бронирование цели ({target})! Отрабатываю противотанковым зарядом!",
        ],
        "en": [
            "Standard caliber ineffective against heavy armor ({target})—switching to RPG / explosives!",
        ],
    },
    "suppression_evade": {
        "ru": [
            "Плотный подавляющий огонь — разрываю дистанцию и ухожу за надёжное укрытие!",
            "Фиксирую длительный обстрел! Сетка и тонкие стены не держат — меняю позицию!",
        ],
        "en": [
            "Sustained suppressive fire—breaking distance and relocating to solid cover!",
        ],
    },
    "parkour_maneuver": {
        "ru": [
            "Препятствие на курсе ({maneuver}) — выполняю тактический паркур.",
        ],
        "en": [
            "Obstacle ahead ({maneuver})—executing spatial parkour maneuver.",
        ],
    },
    "stealth_on": {
        "ru": [
            "Стелс-режим активен. Жёсткая блокировка огня дальше 12 метров — работаем тихо.",
        ],
        "en": [
            "Stealth discipline active. Hard fire block beyond 12 meters.",
        ],
    },
    "stealth_hold_fire": {
        "ru": [
            "Тихий режим: цель ({target}) дальше 12 м ({dist_m} м) — огонь заблокирован, сохраняю скрытность.",
        ],
        "en": [
            "Stealth hold: target ({target}) beyond 12m ({dist_m}m)—fire blocked.",
        ],
    },
    "stealth_headon": {
        "ru": [
            "Прямое столкновение лоб в лоб ({target}, {dist_m} м)! Нейтрализую мгновенно, без шума!",
        ],
        "en": [
            "Direct head-on threat ({target}, {dist_m}m)—neutralizing immediately!",
        ],
    },
    "loud_assault": {
        "ru": [
            "Стелс снят — переходим в ШТУРМ! Все ограничения огня мгновенно сброшены!",
        ],
        "en": [
            "Going LOUD! All stealth fire restrictions lifted immediately!",
        ],
    },
    "loot_pickup": {
        "ru": [
            "Выдвигаюсь за грузом ({loot}) — пополняем добычу миссии.",
        ],
        "en": [
            "Moving to collect valuable ({loot}).",
        ],
    },
    "loot_deliver": {
        "ru": [
            "Несу сумку ({loot}) в зону сброса!",
        ],
        "en": [
            "Carrying bag ({loot}) to the drop zone!",
        ],
    },
    "extract_start": {
        "ru": [
            "Команда на эвакуацию принята! Прекращаю сбор грузов — выдвигаюсь в зону эвакуации!",
        ],
        "en": [
            "Extraction triggered! Aborting loot loop and moving to extraction zone!",
        ],
    },
    "relax_on": {
        "ru": [
            "Перехожу в resting (!relax): остаюсь на текущей точке, убираю оружие, фоновый прирост Хаоса отключён (-5% каждые 10с).",
        ],
        "en": [
            "Entering resting (!relax): holding current spot, weapon holstered, background Chaos disabled (-5% every 10s).",
        ],
    },
    "relax_denied": {
        "ru": [
            "Режим отдыха !relax недоступен: получен урон в последние 3 секунды или враг в упор (<10 м)!",
        ],
        "en": [
            "!relax unavailable: incoming damage within 3 seconds or enemy at point-blank (<10m)!",
        ],
    },
    "relax_interrupted": {
        "ru": [
            "Выхожу из resting — возвращаю оружие и перехожу в строй!",
        ],
        "en": [
            "Exiting resting mode immediately—weapon ready!",
        ],
    },
}


def _pos_tuple(pos: Any) -> tuple[float, float, float]:
    if isinstance(pos, dict):
        return (float(pos.get("x", 0.0)), float(pos.get("y", 0.0)), float(pos.get("z", 0.0)))
    if isinstance(pos, (list, tuple)) and len(pos) >= 3:
        return (float(pos[0]), float(pos[1]), float(pos[2]))
    return (0.0, 0.0, 0.0)


def _pos_dict(pt: tuple[float, float, float]) -> dict[str, float]:
    return {"x": round(pt[0], 2), "y": round(pt[1], 2), "z": round(pt[2], 2)}


def _dist3(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def _dist2(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _ent_dist(ent: dict[str, Any], me: tuple[float, float, float]) -> float:
    if ent.get("dist") is not None:
        try:
            return float(ent["dist"])
        except (TypeError, ValueError):
            pass
    return _dist3(me, _pos_tuple(ent.get("pos")))


def classify_weapon(weapon: dict[str, Any]) -> dict[str, Any]:
    """Classify a standard HL2 or modded SWEP into its tactical role."""
    cls = str(weapon.get("class") or weapon.get("cls") or "").strip().lower()
    name = str(weapon.get("name") or weapon.get("print_name") or cls).strip()
    category = str(weapon.get("category") or "").strip()
    desc = str(weapon.get("desc") or weapon.get("description") or weapon.get("purpose") or "").strip()
    hold_type = str(weapon.get("hold_type") or "").strip().lower()
    sec_ammo = str(weapon.get("sec_ammo_name") or "").strip().lower()

    clip1_raw = weapon.get("clip1", -1)
    try:
        clip1 = int(-1 if clip1_raw is None else clip1_raw)
    except (TypeError, ValueError):
        clip1 = -1
    max_clip1_raw = weapon.get("max_clip1", clip1)
    try:
        max_clip1 = int(-1 if max_clip1_raw is None else max_clip1_raw)
    except (TypeError, ValueError):
        max_clip1 = -1
    try:
        ammo1 = max(0, int(weapon.get("ammo1", 0) or 0))
    except (TypeError, ValueError):
        ammo1 = 0
    try:
        ammo2 = max(0, int(weapon.get("ammo2", 0) or 0))
    except (TypeError, ValueError):
        ammo2 = 0

    blob = " ".join(part for part in (cls, name.lower(), category.lower(), desc.lower()) if part)
    sr_hit = bool(RE_SR_TAG.search(blob))
    crossbow_hit = (cls == "weapon_crossbow") or bool(RE_CROSSBOW_TAG.search(blob))

    role = "pistol"
    if (cls == "weapon_rpg" or hold_type == "rpg" or RE_RPG_TAG.search(blob)) and cls != "weapon_frag":
        role = "rpg"
    elif cls in ("weapon_frag", "weapon_slam") or hold_type in ("grenade", "slam") or RE_EXPLOSIVE_TAG.search(blob):
        role = "explosive"
    elif crossbow_hit or sr_hit:
        role = "sniper"
    elif cls == "weapon_shotgun" or hold_type == "shotgun" or RE_SHOTGUN_TAG.search(blob):
        role = "shotgun"
    elif cls == "weapon_smg1" or hold_type == "smg" or RE_SMG_TAG.search(blob):
        role = "smg"
    elif cls == "weapon_ar2" or hold_type in ("ar2", "rifle") or RE_AR2_TAG.search(blob):
        role = "ar2"
    elif cls in ("weapon_pistol", "weapon_357") or hold_type in ("pistol", "revolver") or RE_PISTOL_TAG.search(blob):
        role = "pistol"
    elif cls in ("weapon_crowbar", "weapon_stunstick") or hold_type in ("melee", "melee2", "knife", "fist") or RE_MELEE_TAG.search(blob):
        role = "melee"
    elif bool(weapon.get("automatic")) or max_clip1 >= 18:
        role = "ar2"

    # Critical for GMod: weapon_rpg and crossbow/custom guns often report Clip1 == -1 (drawing directly from ammo1)
    usable_ammo = 9999 if role == "melee" else (max(0, clip1) + ammo1)
    has_ammo = usable_ammo > 0
    needs_reload = (role not in ("melee", "explosive")) and (clip1 == 0) and (ammo1 > 0)

    try:
        max_ammo1 = max(usable_ammo, int(weapon.get("max_ammo1") or AMMO_MAX_DEFAULTS.get(role, 120)))
    except (TypeError, ValueError):
        max_ammo1 = max(usable_ammo, AMMO_MAX_DEFAULTS.get(role, 120))
    ammo_ratio = 1.0 if role == "melee" else min(1.0, float(usable_ammo) / float(max(1, max_ammo1)))

    has_alt_fire_flag = weapon.get("has_alt_fire")
    is_smg_grenade_ammo = "smg1_grenade" in sec_ammo or "grenade" in sec_ammo or cls == "weapon_smg1"
    if role == "smg":
        has_smg_alt = (ammo2 > 0) and (has_alt_fire_flag is not False) and (is_smg_grenade_ammo or has_alt_fire_flag is True or "smg" in cls)
    else:
        has_smg_alt = False
    has_ar2_alt = (role == "ar2") and (ammo2 > 0)
    is_silenced = bool(
        weapon.get("silenced")
        or weapon.get("suppressed")
        or role == "melee"
        or crossbow_hit
        or RE_SILENCED_WEAPON_HINT.search(blob)
    )

    return {
        "class": cls,
        "name": name or cls or role,
        "role": role,
        "clip1": clip1,
        "max_clip1": max_clip1,
        "ammo1": ammo1,
        "ammo2": ammo2,
        "max_ammo1": max_ammo1,
        "ammo_ratio": ammo_ratio,
        "usable_ammo": usable_ammo,
        "has_ammo": has_ammo,
        "needs_reload": needs_reload,
        "has_smg_alt": has_smg_alt,
        "has_ar2_alt": has_ar2_alt,
        "is_silenced": is_silenced,
        "is_sr_weapon": bool(sr_hit and not crossbow_hit),
        "is_crossbow": bool(crossbow_hit),
        "active": bool(weapon.get("active", False)),
    }


def is_vehicle_threat(enemy: dict[str, Any]) -> bool:
    """Return True if the enemy is a vehicle/mech by class OR model/appearance/size."""
    if not isinstance(enemy, dict):
        return False
    if enemy.get("is_vehicle") or enemy.get("is_tech") or enemy.get("vehicle_class"):
        return True

    cls = str(enemy.get("class") or enemy.get("cls") or "").strip().lower()
    if cls in VANILLA_VEHICLE_CLASSES:
        return True

    model = str(enemy.get("model") or "").strip().lower()
    pname = str(enemy.get("print_name") or enemy.get("name") or "").strip().lower()
    cat = str(enemy.get("category") or "").strip().lower()

    if cls and RE_VEHICLE_CLASS_HINT.search(cls):
        return True
    blob = " ".join(p for p in (model, pname, cat) if p)
    if blob and RE_VEHICLE_APPEARANCE_HINT.search(blob):
        return True

    # Physical/visual model analysis (excluding small manhack/scanner drones without vehicle flags)
    try:
        max_dim = float(enemy.get("size", 0.0) or enemy.get("max_dim", 0.0) or 0.0)
    except (TypeError, ValueError):
        max_dim = 0.0
    if cls in SMALL_DRONE_CLASSES and max_dim < 48.0:
        return False

    try:
        blood_color = enemy.get("blood_color")
        blood_int = int(blood_color) if blood_color is not None else None
    except (TypeError, ValueError):
        blood_int = None

    mat_raw = enemy.get("material_type", enemy.get("mat"))
    if isinstance(mat_raw, str):
        mat_val: int | str | None = mat_raw.strip().lower()
    else:
        try:
            mat_val = int(mat_raw) if mat_raw is not None else None
        except (TypeError, ValueError):
            mat_val = None
    is_metal = bool(enemy.get("is_metal")) or (mat_val in MAT_METAL_CODES)

    try:
        max_hp = float(enemy.get("max_hp", enemy.get("hp", 0.0)) or 0.0)
    except (TypeError, ValueError):
        max_hp = 0.0

    is_mech_blood = (blood_int == BLOOD_COLOR_MECH)
    if (is_mech_blood or is_metal) and (max_dim >= 95.0 or max_hp >= 250.0):
        return True
    if max_dim >= 145.0 and (is_metal or blood_int in (BLOOD_COLOR_MECH, -1)):
        return True
    return False


def is_air_threat(enemy: dict[str, Any], me: tuple[float, float, float] | None = None) -> bool:
    """Return True if the enemy is an aerial threat (Combine helicopter, gunship, dropship, modded aircraft)."""
    if not isinstance(enemy, dict):
        return False
    if enemy.get("is_air"):
        return True
    cls = str(enemy.get("class") or enemy.get("cls") or "").strip().lower()
    model = str(enemy.get("model") or "").strip().lower()
    pname = str(enemy.get("print_name") or enemy.get("name") or "").strip().lower()
    blob = " ".join(p for p in (cls, model, pname) if p)
    if blob and RE_AIR_THREAT_HINT.search(blob):
        return True
    if me is not None and is_vehicle_threat(enemy) and enemy.get("pos") is not None:
        e_pt = _pos_tuple(enemy.get("pos"))
        if (e_pt[2] - me[2]) >= 160.0:
            return True
    return False


def is_heavy_armored_target(
    enemy: dict[str, Any],
    traits: JGModTraits = DEFAULT_TRAITS,
) -> bool:
    """Return True if the target has heavy armor that resists standard SMG/AR2 caliber fire."""
    if not isinstance(enemy, dict):
        return False
    if is_vehicle_threat(enemy):
        return True
    if enemy.get("heavy_armor") or enemy.get("bullet_resistant") or enemy.get("std_caliber_ineffective"):
        return True
    try:
        std_shots = int(enemy.get("std_shots", 0) or 0)
    except (TypeError, ValueError):
        std_shots = 0
    if std_shots >= traits.heavy_armor_min_shots:
        try:
            avg_dmg = float(enemy.get("avg_std_dmg", 99.0))
        except (TypeError, ValueError):
            avg_dmg = 99.0
        if avg_dmg <= traits.heavy_armor_max_dmg_per_shot:
            return True
    cls = str(enemy.get("class") or enemy.get("cls") or "").strip().lower()
    model = str(enemy.get("model") or "").strip().lower()
    pname = str(enemy.get("print_name") or enemy.get("name") or "").strip().lower()
    blob = " ".join(p for p in (cls, model, pname) if p)
    try:
        hp_val = float(enemy.get("max_hp", enemy.get("hp", 0.0)) or 0.0)
    except (TypeError, ValueError):
        hp_val = 0.0
    if blob and RE_HEAVY_ARMOR_HINT.search(blob) and (hp_val >= 250.0 or hp_val == 0.0 or enemy.get("is_modded_npc")):
        return True
    return False


def is_hostile_entity(enemy: dict[str, Any]) -> bool:
    """Filter all hostile NPCs (including modded SNPC/NextBot/DrGBase and hostile vehicles)."""
    if not isinstance(enemy, dict):
        return False
    if enemy.get("alive") is False:
        return False
    hp_val = enemy.get("hp")
    is_veh = is_vehicle_threat(enemy)
    if hp_val is not None:
        try:
            if float(hp_val) <= 0.0 and not (is_veh or enemy.get("invincible_boss")):
                return False
        except (TypeError, ValueError):
            pass

    if enemy.get("is_player") and not (
        enemy.get("is_npc") or enemy.get("is_nextbot") or is_veh
    ):
        return False

    attacked_vip = bool(
        enemy.get("damaged_admin") or enemy.get("damaged_bot") or enemy.get("targeting_admin")
    )
    disp = str(enemy.get("disposition") or "").strip().lower()
    if disp in ("like", "2", "3", "d_li") and not attacked_vip and not enemy.get("hostile"):
        return False
    if enemy.get("friendly") is True and not attacked_vip and not enemy.get("hostile"):
        return False

    if (
        enemy.get("hostile") is True
        or attacked_vip
        or enemy.get("targeting_bot") is True
        or disp in ("hate", "1", "d_ht")
    ):
        return True

    if enemy.get("is_npc") or enemy.get("is_nextbot") or enemy.get("is_modded_npc") or is_veh:
        return True
    return False


def select_tactical_weapon(
    weapons: list[dict[str, Any]],
    target: dict[str, Any],
    dist: float,
    enemy_count: int,
    *,
    traits: JGModTraits = DEFAULT_TRAITS,
    smg_alt_ready: bool = True,
    rpg_ready: bool = True,
    manual_weapon: str | None = None,
    prefer_silenced: bool = False,
    weapon_priority_bias: dict[str, list[str]] | None = None,
    friendly_splash_penalty: float = 1.0,
) -> dict[str, Any]:
    """Select the optimal vanilla or modded weapon for the current tactical situation."""
    classified = [classify_weapon(w) for w in (weapons or []) if isinstance(w, dict)]
    if not classified:
        return {
            "class": "weapon_smg1",
            "name": "автомат",
            "role": "smg",
            "fire_mode": "primary",
            "reason": "fallback_empty_arsenal",
            "event": "hostile_aggro",
            "reposition": None,
            "safe_dist": 0.0,
            "desired_weapon": "weapon_smg1",
            "want_splash_clearance": False,
        }

    # Manual admin override ("j equip ...") if the weapon has ammo
    if manual_weapon:
        mw = manual_weapon.strip().lower()
        for w in classified:
            if (w["class"] == mw or w["role"] == mw) and w["has_ammo"]:
                return {
                    "class": w["class"],
                    "name": w["name"],
                    "role": w["role"],
                    "fire_mode": "primary",
                    "reason": "manual_order",
                    "event": "hostile_aggro",
                    "reposition": None,
                    "safe_dist": 0.0,
                    "desired_weapon": w["class"],
                    "want_splash_clearance": False,
                }

    bias = weapon_priority_bias or {}
    splash_mult = max(0.75, float(friendly_splash_penalty or 1.0))
    rpg_safe = traits.rpg_min_safe_dist * splash_mult
    smg_alt_safe = traits.smg_alt_min_safe_dist * splash_mult

    def pick(*roles: str, prefer_sr: bool = False, need_alt: bool = False, silenced_only: bool = False) -> dict[str, Any] | None:
        for r in roles:
            pool = [w for w in classified if w["role"] == r and w["has_ammo"]]
            if need_alt:
                pool = [w for w in pool if w["has_smg_alt"]]
            if silenced_only:
                pool = [w for w in pool if w.get("is_silenced")]
            if not pool:
                continue
            if prefer_sr and r == "sniper":
                pool.sort(key=lambda w: (not w["is_sr_weapon"], not w["is_crossbow"], -w["usable_ammo"]))
            elif r == "smg":
                pool.sort(key=lambda w: (w["class"] != "weapon_smg1", not w["has_smg_alt"], -w["usable_ammo"]))
            elif r == "ar2":
                pool.sort(key=lambda w: (w["class"] != "weapon_ar2", -w["usable_ammo"]))
            elif r == "rpg":
                pool.sort(key=lambda w: (w["class"] != "weapon_rpg", -w["usable_ammo"]))
            else:
                pool.sort(key=lambda w: -w["usable_ammo"])
            return pool[0]
        return None

    def make_choice(
        w: dict[str, Any],
        *,
        fire_mode: str = "primary",
        reason: str,
        event: str,
        reposition: str | None = None,
        safe_dist: float = 0.0,
        desired_weapon: str | None = None,
        want_splash_clearance: bool = False,
    ) -> dict[str, Any]:
        return {
            "class": w["class"],
            "name": w["name"],
            "role": w["role"],
            "fire_mode": fire_mode,
            "reason": reason,
            "event": event,
            "reposition": reposition,
            "safe_dist": safe_dist,
            "desired_weapon": desired_weapon or w["class"],
            "want_splash_clearance": want_splash_clearance,
        }

    # 0. Stealth mode (within <= 12m or head-on collision): prefer silenced/melee weapons
    if prefer_silenced:
        stealth_roles = tuple(bias.get("stealth") or ("melee", "pistol", "sniper", "smg"))
        silenced_w = pick(*stealth_roles, silenced_only=True)
        if silenced_w is None:
            silenced_pool = [w for w in classified if w["has_ammo"] and w.get("is_silenced")]
            if silenced_pool:
                silenced_w = silenced_pool[0]
        if silenced_w is not None:
            return make_choice(silenced_w, reason="stealth_silenced", event="stealth_headon")

    is_veh = is_vehicle_threat(target)
    is_heavy = is_veh or is_heavy_armored_target(target, traits)

    # 1. Vehicle OR heavy armor (standard caliber ineffective) -> RPG or explosives
    if is_heavy:
        ev_name = "vehicle_rpg" if is_veh else "heavy_armor_rpg"
        rpg_w = pick("rpg")
        if rpg_w:
            if dist >= rpg_safe:
                return make_choice(rpg_w, reason="vehicle_rpg" if is_veh else "heavy_armor_rpg", event=ev_name)
            if dist < 140.0:
                cover_fire = pick("ar2", "smg", "shotgun", "pistol", "melee")
                if cover_fire:
                    return make_choice(
                        cover_fire,
                        reason="vehicle_rpg_spacing" if is_veh else "heavy_armor_spacing",
                        event=ev_name,
                        reposition="back_for_splash",
                        safe_dist=rpg_safe,
                        desired_weapon=rpg_w["class"],
                        want_splash_clearance=True,
                    )
            return make_choice(
                rpg_w,
                reason="vehicle_rpg_backstep" if is_veh else "heavy_armor_backstep",
                event=ev_name,
                reposition="back_for_splash",
                safe_dist=rpg_safe,
                want_splash_clearance=True,
            )
        # Out of RPG rockets -> fall back to explosives (SMG grenade / AR2 combine ball / grenades)
        smg_alt_w = pick("smg", need_alt=True)
        if smg_alt_w and dist >= smg_alt_safe:
            return make_choice(smg_alt_w, fire_mode="alt", reason="heavy_armor_explosive", event=ev_name)
        ar2_alt_w = next((w for w in classified if w["role"] == "ar2" and w.get("has_ar2_alt")), None)
        if ar2_alt_w:
            return make_choice(ar2_alt_w, fire_mode="alt", reason="heavy_armor_explosive", event=ev_name)
        exp_w = pick("explosive")
        if exp_w:
            return make_choice(exp_w, reason="heavy_armor_explosive", event=ev_name)
        heavy_fb_roles = tuple(bias.get("heavy") or ("ar2", "sniper", "smg", "shotgun", "pistol", "melee"))
        fb = pick(*heavy_fb_roles) or classified[0]
        return make_choice(fb, reason="vehicle_no_rpg_fallback", event="hostile_aggro")

    # 2. Enemy crowd above threshold (strictly > 4 for J, 5+ targets) -> RPG and SMG alt-fire
    if enemy_count > traits.crowd_heavy_threshold:
        rpg_w = pick("rpg")
        smg_alt_w = pick("smg", need_alt=True)
        if rpg_w or smg_alt_w:
            if dist < smg_alt_safe:
                cqb_w = pick("shotgun", "smg", "ar2", "pistol", "melee") or classified[0]
                return make_choice(
                    cqb_w,
                    reason="crowd_spacing_for_splash",
                    event="crowd_heavy",
                    reposition="back_for_splash",
                    safe_dist=rpg_safe,
                    desired_weapon=(smg_alt_w or rpg_w)["class"],
                    want_splash_clearance=True,
                )
            if dist >= 850.0 and rpg_w and rpg_ready:
                return make_choice(rpg_w, reason="crowd_rpg", event="crowd_heavy")
            if smg_alt_w and smg_alt_ready:
                return make_choice(smg_alt_w, fire_mode="alt", reason="crowd_smg_alt", event="crowd_heavy")
            if rpg_w and dist >= rpg_safe:
                return make_choice(rpg_w, reason="crowd_rpg", event="crowd_heavy")
            if smg_alt_w:
                return make_choice(smg_alt_w, fire_mode="alt", reason="crowd_smg_alt", event="crowd_heavy")

    # 3. Long range -> weapon tagged "sr"/"sniper_rifle" or crossbow (or squad profile bias)
    if dist >= traits.long_range:
        long_roles = tuple(bias.get("long") or ("sniper",))
        sniper_w = pick(*long_roles, prefer_sr=True)
        if sniper_w:
            return make_choice(sniper_w, reason="long_range_sniper", event="sniper_engage")

    # 4. Close quarters -> shotgun (point-blank) and SMG (respecting squad profile bias)
    if dist <= traits.close_range:
        if dist <= traits.shotgun_range:
            cqb_roles = tuple(bias.get("cqb") or ("shotgun", "smg"))
        else:
            cqb_roles = tuple(bias.get("cqb_mid") or ("smg", "shotgun"))
        cqb = pick(*cqb_roles)
        if cqb:
            ev_r = f"cqb_{cqb['role']}"
            return make_choice(cqb, reason=ev_r, event="cqb_engage")

    # 5. Primary mid-range combat -> SMG (`smg`) or `AR2` (respecting squad profile bias)
    if dist <= traits.mid_ar2_range:
        mid_roles = tuple(bias.get("mid_close") or bias.get("mid") or ("smg", "ar2"))
    else:
        mid_roles = tuple(bias.get("mid_far") or bias.get("mid") or ("ar2", "smg"))
    prim = pick(*mid_roles)
    if prim:
        return make_choice(prim, reason="mid_primary", event="hostile_aggro")

    # 6. Any remaining fallback weapon with ammo
    fb = pick("shotgun", "sniper", "pistol", "rpg", "melee") or classified[0]
    return make_choice(fb, reason="ammo_fallback", event="hostile_aggro")


def compute_tactical_retreat_point(
    me: tuple[float, float, float],
    hazards: list[tuple[float, float, float]],
    safe_distance: float = 360.0,
) -> dict[str, float]:
    """Compute a calm tactical retreat point away from the threat centroid."""
    if not hazards:
        return _pos_dict((me[0] + safe_distance, me[1], me[2]))

    vx = 0.0
    vy = 0.0
    for hx, hy, hz in hazards:
        dx = me[0] - hx
        dy = me[1] - hy
        d = math.hypot(dx, dy)
        if d < 1e-3:
            vx += 1.0
        else:
            w = 1.0 / max(40.0, d)
            vx += (dx / d) * w
            vy += (dy / d) * w

    mag = math.hypot(vx, vy)
    base_ang = 0.0 if mag < 1e-6 else math.atan2(vy, vx)
    best_pt = (me[0] + math.cos(base_ang) * safe_distance, me[1] + math.sin(base_ang) * safe_distance, me[2])
    best_score = -1e18

    for k in range(16):
        ang = base_ang + (k * math.pi / 8.0)
        cand = (me[0] + math.cos(ang) * safe_distance, me[1] + math.sin(ang) * safe_distance, me[2])
        min_d = min(_dist2(cand, h) for h in hazards)
        penalty = abs(k - 8) if k > 8 else k
        score = min_d - penalty * 6.0
        if score > best_score:
            best_score = score
            best_pt = cand
    return _pos_dict(best_pt)


def classify_cover_surface(cover: dict[str, Any]) -> dict[str, Any]:
    """Classify a cover candidate into one of 5 surface categories:
    - full_protection: concrete, brick, stone, armored glass (impenetrable; armored glass preserves sightlines)
    - destructible: wood, crates, barricades, func_breakable (temporary cover)
    - concealment_only: bushes, foliage, cloth, smoke (visual concealment only, zero ballistic protection)
    - conditional_mesh: chainlink fence / grate (blocks ONLY melee slashes/stabs, not bullets)
    - conditional_contextual: ordinary thin glass or thin sheet metal (depends on threat type)
    """
    if not isinstance(cover, dict):
        return {
            "cover_type": "concealment_only",
            "blocks_ballistic": False,
            "blocks_blast": False,
            "blocks_melee": False,
            "blocks_vision": False,
            "is_armored_glass": False,
            "destructible": False,
            "durability": 0.0,
            "overhead_cover": False,
        }

    explicit = str(cover.get("cover_type") or "").strip().lower()
    mat = str(cover.get("material") or cover.get("surface_prop") or "").strip().lower()
    tex = str(cover.get("texture") or "").strip().lower()
    ent_cls = str(cover.get("entity_class") or "").strip().lower()
    mat_code = cover.get("mat_type")
    blob = " ".join(p for p in (explicit, mat, tex, ent_cls) if p)

    try:
        hp = float(cover.get("hp", 0.0) or 0.0)
    except (TypeError, ValueError):
        hp = 0.0
    overhead_cover = bool(cover.get("overhead_cover", False))

    is_armored_glass = bool(cover.get("is_armored_glass") or RE_COVER_ARMORED_GLASS.search(blob))
    if not explicit:
        has_surface_meta = bool(mat or tex or ent_cls or mat_code is not None)
        if RE_COVER_MESH.search(blob) or mat_code in (71, "grate"):
            explicit = "conditional_mesh"
        elif is_armored_glass:
            explicit = "full_protection"
        elif RE_COVER_CONCEALMENT.search(blob) or mat_code in (79, "foliage"):
            explicit = "concealment_only"
        elif cover.get("destructible") or ("func_breakable" in ent_cls) or (hp > 0 and ("prop_physics" in ent_cls or RE_COVER_DESTRUCTIBLE.search(blob))) or RE_COVER_DESTRUCTIBLE.search(blob) or mat_code in (87, 76, 84, "wood", "plastic", "tile"):
            explicit = "destructible"
        elif "glass" in blob or "стекл" in blob or mat_code in (89, "glass"):
            explicit = "conditional_contextual"
        elif RE_COVER_FULL.search(blob) or cover.get("is_world") or mat_code in (67, 68, 77, 78, "concrete", "brick", "metal"):
            explicit = "full_protection"
        elif not has_surface_meta and cover.get("blocked"):
            explicit = "full_protection"
        elif cover.get("blocked"):
            explicit = "full_protection"
        else:
            explicit = "concealment_only"

    if explicit == "full_protection":
        return {
            "cover_type": "full_protection",
            "blocks_ballistic": True,
            "blocks_blast": True,
            "blocks_melee": True,
            "blocks_vision": not is_armored_glass,
            "is_armored_glass": is_armored_glass,
            "destructible": False,
            "durability": 1.0,
            "overhead_cover": overhead_cover,
        }
    if explicit == "destructible":
        dur = max(0.2, min(0.85, (hp / 150.0) if hp > 0 else 0.55))
        return {
            "cover_type": "destructible",
            "blocks_ballistic": True,
            "blocks_blast": False,
            "blocks_melee": True,
            "blocks_vision": not bool(cover.get("transparent", False)),
            "is_armored_glass": False,
            "destructible": True,
            "durability": round(dur, 2),
            "overhead_cover": overhead_cover,
        }
    if explicit == "conditional_mesh":
        return {
            "cover_type": "conditional_mesh",
            "blocks_ballistic": False,
            "blocks_blast": False,
            "blocks_melee": True,
            "blocks_vision": False,
            "is_armored_glass": False,
            "destructible": False,
            "durability": 0.65,
            "overhead_cover": False,
        }
    if explicit == "conditional_contextual":
        thin_metal = "sheet" in blob or "tin" in blob or "жесть" in blob or (mat_code in (77, "metal") and hp > 0)
        return {
            "cover_type": "conditional_contextual",
            "blocks_ballistic": thin_metal,
            "blocks_blast": False,
            "blocks_melee": True,
            "blocks_vision": thin_metal,
            "is_armored_glass": False,
            "destructible": not thin_metal,
            "durability": 0.45 if thin_metal else 0.25,
            "overhead_cover": overhead_cover,
        }
    # concealment_only
    return {
        "cover_type": "concealment_only",
        "blocks_ballistic": False,
        "blocks_blast": False,
        "blocks_melee": False,
        "blocks_vision": True,
        "is_armored_glass": False,
        "destructible": False,
        "durability": 0.0,
        "overhead_cover": False,
    }


def evaluate_cover_for_scenario(
    cover: dict[str, Any],
    threat_profile: dict[str, Any] | None = None,
) -> tuple[bool, float, dict[str, Any]]:
    """Evaluate whether a cover candidate is effective against the active threat profile (ballistic, blast, air, melee)."""
    meta = classify_cover_surface(cover)
    tp = threat_profile or {}
    dmg_kind = str(tp.get("damage_kind") or "ballistic").lower()
    has_air = bool(tp.get("has_air_threat", False) or dmg_kind == "aerial")
    has_heavy = bool(tp.get("has_heavy_fire", False) or dmg_kind in ("explosive", "aerial"))
    sustained = bool(tp.get("sustained_suppression", False))

    ctype = meta["cover_type"]
    effective = False
    score = 0.0

    if not cover.get("blocked") and ctype not in ("full_protection", "conditional_mesh"):
        return False, -400.0, meta

    if ctype == "full_protection":
        effective = bool(cover.get("blocked", True))
        score = 1100.0 if effective else -200.0
        if effective and meta["is_armored_glass"]:
            score += 90.0  # Impenetrable while maintaining visual battlefield awareness
        if has_air:
            if meta["overhead_cover"]:
                score += 450.0
            elif "overhead_cover" in cover:
                score -= 350.0
    elif ctype == "destructible":
        if dmg_kind == "explosive" or has_heavy or has_air:
            effective = False
            score = -320.0
        elif sustained:
            effective = False
            score = -180.0
        else:
            effective = bool(cover.get("blocked", True))
            score = 420.0 * meta["durability"] if effective else -200.0
    elif ctype == "conditional_mesh":
        # Chainlink mesh: blocks ONLY melee attacks, useless against bullets/explosions/air threats
        if dmg_kind == "melee" and not has_heavy and not has_air:
            effective = True
            score = 650.0
        else:
            effective = False
            score = -350.0
    elif ctype == "conditional_contextual":
        if dmg_kind == "melee":
            effective = True
            score = 300.0
        elif meta["blocks_ballistic"] and not has_heavy and not has_air:
            effective = True
            score = 360.0
        else:
            effective = False
            score = -250.0
    else:
        # concealment_only: blocks sightlines only, provides no damage protection
        effective = False
        score = -250.0 if (has_heavy or sustained or dmg_kind != "melee") else -120.0

    return effective, score, meta


def select_cover_point(
    me: tuple[float, float, float],
    threats: list[tuple[float, float, float]],
    cover_candidates: list[dict[str, Any]] | None = None,
    prefer_pos: tuple[float, float, float] | None = None,
    safe_distance: float = 320.0,
    threat_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Select the best real cover spot considering surface material and threat profile."""
    valid_cands: list[dict[str, Any]] = []
    for c in (cover_candidates or []):
        if isinstance(c, dict) and c.get("pos") is not None:
            valid_cands.append(c)

    if valid_cands:
        evaluated: list[tuple[bool, float, dict[str, Any], dict[str, Any]]] = []
        for c in valid_cands:
            eff, mat_score, meta = evaluate_cover_for_scenario(c, threat_profile)
            evaluated.append((eff, mat_score, meta, c))

        eff_pool = [item for item in evaluated if item[0]]
        if eff_pool:
            best_tuple = eff_pool[0]
            best_score = -1e18
            for eff, mat_score, meta, c in eff_pool:
                pt = _pos_tuple(c["pos"])
                my_d = float(c.get("dist") if c.get("dist") is not None else _dist3(me, pt))
                min_th = min((_dist3(pt, t) for t in threats), default=400.0)
                score = mat_score + min(min_th, 650.0) * 0.65 - my_d * 1.15
                if c.get("crouch"):
                    score += 45.0
                if prefer_pos is not None:
                    adm_d = _dist3(pt, prefer_pos)
                    score -= min(adm_d, 900.0) * 0.25
                if score > best_score:
                    best_score = score
                    best_tuple = (eff, mat_score, meta, c)
            _, _, best_meta, best_c = best_tuple
            return {
                "pos": _pos_dict(_pos_tuple(best_c["pos"])),
                "crouch": bool(best_c.get("crouch", False)),
                "blocked": bool(best_c.get("blocked", False)),
                "effective_cover": True,
                **best_meta,
            }

        # If no candidate offers real protection (e.g., only chainlink fence under gunfire), break distance
        best_meta = evaluated[0][2]
        fallback_pos = compute_tactical_retreat_point(me, threats, safe_distance=safe_distance)
        return {
            "pos": fallback_pos,
            "crouch": False,
            "blocked": False,
            "effective_cover": False,
            "cover_type": best_meta["cover_type"],
            "blocks_ballistic": False,
            "blocks_blast": False,
            "blocks_melee": best_meta["blocks_melee"],
            "blocks_vision": False,
            "is_armored_glass": False,
            "destructible": False,
            "overhead_cover": False,
        }

    fallback_pos = compute_tactical_retreat_point(me, threats, safe_distance=safe_distance)
    return {
        "pos": fallback_pos,
        "crouch": True,
        "blocked": False,
        "effective_cover": False,
        "cover_type": "concealment_only",
        "blocks_ballistic": False,
        "blocks_blast": False,
        "blocks_melee": False,
        "blocks_vision": False,
        "is_armored_glass": False,
        "destructible": False,
        "overhead_cover": False,
    }


def compute_ammo_status(
    weapons: list[dict[str, Any]],
    traits: JGModTraits = DEFAULT_TRAITS,
) -> dict[str, Any]:
    """Track remaining ammunition ratio and <15-20% low-ammo thresholds (Low Ammo Protocol)."""
    classified = [classify_weapon(w) for w in (weapons or []) if isinstance(w, dict)]
    ranged = [w for w in classified if w["role"] not in ("melee", "explosive")]
    if not ranged:
        return {
            "low_ammo": False,
            "critical_ammo": False,
            "ratio": 1.0,
            "depleted_roles": [],
            "need_rpg_ammo": False,
        }

    primary_pool = [w for w in ranged if w["role"] in ("smg", "ar2", "shotgun")] or ranged
    p_usable = sum(w["usable_ammo"] for w in primary_pool)
    p_max = sum(max(1, w["max_ammo1"]) for w in primary_pool)
    primary_ratio = float(p_usable) / float(max(1, p_max))

    all_usable = sum(w["usable_ammo"] for w in ranged)
    all_max = sum(max(1, w["max_ammo1"]) for w in ranged)
    overall_ratio = float(all_usable) / float(max(1, all_max))

    ratio = min(primary_ratio, overall_ratio)
    depleted_roles = sorted({w["role"] for w in ranged if w["ammo_ratio"] < traits.low_ammo_threshold or not w["has_ammo"]})
    need_rpg_ammo = any(w["role"] == "rpg" and w["usable_ammo"] <= 0 for w in ranged)

    return {
        "low_ammo": ratio < traits.low_ammo_threshold,
        "critical_ammo": ratio < traits.critical_ammo_threshold,
        "ratio": round(ratio, 3),
        "primary_ratio": round(primary_ratio, 3),
        "depleted_roles": depleted_roles,
        "need_rpg_ammo": need_rpg_ammo,
    }


def select_ammo_source(
    me: tuple[float, float, float],
    ammo_sources: list[dict[str, Any]] | None,
    threats: list[tuple[float, float, float]],
    traits: JGModTraits = DEFAULT_TRAITS,
) -> dict[str, Any] | None:
    """Choose the best ammo crate (`item_ammo_crate`) or ammo pickup within search range."""
    best: dict[str, Any] | None = None
    best_score = -1e18
    for src in (ammo_sources or []):
        if not isinstance(src, dict) or src.get("pos") is None:
            continue
        cls = str(src.get("class") or "").strip().lower()
        kind = str(src.get("kind") or "").strip().lower()
        pt = _pos_tuple(src.get("pos"))
        dist = _ent_dist(src, me)
        if dist > traits.ammo_search_radius:
            continue
        is_crate = (kind == "crate") or ("crate" in cls)
        score = (600.0 if is_crate else 250.0) - dist * 0.8
        if threats:
            min_th = min(_dist3(pt, t) for t in threats)
            if min_th < 180.0:
                score -= (180.0 - min_th) * 2.5
        if score > best_score:
            best_score = score
            best = {
                "id": src.get("id"),
                "class": cls or "item_ammo_crate",
                "kind": "crate" if is_crate else (kind or "pickup"),
                "pos": _pos_dict(pt),
                "dist": round(dist, 1),
                "use_interact": is_crate,
            }
    return best


def find_ally_needing_rescue(
    me: tuple[float, float, float],
    allies: list[dict[str, Any]] | None,
    hostiles: list[dict[str, Any]],
    traits: JGModTraits = DEFAULT_TRAITS,
) -> dict[str, Any] | None:
    """Human rescue protocol: locate a downed or critically injured player within 80 m (4200 units)."""
    cands: list[tuple[float, dict[str, Any]]] = []
    for ally in (allies or []):
        if not isinstance(ally, dict) or ally.get("alive") is False:
            continue
        if ally.get("pos") is None:
            continue
        pt = _pos_tuple(ally.get("pos"))
        dist = _ent_dist(ally, me)
        if dist > traits.rescue_radius_units:
            continue
        downed = bool(ally.get("downed") or ally.get("incapacitated"))
        crit_dmg = bool(ally.get("critical_damage"))
        hp_raw = ally.get("hp")
        needs = downed or crit_dmg
        hp_val = 100.0
        if hp_raw is not None:
            try:
                hp_val = float(hp_raw)
                max_hp = max(1.0, float(ally.get("max_hp", 100.0) or 100.0))
                if hp_val <= traits.rescue_critical_hp or (hp_val / max_hp) <= traits.rescue_critical_ratio:
                    needs = True
            except (TypeError, ValueError):
                pass
        if not needs:
            continue

        is_admin = bool(ally.get("is_admin", True))
        score = dist - (2500.0 if downed else 0.0) - (800.0 if is_admin else 0.0) - max(0.0, 50.0 - hp_val) * 15.0
        cands.append((score, {
            "id": ally.get("id"),
            "name": str(ally.get("name") or "Player"),
            "pos": pt,
            "dist": dist,
            "hp": hp_val,
            "downed": downed,
            "is_admin": is_admin,
        }))

    if not cands:
        return None
    cands.sort(key=lambda item: item[0])
    chosen = cands[0][1]
    ap = chosen["pos"]

    if chosen["downed"] or not hostiles:
        shield_pos = _pos_dict(ap)
    else:
        # Position between the injured ally and the primary threat to shield them with body and fire
        tp = _pos_tuple(hostiles[0].get("pos"))
        dx, dy = tp[0] - ap[0], tp[1] - ap[1]
        mag = math.hypot(dx, dy)
        if mag > 1e-3:
            shield_pos = _pos_dict((ap[0] + (dx / mag) * 75.0, ap[1] + (dy / mag) * 75.0, ap[2]))
        else:
            shield_pos = _pos_dict(ap)

    return {
        "id": chosen["id"],
        "name": chosen["name"],
        "pos": _pos_dict(ap),
        "shield_pos": shield_pos,
        "dist": round(chosen["dist"], 1),
        "hp": chosen["hp"],
        "downed": chosen["downed"],
        "revive": chosen["downed"],
    }


def evaluate_obstacle_parkour(
    nav_probe: dict[str, Any] | None,
    me: tuple[float, float, float],
    goal_pos: tuple[float, float, float] | None = None,
    traits: JGModTraits = DEFAULT_TRAITS,
    unit_scale: str = "units",
) -> dict[str, Any] | None:
    """Spatial navigation and parkour evaluator: obstacle height checks, crouch-jump, and ladders."""
    if not isinstance(nav_probe, dict) or not nav_probe:
        return None

    scale_to_units = SOURCE_UNITS_PER_METER if unit_scale == "meters" else 1.0
    on_ladder = bool(nav_probe.get("on_ladder", False))
    ladder = nav_probe.get("ladder") if isinstance(nav_probe.get("ladder"), dict) else None
    try:
        goal_z = float(nav_probe.get("goal_z")) if nav_probe.get("goal_z") is not None else (goal_pos[2] if goal_pos is not None else me[2])
    except (TypeError, ValueError):
        goal_z = me[2]

    # 1. Ladders
    ladder_dist_u = float((ladder or {}).get("dist", 999.0) or 999.0) * scale_to_units
    delta_z_u = abs(goal_z - me[2]) * scale_to_units
    if on_ladder or (ladder is not None and ladder_dist_u <= 180.0 and delta_z_u >= 48.0):
        direction = "up" if goal_z >= me[2] else "down"
        pitch = -45.0 if direction == "up" else 45.0
        top_z = float((ladder or {}).get("top_z", me[2] + (120.0 / scale_to_units)) or (me[2] + (120.0 / scale_to_units)))
        dismount_jump = bool(on_ladder and direction == "up" and ((top_z - me[2]) * scale_to_units) <= 28.0)
        return {
            "type": "parkour_nav",
            "maneuver": "climb_ladder",
            "direction": direction,
            "pitch": pitch,
            "ladder_pos": _pos_dict(_pos_tuple((ladder or {}).get("pos") or me)),
            "use_attach": not on_ladder,
            "dismount_jump": dismount_jump,
            "crouch": False,
            "jump": dismount_jump,
        }

    try:
        if nav_probe.get("obstacle_height_meters") is not None:
            obs_h = float(nav_probe["obstacle_height_meters"]) * SOURCE_UNITS_PER_METER
        else:
            obs_h = float(nav_probe.get("obstacle_height", 0.0) or 0.0) * scale_to_units
    except (TypeError, ValueError):
        obs_h = 0.0
    try:
        if nav_probe.get("obstacle_dist_meters") is not None:
            obs_d = float(nav_probe["obstacle_dist_meters"]) * SOURCE_UNITS_PER_METER
        else:
            obs_d = float(nav_probe.get("obstacle_dist", 999.0) or 999.0) * scale_to_units
    except (TypeError, ValueError):
        obs_d = 999.0
    try:
        gap_under = float(nav_probe.get("gap_under", 0.0) or 0.0) * scale_to_units
    except (TypeError, ValueError):
        gap_under = 0.0

    top_clear = bool(nav_probe.get("top_clear", True))
    low_ceiling = bool(nav_probe.get("low_ceiling", False))

    # 2. Low clearance / crouch under obstacle
    if low_ceiling or (gap_under >= 38.0 and obs_h <= 0.0):
        return {
            "type": "parkour_nav",
            "maneuver": "crouch_under",
            "obstacle_height": round(obs_h, 2),
            "crouch": True,
            "jump": False,
            "hold_crouch_sec": 0.4,
        }

    # 3. Evaluate obstacle height ahead (step / jump / crouch-jump / detour)
    if obs_h > 0.0 and obs_d <= 90.0:
        if obs_h <= traits.parkour_step_height:
            return {
                "type": "parkour_nav",
                "maneuver": "walk_step",
                "obstacle_height": round(obs_h, 2),
                "crouch": False,
                "jump": False,
            }
        if obs_h <= traits.parkour_jump_height and top_clear:
            return {
                "type": "parkour_nav",
                "maneuver": "jump",
                "obstacle_height": round(obs_h, 2),
                "crouch": False,
                "jump": True,
            }
        if obs_h <= traits.parkour_crouch_jump_height and top_clear:
            return {
                "type": "parkour_nav",
                "maneuver": "crouch_jump",
                "obstacle_height": round(obs_h, 2),
                "crouch": True,
                "jump": True,
                "hold_crouch_sec": 0.45,
            }
        return {
            "type": "parkour_nav",
            "maneuver": "detour",
            "obstacle_height": round(obs_h, 2),
            "crouch": False,
            "jump": False,
        }

    return None


def _norm_order(raw: Any) -> str:
    return re.sub(r"\s+", "_", str(raw or "").strip().lower().replace("ё", "е"))


def resolve_mission_mode(state: dict[str, Any], current_mode: str = "loud") -> tuple[str, str | None, bool]:
    """Stealth/Loud mode switch with instant restriction reset on player order or assault start."""
    prev_mode = "stealth" if str(current_mode or "loud").strip().lower() == "stealth" else "loud"
    order = _norm_order(state.get("player_order") or state.get("order"))

    assault_triggered = bool(
        state.get("assault_active")
        or state.get("alarm_triggered")
        or state.get("loud_alert")
        or state.get("police_assault")
        or state.get("stealth_broken")
        or state.get("enemy_fired_alarm")
    )

    explicit_mode: str | None = None
    if state.get("mission_mode") is not None:
        mm = str(state.get("mission_mode") or "").strip().lower()
        if mm in ("stealth", "quiet", "silent"):
            explicit_mode = "stealth"
        elif mm in ("loud", "assault"):
            explicit_mode = "loud"
    elif "stealth" in state and state.get("stealth") is not None:
        explicit_mode = "stealth" if bool(state.get("stealth")) else "loud"

    was_stealth = (prev_mode == "stealth") or (explicit_mode == "stealth")

    # Instant stealth restriction reset on assault/alarm start or explicit player order
    if assault_triggered:
        return "loud", ("assault_started" if was_stealth else None), was_stealth
    if order in LOUD_ORDERS:
        return "loud", ("player_order" if was_stealth else None), was_stealth
    if order in STEALTH_ORDERS:
        return "stealth", None, False

    if explicit_mode is not None:
        return explicit_mode, ("mode_switch" if (prev_mode == "stealth" and explicit_mode == "loud") else None), (prev_mode == "stealth" and explicit_mode == "loud")
    return prev_mode, None, False


def evaluate_stealth_fire_gate(
    target: dict[str, Any] | None,
    dist: float,
    *,
    mission_mode: str,
    unit_scale: str = "units",
    traits: JGModTraits = DEFAULT_TRAITS,
) -> dict[str, Any]:
    """Enforce hard fire block beyond 12m in stealth mode (except imminent head-on collisions)."""
    if target is None:
        return {
            "allowed": True,
            "blocked": False,
            "reason": "no_target",
            "dist_meters": 0.0,
            "max_fire_meters": traits.stealth_max_fire_meters,
            "head_on_collision": False,
        }

    if target.get("dist_meters") is not None:
        try:
            dist_m = float(target["dist_meters"])
        except (TypeError, ValueError):
            dist_m = float(dist) / SOURCE_UNITS_PER_METER
    elif unit_scale == "meters":
        dist_m = float(dist)
    else:
        dist_m = float(dist) / SOURCE_UNITS_PER_METER

    facing_bot = target.get("facing_bot") is not False
    approaching = target.get("approaching") is not False
    head_on = bool(
        target.get("head_on_collision")
        or target.get("imminent_collision")
        or (dist_m <= traits.stealth_headon_meters and facing_bot and approaching)
    )

    if mission_mode != "stealth":
        return {
            "allowed": True,
            "blocked": False,
            "reason": "loud_mode",
            "dist_meters": round(dist_m, 2),
            "max_fire_meters": traits.stealth_max_fire_meters,
            "head_on_collision": head_on,
        }

    if head_on:
        return {
            "allowed": True,
            "blocked": False,
            "reason": "stealth_headon_collision",
            "dist_meters": round(dist_m, 2),
            "max_fire_meters": traits.stealth_max_fire_meters,
            "head_on_collision": True,
        }

    if dist_m > traits.stealth_max_fire_meters:
        return {
            "allowed": False,
            "blocked": True,
            "reason": "stealth_range_block_gt_12m",
            "dist_meters": round(dist_m, 2),
            "max_fire_meters": traits.stealth_max_fire_meters,
            "head_on_collision": False,
        }

    return {
        "allowed": True,
        "blocked": False,
        "reason": "stealth_close_le_12m",
        "dist_meters": round(dist_m, 2),
        "max_fire_meters": traits.stealth_max_fire_meters,
        "head_on_collision": False,
    }


def evaluate_loot_and_extraction(
    me: tuple[float, float, float],
    state: dict[str, Any],
    allies: list[dict[str, Any]],
    hostiles: list[dict[str, Any]],
    traits: JGModTraits = DEFAULT_TRAITS,
    *,
    unit_scale: str = "units",
    extracting_state: bool = False,
    mission_mode: str = "loud",
) -> dict[str, Any] | None:
    """Loot/bag transport loop until an extraction order or player entry into the extraction zone."""
    order = _norm_order(state.get("player_order") or state.get("order"))
    zone_raw = state.get("extraction_zone") if isinstance(state.get("extraction_zone"), dict) else None
    drop_raw = (
        state.get("drop_zone")
        if isinstance(state.get("drop_zone"), dict)
        else (state.get("van_pos") if isinstance(state.get("van_pos"), dict) else state.get("secure_zone"))
    )
    if isinstance(drop_raw, dict) and "pos" in drop_raw:
        drop_pt: tuple[float, float, float] | None = _pos_tuple(drop_raw.get("pos"))
    elif isinstance(drop_raw, (dict, list, tuple)):
        drop_pt = _pos_tuple(drop_raw)
    else:
        drop_pt = None

    default_zone_r = traits.extraction_zone_radius_meters if unit_scale == "meters" else traits.extraction_zone_radius
    interact_d = traits.loot_interact_dist_meters if unit_scale == "meters" else traits.loot_interact_dist

    zone_pt: tuple[float, float, float] | None = None
    zone_r = default_zone_r
    if zone_raw is not None:
        zone_pt = _pos_tuple(zone_raw.get("pos") if "pos" in zone_raw else zone_raw)
        try:
            if zone_raw.get("radius") is not None:
                zone_r = float(zone_raw["radius"])
        except (TypeError, ValueError):
            zone_r = default_zone_r

    carried_raw = state.get("carried_bag")
    carrying_bag = bool(state.get("carrying_bag") or isinstance(carried_raw, dict))
    bag_kind = (
        str(carried_raw.get("kind") or carried_raw.get("name") or "loot_bag")
        if isinstance(carried_raw, dict)
        else str(state.get("bag_kind") or "loot_bag")
    )

    # 1. Check extraction triggers: player extract order OR ally inside the extraction zone
    extract_trigger: str | None = None
    if order in EXTRACT_ORDERS or state.get("extract_ordered") is True:
        extract_trigger = "player_order_extract"
    elif state.get("player_in_extraction") is True:
        extract_trigger = "player_in_extraction_zone"
    elif zone_pt is not None and allies:
        for ally in allies:
            if ally.get("alive") is False or ally.get("pos") is None:
                continue
            if _dist3(_pos_tuple(ally.get("pos")), zone_pt) <= zone_r:
                extract_trigger = "player_in_extraction_zone"
                break
    elif extracting_state and order not in LOOT_ORDERS and state.get("extract_ordered") is not False:
        extract_trigger = "extract_active"

    if extract_trigger is not None:
        target_pt = zone_pt or drop_pt or (_pos_tuple(allies[0].get("pos")) if allies and allies[0].get("pos") is not None else me)
        d_zone = _dist3(me, target_pt)
        return {
            "phase": "extract",
            "action_type": "extract_to_zone",
            "trigger": extract_trigger,
            "abort_loot": True,
            "carrying_bag": carrying_bag,
            "bag_kind": bag_kind if carrying_bag else "",
            "target": _pos_dict(target_pt),
            "dist": round(d_zone, 2),
            "in_zone": d_zone <= zone_r,
        }

    # 2. If already carrying a bag -> deliver and drop at the drop zone / van
    if carrying_bag:
        dest_pt = drop_pt or zone_pt
        if dest_pt is not None:
            d_drop = _dist3(me, dest_pt)
            at_drop = d_drop <= interact_d
            return {
                "phase": "deliver_loot",
                "action_type": "drop_loot" if at_drop else "deliver_loot",
                "trigger": "carrying_bag",
                "abort_loot": False,
                "carrying_bag": True,
                "bag_kind": bag_kind,
                "target": _pos_dict(dest_pt),
                "dist": round(d_drop, 2),
                "interact": at_drop,
            }

    # 3. Search for unsecured valuables/loot bags to pick up
    loot_items = state.get("loot_bags")
    if not isinstance(loot_items, list):
        loot_items = state.get("valuables") if isinstance(state.get("valuables"), list) else state.get("loot_points")
    if not isinstance(loot_items, list) or not loot_items:
        return None

    best_item: dict[str, Any] | None = None
    best_score = -1e18
    for raw in loot_items:
        if not isinstance(raw, dict):
            continue
        if raw.get("secured") or raw.get("collected") or raw.get("carried"):
            continue
        if raw.get("pos") is None:
            continue
        pt = _pos_tuple(raw.get("pos"))
        d = _ent_dist(raw, me)
        try:
            val = float(raw.get("value", 100.0) or 100.0)
        except (TypeError, ValueError):
            val = 100.0
        score = min(val, 1000.0) * 0.15 - d
        if mission_mode == "stealth" and hostiles:
            min_h = min(_dist3(pt, _pos_tuple(h.get("pos"))) for h in hostiles)
            danger_r = 4.0 if unit_scale == "meters" else 210.0
            if min_h < danger_r:
                score -= (danger_r - min_h) * 4.0
        if score > best_score:
            best_score = score
            best_item = {
                "phase": "pickup_loot",
                "action_type": "pickup_loot",
                "trigger": "loot_available",
                "abort_loot": False,
                "carrying_bag": False,
                "bag_id": raw.get("id"),
                "bag_kind": str(raw.get("kind") or raw.get("name") or "valuable"),
                "target": _pos_dict(pt),
                "dist": round(d, 2),
                "interact": d <= interact_d,
            }
    return best_item


def _build_threat_profile(
    hostiles: list[dict[str, Any]],
    explosives: list[dict[str, Any]],
    suppression: dict[str, Any] | None,
) -> dict[str, Any]:
    """Classify the active threat profile (ballistic, explosive, aerial, pure melee, sustained suppression)."""
    has_air = any(bool(h.get("_is_air")) for h in hostiles)
    has_explosive = bool(explosives) or any(bool(h.get("_is_vehicle")) for h in hostiles)

    sup = suppression if isinstance(suppression, dict) else {}
    sup_dur = float(sup.get("duration", 0.0) or 0.0)
    sup_lvl = float(sup.get("level", 0.0) or 0.0)
    sup_dmg = float(sup.get("recent_damage", 0.0) or 0.0)
    sustained = bool(sup.get("active", False)) or sup_dur >= 1.6 or (sup_lvl >= 0.65 and sup_dmg >= 12.0)

    def _is_melee_unit(h: dict[str, Any]) -> bool:
        if h.get("damage_kind") == "melee" or h.get("is_melee_only"):
            return True
        if h.get("damage_kind") in ("ballistic", "explosive", "aerial"):
            return False
        if h.get("_is_vehicle") or h.get("_is_air"):
            return False
        cls = str(h.get("class") or "").lower()
        return bool(cls and RE_MELEE_ONLY_NPC.search(cls))

    all_melee = bool(hostiles) and all(_is_melee_unit(h) for h in hostiles)
    if has_explosive and not has_air:
        damage_kind = "explosive"
    elif has_air:
        damage_kind = "aerial"
    elif all_melee:
        damage_kind = "melee"
    else:
        damage_kind = "ballistic"

    return {
        "damage_kind": damage_kind,
        "has_air_threat": has_air,
        "has_heavy_fire": has_air or has_explosive or len(hostiles) >= 3 or sustained,
        "sustained_suppression": sustained,
        "suppression_duration": sup_dur,
        "suppression_level": sup_lvl,
        "suppression_damage": sup_dmg,
    }


class JGModAI:
    """Tactical decision finite-state machine for J (and cloned squad profiles V/N/Cyn) in Garry's Mod and PAYDAY 2."""

    def __init__(
        self,
        traits: JGModTraits = DEFAULT_TRAITS,
        *,
        agent_id: str = "J",
        weapon_priority_bias: dict[str, list[str]] | None = None,
        cover_penalty_scale: float = 1.0,
        risk_tolerance: float = 0.45,
        friendly_splash_penalty: float = 1.0,
        deviance_rate: float = 1.0,
        base_acceptance: float = 25.0,
        default_mission_mode: str = "loud",
    ) -> None:
        self.traits = traits
        self.agent_id = str(agent_id or "J")
        self.weapon_priority_bias = dict(weapon_priority_bias) if weapon_priority_bias else {}
        self.cover_penalty_scale = max(0.25, float(cover_penalty_scale or 1.0))
        self.risk_tolerance = max(0.0, min(1.0, float(risk_tolerance)))
        self.friendly_splash_penalty = max(0.75, float(friendly_splash_penalty or 1.0))
        self.deviance_rate = max(0.2, float(deviance_rate or 1.0))
        self.base_acceptance = max(0.0, min(100.0, float(base_acceptance)))
        self._default_mission_mode = "stealth" if str(default_mission_mode).lower() == "stealth" else "loud"
        self.lock = threading.RLock()
        self._last_say: dict[str, float] = {}
        self._prev_raining: bool = False
        self._prev_thundering: bool = False
        self._paused_reason: str | None = None
        self._last_mode: str = "idle"
        self._last_enemy_count: int = 0
        self._mission_mode: str = self._default_mission_mode
        self._extracting: bool = False
        self._relax_active: bool = False
        self._relax_anchor: tuple[float, float, float] | None = None
        self._last_damage_at: float = -1e9
        self._closest_enemy_meters: float = 999.0
        self._stats: dict[str, int] = {
            "ticks": 0,
            "combat_engagements": 0,
            "admin_protections": 0,
            "vehicle_rpg_calls": 0,
            "crowd_heavy_calls": 0,
            "sniper_engagements": 0,
            "cover_reloads": 0,
            "tactical_repositions": 0,
            "blast_evades": 0,
            "rescue_calls": 0,
            "low_ammo_calls": 0,
            "heavy_armor_calls": 0,
            "suppression_evades": 0,
            "parkour_maneuvers": 0,
            "stealth_blocks": 0,
            "stealth_headon_takedowns": 0,
            "stealth_to_loud_switches": 0,
            "loot_actions": 0,
            "extractions": 0,
            "relax_sessions": 0,
            "relax_interrupts": 0,
        }

    def set_mission_mode(self, mode: str) -> str:
        with self.lock:
            norm_m = "stealth" if str(mode or "").strip().lower() in STEALTH_ORDERS else "loud"
            if self._mission_mode == "stealth" and norm_m == "loud":
                self._stats["stealth_to_loud_switches"] += 1
            self._mission_mode = norm_m
            return self._mission_mode

    def order_extract(self, active: bool = True) -> bool:
        with self.lock:
            self._extracting = bool(active)
            if self._extracting and self._relax_active:
                self._relax_active = False
                self._stats["relax_interrupts"] += 1
            return self._extracting

    def record_damage(self, amount: float = 1.0, *, now: float | None = None) -> bool:
        """Record incoming damage: updates the 3-second damage window and interrupts resting."""
        ts = time.time() if now is None else float(now)
        with self.lock:
            if float(amount or 0.0) <= 0.0:
                return False
            self._last_damage_at = ts
            if self._relax_active:
                self._relax_active = False
                self._relax_anchor = None
                self._stats["relax_interrupts"] += 1
                return True
            return False

    def has_recent_damage(self, now: float | None = None) -> bool:
        ts = time.time() if now is None else float(now)
        with self.lock:
            dt = ts - self._last_damage_at
            return 0.0 <= dt <= self.traits.resting_damage_window_sec

    def has_close_enemy(self) -> bool:
        with self.lock:
            return self._last_enemy_count > 0 and self._closest_enemy_meters < self.traits.resting_close_enemy_meters

    def can_enter_relax(self, now: float | None = None) -> tuple[bool, str]:
        with self.lock:
            if self.has_recent_damage(now):
                return False, "recent_damage"
            if self.has_close_enemy():
                return False, "enemy_close_lt_10m"
            return True, "ok"

    def is_in_active_combat(self) -> bool:
        with self.lock:
            return (
                self._last_enemy_count > 0
                or self._last_mode in (
                    "combat_tactical", "tactical_reposition", "suppression_evade",
                    "rescue_ally", "tactical_blast_retreat", "tactical_cover_reload",
                )
            )

    def set_relax(
        self,
        active: bool,
        *,
        in_combat: bool | None = None,
        recent_damage: bool | None = None,
        close_enemy: bool | None = None,
        now: float | None = None,
    ) -> tuple[bool, str]:
        with self.lock:
            if not active:
                was = self._relax_active
                self._relax_active = False
                self._relax_anchor = None
                if was:
                    self._stats["relax_interrupts"] += 1
                return True, "stopped"
            dmg_block = self.has_recent_damage(now) if recent_damage is None else bool(recent_damage)
            close_block = self.has_close_enemy() if close_enemy is None else bool(close_enemy)
            if dmg_block:
                self._relax_active = False
                return False, "recent_damage"
            if close_block:
                self._relax_active = False
                return False, "enemy_close_lt_10m"
            if in_combat is True:
                self._relax_active = False
                return False, "in_combat"
            self._relax_active = True
            self._extracting = False
            self._paused_reason = None
            self._stats["relax_sessions"] += 1
            return True, "resting"

    def clear_combat_cache(self) -> None:
        """Clear stale combat cache (enemies, distance, damage window, combat mode) without touching stats or resting."""
        with self.lock:
            self._last_enemy_count = 0
            self._closest_enemy_meters = 999.0
            self._last_damage_at = -1e9
            if not self._relax_active:
                self._last_mode = "idle"

    def reset(self) -> None:
        with self.lock:
            self._last_say.clear()
            self._prev_raining = False
            self._prev_thundering = False
            self._paused_reason = None
            self._last_mode = "idle"
            self._last_enemy_count = 0
            self._mission_mode = self._default_mission_mode
            self._extracting = False
            self._relax_active = False
            self._relax_anchor = None
            self._last_damage_at = -1e9
            self._closest_enemy_meters = 999.0
            for k in self._stats:
                self._stats[k] = 0

    def status(self) -> dict[str, Any]:
        with self.lock:
            return {
                "agent": self.agent_id,
                "mode": self._last_mode,
                "mission_mode": self._mission_mode,
                "extracting": self._extracting,
                "relax_active": self._relax_active,
                "resting": self._relax_active,
                "closest_enemy_meters": round(self._closest_enemy_meters, 2),
                "in_combat": self.is_in_active_combat(),
                "paused_reason": self._paused_reason,
                "cover_penalty_scale": self.cover_penalty_scale,
                "risk_tolerance": self.risk_tolerance,
                "friendly_splash_penalty": self.friendly_splash_penalty,
                "deviance_rate": self.deviance_rate,
                "base_acceptance": self.base_acceptance,
                "stats": dict(self._stats),
                "traits": asdict(self.traits),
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
        unit_scale = "meters" if str(state.get("unit_scale") or "").strip().lower() in ("m", "meter", "meters", "metric") else "units"
        dist_to_units = SOURCE_UNITS_PER_METER if unit_scale == "meters" else 1.0

        # Mission mode switch (Stealth / Loud) with instant reset on assault or player order
        mission_mode, stealth_reset_reason, switched_to_loud = resolve_mission_mode(state, self._mission_mode)
        prev_mission_mode = self._mission_mode
        self._mission_mode = mission_mode
        if switched_to_loud:
            self._stats["stealth_to_loud_switches"] += 1

        me = _pos_tuple(state.get("pos"))
        hp = float(state.get("hp", 100.0) if state.get("hp") is not None else 100.0)
        armor = float(state.get("armor", 0.0) if state.get("armor") is not None else 0.0)
        in_cover = bool(state.get("in_cover", False))
        is_reloading = bool(state.get("is_reloading", False))
        is_raining = bool(state.get("is_raining", False))
        is_thundering = bool(state.get("is_thundering", False))
        smg_alt_ready = bool(state.get("smg_alt_ready", True))
        rpg_ready = bool(state.get("rpg_ready", True))
        manual_weapon = state.get("manual_weapon")
        if manual_weapon is not None:
            manual_weapon = str(manual_weapon).strip() or None

        weapons_raw = [w for w in (state.get("weapons") or []) if isinstance(w, dict)]
        active_cls = str(state.get("active_weapon") or "").strip().lower()
        active_info: dict[str, Any] | None = None
        for w in weapons_raw:
            cw = classify_weapon(w)
            if (active_cls and cw["class"] == active_cls) or cw["active"]:
                active_info = cw
                break

        admins_raw = [a for a in (state.get("admins") or []) if isinstance(a, dict)]
        admin_pts = [_pos_tuple(a.get("pos")) for a in admins_raw if a.get("alive", True) is not False]
        primary_admin_pt = admin_pts[0] if admin_pts else None

        allies_raw: list[dict[str, Any]] = []
        seen_allies: set[str] = set()
        for src_list, is_adm in ((state.get("allies") or [], False), (admins_raw, True)):
            for entry in src_list:
                if not isinstance(entry, dict):
                    continue
                item = dict(entry)
                if is_adm:
                    item.setdefault("is_admin", True)
                key = str(item.get("id") or item.get("name") or len(allies_raw))
                if key in seen_allies:
                    continue
                seen_allies.add(key)
                allies_raw.append(item)

        explosives_raw = [e for e in (state.get("explosives") or []) if isinstance(e, dict)]
        cover_candidates = [c for c in (state.get("cover_candidates") or []) if isinstance(c, dict)]
        ammo_sources_raw = [s for s in (state.get("ammo_sources") or []) if isinstance(s, dict)]
        suppression_raw = state.get("suppression") if isinstance(state.get("suppression"), dict) else {}
        nav_probe_raw = state.get("nav_probe") if isinstance(state.get("nav_probe"), dict) else None
        goal_pos = _pos_tuple(state.get("goal_pos")) if state.get("goal_pos") is not None else None

        # Filter ALL hostile NPCs (HL2, mods, NextBot, vehicles, helicopters/aircraft)
        raw_hostiles = [e for e in (state.get("hostiles") or []) if is_hostile_entity(e)]
        hostiles: list[dict[str, Any]] = []
        for e in raw_hostiles:
            d_raw = _ent_dist(e, me)
            d_units = d_raw * dist_to_units
            e_pt = _pos_tuple(e.get("pos"))
            near_adm = any(_dist3(e_pt, ap) * dist_to_units <= tr.admin_danger_radius for ap in admin_pts) if admin_pts else False
            prot_adm = bool(e.get("damaged_admin") or e.get("targeting_admin") or near_adm)
            is_air = is_air_threat(e, me)
            is_veh = is_vehicle_threat(e)
            is_heavy = is_veh or is_heavy_armored_target(e, tr)
            if is_air:
                max_r = max(tr.air_aggro_radius, tr.protect_admin_radius if prot_adm else tr.aggro_radius)
            elif prot_adm:
                max_r = tr.protect_admin_radius
            else:
                max_r = tr.aggro_radius
            if d_units <= max_r:
                item = dict(e)
                item["_dist"] = d_units
                item["_dist_raw"] = d_raw
                item["_near_admin"] = near_adm
                item["_protect_admin"] = prot_adm
                item["_is_vehicle"] = is_veh
                item["_is_air"] = is_air
                item["_is_heavy_armor"] = is_heavy
                item["_stealth_gate"] = evaluate_stealth_fire_gate(
                    item, d_raw, mission_mode=mission_mode, unit_scale=unit_scale, traits=tr
                )
                hostiles.append(item)

        ammo_status = compute_ammo_status(weapons_raw, traits=tr)
        threat_profile = _build_threat_profile(hostiles, explosives_raw, suppression_raw)
        parkour_nav = evaluate_obstacle_parkour(nav_probe_raw, me, goal_pos=goal_pos, traits=tr, unit_scale=unit_scale)
        if parkour_nav and parkour_nav.get("maneuver") in ("jump", "crouch_jump", "climb_ladder", "crouch_under"):
            self._stats["parkour_maneuvers"] += 1

        # Evaluate incoming damage (3-second window) and closest enemy distance (meters)
        taking_damage_now = bool(
            state.get("taking_damage")
            or state.get("damage_taken")
            or (float(state.get("recent_damage", 0.0) or 0.0) > 0.0)
            or (threat_profile["suppression_damage"] > 0.0)
        )
        if taking_damage_now:
            self._last_damage_at = now
        last_dmg_age_raw = state.get("last_damage_age", state.get("seconds_since_damage"))
        if last_dmg_age_raw is not None:
            try:
                recent_damage = float(last_dmg_age_raw) <= tr.resting_damage_window_sec
            except (TypeError, ValueError):
                recent_damage = taking_damage_now or ((now - self._last_damage_at) <= tr.resting_damage_window_sec)
        else:
            recent_damage = taking_damage_now or ((now - self._last_damage_at) <= tr.resting_damage_window_sec)

        closest_enemy_m = min(
            (
                float(e["dist_meters"])
                if e.get("dist_meters") is not None
                else float(e["_dist"]) / SOURCE_UNITS_PER_METER
                for e in hostiles
            ),
            default=999.0,
        )
        self._closest_enemy_meters = closest_enemy_m
        close_enemy_lt_10m = bool(hostiles and closest_enemy_m < tr.resting_close_enemy_meters)

        blast_evade_r = tr.blast_evade_radius / dist_to_units
        blast_safe_r = tr.blast_safe_radius / dist_to_units
        nearby_blasts = [
            e for e in explosives_raw
            if tr.tactical_blast_retreat and _ent_dist(e, me) <= blast_evade_r
        ]

        raw_order = _norm_order(state.get("player_order") or state.get("order"))
        is_follow_cmd = bool(raw_order in FOLLOW_ORDERS)
        has_move_cmd = bool(
            is_follow_cmd
            or raw_order in MOVE_INTERRUPT_ORDERS
            or raw_order in RELAX_STOP_ORDERS
            or state.get("relax_ordered") is False
            or state.get("move_command") is True
            or state.get("player_move_order") is True
        )

        # !relax command (resting state):
        #  - If no incoming damage in the last 3s and no point-blank enemy (<10m),
        #    forces panic -> resting and disables background Chaos accumulation.
        #  - Auto-exit from resting occurs ONLY on damage taken, enemy <10m,
        #    or another !relax / !follow (movement) command.
        relax_denied = False
        relax_interrupted = False
        relax_interrupt_reason: str | None = None
        toggled_off_relax = False
        if raw_order in RELAX_ORDERS:
            if self._relax_active:
                self._relax_active = False
                self._relax_anchor = None
                relax_interrupted = True
                relax_interrupt_reason = "toggle_relax"
                toggled_off_relax = True
                self._stats["relax_interrupts"] += 1
            elif recent_damage or close_enemy_lt_10m or nearby_blasts:
                relax_denied = True
                self._relax_active = False
            else:
                self._relax_active = True
                self._relax_anchor = me
                self._extracting = False
                self._paused_reason = None
                self._stats["relax_sessions"] += 1
        elif state.get("relax_ordered") is True:
            if recent_damage or close_enemy_lt_10m or nearby_blasts:
                relax_denied = True
                self._relax_active = False
                self._relax_anchor = None
            else:
                if not self._relax_active:
                    self._stats["relax_sessions"] += 1
                    self._relax_anchor = me
                self._relax_active = True
                self._extracting = False
                self._paused_reason = None

        if self._relax_active and not toggled_off_relax:
            if taking_damage_now or recent_damage or nearby_blasts:
                self._relax_active = False
                self._relax_anchor = None
                relax_interrupted = True
                relax_interrupt_reason = "damage_taken"
                self._stats["relax_interrupts"] += 1
            elif close_enemy_lt_10m:
                self._relax_active = False
                self._relax_anchor = None
                relax_interrupted = True
                relax_interrupt_reason = "enemy_close_lt_10m"
                self._stats["relax_interrupts"] += 1
            elif has_move_cmd:
                self._relax_active = False
                self._relax_anchor = None
                relax_interrupted = True
                relax_interrupt_reason = "follow_command" if is_follow_cmd else "move_command"
                self._stats["relax_interrupts"] += 1

        # Evaluate stress / Chaos & Acceptance: resting forcibly resets panic into resting
        stress_raw = state.get("stress") if isinstance(state.get("stress"), dict) else (
            state.get("mind_state") if isinstance(state.get("mind_state"), dict) else {}
        )
        chaos_val = float(stress_raw.get("chaos", state.get("chaos", 15.0)) or 0.0)
        acc_val = float(stress_raw.get("acceptance", state.get("acceptance", self.base_acceptance)) or 0.0)
        was_panic = bool(evaluate_stress_impact(chaos_val, acc_val, resting=False)["panic"])
        stress_info = evaluate_stress_impact(chaos_val, acc_val, resting=self._relax_active)

        # Evaluate mission economy (loot collection/delivery and extraction)
        loot_eval = evaluate_loot_and_extraction(
            me,
            state,
            allies_raw,
            hostiles,
            traits=tr,
            unit_scale=unit_scale,
            extracting_state=self._extracting,
            mission_mode=mission_mode,
        )
        if loot_eval is not None and loot_eval["phase"] == "extract" and not self._relax_active:
            self._extracting = True
        elif raw_order in LOOT_ORDERS or state.get("extract_ordered") is False:
            self._extracting = False

        movement_policy = {
            "ignore_weather": tr.ignore_weather,
            "ignore_fear": tr.ignore_fear,
            "tactics_only": tr.tactics_only,
            "use_cover": tr.tactical_cover_reload,
            "react_all_npcs": tr.react_all_npcs,
            "cover_aware": True,
            "parkour_enabled": True,
            "mission_mode": mission_mode,
            "stealth_max_fire_meters": tr.stealth_max_fire_meters,
            "agent": self.agent_id,
            "relax_active": self._relax_active,
            "resting": self._relax_active,
            "stay_in_place": self._relax_active,
            "block_move_to_player": self._relax_active,
            "background_chaos_disabled": self._relax_active,
            "scan_interval_sec": tr.relax_scan_interval_sec if self._relax_active else tr.normal_scan_interval_sec,
        }

        stealth_gate_default = evaluate_stealth_fire_gate(None, 0.0, mission_mode=mission_mode, unit_scale=unit_scale, traits=tr)

        def _pick_weapon(tgt: dict[str, Any], t_dist_units: float, *, prefer_silenced: bool = False) -> dict[str, Any]:
            return select_tactical_weapon(
                weapons_raw,
                tgt,
                t_dist_units,
                len(hostiles),
                traits=tr,
                smg_alt_ready=smg_alt_ready,
                rpg_ready=rpg_ready,
                manual_weapon=manual_weapon,
                prefer_silenced=prefer_silenced,
                weapon_priority_bias=self.weapon_priority_bias,
                friendly_splash_penalty=self.friendly_splash_penalty,
            )

        def _result(
            mode: str,
            priority: int,
            reason: str,
            actions: list[dict[str, Any]],
            *,
            tactical_active: bool = False,
            aggression_active: bool = False,
            protect_admin: bool = False,
            event: str | None = None,
            reply: str = "",
            interrupt_task: bool = False,
            resume_task: bool = False,
            weapon_choice: dict[str, Any] | None = None,
            stealth_gate: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            self._last_mode = mode
            self._last_enemy_count = len(hostiles)
            sg = stealth_gate if stealth_gate is not None else stealth_gate_default
            is_relax = (mode == "resting")
            return {
                "agent": self.agent_id,
                "mode": mode,
                "priority": priority,
                "reason": reason,
                "fear_active": False,  # J in GMod/PAYDAY is NEVER afraid -- pure tactics only
                "fear_kind": None,
                "tactics_only": True,
                "tactical_active": tactical_active,
                "aggression_active": aggression_active,
                "protect_admin": protect_admin,
                "mission_mode": mission_mode,
                "stealth_fire_blocked": bool(sg.get("blocked", False)),
                "stealth_gate": sg,
                "stealth_reset_reason": stealth_reset_reason,
                "loot_state": loot_eval,
                "enemy_count": len(hostiles),
                "closest_enemy_meters": round(closest_enemy_m, 2),
                "damage_taken": taking_damage_now,
                "recent_damage": recent_damage,
                "weapon_choice": weapon_choice,
                "weapon_holstered": is_relax,
                "relax_active": is_relax,
                "resting": is_relax,
                "stay_in_place": is_relax,
                "block_move_to_player": is_relax,
                "background_chaos_disabled": is_relax,
                "panic_reset": bool(is_relax and was_panic),
                "relax_denied": relax_denied,
                "relax_interrupted": relax_interrupted,
                "relax_interrupt_reason": relax_interrupt_reason,
                "scan_interval_sec": tr.relax_scan_interval_sec if is_relax else tr.normal_scan_interval_sec,
                "stress": stress_info,
                "aim_spread_deg": stress_info["aim_spread_deg"],
                "actions": actions,
                "movement_policy": movement_policy,
                "ammo_status": ammo_status,
                "threat_profile": threat_profile,
                "navigation": parkour_nav,
                "deviance_rate": self.deviance_rate,
                "event": event,
                "reply": reply,
                "interrupt_task": interrupt_task,
                "resume_task": resume_task,
                "traits": asdict(tr),
            }

        # Weather only triggers a calm notification -- NEVER interrupts tasks or causes fear
        weather_reply = ""
        weather_event: str | None = None
        if is_thundering and not self._prev_thundering:
            weather_event = "thunder_calm"
            weather_reply = self._say("thunder_calm", lang, now, cooldown=60.0)
        elif is_raining and not self._prev_raining and not is_thundering:
            weather_event = "rain_calm"
            weather_reply = self._say("rain_calm", lang, now, cooldown=60.0)
        self._prev_raining = is_raining
        self._prev_thundering = is_thundering

        # ------------------------------------------------------------------
        # PRIORITY 98: Tactical blast evasion from grenades/rockets (zero fear)
        # ------------------------------------------------------------------
        if nearby_blasts:
            self._stats["blast_evades"] += 1
            self._paused_reason = "blast_evade"
            pts = [_pos_tuple(e.get("pos")) for e in nearby_blasts]
            evade_pt = compute_tactical_retreat_point(me, pts, safe_distance=blast_safe_r)
            reply = self._say("blast_evade", lang, now, cooldown=6.0)
            return _result(
                "tactical_blast_retreat",
                PRIORITY_BLAST_EVADE,
                "explosive_hazard",
                [{"type": "tactical_retreat", "reason": "explosive", "target": evade_pt, "safe_distance": tr.blast_safe_radius}],
                tactical_active=True,
                event="blast_evade",
                reply=reply,
                interrupt_task=True,
            )

        # ------------------------------------------------------------------
        # PRIORITY 93: Resting mode (!relax) -- outranks distant enemies (>=10m),
        # loot, auto-follow, and reloads. Blocks move-to-player commands:
        # bot holds its exact spot and reduces Chaos by 5% every 10s.
        # ------------------------------------------------------------------
        if self._relax_active:
            if self._relax_anchor is None:
                self._relax_anchor = me
            anchor_pt = self._relax_anchor
            reply = self._say("relax_on", lang, now, cooldown=20.0)
            return _result(
                "resting",
                PRIORITY_RESTING,
                "resting_in_place",
                [{
                    "type": "relax_rest",
                    "state": "resting",
                    "holster_weapon": True,
                    "passive_mode": True,
                    "posture": "sit_crouch",
                    "crouch": True,
                    "stay_in_place": True,
                    "block_move_to_player": True,
                    "background_chaos_disabled": True,
                    "target": _pos_dict(anchor_pt),
                    "scan_interval_sec": tr.relax_scan_interval_sec,
                    "chaos_decay_per_10s": tr.relax_chaos_decay_per_10s,
                }],
                tactical_active=False,
                aggression_active=False,
                event="relax_on",
                reply=reply,
                interrupt_task=True,
                stealth_gate=stealth_gate_default,
            )

        # Choose priority target (head-on in stealth first; in combat: admin protection -> vehicles -> distance)
        target: dict[str, Any] | None = None
        if hostiles:
            def _target_score(e: dict[str, Any]) -> float:
                score = float(e["_dist"])
                if mission_mode == "stealth" and e["_stealth_gate"].get("head_on_collision"):
                    score -= 5000.0
                if e.get("damaged_admin"):
                    score -= 1500.0
                if e.get("targeting_admin"):
                    score -= 1000.0
                if e.get("_near_admin"):
                    score -= 700.0
                if e.get("_is_vehicle") or e.get("_is_air"):
                    score -= 350.0
                if e.get("_is_heavy_armor"):
                    score -= 220.0
                if e.get("damaged_bot") or e.get("targeting_bot"):
                    score -= 250.0
                return score

            hostiles.sort(key=_target_score)
            target = hostiles[0]

        protect_admin = bool(target and target.get("_protect_admin"))
        threat_pts = [_pos_tuple(e.get("pos")) for e in hostiles]
        target_stealth_gate = target["_stealth_gate"] if target is not None else stealth_gate_default
        fire_allowed = bool(target is not None and target_stealth_gate["allowed"])
        stealth_fire_blocked = bool(target is not None and target_stealth_gate["blocked"])
        prefer_silenced = bool(mission_mode == "stealth" and tr.stealth_prefer_silenced)
        safe_break_dist = tr.suppression_break_distance / dist_to_units

        # ------------------------------------------------------------------
        # PRIORITY 95: Human rescue protocol (80m radius = 4200 units)
        # ------------------------------------------------------------------
        rescue_traits = tr
        if unit_scale == "meters":
            rescue = find_ally_needing_rescue(
                me,
                allies_raw,
                hostiles,
                traits=JGModTraits(**{**asdict(tr), "rescue_radius_units": tr.rescue_radius_meters}),
            )
        else:
            rescue = find_ally_needing_rescue(me, allies_raw, hostiles, traits=rescue_traits)

        if rescue is not None:
            self._stats["rescue_calls"] += 1
            self._paused_reason = "rescue_ally"
            rescue_actions: list[dict[str, Any]] = [{
                "type": "rescue_ally",
                "ally_id": rescue["id"],
                "ally_name": rescue["name"],
                "target": rescue["shield_pos"] if not rescue["downed"] else rescue["pos"],
                "revive": rescue["revive"],
                "downed": rescue["downed"],
                "dist": rescue["dist"],
                "hp": rescue["hp"],
            }]
            chosen_rescue: dict[str, Any] | None = None
            if target is not None and fire_allowed:
                chosen_rescue = _pick_weapon(target, float(target["_dist"]), prefer_silenced=prefer_silenced)
                rescue_actions.append({
                    "type": "select_weapon",
                    "class": chosen_rescue["class"],
                    "role": chosen_rescue["role"],
                    "fire_mode": chosen_rescue["fire_mode"],
                    "desired_weapon": chosen_rescue["desired_weapon"],
                })
                rescue_actions.append({
                    "type": "engage_target",
                    "target_id": target.get("id"),
                    "target_class": target.get("class"),
                    "fire_mode": chosen_rescue["fire_mode"],
                    "protect_admin": True,
                    "is_vehicle": bool(target["_is_vehicle"]),
                    "enemy_count": len(hostiles),
                })
            reply = self._say("rescue_ally", lang, now, cooldown=8.0, target=rescue["name"], hp=int(round(rescue["hp"])))
            return _result(
                "rescue_ally",
                PRIORITY_RESCUE_ALLY,
                "ally_critical_rescue",
                rescue_actions,
                tactical_active=True,
                aggression_active=bool(target and fire_allowed),
                protect_admin=True,
                event="rescue_ally",
                reply=reply,
                interrupt_task=True,
                weapon_choice=chosen_rescue,
                stealth_gate=target_stealth_gate,
            )

        # ------------------------------------------------------------------
        # PRIORITY 94: Mission extraction (extract order or player entered extraction zone)
        # ------------------------------------------------------------------
        if loot_eval is not None and loot_eval["phase"] == "extract":
            self._stats["extractions"] += 1
            self._paused_reason = "mission_extract"
            ext_actions: list[dict[str, Any]] = [{
                "type": "extract_to_zone",
                "target": loot_eval["target"],
                "trigger": loot_eval["trigger"],
                "abort_loot": True,
                "carrying_bag": loot_eval["carrying_bag"],
                "bag_kind": loot_eval["bag_kind"],
                "dist": loot_eval["dist"],
                "in_zone": loot_eval["in_zone"],
            }]
            chosen_ext: dict[str, Any] | None = None
            if target is not None and fire_allowed:
                chosen_ext = _pick_weapon(target, float(target["_dist"]), prefer_silenced=prefer_silenced)
                ext_actions.append({
                    "type": "select_weapon",
                    "class": chosen_ext["class"],
                    "role": chosen_ext["role"],
                    "fire_mode": chosen_ext["fire_mode"],
                    "desired_weapon": chosen_ext["desired_weapon"],
                })
                ext_actions.append({
                    "type": "engage_target",
                    "target_id": target.get("id"),
                    "target_class": target.get("class"),
                    "fire_mode": chosen_ext["fire_mode"],
                    "protect_admin": protect_admin,
                    "is_vehicle": bool(target["_is_vehicle"]),
                    "enemy_count": len(hostiles),
                })
            reply = self._say("extract_start", lang, now, cooldown=10.0)
            return _result(
                "mission_extract",
                PRIORITY_EXTRACTION,
                loot_eval["trigger"],
                ext_actions,
                tactical_active=True,
                aggression_active=bool(target and fire_allowed),
                protect_admin=protect_admin,
                event="extract_start",
                reply=reply,
                interrupt_task=True,
                weapon_choice=chosen_ext,
                stealth_gate=target_stealth_gate,
            )

        # ------------------------------------------------------------------
        # PRIORITY 92: Tactical move to cover for reload (evaluating mesh/material protection)
        # ------------------------------------------------------------------
        needs_cover_reload = bool(
            tr.tactical_cover_reload
            and hostiles
            and (fire_allowed or any(h.get("damaged_bot") or h.get("targeting_bot") for h in hostiles))
            and ((active_info and active_info["needs_reload"]) or is_reloading)
        )
        if needs_cover_reload:
            self._stats["cover_reloads"] += 1
            self._paused_reason = "cover_reload"
            cover = select_cover_point(
                me,
                threat_pts,
                cover_candidates,
                prefer_pos=primary_admin_pt,
                safe_distance=safe_break_dist,
                threat_profile=threat_profile,
            )
            w_cls = active_info["class"] if active_info else active_cls
            reply = self._say("cover_reload", lang, now, cooldown=8.0)
            return _result(
                "tactical_cover_reload",
                PRIORITY_COVER_RELOAD,
                "cover_reload" if cover["effective_cover"] else "reload_break_distance",
                [{
                    "type": "take_cover_reload",
                    "target": cover["pos"],
                    "crouch": cover["crouch"],
                    "blocked": cover["blocked"],
                    "effective_cover": cover["effective_cover"],
                    "cover_type": cover["cover_type"],
                    "break_distance": not cover["effective_cover"],
                    "weapon": w_cls,
                }],
                tactical_active=True,
                protect_admin=protect_admin,
                event="cover_reload",
                reply=reply,
                interrupt_task=True,
                stealth_gate=target_stealth_gate,
            )

        # ------------------------------------------------------------------
        # PRIORITY 88: Sustained suppressive fire evasion / low-HP cover reposition
        # ------------------------------------------------------------------
        effective_sup_dmg = tr.suppression_damage_threshold / self.cover_penalty_scale
        sup_evade = bool(
            hostiles
            and not in_cover
            and (
                threat_profile["sustained_suppression"]
                or (threat_profile["suppression_damage"] >= effective_sup_dmg)
            )
        )
        low_hp_reposition = bool(
            hostiles
            and (fire_allowed or threat_profile["sustained_suppression"])
            and (0.0 < hp <= tr.low_hp_tactical)
            and (not in_cover)
        )
        if sup_evade or low_hp_reposition:
            cover = select_cover_point(
                me,
                threat_pts,
                cover_candidates,
                prefer_pos=primary_admin_pt,
                safe_distance=safe_break_dist,
                threat_profile=threat_profile,
            )
            chosen_rep = None
            if target is not None and fire_allowed:
                chosen_rep = _pick_weapon(target, float(target["_dist"]), prefer_silenced=prefer_silenced)
            rep_actions: list[dict[str, Any]] = []
            if chosen_rep is not None:
                rep_actions.append({
                    "type": "select_weapon",
                    "class": chosen_rep["class"],
                    "role": chosen_rep["role"],
                    "fire_mode": chosen_rep["fire_mode"],
                    "desired_weapon": chosen_rep["desired_weapon"],
                })
            if cover["effective_cover"]:
                self._stats["tactical_repositions"] += 1
                self._paused_reason = "tactical_reposition"
                rep_actions.append({
                    "type": "move_to_cover",
                    "target": cover["pos"],
                    "crouch": cover["crouch"],
                    "blocked": cover["blocked"],
                    "cover_type": cover["cover_type"],
                    "effective_cover": True,
                })
                if target is not None and chosen_rep is not None and fire_allowed:
                    rep_actions.append({
                        "type": "engage_from_cover",
                        "target_id": target.get("id"),
                        "target_class": target.get("class"),
                        "fire_mode": chosen_rep["fire_mode"],
                        "protect_admin": protect_admin,
                        "is_vehicle": bool(target["_is_vehicle"]),
                        "enemy_count": len(hostiles),
                    })
                ev = "protect_admin" if protect_admin else ("suppression_evade" if sup_evade else "tactical_reposition")
                t_label = str((target or {}).get("print_name") or (target or {}).get("name") or (target or {}).get("class") or "NPC")
                reply = self._say(ev, lang, now, cooldown=10.0, hp=int(round(hp)), armor=int(round(armor)), target=t_label)
                return _result(
                    "tactical_reposition",
                    PRIORITY_TACTICAL_REPOSITION,
                    "suppression_to_cover" if sup_evade else "low_hp_cover_engage",
                    rep_actions,
                    tactical_active=True,
                    aggression_active=bool(fire_allowed),
                    protect_admin=protect_admin,
                    event=ev,
                    reply=reply,
                    interrupt_task=True,
                    weapon_choice=chosen_rep,
                    stealth_gate=target_stealth_gate,
                )
            elif sup_evade:
                # No ballistic cover available (e.g., only chainlink fence) -- break distance
                self._stats["suppression_evades"] += 1
                self._paused_reason = "suppression_evade"
                break_pt = compute_tactical_retreat_point(me, threat_pts, safe_distance=safe_break_dist)
                rep_actions.append({
                    "type": "break_distance",
                    "target": break_pt,
                    "safe_distance": tr.suppression_break_distance,
                    "reason": "no_ballistic_cover_under_suppression",
                })
                if target is not None and chosen_rep is not None and fire_allowed:
                    rep_actions.append({
                        "type": "engage_target",
                        "target_id": target.get("id"),
                        "target_class": target.get("class"),
                        "fire_mode": chosen_rep["fire_mode"],
                        "protect_admin": protect_admin,
                        "is_vehicle": bool(target["_is_vehicle"]),
                        "enemy_count": len(hostiles),
                    })
                reply = self._say("suppression_evade", lang, now, cooldown=8.0)
                return _result(
                    "suppression_evade",
                    PRIORITY_TACTICAL_REPOSITION,
                    "suppression_break_distance",
                    rep_actions,
                    tactical_active=True,
                    aggression_active=bool(fire_allowed),
                    protect_admin=protect_admin,
                    event="suppression_evade",
                    reply=reply,
                    interrupt_task=True,
                    weapon_choice=chosen_rep,
                    stealth_gate=target_stealth_gate,
                )

        # ------------------------------------------------------------------
        # PRIORITY 86: Critical ammo trigger (<15-20%) -> seek item_ammo_crate
        # ------------------------------------------------------------------
        need_ammo = ammo_status["low_ammo"] or (
            ammo_status["need_rpg_ammo"] and bool(target and (target["_is_vehicle"] or target["_is_heavy_armor"]))
        )
        if need_ammo:
            ammo_src = select_ammo_source(me, ammo_sources_raw, threat_pts, traits=tr)
            if ammo_src is not None:
                self._stats["low_ammo_calls"] += 1
                self._paused_reason = "low_ammo_resupply"
                resupply_actions: list[dict[str, Any]] = [{
                    "type": "resupply_ammo",
                    "source_id": ammo_src["id"],
                    "source_class": ammo_src["class"],
                    "kind": ammo_src["kind"],
                    "target": ammo_src["pos"],
                    "dist": ammo_src["dist"],
                    "use_interact": ammo_src["use_interact"],
                }]
                chosen_ammo_def: dict[str, Any] | None = None
                if target is not None and fire_allowed:
                    chosen_ammo_def = _pick_weapon(target, float(target["_dist"]), prefer_silenced=prefer_silenced)
                    resupply_actions.append({
                        "type": "select_weapon",
                        "class": chosen_ammo_def["class"],
                        "role": chosen_ammo_def["role"],
                        "fire_mode": chosen_ammo_def["fire_mode"],
                        "desired_weapon": chosen_ammo_def["desired_weapon"],
                    })
                    resupply_actions.append({
                        "type": "engage_target",
                        "target_id": target.get("id"),
                        "target_class": target.get("class"),
                        "fire_mode": chosen_ammo_def["fire_mode"],
                        "protect_admin": protect_admin,
                        "is_vehicle": bool(target["_is_vehicle"]),
                        "enemy_count": len(hostiles),
                    })
                pct = int(round(ammo_status["ratio"] * 100))
                reply = self._say("low_ammo_resupply", lang, now, cooldown=10.0, pct=pct)
                return _result(
                    "low_ammo_resupply",
                    PRIORITY_LOW_AMMO,
                    "critical_ammo_crate_resupply" if ammo_status["critical_ammo"] else "low_ammo_resupply",
                    resupply_actions,
                    tactical_active=True,
                    aggression_active=bool(target and fire_allowed),
                    protect_admin=protect_admin,
                    event="low_ammo_resupply",
                    reply=reply,
                    interrupt_task=True,
                    weapon_choice=chosen_ammo_def,
                    stealth_gate=target_stealth_gate,
                )

        # ------------------------------------------------------------------
        # PRIORITY 80 / 88: Tactical combat (only when permitted by stealth fire gate)
        # ------------------------------------------------------------------
        if target is not None and fire_allowed:
            t_dist = float(target["_dist"])
            is_veh = bool(target["_is_vehicle"])
            is_heavy = bool(target["_is_heavy_armor"])
            t_label = str(target.get("print_name") or target.get("name") or target.get("class") or "NPC")

            chosen = _pick_weapon(target, t_dist, prefer_silenced=prefer_silenced)

            self._stats["combat_engagements"] += 1
            if protect_admin:
                self._stats["admin_protections"] += 1
            if chosen["reason"].startswith("vehicle_rpg") or chosen["reason"] == "crowd_rpg":
                self._stats["vehicle_rpg_calls"] += 1
            if is_heavy and chosen["reason"].startswith("heavy_armor"):
                self._stats["heavy_armor_calls"] += 1
            if chosen["event"] == "crowd_heavy":
                self._stats["crowd_heavy_calls"] += 1
            if chosen["role"] == "sniper":
                self._stats["sniper_engagements"] += 1
            if mission_mode == "stealth" and target_stealth_gate.get("head_on_collision"):
                self._stats["stealth_headon_takedowns"] += 1

            actions: list[dict[str, Any]] = [{
                "type": "select_weapon",
                "class": chosen["class"],
                "role": chosen["role"],
                "fire_mode": chosen["fire_mode"],
                "desired_weapon": chosen["desired_weapon"],
            }]

            if low_hp_reposition:
                self._stats["tactical_repositions"] += 1
                self._paused_reason = "tactical_reposition"
                cover = select_cover_point(
                    me,
                    threat_pts,
                    cover_candidates,
                    prefer_pos=primary_admin_pt,
                    safe_distance=safe_break_dist,
                    threat_profile=threat_profile,
                )
                actions.append({
                    "type": "move_to_cover",
                    "target": cover["pos"],
                    "crouch": cover["crouch"],
                    "blocked": cover["blocked"],
                    "cover_type": cover["cover_type"],
                    "effective_cover": cover["effective_cover"],
                })
                actions.append({
                    "type": "engage_from_cover",
                    "target_id": target.get("id"),
                    "target_class": target.get("class"),
                    "fire_mode": chosen["fire_mode"],
                    "protect_admin": protect_admin,
                    "is_vehicle": is_veh,
                    "enemy_count": len(hostiles),
                })
                ev = "protect_admin" if protect_admin else "tactical_reposition"
                reply = self._say(ev, lang, now, cooldown=10.0, hp=int(round(hp)), armor=int(round(armor)), target=t_label)
                return _result(
                    "tactical_reposition",
                    PRIORITY_TACTICAL_REPOSITION,
                    "low_hp_cover_engage",
                    actions,
                    tactical_active=True,
                    aggression_active=True,
                    protect_admin=protect_admin,
                    event=ev,
                    reply=reply,
                    interrupt_task=True,
                    weapon_choice=chosen,
                    stealth_gate=target_stealth_gate,
                )

            if chosen.get("reposition") == "back_for_splash":
                actions.append({
                    "type": "tactical_spacing",
                    "direction": "back",
                    "min_dist": chosen["safe_dist"],
                })

            actions.append({
                "type": "engage_target",
                "target_id": target.get("id"),
                "target_class": target.get("class"),
                "fire_mode": chosen["fire_mode"],
                "protect_admin": protect_admin,
                "is_vehicle": is_veh,
                "enemy_count": len(hostiles),
                "stealth_headon": bool(mission_mode == "stealth" and target_stealth_gate.get("head_on_collision")),
                "aim_spread_deg": stress_info["aim_spread_deg"],
                "stress_state": stress_info["stress_state"],
            })

            self._paused_reason = "combat"
            if switched_to_loud:
                ev_key = "loud_assault"
            elif mission_mode == "stealth" and target_stealth_gate.get("head_on_collision"):
                ev_key = "stealth_headon"
            else:
                ev_key = "protect_admin" if protect_admin else (chosen.get("event") or "hostile_aggro")
            reply = self._say(
                ev_key,
                lang,
                now,
                cooldown=12.0,
                target=t_label,
                weapon=chosen["name"],
                count=len(hostiles),
                dist_m=target_stealth_gate.get("dist_meters", 0.0),
            )
            return _result(
                "combat_tactical",
                PRIORITY_COMBAT_TACTICAL,
                "stealth_headon_collision" if (mission_mode == "stealth" and target_stealth_gate.get("head_on_collision")) else chosen["reason"],
                actions,
                tactical_active=True,
                aggression_active=True,
                protect_admin=protect_admin,
                event=ev_key,
                reply=reply,
                interrupt_task=False,
                weapon_choice=chosen,
                stealth_gate=target_stealth_gate,
            )

        # ------------------------------------------------------------------
        # PRIORITY 72: Loot collection and bag delivery loop (PAYDAY 2 / missions)
        # ------------------------------------------------------------------
        if loot_eval is not None and loot_eval["phase"] in ("pickup_loot", "deliver_loot"):
            self._stats["loot_actions"] += 1
            if stealth_fire_blocked:
                self._stats["stealth_blocks"] += 1
            loot_action: dict[str, Any] = {
                "type": loot_eval["action_type"],
                "target": loot_eval["target"],
                "bag_kind": loot_eval["bag_kind"],
                "carrying_bag": loot_eval["carrying_bag"],
                "dist": loot_eval["dist"],
                "interact": loot_eval.get("interact", False),
            }
            if loot_eval.get("bag_id") is not None:
                loot_action["bag_id"] = loot_eval["bag_id"]
            ev_loot = "loot_deliver" if loot_eval["phase"] == "deliver_loot" else "loot_pickup"
            reply = self._say(ev_loot, lang, now, cooldown=12.0, loot=loot_eval["bag_kind"])
            return _result(
                "mission_loot",
                PRIORITY_LOOT_ECONOMY,
                loot_eval["phase"],
                [loot_action],
                tactical_active=True,
                aggression_active=False,
                protect_admin=protect_admin,
                event=ev_loot,
                reply=reply,
                interrupt_task=False,
                stealth_gate=target_stealth_gate,
            )

        # ------------------------------------------------------------------
        # PRIORITY 65: Stealth discipline -- hard fire block beyond 12m
        # ------------------------------------------------------------------
        if stealth_fire_blocked and target is not None:
            self._stats["stealth_blocks"] += 1
            t_label = str(target.get("print_name") or target.get("name") or target.get("class") or "NPC")
            reply = self._say(
                "stealth_hold_fire",
                lang,
                now,
                cooldown=12.0,
                target=t_label,
                dist_m=target_stealth_gate["dist_meters"],
            )
            return _result(
                "stealth_hold_fire",
                PRIORITY_STEALTH_HOLD,
                target_stealth_gate["reason"],
                [{
                    "type": "stealth_hold",
                    "fire_blocked": True,
                    "crouch": True,
                    "target_id": target.get("id"),
                    "dist_meters": target_stealth_gate["dist_meters"],
                    "max_fire_meters": tr.stealth_max_fire_meters,
                }],
                tactical_active=True,
                aggression_active=False,
                protect_admin=protect_admin,
                event="stealth_hold_fire",
                reply=reply,
                interrupt_task=False,
                stealth_gate=target_stealth_gate,
            )

        # ------------------------------------------------------------------
        # PRIORITY 60: Spatial navigation / parkour (outside active combat)
        # ------------------------------------------------------------------
        if parkour_nav and parkour_nav.get("maneuver") in ("crouch_jump", "climb_ladder", "crouch_under", "jump"):
            return _result(
                "parkour_nav",
                PRIORITY_PARKOUR_NAV,
                f"parkour_{parkour_nav['maneuver']}",
                [parkour_nav],
                tactical_active=True,
                event="parkour_maneuver",
                reply="",
                interrupt_task=False,
                stealth_gate=target_stealth_gate,
            )

        # ------------------------------------------------------------------
        # PRIORITY 20 / 10: Maneuver completion / fearless idle patrol
        # ------------------------------------------------------------------
        if self._paused_reason:
            prev = self._paused_reason
            self._paused_reason = None
            res_reply = weather_reply or (
                self._say("tactical_resume", lang, now, cooldown=10.0)
                if prev in ("cover_reload", "blast_evade", "tactical_reposition", "rescue_ally", "low_ammo_resupply", "suppression_evade", "mission_extract")
                else ""
            )
            return _result(
                "resume",
                PRIORITY_RESUME,
                f"cleared_{prev}",
                [],
                event=weather_event or ("tactical_resume" if prev in ("cover_reload", "blast_evade", "tactical_reposition", "rescue_ally", "low_ammo_resupply", "suppression_evade", "mission_extract") else None),
                reply=res_reply,
                interrupt_task=False,
                resume_task=True,
                stealth_gate=target_stealth_gate,
            )

        mode_event = weather_event
        mode_reply = weather_reply
        if relax_interrupted:
            mode_event = "relax_interrupted"
            mode_reply = self._say("relax_interrupted", lang, now, cooldown=4.0)
        elif switched_to_loud:
            mode_event = "loud_assault"
            mode_reply = self._say("loud_assault", lang, now, cooldown=6.0)
        elif prev_mission_mode == "loud" and mission_mode == "stealth":
            mode_event = "stealth_on"
            mode_reply = self._say("stealth_on", lang, now, cooldown=6.0)

        return _result(
            "idle",
            PRIORITY_IDLE,
            "nominal",
            [],
            event=mode_event,
            reply=mode_reply,
            interrupt_task=False,
            resume_task=False,
            stealth_gate=target_stealth_gate,
        )
