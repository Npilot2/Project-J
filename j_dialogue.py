#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Combinatorial conversational phrase constructor with anti-repetition memory.

Character-agnostic: accepts any persona dictionary matching `persona_j.PERSONA_J`
(J, N, V, Cyn, etc.) and assembles replies from 3 independent slots
(`opening` + " " + `core` + " " + `closing`) in O(1) time without an LLM and
with negligible CPU overhead during gameplay.

Anti-repetition guard (`recent_history`):
  • tracks a `collections.deque(maxlen=15)` window of recently emitted full replies;
  • prevents repeating the exact same combination inside the window;
  • strictly forbids starting two consecutive replies with the same `opening`
    while also avoiding recent `opening`, `core`, and `closing` fragments.
"""
from __future__ import annotations

import importlib
import os
import random
import threading
from collections import deque
from typing import Any

from persona_j import CATEGORIES, PERSONA_J, SLOTS

_GENERIC_NICKS = frozenset({
    "", "?", "x", "user", "player", "host", "игрок", "гость", "guest", "console",
})


def _norm(text: str) -> str:
    return (text or "").strip().lower().replace("ё", "е")


def _lowercase_lead(phrase: str) -> str:
    if not phrase:
        return phrase
    first_word = phrase.split(" ", 1)[0]
    if first_word in ("I", "I'm", "I'll", "I've", "I'd") or first_word.startswith("I’"):
        return phrase
    if len(first_word) >= 2 and first_word[:2].isupper():
        return phrase
    return phrase[0].lower() + phrase[1:]


def validate_persona(persona: dict[str, Any]) -> list[str]:
    """Validate persona dictionary schema (4 categories x 3 slots, no quote-echo glyphs)."""
    errors: list[str] = []
    if not isinstance(persona, dict):
        return ["persona must be a dict"]
    cats = persona.get("categories")
    if not isinstance(cats, dict):
        return ["persona['categories'] must be a dict"]
    for cat in CATEGORIES:
        cat_cfg = cats.get(cat)
        if not isinstance(cat_cfg, dict):
            errors.append(f"missing category: {cat}")
            continue
        ru_cfg = cat_cfg.get("ru")
        if not isinstance(ru_cfg, dict):
            errors.append(f"missing 'ru' slots in category: {cat}")
            continue
        for slot in SLOTS:
            items = ru_cfg.get(slot)
            if not isinstance(items, (list, tuple)) or not items:
                errors.append(f"empty slot {cat}.ru.{slot}")
                continue
            for idx, item in enumerate(items):
                if not isinstance(item, str) or not item.strip():
                    errors.append(f"blank entry at {cat}.ru.{slot}[{idx}]")
                elif "«" in item or "»" in item:
                    errors.append(f"quote-echo char in {cat}.ru.{slot}[{idx}]")
    return errors


def load_persona_profile(
    bot_name: str | None = None,
    module_name: str | None = None,
    *,
    fallback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Load persona dictionary (`persona_<name>.py` -> `PERSONA_<NAME>` / `PERSONA`).

    To clone the bot for N, V, or Cyn, set `BOT_NAME=N` (or `BOT_PERSONA_MODULE=persona_n`)
    and place `persona_n.py` exporting `PERSONA_N` (or `PERSONA`) alongside the source.
    """
    base = fallback if fallback is not None else PERSONA_J
    raw_mod = (module_name if module_name is not None else os.environ.get("BOT_PERSONA_MODULE", "")).strip()
    raw_bot = (bot_name if bot_name is not None else os.environ.get("BOT_NAME", "")).strip()

    candidates: list[str] = []
    if raw_mod:
        candidates.append(raw_mod[:-3] if raw_mod.endswith(".py") else raw_mod)
    if raw_bot:
        slug = "".join(ch for ch in raw_bot.lower() if ch.isalnum() or ch == "_")
        if slug:
            mod_c = f"persona_{slug}"
            if mod_c not in candidates:
                candidates.append(mod_c)

    for mod_name in candidates:
        try:
            mod = importlib.import_module(mod_name)
        except Exception:
            continue
        suffix = mod_name.split("_", 1)[1].upper() if "_" in mod_name else ""
        attr_names = [f"PERSONA_{suffix}"] if suffix else []
        if raw_bot:
            attr_names.append(f"PERSONA_{raw_bot.strip().upper()}")
        attr_names.extend(["PERSONA", "PERSONA_J"])
        for attr in attr_names:
            obj = getattr(mod, attr, None)
            if isinstance(obj, dict) and isinstance(obj.get("categories"), dict):
                return obj

    if raw_bot and raw_bot.strip().lower() != str(base.get("agent_id", "J")).strip().lower():
        cloned = dict(base)
        cloned["agent_id"] = raw_bot.strip()
        cloned["display_name"] = raw_bot.strip()
        return cloned
    return base


