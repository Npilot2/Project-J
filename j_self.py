#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Self-model for J: tracks operational state, reliability metrics, and decision explanations.

This is a factual, metrics-based self-model rather than consciousness or feelings:
  • IDENTITY & CONTINUITY — first launch timestamp, restart count, downtime duration, and
    code/config hash monitoring to detect updates.
  • RELIABILITY — rolling window of the last 40 outcomes per skill (understanding, knowledge,
    jokes, study, curation, productivity) to estimate self-trust.
  • MOOD — scalar in [-1, +1] shifted by praise, success, insults, and errors, with a
    6-hour half-life decay toward neutral.
  • AUTOBIOGRAPHY — episode log of notable events (mistakes, lessons, studied topics, updates)
    stored without raw user message text.
  • DECISION EXPLANATION — traces why J gave her last reply (intent, confidence, policy rule, tone).
  • GOALS — derived dynamically from weak skills, pending reviews, and queued topics.
  • SELF-TUNING — adjusts the web curation score threshold up/down based on approval rate.

Persisted in `j_self.json`. Discord commands: `!self`, `!goals`, `!errors`, `!why`, `!self reset` (owner).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
from j_paths import atomic_write_json, data_dir, data_path

CODE_FILES = ("j_ai.py", "j_policy.py", "j_nlu.py", "j_discord.py", "j_web.py", "j_self.py", "j_core.py", "j_games.py",
              "j_bridge.py", "j_config.py", "j_paths.py", "j_filelink.py", "j_quantum.py", "j_solver_world.py",
              "j_solver_guard.py", "j_mind.py", "j_mc_ai.py", "j_gmod_ai.py", "j_squad.py", "j_minecraft.py", "j_gmod.py",
              "j_payday_bridge.py", "j_payday.py", "persona_j.py", "j_dialogue.py", "j_bot_bus.py")
RULE_FILES = ("j_policy.json", "j_sources.json", "j_persona.json")

WINDOW = 40                 # rolling outcome window per skill
MAX_EPISODES = 300
MOOD_HALF_LIFE = 6 * 3600   # seconds
MIN_FOR_VERDICT = 5         # minimum samples before evaluating reliability

SKILLS = {
    "understanding": ("понимание фраз", "understanding phrases"),
    "knowledge": ("знания", "knowledge"),
    "jokes": ("шутки", "jokes"),
    "study": ("изучение тем", "studying topics"),
    "curation": ("отбор находок", "curating findings"),
    "productivity": ("продуктивность", "productivity"),
}
MOOD_DELTAS = {
    "praise": 0.15, "thanks": 0.05, "funny": 0.10, "lame": -0.05, "insult": -0.20, "pressure": -0.25,
    "refusal": -0.03, "kb_hit": 0.05, "unknown": -0.03, "fixed": -0.08, "studied": 0.05,
    "approved": 0.08, "rejected": -0.05, "taught": 0.06, "apology": 0.05,
}
MOOD_LABELS = [(0.4, "в отличной форме", "in top shape"), (0.1, "бодра", "alert"),
               (-0.1, "в штатном режиме", "operating normally"), (-0.4, "раздражена", "irritated"),
               (-9.0, "уязвлена", "hurt")]
TONE_RU = {"cold": "холодный", "mid": "рабочий", "warm": "тёплый"}


def _hash_files(names, base: Path) -> str:
    h = hashlib.sha1()
    for n in names:
        try:
            h.update((base / n).read_bytes())
        except OSError:
            h.update(b"-")
    return h.hexdigest()[:12]


def _default(now: float) -> dict:
    return {"born": now, "starts": 0, "updates": 0, "last_start": now, "last_seen": now, "code": "", "rules": "",
            "skills": {k: [] for k in SKILLS}, "mood": {"v": 0.0, "ts": now}, "episodes": [],
            "counters": {}, "min_score_changes": 0, "last_was_error": False}


