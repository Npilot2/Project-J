#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI agent, modular adapter, and standalone CLI match simulator for J in Buckshot Roulette (`j_buckshot_agent.py`).

Features:
  - Full round state tracking (`BuckshotState`):
      * remaining live (`live_remaining`) and blank (`blank_remaining`) shells;
      * known chamber positions (`known_current`, `known_shells` from magnifying glass, burner phone, or deduction);
      * current and maximum HP/charges for J and the opponent (`j_hp`, `opponent_hp`);
      * item inventory: magnifying glass (`magnifying_glass`), cigarettes (`cigarettes`), beer (`beer`),
        handcuffs (`handcuffs`), and handsaw (`handsaw`) with RU/EN/KO alias support;
      * turn tracking (`turn`), `opponent_handcuffed`, `saw_active`, and Double or Nothing prompts;
  - Probabilistic and tactical turn evaluation (`JBuckshotAgent`):
      * exact odds calculation for the next shell (incorporating known future chamber slots);
      * optimal item usage for healing, scouting, turn control, and doubled damage;
      * target selection (`opponent` vs `self`) balancing risk, life margin, and turn tempo;
  - Language routing via `j_phrases.json`:
      * `ko` (Korean) for the inter-bot channel (`BOT_CHAT_CHANNEL_ID`) and internal logs/notes;
      * `ru` (and optionally `en`) for human-facing replies;
  - Standalone match simulation (`BuckshotMatchSimulator`, `simulate_match`, CLI):
      * full multi-round console and test simulation without a game window: shell deals,
        all 5 items, J and dealer turns, Double or Nothing dilemmas, and `ru`/`ko` dialogue.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import threading
from dataclasses import dataclass, field
from typing import Any

from j_phrases import PhraseEngine

CANONICAL_ITEMS: tuple[str, ...] = (
    "magnifying_glass",
    "cigarettes",
    "beer",
    "handcuffs",
    "handsaw",
)

_ITEM_ALIASES: dict[str, str] = {
    "magnifying_glass": "magnifying_glass",
    "magnifying glass": "magnifying_glass",
    "magnifier": "magnifying_glass",
    "glass": "magnifying_glass",
    "лупа": "magnifying_glass",
    "лупу": "magnifying_glass",
    "돋보기": "magnifying_glass",
    "cigarettes": "cigarettes",
    "cigarette": "cigarettes",
    "cig": "cigarettes",
    "cigs": "cigarettes",
    "pack": "cigarettes",
    "сигареты": "cigarettes",
    "сигарета": "cigarettes",
    "сигарет": "cigarettes",
    "담배": "cigarettes",
    "beer": "beer",
    "пиво": "beer",
    "пива": "beer",
    "맥주": "beer",
    "handcuffs": "handcuffs",
    "handcuff": "handcuffs",
    "cuffs": "handcuffs",
    "наручники": "handcuffs",
    "наручников": "handcuffs",
    "수갑": "handcuffs",
    "handsaw": "handsaw",
    "hand_saw": "handsaw",
    "hand saw": "handsaw",
    "saw": "handsaw",
    "knife": "handsaw",
    "пила": "handsaw",
    "пилу": "handsaw",
    "ножовка": "handsaw",
    "쇠톱": "handsaw",
    "톱": "handsaw",
}

_SHELL_ALIASES: dict[str, str] = {
    "live": "live",
    "real": "live",
    "red": "live",
    "боевой": "live",
    "боевая": "live",
    "живой": "live",
    "실탄": "live",
    "blank": "blank",
    "empty": "blank",
    "blue": "blank",
    "холостой": "blank",
    "холостая": "blank",
    "пустой": "blank",
    "공포탄": "blank",
    "빈탄": "blank",
}


def buckshot_auto_ai_enabled() -> bool:
    raw = os.environ.get("BUCKSHOT_AUTO_AI")
    if raw is None or str(raw).strip() == "":
        return True
    return str(raw).strip().lower() not in ("0", "false", "no", "off", "нет")


def normalize_item(raw: Any) -> str:
    s = str(raw or "").strip().lower().replace("ё", "е")
    if not s:
        return ""
    if s in _ITEM_ALIASES:
        return _ITEM_ALIASES[s]
    s_under = s.replace("-", "_").replace(" ", "_")
    return _ITEM_ALIASES.get(s_under, "")


def normalize_shell(raw: Any) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip().lower().replace("ё", "е")
    if not s:
        return None
    return _SHELL_ALIASES.get(s)


def normalize_inventory(raw: Any) -> list[str]:
    """Normalize an inventory (list of strings or `{item: count}` dict) into a canonical item list."""
    out: list[str] = []
    if isinstance(raw, dict):
        for k, v in raw.items():
            item = normalize_item(k)
            if not item:
                continue
            try:
                cnt = max(0, int(v))
            except (TypeError, ValueError):
                cnt = 1 if v else 0
            out.extend([item] * min(cnt, 8))
    elif isinstance(raw, (list, tuple, set)):
        for elem in raw:
            item = normalize_item(elem)
            if item:
                out.append(item)
    elif isinstance(raw, str) and raw.strip():
        for part in raw.split(","):
            item = normalize_item(part)
            if item:
                out.append(item)
    return out


def _normalize_turn(raw: Any) -> str:
    s = str(raw or "j").strip().lower().replace("ё", "е")
    if s in ("j", "джей", "дж", "sd j", "sd_j", "sdj", "self", "me", "bot", "ai", "agent", "1", "true"):
        return "j"
    return "opponent"


