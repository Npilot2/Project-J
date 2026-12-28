#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Inter-bot communication bus (Bot-to-Bot Bus) for the J, N, V, and Cyn squad (Discord + local HTTP bridge).

Provides:
  1. A dedicated bot-chat Discord channel (`BOT_CHAT_CHANNEL_ID`) and a local bus in Core (`127.0.0.1:8765/bot_bus/*`).
  2. Strict default rate limits configured via `.env` / `j_config.py`:
       • BOT_DIALOG_MAX_TURNS=3       — maximum consecutive turns per dialog chain;
       • BOT_DIALOG_COOLDOWN_SEC=300  — minimum cooldown (5 minutes) between dialogs;
       • BOT_ALLOWED_IDS=...          — whitelist of allowed peer bot IDs (unknown bots are ignored).
  3. Strict human-message filter in regular Discord channels:
       bots ignore human messages without an @mention, a configured trigger name (`J`, `SD J`, etc.),
       or the command prefix (`!`).
  4. Ready for cloning across N, V, and Cyn:
       changing `BOT_NAME` / `BOT_ID` / `BOT_PERSONA_MODULE` (and adding `persona_<name>.py`)
       automatically loads the bot's profile, triggers, and inter-character banter lines
       while connecting to the shared bus under the same limits.
"""
from __future__ import annotations

import json
import os
import random
import re
import threading
import time
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from j_dialogue import CombinatorialDialogueEngine, load_persona_profile
from j_phrases import PhraseEngine
from persona_j import PERSONA_J

DEFAULT_MAX_TURNS = 3
DEFAULT_COOLDOWN_SEC = 300.0
DEFAULT_CHANNEL_KEY = "local_bus"
DEFAULT_NATIVE_LANG = "ko"
DEFAULT_USER_LANG = "ru"


def resolve_reply_language(
    audience: str = "user",
    *,
    user_lang: str = "",
    native_lang: str = "",
) -> str:
    """Select the reply language by audience:
    - for the bot-to-bot channel (`BOT_CHAT_CHANNEL_ID`) and internal notes: the bot's native language (for J: `ko`);
    - for user-facing messages: the user's selected language (`ru` by default).
    """
    aud = (audience or "user").strip().lower()
    if aud in ("bot", "bot_bus", "bot_channel", "interbot", "internal", "internal_note", "note"):
        cand = (native_lang or os.environ.get("BOT_NATIVE_LANG") or DEFAULT_NATIVE_LANG).strip().lower()
        return cand or DEFAULT_NATIVE_LANG
    cand_u = (user_lang or "").strip().lower()
    return cand_u or DEFAULT_USER_LANG


def _parse_int(raw: str | None, default: int, minimum: int = 1) -> int:
    try:
        val = int(str(raw if raw is not None else default).strip() or default)
    except ValueError:
        val = default
    return max(minimum, val)


def _parse_float(raw: str | None, default: float, minimum: float = 0.0) -> float:
    try:
        val = float(str(raw if raw is not None else default).strip() or default)
    except ValueError:
        val = default
    return max(minimum, val)


def _parse_csv(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return ()
    return tuple(x.strip() for x in str(raw).split(",") if x.strip())


def resolve_peer_agent_name(name_or_id: str) -> str:
    """Normalize a peer bot's name or ID to a squad key (J / N / V / Cyn / default)."""
    raw = (name_or_id or "").strip()
    if not raw:
        return "default"
    low = raw.lower().replace("ё", "е")
    tokens = re.findall(r"[a-zа-я0-9]+", low)
    for key, aliases in (
        ("Cyn", ("cyn", "син", "solver")),
        ("N", ("n", "sdn", "эн", "н")),
        ("V", ("v", "sdv", "ви")),
        ("J", ("j", "sdj", "джей")),
    ):
        if low in aliases or any(t in aliases for t in tokens):
            return key
    return "default"