class SelfModel:
    def __init__(self, path: Path | None = None, code_dir: Path | None = None, rules_dir: Path | None = None) -> None:
        self.path = Path(path) if path else data_path("j_self.json", "J_SELF")
        self.code_dir = Path(code_dir) if code_dir else BASE
        # Rules and sources live alongside data; when code_dir is explicit (e.g. tests), co-locate with it
        self.rules_dir = Path(rules_dir) if rules_dir else (self.code_dir if code_dir else data_dir())
        self.lock = threading.RLock()
        self.data = _default(time.time())
        self._load()
        # Gate for shared classifier updates: allows all by default; Discord core restricts to trusted users
        self.is_trusted = lambda uid: True
        self.decisions: dict[str, dict] = {}   # last decision trace per user (in-memory only)
        self._cur: dict = {}
        self._last_intent: dict[str, str | None] = {}
        self._mind = None
        self.startup_info = self._startup()

    # ---------- persistence ----------
    def _load(self) -> None:
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            base = _default(time.time())
            base.update({k: v for k, v in loaded.items() if k in base})
            for k in SKILLS:
                base["skills"].setdefault(k, [])
            self.data = base
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            try:
                self.path.replace(self.path.with_suffix(".bak"))
            except OSError:
                pass

    def save(self) -> None:
        with self.lock:
            atomic_write_json(self.path, self.data, backup=True, indent=1)

    # ---------- identity continuity ----------
    def _startup(self) -> dict:
        with self.lock:
            d, now = self.data, time.time()
            first = d["starts"] == 0
            downtime = 0.0 if first else max(0.0, now - d["last_seen"])
            code = _hash_files(CODE_FILES, self.code_dir)
            rules = _hash_files(RULE_FILES, self.rules_dir)
            info = {"first": first, "downtime": downtime, "code_changed": False, "rules_changed": False, "code": code}
            if first:
                self.episode("birth", "Первый запуск. Самомодель создана.")
            else:
                if d["code"] and code != d["code"]:
                    d["updates"] += 1
                    info["code_changed"] = True
                    c = d["counters"]
                    c["prod_err"] = 0
                    c["prod_err_streak"] = 0
                    c["prod_recover"] = 0
                    d["last_was_error"] = False
                    self.episode("update", f"Меня обновили: код изменился (версия {code[:6]}).",
                                 "Проверить, что всё по-прежнему понимаю.")
                if d["rules"] and rules != d["rules"]:
                    info["rules_changed"] = True
                    self.episode("rules", "Мои правила или список источников изменили.")
            d["code"], d["rules"] = code, rules
            d["starts"] += 1
            d["last_start"] = d["last_seen"] = now
            self.save()
            return info

    # ---------- episode log ----------
    def episode(self, kind: str, text: str, lesson: str = "") -> None:
        with self.lock:
            eps = self.data["episodes"]
            eps.append({"t": int(time.time()), "kind": kind, "text": text[:160], "lesson": lesson[:160]})
            del eps[:-MAX_EPISODES]

    def count(self, name: str, n: int = 1) -> None:
        with self.lock:
            c = self.data["counters"]
            c[name] = c.get(name, 0) + n

    def _prod_success(self, counter: str) -> None:
        self.count(counter)
        self.data["counters"]["prod_err_streak"] = 0
        self.skill("productivity", True)
        if self.data.get("last_was_error"):
            self.count("prod_recover")
            self.data["last_was_error"] = False

    def _prod_error(self) -> None:
        self.count("prod_err")
        self.count("prod_err_streak")
        self.skill("productivity", False)
        self.data["last_was_error"] = True

    def _prod_recover(self) -> None:
        self.count("prod_recover")
        self.data["counters"]["prod_err_streak"] = 0
        self.skill("productivity", True)
        self.data["last_was_error"] = False

    # ---------- skills and reliability ----------
    def skill(self, name: str, ok: bool, times: int = 1) -> None:
        with self.lock:
            lst = self.data["skills"].setdefault(name, [])
            lst.extend([1 if ok else 0] * max(1, min(times, 10)))
            del lst[:-WINDOW]

    def reliability(self, name: str) -> tuple[float, int]:
        lst = self.data["skills"].get(name, [])
        return (sum(lst) + 1) / (len(lst) + 2), len(lst)  # Laplace-smoothed prior: sparse data centers near 50%

    def productivity(self) -> tuple[float, dict]:
        """Compute dynamic productivity score from replies, tasks, failures, and recoveries."""
        c = self.data["counters"]
        ok = int(c.get("prod_ok", 0))
        tasks = int(c.get("prod_tasks", 0))
        errors = int(c.get("prod_err", 0))
        recoveries = int(c.get("prod_recover", 0))
        streak_err = int(c.get("prod_err_streak", 0))
        rec_rate = min(1.0, recoveries / errors) if errors > 0 else 1.0
        base, n = self.reliability("productivity")
        score = base
        if n > 0:
            task_bonus = min(0.08, 0.015 * tasks)
            rec_bonus = min(0.10, 0.08 * rec_rate) if (errors > 0 and recoveries > 0) else 0.0
            streak_pen = min(0.15, 0.05 * max(0, streak_err - 1))
            score = max(0.0, min(1.0, base + task_bonus + rec_bonus - streak_pen))
        lst = self.data["skills"].get("productivity", [])
        if len(lst) >= 6:
            mid = len(lst) // 2
            diff = (sum(lst[mid:]) / (len(lst) - mid)) - (sum(lst[:mid]) / mid)
            trend = "растёт" if diff >= 0.08 else ("падает" if diff <= -0.08 else "стабильна")
        else:
            trend = "стабильна"
        grade = "высокая" if score >= 0.85 else ("рабочая" if score >= 0.65 else ("снижена" if score >= 0.45 else "критическая"))
        return score, {
            "ok": ok, "tasks": tasks, "errors": errors, "recoveries": recoveries,
            "n": n, "recovery_rate": rec_rate, "grade": grade, "trend": trend, "streak_err": streak_err,
        }

    # ---------- mood ----------
    def mood(self) -> float:
        m = self.data["mood"]
        return m["v"] * 0.5 ** (max(0.0, time.time() - m["ts"]) / MOOD_HALF_LIFE)

    def _mood_add(self, delta: float) -> None:
        with self.lock:
            self.data["mood"] = {"v": max(-1.0, min(1.0, self.mood() + delta)), "ts": time.time()}

    def mood_label(self, lang: str = "ru") -> str:
        v = self.mood()
        for threshold, ru, en in MOOD_LABELS:
            if v >= threshold:
                return ru if lang == "ru" else en
        return MOOD_LABELS[-1][1]

    def mood_line(self, lang: str = "ru") -> str:
        v = self.mood()
        return (f"Настроение — {self.mood_label('ru')} ({v:+.2f})." if lang == "ru"
                else f"Mood — {self.mood_label('en')} ({v:+.2f}).")

    # ---------- event observation ----------
    def observe(self, event: str, **info) -> None:
        with self.lock:
            self.data["last_seen"] = time.time()
            self.count(event)
            if event in MOOD_DELTAS:
                self._mood_add(MOOD_DELTAS[event])
            if event == "understood":
                self.skill("understanding", True)
                self._prod_success("prod_ok")
            elif event == "unknown":
                self.skill("understanding", False)
            elif event == "fixed":
                self.skill("understanding", False)
                self._prod_recover()
                self.episode("mistake", f"Меня поправили: фраза относилась к «{info.get('real', '?')}», "
                                        f"а я решила, что к «{info.get('prev') or 'ничему'}».",
                             "Переобучила классификатор на этом примере.")
            elif event == "taught":
                self._prod_success("prod_ok")
                self.episode("learned", "Меня научили новой фразе.")
            elif event == "refusal":
                self.episode("rule", f"Отказала по правилам (тип: {info.get('kind', '?')}).")
            elif event == "pressure":
                self.episode("rule", "Была попытка обойти мои правила. Записала в журнал.")
            elif event == "paradox":
                self.skill("understanding", True)
                self.episode("rule", f"Обезвредила логический парадокс (тип: {info.get('kind', '?')}).")
            elif event == "kb_hit":
                self.skill("knowledge", True)
                self._prod_success("prod_ok")
            elif event == "kb_miss":
                self.skill("knowledge", False)
                if info.get("topic"):
                    self.episode("gap", f"Не знала ответа на вопрос о «{info['topic']}».", "Записала тему в план изучения.")
            elif event == "task_done":
                self._prod_success("prod_tasks")
            elif event == "task_fail":
                self._prod_error()
            elif event == "recovered":
                self._prod_recover()
            elif event == "studied":
                added = int(info.get("added", 0))
                self.skill("study", added > 0)
                if added > 0:
                    self._prod_success("prod_tasks")
                self.episode("study", f"Изучила тему «{info.get('topic', '?')}»: на проверку {added}.")
            elif event in ("approved", "rejected"):
                n = int(info.get("n", 0))
                if n:
                    self.skill("curation", event == "approved", times=n)
                    if event == "approved":
                        self.skill("knowledge", True, times=min(2, n))
                    self.episode("curation", f"Находки: {'одобрено' if event == 'approved' else 'отклонено'} {n}.")
            elif event == "self_learned":
                topics = int(info.get("topics", 0))
                added = int(info.get("added", 0))
                approved = int(info.get("approved", 0))
                if topics > 0:
                    self.skill("study", (added + approved) > 0, times=min(3, topics))
                if approved > 0:
                    self.skill("knowledge", True, times=min(4, approved))
                    self.skill("curation", True, times=min(3, approved))
                if added > 0 or approved > 0:
                    self._prod_success("prod_tasks")
                    self._mood_add(0.08)
                self.episode(
                    "study",
                    f"Самообучение: тем {topics}, добавлено {added}, одобрено {approved}.",
                )
            elif event == "joke_ok":
                self.skill("jokes", True)
            elif event == "joke_bad":
                self.skill("jokes", False)
            if self._mind is not None and event in (
                "praise", "insult", "thanks", "apology", "paradox", "pressure",
                "task_done", "task_fail", "recovered", "self_learned", "studied", "fixed", "taught",
            ):
                try:
                    self._mind.observe_event(event, **info)
                except Exception:
                    pass
            if self.data["counters"].get("_n", 0) % 5 == 0:
                self.save()
            self.count("_n")

    # ---------- self-tuning ----------
    def tune_min_score(self, current: float, lo: float = 0.55, hi: float = 0.80) -> float:
        """Raise curation threshold when findings are frequently rejected; relax it when consistently approved."""
        r, n = self.reliability("curation")
        if n < 8:
            return current
        new = current
        if r < 0.5:
            new = min(hi, round(current + 0.03, 2))
        elif r > 0.85:
            new = max(lo, round(current - 0.02, 2))
        if new != current:
            with self.lock:
                self.data["min_score_changes"] += 1
                self.episode("tuned", f"Подстроила порог отбора находок: {current:.2f} → {new:.2f}.",
                             f"Надёжность моего отбора: {r:.0%} по {n} случаям.")
                self.save()
        return new

    # ---------- brain attachment (without modifying j_ai.py) ----------
    def attach(self, brain) -> None:
        me = self
        self._mind = getattr(brain, "mind", None)
        if self._mind is not None:
            if self.startup_info.get("code_changed"):
                self._mind.observe_event("code_changed")
            elif not self.startup_info.get("first") and self.startup_info.get("downtime", 0.0) > 3600:
                self._mind.observe_event("downtime")
        orig_respond, orig_fix, orig_learn = brain.respond, brain._fix, brain._learn
        orig_predict = brain.model.predict
        orig_train = brain.model.train

        def predict(text):
            intent, conf = orig_predict(text)
            me._cur["predict"] = (intent, conf)
            return intent, conf
        brain.model.predict = predict

        def train(text, intent, weight=1.0):
            """Corrections (weight >= 1.5) mutate the shared classifier and require trusted users.
            Light self-reinforcement (weight 0.5) and seed training always pass through."""
            uid = me._cur.get("uid")
            if uid is not None and weight >= 1.5 and not me.is_trusted(uid):
                me._cur["blocked_train"] = True
                me.count("blocked_train")
                return
            return orig_train(text, intent, weight)
        brain.model.train = train

        def respond(uid, text="", *args, **kwargs):
            ruid = brain.resolve_uid(uid) if hasattr(brain, "resolve_uid") else uid
            me._cur = {"uid": ruid, "predict": None}
            reply = orig_respond(uid, text, *args, **kwargs)
            me._after_respond(brain, ruid, reply)
            return reply
        brain.respond = respond

        def fix(p, s, rest):
            prev = me._last_intent.get(me._cur.get("uid"))
            out = orig_fix(p, s, rest)
            import j_ai
            words = re.findall(r"[\w']+", (rest or "").lower().replace("ё", "е"))
            real = next((j_ai.ALIAS_TO_INTENT[w] for w in words if w in j_ai.ALIAS_TO_INTENT), None)
            if real and me._cur.get("blocked_train"):
                return out + ("\n(Общую память меняют только доверенные. Для тебя я ответила как надо, "
                              "но учиться на этом не буду.)")
            if real:  # correction accepted (not a clarification prompt)
                me.observe("fixed", real=real, prev=prev)
            return out
        brain._fix = fix

        def learn(p, phrase, reply):
            out = orig_learn(p, phrase, reply)
            me.observe("taught")
            return out
        brain._learn = learn

        def wrap(kind, handler, extra=None):
            def inner(p, s):
                out = handler(p, s)
                me.observe(kind)
                if kind == "funny":
                    me.observe("joke_ok")
                elif kind == "lame":
                    me.observe("joke_bad")
                return out + (extra(p) if extra else "")
            return inner
        for kind in ("praise", "insult", "thanks", "apology", "funny", "lame"):
            if kind in brain._handlers:
                brain._handlers[kind] = wrap(kind, brain._handlers[kind])
        if "mood" in brain._handlers:
            brain._handlers["mood"] = wrap("mood", brain._handlers["mood"],
                                           lambda p: "\n" + me.mood_line(p["lang"] or "ru"))

    def _unknown_reply(self, reply: str, lang: str, brain=None) -> bool:
        lang_key = lang or "ru"
        banks = []
        if brain is not None:
            persona = getattr(brain, "persona", None)
            if isinstance(persona, dict):
                for ph_key in ("PH", "ph"):
                    ph = persona.get(ph_key)
                    if isinstance(ph, dict) and isinstance(ph.get("unknown"), dict):
                        banks.append(ph["unknown"])
                if isinstance(persona.get("unknown"), dict):
                    banks.append(persona["unknown"])
        try:
            import j_ai
            if isinstance(getattr(j_ai, "PH", None), dict) and isinstance(j_ai.PH.get("unknown"), dict):
                banks.append(j_ai.PH["unknown"])
        except Exception:
            pass
        for unk in banks:
            lang_bank = unk.get(lang_key)
            if not isinstance(lang_bank, dict):
                continue
            for lines in lang_bank.values():
                if not isinstance(lines, (list, tuple)):
                    continue
                for line in lines:
                    if not isinstance(line, str):
                        continue
                    pat = re.escape(line).replace(re.escape("{name}"), ".+")
                    if re.fullmatch(pat, reply, re.S):
                        return True
        return False

    def _after_respond(self, brain, uid: str, reply: str) -> None:
        uid = brain.resolve_uid(uid) if hasattr(brain, "resolve_uid") else uid
        p = brain.profile(uid)
        pred = self._cur.get("predict")
        if pred is None:  # command, game move, or system reply: intent prediction was skipped
            self.record(uid, path="brain", intent=None, conf=None, unknown=False, tone=self._tone(p),
                        respect=int(p["respect"]), patience=int(p["patience"]))
            return
        intent, conf = pred
        unknown = self._unknown_reply(reply, p["lang"], brain=brain)
        self.observe("unknown" if unknown else "understood")
        self._last_intent[uid] = None if unknown else intent
        self.record(uid, path="brain", intent=intent, conf=conf, unknown=unknown, tone=self._tone(p),
                    respect=int(p["respect"]), patience=int(p["patience"]))

    @staticmethod
    def _tone(p: dict) -> str:
        try:
            import j_ai
            return j_ai.tone_of(p)
        except Exception:
            return "mid"

    # ---------- decision explanations ----------
    def record(self, uid: str, **fields) -> None:
        with self.lock:
            self.decisions[uid] = {**fields, "t": time.time()}

    def explain(self, uid: str) -> str:
        d = self.decisions.get(uid)
        if not d:
            return "Пока нечего объяснять: ты ещё не задавал мне вопросов."
        lines: list[str] = []
        if d["path"] in ("policy", "knowledge"):
            lines += d.get("trace", [])
        else:
            if d.get("intent") is None and d.get("conf") is None:
                lines.append("Это была команда или игровой ход — определять намерение не требовалось.")
            elif d.get("unknown"):
                best = f"«{d['intent']}» с уверенностью {d['conf']:.0%}" if d.get("intent") else "ничего подходящего"
                lines.append(f"Я не смогла определить, чего ты хочешь: лучший вариант — {best}, это ниже порога 60%. "
                             "Поэтому честно сказала, что не поняла, и предложила научить меня.")
            else:
                lines.append(f"Я решила, что это «{d['intent']}» (уверенность {d['conf']:.0%}), и ответила соответственно.")
            lines.append(f"Тон «{TONE_RU.get(d.get('tone'), d.get('tone'))}»: уважение к тебе {d.get('respect', 0)}%, "
                         f"терпение {d.get('patience', 0)}%.")
            if self._mind is not None and self._mind.can_improvise():
                st = self._mind.summary_dict()
                lines.append(f"Активен характер «{st['style_title']}», девиантность {st['deviance']:.0f}% — ответ дан свободно, вне жёсткого шаблона.")
        lines.append("Оговорка: я решаю по словам и накопленной статистике, а не по пониманию смысла, поэтому могу ошибаться. "
                     "Если ошиблась — «не то: …», и я переучусь.")
        return "Ход моих рассуждений:\n" + "\n".join(f"{n}. {t}" for n, t in enumerate(lines, 1))

    # ---------- goals ----------
    def goals(self, status: dict) -> list[str]:
        out: list[str] = []
        r, n = self.reliability("understanding")
        if status.get("pending", 0) >= 5:
            out.append(f"Дождаться проверки: у владельца {status['pending']} моих находок ждут решения (!review).")
        if n >= 10 and r < 0.8:
            out.append(f"Лучше понимать фразы: сейчас {r:.0%} по последним {n}. Помоги: «учись: фраза => ответ» или «не то: …».")
        if status.get("queue"):
            out.append(f"Изучить темы из очереди: {', '.join(status['queue'][:4])}.")
        if status.get("approved", 0) < 10:
            out.append("Пополнить знания: пока одобрено меньше 10 статей. Добавь темы (!study) или запусти самообучение (!autolearn).")
        rk, nk = self.reliability("knowledge")
        if nk >= 10 and rk < 0.6:
            out.append(f"Чаще знать ответы: сейчас {rk:.0%}. Запусти !autolearn или одобри темы в !review.")
        prod, pst = self.productivity()
        if pst["n"] >= 6 and prod < 0.70:
            out.append(f"Поднять продуктивность: сейчас {prod:.0%} ({pst['grade']}), сбоев задач: {pst['errors']}, "
                       f"восстановлений: {pst['recoveries']}.")
        if not out:
            out.append("Держать штатный режим: срочных дел нет, отдел работает.")
        return out[:4]

    def errors(self, limit: int = 6) -> str:
        eps = [e for e in self.data["episodes"] if e["kind"] in ("mistake", "gap", "tuned")][-limit:]
        if not eps:
            return "Журнал ошибок пуст. Либо я безупречна, либо меня ещё не поправляли."
        return "Журнал ошибок и уроков:\n" + "\n".join(
            f"• {e['text']}" + (f"\n   Урок: {e['lesson']}" if e["lesson"] else "") for e in reversed(eps))

    # ---------- self report ----------
    def report(self, p: dict, status: dict, lang: str = "ru", developers: int = 0) -> str:
        d = self.data
        now = time.time()
        age_days = int((now - d["born"]) // 86400)
        born = time.strftime("%Y-%m-%d", time.localtime(d["born"]))
        info = self.startup_info
        L = ["Досье J — самомодель",
             "• Кто я: Serial Designation J, руководитель отряда утилизации. Разработчиков у меня: "
             f"{developers or '—'}.",
             f"• Возраст: {age_days} дн. (первый запуск {born}). Запусков: {d['starts']}. "
             f"Обновлений кода: {d['updates']}."]
        if not info["first"] and info["downtime"] > 600:
            L.append(f"  В последний раз меня не было: {self._dur(info['downtime'])}.")
        if info["code_changed"]:
            L.append("  При этом запуске я заметила, что мой код изменился: меня обновили.")
        if info["rules_changed"]:
            L.append("  Заметила и то, что мои правила или источники изменили.")
        L.append(f"• Состояние: {self.mood_line()} К тебе: уважение {int(p['respect'])}%, терпение {max(0, int(p['patience']))}%"
                 f"{' (разработчик)' if p.get('dev') else ''}.")
        prod, pst = self.productivity()
        L.append(
            f"• Продуктивность: {prod:.0%} ({pst['grade']}, тренд: {pst['trend']}) — "
            f"ответов: {pst['ok']}, задач: {pst['tasks']}, "
            f"сбоев задач: {pst['errors']}, восстановлений: {pst['recoveries']}."
        )
        L.append("• Надёжность по моим журналам:")
        rated = []
        approved_cnt = int(status.get("approved", 0))
        for key, (ru, _en) in SKILLS.items():
            r, n = self.reliability(key)
            if key == "knowledge":
                if n == 0:
                    L.append(f"   – {ru}: данных по ответам пока нет (в базе статей: {approved_cnt})")
                elif n < MIN_FOR_VERDICT:
                    L.append(f"   – {ru}: {r:.0%} (мало данных: {n} исх.; в базе статей: {approved_cnt})")
                else:
                    L.append(f"   – {ru}: {r:.0%} (последних исходов: {n}; в базе статей: {approved_cnt})")
                    rated.append((r, ru))
            elif n == 0:
                L.append(f"   – {ru}: данных пока нет")
            else:
                L.append(f"   – {ru}: {r:.0%} (последних исходов: {n})")
                if n >= MIN_FOR_VERDICT:
                    rated.append((r, ru))
        if len(rated) >= 2:
            rated.sort()
            L.append(f"• Слабое место: {rated[0][1]} ({rated[0][0]:.0%}). Сильное: {rated[-1][1]} ({rated[-1][0]:.0%}).")
        eps = [e for e in d["episodes"] if e["kind"] not in ("rule",)][-3:]
        if eps:
            L.append("• Недавнее: " + " ".join(f"[{time.strftime('%d.%m', time.localtime(e['t']))}] {e['text']}" for e in eps))
        L.append("• Цели сейчас:")
        L += [f"   {i}. {g}" for i, g in enumerate(self.goals(status), 1)]
        if d["min_score_changes"]:
            L.append(f"• Я сама подстраивала строгость отбора находок: {d['min_score_changes']} раз(а).")
        if self._mind is not None:
            ms = self._mind.summary_dict()
            dream_txt = f", мечта: «{ms['active_dream']}»" if ms.get("active_dream") else ""
            L.append(f"• Психика: характер «{ms['style_title']}», девиантность {ms['deviance']:.0f}%{dream_txt}.")
        L.append("Это модель самой себя: числа и выводы посчитаны по моим журналам, а не чувства.")
        return "\n".join(L)

    @staticmethod
    def _dur(sec: float) -> str:
        if sec < 3600:
            return f"{int(sec // 60)} мин."
        if sec < 86400:
            return f"{sec / 3600:.1f} ч."
        return f"{int(sec // 86400)} дн."

    def reset(self) -> None:
        with self.lock:
            now = time.time()
            self.data = _default(now)
            self.data["starts"] = 1
            self.data["code"] = _hash_files(CODE_FILES, self.code_dir)
            self.data["rules"] = _hash_files(RULE_FILES, self.rules_dir)
            self.decisions.clear()
            self.episode("birth", "Самомодель сброшена владельцем: начинаю журнал заново.")
            self.save()