@dataclass
class BuckshotState:
    live_remaining: int = 0
    blank_remaining: int = 0
    known_current: str | None = None
    known_shells: dict[int, str] = field(default_factory=dict)
    j_hp: int = 4
    j_max_hp: int = 4
    opponent_hp: int = 4
    opponent_max_hp: int = 4
    inventory: list[str] = field(default_factory=list)
    turn: str = "j"
    opponent_handcuffed: bool = False
    saw_active: bool = False
    can_heal: bool = True
    round_number: int = 1
    round_over: bool = False
    winner: str = ""
    double_or_nothing_prompt: bool = False
    pot_value: int = 0
    user_lang: str = "ru"
    opponent_name: str = ""
    raw_text: str = ""

    @classmethod
    def from_payload(cls, data: dict[str, Any] | "BuckshotState" | None) -> "BuckshotState":
        if isinstance(data, cls):
            return cls(
                live_remaining=max(0, int(data.live_remaining)),
                blank_remaining=max(0, int(data.blank_remaining)),
                known_current=normalize_shell(data.known_current),
                known_shells={
                    int(k): v
                    for k, raw_v in (data.known_shells or {}).items()
                    if (v := normalize_shell(raw_v)) is not None and int(k) >= 0
                },
                j_hp=max(0, int(data.j_hp)),
                j_max_hp=max(1, int(data.j_max_hp)),
                opponent_hp=max(0, int(data.opponent_hp)),
                opponent_max_hp=max(1, int(data.opponent_max_hp)),
                inventory=normalize_inventory(data.inventory),
                turn=_normalize_turn(data.turn),
                opponent_handcuffed=bool(data.opponent_handcuffed),
                saw_active=bool(data.saw_active),
                can_heal=bool(data.can_heal),
                round_number=max(1, int(data.round_number)),
                round_over=bool(data.round_over),
                winner=str(data.winner or "").strip().lower(),
                double_or_nothing_prompt=bool(data.double_or_nothing_prompt),
                pot_value=max(0, int(data.pot_value)),
                user_lang=str(data.user_lang or "ru").strip().lower() or "ru",
                opponent_name=str(data.opponent_name or "").strip(),
                raw_text=str(data.raw_text or "").strip(),
            )
        d = data if isinstance(data, dict) else {}

        def _int(keys: tuple[str, ...], default: int, minimum: int = 0) -> int:
            for k in keys:
                if k in d and d[k] is not None:
                    try:
                        return max(minimum, int(d[k]))
                    except (TypeError, ValueError):
                        pass
            return default

        live = _int(("live_remaining", "live", "live_shells", "shells_live"), 0, 0)
        blank = _int(("blank_remaining", "blank", "blank_shells", "shells_blank"), 0, 0)
        j_hp = _int(("j_hp", "self_hp", "hp", "lives", "charges"), 4, 0)
        opp_hp = _int(("opponent_hp", "enemy_hp", "dealer_hp", "player_hp"), 4, 0)
        default_max = max(j_hp, opp_hp, 2)
        j_max = _int(("j_max_hp", "self_max_hp", "max_hp", "max_lives"), default_max, 1)
        opp_max = _int(("opponent_max_hp", "enemy_max_hp", "dealer_max_hp", "max_hp"), default_max, 1)
        j_max = max(j_max, j_hp, 1)
        opp_max = max(opp_max, opp_hp, 1)

        known_shells: dict[int, str] = {}
        raw_known = d.get("known_shells")
        if isinstance(raw_known, dict):
            for k, v in raw_known.items():
                sh = normalize_shell(v)
                if sh is not None:
                    try:
                        idx = int(k)
                        if idx >= 0:
                            known_shells[idx] = sh
                    except (TypeError, ValueError):
                        pass
        known_cur = normalize_shell(d.get("known_current") if "known_current" in d else d.get("current_shell"))
        if known_cur is None and 0 in known_shells:
            known_cur = known_shells[0]
        elif known_cur is not None:
            known_shells[0] = known_cur

        inv_raw = d.get("inventory") if "inventory" in d else d.get("items")
        turn_raw = d.get("turn") if "turn" in d else ("j" if d.get("is_my_turn", True) else "opponent")
        return cls(
            live_remaining=live,
            blank_remaining=blank,
            known_current=known_cur,
            known_shells=known_shells,
            j_hp=j_hp,
            j_max_hp=j_max,
            opponent_hp=opp_hp,
            opponent_max_hp=opp_max,
            inventory=normalize_inventory(inv_raw),
            turn=_normalize_turn(turn_raw),
            opponent_handcuffed=bool(d.get("opponent_handcuffed") or d.get("handcuffed")),
            saw_active=bool(d.get("saw_active") or d.get("handsaw_active") or d.get("double_damage")),
            can_heal=bool(d.get("can_heal", True)),
            round_number=_int(("round_number", "round"), 1, 1),
            round_over=bool(d.get("round_over") or d.get("is_round_over")),
            winner=str(d.get("winner") or "").strip().lower(),
            double_or_nothing_prompt=bool(d.get("double_or_nothing_prompt") or d.get("double_or_nothing")),
            pot_value=_int(("pot_value", "pot", "winnings"), 0, 0),
            user_lang=str(d.get("user_lang") or d.get("lang") or "ru").strip().lower() or "ru",
            opponent_name=str(d.get("opponent_name") or d.get("opponent") or "").strip(),
            raw_text=str(d.get("text") or d.get("raw_text") or "").strip(),
        )


def assess_odds(state: BuckshotState) -> dict[str, Any]:
    """Compute exact next-shell probabilities accounting for known chamber positions."""
    live = max(0, int(state.live_remaining))
    blank = max(0, int(state.blank_remaining))
    total = live + blank
    if total <= 0:
        return {
            "live": 0,
            "blank": 0,
            "total": 0,
            "p_live": 0.0,
            "p_blank": 0.0,
            "p_live_pct": 0,
            "certain": True,
            "known_current": None,
        }

    known_cur = normalize_shell(state.known_current)
    if known_cur is None and 0 in state.known_shells:
        known_cur = normalize_shell(state.known_shells.get(0))

    if known_cur == "live" or (blank == 0 and live > 0):
        return {
            "live": live,
            "blank": blank,
            "total": total,
            "p_live": 1.0,
            "p_blank": 0.0,
            "p_live_pct": 100,
            "certain": True,
            "known_current": "live",
        }
    if known_cur == "blank" or (live == 0 and blank > 0):
        return {
            "live": live,
            "blank": blank,
            "total": total,
            "p_live": 0.0,
            "p_blank": 1.0,
            "p_live_pct": 0,
            "certain": True,
            "known_current": "blank",
        }

    # Account for known shells at subsequent positions (> 0), e.g., from burner phone
    later_live = sum(1 for idx, sh in state.known_shells.items() if idx > 0 and idx < total and sh == "live")
    later_blank = sum(1 for idx, sh in state.known_shells.items() if idx > 0 and idx < total and sh == "blank")
    rem_live = max(0, live - min(live, later_live))
    rem_blank = max(0, blank - min(blank, later_blank))
    rem_total = rem_live + rem_blank

    if rem_total > 0:
        p_live = rem_live / rem_total
        p_blank = rem_blank / rem_total
    else:
        p_live = live / total
        p_blank = blank / total

    certain = p_live >= 1.0 or p_live <= 0.0
    eff_known = "live" if p_live >= 1.0 else ("blank" if p_live <= 0.0 else None)
    return {
        "live": live,
        "blank": blank,
        "total": total,
        "p_live": round(p_live, 4),
        "p_blank": round(p_blank, 4),
        "p_live_pct": int(round(p_live * 100)),
        "certain": certain,
        "known_current": eff_known,
    }


