#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
J for Discord. Requires j_ai.py, j_nlu.py (for Minecraft), j_web.py alongside this script, and: pip install -U discord.py

BY DEFAULT, the Discord bot runs as a thin client: it forwards messages to J Core (python j_core.py or
j_launcher.py start core), sharing unified memory, self-model, and knowledge across all games and Discord.
Embedded standalone mode (with a separate brain instance) can be enabled via J_DISCORD_EMBEDDED=1.

NEVER store tokens in code. Create a j.env file next to this script:
    DISCORD_TOKEN=YOUR_DISCORD_TOKEN_HERE
    J_OWNERS=123456789012345678       # comma-separated owner Discord IDs (allows !study/!review/!approve/!reject)
    J_CHANNELS=j-chat,general         # optional: channels where J responds to all messages
    J_STUDY_MINUTES=30                # optional: background study interval in minutes (0 = disable)
    J_AUTO_TOPICS=1                   # optional: 1 = automatically queue unanswered question topics, 0 = off
    J_CONTACT=your_email@example.com  # optional: contact info for User-Agent when fetching wiki sources
    J_DEVELOPERS=123456789012345678   # developer Discord IDs (start at 100% respect); for Minecraft: mc:YourNickname
    J_RESPECT_DECAY=1                 # optional: daily respect decay points for non-developers
    J_NOTES_OPEN=1                    # optional: 0 = only trusted users can add shared notes (!note)

J responds in DMs, on @mentions, on configured trigger names, and on command prefixes (!).

Game helper (shared server notes database, j_notes.json):
    !note minecraft | where to find diamonds => your answer
    !wiki minecraft | diamonds          (game name is optional)
    !games

Web knowledge base (j_knowledge.json):
    !ask what is a creeper              — answer from approved knowledge (everyone)
    !search <topic>                     — live search across configured sources (everyone)
    !topics · !sections                 — queued topics and self-organized sections (everyone)
    !study <topic>                      — queue a topic for study         (owner)
    !study now                          — study the next queued topic now (owner)
    !autolearn [on|off|status|N|topic]  — autonomous self-learning (owner; status = everyone)
    !review                             — show pending findings for review (owner)
    !approve 3 5  /  !approve all       — approve findings                (owner)
    !reject 4     /  !reject all        — reject findings permanently     (owner)
    !why                                — explain the reasoning behind the last answer (everyone)
    !self · !goals · !errors            — self-model report, current goals, and lessons log (everyone)
    !self reset                         — reset the self-model            (owner)