def trigger_names_for_persona(persona: dict[str, Any] | None = None, env_override: str | None = None) -> tuple[str, ...]:
    """Return trigger names for the bot: from `BOT_TRIGGERS` (if set) or from the `persona_*.py` profile."""
    raw = env_override if env_override is not None else os.environ.get("BOT_TRIGGERS", "")
    from_env = _parse_csv(raw)
    if from_env:
        return from_env
    p = persona if isinstance(persona, dict) else PERSONA_J
    raw_tr = p.get("trigger_names")
    if isinstance(raw_tr, (list, tuple)):
        cleaned = tuple(str(x).strip() for x in raw_tr if str(x).strip())
        if cleaned:
            return cleaned
    aid = str(p.get("agent_id") or "J").strip()
    disp = str(p.get("display_name") or aid).strip()
    out = [aid]
    if disp and disp != aid:
        out.append(disp)
    return tuple(out)


def has_trigger_name(text: str, triggers: tuple[str, ...] | list[str]) -> bool:
    """Check whether a trigger name appears with word boundaries (so 'J' does not match 'Java' or 'JSON')."""
    t = (text or "").strip()
    if not t:
        return False
    for tr in triggers:
        clean = (tr or "").strip()
        if not clean:
            continue
        pat = rf"(?<!\w){re.escape(clean)}(?!\w)"
        if re.search(pat, t, re.I | re.UNICODE):
            return True
    return False


def should_respond_to_human(
    content: str,
    *,
    is_dm: bool = False,
    is_mentioned: bool = False,
    bot_id: str = "",
    triggers: tuple[str, ...] | list[str] = (),
    command_prefix: str = "!",
) -> bool:
    """Human-message rule for Discord:
    in guild channels, respond ONLY on a direct @mention, a configured trigger name (J, SD J, etc.),
    or a command prefix (!). Direct messages (DMs) always pass through.
    """
    if is_dm:
        return True
    raw = (content or "").strip()
    if is_mentioned:
        return True
    if bot_id and re.search(rf"<@!?{re.escape(str(bot_id))}>", raw):
        return True
    if command_prefix and raw.startswith(command_prefix):
        return True
    if has_trigger_name(raw, triggers):
        return True
    return False


def strip_human_trigger(content: str, *, bot_id: str = "", triggers: tuple[str, ...] | list[str] = ()) -> str:
    """Strip the bot's @mention and any leading trigger-name address (e.g., 'J, hello' -> 'hello')."""
    text = (content or "").strip()
    if bot_id:
        text = re.sub(rf"<@!?{re.escape(str(bot_id))}>", "", text).strip()
    if not text or text.startswith("!"):
        return text
    ordered = sorted((str(x).strip() for x in triggers if str(x).strip()), key=len, reverse=True)
    for tr in ordered:
        m = re.match(rf"^(?:(?:эй|слушай|hey|hi)\s+)?{re.escape(tr)}(?!\w)\s*[,:;\-—]?\s*(.*)$", text, re.I | re.UNICODE)
        if m:
            rest = m.group(1).strip()
            return rest if rest else text
    return text


@dataclass(frozen=True)
class BotBusConfig:
    bot_name: str = "J"
    bot_id: str = ""
    persona_module: str = ""
    channel_id: str = ""
    max_turns: int = DEFAULT_MAX_TURNS
    cooldown_sec: float = DEFAULT_COOLDOWN_SEC
    allowed_ids: frozenset[str] = field(default_factory=frozenset)
    triggers: tuple[str, ...] = ()
    native_lang: str = DEFAULT_NATIVE_LANG

    @classmethod
    def from_env(cls, persona: dict[str, Any] | None = None) -> "BotBusConfig":
        bot_name = (os.environ.get("BOT_NAME") or (persona or {}).get("agent_id") or "J").strip() or "J"
        bot_id = (os.environ.get("BOT_ID") or "").strip()
        persona_module = (os.environ.get("BOT_PERSONA_MODULE") or "").strip()
        loaded = persona if persona is not None else load_persona_profile(bot_name=bot_name, module_name=persona_module)
        channel_id = (os.environ.get("BOT_CHAT_CHANNEL_ID") or "").strip()
        max_turns = _parse_int(os.environ.get("BOT_DIALOG_MAX_TURNS"), DEFAULT_MAX_TURNS, minimum=1)
        cooldown_sec = _parse_float(os.environ.get("BOT_DIALOG_COOLDOWN_SEC"), DEFAULT_COOLDOWN_SEC, minimum=0.0)
        allowed_raw = _parse_csv(os.environ.get("BOT_ALLOWED_IDS"))
        allowed_ids = frozenset(x.strip() for x in allowed_raw if x.strip())
        triggers = trigger_names_for_persona(loaded)
        eff_name = str(loaded.get("agent_id") or bot_name)
        env_native = (os.environ.get("BOT_NATIVE_LANG") or "").strip().lower()
        persona_native = str(loaded.get("native_lang") or "").strip().lower()
        native_lang = env_native or persona_native or (DEFAULT_NATIVE_LANG if eff_name.strip().lower() == "j" else DEFAULT_USER_LANG)
        return cls(
            bot_name=eff_name,
            bot_id=bot_id,
            persona_module=persona_module,
            channel_id=channel_id,
            max_turns=max_turns,
            cooldown_sec=cooldown_sec,
            allowed_ids=allowed_ids,
            triggers=triggers,
            native_lang=native_lang,
        )