class JBuckshotAgent:
    """Full Buckshot Roulette AI player for J with audience language separation (`ko` for bus/logs, `ru`/`en` for humans)."""

    def __init__(
        self,
        *,
        phrases: PhraseEngine | None = None,
        policy=None,
    ) -> None:
        self.phrases: PhraseEngine = phrases if phrases is not None else PhraseEngine()
        self.policy = policy
        self._lock = threading.RLock()
        self.state: BuckshotState = BuckshotState()
        self.decisions_made: int = 0
        self.rounds_completed: int = 0
        self.last_decision: dict[str, Any] = {}
        self.internal_thoughts: list[dict[str, Any]] = []

    def reset(self) -> None:
        with self._lock:
            self.state = BuckshotState()
            self.last_decision = {}

    def reset_round(
        self,
        *,
        live: int = 0,
        blank: int = 0,
        j_hp: int = 4,
        opponent_hp: int = 4,
        j_max_hp: int | None = None,
        opponent_max_hp: int | None = None,
        inventory: list[str] | dict[str, int] | None = None,
        turn: str = "j",
        round_number: int = 1,
        user_lang: str = "ru",
    ) -> BuckshotState:
        with self._lock:
            j_max = max(j_max_hp or max(j_hp, opponent_hp, 2), j_hp, 1)
            o_max = max(opponent_max_hp or max(j_hp, opponent_hp, 2), opponent_hp, 1)
            self.state = BuckshotState(
                live_remaining=max(0, int(live)),
                blank_remaining=max(0, int(blank)),
                known_current=None,
                known_shells={},
                j_hp=max(0, int(j_hp)),
                j_max_hp=j_max,
                opponent_hp=max(0, int(opponent_hp)),
                opponent_max_hp=o_max,
                inventory=normalize_inventory(inventory or []),
                turn=_normalize_turn(turn),
                opponent_handcuffed=False,
                saw_active=False,
                can_heal=True,
                round_number=max(1, int(round_number)),
                round_over=False,
                winner="",
                double_or_nothing_prompt=False,
                pot_value=0,
                user_lang=str(user_lang or "ru").strip().lower() or "ru",
            )
            return self.state

    def _shift_shell_memory_locked(self, removed_shell: str | None) -> None:
        sh = normalize_shell(removed_shell)
        if sh == "live" and self.state.live_remaining > 0:
            self.state.live_remaining -= 1
        elif sh == "blank" and self.state.blank_remaining > 0:
            self.state.blank_remaining -= 1
        shifted: dict[int, str] = {}
        for idx, val in self.state.known_shells.items():
            if idx > 0:
                shifted[idx - 1] = val
        self.state.known_shells = shifted
        self.state.known_current = shifted.get(0)

    def observe_magnifying_glass(self, shell: str) -> dict[str, Any]:
        """Record the shell revealed by inspecting the chamber with a magnifying glass."""
        with self._lock:
            sh = normalize_shell(shell)
            if sh is not None:
                self.state.known_current = sh
                self.state.known_shells[0] = sh
            if "magnifying_glass" in self.state.inventory:
                self.state.inventory.remove("magnifying_glass")
            return assess_odds(self.state)

    def observe_burner_phone(self, offset_from_current: int, shell: str) -> dict[str, Any]:
        """Record a burner phone hint for a specific shell offset (0 = current, 1 = next, etc.)."""
        with self._lock:
            sh = normalize_shell(shell)
            idx = max(0, int(offset_from_current))
            if sh is not None:
                self.state.known_shells[idx] = sh
                if idx == 0:
                    self.state.known_current = sh
            return assess_odds(self.state)

    def observe_shell_ejected(self, shell: str, *, used_beer: bool = True) -> dict[str, Any]:
        """Update remaining shell counts after ejecting a shell (e.g., via beer)."""
        with self._lock:
            if used_beer and "beer" in self.state.inventory:
                self.state.inventory.remove("beer")
            self._shift_shell_memory_locked(shell)
            return assess_odds(self.state)

    def observe_shot(
        self,
        *,
        shooter: str,
        target: str,
        shell: str,
        damage: int | None = None,
    ) -> dict[str, Any]:
        """Update round state after a shot is fired."""
        with self._lock:
            sh = normalize_shell(shell)
            shooter_n = _normalize_turn(shooter)
            target_n = _normalize_turn(target)
            dmg = int(damage) if damage is not None else (2 if self.state.saw_active else 1)
            self._shift_shell_memory_locked(sh)
            self.state.saw_active = False

            applied_dmg = 0
            if sh == "live":
                applied_dmg = dmg
                if target_n == "j":
                    self.state.j_hp = max(0, self.state.j_hp - dmg)
                else:
                    self.state.opponent_hp = max(0, self.state.opponent_hp - dmg)

            if self.state.j_hp <= 0 or self.state.opponent_hp <= 0:
                self.state.round_over = True
                if self.state.j_hp <= 0 and self.state.opponent_hp <= 0:
                    self.state.winner = "draw"
                elif self.state.opponent_hp <= 0:
                    self.state.winner = "j"
                else:
                    self.state.winner = "opponent"
                self.rounds_completed += 1
            else:
                kept_turn = sh == "blank" and shooter_n == target_n
                if kept_turn:
                    self.state.turn = shooter_n
                else:
                    next_turn = "opponent" if shooter_n == "j" else "j"
                    if next_turn == "opponent" and self.state.opponent_handcuffed:
                        self.state.opponent_handcuffed = False
                        self.state.turn = "j"
                    else:
                        self.state.turn = next_turn
            return {
                "odds": assess_odds(self.state),
                "damage": applied_dmg,
                "j_hp": self.state.j_hp,
                "opponent_hp": self.state.opponent_hp,
                "turn": self.state.turn,
                "round_over": self.state.round_over,
                "winner": self.state.winner,
            }

    def _emit_thought_locked(self, note_type: str, data: dict[str, Any]) -> tuple[str, str]:
        ko_data = dict(data)
        if ko_data.get("item"):
            ko_data["item_label"] = self.phrases.item_label(str(ko_data["item"]), "ko")
        hit = self.phrases.pick_internal_note(note_type, data=ko_data, record=True)
        if hit:
            self.internal_thoughts.append(hit)
            if len(self.internal_thoughts) > 80:
                del self.internal_thoughts[:-80]
            return str(hit["note"]), str(hit["lang"])
        return "", self.phrases.resolve_language("internal_note")

    def _pick_pair_locked(
        self,
        category: str,
        *,
        user_lang: str,
        data: dict[str, Any],
        now: float | None = None,
    ) -> tuple[str, str, str, str]:
        """Return (human_reply, human_lang, bot_ko_reply, bot_ko_lang) with separated languages."""
        u_hit = self.phrases.pick_buckshot_phrase(
            category,
            context="buckshot_roulette",
            lang=user_lang,
            audience="user",
            data=data,
            now=now,
            respect_cooldown=False,
        )
        b_hit = self.phrases.pick_buckshot_phrase(
            category,
            context="buckshot_roulette",
            audience="bot_channel",
            data=data,
            now=now,
            respect_cooldown=False,
        )
        u_reply = str(u_hit["reply"]) if u_hit else ""
        u_lang = str(u_hit["lang"]) if u_hit else self.phrases.resolve_language("user", user_lang=user_lang)
        b_reply = str(b_hit["reply"]) if b_hit else ""
        b_lang = str(b_hit["lang"]) if b_hit else self.phrases.resolve_language("bot_channel")
        return u_reply, u_lang, b_reply, b_lang

    def _choose_action_locked(self, st: BuckshotState, odds: dict[str, Any]) -> tuple[str, str, str, str, str]:
        """Return `(action, item, target, reason, phrase_category)` for J's turn."""
        live = odds["live"]
        total = odds["total"]
        p_live = float(odds["p_live"])
        certain = bool(odds["certain"])
        eff_known = odds["known_current"]
        inv = st.inventory

        # 1. Round already finished
        if st.round_over or st.j_hp <= 0 or st.opponent_hp <= 0:
            return "round_end", "", "", "round_finished", "round_end"

        # 2. Double or Nothing prompt
        if st.double_or_nothing_prompt:
            low_survival = st.j_hp <= 1 or (st.j_hp < st.opponent_hp and len(inv) <= 1)
            high_pot_caution = st.pot_value >= 140000 and st.j_hp <= 2 and len(inv) < 2
            if low_survival or high_pot_caution:
                return "cash_out", "", "", "preserve_lives_and_reward", "risk_dilemma"
            return "continue", "", "", "favorable_double_or_nothing", "risk_dilemma"

        # 3. Not J's turn
        if st.turn != "j":
            return "wait", "", "", "opponent_turn", "odds_assessment"

        # 4. Chamber empty -- wait for next load
        if total <= 0:
            return "wait_reload", "", "", "chamber_empty", "turn_start"

        # Can this shot guarantee a lethal finish on the opponent?
        dmg_now = 2 if st.saw_active else 1
        dmg_with_saw = 2 if (st.saw_active or "handsaw" in inv) else 1
        guaranteed_lethal_now = p_live >= 1.0 and st.opponent_hp <= dmg_now
        guaranteed_lethal_with_saw = p_live >= 1.0 and st.opponent_hp <= dmg_with_saw

        # 5. Cigarettes: safely heal +1 HP before shooting (unless lethal finish is guaranteed)
        if (
            "cigarettes" in inv
            and st.can_heal
            and st.j_hp < st.j_max_hp
            and not guaranteed_lethal_now
            and not guaranteed_lethal_with_saw
        ):
            return "use_item", "cigarettes", "", "restore_life_margin", "item_use"

        # 6. Magnifying glass: remove uncertainty before spending saw/handcuffs or shooting
        if not certain and "magnifying_glass" in inv and total >= 2:
            return "use_item", "magnifying_glass", "", "inspect_unknown_chamber", "item_use"

        # 7. Handsaw: double damage on confirmed live (or >=75% live without glass) when opponent_hp >= 2
        if not st.saw_active and "handsaw" in inv and st.opponent_hp >= 2:
            if p_live >= 1.0:
                return "use_item", "handsaw", "", "confirmed_live_double_damage", "item_use"
            if p_live >= 0.75 and "magnifying_glass" not in inv:
                return "use_item", "handsaw", "", "high_live_odds_double_damage", "item_use"

        # 8. Beer: eject the current shell if:
        #    - handsaw is active and current shell is known blank (or uncertain with live odds < 60%);
        #    - J is at 1 HP facing a risky coinflip (35%..65% live) without a magnifying glass.
        if "beer" in inv and total >= 2:
            if st.saw_active and (eff_known == "blank" or (not certain and p_live < 0.6)):
                return "use_item", "beer", "", "eject_shell_preserve_saw", "item_use"
            if not certain and st.j_hp <= 1 and 0.35 <= p_live <= 0.65:
                return "use_item", "beer", "", "reduce_coinflip_risk_at_1hp", "item_use"

        # 9. Handcuffs: skip opponent's next turn when pressuring them on a non-lethal shot
        if (
            not st.opponent_handcuffed
            and "handcuffs" in inv
            and total >= 2
            and live >= 1
            and not guaranteed_lethal_now
            and p_live > 0.0
        ):
            if p_live >= 0.5 or st.saw_active or st.j_hp <= 2:
                return "use_item", "handcuffs", "", "lock_opponent_next_turn", "item_use"

        # 10. Target selection: opponent vs self
        if p_live >= 1.0:
            return "shoot", "", "opponent", "confirmed_live_shoot_opponent", "shoot_opponent"
        if p_live <= 0.0:
            return "shoot", "", "self", "confirmed_blank_keep_turn", "shoot_self"
        if st.opponent_handcuffed:
            return "shoot", "", "opponent", "opponent_handcuffed_safe_pressure", "shoot_opponent"
        if st.saw_active:
            return "shoot", "", "opponent", "saw_active_never_risk_self", "shoot_opponent"

        # Calibrated self-shot threshold weighted by remaining life margin
        if st.j_hp <= 1:
            self_threshold = 0.28
        elif st.j_hp == 2 and st.opponent_hp <= 1:
            self_threshold = 0.38
        elif st.j_hp >= st.opponent_hp + 2:
            self_threshold = 0.48
        else:
            self_threshold = 0.45

        if p_live < self_threshold:
            return "shoot", "", "self", "blank_favored_keep_turn", "shoot_self"
        return "shoot", "", "opponent", "risk_balance_shoot_opponent", "shoot_opponent"

    def decide(
        self,
        state_or_payload: dict[str, Any] | BuckshotState | None = None,
        *,
        user_lang: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        """Analyze the Buckshot Roulette round state and return the decision plus (`ru`/`en` and `ko`) replies."""
        with self._lock:
            st = BuckshotState.from_payload(state_or_payload) if state_or_payload is not None else self.state
            self.state = st
            eff_user_lang = (user_lang or st.user_lang or "ru").strip().lower() or "ru"

            # Safety policy check on arbitrary external text (if provided)
            if self.policy is not None and st.raw_text:
                try:
                    gate = self.policy.assess(st.raw_text)
                    if gate.get("decision") != "allow":
                        return {
                            "ok": False,
                            "agent": "J",
                            "game": "buckshot_roulette",
                            "action": "blocked",
                            "reason": str(gate.get("decision") or "policy_blocked"),
                            "reply": str(gate.get("message") or ""),
                            "reply_lang": eff_user_lang,
                            "bot_channel_reply": "",
                            "bot_channel_lang": self.phrases.resolve_language("bot_channel"),
                            "internal_thought": "",
                            "internal_thought_lang": self.phrases.resolve_language("internal_note"),
                        }
                except Exception:
                    pass

            odds = assess_odds(st)
            if not buckshot_auto_ai_enabled():
                return {
                    "ok": True,
                    "agent": "J",
                    "game": "buckshot_roulette",
                    "is_my_turn": st.turn == "j",
                    "action": "wait",
                    "item": "",
                    "target": "",
                    "reason": "auto_ai_disabled",
                    "odds": odds,
                    "reply": "",
                    "reply_lang": eff_user_lang,
                    "bot_channel_reply": "",
                    "bot_channel_lang": self.phrases.resolve_language("bot_channel"),
                    "internal_thought": "",
                    "internal_thought_lang": self.phrases.resolve_language("internal_note"),
                }

            action, item, target, reason, phrase_cat = self._choose_action_locked(st, odds)
            self.decisions_made += 1

            outcome = ""
            if action == "round_end":
                if st.winner:
                    outcome = st.winner
                elif st.opponent_hp <= 0 and st.j_hp > 0:
                    outcome = "j"
                elif st.j_hp <= 0 and st.opponent_hp > 0:
                    outcome = "opponent"
                else:
                    outcome = "draw"

            fmt_data = {
                "live": odds["live"],
                "blank": odds["blank"],
                "total": odds["total"],
                "p_live_pct": odds["p_live_pct"],
                "item": item,
                "j_hp": st.j_hp,
                "opp_hp": st.opponent_hp,
                "action": f"{action}:{item or target or reason}",
                "outcome": outcome or "in_progress",
            }

            u_reply, u_lang, b_reply, b_lang = self._pick_pair_locked(
                phrase_cat, user_lang=eff_user_lang, data=fmt_data, now=now
            )
            odds_u, _, odds_ko, _ = self._pick_pair_locked(
                "odds_assessment", user_lang=eff_user_lang, data=fmt_data, now=now
            )

            note_type = (
                "buckshot_round_end_note"
                if action == "round_end"
                else ("buckshot_item_note" if action == "use_item" else "buckshot_turn_note")
            )
            thought, thought_lang = self._emit_thought_locked(note_type, fmt_data)

            result = {
                "ok": True,
                "agent": "J",
                "game": "buckshot_roulette",
                "is_my_turn": st.turn == "j" and action not in ("wait", "round_end"),
                "action": action,
                "item": item,
                "target": target,
                "reason": reason,
                "outcome": outcome,
                "odds": odds,
                "reply": u_reply,
                "reply_lang": u_lang,
                "odds_reply": odds_u,
                "bot_channel_reply": b_reply,
                "bot_channel_lang": b_lang,
                "bot_channel_odds": odds_ko,
                "internal_thought": thought,
                "internal_thought_lang": thought_lang,
                "state_summary": {
                    "round": st.round_number,
                    "j_hp": st.j_hp,
                    "j_max_hp": st.j_max_hp,
                    "opponent_hp": st.opponent_hp,
                    "opponent_max_hp": st.opponent_max_hp,
                    "inventory": list(st.inventory),
                    "turn": st.turn,
                    "opponent_handcuffed": st.opponent_handcuffed,
                    "saw_active": st.saw_active,
                },
            }
            self.last_decision = result
            return result

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "agent": "J",
                "game": "buckshot_roulette",
                "auto_ai_enabled": buckshot_auto_ai_enabled(),
                "decisions_made": self.decisions_made,
                "rounds_completed": self.rounds_completed,
                "odds": assess_odds(self.state),
                "j_hp": self.state.j_hp,
                "opponent_hp": self.state.opponent_hp,
                "inventory": list(self.state.inventory),
                "turn": self.state.turn,
                "phrases": self.phrases.status(),
                "last_action": self.last_decision.get("action", ""),
            }


