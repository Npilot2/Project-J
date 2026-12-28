#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Extensible handler for fatigue / extended study-or-work states and optional LLM hook
for recognizing a broad range of academic and professional topics.

Two-tier architecture:
  0. Safety and context isolation:
     - in non-game contexts (`chat`, `discord`, `console`, `voice`, etc.), `Policy` always runs
       first; blocked inputs are never forwarded to local phrases or the LLM;
     - game contexts (`l4d2`, `gmod`, `payday2`, `minecraft`) are excluded so game bridges
       (including L4D2 `ems/j/in_*.txt` / `out_*.txt`) are never delayed or disrupted.
  1. Fast local triggers (0 ms, no LLM or network):
     - `long_study_work` and `fatigue` blocks in `j_phrases.json` via `PhraseEngine`
       (phrase pool seamlessly upgradable to a 6x6x6 combinatorial builder).
  2. Pluggable LLM topic classifier:
     - classifies category (`study_topic`, `work_topic`, `long_study_work`, `fatigue`, `none`),
       `domain`, and `subject` via `LLMClient` (`J_LLM_PROVIDER` = ollama/openai/gemini)
       or a custom `classifier_fn` without hardcoding thousands of disciplines in JSON;
     - preserves language separation: user replies follow the user's language (`ru` default / `en`),
       while `internal_notes` stay in J's native language (`ko`).