class CombinatorialDialogueEngine:
    """Character-agnostic 3-slot reply generator with variable length and `deque(maxlen=15)` anti-repetition."""

    def __init__(
        self,
        persona: dict[str, Any] | None = None,
        *,
        history_size: int = 15,
        variable_length: bool = True,
        short_reply_prob: float = 0.35,
        rng: random.Random | None = None,
    ) -> None:
        self.persona: dict[str, Any] = persona if persona is not None else PERSONA_J
        self.history_size: int = max(1, int(history_size))
        self.variable_length: bool = bool(variable_length)
        self.short_reply_prob: float = max(0.0, min(0.8, float(short_reply_prob)))
        self._rng = rng or random
        self._lock = threading.RLock()

        # Anti-repetition queues for full replies and individual slot components
        self.recent_history: deque[str] = deque(maxlen=self.history_size)
        self.recent_openings: deque[str] = deque(maxlen=self.history_size)
        self.recent_cores: deque[str] = deque(maxlen=self.history_size)
        self.recent_closings: deque[str] = deque(maxlen=self.history_size)
        self._last_opening: str = ""
        self._last_lead: str = ""
        self._last_core: str = ""
        self._last_closing: str = ""
        self._last_weather: str = ""
        self._turn_count: int = 0

    @property
    def agent_id(self) -> str:
        return str(self.persona.get("agent_id") or "J")

    @property
    def categories(self) -> dict[str, dict[str, dict[str, list[str]]]]:
        cats = self.persona.get("categories")
        return cats if isinstance(cats, dict) else PERSONA_J["categories"]

    def reset_history(self) -> None:
        with self._lock:
            self.recent_history.clear()
            self.recent_openings.clear()
            self.recent_cores.clear()
            self.recent_closings.clear()
            self._last_opening = ""
            self._last_lead = ""
            self._last_core = ""
            self._last_closing = ""
            self._last_weather = ""
            self._turn_count = 0

    def get_slots(self, category: str, lang: str = "ru") -> dict[str, list[str]]:
        cats = self.categories
        cat_cfg = cats.get(category) or cats.get("chat_discord") or next(iter(cats.values()))
        lang_cfg = cat_cfg.get(lang) or cat_cfg.get("ru") or next(iter(cat_cfg.values()))
        return {
            "opening": [s.strip() for s in lang_cfg.get("opening", ()) if isinstance(s, str) and s.strip()],
            "core": [s.strip() for s in lang_cfg.get("core", ()) if isinstance(s, str) and s.strip()],
            "closing": [s.strip() for s in lang_cfg.get("closing", ()) if isinstance(s, str) and s.strip()],
        }

    def combination_counts(self, lang: str = "ru") -> dict[str, int]:
        out: dict[str, int] = {}
        for cat in self.categories:
            s = self.get_slots(cat, lang=lang)
            out[cat] = len(s["opening"]) * len(s["core"]) * len(s["closing"])
        return out

    def total_combination_counts(self, lang: str = "ru") -> dict[str, int]:
        """Total combination count including variable-length replies (3-slot + 2-slot opening+core / core+closing)."""
        out: dict[str, int] = {}
        for cat in self.categories:
            s = self.get_slots(cat, lang=lang)
            no, nc, ncl = len(s["opening"]), len(s["core"]), len(s["closing"])
            out[cat] = (no * nc * ncl) + (no * nc) + (nc * ncl)
        return out

    def compose_weather_reply(self, lang: str = "ru") -> str:
        """In-character reply to weather queries (meteorology is outside tactical scope)."""
        bank = self.persona.get("weather_replies") or PERSONA_J.get("weather_replies") or {}
        pool = list(bank.get(lang) or bank.get("ru") or [])
        if not pool:
            return (
                "Weather reports are outside my tactical contour."
                if lang == "en"
                else "Метеосводки вне моего тактического контура."
            )
        with self._lock:
            choices = [x for x in pool if x != self._last_weather] or pool
            chosen = self._rng.choice(choices)
            self._last_weather = chosen
            return chosen

    def is_owner_name(self, value: str) -> bool:
        n = _norm(value)
        if not n:
            return False
        env_owners = tuple(
            _norm(x) for x in os.environ.get("J_OWNER_NAMES", "").split(",") if x.strip()
        )
        persona_owners = tuple(
            _norm(str(x)) for x in (self.persona.get("owner_names") or ()) if str(x).strip()
        )
        owners = env_owners + persona_owners
        return any(n == own or own in n for own in owners)

    def speaker_identity(self, p: dict[str, Any] | None, author: str = "") -> tuple[str, bool]:
        """Resolve how to address the speaker: the owner's display name is used ONLY for
        messages from the owner, while everyone else gets their nickname or neutral addressing."""
        prof_name = str((p or {}).get("name") or "").strip()
        auth_name = (author or "").strip()
        auth_real = auth_name if _norm(auth_name) not in _GENERIC_NICKS else ""
        prof_real = prof_name if _norm(prof_name) not in _GENERIC_NICKS else ""

        owner_ru = str((self.persona.get("owner_display") or {}).get("ru") or "Владелец")
        if auth_real:
            if self.is_owner_name(prof_real) and not self.is_owner_name(auth_real):
                return auth_real, False
            if self.is_owner_name(auth_real):
                return owner_ru, True
            chosen = prof_real or auth_real
        else:
            chosen = prof_real
        is_owner = self.is_owner_name(chosen)
        return (owner_ru if is_owner else chosen), is_owner

    def _pick_component(
        self,
        pool: list[str],
        *,
        forbid_last: str,
        recent_q: deque[str],
        window: int = 3,
    ) -> list[str]:
        """Return prioritized candidates: prefer fresh entries excluding the last and recent ones."""
        if not pool:
            return []
        non_last = [x for x in pool if x != forbid_last] or list(pool)
        if len(non_last) <= 1:
            return non_last
        recent_tail = set(list(recent_q)[-min(window, len(non_last) - 1):]) if window > 0 else set()
        fresh = [x for x in non_last if x not in recent_tail]
        return fresh or non_last

    def _choose_length_mode(self, length_mode: str | None) -> str:
        if length_mode in ("full", "opening_core", "core_closing"):
            return length_mode
        if not self.variable_length or self.short_reply_prob <= 0.0:
            return "full"
        roll = self._rng.random()
        if roll >= self.short_reply_prob:
            return "full"
        # Roughly 57% of short replies use opening+core and 43% use core+closing
        return "opening_core" if roll < self.short_reply_prob * 0.57 else "core_closing"

    @staticmethod
    def _assemble_mode(mode: str, op: str, co: str, cl: str) -> tuple[str, str, str, str, str]:
        if mode == "opening_core":
            return op, co, "", op, f"{op} {co}"
        if mode == "core_closing":
            return "", co, cl, co, f"{co} {cl}"
        return op, co, cl, op, f"{op} {co} {cl}"

    def _compose_parts_locked(
        self,
        category: str,
        lang: str = "ru",
        external_recent: list[str] | None = None,
        length_mode: str | None = None,
    ) -> tuple[str, str, str, str, str, str]:
        slots = self.get_slots(category, lang=lang)
        openings = slots["opening"]
        cores = slots["core"]
        closings = slots["closing"]
        if not (openings and cores and closings):
            fallback = "Я на связи. Готова продолжать." if lang != "en" else "I'm on channel. Ready to continue."
            return fallback, "", "", "full", fallback, fallback

        mode = self._choose_length_mode(length_mode)
        blocked_phrases = {_norm(r) for r in self.recent_history}
        ext_low = [_norm(r) for r in (external_recent or [])[-self.history_size:] if r]

        def _is_recent_phrase(candidate: str) -> bool:
            nc = _norm(candidate)
            if nc in blocked_phrases:
                return True
            return any(nc in prev for prev in ext_low)

        forbid_op = self._last_opening or self._last_lead
        op_pref = self._pick_component(openings, forbid_last=forbid_op, recent_q=self.recent_openings, window=3)
        core_pref = self._pick_component(
            cores,
            forbid_last=(self._last_lead if mode == "core_closing" else self._last_core),
            recent_q=self.recent_cores,
            window=2,
        )
        close_pref = self._pick_component(closings, forbid_last=self._last_closing, recent_q=self.recent_closings, window=2)

        chosen: tuple[str, str, str, str, str, str] | None = None

        # Fast O(1) sampling pass over prioritized fresh slot pools
        for _ in range(14):
            op = self._rng.choice(op_pref)
            co = self._rng.choice(core_pref)
            cl = self._rng.choice(close_pref)
            u_op, u_co, u_cl, lead, cand = self._assemble_mode(mode, op, co, cl)
            if lead == self._last_lead and len(openings) > 1 and len(cores) > 1:
                continue
            if not _is_recent_phrase(cand):
                chosen = (u_op, u_co, u_cl, mode, lead, cand)
                break

        # Deterministic fallback scan if fast sampling collided with recent_history
        if chosen is None:
            modes_order = [mode] + [m for m in ("full", "opening_core", "core_closing") if m != mode]
            for m_try in modes_order:
                all_fresh: list[tuple[str, str, str, str, str, str]] = []
                if m_try == "full":
                    op_allowed = [x for x in openings if x != forbid_op and x != self._last_lead] or list(openings)
                    for op in op_allowed:
                        for co in cores:
                            for cl in closings:
                                u_op, u_co, u_cl, lead, cand = self._assemble_mode(m_try, op, co, cl)
                                if not _is_recent_phrase(cand):
                                    all_fresh.append((u_op, u_co, u_cl, m_try, lead, cand))
                elif m_try == "opening_core":
                    op_allowed = [x for x in openings if x != forbid_op and x != self._last_lead] or list(openings)
                    for op in op_allowed:
                        for co in cores:
                            u_op, u_co, u_cl, lead, cand = self._assemble_mode(m_try, op, co, "")
                            if not _is_recent_phrase(cand):
                                all_fresh.append((u_op, u_co, u_cl, m_try, lead, cand))
                else:
                    co_allowed = [x for x in cores if x != self._last_lead and x != self._last_core] or list(cores)
                    for co in co_allowed:
                        for cl in closings:
                            u_op, u_co, u_cl, lead, cand = self._assemble_mode(m_try, "", co, cl)
                            if not _is_recent_phrase(cand):
                                all_fresh.append((u_op, u_co, u_cl, m_try, lead, cand))
                if all_fresh:
                    chosen = self._rng.choice(all_fresh)
                    break

        if chosen is None:
            op_allowed = [x for x in openings if x != forbid_op and x != self._last_lead] or list(openings)
            op = self._rng.choice(op_allowed)
            co = self._rng.choice([x for x in cores if x != self._last_core] or cores)
            cl = self._rng.choice([x for x in closings if x != self._last_closing] or closings)
            u_op, u_co, u_cl, lead, cand = self._assemble_mode("full", op, co, cl)
            chosen = (u_op, u_co, u_cl, "full", lead, cand)

        u_op, u_co, u_cl, used_mode, lead, full_base = chosen
        self.recent_history.append(full_base)
        if u_op:
            self.recent_openings.append(u_op)
            self._last_opening = u_op
        if u_co:
            self.recent_cores.append(u_co)
            self._last_core = u_co
        if u_cl:
            self.recent_closings.append(u_cl)
            self._last_closing = u_cl
        self._last_lead = lead
        self._turn_count += 1
        return u_op, u_co, u_cl, used_mode, lead, full_base

    def format_addressing(
        self,
        phrase: str,
        nick: str,
        *,
        is_owner: bool,
        category: str,
        lang: str = "ru",
        turn_index: int = 0,
    ) -> str:
        """Prepend natural addressing: owner's name only for the owner, nickname or neutral for others."""
        clean_nick = (nick or "").strip()
        if not is_owner and self.is_owner_name(clean_nick):
            clean_nick = ""
        if is_owner and turn_index % 2 == 0:
            owner_disp = self.persona.get("owner_display") or {}
            addr = str(owner_disp.get(lang) or owner_disp.get("ru") or clean_nick or "Owner")
            return f"{addr}, {_lowercase_lead(phrase)}"
        if category == "chat_discord" and clean_nick and not is_owner and turn_index % 2 == 0:
            return f"{clean_nick}, {_lowercase_lead(phrase)}"
        return phrase

    def compose(
        self,
        category: str,
        *,
        lang: str = "ru",
        profile: dict[str, Any] | None = None,
        author: str = "",
        external_recent: list[str] | None = None,
        with_addressing: bool = True,
        length_mode: str | None = None,
    ) -> str:
        """Assemble a unique conversational reply (3-slot or variable 2-slot) with anti-repetition."""
        with self._lock:
            _, _, _, _, _, base = self._compose_parts_locked(
                category,
                lang=lang,
                external_recent=external_recent,
                length_mode=length_mode,
            )
            turn_idx = len(external_recent) if external_recent is not None else (self._turn_count - 1)
        if not with_addressing:
            return base
        nick, is_owner = self.speaker_identity(profile, author=author)
        return self.format_addressing(
            base,
            nick,
            is_owner=is_owner,
            category=category,
            lang=lang,
            turn_index=turn_idx,
        )

    def compose_parts(
        self,
        category: str,
        *,
        lang: str = "ru",
        external_recent: list[str] | None = None,
        length_mode: str | None = None,
    ) -> dict[str, str]:
        """Return selected components (`opening`, `core`, `closing`, `mode`, `lead`, `text`)."""
        with self._lock:
            op, co, cl, mode, lead, full = self._compose_parts_locked(
                category,
                lang=lang,
                external_recent=external_recent,
                length_mode=length_mode,
            )
        return {"opening": op, "core": co, "closing": cl, "mode": mode, "lead": lead, "text": full}

    def matches_category(self, reply: str, category: str, lang: str = "ru") -> bool:
        """Verify that a reply was composed from valid slots of the given category
        (either full 3-slot or 2-slot opening+core / core+closing)."""
        if not reply:
            return False
        low = reply.lower()
        slots = self.get_slots(category, lang=lang)
        has_op = any(op.lower() in low for op in slots["opening"])
        has_co = any(co.lower() in low for co in slots["core"])
        has_cl = any(cl.lower() in low for cl in slots["closing"])
        return has_co and (has_op or has_cl)