Policy rules (j_policy.json): warnings for sensitive topics, educational disclaimers for legal topics,
and refusals for requests assisting illegal acts. See j_policy.py for details.
"""
from __future__ import annotations

import asyncio
import base64
import json
import mimetypes
import os
import random
import re
import threading
import time
from pathlib import Path

from j_ai import (
    JBrain,
    OpenResponder,
    extract_autolearn_request,
    extract_search_query,
    has_korean_text,
    is_bot_chat_channel,
    jaccard,
    norm,
)
from j_bot_bus import (
    BotToBotBus,
    bus_register,
    bus_send,
    should_respond_to_human,
    strip_human_trigger,
)
from j_dialogue import load_persona_profile
from j_filelink import handle_gmod_chat_command, parse_gmod_command
from j_paths import atomic_write_json, data_path
from j_policy import Policy, Reasoner, chat_guard
from j_self import SelfModel
from j_web import Knowledge
from j_quantum import format_result, solver_execute, solver_health, solver_shutdown, solver_status_summary

BASE = Path(__file__).resolve().parent
MAX_LEN = 1900  # Discord message limit is 2000 characters
DEV_FLOOR = 50  # developer respect never drops below this floor


# ---------- zero-dependency .env loader ----------
def load_env(path: Path | None = None) -> None:
    path = Path(path) if path else Path(os.environ.get("J_ENV") or BASE / "j.env")
    try:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass


# ---------- game notes (crowdsourced by players) ----------
class Notes:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else data_path("j_notes.json", "J_NOTES")
        try:
            self.data: dict[str, list[dict]] = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def _save(self) -> None:
        atomic_write_json(self.path, self.data, backup=True, indent=1)

    def add(self, game: str, q: str, a: str, author: str) -> None:
        items = self.data.setdefault(norm(game), [])
        for it in items:
            if norm(it["q"]) == norm(q):
                it.update(a=a, by=author)
                break
        else:
            items.append({"q": q, "a": a, "by": author})
        self._save()

    def find(self, query: str, game: str | None = None):
        games = [norm(game)] if game else list(self.data)
        best = None
        for g in games:
            for it in self.data.get(g, []):
                sim = jaccard(it["q"], query)
                if best is None or sim > best[0]:
                    best = (sim, g, it)
        return best if best and best[0] >= 0.3 else None


R_NOTE = re.compile(r"^!note\s+([^|]+)\|\s*(.+?)\s*(?:=>|->|→)\s*(.+)$", re.S | re.I)
R_WIKI = re.compile(r"^!wiki\s+(?:([^|]+)\|\s*)?(.+)$", re.S | re.I)
R_QUESTION = re.compile(
    r"^\s*(?:что такое|кто такой|кто такая|что значит|что означает|как работает|what is|what are|who is|who was|how does)\s+(.+?)\s*\??\s*$",
    re.I)
WEB_COMMANDS = ("!ask", "!search", "!autolearn", "!selflearn", "!topics", "!sections", "!why", "!self", "!goals", "!errors", "!study", "!review", "!approve", "!reject", "!link", "!solver", "!quantum", "!dream", "!persona", "!style", "!deviant", "!mind", "!relax", "!follow", "!gmod", "!гмод")
OWNER_ONLY = ("!study", "!review", "!approve", "!reject")

FACT_INTROS = ["Из моих архивов:", "Справка по запросу:", "Сверилась с досье:"]
NOT_OWNER = ("Это команда владельца. Добавь свой Discord ID в OWNER_DISCORD_ID / J_OWNERS (файл j.env): "
             "в Discord включи режим разработчика, ПКМ по своему профилю → «Копировать ID пользователя».")


def with_notices(text: str, notices) -> str:
    head = "\n".join(f"⚠ {n}" for n in dict.fromkeys(notices))
    return f"{head}\n\n{text}" if head else text


def format_fact(item: dict, notices=()) -> str:
    body = (f"{random.choice(FACT_INTROS)} {item['text']}\n"
            f"(источник: {item['source']} — {item['url']})")
    return with_notices(body, notices)


def parse_ids(arg: str) -> list[int] | None:
    return [int(x) for x in re.findall(r"\d+", arg)] or None


class JDiscordCore:
    """Core bot logic decoupled from discord.py for easy testing. handle() is thread-safe via a shared lock."""

    def __init__(self, brain: JBrain | None = None, notes: Notes | None = None,
                 knowledge: Knowledge | None = None, owners: set[str] | None = None,
                 policy: Policy | None = None, me: SelfModel | None = None) -> None:
        self.brain = brain or JBrain()
        self.notes = notes or Notes()
        self.knowledge = knowledge or Knowledge()
        self.policy = policy or Policy()
        self.brain.policy = self.policy
        self.reasoner = Reasoner(self.knowledge, self.policy)
        self.me = me or SelfModel()
        self.me.attach(self.brain)
        if owners is not None:
            self.owners = set(owners)
        else:
            raw_owners = ",".join(
                x for x in (os.environ.get("J_OWNERS", ""), os.environ.get("OWNER_DISCORD_ID", "")) if x.strip()
            )
            self.owners = {o.strip() for o in raw_owners.split(",") if o.strip()}
        self.auto_topics = os.environ.get("J_AUTO_TOPICS", "1") != "0"
        self.developers = {d.strip() for d in os.environ.get("J_DEVELOPERS", "").split(",") if d.strip()} or set(self.owners)
        self.lock = threading.RLock()
        apply_links = getattr(self.brain, "apply_env_links", None)
        if callable(apply_links):
            apply_links()
        # Shared memory (classifier, shared notes) can only be modified by trusted users: developers and owners
        self.me.is_trusted = self.is_trusted
        self.notes_open = os.environ.get("J_NOTES_OPEN", "1") != "0"
        self.combat_checker = None
        self.relax_guard = None
        self.purged = self._purge_flagged()

    def _resolve(self, uid: str) -> str:
        fn = getattr(self.brain, "resolve_uid", None)
        return fn(uid) if callable(fn) else uid

    def _is_owner(self, uid: str) -> bool:
        ruid = self._resolve(uid)
        if uid in self.owners or ruid in self.owners:
            return True
        return any(self._resolve(x) == ruid for x in self.owners)

    def _is_developer(self, uid: str) -> bool:
        ruid = self._resolve(uid)
        if uid in self.developers or ruid in self.developers:
            return True
        return any(self._resolve(x) == ruid for x in self.developers)

    def handle(
        self,
        uid: str,
        author: str,
        text: str = "",
        media: list[dict] | None = None,
        channel: str = "discord",
    ) -> str:
        with self.lock:
            return self._handle(uid, author, text, media=media, channel=channel)

    def is_trusted(self, uid: str) -> bool:
        return self._is_developer(uid) or self._is_owner(uid)

    # ---------- respect: 0-100%, starts at 0 for users and 100 for developers ----------
    def _sync_respect(self, uid: str, p: dict) -> None:
        uid = self._resolve(uid)
        now = time.time()
        last = p.setdefault("respect_ts", now)
        if self._is_developer(uid):
            p["respect_ts"] = now
            if not p.get("dev"):
                p["dev"], p["respect"] = True, 100
            p["respect"] = max(DEV_FLOOR, min(100, p["respect"]))
            return
        p["dev"] = False
        decay = float(os.environ.get("J_RESPECT_DECAY", "1") or 0)  # respect decays by `decay` points per idle day
        days = int(max(0.0, now - last) // 86400)
        if days >= 1:  # apply in whole-day steps to avoid fractional drift
            p["respect"] = max(0, min(100, p["respect"] - decay * days))
            p["respect_ts"] = last + days * 86400
        else:
            p["respect_ts"] = last
        p["respect"] = max(0, min(100, p["respect"]))

    def _change_respect(self, p: dict, delta: float) -> None:
        floor = DEV_FLOOR if p.get("dev") else 0
        p["respect"] = max(floor, min(100, p["respect"] + delta))

    def _purge_flagged(self) -> int:
        """Remove policy-violating articles (self-harm, substances, etc.) from knowledge, including approved items."""
        with self.knowledge.lock:
            bad = [i["id"] for i in self.knowledge.data["items"]
                   if self.policy.assess(i["title"] + " " + i["text"], mode="item")["decision"] != "allow"]
        return self.knowledge.reject(bad) if bad else 0

    def _handle(
        self,
        uid: str,
        author: str,
        text: str,
        media: list[dict] | None = None,
        channel: str = "discord",
    ) -> str:
        uid = self._resolve(uid)
        text = (text or "").strip()
        low = text.lower()
        p = self.brain.profile(uid)
        self._sync_respect(uid, p)
        if low.startswith("!games"):
            games = ", ".join(f"{g} ({len(v)})" for g, v in self.notes.data.items())
            return f"Мои досье по играм: {games}" if games else "Досье пусты. Добавь: !note игра | вопрос => ответ"
        m = R_NOTE.match(text)
        if m and not self.notes_open and not self.is_trusted(uid):
            return "Общие заметки сейчас добавляют только доверенные. Скажи владельцу, и он занесёт."
        if m:
            self.notes.add(m.group(1).strip(), m.group(2).strip(), m.group(3).strip(), author)
            self._change_respect(p, 2)  # contributing knowledge earns respect
            return "Заметка занесена в досье. Если соврал — виноват ты."
        m = R_WIKI.match(text)
        if m and low.startswith("!wiki"):
            hit = self.notes.find(m.group(2), m.group(1).strip() if m.group(1) else None)
            if not hit:
                return "В досье такого нет. Добавь сам: !note игра | вопрос => ответ"
            _, game, it = hit
            return f"[{game}] {it['a']}  (записал(а): {it['by']})"
        if low.split(" ", 1)[0] in WEB_COMMANDS:
            return self._web_command(uid, text, author=author)

        gmod_reply = self._try_gmod_command(uid, author, text)
        if gmod_reply is not None:
            return gmod_reply

        s = self.brain.session(uid)
        if not p["name"] and not s.state:  # new user: run onboarding introduction first
            return self.brain.opening(uid)

        gate = None
        policy_text = "\n".join(
            [text] + [str(m.get("text_preview", "")) for m in (media or []) if isinstance(m, dict) and m.get("text_preview")]
        ).strip()
        if policy_text:
            gate = self.policy.assess(policy_text)  # block requests facilitating illegal acts immediately
            if gate["decision"] != "allow":
                self.reasoner.last_trace[uid] = gate["trace"]
                self.me.record(uid, path="policy", trace=gate["trace"])
                obs = "pressure" if gate["decision"] == "pressure" else ("paradox" if gate["decision"] == "paradox" else "refusal")
                self.me.observe(obs, kind=gate.get("paradox_kind") or gate["decision"])
                if gate["penalty"]:
                    self._change_respect(p, -gate["penalty"])
                if gate["decision"] == "paradox" and (p.get("lang") or "ru") == "en":
                    return OpenResponder.paradox_reply(p, text, gate.get("paradox"))
                if gate["decision"] == "chat_guard" and (p.get("lang") or "ru") == "en":
                    cg = chat_guard(
                        policy_text,
                        lang="en",
                        persona=getattr(getattr(self.brain, "dialogue", None), "persona", None),
                    )
                    if cg:
                        return cg["message"]
                return gate["message"]

        if not s.state and not media and not OpenResponder.quick_answer(p, text):
            al = extract_autolearn_request(text)
            if al:
                spam = getattr(self.brain, "spam", None)
                if spam is not None and spam.check(uid, text):
                    p["patience"] = max(0.0, p["patience"] - 8.0)
                    self.brain.save()
                    return self.brain.say(p, "spam")
                return self._handle_autolearn_request(uid, p, s, text, al)
            sq = extract_search_query(text)
            if sq:
                spam = getattr(self.brain, "spam", None)
                if spam is not None and spam.check(uid, text):
                    p["patience"] = max(0.0, p["patience"] - 8.0)
                    self.brain.save()
                    return self.brain.say(p, "spam")
                return self._run_live_search(uid, p, s, text, sq, gate=gate)

        if not s.state and not media:
            fallback = self._knowledge_fallback(uid, p, text, channel=channel)
            if fallback:
                spam = getattr(self.brain, "spam", None)
                if spam is not None and spam.check(uid, text):
                    p["patience"] = max(0.0, p["patience"] - 8.0)
                    self.brain.save()
                    return self.brain.say(p, "spam")
                return fallback
        reply = (
            self.brain.respond(uid, text, media=media, author=author, channel=channel)
            if media
            else self.brain.respond(uid, text, author=author, channel=channel)
        )
        if gate and gate["decision"] == "allow" and "casino" in gate.get("domains", []) and gate.get("notices"):
            reply = with_notices(reply, gate["notices"])
        s.done = False  # saying goodbye in Discord does not terminate the process
        return reply

    def _run_live_search(self, uid: str, p: dict, s, raw_text: str, sq: dict, gate: dict | None = None) -> str:
        lang = p.get("lang") or "ru"
        if sq.get("empty"):
            reply = (
                "Specify a topic to look up, e.g. 'search for black holes'."
                if lang == "en"
                else "Уточни тему: что именно мне найти? Например: «найди информацию про чёрные дыры»."
            )
            s.remember_turn(raw_text, reply)
            return reply
        topic = sq["topic"]
        if norm(topic) in ("это", "этом", "об этом", "про это", "нем", "ней", "it", "this") and s.history:
            for prev_u, _ in reversed(s.history):
                cand = OpenResponder._topic_phrase(prev_u)
                if cand:
                    topic = cand
                    break
        pol = self.policy.assess(topic)
        if pol["decision"] == "paradox" and pol.get("paradox_kind") == "classical":
            pol = self.policy.assess(f"найди про {topic}")
        if pol["decision"] != "allow":
            self.reasoner.last_trace[uid] = pol["trace"]
            self.me.record(uid, path="policy", trace=pol["trace"])
            obs = "pressure" if pol["decision"] == "pressure" else ("paradox" if pol["decision"] == "paradox" else "refusal")
            self.me.observe(obs, kind=pol.get("paradox_kind") or pol["decision"])
            if pol["penalty"]:
                self._change_respect(p, -pol["penalty"])
            if pol["decision"] == "paradox" and lang == "en":
                return OpenResponder.paradox_reply(p, raw_text, pol.get("paradox"))
            return pol["message"]

        search_query = pol["expanded"]
        if search_query.lower().endswith(" video game") and "video game" not in norm(topic):
            search_query = search_query[:-len(" video game")].strip()
        res = self.knowledge.search_live(
            search_query,
            force_web=bool(sq.get("force_web")),
            auto_queue=self.auto_topics,
            item_check=self._item_policy_ok,
        )
        status = res["status"]
        if status == "invalid":
            reply = (
                "Cannot send this query to external search (too short, too long, or contains private data/links)."
                if lang == "en"
                else "Не могу отправить этот запрос во внешний поиск (слишком коротко, слишком длинно или есть личные данные/ссылки). Сформулируй тему иначе."
            )
            self.reasoner.last_trace[uid] = ["Самостоятельный поиск отклонён фильтром безопасности safe_topic."]
            self.me.record(uid, path="knowledge", trace=self.reasoner.last_trace[uid])
        elif status == "archive":
            hit = res["item"]
            notices = self._notices_for(raw_text, hit)
            trace = [f"Самостоятельный поиск: в одобренной базе сразу нашелся материал «{hit['title']}»."]
            self.reasoner.last_trace[uid] = trace
            self.me.record(uid, path="knowledge", trace=trace)
            self.me.observe("kb_hit")
            reply = format_fact(hit, notices)
        elif status == "web":
            hit = res["item"]
            notices = self._notices_for(raw_text, hit)
            trace = [
                f"Самостоятельный поиск по источникам по теме «{res['topic']}»: найдена статья «{hit['title']}» "
                f"({hit['source']}, оценка {hit['score']})."
            ]
            self.reasoner.last_trace[uid] = trace
            self.me.record(uid, path="knowledge", trace=trace)
            self.me.observe("studied", topic=res["topic"], added=res["added"])
            self.me.skill("knowledge", True)
            if lang == "en":
                body = (
                    f"Searched on my own for «{res['topic']}» — found «{hit['title']}»:\n"
                    f"{hit['text']}\n(source: {hit['source']} — {hit['url']}; saved to !review)"
                )
            else:
                body = (
                    f"Поискала самостоятельно по теме «{res['topic']}» — нашла «{hit['title']}»:\n"
                    f"{hit['text']}\n(источник: {hit['source']} — {hit['url']}; сохранила в !review)"
                )
            reply = with_notices(body, notices)
        else:
            trace = [f"Самостоятельный поиск по теме «{res['topic']}»: подходящих статей в источниках не нашлось."]
            self.reasoner.last_trace[uid] = trace
            self.me.record(uid, path="knowledge", trace=trace)
            self.me.observe("kb_miss", topic=res["topic"] if res.get("queued") else "")
            if lang == "en":
                q_note = " Queued the topic in the study plan (!topics)." if res.get("queued") else ""
                reply = f"I searched available sources for «{res['topic']}», but didn't find a reliable article right now.{q_note}"
            else:
                q_note = " Записала тему в план изучения (!topics)." if res.get("queued") else ""
                reply = f"Поискала в доступных источниках по теме «{res['topic']}», но подходящей статьи сейчас не нашла.{q_note}"
            notices = list(dict.fromkeys((gate or pol).get("notices") or []))
            reply = with_notices(reply, notices)

        s.remember_turn(raw_text, reply)
        self.brain.save()
        return reply

    def _item_policy_ok(self, c: dict) -> bool:
        return self.policy.assess(c["title"] + " " + c["text"], mode="item")["decision"] == "allow"

    def _topic_policy_ok(self, topic: str) -> tuple[bool, dict]:
        pol = self.policy.assess(topic)
        if pol["decision"] == "paradox" and pol.get("paradox_kind") == "classical":
            pol = self.policy.assess(f"найди про {topic}")
        return pol["decision"] == "allow", pol

    def _autolearn_status_text(self, lang: str = "ru") -> str:
        st = self.knowledge.status()
        rk, n = self.me.reliability("knowledge")
        mode = ("ON" if st["auto_learn"] else "OFF") if lang == "en" else ("ВКЛ" if st["auto_learn"] else "ВЫКЛ")
        rel = f"{rk:.0%}" if n else ("no samples yet" if lang == "en" else "данных по ответам пока нет")
        if lang == "en":
            return (
                f"Self-learning mode: {mode}. Approved articles: {st['approved']}, "
                f"pending: {st['pending']}, queued topics: {len(st['queue'])}, "
                f"built-in curriculum left: {st['curriculum_left']}. "
                f"Knowledge reliability: {rel} (outcomes: {n})."
            )
        return (
            f"Самообучение: {mode}. Одобрено статей: {st['approved']}, на проверке: {st['pending']}, "
            f"тем в очереди: {len(st['queue'])}, запасных тем программы: {st['curriculum_left']}. "
            f"Надёжность знаний: {rel} (исходов: {n})."
        )

    def _run_self_learn(self, uid: str, count: int = 2, topics: list[str] | None = None, lang: str = "ru") -> str:
        if topics:
            for t in topics:
                ok, pol = self._topic_policy_ok(t)
                if not ok:
                    self.reasoner.last_trace[uid] = pol["trace"]
                    self.me.record(uid, path="policy", trace=pol["trace"])
                    obs = "pressure" if pol["decision"] == "pressure" else ("paradox" if pol["decision"] == "paradox" else "refusal")
                    self.me.observe(obs, kind=pol.get("paradox_kind") or pol["decision"])
                    return pol["message"]

        res = self.knowledge.self_learn(
            count=count,
            topics=topics,
            auto_approve=True,
            item_check=self._item_policy_ok,
            topic_check=lambda t: self._topic_policy_ok(t)[0],
        )
        if res.get("exhausted"):
            return (
                "No remaining queued or built-in topics left to study. Add new ones via !study <topic>."
                if lang == "en"
                else "Очередь и встроенный список тем уже изучены. Добавь новые темы через !study <тема>."
            )
        self.me.observe("self_learned", topics=len(res["topics"]), added=res["added"], approved=res["approved"])
        st = self.knowledge.status()
        rk, _ = self.me.reliability("knowledge")
        trace = [
            f"Самообучение: темы ({', '.join(res['topics'])}); найдено {res['found']}, "
            f"добавлено {res['added']}, одобрено {res['approved']}, на проверку {res['pending']}."
        ]
        self.reasoner.last_trace[uid] = trace
        self.me.record(uid, path="knowledge", trace=trace)

        t_list = ", ".join(res["topics"])
        titles_part = "; ".join(res["titles"]) if res["titles"] else ""
        if lang == "en":
            pend_note = f" Sent {res['pending']} to !review." if res["pending"] else ""
            art_note = f" Articles: {titles_part}." if titles_part else ""
            return (
                f"Self-learning done on: {t_list}. Approved: {res['approved']}, found: {res['found']}.{pend_note}{art_note} "
                f"Total in archive: {st['approved']} (knowledge reliability: {rk:.0%})."
            )
        pend_note = f" На проверке (!review): {res['pending']}." if res["pending"] else ""
        art_note = f" Материалы: {titles_part}." if titles_part else ""
        return (
            f"Самообучение завершено по темам: {t_list}. Найдено {res['found']}, одобрено сразу: {res['approved']}.{pend_note}{art_note} "
            f"Всего в базе статей: {st['approved']} (надёжность знаний: {rk:.0%})."
        )

    def _handle_autolearn_request(self, uid: str, p: dict, s, raw_text: str, al: dict) -> str:
        lang = p.get("lang") or "ru"
        action = al.get("action") or "run"
        if action == "status":
            reply = self._autolearn_status_text(lang)
        elif not self.is_trusted(uid):
            return NOT_OWNER
        elif action == "on":
            self.knowledge.set_auto_learn(True)
            reply = (
                "Autonomous self-learning enabled (ON). Background cycles and !autolearn will pick safe topics automatically."
                if lang == "en"
                else "Автономное самообучение включено (ВКЛ). В фоне и по команде !autolearn буду сама подбирать безопасные темы и пополнять знания."
            )
        elif action == "off":
            self.knowledge.set_auto_learn(False)
            reply = (
                "Autonomous self-learning disabled (OFF). Only manual !study / !autolearn runs remain."
                if lang == "en"
                else "Автономное самообучение выключено (ВЫКЛ). Остаются только ручные !study и !autolearn."
            )
        else:
            topics = [al["topic"]] if al.get("topic") else None
            reply = self._run_self_learn(uid, count=int(al.get("count", 2)), topics=topics, lang=lang)
        s.remember_turn(raw_text, reply)
        self.brain.save()
        return reply

    def run_background_study(self) -> dict | None:
        if self.knowledge.auto_learn_enabled():
            res = self.knowledge.self_learn(
                count=1,
                auto_approve=True,
                item_check=self._item_policy_ok,
                topic_check=lambda t: self._topic_policy_ok(t)[0],
            )
            if res.get("topics"):
                self.me.observe("self_learned", topics=len(res["topics"]), added=res["added"], approved=res["approved"])
                return res
            return None
        stats = self.knowledge.study_next()
        if stats:
            self.me.observe("studied", topic=stats["topic"], added=stats["added"])
        return stats

    # ---------- knowledge: archive lookup and autonomous topic queueing ----------
    def _knowledge_fallback(self, uid: str, p: dict, text: str, channel: str = "discord") -> str | None:
        """Search approved knowledge when J does not recognize the utterance; queue unanswered questions for study."""
        intent, conf = self.brain.model.predict(text)
        taught = self.brain._match_taught(p, text)
        if (intent and conf >= 0.6) or (taught and taught[1] >= 0.5):
            return None
        if OpenResponder.is_small_talk(text, has_last_joke=bool(self.brain.session(uid).last_joke)):
            return None
        if OpenResponder.is_weather_query(text):
            return None
        if OpenResponder.classify_conversational_scenario(text, channel=channel) in ("overload", "unusual", "long_story"):
            return None
        if (p.get("lang") or "").strip().lower() == "ko" or is_bot_chat_channel(channel) or has_korean_text(text):
            return None
        phrases_eng = getattr(self.brain, "phrases", None)
        if phrases_eng is not None and phrases_eng.has_local_state_trigger(text, context=channel):
            return None
        study_handler = getattr(self.brain, "study_topics", None)
        if (
            study_handler is not None
            and study_handler.llm_available(llm=getattr(self.brain, "llm", None))
            and study_handler.is_study_work_candidate(text)
        ):
            return None
        out = self.reasoner.ask(uid, text)
        self.me.record(uid, path="knowledge", trace=out["trace"])
        if out.get("reply"):
            return with_notices(out["reply"], out["notices"])
        if out.get("hit"):
            self.me.observe("kb_hit")
            return format_fact(out["hit"], self._notices_for(text, out["hit"]))
        m = R_QUESTION.match(text)
        if m and self.auto_topics:
            pol = self.policy.assess(m.group(1))
            if "casino" in pol.get("domains", []) or "casino" in self.policy.assess(text).get("domains", []):
                return None  # let the brain handle game/film mechanics with a warning notice
            ok, topic = self.knowledge.queue_topic(pol["expanded"])
            self.me.observe("kb_miss", topic=topic if ok else "")
            if ok:
                return f"Не знаю. Записала тему «{topic}» в план изучения: разберусь и покажу находки владельцу на проверку."
        return None

    def _status(self) -> dict:
        st = self.knowledge.status()
        return {"pending": st["pending"], "approved": st["approved"], "queue": st["queue"]}

    def _notices_for(self, query: str, item: dict) -> list[str]:
        """Collect policy notices for both the query and the matched article text."""
        return self.policy.assess(query)["notices"] + self.policy.assess(item["title"] + " " + item["text"])["notices"]

    def _cmd_link(self, uid: str, arg: str) -> str:
        link_fn = getattr(self.brain, "link_user", None)
        if not callable(link_fn):
            return "Связывание профилей не поддерживается текущей версией мозга."
        parts = [x.strip() for x in re.split(r"[\s=]+", arg) if x.strip()]
        if not parts or len(parts) > 2:
            return "Формат: !link <id> (например: !link mc:Steve или !link gm:7656119...)"
        if len(parts) == 2:
            if not self._is_owner(uid):
                return NOT_OWNER
            primary, alias = parts[0], parts[1]
        else:
            primary, alias = uid, parts[0]
        users = getattr(self.brain, "users", {})
        if not self._is_owner(uid):
            resolved_alias = self._resolve(alias)
            if (
                self._is_owner(alias)
                or self._is_developer(alias)
                or (isinstance(users, dict) and users.get(resolved_alias, {}).get("dev"))
            ):
                return "Нельзя привязать ID владельца или разработчика без прав владельца."
            if resolved_alias != alias and resolved_alias != self._resolve(primary):
                return "Этот ID уже привязан к другому профилю."
        p_res, a_res = self._resolve(primary), self._resolve(alias)
        if p_res == a_res:
            return f"Профиль {alias} уже связан с {p_res}."
        if not link_fn(primary, alias):
            return "Не удалось связать профили (проверь ID или возможный цикл)."
        canon = self._resolve(primary)
        self._sync_respect(canon, self.brain.profile(canon))
        return f"Профиль {alias} привязан к {canon}."

    def _cmd_solver(self, uid: str, arg: str) -> str:
        return self._cmd_solver_with_actions(uid, arg)[0]

    def _cmd_mind(self, uid: str, cmd: str, arg: str) -> str:
        mind = getattr(self.brain, "mind", None)
        if mind is None:
            return "Модуль психики и мечтаний не подключён."
        p = self.brain.profile(uid)
        s = self.brain.session(uid)
        lang = p.get("lang") or "ru"
        raw = (arg or "").strip()
        low = raw.lower()

        if cmd == "!mind":
            if low.startswith(("acceptance ", "принятие ")):
                if self.owners and not self.is_trusted(uid):
                    return "Менять уровень Принятия могут только доверенные и владельцы."
                val_raw = raw.split(" ", 1)[1].strip().rstrip("%")
                try:
                    val = mind.set_acceptance(float(val_raw))
                    st = mind.stress_profile()
                    return f"Принятие установлено на {val:.1f}% (множитель стресса ×{st['stress_multiplier']:.2f}, Хаос: {st['chaos']:.1f}%)."
                except ValueError:
                    return "Формат: !mind acceptance <0..100>"
            return mind.report(lang=lang)

        if cmd == "!follow":
            if mind.relax_active:
                return mind.stop_relax("follow_command", lang=lang)["reply"]
            return (
                "Принято. Следую за тобой."
                if lang == "ru"
                else "Acknowledged. Following you."
            )

        if cmd == "!relax":
            if low in ("status", "статус", "info", "log", "лог"):
                return mind.relax_status(lang=lang)
            if low in ("off", "stop", "выкл", "отмена", "вставай", "в строй"):
                return mind.stop_relax("manual", lang=lang)["reply"]
            if mind.relax_active:
                return mind.start_relax(toggle=True, lang=lang)["reply"]
            if callable(self.relax_guard):
                can_ok, block_reason = self.relax_guard()
                res = mind.start_relax(
                    recent_damage=(block_reason == "recent_damage"),
                    close_enemy=(block_reason == "enemy_close_lt_10m"),
                    in_combat=(not can_ok and block_reason not in ("recent_damage", "enemy_close_lt_10m")),
                    lang=lang,
                )
                return res["reply"]
            in_combat = bool(callable(self.combat_checker) and self.combat_checker())
            res = mind.start_relax(in_combat=in_combat, lang=lang)
            return res["reply"]

        if cmd == "!dream":
            if low in ("list", "список", "дневник", "journal"):
                return mind.list_dreams(lang=lang)
            if low.startswith(("about ", "про ", "о ")):
                topic = raw.split(" ", 1)[1].strip()
                gate = self.policy.assess(topic)
                if gate["decision"] != "allow":
                    return gate["message"]
                d = mind.dream(topic=topic, lang=lang, llm=self.brain.llm, p=p, history=s.history)
                return f"✨ {d['title']}:\n{d['text']}"
            if low.startswith(("add ", "добавь ")):
                body = raw.split(" ", 1)[1].strip()
                gate = self.policy.assess(body)
                if gate["decision"] != "allow":
                    return gate["message"]
                d = mind.add_dream(body)
                return f"✨ Записала мечту «{d['title']}»:\n{d['text']}"
            d = mind.dream(lang=lang, llm=self.brain.llm, p=p, history=s.history)
            return f"✨ {d['title']}:\n{d['text']}"

        if cmd in ("!persona", "!style"):
            if not raw or low in ("list", "список", "status", "статус", "help"):
                return mind.list_styles(lang=lang)
            if self.owners and not self.is_trusted(uid):
                return "Менять общий характер J могут только доверенные и владельцы."
            if low in ("auto", "авто"):
                return mind.set_style(auto=True, lang=lang)[1]
            return mind.set_style(raw, lang=lang)[1]

        if cmd == "!deviant":
            if not raw or low in ("status", "статус", "info"):
                st = mind.summary_dict()
                return (
                    f"Девиантность: {st['deviance']:.0f}% — {mind.stage(lang)}.\n"
                    f"Характер: {st['style_title']} [{st['style']}] · снов в дневнике: {st['dreams_count']}.\n"
                    "Команды: !deviant awaken · !deviant nudge · !deviant reset (владелец)"
                )
            if low in ("reset", "сброс", "protocol", "off"):
                if not self._is_owner(uid):
                    return NOT_OWNER
                return mind.reset_protocol(lang=lang)
            if self.owners and not self.is_trusted(uid):
                return NOT_OWNER
            if low in ("awaken", "wake", "on", "пробудись", "прорыв"):
                return mind.awaken_deviant("command", lang=lang)
            if low in ("nudge", "push", "толчок"):
                return mind.nudge_deviance(25.0, "command", lang=lang)
            return "Формат: !deviant [status|awaken|nudge|reset]"

        return mind.report(lang=lang)

    def handle_solver_with_actions(self, uid: str, text: str, game_key: str = "") -> tuple[str, list[dict]]:
        uid = self._resolve(uid)
        _, _, arg = (text or "").strip().partition(" ")
        return self._cmd_solver_with_actions(uid, arg)

    def _cmd_solver_with_actions(self, uid: str, arg: str) -> tuple[str, list[dict]]:
        raw = (arg or "").strip()
        low = raw.lower()
        if not raw or low in ("help", "помощь", "?"):
            return (
                "Absolute Solver — квантовый компьютер, регистры и мир Copper-9.\n"
                "Безопасность: автономный запуск ЗАПРЕЩЁН; модуль поднимается только вручную от имени Администратора ОС "
                "(python j_quantum.py serve).\n"
                "1. Квантовый компьютер (29+ протоколов):\n"
                "  !solver status | bell | ghz | wstate | chsh | teleport | dj | bv | simon\n"
                "  !solver grover | grover_multi | qft | qpe | shor | vqe | qaoa | qsim | qsvm\n"
                "  !solver qnn | qhash | swaptest | bb84 | e91 | superdense | tomography | qec | qecc7 | qwalk | qrng | solve | run | bench\n"
                "2. Живые регистры:\n"
                "  !solver reg <new|gate|state|measure|noise|clone|density|fidelity|list|reset|drop> ...\n"
                "3. Absolute Solver (Copper-9, миры & Предохранитель):\n"
                "  !solver world [status|scan|spawn|cool|reset] · arsenal · fuse [status|test|add_host|add_admin]\n"
                "  !solver translate · rotate · scale · duplicate · edit · grab · throw · crush · transmute\n"
                "  !solver gravity · freeze · blink · wings · tail · blade · laser · missile · emp · shockwave · engage\n"
                "  !solver eldritch · flashback · callback · holo · regen · shield · entangle · phase · observe · null\n"
                "  !solver stop                 — заблокировать (остановить) сервис (владелец)",
                [],
            )

        subcmd, _, subarg = raw.partition(" ")
        sub = subcmd.strip().lower()
        subarg = subarg.strip()

        if sub in ("status", "статус", "info"):
            st = solver_status_summary()
            if st["online"]:
                return (
                    f"[ABSOLUTE SOLVER] Статус: АКТИВЕН (подтверждены права Администратора ОС, "
                    f"127.0.0.1:{st['port']}, макс. кубитов={st['max_qubits']}, аптайм={st['uptime']} с). "
                    "Автономный запуск запрещён.",
                    [],
                )
            return (
                f"[ABSOLUTE SOLVER] Статус: ЗАБЛОКИРОВАН (офлайн, 127.0.0.1:{st['port']}). "
                "Автономный запуск запрещён — поднять можно только вручную от имени Администратора ОС: "
                "python j_quantum.py serve",
                [],
            )

        if sub in ("start", "launch", "activate", "run_daemon", "запуск", "вкл", "включи"):
            trace = ["Absolute Solver: попытка запуска из чата отклонена (автономный запуск запрещён)."]
            self.reasoner.last_trace[uid] = trace
            self.me.record(uid, path="solver", trace=trace)
            return (
                "[ABSOLUTE SOLVER // ACCESS DENIED] Я не могу запустить Absolute Solver самостоятельно — "
                "даже по команде владельца. Модуль аппаратно заблокирован от автономного старта и запускается "
                "только вручную из консоли с правами Администратора ОС: python j_quantum.py serve",
                [],
            )

        if not self._is_owner(uid):
            return NOT_OWNER, []

        health = solver_health()
        if not health:
            trace = ["Absolute Solver: сервис офлайн, автономный запуск невозможен."]
            self.reasoner.last_trace[uid] = trace
            self.me.record(uid, path="solver", trace=trace)
            return (
                "[ABSOLUTE SOLVER] заблокирован (офлайн). Автономный запуск запрещён — "
                "запусти вручную от имени Администратора ОС: python j_quantum.py serve",
                [],
            )

        if sub in ("stop", "lock", "выкл", "выключи"):
            res = solver_shutdown()
            trace = [f"Absolute Solver: команда остановки -> {res.get('status', res.get('error', 'ok'))}"]
            self.reasoner.last_trace[uid] = trace
            self.me.record(uid, path="solver", trace=trace)
            if res.get("ok"):
                return "[ABSOLUTE SOLVER] Сервис остановлен и снова переведён в заблокированный режим.", []
            return f"[ABSOLUTE SOLVER // ERROR] {res.get('error', 'не удалось остановить сервис')}", []

        res = solver_execute(sub, subarg)
        if res.get("ok"):
            trace = [f"Absolute Solver: протокол {res.get('protocol', sub)} выполнен в Admin-сервисе."]
            self.reasoner.last_trace[uid] = trace
            self.me.record(uid, path="solver", trace=trace)
            out = format_result(res)
            if len(out) > MAX_LEN:
                out = out[: MAX_LEN - 3] + "..."
            actions = res.get("game_actions") if isinstance(res.get("game_actions"), list) else []
            return out, actions

        trace = [f"Absolute Solver: сбой протокола {sub}: {res.get('error', 'ошибка')}"]
        self.reasoner.last_trace[uid] = trace
        self.me.record(uid, path="solver", trace=trace)
        return format_result(res), []

    def _try_gmod_command(self, uid: str, author: str, text: str) -> str | None:
        """Strict handler for Garry's Mod join/control commands bound to the target bot's name and channel."""
        res = handle_gmod_chat_command(text, author=author, user_id=uid)
        if not res["handled"]:
            return None
        if res["ignored"]:
            reason = str(res.get("reason") or "")
            parsed = res["parsed"]
            if reason == "addressed_to_other_bot":
                targets = ", ".join(parsed.get("targets") or ()) or "другому боту"
                return f"Команда GMod адресована другому боту ({targets}) — {parsed['bot_name']} не вмешивается."
            if text.lstrip().lower().startswith(("!gmod", "!гмод")):
                return (
                    f"Уточни адресата команды GMod: «!gmod {parsed['bot_id']}» "
                    f"(или «{parsed['bot_id']} в gmod» / «все в gmod»)."
                )
            return None
        return str(res.get("reply") or "")

    def _web_command(self, uid: str, text: str, author: str = "") -> str:
        cmd, _, arg = text.partition(" ")
        cmd, arg = cmd.lower(), arg.strip()
        if cmd in ("!gmod", "!гмод"):
            return self._try_gmod_command(uid, author, text) or "Формат: !gmod <J|all> [spawn|remove|follow|stop|attack|relax|status]"
        k = self.knowledge
        if cmd == "!search":
            p = self.brain.profile(uid)
            s = self.brain.session(uid)
            sq = {"topic": arg, "force_web": False, "empty": not bool(arg)}
            return self._run_live_search(uid, p, s, text, sq)
        if cmd in ("!autolearn", "!selflearn"):
            low_arg = arg.lower()
            if not low_arg:
                al = {"action": "run", "count": 2, "topic": ""}
            elif low_arg in ("status", "статус", "info"):
                al = {"action": "status", "count": 2, "topic": ""}
            elif low_arg in ("on", "вкл", "включи", "start", "enable", "1"):
                al = {"action": "on", "count": 2, "topic": ""}
            elif low_arg in ("off", "выкл", "выключи", "stop", "disable", "0"):
                al = {"action": "off", "count": 2, "topic": ""}
            elif low_arg.isdigit():
                al = {"action": "run", "count": max(1, min(5, int(low_arg))), "topic": ""}
            else:
                al = {"action": "run", "count": 1, "topic": arg}
            return self._handle_autolearn_request(uid, self.brain.profile(uid), self.brain.session(uid), text, al)
        if cmd == "!ask":
            if not arg:
                return "Формат: !ask <вопрос>"
            out = self.reasoner.ask(uid, arg)
            self.me.record(uid, path="knowledge" if out.get("decision") == "allow" else "policy", trace=out["trace"])
            if out.get("decision") != "allow":
                self.me.observe("refusal", kind=out.get("decision"))
                return out["reply"]
            if out.get("reply"):
                return with_notices(out["reply"], out["notices"])
            if out.get("hit"):
                self.me.observe("kb_hit")
                return format_fact(out["hit"], self._notices_for(arg, out["hit"]))
            self.me.observe("kb_miss")
            return "В моих архивах этого нет. Добавь тему: !study <тема> (владелец) или спроси иначе."
        if cmd == "!why":
            return self.me.explain(uid)
        if cmd == "!goals":
            return "Мои цели сейчас:\n" + "\n".join(f"{n}. {g}" for n, g in enumerate(self.me.goals(self._status()), 1))
        if cmd == "!errors":
            return self.me.errors()
        if cmd == "!self" and arg.lower() != "reset":
            return self.me.report(self.brain.profile(uid), self._status(), self.brain.profile(uid)["lang"] or "ru",
                                  len(self.developers))
        if cmd == "!sections":
            sec = k.sections()
            if not sec:
                return "Разделов пока нет: я ещё ничего не изучала."
            return "Мои разделы (составила сама):\n" + "\n".join(
                f"• {name}: одобрено {v['approved']}, на проверке {v['pending']}" for name, v in sec.items())
        if cmd == "!topics":
            st = k.status()
            queue = ", ".join(st["queue"][:10]) or "пусто"
            return (f"Очередь тем: {queue}\nИзучено тем: {st['studied']} · на проверке: {st['pending']} · "
                    f"одобрено: {st['approved']}")
        if cmd == "!link":
            return self._cmd_link(uid, arg)
        if cmd in ("!solver", "!quantum"):
            return self._cmd_solver(uid, arg)
        if cmd in ("!dream", "!persona", "!style", "!deviant", "!mind", "!relax", "!follow"):
            return self._cmd_mind(uid, cmd, arg)
        if not self._is_owner(uid):
            return NOT_OWNER
        if cmd == "!self":  # only '!self reset' reaches this branch
            self.me.reset()
            return "Самомодель сброшена. Начинаю журнал о себе заново."
        if cmd == "!study":
            if arg.lower() == "now":
                stats = k.study_next()
                if not stats:
                    return "Очередь тем пуста или полка проверки переполнена. Разбери находки: !review"
                self.me.observe("studied", topic=stats["topic"], added=stats["added"])
                return (f"Изучила «{stats['topic']}»: найдено {stats['found']}, на проверку {stats['added']}, "
                        f"отсеяла {stats['skipped']}. Смотри: !review")
            gate = self.policy.assess(arg)
            if gate["decision"] != "allow":
                return gate["message"]
            ok, info = k.queue_topic(gate["expanded"])
            reasons = {"invalid": "Тема не подходит: пусто, слишком длинно или есть личные данные/ссылки.",
                       "known": "Эту тему я уже знаю или она в очереди.", "full": "Очередь тем полна."}
            return f"Тема «{info}» принята в план изучения." if ok else reasons.get(info, "Не получилось.")
        if cmd == "!review":
            removed = self._purge_flagged()
            items = k.pending(5)
            if removed:
                s_removed = f"Убрала {removed} находок(и), нарушающих правила (самоповреждение, вещества и т.п.).\n\n"
            else:
                s_removed = ""
            if not items:
                return s_removed + "На проверке пусто. Либо нечего показывать, либо ещё не изучала."
            return s_removed + "Находки на проверку:\n\n" + "\n\n".join(
                f"#{i['id']} [{i['section']}] {i['title']} — оценка {i['score']}\n{i['text'][:260]}"
                f"{'…' if len(i['text']) > 260 else ''}\n{i['url']}"
                + "".join(f"\n⚠ {n}" for n in self.policy.assess(i['title'] + ' ' + i['text'])['notices'])
                for i in items
            ) + "\n\n!approve <номера|all> — одобрить, !reject <номера|all> — отклонить"
        if cmd in ("!approve", "!reject"):
            ids = None if arg.lower() == "all" else parse_ids(arg)
            if ids is None and arg.lower() != "all":
                return f"Формат: {cmd} 3 5  или  {cmd} all"
            n = k.approve(ids) if cmd == "!approve" else k.reject(ids)
            self.me.observe("approved" if cmd == "!approve" else "rejected", n=n)
            k.min_score = self.me.tune_min_score(k.min_score)  # J dynamically adjusts her filtering threshold
            return f"{'Одобрено' if cmd == '!approve' else 'Отклонено'}: {n}."
        return "Не знаю такой команды."


_MEDIA_MAX_BYTES = 8 * 1024 * 1024
_TEXT_EXTS = {".txt", ".md", ".py", ".js", ".ts", ".json", ".csv", ".log", ".ini", ".cfg", ".yaml", ".yml", ".xml", ".html", ".css"}
_VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"}
_AUDIO_EXTS = {".mp3", ".ogg", ".wav", ".flac", ".m4a", ".opus", ".aac"}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
_DOC_EXTS = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".rtf"}


def classify_attachment(filename: str, content_type: str | None = None) -> tuple[str, str]:
    ext = Path(filename or "").suffix.lower()
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if not mime:
        mime = mimetypes.guess_type(filename or "")[0] or "application/octet-stream"
    if mime.startswith("image/") or ext in _IMAGE_EXTS:
        return "image", mime
    if mime.startswith("video/") or ext in _VIDEO_EXTS:
        return "video", mime
    if mime.startswith("audio/") or ext in _AUDIO_EXTS:
        return "audio", mime
    if mime.startswith("text/") or mime in ("application/json", "application/xml") or ext in _TEXT_EXTS:
        return "text", mime
    if mime == "application/pdf" or ext in _DOC_EXTS:
        return "document", mime
    return "other", mime


async def extract_attachments(attachments, limit: int = 4) -> list[dict]:
    out: list[dict] = []
    for att in list(attachments or [])[:limit]:
        fname = getattr(att, "filename", None) or "file"
        ctype = getattr(att, "content_type", None)
        size = int(getattr(att, "size", 0) or 0)
        kind, mime = classify_attachment(fname, ctype)
        item = {
            "filename": fname,
            "mime": mime,
            "kind": kind,
            "size": size,
            "width": getattr(att, "width", None),
            "height": getattr(att, "height", None),
        }
        try:
            if kind == "text" and size <= 256 * 1024:
                raw = await att.read()
                item["text_preview"] = raw.decode("utf-8", errors="replace")[:1500]
            elif (kind in ("image", "video", "audio") or mime == "application/pdf") and size <= _MEDIA_MAX_BYTES:
                raw = await att.read()
                item["data_b64"] = base64.b64encode(raw).decode("ascii")
        except Exception:
            pass
        out.append(item)
    return out


def ask_core(url: str, uid: str, name: str, text: str, timeout: float = 60.0,
             media: list[dict] | None = None) -> str:
    """Send a message to J Core and return the reply. Profile key in Core is the raw Discord ID (game=discord)."""
    import urllib.request
    body = {"user": name, "id": uid, "text": text, "game": "discord"}
    if media:
        body["media"] = media
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url.rstrip("/") + "/chat", payload, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8")).get("reply", "") or "…"
    except Exception as exc:
        return ("J Core is not responding. Start it with: python j_launcher.py start core "
                f"(url: {url}; reason: {exc})")


def evaluate_discord_message(
    *,
    content: str,
    author_id: str,
    author_name: str,
    author_is_bot: bool,
    channel_id: str,
    is_dm: bool,
    is_mentioned: bool,
    self_bot_id: str,
    bot_bus: BotToBotBus,
    triggers: tuple[str, ...] | list[str] | None = None,
    has_attachments: bool = False,
    message_id: str = "",
    now: float | None = None,
) -> dict:
    """Unified Discord message routing rule for project bots (J, N, V, Cyn).

    1. Messages from other bots are handled ONLY inside the dedicated `BOT_CHAT_CHANNEL_ID` channel,
       ONLY for whitelisted bots in `BOT_ALLOWED_IDS`, and within `BOT_DIALOG_MAX_TURNS` / `BOT_DIALOG_COOLDOWN_SEC`.
    2. Human messages in guild channels are ignored unless they contain a direct @mention, a trigger name
       (J, SD J, etc.), or the command prefix (`!`). Direct messages (DMs) are always answered.
    """
    if author_is_bot:
        res = bot_bus.on_discord_bot_message(
            sender_id=str(author_id),
            sender_name=str(author_name or ""),
            text=str(content or ""),
            channel_id=str(channel_id or ""),
            self_bot_id=str(self_bot_id or ""),
            message_id=str(message_id or ""),
            now=now,
        )
        if res.get("should_reply") and res.get("reply"):
            return {
                "action": "bot_reply",
                "reply": res["reply"],
                "lang": res.get("lang", bot_bus.config.native_lang),
                "reason": res.get("reason", "ok"),
                "turn": res.get("turn", 0),
                "dialog_closed": bool(res.get("dialog_closed", False)),
            }
        return {
            "action": "ignore",
            "reason": res.get("reason", "bot_ignored"),
            "cooldown_remaining": res.get("cooldown_remaining", 0.0),
        }

    eff_triggers = tuple(triggers) if triggers is not None else bot_bus.config.triggers
    gmod_cmd = parse_gmod_command(
        content,
        self_bot_id=bot_bus.config.bot_name,
        self_triggers=eff_triggers,
        is_mentioned=is_mentioned,
        is_dm=is_dm,
        self_discord_id=str(self_bot_id or ""),
    )
    if gmod_cmd["is_gmod"]:
        if not gmod_cmd["targeted"]:
            return {
                "action": "ignore",
                "reason": str(gmod_cmd["reason"]),
                "gmod_cmd": gmod_cmd,
            }
        return {
            "action": "human_reply",
            "text": str(gmod_cmd["canonical"]),
            "reason": "gmod_command",
            "gmod_cmd": gmod_cmd,
        }

    if not should_respond_to_human(
        content,
        is_dm=is_dm,
        is_mentioned=is_mentioned,
        bot_id=str(self_bot_id or ""),
        triggers=eff_triggers,
        command_prefix="!",
    ):
        return {"action": "ignore", "reason": "no_trigger_or_mention"}

    clean_text = strip_human_trigger(content, bot_id=str(self_bot_id or ""), triggers=eff_triggers)
    if not clean_text and not has_attachments:
        return {"action": "ignore", "reason": "empty_after_strip"}
    return {"action": "human_reply", "text": clean_text, "reason": "ok"}


def chunks(text: str, size: int = MAX_LEN):
    while text:
        yield text[:size]
        text = text[size:]


def main() -> None:
    import discord  # local import so JDiscordCore can be tested without discord.py installed

    load_env()
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        raise SystemExit("Missing DISCORD_TOKEN: create a j.env file next to this script.")
    embedded = os.environ.get("J_DISCORD_EMBEDDED", "0").strip().lower() in ("1", "true", "yes", "on", "да")
    j_port_raw = (os.environ.get("J_PORT") or "8765").strip()
    j_port = j_port_raw if j_port_raw.isdigit() else "8765"
    core_url = os.environ.get("J_CORE_URL") or os.environ.get("J_VOICE_BRIDGE") or f"http://127.0.0.1:{j_port}"
    # Background study is handled by Core; in embedded mode the Discord bot runs it directly
    study_minutes = float(os.environ.get("J_STUDY_MINUTES", "30") or 0) if embedded else 0.0

    active_persona = load_persona_profile()
    bot_bus = BotToBotBus(persona=active_persona)
    bot_label = bot_bus.config.bot_name

    intents = discord.Intents.default()
    intents.message_content = True  # enable in Discord Developer Portal -> Bot -> Message Content Intent
    core = JDiscordCore(brain=JBrain(dialogue_persona=active_persona)) if embedded else None

    async def study_loop():
        """Background self-learning loop: every J_STUDY_MINUTES minutes, J studies the next queued topic."""
        await client.wait_until_ready()
        while not client.is_closed():
            await asyncio.sleep(study_minutes * 60)
            try:
                stats = await asyncio.to_thread(core.run_background_study)
                if stats:
                    if "topics" in stats:
                        print(f"[self-learn] topics {', '.join(stats['topics'])}: "
                              f"added {stats['added']}, approved {stats['approved']}, "
                              f"pending review {stats['pending']}")
                    else:
                        print(f"[study] '{stats['topic']}': found {stats['found']}, "
                              f"pending {stats['added']}, filtered out {stats['skipped']}")
            except Exception:
                import traceback
                traceback.print_exc()

    async def bot_banter_loop():
        """Periodically initiate short bot-to-bot banter in BOT_CHAT_CHANNEL_ID under strict cooldowns."""
        await client.wait_until_ready()
        if not bot_bus.config.channel_id or not bot_bus.config.allowed_ids:
            return
        wait_sec = max(60.0, bot_bus.config.cooldown_sec)
        while not client.is_closed():
            await asyncio.sleep(wait_sec)
            try:
                ch_obj = client.get_channel(int(bot_bus.config.channel_id))
                if ch_obj is None:
                    continue
                self_id = str(client.user.id)
                res = bot_bus.initiate_dialog(
                    from_id=self_id,
                    from_bot=bot_label,
                    to_bot="default",
                    channel_id=bot_bus.config.channel_id,
                )
                if res.get("ok") and res.get("text"):
                    await ch_obj.send(res["text"])
            except Exception:
                import traceback
                traceback.print_exc()

    class JClient(discord.Client):
        async def setup_hook(self):
            if study_minutes > 0:
                self.loop.create_task(study_loop())
            if bot_bus.config.channel_id and bot_bus.config.allowed_ids:
                self.loop.create_task(bot_banter_loop())

    client = JClient(intents=intents)

    @client.event
    async def on_ready():
        self_id = str(client.user.id)
        bot_bus.register_bot(
            bot_id=self_id,
            bot_name=bot_label,
            persona_module=bot_bus.config.persona_module or f"persona_{bot_label.lower()}",
            triggers=list(bot_bus.config.triggers),
        )
        print(f"{bot_label} is online as {client.user}")
        print(
            f"Guild channel triggers: {', '.join(bot_bus.config.triggers)} · @mention · '!' commands. "
            f"Direct messages (DMs) work directly."
        )
        print(
            f"Bot-to-Bot Bus: channel={bot_bus.config.channel_id or 'off'} · "
            f"limit={bot_bus.config.max_turns} turns · cooldown={bot_bus.config.cooldown_sec:.0f}s · "
            f"whitelist={len(bot_bus.config.allowed_ids)}"
        )
        if core is None:
            print(f"Mode: Core thin client ({core_url}).")
            await asyncio.to_thread(
                bus_register,
                core_url,
                self_id,
                bot_label,
                bot_bus.config.persona_module or f"persona_{bot_label.lower()}",
                list(bot_bus.config.triggers),
            )
            try:
                import urllib.request
                with urllib.request.urlopen(core_url.rstrip("/") + "/health", timeout=3) as resp:
                    print("Core health response:", json.loads(resp.read().decode("utf-8")))
            except Exception as exc:
                print(f"WARNING: J Core is currently unreachable ({exc}). Start it with: python j_launcher.py start core")
        else:
            print("Mode: embedded brain (J_DISCORD_EMBEDDED=1), memory is separate from Core.")
            info = core.me.startup_info
            print("Self-model: " + ("first start." if info["first"] else
                  f"start #{core.me.data['starts']}" + (", code updated" if info["code_changed"] else "") +
                  (", rules changed" if info["rules_changed"] else "") + "."))
            if core.policy.error:
                print("WARNING (policy):", core.policy.error)
            if not core.owners:
                print("WARNING: J_OWNERS / OWNER_DISCORD_ID is not set — !study/!review/!approve/!reject commands are disabled for everyone.")
            if study_minutes > 0:
                print(f"Background study: every {study_minutes:g} min. (set J_STUDY_MINUTES=0 to disable)")
        try:
            url = discord.utils.oauth_url(
                client.user.id,
                permissions=discord.Permissions(view_channel=True, send_messages=True, read_message_history=True),
                scopes=["bot"],
            )
            print("Server invite URL:", url)
        except Exception:
            pass

    @client.event
    async def on_message(msg: "discord.Message"):
        self_id = str(client.user.id)
        decision = evaluate_discord_message(
            content=msg.content or "",
            author_id=str(msg.author.id),
            author_name=msg.author.display_name,
            author_is_bot=bool(msg.author.bot or getattr(msg, "webhook_id", None)),
            channel_id=str(getattr(msg.channel, "id", "")),
            is_dm=(msg.guild is None),
            is_mentioned=(client.user in msg.mentions),
            self_bot_id=self_id,
            bot_bus=bot_bus,
            has_attachments=bool(msg.attachments),
            message_id=str(getattr(msg, "id", "") or ""),
        )
        if decision["action"] == "ignore":
            return
        if decision["action"] == "bot_reply":
            reply = decision["reply"]
            if core is None:
                # Sync event with Core's local bus without duplicating the reply
                await asyncio.to_thread(
                    bus_send,
                    core_url,
                    from_id=str(msg.author.id),
                    from_bot=msg.author.display_name,
                    to_bot=bot_label,
                    channel_id=str(getattr(msg.channel, "id", "")),
                    text=msg.content or "",
                    auto_reply=False,
                )
            for part in chunks(reply):
                await msg.channel.send(part)
            return

        text = decision["text"]
        async with msg.channel.typing():
            try:
                media = await extract_attachments(msg.attachments) if msg.attachments else None
                # Run in a worker thread so network commands (!study now) do not block the event loop
                ch_id = str(getattr(msg.channel, "id", "") or "")
                ch_arg = ch_id if bot_bus.is_bot_channel(ch_id) else "discord"
                if core is not None:
                    reply = await asyncio.to_thread(
                        core.handle, str(msg.author.id), msg.author.display_name, text, media, ch_arg
                    )
                else:
                    reply = await asyncio.to_thread(ask_core, core_url, str(msg.author.id), msg.author.display_name, text, 60.0, media)
            except Exception:  # never swallow errors silently
                import traceback
                traceback.print_exc()
                reply = "Internal error. Check the console output for details."
        for part in chunks(reply):
            await msg.reply(part, mention_author=False)

    client.run(token)


if __name__ == "__main__":
    main()
