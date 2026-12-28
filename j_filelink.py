#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
File-based exchange with the Garry's Mod addon (GMod blocks Lua from making HTTP requests to localhost).

Exchange directory: <GarrysMod>/garrysmod/data/j
  addon writes   in_<id>.json   {"id": "...", "kind": "chat" | "event", "payload": {...}}
  bridge writes  out_<id>.json  {"id": "...", "reply": "...", "actions": [...]}

Text mode (Left 4 Dead 2): VScript uses <left4dead2>/ems/j, SourceMod plugin uses <left4dead2>/addons/sourcemod/data/j
  game writes    in_<id>.txt    lines: kind=chat|event, user=, id=, game=, type=, text=, end=1 (last line)
  bridge writes  out_<id>.txt   lines: reply=<response line> (may repeat), action=<type>
  Requests without a trailing end=1 line are treated as incomplete and waited on (stale broken files are deleted after 10s).

Game directory discovery: GMOD_DATA env var (in j.env), otherwise standard Steam paths
(including extra Steam libraries parsed from libraryfolders.vdf).
"""
from __future__ import annotations

import itertools
import json
import os
import re
import sys
import time
from pathlib import Path

STALE_SECONDS = 10      # Broken/incomplete requests older than this are removed
OLD_OUT_SECONDS = 120   # Responses/commands never picked up by the addon

_CMD_SEQ = itertools.count(1)

# 4 independent squad profiles for Garry's Mod (no unnamed Bot01)
GMOD_SQUAD_PROFILES: dict[str, dict[str, object]] = {
    "J": {
        "bot_id": "J",
        "bot_name": "SD J",
        "channel": "j",
        "default_port": 8765,
        "aliases": ("sd j", "sdj", "serial designation j", "джей", "джейка", "j"),
    },
    "N": {
        "bot_id": "N",
        "bot_name": "SD N",
        "channel": "n",
        "default_port": 8766,
        "aliases": ("sd n", "sdn", "serial designation n", "эн", "н", "n"),
    },
    "V": {
        "bot_id": "V",
        "bot_name": "SD V",
        "channel": "v",
        "default_port": 8767,
        "aliases": ("sd v", "sdv", "serial designation v", "ви", "v"),
    },
    "Cyn": {
        "bot_id": "Cyn",
        "bot_name": "SD Cyn",
        "channel": "cyn",
        "default_port": 8768,
        "aliases": ("sd cyn", "sdcyn", "serial designation cyn", "absolute solver", "solver", "син", "солвер", "cyn"),
    },
}

_GMOD_GROUP_CUES: tuple[str, ...] = (
    "все", "всем", "всех", "отряд", "отряду", "команда", "командой",
    "всей командой", "вся четверка", "вся четвёрка", "четверка", "четвёрка",
    "all", "everyone", "squad", "team",
)
_GMOD_MENTION_RE = re.compile(
    r"(?<!\w)(?:!gmod|!гмод|gmod|гмод|гмоде|гмода|гаррис(?:\s*мод[еа]?)?|garry'?s?\s*mod)(?!\w)",
    re.I | re.UNICODE,
)
_GMOD_QUESTION_BLOCK_RE = re.compile(
    r"(?:что такое|кто такой|кто такая|как работает|как зайти|расскажи(?:\s+про)?|"
    r"ты\s+(?:играешь|любишь|умеешь|знаешь)|вы\s+(?:играете|любите|умеете)|"
    r"what is|how does|do you play|tell me about)",
    re.I | re.UNICODE,
)
_GMOD_NARRATIVE_BLOCK_RE = re.compile(
    r"(?<!\w)(?:играл[аи]?|поиграл[аи]?|заходил[аи]?|выходил[аи]?|сидел[аи]?|был[аи]?|"
    r"пош[её]л|пошл[аи]|скачал[аи]?|установил[аи]?|нравится|люблю|обожаю|ненавижу|"
    r"played|playing|installed|love|like)(?!\w)",
    re.I | re.UNICODE,
)
_GMOD_JOIN_RE = re.compile(
    r"(?<!\w)(?:зайди|заходи|заходите|войди|входи|входите|подключись|подключайся|подключайтесь|"
    r"присоединяйся|присоединись|заспавнись|спавн|спавнься|появись|иди|идите|го|гоу|погнали|айда|давай|"
    r"join|enter|spawn|connect|come)(?!\w)"
    r"|(?:^|\s)(?:в|на|to|in|into)\s+(?:gmod|гмод|гаррис|garry'?s?\s*mod)(?!\w)",
    re.I | re.UNICODE,
)
_GMOD_ORDER_MAP: tuple[tuple[str, str], ...] = (
    ("status", r"(?<!\w)(?:status|статус|info|инфо|check|проверь)(?!\w)"),
    ("remove", r"(?<!\w)(?:leave|exit|remove|kick|despawn|выйди|выходи|выходите|уйди|уходи|уходите|отключись|отключайся|убери|уберись|кик|кикни)(?!\w)"),
    ("relax_off", r"(?<!\w)(?:relax_off|вставай|в\s+строй|отбой\s+отдыха)(?!\w)"),
    ("relax", r"(?<!\w)(?:relax|отдых|отдыхай|перерыв|привал)(?!\w)"),
    ("stealth", r"(?<!\w)(?:stealth|стелс|тихо|тихий)(?!\w)"),
    ("loud", r"(?<!\w)(?:loud|штурм|громко)(?!\w)"),
    ("follow", r"(?<!\w)(?:follow|следуй|за\s+мной|ко\s+мне)(?!\w)"),
    ("stop", r"(?<!\w)(?:hold|stop|стой|стоп|держи\s+позицию|замри)(?!\w)"),
    ("attack", r"(?<!\w)(?:attack|атакуй|огонь|фас)(?!\w)"),
    ("spawn", r"(?<!\w)(?:spawn|join|enter|connect|зайди|заходи|войди|заспавнись|спавн)(?!\w)"),
)


def _match_word_alias(norm_text: str, alias: str) -> bool:
    clean = (alias or "").strip().lower().replace("ё", "е")
    if not clean:
        return False
    return bool(re.search(rf"(?<![a-zа-яё0-9_]){re.escape(clean)}(?![a-zа-яё0-9_])", norm_text, re.I | re.UNICODE))


def normalize_gmod_bot_id(raw: str | None) -> str:
    """Normalize a bot name/ID to its canonical squad key: J, N, V, or Cyn."""
    val = (raw or "").strip()
    if not val:
        return "J"
    low = val.lower().replace("ё", "е")
    for canon, prof in GMOD_SQUAD_PROFILES.items():
        if low == canon.lower() or low in prof["aliases"]:
            return canon
    for canon, prof in GMOD_SQUAD_PROFILES.items():
        if any(_match_word_alias(low, a) for a in prof["aliases"]):
            return canon
    return val


def gmod_bot_identity(
    bot_id: str | None = None,
    bot_name: str | None = None,
    channel: str | None = None,
    bridge_port: int | None = None,
) -> dict[str, object]:
    """Return isolated GMod bot identity: bot_id, bot_name, channel (data/<ch>), and bridge_port."""
    raw_id = (
        bot_id
        or os.environ.get("GMOD_BOT_ID")
        or os.environ.get("BOT_NAME")
        or "J"
    ).strip()
    norm_id = normalize_gmod_bot_id(raw_id)
    prof = GMOD_SQUAD_PROFILES.get(norm_id, GMOD_SQUAD_PROFILES["J"])

    # When bot_id is passed explicitly (e.g., in tests for another unit), avoid mixing in another unit's GMOD_BOT_NAME/GMOD_CHANNEL from env
    env_bot_id = normalize_gmod_bot_id(os.environ.get("GMOD_BOT_ID") or os.environ.get("BOT_NAME") or "J")
    same_as_env = (bot_id is None) or (norm_id == env_bot_id)

    eff_name = (bot_name or (os.environ.get("GMOD_BOT_NAME") if same_as_env else "") or "").strip()
    if not eff_name:
        eff_name = str(prof["bot_name"])

    raw_ch = (channel or (os.environ.get("GMOD_CHANNEL") if same_as_env else "") or "").strip().lower()
    raw_ch = re.sub(r"[^a-z0-9_-]+", "", raw_ch)
    eff_channel = raw_ch or str(prof["channel"])

    if bridge_port is not None:
        eff_port = int(bridge_port)
    else:
        port_raw = (
            (os.environ.get("J_PORT") if same_as_env else "")
            or os.environ.get(f"{norm_id.upper()}_PORT")
            or str(prof["default_port"])
        ).strip()
        try:
            eff_port = int(port_raw)
        except ValueError:
            eff_port = int(prof["default_port"])

    return {
        "bot_id": norm_id,
        "bot_name": eff_name,
        "channel": eff_channel,
        "bridge_port": eff_port,
    }


def parse_gmod_command(
    text: str,
    *,
    self_bot_id: str | None = None,
    self_triggers: tuple[str, ...] | list[str] = (),
    is_mentioned: bool = False,
    is_dm: bool = False,
    self_discord_id: str = "",
) -> dict[str, object]:
    """Strict parser and router for Garry's Mod join/control commands by bot name.

    Rules:
      - Responds ONLY to an explicit address to this bot (J, SD J, @mention, or BOT_TRIGGERS)
        OR to a squad-wide group command ("all to gmod", "!gmod all", etc.).
      - Strictly ignores commands addressed to other bots ("N to gmod", "!gmod N", etc.).
      - Ignores unaddressed mentions ("join gmod", "!gmod") in shared channels without an @mention.
    """
    ident = gmod_bot_identity(bot_id=self_bot_id)
    my_id = str(ident["bot_id"])
    raw = (text or "").strip()
    base_result: dict[str, object] = {
        "is_gmod": False,
        "targeted": False,
        "reason": "not_gmod",
        "action": "",
        "scope": "single",
        "targets": (),
        "canonical": "",
        **ident,
    }
    if not raw:
        return base_result

    mention_ids = re.findall(r"<@!?(\d+)>", raw)
    if self_discord_id and str(self_discord_id) in mention_ids:
        is_mentioned = True
    other_discord_mention = bool(mention_ids) and not is_mentioned

    clean = re.sub(r"<@!?\d+>", " ", raw).strip()
    is_bang_gmod = bool(re.match(r"^!(?:gmod|гмод)(?!\w)", clean, re.I | re.UNICODE))
    if not is_bang_gmod:
        if not _GMOD_MENTION_RE.search(clean):
            return base_result
        if _GMOD_QUESTION_BLOCK_RE.search(clean) or _GMOD_NARRATIVE_BLOCK_RE.search(clean):
            return base_result

    # Detect action (spawn / remove / follow / stop / attack / relax / stealth / loud / status)
    action = ""
    for act_name, pat in _GMOD_ORDER_MAP:
        if re.search(pat, clean, re.I | re.UNICODE):
            action = act_name
            break
    if not action:
        if is_bang_gmod or _GMOD_JOIN_RE.search(clean):
            action = "spawn"
        else:
            return base_result

    norm_clean = clean.lower().replace("ё", "е")

    # Collect aliases for all 4 bots (+ extra triggers for the current bot, excluding the single-letter Russian preposition)
    alias_map: dict[str, list[str]] = {
        bid: list(prof["aliases"]) for bid, prof in GMOD_SQUAD_PROFILES.items()
    }
    extra_tr: list[str] = list(self_triggers or ())
    if self_bot_id is None and not extra_tr:
        extra_tr = [x.strip() for x in os.environ.get("BOT_TRIGGERS", "").split(",") if x.strip()]
    for tr in extra_tr:
        low_tr = str(tr).strip().lower().replace("ё", "е")
        if low_tr and low_tr != "в" and low_tr not in alias_map.setdefault(my_id, []):
            alias_map[my_id].append(low_tr)

    explicit_targets: list[str] = []
    for bid in ("J", "N", "V", "Cyn"):
        if any(_match_word_alias(norm_clean, alias) for alias in alias_map.get(bid, ())):
            explicit_targets.append(bid)

    has_group_cue = any(_match_word_alias(norm_clean, cue) for cue in _GMOD_GROUP_CUES) or ("--all" in norm_clean)

    # Strict target resolution:
    if has_group_cue:
        if not explicit_targets or my_id in explicit_targets:
            targeted, scope, reason = True, "all", "group_command"
        else:
            targeted, scope, reason = False, "single", "addressed_to_other_bot"
    elif explicit_targets:
        if my_id in explicit_targets:
            targeted, scope, reason = True, "single", "direct_bot_name"
        else:
            targeted, scope, reason = False, "single", "addressed_to_other_bot"
    elif is_mentioned or is_dm:
        targeted, scope, reason = True, "single", "mention_or_dm"
    else:
        targeted = False
        scope = "single"
        reason = "addressed_to_other_bot" if other_discord_mention else "missing_bot_target"

    canonical = f"!gmod {action} {my_id}" + (" --all" if scope == "all" else "") if targeted else ""
    return {
        "is_gmod": True,
        "targeted": targeted,
        "reason": reason,
        "action": action,
        "scope": scope,
        "targets": tuple(explicit_targets),
        "canonical": canonical,
        **ident,
    }


def dispatch_gmod_command(
    cmd_info: dict[str, object],
    *,
    requested_by: str = "",
    user_id: str = "",
    gmod_data: Path | None = None,
) -> dict[str, object]:
    """Write a command for a specific bot to its dedicated garrysmod/data/<channel>/cmd_*.json channel."""
    ident = gmod_bot_identity(
        bot_id=str(cmd_info.get("bot_id") or "") or None,
        bot_name=str(cmd_info.get("bot_name") or "") or None,
        channel=str(cmd_info.get("channel") or "") or None,
        bridge_port=int(cmd_info["bridge_port"]) if cmd_info.get("bridge_port") else None,
    )
    action = str(cmd_info.get("action") or "spawn").strip().lower()
    scope = str(cmd_info.get("scope") or "single").strip().lower()
    gm = Path(gmod_data) if gmod_data is not None else find_gmod_data()
    if gm is None or not gm.is_dir():
        return {
            "ok": False,
            "error": "gmod_data_not_found",
            "action": action,
            "scope": scope,
            "path": None,
            **ident,
        }

    ch_dir = gm / str(ident["channel"])
    ch_dir.mkdir(parents=True, exist_ok=True)
    ts = time.time()
    seq = next(_CMD_SEQ)
    cmd_id = f"{ident['channel']}_{int(ts * 1000)}_{seq}"
    payload = {
        "id": cmd_id,
        "action": action,
        "bot_id": ident["bot_id"],
        "bot_name": ident["bot_name"],
        "channel": ident["channel"],
        "bridge_port": ident["bridge_port"],
        "scope": scope,
        "requested_by": str(requested_by or ""),
        "user_id": str(user_id or ""),
        "ts": round(ts, 3),
    }
    tmp = ch_dir / f"cmd_{cmd_id}.tmp"
    final = ch_dir / f"cmd_{cmd_id}.json"
    body = json.dumps(payload, ensure_ascii=False)
    for attempt in range(3):
        try:
            tmp.write_text(body, encoding="utf-8")
            os.replace(tmp, final)
            break
        except PermissionError:
            if attempt < 2:
                time.sleep(0.05)
            else:
                raise
    return {
        "ok": True,
        "error": "",
        "id": cmd_id,
        "path": str(final),
        "payload": payload,
        "action": action,
        "scope": scope,
        **ident,
    }


def handle_gmod_chat_command(
    text: str,
    *,
    author: str = "",
    user_id: str = "",
    self_bot_id: str | None = None,
    self_triggers: tuple[str, ...] | list[str] = (),
    is_mentioned: bool = False,
    is_dm: bool = False,
    self_discord_id: str = "",
    gmod_data: Path | None = None,
) -> dict[str, object]:
    """Full GMod chat command handler: validates target bot and writes command to its isolated channel."""
    parsed = parse_gmod_command(
        text,
        self_bot_id=self_bot_id,
        self_triggers=self_triggers,
        is_mentioned=is_mentioned,
        is_dm=is_dm,
        self_discord_id=self_discord_id,
    )
    if not parsed["is_gmod"]:
        return {"handled": False, "dispatched": False, "ignored": False, "reply": "", "parsed": parsed}
    if not parsed["targeted"]:
        return {
            "handled": True,
            "dispatched": False,
            "ignored": True,
            "reason": parsed["reason"],
            "reply": "",
            "parsed": parsed,
        }

    bot_id = str(parsed["bot_id"])
    bot_name = str(parsed["bot_name"])
    channel = str(parsed["channel"])
    bridge_port = int(parsed["bridge_port"])
    action = str(parsed["action"])

    if action == "status":
        gm = Path(gmod_data) if gmod_data is not None else find_gmod_data()
        gm_txt = str(gm / channel) if (gm and gm.is_dir()) else "не найдена (укажи GMOD_DATA в .env)"
        reply = (
            f"GMod-профиль {bot_name} (bot_id={bot_id}): канал data/{channel}, локальный порт {bridge_port}. "
            f"Путь обмена: {gm_txt}."
        )
        return {"handled": True, "dispatched": False, "ignored": False, "reply": reply, "parsed": parsed}

    res = dispatch_gmod_command(parsed, requested_by=author, user_id=user_id, gmod_data=gmod_data)
    if not res["ok"]:
        reply = (
            f"Папка Garry's Mod (garrysmod/data) не найдена — не могу отправить команду «{action}» для {bot_name}. "
            f"Укажи GMOD_DATA в j.env (канал data/{channel}, порт {bridge_port})."
        )
        return {"handled": True, "dispatched": False, "ignored": False, "reply": reply, "parsed": parsed, "dispatch": res}

    action_replies = {
        "spawn": f"Принято. Вхожу в Garry's Mod как {bot_name} (bot_id={bot_id}, канал data/{channel}, порт {bridge_port}).",
        "remove": f"Принято. {bot_name} (bot_id={bot_id}) выходит из Garry's Mod (канал data/{channel}).",
        "follow": f"Принято. {bot_name} переходит в режим сопровождения в Garry's Mod (канал data/{channel}).",
        "stop": f"Принято. {bot_name} удерживает позицию в Garry's Mod (канал data/{channel}).",
        "attack": f"Принято. {bot_name} переходит к активной зачистке в Garry's Mod (канал data/{channel}).",
        "relax": f"Принято. Отправляю команду отдыха (!relax) для {bot_name} в Garry's Mod (канал data/{channel}).",
        "relax_off": f"Принято. {bot_name} возвращается в строй в Garry's Mod (канал data/{channel}).",
        "stealth": f"Принято. {bot_name} переключается в режим STEALTH в Garry's Mod (канал data/{channel}).",
        "loud": f"Принято. {bot_name} переключается в режим LOUD в Garry's Mod (канал data/{channel}).",
    }
    reply = action_replies.get(
        action,
        f"Команда GMod «{action}» отправлена для {bot_name} (bot_id={bot_id}, канал data/{channel}).",
    )
    return {"handled": True, "dispatched": True, "ignored": False, "reply": reply, "parsed": parsed, "dispatch": res}


def _steam_roots() -> list[Path]:
    roots: list[Path] = []
    if sys.platform.startswith("win"):
        for env in ("ProgramFiles(x86)", "ProgramFiles"):
            if os.environ.get(env):
                roots.append(Path(os.environ[env]) / "Steam")
        for letter in "CDEFG":
            roots.append(Path(f"{letter}:/Steam"))
            roots.append(Path(f"{letter}:/SteamLibrary"))
    else:
        home = Path.home()
        roots += [home / ".steam" / "steam", home / ".local" / "share" / "Steam",
                  home / "Library" / "Application Support" / "Steam"]
    extra: list[Path] = []
    for root in roots:  # Additional Steam libraries on other drives
        vdf = root / "steamapps" / "libraryfolders.vdf"
        try:
            text = vdf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in re.finditer(r'"path"\s+"([^"]+)"', text):
            extra.append(Path(m.group(1).replace("\\\\", "\\")))
    return roots + extra


def find_gmod_data() -> Path | None:
    """Return the game's garrysmod/data directory, or None if not found."""
    custom = os.environ.get("GMOD_DATA", "").strip().strip('"')
    if custom:
        p = Path(custom)
        if p.name.lower() in ("j", "n", "v", "cyn"):
            p = p.parent
        return p if p.is_dir() else None
    for root in _steam_roots():
        cand = root / "steamapps" / "common" / "GarrysMod" / "garrysmod" / "data"
        if cand.is_dir():
            return cand
    return None