@dataclass
class _DialogChain:
    dialog_id: str = ""
    turns: int = 0
    last_sender_id: str = ""
    last_sender_name: str = ""
    last_turn_at: float = 0.0
    cooldown_until: float = 0.0
    closed: bool = False


class BotToBotBus:
    """Inter-bot communication bus enforcing peer whitelisting, turn limits, and dialog cooldowns."""

    def __init__(
        self,
        *,
        config: BotBusConfig | None = None,
        persona: dict[str, Any] | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.persona: dict[str, Any] = persona if persona is not None else load_persona_profile(
            bot_name=(config.bot_name if config else None),
            module_name=(config.persona_module if config else None),
        )
        self.config: BotBusConfig = config if config is not None else BotBusConfig.from_env(self.persona)
        self.dialogue = CombinatorialDialogueEngine(self.persona, history_size=15, rng=rng)
        self._rng = rng or random
        self._lock = threading.RLock()
        self._chains: dict[str, _DialogChain] = {}
        self._messages: deque[dict[str, Any]] = deque(maxlen=60)
        self._registered: dict[str, dict[str, Any]] = {}
        self._seq: int = 0
        self._dialog_counter: int = 0
        self._recent_banter: deque[str] = deque(maxlen=15)
        self._seen_message_ids: deque[str] = deque(maxlen=128)
        self._phrases: PhraseEngine | None = None

        # Register this bot's own profile on the bus immediately
        self.register_bot(
            bot_id=self.config.bot_id or self.config.bot_name,
            bot_name=self.config.bot_name,
            persona_module=self.config.persona_module or f"persona_{self.config.bot_name.lower()}",
            triggers=list(self.config.triggers),
        )

    def _channel_key(self, channel_id: str | None) -> str:
        cid = str(channel_id or self.config.channel_id or DEFAULT_CHANNEL_KEY).strip()
        return cid or DEFAULT_CHANNEL_KEY

    def _chain(self, channel_id: str | None) -> _DialogChain:
        ck = self._channel_key(channel_id)
        ch = self._chains.get(ck)
        if ch is None:
            ch = self._chains[ck] = _DialogChain()
        return ch

    def _refresh_chain_locked(self, ch: _DialogChain, now: float) -> None:
        if ch.closed and now >= ch.cooldown_until:
            ch.closed = False
            ch.turns = 0
            ch.dialog_id = ""
            ch.last_sender_id = ""
            ch.last_sender_name = ""
            return
        # Release the slot if an open chain stalled without a reply longer than cooldown (or 60s)
        stale_sec = max(60.0, self.config.cooldown_sec) if self.config.cooldown_sec > 0 else 60.0
        if not ch.closed and ch.turns > 0 and ch.last_turn_at > 0 and (now - ch.last_turn_at) >= stale_sec:
            ch.turns = 0
            ch.dialog_id = ""
            ch.last_sender_id = ""
            ch.last_sender_name = ""

    def is_allowed_bot(self, bot_id: str, bot_name: str = "") -> bool:
        """Check the `BOT_ALLOWED_IDS` whitelist. When empty, all external bots are rejected."""
        allowed = self.config.allowed_ids
        if not allowed:
            return False
        bid = str(bot_id or "").strip()
        bname = str(bot_name or "").strip()
        allowed_low = {a.lower() for a in allowed}
        if bid and (bid in allowed or bid.lower() in allowed_low):
            return True
        if bname and (bname in allowed or bname.lower() in allowed_low):
            return True
        return False

    def is_bot_channel(self, channel_id: str | None) -> bool:
        target = self.config.channel_id
        if not target:
            return False
        return str(channel_id or "").strip() == target

    def register_bot(
        self,
        *,
        bot_id: str,
        bot_name: str,
        persona_module: str = "",
        triggers: list[str] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        key = str(bot_id or bot_name).strip() or "unknown"
        with self._lock:
            entry = {
                "bot_id": key,
                "bot_name": str(bot_name or key).strip(),
                "persona_module": str(persona_module or "").strip(),
                "triggers": list(triggers or ()),
                "last_seen": round(ts, 3),
                "allowed": self.is_allowed_bot(key, bot_name),
            }
            self._registered[key] = entry
            return dict(entry)

    def _ko_constructor_reply(self) -> str:
        if self._phrases is None:
            self._phrases = PhraseEngine(rng=self._rng)
        hit = self._phrases.compose_ko_reply(context="bot_channel")
        return str(hit.get("reply") or "") if isinstance(hit, dict) else ""

    def compose_ko_message(self) -> str:
        """Generate a 6x6x6 Korean reply from `ko_constructor` without immediate repeats for the bot channel."""
        with self._lock:
            return self._ko_constructor_reply()

    def compose_buckshot_bot_message(
        self,
        category: str = "odds_assessment",
        *,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return a Korean J reply from `buckshot_roulette.ko` for the `BOT_CHAT_CHANNEL_ID` bot channel."""
        with self._lock:
            if self._phrases is None:
                self._phrases = PhraseEngine(rng=self._rng)
            hit = self._phrases.pick_buckshot_phrase(
                category,
                context="buckshot_roulette",
                audience="bot_channel",
                data=data,
                respect_cooldown=False,
            )
            if isinstance(hit, dict) and hit.get("reply"):
                return {
                    "ok": True,
                    "agent": "J",
                    "category": str(hit.get("category") or category),
                    "lang": str(hit.get("lang") or "ko"),
                    "reply": str(hit["reply"]),
                }
            ko_fb = self._ko_constructor_reply()
            return {
                "ok": bool(ko_fb),
                "agent": "J",
                "category": category,
                "lang": "ko",
                "reply": ko_fb,
            }

    def _pick_banter(
        self,
        kind: str,
        peer_name: str,
        persona: dict[str, Any] | None = None,
        lang: str | None = None,
    ) -> str:
        p = persona if isinstance(persona, dict) else self.persona
        banter = p.get("bot_banter") if isinstance(p.get("bot_banter"), dict) else {}
        target_lang = resolve_reply_language(
            "bot_channel",
            native_lang=(lang or str(p.get("native_lang") or "") or self.config.native_lang),
        )
        peer_key = resolve_peer_agent_name(peer_name)

        pool: list[str] = []
        by_lang = banter.get("by_lang") if isinstance(banter.get("by_lang"), dict) else {}
        lang_bank = by_lang.get(target_lang) if isinstance(by_lang.get(target_lang), dict) else None
        if lang_bank and isinstance(lang_bank.get(kind), dict):
            bucket = lang_bank[kind]
            pool = list(bucket.get(peer_key) or bucket.get("default") or ())
        if not pool:
            bucket = banter.get(kind) if isinstance(banter.get(kind), dict) else {}
            pool = list(bucket.get(peer_key) or bucket.get("default") or ())
        if not pool:
            if target_lang == "ko":
                ko_line = self._ko_constructor_reply()
                if ko_line:
                    self._recent_banter.append(ko_line)
                    return ko_line
            # Fallback to the profile's combinatorial dialogue engine
            fb_lang = target_lang if target_lang in ("ru", "en") else "ru"
            return self.dialogue.compose("chat_discord", lang=fb_lang, with_addressing=False)
        fresh = [x for x in pool if x not in self._recent_banter]
        chosen = self._rng.choice(fresh or pool)
        self._recent_banter.append(chosen)
        return chosen

    def generate_opener(
        self,
        to_bot: str = "default",
        persona: dict[str, Any] | None = None,
        lang: str | None = None,
    ) -> str:
        with self._lock:
            return self._pick_banter("openers", to_bot, persona=persona, lang=lang)

    def generate_reply(
        self,
        from_bot: str = "default",
        incoming_text: str = "",
        persona: dict[str, Any] | None = None,
        lang: str | None = None,
    ) -> str:
        with self._lock:
            return self._pick_banter("replies", from_bot, persona=persona, lang=lang)

    def _append_msg_locked(
        self,
        *,
        channel_id: str,
        dialog_id: str,
        from_id: str,
        from_bot: str,
        to_bot: str,
        text: str,
        turn: int,
        now: float,
    ) -> dict[str, Any]:
        self._seq += 1
        msg = {
            "seq": self._seq,
            "channel_id": channel_id,
            "dialog_id": dialog_id,
            "from_id": from_id,
            "from_bot": from_bot,
            "to_bot": to_bot,
            "text": text,
            "lang": self.config.native_lang,
            "turn": turn,
            "max_turns": self.config.max_turns,
            "ts": round(now, 3),
        }
        self._messages.append(msg)
        return msg

    def _close_chain_locked(self, ch: _DialogChain, now: float) -> None:
        ch.closed = True
        ch.cooldown_until = now + self.config.cooldown_sec

    def _can_post_locked(
        self,
        ch: _DialogChain,
        *,
        sender_id: str,
        sender_name: str,
        now: float,
        require_whitelist: bool = True,
    ) -> tuple[bool, str, float]:
        self._refresh_chain_locked(ch, now)
        if require_whitelist and not self.is_allowed_bot(sender_id, sender_name):
            return False, "not_whitelisted", 0.0
        if ch.closed or now < ch.cooldown_until:
            rem = max(0.0, ch.cooldown_until - now)
            return False, "cooldown_active", rem
        if ch.turns >= self.config.max_turns:
            self._close_chain_locked(ch, now)
            return False, "max_turns_reached", self.config.cooldown_sec
        return True, "ok", 0.0

    def initiate_dialog(
        self,
        *,
        from_id: str = "",
        from_bot: str = "",
        to_bot: str = "N",
        channel_id: str | None = None,
        text: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        """Initiate a short bot-to-bot dialog chain (turn 1 of BOT_DIALOG_MAX_TURNS), respecting cooldown and whitelist."""
        ts = time.time() if now is None else float(now)
        sid = str(from_id or self.config.bot_id or self.config.bot_name).strip()
        sname = str(from_bot or self.config.bot_name).strip() or "J"
        ck = self._channel_key(channel_id)

        with self._lock:
            ch = self._chain(ck)
            ok, reason, rem = self._can_post_locked(ch, sender_id=sid, sender_name=sname, now=ts, require_whitelist=True)
            if not ok:
                return {
                    "ok": False,
                    "allowed": False,
                    "reason": reason,
                    "cooldown_remaining": round(rem, 2),
                    "turns": ch.turns,
                    "max_turns": self.config.max_turns,
                }
            if ch.turns > 0:
                return {
                    "ok": False,
                    "allowed": False,
                    "reason": "dialog_already_active",
                    "cooldown_remaining": 0.0,
                    "turns": ch.turns,
                    "max_turns": self.config.max_turns,
                }

            self._dialog_counter += 1
            ch.dialog_id = f"dlg-{self._dialog_counter}"
            ch.turns = 1
            ch.last_sender_id = sid
            ch.last_sender_name = sname
            ch.last_turn_at = ts

            body = (text or "").strip() or self._pick_banter("openers", to_bot)
            msg = self._append_msg_locked(
                channel_id=ck,
                dialog_id=ch.dialog_id,
                from_id=sid,
                from_bot=sname,
                to_bot=str(to_bot or "default"),
                text=body,
                turn=ch.turns,
                now=ts,
            )
            closed = False
            if ch.turns >= self.config.max_turns:
                self._close_chain_locked(ch, ts)
                closed = True
            return {
                "ok": True,
                "allowed": True,
                "reason": "ok",
                "lang": self.config.native_lang,
                "dialog_id": ch.dialog_id,
                "turn": ch.turns,
                "max_turns": self.config.max_turns,
                "dialog_closed": closed,
                "cooldown_until": round(ch.cooldown_until, 3) if closed else 0.0,
                "text": body,
                "message": msg,
            }

    def post_message(
        self,
        *,
        from_id: str,
        from_bot: str,
        text: str,
        to_bot: str = "",
        channel_id: str | None = None,
        auto_reply: bool = False,
        self_bot_id: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        """Accept a bot message on the bus (HTTP / local bridge), enforce limits, and optionally generate an auto-reply."""
        ts = time.time() if now is None else float(now)
        sid = str(from_id or from_bot).strip()
        sname = str(from_bot or sid).strip()
        body = (text or "").strip()
        ck = self._channel_key(channel_id)
        my_id = str(self_bot_id or self.config.bot_id or self.config.bot_name).strip()

        if not body:
            return {"ok": False, "allowed": False, "reason": "empty_text"}

        with self._lock:
            ch = self._chain(ck)
            ok, reason, rem = self._can_post_locked(ch, sender_id=sid, sender_name=sname, now=ts, require_whitelist=True)
            if not ok:
                return {
                    "ok": False,
                    "allowed": False,
                    "reason": reason,
                    "cooldown_remaining": round(rem, 2),
                    "turns": ch.turns,
                    "max_turns": self.config.max_turns,
                    "reply": "",
                }

            if not ch.dialog_id:
                self._dialog_counter += 1
                ch.dialog_id = f"dlg-{self._dialog_counter}"
            ch.turns += 1
            ch.last_sender_id = sid
            ch.last_sender_name = sname
            ch.last_turn_at = ts

            in_msg = self._append_msg_locked(
                channel_id=ck,
                dialog_id=ch.dialog_id,
                from_id=sid,
                from_bot=sname,
                to_bot=str(to_bot or self.config.bot_name),
                text=body,
                turn=ch.turns,
                now=ts,
            )

            if ch.turns >= self.config.max_turns:
                self._close_chain_locked(ch, ts)
                return {
                    "ok": True,
                    "allowed": True,
                    "reason": "max_turns_reached",
                    "dialog_id": ch.dialog_id,
                    "turn": ch.turns,
                    "max_turns": self.config.max_turns,
                    "dialog_closed": True,
                    "cooldown_remaining": round(self.config.cooldown_sec, 2),
                    "message": in_msg,
                    "reply": "",
                }

            reply_text = ""
            reply_msg = None
            closed = False
            if auto_reply and sid != my_id:
                reply_text = self._pick_banter("replies", sname)
                ch.turns += 1
                ch.last_sender_id = my_id
                ch.last_sender_name = self.config.bot_name
                ch.last_turn_at = ts
                reply_msg = self._append_msg_locked(
                    channel_id=ck,
                    dialog_id=ch.dialog_id,
                    from_id=my_id,
                    from_bot=self.config.bot_name,
                    to_bot=sname,
                    text=reply_text,
                    turn=ch.turns,
                    now=ts,
                )
                if ch.turns >= self.config.max_turns:
                    self._close_chain_locked(ch, ts)
                    closed = True

            return {
                "ok": True,
                "allowed": True,
                "reason": "ok",
                "lang": self.config.native_lang,
                "dialog_id": ch.dialog_id,
                "turn": ch.turns,
                "max_turns": self.config.max_turns,
                "dialog_closed": closed,
                "cooldown_remaining": round(max(0.0, ch.cooldown_until - ts), 2) if closed else 0.0,
                "message": in_msg,
                "reply": reply_text,
                "reply_message": reply_msg,
            }

    def on_discord_bot_message(
        self,
        *,
        sender_id: str,
        sender_name: str,
        text: str,
        channel_id: str,
        self_bot_id: str = "",
        message_id: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        """Handle an incoming message from another bot in the dedicated `BOT_CHAT_CHANNEL_ID` Discord channel."""
        ts = time.time() if now is None else float(now)
        sid = str(sender_id or "").strip()
        my_id = str(self_bot_id or self.config.bot_id).strip()
        mid = str(message_id or "").strip()
        if my_id and sid == my_id:
            return {"should_reply": False, "reason": "self", "reply": ""}
        if not self.is_bot_channel(channel_id):
            return {"should_reply": False, "reason": "wrong_channel", "reply": ""}
        if not self.is_allowed_bot(sid, sender_name):
            return {"should_reply": False, "reason": "not_whitelisted", "reply": ""}
        if mid:
            with self._lock:
                if mid in self._seen_message_ids:
                    return {"should_reply": False, "reason": "duplicate_message", "reply": ""}
                self._seen_message_ids.append(mid)

        res = self.post_message(
            from_id=sid,
            from_bot=sender_name,
            text=text,
            to_bot=self.config.bot_name,
            channel_id=channel_id,
            auto_reply=True,
            self_bot_id=my_id or self.config.bot_name,
            now=ts,
        )
        reply = str(res.get("reply") or "")
        return {
            "should_reply": bool(reply),
            "reason": str(res.get("reason") or ""),
            "lang": self.config.native_lang,
            "reply": reply,
            "turn": int(res.get("turn", res.get("turns", 0)) or 0),
            "max_turns": self.config.max_turns,
            "dialog_closed": bool(res.get("dialog_closed", False)),
            "cooldown_remaining": float(res.get("cooldown_remaining", 0.0) or 0.0),
        }

    def poll_messages(
        self,
        *,
        since: int = 0,
        for_bot: str = "",
        channel_id: str = "",
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        since_i = max(0, int(since or 0))
        lim = max(1, min(100, int(limit or 20)))
        fb = (for_bot or "").strip().lower()
        cid = (channel_id or "").strip()
        with self._lock:
            out: list[dict[str, Any]] = []
            for m in self._messages:
                if m["seq"] <= since_i:
                    continue
                if cid and m["channel_id"] != cid:
                    continue
                if fb and m["from_id"].lower() == fb:
                    continue
                out.append(dict(m))
            return out[-lim:]

    def reset(self, channel_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            if channel_id:
                self._chains.pop(self._channel_key(channel_id), None)
            else:
                self._chains.clear()
                self._messages.clear()
                self._recent_banter.clear()
                self._seen_message_ids.clear()
            return {"ok": True}

    def status(self, now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        with self._lock:
            chains_info: dict[str, dict[str, Any]] = {}
            for ck, ch in self._chains.items():
                self._refresh_chain_locked(ch, ts)
                chains_info[ck] = {
                    "dialog_id": ch.dialog_id,
                    "turns": ch.turns,
                    "max_turns": self.config.max_turns,
                    "closed": ch.closed,
                    "cooldown_remaining": round(max(0.0, ch.cooldown_until - ts), 2),
                    "last_sender": ch.last_sender_name or ch.last_sender_id,
                }
            return {
                "bot_name": self.config.bot_name,
                "bot_id": self.config.bot_id,
                "native_lang": self.config.native_lang,
                "channel_id": self.config.channel_id,
                "max_turns": self.config.max_turns,
                "cooldown_sec": self.config.cooldown_sec,
                "allowed_ids": sorted(self.config.allowed_ids),
                "triggers": list(self.config.triggers),
                "registered_bots": list(self._registered.values()),
                "chains": chains_info,
                "messages_buffered": len(self._messages),
                "last_seq": self._seq,
            }


# ---------- Local bus HTTP client (127.0.0.1:8765/bot_bus/*) ----------
def _bus_http(url: str, path: str, payload: dict[str, Any] | None = None, timeout: float = 5.0) -> dict[str, Any] | None:
    target = url.rstrip("/") + path
    try:
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(target, data, {"Content-Type": "application/json"})
        else:
            req = urllib.request.Request(target)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            out = json.loads(resp.read().decode("utf-8"))
            return out if isinstance(out, dict) else None
    except Exception:
        return None


def bus_register(core_url: str, bot_id: str, bot_name: str, persona_module: str = "", triggers: list[str] | None = None) -> dict[str, Any] | None:
    return _bus_http(
        core_url,
        "/bot_bus/register",
        {"bot_id": bot_id, "bot_name": bot_name, "persona_module": persona_module, "triggers": list(triggers or ())},
    )


def bus_send(
    core_url: str,
    *,
    from_id: str,
    from_bot: str,
    text: str,
    to_bot: str = "",
    channel_id: str = "",
    auto_reply: bool = True,
) -> dict[str, Any] | None:
    return _bus_http(
        core_url,
        "/bot_bus/send",
        {
            "from_id": from_id,
            "from_bot": from_bot,
            "to_bot": to_bot,
            "channel_id": channel_id,
            "text": text,
            "auto_reply": bool(auto_reply),
        },
    )


def bus_initiate(
    core_url: str,
    *,
    from_id: str,
    from_bot: str,
    to_bot: str = "N",
    channel_id: str = "",
    text: str = "",
) -> dict[str, Any] | None:
    return _bus_http(
        core_url,
        "/bot_bus/initiate",
        {"from_id": from_id, "from_bot": from_bot, "to_bot": to_bot, "channel_id": channel_id, "text": text},
    )
