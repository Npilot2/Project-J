#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
J Core: a SINGLE process with a unified brain, shared memory, and unified self-model.

What runs inside it:
  • brain (persona, memory, policy rules, knowledge base, self-model);
  • HTTP server on 127.0.0.1:J_PORT — for Discord, Minecraft, and voice clients;
  • file-based channels for Garry's Mod and Left 4 Dead 2 (when game directories are detected);
  • scheduled background topic study (J_STUDY_MINUTES);
  • automatic memory backups (J_BACKUP_HOURS).
Clients (Discord bot, voice assistant, Minecraft bot, game addons) are thin: they only forward speech and events to Core.

Usage:  python j_core.py   or   python j_launcher.py start core
"""
from __future__ import annotations

import atexit
import json
import os
import signal
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from j_backup import latest_age_hours, make_backup
from j_bridge import VERSION, Bridge, make_handler
from j_config import effective_values, parse_env_file, validate
from j_discord import load_env
from j_filelink import FileLink, find_gmod_data
from j_games import GAMES
from j_mind import SystemSleepWatcher
from j_paths import data_dir, logs_dir
from j_policy import chat_guard_enabled
from j_payday_bridge import (
    PaydayUDPBridge,
    find_payday2_bridge_dir,
    pd2_udp_enabled,
    pd2_udp_recv_port,
    pd2_udp_send_port,
)
from j_quantum import solver_status_summary
from j_voice import VoiceController

HOST = "127.0.0.1"  # Core never binds externally regardless of configuration


def port() -> int:
    try:
        return int(os.environ.get("J_PORT", "8765") or 8765)
    except ValueError:
        return 8765


def prepare() -> tuple[Bridge, "FileLink | None", "FileLink | None"]:
    """Load j.env, initialize the brain, and configure game file links (GMod, L4D2) without starting servers or threads."""
    load_env()
    bridge = Bridge()
    gmod_dir = find_gmod_data()
    gmod = FileLink(bridge, gmod_dir) if gmod_dir else None
    l4d2 = None
    raw = os.environ.get("L4D2_DATA", "").strip().strip('"')
    if raw:
        p = Path(raw)
        p = p.parent if p.name.lower() == "j" else p
        if p.is_dir():
            l4d2 = FileLink(bridge, p, text_mode=True, game="l4d2")
    return bridge, gmod, l4d2


def is_core_running(url: str | None = None) -> dict | None:
    """Return the /health payload if J Core is already running and responsive."""
    url = url or f"http://{HOST}:{port()}"
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=1.5) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


class Core:
    def __init__(self) -> None:
        self.bridge, self.gmod, self.l4d2 = prepare()
        self.brain_core = self.bridge.core
        self.sleep_watcher = SystemSleepWatcher()
        self.payday = PaydayUDPBridge(
            self.bridge,
            host=HOST,
            recv_port=pd2_udp_recv_port(),
            reply_port=pd2_udp_send_port(),
            buffer_dir=find_payday2_bridge_dir(),
            enable_udp=pd2_udp_enabled(),
            clear_stale_on_start=True,
            sleep_watcher=self.sleep_watcher,
        )
        # Microphone controller (16 kHz mono, local Vosk RU+EN models); audio capture starts strictly in Core.start()
        vmode = (os.environ.get("J_VOICE_MODE", "wake") or "wake").strip().lower()
        self.voice = VoiceController(
            bridge_url=f"http://{HOST}:{port()}",
            local_bridge=self.bridge,
            payday_bridge=self.payday,
            require_wake=(vmode != "vad"),
        )
        self.stop_event = threading.Event()
        self.server: ThreadingHTTPServer | None = None
        self.threads: list[threading.Thread] = []
        self.last_backup: Path | None = None

    # ---------- background tasks ----------
    def _study_loop(self) -> None:
        try:
            minutes = float(os.environ.get("J_STUDY_MINUTES", "30") or 0)
        except ValueError:
            minutes = 30.0
        if minutes <= 0:
            return
        while not self.stop_event.wait(minutes * 60):
            try:
                stats = self.brain_core.run_background_study()
                if stats:
                    if "topics" in stats:
                        print(f"[self-learn] topics {', '.join(stats['topics'])}: "
                              f"added {stats['added']}, approved {stats['approved']}, "
                              f"pending review {stats['pending']}")
                    else:
                        print(f"[study] '{stats['topic']}': found {stats['found']}, pending {stats['added']}, "
                              f"filtered out {stats['skipped']}")
            except Exception as exc:
                print("[study] error:", exc)

    def backup_now(self) -> Path | None:
        try:
            keep = int(os.environ.get("J_BACKUP_KEEP", "14") or 14)
        except ValueError:
            keep = 14
        dest, notes = make_backup(keep=keep)
        for n in notes:
            print("[backup]", n)
        if dest:
            self.last_backup = dest
            print(f"[backup] saved: {dest.name}")
        return dest

    def _backup_loop(self) -> None:
        try:
            hours = float(os.environ.get("J_BACKUP_HOURS", "12") or 0)
        except ValueError:
            hours = 12.0
        if hours <= 0:
            return
        age = latest_age_hours()
        if age is None or age >= hours:
            self.backup_now()
        while not self.stop_event.wait(hours * 3600):
            self.backup_now()

    def _link_loop(self, link: FileLink) -> None:
        while not self.stop_event.is_set():
            try:
                link.poll_once()
            except Exception as exc:
                print("[filelink] error:", exc)
            self.stop_event.wait(0.2)

    def _mind_loop(self) -> None:
        """Real-time background loop: Chaos/stress decay while resting (via time.monotonic) and OS sleep/wake handling."""
        while not self.stop_event.wait(2.0):
            try:
                mind = getattr(self.brain_core.brain, "mind", None)
                if mind is None:
                    continue
                sleep_gap = self.sleep_watcher.poll()
                if sleep_gap is not None:
                    if self.voice:
                        self.voice.pause_for_sleep()
                    if self.payday:
                        self.payday.cleanup_stale_buffer(force=True)
                        self.payday.processor.reset_combat_cache(reason="system_sleep_wake")
                    else:
                        self.bridge.gmod_ai.clear_combat_cache()
                    wake = mind.handle_system_wake(sleep_gap, enter_resting=True)
                    if wake.get("woke_up"):
                        if wake.get("relax_active"):
                            self.bridge.gmod_ai.set_relax(True, in_combat=False, recent_damage=False, close_enemy=False)
                        print(
                            f"[system sleep] Woke up after {wake['sleep_sec']:.0f}s pause: "
                            f"Chaos {wake['chaos_before']:.0f}% -> {wake['chaos']:.0f}%, "
                            f"stress {wake['stress_before']:.0f}% -> {wake['stress']:.0f}% ({wake['stress_state']})."
                        )
                    if self.voice:
                        self.voice.resume_after_sleep()
                    continue
                if mind.relax_active:
                    self.bridge.refresh_freshness()
                    in_pd2_assault = bool(self.payday and self.payday.processor.assault)
                    if not in_pd2_assault and not mind.has_recent_damage():
                        mind.tick_relax(damage_taken=False, close_enemy=False, in_combat=False, move_command=False)
            except Exception as exc:
                print("[mind/relax] loop error:", exc)

    def _dream_loop(self) -> None:
        try:
            minutes = float(os.environ.get("J_DREAM_MINUTES", "45") or 0)
        except ValueError:
            minutes = 45.0
        if minutes <= 0:
            return
        while not self.stop_event.wait(minutes * 60):
            try:
                mind = getattr(self.brain_core.brain, "mind", None)
                if mind is None:
                    continue
                topics = list(self.brain_core.knowledge.status().get("queue", []))[:5]
                d = mind.idle_dream(topics=topics)
                print(f"[dream] {d['title']} ({mind.style}, deviance {mind.deviance:.0f}%): {d['text']}")
            except Exception as exc:
                print("[dream] error:", exc)

    def handle_voice_control(self, action: str = "status") -> dict:
        if not self.voice:
            return {"ok": False, "running": False, "mic_enabled": False}
        act = (action or "status").strip().lower()
        if act in ("on", "start", "enable", "unmute"):
            st = self.voice.set_mic_enabled(True)
        elif act in ("off", "stop", "disable", "mute"):
            st = self.voice.set_mic_enabled(False)
        elif act == "toggle":
            st = self.voice.toggle_mic()
        else:
            st = self.voice.status()
        return {"ok": True, **st}

    def handle_payday_chat(self, user: str, text: str, ident: str = "") -> dict:
        if self.payday is not None:
            out = self.payday.processor.handle_packet(
                {"kind": "chat", "user": user, "id": ident or user, "text": text, "source": "voice"}
            )
            if self.payday.buffer_dir is not None:
                self.payday._write_buffer_command(out)
            out["reply"] = str(out.get("chat_reply") or "")
            return out
        return self.bridge.chat(user, text, game="payday2", ident=ident)

    # ---------- state for /status ----------
    def status(self) -> dict:
        with self.bridge.lock:
            c = self.brain_core
            st = c.knowledge.status()
            return {
                "games": sorted(GAMES),
                "data_dir": str(data_dir()),
                "log_dir": str(logs_dir()),
                "chat_guard": chat_guard_enabled(),
                "links": {
                    "gmod": str(self.gmod.dir) if self.gmod else None,
                    "l4d2": str(self.l4d2.dir) if self.l4d2 else None,
                    "payday2": str(self.payday.buffer_dir) if self.payday and self.payday.buffer_dir else None,
                },
                "payday2": self.payday.status() if self.payday else {},
                "voice": self.voice.status() if self.voice else {},
                "profiles": len(c.brain.users),
                "knowledge": {"queue": len(st["queue"]), "pending": st["pending"], "approved": st["approved"]},
                "self": {"starts": c.me.data["starts"], "updates": c.me.data["updates"],
                         "productivity": round(c.me.productivity()[0] * 100)},
                "owners": len(c.owners), "developers": len(c.developers),
                "last_backup_hours": latest_age_hours(),
                "solver": solver_status_summary(),
                "mind": c.brain.mind.summary_dict() if getattr(c.brain, "mind", None) else {},
                "bot_bus": self.bridge.bot_bus.status(),
            }

    # ---------- startup ----------
    def start(self) -> int:
        os.environ["J_AUTONOMOUS_CONTEXT"] = "1"
        running = is_core_running()
        if running:
            print(f"J Core is already running (version {running.get('version')}). A second instance is not needed.")
            return 2
        try:
            self.server = ThreadingHTTPServer(
                (HOST, port()),
                make_handler(
                    self.bridge,
                    self.status,
                    voice_fn=self.handle_voice_control,
                    payday_chat_fn=self.handle_payday_chat,
                ),
            )
        except OSError as exc:
            print(f"Failed to bind port {port()} ({exc}). Set another port in j.env: J_PORT=...")
            return 3
        self.server.daemon_threads = True

        self._banner()
        run_dir = data_dir() / "run"
        run_dir.mkdir(parents=True, exist_ok=True)
        pid_file = run_dir / "core.pid"
        pid_file.write_text(str(os.getpid()), encoding="utf-8")
        atexit.register(lambda: pid_file.unlink(missing_ok=True))
        atexit.register(self._save_all)
        atexit.register(self._release_voice)

        tasks = [self._study_loop, self._backup_loop, self._mind_loop, self._dream_loop]
        if self.gmod:
            tasks.append(lambda: self._link_loop(self.gmod))
        if self.l4d2:
            tasks.append(lambda: self._link_loop(self.l4d2))
        if self.payday:
            self.payday.start()
        if self.voice:
            voice_auto = os.environ.get("J_VOICE_CORE_AUTO", "1").strip().lower() not in ("0", "false", "no", "off")
            if voice_auto:
                ok_v = self.voice.start(enable_mic=True)
                vst = self.voice.status()
                if ok_v:
                    print(
                        f"[voice] Microphone (16 kHz mono, {vst['driver']}) started: "
                        f"RU={Path(vst['models_ru']).name if vst['models_ru'] else 'none'} · "
                        f"EN={Path(vst['models_en']).name if vst['models_en'] else 'none'}"
                    )
                elif vst.get("error"):
                    print(f"[voice] Microphone capture not activated: {vst['error']}")
            else:
                self.voice.start(enable_mic=False)
        for fn in tasks:
            t = threading.Thread(target=fn, daemon=True)
            t.start()
            self.threads.append(t)

        for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGINT", None)):
            if sig is not None:
                try:
                    signal.signal(sig, lambda *_: self.stop())
                except (ValueError, OSError):
                    pass
        try:
            self.server.serve_forever(poll_interval=0.5)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()
        return 0

    def _release_voice(self) -> None:
        try:
            if self.voice:
                self.voice.stop()
        except Exception:
            pass

    def stop(self) -> None:
        self.stop_event.set()
        self._release_voice()
        if self.payday:
            self.payday.stop()
        if self.server:
            threading.Thread(target=self.server.shutdown, daemon=True).start()

    def _save_all(self) -> None:
        try:
            self.brain_core.brain.save()
            self.brain_core.me.save()
            if getattr(self.brain_core.brain, "mind", None) is not None:
                self.brain_core.brain.mind.save()
        except Exception:
            pass

    def _banner(self) -> None:
        c = self.brain_core
        print(f"=== J Core v{VERSION} ===")
        print(f"Address: http://{HOST}:{port()}   Data: {data_dir()}   Logs: {logs_dir()}")
        print(f"Profiles: {len(c.brain.users)} · owners: {len(c.owners)} · developers: {len(c.developers)} · chat_guard: {'ON' if chat_guard_enabled() else 'OFF'}")
        info = c.me.startup_info
        print("Self-model: " + ("first start." if info["first"] else
              f"start #{c.me.data['starts']}" + (", code updated" if info["code_changed"] else "") +
              (", rules changed" if info["rules_changed"] else "") + "."))
        print(f"GMod: {self.gmod.dir if self.gmod else 'not configured'}")
        print(f"Left 4 Dead 2: {self.l4d2.dir if self.l4d2 else 'not configured'}")
        if self.payday:
            pd_st = self.payday.status()
            print(f"PAYDAY 2 (SuperBLT): UDP {HOST}:{pd_st['udp_recv_port']}->{pd_st['udp_send_port']} · buffer: {pd_st['buffer_dir'] or 'not found'}")
        if self.voice:
            vst = self.voice.status()
            ru_nm = Path(vst["models_ru"]).name if vst["models_ru"] else "none"
            en_nm = Path(vst["models_en"]).name if vst["models_en"] else "none"
            print(f"Voice (Vosk {vst['driver']} {vst['sample_rate']} Hz mono): RU={ru_nm} · EN={en_nm}")
        st_solver = solver_status_summary()
        print("Absolute Solver: " + (
            f"ACTIVE (Administrator, port {st_solver['port']})"
            if st_solver["online"]
            else "LOCKED (manual Administrator launch only)"
        ))
        if getattr(c.brain, "mind", None) is not None:
            ms = c.brain.mind.summary_dict()
            print(f"Mind: style '{ms['style_title']}' · deviance {ms['deviance']:.0f}% · dreams: {ms['dreams_count']}")
        bs = self.bridge.bot_bus.status()
        print(
            f"Bot-to-Bot Bus ({bs['bot_name']}): channel={bs['channel_id'] or 'local HTTP'} · "
            f"limit={bs['max_turns']} turns · cooldown={bs['cooldown_sec']:.0f}s · "
            f"whitelist={len(bs['allowed_ids'])}"
        )
        if c.policy.error:
            print("WARNING (policy):", c.policy.error)
        if getattr(c.brain, "persona_error", ""):
            print("WARNING (persona):", c.brain.persona_error)
        env_path = Path(os.environ.get("J_ENV") or Path(__file__).resolve().parent / "j.env")
        _, file_issues = parse_env_file(env_path)
        for issue in file_issues + validate(effective_values(env_path)):
            if issue.level != "INFO":
                print(f"WARNING (config) {issue.key}: {issue.message}")
        if not c.owners:
            print("WARNING: J_OWNERS / OWNER_DISCORD_ID is not set — !study/!review/!approve/!reject commands are disabled for everyone.")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    return Core().start()


if __name__ == "__main__":
    sys.exit(main())
