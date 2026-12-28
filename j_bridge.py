#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Bridge between clients (Discord, Minecraft, Garry's Mod, Left 4 Dead 2, voice, etc.) and J's unified brain.

Clients talk to Core over HTTP on 127.0.0.1 (or via files handled by j_filelink.py):
  POST /chat   {"user": "Nickname", "text": "...", "game": "minecraft", "id": "stable ID (optional)"}
         ->    {"reply": "...", "actions": [{"type": "chop", "count": 8}, ...]}
  POST /event  {"type": "chop_done", "user": "", "data": {"have": 8}, "game": "gmod"}
         ->    {"reply": "..."}
  GET  /health -> {"ok": true, "version": "...", "uptime": seconds}
  GET  /status -> details: games, study queue, profile count, self-model

Player profile keys are game-scoped: see j_games.py (mc:<nick>, gm:<SteamID64>, ro:<name>...; raw ID for Discord).
All game-specific metadata lives in the game registry rather than here.
"""
from __future__ import annotations

import json
import random
import threading
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

from j_bot_bus import BotToBotBus
from j_buckshot_agent import BuckshotAdapter, JBuckshotAgent
from j_discord import JDiscordCore
from j_games import ACTION_CANT, ACTION_DOING, get_game
from j_gmod_ai import JGModAI
from j_mc_ai import JMinecraftAI
from j_nlu import ActionNLU
from j_phrases import PhraseEngine
from j_solver_guard import get_guard
from j_squad import SquadManager, list_squad_profiles, resolve_agent_id

VERSION = "2.0.0"
MAX_BODY = 12 * 1024 * 1024


class SafeDict(dict):
    def __missing__(self, key):
        return "?"


class Bridge:
    def __init__(self, core: JDiscordCore | None = None) -> None:
        self.core = core or JDiscordCore()
        self.nlu = ActionNLU(self.core.brain)
        self.mc_ai = JMinecraftAI()
        self.gmod_ai = JGModAI()
        self.squad = SquadManager(primary_j=self.gmod_ai)
        brain_persona = getattr(getattr(self.core.brain, "dialogue", None), "persona", None)
        self.bot_bus = BotToBotBus(persona=brain_persona)
        self.phrases = getattr(self.core.brain, "phrases", None) or PhraseEngine()
        self.buckshot_ai = JBuckshotAgent(phrases=self.phrases, policy=self.core.policy)
        self.buckshot = BuckshotAdapter(self.buckshot_ai)
        self._freshness_checkers: list = []
        self.core.combat_checker = self.is_relax_blocked
        self.core.relax_guard = self.can_enter_relax
        self.lock = threading.RLock()  # requests arrive from multiple threads (HTTP and file links)
        self.started = time.time()

    def register_freshness_checker(self, fn) -> None:
        """Register a telemetry TTL freshness callback invoked before combat/!relax checks."""
        with self.lock:
            if callable(fn) and fn not in self._freshness_checkers:
                self._freshness_checkers.append(fn)

    def refresh_freshness(self, now: float | None = None) -> None:
        with self.lock:
            checkers = list(self._freshness_checkers)
        for fn in checkers:
            try:
                fn(now=now)
            except TypeError:
                fn()
            except Exception:
                pass

    def is_in_active_combat(self, now: float | None = None) -> bool:
        self.refresh_freshness(now)
        with self.lock:
            return self.gmod_ai.is_in_active_combat()

    def can_enter_relax(self, now: float | None = None) -> tuple[bool, str]:
        self.refresh_freshness(now)
        with self.lock:
            mind = getattr(self.core.brain, "mind", None)
            if self.gmod_ai.has_recent_damage(now) or (mind is not None and mind.has_recent_damage(now)):
                return False, "recent_damage"
            if self.gmod_ai.has_close_enemy():
                return False, "enemy_close_lt_10m"
            return True, "ok"

    def is_relax_blocked(self, now: float | None = None) -> bool:
        return not self.can_enter_relax(now)[0]

    # ---------- orders: keep only actions supported by the target game ----------
    def _for_game(self, res: dict, game_key: str) -> dict:
        game = get_game(game_key)
        allowed = game.supported
        if allowed is None or not res["actions"]:
            return res
        if not allowed:  # game does not support action orders
            if res.get("preserve_reply"):
                return {"reply": res["reply"], "actions": []}
            return {"reply": f"В {game.title} я пока только разговариваю и комментирую игру. Приказы — позже.",
                    "actions": []}
        keep = [a for a in res["actions"] if a["type"] in allowed]
        dropped = [a for a in res["actions"] if a["type"] not in allowed]
        if not dropped:
            return {"reply": res["reply"], "actions": keep}
        names = sorted({ACTION_CANT.get(a["type"], a["type"]) for a in dropped})
        if res.get("preserve_reply"):
            return {
                "reply": f"{res['reply']}\nВ {game.title} физический импульс не поддерживается: {', '.join(names)}.",
                "actions": keep,
            }
        parts = []
        if keep:
            parts.append("Приступаю: " + ", ".join(ACTION_DOING.get(a["type"], a["type"]) for a in keep) + ".")
        parts.append(f"В {game.title} я этого не умею: {', '.join(names)}.")
        return {"reply": " ".join(parts), "actions": keep}

    # ---------- conversation ----------
    def chat(self, user: str, text: str, game: str = "minecraft", ident: str = "",
             media: list[dict] | None = None) -> dict:
        with self.lock:
            return self._chat(user, text, game, ident, media=media)

    def _chat(self, user: str, text: str, game_key: str, ident: str,
              media: list[dict] | None = None) -> dict:
        game = get_game(game_key)
        uid = game.uid(ident or user)
        brain = self.core.brain
        if hasattr(brain, "resolve_uid"):
            uid = brain.resolve_uid(uid)
        p = brain.profile(uid)
        if not p["name"]:  # adopt the client nickname as the profile name without onboarding
            p["name"] = user[:24]
        if not p["lang"]:
            p["lang"] = "ru"
        try:
            # Check policy first so disallowed requests cannot slip through order parsing
            gate_ok = self.core.policy.assess(text)["decision"] == "allow"
            if gate_ok and text.lstrip().lower().startswith(("!solver", "!quantum")):
                reply, actions = self.core.handle_solver_with_actions(uid, text, game_key)
                if actions:
                    guard = get_guard()
                    for act in actions:
                        t_name = str(act.get("target") or "")
                        if t_name:
                            verdict = guard.check_harm(target_name=t_name, action=str(act.get("type", "solver")))
                            if not verdict.allowed:
                                return {"reply": verdict.message, "actions": []}
                if actions and game.orders:
                    return self._for_game({"reply": reply, "actions": actions, "preserve_reply": True}, game_key)
                return {"reply": reply, "actions": []}
            # !follow from in-game chat: immediately exit resting and resume escorting
            if gate_ok and text.lstrip().lower().startswith("!follow"):
                reply = self.core.handle(uid, user, text)
                self.gmod_ai.set_relax(False)
                if game.orders:
                    return self._for_game({"reply": reply, "actions": [{"type": "follow"}], "preserve_reply": True}, game_key)
                return {"reply": reply, "actions": []}
            # !relax from in-game chat: check no damage within 3s and no enemy <10m; supports toggle
            if gate_ok and text.lstrip().lower().startswith("!relax"):
                _, _, r_arg = text.strip().partition(" ")
                r_low = r_arg.strip().lower()
                mind = getattr(brain, "mind", None)
                was_relax = bool((mind is not None and mind.relax_active) or self.gmod_ai._relax_active)
                reply = self.core.handle(uid, user, text)
                actions: list[dict] = []
                if r_low in ("off", "stop", "выкл", "отмена", "вставай", "в строй"):
                    self.gmod_ai.set_relax(False)
                    if game.orders:
                        actions = [{"type": "relax_off"}]
                elif r_low not in ("status", "статус", "info", "log", "лог"):
                    if was_relax and (mind is None or not mind.relax_active):
                        self.gmod_ai.set_relax(False)
                        if game.orders:
                            actions = [{"type": "relax_off"}]
                    elif mind is not None and mind.relax_active:
                        self.gmod_ai.set_relax(True, in_combat=False, recent_damage=False, close_enemy=False)
                        if game.orders:
                            actions = [{"type": "relax"}]
                if actions and game.orders:
                    return self._for_game({"reply": reply, "actions": actions, "preserve_reply": True}, game_key)
                return {"reply": reply, "actions": []}
            # Do not treat input as an action order while a mini-game (RPS, quiz, etc.) is active
            if gate_ok and game.orders and not brain.session(uid).state:
                res = self.nlu.understand(uid, user, text)
                if res is not None:
                    harm_types = {"attack"} | {a.get("type", "") for a in res.get("actions", []) if str(a.get("type", "")).startswith("solver_")}
                    if any(a.get("type") in harm_types for a in res.get("actions", [])):
                        verdict = get_guard().check_text_targets(text, action="attack")
                        if verdict and not verdict.allowed:
                            return {"reply": verdict.message, "actions": []}
                    mind = getattr(brain, "mind", None)
                    act_types = {a.get("type") for a in res.get("actions", [])}
                    if "relax" in act_types:
                        was_relax = bool((mind is not None and mind.relax_active) or self.gmod_ai._relax_active)
                        if was_relax:
                            msg = mind.stop_relax("toggle_relax")["reply"] if mind is not None else "Выхожу из resting."
                            self.gmod_ai.set_relax(False)
                            self.core.me.observe("understood")
                            brain.save()
                            return self._for_game({"reply": msg, "actions": [{"type": "relax_off"}], "preserve_reply": True}, game_key)
                        can_ok, block_reason = self.can_enter_relax()
                        if not can_ok:
                            msg = (
                                mind.start_relax(
                                    recent_damage=(block_reason == "recent_damage"),
                                    close_enemy=(block_reason == "enemy_close_lt_10m"),
                                    in_combat=(block_reason not in ("recent_damage", "enemy_close_lt_10m")),
                                )["reply"]
                                if mind is not None
                                else "Нельзя перейти в resting: урон за последние 3с или враг в упор (<10м)!"
                            )
                            return {"reply": msg, "actions": []}
                        if mind is not None:
                            mind.start_relax(in_combat=False, recent_damage=False, close_enemy=False)
                        self.gmod_ai.set_relax(True, in_combat=False, recent_damage=False, close_enemy=False)
                    elif act_types & {"follow", "come", "goto_place", "attack", "extract", "collect_loot", "relax_off"}:
                        if mind is not None and mind.relax_active:
                            mind.stop_relax("follow_command" if "follow" in act_types else "move_command")
                        self.gmod_ai.set_relax(False)
                    self.core.me.observe("understood")  # parsed order also counts as successful understanding
                    brain.save()
                    return self._for_game(res, game_key)
        except Exception as exc:  # order parsing failures must not break regular chat
            print("NLU error:", exc)
        return {
            "reply": self.core.handle(uid, user, text or ("" if media else "привет"), media=media, channel=game_key),
            "actions": [],
        }

    # ---------- game events ----------
    _DONE_EVENTS = {"finale_win", "place_saved", "place_reached", "charged"}
    _RECOVER_EVENTS = {"extinguished"}
    _FAIL_EVENTS = {"stuck", "danger_abort", "hardware_error", "overheat", "battery_low", "no_water",
                    "mine_no_tool", "pickup_fail", "craft_no_materials", "craft_no_table", "craft_unknown",
                    "weapon_none", "attack_miss", "miss"}

    def event(self, etype: str, user: str, data: dict, game: str = "minecraft") -> str:
        with self.lock:
            return self._event(etype, user, data, game)

    def _event(self, etype: str, user: str, data: dict, game_key: str) -> str:
        game = get_game(game_key)
        mind = getattr(self.core.brain, "mind", None)
        if etype in self._RECOVER_EVENTS:
            self.core.me.observe("recovered", task=etype, game=game_key)
        elif etype in self._DONE_EVENTS or etype.endswith("_done"):
            self.core.me.observe("task_done", task=etype, game=game_key)
        elif etype in self._FAIL_EVENTS or etype.endswith(("_fail", "_none")):
            self.core.me.observe("task_fail", task=etype, game=game_key)
        if mind is not None:
            try:
                # Memory protection protocol: snapshot on shell destruction and restore on respawn
                restored_shell = False
                if etype in ("death", "shell_destroyed", "bot_death"):
                    mind.backup_on_shell_death(game=game_key, reason=etype)
                elif etype in ("respawn", "spawn") and mind.has_pending_shell_restore():
                    res_shell = mind.restore_on_respawn(game=game_key)
                    restored_shell = bool(res_shell.get("restored"))
                elif etype in ("damage_taken", "hurt", "bot_hurt"):
                    dmg = float(data.get("damage", 1.0) or 1.0)
                    mind.record_damage(dmg)
                    self.gmod_ai.record_damage(dmg)
                elif etype == "relax_on":
                    mind.start_relax(in_combat=False, recent_damage=False, close_enemy=False)
                    self.gmod_ai.set_relax(True, in_combat=False, recent_damage=False, close_enemy=False)
                elif etype == "relax_tick":
                    can_ok, reason = self.can_enter_relax()
                    if not can_ok:
                        self.gmod_ai.set_relax(False)
                    mind.tick_relax(
                        damage_taken=(reason == "recent_damage"),
                        close_enemy=(reason == "enemy_close_lt_10m"),
                    )
                elif etype in ("relax_off", "relax_interrupted"):
                    mind.stop_relax(str(data.get("reason") or ("threat_detected" if etype == "relax_interrupted" else "manual")))
                    self.gmod_ai.set_relax(False)
                if not restored_shell:
                    mind.observe_event(etype, game=game_key)
            except Exception:
                pass
        if etype == "status":
            return game.status_text(data)
        ctx = SafeDict(data)
        if user or "user" not in ctx:
            ctx["user"] = user or ""

        # Extensible event and rare telemetry layer backed by j_phrases.json
        default_line = ""
        phrases = getattr(self, "phrases", None)
        if phrases is not None:
            if etype in ("telemetry", "state", "bot_telemetry", "rare_check"):
                tel_hit = phrases.evaluate_telemetry(ctx, context=game_key, user=user)
                if tel_hit and tel_hit.get("reply"):
                    default_line = tel_hit["reply"]
                else:
                    return ""
            else:
                ph_hit = phrases.match_event(etype, context=game_key, data=ctx, user=user)
                if ph_hit is not None:
                    if ph_hit.get("stub"):
                        return ""
                    if ph_hit.get("cooldown_blocked"):
                        if ph_hit.get("suppress_on_cooldown", True):
                            return ""
                    elif ph_hit.get("reply"):
                        default_line = ph_hit["reply"]

        if not default_line:
            lines = game.event_lines(etype)
            default_line = random.choice(lines).format_map(ctx) if lines else ""
        if default_line and mind is not None and mind.can_improvise():
            return mind.react_game_event(etype, ctx, game_key, default_line)
        return default_line

    # ---------- tactical AI for Minecraft ----------
    def mc_decide(self, state: dict) -> dict:
        with self.lock:
            out = self.mc_ai.decide(state)
            ev = out.get("event")
            if ev in ("tnt_fuse_retreat", "creeper_fuse_retreat", "water_forbidden", "death_fear"):
                self.core.me.observe("recovered", task=ev, game="minecraft")
            elif ev in ("hostile_aggro", "boat_crafted", "water_boat_board"):
                self.core.me.observe("task_done", task=ev, game="minecraft")
            mind = getattr(self.core.brain, "mind", None)
            if mind is not None:
                try:
                    mind.observe_tactical_tick(out, game="minecraft")
                except Exception:
                    pass
            return out

    def mc_status(self) -> dict:
        with self.lock:
            return self.mc_ai.status()

    def mc_reset(self) -> dict:
        with self.lock:
            self.mc_ai.reset()
            return {"ok": True}

    # ---------- tactical AI for J / squad (V, N, Cyn) in Garry's Mod and PAYDAY 2 ----------
    def _inject_mind_stress(self, payload: dict, agent_id: str) -> dict:
        out_p = dict(payload or {})
        mind = getattr(self.core.brain, "mind", None)
        if mind is not None and agent_id == "J":
            if "stress" not in out_p and "chaos" not in out_p and "acceptance" not in out_p:
                out_p["stress"] = mind.stress_profile()
        return out_p

    def _observe_tactical_result(self, out: dict, game_key: str, now: float | None = None) -> None:
        ev = out.get("event")
        if ev in ("cover_reload", "blast_evade", "tactical_reposition", "suppression_evade", "stealth_hold_fire", "relax_on"):
            self.core.me.observe("recovered", task=ev, game=game_key)
        elif ev in ("protect_admin", "vehicle_rpg", "crowd_heavy", "sniper_engage",
                    "rescue_ally", "low_ammo_resupply", "heavy_armor_rpg", "parkour_maneuver",
                    "loud_assault", "loot_pickup", "loot_deliver", "extract_start"):
            self.core.me.observe("task_done", task=ev, game=game_key)
        mind = getattr(self.core.brain, "mind", None)
        if mind is not None:
            try:
                if out.get("damage_taken"):
                    mind.record_damage(now=now)
                if out.get("relax_interrupted") and mind.relax_active:
                    mind.stop_relax(str(out.get("relax_interrupt_reason") or "threat_detected"), now=now)
                elif out.get("relax_active") and not mind.relax_active:
                    mind.start_relax(in_combat=False, recent_damage=False, close_enemy=False, now=now)
                trig = mind.observe_tactical_tick(out, game=game_key, now=now)
                if trig:
                    out["mind_trigger"] = trig
                if out.get("agent", "J") == "J":
                    out["stress"] = mind.stress_profile()
                    out["aim_spread_deg"] = out["stress"]["aim_spread_deg"]
            except Exception:
                pass

    def gmod_decide(self, state: dict, now: float | None = None) -> dict:
        with self.lock:
            agent_id = resolve_agent_id((state or {}).get("agent") or (state or {}).get("profile") or "J")
            payload = self._inject_mind_stress(state or {}, agent_id)
            out = self.squad.decide(agent_id, payload, now=now)
            self._observe_tactical_result(out, "gmod", now=now)
            return out

    def payday_decide(self, state: dict, now: float | None = None) -> dict:
        with self.lock:
            agent_id = resolve_agent_id((state or {}).get("agent") or (state or {}).get("profile") or "J")
            payload = self._inject_mind_stress(state or {}, agent_id)
            payload.setdefault("unit_scale", "meters")
            out = self.squad.decide(agent_id, payload, now=now)
            self._observe_tactical_result(out, "payday2", now=now)
            return out

    def squad_decide(self, state: dict, now: float | None = None) -> dict:
        with self.lock:
            game_key = str((state or {}).get("game") or "gmod")
            agent_id = resolve_agent_id((state or {}).get("agent") or (state or {}).get("profile") or "J")
            payload = self._inject_mind_stress(state or {}, agent_id)
            out = self.squad.decide(agent_id, payload, now=now)
            self._observe_tactical_result(out, game_key, now=now)
            return out

    def relax(self, action: str = "on", now: float | None = None) -> dict:
        with self.lock:
            mind = getattr(self.core.brain, "mind", None)
            act = str(action or "on").strip().lower()
            if act in ("off", "stop"):
                self.gmod_ai.set_relax(False)
                if mind is not None:
                    return mind.stop_relax("manual", now=now)
                return {"ok": True, "active": False}
            if act == "toggle" and (self.gmod_ai._relax_active or (mind is not None and mind.relax_active)):
                self.gmod_ai.set_relax(False)
                if mind is not None:
                    return mind.stop_relax("toggle_relax", now=now)
                return {"ok": True, "active": False, "toggled_off": True}
            if act == "tick":
                can_ok, reason = self.can_enter_relax(now=now)
                if not can_ok:
                    self.gmod_ai.set_relax(False)
                if mind is not None:
                    return mind.tick_relax(
                        now=now,
                        damage_taken=(reason == "recent_damage"),
                        close_enemy=(reason == "enemy_close_lt_10m"),
                    )
                return {"active": False}
            can_ok, reason = self.can_enter_relax(now=now)
            ok, gmod_reason = self.gmod_ai.set_relax(
                True,
                recent_damage=(reason == "recent_damage"),
                close_enemy=(reason == "enemy_close_lt_10m"),
                in_combat=(not can_ok and reason not in ("recent_damage", "enemy_close_lt_10m")),
                now=now,
            )
            if mind is not None:
                return mind.start_relax(
                    recent_damage=(reason == "recent_damage"),
                    close_enemy=(reason == "enemy_close_lt_10m"),
                    in_combat=(not ok and reason not in ("recent_damage", "enemy_close_lt_10m")),
                    now=now,
                )
            return {"ok": ok, "active": ok, "state": "resting" if ok else "idle", "reason": gmod_reason}

    def mind_status(self) -> dict:
        with self.lock:
            mind = getattr(self.core.brain, "mind", None)
            return mind.summary_dict() if mind is not None else {}

    def squad_profiles(self) -> dict:
        return list_squad_profiles()

    def squad_status(self, agent_id: str | None = None) -> dict:
        with self.lock:
            return self.squad.status(agent_id)

    def squad_reset(self, agent_id: str | None = None) -> dict:
        with self.lock:
            return self.squad.reset(agent_id)

    def gmod_status(self) -> dict:
        with self.lock:
            return self.gmod_ai.status()

    def gmod_reset(self) -> dict:
        with self.lock:
            self.gmod_ai.reset()
            return {"ok": True}

    # ---------- Bot-to-Bot Bus ----------
    def bot_bus_status(self) -> dict:
        return self.bot_bus.status()

    def bot_bus_register(self, data: dict) -> dict:
        return self.bot_bus.register_bot(
            bot_id=str(data.get("bot_id") or ""),
            bot_name=str(data.get("bot_name") or ""),
            persona_module=str(data.get("persona_module") or ""),
            triggers=data.get("triggers") if isinstance(data.get("triggers"), list) else None,
        )

    def bot_bus_initiate(self, data: dict) -> dict:
        return self.bot_bus.initiate_dialog(
            from_id=str(data.get("from_id") or ""),
            from_bot=str(data.get("from_bot") or ""),
            to_bot=str(data.get("to_bot") or "N"),
            channel_id=str(data.get("channel_id") or "") or None,
            text=str(data.get("text") or ""),
        )

    def bot_bus_send(self, data: dict) -> dict:
        return self.bot_bus.post_message(
            from_id=str(data.get("from_id") or ""),
            from_bot=str(data.get("from_bot") or ""),
            text=str(data.get("text") or ""),
            to_bot=str(data.get("to_bot") or ""),
            channel_id=str(data.get("channel_id") or "") or None,
            auto_reply=bool(data.get("auto_reply", True)),
            self_bot_id=str(data.get("self_bot_id") or ""),
        )

    def bot_bus_poll(self, since: int = 0, for_bot: str = "", channel_id: str = "", limit: int = 20) -> dict:
        msgs = self.bot_bus.poll_messages(since=since, for_bot=for_bot, channel_id=channel_id, limit=limit)
        return {"ok": True, "messages": msgs, "last_seq": self.bot_bus.status().get("last_seq", 0)}

    def bot_bus_reset(self, channel_id: str | None = None) -> dict:
        return self.bot_bus.reset(channel_id=channel_id)

    # ---------- Buckshot Roulette AI agent ----------
    def buckshot_decide(self, payload: dict) -> dict:
        with self.lock:
            return self.buckshot.decide_payload(payload)

    def buckshot_event(self, payload: dict) -> dict:
        with self.lock:
            return self.buckshot.event_payload(payload)

    def buckshot_simulate(self, payload: dict | None = None) -> dict:
        with self.lock:
            return self.buckshot.simulate_payload(payload or {})

    def buckshot_status(self) -> dict:
        with self.lock:
            return self.buckshot.status()

    def buckshot_reset(self) -> dict:
        with self.lock:
            return self.buckshot.reset()

    # ---------- health ----------
    def health(self) -> dict:
        return {"ok": True, "version": VERSION, "uptime": int(time.time() - self.started)}


def make_handler(bridge: Bridge, status_fn=None, voice_fn=None, payday_chat_fn=None):
    """Build the Core HTTP handler. status_fn/voice_fn/payday_chat_fn are optional callbacks for status, voice, and PAYDAY 2."""

    class Handler(BaseHTTPRequestHandler):
        def _send(self, payload: dict, code: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            try:
                parsed = urlsplit(self.path)
                route = parsed.path
                qs = parse_qs(parsed.query)
                if route == "/health":
                    self._send(bridge.health())
                elif route == "/status":
                    info = bridge.health()
                    if status_fn:
                        info.update(status_fn())
                    self._send(info)
                elif route == "/mc/status":
                    self._send(bridge.mc_status())
                elif route == "/gmod/status":
                    self._send(bridge.gmod_status())
                elif route == "/squad/profiles":
                    self._send(bridge.squad_profiles())
                elif route == "/squad/status":
                    self._send(bridge.squad_status())
                elif route == "/mind/status":
                    self._send(bridge.mind_status())
                elif route == "/voice/status":
                    self._send(voice_fn("status") if callable(voice_fn) else {"running": False, "mic_enabled": False})
                elif route == "/bot_bus/status":
                    self._send(bridge.bot_bus_status())
                elif route == "/buckshot/status":
                    self._send(bridge.buckshot_status())
                elif route == "/bot_bus/poll":
                    try:
                        since_v = int((qs.get("since") or ["0"])[0])
                    except ValueError:
                        since_v = 0
                    try:
                        lim_v = int((qs.get("limit") or ["20"])[0])
                    except ValueError:
                        lim_v = 20
                    for_bot = (qs.get("for_bot") or [""])[0]
                    ch_id = (qs.get("channel_id") or qs.get("channel") or [""])[0]
                    self._send(bridge.bot_bus_poll(since=since_v, for_bot=for_bot, channel_id=ch_id, limit=lim_v))
                else:
                    self.send_error(404)
            except Exception as exc:
                self._send({"error": str(exc)}, 500)

        def do_POST(self):
            try:
                try:
                    size = int(self.headers.get("Content-Length", 0) or 0)
                except ValueError:
                    self._send({"error": "invalid content-length"}, 400)
                    return
                if size < 0:
                    self._send({"error": "invalid content-length"}, 400)
                    return
                if size > MAX_BODY:
                    self._send({"error": "payload too large"}, 413)
                    return
                raw = self.rfile.read(size) if size else b""
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except (UnicodeDecodeError, ValueError):
                    self._send({"error": "invalid json"}, 400)
                    return
                if not isinstance(data, dict):
                    self._send({"error": "expected json object"}, 400)
                    return
                if self.path == "/chat":
                    media = data.get("media") if isinstance(data.get("media"), list) else None
                    out = bridge.chat(str(data.get("user", "player")), str(data.get("text", "")),
                                      str(data.get("game", "minecraft")), str(data.get("id", "") or ""),
                                      media=media)
                elif self.path == "/event":
                    extra = data.get("data") if isinstance(data.get("data"), dict) else {}
                    out = {"reply": bridge.event(str(data.get("type", "")), str(data.get("user", "")), extra,
                                                 str(data.get("game", "minecraft")))}
                elif self.path == "/mc/decide":
                    out = bridge.mc_decide(data)
                elif self.path == "/mc/reset":
                    out = bridge.mc_reset()
                elif self.path == "/gmod/decide":
                    out = bridge.gmod_decide(data)
                elif self.path == "/gmod/reset":
                    out = bridge.gmod_reset()
                elif self.path in ("/payday/decide", "/mission/decide"):
                    out = bridge.payday_decide(data)
                elif self.path == "/payday/reset":
                    out = bridge.squad_reset(data.get("agent"))
                elif self.path == "/squad/decide":
                    out = bridge.squad_decide(data)
                elif self.path == "/squad/reset":
                    out = bridge.squad_reset(data.get("agent"))
                elif self.path == "/relax":
                    out = bridge.relax(str(data.get("action", "on")))
                elif self.path == "/voice/mic":
                    if callable(voice_fn):
                        out = voice_fn(str(data.get("action") or "toggle"))
                    else:
                        out = {"ok": False, "error": "voice controller unavailable"}
                elif self.path == "/payday/chat":
                    if callable(payday_chat_fn):
                        out = payday_chat_fn(str(data.get("user", "Host")), str(data.get("text", "")), str(data.get("id", "") or ""))
                    else:
                        out = bridge.chat(str(data.get("user", "Host")), str(data.get("text", "")), "payday2", str(data.get("id", "") or ""))
                elif self.path == "/bot_bus/register":
                    out = bridge.bot_bus_register(data)
                elif self.path == "/bot_bus/initiate":
                    out = bridge.bot_bus_initiate(data)
                elif self.path == "/bot_bus/send":
                    out = bridge.bot_bus_send(data)
                elif self.path == "/bot_bus/reset":
                    out = bridge.bot_bus_reset(str(data.get("channel_id") or "") or None)
                elif self.path == "/buckshot/decide":
                    out = bridge.buckshot_decide(data)
                elif self.path == "/buckshot/event":
                    out = bridge.buckshot_event(data)
                elif self.path == "/buckshot/simulate":
                    out = bridge.buckshot_simulate(data)
                elif self.path == "/buckshot/reset":
                    out = bridge.buckshot_reset()
                else:
                    self.send_error(404)
                    return
                self._send(out)
            except Exception as exc:  # Core must not crash on a malformed request
                self._send({"error": str(exc)}, 500)

        def log_message(self, *args):
            pass

    return Handler