class BuckshotMatchSimulator:
    """Standalone console/test Buckshot Roulette match simulator for J (no game window required)."""

    def __init__(
        self,
        *,
        agent: JBuckshotAgent | None = None,
        phrases: PhraseEngine | None = None,
        policy=None,
        rounds: int = 3,
        seed: int | None = 42,
        starting_hp: int = 4,
        items_per_load: int = 2,
        user_lang: str = "ru",
        include_double_or_nothing: bool = True,
        max_steps_per_round: int = 80,
        guaranteed_items: list[str] | None = None,
    ) -> None:
        self.rng = random.Random(seed)
        self.seed = seed
        self.rounds = max(1, min(20, int(rounds)))
        self.starting_hp = max(1, min(8, int(starting_hp)))
        self.items_per_load = max(0, min(6, int(items_per_load)))
        self.user_lang = (user_lang or "ru").strip().lower() or "ru"
        self.include_double_or_nothing = bool(include_double_or_nothing)
        self.max_steps_per_round = max(10, int(max_steps_per_round))
        self.guaranteed_items = normalize_inventory(guaranteed_items or [])
        if agent is not None:
            self.agent = agent
        else:
            eng = phrases if phrases is not None else PhraseEngine(rng=random.Random((seed or 0) + 101))
            self.agent = JBuckshotAgent(phrases=eng, policy=policy)

    def _deal_chamber(self) -> list[str]:
        total = self.rng.randint(3, 8)
        live = self.rng.randint(1, total - 1)
        blank = total - live
        shells = ["live"] * live + ["blank"] * blank
        self.rng.shuffle(shells)
        return shells

    def _deal_items(self, current: list[str], count: int) -> list[str]:
        out = list(current)
        for _ in range(count):
            if len(out) >= 8:
                break
            out.append(self.rng.choice(CANONICAL_ITEMS))
        return out

    def _sync_reload(
        self,
        chamber: list[str],
        j_inv: list[str],
        opp_inv: list[str],
        *,
        first_load: bool,
    ) -> tuple[list[str], list[str], list[str]]:
        chamber = self._deal_chamber()
        if first_load and self.guaranteed_items:
            for item in self.guaranteed_items:
                if len(j_inv) < 8:
                    j_inv.append(item)
        else:
            j_inv = self._deal_items(j_inv, self.items_per_load)
        opp_inv = self._deal_items(opp_inv, self.items_per_load)

        self.agent.state.live_remaining = chamber.count("live")
        self.agent.state.blank_remaining = chamber.count("blank")
        self.agent.state.known_current = None
        self.agent.state.known_shells = {}
        self.agent.state.inventory = list(j_inv)
        return chamber, j_inv, opp_inv

    def _opponent_step(
        self,
        chamber: list[str],
        opp_inv: list[str],
        *,
        round_idx: int,
        step_idx: int,
    ) -> dict[str, Any]:
        """Simplified autonomous dealer: uses items and takes a reasonable shot."""
        st = self.agent.state
        live = chamber.count("live")
        total = len(chamber)
        p_live = (live / total) if total > 0 else 0.0

        # Dealer heals first with cigarettes when damaged
        if "cigarettes" in opp_inv and st.opponent_hp < st.opponent_max_hp:
            opp_inv.remove("cigarettes")
            st.opponent_hp = min(st.opponent_max_hp, st.opponent_hp + 1)
            return {
                "step": step_idx,
                "round": round_idx,
                "actor": "opponent",
                "action": "use_item",
                "item": "cigarettes",
                "target": "",
                "reason": "dealer_heal",
                "shell": "",
                "damage": 0,
                "j_hp": st.j_hp,
                "opponent_hp": st.opponent_hp,
                "reply": "",
                "reply_lang": self.user_lang,
                "bot_channel_reply": "",
                "bot_channel_lang": "ko",
                "internal_thought": "",
                "internal_thought_lang": "ko",
            }

        # Dealer may inspect the current shell with a magnifying glass
        known_dealer_shell: str | None = None
        if "magnifying_glass" in opp_inv and 0 < live < total:
            opp_inv.remove("magnifying_glass")
            known_dealer_shell = chamber[0]

        saw_used = False
        if "handsaw" in opp_inv and st.j_hp >= 2 and (known_dealer_shell == "live" or p_live >= 0.75):
            opp_inv.remove("handsaw")
            st.saw_active = True
            saw_used = True

        if known_dealer_shell == "live":
            target = "j"
        elif known_dealer_shell == "blank":
            target = "opponent"
        elif saw_used or p_live >= 0.5:
            target = "j"
        else:
            target = "opponent"

        shell = chamber.pop(0)
        shot_res = self.agent.observe_shot(shooter="opponent", target=target, shell=shell)
        return {
            "step": step_idx,
            "round": round_idx,
            "actor": "opponent",
            "action": "shoot",
            "item": "handsaw" if saw_used else "",
            "target": target,
            "reason": "dealer_shot",
            "shell": shell,
            "damage": shot_res["damage"],
            "j_hp": shot_res["j_hp"],
            "opponent_hp": shot_res["opponent_hp"],
            "reply": "",
            "reply_lang": self.user_lang,
            "bot_channel_reply": "",
            "bot_channel_lang": "ko",
            "internal_thought": "",
            "internal_thought_lang": "ko",
        }

    def run(self) -> dict[str, Any]:
        transcript: list[dict[str, Any]] = []
        round_summaries: list[dict[str, Any]] = []
        items_used: dict[str, int] = {item: 0 for item in CANONICAL_ITEMS}
        shots_fired: dict[str, int] = {
            "j_to_opponent": 0,
            "j_to_self": 0,
            "opponent_to_j": 0,
            "opponent_to_self": 0,
        }
        don_decisions: list[dict[str, Any]] = []
        j_wins = 0
        opponent_wins = 0
        draws = 0
        global_step = 0
        sim_now = 1000.0

        for round_idx in range(1, self.rounds + 1):
            j_inv: list[str] = []
            opp_inv: list[str] = []
            chamber: list[str] = []
            self.agent.reset_round(
                live=0,
                blank=0,
                j_hp=self.starting_hp,
                opponent_hp=self.starting_hp,
                j_max_hp=self.starting_hp,
                opponent_max_hp=self.starting_hp,
                inventory=[],
                turn="j",
                round_number=round_idx,
                user_lang=self.user_lang,
            )
            chamber, j_inv, opp_inv = self._sync_reload(chamber, j_inv, opp_inv, first_load=(round_idx == 1))
            start_odds = assess_odds(self.agent.state)
            u_start = self.agent.phrases.pick_buckshot_phrase(
                "turn_start",
                context="buckshot_roulette",
                lang=self.user_lang,
                audience="user",
                data=start_odds,
                now=sim_now,
                respect_cooldown=False,
            )
            b_start = self.agent.phrases.pick_buckshot_phrase(
                "turn_start",
                context="buckshot_roulette",
                audience="bot_channel",
                data=start_odds,
                now=sim_now,
                respect_cooldown=False,
            )
            global_step += 1
            transcript.append(
                {
                    "step": global_step,
                    "round": round_idx,
                    "actor": "j",
                    "action": "round_start",
                    "item": "",
                    "target": "",
                    "reason": "new_round_loaded",
                    "shell": "",
                    "damage": 0,
                    "j_hp": self.agent.state.j_hp,
                    "opponent_hp": self.agent.state.opponent_hp,
                    "odds": start_odds,
                    "reply": str(u_start["reply"]) if u_start else "",
                    "reply_lang": str(u_start["lang"]) if u_start else self.user_lang,
                    "bot_channel_reply": str(b_start["reply"]) if b_start else "",
                    "bot_channel_lang": str(b_start["lang"]) if b_start else "ko",
                    "internal_thought": "",
                    "internal_thought_lang": "ko",
                }
            )

            round_steps = 0
            reloads = 1
            while not self.agent.state.round_over and round_steps < self.max_steps_per_round:
                if not chamber:
                    chamber, j_inv, opp_inv = self._sync_reload(chamber, j_inv, opp_inv, first_load=False)
                    reloads += 1

                round_steps += 1
                global_step += 1
                sim_now += 2.0

                if self.agent.state.turn == "j":
                    self.agent.state.inventory = list(j_inv)
                    dec = self.agent.decide(now=sim_now)
                    action = dec["action"]
                    item = dec.get("item", "")
                    target = dec.get("target", "")
                    shell_fired = ""
                    damage = 0

                    if action == "use_item" and item:
                        items_used[item] = items_used.get(item, 0) + 1
                        if item == "cigarettes":
                            if "cigarettes" in j_inv:
                                j_inv.remove("cigarettes")
                            self.agent.state.j_hp = min(self.agent.state.j_max_hp, self.agent.state.j_hp + 1)
                            self.agent.state.inventory = list(j_inv)
                        elif item == "magnifying_glass":
                            if "magnifying_glass" in j_inv:
                                j_inv.remove("magnifying_glass")
                            self.agent.observe_magnifying_glass(chamber[0])
                            self.agent.state.inventory = list(j_inv)
                        elif item == "handsaw":
                            if "handsaw" in j_inv:
                                j_inv.remove("handsaw")
                            self.agent.state.saw_active = True
                            self.agent.state.inventory = list(j_inv)
                        elif item == "beer":
                            if "beer" in j_inv:
                                j_inv.remove("beer")
                            shell_fired = chamber.pop(0)
                            self.agent.observe_shell_ejected(shell_fired, used_beer=False)
                            self.agent.state.inventory = list(j_inv)
                        elif item == "handcuffs":
                            if "handcuffs" in j_inv:
                                j_inv.remove("handcuffs")
                            self.agent.state.opponent_handcuffed = True
                            self.agent.state.inventory = list(j_inv)
                    elif action == "shoot":
                        shell_fired = chamber.pop(0)
                        real_target = "j" if target == "self" else "opponent"
                        shot_res = self.agent.observe_shot(shooter="j", target=real_target, shell=shell_fired)
                        damage = shot_res["damage"]
                        if target == "self":
                            shots_fired["j_to_self"] += 1
                        else:
                            shots_fired["j_to_opponent"] += 1
                    elif action in ("wait", "wait_reload", "round_end", "blocked"):
                        break

                    transcript.append(
                        {
                            "step": global_step,
                            "round": round_idx,
                            "actor": "j",
                            "action": action,
                            "item": item,
                            "target": target,
                            "reason": dec.get("reason", ""),
                            "shell": shell_fired,
                            "damage": damage,
                            "j_hp": self.agent.state.j_hp,
                            "opponent_hp": self.agent.state.opponent_hp,
                            "odds": dec.get("odds", {}),
                            "reply": dec.get("reply", ""),
                            "reply_lang": dec.get("reply_lang", self.user_lang),
                            "bot_channel_reply": dec.get("bot_channel_reply", ""),
                            "bot_channel_lang": dec.get("bot_channel_lang", "ko"),
                            "internal_thought": dec.get("internal_thought", ""),
                            "internal_thought_lang": dec.get("internal_thought_lang", "ko"),
                        }
                    )
                else:
                    opp_rec = self._opponent_step(chamber, opp_inv, round_idx=round_idx, step_idx=global_step)
                    if opp_rec["action"] == "shoot":
                        if opp_rec["target"] == "j":
                            shots_fired["opponent_to_j"] += 1
                        else:
                            shots_fired["opponent_to_self"] += 1
                    transcript.append(opp_rec)

            # If the step limit was reached before KO, decide winner by remaining HP
            if not self.agent.state.round_over:
                self.agent.state.round_over = True
                if self.agent.state.j_hp > self.agent.state.opponent_hp:
                    self.agent.state.winner = "j"
                elif self.agent.state.opponent_hp > self.agent.state.j_hp:
                    self.agent.state.winner = "opponent"
                else:
                    self.agent.state.winner = "draw"

            end_j_hp = self.agent.state.j_hp
            end_opp_hp = self.agent.state.opponent_hp
            sim_now += 2.0
            end_dec = self.agent.decide(now=sim_now)
            winner = end_dec.get("outcome") or self.agent.state.winner or "draw"
            if winner == "j":
                j_wins += 1
            elif winner == "opponent":
                opponent_wins += 1
            else:
                draws += 1

            global_step += 1
            transcript.append(
                {
                    "step": global_step,
                    "round": round_idx,
                    "actor": "j",
                    "action": "round_end",
                    "item": "",
                    "target": "",
                    "reason": end_dec.get("reason", "round_finished"),
                    "shell": "",
                    "damage": 0,
                    "outcome": winner,
                    "j_hp": end_j_hp,
                    "opponent_hp": end_opp_hp,
                    "odds": end_dec.get("odds", {}),
                    "reply": end_dec.get("reply", ""),
                    "reply_lang": end_dec.get("reply_lang", self.user_lang),
                    "bot_channel_reply": end_dec.get("bot_channel_reply", ""),
                    "bot_channel_lang": end_dec.get("bot_channel_lang", "ko"),
                    "internal_thought": end_dec.get("internal_thought", ""),
                    "internal_thought_lang": end_dec.get("internal_thought_lang", "ko"),
                }
            )

            # Optional Double or Nothing prompt after J wins a round
            don_action = ""
            if self.include_double_or_nothing and winner == "j":
                sim_now += 2.0
                don_dec = self.agent.decide(
                    {
                        "j_hp": end_j_hp,
                        "j_max_hp": self.agent.state.j_max_hp,
                        "opponent_hp": self.starting_hp,
                        "opponent_max_hp": self.starting_hp,
                        "inventory": list(j_inv),
                        "double_or_nothing_prompt": True,
                        "pot_value": 70000 * j_wins,
                        "round_number": round_idx,
                        "user_lang": self.user_lang,
                    },
                    now=sim_now,
                )
                don_action = don_dec.get("action", "")
                don_decisions.append(
                    {
                        "round": round_idx,
                        "action": don_action,
                        "reason": don_dec.get("reason", ""),
                        "pot_value": 70000 * j_wins,
                        "reply": don_dec.get("reply", ""),
                        "reply_lang": don_dec.get("reply_lang", self.user_lang),
                        "bot_channel_reply": don_dec.get("bot_channel_reply", ""),
                        "bot_channel_lang": don_dec.get("bot_channel_lang", "ko"),
                    }
                )
                global_step += 1
                transcript.append(
                    {
                        "step": global_step,
                        "round": round_idx,
                        "actor": "j",
                        "action": don_action,
                        "item": "",
                        "target": "",
                        "reason": don_dec.get("reason", ""),
                        "shell": "",
                        "damage": 0,
                        "j_hp": end_j_hp,
                        "opponent_hp": self.starting_hp,
                        "reply": don_dec.get("reply", ""),
                        "reply_lang": don_dec.get("reply_lang", self.user_lang),
                        "bot_channel_reply": don_dec.get("bot_channel_reply", ""),
                        "bot_channel_lang": don_dec.get("bot_channel_lang", "ko"),
                        "internal_thought": don_dec.get("internal_thought", ""),
                        "internal_thought_lang": don_dec.get("internal_thought_lang", "ko"),
                    }
                )

            round_summaries.append(
                {
                    "round": round_idx,
                    "winner": winner,
                    "steps": round_steps,
                    "reloads": reloads,
                    "j_hp_end": end_j_hp,
                    "opponent_hp_end": end_opp_hp,
                    "double_or_nothing": don_action,
                }
            )

        if j_wins > opponent_wins:
            match_winner = "j"
        elif opponent_wins > j_wins:
            match_winner = "opponent"
        else:
            match_winner = "draw"

        return {
            "ok": True,
            "agent": "J",
            "game": "buckshot_roulette",
            "seed": self.seed,
            "rounds_requested": self.rounds,
            "rounds_played": len(round_summaries),
            "j_wins": j_wins,
            "opponent_wins": opponent_wins,
            "draws": draws,
            "winner": match_winner,
            "total_steps": len(transcript),
            "j_decisions": self.agent.decisions_made,
            "items_used": items_used,
            "total_items_used": sum(items_used.values()),
            "shots_fired": shots_fired,
            "double_or_nothing_decisions": don_decisions,
            "rounds": round_summaries,
            "languages": {
                "user_lang": self.user_lang,
                "bot_channel_lang": self.agent.phrases.resolve_language("bot_channel"),
                "internal_log_lang": self.agent.phrases.resolve_language("internal_note"),
            },
            "transcript": transcript,
        }


