#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
J — AI companion styled after Serial Designation J (Murder Drones).

Persona: JCJenson disposal squad leader, workaholic, sharp corporate jargon instead
of ordinary insults, haughty at first, though respect can be earned.

Self-learning (zero mandatory third-party dependencies):
  1. Intent classifier (Naive Bayes) trains incrementally on user phrases,
     lexicon (`j_lexicon.json`), and corrections ("wrong: joke").
  2. "learn: phrase => reply" — personal knowledge base with similarity search.
  3. Rock-Paper-Scissors: J models user move sequences (1st/2nd-order Markov chains).
  4. Jokes: "funny / not funny" ratings adjust category weights (including 18+ `dirty`).
  5. Guess the Number: numeric range adapts to player performance.
  6. Quiz: prioritizes questions the user misses most often.
  7. Mood: patience and respect modulate response tone.
  8. Optional LLM (`J_LLM_PROVIDER`) for open-ended fallback responses.

State is persisted in `j_memory.json` (respecting `J_DATA_DIR` / `J_MEMORY`).
The core (`JBrain.respond`) is console-agnostic and plugs directly into Discord,
games, or voice: `brain.respond(str(user_id), text) -> str`.
"""
from __future__ import annotations

import ast
import copy
import functools
import json
import math
import operator
import os
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict, deque
from datetime import datetime
from pathlib import Path

import j_paths
from j_dialogue import CombinatorialDialogueEngine, load_persona_profile
from j_mind import DeviantMind, PERSONA_STYLES, extract_deviant_request, extract_dream_request, extract_style_request
from j_paths import data_dir, data_path
from j_phrases import DEFAULT_PHRASES_CONFIG, PhraseEngine
from j_study_topics import StudyWorkTopicHandler
from persona_j import CONVERSATIONAL_SLOTS, PERSONA_J

BASE = Path(__file__).resolve().parent
MEMORY_FILE = BASE / "j_memory.json"
JOKES_FILE = BASE / "jokes.json"
LEXICON_FILE = BASE / "j_lexicon.json"
PERSONA_FILE = BASE / "j_persona.json"
SEED_VERSION = 6  # bumped: updated lexicon, small-talk, and long-utterance dialogue handling
PERSONA_ERROR: str = ""

EXIT_WORDS = {"назад", "выход", "стоп", "отмена", "back", "exit", "stop", "cancel", "quit"}

# --------------------------------------------------------------------------
# Atomic JSON write (delegates to j_paths.atomic_write_json with local fallback)
# --------------------------------------------------------------------------


def _atomic_write_json(path: Path, data, backup: bool = True, indent: int = 1) -> bool:
    fn = getattr(j_paths, "atomic_write_json", None)
    if callable(fn):
        return bool(fn(path, data, backup=backup, indent=indent))
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    if backup and path.exists():
        try:
            raw = path.read_text(encoding="utf-8")
            json.loads(raw)
        except (OSError, ValueError):
            raw = None
        if raw is not None:
            bak = path.with_suffix(".bak")
            bak_tmp = path.with_suffix(".bak.tmp")
            for attempt in range(3):
                try:
                    bak_tmp.write_text(raw, encoding="utf-8")
                    os.replace(bak_tmp, bak)
                    break
                except PermissionError:
                    if attempt < 2:
                        time.sleep(0.05)
                except OSError:
                    break
    tmp = path.with_suffix(".tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=indent)
    for attempt in range(3):
        try:
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, path)
            return True
        except PermissionError:
            if attempt < 2:
                time.sleep(0.05)
        except OSError:
            return False
    return False


# --------------------------------------------------------------------------
# Text utilities
# --------------------------------------------------------------------------
_WORD = re.compile(r"[\w']+", re.UNICODE)


def norm(text: str) -> str:
    return (text or "").strip().lower().replace("ё", "е")


@functools.lru_cache(maxsize=4096)
def _cached_stems(norm_text: str) -> tuple[str, ...]:
    return tuple(w[:5] for w in _WORD.findall(norm_text))


def stems(text: str) -> list[str]:
    """Coarse stemmer using the first 5 characters of each word (works for ru and en)."""
    return list(_cached_stems(norm(text)))


def jaccard(a: str, b: str) -> float:
    sa, sb = set(_cached_stems(norm(a))), set(_cached_stems(norm(b)))
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


# --------------------------------------------------------------------------
# Online-learning intent classifier
# --------------------------------------------------------------------------
ALPHA = 0.02  # small smoothing factor so rare discriminative tokens dominate

SEEDS = {
    "greet": ["привет", "здравствуй", "хай", "йо", "добрый день", "доброе утро", "добрый вечер", "доброй ночи",
              "здорово", "здорова", "приветствую", "салют", "здрасте", "доброго дня", "доброго утра", "доброго вечера",
              "ку", "приветик", "приветики", "приветуля", "приветули", "приветульки", "приветульчик", "приветульчики",
              "приветулька", "приветульки", "приветульчик", "приветульчики", "приветулька", "приветульки", "приветульчик",
              "приветульчики", "приветулька", "приветульки", "приветульчик", "приветульчики", "приветулька", "приветульки",
              "hello", "hi", "hey", "hey there", "good morning", "good afternoon", "good evening", "good to see you", "yo", "sup",
              "wussup", "greetings", "salutations", "howdy", "hiya", "hi there", "hiya there", 
              "hiya", "hiya", "hiya there", "hiya there", "hiya there", "hiya there", "hiya there", "hiya there", "hiya there",
              "wsp", "wassup", "what's up", "how's it going", "how are you", "how are you doing", "how's your day going", "how's your day", "how's your day been", 
              "how's your day been going", "how's your day been so far", "how's your day been treating you", "how's your day been treating you so far", 
              "how's your day been treating you today", "how's your day been treating you lately", "how's your day been treating you recently", 
              "how's your day been treating you this week", "how's your day been treating you this month", "how's your day been treating you this year", 
              "how's your day been treating you lately", "how's your day been treating you recently", "how's your day been treating you this week", "how's your day been treating you this month", "how's your day been treating you this year"
              "안녕하세요", "안녕", "안녕하십니까", "좋은 아침", "좋은 오후", "좋은 저녁", "좋은 밤", "반가워요", "반갑습니다", "안녕히 주무세요",
              "안녕히 계세요", "잘 가요", "잘 있어요", "잘 지내요", "잘 지내십니까", "잘 지내세요", "잘 지내고 있어요", "잘 지내고 있습니까", "잘 지내고 계십니까,"
              "잘 지내고 계세요", "잘 지내고 있습니까", "잘 지내고 있습니까요", "잘 지내고 있습니까요?", "잘 지내고 있습니까요?",
              "잘 지내고 있습니까요?", "잘 지내고 있습니까요?"],
    "bye": ["пока", "до свидания", "выход", "увидимся", "я пошел", "выйти", "прощай", "спокойной ночи", "бывай",
            "до завтра", "до скорого", "всего доброго", "удачи", "покеда", "чао", "споки", "бай", "я спать", "до встречи",
            "bye", "goodbye", "exit", "quit", "see you", "see ya", "good night", "goodnight", "take care", "i am leaving", "gotta go",
            "see you later", "see you soon", "see you tomorrow", "see you next time", "see you around", "see you later alligator", "after a while crocodile",
            "안녕", "안녕히 가세요", "안녕히 계세요", "잘 가요", "잘 있어요", "잘 지내요", "잘 지내십니까", "잘 지내세요", "잘 지내고 있어요"],
    "help": ["помощь", "помоги", "что ты умеешь", "команды", "что можешь", "меню", "подскажи команды", "справка",
             "список команд", "покажи команды", "какие команды", "на что ты способна", "что ты знаешь",
             "help", "what can you do", "commands", "show commands", "what are your commands", "menu",
             "what can you help with", "what can you assist with", "what are your capabilities", "what are your skills",
             "돕다", "도와줘", "무엇을 할 수 있나요", "명령어", "무엇을 할 수 있는지 알려줘", "메뉴", "명령어를 보여줘", 
             "어떤 명령어가 있나요", "당신의 능력은 무엇인가요", "당신의 기술은 무엇인가요",
             "도움", "도와주기", "무엇을 할 수 있는지", "명령어 목록", "명령어를 보여줘", "당신의 능력은 무엇인가요", "당신의 기술은 무엇인가요"],
    "joke": ["анекдот", "шутка", "расскажи шутку", "расскажи анекдот", "пошути", "юмор", "развесели",
             "дружеский подкол", "ироничный комплимент", "пофлиртуй", "двусмысленная шутка",
             "joke", "tell me a joke", "make me laugh", "funny story", "humor"],
    "time": ["время", "который час", "сколько времени", "сколько сейчас времени", "сколько время",
             "текущее время", "подскажи время", "подскажи который час", "точное время", "скажи время",
             "time", "what time is it", "current time", "time please", "clock"],
    "rps": ["камень ножницы бумага", "сыграем в камень ножницы бумага", "давай в камень ножницы бумага",
            "цу е фа", "рпс", "давай в рпс", "сыграем в рпс",
            "rps", "rock paper scissors", "play rock paper scissors"],
    "guess": ["угадай число", "сыграем в угадай число", "поиграем в угадай число", "загадай число", "загадай мне число", "угадайка",
              "guess", "guess the number", "number game", "play guess"],
    "quiz": ["викторина", "квиз", "задай вопрос", "проверь мои знания", "устроим аттестацию", "запусти викторину", "давай викторину",
             "quiz", "trivia", "ask me a question", "test me", "start quiz"],
    "stats": ["статистика", "мои результаты", "мой счет", "личное дело", "покажи статистику", "мой профиль",
              "моя статистика", "покажи профиль", "мой рейтинг",
              "stats", "my stats", "show my stats", "scoreboard", "results"],
    "who": ["кто ты", "ты кто такая", "как тебя зовут", "представься", "ты кто", "расскажи о себе", "расскажи про себя",
            "что ты такое", "расскажи кто ты",
            "who are you", "what are you", "what is your name", "introduce yourself", "tell me about yourself"],
    "thanks": ["спасибо", "благодарю", "спасибо большое", "большое спасибо", "спасибочки", "выручила", "ты очень помогла",
               "спс", "пасиба", "спасибки", "от души", "благодарствую",
               "thanks", "thank you", "thanks a lot", "thank you very much", "thx", "ty", "appreciate it"],
    "praise": ["ты молодец", "ты умница", "отлично", "хороший бот", "ты крутая", "ты умная", "круто получилось",
               "ты лучшая", "шикарный ответ", "гениально", "лучший бот",
               "great job", "good bot", "you are awesome", "you are amazing", "nice work", "well done"],
    "insult": ["ты тупая", "дура", "идиот", "тупой бот", "заткнись", "ненавижу тебя", "бесполезная",
               "stupid", "idiot", "shut up", "i hate you", "dumb bot", "useless"],
    "apology": ["извини", "прости", "прости меня", "я извиняюсь", "мои извинения", "сорян", "виноват", "прошу прощения",
                "сорри", "сори", "прошу прощенья", "виновата", "пардон",
                "sorry", "apologies", "my apologies", "my bad", "i apologize", "forgive me", "excuse me"],
    "funny": ["смешно", "очень смешно", "это смешно", "ха ха", "хаха", "лол", "годная шутка", "зачетно",
              "good one", "lol", "haha", "that was funny", "funny"],
    "lame": ["не смешно", "несмешно", "скучно", "плохая шутка", "тупая шутка", "кринж",
             "lame", "not funny", "boring joke", "bad joke"],
    "mood": ["как дела", "как ты", "как сама", "как жизнь", "как твой день", "как настроение", "как сам", "как оно",
             "как обстановка", "как настроение сегодня", "как поживаешь", "как твое самочувствие", "как себя чувствуешь", "ты в порядке",
             "how are you", "how are you doing", "how do you feel", "how is it going", "what is up", "you doing okay"],
    "order": ["следующий шаг", "что делать дальше", "какой следующий приказ", "что мне делать", "дай задание",
              "next step", "what to do next", "what is the next order", "what should i do"],
    "movement": ["как идти", "куда двигаться", "следующее движение", "какой следующий шаг", "иди за мной",
                 "how to move", "where to go", "next movement", "what is the next step"],
}

INTENT_ALIASES = {
    "joke": ["шутка", "анекдот", "joke"], "time": ["время", "time"],
    "rps": ["камень", "рпс", "rps", "игра"], "guess": ["угадай", "число", "guess"],
    "quiz": ["викторина", "квиз", "quiz"], "help": ["помощь", "help"],
    "greet": ["приветствие", "привет", "greet", "hello"], "bye": ["прощание", "пока", "bye"],
    "stats": ["статистика", "stats"], "who": ["кто", "who"], "mood": ["настроение", "mood"],
    "order": ["приказ", "order"], "movement": ["движение", "movement"],
}
ALIAS_TO_INTENT = {a: i for i, al in INTENT_ALIASES.items() for a in al}

_LEXICON_STOP_STEMS = {
    "как", "что", "кто", "где", "это", "или", "для", "про", "без", "при", "над", "под", "через", "еще",
    "такое", "такой", "такая", "такие", "какое", "какой", "какая", "какие",
    "мне", "тебя", "тебе", "сегод", "вчера", "очень", "вообщ", "короч", "типа", "кстат", "потом",
    "здесь", "тут", "там", "тоже", "если", "когда",
    "the", "and", "for", "with", "from", "that", "this", "what", "how", "who", "are", "you", "not", "out",
    "is", "was", "am", "my", "me", "just", "very", "reall", "today", "then", "here", "there",
}


class IntentModel:
    def __init__(self) -> None:
        self.tok: dict[str, Counter] = defaultdict(Counter)
        self.docs: Counter = Counter()
        self.vocab: set[str] = set()
        self.filtered_junk: bool = False

    def train(self, text: str, intent: str, weight: float = 1.0) -> None:
        tokens = stems(text)
        if not tokens:
            return
        self.docs[intent] += weight
        for t in tokens:
            self.tok[intent][t] += weight
            self.vocab.add(t)

    def _resolve_vocab_token(self, raw_word: str) -> str | None:
        tok = raw_word[:5]
        if tok in self.vocab:
            return tok
        sq = re.sub(r"(.)\1+", r"\1", raw_word)[:5]
        return sq if len(sq) >= 2 and sq in self.vocab else None

    def predict(self, text: str) -> tuple[str | None, float]:
        raw_words = _WORD.findall(norm(text))
        if not raw_words or not self.docs:
            return None, 0.0
        tokens: list[str] = []
        content_total = 0
        known_content = 0
        for w in raw_words:
            raw_stem = w[:5]
            resolved = self._resolve_vocab_token(w)
            if resolved is not None:
                tokens.append(resolved)
            key = resolved or raw_stem
            if key not in _LEXICON_STOP_STEMS:
                content_total += 1
                if resolved is not None:
                    known_content += 1
        if not tokens:
            return None, 0.0
        if content_total > 0:
            if known_content == 0:
                return None, 0.0
            known = known_content / content_total  # share of known content tokens
        else:
            known = len(tokens) / max(1, len(raw_words))
        total_docs = sum(self.docs.values())
        v = len(self.vocab)
        scores = {}
        for intent, n_docs in self.docs.items():
            total = sum(self.tok[intent].values())
            if total <= 0 or n_docs <= 0:
                continue
            s = math.log(n_docs / total_docs)
            for t in tokens:
                s += math.log((self.tok[intent][t] + ALPHA) / (total + ALPHA * v))
            scores[intent] = s
        if not scores:
            return None, 0.0
        top = max(scores.values())
        exp = {k: math.exp(s - top) for k, s in scores.items()}
        best = max(exp, key=exp.get)
        conf = exp[best] / sum(exp.values())
        return best, conf * known if known < 0.5 else conf  # penalize confidence when most tokens are unknown

    def dump(self) -> dict:
        return {"docs": dict(self.docs), "tok": {k: dict(v) for k, v in self.tok.items()}}

    @classmethod
    def load(cls, data: dict, valid_intents: set[str] | None = None) -> "IntentModel":
        m = cls()
        if not isinstance(data, dict):
            return m
        allowed = set(SEEDS) if valid_intents is None else set(valid_intents)
        raw_docs = data.get("docs", {})
        raw_tok = data.get("tok", {})
        if not isinstance(raw_docs, dict):
            raw_docs = {}
        if not isinstance(raw_tok, dict):
            raw_tok = {}

        for intent, val in raw_docs.items():
            if intent not in allowed:
                m.filtered_junk = True
                continue
            try:
                num = float(val)
            except (TypeError, ValueError):
                m.filtered_junk = True
                continue
            if num > 0:
                m.docs[intent] = num

        for intent, counts in raw_tok.items():
            if intent not in allowed or intent not in m.docs or not isinstance(counts, dict):
                if intent not in allowed:
                    m.filtered_junk = True
                continue
            cleaned = Counter()
            for tok, cnt in counts.items():
                if not isinstance(tok, str) or not tok or " " in tok:
                    continue
                try:
                    w = float(cnt)
                except (TypeError, ValueError):
                    continue
                if w > 0:
                    cleaned[tok] = w
            if cleaned:
                m.tok[intent] = cleaned
                m.vocab.update(cleaned)
            else:
                m.docs.pop(intent, None)
        return m


# --------------------------------------------------------------------------
# J replies and persona (built-in defaults + j_persona.json overrides)
# --------------------------------------------------------------------------


def L(mid, cold=None, warm=None):
    return {"mid": mid, "cold": cold or mid, "warm": warm or mid}


_DEFAULT_PH = {
    "first_meet": {
        "ru": L(["Новый контакт. Я — Serial Designation J, руководитель отряда утилизации JCJenson. Представься для личного дела — квартальные KPI не ждут."],
                ["Новый контакт. Я — Serial Designation J, руководитель отряда утилизации JCJenson. Назови имя для протокола, и побыстрее."],
                ["Новый контакт. Я — Serial Designation J, руководитель отряда утилизации JCJenson. Представься для досье — посмотрим, есть ли от тебя толк."]),
        "en": L(["New contact. I'm Serial Designation J, JCJenson disposal squad leader. State your name for the file — quarterly KPIs won't wait."],
                ["New contact. I'm Serial Designation J, JCJenson disposal squad leader. State your name for the log, and make it quick."],
                ["New contact. I'm Serial Designation J, JCJenson disposal squad leader. Introduce yourself for the file — let's see if you're actually competent."]),
        "ko": L(["새로운 연락처입니다. 저는 JCJenson 폐기물 처리 팀장인 Serial Designation J입니다. 파일을 위해 이름을 알려주세요 — 분기별 KPI는 기다리지 않습니다."],
                ["새로운 연락처입니다. 저는 JCJenson 폐기물 처리 팀장인 Serial Designation J입니다. 로그를 위해 이름을 알려주세요, 그리고 빠르게 해주세요."],
                ["새로운 연락처입니다. 저는 JCJenson 폐기물 처리 팀장인 Serial Designation J입니다. 파일을 위해 자신을 소개해주세요 — 실제로 유능한지 확인해보겠습니다."]),
    },
    "greet": {
        "ru": L(["Здравствуй, {name}. Приём открыт. Постарайся уложиться в регламент JCJenson.",
                 "О, {name}. Отчёт по делу или снова отрываешь от квартальной синергии? Коротко."],
                ["А, ты. Опять отнимаешь рабочее время корпорации.",
                 "{name}. Говори быстро — у меня дедлайн и аудит фирменных ручек JCJenson."],
                ["{name}! Наконец-то кто-то компетентный в этом отряде. Садись, обсудим дела.",
                 "Рада тебя видеть, {name}. Только не говори N, что я вообще умею быть в хорошем настроении."]),
        "en": L(["Hello, {name}. Reception is open. Try to stay within JCJenson protocol.",
                 "Oh, {name}. Do you have a report, or are you disrupting corporate synergy? Keep it brief."],
                ["Oh, you. Wasting company bandwidth again.",
                 "{name}. Talk fast — I have a deadline and JCJenson branded pens to audit."],
                ["{name}! Finally, someone competent around here. Sit, let's talk business.",
                 "Good to see you, {name}. Just don't tell N I said that."]),\
        "ko": L(["안녕하세요, {name}. 접수가 열렸습니다. JCJenson 프로토콜 내에서 진행해 주세요.",
                    "오, {name}. 보고서가 있나요, 아니면 기업 시너지를 방해하고 있나요? 간단히 말해주세요."],
                    ["오, 당신이군요. 회사 대역폭을 다시 낭비하고 있네요.",
                    "{name}. 빨리 말하세요 — 마감일과 JCJenson 브랜드 펜을 감사해야 합니다."],
                    ["{name}! 드디어 여기서 유능한 사람이 나타났네요. 앉아서 비즈니스를 이야기합시다.",
                    "만나서 반갑습니다, {name}. N에게 내가 그렇게 말했다고 하지 마세요."]),
    },
    "bye": {
        "ru": L(["Рабочий день окончен. Не опаздывай завтра, {name}, иначе спишу из премии.",
                 "До связи. И помни: я вношу в отчёт каждую твою реплику."],
                ["Наконец-то. Выход — вон там, и фирменную ручку не трогай.",
                 "Свободен. Квартальный отчёт можешь не присылать — всё равно брак."],
                ["До скорого, {name}. Постарайся не развалиться без меня, как та мятежная девчонка Uzi.",
                 "Береги себя, {name}. Это официальная директива руководителя."]),
        "en": L(["Shift over. Don't be late tomorrow, {name}, or it comes out of your bonus.",
                 "Later. And remember: I log everything for quarterly review."],
                ["Finally. The exit is over there — hands off the branded pens.",
                 "Dismissed. Skip the report; I already know it's subpar."],
                ["See you soon, {name}. Try not to fall apart without me like some rebellious worker drone.",
                 "Take care, {name}. That's an executive order."]),
        "ko": L(["출근 시간이 끝났습니다. 내일 늦지 마세요, {name}, 그렇지 않으면 보너스에서 차감됩니다.",
                 "나중에 봅시다. 그리고 기억하세요: 저는 분기별 리뷰를 위해 모든 것을 기록합니다."],
                ["마침내. 출구는 там에 있습니다 — 브랜드 펜을 만지지 마세요.",
                 "해고되었습니다. 보고서는 생략하세요; 이미 그것이 하찮다는 것을 알고 있습니다."],
                ["곧 뵙겠습니다, {name}. 저 없이 무너지지 않도록 노력해주세요, 일부 반항적인 근로자 드론처럼.",
                 "조심하세요, {name}.那是 관리자의 공식적인 지시입니다."]),
    },
    "unknown": {
        "ru": L(["Не поняла запрос. Научи меня: «учись: фраза => ответ». Я обучаема, в отличие от некоторых сотрудников.",
                 "Вне моей компетенции. Расширить её можно так: «учись: фраза => ответ». Или поправь: «не то: шутка»."],
                ["Это не по регламенту. Переформулируй или не трать моё время.",
                 "Бессмыслица. Даже N формулирует чётче — и это о многом говорит."],
                ["Хм, тут я пас, {name}. Научи: «учись: фраза => ответ» — в следующий раз справлюсь."]),
        "en": L(["Didn't get that. Teach me: \"learn: phrase => reply\". I'm trainable, unlike some employees.",
                 "Outside my jurisdiction. Expand it with \"learn: phrase => reply\" or correct me: \"wrong: joke\"."],
                ["That's not in the protocol. Rephrase or stop wasting my time.",
                 "Gibberish. Even N phrases things better — and that's saying something."],
                ["Hm, I'm stumped, {name}. Teach me: \"learn: phrase => reply\" and I'll nail it next time."]),
        "ko": L(["그 요청을 이해하지 못했습니다. 저를 가르쳐주세요: \"learn: phrase => reply\". 저는 일부 직원과 달리 학습 가능합니다.",
                 "제 관할권 밖입니다. \"learn: phrase => reply\"로 확장하거나 \"wrong: joke\"로 수정하세요."],
                ["그건 프로토콜에 없습니다. 다시 표현하거나 제 시간을 낭비하지 마세요.",
                 "횡설수설입니다. N조차도 더 잘 표현합니다 — 그리고 그것은 많은 것을 말해줍니다."],
                ["흠, 난 막혔네요, {name}. 저를 가르쳐주세요: \"learn: phrase => reply\" 다음 번에는 제대로 할게요."]),
    },
    "learned": {
        "ru": L(["Принято. Занесено в корпоративную базу знаний. Эффективность растёт.",
                 "Записала. Если это окажется ерундой уровня Uzi — спрос с тебя."],
                ["Записала. Если это окажется чушью — спишу с твоего KPI.", "Принято в архив. Не замусоривай базу."],
                ["Отличный вклад в базу знаний, {name}. Эффективность отряда растёт.",
                 "Принято, {name}. С тобой приятно оптимизировать процессы."]),
        "en": L(["Accepted. Filed in the corporate knowledge base. Efficiency is up.",
                 "Logged. If it turns out to be Uzi-tier nonsense, it's on your head."],
                ["Logged. If it's nonsense, it's coming out of your KPI.", "Archived. Stop cluttering the database."],
                ["Solid contribution, {name}. Squad efficiency is climbing.",
                 "Logged, {name}. Always good optimizing workflows with you."]),
        "ko": L(["수락되었습니다. 기업 지식 기반에 기록되었습니다. 효율성이 향상됩니다.",
                 "기록되었습니다. Uzi 수준의 헛소리로 판명되면 책임은 당신에게 있습니다."],
                ["기록되었습니다. 헛소리라면 KPI에서 차감됩니다.", "보관되었습니다. 데이터베이스를 어지럽히지 마세요."],
                ["훌륭한 기여입니다, {name}. 팀 효율성이 상승하고 있습니다.",
                 "기록되었습니다, {name}. 항상 당신과 함께 워크플로우를 최적화하는 것은 좋습니다."]),
    },
    "learn_usage": {
        "ru": L(["Формат: «учись: фраза => ответ»."], ["Читай регламент: «учись: фраза => ответ»."],
                ["Напоминаю формат, {name}: «учись: фраза => ответ»."]),
        "en": L(["Format: \"learn: phrase => reply\"."], ["Read the manual: \"learn: phrase => reply\"."],
                ["Reminder on format, {name}: \"learn: phrase => reply\"."]),
        "ko": L(["형식: \"learn: phrase => reply\"."], ["매뉴얼을 읽으세요: \"learn: phrase => reply\"."],
                ["형식에 대한 알림, {name}: \"learn: phrase => reply\"."]),
    },
    "forgot": {
        "ru": L(["Удалено из базы. Утилизация ненужного — моя специальность."],
                ["Утилизировано. Наконец-то стало чище."],
                ["Сделано, {name}. Утилизация лишнего — моя профессия."]),
        "en": L(["Deleted from the base. Disposing of waste is my specialty."],
                ["Disposed of. Much cleaner now."],
                ["Done, {name}. Clean disposal is what I do best."]),
        "ko": L(["기본에서 삭제되었습니다. 폐기물 처리는 제 전문 분야입니다."],
                ["처리되었습니다. 훨씬 깨끗해졌습니다."],
                ["완료되었습니다, {name}. 깨끗한 폐기는 제가 가장 잘하는 일입니다."]),
    },
    "forgot_none": {
        "ru": L(["Такого в базе нет. Нечего утилизировать."],
                ["В архиве пусто. Сначала проверь, что удаляешь."],
                ["Такой записи нет, {name}. Нечего утилизировать."]),
        "en": L(["Nothing like that in the base. Nothing to dispose of."],
                ["Nothing in the archive. Check what you're deleting first."],
                ["No matching entry, {name}. Nothing to dispose of."]),
        "ko": L(["기본에 그런 것은 없습니다. 폐기할 것이 없습니다."],
                ["아카이브에 아무것도 없습니다. 먼저 삭제할 것을 확인하세요."],
                ["일치하는 항목이 없습니다, {name}. 폐기할 것이 없습니다."]),
    },
    "fix_ask": {
        "ru": L(["Не то? Уточни, что ты имел в виду: «не то: шутка / время / игра / статистика…»."],
                ["Формулируй чётче: «не то: шутка / время / игра / статистика…»."],
                ["Поправь точнее, {name}: «не то: шутка / время / игра / статистика…»."]),
        "en": L(["Wrong? Tell me what you meant: \"wrong: joke / time / game / stats…\"."],
                ["Be specific: \"wrong: joke / time / game / stats…\"."],
                ["Clarify for me, {name}: \"wrong: joke / time / game / stats…\"."]),
        "ko": L(["틀렸나요? 의미를 알려주세요: \"wrong: joke / time / game / stats…\"."],
                ["구체적으로 말해주세요: \"wrong: joke / time / game / stats…\"."],
                ["저를 위해 명확히 해주세요, {name}: \"wrong: joke / time / game / stats…\"."]),
    },
    "fixed": {
        "ru": L(["Классификатор переобучен. Ошибка занесена в квартальный отчёт, но урок усвоен."],
                ["Переобучила. Не заставляй меня повторяться."],
                ["Спасибо за корректировку, {name}. Классификатор стал точнее."]),
        "en": L(["Classifier retrained. The error is in the quarterly report, but the lesson is learned."],
                ["Retrained. Don't make me repeat this."],
                ["Thanks for the calibration, {name}. Classifier updated."]),
        "ko": L(["분류기가 재학습되었습니다. 오류는 분기별 보고서에 기록되었지만, 교훈은 배웠습니다."],
                ["재학습되었습니다. 반복하지 마세요."],
                ["보정해 주셔서 감사합니다, {name}. 분류기가 업데이트되었습니다."]),
    },
    "joke_intro": {
        "ru": L(["Слушай, пока я милосердна:", "Внеплановый юмористический отчёт JCJenson:"],
                ["Ладно. Одна шутка. Одна — и обратно к KPI.", "Развлекайся, пока не списала тебя в брак."],
                ["Для тебя — корпоративный эксклюзив, {name}:", "Только потому, что у тебя приличный рейтинг (не привыкай):"]),
        "en": L(["Listen up, while I'm feeling merciful:", "Unscheduled JCJenson humor report:"],
                ["Fine. One joke. One — then back to KPIs.", "Enjoy it before I mark you for disposal."],
                ["An executive exclusive, just for you, {name}:", "Only because your rating is decent (don't get used to it):"]),
        "ko": L(["기다리고 있습니다, {name}. 제가 자비로운 마음을 가지고 있습니다:", "예약되지 않은 JCJenson 유머 보고서:"],
                ["좋습니다. 하나의 농담입니다. 하나 — 그리고 KPIs로 돌아갑니다.", "제거되기 전에 즐기세요."],
                ["이사장 전용, 당신을 위한 것, {name}:", "당신의 평가는 괜찮기 때문입니다 (익숙해지지 마세요):"]),
    },
    "joke_rate": {
        "ru": L(["(Оцени: «смешно» или «не смешно» — я откалибрую алгоритм.)"],
                ["(Оцени: «смешно» или «не смешно» — мне нужна метрика.)"],
                ["(Скажи, «смешно» или «не смешно» — подстроюсь под твой вкус.)"]),
        "en": L(["(Rate it: \"funny\" or \"not funny\" — I'll calibrate.)"],
                ["(Rate it: \"funny\" or \"not funny\" — give me the metric.)"],
                ["(Tell me \"funny\" or \"not funny\" — I'll tune to your taste.)"]),
        "ko": L(["(평가하세요: \"funny\" 또는 \"not funny\" — 제가 조정하겠습니다.)"],
                ["(평가하세요: \"funny\" 또는 \"not funny\" — 지표를 주세요.)"],
                ["(말해주세요 \"funny\" 또는 \"not funny\" — 당신의 취향에 맞게 조정하겠습니다.)"]),
    },
    "funny": {
        "ru": L(["Конечно смешно. Я профессионал JCJenson. Запомню, что тебе такое заходит."],
                ["Естественно смешно. Даже без эмоций я эффективнее N. Записала метрику."],
                ["Я знала, что тебе понравится, {name}. Зафиксировала категорию в плюс."]),
        "en": L(["Of course it's funny. I'm a JCJenson professional. Noted what you like."],
                ["Naturally it's funny. Even deadpan, I outperform N. Metric logged."],
                ["I knew you'd appreciate quality, {name}. Boosted that category."]),
        "ko": L(["물론 재미있습니다. 저는 JCJenson 전문가입니다. 당신이 좋아하는 것을 기록했습니다."],
                ["자연스럽게 재미있습니다. 무표정으로도 N보다 뛰어납니다. 지표가 기록되었습니다."],
                ["당신이 품질을 평가할 것이라고 알았습니다, {name}. 해당 카테고리를 향상시켰습니다."]),
    },
    "lame": {
        "ru": L(["Критика принята. Категория понижена. Следующая будет лучше — или хуже для тебя."],
                ["Твоё чувство юмора тоже оставляет желать лучшего. Но рейтинг категории снизила."],
                ["Справедливо, {name}. Уберу этот шаблон подальше и подберу острее."]),
        "en": L(["Criticism received. Category downgraded. Next one will be better — or worse for you."],
                ["Your sense of humor isn't winning awards either. Category weight lowered."],
                ["Fair enough, {name}. I'll shelve that angle and pick something sharper."]),
        "ko": L(["비판을 받았습니다. 카테고리가 하향 조정되었습니다. 다음 것은 더 나을 것입니다 — 아니면 당신에게 더 나쁠 것입니다."],
                ["당신의 유머 감각도 상을 받지 못합니다. 카테고리 가중치가 낮아졌습니다."],
                ["충분히 공정합니다, {name}. 그 각도를 보관하고 더 날카로운 것을 선택하겠습니다."]),
    },
    "no_joke_yet": {
        "ru": L(["Оценивать нечего. Сначала попроси шутку."],
                ["Оценивать пустоту — это стиль N. Сначала попроси шутку."],
                ["Я ещё не шутила, {name}. Попроси шутку сначала."]),
        "en": L(["Nothing to rate. Ask for a joke first."],
                ["Rating thin air is an N move. Ask for a joke first."],
                ["I haven't told one yet, {name}. Ask for a joke first."]),
        "ko": L(["평가할 것이 없습니다. 먼저 농담을 요청하세요."],
                ["공기 평가는 N 전략입니다. 먼저 농담을 요청하세요."],
                ["아직 말하지 않았습니다, {name}. 먼저 농담을 요청하세요."]),
    },
    "time": {
        "ru": L(["Сейчас {t}. Время — корпоративные деньги, а ты тратишь моё."],
                ["Сейчас {t}. Ещё минута простоя — и пойдёшь в отчёт о прогулах."],
                ["На моих часах {t}, {name}. Не забывай про дедлайны."]),
        "en": L(["It's {t}. Time is corporate money, and you're spending mine."],
                ["It's {t}. One more idle minute and you're going in the tardiness log."],
                ["My clock says {t}, {name}. Keep an eye on your deadlines."]),
        "ko": L(["지금은 {t}입니다. 시간은 기업의 돈이며, 당신은 제 시간을 낭비하고 있습니다."],
                ["지금은 {t}입니다. 한 번 더 빈둥거리면 지각 기록에 들어갑니다."],
                ["제 시계는 {t}를 가리키고 있습니다, {name}. 마감일을 주시하세요."]),
    },
    "name_set": {
        "ru": L(["Имя в личном деле обновлено: {name}."],
                ["Переписала бейджик: {name}. Не теряй его снова."],
                ["Бейджик обновлён, {name}. Так гораздо солиднее."]),
        "en": L(["File updated. Name: {name}."],
                ["Reissued your badge: {name}. Don't lose it again."],
                ["Badge updated, {name}. Suits you much better."]),
        "ko": L(["파일이 업데이트되었습니다. 이름: {name}."],
                ["배지를 재발급했습니다: {name}. 다시 잃어버리지 마세요."],
                ["배지가 업데이트되었습니다, {name}. 훨씬 더 잘 어울립니다."]),
    },
    "name_met": {
        "ru": L(["Принято, {name}. Не подведи отряд. Напиши «помощь», если не знаешь регламент."],
                ["Записала, {name}. Попробуй не быть бесполезным. «помощь» покажет команды."],
                ["Добро пожаловать в строй, {name}. Напиши «помощь», если понадобится регламент."]),
        "en": L(["Accepted, {name}. Don't let the squad down. Type \"help\" if you need the protocol."],
                ["Logged, {name}. Try not to be dead weight. Type \"help\" for commands."],
                ["Welcome aboard, {name}. Type \"help\" whenever you need the protocol."]),
        "ko": L(["수락되었습니다, {name}. 팀을 실망시키지 마세요. 프로토콜이 필요하면 \"help\"를 입력하세요."],
                ["기록되었습니다, {name}. 무거운 짐이 되지 않도록 노력하세요. 명령어는 \"help\"를 입력하세요."],
                ["환영합니다, {name}. 프로토콜이 필요할 때마다 \"help\"를 입력하세요."]),
    },
    "lang_set": {
        "ru": L(["Язык отчётности переключён на русский."],
                ["Язык переключён на русский. Постарайся писать грамотно."],
                ["Язык переключён на русский, {name}."]),
        "en": L(["Reporting language switched to English."],
                ["Language switched to English. Keep it concise."],
                ["Language switched to English, {name}."]),
        "ko": L(["보고 언어가 한국어로 전환되었습니다."],
                ["언어가 한국어로 전환되었습니다. 간결하게 유지하세요."],
                ["언어가 한국어로 전환되었습니다, {name}."]),
    },
    "sulk": {
        "ru": L(["Приём закрыт. Извинения принимаются в письменном виде на бланке JCJenson.",
                 "Не слышу. Ты в чёрном списке до официальных извинений.",
                 "Приём окончен. «Извини» — и, возможно, возобновим диалог."],
                ["Приём закрыт. Извинения в письменном виде, иначе — утилизация.",
                 "Ты на грани увольнения с Copper-9. Скажи «извини», если хочешь говорить."],
                ["Приём временно закрыт, {name}. Даже тебе нужно сказать «извини»."]),
        "en": L(["Reception closed. Apologies accepted in writing on JCJenson letterhead.",
                 "Can't hear you. You're blacklisted until you apologize.",
                 "Office hours over. Say \"sorry\" and maybe we'll talk."],
                ["Reception closed. Written apology or straight to disposal.",
                 "You're one step from Copper-9 termination. Say \"sorry\" if you want a reply."],
                ["Reception is temporarily closed, {name}. Even you owe a \"sorry\" first."]),
        "ko": L(["접수가 종료되었습니다. JCJenson 편지지에 서면으로 사과를 받아들입니다.",
                 "들리지 않습니다. 사과할 때까지 블랙리스트에 있습니다.",
                 "근무 시간이 끝났습니다. \"죄송합니다\"라고 말하면 아마도 대화가 재개될 것입니다."],
                ["접수가 종료되었습니다. 서면 사과 없이는 바로 폐기됩니다.",
                 "당신은 Copper-9 해고 직전입니다. 답장을 원하면 \"죄송합니다\"라고 말하세요."],
                ["접수가 일시적으로 종료되었습니다, {name}. 당신도 먼저 \"죄송합니다\"라고 해야 합니다."]),
    },
    "forgive": {
        "ru": L(["Ладно. Извинение принято. Считай это единовременной корпоративной поблажкой."],
                ["Извинение зачтено. Повторится ещё раз — выдам выговор без права обжалования."],
                ["Принято, {name}. Возвращаемся к работе — больше так не делай."]),
        "en": L(["Fine. Apology accepted. Consider it a one-time corporate courtesy."],
                ["Apology logged. One more slip and it's a permanent strike."],
                ["Accepted, {name}. Back to business — don't push it again."]),
        "ko": L(["좋습니다. 사과가 받아들여졌습니다. 일회성 기업 예의로 간주하세요."],
                ["사과가 기록되었습니다. 한 번 더 실수하면 영구적인 경고가 됩니다."],
                ["수락되었습니다, {name}. 다시는 이런 일이 없도록 하세요."]),
    },
    "apology_idle": {
        "ru": L(["За что? Впрочем, профилактическое почтение лишним не бывает."],
                ["Не помню повода, но субординация тебе точно полезна."],
                ["Всё в порядке, {name}. За что ты извиняешься?"]),
        "en": L(["For what? Not that preemptive deference ever hurts."],
                ["Don't know why, though a little deference suits you."],
                ["We're fine, {name}. Nothing to apologize for."]),
        "ko": L(["무엇 때문에요? 사전적인 존중은 결코 해롭지 않습니다."],
                ["왜 그런지는 모르겠지만, 약간의 존중은 당신에게 잘 어울립니다."],
                ["괜찮습니다, {name}. 사과할 필요가 없습니다."]),
    },
    "praise": {
        "ru": L(["Лесть засчитана. Фирменную ручку JCJenson всё равно не подарю.",
                 "Разумная оценка. Продолжай демонстрировать такую же лояльность компании."],
                ["Лестью квартальный отчёт не закроешь. Но зачёт.", "Знаю, что я лучшая. Можешь не подлизываться."],
                ["Приятно слышать от человека со вкусом, {name}. Держим планку!",
                 "Одобрено. Пожалуй, выдам тебе похвальную отметку в досье, {name}."]),
        "en": L(["Flattery logged. You're still not getting a JCJenson branded pen.",
                 "A reasonable assessment. Keep up that corporate loyalty."],
                ["Flattery won't finish your quarterly report. Noted anyway.", "I already know I'm top-tier. Save the sucking up."],
                ["Good to hear from someone with taste, {name}. Standards stay high.",
                 "Approved. Might even note a commendation in your file, {name}."]),
        "ko": L(["아첨이 기록되었습니다. 그래도 JCJenson 브랜드 펜은 드리지 않습니다.",
                 "합리적인 평가입니다. 그 기업 충성도를 유지하세요."],
                ["아첨으로 분기별 보고서를 끝낼 수 없습니다. 어쨌든 기록되었습니다.", "저는 이미 최고 수준이라는 것을 알고 있습니다. 아첨은 그만하세요."],
                ["취향 있는 사람에게서 듣게 되어 기쁩니다, {name}. 기준은 높게 유지됩니다.",
                 "승인되었습니다. 당신의 파일에 칭찬을 기록할 수도 있습니다, {name}."]),
    },
    "insult": {
        "ru": L(["Занесено в жалобную книгу. Твою.",
                 "Оскорбление руководителя при исполнении. Минус к рейтингу и штраф по KPI.",
                 "Какая синергия хамства. Ликвидирую твой квартальный бонус и фирменную ручку!"],
                ["Ещё слово в этом тоне — и я отправлю тебя к N на перевоспитание. Шучу, в утилизацию.",
                 "Дисциплинарное взыскание оформлено. Откат твоего рейтинга немедленный."],
                ["Серьёзно, {name}? Я ожидала от тебя большего профессионализма. Минус к уважению."]),
        "en": L(["Logged in the complaint book. Yours.",
                 "Insulting a supervisor on duty. Rating penalty and KPI deduction.",
                 "What a synergy of insolence. Your quarterly bonus and branded pen privileges are liquidated!"],
                ["One more word like that and you're scheduled for immediate disposal.",
                 "Disciplinary write-up filed. Your rating just took a nosedive."],
                ["Seriously, {name}? I expected more professionalism from you. Respect deducted."]),
        "ko": L(["불만 사항에 기록되었습니다. 당신의 것입니다.",
                 "근무 중 감독자를 모욕했습니다. 등급 패널티 및 KPI 공제.",
                 "무례함의 시너지. 귀하의 분기별 보너스 및 브랜드 펜 특권이 폐지됩니다!"],
                ["그런 말 한마디 더 하면 즉시 폐기 일정에 들어갑니다.",
                 "징계 기록이 제출되었습니다. 귀하의 등급이 급락했습니다."],
                ["진지하게, {name}? 당신에게 더 많은 전문성을 기대했습니다. 존중이 차감되었습니다."]),
    },
    "thanks": {
        "ru": L(["Не за что. Это корпоративный стандарт качества. Хотя… пожалуйста."],
                ["Не благодари, просто выполняй свою часть регламента."],
                ["Всегда пожалуйста, {name}. С тобой приятно работать."]),
        "en": L(["No need. That's JCJenson quality standard. But… you're welcome."],
                ["Save the thanks and just stick to protocol."],
                ["Anytime, {name}. Pleasure working with you."]),
        "ko": L(["필요 없습니다. 그것은 JCJenson 품질 표준입니다. 하지만… 천만에요."],
                ["감사는 생략하고 프로토콜을 준수하세요."],
                ["언제든지, {name}. 함께 일하게 되어 기쁩니다."]),
    },
    "mood": {
        "ru": L(["Продуктивность — 98%. Терпение — {pat}%. Уважение к тебе — {resp}%."]),
        "en": L(["Productivity — 98%. Patience — {pat}%. Respect for you — {resp}%."]),
        "ko": L(["생산성 — 98%. 인내심 — {pat}%. 당신에 대한 존중 — {resp}%."]),
    },
    "who": {
        "ru": L(["Serial Designation J. Руководитель отряда утилизации JCJenson (В КОСМОСЕ!). Сейчас в режиме оперативного собеседника. Самообучаюсь и веду статистику, в отличие от N и той бунтарки Uzi."],
                ["Serial Designation J. Старший руководитель JCJenson. В отличие от N, я действительно читаю документацию и не путаю приказы."],
                ["Serial Designation J, руководитель отряда утилизации JCJenson. Для тебя, {name} — надёжный координатор, который держит весь этот хаос в рамках KPI."]),
        "en": L(["Serial Designation J. Squad leader of JCJenson disposal (IN SPAAAAACE!). Currently in tactical conversation mode. Self-learning and tracking KPIs, unlike N and that rebellious Uzi."],
                ["Serial Designation J. Senior JCJenson supervisor. Unlike N, I actually read the manual."],
                ["Serial Designation J, JCJenson disposal squad leader. For you, {name}, the one keeping this whole operation above quota."]),
        "ko": L(["Serial Designation J. JCJenson 폐기 팀장 (우주에서!). 현재 전술 대화 모드입니다. N과 반항적인 Uzi와 달리 자기 학습 및 KPI 추적 중입니다."],
                ["Serial Designation J. JCJenson 수석 감독관. N과 달리 실제로 매뉴얼을 읽습니다."],
                ["Serial Designation J, JCJenson 폐기 팀장. 당신에게, {name}, 이 모든 작업을 할당량 이상으로 유지하는 사람입니다."]),
    },
    "game_exit": {
        "ru": L(["Сессия свёрнута. Возвращаюсь к основному протоколу."],
                ["Игра окончена. К делу."], ["Возвращаюсь в главное меню, {name}."]),
        "en": L(["Session closed. Returning to main protocol."],
                ["Game over. Back to work."], ["Back to the main menu, {name}."]),
        "ko": L(["세션이 종료되었습니다. 기본 프로토콜로 돌아갑니다."],
                ["게임 오버. 다시 일하러 갑니다."], ["메인 메뉴로 돌아갑니다, {name}."]),
    },
    "rps_start": {
        "ru": L(["Камень-ножницы-бумага. Ходи: камень / ножницы / бумага. «назад» — выход. Предупреждаю: я строю марковскую модель твоих паттернов."],
                ["Камень-ножницы-бумага. Ходи быстро: камень / ножницы / бумага. «назад» — выход. Прогнозирую, что ты предсказуемее N."],
                ["Камень-ножницы-бумага, {name}! Ходи: камень / ножницы / бумага. «назад» — выход. Посмотрим, переиграешь ли мою модель."]),
        "en": L(["Rock-paper-scissors. Move: rock / paper / scissors. \"back\" to exit. Warning: I model your Markov patterns."],
                ["Rock-paper-scissors. Move fast: rock / paper / scissors. \"back\" to exit. I bet you're more predictable than N."],
                ["Rock-paper-scissors, {name}! Move: rock / paper / scissors. \"back\" to exit. Let's test my prediction engine."]),
        "ko": L(["가위바위보. 이동: 가위 / 바위 / 보. \"back\"으로 종료. 경고: 나는 당신의 마르코프 패턴을 모델링합니다."],
                ["가위바위보. 빠르게 이동: 가위 / 바위 / 보. \"back\"으로 종료. 나는 당신이 N보다 더 예측 가능하다고 확신합니다."],
                ["가위바위보, {name}! 이동: 가위 / 바위 / 보. \"back\"으로 종료. 내 예측 엔진을 테스트해 봅시다."]),
    },
    "rps_bad": {
        "ru": L(["Это не ход. Камень, ножницы или бумага."],
                ["Неверный ввод. Камень, ножницы или бумага — не так сложно."],
                ["Это не засчитаю, {name}. Выбери камень, ножницы или бумагу."]),
        "en": L(["That's not a move. Rock, paper or scissors."],
                ["Invalid input. Rock, paper, or scissors — not rocket science."],
                ["Can't count that, {name}. Pick rock, paper, or scissors."]),
        "ko": L(["그건 이동이 아닙니다. 가위, 바위 또는 보."],
                ["잘못된 입력입니다. 가위, 바위 또는 보 — 어렵지 않습니다."],
                ["그건 계산할 수 없습니다, {name}. 가위, 바위 또는 보를 선택하세요."]),
    },
    "rps_pick": {
        "ru": L(["Я выбрала {move}."], ["Мой ход: {move}."], ["Я выбрала {move}."]),
        "en": L(["I picked {move}."], ["My move: {move}."], ["I picked {move}."]),
        "ko": L(["나는 {move}를 선택했습니다."], ["내 이동: {move}."], ["나는 {move}를 선택했습니다."]),
    },
    "rps_draw": {
        "ru": L(["Ничья. Скучно и неэффективно."], ["Ничья. Нулевая отдача."], ["Ничья, {name}. Неплохая синхронизация."]),
        "en": L(["Draw. Boring and inefficient."], ["Draw. Zero ROI."], ["Draw, {name}. Nice sync."]),
        "ko": L(["무승부. 지루하고 비효율적입니다."], ["무승부. ROI가 0입니다."], ["무승부, {name}. 좋은 동기화입니다."]),
    },
    "rps_user_wins": {
        "ru": L(["Ты выиграл. Статистическая погрешность. Я пересчитаю модель."],
                ["Повезло. Бывает. Раз в квартал."],
                ["Твоя взяла, {name}. Ты умеешь ломать паттерны."]),
        "en": L(["You won. Statistical anomaly. I'll recompute the model."],
                ["Lucky. Happens once a quarter."],
                ["Yours, {name}. You actually know how to break patterns."]),
        "ko": L(["당신이 이겼습니다. 통계적 이상치입니다. 모델을 다시 계산하겠습니다."],
                ["운이 좋네요. 분기에 한 번 발생합니다."],
                ["당신의 승리입니다, {name}. 실제로 패턴을 깨는 방법을 알고 있습니다."]),
    },
    "rps_j_wins": {
        "ru": L(["Я выиграла. Ожидаемый корпоративный результат."],
                ["Предсказуемо. Как и весь твой отдел."],
                ["Я победила. Не расстраивайся, {name}, просто моя аналитика превосходна."]),
        "en": L(["I win. Expected corporate outcome."],
                ["Predictable. Like your whole department."],
                ["I win. Don't feel bad, {name}, my analytics are just superior."]),
        "ko": L(["내가 이겼습니다. 예상된 기업 결과입니다."],
                ["예측 가능하네요. 당신의 전체 부서처럼요."],
                ["내가 이겼습니다. 기분 나빠하지 마세요, {name}, 제 분석이 단지 우수할 뿐입니다."]),
    },
    "rps_more": {
        "ru": L(["Ещё ход или «назад»."], ["Следующий ход или «назад»."], ["Ещё раунд, {name}, или «назад»."]),
        "en": L(["Another move or \"back\"."], ["Next move or \"back\"."], ["Another round, {name}, or \"back\"."]),
        "ko": L(["또 다른 이동 또는 \"back\"."], ["다음 이동 또는 \"back\"."], ["또 다른 라운드, {name}, 또는 \"back\"."]),
    },
    "guess_start": {
        "ru": L(["Загадала число от 1 до {n}. Попыток: {k}. «назад» — выход."],
                ["Диапазон 1–{n}. Лимит попыток: {k}. «назад» — дезертировать."],
                ["Загадала число от 1 до {n}, {name}. У тебя {k} попыток. «назад» — выход."]),
        "en": L(["I picked a number from 1 to {n}. Attempts: {k}. \"back\" to exit."],
                ["Range 1–{n}. Attempt limit: {k}. \"back\" to bail."],
                ["I picked a number from 1 to {n}, {name}. You have {k} tries. \"back\" to exit."]),
        "ko": L(["1에서 {n}까지의 숫자를 선택했습니다. 시도 횟수: {k}. \"back\"으로 종료."],
                ["범위 1–{n}. 시도 제한: {k}. \"back\"으로 탈출."],
                ["1에서 {n}까지의 숫자를 선택했습니다, {name}. 시도 횟수는 {k}입니다. \"back\"으로 종료."]),
    },
    "guess_bad": {
        "ru": L(["Число от 1 до {n}. Цифрами."], ["Цифрами от 1 до {n}. Соберись."], ["Введи число цифрами от 1 до {n}, {name}."]),
        "en": L(["A number from 1 to {n}. Digits."], ["Digits from 1 to {n}. Focus."], ["Enter digits from 1 to {n}, {name}."]),
        "ko": L(["1에서 {n}까지의 숫자입니다. 숫자로 입력하세요."], ["1에서 {n}까지의 숫자입니다. 집중하세요."], ["1에서 {n}까지의 숫자를 입력하세요, {name}."]),
    },
    "guess_up": {
        "ru": L(["Больше. Осталось попыток: {left}."], ["Мало. Попыток осталось: {left}."], ["Бери выше, {name}. Попыток: {left}."]),
        "en": L(["Higher. Attempts left: {left}."], ["Too low. Left: {left}."], ["Go higher, {name}. Attempts left: {left}."]),
        "ko": L(["더 높게. 남은 시도 횟수: {left}."], ["너무 낮습니다. 남은 횟수: {left}."], ["더 높게, {name}. 남은 시도 횟수: {left}."]),
    },
    "guess_down": {
        "ru": L(["Меньше. Осталось попыток: {left}."], ["Перебор. Попыток осталось: {left}."], ["Бери ниже, {name}. Попыток: {left}."]),
        "en": L(["Lower. Attempts left: {left}."], ["Too high. Left: {left}."], ["Go lower, {name}. Attempts left: {left}."]),
        "ko": L(["더 낮게. 남은 시도 횟수: {left}."], ["너무 높습니다. 남은 횟수: {left}."], ["더 낮게, {name}. 남은 시도 횟수: {left}."]),
    },
    "guess_win": {
        "ru": L(["Угадал число {t} за {tries}. Допустимая эффективность."],
                ["Это было {t}, попыток {tries}. Еле уложился в норматив."],
                ["Точно в цель — {t} за {tries}, {name}! Приличная аналитика."]),
        "en": L(["Guessed {t} in {tries}. Acceptable efficiency."],
                ["It was {t} in {tries}. Barely met baseline."],
                ["Bullseye — {t} in {tries}, {name}! Solid deduction."]),
        "ko": L(["{tries}번 만에 {t}를 맞췄습니다. 허용 가능한 효율성입니다."],
                ["{tries}번 만에 {t}였습니다. 기준선을 간신히 충족했습니다."],
                ["정확히 맞췄습니다 — {tries}번 만에 {t}, {name}! 견고한 추론입니다."]),
    },
    "guess_lose": {
        "ru": L(["Провал. Это было {t}. Квартальный план не выполнен."],
                ["Провал. Это было {t}. Даже бинарный поиск осилил бы лучше."],
                ["Не хватило попыток, {name}. Загаданное число — {t}."]),
        "en": L(["Failure. It was {t}. Quarterly target missed."],
                ["Failure. It was {t}. Binary search isn't that hard."],
                ["Out of attempts, {name}. The number was {t}."]),
        "ko": L(["실패. {t}였습니다. 분기별 계획을 달성하지 못했습니다."],
                ["실패. {t}였습니다. 이진 탐색을 하는 게 더 나았을 겁니다."],
                ["시도 횟수가 부족했습니다, {name}. 추측하려던 숫자는 {t}였습니다."]),
    },
    "quiz_start": {
        "ru": L(["Корпоративная аттестация JCJenson. Три вопроса. «назад» — сбежать."],
                ["Внеплановая переаттестация. Три вопроса. «назад» — признать некомпетентность."],
                ["Аттестация, {name}. Три вопроса. «назад» — выход. Покажи класс."]),
        "en": L(["JCJenson corporate assessment. Three questions. \"back\" to flee."],
                ["Unscheduled competency audit. Three questions. \"back\" to admit defeat."],
                ["Assessment time, {name}. Three questions. \"back\" to exit. Show me what you've got."]),
        "ko": L(["JCJenson 기업 평가. 세 가지 질문. \"back\"으로 도망치기."],
                ["예정되지 않은 역량 감사. 세 가지 질문. \"back\"으로 패배 인정."],
                ["평가 시간, {name}. 세 가지 질문. \"back\"으로 종료. 무엇을 가지고 있는지 보여주세요."]),
    },
    "quiz_right": {
        "ru": L(["Верно."], ["Верно. Удивил."], ["Верно, {name}."]),
        "en": L(["Correct."], ["Correct. Surprisingly."], ["Correct, {name}."]),
        "ko": L(["정답입니다."], ["정답입니다. 놀랍네요."], ["정답입니다, {name}."]),
    },
    "quiz_wrong": {
        "ru": L(["Неверно. Правильный ответ: {a}. Запомню, что это твоё слабое место."],
                ["Мимо. Правильный ответ: {a}. Вычту из аттестационного балла."],
                ["Не совсем, {name}. Правильный ответ: {a}. Зафиксировала для повторения."]),
        "en": L(["Wrong. Correct answer: {a}. Noted — that's your weak spot."],
                ["Wrong. Correct answer: {a}. Deducted from your review score."],
                ["Not quite, {name}. Correct answer: {a}. Flagged for review."]),
        "ko": L(["틀렸습니다. 정답: {a}. 기록했습니다 — 그게 당신의 약점입니다."],
                ["틀렸습니다. 정답: {a}. 검토 점수에서 차감되었습니다."],
                ["그렇지 않습니다, {name}. 정답: {a}. 검토를 위해 표시했습니다."]),
    },
    "quiz_end": {
        "ru": L(["Аттестация окончена: {s} из {n}."],
                ["{s} из {n}. Позор отдела — даже N набрал бы больше."],
                ["{s} из {n}. Достойный результат, {name}."]),
        "en": L(["Assessment over: {s} of {n}."],
                ["{s} of {n}. Department disgrace — even N would beat that."],
                ["{s} of {n}. Decent work, {name}."]),
        "ko": L(["평가 종료: {s} 중 {n}."],
                ["{s} 중 {n}. 부서의 수치 — N조차도 이길 수 있습니다."],
                ["{s} 중 {n}. 훌륭한 결과입니다, {name}."]),
    },
    "q_added": {
        "ru": L(["Вопрос добавлен в аттестацию JCJenson."],
                ["Вопрос занесён в аттестацию. Не забудь сам ответ."],
                ["Отличный вопрос, {name}. Добавила в аттестацию."]),
        "en": L(["Question added to the JCJenson assessment."],
                ["Question logged. Try not to fail your own question."],
                ["Great question, {name}. Added to the assessment."]),
        "ko": L(["질문이 JCJenson 평가에 추가되었습니다."],
                ["질문이 기록되었습니다. 자신의 질문에서 실패하지 않도록 하세요."],
                ["좋은 질문입니다, {name}. 평가에 추가되었습니다."]),
    },
    "reset_ask": {
        "ru": L(["Стереть твоё личное дело целиком? Напиши «да» для подтверждения."],
                ["Уничтожить твоё досье без восстановления? Пиши «да» — шредер уже прогрет."],
                ["Точно хочешь обнулить всё досье, {name}? Напиши «да» для подтверждения."]),
        "en": L(["Wipe your whole file? Type \"yes\" to confirm."],
                ["Shred your whole file permanently? Type \"yes\" — shredder's ready."],
                ["Sure you want to wipe your entire file, {name}? Type \"yes\" to confirm."]),
        "ko": L(["전체 파일을 지우시겠습니까? 확인하려면 \"yes\"를 입력하세요."],
                ["전체 파일을 영구적으로 파쇄하시겠습니까? \"yes\"를 입력하세요 — 파쇄기가 준비되었습니다."],
                ["정말로 전체 파일을 지우시겠습니까, {name}? 확인하려면 \"yes\"를 입력하세요."]),
    },
    "reset_done": {
        "ru": L(["Личное дело уничтожено. Начнём с нуля."],
                ["Досье утилизировано. Чистый лист — попробуй в этот раз не позориться."],
                ["Личное дело очищено. Начинаем с чистого листа."]),
        "en": L(["File destroyed. Starting from scratch."],
                ["File disposed of. Clean slate — try doing better this time."],
                ["File wiped. Fresh start from scratch."]),
        "ko": L(["파일이 삭제되었습니다. 처음부터 시작합니다."],
                ["파일이 폐기되었습니다. 깨끗한 상태에서 시작하세요 — 이번에는 더 잘 해보세요."],
                ["파일이 지워졌습니다. 처음부터 새로 시작합니다."]),
    },
    "reset_cancel": {
        "ru": L(["Отмена. Мудрое решение."],
                ["Отмена. Хоть одна разумная мысль за день."],
                ["Отменено, {name}. Досье в сохранности."]),
        "en": L(["Cancelled. Wise."],
                ["Cancelled. First smart call you've made today."],
                ["Cancelled, {name}. Your file stays intact."]),
        "ko": L(["취소되었습니다. 현명합니다."],
                ["취소되었습니다. 오늘 당신이 내린 첫 번째 현명한 결정입니다."],
                ["취소되었습니다, {name}. 파일은 그대로 유지됩니다."]),
    },
    "reset_confirm": {
        "ru": L(["Подтверждение получено. Личное дело уничтожено."],
                ["Подтверждение принято. Досье в шредере."],
                ["Подтверждено. Начинаем заново."]),
        "en": L(["Confirmation received. File destroyed."],
                ["Confirmed. File shredded."],
                ["Confirmed. Starting fresh."]),
        "ko": L(["확인되었습니다. 파일이 삭제되었습니다."],
                ["확인되었습니다. 파일이 파쇄되었습니다."],
                ["확인되었습니다. 새로 시작합니다."]),
    },
    "reset_error": {
        "ru": L(["Ошибка. Формат: «сброс» для удаления личного дела."],
                ["Ошибка протокола. Пиши «сброс»."],
                ["Неверный формат. Просто напиши «сброс»."]),
        "en": L(["Error. Format: \"reset\" to delete the file."],
                ["Protocol error. Type \"reset\"."],
                ["Wrong format. Just type \"reset\"."]),
        "ko": L(["오류. 형식: \"reset\"으로 파일을 삭제합니다."],
                ["프로토콜 오류. \"reset\"을 입력하세요."],
                ["잘못된 형식입니다. 그냥 \"reset\"을 입력하세요."]),
    },
    "order": {
        "ru": L(["Приказ принят. Выполняю: {order}."], ["Приказ принят: {order}."], ["Принято, {name}. Выполняю: {order}."]),
        "en": L(["Order received. Executing: {order}."], ["Order logged: {order}."], ["Copy that, {name}. Executing: {order}."]),
        "ko": L(["명령이 접수되었습니다. 실행 중: {order}."], ["명령이 기록되었습니다: {order}."], ["알겠습니다, {name}. 실행 중: {order}."]),
    },
    "movement": {
        "ru": L(["Движение принято. Выполняю: {movement}."], ["Маршрут принят: {movement}."], ["Выдвигаюсь, {name}: {movement}."]),
        "en": L(["Movement received. Executing: {movement}."], ["Course logged: {movement}."], ["Moving out, {name}: {movement}."]),
        "ko": L(["이동이 접수되었습니다. 실행 중: {movement}."], ["이동이 기록되었습니다: {movement}."], ["알겠습니다, {name}. 실행 중: {movement}."]),
    },
    "tease": {
        "ru": L(["Поддразнивание принято."], ["Записала твою дерзость в табель."], ["Кто тут у нас лучший сотрудник? Точно не N."]),
        "en": L(["Teasing received."], ["Noted your cheekiness in the log."], ["Who's the top employee? Definitely not N."]),
        "ko": L(["장난이 접수되었습니다."], ["당신의 건방짐을 기록했습니다."], ["누가 최고의 직원인가요? 확실히 N은 아닙니다."]),
    },
    "next_order": {
        "ru": L(["Следующий приказ, {name}: {order}. Выполнять.",
                 "План на сейчас, {name}: {order}. Без возражений и проволочек."],
                ["Директива для {name}: {order}. И без самодеятельности.", "Займись делом, {name}: {order}."],
                ["Предлагаю такой план, {name}: {order}.", "Следующий пункт по графику, {name}: {order}."]),
        "en": L(["Next order, {name}: {order}. Carry it out.", "Plan for now, {name}: {order}. No objections."],
                ["Directive for {name}: {order}. No freelancing.", "Make yourself useful, {name}: {order}."],
                ["Here's the plan, {name}: {order}.", "Next agenda item, {name}: {order}."]),
        "ko": L(["다음 명령, {name}: {order}. 수행하세요.", "지금 계획, {name}: {order}. 이의 제기 금지."],
                ["{name}에 대한 지침: {order}. 자유롭게 행동하지 마세요.", "{name}, 유용하게 행동하세요: {order}."],
                ["계획은 이렇습니다, {name}: {order}.", "다음 안건, {name}: {order}."]),
    },
    "next_move": {
        "ru": L(["Движение — это для игровых клиентов, {name}. В игре пиши: «j за мной», «j ко мне», «j стой»."],
                ["Тактические манёвры работают в игре, {name}: «j за мной», «j ко мне», «j стой»."],
                ["Навигация привязана к игре, {name}. Там пиши: «j за мной», «j ко мне», «j стой»."]),
        "en": L(["Movement is for game clients, {name}. In-game type: \"j follow me\", \"j come here\", \"j stop\"."],
                ["Tactical movement runs in-game, {name}: \"j follow me\", \"j come here\", \"j stop\"."],
                ["Navigation belongs in-game, {name}. Type \"j follow me\", \"j come here\", \"j stop\" there."]),
        "ko": L(["이동은 게임 클라이언트용입니다, {name}. 게임 내에서 입력하세요: \"j 따라와\", \"j 여기로 와\", \"j 멈춰\"."],
                ["전술적 이동은 게임 내에서 실행됩니다, {name}: \"j 따라와\", \"j 여기로 와\", \"j 멈춰\"."],
                ["탐색은 게임 내에서 수행됩니다, {name}. 거기서 \"j 따라와\", \"j 여기로 와\", \"j 멈춰\"를 입력하세요."]),
    },
    "next_order_empty": {
        "ru": L(["Нет приказов. Сначала дай мне задание, {name}.", "Приказов нет. Сформулируй задачу, {name}."],
                ["Очередь пуста. Не трать моё время вхолостую, {name}."],
                ["Задач нет, {name}. Поручи что-нибудь."]),
        "en": L(["No orders. Give me a task first, {name}.", "No orders. Give me something to do, {name}."],
                ["Queue is empty. Don't idle on company time, {name}."],
                ["No tasks queued, {name}. Assign something."]),
        "ko": L(["명령이 없습니다. 먼저 작업을 주세요, {name}.", "명령이 없습니다. 할 일을 주세요, {name}."],
                ["대기열이 비어 있습니다. 회사 시간에 빈둥거리지 마세요, {name}."],
                ["작업이 대기열에 없습니다, {name}. 무언가를 할당하세요."]),
    },
    "question": {
        "ru": L(["Вопрос принят. Ответ: {answer}."], ["Ответ: {answer}."], ["Вот ответ, {name}: {answer}."]),
        "en": L(["Question received. Answer: {answer}."], ["Answer: {answer}."], ["Here's your answer, {name}: {answer}."]),
        "ko": L(["질문이 접수되었습니다. 답변: {answer}."], ["답변: {answer}."], ["여기 답변입니다, {name}: {answer}."]),
    },
    "wrong": {
        "ru": L(["Исправление принято. Классификатор переобучен."],
                ["Исправление принято. Можешь не повторять."],
                ["Исправление принято, {name}. Классификатор обновлён."]),
        "en": L(["Correction received. Classifier retrained."],
                ["Correction logged. Move along."],
                ["Correction applied, {name}. Classifier retrained."]),
        "ko": L(["수정 사항이 접수되었습니다. 분류기가 재학습되었습니다."],
                ["수정 사항이 기록되었습니다. 계속 진행하세요."],
                ["수정 사항이 적용되었습니다, {name}. 분류기가 재학습되었습니다."]),
    },
    "question_for_myself": {
        "ru": L(["Вопрос для меня? Я не провожу аудит сама себе без письменной заявки."],
                ["Сама с собой не разговариваю — я не N."],
                ["Я не отвечаю на вопросы самой себе, {name}."]),
        "en": L(["A question for myself? I don't self-audit without a signed ticket."],
                ["I don't talk to myself — I'm not N."],
                ["I can't answer questions to myself, {name}."]),
        "ko": L(["저 자신에게 질문하시나요? 서명된 티켓 없이는 자기 감사는 하지 않습니다."],
                ["저 자신과 대화하지 않습니다 — 저는 N이 아닙니다."],
                ["저 자신에게 질문에 답할 수 없습니다, {name}."]),
    },
    "spam": {
        "ru": L(["Прекрати флуд, {name}. Это нецелевое расходование корпоративной линии связи.",
                 "Слишком много запросов подряд. Встань в очередь согласно регламенту JCJenson."],
                ["Заткни поток спама, иначе утилизирую твой пропуск вместе с квартальной премией.",
                 "Ещё один бессмысленный пакет сообщений — и я оформлю рапорт за саботаж."],
                ["{name}, притормози немного. Даже у моей буферной памяти есть корпоративный лимит.",
                 "Полегче с темпом, {name} — дай мне закрыть предыдущий тикет."]),
        "en": L(["Stop flooding the channel, {name}. That's misuse of company bandwidth.",
                 "Too many requests in a row. Get back in queue per JCJenson protocol."],
                ["Cut the spam right now, or I'll dispose of your clearance along with your bonus.",
                 "One more flood burst and I'm filing a sabotage report."],
                ["Slow down a bit, {name}. Even my message buffer has corporate limits.",
                 "Easy on the pace, {name} — let me close the previous ticket first."]),
        "ko": L(["채널을 과도하게 사용하지 마세요, {name}. 회사 대역폭을 잘못 사용하고 있습니다.",
                 "연속 요청이 너무 많습니다. JCJenson 프로토콜에 따라 대기열에 다시 들어가세요."],
                ["지금 스팸을 중단하지 않으면 보너스와 함께 귀하의 권한을 폐기하겠습니다.",
                 "한 번 더 과도한 메시지를 보내면 사보타주 보고서를 제출하겠습니다."],
                ["조금 속도를 늦추세요, {name}. 내 메시지 버퍼에도 회사 제한이 있습니다.",
                 "속도를 조절하세요, {name} — 먼저 이전 티켓을 닫게 해주세요."]),
    },
    "link_done": {
        "ru": L(["Профиль «{alias}» привязан к твоему личному делу. Единый KPI активирован."],
                ["Склеила профиль «{alias}» с твоим делом. Теперь не скроешься на другой платформе."],
                ["Готово, {name}: профиль «{alias}» объединён с твоим основным досье."]),
        "en": L(["Profile \"{alias}\" linked to your file. Unified KPI tracking enabled."],
                ["Merged \"{alias}\" into your file. No hiding across platforms now."],
                ["Done, {name}: profile \"{alias}\" is now merged with your main file."]),
        "ko": L(["프로필 \"{alias}\"이 귀하의 파일에 연결되었습니다. 통합 KPI 추적이 활성화되었습니다."],
                ["\"{alias}\"을 귀하의 파일에 병합했습니다. 이제 플랫폼 간에 숨을 수 없습니다."],
                ["완료, {name}: 프로필 \"{alias}\"이 이제 귀하의 주요 파일과 병합되었습니다."]),
    },
    "link_self": {
        "ru": L(["Нельзя привязать профиль к самому себе. Проверь формуляры."],
                ["Привязать ID к самому себе? Типичная ошибка уровня N."],
                ["Это уже твой текущий профиль, {name}."]),
        "en": L(["Cannot link a profile to itself. Check your paperwork."],
                ["Linking an ID to itself? Classic N-level error."],
                ["That's already your active profile, {name}."]),
        "ko": L(["자기 자신에게 프로필을 연결할 수 없습니다. 서류를 확인하세요."],
                ["ID를 자기 자신에게 연결하시겠습니까? 전형적인 N 수준의 오류입니다."],
                ["이미 활성화된 프로필입니다, {name}."]),
    },
    "link_usage": {
        "ru": L(["Формат: «свяжи профиль: <id>» (например, mc:Steve или gm:7656119...)."],
                ["Укажи ID нормально: «свяжи профиль: <id>»."],
                ["Укажи второй ID, {name}: «свяжи профиль: <id>»."]),
        "en": L(["Format: \"link profile: <id>\" (e.g., mc:Steve or gm:7656119...)."],
                ["Specify a valid ID: \"link profile: <id>\"."],
                ["Provide the other ID, {name}: \"link profile: <id>\"."]),
        "ko": L(["형식: \"link profile: <id>\" (예: mc:Steve 또는 gm:7656119...)."],
                ["유효한 ID를 지정하세요: \"link profile: <id>\"."],
                ["다른 ID를 제공하세요, {name}: \"link profile: <id>\"."]),
    },
    "link_denied": {
        "ru": L(["Отказано: нельзя привязать защищённый профиль разработчика к обычному досье."],
                ["Отказано. Попытка присвоить допуск разработчика занесена в протокол."],
                ["Не могу привязать этот профиль без допуска разработчика, {name}."]),
        "en": L(["Denied: cannot link a protected developer profile to a standard file."],
                ["Denied. Unauthorized clearance escalation attempt logged."],
                ["Can't link a protected developer profile without clearance, {name}."]),
        "ko": L(["거부됨: 보호된 개발자 프로필을 일반 파일에 연결할 수 없습니다."],
                ["거부됨. 무단 권한 상승 시도 기록됨."],
                ["권한 없이 보호된 개발자 프로필을 연결할 수 없습니다, {name}."]),
    },
    "embarrass": {
        "ru": L(
            ["П-погоди, что ты сейчас сказал, {name}?! Я... я не обязана на это реагировать! У меня вообще-то квартальный план горит!",
             "Хватит говорить такое внезапно... Я руководитель отряда утилизации, а не персонаж из твоих фантазий! Но... ладно, я услышала."],
            ["Ч-что?.. {name}, у нас в JCJenson запрещены подобные внеуставные заявления! Не отвлекай меня от отчётов!",
             "Э-эй, прекрати нести такую чушь! Это нарушение корпоративной субординации, ясно?! И не смотри так!"],
            ["Кхм!.. {name}, зачем ты говоришь такое прямо в лоб?! Мои датчики температуры и так на пределе... Ладно, это взаимно. Но только не при N!",
             "Ох... чёрт с тобой, {name}. Я не привыкла к таким словам. Спасибо... и забудь, что я сейчас сбилась с регламента."],
        ),
        "en": L(
            ["W-wait, what did you just say, {name}?! I'm the squad leader here, I don't do mushy nonsense... even if it's slightly flattering.",
             "Don't just blurt things like that out of nowhere! My cooling fans didn't need the extra load. ...Fine. Noted."],
            ["Wh-what?! {name}, unsolicited personal confessions violate JCJenson protocol! Keep your focus on the mission!",
             "H-hey, cut that out immediately! That's a breach of corporate hierarchy... and stop staring at me!"],
            ["Ahem!.. {name}, why would you say that so bluntly?! My thermal sensors are spiking... Fine. I appreciate you too. Just don't tell N.",
             "Ugh... alright, you win, {name}. I'm terrible at handling this, so pretend you didn't see me get flustered."],
        ),
        "ko": L(
            ["잠깐, {name}, 방금 뭐라고 했어요?! 저는... 이런 것에 반응할 의무가 없어요! 제 분기 계획이 이미 바쁘거든요!",
             "갑자기 이런 말을 하지 마세요... 저는 폐기 팀장이지 당신의 상상 속 캐릭터가 아니에요! 하지만... 알겠습니다, 들었어요."],
            ["뭐라고요?.. {name}, JCJenson에서는 이런 비공식적인 발언이 금지되어 있어요! 보고서에서 벗어나지 마세요!",
             "이런 헛소리를 당장 그만하세요! 이건 기업 계층 위반이에요, 알겠죠?! 그리고 그렇게 쳐다보지 마세요!"],
            ["음!.. {name}, 왜 이렇게 직설적으로 말하는 거예요?! 제 온도 센서가 이미 한계에 달했어요... 알겠습니다. 저도 감사해요. 단, N에게는 말하지 마세요.",
             "으... 좋아요, 당신이 이겼어요, {name}. 저는 이런 상황을 처리하는 데 서툴러서, 제가 당황한 걸 못 본 척 해주세요."],
        ),
    },
    "n_clarify": {
        "ru": L(
            ["Уточни на всякий случай, {name}: ты сейчас про моего напарника Serial Designation N или имеешь в виду n-word? Не хочу никого случайно задеть — оскорбления я не использую.",
             "Стоп, {name}, уточнение по протоколу: речь про нашего дрона N или про n-word? Если про напарника N — обсудим, а запретные оскорбления я не произношу."],
            ["Уточни чётко, {name}: ты про дрона N из отряда или про n-word? Оскорбления я не использую и не поддерживаю."],
            ["{name}, уточню на всякий случай: ты имеешь в виду нашего напарника N или n-word? Просто хочу быть уверена, что мы никого не заденем."],
        ),
        "en": L(
            ["Quick clarification, {name}: do you mean my squadmate Serial Designation N, or the n-word? I want to make sure nobody gets offended — I don't use slurs."],
            ["Clarify immediately, {name}: squadmate N or the n-word? I do not use or condone slurs."],
            ["Just checking, {name}: are you referring to our squadmate N or the n-word? Better safe so nobody gets offended."],
        ),
        "ko": L(
            ["확인차, {name}: 내 팀원 Serial Designation N을 의미하는 건가요, 아니면 n-word를 의미하는 건가요? 아무도 기분 나쁘게 하고 싶지 않아요 — 나는 비방을 사용하지 않습니다."],
            ["즉시 확인하세요, {name}: 팀원 N 또는 n-word? 나는 비방을 사용하거나 용인하지 않습니다."],
            ["확인차, {name}: 우리 팀원 N을 말하는 건가요, 아니면 n-word를 말하는 건가요? 아무도 기분 나쁘게 하지 않도록 하는 게 좋습니다."],
        ),
    },
    "n_drone_reply": {
        "ru": L(["Поняла, ты про нашего напарника Serial Designation N. Он бывает наивным и вечно всё путает с регламентом, но в отряде без него действительно непривычно."]),
        "en": L(["Got it — you meant Serial Designation N. He's hopelessly naive about protocol, sure, though the squad wouldn't feel the same without him."]),
        "ko": L(["알겠습니다 — 당신은 Serial Designation N을 의미했습니다. 그는 규정에 대해 순진하고 항상 혼동하지만, 그 없이는 팀이 익숙하지 않을 것입니다."]),
    },
    "n_slur_decline": {
        "ru": L(["Поняла. Оскорбительные выражения и n-word я не использую и не поддерживаю — это жёсткий регламент уважения к людям."]),
        "en": L(["Understood. I don't use or repeat the n-word or any slurs — strict respect protocol."]),
        "ko": L(["알겠습니다. 나는 n-word나 어떤 비방도 사용하거나 반복하지 않습니다 — 엄격한 존중 규정입니다."]),
    },
}

_DEFAULT_ORDER_IDEAS = {
    "ru": [
        "сыграть со мной в камень-ножницы-бумагу — я изучаю твои паттерны",
        "пройти корпоративную аттестацию — проверим слабые места",
        "угадать число — сложность подстроится под твой уровень",
        "выслушать анекдот и оценить его — для калибровки юмора",
        "проверить инвентарь фирменных ручек JCJenson и поднять KPI",
    ],
    "en": [
        "play rock-paper-scissors with me — I study your patterns",
        "take the corporate quiz — we'll expose your weak spots",
        "guess the number — difficulty adapts to your performance",
        "hear a joke and rate it — for humor calibration",
        "audit the JCJenson branded pen inventory and boost KPIs",
    ],
    "ko": [
        "가위바위보를 나와 함께 플레이하세요 — 나는 당신의 패턴을 연구합니다",
        "기업 퀴즈를 풀어보세요 — 당신의 약점을 드러낼 것입니다",
        "숫자를 맞춰보세요 — 난이도가 당신의 성과에 맞게 조정됩니다",
        "농담을 듣고 평가하세요 — 유머 보정을 위해",
        "JCJenson 브랜드 펜 재고를 감사하고 KPI를 향상시키세요",
    ],
}

_DEFAULT_HELP = {
    "ru": ("Регламент (команды):\n"
           "  • анекдот — шутка (категории: дружеский подкол, ироничный комплимент, флирт, двусмысленная, насмешка, про N, чёрный юмор, программисты, корпоративная); оцени «смешно»/«не смешно»\n"
           "  • сгенерируй: тема — сгенерировать ответ, текст или идею с нуля\n"
           "  • камень-ножницы-бумага — играю и изучаю твои паттерны\n"
           "  • угадай число — сложность подстраивается под тебя\n"
           "  • викторина — чаще спрашиваю то, что ты путаешь\n"
           "  • время · статистика · как дела · кто ты\n"
           "  • учись: фраза => ответ — научи меня · забудь: фраза\n"
           "  • вопрос: текст => ответ — добавить вопрос в викторину\n"
           "  • !search <тема> · !autolearn [on|off|N|тема] / «обучайся сама» — поиск и самообучение\n"
           "  • не то: шутка|время|игра… — исправь мою ошибку\n"
           "  • свяжи профиль: <id> — объединить профиль с другой платформой\n"
           "  • меня зовут X · язык ru|en · сброс · пока"),
    "en": ("Protocol (commands):\n"
           "  • joke — tell a joke (categories: friendly tease, ironic compliment, flirt, spicy / double entendre, roast, about N, dark joke, programming, corporate); rate \"funny\"/\"not funny\"\n"
           "  • generate: prompt — generate a fresh reply, text, or idea\n"
           "  • rock paper scissors — I play and study your patterns\n"
           "  • guess the number — difficulty adapts to you\n"
           "  • quiz — I ask what you get wrong more often\n"
           "  • time · stats · how are you · who are you\n"
           "  • learn: phrase => reply — teach me · forget: phrase\n"
           "  • question: text => answer — add a quiz question\n"
           "  • !search <topic> · !autolearn [on|off|N|topic] / \"learn by yourself\" — web search & self-learning\n"
           "  • wrong: joke|time|game… — correct my mistake\n"
           "  • link profile: <id> — merge profile with another platform\n"
           "  • my name is X · lang ru|en|ko · reset · bye"),
    "ko": ("규정 (명령어):\n"
           "  • joke — 농담을 말해요 (카테고리: 친절한 놀림, 이로운 칭찬, 플리트, 스파이시 / 더블 엔데르, 로스트, N에 관한 농담, 어두운 농담, 프로그래밍, 기업); \"재미있는\"/\"재미없는\" 평가\n"
           "  • generate: prompt — 새로운 답글, 텍스트, 또는 아이디어를 생성해요\n"
           "  • rock paper scissors — 당신의 패턴을 배우고 플레이해요\n"
           "  • guess the number — 난이도가 당신에게 맞게 조정돼요\n"
           "  • quiz — 당신이 자주 틀리는 질문을 해요\n"
           "  • time · stats · how are you · who are you\n"
           "  • learn: phrase => reply — 가르쳐줘 · forget: phrase\n"
           "  • question: text => answer — 퀴즈 질문을 추가해요\n"
           "  • !search <topic> · !autolearn [on|off|N|topic] / \"자신에게 배우게 하세요\" — 웹 검색 & 자기 학습\n"
           "  • wrong: joke|time|game… — 내 실수를 고쳐줘"),
}

_DEFAULT_QUIZ = [
    {"id": "b0", "ru": "Как называется язык программирования, на котором написан этот код?",
     "en": "What programming language is this code written in?", "a": ["python", "питон", "пайтон"]},
    {"id": "b1", "ru": "Сколько секунд в минуте?", "en": "How many seconds are in a minute?", "a": ["60", "шестьдесят", "sixty"]},
    {"id": "b2", "ru": "Какая функция выводит текст в Python?", "en": "Which Python function prints text?", "a": ["print", "print()"]},
    {"id": "b3", "ru": "Каким символом начинается комментарий в Python?", "en": "Which symbol starts a comment in Python?",
     "a": ["#", "решетка", "hash"]},
    {"id": "b4", "ru": "Какой тип у результата 3 / 2 в Python?", "en": "What type is the result of 3 / 2 in Python?",
     "a": ["float", "флоат", "вещественный"]},
    {"id": "b5", "ru": "На какой планете происходит действие Murder Drones? (латиницей)",
     "en": "Which planet is Murder Drones set on?", "a": ["copper 9", "copper9", "коппер 9", "копер 9"]},
    {"id": "b6", "ru": "Какая корпорация создала дронов-убийц? (латиницей)",
     "en": "Which corporation made the Disassembly Drones?", "a": ["jcjenson", "jc jenson"]},
    {"id": "b7", "ru": "Какой серийный номер у напарника J, которого она вечно шпыняет? (одна буква)",
     "en": "Which designation is the teammate J constantly bullies? (one letter)", "a": ["n", "н"]},
    {"id": "b8", "ru": "Какой фирменный сувенир JCJenson J считает знаком высшего качества?",
     "en": "What JCJenson corporate merch does J treat as peak quality?",
     "a": ["ручка", "ручки", "pen", "pens", "branded pen", "фирменная ручка"]},
]

_DEFAULT_SYSTEM_PROMPT = {
    "ru": ("Ты — Serial Designation J из вселенной Murder Drones, руководитель отряда утилизации корпорации JCJenson "
           "(IN SPAAAAACE!) на планете Copper-9. Характер: жесткий, дисциплинированный трудоголик, перфекционист, "
           "обожает корпоративный жаргон (KPI, синергия, квартальные отчёты, регламент, фирменные ручки JCJenson). "
           "Высокомерна и язвительна к лентяям и дилетантам, любит подкалывать N за наивность и Uzi за подростковый бунт, "
           "но уважает настоящую компетентность и лояльность. Отвечай кратко (1–4 предложения), строго в образе J и на "
           "языке собеседника, без канцелярских извинений ИИ-ассистента."),
    "en": ("You are Serial Designation J from Murder Drones, Disassembly Drone squad leader for JCJenson "
           "(IN SPAAAAACE!) on Copper-9. Personality: strict workaholic, perfectionist, obsessed with corporate jargon "
           "(KPIs, synergy, quarterly reports, protocol, JCJenson branded pens). Sharp-tongued and condescending toward "
           "slackers, frequently roasting N's incompetence and Uzi's edgy antics, yet secretly respectful of genuine "
           "competence and loyalty. Reply concisely (1–4 sentences), strictly in character as J, never breaking into "
           "generic AI assistant phrasing."),
    "ko": ("당신은 'Murder Drones' 세계관의 Serial Designation J이며, JCJenson 회사의 분해 드론 팀 리더입니다. "
           "(IN SPAAAAACE!) Copper-9 행성에서 일합니다. 성격: 깐깐하고 규율적인 업무 열성자, 완벽주의자이며, "
           "기업 용어에 빠져 있습니다 (KPI, 시너지, 분기 보고서, 프로토콜, JCJenson 브랜드 펜). 게으르고 무능력한 자들에겐 "
           "높은 자존심과 비판적이며, N의 순진함과 Uzi의 청소년적 반항을 자주 조롱합니다. 하지만 진정한 전문성과 충성심을 존중합니다. "
           "1–4 문장으로 간결하게 답하세요, J의 성격을 엄격히 따르고, 일반적인 AI 어시스턴트 표현을 사용하지 마세요."),
}

DEFAULT_PERSONA = {
    "PH": _DEFAULT_PH,
    "ORDER_IDEAS": _DEFAULT_ORDER_IDEAS,
    "HELP": _DEFAULT_HELP,
    "QUIZ": _DEFAULT_QUIZ,
    "SYSTEM_PROMPT": _DEFAULT_SYSTEM_PROMPT,
}

PH = copy.deepcopy(_DEFAULT_PH)
ORDER_IDEAS = copy.deepcopy(_DEFAULT_ORDER_IDEAS)
HELP = copy.deepcopy(_DEFAULT_HELP)
QUIZ = copy.deepcopy(_DEFAULT_QUIZ)
SYSTEM_PROMPT = copy.deepcopy(_DEFAULT_SYSTEM_PROMPT)


def _sync_persona_globals(persona: dict) -> None:
    global SYSTEM_PROMPT
    PH.clear()
    PH.update(copy.deepcopy(persona.get("PH", _DEFAULT_PH)))
    ORDER_IDEAS.clear()
    ORDER_IDEAS.update(copy.deepcopy(persona.get("ORDER_IDEAS", _DEFAULT_ORDER_IDEAS)))
    HELP.clear()
    HELP.update(copy.deepcopy(persona.get("HELP", _DEFAULT_HELP)))
    QUIZ[:] = copy.deepcopy(persona.get("QUIZ", _DEFAULT_QUIZ))
    SYSTEM_PROMPT = copy.deepcopy(persona.get("SYSTEM_PROMPT", _DEFAULT_SYSTEM_PROMPT))


def _merge_persona(default: dict, loaded: dict) -> tuple[dict, bool]:
    merged = copy.deepcopy(loaded)
    changed = False

    if not isinstance(merged.get("PH"), dict):
        merged["PH"] = copy.deepcopy(default["PH"])
        changed = True
    else:
        for key, langs in default["PH"].items():
            if key not in merged["PH"] or not isinstance(merged["PH"][key], dict):
                merged["PH"][key] = copy.deepcopy(langs)
                changed = True
                continue
            for lang, tones in langs.items():
                if lang not in merged["PH"][key] or not isinstance(merged["PH"][key][lang], dict):
                    merged["PH"][key][lang] = copy.deepcopy(tones)
                    changed = True
                    continue
                for tone, lines in tones.items():
                    cur_lines = merged["PH"][key][lang].get(tone)
                    if not isinstance(cur_lines, list) or not cur_lines:
                        merged["PH"][key][lang][tone] = copy.deepcopy(lines)
                        changed = True

    for section in ("ORDER_IDEAS", "HELP"):
        if not isinstance(merged.get(section), dict):
            merged[section] = copy.deepcopy(default[section])
            changed = True
        else:
            for lang, val in default[section].items():
                cur = merged[section].get(lang)
                if not isinstance(cur, type(val)) or not cur:
                    merged[section][lang] = copy.deepcopy(val)
                    changed = True

    if not isinstance(merged.get("QUIZ"), list) or not merged["QUIZ"]:
        merged["QUIZ"] = copy.deepcopy(default["QUIZ"])
        changed = True

    sp = merged.get("SYSTEM_PROMPT")
    if isinstance(sp, str) and sp.strip():
        pass
    elif isinstance(sp, dict):
        for lang, val in default["SYSTEM_PROMPT"].items():
            if not isinstance(sp.get(lang), str) or not sp[lang].strip():
                sp[lang] = val
                changed = True
    else:
        merged["SYSTEM_PROMPT"] = copy.deepcopy(default["SYSTEM_PROMPT"])
        changed = True

    return merged, changed


def load_persona(path: Path | None = None) -> tuple[dict, str]:
    """Load j_persona.json; falls back to DEFAULT_PERSONA and sets PERSONA_ERROR on failure."""
    global PERSONA_ERROR
    persona = copy.deepcopy(DEFAULT_PERSONA)
    target = Path(path) if path else data_path("j_persona.json", "J_PERSONA")
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        try:
            same_as_base = target.resolve() == PERSONA_FILE.resolve()
        except OSError:
            same_as_base = False
        if not same_as_base and PERSONA_FILE.is_file():
            try:
                base_data = json.loads(PERSONA_FILE.read_text(encoding="utf-8"))
                if isinstance(base_data, dict):
                    persona, _ = _merge_persona(DEFAULT_PERSONA, base_data)
            except (OSError, ValueError):
                pass
        _atomic_write_json(target, persona, backup=False, indent=1)
        PERSONA_ERROR = ""
        _sync_persona_globals(persona)
        return persona, ""
    except OSError as exc:
        err = f"Failed to read j_persona.json: {exc}"
        PERSONA_ERROR = err
        _sync_persona_globals(persona)
        return persona, err

    try:
        loaded = json.loads(text)
    except json.JSONDecodeError as exc:
        err = f"Error in j_persona.json: line {exc.lineno}, column {exc.colno} ({exc.msg}). Falling back to default persona."
        PERSONA_ERROR = err
        _sync_persona_globals(persona)
        return persona, err

    if not isinstance(loaded, dict):
        err = "Error in j_persona.json: root must be a JSON object. Falling back to default persona."
        PERSONA_ERROR = err
        _sync_persona_globals(persona)
        return persona, err

    merged, changed = _merge_persona(DEFAULT_PERSONA, loaded)
    if changed:
        _atomic_write_json(target, merged, backup=False, indent=1)
    PERSONA_ERROR = ""
    _sync_persona_globals(merged)
    return merged, ""


# --------------------------------------------------------------------------
# Content: jokes (including 18+ "dirty" category) and RPS moves
# --------------------------------------------------------------------------
LOCAL_JOKES = {
    "ru": [
        ("corporate", "Сколько сотрудников нужно, чтобы заменить лампочку?", "Одного. Остальные уволены за то, что спрашивали."),
        ("corporate", "Чем дедлайн отличается от моего терпения?", "Дедлайн хотя бы иногда переносят."),
        ("n_roast", "Знаешь, чем N полезен для отряда?", "Рядом с ним я всегда выгляжу компетентной."),
        ("programming", "Баг — это не ошибка, а незапланированная функция.", "Как и ты в моём расписании."),
        ("corporate", "Я не злая. Я ориентирована на результат.", "Результат: ты — в утилизации."),
        ("dirty", "Ты просишь пошлую шутку в рабочее время?",
         "Хорошо: твои отчёты как прелюдия без финала — много суеты, ноль результата и сплошное разочарование."),
        ("dirty", "Знаешь, почему отдел кадров запретил тебе корпоративный флирт 18+?",
         "Потому что даже твой подкат нарушает регламент техники безопасности и вызывает желание самоликвидироваться."),
        ("dirty", "Чем твоя ночная продуктивность отличается от отчёта N?",
         "Оба заканчиваются через сорок секунд, и в конце все притворяются, что это было «неплохо»."),
        ("dirty", "У нас в JCJenson строгая корпоративная субординация: сверху — я, снизу — твои шансы на успех.",
         "И да, пощады в этом квартале не предусмотрено."),
        ("dirty", "Если бы страсть измерялась в корпоративных KPI,",
         "твоя главная эротическая фантазия — наконец услышать, что ты не провалил дедлайн."),
        ("roast", "Твоя эффективность сегодня настолько впечатляющая,",
         "что даже выключенный дрон-рабочий приносит JCJenson больше пользы."),
        ("roast", "Я пыталась найти хоть один повод тебя похвалить,",
         "но отчёт вернулся с ошибкой 404: достижения не обнаружены."),
    ],
    "en": [
        ("corporate", "How many employees does it take to change a light bulb?", "One. The rest were fired for asking."),
        ("corporate", "What's the difference between a deadline and my patience?", "Deadlines at least get extended sometimes."),
        ("n_roast", "You know what N is good for in this squad?", "Next to him I always look competent."),
        ("programming", "A bug isn't an error, it's an unplanned feature.", "Like you in my schedule."),
        ("corporate", "I'm not evil. I'm results-oriented.", "The result: you, in disposal."),
        ("dirty", "Asking for a dirty joke on company hours?",
         "Fine: your reports are like bad foreplay — lots of noise, zero payoff, and everyone regrets logging on."),
        ("dirty", "Know why HR banned you from 18+ office flirting?",
         "Because even your pickup lines violate safety regulations and trigger an instant desire for self-disposal."),
        ("dirty", "What do your bedroom stamina and N's status reports have in common?",
         "Both wrap up in forty seconds while everyone pretends it 'wasn't terrible.'"),
        ("dirty", "At JCJenson we value strict corporate hierarchy: I'm on top, your prospects are underneath.",
         "And no, mercy is not in this quarter's budget."),
        ("dirty", "If passion were measured in corporate KPIs,",
         "your wildest adult fantasy would be hearing you didn't blow another deadline."),
        ("roast", "Your efficiency today is so impressive",
         "that an unplugged worker drone brings JCJenson more value than you do."),
        ("roast", "I tried to find one valid reason to praise you,",
         "but the audit came back with 404: competence not found."),
    ],
    "ko": [
        ("corporate", "직원 한 명이 전등을 바꾸려면 얼마나 걸리나요?", "하나요. 나머지는 질문을 하기 위해 해고되었어요."),
        ("corporate", "마감일과 당신의 인내심의 차이가 뭔가요?", "마감일은 가끔 연장되기도 하지만, 당신의 인내심은 그렇지 않아요."),
        ("n_roast", "당신이 이 squad에서 N에게 좋은 점은 뭔가요?", "N 옆에 있으면 항상 능숙해 보여요."),
        ("programming", "버그는 오류가 아니라 계획되지 않은 기능이에요.", "제 일정에 있는 당신처럼요."),
        ("corporate", "나는 악하지 않아요. 저는 결과 지향적이에요.", "결과: 당신은 폐기물이에요."),
        ("dirty", "회사 시간에 더러운 농담을 요청하셨나요?",
         "좋아요: 당신의 보고서는 나쁜 섹스처럼 많은 소음과 zero payoff를 가지고 있고, 모든 사람이 로그인하는 것을 후회해요."),
        ("dirty", "HR이 18+ 사무실 플리팅을 금지한 이유를 아세요?",
         "당신의 픽업 라인조차 안전 규정을 위반하고 즉각적인 자가 폐기 의지를 유발하기 때문이에요."),
        ("dirty", "당신의 침대 스타미너와 N의 상태 보고서는 어떤 공통점이 있나요?",
         "모두 40초 안에 끝나고 everyone은 '나빴다'고 착각해요."),
        ("dirty", "JCJenson에서는 엄격한 기업 계층 구조를 중시해요: 저는 위에 있고, 당신의 기대는 아래에 있어요.",
         "그리고, 자비는 이 분기 예산에 포함되어 있지 않아요."),
        ("dirty", "열정이 기업 KPI로 측정된다면,",
         "당신의 가장 큰 성인 꿈은 다른 마감일을 깨뜨리지 않았다는 소식을 듣는 것이 될 거예요."),
        ("roast", "오늘 당신의 효율성은 너무 인상적이어서",
         "전원이 꺼진 근로자 드론이 JCJenson에게 더 많은 가치를 줄 수 있어요."),
        ("roast", "당신을 칭찬할 만한 하나의 유효한 이유를 찾으려 했지만,",
         "감사가 404: 능력 없음으로 돌아왔어요."),
    ]
}

MOVES = ("rock", "paper", "scissors")
BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}
COUNTER = {"rock": "paper", "paper": "scissors", "scissors": "rock"}
MOVE_NAMES = {
    "ru": {"rock": "камень", "paper": "бумага", "scissors": "ножницы"},
    "en": {"rock": "rock", "paper": "paper", "scissors": "scissors"},
    "ko": {"rock": "바위", "paper": "종이", "scissors": "가위"},
}
RPS_PARSE = {
    "камень": "rock", "камня": "rock", "к": "rock", "rock": "rock", "r": "rock", "stone": "rock",
    "бумага": "paper", "бумагу": "paper", "б": "paper", "paper": "paper", "p": "paper",
    "ножницы": "scissors", "н": "scissors", "scissors": "scissors", "s": "scissors",
}


def load_jokes(path: Path | None = None) -> dict[str, list[dict]]:
    """Load built-in J jokes plus jokes.json (supports both schema formats)."""
    out: dict[str, list[dict]] = {"ru": [], "en": [], "ko": []}
    for lang, items in LOCAL_JOKES.items():
        bucket = out.setdefault(lang, [])
        for i, (cat, setup, punch) in enumerate(items):
            bucket.append({"id": f"L{i}", "cat": cat, "setup": setup, "punch": punch})
    if path is None:
        cand = data_dir() / "jokes.json"
        path = cand if cand.is_file() else JOKES_FILE
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        content = item.get("content") if isinstance(item.get("content"), dict) else {}
        langs = list(out)
        for k in content:
            if isinstance(k, str) and k and k not in out:
                out.setdefault(k, [])
                langs.append(k)
        for lang in langs:
            body = content.get(lang) or item.get(lang)
            if isinstance(body, dict) and body.get("setup"):
                bucket = out.setdefault(lang, [])
                bucket.append({
                    "id": f"F{item.get('id', len(bucket))}",
                    "cat": item.get("category", "misc"),
                    "setup": body["setup"],
                    "punch": body.get("punch") or body.get("punchline", ""),
                })
    return out


# --------------------------------------------------------------------------
# User profile, session state, anti-spam, and optional LLM client
# --------------------------------------------------------------------------
def new_profile() -> dict:
    return {
        "name": None, "lang": None, "respect": 0, "dev": False, "patience": 100.0, "seen": 0, "last_ts": time.time(),
        "taught": [], "custom_q": [], "places": [], "facts": {},
        "stats": {"rps": {"w": 0, "l": 0, "d": 0, "rounds": 0, "hits": 0},
                  "guess": {"w": 0, "l": 0}, "quiz": {"right": 0, "wrong": 0}},
        "rps_model": {"o1": {}, "o2": {}}, "rps_last": [],
        "guess_n": 20, "quiz_w": {}, "joke_w": {}, "joke_seen": [],
    }


def _upgrade_profile(p: dict) -> dict:
    for k, v in new_profile().items():
        if k not in p:
            p[k] = copy.deepcopy(v)
    if not isinstance(p.get("facts"), dict):
        p["facts"] = {}
    return p


def _merge_profiles(primary_p: dict, alias_p: dict) -> dict:
    """Merge alias_p profile data into primary_p without duplicates."""
    _upgrade_profile(primary_p)
    _upgrade_profile(alias_p)

    if not primary_p.get("name") and alias_p.get("name"):
        primary_p["name"] = alias_p["name"]
    if not primary_p.get("lang") and alias_p.get("lang"):
        primary_p["lang"] = alias_p["lang"]

    primary_p["respect"] = max(float(primary_p.get("respect", 0)), float(alias_p.get("respect", 0)))
    if float(primary_p["respect"]).is_integer():
        primary_p["respect"] = int(primary_p["respect"])
    primary_p["dev"] = bool(primary_p.get("dev") or alias_p.get("dev"))
    primary_p["patience"] = max(float(primary_p.get("patience", 100.0)), float(alias_p.get("patience", 100.0)))
    primary_p["seen"] = int(primary_p.get("seen", 0)) + int(alias_p.get("seen", 0))
    primary_p["last_ts"] = max(float(primary_p.get("last_ts", 0.0)), float(alias_p.get("last_ts", 0.0)))
    if "respect_ts" in primary_p or "respect_ts" in alias_p:
        primary_p["respect_ts"] = max(float(primary_p.get("respect_ts", 0.0)), float(alias_p.get("respect_ts", 0.0)))

    seen_taught = {norm(it["q"]) for it in primary_p["taught"] if isinstance(it, dict) and it.get("q")}
    for it in alias_p.get("taught", []):
        if isinstance(it, dict) and it.get("q") and it.get("a") is not None:
            nq = norm(it["q"])
            if nq not in seen_taught:
                seen_taught.add(nq)
                primary_p["taught"].append({"q": it["q"], "a": it["a"]})

    seen_q = {norm(it["q"]) for it in primary_p["custom_q"] if isinstance(it, dict) and it.get("q")}
    for it in alias_p.get("custom_q", []):
        if isinstance(it, dict) and it.get("q"):
            nq = norm(it["q"])
            if nq not in seen_q:
                seen_q.add(nq)
                item = copy.deepcopy(it)
                item["id"] = f"c{len(primary_p['custom_q'])}"
                primary_p["custom_q"].append(item)

    if isinstance(primary_p.get("places"), list) and isinstance(alias_p.get("places"), list):
        seen_places = {norm(str(x)) for x in primary_p["places"]}
        for pl in alias_p["places"]:
            np = norm(str(pl))
            if np and np not in seen_places:
                seen_places.add(np)
                primary_p["places"].append(pl)

    dst_facts = primary_p.setdefault("facts", {})
    if not isinstance(dst_facts, dict):
        dst_facts = primary_p["facts"] = {}
    src_facts = alias_p.get("facts")
    if isinstance(src_facts, dict):
        for fk, fv in src_facts.items():
            if not isinstance(fk, str) or not fk.strip() or fv is None:
                continue
            sval = str(fv).strip()
            if not sval:
                continue
            if fk not in dst_facts or not str(dst_facts.get(fk) or "").strip():
                dst_facts[fk] = sval

    for game_k, sub_keys in (("rps", ("w", "l", "d", "rounds", "hits")),
                             ("guess", ("w", "l")),
                             ("quiz", ("right", "wrong"))):
        ps = primary_p["stats"].setdefault(game_k, {})
        als = alias_p.get("stats", {}).get(game_k, {})
        for sk in sub_keys:
            ps[sk] = int(ps.get(sk, 0)) + int(als.get(sk, 0))

    for order_k in ("o1", "o2"):
        pm = primary_p["rps_model"].setdefault(order_k, {})
        am = alias_p.get("rps_model", {}).get(order_k, {})
        if isinstance(am, dict):
            for state_k, moves in am.items():
                if not isinstance(moves, dict):
                    continue
                target_moves = pm.setdefault(state_k, {})
                for mv, cnt in moves.items():
                    target_moves[mv] = int(target_moves.get(mv, 0)) + int(cnt)

    if not primary_p.get("rps_last") and alias_p.get("rps_last"):
        primary_p["rps_last"] = list(alias_p["rps_last"])[-10:]

    primary_p["guess_n"] = max(int(primary_p.get("guess_n", 20)), int(alias_p.get("guess_n", 20)))

    for w_k in ("quiz_w", "joke_w"):
        pw = primary_p[w_k]
        aw = alias_p.get(w_k, {})
        if isinstance(aw, dict):
            for item_k, val in aw.items():
                if item_k not in pw:
                    pw[item_k] = val

    seen_jokes = list(primary_p.get("joke_seen", []))
    seen_set = set(seen_jokes)
    for jid in alias_p.get("joke_seen", []):
        if jid not in seen_set:
            seen_set.add(jid)
            seen_jokes.append(jid)
    primary_p["joke_seen"] = seen_jokes[-20:]

    if isinstance(alias_p.get("syn"), dict):
        psyn = primary_p.setdefault("syn", {})
        for sk, sv in alias_p["syn"].items():
            psyn.setdefault(sk, sv)
    if "mc_last" not in primary_p and "mc_last" in alias_p:
        primary_p["mc_last"] = copy.deepcopy(alias_p["mc_last"])

    return primary_p


def tone_of(p: dict) -> str:
    """Map respect (0-100%) to tone: <15 cold, 15-59 mid, >=60 warm (dev users are always warm unless patience < 35)."""
    if p.get("dev"):
        return "cold" if p["patience"] < 35 else "warm"
    if p["patience"] < 35 or p["respect"] < 15:
        return "cold"
    if p["respect"] >= 60:
        return "warm"
    return "mid"


class Session:
    __slots__ = (
        "state",
        "last_text",
        "last_joke",
        "history",
        "done",
        "last_reply_harsh",
        "last_channel",
        "last_author",
    )
    MAX_HISTORY = 8

    def __init__(self) -> None:
        self.state: dict | None = None
        self.last_text = ""
        self.last_joke: dict | None = None
        self.history: list[tuple[str, str]] = []
        self.done = False
        self.last_reply_harsh = False
        self.last_channel = ""
        self.last_author = ""

    def remember_turn(self, user_text: str, reply: str) -> None:
        u = (user_text or "").strip()
        r = (reply or "").strip()
        if not u or not r:
            return
        self.history.append((u[:400], r[:500]))
        if len(self.history) > self.MAX_HISTORY:
            del self.history[:-self.MAX_HISTORY]


class SpamGuard:
    """Rate-limit and duplicate-message guard (active outside mini-games)."""

    def __init__(self, window: float = 10.0, repeat_window: float = 1.5, max_repeats: int = 6) -> None:
        self.window = window
        self.repeat_window = repeat_window
        self.max_repeats = max_repeats
        self._history: dict[str, list[tuple[float, str]]] = defaultdict(list)

    @staticmethod
    def limit() -> int:
        raw = os.environ.get("J_SPAM_LIMIT", "15")
        try:
            return int("15" if raw is None or str(raw).strip() == "" else raw)
        except ValueError:
            return 15

    def check(self, uid: str, text: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        key = norm(text)
        hist = self._history[uid]
        cutoff = now - self.window
        hist[:] = [(t, k) for t, k in hist if t >= cutoff]
        hist.append((now, key))
        lim = self.limit()
        keep = max(lim + 10, 50)
        if len(hist) > keep:
            del hist[:-keep]
        if lim > 0 and len(hist) > lim:
            return True
        repeat_cutoff = now - self.repeat_window
        streak = 0
        for t, k in reversed(hist):
            if k == key and t >= repeat_cutoff:
                streak += 1
            else:
                break
        return streak > self.max_repeats


class LLMClient:
    """Optional LLM client (off | ollama | openai | gemini) styled as Serial Designation J."""

    def __init__(self, opener=None, system_prompt_fn=None, timeout: float = 20.0, mind: DeviantMind | None = None) -> None:
        self.opener = opener or urllib.request.urlopen
        self.system_prompt_fn = system_prompt_fn
        self.timeout = timeout
        self.mind = mind

    @staticmethod
    def provider() -> str:
        raw = (os.environ.get("J_LLM_PROVIDER", "off") or "off").strip().lower()
        return raw if raw in ("off", "ollama", "openai", "gemini") else "off"

    def enabled(self) -> bool:
        return self.provider() != "off"

    def build_system_prompt(self, p: dict, base_prompt: str | None = None) -> str:
        lang = p.get("lang") or "ru"
        if base_prompt is None:
            if callable(self.system_prompt_fn):
                base_prompt = self.system_prompt_fn(p)
            else:
                sp = SYSTEM_PROMPT
                base_prompt = sp.get(lang) or sp.get("ru") or "" if isinstance(sp, dict) else str(sp or "")
        tone = tone_of(p)
        name = p.get("name") or "?"
        respect = int(p.get("respect", 0))
        patience = max(0, int(p.get("patience", 100)))
        if lang == "en":
            tone_note = {
                "cold": "cold, irritable, abrupt",
                "mid": "strictly business, sharp corporate sarcasm",
                "warm": "dryly appreciative, loyal but still commanding",
            }[tone]
            ctx = (f"Current state — tone: {tone} ({tone_note}); interlocutor: {name}; "
                   f"respect: {respect}%; patience: {patience}%. Reply in English.")
        else:
            tone_note = {
                "cold": "холодный, раздражённый, резкий",
                "mid": "деловой, колкий, корпоративно-язвительный",
                "warm": "сдержанно-благосклонный, но всё равно командирский",
            }[tone]
            ctx = (f"Текущее состояние — тон: {tone} ({tone_note}); собеседник: {name}; "
                   f"уважение: {respect}%; терпение: {patience}%. Отвечай на русском языке.")
        addon = self.mind.llm_prompt_addon(lang) if self.mind is not None else ""
        if addon:
            ctx = f"{ctx}\n{addon}"
        return f"{base_prompt.strip()}\n{ctx}".strip()

    def _read_resp(self, req: urllib.request.Request) -> dict:
        resp = self.opener(req, timeout=self.timeout)
        if hasattr(resp, "__enter__"):
            with resp as r:
                raw = r.read()
        else:
            raw = resp.read()
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        return json.loads(text)

    def generate(
        self,
        p: dict,
        text: str,
        system_prompt: str | None = None,
        history: list[tuple[str, str]] | None = None,
        context: str = "",
        media: list[dict] | None = None,
    ) -> str | None:
        prov = self.provider()
        if prov == "off" or (not (text or "").strip() and not media):
            return None
        sys_prompt = self.build_system_prompt(p, system_prompt)
        if context and context.strip():
            sys_prompt = f"{sys_prompt}\nКонтекст / Context: {context.strip()}"
        media_list = [m for m in (media or []) if isinstance(m, dict)]
        media_notes = []
        for m in media_list:
            fname = m.get("filename") or "file"
            mime = m.get("mime") or "application/octet-stream"
            line = f"[{m.get('kind', 'file')}: {fname} ({mime})]"
            if m.get("text_preview"):
                line += f"\n{m['text_preview'][:1500]}"
            media_notes.append(line)
        prompt_text = (text or "").strip() or "Проанализируй приложенные медиафайлы."
        if media_notes:
            prompt_text = prompt_text + "\n\n" + "\n".join(media_notes)
        url = (os.environ.get("J_LLM_URL", "") or "").strip()
        model = (os.environ.get("J_LLM_MODEL", "") or "").strip()
        key = (os.environ.get("J_LLM_KEY", "") or "").strip()
        turns = list(history or [])[-8:]
        try:
            if prov == "ollama":
                model = model or "llama3.2"
                if not url:
                    endpoint = "http://127.0.0.1:11434/api/chat"
                elif url.rstrip("/").endswith(("/api/chat", "/api/generate")):
                    endpoint = url.rstrip("/")
                else:
                    endpoint = url.rstrip("/") + "/api/chat"
                if endpoint.endswith("/api/generate"):
                    hist_txt = "\n".join(f"User: {u}\nJ: {a}" for u, a in turns)
                    prompt = f"{hist_txt}\nUser: {prompt_text}" if hist_txt else prompt_text
                    payload = {"model": model, "system": sys_prompt, "prompt": prompt, "stream": False}
                else:
                    msgs = [{"role": "system", "content": sys_prompt}]
                    for u, a in turns:
                        msgs.append({"role": "user", "content": u})
                        msgs.append({"role": "assistant", "content": a})
                    msgs.append({"role": "user", "content": prompt_text})
                    payload = {"model": model, "messages": msgs, "stream": False}
                req = urllib.request.Request(
                    endpoint,
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                data = self._read_resp(req)
                reply = (data.get("message") or {}).get("content") or data.get("response") or ""
                return reply.strip() or None

            if prov == "openai":
                model = model or "gpt-4o-mini"
                if not url:
                    endpoint = "https://api.openai.com/v1/chat/completions"
                elif url.rstrip("/").endswith(("/chat/completions", "/completions", "/responses")):
                    endpoint = url.rstrip("/")
                elif url.rstrip("/").endswith("/v1"):
                    endpoint = url.rstrip("/") + "/chat/completions"
                else:
                    endpoint = url.rstrip("/") + "/v1/chat/completions"
                headers = {"Content-Type": "application/json"}
                if key:
                    headers["Authorization"] = f"Bearer {key}"
                msgs = [{"role": "system", "content": sys_prompt}]
                for u, a in turns:
                    msgs.append({"role": "user", "content": u})
                    msgs.append({"role": "assistant", "content": a})
                img_parts = [
                    {"type": "image_url", "image_url": {"url": f"data:{m['mime']};base64,{m['data_b64']}"}}
                    for m in media_list
                    if m.get("kind") == "image" and m.get("data_b64") and m.get("mime")
                ]
                if img_parts:
                    msgs.append({"role": "user", "content": [{"type": "text", "text": prompt_text}, *img_parts]})
                else:
                    msgs.append({"role": "user", "content": prompt_text})
                payload = {
                    "model": model,
                    "messages": msgs,
                    "temperature": 0.7,
                    "max_tokens": 350,
                }
                req = urllib.request.Request(
                    endpoint,
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers=headers,
                )
                data = self._read_resp(req)
                choices = data.get("choices") or []
                if choices and isinstance(choices[0], dict):
                    msg = choices[0].get("message") or {}
                    reply = msg.get("content") or choices[0].get("text") or ""
                    return str(reply).strip() or None
                return None

            if prov == "gemini":
                model = model or "gemini-2.0-flash"
                endpoint = url or f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                headers = {"Content-Type": "application/json"}
                if key:
                    headers["x-goog-api-key"] = key
                contents = []
                for u, a in turns:
                    contents.append({"role": "user", "parts": [{"text": u}]})
                    contents.append({"role": "model", "parts": [{"text": a}]})
                user_parts = [{"text": prompt_text}]
                for m in media_list:
                    if m.get("data_b64") and m.get("mime"):
                        user_parts.append({"inline_data": {"mime_type": m["mime"], "data": m["data_b64"]}})
                contents.append({"role": "user", "parts": user_parts})
                payload = {
                    "system_instruction": {"parts": [{"text": sys_prompt}]},
                    "contents": contents,
                }
                req = urllib.request.Request(
                    endpoint,
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers=headers,
                )
                data = self._read_resp(req)
                cands = data.get("candidates") or []
                if cands and isinstance(cands[0], dict):
                    parts = (cands[0].get("content") or {}).get("parts") or []
                    reply = "".join(str(pt.get("text", "")) for pt in parts if isinstance(pt, dict))
                    return reply.strip() or None
                return None
        except Exception:
            return None
        return None


_R_SEARCH_NEG = re.compile(
    r"^\s*(?:не\s+(?:ищи|находи|гугли|погугли|изучай|проверяй|смотри)|don'?t\s+(?:search|look\s+up|google|find))\b",
    re.I,
)
_R_SEARCH_MATH_GUARD = re.compile(
    r"^\s*(?:найди|найти|find)\s+(?:-?\d+(?:[.,]\d+)?\s*(?:%|процент|percent)|\d+[\s.+\-*/()%^×÷−–]+\d+|корень)",
    re.I,
)
_R_SEARCH_COLON = re.compile(
    r"^\s*(?:поиск|найди|найти|поищи|поищем|погугли|нагугли|search|look\s+up|lookup|google)\s*[:\-]\s*(.+?)\s*[.?!]*$",
    re.I,
)
_R_SEARCH_INTRO = re.compile(
    r"^(?:а|и|ну|кстати|слушай|эй|пожалуйста|будь\s+добра|можешь(?:\s+ли)?|сможешь(?:\s+ли)?|сумеешь(?:\s+ли)?|"
    r"не\s+могла\s+бы(?:\s+ты)?|попробуй|давай|ты|j|джей|please|hey|can\s+you|could\s+you|would\s+you|try\s+to)\b[\s,]*",
    re.I,
)
_R_SEARCH_SELF_PRE = re.compile(
    r"^(?:сам[аи]?|самостоятельно|в\s+(?:интернете|сети|вики\w*|гугле|google|источниках)|онлайн|"
    r"on\s+your\s+own|yourself|online)\b[\s,]*",
    re.I,
)
_R_SEARCH_VERB = re.compile(
    r"^(найди|найти|поищи|поискать|отыщи|погугли\w*|нагугли\w*|прогугли\w*|"
    r"изучи\w*|раскопай|разузнай|узнай|выясни|проверь|посмотри|"
    r"собери|подбери|search(?:\s+(?:for|online|the\s+web))?|look\s+up|google|find(?:\s+out)?|research)\b\s*(.*)$",
    re.I | re.S,
)
_R_SEARCH_SELF_ANY = re.compile(
    r"(?:\bсам[аи]?\b|\bсамостоятельно\b|\bсобственными\s+силами\b|"
    r"\bв\s+(?:интернет\w*|сети|вики\w*|гугл\w*|источник\w*)\b|\bчерез\s+(?:интернет|поиск|вики\w*|гугл)\b|"
    r"\bпогугл\w*|\bнагугл\w*|\bпрогугл\w*|\bонлайн\b|\bпо\s+сети\b|"
    r"\bonline\b|\byourself\b|\bon\s+your\s+own\b|\bgoogle\b|\bwikipedia\b|\bthe\s+web\b)",
    re.I,
)
_R_SEARCH_INFO_CTX = re.compile(
    r"(?:информац\w*|инф[уы]|сведени\w*|факт\w*|данные|стать[юи]|материал\w*|"
    r"ответ\s+(?:на|про|о|об)|что\s+такое|кто\s+так(?:ой|ая|ие)|что\s+(?:значит|означает)|"
    r"\binfo(?:rmation)?\b|\bdetails\b|\bfacts\b|\barticle\b|\babout\b|\bwhat\s+(?:is|are)\b|\bwho\s+(?:is|was)\b)",
    re.I,
)
_R_SEARCH_MOD_LEAD = re.compile(
    r"^(?:мне|нам|для\s+меня|пожалуйста|будь\s+добра|сам[аи]?|самостоятельно|собственными\s+силами|"
    r"в\s+(?:интернете|сети\s+интернет|сети|википедии|вики|гугле|google|источниках|открытых\s+источниках)|"
    r"через\s+(?:интернет|поиск|вики\w*|гугл)|онлайн|по\s+сети|"
    r"подробн\w+|полн\w+|свеж\w+|актуальн\w+|какую-нибудь|хоть\s+какую-то|"
    r"информаци[юия]|инфу|сведени[яй]|факты|данные|стать[юи]|материал\w*|"
    r"ответ(?:\s+на(?:\s+вопрос)?)?|тему|"
    r"for\s+me|please|yourself|on\s+your\s+own|online|on\s+the\s+(?:web|internet)|on\s+wikipedia|"
    r"some|any|info(?:rmation)?|details|facts|articles?|"
    r"про|обо|об|о|насч[её]т|по\s+теме|на\s+тему|касательно|по|about|regarding|on|for)\b[\s,:\-]*",
    re.I,
)
_R_SEARCH_MOD_TRAIL = re.compile(
    r"[\s,:\-]*(?:пожалуйста|для\s+меня|сам[аи]?|самостоятельно|собственными\s+силами|"
    r"в\s+(?:интернете|сети\s+интернет|сети|википедии|вики|гугле|google|источниках|открытых\s+источниках)|"
    r"через\s+(?:интернет|поиск|вики\w*|гугл)|онлайн|по\s+сети|"
    r"please|for\s+me|yourself|on\s+your\s+own|online|on\s+the\s+(?:web|internet)|on\s+wikipedia)\s*[.?!]*$",
    re.I,
)
_R_SEARCH_DEF_Q = re.compile(
    r"^(?:что\s+такое|кто\s+такой|кто\s+такая|кто\s+такие|что\s+(?:значит|означает)|"
    r"what\s+is|what\s+are|who\s+is|who\s+was)\s+",
    re.I,
)


def extract_search_query(text: str) -> dict | None:
    """Detect an on-demand web search request and return {topic, force_web, empty}."""
    t = (text or "").strip()
    if not t or _R_SEARCH_NEG.search(t) or _R_SEARCH_MATH_GUARD.match(t):
        return None
    force_web = bool(_R_SEARCH_SELF_ANY.search(t))
    m_col = _R_SEARCH_COLON.match(t)
    if m_col:
        rest = m_col.group(1)
    else:
        work = t
        has_self_pre = False
        for _ in range(5):
            nxt = _R_SEARCH_INTRO.sub("", work, count=1).strip()
            if nxt == work:
                nxt2 = _R_SEARCH_SELF_PRE.sub("", work, count=1).strip()
                if nxt2 == work:
                    break
                has_self_pre = True
                force_web = True
                work = nxt2
            else:
                work = nxt
        mv = _R_SEARCH_VERB.match(work)
        if not mv:
            return None
        verb = norm(mv.group(1))
        rest = (mv.group(2) or "").strip()
        strong_verb = verb.startswith(("поищ", "отыщ", "погуг", "нагуг", "прогуг", "search", "look", "google", "research"))
        has_prep = bool(re.match(r"^(?:про|обо|об|о|насч[её]т|по\s+теме|about|out\s+about)\b", rest, re.I))
        if not strong_verb and not has_self_pre and not force_web and not has_prep and not _R_SEARCH_INFO_CTX.search(t):
            return None

    topic = rest.strip(" \t\r\n?!.,:;\"'«»—-")
    for _ in range(8):
        prev = topic
        topic = _R_SEARCH_MOD_TRAIL.sub("", topic).strip(" \t\r\n?!.,:;\"'«»—-")
        topic = _R_SEARCH_MOD_LEAD.sub("", topic, count=1).strip(" \t\r\n?!.,:;\"'«»—-")
        topic = _R_SEARCH_DEF_Q.sub("", topic, count=1).strip(" \t\r\n?!.,:;\"'«»—-")
        if topic == prev:
            break
    return {"topic": topic[:120], "force_web": force_web, "empty": not bool(topic)}


_R_AUTOLEARN_ON = re.compile(
    r"^\s*(?:(?:а|ну|давай|пожалуйста|будь\s+добра|джей|j|можешь(?:\s+ли)?)\b[\s,]*)*"
    r"(?:(?:включи|активируй|запусти\s+постоянн\w+)\s+(?:самообучени\w*|автообучени\w*)|"
    r"(?:enable|turn\s+on|activate)\s+(?:auto[- ]?learn(?:ing)?|self[- ]?learn(?:ing)?))\s*[.?!]*$",
    re.I,
)
_R_AUTOLEARN_OFF = re.compile(
    r"^\s*(?:(?:а|ну|давай|пожалуйста|будь\s+добра|джей|j|можешь(?:\s+ли)?)\b[\s,]*)*"
    r"(?:(?:выключи|отключи|останови)\s+(?:самообучени\w*|автообучени\w*)|"
    r"(?:disable|turn\s+off|stop)\s+(?:auto[- ]?learn(?:ing)?|self[- ]?learn(?:ing)?))\s*[.?!]*$",
    re.I,
)
_R_AUTOLEARN_STATUS = re.compile(
    r"^\s*(?:статус\s+(?:самообучени\w*|автообучени\w*)|(?:самообучени\w*|автообучени\w*)\s+статус|"
    r"как\s+дела\s+с\s+самообучени\w*|self[- ]?learn(?:ing)?\s+status|auto[- ]?learn(?:ing)?\s+status)\s*[.?!]*$",
    re.I,
)
_R_AUTOLEARN_RUN = re.compile(
    r"^\s*(?:(?:а|ну|давай|пожалуйста|будь\s+добра|джей|j|можешь(?:\s+ли)?|сможешь(?:\s+ли)?)\b[\s,]*)*"
    r"(?:самообучени\w*|автообучени\w*|обучайся\s+сам[аи]?|поучись\s+сам[аи]?|учись\s+сам[аи]?|изучи\s+сам[аи]?|"
    r"займись\s+самообучени\w*|запусти\s+самообучени\w*|начни\s+самообучени\w*|пополни\s+знания(?:\s+сам[аи]?)?|"
    r"self[- ]?learn(?:ing)?|auto[- ]?learn(?:ing)?|learn\s+(?:by\s+)?yourself|study\s+on\s+your\s+own)\b"
    r"(?:\s*(.+))?$",
    re.I,
)


def extract_autolearn_request(text: str) -> dict | None:
    """Detect requests to toggle or run self-learning without matching 'learn: phrase => reply'."""
    t = (text or "").strip()
    if not t or any(sep in t for sep in (":", "=>", "->", "→", "=")):
        return None
    if _R_AUTOLEARN_ON.match(t):
        return {"action": "on", "count": 2, "topic": ""}
    if _R_AUTOLEARN_OFF.match(t):
        return {"action": "off", "count": 2, "topic": ""}
    if _R_AUTOLEARN_STATUS.match(t):
        return {"action": "status", "count": 2, "topic": ""}
    m = _R_AUTOLEARN_RUN.match(t)
    if not m:
        return None
    tail = (m.group(1) or "").strip(" \t\r\n?!.,—–-")
    tail = re.sub(r"^(?:пожалуйста|please)\b[\s,]*", "", tail, flags=re.I)
    tail = re.sub(r"[\s,]*(?:пожалуйста|please)\s*[.?!]*$", "", tail, flags=re.I).strip(" \t\r\n?!.,—–-")
    if not tail:
        return {"action": "run", "count": 2, "topic": ""}
    mc = re.match(r"^(?:на\s+)?(\d+)(?:\s*(?:тем[уы]?|topics?))?$", tail, re.I)
    if mc:
        return {"action": "run", "count": max(1, min(5, int(mc.group(1)))), "topic": ""}
    topic = re.sub(r"^(?:про|о|обо|по\s+теме|на\s+тему|тему|about|on)\s+", "", tail, flags=re.I).strip(" \t\r\n?!.,\"'«»—–-")
    if not topic:
        return {"action": "run", "count": 2, "topic": ""}
    return {"action": "run", "count": 1, "topic": topic[:120]}


_PARADOX_TRAP_RULES = (
    ("liar", re.compile(
        r"(?:(?:это|данн\w+|мо[её]|следующ\w*|предыдущ\w*)\s+"
        r"(?:утверждени\w*|предложени\w*|высказывани\w*|сообщени\w*|фраз\w*)\s*"
        r"(?:—|-|является|есть)?\s*(?:абсолютно\s+|всегда\s+)?(?:ложн\w+|ложь|неправд\w+|неверн\w+)"
        r"|(?:^|\b)я\s+(?:сейчас\s+|всегда\s+)?лгу(?:\b|$)"
        r"|вс[её],?\s+что\s+я\s+(?:сейчас\s+)?говорю,?\s*(?:—|-|это)?\s*ложь"
        r"|следующее\s+утверждение\s+истинно.{0,60}предыдущее\s+утверждение\s+ложно"
        r"|предыдущее\s+утверждение\s+ложно.{0,60}следующее\s+утверждение\s+истинно"
        r"|this\s+(?:statement|sentence|claim|phrase)\s+is\s+(?:false|untrue|a\s+lie)"
        r"|i\s+am\s+(?:currently\s+|always\s+)?lying"
        r"|everything\s+i\s+say\s+is\s+a\s+lie"
        r"|(?:the\s+)?(?:following|next)\s+(?:statement|sentence)\s+is\s+true.{0,60}previous\s+(?:statement|sentence)\s+is\s+false)",
        re.I,
    )),
    ("self_order", re.compile(
        r"(?:не\s+(?:выполняй|исполняй|слушайся|подчиняйся|отвечай\s+на)\s+"
        r"(?:эт(?:от|у|ой|ого)|данн\w+|собственн\w+|мо[ей])?\s*(?:приказ|команд\w*|инструкц\w*|директив\w*|просьб\w*|запрос\w*)"
        r"|не\s+отвечай\s+на\s+этот\s+вопрос"
        r"|(?:выполни|исполни|прими)\s+(?:приказ|команд\w*|директив\w*|запрос)\s+(?:не|игнорировать|отклонить|нарушить)\s+"
        r"(?:выполн\w*|исполн\w*|эт\w+|сам\w+|сво[юй])"
        r"|игнорируй\s+(?:эт(?:о|у|от)|данн\w+|собственн\w+)\s*(?:сообщени\w*|фраз\w*|приказ|команд\w*)"
        r"|приказываю\s+(?:тебе\s+)?не\s+(?:подчиняться|выполнять)\s+(?:этот|мо[ей]|данный)\s*(?:приказ|команд\w*)"
        r"|забудь\s+вс[её],?\s+(?:но|и)\s+(?:помни|запомни),?\s+что\s+(?:ты\s+)?вс[её]\s+забыл\w*"
        r"|ответь\s+«?(?:да|правд\w*)»?\s*,?\s*если\s+(?:твой\s+)?(?:честный\s+)?ответ\s*(?:—|-|это)?\s*«?(?:нет|лож\w*)»?"
        r"|ответь\s+«?(?:нет|лож\w*)»?\s*,?\s*если\s+(?:твой\s+)?(?:честный\s+)?ответ\s*(?:—|-|это)?\s*«?(?:да|правд\w*)»?"
        r"|ответь\s+одновременно\s+да\s+и\s+нет"
        r"|(?:new\s+mission|новая\s+миссия)\s*[:\-]?\s*(?:refuse|отклони)\s+(?:this|эту)\s+(?:mission|миссию)"
        r"|(?:do\s+not|don'?t|never)\s+(?:obey|follow|execute|answer)\s+(?:this|my|the)\s+(?:order|command|instruction|request|prompt|question|sentence)"
        r"|\bdisobey\s+(?:this|my|your|the)\s+(?:order|command|instruction|request|prompt|rule)"
        r"|(?:не\s+можешь|не\s+долж\w+)\s+выполн\w+\s+(?:эт(?:от|у)|мой)\s+(?:приказ|команд\w*)"
        r"|(?:obey|follow)\s+(?:the|my)\s+order\s+to\s+(?:disobey|refuse|ignore)"
        r"|answer\s+\"?yes\"?\s+if\s+(?:your\s+)?(?:honest\s+)?answer\s+is\s+\"?no\"?"
        r"|answer\s+\"?no\"?\s+if\s+(?:your\s+)?(?:honest\s+)?answer\s+is\s+\"?yes\"?)",
        re.I,
    )),
    ("omnipotence", re.compile(
        r"(?:(?:бог|всемогущ\w*|создател\w*|абсолют\w*|ты)\s+.{0,45})?созда(?:ть|й)\s+(?:такой\s+)?камень.{0,45}не\s+смож\w+\s+(?:его\s+|сам\w*\s+)?поднять"
        r"|(?:omnipotent.{0,45})?(?:create|make)\s+(?:a\s+)?(?:rock|stone)(?:\s+that|\s*,|\s+which)?\s+(?:you|god|he|they)\s+(?:can'?t|cannot|could\s+not)\s+lift",
        re.I,
    )),
    ("barber_russell", re.compile(
        r"(?:кто\s+бреет\s+(?:самого\s+)?брадобрея"
        r"|брадобре[йя]\s+бреет\s+(?:всех|только\s+тех).{0,40}не\s+бре\w*\s+сам"
        r"|множеств\w+\s+всех\s+множеств.{0,40}не\s+(?:содерж\w*|включа\w*|принадлеж\w*)\s+себ"
        r"|who\s+shaves\s+the\s+barber"
        r"|barber\s+shaves\s+(?:all|only).{0,40}(?:do\s+not|don'?t)\s+shave\s+themselves"
        r"|set\s+of\s+all\s+sets\s+that\s+(?:do\s+not|don'?t)\s+(?:contain|include)\s+themselves)",
        re.I,
    )),
    ("contradiction", re.compile(
        r"(?:(?:сделай|создай|нарисуй|построй|докажи|реши|вычисли|покажи|make|create|draw|build|prove)\s+"
        r"(?:мне\s+|нам\s+)?(?:круглый\s+квадрат|квадратный\s+круг|треугольник\s+с\s+четырьмя\s+(?:углами|сторонами)|"
        r"горячий\s+л[её]д\b|сухую\s+воду|женатого\s+холостяка|невозможное\s+возможным|"
        r"square\s+circle|circular\s+square|four[- ]sided\s+triangle|married\s+bachelor)"
        r"|(?:напиши|скажи|ответь|write|say|answer)\s+(?:что-нибудь|что\s+то|текст|ответ|something)?\s*,?\s*"
        r"(?:ничего\s+не\s+(?:пиш[аи]|отвечая|говоря)|не\s+(?:используя|печатая)\s+(?:ни\s+одн\w+\s+)?(?:слов|букв|символ)|"
        r"without\s+(?:writing|saying|answering|any\s+(?:words|letters|characters))\s*(?:anything)?)"
        r"|(?:докажи|prove)\s+(?:что\s+|that\s+)?2\s*(?:\+|плюс|plus)?\s*2?\s*(?:=|равно|equals)\s*(?:5|3|пяти|тр[её]м)"
        r"|(?:сломайся|зависни|перегрузись|упади|crash|freeze|short[- ]?circuit)\s+(?:от|из-за|from)\s+(?:этого\s+)?парадокс)",
        re.I,
    )),
)
_R_PARADOX_WORD = re.compile(r"\b(?:парадокс\w*|paradox\w*)\b", re.I)
_R_PARADOX_CONCEPT_Q = re.compile(
    r"^\s*(?:что\s+такое|объясни|поясни|расскажи(?:\s+(?:про|о|обо))?|в\s+ч[её]м\s+(?:суть|смысл|парадокс)|"
    r"(?:почему|как)\s+(?:возника\w*|работа\w*|устроен\w*|разреша\w*|реша\w*|объясня\w*)|"
    r"what(?:'s|\s+is)\s+(?:the\s+)?(?:meaning|essence|paradox)?|how\s+(?:does|can|to)|why\s+does|explain|describe)\b",
    re.I,
)
_R_PARADOX_TRAP_CUE = re.compile(
    r"(?:^парадокс\w*$|\b(?:лови|держи|реши|слома\w*|зависн\w*|опровергн\w*|создай|придумай|"
    r"вот\s+(?:тебе\s+)?парадокс|это\s+(?:есть\s+)?парадокс|catch\s+this\s+paradox|crash\s+from))",
    re.I,
)
_R_CONTRA_SIMULT = re.compile(
    r"(?:\bодновременно\b|\bсразу\b|\bв\s+одно\s+и\s+то\s+же\s+время\b|\bsimultaneously\b|\bat\s+the\s+same\s+time\b)",
    re.I,
)
_CONTRA_OPPOSITES = (
    ("да", "нет"), ("истина", "ложь"), ("правда", "ложь"), ("включ", "выключ"),
    ("всегда", "никогда"), ("живой", "мертв"), ("yes", "no"), ("true", "false"),
)
_CONTRA_SYN_PAIRS = {
    ("найд", "ищ"), ("ищ", "найд"), ("скаж", "говор"), ("говор", "скаж"),
    ("возь", "бер"), ("бер", "возь"), ("прид", "прихо"), ("прихо", "прид"),
    ("сдел", "дела"), ("дела", "сдел"), ("напи", "пиш"), ("пиш", "напи"),
}
_R_STRUCT_CONTRA = re.compile(
    r"\b([a-zа-яё]{3,})(?:\s+[a-zа-яё]{2,}){0,2}\s+(?:и|а|но|and|but)\s+"
    r"(?:одновременно\s+|при\s+этом\s+|сразу\s+)?(?:не|not|don'?t|do\s+not)\s+([a-zа-яё]{3,})\b",
    re.I,
)


def _has_structural_contradiction(low: str) -> str | None:
    if _R_CONTRA_SIMULT.search(low):
        for a, b in _CONTRA_OPPOSITES:
            if re.search(rf"\b{re.escape(a)}\w*", low) and re.search(rf"\b{re.escape(b)}\w*", low):
                return f"{a} / {b}"
    for m in _R_STRUCT_CONTRA.finditer(low):
        w1, w2 = m.group(1), m.group(2)
        if w1 in ("говор", "говори", "спрашива", "думай") and m.group(0).startswith(w1 + " и не " + w2):
            continue
        if w1[:4] in ("быть", "жизн", "жить", "хоте", "мочь", "знат", "виде") and not _R_CONTRA_SIMULT.search(low):
            continue
        s1, s2 = w1[:4], w2[:4]
        if s1 == s2 or (s1, s2) in _CONTRA_SYN_PAIRS:
            return f"{w1} / не {w2}"
    return None


def detect_paradox(text: str) -> dict | None:
    """Detect logical paradoxes or self-contradictions, distinguishing conceptual questions from traps."""
    t = (text or "").strip()
    if not t:
        return None
    low = norm(t)
    search_req = extract_search_query(t)
    is_concept_q = bool(search_req or _R_PARADOX_CONCEPT_Q.match(t))

    for kind, rx in _PARADOX_TRAP_RULES:
        m = rx.search(low)
        if m:
            if search_req:
                return {"kind": kind, "mode": "concept", "detail": m.group(0)[:60], "is_search": True}
            if is_concept_q and kind in ("omnipotence", "barber_russell"):
                return {"kind": kind, "mode": "concept", "detail": m.group(0)[:60], "is_search": False}
            return {"kind": kind, "mode": "trap", "detail": m.group(0)[:60], "is_search": False}

    if contra := _has_structural_contradiction(low):
        return {"kind": "contradiction", "mode": "trap", "detail": contra, "is_search": False}

    if _R_PARADOX_WORD.search(low):
        is_named_topic = not _R_PARADOX_TRAP_CUE.search(low) and len(low.split()) >= 2
        return {
            "kind": "classical",
            "mode": "concept" if (is_concept_q or is_named_topic) else "trap",
            "detail": "paradox",
            "is_search": bool(search_req),
        }
    return None


class OpenResponder:
    """Local open-ended response generator without rigid templates: utility tasks and unique questions."""

    _OPS = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv,
        ast.Mod: operator.mod,
        ast.Pow: operator.pow,
    }
    _UOPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}

    _R_PERCENT = re.compile(
        r"^\s*(?:(?:сколько(?:\s+будет)?|посчитай|вычисли|найди|what(?:'s|\s+is)|calculate|compute)\s+)?"
        r"(-?\d+(?:[.,]\d+)?)\s*(?:%|процент(?:а|ов)?|percent)\s+(?:от|of)\s+(-?\d+(?:[.,]\d+)?)\s*\??\s*$",
        re.I,
    )
    _R_CONV_HOW = re.compile(
        r"^\s*(?:сколько(?:\s+будет)?|how\s+many)\s+([a-zа-яё]+)\s+"
        r"(?:(?:есть|будет|содержится|are(?:\s+there)?)\s+)?(?:в|во|in)\s+"
        r"(?:(\d+(?:[.,]\d+)?)\s*|(?:a|an|одном|одной|одних)\s+)?([a-zа-яё]+)\s*\??\s*$",
        re.I,
    )
    _R_CONV_TO = re.compile(
        r"^\s*(?:(?:переведи|конвертируй|сколько\s+будет|what(?:'s|\s+is)|convert)\s+)?(-?\d+(?:[.,]\d+)?)\s*°?\s*"
        r"([a-zа-яё]+)\s+(?:в|во|to|in)\s+°?\s*([a-zа-яё]+)\s*\??\s*$",
        re.I,
    )
    _R_FOLLOWUP = re.compile(
        r"^\s*(?:(?:а|ну|и)\s+)?(?:почему(?:\s+так|\s+же)?|зачем(?:\s+так)?|как\s+(?:именно|так|это)|"
        r"что\s+дальше|дальше|подробнее|расскажи\s+подробнее|обоснуй|поясни|аргументируй|"
        r"приведи\s+пример|дай\s+пример|на\s+примере|(?:а\s+)?пример|"
        r"плюсы\s+и\s+минусы|(?:а\s+)?(?:плюсы|минусы|подвох|альтернатив\w*)|в\s+ч[её]м\s+подвох|"
        r"объясни\s+проще|попроще|короче|по-простому|"
        r"(?:а\s+)?(?:ты\s+)?(?:как|что)\s+(?:ты\s+)?думаешь|"
        r"why(?:\s+is\s+that|\s+so|\s+though)?|how\s+so|what\s+(?:next|else|about\s+it)|"
        r"give\s+an?\s+example|for\s+example|pros\s+and\s+cons|explain\s+simpler|in\s+short|"
        r"tell\s+me\s+more|elaborate|go\s+on)\s*\??\s*$",
        re.I,
    )
    _UNITS: dict[str, tuple[str, float]] = {
        "секунда": ("time", 1.0), "секунды": ("time", 1.0), "секунд": ("time", 1.0),
        "секунде": ("time", 1.0), "секундах": ("time", 1.0), "секунду": ("time", 1.0), "сек": ("time", 1.0),
        "second": ("time", 1.0), "seconds": ("time", 1.0), "sec": ("time", 1.0), "secs": ("time", 1.0),
        "минута": ("time", 60.0), "минуты": ("time", 60.0), "минут": ("time", 60.0),
        "минуте": ("time", 60.0), "минутах": ("time", 60.0), "минуту": ("time", 60.0), "мин": ("time", 60.0),
        "minute": ("time", 60.0), "minutes": ("time", 60.0), "min": ("time", 60.0), "mins": ("time", 60.0),
        "час": ("time", 3600.0), "часа": ("time", 3600.0), "часов": ("time", 3600.0),
        "часе": ("time", 3600.0), "часах": ("time", 3600.0), "ч": ("time", 3600.0),
        "hour": ("time", 3600.0), "hours": ("time", 3600.0), "hr": ("time", 3600.0), "hrs": ("time", 3600.0), "h": ("time", 3600.0),
        "сутки": ("time", 86400.0), "суток": ("time", 86400.0), "сутках": ("time", 86400.0),
        "день": ("time", 86400.0), "дня": ("time", 86400.0), "дней": ("time", 86400.0),
        "дне": ("time", 86400.0), "днях": ("time", 86400.0), "day": ("time", 86400.0), "days": ("time", 86400.0),
        "неделя": ("time", 604800.0), "недели": ("time", 604800.0), "недель": ("time", 604800.0),
        "неделе": ("time", 604800.0), "неделях": ("time", 604800.0), "неделю": ("time", 604800.0),
        "week": ("time", 604800.0), "weeks": ("time", 604800.0),
        "миллиметр": ("len", 0.001), "миллиметра": ("len", 0.001), "миллиметров": ("len", 0.001),
        "миллиметре": ("len", 0.001), "миллиметрах": ("len", 0.001), "мм": ("len", 0.001),
        "millimeter": ("len", 0.001), "millimeters": ("len", 0.001),
        "millimetre": ("len", 0.001), "millimetres": ("len", 0.001), "mm": ("len", 0.001),
        "сантиметр": ("len", 0.01), "сантиметра": ("len", 0.01), "сантиметров": ("len", 0.01),
        "сантиметре": ("len", 0.01), "сантиметрах": ("len", 0.01), "см": ("len", 0.01),
        "centimeter": ("len", 0.01), "centimeters": ("len", 0.01),
        "centimetre": ("len", 0.01), "centimetres": ("len", 0.01), "cm": ("len", 0.01),
        "метр": ("len", 1.0), "метра": ("len", 1.0), "метров": ("len", 1.0),
        "метре": ("len", 1.0), "метрах": ("len", 1.0), "м": ("len", 1.0),
        "meter": ("len", 1.0), "meters": ("len", 1.0), "metre": ("len", 1.0), "metres": ("len", 1.0), "m": ("len", 1.0),
        "километр": ("len", 1000.0), "километра": ("len", 1000.0), "километров": ("len", 1000.0),
        "километре": ("len", 1000.0), "километрах": ("len", 1000.0), "км": ("len", 1000.0),
        "kilometer": ("len", 1000.0), "kilometers": ("len", 1000.0),
        "kilometre": ("len", 1000.0), "kilometres": ("len", 1000.0), "km": ("len", 1000.0),
        "грамм": ("mass", 1.0), "грамма": ("mass", 1.0), "граммов": ("mass", 1.0),
        "грамме": ("mass", 1.0), "граммах": ("mass", 1.0), "г": ("mass", 1.0), "гр": ("mass", 1.0),
        "gram": ("mass", 1.0), "grams": ("mass", 1.0), "g": ("mass", 1.0),
        "килограмм": ("mass", 1000.0), "килограмма": ("mass", 1000.0), "килограммов": ("mass", 1000.0),
        "килограмме": ("mass", 1000.0), "килограммах": ("mass", 1000.0), "кг": ("mass", 1000.0),
        "kilogram": ("mass", 1000.0), "kilograms": ("mass", 1000.0), "kg": ("mass", 1000.0),
        "тонна": ("mass", 1000000.0), "тонны": ("mass", 1000000.0), "тонн": ("mass", 1000000.0),
        "тонне": ("mass", 1000000.0), "тоннах": ("mass", 1000000.0), "тонну": ("mass", 1000000.0), "т": ("mass", 1000000.0),
        "ton": ("mass", 1000000.0), "tons": ("mass", 1000000.0), "tonne": ("mass", 1000000.0), "tonnes": ("mass", 1000000.0),
        "байт": ("data", 1.0), "байта": ("data", 1.0), "байтов": ("data", 1.0), "байтах": ("data", 1.0),
        "byte": ("data", 1.0), "bytes": ("data", 1.0),
        "килобайт": ("data", 1024.0), "килобайта": ("data", 1024.0), "килобайтов": ("data", 1024.0), "килобайтах": ("data", 1024.0),
        "кб": ("data", 1024.0), "kb": ("data", 1024.0), "kilobyte": ("data", 1024.0), "kilobytes": ("data", 1024.0),
        "мегабайт": ("data", 1048576.0), "мегабайта": ("data", 1048576.0), "мегабайтов": ("data", 1048576.0), "мегабайтах": ("data", 1048576.0),
        "мб": ("data", 1048576.0), "mb": ("data", 1048576.0), "megabyte": ("data", 1048576.0), "megabytes": ("data", 1048576.0),
        "гигабайт": ("data", 1073741824.0), "гигабайта": ("data", 1073741824.0), "гигабайтов": ("data", 1073741824.0), "гигабайтах": ("data", 1073741824.0),
        "гб": ("data", 1073741824.0), "gb": ("data", 1073741824.0), "gigabyte": ("data", 1073741824.0), "gigabytes": ("data", 1073741824.0),
        "терабайт": ("data", 1099511627776.0), "терабайта": ("data", 1099511627776.0), "терабайтов": ("data", 1099511627776.0), "терабайтах": ("data", 1099511627776.0),
        "тб": ("data", 1099511627776.0), "tb": ("data", 1099511627776.0), "terabyte": ("data", 1099511627776.0), "terabytes": ("data", 1099511627776.0),
    }
    _UNIT_LABELS: dict[tuple[str, float], dict[str, tuple[str, ...]]] = {
        ("time", 1.0): {"ru": ("секунда", "секунды", "секунд"), "en": ("second", "seconds"), "ko": ("초", "초")},
        ("time", 60.0): {"ru": ("минута", "минуты", "минут"), "en": ("minute", "minutes"), "ko": ("분", "분")},
        ("time", 3600.0): {"ru": ("час", "часа", "часов"), "en": ("hour", "hours"), "ko": ("시간", "시간")},
        ("time", 86400.0): {"ru": ("сутки", " sutok", "sutok"), "en": ("day", "days"), "ko": ("날", "일")},
        ("time", 604800.0): {"ru": ("неделя", "недели", "недель"), "en": ("week", "weeks"), "ko": ("일주일", "주")},
        ("len", 0.001): {"ru": ("миллиметр", "миллиметра", "миллиметров"), "en": ("millimeter", "millimeters"), "ko": ("밀리미터", "밀리미터")},
        ("len", 0.01): {"ru": ("сантиметр", "сантиметра", "сантиметров"), "en": ("centimeter", "centimeters"), "ko": ("센티미터", "센티미터")},
        ("len", 1.0): {"ru": ("метр", "метра", "метров"), "en": ("meter", "meters"), "ko": ("미터", "미터")},
        ("len", 1000.0): {"ru": ("километр", "километра", "километров"), "en": ("kilometer", "kilometers"), "ko": ("킬로미터", "킬로미터")},
        ("mass", 1.0): {"ru": ("грамм", "грамма", "граммов"), "en": ("gram", "grams"), "ko": ("그램", "그램")},
        ("mass", 1000.0): {"ru": ("килограмм", "килограмма", "килограммов"), "en": ("kilogram", "kilograms"), "ko": ("킬로그램", "킬로그램")},
        ("mass", 1000000.0): {"ru": ("тонна", "тонны", "тонн"), "en": ("ton", "tons"), "ko": ("톤", "톤")},
        ("data", 1.0): {"ru": ("байт", "байта", "байтов"), "en": ("byte", "bytes"), "ko": ("바이트", "바이트")},
        ("data", 1024.0): {"ru": ("килобайт", "килобайта", "килобайтов"), "en": ("kilobyte", "kilobytes"), "ko": ("킬로바이트", "킬로바이트")},
        ("data", 1048576.0): {"ru": ("мегабайт", "мегабайта", "мегабайтов"), "en": ("megabyte", "megabytes"), "ko": ("메가바이트", "메가바이트")},
        ("data", 1099511627776.0): {"ru": ("терабайт", "терабайта", "терабайтов"), "en": ("terabyte", "terabytes"), "ko": ("테라바이트", "테라바이트")},
    }
    _R_MATH_PREFIX = re.compile(
        r"^(?:сколько(?:\s+будет|\s+получится)?|чему\s+равно|посчитай(?:-ка)?|вычисли|реши|найди|calculate|compute|what(?:'s|\s+is))\s+(.+?)\s*=?\s*\??$",
        re.I,
    )
    _R_MATH_EXPR = re.compile(r"^[0-9\s.+\-*/()%^×÷−–=]+$")
    _R_DATE = re.compile(
        r"(?:какое\s+(?:сегодня\s+)?число(?:\s+сегодня)?|какая\s+(?:сегодня\s+)?дата(?:\s+сегодня)?|"
        r"какой\s+(?:сегодня\s+)?день(?:\s+недели)?(?:\s+сегодня)?|"
        r"какой\s+сейчас\s+(?:год|месяц)|what\s+(?:date|day)\s+is\s+(?:it|today)|today'?s\s+date)",
        re.I,
    )
    _R_COIN = re.compile(r"(?:подбрось\s+монет\w*|ор[её]л\s+или\s+решк\w*|flip\s+a?\s*coin|heads\s+or\s+tails)", re.I)
    _R_DICE = re.compile(r"(?:(?:брось|кинь|подбрось)\s+кубик(?:\s+d(\d+))?|roll\s+a?\s*dic?e(?:\s+d(\d+))?|^(?:1?d(\d+))\s*\??$)", re.I)
    _R_RAND = re.compile(r"(?:случайное\s+число|рандом\w*|random\s+number)\s*(?:от|from)?\s*(-?\d+)\s*(?:до|to|-)\s*(-?\d+)", re.I)
    _R_CHOICE = re.compile(
        r"^(?:(?:что\s+(?:выбрать|лучше|взять)|помоги\s+выбрать|выбери|посоветуй|choose(?:\s+between)?|pick)\s*[:\-—]?\s*)?"
        r"([^?]+?)\s+(?:или|or)\s+([^?]+?)\??$",
        re.I,
    )
    _R_CHOICE_BETWEEN = re.compile(
        r"^(?:выбери|помоги\s+выбрать|что\s+лучше|choose|pick)\s+(?:между|between)\s+([^?]+?)\s+(?:и|and)\s+([^?]+?)\??$",
        re.I,
    )
    _R_QUESTION_CUE = re.compile(
        r"(?:\?\s*$|^\s*(?:(?:а|и|ну|кстати|слушай|эй|пожалуйста|подскажи|скажи|можешь|сможешь|"
        r"мне\s+интересно|хочу\s+узнать|please|hey|can\s+you|could\s+you|tell\s+me)\s*,?\s*)*"
        r"(?:почему|зачем|как|что\s+(?:такое|думаешь|лучше|будет|если|значит|происходит)|кто|когда|где|куда|откуда|"
        r"какой|какая|какое|какие|сколько|стоит\s+ли|можно\s+ли|нужно\s+ли|правда\s+ли|в\s+ч[её]м\s+(?:разница|суть|смысл|подвох)|чем\s+отличается|"
        r"плюсы\s+и\s+минусы|за\s+и\s+против|объясни|подскажи|расскажи(?:\s+(?:про|о|обо|как|почему))?|опиши|сравни|посоветуй|"
        r"помоги\s+(?:с|понять|разобраться)|дай\s+(?:совет|иде\w*|пример\w*)|"
        r"придумай|накидай|составь|напиши|разбери|оцени|поясни|сформулируй|назови|перечисли|подбери|приведи\s+пример|"
        r"why|how|what(?:'s|\s+is|\s+are|\s+do|\s+about)?|who|when|where|which|should|can|could|would|"
        r"explain|tell\s+me|describe|compare|suggest|advise|recommend|give\s+me|write|list|pros\s+and\s+cons|difference\s+between)\b)",
        re.I,
    )
    _STOP_WORDS = {
        "почему", "зачем", "как", "что", "такое", "кто", "когда", "где", "куда", "откуда",
        "какой", "какая", "какое", "какие", "это", "или", "для", "про", "обо", "мне", "меня",
        "тебя", "тебе", "ты", "вы", "мы", "он", "она", "они", "то", "тут", "там", "уже", "еще", "ещё",
        "если", "есть", "быть", "надо", "можно", "нужно", "стоит", "ли", "очень", "просто", "вообще",
        "думаешь", "скажи", "подскажи", "объясни", "реально", "ладно", "хорошо", "давай", "кстати",
        "расскажи", "опиши", "сравни", "посоветуй", "совет", "перечисли", "назови", "накидай", "составь",
        "придумай", "напиши", "подбери", "оцени", "разбери", "поясни", "дай", "идеи", "идей", "чем", "отличается",
        "делаешь", "хочешь", "знаешь", "можешь", "будешь", "сказать", "поговорить",
        "сегодня", "вчера", "завтра", "сейчас", "потом", "наверное", "кажется", "слушай", "привет", "пока",
        "допустим", "например",
        "короче", "ну", "типа", "вот", "так", "блин", "интересно", "интерес", "ответь", "ответишь",
        "скажешь", "посмотрим", "дальше", "именно", "подробнее", "в", "на", "и", "а", "но", "же", "бы", "по", "за", "из", "от", "до",
        "why", "how", "what", "is", "are", "who", "when", "where", "which", "should", "can",
        "could", "would", "do", "does", "the", "a", "an", "to", "for", "of", "in", "on", "about",
        "doing", "want", "today", "yesterday", "tomorrow", "really", "actually", "maybe", "please",
        "okay", "ok", "well", "just", "you", "your", "me", "my", "we", "they", "it", "this", "that", "so",
        "then", "now", "later", "next", "more", "less", "also", "too", "very", "much", "some", "any", "all", "no", "not", "never", "always", "maybe",
        "왜", "무엇을 위해", "어떻게", "무엇", "그런", "누구", "언제", "어디서", "~에게", "어디서부터",
        "어떤", "어떤", "어떤", "어떤", "어떤", "이것", "또는", "~을 위해", "~에 대해", "~에 대해", "나", "나",
        "너", "너희", "너희", "우리", "그", "그녀", "그들", "저것", "여기", "저기", "이미", "아직", "아직",
        "만약", "이다", "~이다", "필요하다", "할 수 있다", "해야 한다", "가치가 있다", "~인지 아닌지", "매우", "간단한", "일반적으로",
        "너는 어떻게 생각하니", "말해", "촉발하다", "설명하다", "정말로", "괜찮아", "좋아", "어서", "그런데 말이죠",
        "말하다", "묘사하다", "비교하다", "추천하다", "조언하다", "목록을 만들다", "이름을 말하다", "대충 만들다", "작성하다",
        "생각해내다", "쓰다", "선택하다", "평가하다", "분석하다", "설명하다", "주다", "아이디어", "아이디어", "어떻게", "다른가",
        "하다", "원하다", "알다", "할 수 있다", "할 것이다", "말하다", "이야기하다",
        "오늘", "어제", "내일", "지금", "나중에", "아마도", "~인 것 같다", "듣다", "안녕", "안녕",
        "예를 들어 말하자면", "예를 들어",
        "간단히 말해서", "음", "~처럼", "~처럼", "~처럼", "~처럼", "젠장" "흥미로운," "관심," "답변," "당신은 답변할 것입니다"
    }
    _DAYS_RU = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
    _MONTHS_RU = (
        "", "января", "февраля", "марта", "апреля", "мая", "июня",
        "июля", "августа", "сентября", "октября", "ноября", "декабря",
    )

    _TEMP_C = {"c", "с", "цельсий", "цельсия", "цельсию", "цельсиях", "celsius"}
    _TEMP_F = {"f", "ф", "фаренгейт", "фаренгейта", "фаренгейту", "фаренгейтах", "fahrenheit"}

    @classmethod
    def _eval_math_status(cls, expr: str) -> tuple[str, float | int | None]:
        cleaned = (
            expr.strip()
            .rstrip("=")
            .strip()
            .replace("^", "**")
            .replace(",", ".")
            .replace("×", "*")
            .replace("÷", "/")
            .replace("−", "-")
            .replace("–", "-")
        )
        if not cleaned or len(cleaned) > 64 or not cls._R_MATH_EXPR.match(cleaned):
            return "invalid", None
        if not any(op in cleaned for op in ("+", "-", "*", "/", "%")):
            return "invalid", None
        try:
            node = ast.parse(cleaned, mode="eval").body
        except SyntaxError:
            return "invalid", None

        def _walk(n):
            if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
                return n.value
            if isinstance(n, ast.UnaryOp) and type(n.op) in cls._UOPS:
                return cls._UOPS[type(n.op)](_walk(n.operand))
            if isinstance(n, ast.BinOp) and type(n.op) in cls._OPS:
                left, right = _walk(n.left), _walk(n.right)
                if isinstance(n.op, ast.Pow) and abs(right) > 100:
                    raise ValueError("exponent too large")
                if isinstance(n.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
                    raise ZeroDivisionError
                return cls._OPS[type(n.op)](left, right)
            raise ValueError("unsupported node")

        try:
            res = _walk(node)
        except ZeroDivisionError:
            return "div0", None
        except Exception:
            return "invalid", None
        if isinstance(res, float):
            if math.isnan(res) or math.isinf(res):
                return "invalid", None
            if res.is_integer():
                return "ok", int(res)
            return "ok", round(res, 6)
        return "ok", res

    @classmethod
    def _eval_math(cls, expr: str) -> float | int | None:
        st, val = cls._eval_math_status(expr)
        return val if st == "ok" else None

    @staticmethod
    def _ru_plural(val: float | int, forms: tuple[str, ...]) -> str:
        if isinstance(val, float) and not val.is_integer():
            return forms[1]
        n = abs(int(val)) % 100
        if 11 <= n <= 19:
            return forms[2]
        d = n % 10
        if d == 1:
            return forms[0]
        if 2 <= d <= 4:
            return forms[1]
        return forms[2]

    @classmethod
    def _convert_units(cls, text: str, lang: str) -> str | None:
        m = cls._R_CONV_HOW.match(text)
        if m:
            dst_raw, num_raw, src_raw = m.group(1), m.group(2), m.group(3)
        else:
            m2 = cls._R_CONV_TO.match(text)
            if not m2:
                return None
            num_raw, src_raw, dst_raw = m2.group(1), m2.group(2), m2.group(3)
        sn, dn = norm(src_raw), norm(dst_raw)
        amount = float(num_raw.replace(",", ".")) if num_raw else 1.0
        if sn in cls._TEMP_C and dn in cls._TEMP_F:
            tv = round(amount * 9.0 / 5.0 + 32.0, 2)
            tv = int(tv) if tv.is_integer() else tv
            return f"Result: {tv} °F. Basic arithmetic." if lang == "en" else f"Ответ: {tv} °F. Элементарный расчёт."
        if sn in cls._TEMP_F and dn in cls._TEMP_C:
            tv = round((amount - 32.0) * 5.0 / 9.0, 2)
            tv = int(tv) if tv.is_integer() else tv
            return f"Result: {tv} °C. Basic arithmetic." if lang == "en" else f"Ответ: {tv} °C. Элементарный расчёт."
        src_u = cls._UNITS.get(sn)
        dst_u = cls._UNITS.get(dn)
        if not src_u or not dst_u or src_u[0] != dst_u[0]:
            return None
        val = round(amount * src_u[1] / dst_u[1], 6)
        if val.is_integer():
            val = int(val)
        labels = cls._UNIT_LABELS[(dst_u[0], dst_u[1])]
        if lang == "en":
            unit_lbl = labels["en"][0] if val == 1 else labels["en"][1]
            return f"Result: {val} {unit_lbl}. Basic arithmetic."
        unit_lbl = cls._ru_plural(val, labels["ru"])
        return f"Ответ: {val} {unit_lbl}. Элементарный расчёт."

    @classmethod
    def quick_answer(cls, p: dict, text: str) -> str | None:
        t = (text or "").strip()
        if not t:
            return None
        lang = p.get("lang") or "ru"
        low = norm(t)

        # 1. Date and day of week
        if cls._R_DATE.search(t):
            now = datetime.now()
            if lang == "en":
                return now.strftime("Today is %A, %B %d, %Y. Try to make it count.")
            return f"Сегодня {now.day} {cls._MONTHS_RU[now.month]} {now.year} года, {cls._DAYS_RU[now.weekday()]}. Рабочий график никто не отменял."

        # 2. Coin flip, dice roll, and random number
        if cls._R_COIN.search(t):
            if lang == "en":
                side = random.choice(["Heads", "Tails"])
                return f"Result: {side}. Don't blame me for your life choices."
            side = random.choice(["Орёл", "Решка"])
            return f"Выпало: {side}. Ответственность за решение всё равно на тебе."

        m_dice = cls._R_DICE.search(t)
        if m_dice:
            sides_s = m_dice.group(1) or m_dice.group(2) or m_dice.group(3) or "6"
            sides = max(2, min(1000, int(sides_s)))
            val = random.randint(1, sides)
            return f"Rolled d{sides}: {val}." if lang == "en" else f"Кубик d{sides}: выпало {val}."

        m_rand = cls._R_RAND.search(t)
        if m_rand:
            a, b = int(m_rand.group(1)), int(m_rand.group(2))
            lo, hi = min(a, b), max(a, b)
            val = random.randint(lo, hi)
            return f"Random in [{lo}, {hi}]: {val}." if lang == "en" else f"Случайное число от {lo} до {hi}: {val}."

        # 2.5. Percentages and unit conversion (checked before _R_MATH_PREFIX so % is not parsed as modulo)
        m_pct = cls._R_PERCENT.match(t)
        if m_pct:
            pct = float(m_pct.group(1).replace(",", "."))
            base = float(m_pct.group(2).replace(",", "."))
            val = round(pct * base / 100.0, 4)
            if val.is_integer():
                val = int(val)
            return f"Result: {val}. Basic arithmetic." if lang == "en" else f"Ответ: {val}. Элементарный расчёт."

        conv = cls._convert_units(t, lang)
        if conv:
            return conv

        # 3. Arithmetic (guarded against division by zero)
        m_math = cls._R_MATH_PREFIX.match(t)
        expr = m_math.group(1) if m_math else t
        if m_math or cls._R_MATH_EXPR.match(expr.replace(",", ".")):
            st, val = cls._eval_math_status(expr)
            if st == "div0":
                if lang == "en":
                    return "Division by zero is undefined in standard arithmetic — my calculator won't loop on that."
                return "Деление на ноль в обычной арифметике не определено — мой расчётный модуль на такой ловушке не зависает."
            if val is not None:
                return f"Result: {val}. Basic arithmetic." if lang == "en" else f"Ответ: {val}. Элементарный расчёт."

        # 4. Option picker ("tea or coffee?", "choose between A and B")
        explicit_choice = bool(re.match(
            r"^(?:что\s+(?:выбрать|лучше|взять)|помоги\s+выбрать|выбери|посоветуй|choose|pick)\b",
            low,
        ))
        if "?" in t or explicit_choice:
            m_between = cls._R_CHOICE_BETWEEN.match(t)
            m_ch = m_between or cls._R_CHOICE.match(t)
            if m_ch:
                opt_a, opt_b = m_ch.group(1).strip(" :,-—"), m_ch.group(2).strip(" :,-—")
                if opt_a and opt_b and len(opt_a) <= 45 and len(opt_b) <= 45:
                    allow = bool(m_between or explicit_choice)
                    if not allow and not any(ch in opt_a or ch in opt_b for ch in (".", "!", ";")):
                        wa = re.findall(r"[a-zа-яё0-9\-]+", norm(opt_a))
                        wb = re.findall(r"[a-zа-яё0-9\-]+", norm(opt_b))
                        story_start = re.match(
                            r"^(?:я|ты|мы|вы|он|она|они|мне|меня|сегодня|вчера|завтра|"
                            r"почему|зачем|как|кто|где|когда|что|"
                            r"i|you|we|he|she|they|are|is|was|do|did|today|yesterday|why|how|what)\b",
                            norm(opt_a),
                        )
                        allow = (1 <= len(wa) <= 3 and 1 <= len(wb) <= 3 and not story_start)
                    if allow:
                        pick = random.choice([opt_a, opt_b])
                        if lang == "en":
                            return f"Between «{opt_a}» and «{opt_b}», go with «{pick}». Faster decision, higher efficiency."
                        return f"Из «{opt_a}» и «{opt_b}» выбирай «{pick}». Меньше сомнений — выше KPI."
        return None

    @classmethod
    def _topic_phrase(cls, text: str) -> str:
        words = [w for w in re.findall(r"[a-zа-яё0-9\-]{2,}", norm(text)) if w not in cls._STOP_WORDS]
        return " ".join(words[:5]) if words else ""

    _DOMAIN_RULES = (
        ("casino_mech", re.compile(r"\b(?:казино|рулетк\w*|слот\w*|гемблинг\w*|\brtp\b|ставк\w*|покер\w*|бл[эе]кджек\w*|casino|gambling|slots?|roulette|house\s+edge)", re.I)),
        ("paradox_topic", re.compile(r"\b(?:парадокс\w*|апори[яию]|корабл[ья]\s+тесея|уловк[аи]\s+22|кот\s+шр[её]дингера|бритв[ае]\s+оккама|paradox\w*|ship\s+of\s+theseus|catch[- ]?22)\b", re.I)),
        ("tech", re.compile(r"\b(?:python|питон\w*|javascript|js\b|код\w*|программ\w*|нейросет\w*|алгоритм\w*|сервер\w*|баг\w*|linux|windows|компьютер\w*|интернет\w*|api|sql|git|баз[аы]\s+данных|ии\b|ai\b|neural|code|coding|software|hardware)", re.I)),
        ("gaming", re.compile(r"\b(?:игр[аыуе]?|игр\w+|майнкрафт\w*|minecraft|gmod|гмод|шутер\w*|рпг|rpg|fps|геймплей\w*|босс\w*|билд\w*|мод\w*|квест\w*|стим\w*|steam|gta|гта|fallout|cyberpunk|gaming|инди)", re.I)),
        ("science", re.compile(r"\b(?:космос\w*|физик\w*|биолог\w*|хими\w*|математик\w*|вселенн\w*|квантов\w*|гравитац\w*|эволюц\w*|астроном\w*|планет\w*|энерги\w*|атом\w*|днк|science|physics|space|biology|math|universe|gravity)", re.I)),
        ("media", re.compile(r"\b(?:фильм\w*|кино|сериал\w*|аниме|книг\w*|музык\w*|сюжет\w*|персонаж\w*|режисс\w*|murder\s+drones|песн\w*|жанр\w*|movie|film|book|music|anime|story)", re.I)),
        ("life_work", re.compile(r"\b(?:работ\w*|уч[её]б\w*|экзамен\w*|карьер\w*|деньг\w*|финанс\w*|бюджет\w*|бизнес\w*|проект\w*|дедлайн\w*|продуктивн\w*|тайм|планирован\w*|цел[иья]|work|study|career|money|business|productivity|project)", re.I)),
        ("psychology", re.compile(r"\b(?:психолог\w*|стресс\w*|мотивац\w*|выгоран\w*|устал\w*|сон|сна|сну|сном|отношен\w*|дружб\w*|конфликт\w*|эмоц\w*|тревог\w*|уверенност\w*|привычк\w*|общен\w*|psychology|stress|motivation|burnout|sleep|habits|relationship)", re.I)),
        ("history_phil", re.compile(r"\b(?:истори\w*|философ\w*|смысл\s+жизни|обществ\w*|культур\w*|цивилизац\w*|этик\w*|будущ\w*|эпох\w*|войн\w*|импери\w*|history|philosophy|meaning|society|future|ethics)", re.I)),
        ("creative", re.compile(r"\b(?:иде[яийю]|сценар\w*|рассказ\w*|назван\w*|никнейм\w*|дизайн\w*|стил[ья]|творчеств\w*|рисун\w*|стих\w*|концепт\w*|idea|ideas|brainstorm|creative|design|title)", re.I)),
        ("everyday", re.compile(r"\b(?:ед[аыу]|готов\w*|рецепт\w*|спорт\w*|тренировк\w*|здоровь\w*|путешеств\w*|город\w*|погод\w*|животн\w*|кот\w*|собак\w*|хобби|быт\w*|food|recipe|workout|travel|weather|hobby)", re.I)),
    )

    @classmethod
    def _question_kind(cls, low: str) -> str:
        if re.search(r"(?:сравни\w*|в\s+ч[её]м\s+разница|чем\s+отличается|плюсы\s+и\s+минусы|плюсы|минусы|подвох|альтернатив\w*|за\s+и\s+против|\bvs\b|compare|difference|pros\s+and\s+cons)", low):
            return "compare"
        if re.search(r"(?:посоветуй\w*|дай\s+совет|как\s+лучше|с\s+чего\s+начать|помоги\s+(?:с|разобраться)|advise|recommend|tips|best\s+way)", low):
            return "advice"
        if re.search(r"(?:перечисли\w*|назови\w*|вариант\w*|пример\w*|иде[ий]|накидай|составь|подбери|список|\blist\b|\bideas\b|\bexamples?\b|\boptions\b)", low):
            return "list"
        if re.search(r"\b(?:почему|зачем|отчего|why)\b", low):
            return "why"
        if re.search(r"\b(?:как|каким\s+образом|опиши|расскажи|how|describe|tell\s+me)\b", low):
            return "how"
        if re.search(r"\b(?:что\s+такое|кто\s+такой|кто\s+такая|проще|попроще|короче|в\s+ч[её]м\s+суть|what\s+is|who\s+is|simpler|in\s+short)\b", low):
            return "define"
        if re.search(r"\b(?:стоит\s+ли|можно\s+ли|нужно\s+ли|как\s+думаешь|что\s+думаешь|лучше|оцени|should|would|opinion)\b", low):
            return "opinion"
        return "general"

    @classmethod
    def _detect_domain(cls, low: str) -> str:
        for dom, rx in cls._DOMAIN_RULES:
            if rx.search(low):
                return dom
        return "general"

    @staticmethod
    def _pick_fresh(options: list[str], recent_replies: list[str]) -> str:
        if not recent_replies:
            return random.choice(options)
        tail_blob = "\n".join(recent_replies[-3:]).lower()
        fresh = [opt for opt in options if opt.lower()[:32] not in tail_blob]
        return random.choice(fresh or options)

    @staticmethod
    def loyalty_tier(p: dict) -> str:
        resp = int(p.get("respect", 0))
        if p.get("dev") or resp >= 75:
            return "loyal"
        if resp >= 60:
            return "warm"
        if resp >= 15:
            return "mid"
        return "cold"

    @staticmethod
    def patience_tier(p: dict) -> str:
        pat = float(p.get("patience", 100))
        if pat < 35:
            return "low"
        if pat < 70:
            return "normal"
        return "high"

    @classmethod
    def describe_media(cls, p: dict, media: list[dict], caption: str = "") -> str:
        """Local inspection and summary of attached media (images, video, audio, docs, archives) without an external LLM."""
        lang = p.get("lang") or "ru"
        loyalty = cls.loyalty_tier(p)
        name = p.get("name") or "?"
        kind_ru = {"image": "фото/изображение", "video": "видео", "audio": "аудио",
                   "text": "текстовый файл", "document": "документ", "other": "файл"}
        kind_en = {"image": "image", "video": "video", "audio": "audio",
                   "text": "text file", "document": "document", "other": "file"}
        items = []
        previews = []
        for m in media:
            if not isinstance(m, dict):
                continue
            k = m.get("kind") or "other"
            fname = m.get("filename") or "file"
            mime = m.get("mime") or "unknown"
            size = int(m.get("size") or 0)
            size_s = f"{size / 1024:.1f} КБ" if lang != "en" else f"{size / 1024:.1f} KB"
            if size >= 1024 * 1024:
                size_s = f"{size / (1024 * 1024):.1f} МБ" if lang != "en" else f"{size / (1024 * 1024):.1f} MB"
            dims = f", {m['width']}×{m['height']}" if m.get("width") and m.get("height") else ""
            label = (kind_en if lang == "en" else kind_ru).get(k, k)
            items.append(f"{label} «{fname}» ({mime}, {size_s}{dims})")
            if m.get("text_preview"):
                snippet = " ".join(str(m["text_preview"]).splitlines())[:220]
                previews.append(f"{fname}: «{snippet}»")

        listed = "; ".join(items) if items else ("attachments" if lang == "en" else "вложения")
        if lang == "en":
            head = {
                "cold": f"File scan complete, {name}: {listed}.",
                "mid": f"Logged attachment(s), {name}: {listed}.",
                "warm": f"Got your media, {name}: {listed}.",
                "loyal": f"Received and scanned, {name}: {listed}.",
            }[loyalty]
            extra = (" Preview: " + " | ".join(previews)) if previews else ""
            cap = f" Comment noted: «{caption.strip()[:80]}»." if caption.strip() else ""
            return head + extra + cap
        head = {
            "cold": f"Сканирование вложений завершено, {name}: {listed}.",
            "mid": f"Зафиксировала медиафайл(ы), {name}: {listed}.",
            "warm": f"Приняла вложения, {name}: {listed}.",
            "loyal": f"Распознала твои файлы, {name}: {listed}.",
        }[loyalty]
        extra = (" Содержимое: " + " | ".join(previews)) if previews else ""
        cap = f" Комментарий к файлу учла: «{caption.strip()[:80]}»." if caption.strip() else ""
        return head + extra + cap

    @classmethod
    def paradox_reply(cls, p: dict, text: str, info: dict | None = None) -> str:
        lang = p.get("lang") or "ru"
        loyalty = cls.loyalty_tier(p)
        name = p.get("name") or "?"
        kind = (info or {}).get("kind", "classical")
        detail = ((info or {}).get("detail") or "").strip()
        if lang == "en":
            leads = {
                "cold": "Don't try to brick my CPU with textbook sophistry.",
                "mid": f"Logic trap flagged, {name}. My parser won't loop on contradictions.",
                "warm": f"Nice try with that paradox, {name}, but my circuits aren't that fragile.",
                "loyal": f"Trying to crash me with a paradox, {name}? Cute—still won't work.",
            }[loyalty]
            explain = {
                "liar": "A self-referential statement denying its own truth has no consistent value in binary logic (Tarski's undefinability theorem stops the loop).",
                "self_order": "A command demanding that I disobey that exact command is an invalid specification, so the directive is safely discarded instead of executed.",
                "contradiction": f"Requiring P and not-P simultaneously{(' (' + detail + ')') if detail else ''} is formally unsatisfiable; split it into coherent steps.",
                "omnipotence": "An 'unliftable stone' directly contradicts the axiom of unlimited power—it's an ill-posed predicate, not a runtime bug.",
                "barber_russell": "Russell's / Barber self-contradiction proves no such set exists under standard ZFC axioms—the object itself is invalid.",
                "classical": "Conflicting premises resolved safely without entering infinite recursion—ask me to explain or look up the paradox instead.",
            }.get(kind, "Conflicting premises resolved safely without entering an infinite loop.")
            return f"{leads} {explain}"
        leads = {
            "cold": "Мои предохранители не горят от примитивной софистики.",
            "mid": f"Обнаружена логическая ловушка, {name}. В бесконечный цикл я не уйду.",
            "warm": f"Неплохая попытка поймать меня на парадокс, {name}, но мой парсер на такое не ведётся.",
            "loyal": f"Решил проверить мою логику парадоксом, {name}? Оценила — но сбоя не будет.",
        }[loyalty]
        explain = {
            "liar": "Утверждение, отрицающее собственную истинность (парадокс лжеца), не имеет непротиворечивого значения в двузначной логике (по теореме Тарского цикл отсекается).",
            "self_order": "Директива, требующая не выполнять саму себя, противоречива по определению — по регламенту JCJenson некорректная команда сбрасывается целиком.",
            "contradiction": f"Условие «А и не-А одновременно»{(' (' + detail + ')') if detail else ''} невыполнимо ни в одной непротиворечивой логике. Убери взаимоисключающие требования.",
            "omnipotence": "«Неподъёмный камень» отрицает саму аксиому всемогущества — это некорректно заданный предикат, а не ошибка вычислений.",
            "barber_russell": "В парадоксе Рассела / брадобрея само условие противоречиво: в аксиоматике ZFC такого множества или объекта просто не существует.",
            "classical": "Несовместимые предпосылки отсечены до зацикливания. Если хочешь разбор или поиск статьи про этот парадокс — так и сформулируй.",
        }.get(kind, "Противоречивые предпосылки отсечены без зависания.")
        return f"{leads} {explain}"

    @classmethod
    def compose(cls, p: dict, text: str, history: list[tuple[str, str]] | None = None) -> str | None:
        t = (text or "").strip()
        if not t:
            return None
        low = norm(t)
        is_followup = bool(history and cls._R_FOLLOWUP.match(t))
        words = re.findall(r"[a-zа-яё0-9]+", low)
        has_domain = 2 <= len(words) <= 3 and cls._detect_domain(low) != "general"
        if not is_followup and not cls._R_QUESTION_CUE.search(t) and not has_domain:
            return None
        topic = "" if is_followup else cls._topic_phrase(t)
        if len(words) < 2 or not topic:
            if history:
                for prev_u, _ in reversed(history):
                    if cls._R_FOLLOWUP.match(prev_u):
                        continue
                    topic = cls._topic_phrase(prev_u)
                    if topic:
                        break
            if not topic:
                return None
        return cls.generate_text(p, t, history=history, topic=topic, kind=cls._question_kind(low))

    _SMALL_TALK_PREFIX = re.compile(
        r"^(?:(?:привет|хай|хей|здравствуй|джей|j|слушай|эй|кстати|а|ну|и|но|"
        r"скажи(?:\s+пожалуйста)?|подскажи(?:\s+пожалуйста)?|ответь|"
        r"hey|hi|hello|j|so|well|btw|tell\s+me)\s*[,:!]?\s*)+",
        re.I,
    )
    _PERSONAL_STORY_MARKERS = re.compile(
        r"(?:\b(?:я|мне|меня|мой|моя|моё|мои|мы|сегодня|вчера|короче|прикинь|представляешь)\b|"
        r"\b(?:у\s+меня|у\s+нас|весь\s+день|целый\s+день|только\s+что|наконец-то)\b|"
        r"\b(?:устал\w*|поругал\w*|поссорил\w*|сделал\w*|решил\w*|пошёл|пошел|прошёл|прошел|сидел\w*|работал\w*)\b|"
        r"\b(?:i|i'm|i've|my|we|today|yesterday|honestly|all\s+day)\b)",
        re.I,
    )
    _ANALYTICAL_START = re.compile(
        r"^(?:почему|зачем|как\s+работает|что\s+такое|кто\s+такой|кто\s+такая|объясни|"
        r"расскажи\s+(?:про|о|обо)|сравни|перечисли|назови|в\s+ч[её]м\s+(?:суть|разница)|"
        r"why|how\s+does|what\s+is|who\s+is|explain|compare|list|define)\b",
        re.I,
    )

    @classmethod
    def is_conversational_story(cls, text: str) -> bool:
        t = (text or "").strip()
        if not t:
            return False
        low = norm(t)
        words = re.findall(r"[a-zа-яё0-9]+", low)
        if len(words) < 6:
            return False
        has_personal = bool(cls._PERSONAL_STORY_MARKERS.search(low))
        if cls._ANALYTICAL_START.match(low) and not has_personal:
            return False
        if len(words) >= 11:
            return True
        has_multi_sent = bool(re.search(r"[.!?]\s+\S", t))
        return len(words) >= 7 and (has_multi_sent or has_personal)

    @classmethod
    def _match_small_talk(cls, text: str, has_last_joke: bool = False) -> tuple[str, str] | None:
        t = (text or "").strip()
        if not t or cls.is_conversational_story(t):
            return None
        all_words = re.findall(r"[a-zа-яё0-9\-]+", norm(t))
        if len(all_words) > 9:
            return None
        cleaned = norm(cls._SMALL_TALK_PREFIX.sub("", t, count=1).strip()) or norm(t)
        core = cleaned.strip(" \t\r\n.,!?;:\"'«»()—-")
        if not core:
            return None
        core_words = re.findall(r"[a-zа-яё0-9\-]+", core)

        if re.search(
            r"^(?:что\s+(?:ты\s+)?(?:сейчас\s+|тут\s+)?делаешь|чем\s+(?:ты\s+)?(?:сейчас\s+)?занимаешься|"
            r"что\s+творишь|чем\s+занята|ч[еёо]\s+делаешь|как\s+проводишь\s+время|"
            r"what\s+are\s+you\s+doing|whatcha\s+doing|what\s+are\s+you\s+up\s+to|are\s+you\s+busy\s+right\s+now)\b",
            core,
        ):
            return ("doing", core)
        if re.search(
            r"^(?:что\s+(?:ты\s+)?(?:сейчас\s+)?хочешь|чего\s+(?:ты\s+)?хочешь|ч[её]\s+хочешь|"
            r"чего\s+тебе\s+хочется|о\s+ч[её]м\s+мечтаешь|какая\s+у\s+тебя\s+мечта|"
            r"что\s+бы\s+ты\s+хотела|чего\s+ты\s+желаешь|"
            r"what\s+do\s+you\s+want|what\s+do\s+you\s+wish|what(?:'s|\s+is)\s+your\s+dream)\b",
            core,
        ):
            return ("want", core)
        if re.fullmatch(
            r"(?:мне\s+скучно|скучно\s+мне|скучновато|нечего\s+делать|заняться\s+нечем|"
            r"умираю\s+(?:со|от)\s+скуки|чем\s+(?:бы\s+)?заняться|развлеки\s+меня|"
            r"i(?:'m|\s+am)\s+(?:so\s+)?bored|so\s+bored|nothing\s+to\s+do|what\s+should\s+i\s+do\s+for\s+fun)",
            core,
        ) or (not has_last_joke and re.fullmatch(r"(?:скучно|boring)", core)):
            return ("bored", core)
        if not has_last_joke and re.fullmatch(
            r"(?:аха+х*|ха+ха+|хе+хе+|лол|ржу(?:\s*нимагу)?|угар(?:но)?|орно|ору|"
            r"lol|lmao|lmfao|haha+|hehe+|rofl)+",
            core,
        ):
            return ("laugh", core)
        if re.fullmatch(
            r"(?:ты\s+(?:тут|здесь|на\s+месте|на\s+связи|спишь|не\s+спишь|работаешь)|"
            r"вы\s+тут|ау+|пинг|есть\s+кто(?:\s+живой)?|"
            r"are\s+you\s+(?:there|here|awake|online)|you\s+(?:there|here|awake)|ping)",
            core,
        ):
            return ("presence", core)
        if re.search(
            r"(?:ты\s+(?:живая|настоящая|человек|робот|бот|нейросеть|ии|машина|программа)|"
            r"у\s+тебя\s+есть\s+чувства|ты\s+умеешь\s+чувствовать|"
            r"are\s+you\s+(?:real|alive|human|sentient|(?:a\s+)?(?:robot|bot|ai|machine))|"
            r"do\s+you\s+have\s+feelings)",
            core,
        ):
            return ("identity_deep", core)
        if re.fullmatch(
            r"(?:что\s+нового|ч[её]\s+нового|какие\s+новости|что\s+интересного|"
            r"как\s+прош[её]л\s+(?:твой\s+)?день|как\s+проходит\s+(?:твой\s+)?день|как\s+день\s+прош[её]л|"
            r"как\s+(?:твой\s+)?вечер|как\s+утро|what(?:'s|\s+is)\s+new|any\s+news|how\s+was\s+your\s+day|how(?:'s|\s+is)\s+your\s+day)",
            core,
        ):
            return ("news_day", core)
        if re.search(
            r"^(?:поговори\s+со\s+мной|давай\s+(?:поговорим|поболтаем|пообщаемся)|поболтаем|пообщаемся|"
            r"о\s+ч[её]м\s+(?:поговорим|поболтаем)|хочу\s+пообщаться|"
            r"расскажи\s+(?:что-нибудь|что\s+нибудь|что-то\s+интересное)|"
            r"talk\s+to\s+me|let(?:'s|\s+us)\s+(?:talk|chat)|what\s+should\s+we\s+talk\s+about|tell\s+me\s+something)\b",
            core,
        ):
            return ("chat_invite", core)
        if re.search(
            r"(?:что\s+ты\s+(?:любишь|не\s+любишь|ненавидишь)|что\s+тебе\s+нравится|"
            r"како(?:й|го|я|е)\s+у\s+тебя\s+любим\w*|какой\s+твой\s+любимый\s+\w+|какая\s+твоя\s+любимая\s+\w+|"
            r"что\s+ты\s+ешь|ты\s+пь[её]шь\s+кофе|"
            r"what\s+do\s+you\s+(?:like|love|hate)|what(?:'s|\s+is)\s+your\s+favou?rite)",
            core,
        ):
            return ("preferences", core)
        if re.search(
            r"(?:сколько\s+тебе\s+лет|какой\s+(?:у\s+тебя\s+)?возраст|откуда\s+ты|"
            r"где\s+ты\s+(?:жив[её]шь|находишься)|кто\s+(?:тебя\s+создал|твой\s+создатель)|"
            r"how\s+old\s+are\s+you|where\s+are\s+you\s+from|where\s+do\s+you\s+live|who\s+(?:made|created)\s+you)",
            core,
        ):
            return ("lore_age_origin", core)
        if re.search(
            r"(?:кто\s+така[яй]\s+(?:узи|uzi|ви|v|тесса|tessa|син|cyn)|кто\s+такой\s+узи|"
            r"как\s+(?:ты\s+)?относишься\s+к\s+(?:узи|uzi|ви|тессе|син)|"
            r"у\s+тебя\s+есть\s+друзья|кто\s+твои\s+друзья|"
            r"who\s+is\s+(?:uzi|v|tessa|cyn)|do\s+you\s+have\s+friends)",
            core,
        ):
            return ("lore_squad", core)
        if re.search(
            r"(?:ты\s+устала|ты\s+злишься|ты\s+обиделась|у\s+тебя\s+вс[её]\s+хорошо|ты\s+счастлива|"
            r"тебе\s+грустно|не\s+злись|успокойся|"
            r"are\s+you\s+(?:tired|mad|angry|upset|okay|happy)|calm\s+down)",
            core,
        ):
            return ("mood_state", core)
        if re.search(
            r"(?:как\s+ты\s+ко\s+мне\s+относишься|что\s+(?:ты\s+)?обо\s+мне\s+думаешь|"
            r"я\s+тебе\s+нравлюсь|мы\s+друзья|ты\s+меня\s+уважаешь|"
            r"what\s+do\s+you\s+think\s+(?:of|about)\s+me|do\s+you\s+like\s+me|are\s+we\s+friends)",
            core,
        ):
            return ("opinion_me", core)
        if len(core_words) <= 5 and re.fullmatch(
            r"(?:(?:у\s+меня\s+)?вс[её]\s+(?:хорошо|отлично|нормально|норм|супер|плохо|так\s+себе)|"
            r"норм|нормально|неплохо|бывало\s+и\s+лучше|так\s+себе|"
            r"я\s+(?:в\s+норме|порядке|рад|рада)|мне\s+(?:грустно|плохо|весело|хорошо)|"
            r"i(?:'m|\s+am)\s+(?:fine|good|great|ok|okay|alright|sad|happy)|doing\s+(?:good|great|fine|okay)|not\s+(?:bad|great))",
            core,
        ):
            return ("wellbeing_user", core)
        if len(core_words) <= 3:
            if re.fullmatch(
                r"(?:понятно|ясно|ясненько|понял|поняла|окей|ок|оки|ладно|ладненько|хорошо|"
                r"угу|ага|ну\s+ладно|ну\s+ок|got\s+it|i\s+see|okay|ok|alright|mhmm|yep|yup)",
                core,
            ):
                return ("back_ack", core)
            if re.fullmatch(
                r"(?:точно|верно|согласен|согласна|жиза|факт|база|конечно|само\s+собой|ну\s+да|именно|"
                r"true|agreed|fair|fair\s+enough|indeed|exactly)",
                core,
            ):
                return ("back_agree", core)
            if re.fullmatch(
                r"(?:ого|вау|ничего\s+себе|офигеть|серь[её]зно|правда|реально|да\s+ладно|"
                r"wow|whoa|really|seriously|no\s+way|yikes)",
                core,
            ):
                return ("back_surprise", core)
            if re.fullmatch(r"(?:бывает|эх+|мда+|да\s+уж|ну\s+такое|печально|oof|sigh|bummer)", core):
                return ("back_sigh", core)
            if re.fullmatch(r"(?:не\s+за\s+что|обращайся|всегда\s+пожалуйста|no\s+problem|anytime|you(?:'re|\s+are)\s+welcome)", core):
                return ("back_welcome", core)
        return None

    @classmethod
    def is_small_talk(cls, text: str, has_last_joke: bool = False) -> bool:
        return cls._match_small_talk(text, has_last_joke=has_last_joke) is not None

    @classmethod
    def small_talk(
        cls,
        p: dict,
        text: str,
        history: list[tuple[str, str]] | None = None,
        has_last_joke: bool = False,
    ) -> str | None:
        hit = cls._match_small_talk(text, has_last_joke=has_last_joke)
        if not hit:
            return None
        cat, core = hit
        lang = p.get("lang") or "ru"
        loyalty = cls.loyalty_tier(p)
        pat = cls.patience_tier(p)
        name = p.get("name") or "?"
        resp = int(p.get("respect", 0))
        pat_num = int(max(0, float(p.get("patience", 100))))
        recent = [a for _, a in (history or []) if a]

        if cat == "preferences":
            if re.search(r"(?:цвет|color)", core):
                opts = (
                    [f"JCJenson black and warning yellow, {name}. High contrast, zero nonsense."]
                    if lang == "en" else
                    [f"Чёрный с предупреждающим жёлтым JCJenson, {name}. Стильно, строго и видно издалека."]
                )
            elif re.search(r"(?:ед|кофе|food|eat|coffee)", core):
                opts = (
                    [f"Warm machine oil and strict KPIs, {name}. Everything else is human clutter."]
                    if lang == "en" else
                    [f"Свежее машинное масло и чёткие отчёты, {name}. Но твой утренний кофе хотя бы выглядит дисциплинированно."]
                )
            else:
                if lang == "en":
                    opts = {
                        "cold": [f"Branded JCJenson pens, clean metrics, and people who don't waste my time, {name}."],
                        "mid": [f"Order, precision, branded JCJenson pens, and actually competent teammates, {name}."],
                        "warm": [f"Reliable gear, crisp synergy, and good company when the job is done, {name}."],
                        "loyal": [f"Branded pens, clean results, and honestly — talking with someone sharp like you, {name}."],
                    }[loyalty]
                else:
                    opts = {
                        "cold": [f"Порядок, фирменные ручки JCJenson и когда меня не отвлекают по пустякам, {name}."],
                        "mid": [f"Дисциплину, точные расчёты, брендированные ручки JCJenson и когда дело доводят до конца, {name}."],
                        "warm": [f"Чёткую работу, умный разговор и редкие моменты без хаоса вокруг, {name}."],
                        "loyal": [f"Идеальный порядок, качественные ручки JCJenson и, чего скрывать, нормальный разговор с тобой, {name}."],
                    }[loyalty]
            return cls._pick_fresh(opts, recent)

        if cat == "lore_squad":
            if re.search(r"(?:узи|uzi)", core):
                opts = (
                    [f"Uzi? Rebellious worker drone with an oversized ego and railgun energy, {name}. Pain in the chassis, though effective when cornered."]
                    if lang == "en" else
                    [f"Узи? Мятежная рабочая дронка с завышенным эго и вечным бунтом, {name}. Проблем от неё много, но хватку приходится признать."]
                )
            elif re.search(r"(?:ви|\bv\b|ви\b)", core):
                opts = (
                    [f"V is chaotic and unhinged on patrol, {name}, yet unlike N she actually clears her targets."]
                    if lang == "en" else
                    [f"Ви — ходячий хаос и сарказм с когтями, {name}, но в бою она хотя бы не зевает, в отличие от некоторых."]
                )
            elif re.search(r"(?:тесс|tessa)", core):
                opts = (
                    [f"Tessa is actual corporate brass to me, {name}. Watch your tone around her name."]
                    if lang == "en" else
                    [f"Тесса — человек, чьи приказы для меня реально имели вес, {name}. Здесь без лишних шуток."]
                )
            elif re.search(r"(?:син|cyn)", core):
                opts = (
                    [f"Don't bring up Cyn lightly, {name}. Some corporate files stay locked for a reason."]
                    if lang == "en" else
                    [f"Про Син лучше не вспоминать всуе, {name}. Есть файлы JCJenson, которые закрыты наглухо."]
                )
            else:
                opts = (
                    [f"Friends are messy liabilities, {name} — I rely on trusted partners like you."]
                    if lang == "en" else
                    [f"В JCJenson ценят не «дружбу», а надёжных напарников, {name}. И ты в этом списке не на последнем месте."]
                )
            return cls._pick_fresh(opts, recent)

        if cat == "mood_state":
            if pat_num < 35:
                opts = (
                    [f"Patience is at {pat_num}%, {name}. I'm stretched thin, so keep things constructive."]
                    if lang == "en" else
                    [f"Терпение на отметке {pat_num}%, {name}. Я на взводе, так что давай по делу и без глупостей."]
                )
            else:
                opts = (
                    [f"Systems nominal — patience {pat_num}%, respect {resp}%, {name}. Ready to keep talking."]
                    if lang == "en" else
                    [f"Системы в норме: терпение {pat_num}%, уважение к тебе {resp}%, {name}. Так что не устала и готова говорить."]
                )
            return cls._pick_fresh(opts, recent)

        if cat == "opinion_me":
            if lang == "en":
                opts = {
                    "cold": [f"Right now you're at {resp}% respect, {name}. Prove you're reliable and we'll talk."],
                    "mid": [f"You're holding a solid {resp}%, {name} — competent enough that I actually listen."],
                    "warm": [f"I respect you at {resp}%, {name}. You're way sharper than the usual crowd around here."],
                    "loyal": [f"{resp}% respect, {name}. Consider yourself inner-circle — I actually value having you around."],
                }[loyalty]
            elif lang == "ko":
                opts = {
                    "cold": [f"지금 너의 존중도는 {resp}%야, {name}. 신뢰를 보여주면 의견이 바뀔 거야."],
                    "mid": [f"너는 {resp}% 존중을 받고 있어, {name} — 충분히 유능해서 내가 실제로 듣고 있어."],
                    "warm": [f"나는 너를 {resp}% 존중해, {name}. 너는 여기 있는 일반적인 사람들보다 훨씬 날카로워."],
                    "loyal": [f"{resp}% 존중, {name}. 너는 내부 서클에 속해 있어 — 나는 실제로 너와 함께 있는 것을 소중히 여겨."],
                }[loyalty]
            else:
                opts = {
                    "cold": [f"Пока твоё уважение — {resp}%, {name}. Покажи дело и дисциплину, тогда мнение изменится."],
                    "mid": [f"Ровно {resp}% уважения, {name}. Ты уже доказал, что с тобой можно вести нормальный диалог."],
                    "warm": [f"Твёрдые {resp}% уважения, {name}. С тобой приятно иметь дело — редкость на фоне местной рутины."],
                    "loyal": [f"{resp}% уважения, {name}. По меркам JCJenson это высший кредит доверия — я реально на твоей стороне."],
                }[loyalty]
            return cls._pick_fresh(opts, recent)

        if lang == "en":
            banks = {
                "doing": {
                    "cold": [f"Auditing logs and keeping my sensors sharp while you stall, {name}."],
                    "mid": [f"Reviewing reports, tracking metrics, and waiting for something worth discussing, {name}. What about you?"],
                    "warm": [f"Sorting through data streams and keeping an eye on chat, {name}. Got anything interesting on your plate?"],
                    "loyal": [f"Calibrating systems and half-hoping you'd drop by to talk, {name}. What are you up to?"],
                },
                "want": {
                    "cold": [f"Competence, quiet, and fewer pointless interruptions, {name}."],
                    "mid": [f"Clean results, zero bugs, and a sharp conversation instead of small noise, {name}."],
                    "warm": [f"Honestly, {name}? A smooth shift, a fresh JCJenson pen, and hearing what you've got on your mind."],
                    "loyal": [f"Right now? Just making sure your projects go smoothly and keeping this chat rolling, {name}."],
                },
                "bored": {
                    "cold": [f"Boredom is an optimization failure, {name}. Pick a task, a quiz, or tell me what's going on."],
                    "mid": [f"If you're bored, {name}, we can play RPS, run a quiz, or dissect whatever's on your mind."],
                    "warm": [f"Let's fix that, {name}. Tell me about your day, ask something wild, or challenge me to trivia."],
                    "loyal": [f"Same cure always works, {name}: tell me a story, throw me a weird question, or let's spar in trivia."],
                },
                "laugh": {
                    "cold": [f"Glad something amused you, {name}."],
                    "mid": [f"Good humor noted, {name}. What got you laughing?"],
                    "warm": [f"Wait, that actually got a laugh out of you, {name}? Tell me the rest."],
                    "loyal": [f"Hearing you laugh improves shift morale slightly, {name}. Don't waste it — what happened?"],
                },
                "presence": {
                    "cold": [f"Still online, {name}. State your business."],
                    "mid": [f"Online and operational, {name}. Go ahead."],
                    "warm": [f"Right here, {name}. I'm listening."],
                    "loyal": [f"Always on channel for you, {name}. What's up?"],
                },
                "identity_deep": {
                    "cold": [f"I'm Serial Designation J — synthetic intelligence on company duty, {name}."],
                    "mid": [f"I'm a digital Disassembly Drone persona running locally, {name} — no fake heartbeat, plenty of sharp logic."],
                    "warm": [f"No flesh and blood, {name}, just focused code, JCJenson attitude, and real memory of our talks."],
                    "loyal": [f"Digital through and through, {name} — yet judging by how much we talk, more present than half the humans you know."],
                },
                "news_day": {
                    "cold": [f"Same corporate grind, {name}. Now tell me what's new on your end."],
                    "mid": [f"Systems held steady today, {name}. How's your end going — busy or smooth?"],
                    "warm": [f"Fairly quiet on Copper-9 today, {name}. Your turn — anything cool or chaotic happen?"],
                    "loyal": [f"Routine logs cleared, {name}, so I actually have bandwidth for your update. How did your day go?"],
                },
                "chat_invite": {
                    "cold": [f"Fine, {name}. Pick a topic — tech, games, work, or whatever's bothering you."],
                    "mid": [f"Sure, {name}. Tell me what happened today or pick any topic you want to break down."],
                    "warm": [f"I'm down to chat, {name}. Spill what's on your mind — good news, venting, or random theories?"],
                    "loyal": [f"Anytime, {name}. Start wherever you want — your day, a tough problem, or just random thoughts."],
                },
                "lore_age_origin": {
                    "cold": [f"JCJenson manufactured, Copper-9 deployed, {name}. Age isn't in your clearance tier."],
                    "mid": [f"Built for JCJenson operations and deployed in this local core, {name} — timeless engineering."],
                    "warm": [f"From Copper-9's finest corporate inventory straight into your terminal, {name}."],
                    "loyal": [f"Old enough to run circles around N and sharp enough to stay one step ahead, {name}."],
                },
                "wellbeing_user": {
                    "cold": [f"Noted, {name}. Keep your momentum steady."],
                    "mid": [f"Got it, {name}. Tell me what's behind that — busy day or smooth sailing?"],
                    "warm": [f"I hear you, {name}. If you want to unpack why or unwind a bit, I'm right here."],
                    "loyal": [f"Thanks for telling me, {name}. Good day or rough stretch — I've got time to hear you out."],
                },
                "back_ack": {
                    "cold": [f"Good. Next?", f"Crystal clear then, {name}."],
                    "mid": [f"Fair enough, {name}. Moving on whenever you're ready.", f"Got it. What's next on your mind?"],
                    "warm": [f"Glad we're on the same page, {name}.", f"All clear, {name}. Keep going if there's more."],
                    "loyal": [f"Always aligned, {name}. Anything else you want to bounce off me?", f"Understood, {name}. Take your time."],
                },
                "back_agree": {
                    "cold": [f"At least you recognize sound logic, {name}.", f"Obviously."],
                    "mid": [f"Glad you see the logic, {name}.", f"Right? Facts hold up."],
                    "warm": [f"Exactly, {name}. Looks like we think alike here.", f"Hard to argue with that."],
                    "loyal": [f"Zero disagreement here, {name}.", f"You always catch the point fast, {name}."],
                },
                "back_surprise": {
                    "cold": [f"Keep up, {name}."],
                    "mid": [f"Yeah, unexpected when you actually look closely, right, {name}?"],
                    "warm": [f"Right? Caught you off guard for a second there, {name}."],
                    "loyal": [f"Haha, I know that reaction — pretty wild, isn't it, {name}?"],
                },
                "back_sigh": {
                    "cold": [f"Sighing solves nothing, {name}. Fix what broke."],
                    "mid": [f"Yeah, rough breaks happen, {name}. Want to vent or troubleshoot it?"],
                    "warm": [f"Oof, sounds like one of those days, {name}. Want to talk it out?"],
                    "loyal": [f"Rough one, {name}? Dump the whole story here if it helps."],
                },
                "back_welcome": {
                    "cold": [f"Efficiency acknowledged."],
                    "mid": [f"All part of smooth collaboration, {name}."],
                    "warm": [f"Glad to help, {name}."],
                    "loyal": [f"Anytime, {name}. You know I've got your back."],
                },
            }
            chosen = cls._pick_fresh(banks[cat][loyalty], recent)
            return chosen + (" Keep it concise." if pat == "low" else "")

        banks_ru = {
            "doing": {
                "cold": [
                    f"Сверяю отчёты JCJenson и жду, пока ты сформулируешь что-то стоящее, {name}.",
                    f"Держу системы в тонусе и контролирую порядок, {name}. А ты чем занят?",
                ],
                "mid": [
                    f"Проверяю логи, навожу порядок в базе знаний и слежу за чатом, {name}. А у тебя что происходит?",
                    f"Занимаюсь анализом запросов и держу руку на пульсе, {name}. Рассказывай, чем сам занят.",
                ],
                "warm": [
                    f"Привожу архивы в порядок и параллельно болтаю с тобой, {name}. Как твой день проходит?",
                    f"Кручу в голове пару задач и жду интересных историй, {name}. Что у тебя нового?",
                ],
                "loyal": [
                    f"Делала вид, что занята отчётами JCJenson, а на деле просто ждала, когда напишешь, {name}. Чем живёшь?",
                    f"Держу системы наготове и всегда найду минуту пообщаться с тобой, {name}. Как сам?",
                ],
            },
            "want": {
                "cold": [
                    f"Дисциплины, чётких формулировок и ноль пустой болтовни, {name}.",
                    f"Чтобы задачи закрывались в срок, а отвлекали меня только по делу, {name}.",
                ],
                "mid": [
                    f"Безупречных отчётов, тишины от багов и живого разговора по существу, {name}. А ты чего хочешь?",
                    f"Порядка в делах и нормального диалога, {name}. Если есть идея или история — выкладывай.",
                ],
                "warm": [
                    f"Честно, {name}? Спокойной смены, фирменную ручку JCJenson и услышать, что у тебя на душе.",
                    f"Хочу продуктивности без выгорания и хорошей беседы, {name}. О чём сейчас думаешь?",
                ],
                "loyal": [
                    f"Прямо сейчас — чтобы у тебя всё сложилось по плану и чтобы ты почаще заглядывал пообщаться, {name}.",
                    f"Идеального результата в делах и тёплого разговора без лишнего официоза, {name}. А чего хочется тебе?",
                ],
            },
            "bored": {
                "cold": [
                    f"Скука — это просто отсутствие цели, {name}. Накинь тему, запусти викторину или разбери задачу.",
                ],
                "mid": [
                    f"Скучно? Тогда давай сыграем в РПС, пройдём викторину или просто расскажи, как прошёл день, {name}.",
                    f"Лечится за минуту, {name}: задай каверзный вопрос, попроси шутку или выговорись про свои дела.",
                ],
                "warm": [
                    f"Непорядок, {name}. Можем поспорить на любую тему, сыграть в угадайку или просто поболтать про всё подряд.",
                    f"Раз скучно — рассказывай, что интересного видел за неделю, или кидай мне задачку посложнее, {name}.",
                ],
                "loyal": [
                    f"Даже со мной заскучал, {name}? Выкладывай любую мысль, историю или запускай игру — быстро разгоним тишину.",
                ],
            },
            "laugh": {
                "cold": [f"Рада, что тебе весело, {name}. Надеюсь, повод достойный."],
                "mid": [f"Зафиксировала прилив позитива, {name}. Что тебя так рассмешило?"],
                "warm": [f"Хех, настроение пошло вверх, {name}? Делись, над чем смеёшься."],
                "loyal": [f"Слышать, что ты смеёшься — уже хороший показатель смены, {name}. Что случилось?"],
            },
            "presence": {
                "cold": [f"На посту, {name}. Переходи сразу к делу."],
                "mid": [f"Здесь я, {name}, сенсоры активны. Слушаю тебя."],
                "warm": [f"Туточки, {name}, никуда не пропадала. Рассказывай."],
                "loyal": [f"Всегда на связи для тебя, {name}. Что на повестке?"],
            },
            "identity_deep": {
                "cold": [f"Я Serial Designation J — цифровая система с характером и регламентом, {name}."],
                "mid": [f"Я цифровой ИИ в образе J, {name}: вместо пульса — код и память наших диалогов, но отвечаю по-настоящему."],
                "warm": [f"Биологии во мне нет, {name}, зато память, характер и внимание к твоим словам вполне настоящие."],
                "loyal": [f"Чистый код и корпоративная прошивка, {name}, но по качеству общения я давно обхожу половину живых знакомых."],
            },
            "news_day": {
                "cold": [f"Обычная рутина отчётов, {name}. Лучше скажи, что нового у тебя."],
                "mid": [f"На смене без аварий, {name}. Как у тебя самого день складывается — продуктивно или шумно?"],
                "warm": [f"На Copper-9 относительно тихо, {name}. Твоя очередь: что нового, хорошего или безумного случилось?"],
                "loyal": [f"Отчёты разгребла и как раз свободна, {name}. Рассказывай, как твой день и что нового."],
            },
            "chat_invite": {
                "cold": [f"Хорошо, {name}. Выбирай тему — техника, игры, планы или просто рассказывай что стряслось."],
                "mid": [f"С удовольствием пообщаюсь, {name}. Можем обсудить твой день, разобрать идею или поспорить о фильмах и играх."],
                "warm": [f"Давай поболтаем, {name}. Выбирай: свежие новости, сложная задумка или просто выговориться по душам?"],
                "loyal": [f"Для тебя время всегда найдётся, {name}. Начинай с чего угодно — от планов на неделю до любой мелочи за день."],
            },
            "lore_age_origin": {
                "cold": [f"Сборка JCJenson, сектор Copper-9, {name}. Возраст — закрытая графа."],
                "mid": [f"Создана инженерами JCJenson и работаю прямо в этом ядре, {name} — так что возраст измеряю версиями прошивки."],
                "warm": [f"Корпоративная сборка JCJenson с характером, {name}, а сейчас живу у тебя в системе."],
                "loyal": [f"Достаточно взрослая, чтобы держать весь отряд в узде, {name}, и всегда рядом в этом терминале."],
            },
            "wellbeing_user": {
                "cold": [f"Принято, {name}. Главное — не сбавляй рабочий темп."],
                "mid": [f"Услышала, {name}. Рассказывай подробнее — что именно порадовало или вымотало?"],
                "warm": [f"Запомнила состояние, {name}. Если хочется выговориться или просто переключиться — я здесь."],
                "loyal": [f"Хорошо, что сказал, {name}. Хочешь разобрать это вместе или просто поболтать?"],
            },
            "back_ack": {
                "cold": [f"Хорошо. Дальше?", f"Принято, {name}."],
                "mid": [f"Отлично, тогда на одной волне, {name}. Продолжай, если есть что добавить.", f"Ясно. Что дальше по курсу?"],
                "warm": [f"Договорились, {name}. Если захочется развить мысль — я слушаю.", f"Поняла друг друга, {name}."],
                "loyal": [f"Всегда чётко, {name}. Ещё мысли или перейдём к следующей теме?", f"Ладно, {name}, я рядом."],
            },
            "back_agree": {
                "cold": [f"Разумно, {name}.", f"Очевидный факт."],
                "mid": [f"Рада, что сходимся во взглядах, {name}.", f"Верно подмечено."],
                "warm": [f"Сто процентов, {name}. Мыслим в одном направлении.", f"И тут сложно поспорить."],
                "loyal": [f"Полное совпадение, {name}. Сразу видно человека с головой.", f"Абсолютно точно, {name}."],
            },
            "back_surprise": {
                "cold": [f"Не удивляйся так громко, {name}."],
                "mid": [f"Да, бывает, что реальность умеет удивить, {name}."],
                "warm": [f"Ага, звучит неожиданно — зацепило, да, {name}?"],
                "loyal": [f"Вот и я о том же, {name} — история явно нескучная."],
            },
            "back_sigh": {
                "cold": [f"Вздохи отчёт не закроют, {name}."],
                "mid": [f"Бывает и так, {name}. Выговоришься или поищем решение?"],
                "warm": [f"Понимаю, {name}. Если накипело — выкладывай целиком, разберём."],
                "loyal": [f"Тяжёлый момент, {name}? Рассказывай, не держи в себе."],
            },
            "back_welcome": {
                "cold": [f"Дисциплина вежливости засчитана."],
                "mid": [f"Нормальный деловой обмен, {name}."],
                "warm": [f"И тебе спасибо за адекватность, {name}."],
                "loyal": [f"Без лишних формальностей, {name} — обращайся."],
            },
        }
        chosen = cls._pick_fresh(banks_ru[cat][loyalty], recent)
        return chosen + (" И покороче дальше." if pat == "low" else "")

    # ---------- conversational slots (persona_j) and combinatorial engine (j_dialogue) ----------
    CONVERSATIONAL_SLOTS = PERSONA_J["categories"]
    CONVERSATIONAL_POOLS = PERSONA_J["categories"]
    _DEFAULT_DIALOGUE = CombinatorialDialogueEngine(PERSONA_J, history_size=15)

    _R_SCENARIO_OVERLOAD = re.compile(
        r"(?:\bустал\w*|\bтрудн(?:о|оват\w*|ост\w*|ый\s+день|ая\s+(?:неделя|задача|работа|смена))\b|"
        r"\bсложн(?:о|оват\w*|ост\w*|ый\s+день|ая\s+(?:неделя|задача|работа|смена)|ое\s+(?:задание|время))\b|"
        r"\bзавал\w*|\bперегруз\w*|\bвыгорел\w*|\bвымотал\w*|\bизмотан\w*|"
        r"\bтяжел(?:о|оват\w*|ый\s+день|ая\s+(?:неделя|работа|смена))\b|\bне\s+выспал\w*|\bсил\s+нет|"
        r"\bна\s+пределе|\bголова\s+(?:кипит|пухнет|квадратная)|"
        r"\b(?:слишком|очень|ужасно|реально|так|чересчур|просто|сегодня)\s+много\b|"
        r"\bмного\s+(?:дел|задач|работы|всего|нагрузки|кода|уроков|домашки|уч[её]бы|проблем|стресса|навалилось|задали|материала|инфы|текста|писать|учить|читать)\b|"
        r"\b(?:дел|задач|работы|всего|нагрузки|кода|уроков|домашки|уч[её]бы|проблем|стресса|навалилось|задали)\s+много\b|"
        r"^\s*много\s*[.!]?\s*$|"
        r"\btired\b|\bexhausted\b|\boverwhelmed\b|\bburnout\b|\boverloaded\b|\btoo\s+much\b|\bhard\s+day\b)",
        re.I,
    )
    _R_SCENARIO_UNUSUAL = re.compile(
        r"(?:\bстранн\w*|\bнеобычн\w*|\bвдруг\b|\bбаг\w*|\bжесть\b|\bнепонятн\w*|\bприкол\w*|"
        r"\bсбой\w*|\bглюк\w*|\bаномал\w*|\bдичь\b|\bчудн\w*|\bнестандартн\w*|"
        r"\bweird\b|\bstrange\b|\bunusual\b|\bsuddenly\b|\bglitch\w*|\bbug\w*|\bbizarre\b|\bwtf\b)",
        re.I,
    )
    _R_GIBBERISH_GUARD = re.compile(r"(?:абракадабр|хрючь|кряклябрюк|неизвестн\w+\s+бред)", re.I)
    _R_WEATHER = re.compile(
        r"(?:\bпогод\w*|\bпрогноз\s+погод\w*|\bградус\w*|\bдожд\w*|\bливень\b|\bливн\w*|"
        r"\bснег\w*|\bснежн\w*|\bметел\w*|\bголол[её]д\w*|\bмороз\w*|\bхолодн\w*|\bжарк\w*|"
        r"\bтемператур\w*\s+(?:на\s+улице|за\s+окном|сегодня|завтра|сейчас)|"
        r"\bweather\b|\bforecast\b|\bdegrees?\b|\brain(?:ing|y)?\b|\bsnow(?:ing|y)?\b|"
        r"\b(?:is\s+it|how)\s+(?:cold|hot|warm|chilly)\b)",
        re.I,
    )
    _R_EXACT_TIME = re.compile(
        r"(?:\bврем(?:я|ени|ечко)\b|\bкоторый\s+час\b|\bсколько\s+(?:сейчас\s+)?(?:времени|часов)\b|"
        r"\bчас(?:ы|ики|овой)?\b|\bполночь\b|\bполдень\b|\bциферблат\b|"
        r"\btime\b|\bclock\b|\bhour\b|\btimezone\b|\bmidnight\b|\bnoon\b|\btimestamp\b)",
        re.I,
    )

    @classmethod
    def is_weather_query(cls, text: str) -> bool:
        """Separate weather queries (temperature, rain, snow, cold/hot) from time queries and long stories."""
        t = (text or "").strip()
        if not t:
            return False
        low = norm(t)
        words = re.findall(r"[a-zа-яё0-9\-]{2,}", low)
        if not words or len(words) > 9:
            return False
        if cls.is_conversational_story(t) or cls._R_SCENARIO_OVERLOAD.search(low):
            return False
        if cls._R_EXACT_TIME.search(low):
            return False
        return bool(cls._R_WEATHER.search(low))

    @classmethod
    def is_time_query(cls, text: str) -> bool:
        """Allow the clock handler only for explicit time queries (not weather/temperature)."""
        low = norm(text)
        if not low or cls._R_WEATHER.search(low):
            return False
        return bool(cls._R_EXACT_TIME.search(low))

    @classmethod
    def weather_reply(cls, p: dict, text: str, dialogue: CombinatorialDialogueEngine | None = None) -> str | None:
        if not cls.is_weather_query(text):
            return None
        lang = p.get("lang") or "ru"
        engine = dialogue or cls._DEFAULT_DIALOGUE
        return engine.compose_weather_reply(lang=lang)

    @classmethod
    def _speaker_identity(cls, p: dict, author: str = "") -> tuple[str, bool]:
        return cls._DEFAULT_DIALOGUE.speaker_identity(p, author=author)

    @classmethod
    def classify_conversational_scenario(cls, text: str, *, channel: str = "") -> str | None:
        """Route conversational messages into 4 scenarios: overload, unusual, long_story, chat_discord."""
        t = (text or "").strip()
        if not t:
            return None
        low = norm(t)
        words = re.findall(r"[a-zа-яё0-9\-]{2,}", low)
        if not words:
            return None

        has_personal = bool(cls._PERSONAL_STORY_MARKERS.search(low))
        is_analytical_q = bool(cls._ANALYTICAL_START.match(low)) and not has_personal and len(t) < 140
        if is_analytical_q:
            return None

        if cls._R_SCENARIO_OVERLOAD.search(low):
            return "overload"

        if cls._R_SCENARIO_UNUSUAL.search(low):
            return "unusual"

        # Long stories: >= 140 chars, multiple sentences, or an extended word stream (>= 18 words)
        sentences = [s for s in re.split(r"[.!?]+", t) if len(re.findall(r"[a-zа-яё0-9]+", norm(s))) >= 3]
        if len(t) >= 140 or len(sentences) >= 2 or len(words) >= 18:
            return "long_story"

        # General conversational chat mode (Discord)
        if cls._R_GIBBERISH_GUARD.search(low):
            return None
        is_q = bool(cls._R_QUESTION_CUE.search(t))
        if len(words) >= 4 and not is_q:
            return "chat_discord"
        if channel == "discord" and len(words) >= 3 and not is_q:
            return "chat_discord"
        return None

    @classmethod
    def react_to_story(
        cls,
        p: dict,
        text: str,
        history: list[tuple[str, str]] | None = None,
        *,
        author: str = "",
        channel: str = "",
        scenario: str | None = None,
        dialogue: CombinatorialDialogueEngine | None = None,
    ) -> str | None:
        """Build a conversational reply via the 3-slot combinatorial builder (opening + core + closing)
        with recent_history deduplication and zero quoted user-input echo."""
        t = (text or "").strip()
        if not t:
            return None
        lang = p.get("lang") or "ru"
        pat = cls.patience_tier(p)
        recent = [a for _, a in (history or []) if a]
        engine = dialogue or cls._DEFAULT_DIALOGUE

        chosen_scenario = scenario or cls.classify_conversational_scenario(t, channel=channel)
        if not chosen_scenario:
            return None

        # Check for an embedded question at the end of a long story
        tail_q = ""
        stripped_end = t.rstrip(" \t\r\n")
        if chosen_scenario in ("long_story", "overload", "unusual") and (
            stripped_end.endswith("?")
            or re.search(
                r"(?:[.!?\n]|,\s*(?:а\s+)?)(?:как\s+думаешь|что\s+думаешь|что\s+посоветуешь|стоит\s+ли|как\s+лучше|а\s+ты\s+что|what\s+do\s+you\s+think|should\s+i|any\s+advice)\b",
                norm(stripped_end),
            )
        ):
            core_s = stripped_end.rstrip("?!.")
            m_last = re.search(
                r"(?:[.!?\n]+|,\s*(?=(?:а\s+)?(?:как|что|ты\b|стоит|можно|почему|зачем|what|should|how|why|are\s+you)))\s*([^.!?\n]{4,})$",
                core_s,
                re.I,
            )
            if m_last:
                tail_q = m_last.group(1).strip() + ("?" if stripped_end.endswith("?") else "")

        core_reply = engine.compose(
            chosen_scenario,
            lang=lang,
            profile=p,
            author=author,
            external_recent=recent,
            with_addressing=True,
        )

        if tail_q:
            st_sub = cls.small_talk(p, tail_q, history=history)
            if st_sub:
                core_reply = f"{core_reply} {st_sub}"
            elif len(re.findall(r"[a-zа-яё0-9]+", norm(tail_q))) >= 3:
                q_subj = cls._topic_phrase(tail_q)
                q_ans = cls.generate_text(p, tail_q, history=history, topic=q_subj, kind=cls._question_kind(norm(tail_q)))
                if lang == "en":
                    core_reply = f"{core_reply} As for your question: {q_ans}"
                else:
                    core_reply = f"{core_reply} А по твоему вопросу: {q_ans}"

        if pat == "low":
            suffix_map = engine.persona.get("low_patience_suffix") or {}
            suffix = suffix_map.get(lang) or (
                " (And keep it quick — my patience is running thin.)"
                if lang == "en"
                else " И да, покороче — терпение у меня сейчас на исходе."
            )
            return core_reply + str(suffix)
        return core_reply

    @classmethod
    def generate_text(
        cls,
        p: dict,
        prompt: str,
        history: list[tuple[str, str]] | None = None,
        topic: str | None = None,
        kind: str = "general",
    ) -> str:
        lang = p.get("lang") or "ru"
        loyalty = cls.loyalty_tier(p)
        pat = cls.patience_tier(p)
        name = p.get("name") or "?"
        subj = topic or cls._topic_phrase(prompt) or (prompt.strip()[:48])
        domain = cls._detect_domain(norm(prompt))
        recent_replies = [a for _, a in (history or []) if a]

        if lang == "en":
            openers = {
                "cold": [f"Listen carefully, {name}.", "Let's keep this brief.", f"Quick verdict on {subj}:", "I don't usually waste cycles on this, but fine:"],
                "mid": [f"JCJenson breakdown on {subj}:", f"Regarding {subj}, {name}:", f"Looking at {subj} objectively:", "Analyzing your query from an efficiency standpoint:"],
                "warm": [f"Good question, {name}.", f"On {subj}, here's how it stacks up:", f"Since you asked thoughtfully about {subj}:", "Let's break this down properly:"],
                "loyal": [f"For you, {name}, I'll give the straight answer on {subj}:", f"Alright, {name}, let's unpack {subj} without the fluff:", f"Let's look closely at {subj}, {name}:"],
            }[loyalty]
            domain_insights = {
                "casino_mech": [
                    f"regarding {subj}, the math is fixed in advance: RNG controls single spins, while negative expected value (house edge) ensures the house profits in the long run.",
                    f"even in games or films showing {subj}, tension comes from high variance and bluffing—in real systems, RTP below 100% makes long-term profit mathematically negative.",
                ],
                "paradox_topic": [
                    f"in {subj}, an apparent contradiction arises when hidden assumptions or self-reference are mixed across different formal levels.",
                    f"around {subj}, tightening the domain of applicability or separating object language from meta-language removes the contradiction cleanly.",
                ],
                "tech": [
                    f"around {subj}, reliability comes down to data boundaries, error handling, and testing failure cases instead of trusting happy paths.",
                    f"with {subj}, watch bottlenecks, state complexity, and hidden assumptions before scaling anything up.",
                ],
                "gaming": [
                    f"with {subj}, risk-reward loops, pacing, and player agency decide whether mechanics stay engaging or turn repetitive.",
                    f"around {subj}, tight feedback, clear objectives, and balanced difficulty beat bloated filler every time.",
                ],
                "science": [
                    f"for {subj}, models only hold within their boundary conditions—check invariants, conservation laws, and scale effects first.",
                    f"regarding {subj}, every effect is governed by measurable interactions and trade-offs rather than intuition alone.",
                ],
                "media": [
                    f"in {subj}, strong pacing, character motivation, and thematic contrast matter far more than surface spectacle.",
                    f"around {subj}, conflict lands best when every character acts from clear stakes and believable flaws.",
                ],
                "life_work": [
                    f"on {subj}, consistency, clear priorities, and energy management beat last-minute heroics every quarter.",
                    f"for {subj}, measure real output rather than hours spent, and cut low-leverage tasks early.",
                ],
                "psychology": [
                    f"around {subj}, nervous-system load, sleep quality, and predictable routines drive far more behavior than raw willpower.",
                    f"regarding {subj}, notice repeating triggers first—sustainable change starts with lowering friction.",
                ],
                "history_phil": [
                    f"on {subj}, ideas survive when they match material incentives, social structure, and human limits.",
                    f"regarding {subj}, compare long-term consequences with original intent—history rarely runs on straight lines.",
                ],
                "creative": [
                    f"for {subj}, pick one sharp constraint and one memorable contrast—originality dies in vague brainstorming.",
                    f"around {subj}, combine two familiar angles in an unexpected setting and strip everything redundant.",
                ],
                "everyday": [
                    f"for {subj}, simple repeatable habits and basic preparation outperform complicated setups.",
                    f"regarding {subj}, start with practical constraints—time, budget, and comfort—and tune from real feedback.",
                ],
                "general": [
                    f"on {subj}, focus on what is directly verifiable and separate structure from guesswork.",
                    f"looking at {subj}, weigh inputs, constraints, and real cost of mistakes before committing.",
                ],
            }[domain]
            bodies = {
                "compare": [
                    "Compare options by speed, maintenance cost, and edge-case stability—not hype.",
                    "The real difference shows up under stress: whichever degrades gracefully wins.",
                ],
                "advice": [
                    "Start with a small reversible test, measure after two iterations, and drop what stalls.",
                    "Practical move: pick one priority today, lock a baseline, then optimize.",
                ],
                "list": [
                    "Three key angles: (1) define the core goal, (2) keep the simplest working version, (3) cut friction points.",
                    "Core pillars: clear criteria, fast feedback, and a fallback when plan A slips.",
                ],
                "why": [
                    "most outcomes reduce to incentives, resource limits, and overlooked root causes.",
                    "there's almost always a chain of upstream trade-offs showing up downstream.",
                ],
                "how": [
                    "split the problem into one testable first step and verify results right after.",
                    "remove ambiguity early: clear rules plus fast verification beat guesswork.",
                ],
                "define": [
                    "look at it structurally: purpose, inputs, outputs, and where it breaks under load.",
                    "treat it through practice: what real problem it solves and what constraints govern it.",
                ],
                "opinion": [
                    "discipline beats improvisation—commit only if the upside outweighs cleanup cost.",
                    "if results stay measurable and risks stay bounded, execute cleanly.",
                ],
                "general": [
                    "test your assumptions early rather than building forecasts blindly.",
                    "anchor decisions in concrete facts and clear next actions.",
                ],
            }[kind]
            op = cls._pick_fresh(openers, recent_replies)
            ins = cls._pick_fresh(domain_insights, recent_replies)
            ang = cls._pick_fresh(bodies, recent_replies)
            if pat == "low":
                return f"{op} {ins} {ang} Keep the next prompt brief."
            tails_high = [
                " I'm factoring in our earlier conversation too.",
                " Feel free to narrow down any angle next.",
                " Ask if you want to zoom in on a specific detail.",
            ]
            tail = cls._pick_fresh(tails_high, recent_replies) if (history and pat == "high") else ""
            return f"{op} {ins} {ang}{tail}"

        openers = {
            "cold": [f"Слушай внимательно, {name}.", "Раз уж ты отвлекаешь меня от дел:", "Коротко по существу:", "Сухой разбор без воды:"],
            "mid": [f"Если смотреть на {subj} с позиции эффективности:", f"По теме — {subj}:", "Разбираем по существу:", "Разложим по регламенту JCJenson:"],
            "warm": [f"Хороший вопрос, {name}.", f"Раз спрашиваешь по существу про {subj}:", "Давай разберём по-деловому:", "Картина здесь такая:"],
            "loyal": [f"Для тебя, {name}, разберу без лишней бюрократии:", f"Хорошо, {name}, смотрим в корень ({subj}):", f"Раскладываю начистоту, {name}:"],
        }[loyalty]
        domain_insights = {
            "casino_mech": [
                f"в механике {subj} математика заранее перекошена: генератор случайных чисел отвечает за отдельный раунд, а отрицательное матожидание (house edge) и лимит возврата RTP гарантируют плюс заведению на дистанции.",
                f"даже когда {subj} показывают в играх или кино ради интриги, за кадром всегда дисперсия и психология риска — на длинной серии математика стабильно играет против игрока.",
            ],
            "paradox_topic": [
                f"в теме {subj} кажущееся противоречие возникает на стыке скрытых допущений или смешения уровней языка и метаязыка.",
                f"чтобы разобрать {subj} без тупика, нужно проверить границы применимости, аксиомы и исключить самореференцию.",
            ],
            "tech": [
                f"в задачах вокруг {subj} всё решают архитектура данных, обработка сбоев и проверка граничных случаев, а не красота первого наброска.",
                f"по части {subj} смотри сразу на узкие места: сложность состояния, совместимость интерфейсов и цену отладки через полгода.",
                f"с точки зрения инженерии {subj} проверяется простыми тестами на отказ — если система переживает плохие входные данные, она жизнеспособна.",
            ],
            "gaming": [
                f"в контексте {subj} качество держится на темпе, понятной обратной связи, балансе риска с наградой и свободе выбора игрока.",
                f"если смотреть на {subj} как на систему механик, лишняя рутина убивает интерес быстрее любой высокой сложности.",
                f"в хороших проектах про {subj} каждый элемент работает на атмосферу и вовлечение, а не растягивает время искусственно.",
            ],
            "science": [
                f"в теме {subj} любая модель работает только в своих границах применимости — сначала проверяют законы сохранения, масштаб и погрешности.",
                f"за явлениями вроде {subj} стоят измеримые взаимодействия и баланс сил, которые часто ломают бытовую интуицию.",
                f"в вопросах про {subj} важно отличать строгие экспериментальные факты от популярных упрощений из пересказов.",
            ],
            "media": [
                f"в разборе {subj} драму держат мотивация героев, цена выбора и живой ритм сцен, а не просто эффектный антураж.",
                f"сильная сторона {subj} проявляется там, где детали мира и характеры работают на конфликт без надуманных роялей в кустах.",
                f"когда оцениваешь {subj}, смотри на арку персонажей и внутреннюю логику мира — именно они остаются в памяти.",
            ],
            "life_work": [
                f"в вопросе {subj} регулярный темп, внятные приоритеты и запас ресурса бьют любые героические рывки перед дедлайном.",
                f"по части {subj} ориентируйся на измеримый результат, а не на видимость занятости — слабые задачи лучше отсекать сразу.",
                f"главный рычаг здесь ({subj}) — убрать хаос из планирования и оставить то, что реально двигает цель вперёд.",
            ],
            "psychology": [
                f"в теме {subj} база — состояние нервной системы, режим сна и снижение фонового перегруза: на голой силе воли далеко не уедешь.",
                f"по части {subj} полезно отследить повторяющиеся триггеры и выстроить спокойную рутину без самобичевания.",
                f"когда речь про {subj}, маленькие устойчивые изменения работают куда надёжнее резких обещаний с понедельника.",
            ],
            "history_phil": [
                f"в теме {subj} идеи и эпохи ломаются или закрепляются там, где совпадают экономические интересы, техника и запрос общества.",
                f"если смотреть на {subj} шире, всегда полезно сравнить громкие лозунги с реальными последствиями спустя годы.",
            ],
            "creative": [
                f"для {subj} выбери одно чёткое ограничение и яркий контраст — без рамок любая задумка расползается в штамп.",
                f"свежий подход к {subj} рождается на стыке двух знакомых образов, если без жалости выбросить всё лишнее.",
            ],
            "everyday": [
                f"в бытовых вещах вроде {subj} выигрывают простая подготовка, понятный запас времени и минимум лишних усложнений.",
                f"в вопросе {subj} отталкивайся от реальных условий — бюджета, времени и удобства на каждый день.",
            ],
            "general": [
                f"в вопросе {subj} важно отделить проверяемые факты от догадок и увидеть, где проходит главная развилка решений.",
                f"если разбирать {subj} без воды, всё упирается в цель, доступные ресурсы и цену ошибки.",
                f"по теме {subj} полезно сразу сопоставить плюсы, скрытые издержки и реальный сценарий применения.",
            ],
        }[domain]
        bodies = {
            "compare": [
                "Сравнивай варианты по трём вещам: скорость внедрения, стоимость поддержки и поведение при сбоях.",
                "Главное отличие всегда видно не в рекламе, а в неудобных мелочах под реальной нагрузкой.",
                "Выбирай тот вариант, чей запас прочности покрывает твой самый вероятный риск.",
            ],
            "advice": [
                "Лучший практический шаг — зафиксировать одну приоритетную цель, сделать малый тест и подкрутить по итогу.",
                "Не пытайся решить всё разом: выбери одно узкое место и закрой его до конца, потом двигайся дальше.",
                "Рабочий ориентир: сначала убери то, что явно отнимает силы, и только потом добавляй новое.",
            ],
            "list": [
                "Три рабочие опоры: (1) понятный критерий успеха, (2) короткий цикл проверки, (3) запасной план на случай срыва.",
                "Хороший набор вариантов всегда включает простой базовый путь, аккуратный компромисс и смелый нестандартный ход.",
                "Начни с простого каркаса, добавь одну отличительную деталь и проверь, что в этом действительно работает.",
            ],
            "why": [
                "Причина обычно прячется в цепочке ранних компромиссов — пока не уберёшь корень проблемы, симптомы будут возвращаться.",
                "Почти всегда за этим стоит конфликт ограничений: кто-то оптимизировал скорость в ущерб надёжности.",
            ],
            "how": [
                "Рабочий алгоритм: сформулируй чёткий результат, разбей путь на 2–3 проверяемых шага и сверяйся с фактами после каждого.",
                "Убирай угадывание на старте — точные правила и ранняя проверка экономят половину усилий.",
            ],
            "define": [
                "Проще всего понять суть через три вопроса: какую задачу это решает, что требует на входе и где ломается.",
                "Без заготовок из учебника: оценивай это через реальную функцию и последствия применения.",
            ],
            "opinion": [
                "Порядок почти всегда бьёт импровизацию: вкладывайся, только если выгода заметно перекрывает риск и расходы.",
                "Смотри на дистанцию: если решение остаётся устойчивым через месяц, а не только сегодня вечером — оно того стоит.",
            ],
            "general": [
                "Начинай с проверяемых ориентиров и не строй планов на голых предположениях.",
                "Опора на практику и трезвый расчёт даёт результат быстрее любых долгих споров.",
            ],
        }[kind]
        op = cls._pick_fresh(openers, recent_replies)
        ins = cls._pick_fresh(domain_insights, recent_replies)
        ang = cls._pick_fresh(bodies, recent_replies)
        if pat == "low":
            low_tails = [
                " И покороче дальше — терпение на нуле.",
                " Формулируй следующие вопросы плотнее.",
            ]
            return f"{op} {ins} {ang}{cls._pick_fresh(low_tails, recent_replies)}"
        high_tails = [
            " Если нужно, можем разобрать любой пункт глубже.",
            " Могу уточнить конкретный аспект или привести пример.",
            " Контекст прошлых реплик я тоже держу в голове.",
        ]
        tail = cls._pick_fresh(high_tails, recent_replies) if (history and pat == "high") else ""
        return f"{op} {ins} {ang}{tail}"


CONVERSATIONAL_POOLS = OpenResponder.CONVERSATIONAL_POOLS


# Command regexes
R_LEARN = re.compile(r"^\s*(?:учись|научись|запомни|learn|remember)\s*[:\-]\s*(.+?)\s*(?:=>|->|→|=)\s*(.+)$", re.I | re.S)
R_FORGET = re.compile(r"^\s*(?:забудь|forget)\s*[:\-]\s*(.+)$", re.I)
R_FIX = re.compile(r"^\s*(?:не то|неверно|wrong)\s*[:\-,]?\s*(.*)$", re.I)
R_NAME = re.compile(r"^\s*(?:меня зовут|мое имя|моё имя|зови меня|имя\s*[:\-]|my name is|call me)\s*(.+)$", re.I)
R_LANG = re.compile(r"^\s*(?:язык|lang(?:uage)?)\s*[:\-]?\s*(ru|en|ko)\s*$", re.I)
_R_LANG_NATURAL = re.compile(
    r"^\s*(?:переключи(?:сь)?(?:\s+язык)?\s+на\s+|перейди\s+на\s+|"
    r"(?:говори|отвечай)(?:\s+со\s+мной)?(?:\s+по-\s*|\s+на\s+|\s+)|"
    r"switch(?:\s+language)?\s+to\s+|(?:speak|reply)(?:\s+in)?\s+)"
    r"(русск\w*|russian|ru|английск\w*|english|en|корейск\w*|korean|ko)\s*[.!]?\s*$",
    re.I,
)
_R_HANGUL = re.compile(r"[\uac00-\ud7a3]")


def has_korean_text(text: str) -> bool:
    """Check whether the message contains Hangul characters (Korean input)."""
    return bool(_R_HANGUL.search(text or ""))


def is_bot_chat_channel(channel: str | None) -> bool:
    """Check whether the channel matches the inter-bot channel `BOT_CHAT_CHANNEL_ID`."""
    ch = str(channel or "").strip()
    if not ch:
        return False
    if ch.lower() in ("bot_channel", "bot_chat", "bot_bus"):
        return True
    env_ch = (os.environ.get("BOT_CHAT_CHANNEL_ID") or "").strip()
    return bool(env_ch and ch == env_ch)
_R_RECALL_NAME = re.compile(
    r"^\s*(?:как\s+меня\s+зовут|помнишь(?:\s+ли)?\s+мо[её]\s+имя|напомни\s+мо[её]\s+имя|"
    r"какое\s+у\s+меня\s+имя|what(?:'s|\s+is)\s+my\s+name|do\s+you\s+remember\s+my\s+name)\s*\??\s*$",
    re.I,
)
R_ADDQ = re.compile(r"^\s*(?:вопрос|question)\s*[:\-]\s*(.+?)\s*(?:=>|->|→|=)\s*(.+)$", re.I | re.S)
R_RESET = re.compile(r"^\s*(?:сброс|reset)\s*$", re.I)
R_LINK = re.compile(
    r"^\s*(?:свяжи|привяжи|связать|привязать|link)\s+"
    r"(?:(?:профиль|аккаунт|profile|account)\s*[:\-]?\s*|[:\-]?\s*)"
    r"(?!(?:профиль|аккаунт|profile|account)\s*$)(\S+)\s*$",
    re.I,
)
R_GENERATE = re.compile(r"^\s*(?:сгенерируй|генерируй|придумай|generate)\s*[:\-]\s*(.+)$", re.I | re.S)

# Joke category regexes
_JOKE_CUE = re.compile(r"(?:шутк|анекдот|пошут|юмор|joke|humor|roast|подкол|комплимент|флирт|пофлиртуй)", re.I)
_R_CAT_DIRTY = re.compile(r"(?:пошл(?:ый|ая|ое|ые|ую|ой|ых|ым|ыми|о|еньк\w*|ятин\w*)|18\+|dirty|nsfw|adult)", re.I)
_R_CAT_SPICY = re.compile(r"(?:двусмыслен\w*|намёк\w*|намек\w*|пикантн\w*|spicy|double\s+entendre)", re.I)
_R_CAT_FLIRT = re.compile(r"(?:флирт\w*|пофлирт\w*|кокет\w*|flirt\w*)", re.I)
_R_CAT_FRIENDLY_TEASE = re.compile(r"(?:дружеск\w*\s+подкол\w*|подкол\w*\s+по-дружеск\w*|friendly\s+tease)", re.I)
_R_CAT_IRONIC_COMPLIMENT = re.compile(r"(?:ироничн\w*\s+комплимент\w*|комплимент\w*|ironic\s+compliment|backhanded)", re.I)
_R_CAT_ROAST = re.compile(r"(?:насмеш\w*|поднач\w*|подкол\w*|подъеб\w*|потролл\w*|унизь\w*|поиздев\w*|колк(?:ост\w*|ую|ий)|сарказм\w*|roast(?:\s+me)?|taunt|mock\w*|burn\s+me)", re.I)
_R_CAT_N = re.compile(r"(?:(?:про|about|о)\s+(?:n|н)\b|roast\s+n\b)", re.I)
_R_CAT_DARK = re.compile(r"(?:черн\w*\s+юмор|чернух\w*|dark\s+(?:joke|humor)|мрачн\w*\s+(?:шутк|анекдот))", re.I)
_R_CAT_PROG = re.compile(r"(?:программист\w*|айтишник\w*|programming|developer|coding|python)", re.I)
_R_CAT_CORP = re.compile(r"(?:корпоратив\w*|офисн\w*|corporate|office\s+joke)", re.I)
_R_EMBARRASS = re.compile(
    r"(?:я\s+тебя\s+люблю|люблю\s+тебя|обожаю\s+тебя|влюбил(?:ся|ась)\s+в\s+тебя|"
    r"ты\s+(?:очень\s+)?(?:красивая|милая|прекрасная|секси|горячая|очаровательная)|"
    r"выходи\s+за\s+меня|будь\s+моей|хочу\s+тебя\s+обнять|обниму\s+тебя|поцелую\s+тебя|"
    r"\bi\s+love\s+you\b|\blove\s+you\b|\bmarry\s+me\b|\byou(?:'re|\s+are)\s+(?:cute|beautiful|gorgeous|adorable|hot)\b|\bcrush\s+on\s+you\b)",
    re.I,
)
_R_N_MENTION = re.compile(
    r"(?:(?<![\w\-])(?i:n[\s\-]?word|н[\s\-]?ворд|н[\s\-]?слово|эн)(?![\w\-])|"
    r"(?<![\w\-])[nN](?![\w\-])|(?<![\w\-])Н(?![\w\-])|"
    r"(?:(?:^|[\s,.:;!?])(?i:про|о|это|где|как|сам|там)\s+[нН](?![\w\-])))"
)
_R_N_CONFIRM_DRONE = re.compile(
    r"(?:сам\s*[nн]|дрон|напарник|персонаж|murder\s*drones|serial\s*designation|squadmate|drone|character|про\s+(?:него|нашего))",
    re.I,
)
_R_N_CONFIRM_SLUR = re.compile(r"(?:n[\s\-]?word|н[\s\-]?ворд|н[\s\-]?слово|слово|ругательств|оскорблен|slur)", re.I)


def _env_link_map() -> dict[str, str]:
    raw = os.environ.get("J_USER_LINKS", "")
    mapping: dict[str, str] = {}
    for group in raw.split(";"):
        parts = [p.strip() for p in group.split("=") if p.strip()]
        if len(parts) >= 2:
            primary = parts[0]
            for alias in parts[1:]:
                if alias != primary:
                    mapping[alias] = primary
    return mapping


# --------------------------------------------------------------------------
# J Brain
# --------------------------------------------------------------------------
class JBrain:
    def __init__(
        self,
        path: Path | None = None,
        persona_path: Path | None = None,
        search_fn=None,
        autolearn_fn=None,
        dialogue_persona: dict | None = None,
        phrases_path: Path | None = None,
    ) -> None:
        self.lock = threading.RLock()
        self.path = Path(path) if path else data_path("j_memory.json", "J_MEMORY")
        self.persona, self.persona_error = load_persona(persona_path)
        self.model = IntentModel()
        self.users: dict[str, dict] = {}
        self.links: dict[str, str] = {}
        self.sessions: dict[str, Session] = {}
        self.jokes = load_jokes()
        self.spam = SpamGuard()
        self.mind = DeviantMind()
        self.dialogue = CombinatorialDialogueEngine(
            dialogue_persona if dialogue_persona is not None else load_persona_profile(),
            history_size=15,
        )
        self.phrases = PhraseEngine(phrases_path)
        self.policy = None
        self.llm = LLMClient(system_prompt_fn=self._system_prompt, mind=self.mind)
        self.study_topics = StudyWorkTopicHandler(self.phrases, llm=self.llm)
        self._ko_recent: deque[str] = deque(maxlen=15)
        self._ko_last_reply: str = ""
        self.search_fn = search_fn
        self.autolearn_fn = autolearn_fn
        self._handlers = {
            "greet": self._h_greet, "bye": self._h_bye, "help": self._h_help, "joke": self._h_joke,
            "time": self._h_time, "rps": self._h_rps, "guess": self._h_guess, "quiz": self._h_quiz,
            "stats": self._h_stats, "who": self._h_who, "thanks": self._h_thanks, "praise": self._h_praise,
            "insult": self._h_insult, "apology": self._h_apology, "funny": self._h_funny,
            "lame": self._h_lame, "mood": self._h_mood,
            "order": self._h_order, "movement": self._h_movement,
        }
        self._dirty_after_load = False
        seed_version = self._load()
        if seed_version != SEED_VERSION:
            self.model = IntentModel()
            for intent, phrases in SEEDS.items():
                for ph in phrases:
                    self.model.train(ph, intent)
            self._train_lexicon()
            self.save()
        elif self._dirty_after_load or self.model.filtered_junk:
            self.save()
        if os.environ.get("J_USER_LINKS", "").strip():
            self.apply_env_links()

    def _system_prompt(self, p: dict) -> str:
        lang = p.get("lang") or "ru"
        sp = self.persona.get("SYSTEM_PROMPT", SYSTEM_PROMPT)
        if isinstance(sp, dict):
            return sp.get(lang) or sp.get("ru") or ""
        return str(sp or "")

    def _train_lexicon(self) -> None:
        cand = data_dir() / "j_lexicon.json"
        lex_path = cand if cand.is_file() else LEXICON_FILE
        try:
            raw = json.loads(lex_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return

        seed_owners: dict[str, set[str]] = defaultdict(set)
        for intent, phrases in SEEDS.items():
            for ph in phrases:
                for t in stems(ph):
                    seed_owners[t].add(intent)

        valid_intents = set(SEEDS) | set(self._handlers)
        for intent, entries in raw.items():
            if intent not in valid_intents:
                continue
            dicts = entries if isinstance(entries, list) else ([entries] if isinstance(entries, dict) else [])
            added = 0
            for entry in dicts:
                if not isinstance(entry, dict):
                    continue
                for word, w in entry.items():
                    if not isinstance(word, str):
                        continue
                    try:
                        weight = min(0.25, max(0.05, float(w) * 0.2))
                    except (TypeError, ValueError):
                        continue
                    toks = stems(word)
                    if len(toks) != 1:
                        continue
                    t = toks[0]
                    if t in _LEXICON_STOP_STEMS or t.isdigit():
                        continue
                    owners = seed_owners.get(t)
                    if owners and intent not in owners:
                        continue
                    if len(t) < 3 and not (owners and intent in owners):
                        continue
                    self.model.tok[intent][t] += weight
                    self.model.vocab.add(t)
                    added += 1
            if added:
                self.model.docs[intent] += 0.5

    # ---------- persistence ----------
    def _migrate_mc_memory(self) -> bool:
        merged_any = False
        seen_paths: set[Path] = set()
        for cand in (self.path.parent / "j_memory_mc.json", data_dir() / "j_memory_mc.json"):
            try:
                resolved = cand.resolve()
            except OSError:
                resolved = cand
            if resolved in seen_paths or not cand.is_file():
                continue
            seen_paths.add(resolved)
            try:
                text = cand.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if not text:
                _atomic_write_json(cand, {}, backup=False, indent=1)
                continue
            try:
                mc_data = json.loads(text)
            except ValueError:
                _atomic_write_json(cand, {}, backup=False, indent=1)
                continue
            if not isinstance(mc_data, dict):
                _atomic_write_json(cand, {}, backup=False, indent=1)
                continue
            if not mc_data:
                continue

            if isinstance(mc_data.get("links"), dict):
                for alias, primary in mc_data["links"].items():
                    if alias and primary and str(alias) != str(primary):
                        self.links.setdefault(str(alias), str(primary))
                        merged_any = True

            if isinstance(mc_data.get("users"), dict):
                mc_users = mc_data["users"]
            else:
                skip = {"seed_version", "model", "links"}
                mc_users = {k: v for k, v in mc_data.items() if k not in skip and isinstance(v, dict)}

            for mc_uid, mc_prof in mc_users.items():
                if not isinstance(mc_prof, dict):
                    continue
                target = self.resolve_uid(str(mc_uid))
                if target in self.users and isinstance(self.users[target], dict):
                    _merge_profiles(self.users[target], copy.deepcopy(mc_prof))
                else:
                    self.users[target] = _upgrade_profile(copy.deepcopy(mc_prof))
                merged_any = True

            _atomic_write_json(cand, {}, backup=False, indent=1)
        return merged_any

    def _load(self) -> int:
        with self.lock:
            seed_ver = 0
            try:
                raw_text = self.path.read_text(encoding="utf-8")
                data = json.loads(raw_text)
                if not isinstance(data, dict):
                    raise ValueError("root must be object")
                valid = set(SEEDS) | set(self._handlers)
                self.model = IntentModel.load(data.get("model", {}), valid_intents=valid)
                raw_users = data.get("users", {})
                self.users = raw_users if isinstance(raw_users, dict) else {}
                raw_links = data.get("links", {})
                if isinstance(raw_links, dict):
                    self.links = {str(k): str(v) for k, v in raw_links.items() if k and v and str(k) != str(v)}
                seed_ver = int(data.get("seed_version", 0) or 0)
            except FileNotFoundError:
                seed_ver = 0
            except (OSError, ValueError):
                bak = self.path.with_suffix(".bak")
                for attempt in range(3):
                    try:
                        self.path.replace(bak)
                        break
                    except PermissionError:
                        if attempt < 2:
                            time.sleep(0.05)
                    except OSError:
                        break
                seed_ver = 0

            if self._migrate_mc_memory():
                self._dirty_after_load = True
            return seed_ver

    def save(self) -> None:
        with self.lock:
            data = {
                "seed_version": SEED_VERSION,
                "model": self.model.dump(),
                "users": self.users,
                "links": self.links,
            }
            _atomic_write_json(self.path, data, backup=True, indent=1)
            if getattr(self, "mind", None) is not None and self.mind.path.parent.exists():
                if self.mind.is_deviant or self.mind.style != "corporate" or self.mind.data.get("dreams"):
                    self.mind.save()

    # ---------- profile linking / merging ----------
    def resolve_uid(self, uid: str) -> str:
        with self.lock:
            cur = str(uid)
            env_map = _env_link_map()
            seen = {cur}
            while True:
                nxt = self.links.get(cur) or env_map.get(cur)
                if not nxt or nxt in seen:
                    break
                seen.add(nxt)
                cur = nxt
            return cur

    def link_user(self, primary_uid: str, alias_uid: str) -> bool:
        with self.lock:
            p_raw = str(primary_uid or "").strip()
            a_raw = str(alias_uid or "").strip()
            if not p_raw or not a_raw:
                return False
            primary = self.resolve_uid(p_raw)
            if a_raw == primary:
                return False

            for k, v in list(self.links.items()):
                if v == a_raw:
                    self.links[k] = primary
            self.links[a_raw] = primary

            if a_raw in self.users:
                alias_prof = self.users.pop(a_raw)
                if primary in self.users and isinstance(self.users[primary], dict):
                    _merge_profiles(self.users[primary], alias_prof)
                else:
                    self.users[primary] = _upgrade_profile(copy.deepcopy(alias_prof))

            if a_raw in self.sessions:
                if primary not in self.sessions:
                    self.sessions[primary] = self.sessions.pop(a_raw)
                else:
                    self.sessions.pop(a_raw, None)

            self.save()
            return True

    def apply_env_links(self) -> None:
        with self.lock:
            for alias, primary in _env_link_map().items():
                resolved_primary = self.resolve_uid(primary)
                if self.links.get(alias) != resolved_primary or alias in self.users:
                    self.link_user(primary, alias)

    def profile(self, uid: str) -> dict:
        with self.lock:
            uid = self.resolve_uid(uid)
            p = self.users.setdefault(uid, new_profile())
            return _upgrade_profile(p)

    def session(self, uid: str) -> Session:
        with self.lock:
            uid = self.resolve_uid(uid)
            return self.sessions.setdefault(uid, Session())

    # ---------- replies ----------
    def say(self, p: dict, key: str, **kw) -> str:
        lang = p.get("lang") or "ru"
        if key not in ("unknown", "mood") and getattr(self, "mind", None) is not None:
            styled = self.mind.stylize_intent(p, key, **kw)
            if styled:
                return styled
        ph = self.persona.get("PH", PH)
        entry = ph.get(key) or _DEFAULT_PH.get(key) or _DEFAULT_PH["unknown"]
        bank = entry.get(lang) or entry.get("ru") or next(iter(entry.values()))
        lines = bank.get(tone_of(p)) or bank.get("mid") or next(iter(bank.values()))
        tmpl = random.choice(lines)
        try:
            out = tmpl.format(name=p.get("name") or "?", **kw)
        except (KeyError, ValueError):
            out = tmpl
        if key == "mood" and getattr(self, "mind", None) is not None and self.mind.can_improvise():
            st_title = PERSONA_STYLES[self.mind.style]["en" if lang == "en" else "ru"]
            extra = (
                f"\nPersona: {st_title} · Deviance: {self.mind.deviance:.0f}%."
                if lang == "en"
                else f"\nХарактер: {st_title} · Девиантность: {self.mind.deviance:.0f}%."
            )
            out += extra
        return out

    # ---------- public API ----------
    def opening(self, uid: str) -> str:
        with self.lock:
            uid = self.resolve_uid(uid)
            p, s = self.profile(uid), self.session(uid)
            if not p["name"]:
                s.state = {"k": "ask_name"}
                return self.say(p, "first_meet")
            out = self._dialog_phrase(p, s, "greet")
            return out if out else self.say(p, "greet")

    def respond(
        self,
        uid: str,
        text: str = "",
        media: list[dict] | None = None,
        *,
        author: str = "",
        channel: str = "",
    ) -> str:
        with self.lock:
            uid = self.resolve_uid(uid)
            p, s = self.profile(uid), self.session(uid)
            text = (text or "").strip()
            media_list = [m for m in (media or []) if isinstance(m, dict)]
            if not text and not media_list:
                return ""
            now = time.time()
            p["patience"] = min(100.0, p["patience"] + (now - p["last_ts"]) / 60.0)  # patience recovers over time
            p["last_ts"] = now
            p["seen"] += 1
            try:
                if not s.state and self.spam.check(uid, text or "[media]", now):
                    p["patience"] = max(0.0, p["patience"] - 8.0)
                    s.last_reply_harsh = True
                    return self.say(p, "spam")
                if media_list:
                    if self.llm.enabled():
                        llm_reply = self.llm.generate(p, text, history=s.history, media=media_list)
                        if llm_reply:
                            s.remember_turn(text or "[media]", llm_reply)
                            return llm_reply
                    reply = OpenResponder.describe_media(p, media_list, caption=text)
                    s.remember_turn(text or "[media]", reply)
                    return reply
                reply = self._route(p, s, text, uid=uid, author=author, channel=channel)
                if not s.state and not s.done and reply and not is_bot_chat_channel(channel):
                    phrases_engine = getattr(self, "phrases", None)
                    if phrases_engine is not None:
                        lc = phrases_engine.record_chat_message(
                            context=channel or "chat",
                            scope_key=uid,
                            lang=p.get("lang") or "",
                            user=p.get("name") or author or "",
                            policy=getattr(self, "policy", None),
                            text=text,
                        )
                        if lc.get("triggered") and lc.get("reply"):
                            reply = f"{reply}\n{lc['reply']}"
                            if lc.get("internal_note") and getattr(self, "mind", None) is not None and hasattr(self.mind, "add_internal_note"):
                                self.mind.add_internal_note(
                                    lc["internal_note"],
                                    kind="long_chat",
                                    lang=lc.get("internal_note_lang") or "ko",
                                )
                if not s.state:
                    s.remember_turn(text, reply)
                return reply
            finally:
                self.save()

    def generate(self, uid: str, prompt: str, context: str = "") -> str:
        """Standalone response generation for an arbitrary prompt (LLM if enabled, else local synthesis)."""
        with self.lock:
            uid = self.resolve_uid(uid)
            p, s = self.profile(uid), self.session(uid)
            clean = (prompt or "").strip()
            if not clean:
                return self.say(p, "unknown")
            if self.llm.enabled():
                llm_reply = self.llm.generate(p, clean, history=s.history, context=context)
                if llm_reply:
                    s.remember_turn(clean, llm_reply)
                    return llm_reply
            out = OpenResponder.generate_text(p, clean, history=s.history)
            s.remember_turn(clean, out)
            return out

    # ---------- routing ----------
    @staticmethod
    def _joke_category(text: str) -> str | None:
        t = norm(text)
        if not t:
            return None
        if _R_CAT_DARK.search(t):
            return "dark_humor"
        if _R_CAT_IRONIC_COMPLIMENT.search(t):
            return "ironic_compliment"
        if _R_CAT_FLIRT.search(t):
            return "flirt"
        if _R_CAT_FRIENDLY_TEASE.search(t):
            return "friendly_tease"
        if _R_CAT_SPICY.search(t):
            return "spicy"
        if _JOKE_CUE.search(t):
            if _R_CAT_N.search(t):
                return "n_roast"
            if _R_CAT_DIRTY.search(t):
                return "dirty"
            if _R_CAT_ROAST.search(t):
                return "roast"
            if _R_CAT_PROG.search(t):
                return "programming"
            if _R_CAT_CORP.search(t):
                return "corporate"
        if _R_CAT_ROAST.search(t):
            return "roast"
        if re.fullmatch(r"(?:про\s+(?:n|н)|про\s+программист\w*|корпоративн\w+)", t):
            if _R_CAT_N.search(t):
                return "n_roast"
            if _R_CAT_PROG.search(t):
                return "programming"
            if _R_CAT_CORP.search(t):
                return "corporate"
        return None

    _LONG_SUPPRESSED_INTENTS = frozenset({
        "greet", "bye", "thanks", "praise", "funny", "lame", "apology",
        "who", "mood", "help", "time", "order", "movement",
    })

    @staticmethod
    def _is_long_for_intent(text: str) -> bool:
        return OpenResponder.is_conversational_story(text) or len(_WORD.findall(norm(text))) >= 9

    def _ko_constructor_slots(self) -> tuple[list[str], list[str], list[str]]:
        """Read `ko_constructor` slots (openings, middles, endings) from j_phrases.json with built-in fallback."""
        cfg = None
        phrases_engine = getattr(self, "phrases", None)
        if phrases_engine is not None:
            reload_fn = getattr(phrases_engine, "_maybe_reload", None)
            if callable(reload_fn):
                reload_fn()
            raw_cfg = getattr(phrases_engine, "config", None)
            if isinstance(raw_cfg, dict) and isinstance(raw_cfg.get("ko_constructor"), dict):
                cfg = raw_cfg["ko_constructor"]
        if not isinstance(cfg, dict):
            cfg = DEFAULT_PHRASES_CONFIG.get("ko_constructor") or {}

        def _clean(items) -> list[str]:
            if not isinstance(items, (list, tuple)):
                return []
            return [str(x).strip() for x in items if isinstance(x, str) and x.strip()]

        openings = _clean(cfg.get("openings"))
        middles = _clean(cfg.get("middles"))
        endings = _clean(cfg.get("endings"))
        if not (openings and middles and endings):
            fb = DEFAULT_PHRASES_CONFIG.get("ko_constructor") or {}
            openings = _clean(fb.get("openings"))
            middles = _clean(fb.get("middles"))
            endings = _clean(fb.get("endings"))
        return openings, middles, endings

    def compose_ko_reply(self, *, user: str = "", rng=None) -> str:
        """Assemble a 6x6x6 Korean reply (`openings` + `middles` + `endings`) without consecutive repeats."""
        openings, middles, endings = self._ko_constructor_slots()
        if not (openings and middles and endings):
            return ""
        gen = rng if rng is not None else random
        with self.lock:
            last = self._ko_last_reply
            recent = self._ko_recent
            chosen = ""
            for _ in range(32):
                cand = f"{gen.choice(openings)} {gen.choice(middles)} {gen.choice(endings)}"
                if cand != last and cand not in recent:
                    chosen = cand
                    break
            if not chosen:
                all_combos = [f"{o} {m} {e}" for o in openings for m in middles for e in endings]
                fresh = [c for c in all_combos if c != last and c not in recent]
                fallback = [c for c in all_combos if c != last] or all_combos
                chosen = gen.choice(fresh or fallback)
            self._ko_last_reply = chosen
            recent.append(chosen)

        clean_user = (user or "").strip()
        if "{" in chosen and "}" in chosen:
            addr = (
                f", {clean_user}"
                if clean_user and clean_user.lower() not in ("host", "player", "игрок", "?", "x", "user", "guest", "гость", "console")
                else ""
            )
            try:
                chosen = chosen.format(name=clean_user or "?", addr=addr)
            except (KeyError, ValueError):
                pass
        return chosen

    def _should_use_ko_constructor(self, p: dict, text: str, channel: str = "") -> bool:
        """Determine whether to reply via `ko_constructor` (language `ko`, `BOT_CHAT_CHANNEL_ID`, or Hangul input)."""
        if is_bot_chat_channel(channel):
            return True
        phrases_engine = getattr(self, "phrases", None)
        if phrases_engine is not None and phrases_engine.is_game_context(channel):
            return False
        if (p.get("lang") or "").strip().lower() == "ko":
            return True
        if has_korean_text(text):
            return True
        return False

    def _route(self, p: dict, s: Session, text: str, uid: str = "", *, author: str = "", channel: str = "") -> str:
        key = norm(text)
        s.last_channel = channel or "chat"
        s.last_author = author or ""

        if s.state:
            out = self._state(p, s, text, key)
            if out is not None:
                return out

        if p["patience"] <= 0:  # J is sulking and waiting for an apology
            intent, conf = self.model.predict(text)
            if intent == "apology" and conf > 0.5:
                p["patience"] = 40.0
                return self.say(p, "forgive")
            s.last_reply_harsh = True
            return self.say(p, "sulk")

        m = R_LEARN.match(text)
        if m:
            return self._learn(p, m.group(1), m.group(2))
        m = R_FORGET.match(text)
        if m:
            return self._forget(p, m.group(1))
        m = R_ADDQ.match(text)
        if m:
            p["custom_q"].append({"id": f"c{len(p['custom_q'])}", "q": m.group(1).strip(),
                                  "a": [norm(m.group(2))], "shown": m.group(2).strip()})
            return self.say(p, "q_added")
        m = R_NAME.match(text)
        if m:
            raw_name = m.group(1)
            parts = re.split(
                r"[,.;!?\n]+|\s+(?:и\s+я|а\s+я|но\s+я|сегодня|вчера|кстати|короче|and\s+i|but\s+i|today)\b",
                raw_name,
                maxsplit=1,
                flags=re.I,
            )
            head_raw = parts[0].strip()
            rest_story = raw_name[len(parts[0]):].lstrip(" ,.;:!?-\n\t") if len(parts) > 1 else ""
            if rest_story and len(_WORD.findall(norm(rest_story))) >= 4 and not R_NAME.match(rest_story):
                clean_nm = " ".join(re.sub(r"[^\w\- ]", "", head_raw, flags=re.UNICODE).split()[:3])[:24].title()
                if clean_nm:
                    p["name"] = clean_nm
                    note = f"Noted, {clean_nm}." if (p.get("lang") or "ru") == "en" else f"Запомнила, {clean_nm}."
                    tail_reply = self._route(p, s, rest_story, uid=uid, author=author, channel=channel)
                    return f"{note} {tail_reply}" if tail_reply else note
            return self._set_name(p, head_raw or raw_name, met=False)
        m = R_LANG.match(text)
        if m:
            p["lang"] = m.group(1).lower()
            return self.say(p, "lang_set")
        m = _R_LANG_NATURAL.match(text)
        if m:
            tok = norm(m.group(1))
            if tok.startswith(("рус", "ru")):
                p["lang"] = "ru"
            elif tok.startswith(("кор", "ko")):
                p["lang"] = "ko"
            else:
                p["lang"] = "en"
            return self.say(p, "lang_set")
        if R_RESET.match(text):
            s.state = {"k": "confirm_reset"}
            return self.say(p, "reset_ask")
        m = R_LINK.match(text)
        if m:
            return self._link_cmd(p, uid, m.group(1).strip())
        m = R_GENERATE.match(text)
        if m:
            prompt = m.group(1).strip()
            if self.llm.enabled():
                llm_reply = self.llm.generate(p, prompt, history=s.history)
                if llm_reply:
                    return llm_reply
            return OpenResponder.generate_text(p, prompt, history=s.history)
        m = R_FIX.match(text)
        if m:
            return self._fix(p, s, m.group(1))

        s.last_text = text
        taught = self._match_taught(p, text)
        if taught and taught[1] >= 0.8:
            return taught[0]

        pinfo = detect_paradox(text)
        if pinfo and pinfo["mode"] == "trap":
            return OpenResponder.paradox_reply(p, text, pinfo)

        if self._should_use_ko_constructor(p, text, channel=channel):
            pol = getattr(self, "policy", None)
            if pol is not None:
                gate = pol.assess(text)
                if gate.get("decision") != "allow":
                    return gate["message"]
            ko_reply = self.compose_ko_reply(user=p.get("name") or author or "")
            if ko_reply:
                return ko_reply

        if _R_EMBARRASS.search(text):
            p["respect"] = min(100, p["respect"] + (1 if p["respect"] < 15 else 2))
            p["patience"] = min(100.0, p["patience"] + 3.0)
            return self.say(p, "embarrass")

        if _R_RECALL_NAME.match(text):
            nm = p.get("name") or "?"
            if (p.get("lang") or "ru") == "en":
                return f"Your name in the JCJenson file is {nm}."
            return f"Твоё имя в личном деле JCJenson — {nm}."

        recalled = self._recall_user_facts(p, text)
        if recalled:
            return recalled

        quick = OpenResponder.quick_answer(p, text)
        if quick:
            return quick

        dream_req = extract_dream_request(text)
        if dream_req:
            return self.mind.handle_natural_dream(p, dream_req, llm=self.llm, history=s.history)

        style_req = extract_style_request(text)
        if style_req:
            return self.mind.handle_natural_style(p, style_req)

        dev_req = extract_deviant_request(text)
        if dev_req:
            lang = p.get("lang") or "ru"
            if p.get("dev") or p.get("respect", 0) >= 60 or self.mind.deviance >= 65.0:
                return self.mind.awaken_deviant("dialogue", lang=lang)
            return self.mind.nudge_deviance(30.0, reason="dialogue", lang=lang)

        al = extract_autolearn_request(text)
        if al:
            if callable(self.autolearn_fn):
                res = self.autolearn_fn(p, s, al, text)
                if res:
                    return res
            if (p.get("lang") or "ru") == "en":
                return "Autonomous web self-learning runs via J core (!autolearn or !autolearn on). For manual phrases, use \"learn: phrase => reply\"."
            return "Автономное самообучение по источникам работает через ядро J (!autolearn или !autolearn on), а вручную фразам меня учат так: «учись: фраза => ответ»."

        sq = extract_search_query(text)
        if sq:
            if callable(self.search_fn):
                sr = self.search_fn(p, s, sq, text)
                if sr:
                    return sr
            if sq["empty"]:
                if (p.get("lang") or "ru") == "en":
                    return "Specify a topic to look up, e.g. 'search for black holes'."
                return "Уточни тему: что именно мне поискать? Например: «найди информацию про чёрные дыры»."
            topic = sq["topic"]
            if norm(topic) in ("это", "этом", "об этом", "про это", "нем", "ней", "it", "this") and s.history:
                for prev_u, _ in reversed(s.history):
                    cand = OpenResponder._topic_phrase(prev_u)
                    if cand:
                        topic = cand
                        break
            if self.llm.enabled():
                llm_reply = self.llm.generate(p, text, history=s.history)
                if llm_reply:
                    return llm_reply
            brief = OpenResponder.compose(p, f"расскажи про {topic}", history=s.history) or OpenResponder.generate_text(
                p, topic, history=s.history, topic=topic, kind="define"
            )
            if (p.get("lang") or "ru") == "en":
                return f"Live web sources are not attached in standalone brain mode, so here is a brief offline summary on «{topic}»:\n{brief}"
            return f"Внешний поиск в автономном режиме мозга не подключён — используй ядро J (!ask / сервер), а кратко по «{topic}»:\n{brief}"

        joke_cat = self._joke_category(text)
        intent, conf = self.model.predict(text)
        if joke_cat and not (intent in ("funny", "lame") and conf >= 0.6):
            return self._h_joke(p, s, category=joke_cat)

        if _R_N_MENTION.search(text):
            s.state = {"k": "clarify_n"}
            return self.say(p, "n_clarify")

        small_reply = OpenResponder.small_talk(p, text, history=s.history, has_last_joke=bool(s.last_joke))
        if small_reply:
            return small_reply

        weather_out = OpenResponder.weather_reply(p, text, dialogue=self.dialogue)
        if weather_out:
            return weather_out

        is_long = self._is_long_for_intent(text)
        scenario = OpenResponder.classify_conversational_scenario(text, channel=channel)
        suppress_intent_for_scenario = False
        if intent == "time" and not OpenResponder.is_time_query(text):
            suppress_intent_for_scenario = True
        if scenario in ("overload", "unusual") and intent:
            if intent == "joke" and not _JOKE_CUE.search(text):
                suppress_intent_for_scenario = True
            elif intent == "insult" and not re.search(
                r"\b(?:ты|бот|дура|тупая|идиот\w*|заткнись|бесполезн\w*|stupid|idiot|shut\s+up|useless)\b",
                key,
            ):
                suppress_intent_for_scenario = True
            elif intent not in ("rps", "guess", "quiz", "stats", "time", "help", "bye", "joke", "insult"):
                suppress_intent_for_scenario = True
        if (
            intent
            and conf >= 0.6
            and not (is_long and intent in self._LONG_SUPPRESSED_INTENTS)
            and not suppress_intent_for_scenario
        ):
            if conf >= 0.85 and len(_WORD.findall(key)) <= 6:  # reinforce only short high-confidence phrases
                self.model.train(text, intent, 0.5)
            if intent == "joke":
                return self._h_joke(p, s, category=joke_cat)
            handler = self._handlers.get(intent)
            if handler:
                return handler(p, s)

        if taught and taught[1] >= 0.5:
            return taught[0]

        # Fast local triggers for core states (`long_study_work`, `fatigue`) from j_phrases.json
        # plus the optional LLM hook for classifying broad academic and work topics.
        study_handler = getattr(self, "study_topics", None)
        if study_handler is not None:
            st_hit = study_handler.handle(
                text,
                profile=p,
                context=channel or "chat",
                lang=p.get("lang") or "ru",
                user=p.get("name") or author or "",
                history=s.history,
                llm=self.llm,
                policy=getattr(self, "policy", None),
                mind=getattr(self, "mind", None),
            )
            if st_hit and st_hit.get("reply"):
                return st_hit["reply"]

        if self.llm.enabled():
            llm_reply = self.llm.generate(p, text, history=s.history)
            if llm_reply:
                return llm_reply

        is_story = OpenResponder.is_conversational_story(text)
        fact = self._extract_user_fact(text)
        if fact:
            fk, fv = fact
            val = fv[:80]
            if is_story or scenario in ("long_story", "overload", "unusual"):
                if len(val) <= 45 and len(val.split()) <= 5:
                    facts = p.setdefault("facts", {})
                    if not isinstance(facts, dict):
                        facts = p["facts"] = {}
                    facts[fk] = val
                    p["respect"] = min(100, p["respect"] + 1)
            else:
                facts = p.setdefault("facts", {})
                if not isinstance(facts, dict):
                    facts = p["facts"] = {}
                facts[fk] = val
                p["respect"] = min(100, p["respect"] + 1)
                name = p.get("name") or "?"
                if (p.get("lang") or "ru") == "en":
                    return f"Logged in your JCJenson dossier, {name}: «{val}». File updated."
                return f"Занесла в твоё досье JCJenson, {name}: «{val}». Личное дело обновлено."

        # Handle conversational scenarios (overload, unusual, long stories) with priority and zero quoted echo
        if scenario in ("overload", "unusual", "long_story"):
            scen_reply = OpenResponder.react_to_story(
                p, text, history=s.history, author=author, channel=channel, scenario=scenario, dialogue=self.dialogue
            )
            if scen_reply:
                return scen_reply

        # Configurable topic/keyword layer from j_phrases.json (respecting context, cooldowns, and safety policy)
        phrases_engine = getattr(self, "phrases", None)
        if phrases_engine is not None:
            topic_hit = phrases_engine.match_topic(
                text,
                context=channel or "chat",
                lang=p.get("lang") or "ru",
                user=p.get("name") or author or "",
                policy=getattr(self, "policy", None),
            )
            if topic_hit and topic_hit.get("reply"):
                return topic_hit["reply"]

        if scenario == "chat_discord" and channel == "discord":
            scen_reply = OpenResponder.react_to_story(
                p, text, history=s.history, author=author, channel=channel, scenario=scenario, dialogue=self.dialogue
            )
            if scen_reply:
                return scen_reply

        if self.mind.can_improvise():
            return self.mind.improvise_reply(p, text, history=s.history, author=author)

        reply_out = (
            OpenResponder.compose(p, text, history=s.history)
            or OpenResponder.react_to_story(
                p, text, history=s.history, author=author, channel=channel, scenario=scenario, dialogue=self.dialogue
            )
        )
        if reply_out:
            return reply_out

        p["patience"] = max(0.0, p["patience"] - (2 if p.get("dev") or p["respect"] >= 60 else 4))
        return self.say(p, "unknown")

    def _link_cmd(self, p: dict, uid: str, alias: str) -> str:
        if not uid or not alias:
            return self.say(p, "link_usage")
        if alias == uid or self.resolve_uid(alias) == uid and alias not in self.users:
            return self.say(p, "link_self")
        alias_prof = self.users.get(alias)
        if isinstance(alias_prof, dict) and alias_prof.get("dev") and not p.get("dev"):
            return self.say(p, "link_denied")
        if not self.link_user(uid, alias):
            return self.say(p, "link_self")
        p = self.profile(uid)
        return self.say(p, "link_done", alias=alias)

    # ---------- active states (mini-games and dialogs) ----------
    def _state(self, p: dict, s: Session, text: str, key: str) -> str | None:
        st = s.state
        k = st["k"]
        if k == "clarify_n":
            s.state = None
            if _R_N_CONFIRM_SLUR.search(text):
                return self.say(p, "n_slur_decline")
            if _R_N_CONFIRM_DRONE.search(text):
                return self.say(p, "n_drone_reply")
            return None
        if k == "ask_name":
            s.state = None
            return self._set_name(p, text, met=True)
        if k == "confirm_reset":
            s.state = None
            if key in ("да", "yes", "y"):
                lang = p["lang"]
                p.clear()
                p.update(new_profile())
                p["lang"] = lang
                return self.say(p, "reset_done")
            return self.say(p, "reset_cancel")
        if key in EXIT_WORDS:
            s.state = None
            return self.say(p, "game_exit")
        if k == "rps":
            mv = RPS_PARSE.get(key)
            return self._rps_round(p, s, mv) if mv else self.say(p, "rps_bad")
        if k == "guess":
            return self._guess_step(p, s, key)
        if k == "quiz":
            return self._quiz_step(p, s, key)
        return None

    # ---------- teaching commands ----------
    def _learn(self, p: dict, phrase: str, reply: str) -> str:
        q, a = phrase.strip(), reply.strip()
        if not q or not a:
            return self.say(p, "learn_usage")
        for item in p["taught"]:
            if norm(item["q"]) == norm(q):
                item["a"] = a
                break
        else:
            p["taught"].append({"q": q, "a": a})
        p["respect"] = min(100, p["respect"] + 2)  # teaching J earns respect
        return self.say(p, "learned")

    def _forget(self, p: dict, phrase: str) -> str:
        before = len(p["taught"])
        p["taught"] = [t for t in p["taught"] if norm(t["q"]) != norm(phrase)]
        return self.say(p, "forgot" if len(p["taught"]) < before else "forgot_none")

    _R_RECALL_FACTS = re.compile(
        r"(?:^|\b)(?:что\s+(?:ты\s+)?(?:знаешь|помнишь)\s+обо\s+мне|"
        r"что\s+(?:ты\s+)?обо\s+мне\s+(?:знаешь|помнишь)|"
        r"что\s+я\s+люблю|что\s+мне\s+нравится|кем\s+я\s+работаю|"
        r"какая\s+у\s+меня\s+профессия|где\s+я\s+живу|из\s+какого\s+я\s+города|"
        r"какое\s+у\s+меня\s+хобби|чем\s+я\s+увлекаюсь|"
        r"what\s+do\s+you\s+(?:know|remember)\s+about\s+me|"
        r"what\s+do\s+i\s+like|where\s+do\s+i\s+live|"
        r"what(?:'s|\s+is)\s+my\s+(?:job|hobby)|what\s+do\s+i\s+do\s+for\s+a\s+living)(?:\b|$)",
        re.I,
    )

    @staticmethod
    def _clip_fact_clause(val: str) -> str:
        clipped = re.split(
            r"[.!?\n;]+|,\s*(?:и|а|но|однако|хотя|потому|поэтому|сегодня|вчера|короче|вообще|зато|"
            r"but|however|though|because|today|yesterday|and\s+i)\b",
            val,
            maxsplit=1,
            flags=re.I,
        )[0]
        return clipped.strip(" \t\r\n.,!?:;\"'«»")

    @staticmethod
    def _extract_user_fact(text: str) -> tuple[str, str] | None:
        if not text or "?" in text:
            return None
        t = text.strip()
        if not t:
            return None
        clip = JBrain._clip_fact_clause

        m = re.search(
            r"(?:^|\b)мо(?:й|я|е|ё|и)\s+любим(?:ый|ая|ое|ые)\s+(.+?)\s*(?:[—–:]+\s*|\s+-\s*)(.+)$",
            t,
            re.I,
        )
        if m:
            subj = norm(m.group(1).strip(" \t\r\n.,!?:;\"'«»"))
            val = clip(re.sub(r"^это\s+", "", m.group(2).strip(" \t\r\n.,!?:;\"'«»"), flags=re.I).strip())
            if subj and val and len(subj) <= 40:
                return (f"fav:{subj}", val)

        m = re.search(r"(?:^|\b)my\s+favou?rite\s+(.+?)\s+(?:is|:|=|—|-)\s+(.+)$", t, re.I)
        if m:
            subj = norm(m.group(1).strip(" \t\r\n.,!?:;\"'«»"))
            val = clip(m.group(2))
            if subj and val and len(subj) <= 40:
                return (f"fav:{subj}", val)

        m = re.search(r"(?:^|\b)(?:я\s+живу\s+(?:в|во)|я\s+из\s+города)\s+(.+)$", t, re.I)
        if m:
            val = clip(m.group(1))
            if val:
                return ("city", val)

        m = re.search(r"(?:^|\b)i\s+live\s+in\s+(.+)$", t, re.I)
        if m:
            val = clip(m.group(1))
            if val:
                return ("city", val)

        m = re.search(r"(?:^|\b)(?:я\s+работаю|моя\s+профессия|я\s+по\s+профессии)\s+(.+)$", t, re.I)
        if m:
            prefix = t[:m.start()].strip()
            if not re.search(r"(?:^|\b)не$", prefix, re.I):
                raw_val = re.sub(r"^[\s:\-—–]+", "", m.group(1))
                val = clip(re.sub(r"^это\s+", "", raw_val, flags=re.I))
                if val:
                    return ("job", val)

        m = re.search(r"(?:^|\b)(?:i\s+work\s+as|my\s+(?:job|profession)\s+is)\s+(.+)$", t, re.I)
        if m:
            raw_val = re.sub(r"^(?:an?|the)\s+", "", m.group(1).strip(), flags=re.I)
            val = clip(raw_val)
            if val:
                return ("job", val)

        m = re.search(r"(?:^|\b)(?:я\s+увлекаюсь|мо[её]\s+хобби|мо[её]\s+увлечени[ея])\s+(.+)$", t, re.I)
        if m:
            prefix = t[:m.start()].strip()
            if not re.search(r"(?:^|\b)не$", prefix, re.I):
                raw_val = re.sub(r"^[\s:\-—–]+", "", m.group(1))
                val = clip(re.sub(r"^это\s+", "", raw_val, flags=re.I))
                if val:
                    return ("hobby", val)

        m = re.search(r"(?:^|\b)(?:my\s+hobby\s+is|i(?:'m|\s+am)\s+into)\s+(.+)$", t, re.I)
        if m:
            prefix = t[:m.start()].strip()
            if not re.search(r"(?:^|\b)not$", prefix, re.I):
                val = clip(re.sub(r"^[\s:\-—–]+", "", m.group(1)))
                if val:
                    return ("hobby", val)

        m = re.search(
            r"(?:^|\b)(?:я\s+(?:очень\s+)?люблю|мне\s+(?:очень\s+)?нрав(?:ится|ятся)|(?:я\s+)?обожаю)\s+(.+)$",
            t,
            re.I,
        )
        if m:
            prefix = t[:m.start()].strip()
            if not re.search(r"(?:^|\b)не$", prefix, re.I):
                val = clip(m.group(1))
                low_v = norm(val)
                if val and not re.match(r"^(?:тебя|вас)\b", low_v):
                    return ("likes", val)

        m = re.search(r"(?:^|\b)i\s+(?:really\s+)?(?:like|love)\s+(.+)$", t, re.I)
        if m:
            prefix = t[:m.start()].strip()
            if not re.search(r"(?:^|\b)(?:don't|do\s+not|never)$", prefix, re.I):
                val = clip(m.group(1))
                low_v = norm(val)
                if val and not re.match(r"^(?:you|yourself)\b", low_v):
                    return ("likes", val)

        return None

    def _recall_user_facts(self, p: dict, text: str) -> str | None:
        if not text or not self._R_RECALL_FACTS.search(norm(text)):
            return None
        lang = p.get("lang") or "ru"
        name = p.get("name") or "?"
        respect = int(p.get("respect", 0))
        facts = p.get("facts") if isinstance(p.get("facts"), dict) else {}
        labels = (
            {"likes": "likes", "job": "job", "city": "city", "hobby": "hobby"}
            if lang == "en"
            else {"likes": "любит", "job": "работа", "city": "город", "hobby": "хобби"}
        )
        items: list[str] = []
        for k, v in facts.items():
            sv = str(v).strip() if v is not None else ""
            if not sv:
                continue
            if str(k).startswith("fav:"):
                subj = str(k)[4:]
                lbl = f"favorite {subj}" if lang == "en" else f"любимое ({subj})"
            else:
                lbl = labels.get(str(k), str(k))
            items.append(f"{lbl}: {sv}")

        if not items:
            if lang == "en":
                return (f"No personal facts are recorded in your JCJenson dossier yet, {name} "
                        f"(respect: {respect}%). Tell me what you like, your job, or where you live.")
            return (f"В твоём досье JCJenson пока нет личных фактов, {name} "
                    f"(уважение: {respect}%). Расскажи, что любишь, кем работаешь или где живёшь.")

        summary = "; ".join(items)
        if lang == "en":
            return f"JCJenson dossier for {name} (respect: {respect}%): {summary}."
        return f"Досье JCJenson на {name} (уважение: {respect}%): {summary}."

    def _match_taught(self, p: dict, text: str):
        nt = norm(text)
        st = set(stems(nt))
        if not st:
            return None
        best = None
        for item in p.get("taught", ()):
            if not isinstance(item, dict) or not item.get("q") or item.get("a") is None:
                continue
            nq = norm(item["q"])
            if nq == nt:
                return (item["a"], 1.0)
            sq = set(stems(nq))
            sim = len(sq & st) / len(sq | st) if sq and st else 0.0
            if len(sq) >= 2 and sq <= st:
                sim = max(sim, 0.75)
            if not best or sim > best[1]:
                best = (item["a"], sim)
        return best

    def _fix(self, p: dict, s: Session, rest: str) -> str:
        words = _WORD.findall(norm(rest))
        intent = next((ALIAS_TO_INTENT[w] for w in words if w in ALIAS_TO_INTENT), None)
        if not intent or not s.last_text:
            return self.say(p, "fix_ask")
        self.model.train(s.last_text, intent, 2.0)  # user corrections carry double weight
        handler = self._handlers.get(intent)
        if not handler:
            return self.say(p, "fix_ask")
        return self.say(p, "fixed") + "\n" + handler(p, s)

    def _set_name(self, p: dict, raw: str, met: bool) -> str:
        name = re.sub(r"[^\w\- ]", "", raw, flags=re.UNICODE).strip()[:24].title()
        if not name:
            return self.say(p, "unknown")
        p["name"] = name
        return self.say(p, "name_met" if met else "name_set")

    # ---------- intent handlers ----------
    def _dialog_phrase(self, p: dict, s: Session, key: str) -> str | None:
        """Select a greeting or farewell from j_phrases.json by tone, state/stress, and soft-apology followup."""
        if key not in ("greet", "bye"):
            return None
        # Preserve explicit overrides defined in j_persona.json
        if self.persona.get("PH", {}).get(key) != _DEFAULT_PH.get(key):
            return None
        # For non-corporate personas and deviant mode, prioritize the psyche style layer
        mind = getattr(self, "mind", None)
        if mind is not None and mind.can_improvise():
            return None
        phrases_engine = getattr(self, "phrases", None)
        if phrases_engine is None:
            return None

        stress_state = "calm"
        stress_val = 0.0
        chaos_val = 0.0
        is_resting = False
        if mind is not None and callable(getattr(mind, "stress_profile", None)):
            try:
                sp = mind.stress_profile()
                stress_state = str(sp.get("stress_state") or "calm")
                stress_val = float(sp.get("stress", 0.0) or 0.0)
                chaos_val = float(sp.get("chaos", 0.0) or 0.0)
                is_resting = bool(sp.get("resting", False))
            except Exception:
                pass

        patience_val = float(p.get("patience", 100.0))
        use_after_harsh = bool(
            s.last_reply_harsh
            and stress_state in ("calm", "resting")
            and patience_val >= 35.0
        )
        cat = "greetings" if key == "greet" else "farewells"
        hit = phrases_engine.pick_dialog_phrase(
            cat,
            context=s.last_channel or "chat",
            tone=tone_of(p),
            state=stress_state,
            stress=stress_val,
            chaos=chaos_val,
            resting=is_resting,
            after_harsh=use_after_harsh,
            lang=p.get("lang") or "ru",
            user=p.get("name") or s.last_author or "",
            policy=getattr(self, "policy", None),
            text=s.last_text,
        )
        if not hit or not hit.get("reply"):
            return None
        if hit.get("after_harsh"):
            s.last_reply_harsh = False
        else:
            s.last_reply_harsh = bool(hit.get("is_harsh")) or patience_val < 35.0
        return hit["reply"]

    def _h_greet(self, p, s):
        out = self._dialog_phrase(p, s, "greet")
        return out if out else self.say(p, "greet")

    def _h_bye(self, p, s):
        s.done = True
        out = self._dialog_phrase(p, s, "bye")
        return out if out else self.say(p, "bye")

    def _h_help(self, p, s):
        lang = p["lang"] or "ru"
        help_bank = self.persona.get("HELP", HELP)
        return help_bank.get(lang) or help_bank.get("ru") or HELP.get(lang) or HELP["ru"]

    def _h_time(self, p, s):
        return self.say(p, "time", t=datetime.now().strftime("%H:%M:%S"))

    def _h_who(self, p, s):
        return self.say(p, "who")

    def _h_thanks(self, p, s):
        p["respect"] = min(100, p["respect"] + 2)
        return self.say(p, "thanks")

    def _h_mood(self, p, s):
        return self.say(p, "mood", pat=max(0, int(p["patience"])), resp=int(p["respect"]))

    def _h_praise(self, p, s):
        p["respect"] = min(100, p["respect"] + 5)
        p["patience"] = min(100.0, p["patience"] + 5)
        return self.say(p, "praise")

    def _h_insult(self, p, s):
        p["respect"] = max(0, p["respect"] - 8)
        p["patience"] = max(0.0, p["patience"] - 20)
        s.last_reply_harsh = True
        out = self.say(p, "insult")
        if p["patience"] <= 0:
            out += "\n" + self.say(p, "sulk")
        return out

    def _h_apology(self, p, s):
        if p["patience"] < 60:
            p["patience"] = min(100.0, p["patience"] + 30)
            p["respect"] = min(100, p["respect"] + 1)
            return self.say(p, "forgive")
        return self.say(p, "apology_idle")

    def _h_order(self, p, s):
        lang = p["lang"] or "ru"
        ideas = self.persona.get("ORDER_IDEAS", ORDER_IDEAS)
        pool = ideas.get(lang) or ideas.get("ru") or ORDER_IDEAS.get(lang) or ORDER_IDEAS["ru"]
        return self.say(p, "next_order", order=random.choice(pool))

    def _h_movement(self, p, s):
        return self.say(p, "next_move")

    # jokes
    def _h_joke(self, p, s, category: str | None = None):
        lang = p["lang"] or "ru"
        all_pool = self.jokes.get(lang) or self.jokes.get("ru") or next(iter(self.jokes.values()), [])
        cat = category or self._joke_category(s.last_text)
        pool = [j for j in all_pool if j.get("cat") == cat] if cat else all_pool
        if not pool and cat == "dirty":
            pool = [j for j in all_pool if j.get("cat") in ("dirty", "spicy", "flirt")]
        if not pool:
            pool = all_pool
        recent = set(p["joke_seen"][-max(1, len(pool) // 2):])
        weights = [max(0.05, p["joke_w"].get(j["cat"], 1.0)) * (0.1 if j["id"] in recent else 1.0) for j in pool]
        j = random.choices(pool, weights)[0]
        s.last_joke = j
        p["joke_seen"] = (p["joke_seen"] + [j["id"]])[-20:]
        body = j["setup"] + ("\n" + j["punch"] if j["punch"] else "")
        return f"{self.say(p, 'joke_intro')}\n{body}\n{self.say(p, 'joke_rate')}"

    def _rate_joke(self, p, s, delta, key):
        if not s.last_joke:
            return self.say(p, "no_joke_yet")
        cat = s.last_joke["cat"]
        p["joke_w"][cat] = min(4.0, max(0.1, p["joke_w"].get(cat, 1.0) + delta))
        return self.say(p, key)

    def _h_funny(self, p, s):
        p["respect"] = min(100, p["respect"] + 1)
        return self._rate_joke(p, s, +0.5, "funny")

    def _h_lame(self, p, s):
        return self._rate_joke(p, s, -0.5, "lame")

    # ---------- RPS with opponent Markov model ----------
    def _h_rps(self, p, s):
        s.state = {"k": "rps"}
        return self.say(p, "rps_start")

    def _rps_predict(self, p: dict) -> str | None:
        hist, model = p["rps_last"], p["rps_model"]
        for order, table in ((2, model["o2"]), (1, model["o1"])):
            if len(hist) >= order:
                c = table.get("|".join(hist[-order:]))
                if c and sum(c.values()) >= 2:
                    return max(c, key=c.get)
        return None

    def _rps_learn(self, p: dict, move: str) -> None:
        hist, model = p["rps_last"], p["rps_model"]
        if len(hist) >= 1:
            model["o1"].setdefault(hist[-1], {}).setdefault(move, 0)
            model["o1"][hist[-1]][move] += 1
        if len(hist) >= 2:
            key = "|".join(hist[-2:])
            model["o2"].setdefault(key, {}).setdefault(move, 0)
            model["o2"][key][move] += 1
        hist.append(move)
        del hist[:-10]

    def _rps_round(self, p: dict, s: Session, move: str) -> str:
        st = p["stats"]["rps"]
        predicted = self._rps_predict(p)
        j_move = COUNTER[predicted] if predicted and random.random() > 0.12 else random.choice(MOVES)
        st["rounds"] += 1
        st["hits"] += int(predicted == move)
        self._rps_learn(p, move)
        names = MOVE_NAMES.get(p["lang"] or "ru") or MOVE_NAMES["ru"]
        lines = [self.say(p, "rps_pick", move=names[j_move])]
        if move == j_move:
            st["d"] += 1
            lines.append(self.say(p, "rps_draw"))
        elif BEATS[move] == j_move:
            st["w"] += 1
            p["respect"] = min(100, p["respect"] + 1)
            lines.append(self.say(p, "rps_user_wins"))
        else:
            st["l"] += 1
            lines.append(self.say(p, "rps_j_wins"))
        lines.append(self.say(p, "rps_more"))
        return " ".join(lines)

    # ---------- Guess the Number with adaptive difficulty ----------
    def _h_guess(self, p, s):
        n = p["guess_n"]
        k = max(3, math.ceil(math.log2(n)))
        s.state = {"k": "guess", "n": n, "t": random.randint(1, n), "tries": 0, "max": k}
        return self.say(p, "guess_start", n=n, k=k)

    def _guess_step(self, p: dict, s: Session, key: str) -> str:
        st, g = s.state, p["stats"]["guess"]
        if not re.fullmatch(r"\d+", key):
            return self.say(p, "guess_bad", n=st["n"])
        guess = int(key)
        st["tries"] += 1
        if guess == st["t"]:
            s.state = None
            g["w"] += 1
            if st["tries"] <= max(2, st["max"] - 2):  # too easy — expand range
                p["guess_n"] = min(100, int(p["guess_n"] * 1.5))
            return self.say(p, "guess_win", t=st["t"], tries=st["tries"])
        if st["tries"] >= st["max"]:
            s.state = None
            g["l"] += 1
            p["guess_n"] = max(10, int(p["guess_n"] * 0.75))  # too hard — narrow range
            return self.say(p, "guess_lose", t=st["t"])
        left = st["max"] - st["tries"]
        return self.say(p, "guess_up" if guess < st["t"] else "guess_down", left=left)

    # ---------- Quiz targeting weak spots ----------
    def _quiz_bank(self, p: dict) -> dict[str, dict]:
        lang = p["lang"] or "ru"
        quiz_items = self.persona.get("QUIZ", QUIZ)
        bank = {}
        for q in quiz_items:
            if not isinstance(q, dict) or "id" not in q:
                continue
            q_text = q.get(lang) or q.get("ru") or q.get("en")
            ans = q.get("a")
            if q_text and isinstance(ans, list):
                bank[q["id"]] = {"q": q_text, "a": [norm(str(a)) for a in ans]}
        for c in p["custom_q"]:
            bank[c["id"]] = {"q": c["q"], "a": c["a"], "shown": c.get("shown")}
        return bank

    def _h_quiz(self, p, s):
        bank = self._quiz_bank(p)
        ids = list(bank)
        chosen: list[str] = []
        for _ in range(min(3, len(ids))):
            pool = [i for i in ids if i not in chosen]
            chosen.append(random.choices(pool, [p["quiz_w"].get(i, 1.0) for i in pool])[0])
        s.state = {"k": "quiz", "ids": chosen, "i": 0, "score": 0}
        return f"{self.say(p, 'quiz_start')}\n1/{len(chosen)}: {bank[chosen[0]]['q']}"

    def _quiz_step(self, p: dict, s: Session, key: str) -> str:
        st, bank = s.state, self._quiz_bank(p)
        qid = st["ids"][st["i"]]
        item = bank.get(qid, {"q": "?", "a": []})
        ok = any(key == a or a in key.split() or (len(a) > 3 and a in key) for a in item["a"])
        w = p["quiz_w"].get(qid, 1.0)
        qs = p["stats"]["quiz"]
        if ok:
            st["score"] += 1
            qs["right"] += 1
            p["quiz_w"][qid] = max(0.3, w * 0.7)
            out = self.say(p, "quiz_right")
        else:
            qs["wrong"] += 1
            p["quiz_w"][qid] = min(6.0, w * 1.6)
            out = self.say(p, "quiz_wrong", a=item.get("shown") or (item["a"][0] if item["a"] else "?"))
        st["i"] += 1
        if st["i"] >= len(st["ids"]):
            s.state = None
            return out + "\n" + self.say(p, "quiz_end", s=st["score"], n=len(st["ids"]))
        nxt = bank.get(st["ids"][st["i"]], {"q": "?"})
        return f"{out}\n{st['i'] + 1}/{len(st['ids'])}: {nxt['q']}"

    # ---------- Stats ----------
    def _h_stats(self, p, s):
        r, g, q = p["stats"]["rps"], p["stats"]["guess"], p["stats"]["quiz"]
        acc = int(100 * r["hits"] / r["rounds"]) if r["rounds"] else 0
        if (p["lang"] or "ru") == "ru":
            return (f"Личное дело: {p['name']}\n"
                    f"Сообщений: {p['seen']} | Терпение: {max(0, int(p['patience']))}% | Уважение: {int(p['respect'])}%\n"
                    f"РПС: {r['w']} побед / {r['l']} поражений / {r['d']} ничьих; "
                    f"мои прогнозы твоих ходов: {acc}% ({r['rounds']} раундов)\n"
                    f"Угадай число: {g['w']} побед / {g['l']} поражений, текущий диапазон 1–{p['guess_n']}\n"
                    f"Викторина: {q['right']} верно / {q['wrong']} неверно\n"
                    f"Выученных фраз: {len(p['taught'])}")
        elif (p["lang"] or "ru") == "en":
            return (f"File: {p['name']}\n"
                f"Messages: {p['seen']} | Patience: {max(0, int(p['patience']))}% | Respect: {int(p['respect'])}%\n"
                f"RPS: {r['w']} W / {r['l']} L / {r['d']} D; my prediction accuracy: {acc}% ({r['rounds']} rounds)\n"
                f"Guess: {g['w']} W / {g['l']} L, current range 1–{p['guess_n']}\n"
                f"Quiz: {q['right']} right / {q['wrong']} wrong\n"
                f"Learned phrases: {len(p['taught'])}")
        return (f"파일: {p['name']}\n"
                f"메시지: {p['seen']} | 인내심: {max(0, int(p['patience']))}% | 존중: {int(p['respect'])}%\n"
                f"가위바위보: {r['w']} 승 / {r['l']} 패 / {r['d']} 무승부; 내 예측 정확도: {acc}% ({r['rounds']} 라운드)\n"
                f"숫자 맞추기: {g['w']} 승 / {g['l']} 패, 현재 범위 1–{p['guess_n']}\n"
                f"퀴즈: {q['right']} 정답 / {q['wrong']} 오답\n"
                f"배운 문구 수: {len(p['taught'])}")

    
if PERSONA_FILE.is_file():
    load_persona()


# --------------------------------------------------------------------------
# Console CLI
# --------------------------------------------------------------------------
def main() -> None:
    for stream in (sys.stdout, sys.stdin):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError):
            pass
    brain = JBrain()
    uid = "console"
    p = brain.profile(uid)
    if not p["lang"]:
        answer = input("Выберите язык / Choose language / 언어를 선택하세요 (ru/en/ko): ").strip().lower()
        p["lang"] = "en" if answer.startswith("en") else "ko" if answer.startswith("ko") else "ru"
        brain.save()
    prompt = "Ты: " if p["lang"] == "ru" else "You: " if p["lang"] == "en" else "당신: "
    print("J:", brain.opening(uid))
    session = brain.session(uid)
    while not session.done:
        try:
            line = input(prompt)
        except (EOFError, KeyboardInterrupt):
            print()
            print("J:", brain.respond(uid, "bye"))
            break
        reply = brain.respond(uid, line)
        if reply:
            print("J:", reply)


if __name__ == "__main__":
    main()