"""
from __future__ import annotations

import json
import os
import re
import threading
from collections import OrderedDict
from dataclasses import asdict, dataclass
from typing import Any, Callable

from j_phrases import PhraseEngine

VALID_CATEGORIES: frozenset[str] = frozenset({
    "none",
    "fatigue",
    "long_study_work",
    "study_topic",
    "work_topic",
})

_DOMAIN_LABELS_RU: dict[str, str] = {
    "mathematics": "математике",
    "physics": "физике",
    "chemistry": "химии",
    "biology": "биологии",
    "medicine": "медицине",
    "computer_science": "информатике и разработке",
    "engineering": "инженерии",
    "economics": "экономике",
    "law": "праву",
    "history": "истории",
    "literature": "литературе",
    "linguistics": "языкам и лингвистике",
    "psychology": "психологии",
    "philosophy": "философии",
    "design": "дизайну",
    "management": "менеджменту и управлению",
    "general_study": "учёбе",
    "general_work": "работе",
}

_DOMAIN_LABELS_EN: dict[str, str] = {
    "mathematics": "mathematics",
    "physics": "physics",
    "chemistry": "chemistry",
    "biology": "biology",
    "medicine": "medicine",
    "computer_science": "computer science",
    "engineering": "engineering",
    "economics": "economics",
    "law": "law",
    "history": "history",
    "literature": "literature",
    "linguistics": "linguistics",
    "psychology": "psychology",
    "philosophy": "philosophy",
    "design": "design",
    "management": "management",
    "general_study": "studies",
    "general_work": "work",
}

# Lightweight local pre-filter: drops short casual chatter without listing thousands of subjects,
# forwarding only messages with structural study, work, or academic markers to the LLM classifier.
_R_STUDY_WORK_CANDIDATE = re.compile(
    r"(?:"
    r"\b(?:учу\w*|изуча\w*|разбира\w*|повторя\w*|конспект\w*|лекци\w*|семинар\w*|коллоквиум\w*|"
    r"экзамен\w*|зач[её]т\w*|сесси\w*|диплом\w*|курсов\w*|курсач\w*|реферат\w*|эссе|лаб\w*|домашк\w*|дз|"
    r"учебник\w*|предмет\w*|дисциплин\w*|факультет\w*|универ\w*|вуз\w*|школ\w*|колледж\w*|кафедр\w*|"
    r"теорем\w*|уравнени\w*|интеграл\w*|производн\w*|матриц\w*|вектор\w*|алгоритм\w*|формул\w*|реакци\w*|"
    r"термодинамик\w*|квантов\w*|органическ\w*|нейробиолог\w*|микроэкономик\w*|макроэкономик\w*|тополог\w*|"
    r"матан\w*|физик\w*|хими\w*|биолог\w*|анатоми\w*|истори\w*|философ\w*|праву|право|кодекс\w*|лингвистик\w*|"
    r"работ\w*|проект\w*|таск\w*|спринт\w*|презентац\w*|отч[её]т\w*|созвон\w*|архитектур\w*|код\w*|сервер\w*|"
    r"исследовани\w*|стать[юяи]|задач\w*|практик\w*|стажировк\w*|переработк\w*|усталост\w*|выдох\w*)\b"
    r"|\b(?:study(?:ing)?|learn(?:ing)?|coursework|homework|lecture|seminar|exam|midterm|finals?|thesis|"
    r"dissertation|essay|assignment|lab|syllabus|textbook|university|college|subject|research|paper|"
    r"theorem|equation|integral|derivative|algorithm|formula|reaction|physics|chemistry|biology|math(?:ematics)?|"
    r"economics|history|philosophy|linguistics|engineering|working\s+on|work\s+project|sprint|presentation|"
    r"report|architecture|overtime|fatigue|exhausted|drained)\b"
    r")",
    re.I | re.UNICODE,
)

_R_JSON_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.I | re.S)


def study_llm_enabled() -> bool:
    """Read `J_STUDY_LLM` env toggle (defaults to True when an LLM provider is configured)."""
    raw = os.environ.get("J_STUDY_LLM")
    if raw is None or str(raw).strip() == "":
        return True
    return str(raw).strip().lower() not in ("0", "false", "no", "off", "нет")


def looks_like_study_or_work_candidate(text: str) -> bool:
    """Fast pre-filter before LLM study/work classification to avoid calling the LLM on noise."""
    t = (text or "").strip()
    if len(t) < 6:
        return False
    return bool(_R_STUDY_WORK_CANDIDATE.search(t))


def _norm_key(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower().replace("ё", "е"))


def _clean_text(val: Any, max_len: int = 160) -> str:
    s = re.sub(r"\s+", " ", str(val or "")).strip()
    return s[:max_len]


def _clamp_conf(val: Any, default: float = 0.0) -> float:
    try:
        x = float(val)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, x))


def build_topic_classifier_prompt(lang: str = "ru") -> str:
    """Build system prompt for the LLM hook (instructs strict JSON with category, domain, subject, and reply)."""
    eff_lang = (lang or "ru").strip().lower()
    if eff_lang == "en":
        lang_rule = "Write `reply` strictly in English."
    elif eff_lang == "ko":
        lang_rule = "Write `reply` strictly in Korean."
    else:
        lang_rule = "Пиши поле `reply` строго на русском языке."
    return (
        "You are Serial Designation J (corporate, sharp, structured, practical AI assistant from JCJenson). "
        "Classify whether the user's message is about an academic/study subject, a work/professional topic, "
        "an extended study/work marathon, fatigue, or unrelated.\n"
        "Respond with ONLY a single valid JSON object (no markdown commentary) with keys:\n"
        '{"category": "study_topic|work_topic|long_study_work|fatigue|none", '
        '"domain": "short snake_case field like physics, chemistry, mathematics, law, economics, computer_science, general_study, general_work, or empty", '
        '"subject": "concise extracted topic in the user language (or empty)", '
        '"confidence": 0.0 to 1.0, '
        '"reply": "1-3 concise sentences in J character (helpful, structured, zero quote-echo; empty if category is none)"}\n'
        f"{lang_rule} Never provide illegal, dangerous, or self-harm instructions."
    )


def parse_llm_classification(raw: Any) -> dict[str, Any] | None:
    """Safely parse a JSON response from an LLM or dict returned by a custom classifier."""
    data: dict[str, Any] | None = None
    if isinstance(raw, dict):
        data = raw
    elif isinstance(raw, str):
        txt = raw.strip()
        if not txt:
            return None
        m = _R_JSON_FENCE.search(txt)
        cand = m.group(1) if m else txt
        if not cand.startswith("{"):
            i = cand.find("{")
            j = cand.rfind("}")
            if i != -1 and j > i:
                cand = cand[i : j + 1]
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, dict):
                data = parsed
        except ValueError:
            return None
    if not isinstance(data, dict):
        return None

    cat = str(data.get("category") or "none").strip().lower()
    if cat not in VALID_CATEGORIES:
        return None
    domain = re.sub(r"[^a-z0-9_]+", "_", str(data.get("domain") or "").strip().lower()).strip("_")[:48]
    subject = _clean_text(data.get("subject"), 120)
    conf = _clamp_conf(data.get("confidence"), default=0.8 if cat != "none" else 0.0)
    reply = _clean_text(data.get("reply"), 600)
    return {
        "category": cat,
        "domain": domain,
        "subject": subject,
        "confidence": conf,
        "reply": reply,
    }


@dataclass
class TopicClassification:
    matched: bool = False
    category: str = "none"
    domain: str = ""
    subject: str = ""
    confidence: float = 0.0
    source: str = "none"
    lang: str = "ru"
    reply: str = ""
    internal_note: str = ""
    internal_note_lang: str = "ko"
    block: str = ""
    combinatorial: bool = False
    combinations: int = 0
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class StudyWorkTopicHandler:
    """Hybrid handler: fast local triggers (`fatigue`, `long_study_work`) plus an LLM hook for broad topics."""

    is_study_work_candidate = staticmethod(looks_like_study_or_work_candidate)

    def __init__(
        self,
        phrases: PhraseEngine | None = None,
        *,
        llm=None,
        classifier_fn: Callable[..., Any] | None = None,
        min_confidence: float = 0.55,
        cache_size: int = 128,
    ) -> None:
        self.phrases: PhraseEngine = phrases if phrases is not None else PhraseEngine()
        self._llm = llm
        self._classifier_fn = classifier_fn
        self.min_confidence: float = max(0.0, min(1.0, float(min_confidence)))
        self._cache_size: int = max(8, int(cache_size))
        self._cache: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
        self._lock = threading.RLock()

    def set_llm_client(self, llm) -> None:
        with self._lock:
            self._llm = llm

    def set_llm_classifier(self, fn: Callable[..., Any] | None) -> None:
        """Attach a custom topic classifier: fn(text, lang, context, profile) -> dict | str."""
        with self._lock:
            self._classifier_fn = fn

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    def llm_available(self, *, llm=None) -> bool:
        if not study_llm_enabled():
            return False
        if callable(self._classifier_fn):
            return True
        client = llm if llm is not None else self._llm
        if client is None:
            return False
        enabled_fn = getattr(client, "enabled", None)
        if callable(enabled_fn):
            try:
                return bool(enabled_fn())
            except Exception:
                return False
        return callable(getattr(client, "generate", None))

    def _policy_allows(self, text: str, *, policy_decision: str = "allow", policy=None) -> bool:
        if policy_decision != "allow":
            return False
        if policy is not None and text:
            try:
                if policy.assess(text).get("decision") != "allow":
                    return False
            except Exception:
                return False
        return True

    def _fallback_topic_reply(
        self,
        *,
        category: str,
        domain: str,
        subject: str,
        lang: str,
        user: str = "",
    ) -> str:
        eff_lang = (lang or "ru").strip().lower()
        clean_user = (user or "").strip()
        addr = (
            f", {clean_user}"
            if clean_user and clean_user.lower() not in ("host", "player", "игрок", "?", "x", "user", "guest", "гость", "console")
            else ""
        )
        if eff_lang == "en":
            dom_lbl = _DOMAIN_LABELS_EN.get(domain, domain.replace("_", " ")) if domain else ""
            focus = subject or dom_lbl or ("your study material" if category == "study_topic" else "your current task")
            if category == "work_topic":
                return (
                    f"Work topic logged{addr}: {focus}. "
                    "Break it into one concrete deliverable first, and tell me which step needs structure or review."
                )
            return (
                f"Academic topic logged{addr}: {focus}. "
                "Tell me which concept or problem you're stuck on and we'll break it down step by step."
            )
        dom_lbl = _DOMAIN_LABELS_RU.get(domain, domain.replace("_", " ")) if domain else ""
        if subject and dom_lbl and dom_lbl.lower() not in subject.lower():
            focus = f"{subject} ({dom_lbl})"
        else:
            focus = subject or dom_lbl or ("учебную задачу" if category == "study_topic" else "рабочую задачу")
        if category == "work_topic":
            return (
                f"Рабочая тема зафиксирована{addr}: {focus}. "
                "Давай отделим главный шаг от второстепенного — напиши, где именно сейчас затык, и разберём без воды."
            )
        return (
            f"Учебная тема зафиксирована{addr}: {focus}. "
            "Сформулируй конкретный вопрос или место, где застрял — разложим по шагам, без лишней паники."
        )

    def _record_mind_note(self, mind, note: str, *, kind: str, lang: str = "ko") -> None:
        if mind is None or not note:
            return
        add_fn = getattr(mind, "add_internal_note", None)
        if callable(add_fn):
            try:
                add_fn(note, kind=kind, lang=lang or "ko")
            except Exception:
                pass

    def handle_local(
        self,
        text: str,
        *,
        context: str = "chat",
        lang: str = "",
        user: str = "",
        now: float | None = None,
        policy_decision: str = "allow",
        policy=None,
        mind=None,
    ) -> dict[str, Any] | None:
        """Tier 1: fast local triggers for core states (`long_study_work` and `fatigue`) without calling an LLM."""
        ctx = self.phrases.normalize_context(context)
        if self.phrases.is_game_context(ctx):
            return None
        if not self._policy_allows(text, policy_decision=policy_decision, policy=policy):
            return None

        hit = self.phrases.match_wellbeing_or_study(
            text,
            context=ctx,
            lang=lang,
            user=user,
            now=now,
            policy_decision=policy_decision,
            policy=policy,
        )
        if not hit or not hit.get("reply"):
            return None
        block = str(hit.get("block") or "fatigue")
        note = str(hit.get("internal_note") or "")
        note_lang = str(hit.get("internal_note_lang") or self.phrases.resolve_language("internal_note"))
        self._record_mind_note(mind, note, kind=block, lang=note_lang)
        res = TopicClassification(
            matched=True,
            category=block,
            domain="general_study" if block == "long_study_work" else "wellbeing",
            subject=str(hit.get("matched") or ""),
            confidence=1.0,
            source="local_fast",
            lang=str(hit.get("lang") or self.phrases.resolve_language("user", user_lang=lang)),
            reply=str(hit["reply"]),
            internal_note=note,
            internal_note_lang=note_lang,
            block=block,
            combinatorial=bool(hit.get("combinatorial", False)),
            combinations=int(hit.get("combinations", 0) or 0),
            reason="ok",
        )
        return res.to_dict()

    def classify_with_llm(
        self,
        text: str,
        *,
        profile: dict[str, Any] | None = None,
        context: str = "chat",
        lang: str = "",
        user: str = "",
        history: list[tuple[str, str]] | None = None,
        llm=None,
        policy_decision: str = "allow",
        policy=None,
        force_llm: bool = False,
    ) -> TopicClassification | None:
        """Tier 2: LLM hook for classifying broad academic and professional topics."""
        ctx = self.phrases.normalize_context(context)
        if self.phrases.is_game_context(ctx):
            return None
        if not self._policy_allows(text, policy_decision=policy_decision, policy=policy):
            return None
        if not self.llm_available(llm=llm):
            return None
        if not force_llm and not looks_like_study_or_work_candidate(text):
            return None

        eff_lang = self.phrases.resolve_language("user", user_lang=lang or (profile or {}).get("lang") or "")
        cache_key = (eff_lang, _norm_key(text))
        parsed: dict[str, Any] | None = None
        source = "llm"

        with self._lock:
            cached = self._cache.get(cache_key)
            if cached is not None:
                self._cache.move_to_end(cache_key)
                parsed = dict(cached["parsed"])
                source = cached["source"]

        if parsed is None:
            raw_out: Any = None
            if callable(self._classifier_fn):
                source = "llm_custom"
                try:
                    raw_out = self._classifier_fn(text, eff_lang, ctx, profile or {})
                except TypeError:
                    try:
                        raw_out = self._classifier_fn(text)
                    except Exception:
                        raw_out = None
                except Exception:
                    raw_out = None
            else:
                client = llm if llm is not None else self._llm
                gen_fn = getattr(client, "generate", None)
                if callable(gen_fn):
                    prof = dict(profile or {})
                    prof.setdefault("lang", eff_lang)
                    if user and not prof.get("name"):
                        prof["name"] = user
                    try:
                        raw_out = gen_fn(
                            prof,
                            text,
                            system_prompt=build_topic_classifier_prompt(eff_lang),
                            history=history,
                        )
                    except Exception:
                        raw_out = None
            parsed = parse_llm_classification(raw_out)
            if parsed is not None:
                with self._lock:
                    self._cache[cache_key] = {"parsed": dict(parsed), "source": source}
                    self._cache.move_to_end(cache_key)
                    while len(self._cache) > self._cache_size:
                        self._cache.popitem(last=False)

        if not parsed:
            return None
        cat = parsed["category"]
        conf = float(parsed["confidence"])
        if cat == "none" or conf < self.min_confidence:
            return None

        domain = parsed["domain"]
        subject = parsed["subject"]
        reply = parsed["reply"]
        block = ""
        combinatorial = False
        combinations = 0

        # Extra safeguard: verify the LLM reply also complies with safety policy
        if reply and policy is not None:
            try:
                if policy.assess(reply).get("decision") != "allow":
                    reply = ""
            except Exception:
                reply = ""

        if cat in ("fatigue", "long_study_work"):
            block = cat
            if not reply:
                composed = self.phrases.compose_state_block(
                    cat,
                    context=ctx,
                    lang=eff_lang,
                    user=user or (profile or {}).get("name") or "",
                    subject=subject,
                    domain=domain,
                )
                if composed:
                    reply = str(composed["reply"])
                    combinatorial = bool(composed.get("combinatorial", False))
                    combinations = int(composed.get("combinations", 0) or 0)
        if not reply:
            reply = self._fallback_topic_reply(
                category=cat,
                domain=domain,
                subject=subject,
                lang=eff_lang,
                user=user or (profile or {}).get("name") or "",
            )

        note_type = "fatigue_note" if cat == "fatigue" else "study_work_note"
        note_hit = self.phrases.pick_internal_note(
            note_type,
            data={"subject": subject or cat, "domain": domain or cat},
            user=user or (profile or {}).get("name") or "",
            record=True,
        )
        return TopicClassification(
            matched=True,
            category=cat,
            domain=domain,
            subject=subject,
            confidence=conf,
            source=source,
            lang=eff_lang,
            reply=reply,
            internal_note=note_hit["note"] if note_hit else "",
            internal_note_lang=note_hit["lang"] if note_hit else self.phrases.resolve_language("internal_note"),
            block=block,
            combinatorial=combinatorial,
            combinations=combinations,
            reason="ok",
        )

    def handle(
        self,
        text: str,
        *,
        profile: dict[str, Any] | None = None,
        context: str = "chat",
        lang: str = "",
        user: str = "",
        history: list[tuple[str, str]] | None = None,
        llm=None,
        now: float | None = None,
        policy_decision: str = "allow",
        policy=None,
        mind=None,
        allow_local: bool = True,
        allow_llm: bool = True,
        force_llm: bool = False,
    ) -> dict[str, Any] | None:
        """Check fast local state triggers first, then fall back to the LLM hook for broad study/work topics."""
        if not text or not isinstance(text, str):
            return None
        ctx = self.phrases.normalize_context(context)
        if self.phrases.is_game_context(ctx):
            return None
        if not self._policy_allows(text, policy_decision=policy_decision, policy=policy):
            return None

        if allow_local:
            local_hit = self.handle_local(
                text,
                context=ctx,
                lang=lang or (profile or {}).get("lang") or "",
                user=user or (profile or {}).get("name") or "",
                now=now,
                policy_decision=policy_decision,
                policy=policy,
                mind=mind,
            )
            if local_hit:
                return local_hit

        if allow_llm:
            llm_hit = self.classify_with_llm(
                text,
                profile=profile,
                context=ctx,
                lang=lang or (profile or {}).get("lang") or "",
                user=user or (profile or {}).get("name") or "",
                history=history,
                llm=llm,
                policy_decision=policy_decision,
                policy=policy,
                force_llm=force_llm,
            )
            if llm_hit and llm_hit.matched:
                self._record_mind_note(
                    mind,
                    llm_hit.internal_note,
                    kind=llm_hit.category,
                    lang=llm_hit.internal_note_lang,
                )
                return llm_hit.to_dict()
        return None

    def status(self, *, llm=None) -> dict[str, Any]:
        pst = self.phrases.status()
        client = llm if llm is not None else self._llm
        prov_fn = getattr(client, "provider", None)
        provider = prov_fn() if callable(prov_fn) else ("custom" if callable(self._classifier_fn) else "off")
        with self._lock:
            cache_len = len(self._cache)
        return {
            "study_llm_env_enabled": study_llm_enabled(),
            "llm_available": self.llm_available(llm=llm),
            "custom_classifier_attached": callable(self._classifier_fn),
            "llm_provider": provider,
            "min_confidence": self.min_confidence,
            "cache_entries": cache_len,
            "fatigue_mode": pst.get("fatigue_mode", "phrases"),
            "fatigue_combinations": pst.get("fatigue_combinations", 0),
            "long_study_work_mode": pst.get("long_study_work_mode", "phrases"),
            "long_study_work_combinations": pst.get("long_study_work_combinations", 0),
        }