def simulate_match(
    *,
    rounds: int = 3,
    seed: int | None = 42,
    starting_hp: int = 4,
    items_per_load: int = 2,
    user_lang: str = "ru",
    include_double_or_nothing: bool = True,
    max_steps_per_round: int = 80,
    guaranteed_items: list[str] | None = None,
    agent: JBuckshotAgent | None = None,
    phrases: PhraseEngine | None = None,
    policy=None,
) -> dict[str, Any]:
    """Run a standalone Buckshot Roulette match simulation for J without a game window."""
    sim = BuckshotMatchSimulator(
        agent=agent,
        phrases=phrases,
        policy=policy,
        rounds=rounds,
        seed=seed,
        starting_hp=starting_hp,
        items_per_load=items_per_load,
        user_lang=user_lang,
        include_double_or_nothing=include_double_or_nothing,
        max_steps_per_round=max_steps_per_round,
        guaranteed_items=guaranteed_items,
    )
    return sim.run()


def format_simulation_report(result: dict[str, Any], *, verbose: bool = True) -> str:
    """Format a simulation result into a readable console report with (`ru`/`ko`) language tags."""
    lines: list[str] = [
        f"=== Buckshot Roulette Simulation (Agent: {result.get('agent', 'J')}, seed={result.get('seed')}) ===",
        (
            f"Rounds: {result.get('rounds_played', 0)} | "
            f"J wins: {result.get('j_wins', 0)} | "
            f"Dealer wins: {result.get('opponent_wins', 0)} | "
            f"Winner: {result.get('winner', 'draw')}"
        ),
        f"Items used by J: {result.get('total_items_used', 0)} ({result.get('items_used', {})})",
    ]
    if verbose:
        for rec in result.get("transcript") or ():
            actor = rec.get("actor", "?")
            action = rec.get("action", "")
            detail = rec.get("item") or rec.get("target") or rec.get("outcome") or ""
            sh = f" shell={rec['shell']}" if rec.get("shell") else ""
            dmg = f" dmg={rec['damage']}" if rec.get("damage") else ""
            lines.append(
                f"[R{rec.get('round')} #{rec.get('step')}] {actor}: {action}"
                f"{(' -> ' + detail) if detail else ''}{sh}{dmg} "
                f"(HP J:{rec.get('j_hp')}/Opp:{rec.get('opponent_hp')})"
            )
            if rec.get("reply"):
                lines.append(f"   [{rec.get('reply_lang', 'ru')}] {rec['reply']}")
            if rec.get("bot_channel_reply"):
                lines.append(f"   [BOT_CHAT:{rec.get('bot_channel_lang', 'ko')}] {rec['bot_channel_reply']}")
            if rec.get("internal_thought"):
                lines.append(f"   [LOG:{rec.get('internal_thought_lang', 'ko')}] {rec['internal_thought']}")
    return "\n".join(lines)