class FileLink:
    def __init__(
        self,
        bridge,
        data_dir: Path,
        text_mode: bool = False,
        game: str = "gmod",
        channel: str | None = None,
    ) -> None:
        self.bridge = bridge
        self.text_mode = text_mode
        self.game = game
        self.ext = "txt" if text_mode else "json"
        self.identity = gmod_bot_identity(channel=channel)
        if game == "gmod":
            self.channel = str(self.identity["channel"])
        else:
            raw_ch = re.sub(r"[^a-z0-9_-]+", "", (channel or "j").strip().lower())
            self.channel = raw_ch or "j"
        self.dir = Path(data_dir) / self.channel
        self.dir.mkdir(parents=True, exist_ok=True)
        self.handled = 0

    @staticmethod
    def _parse_text(raw: str) -> dict:
        req = {}
        for line in raw.splitlines():
            if "=" in line:
                key, _, value = line.partition("=")
                req[key.strip()] = value.strip()
        return req

    def _reply(self, rid: str, out: dict) -> None:
        tmp = self.dir / f"out_{rid}.tmp"
        final = self.dir / f"out_{rid}.{self.ext}"
        if self.text_mode:
            lines = [f"reply={ln}" for ln in str(out.get("reply", "")).splitlines() if ln.strip()]
            lines += [f"action={a['type']}" for a in out.get("actions", [])]
            payload = ("\n".join(lines) + "\n") if lines else ""
        else:
            meta = {
                "bot_id": self.identity["bot_id"],
                "bot_name": self.identity["bot_name"],
                "channel": self.channel,
            }
            payload = json.dumps({**meta, "id": rid, **out}, ensure_ascii=False)
        for attempt in range(3):
            try:
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, final)  # Atomic replace so the addon never reads a half-written response
                return
            except PermissionError:
                if attempt < 2:
                    time.sleep(0.05)

    def poll_once(self) -> int:
        n = 0
        now = time.time()
        for path in sorted(self.dir.glob(f"in_*.{self.ext}")):
            try:
                raw = path.read_text(encoding="utf-8-sig")
                req = self._parse_text(raw) if self.text_mode else json.loads(raw)
                if self.text_mode and ("kind" not in req or req.get("end") != "1"):
                    raise ValueError("request is still being written")
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                try:  # File may still be written; remove stale broken requests
                    if now - path.stat().st_mtime > STALE_SECONDS:
                        path.unlink()
                except OSError:
                    pass
                continue
            rid = path.stem[3:] if self.text_mode else str(req.get("id", path.stem[3:]))
            if self.text_mode:  # Convert flat key=value lines into the same payload format used by GMod
                kind = req.get("kind")
                extra_data = {
                    k: v for k, v in req.items()
                    if k and k not in ("kind", "user", "id", "text", "game", "type", "end")
                }
                payload = {"user": req.get("user", "player"), "id": req.get("id", ""), "text": req.get("text", ""),
                           "game": req.get("game", self.game), "type": req.get("type", ""), "data": extra_data}
            else:
                kind, payload = req.get("kind"), req.get("payload") or {}
            try:
                if kind == "chat":
                    out = self.bridge.chat(str(payload.get("user", "player")), str(payload.get("text", "")),
                                           str(payload.get("game", "gmod")), str(payload.get("id", "") or ""))
                elif kind == "event":
                    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
                    out = {"reply": self.bridge.event(str(payload.get("type", "")), str(payload.get("user", "")),
                                                      data, str(payload.get("game", "gmod")))}
                elif kind == "gmod_decide":
                    out = self.bridge.gmod_decide(payload if isinstance(payload, dict) else {})
                elif kind == "gmod_reset":
                    out = self.bridge.gmod_reset()
                elif kind in ("payday_decide", "mission_decide"):
                    out = self.bridge.payday_decide(payload if isinstance(payload, dict) else {})
                elif kind == "squad_decide":
                    out = self.bridge.squad_decide(payload if isinstance(payload, dict) else {})
                elif kind == "relax":
                    out = self.bridge.relax(str((payload if isinstance(payload, dict) else {}).get("action", "on")))
                else:
                    out = {"reply": ""}
            except Exception as exc:  # A single malformed request must not crash the bridge
                print("GMod: request processing error:", exc)
                out = {"reply": ""}
            try:
                self._reply(rid, out)
                path.unlink()
                n += 1
            except OSError as exc:
                print("GMod: failed to write response:", exc)
        for old in (
            list(self.dir.glob("out_*"))
            + list(self.dir.glob("in_*.tmp"))
            + list(self.dir.glob("cmd_*.tmp"))
            + list(self.dir.glob("cmd_*.json"))
        ):  # Unclaimed and orphaned files
            try:
                if now - old.stat().st_mtime > OLD_OUT_SECONDS:
                    old.unlink()
            except OSError:
                pass
        self.handled += n
        return n

    def run(self, interval: float = 0.2) -> None:
        while True:
            try:
                self.poll_once()
            except Exception as exc:
                print("GMod: exchange loop error:", exc)
            time.sleep(interval)