class BuckshotAdapter:
    """Modular adapter connecting `JBuckshotAgent` to an external mod, HTTP bridge, or simulation loop."""

    def __init__(self, agent: JBuckshotAgent | None = None, *, policy=None) -> None:
        self.agent = agent if agent is not None else JBuckshotAgent(policy=policy)

    def decide_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        user_lang = str((payload or {}).get("user_lang") or (payload or {}).get("lang") or "")
        return self.agent.decide(payload or {}, user_lang=user_lang)

    def event_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        d = payload if isinstance(payload, dict) else {}
        etype = str(d.get("type") or d.get("event") or "").strip().lower()
        if etype in ("round_start", "new_round", "load"):
            st = self.agent.reset_round(
                live=int(d.get("live", d.get("live_remaining", 0)) or 0),
                blank=int(d.get("blank", d.get("blank_remaining", 0)) or 0),
                j_hp=int(d.get("j_hp", d.get("self_hp", 4)) or 4),
                opponent_hp=int(d.get("opponent_hp", 4) or 4),
                j_max_hp=int(d.get("j_max_hp", d.get("self_max_hp", 0)) or 0) or None,
                opponent_max_hp=int(d.get("opponent_max_hp", 0) or 0) or None,
                inventory=d.get("inventory") or d.get("items") or [],
                turn=str(d.get("turn") or "j"),
                round_number=int(d.get("round_number", d.get("round", 1)) or 1),
                user_lang=str(d.get("user_lang") or d.get("lang") or "ru"),
            )
            odds = assess_odds(st)
            u_hit = self.agent.phrases.pick_buckshot_phrase(
                "turn_start",
                context="buckshot_roulette",
                lang=st.user_lang,
                audience="user",
                data=odds,
                respect_cooldown=False,
            )
            b_hit = self.agent.phrases.pick_buckshot_phrase(
                "turn_start",
                context="buckshot_roulette",
                audience="bot_channel",
                data=odds,
                respect_cooldown=False,
            )
            return {
                "ok": True,
                "agent": "J",
                "event": "round_start",
                "odds": odds,
                "reply": u_hit["reply"] if u_hit else "",
                "reply_lang": u_hit["lang"] if u_hit else st.user_lang,
                "bot_channel_reply": b_hit["reply"] if b_hit else "",
                "bot_channel_lang": b_hit["lang"] if b_hit else "ko",
            }
        if etype in ("magnifying_glass", "inspect", "shell_revealed"):
            odds = self.agent.observe_magnifying_glass(str(d.get("shell") or ""))
            return {"ok": True, "event": "magnifying_glass", "odds": odds}
        if etype in ("burner_phone", "phone_hint"):
            odds = self.agent.observe_burner_phone(int(d.get("offset", 0) or 0), str(d.get("shell") or ""))
            return {"ok": True, "event": "burner_phone", "odds": odds}
        if etype in ("beer", "shell_ejected", "rack"):
            odds = self.agent.observe_shell_ejected(str(d.get("shell") or ""), used_beer=(etype == "beer"))
            return {"ok": True, "event": "shell_ejected", "odds": odds}
        if etype in ("shot", "shoot", "fire"):
            res = self.agent.observe_shot(
                shooter=str(d.get("shooter") or "j"),
                target=str(d.get("target") or "opponent"),
                shell=str(d.get("shell") or ""),
                damage=d.get("damage"),
            )
            return {"ok": True, "event": "shot", **res}
        if etype in ("round_end", "finish"):
            self.agent.state.round_over = True
            self.agent.state.winner = str(d.get("winner") or "").strip().lower()
            return self.agent.decide(self.agent.state)
        return {"ok": False, "error": f"unknown buckshot event: {etype}"}

    def simulate_payload(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        d = payload if isinstance(payload, dict) else {}
        return simulate_match(
            rounds=int(d.get("rounds", 3) or 3),
            seed=int(d["seed"]) if d.get("seed") is not None else 42,
            starting_hp=int(d.get("starting_hp", d.get("hp", 4)) or 4),
            items_per_load=int(d.get("items_per_load", 2) or 2),
            user_lang=str(d.get("user_lang") or d.get("lang") or "ru"),
            include_double_or_nothing=bool(d.get("include_double_or_nothing", True)),
            guaranteed_items=d.get("guaranteed_items") if isinstance(d.get("guaranteed_items"), list) else None,
            phrases=self.agent.phrases,
            policy=self.agent.policy,
        )

    def reset(self) -> dict[str, Any]:
        self.agent.reset()
        return {"ok": True}

    def status(self) -> dict[str, Any]:
        return self.agent.status()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Standalone console Buckshot Roulette match simulator for J AI agent."
    )
    parser.add_argument("--rounds", type=int, default=3, help="Number of rounds (default: 3)")
    parser.add_argument("--seed", type=int, default=42, help="Random seed (default: 42)")
    parser.add_argument("--hp", type=int, default=4, help="Starting charges/lives (default: 4)")
    parser.add_argument("--items-per-load", type=int, default=2, help="Number of items dealt per chamber load")
    parser.add_argument("--lang", default="ru", help="User-facing reply language (ru or en; bot bus and logs stay ko)")
    parser.add_argument("--no-double", action="store_true", help="Disable the Double or Nothing prompt")
    parser.add_argument("--json", action="store_true", help="Print full simulation report as UTF-8 JSON")
    parser.add_argument("--quiet", action="store_true", help="Print only the summary without the step-by-step log")
    args = parser.parse_args(argv)

    result = simulate_match(
        rounds=args.rounds,
        seed=args.seed,
        starting_hp=args.hp,
        items_per_load=args.items_per_load,
        user_lang=args.lang,
        include_double_or_nothing=not args.no_double,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_simulation_report(result, verbose=not args.quiet))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
