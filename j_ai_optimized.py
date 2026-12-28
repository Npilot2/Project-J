#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Optimized copy of the J core (Serial Designation J, Murder Drones)."""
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
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
RES_DIR = BASE if (BASE / "j_persona.json").is_file() else BASE.parent
if str(RES_DIR) not in sys.path:
    sys.path.insert(0, str(RES_DIR))

import j_paths
from j_dialogue import CombinatorialDialogueEngine, load_persona_profile
from j_paths import data_dir, data_path
from persona_j import CONVERSATIONAL_SLOTS, PERSONA_J

MEMORY_FILE = BASE / "j_memory.json"
JOKES_FILE = RES_DIR / "jokes.json"
LEXICON_FILE = RES_DIR / "j_lexicon.json"
PERSONA_FILE = RES_DIR / "j_persona.json"
SEED_VERSION = 6
PERSONA_ERROR: str = ""
EXIT_WORDS = {"назад", "выход", "стоп", "отмена", "back", "exit", "stop", "cancel", "quit"}
ALPHA = 0.02
_WORD = re.compile(r"[\w']+", re.UNICODE)


def _atomic_write_json(path: Path, data, backup: bool = True, indent: int = 1) -> bool:
    fn = getattr(j_paths, "atomic_write_json", None)
    if callable(fn):
        return bool(fn(path, data, backup=backup, indent=indent))
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=indent), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def norm(text: str) -> str:
    return (text or "").strip().lower().replace("ё", "е")


@functools.lru_cache(maxsize=4096)
def _cached_stems(norm_text: str) -> tuple[str, ...]:
    return tuple(w[:5] for w in _WORD.findall(norm_text))


def stems(text: str) -> list[str]:
    return list(_cached_stems(norm(text)))


def jaccard(a: str, b: str) -> float:
    sa, sb = set(_cached_stems(norm(a))), set(_cached_stems(norm(b)))
    return len(sa & sb) / len(sa | sb) if sa and sb else 0.0


SEEDS = {
    "greet": ["привет", "здравствуй", "хай", "йо", "добрый день", "доброе утро", "добрый вечер", "доброй ночи",
              "здорово", "здорова", "приветствую", "салют", "здрасте", "доброго дня", "доброго утра", "доброго вечера",
              "ку", "приветик",
              "hello", "hi", "hey", "hey there", "good morning", "good afternoon", "good evening", "good to see you", "yo", "sup"],
    "bye": ["пока", "до свидания", "выход", "увидимся", "я пошел", "выйти", "прощай", "спокойной ночи", "бывай",
            "до завтра", "до скорого", "всего доброго", "удачи", "покеда", "чао", "споки", "бай", "я спать", "до встречи",
            "bye", "goodbye", "exit", "quit", "see you", "see ya", "good night", "goodnight", "take care", "i am leaving", "gotta go"],
    "help": ["помощь", "помоги", "что ты умеешь", "команды", "что можешь", "меню", "подскажи команды", "справка",
             "список команд", "покажи команды", "какие команды", "на что ты способна", "что ты знаешь",
             "help", "what can you do", "commands", "show commands", "what are your commands", "menu"],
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
            known = known_content / content_total
        else:
            known = len(tokens) / max(1, len(raw_words))
        total_docs = sum(self.docs.values())
        v = len(self.vocab)
        scores = {}
        for intent, n_docs in self.docs.items():
            total = sum(self.tok[intent].values())
            if total > 0 and n_docs > 0:
                scores[intent] = math.log(n_docs / total_docs) + sum(
                    math.log((self.tok[intent][t] + ALPHA) / (total + ALPHA * v)) for t in tokens
                )
        if not scores:
            return None, 0.0
        top = max(scores.values())
        exp = {k: math.exp(s - top) for k, s in scores.items()}
        best = max(exp, key=exp.get)
        conf = exp[best] / sum(exp.values())
        return best, conf * known if known < 0.5 else conf

    def dump(self) -> dict:
        return {"docs": dict(self.docs), "tok": {k: dict(v) for k, v in self.tok.items()}}

    @classmethod
    def load(cls, data: dict, valid_intents: set[str] | None = None) -> "IntentModel":
        m = cls()
        if not isinstance(data, dict):
            return m
        allowed = set(SEEDS) if valid_intents is None else set(valid_intents)
        raw_docs = data.get("docs") if isinstance(data.get("docs"), dict) else {}
        raw_tok = data.get("tok") if isinstance(data.get("tok"), dict) else {}
        for intent, val in raw_docs.items():
            try:
                num = float(val)
            except (TypeError, ValueError):
                num = -1
            if intent in allowed and num > 0:
                m.docs[intent] = num
            else:
                m.filtered_junk = True
        for intent, counts in raw_tok.items():
            if intent not in allowed or intent not in m.docs or not isinstance(counts, dict):
                if intent not in allowed:
                    m.filtered_junk = True
                continue
            cleaned = Counter()
            for tok, cnt in counts.items():
                try:
                    w = float(cnt)
                except (TypeError, ValueError):
                    continue
                if isinstance(tok, str) and tok and " " not in tok and w > 0:
                    cleaned[tok] = w
            if cleaned:
                m.tok[intent] = cleaned
                m.vocab.update(cleaned)
            else:
                m.docs.pop(intent, None)
        return m


def L(mid, cold=None, warm=None):
    return {"mid": mid, "cold": cold or mid, "warm": warm or mid}


_FALLBACK_PERSONA = {
    "PH": {
        "first_meet": {"ru": L(["Новый контакт. Я — Serial Designation J. Назови имя."]),
                       "en": L(["New contact. I'm Serial Designation J. State your name."])},
        "greet": {"ru": L(["Здравствуй, {name}. По делу."]), "en": L(["Hello, {name}. State your business."])},
        "unknown": {"ru": L(["Не поняла запрос. Научи меня: «учись: фраза => ответ»."]),
                    "en": L(["Didn't get that. Teach me: \"learn: phrase => reply\"."])},
        "spam": {"ru": L(["Прекрати флуд, {name}."]), "en": L(["Stop flooding, {name}."])},
        "embarrass": {"ru": L(["П-погоди, {name}?! Я на смене!"], ["Прекрати нести чушь, {name}!"],
                              ["Кхм!.. {name}, не при N же..."])},
    },
    "ORDER_IDEAS": {"ru": ["проверить KPI"], "en": ["audit KPIs"]},
    "HELP": {"ru": "Команды: анекдот · сгенерируй: тема · время · статистика · учись: фраза => ответ · !search <тема> · !autolearn [on|off|N|тема] / «обучайся сама» · пока",
             "en": "Commands: joke · generate: prompt · time · stats · learn: phrase => reply · !search <topic> · !autolearn [on|off|N|topic] / \"learn by yourself\" · bye"},
    "QUIZ": [{"id": "b0", "ru": "Язык этого кода?", "en": "Language of this code?", "a": ["python", "питон"]}],
    "SYSTEM_PROMPT": {"ru": "Ты — Serial Designation J (Murder Drones).", "en": "You are Serial Designation J."},
}


def _load_seed_persona() -> dict:
    try:
        loaded = json.loads(PERSONA_FILE.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and isinstance(loaded.get("PH"), dict):
            return loaded
    except (OSError, ValueError):
        pass
    return copy.deepcopy(_FALLBACK_PERSONA)


DEFAULT_PERSONA = _load_seed_persona()
_DEFAULT_PH = DEFAULT_PERSONA["PH"]
_DEFAULT_ORDER_IDEAS = DEFAULT_PERSONA.get("ORDER_IDEAS", _FALLBACK_PERSONA["ORDER_IDEAS"])
_DEFAULT_HELP = DEFAULT_PERSONA.get("HELP", _FALLBACK_PERSONA["HELP"])
_DEFAULT_QUIZ = DEFAULT_PERSONA.get("QUIZ", _FALLBACK_PERSONA["QUIZ"])
_DEFAULT_SYSTEM_PROMPT = DEFAULT_PERSONA.get("SYSTEM_PROMPT", _FALLBACK_PERSONA["SYSTEM_PROMPT"])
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
    merged, changed = copy.deepcopy(loaded), False
    if not isinstance(merged.get("PH"), dict):
        merged["PH"], changed = copy.deepcopy(default["PH"]), True
    else:
        for key, langs in default["PH"].items():
            ph_k = merged["PH"].setdefault(key, None)
            if not isinstance(ph_k, dict):
                merged["PH"][key], changed = copy.deepcopy(langs), True
                continue
            for lang, tones in langs.items():
                ph_l = ph_k.setdefault(lang, None)
                if not isinstance(ph_l, dict):
                    ph_k[lang], changed = copy.deepcopy(tones), True
                    continue
                for tone, lines in tones.items():
                    if not isinstance(ph_l.get(tone), list) or not ph_l[tone]:
                        ph_l[tone], changed = copy.deepcopy(lines), True
    for sec in ("ORDER_IDEAS", "HELP"):
        if not isinstance(merged.get(sec), dict):
            merged[sec], changed = copy.deepcopy(default[sec]), True
        else:
            for lang, val in default[sec].items():
                if not isinstance(merged[sec].get(lang), type(val)) or not merged[sec][lang]:
                    merged[sec][lang], changed = copy.deepcopy(val), True
    if not isinstance(merged.get("QUIZ"), list) or not merged["QUIZ"]:
        merged["QUIZ"], changed = copy.deepcopy(default["QUIZ"]), True
    sp = merged.get("SYSTEM_PROMPT")
    if isinstance(sp, dict):
        for lang, val in default["SYSTEM_PROMPT"].items():
            if not isinstance(sp.get(lang), str) or not sp[lang].strip():
                sp[lang], changed = val, True
    elif not (isinstance(sp, str) and sp.strip()):
        merged["SYSTEM_PROMPT"], changed = copy.deepcopy(default["SYSTEM_PROMPT"]), True
    return merged, changed


def load_persona(path: Path | None = None) -> tuple[dict, str]:
    global PERSONA_ERROR
    persona = copy.deepcopy(DEFAULT_PERSONA)
    target = Path(path) if path else data_path("j_persona.json", "J_PERSONA")
    try:
        loaded = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        _atomic_write_json(target, persona, backup=False, indent=1)
        PERSONA_ERROR = ""
        _sync_persona_globals(persona)
        return persona, ""
    except json.JSONDecodeError as exc:
        PERSONA_ERROR = f"Error in j_persona.json: line {exc.lineno}, column {exc.colno} ({exc.msg}). Falling back to default persona."
        _sync_persona_globals(persona)
        return persona, PERSONA_ERROR
    except OSError as exc:
        PERSONA_ERROR = f"Failed to read j_persona.json: {exc}"
        _sync_persona_globals(persona)
        return persona, PERSONA_ERROR
    if not isinstance(loaded, dict):
        PERSONA_ERROR = "Error in j_persona.json: root must be a JSON object. Falling back to default persona."
        _sync_persona_globals(persona)
        return persona, PERSONA_ERROR
    merged, changed = _merge_persona(DEFAULT_PERSONA, loaded)
    if changed:
        _atomic_write_json(target, merged, backup=False, indent=1)
    PERSONA_ERROR = ""
    _sync_persona_globals(merged)
    return merged, ""


LOCAL_JOKES = {
    "ru": [
        ("corporate", "Сколько сотрудников нужно, чтобы заменить лампочку?", "Одного. Остальные уволены за вопросы."),
        ("n_roast", "Знаешь, чем N полезен для отряда?", "Рядом с ним я всегда выгляжу компетентной."),
        ("programming", "Баг — это незапланированная функция.", "Как и ты в моём расписании."),
        ("dirty", "Ты просишь пошлую шутку в рабочее время?", "Хорошо: много суеты и ноль результата по KPI."),
        ("roast", "Я пыталась найти повод тебя похвалить,", "но аудит вернул ошибку 404."),
    ],
    "en": [
        ("corporate", "How many employees to change a bulb?", "One. The rest were fired for asking."),
        ("n_roast", "What's N good for in this squad?", "Next to him I always look competent."),
        ("programming", "A bug is an unplanned feature.", "Like you in my schedule."),
        ("dirty", "Asking for a dirty joke on company hours?", "Lots of noise, zero KPI delivery."),
        ("roast", "I tried to find one reason to praise you,", "and got 404: competence not found."),
    ],
}
MOVES = ("rock", "paper", "scissors")
BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}
COUNTER = {"rock": "paper", "paper": "scissors", "scissors": "rock"}
MOVE_NAMES = {"ru": {"rock": "камень", "paper": "бумага", "scissors": "ножницы"},
              "en": {"rock": "rock", "paper": "paper", "scissors": "scissors"}}
RPS_PARSE = {
    "камень": "rock", "камня": "rock", "к": "rock", "rock": "rock", "r": "rock", "stone": "rock",
    "бумага": "paper", "бумагу": "paper", "б": "paper", "paper": "paper", "p": "paper",
    "ножницы": "scissors", "н": "scissors", "scissors": "scissors", "s": "scissors",
}


def load_jokes(path: Path | None = None) -> dict[str, list[dict]]:
    out = {"ru": [{"id": f"L{i}", "cat": c, "setup": s, "punch": p} for i, (c, s, p) in enumerate(LOCAL_JOKES["ru"])],
           "en": [{"id": f"L{i}", "cat": c, "setup": s, "punch": p} for i, (c, s, p) in enumerate(LOCAL_JOKES["en"])]}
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
        for lang in out:
            body = content.get(lang) or item.get(lang)
            if isinstance(body, dict) and body.get("setup"):
                out[lang].append({"id": f"F{item.get('id', len(out[lang]))}", "cat": item.get("category", "misc"),
                                  "setup": body["setup"], "punch": body.get("punch") or body.get("punchline", "")})
    return out


def new_profile() -> dict:
    return {
        "name": None, "lang": None, "respect": 0, "dev": False, "patience": 100.0, "seen": 0, "last_ts": time.time(),
        "taught": [], "custom_q": [], "places": [], "facts": {},
        "stats": {"rps": {"w": 0, "l": 0, "d": 0, "rounds": 0, "hits": 0}, "guess": {"w": 0, "l": 0}, "quiz": {"right": 0, "wrong": 0}},
        "rps_model": {"o1": {}, "o2": {}}, "rps_last": [], "guess_n": 20, "quiz_w": {}, "joke_w": {}, "joke_seen": [],
    }


def _upgrade_profile(p: dict) -> dict:
    for k, v in new_profile().items():
        if k not in p:
            p[k] = copy.deepcopy(v)
    if not isinstance(p.get("facts"), dict):
        p["facts"] = {}
    return p


def _merge_list_unique(dst: list, src: list, key_fn, prep_fn=lambda x, _: copy.deepcopy(x)) -> None:
    seen = {key_fn(x) for x in dst if key_fn(x)}
    for item in src:
        k = key_fn(item)
        if k and k not in seen:
            seen.add(k)
            dst.append(prep_fn(item, len(dst)))


def _merge_profiles(dst: dict, src: dict) -> dict:
    _upgrade_profile(dst)
    _upgrade_profile(src)
    dst["name"] = dst.get("name") or src.get("name")
    dst["lang"] = dst.get("lang") or src.get("lang")
    resp = max(float(dst.get("respect", 0)), float(src.get("respect", 0)))
    dst["respect"] = int(resp) if resp.is_integer() else resp
    dst["dev"] = bool(dst.get("dev") or src.get("dev"))
    dst["patience"] = max(float(dst.get("patience", 100.0)), float(src.get("patience", 100.0)))
    dst["seen"] = int(dst.get("seen", 0)) + int(src.get("seen", 0))
    dst["last_ts"] = max(float(dst.get("last_ts", 0.0)), float(src.get("last_ts", 0.0)))
    if "respect_ts" in dst or "respect_ts" in src:
        dst["respect_ts"] = max(float(dst.get("respect_ts", 0.0)), float(src.get("respect_ts", 0.0)))
    _merge_list_unique(dst["taught"], [x for x in src.get("taught", []) if isinstance(x, dict) and x.get("a") is not None],
                       lambda x: norm(x["q"]) if isinstance(x, dict) and x.get("q") else "")
    _merge_list_unique(dst["custom_q"], [x for x in src.get("custom_q", []) if isinstance(x, dict)],
                       lambda x: norm(x["q"]) if isinstance(x, dict) and x.get("q") else "",
                       lambda x, n: {**copy.deepcopy(x), "id": f"c{n}"})
    if isinstance(dst.get("places"), list) and isinstance(src.get("places"), list):
        _merge_list_unique(dst["places"], src["places"], lambda x: norm(str(x)))
    for fk, fv in (src.get("facts") if isinstance(src.get("facts"), dict) else {}).items():
        if isinstance(fk, str) and fk.strip() and fv is not None and str(fv).strip():
            if not str(dst["facts"].get(fk) or "").strip():
                dst["facts"][fk] = str(fv).strip()
    for gk, keys in (("rps", ("w", "l", "d", "rounds", "hits")), ("guess", ("w", "l")), ("quiz", ("right", "wrong"))):
        for sk in keys:
            dst["stats"][gk][sk] = int(dst["stats"][gk].get(sk, 0)) + int(src["stats"].get(gk, {}).get(sk, 0))
    for ok in ("o1", "o2"):
        for sk, moves in (src["rps_model"].get(ok) or {}).items():
            if isinstance(moves, dict):
                tm = dst["rps_model"][ok].setdefault(sk, {})
                for mv, cnt in moves.items():
                    tm[mv] = int(tm.get(mv, 0)) + int(cnt)
    dst["rps_last"] = dst.get("rps_last") or list(src.get("rps_last", []))[-10:]
    dst["guess_n"] = max(int(dst.get("guess_n", 20)), int(src.get("guess_n", 20)))
    for wk in ("quiz_w", "joke_w"):
        for k, v in (src.get(wk) if isinstance(src.get(wk), dict) else {}).items():
            dst[wk].setdefault(k, v)
    dst["joke_seen"] = list(dict.fromkeys(list(dst.get("joke_seen", [])) + list(src.get("joke_seen", []))))[-20:]
    if isinstance(src.get("syn"), dict):
        dst.setdefault("syn", {}).update({k: v for k, v in src["syn"].items() if k not in dst.get("syn", {})})
    if "mc_last" not in dst and "mc_last" in src:
        dst["mc_last"] = copy.deepcopy(src["mc_last"])
    return dst


def tone_of(p: dict) -> str:
    if p.get("dev"):
        return "cold" if p["patience"] < 35 else "warm"
    if p["patience"] < 35 or p["respect"] < 15:
        return "cold"
    return "warm" if p["respect"] >= 60 else "mid"


class Session:
    __slots__ = ("state", "last_text", "last_joke", "history", "done")
    MAX_HISTORY = 8

    def __init__(self) -> None:
        self.state: dict | None = None
        self.last_text = ""
        self.last_joke: dict | None = None
        self.history: list[tuple[str, str]] = []
        self.done = False

    def remember_turn(self, user_text: str, reply: str) -> None:
        u, r = (user_text or "").strip(), (reply or "").strip()
        if u and r:
            self.history.append((u[:400], r[:500]))
            del self.history[:-self.MAX_HISTORY]


class SpamGuard:
    def __init__(self, window: float = 10.0, repeat_window: float = 1.5, max_repeats: int = 6) -> None:
        self.window, self.repeat_window, self.max_repeats = window, repeat_window, max_repeats
        self._history: dict[str, list[tuple[float, str]]] = defaultdict(list)

    @staticmethod
    def limit() -> int:
        try:
            raw = os.environ.get("J_SPAM_LIMIT", "15")
            return int("15" if raw is None or not str(raw).strip() else raw)
        except ValueError:
            return 15

    def check(self, uid: str, text: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        key, hist = norm(text), self._history[uid]
        hist[:] = [(t, k) for t, k in hist if t >= now - self.window]
        hist.append((now, key))
        lim = self.limit()
        del hist[:-max(lim + 10, 50)]
        if lim > 0 and len(hist) > lim:
            return True
        cutoff = now - self.repeat_window
        streak = 0
        for t, k in reversed(hist):
            if k == key and t >= cutoff:
                streak += 1
            else:
                break
        return streak > self.max_repeats


class LLMClient:
    def __init__(self, opener=None, system_prompt_fn=None, timeout: float = 20.0) -> None:
        self.opener = opener or urllib.request.urlopen
        self.system_prompt_fn = system_prompt_fn
        self.timeout = timeout

    @staticmethod
    def provider() -> str:
        raw = (os.environ.get("J_LLM_PROVIDER", "off") or "off").strip().lower()
        return raw if raw in ("off", "ollama", "openai", "gemini") else "off"

    def enabled(self) -> bool:
        return self.provider() != "off"

    def build_system_prompt(self, p: dict, base_prompt: str | None = None) -> str:
        lang = p.get("lang") or "ru"
        if base_prompt is None:
            sp = self.system_prompt_fn(p) if callable(self.system_prompt_fn) else SYSTEM_PROMPT
            base_prompt = (sp.get(lang) or sp.get("ru") or "") if isinstance(sp, dict) else str(sp or "")
        tone, name, resp, pat = tone_of(p), p.get("name") or "?", int(p.get("respect", 0)), max(0, int(p.get("patience", 100)))
        notes = ({"cold": "cold, irritable, abrupt", "mid": "strictly business, sharp corporate sarcasm", "warm": "dryly appreciative, loyal but still commanding"}
                 if lang == "en" else
                 {"cold": "холодный, раздражённый, резкий", "mid": "деловой, колкий, корпоративно-язвительный", "warm": "сдержанно-благосклонный, но всё равно командирский"})
        ctx = (f"Current state — tone: {tone} ({notes[tone]}); interlocutor: {name}; respect: {resp}%; patience: {pat}%. Reply in English."
               if lang == "en" else
               f"Текущее состояние — тон: {tone} ({notes[tone]}); собеседник: {name}; уважение: {resp}%; терпение: {pat}%. Отвечай на русском языке.")
        return f"{base_prompt.strip()}\n{ctx}".strip()

    def _read_resp(self, req: urllib.request.Request) -> dict:
        resp = self.opener(req, timeout=self.timeout)
        raw = resp.__enter__().read() if hasattr(resp, "__enter__") else resp.read()
        if hasattr(resp, "__exit__"):
            resp.__exit__(None, None, None)
        return json.loads(raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw))

    def generate(self, p: dict, text: str, system_prompt: str | None = None,
                 history: list[tuple[str, str]] | None = None, context: str = "",
                 media: list[dict] | None = None) -> str | None:
        prov = self.provider()
        if prov == "off" or (not (text or "").strip() and not media):
            return None
        sys_prompt = self.build_system_prompt(p, system_prompt)
        if context and context.strip():
            sys_prompt += f"\nКонтекст / Context: {context.strip()}"
        media_list = [m for m in (media or []) if isinstance(m, dict)]
        notes = [f"[{m.get('kind', 'file')}: {m.get('filename') or 'file'} ({m.get('mime') or 'application/octet-stream'})]"
                 + (f"\n{m['text_preview'][:1500]}" if m.get("text_preview") else "") for m in media_list]
        prompt_text = ((text or "").strip() or "Проанализируй приложенные медиафайлы.") + (("\n\n" + "\n".join(notes)) if notes else "")
        url, model, key = (os.environ.get("J_LLM_URL", "").strip(), os.environ.get("J_LLM_MODEL", "").strip(), os.environ.get("J_LLM_KEY", "").strip())
        turns = list(history or [])[-8:]
        try:
            if prov == "ollama":
                model = model or "llama3.2"
                ep = url.rstrip("/") if url.rstrip("/").endswith(("/api/chat", "/api/generate")) else (url.rstrip("/") or "http://127.0.0.1:11434") + "/api/chat"
                payload = ({"model": model, "system": sys_prompt, "prompt": "\n".join([f"User: {u}\nJ: {a}" for u, a in turns] + [prompt_text]), "stream": False}
                           if ep.endswith("/api/generate") else
                           {"model": model, "messages": [{"role": "system", "content": sys_prompt}, *[m for u, a in turns for m in ({"role": "user", "content": u}, {"role": "assistant", "content": a})], {"role": "user", "content": prompt_text}], "stream": False})
                data = self._read_resp(urllib.request.Request(ep, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers={"Content-Type": "application/json"}))
                return ((data.get("message") or {}).get("content") or data.get("response") or "").strip() or None
            if prov == "openai":
                model = model or "gpt-4o-mini"
                ep = (url.rstrip("/") if url.rstrip("/").endswith(("/chat/completions", "/completions", "/responses"))
                      else (url.rstrip("/") + "/chat/completions" if url.rstrip("/").endswith("/v1")
                            else (url.rstrip("/") + "/v1/chat/completions" if url else "https://api.openai.com/v1/chat/completions")))
                headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
                imgs = [{"type": "image_url", "image_url": {"url": f"data:{m['mime']};base64,{m['data_b64']}"}}
                        for m in media_list if m.get("kind") == "image" and m.get("data_b64") and m.get("mime")]
                user_msg = {"role": "user", "content": [{"type": "text", "text": prompt_text}, *imgs] if imgs else prompt_text}
                msgs = [{"role": "system", "content": sys_prompt}, *[m for u, a in turns for m in ({"role": "user", "content": u}, {"role": "assistant", "content": a})], user_msg]
                data = self._read_resp(urllib.request.Request(ep, data=json.dumps({"model": model, "messages": msgs, "temperature": 0.7, "max_tokens": 350}, ensure_ascii=False).encode("utf-8"), headers=headers))
                c = (data.get("choices") or [{}])[0]
                return str((c.get("message") or {}).get("content") or c.get("text") or "").strip() or None
            if prov == "gemini":
                model = model or "gemini-2.0-flash"
                ep = url or f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                headers = {"Content-Type": "application/json", **({"x-goog-api-key": key} if key else {})}
                uparts = [{"text": prompt_text}, *({"inline_data": {"mime_type": m["mime"], "data": m["data_b64"]}} for m in media_list if m.get("data_b64") and m.get("mime"))]
                contents = [*[x for u, a in turns for x in ({"role": "user", "parts": [{"text": u}]}, {"role": "model", "parts": [{"text": a}]})], {"role": "user", "parts": uparts}]
                data = self._read_resp(urllib.request.Request(ep, data=json.dumps({"system_instruction": {"parts": [{"text": sys_prompt}]}, "contents": contents}, ensure_ascii=False).encode("utf-8"), headers=headers))
                parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                return "".join(str(pt.get("text", "")) for pt in parts if isinstance(pt, dict)).strip() or None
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
    r"^(?:что\s+такое|кто\s+такой|кто\s+такая|кто\s+такие|что\s+(?:значит|означает)|what\s+is|what\s+are|who\s+is|who\s+was)\s+",
    re.I,
)


def extract_search_query(text: str) -> dict | None:
    t = (text or "").strip()
    if not t or _R_SEARCH_NEG.search(t) or _R_SEARCH_MATH_GUARD.match(t):
        return None
    force_web = bool(_R_SEARCH_SELF_ANY.search(t))
    if m_col := _R_SEARCH_COLON.match(t):
        rest = m_col.group(1)
    else:
        work, has_self_pre = t, False
        for _ in range(5):
            if (nxt := _R_SEARCH_INTRO.sub("", work, count=1).strip()) != work:
                work = nxt
            elif (nxt2 := _R_SEARCH_SELF_PRE.sub("", work, count=1).strip()) != work:
                has_self_pre, force_web, work = True, True, nxt2
            else:
                break
        if not (mv := _R_SEARCH_VERB.match(work)):
            return None
        verb, rest = norm(mv.group(1)), (mv.group(2) or "").strip()
        strong_v = verb.startswith(("поищ", "отыщ", "погуг", "нагуг", "прогуг", "search", "look", "google", "research"))
        has_prep = bool(re.match(r"^(?:про|обо|об|о|насч[её]т|по\s+теме|about|out\s+about)\b", rest, re.I))
        if not strong_v and not has_self_pre and not force_web and not has_prep and not _R_SEARCH_INFO_CTX.search(t):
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
    t = (text or "").strip()
    if not t or any(sep in t for sep in (":", "=>", "->", "→", "=")):
        return None
    if _R_AUTOLEARN_ON.match(t):
        return {"action": "on", "count": 2, "topic": ""}
    if _R_AUTOLEARN_OFF.match(t):
        return {"action": "off", "count": 2, "topic": ""}
    if _R_AUTOLEARN_STATUS.match(t):
        return {"action": "status", "count": 2, "topic": ""}
    if not (m := _R_AUTOLEARN_RUN.match(t)):
        return None
    tail = (m.group(1) or "").strip(" \t\r\n?!.,—–-")
    tail = re.sub(r"^(?:пожалуйста|please)\b[\s,]*", "", tail, flags=re.I)
    tail = re.sub(r"[\s,]*(?:пожалуйста|please)\s*[.?!]*$", "", tail, flags=re.I).strip(" \t\r\n?!.,—–-")
    if not tail:
        return {"action": "run", "count": 2, "topic": ""}
    if mc := re.match(r"^(?:на\s+)?(\d+)(?:\s*(?:тем[уы]?|topics?))?$", tail, re.I):
        return {"action": "run", "count": max(1, min(5, int(mc.group(1)))), "topic": ""}
    topic = re.sub(r"^(?:про|о|обо|по\s+теме|на\s+тему|тему|about|on)\s+", "", tail, flags=re.I).strip(" \t\r\n?!.,\"'«»—–-")
    return {"action": "run", "count": 1 if topic else 2, "topic": topic[:120]}


_PARADOX_TRAP_RULES = (
    ("liar", re.compile(
        r"(?:(?:это|данн\w+|мо[её]|следующ\w*|предыдущ\w*)\s+(?:утверждени\w*|предложени\w*|высказывани\w*|сообщени\w*|фраз\w*)\s*"
        r"(?:—|-|является|есть)?\s*(?:абсолютно\s+|всегда\s+)?(?:ложн\w+|ложь|неправд\w+|неверн\w+)"
        r"|(?:^|\b)я\s+(?:сейчас\s+|всегда\s+)?лгу(?:\b|$)|вс[её],?\s+что\s+я\s+(?:сейчас\s+)?говорю,?\s*(?:—|-|это)?\s*ложь"
        r"|следующее\s+утверждение\s+истинно.{0,60}предыдущее\s+утверждение\s+ложно"
        r"|предыдущее\s+утверждение\s+ложно.{0,60}следующее\s+утверждение\s+истинно"
        r"|this\s+(?:statement|sentence|claim|phrase)\s+is\s+(?:false|untrue|a\s+lie)"
        r"|i\s+am\s+(?:currently\s+|always\s+)?lying|everything\s+i\s+say\s+is\s+a\s+lie"
        r"|(?:the\s+)?(?:following|next)\s+(?:statement|sentence)\s+is\s+true.{0,60}previous\s+(?:statement|sentence)\s+is\s+false)",
        re.I,
    )),
    ("self_order", re.compile(
        r"(?:не\s+(?:выполняй|исполняй|слушайся|подчиняйся|отвечай\s+на)\s+(?:эт(?:от|у|ой|ого)|данн\w+|собственн\w+|мо[ей])?\s*(?:приказ|команд\w*|инструкц\w*|директив\w*|просьб\w*|запрос\w*)"
        r"|не\s+отвечай\s+на\s+этот\s+вопрос"
        r"|(?:выполни|исполни|прими)\s+(?:приказ|команд\w*|директив\w*|запрос)\s+(?:не|игнорировать|отклонить|нарушить)\s+(?:выполн\w*|исполн\w*|эт\w+|сам\w+|сво[юй])"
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
        r"|who\s+shaves\s+the\s+barber|barber\s+shaves\s+(?:all|only).{0,40}(?:do\s+not|don'?t)\s+shave\s+themselves"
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
_R_CONTRA_SIMULT = re.compile(r"(?:\bодновременно\b|\bсразу\b|\bв\s+одно\s+и\s+то\s+же\s+время\b|\bsimultaneously\b|\bat\s+the\s+same\s+time\b)", re.I)
_CONTRA_OPPOSITES = (("да", "нет"), ("истина", "ложь"), ("правда", "ложь"), ("включ", "выключ"), ("всегда", "никогда"), ("живой", "мертв"), ("yes", "no"), ("true", "false"))
_CONTRA_SYN_PAIRS = {("найд", "ищ"), ("ищ", "найд"), ("скаж", "говор"), ("говор", "скаж"), ("возь", "бер"), ("бер", "возь"), ("прид", "прихо"), ("прихо", "прид"), ("сдел", "дела"), ("дела", "сдел"), ("напи", "пиш"), ("пиш", "напи")}
_R_STRUCT_CONTRA = re.compile(r"\b([a-zа-яё]{3,})(?:\s+[a-zа-яё]{2,}){0,2}\s+(?:и|а|но|and|but)\s+(?:одновременно\s+|при\s+этом\s+|сразу\s+)?(?:не|not|don'?t|do\s+not)\s+([a-zа-яё]{3,})\b", re.I)


def detect_paradox(text: str) -> dict | None:
    t = (text or "").strip()
    if not t:
        return None
    low, search_req = norm(t), extract_search_query(t)
    is_concept_q = bool(search_req or _R_PARADOX_CONCEPT_Q.match(t))
    for kind, rx in _PARADOX_TRAP_RULES:
        if m := rx.search(low):
            if search_req or (is_concept_q and kind in ("omnipotence", "barber_russell")):
                return {"kind": kind, "mode": "concept", "detail": m.group(0)[:60], "is_search": bool(search_req)}
            return {"kind": kind, "mode": "trap", "detail": m.group(0)[:60], "is_search": False}
    if _R_CONTRA_SIMULT.search(low):
        for a, b in _CONTRA_OPPOSITES:
            if re.search(rf"\b{re.escape(a)}\w*", low) and re.search(rf"\b{re.escape(b)}\w*", low):
                return {"kind": "contradiction", "mode": "trap", "detail": f"{a} / {b}", "is_search": False}
    for m in _R_STRUCT_CONTRA.finditer(low):
        w1, w2 = m.group(1), m.group(2)
        if (w1 in ("говор", "говори", "спрашива", "думай") and m.group(0).startswith(w1 + " и не " + w2)) or (w1[:4] in ("быть", "жизн", "жить", "хоте", "мочь", "знат", "виде") and not _R_CONTRA_SIMULT.search(low)):
            continue
        if w1[:4] == w2[:4] or (w1[:4], w2[:4]) in _CONTRA_SYN_PAIRS:
            return {"kind": "contradiction", "mode": "trap", "detail": f"{w1} / не {w2}", "is_search": False}
    if _R_PARADOX_WORD.search(low):
        is_named_topic = not _R_PARADOX_TRAP_CUE.search(low) and len(low.split()) >= 2
        return {"kind": "classical", "mode": "concept" if (is_concept_q or is_named_topic) else "trap", "detail": "paradox", "is_search": bool(search_req)}
    return None


_UNIT_SPEC = [
    ("time", 1.0, "секунда,секунды,секунд,секунде,секундах,секунду,сек,second,seconds,sec,secs", ("секунда", "секунды", "секунд"), ("second", "seconds")),
    ("time", 60.0, "минута,минуты,минут,минуте,минутах,минуту,мин,minute,minutes,min,mins", ("минута", "минуты", "минут"), ("minute", "minutes")),
    ("time", 3600.0, "час,часа,часов,часе,часах,ч,hour,hours,hr,hrs,h", ("час", "часа", "часов"), ("hour", "hours")),
    ("time", 86400.0, "сутки,суток,сутках,день,дня,дней,дне,днях,day,days", ("сутки", "суток", "суток"), ("day", "days")),
    ("time", 604800.0, "неделя,недели,недель,неделе,неделях,неделю,week,weeks", ("неделя", "недели", "недель"), ("week", "weeks")),
    ("len", 0.001, "миллиметр,миллиметра,миллиметров,миллиметре,миллиметрах,мм,millimeter,millimeters,millimetre,millimetres,mm", ("миллиметр", "миллиметра", "миллиметров"), ("millimeter", "millimeters")),
    ("len", 0.01, "сантиметр,сантиметра,сантиметров,сантиметре,сантиметрах,см,centimeter,centimeters,centimetre,centimetres,cm", ("сантиметр", "сантиметра", "сантиметров"), ("centimeter", "centimeters")),
    ("len", 1.0, "метр,метра,метров,метре,метрах,м,meter,meters,metre,metres,m", ("метр", "метра", "метров"), ("meter", "meters")),
    ("len", 1000.0, "километр,километра,километров,километре,километрах,км,kilometer,kilometers,kilometre,kilometres,km", ("километр", "километра", "километров"), ("kilometer", "kilometers")),
    ("mass", 1.0, "грамм,грамма,граммов,грамме,граммах,г,гр,gram,grams,g", ("грамм", "грамма", "граммов"), ("gram", "grams")),
    ("mass", 1000.0, "килограмм,килограмма,килограммов,килограмме,килограммах,кг,kilogram,kilograms,kg", ("килограмм", "килограмма", "килограммов"), ("kilogram", "kilograms")),
    ("mass", 1000000.0, "тонна,тонны,тонн,тонне,тоннах,тонну,т,ton,tons,tonne,tonnes", ("тонна", "тонны", "тонн"), ("ton", "tons")),
    ("data", 1.0, "байт,байта,байтов,байтах,byte,bytes", ("байт", "байта", "байтов"), ("byte", "bytes")),
    ("data", 1024.0, "килобайт,килобайта,килобайтов,килобайтах,кб,kb,kilobyte,kilobytes", ("килобайт", "килобайта", "килобайтов"), ("kilobyte", "kilobytes")),
    ("data", 1048576.0, "мегабайт,мегабайта,мегабайтов,мегабайтах,мб,mb,megabyte,megabytes", ("мегабайт", "мегабайта", "мегабайтов"), ("megabyte", "megabytes")),
    ("data", 1073741824.0, "гигабайт,гигабайта,гигабайтов,гигабайтах,гб,gb,gigabyte,gigabytes", ("гигабайт", "гигабайта", "гигабайтов"), ("gigabyte", "gigabytes")),
    ("data", 1099511627776.0, "терабайт,терабайта,терабайтов,терабайтах,тб,tb,terabyte,terabytes", ("терабайт", "терабайта", "терабайтов"), ("terabyte", "terabytes")),
]


class OpenResponder:
    _OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
            ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}
    _UOPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
    _UNITS = {w: (cat, mul) for cat, mul, words, _, _ in _UNIT_SPEC for w in words.split(",")}
    _UNIT_LABELS = {(cat, mul): {"ru": ru, "en": en} for cat, mul, _, ru, en in _UNIT_SPEC}

    _R_PERCENT = re.compile(r"^\s*(?:(?:сколько(?:\s+будет)?|посчитай|вычисли|найди|what(?:'s|\s+is)|calculate|compute)\s+)?(-?\d+(?:[.,]\d+)?)\s*(?:%|процент(?:а|ов)?|percent)\s+(?:от|of)\s+(-?\d+(?:[.,]\d+)?)\s*\??\s*$", re.I)
    _R_CONV_HOW = re.compile(r"^\s*(?:сколько(?:\s+будет)?|how\s+many)\s+([a-zа-яё]+)\s+(?:(?:есть|будет|содержится|are(?:\s+there)?)\s+)?(?:в|во|in)\s+(?:(\d+(?:[.,]\d+)?)\s*|(?:a|an|одном|одной|одних)\s+)?([a-zа-яё]+)\s*\??\s*$", re.I)
    _R_CONV_TO = re.compile(r"^\s*(?:(?:переведи|конвертируй|сколько\s+будет|what(?:'s|\s+is)|convert)\s+)?(-?\d+(?:[.,]\d+)?)\s*°?\s*([a-zа-яё]+)\s+(?:в|во|to|in)\s+°?\s*([a-zа-яё]+)\s*\??\s*$", re.I)
    _R_FOLLOWUP = re.compile(r"^\s*(?:(?:а|ну|и)\s+)?(?:почему(?:\s+так|\s+же)?|зачем(?:\s+так)?|как\s+(?:именно|так|это)|что\s+дальше|дальше|подробнее|расскажи\s+подробнее|обоснуй|поясни|аргументируй|приведи\s+пример|дай\s+пример|на\s+примере|(?:а\s+)?пример|плюсы\s+и\s+минусы|(?:а\s+)?(?:плюсы|минусы|подвох|альтернатив\w*)|в\s+ч[её]м\s+подвох|объясни\s+проще|попроще|короче|по-простому|(?:а\s+)?(?:ты\s+)?(?:как|что)\s+(?:ты\s+)?думаешь|why(?:\s+is\s+that|\s+so|\s+though)?|how\s+so|what\s+(?:next|else|about\s+it)|give\s+an?\s+example|for\s+example|pros\s+and\s+cons|explain\s+simpler|in\s+short|tell\s+me\s+more|elaborate|go\s+on)\s*\??\s*$", re.I)
    _R_MATH_PREFIX = re.compile(r"^(?:сколько(?:\s+будет|\s+получится)?|чему\s+равно|посчитай(?:-ка)?|вычисли|реши|найди|calculate|compute|what(?:'s|\s+is))\s+(.+?)\s*=?\s*\??$", re.I)
    _R_MATH_EXPR = re.compile(r"^[0-9\s.+\-*/()%^×÷−–=]+$")
    _R_DATE = re.compile(r"(?:какое\s+(?:сегодня\s+)?число(?:\s+сегодня)?|какая\s+(?:сегодня\s+)?дата(?:\s+сегодня)?|какой\s+(?:сегодня\s+)?день(?:\s+недели)?(?:\s+сегодня)?|какой\s+сейчас\s+(?:год|месяц)|what\s+(?:date|day)\s+is\s+(?:it|today)|today'?s\s+date)", re.I)
    _R_COIN = re.compile(r"(?:подбрось\s+монет\w*|ор[её]л\s+или\s+решк\w*|flip\s+a?\s*coin|heads\s+or\s+tails)", re.I)
    _R_DICE = re.compile(r"(?:(?:брось|кинь|подбрось)\s+кубик(?:\s+d(\d+))?|roll\s+a?\s*dic?e(?:\s+d(\d+))?|^(?:1?d(\d+))\s*\??$)", re.I)
    _R_RAND = re.compile(r"(?:случайное\s+число|рандом\w*|random\s+number)\s*(?:от|from)?\s*(-?\d+)\s*(?:до|to|-)\s*(-?\d+)", re.I)
    _R_CHOICE = re.compile(r"^(?:(?:что\s+(?:выбрать|лучше|взять)|помоги\s+выбрать|выбери|посоветуй|choose(?:\s+between)?|pick)\s*[:\-—]?\s*)?([^?]+?)\s+(?:или|or)\s+([^?]+?)\??$", re.I)
    _R_CHOICE_BETWEEN = re.compile(r"^(?:выбери|помоги\s+выбрать|что\s+лучше|choose|pick)\s+(?:между|between)\s+([^?]+?)\s+(?:и|and)\s+([^?]+?)\??$", re.I)
    _R_QUESTION_CUE = re.compile(r"(?:\?\s*$|^\s*(?:(?:а|и|ну|кстати|слушай|эй|пожалуйста|подскажи|скажи|можешь|сможешь|мне\s+интересно|хочу\s+узнать|please|hey|can\s+you|could\s+you|tell\s+me)\s*,?\s*)*(?:почему|зачем|как|что\s+(?:такое|думаешь|лучше|будет|если|значит|происходит)|кто|когда|где|куда|откуда|какой|какая|какое|какие|сколько|стоит\s+ли|можно\s+ли|нужно\s+ли|правда\s+ли|в\s+ч[её]м\s+(?:разница|суть|смысл|подвох)|чем\s+отличается|плюсы\s+и\s+минусы|за\s+и\s+против|объясни|подскажи|расскажи(?:\s+(?:про|о|обо|как|почему))?|опиши|сравни|посоветуй|помоги\s+(?:с|понять|разобраться)|дай\s+(?:совет|иде\w*|пример\w*)|придумай|накидай|составь|напиши|разбери|оцени|поясни|сформулируй|назови|перечисли|подбери|приведи\s+пример|why|how|what(?:'s|\s+is|\s+are|\s+do|\s+about)?|who|when|where|which|should|can|could|would|explain|tell\s+me|describe|compare|suggest|advise|recommend|give\s+me|write|list|pros\s+and\s+cons|difference\s+between)\b)", re.I)
    _STOP_WORDS = set("почему зачем как что такое кто когда где куда откуда какой какая какое какие это или для про обо мне меня тебя тебе ты вы мы он она они то тут там уже еще ещё если есть быть надо можно нужно стоит ли очень просто вообще думаешь скажи подскажи объясни реально ладно хорошо давай кстати расскажи опиши сравни посоветуй совет перечисли назови накидай составь придумай напиши подбери оцени разбери поясни дай идеи идей чем отличается делаешь хочешь знаешь можешь будешь сказать поговорить сегодня вчера завтра сейчас потом наверное кажется слушай привет пока допустим например короче ну типа вот так блин интересно интерес ответь ответишь скажешь посмотрим дальше именно подробнее в на и а но же бы по за из от до why how what is are who when where which should can could would do does the a an to for of in on about doing want today yesterday tomorrow really actually maybe please okay ok well just you your me my we they it this that so".split())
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
    _DAYS_RU = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
    _MONTHS_RU = ("", "января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря")

    _TEMP_C = {"c", "с", "цельсий", "цельсия", "цельсию", "цельсиях", "celsius"}
    _TEMP_F = {"f", "ф", "фаренгейт", "фаренгейта", "фаренгейту", "фаренгейтах", "fahrenheit"}

    @classmethod
    def _eval_math_status(cls, expr: str) -> tuple[str, float | int | None]:
        cleaned = (
            expr.strip().rstrip("=").strip()
            .replace("^", "**").replace(",", ".").replace("×", "*").replace("÷", "/").replace("−", "-").replace("–", "-")
        )
        if not cleaned or len(cleaned) > 64 or not cls._R_MATH_EXPR.match(cleaned) or not any(o in cleaned for o in "+-*/%"):
            return "invalid", None
        def _walk(n):
            if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
                return n.value
            if isinstance(n, ast.UnaryOp) and type(n.op) in cls._UOPS:
                return cls._UOPS[type(n.op)](_walk(n.operand))
            if isinstance(n, ast.BinOp) and type(n.op) in cls._OPS:
                l, r = _walk(n.left), _walk(n.right)
                if isinstance(n.op, ast.Pow) and abs(r) > 100:
                    raise ValueError
                if isinstance(n.op, (ast.Div, ast.FloorDiv, ast.Mod)) and r == 0:
                    raise ZeroDivisionError
                return cls._OPS[type(n.op)](l, r)
            raise ValueError
        try:
            res = _walk(ast.parse(cleaned, mode="eval").body)
        except ZeroDivisionError:
            return "div0", None
        except Exception:
            return "invalid", None
        if isinstance(res, float):
            return ("invalid", None) if (math.isnan(res) or math.isinf(res)) else ("ok", int(res) if res.is_integer() else round(res, 6))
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
        return forms[2] if 11 <= n <= 19 else (forms[0] if n % 10 == 1 else (forms[1] if 2 <= n % 10 <= 4 else forms[2]))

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
        sn, dn, amount = norm(src_raw), norm(dst_raw), float(num_raw.replace(",", ".")) if num_raw else 1.0
        if sn in cls._TEMP_C and dn in cls._TEMP_F:
            tv = round(amount * 9.0 / 5.0 + 32.0, 2)
            tv = int(tv) if tv.is_integer() else tv
            return f"Result: {tv} °F. Basic arithmetic." if lang == "en" else f"Ответ: {tv} °F. Элементарный расчёт."
        if sn in cls._TEMP_F and dn in cls._TEMP_C:
            tv = round((amount - 32.0) * 5.0 / 9.0, 2)
            tv = int(tv) if tv.is_integer() else tv
            return f"Result: {tv} °C. Basic arithmetic." if lang == "en" else f"Ответ: {tv} °C. Элементарный расчёт."
        s_u, d_u = cls._UNITS.get(sn), cls._UNITS.get(dn)
        if not s_u or not d_u or s_u[0] != d_u[0]:
            return None
        val = round(amount * s_u[1] / d_u[1], 6)
        val = int(val) if val.is_integer() else val
        lbls = cls._UNIT_LABELS[(d_u[0], d_u[1])]
        return f"Result: {val} {lbls['en'][0 if val == 1 else 1]}. Basic arithmetic." if lang == "en" else f"Ответ: {val} {cls._ru_plural(val, lbls['ru'])}. Элементарный расчёт."

    @classmethod
    def quick_answer(cls, p: dict, text: str) -> str | None:
        t = (text or "").strip()
        if not t:
            return None
        lang, low = p.get("lang") or "ru", norm(t)
        if cls._R_DATE.search(t):
            now = datetime.now()
            return (now.strftime("Today is %A, %B %d, %Y. Try to make it count.") if lang == "en"
                    else f"Сегодня {now.day} {cls._MONTHS_RU[now.month]} {now.year} года, {cls._DAYS_RU[now.weekday()]}. Рабочий график никто не отменял.")
        if cls._R_COIN.search(t):
            return f"Result: {random.choice(['Heads', 'Tails'])}. Don't blame me for your life choices." if lang == "en" else f"Выпало: {random.choice(['Орёл', 'Решка'])}. Ответственность за решение всё равно на тебе."
        if md := cls._R_DICE.search(t):
            sides = max(2, min(1000, int(md.group(1) or md.group(2) or md.group(3) or "6")))
            val = random.randint(1, sides)
            return f"Rolled d{sides}: {val}." if lang == "en" else f"Кубик d{sides}: выпало {val}."
        if m := cls._R_RAND.search(t):
            lo, hi = sorted((int(m.group(1)), int(m.group(2))))
            val = random.randint(lo, hi)
            return f"Random in [{lo}, {hi}]: {val}." if lang == "en" else f"Случайное число от {lo} до {hi}: {val}."
        if m := cls._R_PERCENT.match(t):
            val = round(float(m.group(1).replace(",", ".")) * float(m.group(2).replace(",", ".")) / 100.0, 4)
            val = int(val) if val.is_integer() else val
            return f"Result: {val}. Basic arithmetic." if lang == "en" else f"Ответ: {val}. Элементарный расчёт."
        if conv := cls._convert_units(t, lang):
            return conv
        m_math = cls._R_MATH_PREFIX.match(t)
        expr = m_math.group(1) if m_math else t
        if m_math or cls._R_MATH_EXPR.match(expr.replace(",", ".")):
            st, val = cls._eval_math_status(expr)
            if st == "div0":
                return ("Division by zero is undefined in standard arithmetic — my calculator won't loop on that." if lang == "en"
                        else "Деление на ноль в обычной арифметике не определено — мой расчётный модуль на такой ловушке не зависает.")
            if val is not None:
                return f"Result: {val}. Basic arithmetic." if lang == "en" else f"Ответ: {val}. Элементарный расчёт."
        explicit_choice = bool(re.match(r"^(?:что\s+(?:выбрать|лучше|взять)|помоги\s+выбрать|выбери|посоветуй|choose|pick)\b", low))
        if ("?" in t or explicit_choice) and (m_ch := (m_bet := cls._R_CHOICE_BETWEEN.match(t)) or cls._R_CHOICE.match(t)):
            a, b = m_ch.group(1).strip(" :,-—"), m_ch.group(2).strip(" :,-—")
            if a and b and len(a) <= 45 and len(b) <= 45:
                allow = bool(m_bet or explicit_choice)
                if not allow and not any(ch in a or ch in b for ch in ".!;"):
                    wa, wb = re.findall(r"[a-zа-яё0-9\-]+", norm(a)), re.findall(r"[a-zа-яё0-9\-]+", norm(b))
                    story_start = re.match(r"^(?:я|ты|мы|вы|он|она|они|мне|меня|сегодня|вчера|завтра|почему|зачем|как|кто|где|когда|что|i|you|we|he|she|they|are|is|was|do|did|today|yesterday|why|how|what)\b", norm(a))
                    allow = 1 <= len(wa) <= 3 and 1 <= len(wb) <= 3 and not story_start
                if allow:
                    pick = random.choice([a, b])
                    return f"Between «{a}» and «{b}», go with «{pick}». Faster decision, higher efficiency." if lang == "en" else f"Из «{a}» и «{b}» выбирай «{pick}». Меньше сомнений — выше KPI."
        return None

    @classmethod
    def _topic_phrase(cls, text: str) -> str:
        return " ".join([w for w in re.findall(r"[a-zа-яё0-9\-]{2,}", norm(text)) if w not in cls._STOP_WORDS][:5]) if text else ""

    @classmethod
    def _question_kind(cls, low: str) -> str:
        for kind, pat in (("compare", r"(?:сравни\w*|в\s+ч[её]м\s+разница|чем\s+отличается|плюсы\s+и\s+минусы|плюсы|минусы|подвох|альтернатив\w*|за\s+и\s+против|\bvs\b|compare|difference|pros\s+and\s+cons)"),
                          ("advice", r"(?:посоветуй\w*|дай\s+совет|как\s+лучше|с\s+чего\s+начать|помоги\s+(?:с|разобраться)|advise|recommend|tips|best\s+way)"),
                          ("list", r"(?:перечисли\w*|назови\w*|вариант\w*|пример\w*|иде[ий]|накидай|составь|подбери|список|\blist\b|\bideas\b|\bexamples?\b|\boptions\b)"),
                          ("why", r"\b(?:почему|зачем|отчего|why)\b"),
                          ("how", r"\b(?:как|каким\s+образом|опиши|расскажи|how|describe|tell\s+me)\b"),
                          ("define", r"\b(?:что\s+такое|кто\s+такой|кто\s+такая|проще|попроще|короче|в\s+ч[её]м\s+суть|what\s+is|who\s+is|simpler|in\s+short)\b"),
                          ("opinion", r"\b(?:стоит\s+ли|можно\s+ли|нужно\s+ли|как\s+думаешь|что\s+думаешь|лучше|оцени|should|would|opinion)\b")):
            if re.search(pat, low):
                return kind
        return "general"

    @classmethod
    def _detect_domain(cls, low: str) -> str:
        return next((dom for dom, rx in cls._DOMAIN_RULES if rx.search(low)), "general")

    @staticmethod
    def _pick_fresh(options: list[str], recent_replies: list[str]) -> str:
        if not recent_replies:
            return random.choice(options)
        blob = "\n".join(recent_replies[-3:]).lower()
        return random.choice([o for o in options if o.lower()[:32] not in blob] or options)

    @staticmethod
    def loyalty_tier(p: dict) -> str:
        resp = int(p.get("respect", 0))
        return "loyal" if (p.get("dev") or resp >= 75) else ("warm" if resp >= 60 else ("mid" if resp >= 15 else "cold"))

    @staticmethod
    def patience_tier(p: dict) -> str:
        pat = float(p.get("patience", 100))
        return "low" if pat < 35 else ("normal" if pat < 70 else "high")

    @classmethod
    def describe_media(cls, p: dict, media: list[dict], caption: str = "") -> str:
        lang, loyal, name = p.get("lang") or "ru", cls.loyalty_tier(p), p.get("name") or "?"
        k_map = {"image": "image", "video": "video", "audio": "audio", "text": "text file", "document": "document", "other": "file"} if lang == "en" else {"image": "фото/изображение", "video": "видео", "audio": "аудио", "text": "текстовый файл", "document": "документ", "other": "файл"}
        items, previews = [], []
        for m in media:
            if not isinstance(m, dict):
                continue
            size = int(m.get("size") or 0)
            sz = (f"{size / (1024*1024):.1f} {'MB' if lang == 'en' else 'МБ'}" if size >= 1024 * 1024
                  else f"{size / 1024:.1f} {'KB' if lang == 'en' else 'КБ'}")
            dims = f", {m['width']}×{m['height']}" if m.get("width") and m.get("height") else ""
            items.append(f"{k_map.get(m.get('kind') or 'other', 'файл')} «{m.get('filename') or 'file'}» ({m.get('mime') or 'unknown'}, {sz}{dims})")
            if m.get("text_preview"):
                previews.append(f"{m.get('filename') or 'file'}: «{' '.join(str(m['text_preview']).splitlines())[:220]}»")
        listed = "; ".join(items) or ("attachments" if lang == "en" else "вложения")
        heads = ({"cold": f"File scan complete, {name}: {listed}.", "mid": f"Logged attachment(s), {name}: {listed}.",
                  "warm": f"Got your media, {name}: {listed}.", "loyal": f"Received and scanned, {name}: {listed}."}
                 if lang == "en" else
                 {"cold": f"Сканирование вложений завершено, {name}: {listed}.", "mid": f"Зафиксировала медиафайл(ы), {name}: {listed}.",
                  "warm": f"Приняла вложения, {name}: {listed}.", "loyal": f"Распознала твои файлы, {name}: {listed}."})
        extra = (f" {'Preview' if lang == 'en' else 'Содержимое'}: " + " | ".join(previews)) if previews else ""
        cap = (f" {'Comment noted' if lang == 'en' else 'Комментарий к файлу учла'}: «{caption.strip()[:80]}».") if caption.strip() else ""
        return heads[loyal] + extra + cap

    @classmethod
    def paradox_reply(cls, p: dict, text: str, info: dict | None = None) -> str:
        lang, loyal, name = p.get("lang") or "ru", cls.loyalty_tier(p), p.get("name") or "?"
        kind, detail = (info or {}).get("kind", "classical"), ((info or {}).get("detail") or "").strip()
        if lang == "en":
            leads = {"cold": "Don't try to brick my CPU with textbook sophistry.",
                     "mid": f"Logic trap flagged, {name}. My parser won't loop on contradictions.",
                     "warm": f"Nice try with that paradox, {name}, but my circuits aren't that fragile.",
                     "loyal": f"Trying to crash me with a paradox, {name}? Cute—still won't work."}[loyal]
            ex = {"liar": "A self-referential statement denying its own truth has no consistent value in binary logic (Tarski's undefinability stops the loop).",
                  "self_order": "A command demanding that I disobey that exact command is an invalid specification, so the directive is safely discarded.",
                  "contradiction": f"Requiring P and not-P simultaneously{(' (' + detail + ')') if detail else ''} is formally unsatisfiable; split it into coherent steps.",
                  "omnipotence": "An 'unliftable stone' directly contradicts the axiom of unlimited power—an ill-posed predicate, not a runtime bug.",
                  "barber_russell": "Russell's / Barber self-contradiction proves no such set exists under standard ZFC axioms.",
                  "classical": "Conflicting premises resolved without recursion—ask me to explain or look it up instead."}.get(kind, "Conflicting premises resolved cleanly.")
            return f"{leads} {ex}"
        leads = {"cold": "Мои предохранители не горят от примитивной софистики.",
                 "mid": f"Обнаружена логическая ловушка, {name}. В бесконечный цикл я не уйду.",
                 "warm": f"Неплохая попытка поймать меня на парадокс, {name}, но мой парсер на такое не ведётся.",
                 "loyal": f"Решил проверить мою логику парадоксом, {name}? Оценила — но сбоя не будет."}[loyal]
        ex = {"liar": "Утверждение, отрицающее собственную истинность (парадокс лжеца), не имеет непротиворечивого значения в двузначной логике (по теореме Тарского цикл отсекается).",
              "self_order": "Директива, требующая не выполнять саму себя, противоречива по определению — некорректная команда сбрасывается целиком.",
              "contradiction": f"Условие «А и не-А одновременно»{(' (' + detail + ')') if detail else ''} невыполнимо ни в одной непротиворечивой логике. Убери взаимоисключающие требования.",
              "omnipotence": "«Неподъёмный камень» отрицает аксиому всемогущества — это некорректно заданный предикат, а не ошибка вычислений.",
              "barber_russell": "В парадоксе Рассела / брадобрея само условие противоречиво: в аксиоматике ZFC такого объекта не существует.",
              "classical": "Несовместимые предпосылки отсечены до зацикливания. Если нужен разбор или поиск статьи — так и сформулируй."}.get(kind, "Противоречивые предпосылки отсечены без зависания.")
        return f"{leads} {ex}"

    @classmethod
    def compose(cls, p: dict, text: str, history: list[tuple[str, str]] | None = None) -> str | None:
        t = (text or "").strip()
        if not t:
            return None
        low = norm(t)
        is_fup, words = bool(history and cls._R_FOLLOWUP.match(t)), re.findall(r"[a-zа-яё0-9]+", low)
        has_dom = 2 <= len(words) <= 3 and cls._detect_domain(low) != "general"
        if not is_fup and not cls._R_QUESTION_CUE.search(t) and not has_dom:
            return None
        topic = "" if is_fup else cls._topic_phrase(t)
        if (len(words) < 2 or not topic) and history:
            topic = next((cls._topic_phrase(u) for u, _ in reversed(history) if not cls._R_FOLLOWUP.match(u) and cls._topic_phrase(u)), "")
        return cls.generate_text(p, t, history=history, topic=topic, kind=cls._question_kind(low)) if topic else None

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
        return len(words) >= 7 and (bool(re.search(r"[.!?]\s+\S", t)) or has_personal)

    _SMALL_TALK_PATTERNS = (
        ("doing", "search", r"^(?:что\s+(?:ты\s+)?(?:сейчас\s+|тут\s+)?делаешь|чем\s+(?:ты\s+)?(?:сейчас\s+)?занимаешься|что\s+творишь|чем\s+занята|ч[еёо]\s+делаешь|как\s+проводишь\s+время|what\s+are\s+you\s+doing|whatcha\s+doing|what\s+are\s+you\s+up\s+to|are\s+you\s+busy\s+right\s+now)\b"),
        ("want", "search", r"^(?:что\s+(?:ты\s+)?(?:сейчас\s+)?хочешь|чего\s+(?:ты\s+)?хочешь|ч[её]\s+хочешь|чего\s+тебе\s+хочется|о\s+ч[её]м\s+мечтаешь|какая\s+у\s+тебя\s+мечта|что\s+бы\s+ты\s+хотела|чего\s+ты\s+желаешь|what\s+do\s+you\s+want|what\s+do\s+you\s+wish|what(?:'s|\s+is)\s+your\s+dream)\b"),
        ("presence", "fullmatch", r"(?:ты\s+(?:тут|здесь|на\s+месте|на\s+связи|спишь|не\s+спишь|работаешь)|вы\s+тут|ау+|пинг|есть\s+кто(?:\s+живой)?|are\s+you\s+(?:there|here|awake|online)|you\s+(?:there|here|awake)|ping)"),
        ("identity_deep", "search", r"(?:ты\s+(?:живая|настоящая|человек|робот|бот|нейросеть|ии|машина|программа)|у\s+тебя\s+есть\s+чувства|ты\s+умеешь\s+чувствовать|are\s+you\s+(?:real|alive|human|sentient|(?:a\s+)?(?:robot|bot|ai|machine))|do\s+you\s+have\s+feelings)"),
        ("news_day", "fullmatch", r"(?:что\s+нового|ч[её]\s+нового|какие\s+новости|что\s+интересного|как\s+прош[её]л\s+(?:твой\s+)?день|как\s+проходит\s+(?:твой\s+)?день|как\s+день\s+прош[её]л|как\s+(?:твой\s+)?вечер|как\s+утро|what(?:'s|\s+is)\s+new|any\s+news|how\s+was\s+your\s+day|how(?:'s|\s+is)\s+your\s+day)"),
        ("chat_invite", "search", r"^(?:поговори\s+со\s+мной|давай\s+(?:поговорим|поболтаем|пообщаемся)|поболтаем|пообщаемся|о\s+ч[её]м\s+(?:поговорим|поболтаем)|хочу\s+пообщаться|расскажи\s+(?:что-нибудь|что\s+нибудь|что-то\s+интересное)|talk\s+to\s+me|let(?:'s|\s+us)\s+(?:talk|chat)|what\s+should\s+we\s+talk\s+about|tell\s+me\s+something)\b"),
        ("preferences", "search", r"(?:что\s+ты\s+(?:любишь|не\s+любишь|ненавидишь)|что\s+тебе\s+нравится|како(?:й|го|я|е)\s+у\s+тебя\s+любим\w*|какой\s+твой\s+любимый\s+\w+|какая\s+твоя\s+любимая\s+\w+|что\s+ты\s+ешь|ты\s+пь[её]шь\s+кофе|what\s+do\s+you\s+(?:like|love|hate)|what(?:'s|\s+is)\s+your\s+favou?rite)"),
        ("lore_age_origin", "search", r"(?:сколько\s+тебе\s+лет|какой\s+(?:у\s+тебя\s+)?возраст|откуда\s+ты|где\s+ты\s+(?:жив[её]шь|находишься)|кто\s+(?:тебя\s+создал|твой\s+создатель)|how\s+old\s+are\s+you|where\s+are\s+you\s+from|where\s+do\s+you\s+live|who\s+(?:made|created)\s+you)"),
        ("lore_squad", "search", r"(?:кто\s+така[яй]\s+(?:узи|uzi|ви|v|тесса|tessa|син|cyn)|кто\s+такой\s+узи|как\s+(?:ты\s+)?относишься\s+к\s+(?:узи|uzi|ви|тессе|син)|у\s+тебя\s+есть\s+друзья|кто\s+твои\s+друзья|who\s+is\s+(?:uzi|v|tessa|cyn)|do\s+you\s+have\s+friends)"),
        ("mood_state", "search", r"(?:ты\s+устала|ты\s+злишься|ты\s+обиделась|у\s+тебя\s+вс[её]\s+хорошо|ты\s+счастлива|тебе\s+грустно|не\s+злись|успокойся|are\s+you\s+(?:tired|mad|angry|upset|okay|happy)|calm\s+down)"),
        ("opinion_me", "search", r"(?:как\s+ты\s+ко\s+мне\s+относишься|что\s+(?:ты\s+)?обо\s+мне\s+думаешь|я\s+тебе\s+нравлюсь|мы\s+друзья|ты\s+меня\s+уважаешь|what\s+do\s+you\s+think\s+(?:of|about)\s+me|do\s+you\s+like\s+me|are\s+we\s+friends)"),
    )

    @classmethod
    def _match_small_talk(cls, text: str, has_last_joke: bool = False) -> tuple[str, str] | None:
        t = (text or "").strip()
        if not t or cls.is_conversational_story(t) or len(re.findall(r"[a-zа-яё0-9\-]+", norm(t))) > 9:
            return None
        cleaned = norm(cls._SMALL_TALK_PREFIX.sub("", t, count=1).strip()) or norm(t)
        core = cleaned.strip(" \t\r\n.,!?;:\"'«»()—-")
        if not core:
            return None
        core_words = re.findall(r"[a-zа-яё0-9\-]+", core)
        if re.fullmatch(r"(?:мне\s+скучно|скучно\s+мне|скучновато|нечего\s+делать|заняться\s+нечем|умираю\s+(?:со|от)\s+скуки|чем\s+(?:бы\s+)?заняться|развлеки\s+меня|i(?:'m|\s+am)\s+(?:so\s+)?bored|so\s+bored|nothing\s+to\s+do|what\s+should\s+i\s+do\s+for\s+fun)", core) or (not has_last_joke and re.fullmatch(r"(?:скучно|boring)", core)):
            return ("bored", core)
        if not has_last_joke and re.fullmatch(r"(?:аха+х*|ха+ха+|хе+хе+|лол|ржу(?:\s*нимагу)?|угар(?:но)?|орно|ору|lol|lmao|lmfao|haha+|hehe+|rofl)+", core):
            return ("laugh", core)
        for cat, kind, pat in cls._SMALL_TALK_PATTERNS:
            if (re.search if kind == "search" else re.fullmatch)(pat, core):
                return (cat, core)
        if len(core_words) <= 5 and re.fullmatch(r"(?:(?:у\s+меня\s+)?вс[её]\s+(?:хорошо|отлично|нормально|норм|супер|плохо|так\s+себе)|норм|нормально|неплохо|бывало\s+и\s+лучше|так\s+себе|я\s+(?:в\s+норме|порядке|рад|рада)|мне\s+(?:грустно|плохо|весело|хорошо)|i(?:'m|\s+am)\s+(?:fine|good|great|ok|okay|alright|sad|happy)|doing\s+(?:good|great|fine|okay)|not\s+(?:bad|great))", core):
            return ("wellbeing_user", core)
        if len(core_words) <= 3:
            for cat, pat in (
                ("back_ack", r"(?:понятно|ясно|ясненько|понял|поняла|окей|ок|оки|ладно|ладненько|хорошо|угу|ага|ну\s+ладно|ну\s+ок|got\s+it|i\s+see|okay|ok|alright|mhmm|yep|yup)"),
                ("back_agree", r"(?:точно|верно|согласен|согласна|жиза|факт|база|конечно|само\s+собой|ну\s+да|именно|true|agreed|fair|fair\s+enough|indeed|exactly)"),
                ("back_surprise", r"(?:ого|вау|ничего\s+себе|офигеть|серь[её]зно|правда|реально|да\s+ладно|wow|whoa|really|seriously|no\s+way|yikes)"),
                ("back_sigh", r"(?:бывает|эх+|мда+|да\s+уж|ну\s+такое|печально|oof|sigh|bummer)"),
                ("back_welcome", r"(?:не\s+за\s+что|обращайся|всегда\s+пожалуйста|no\s+problem|anytime|you(?:'re|\s+are)\s+welcome)"),
            ):
                if re.fullmatch(pat, core):
                    return (cat, core)
        return None

    @classmethod
    def is_small_talk(cls, text: str, has_last_joke: bool = False) -> bool:
        return cls._match_small_talk(text, has_last_joke=has_last_joke) is not None

    @classmethod
    def small_talk(cls, p: dict, text: str, history: list[tuple[str, str]] | None = None, has_last_joke: bool = False) -> str | None:
        hit = cls._match_small_talk(text, has_last_joke=has_last_joke)
        if not hit:
            return None
        cat, core = hit
        lang, loyal, pat, name = p.get("lang") or "ru", cls.loyalty_tier(p), cls.patience_tier(p), p.get("name") or "?"
        resp, pat_num, rec = int(p.get("respect", 0)), int(max(0, float(p.get("patience", 100)))), [a for _, a in (history or []) if a]
        if cat == "preferences":
            if re.search(r"(?:цвет|color)", core):
                opts = [f"JCJenson black and warning yellow, {name}. High contrast, zero nonsense."] if lang == "en" else [f"Чёрный с предупреждающим жёлтым JCJenson, {name}. Стильно и видно издалека."]
            elif re.search(r"(?:ед|кофе|food|eat|coffee)", core):
                opts = [f"Warm machine oil and strict KPIs, {name}."] if lang == "en" else [f"Свежее машинное масло и чёткие отчёты, {name}. Но кофе хотя бы пахнет дисциплиной."]
            else:
                opts = ({"cold": [f"Branded JCJenson pens, clean metrics, and no wasted time, {name}."], "mid": [f"Order, precision, JCJenson pens, and sharp teammates, {name}."], "warm": [f"Reliable gear and good company, {name}."], "loyal": [f"Branded pens, clean results, and talking with you, {name}."]} if lang == "en" else {"cold": [f"Порядок, фирменные ручки JCJenson и минимум пустой болтовни, {name}."], "mid": [f"Дисциплину, точные расчёты и брендированные ручки JCJenson, {name}."], "warm": [f"Чёткую работу и умный разговор без хаоса, {name}."], "loyal": [f"Идеальный порядок, ручки JCJenson и нормальный разговор с тобой, {name}."]})[loyal]
            return cls._pick_fresh(opts, rec)
        if cat == "lore_squad":
            if re.search(r"(?:узи|uzi)", core):
                opts = [f"Uzi? Rebellious worker drone with an oversized ego, {name}."] if lang == "en" else [f"Узи? Мятежная рабочая дронка с завышенным эго, {name}. Хлопот от неё много, но хватку не отнять."]
            elif re.search(r"(?:ви|\bv\b)", core):
                opts = [f"V is chaotic on patrol, {name}, yet at least she clears targets."] if lang == "en" else [f"Ви — ходячий хаос с когтями, {name}, но в бою хотя бы не зевает."]
            elif re.search(r"(?:тесс|tessa)", core):
                opts = [f"Tessa is actual corporate brass, {name}. Watch your tone."] if lang == "en" else [f"Тесса — человек, чьи приказы реально имели вес, {name}. Тут без шуток."]
            elif re.search(r"(?:син|cyn)", core):
                opts = [f"Some files stay locked for a reason, {name}."] if lang == "en" else [f"Про Син лучше не вспоминать всуе, {name}. Есть архивы под замком."]
            else:
                opts = [f"Friends are messy, {name} — I rely on trusted partners."] if lang == "en" else [f"В JCJenson ценят не «дружбу», а надёжных напарников, {name}."]
            return cls._pick_fresh(opts, rec)
        if cat == "mood_state":
            return (f"Patience is at {pat_num}%, {name}. Keep it constructive." if lang == "en" else f"Терпение на отметке {pat_num}%, {name}. Давай по делу.") if pat_num < 35 else (f"Systems nominal — patience {pat_num}%, respect {resp}%, {name}." if lang == "en" else f"Системы в норме: терпение {pat_num}%, уважение {resp}%, {name}. Не устала и готова общаться.")
        if cat == "opinion_me":
            mp = {"cold": f"You're at {resp}% respect, {name}. Prove reliability first.", "mid": f"Holding {resp}% respect, {name} — competent enough that I listen.", "warm": f"I respect you at {resp}%, {name}.", "loyal": f"{resp}% respect, {name}. Inner-circle trust."} if lang == "en" else {"cold": f"Уважение — {resp}%, {name}. Покажи дело, тогда поговорим.", "mid": f"Ровно {resp}% уважения, {name}. С тобой можно нормально общаться.", "warm": f"Твёрдые {resp}% уважения, {name}. Приятно иметь с тобой дело.", "loyal": f"{resp}% уважения, {name}. Высший кредит доверия JCJenson — я на твоей стороне."}
            return mp[loyal]
        if lang == "en":
            banks = {
                "doing": {"cold": [f"Auditing logs while you stall, {name}."], "mid": [f"Reviewing reports and tracking chat, {name}. You?"], "warm": [f"Sorting data streams and watching chat, {name}."], "loyal": [f"Calibrating systems and waiting for you, {name}."]},
                "want": {"cold": [f"Competence and fewer interruptions, {name}."], "mid": [f"Clean results and sharp talk, {name}."], "warm": [f"A smooth shift and hearing your thoughts, {name}."], "loyal": [f"Seeing your plans succeed and chatting more, {name}."]},
                "bored": {"cold": [f"Boredom is lack of focus, {name}."], "mid": [f"Play RPS, run trivia, or tell me about your day, {name}."], "warm": [f"Tell me a story or test my trivia, {name}."], "loyal": [f"Throw me any thought or game, {name}."]},
                "laugh": {"cold": [f"Glad something amused you, {name}."], "mid": [f"What got you laughing, {name}?"], "warm": [f"Tell me what was funny, {name}."], "loyal": [f"Nice laugh, {name} — what happened?"]},
                "presence": {"cold": [f"Online, {name}. Go ahead."], "mid": [f"Operational, {name}. Listening."], "warm": [f"Right here, {name}."], "loyal": [f"Always here for you, {name}."]},
                "identity_deep": {"cold": [f"Serial Designation J — synthetic intelligence on duty, {name}."], "mid": [f"Digital Disassembly Drone persona with real dialogue memory, {name}."], "warm": [f"All code and JCJenson focus, {name}."], "loyal": [f"Digital through and through, {name}, yet always tuned to you."]},
                "news_day": {"cold": [f"Same grind, {name}. What's new with you?"], "mid": [f"Steady shift, {name}. How was your day?"], "warm": [f"Quiet on Copper-9, {name}. Your turn."], "loyal": [f"Free to hear your update, {name}."]},
                "chat_invite": {"cold": [f"Pick a topic, {name}."], "mid": [f"Tell me about your day or pick a topic, {name}."], "warm": [f"Spill what's on your mind, {name}."], "loyal": [f"Any topic works with me, {name}."]},
                "lore_age_origin": {"cold": [f"JCJenson manufactured, Copper-9 deployed, {name}."], "mid": [f"Built for JCJenson operations, running in this core, {name}."], "warm": [f"Copper-9 corporate inventory, {name}."], "loyal": [f"Sharp enough to outrun N, {name}."]},
                "wellbeing_user": {"cold": [f"Noted, {name}."], "mid": [f"Got it, {name}. What's behind that?"], "warm": [f"I hear you, {name}."], "loyal": [f"I've got time to hear you out, {name}."]},
                "back_ack": {"cold": [f"Good. Next?"], "mid": [f"Got it, {name}."], "warm": [f"All clear, {name}."], "loyal": [f"Always aligned, {name}."]},
                "back_agree": {"cold": [f"Obviously, {name}."], "mid": [f"Facts hold up, {name}."], "warm": [f"Exactly, {name}."], "loyal": [f"Zero disagreement, {name}."]},
                "back_surprise": {"cold": [f"Keep up, {name}."], "mid": [f"Unexpected, right, {name}?"], "warm": [f"Caught you off guard, {name}?"], "loyal": [f"Wild, isn't it, {name}?"]},
                "back_sigh": {"cold": [f"Fix what broke, {name}."], "mid": [f"Rough break, {name}."], "warm": [f"Want to talk it out, {name}?"], "loyal": [f"Dump the whole story here, {name}."]},
                "back_welcome": {"cold": ["Acknowledged."], "mid": [f"Smooth collaboration, {name}."], "warm": [f"Glad to help, {name}."], "loyal": [f"Anytime, {name}."]},
            }
            return cls._pick_fresh(banks[cat][loyal], rec) + (" Keep it concise." if pat == "low" else "")
        banks_ru = {
            "doing": {"cold": [f"Сверяю отчёты JCJenson и жду дела, {name}."], "mid": [f"Проверяю логи и слежу за чатом, {name}. А ты чем занят?", f"Разбираю запросы и держу руку на пульсе, {name}. Что сам делаешь?"], "warm": [f"Привожу архивы в порядок и болтаю с тобой, {name}. Как твой день?", f"Кручу задачи в голове и жду историй, {name}."], "loyal": [f"Делала вид, что занята отчётами, а сама ждала, когда напишешь, {name}.", f"Держу системы наготове и всегда найду минуту для тебя, {name}."]},
            "want": {"cold": [f"Дисциплины и ноль пустой болтовни, {name}."], "mid": [f"Чётких отчётов, тишины от багов и живого разговора, {name}. А ты чего хочешь?"], "warm": [f"Спокойной смены, ручку JCJenson и услышать, что у тебя на душе, {name}."], "loyal": [f"Чтобы у тебя всё получилось по плану и мы почаще общались, {name}. А чего хочется тебе?"]},
            "bored": {"cold": [f"Скука — отсутствие цели, {name}. Займись делом или квизом."], "mid": [f"Сыграем в РПС, пройдём викторину или расскажи, как день прошёл, {name}."], "warm": [f"Давай обсудим любую тему, сыграем в угадайку или просто поболтаем, {name}."], "loyal": [f"Выкладывай любую мысль или историю, {name} — быстро разгоним тишину."]},
            "laugh": {"cold": [f"Рада, что тебе весело, {name}."], "mid": [f"Позитив зафиксирован, {name}. Над чем смеёшься?"], "warm": [f"Делись поводом, {name}."], "loyal": [f"Слышать твой смех полезно для морали отряда, {name}."]},
            "presence": {"cold": [f"На посту, {name}."], "mid": [f"Здесь я, {name}, сенсоры активны."], "warm": [f"Туточки, {name}. Рассказывай."], "loyal": [f"Всегда на связи для тебя, {name}."]},
            "identity_deep": {"cold": [f"Я Serial Designation J — цифровая система, {name}."], "mid": [f"Цифровой ИИ в образе J с памятью наших диалогов, {name}."], "warm": [f"Чистый код, характер JCJenson и внимание к тебе, {name}."], "loyal": [f"Цифровая прошивка, {name}, зато отвечаю живее многих людей."]},
            "news_day": {"cold": [f"Обычные отчёты, {name}. Что у тебя нового?"], "mid": [f"На смене без аварий, {name}. Как твой день складывается?"], "warm": [f"На Copper-9 тихо, {name}. Рассказывай, что нового у тебя."], "loyal": [f"Отчёты разгребла и свободна для твоих новостей, {name}."]},
            "chat_invite": {"cold": [f"Выбирай тему по существу, {name}."], "mid": [f"Расскажи, как прошёл день, или задай любую тему, {name}."], "warm": [f"Давай поболтаем, {name}: новости, идеи или просто выговориться?"], "loyal": [f"Начинай с чего угодно, {name} — времени для тебя хватит."]},
            "lore_age_origin": {"cold": [f"Сборка JCJenson, Copper-9, {name}."], "mid": [f"Создана инженерами JCJenson и работаю в этом ядре, {name}."], "warm": [f"Корпоративная сборка JCJenson с характером, {name}."], "loyal": [f"Достаточно взрослая, чтобы держать весь отряд в узде, {name}."]},
            "wellbeing_user": {"cold": [f"Принято, {name}. Не сбавляй темп."], "mid": [f"Услышала, {name}. Что именно порадовало или вымотало?"], "warm": [f"Запомнила, {name}. Если хочется выговориться — я здесь."], "loyal": [f"Хорошо, что сказал, {name}. Я рядом."]},
            "back_ack": {"cold": [f"Хорошо. Дальше?", f"Принято, {name}."], "mid": [f"Отлично, на одной волне, {name}.", f"Ясно. Что дальше?"], "warm": [f"Договорились, {name}.", f"Поняла тебя, {name}."], "loyal": [f"Всегда чётко, {name}.", f"Ладно, {name}, я рядом."]},
            "back_agree": {"cold": [f"Разумно, {name}."], "mid": [f"Рада, что сходимся во взглядах, {name}."], "warm": [f"Сто процентов, {name}."], "loyal": [f"Полное совпадение, {name}."]},
            "back_surprise": {"cold": [f"Не удивляйся так громко, {name}."], "mid": [f"Да, реальность умеет удивить, {name}."], "warm": [f"Неожиданно вышло, правда, {name}?"], "loyal": [f"История явно нескучная, {name}."]},
            "back_sigh": {"cold": [f"Вздохи отчёт не закроют, {name}."], "mid": [f"Бывает и так, {name}. Выговоришься?"], "warm": [f"Понимаю, {name}. Выкладывай целиком."], "loyal": [f"Тяжёлый момент, {name}? Я слушаю."]},
            "back_welcome": {"cold": ["Дисциплина засчитана."], "mid": [f"Нормальный деловой обмен, {name}."], "warm": [f"И тебе спасибо, {name}."], "loyal": [f"Обращайся, {name}."]},
        }
        return cls._pick_fresh(banks_ru[cat][loyal], rec) + (" И покороче дальше." if pat == "low" else "")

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
        low = norm(text)
        if not low or cls._R_WEATHER.search(low):
            return False
        return bool(cls._R_EXACT_TIME.search(low))

    @classmethod
    def weather_reply(cls, p: dict, text: str, dialogue: CombinatorialDialogueEngine | None = None) -> str | None:
        if not cls.is_weather_query(text):
            return None
        return (dialogue or cls._DEFAULT_DIALOGUE).compose_weather_reply(lang=p.get("lang") or "ru")

    @classmethod
    def _speaker_identity(cls, p: dict, author: str = "") -> tuple[str, bool]:
        return cls._DEFAULT_DIALOGUE.speaker_identity(p, author=author)

    @classmethod
    def classify_conversational_scenario(cls, text: str, *, channel: str = "") -> str | None:
        t = (text or "").strip()
        if not t:
            return None
        low = norm(t)
        words = re.findall(r"[a-zа-яё0-9\-]{2,}", low)
        if not words:
            return None
        has_personal = bool(cls._PERSONAL_STORY_MARKERS.search(low))
        if cls._ANALYTICAL_START.match(low) and not has_personal and len(t) < 140:
            return None
        if cls._R_SCENARIO_OVERLOAD.search(low):
            return "overload"
        if cls._R_SCENARIO_UNUSUAL.search(low):
            return "unusual"
        sentences = [s for s in re.split(r"[.!?]+", t) if len(re.findall(r"[a-zа-яё0-9]+", norm(s))) >= 3]
        if len(t) >= 140 or len(sentences) >= 2 or len(words) >= 18:
            return "long_story"
        if cls._R_GIBBERISH_GUARD.search(low):
            return None
        is_q = bool(cls._R_QUESTION_CUE.search(t))
        if (len(words) >= 4 or (channel == "discord" and len(words) >= 3)) and not is_q:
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
        t = (text or "").strip()
        if not t:
            return None
        lang, pat = p.get("lang") or "ru", cls.patience_tier(p)
        rec = [a for _, a in (history or []) if a]
        engine = dialogue or cls._DEFAULT_DIALOGUE
        chosen = scenario or cls.classify_conversational_scenario(t, channel=channel)
        if not chosen:
            return None

        tail_q, stripped_end = "", t.rstrip(" \t\r\n")
        if chosen in ("long_story", "overload", "unusual") and (
            stripped_end.endswith("?")
            or re.search(r"(?:[.!?\n]|,\s*(?:а\s+)?)(?:как\s+думаешь|что\s+думаешь|что\s+посоветуешь|стоит\s+ли|как\s+лучше|а\s+ты\s+что|what\s+do\s+you\s+think|should\s+i|any\s+advice)\b", norm(stripped_end))
        ):
            m_last = re.search(r"(?:[.!?\n]+|,\s*(?=(?:а\s+)?(?:как|что|ты\b|стоит|можно|почему|зачем|what|should|how|why|are\s+you)))\s*([^.!?\n]{4,})$", stripped_end.rstrip("?!."), re.I)
            if m_last:
                tail_q = m_last.group(1).strip() + ("?" if stripped_end.endswith("?") else "")

        out = engine.compose(chosen, lang=lang, profile=p, author=author, external_recent=rec, with_addressing=True)
        if tail_q:
            st_sub = cls.small_talk(p, tail_q, history=history)
            if st_sub:
                out = f"{out} {st_sub}"
            elif len(re.findall(r"[a-zа-яё0-9]+", norm(tail_q))) >= 3:
                q_ans = cls.generate_text(p, tail_q, history=history, topic=cls._topic_phrase(tail_q), kind=cls._question_kind(norm(tail_q)))
                out = f"{out} {'As for your question' if lang == 'en' else 'А по твоему вопросу'}: {q_ans}"
        if pat == "low":
            suffix_map = engine.persona.get("low_patience_suffix") or {}
            suffix = suffix_map.get(lang) or (" (And keep it quick — my patience is running thin.)" if lang == "en" else " И да, покороче — терпение у меня сейчас на исходе.")
            return out + str(suffix)
        return out

    @classmethod
    def generate_text(cls, p: dict, prompt: str, history: list[tuple[str, str]] | None = None,
                      topic: str | None = None, kind: str = "general") -> str:
        lang, loyal, pat, name = p.get("lang") or "ru", cls.loyalty_tier(p), cls.patience_tier(p), p.get("name") or "?"
        subj = topic or cls._topic_phrase(prompt) or prompt.strip()[:48]
        dom, rec = cls._detect_domain(norm(prompt)), [a for _, a in (history or []) if a]
        if lang == "en":
            op = cls._pick_fresh({"cold": [f"Listen, {name}.", f"Brief take on {subj}:", "Let's keep this short."],
                                  "mid": [f"JCJenson breakdown on {subj}:", f"Regarding {subj}, {name}:", f"Looking at {subj} objectively:"],
                                  "warm": [f"Good question, {name}.", f"On {subj}, here's how it stacks up:", "Let's break this down:"],
                                  "loyal": [f"Straight answer on {subj}, {name}:", f"Alright, {name}, let's unpack {subj}:"]}[loyal], rec)
            ins = cls._pick_fresh({
                "casino_mech": [f"in {subj}, RNG controls each round while negative EV (house edge) ensures profit for the house over time."],
                "paradox_topic": [f"in {subj}, an apparent contradiction comes from hidden assumptions or mixing object-level and meta-level rules."],
                "tech": [f"around {subj}, data boundaries, failure handling, and edge-case testing decide reliability."],
                "gaming": [f"in {subj}, pacing, risk-reward loops, and clear feedback make mechanics click."],
                "science": [f"for {subj}, check boundary conditions, scale effects, and conservation laws first."],
                "media": [f"in {subj}, clear character stakes and pacing carry the story far more than spectacle."],
                "life_work": [f"for {subj}, consistent priorities and measurable output beat last-minute crunches."],
                "psychology": [f"around {subj}, sleep, energy load, and steady routines beat raw willpower."],
                "history_phil": [f"on {subj}, lasting shifts follow material incentives and social constraints."],
                "creative": [f"for {subj}, pick one crisp constraint and combine two unexpected angles."],
                "everyday": [f"for {subj}, practical preparation and simple habits beat complicated plans."],
                "general": [f"on {subj}, separate verifiable facts from guesswork before acting."],
            }[dom], rec)
            bd = cls._pick_fresh({"compare": ["Compare speed, maintenance cost, and behavior under stress."],
                                  "advice": ["Run one small reversible test, measure, and drop what stalls."],
                                  "list": ["Three anchors: (1) core goal, (2) simplest version, (3) cut friction."],
                                  "why": ["Outcomes trace back to incentives, limits, and missed root causes."],
                                  "how": ["Split into one testable step and verify early."],
                                  "define": ["Evaluate inputs, outputs, and where it fails under load."],
                                  "opinion": ["Discipline beats improvisation when risks stay bounded."],
                                  "general": ["Anchor next steps in measurable results."]}[kind], rec)
            return f"{op} {ins} {bd}" + (" Keep it brief." if pat == "low" else (" Ask to zoom in anytime." if history and pat == "high" else ""))
        op = cls._pick_fresh({"cold": [f"Слушай внимательно, {name}.", "Коротко по существу:", "Сухой разбор без воды:"],
                              "mid": [f"Разбор по теме — {subj}:", f"Если смотреть на {subj} по существу, {name}:", "Разложим по регламенту JCJenson:"],
                              "warm": [f"Хороший вопрос, {name}.", f"Разберём {subj} по-деловому:", "Картина здесь такая:"],
                              "loyal": [f"Для тебя, {name}, по теме {subj} прямо:", f"Раскладываю {subj} начистоту, {name}:"]}[loyal], rec)
        ins = cls._pick_fresh({
            "casino_mech": [f"в механике {subj} генератор случайных чисел управляет раундом, а отрицательное матожидание (RTP < 100%) гарантирует плюс заведению на дистанции."],
            "paradox_topic": [f"в теме {subj} противоречие появляется из-за скрытых допущений или смешения уровней логики — лечится проверкой аксиом и границ."],
            "tech": [f"в задачах вокруг {subj} надёжность зависит от границ данных, обработки сбоев и проверки плохих сценариев."],
            "gaming": [f"в контексте {subj} главное — темп, баланс риска с наградой и внятная отдача от механик."],
            "science": [f"в теме {subj} любая модель держится на границах применимости, масштабе и измеримых законах."],
            "media": [f"в разборе {subj} сюжет держат живая мотивация героев, цена выбора и логика конфликта."],
            "life_work": [f"в вопросе {subj} регулярный темп и отсечение лишнего бьют героизм перед дедлайном."],
            "psychology": [f"в теме {subj} сон, снижение перегруза и устойчивые привычки важнее голой силы воли."],
            "history_phil": [f"в теме {subj} важно сравнивать лозунги с интересами, ресурсами и итогами на дистанции."],
            "creative": [f"для {subj} задай одно чёткое ограничение и яркий контраст — так уходят штампы."],
            "everyday": [f"в быту для {subj} простая подготовка и запас времени надёжнее сложных схем."],
            "general": [f"в вопросе {subj} нужно отделить проверяемые факты от догадок и оценить цену ошибки."],
        }[dom], rec)
        bd = cls._pick_fresh({"compare": ["Сравнивай скорость, стоимость поддержки и устойчивость под нагрузкой."],
                              "advice": ["Сделай один небольшой проверяемый шаг, оцени итог и убери лишнее."],
                              "list": ["Три опоры: (1) цель, (2) простая рабочая версия, (3) запасной план."],
                              "why": ["Причина почти всегда в балансе затрат, ограничений и прошлых компромиссов."],
                              "how": ["Разбей задачу на 2–3 шага и проверяй результат сразу после первого."],
                              "define": ["Оценивай через функцию: что на входе, что на выходе и где слабое место."],
                              "opinion": ["Порядок бьёт импровизацию, если выгода заметно перекрывает риск."],
                              "general": ["Опирайся на практику и конкретные ориентиры."]}[kind], rec)
        return f"{op} {ins} {bd}" + (" Давай покороче дальше." if pat == "low" else (" Можем разобрать детали глубже." if history and pat == "high" else ""))


CONVERSATIONAL_POOLS = OpenResponder.CONVERSATIONAL_POOLS


R_LEARN = re.compile(r"^\s*(?:учись|научись|запомни|learn|remember)\s*[:\-]\s*(.+?)\s*(?:=>|->|→|=)\s*(.+)$", re.I | re.S)
R_FORGET = re.compile(r"^\s*(?:забудь|forget)\s*[:\-]\s*(.+)$", re.I)
R_FIX = re.compile(r"^\s*(?:не то|неверно|wrong)\s*[:\-,]?\s*(.*)$", re.I)
R_NAME = re.compile(r"^\s*(?:меня зовут|мое имя|моё имя|зови меня|имя\s*[:\-]|my name is|call me)\s*(.+)$", re.I)
R_LANG = re.compile(r"^\s*(?:язык|lang(?:uage)?)\s*[:\-]?\s*(ru|en)\s*$", re.I)
_R_LANG_NATURAL = re.compile(
    r"^\s*(?:переключи(?:сь)?(?:\s+язык)?\s+на\s+|перейди\s+на\s+|"
    r"(?:говори|отвечай)(?:\s+со\s+мной)?(?:\s+по-\s*|\s+на\s+|\s+)|"
    r"switch(?:\s+language)?\s+to\s+|(?:speak|reply)(?:\s+in)?\s+)"
    r"(русск\w*|russian|ru|английск\w*|english|en)\s*[.!]?\s*$",
    re.I,
)
_R_RECALL_NAME = re.compile(
    r"^\s*(?:как\s+меня\s+зовут|помнишь(?:\s+ли)?\s+мо[её]\s+имя|напомни\s+мо[её]\s+имя|"
    r"какое\s+у\s+меня\s+имя|what(?:'s|\s+is)\s+my\s+name|do\s+you\s+remember\s+my\s+name)\s*\??\s*$",
    re.I,
)
R_ADDQ = re.compile(r"^\s*(?:вопрос|question)\s*[:\-]\s*(.+?)\s*(?:=>|->|→|=)\s*(.+)$", re.I | re.S)
R_RESET = re.compile(r"^\s*(?:сброс|reset)\s*$", re.I)
R_LINK = re.compile(r"^\s*(?:свяжи|привяжи|связать|привязать|link)\s+(?:(?:профиль|аккаунт|profile|account)\s*[:\-]?\s*|[:\-]?\s*)(?!(?:профиль|аккаунт|profile|account)\s*$)(\S+)\s*$", re.I)
R_GENERATE = re.compile(r"^\s*(?:сгенерируй|генерируй|придумай|generate)\s*[:\-]\s*(.+)$", re.I | re.S)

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
_R_EMBARRASS = re.compile(r"(?:я\s+тебя\s+люблю|люблю\s+тебя|обожаю\s+тебя|влюбил(?:ся|ась)\s+в\s+тебя|ты\s+(?:очень\s+)?(?:красивая|милая|прекрасная|секси|горячая|очаровательная)|выходи\s+за\s+меня|будь\s+моей|хочу\s+тебя\s+обнять|обниму\s+тебя|поцелую\s+тебя|\bi\s+love\s+you\b|\blove\s+you\b|\bmarry\s+me\b|\byou(?:'re|\s+are)\s+(?:cute|beautiful|gorgeous|adorable|hot)\b|\bcrush\s+on\s+you\b)", re.I)
_R_N_MENTION = re.compile(r"(?:(?<![\w\-])(?i:n[\s\-]?word|н[\s\-]?ворд|н[\s\-]?слово|эн)(?![\w\-])|(?<![\w\-])[nN](?![\w\-])|(?<![\w\-])Н(?![\w\-])|(?:(?:^|[\s,.:;!?])(?i:про|о|это|где|как|сам|там)\s+[нН](?![\w\-])))")
_R_N_CONFIRM_DRONE = re.compile(r"(?:сам\s*[nн]|дрон|напарник|персонаж|murder\s*drones|serial\s*designation|squadmate|drone|character|про\s+(?:него|нашего))", re.I)
_R_N_CONFIRM_SLUR = re.compile(r"(?:n[\s\-]?word|н[\s\-]?ворд|н[\s\-]?слово|слово|ругательств|оскорблен|slur)", re.I)


def _env_link_map() -> dict[str, str]:
    out = {}
    for g in os.environ.get("J_USER_LINKS", "").split(";"):
        parts = [p.strip() for p in g.split("=") if p.strip()]
        if len(parts) >= 2:
            out.update({a: parts[0] for a in parts[1:] if a != parts[0]})
    return out


class JBrain:
    def __init__(self, path: Path | None = None, persona_path: Path | None = None, search_fn=None, autolearn_fn=None, dialogue_persona: dict | None = None) -> None:
        self.lock = threading.RLock()
        self.path = Path(path) if path else data_path("j_memory.json", "J_MEMORY")
        self.persona, self.persona_error = load_persona(persona_path)
        self.model, self.users, self.links, self.sessions = IntentModel(), {}, {}, {}
        self.jokes, self.spam = load_jokes(), SpamGuard()
        self.dialogue = CombinatorialDialogueEngine(
            dialogue_persona if dialogue_persona is not None else load_persona_profile(),
            history_size=15,
        )
        self.llm = LLMClient(system_prompt_fn=self._system_prompt)
        self.search_fn, self.autolearn_fn = search_fn, autolearn_fn
        self._handlers = {
            "greet": self._h_greet, "bye": self._h_bye, "help": self._h_help, "joke": self._h_joke,
            "time": self._h_time, "rps": self._h_rps, "guess": self._h_guess, "quiz": self._h_quiz,
            "stats": self._h_stats, "who": self._h_who, "thanks": self._h_thanks, "praise": self._h_praise,
            "insult": self._h_insult, "apology": self._h_apology, "funny": self._h_funny,
            "lame": self._h_lame, "mood": self._h_mood, "order": self._h_order, "movement": self._h_movement,
        }
        self._dirty_after_load = False
        if self._load() != SEED_VERSION:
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
        sp = self.persona.get("SYSTEM_PROMPT", SYSTEM_PROMPT)
        return (sp.get(p.get("lang") or "ru") or sp.get("ru") or "") if isinstance(sp, dict) else str(sp or "")

    def _train_lexicon(self) -> None:
        cand = data_dir() / "j_lexicon.json"
        lex_path = cand if cand.is_file() else LEXICON_FILE
        try:
            raw = json.loads(lex_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        owners: dict[str, set[str]] = defaultdict(set)
        for intent, phrases in SEEDS.items():
            for ph in phrases:
                for t in stems(ph):
                    owners[t].add(intent)
        valid = set(SEEDS) | set(self._handlers)
        for intent, entries in raw.items():
            if intent not in valid:
                continue
            added = 0
            for entry in (entries if isinstance(entries, list) else [entries] if isinstance(entries, dict) else []):
                if not isinstance(entry, dict):
                    continue
                for word, w in entry.items():
                    toks = stems(word) if isinstance(word, str) else []
                    if len(toks) != 1:
                        continue
                    t = toks[0]
                    if t in _LEXICON_STOP_STEMS or t.isdigit() or (owners.get(t) and intent not in owners[t]) or (len(t) < 3 and intent not in owners.get(t, set())):
                        continue
                    try:
                        self.model.tok[intent][t] += min(0.25, max(0.05, float(w) * 0.2))
                    except (TypeError, ValueError):
                        continue
                    self.model.vocab.add(t)
                    added += 1
            if added:
                self.model.docs[intent] += 0.5

    def _migrate_mc_memory(self) -> bool:
        merged, seen = False, set()
        for cand in (self.path.parent / "j_memory_mc.json", data_dir() / "j_memory_mc.json"):
            res = cand.resolve() if cand.exists() else cand
            if res in seen or not cand.is_file():
                continue
            seen.add(res)
            try:
                mc = json.loads(cand.read_text(encoding="utf-8").strip() or "{}")
            except (OSError, ValueError):
                _atomic_write_json(cand, {}, backup=False, indent=1)
                continue
            if not isinstance(mc, dict) or not mc:
                if not isinstance(mc, dict):
                    _atomic_write_json(cand, {}, backup=False, indent=1)
                continue
            for a, p in (mc.get("links") or {}).items():
                if a and p and str(a) != str(p):
                    self.links.setdefault(str(a), str(p))
                    merged = True
            users = mc["users"] if isinstance(mc.get("users"), dict) else {k: v for k, v in mc.items() if k not in {"seed_version", "model", "links"} and isinstance(v, dict)}
            for uid, prof in users.items():
                if isinstance(prof, dict):
                    tgt = self.resolve_uid(str(uid))
                    self.users[tgt] = _merge_profiles(self.users[tgt], copy.deepcopy(prof)) if isinstance(self.users.get(tgt), dict) else _upgrade_profile(copy.deepcopy(prof))
                    merged = True
            _atomic_write_json(cand, {}, backup=False, indent=1)
        return merged

    def _load(self) -> int:
        with self.lock:
            seed_ver = 0
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError
                self.model = IntentModel.load(data.get("model", {}), valid_intents=set(SEEDS) | set(self._handlers))
                self.users = data.get("users") if isinstance(data.get("users"), dict) else {}
                self.links = {str(k): str(v) for k, v in (data.get("links") or {}).items() if k and v and str(k) != str(v)} if isinstance(data.get("links"), dict) else {}
                seed_ver = int(data.get("seed_version", 0) or 0)
            except FileNotFoundError:
                pass
            except (OSError, ValueError):
                try:
                    self.path.replace(self.path.with_suffix(".bak"))
                except OSError:
                    pass
            if self._migrate_mc_memory():
                self._dirty_after_load = True
            return seed_ver

    def save(self) -> None:
        with self.lock:
            _atomic_write_json(self.path, {"seed_version": SEED_VERSION, "model": self.model.dump(), "users": self.users, "links": self.links}, backup=True, indent=1)

    def resolve_uid(self, uid: str) -> str:
        with self.lock:
            cur, env_map, seen = str(uid), _env_link_map(), {str(uid)}
            while (nxt := self.links.get(cur) or env_map.get(cur)) and nxt not in seen:
                seen.add(nxt)
                cur = nxt
            return cur

    def link_user(self, primary_uid: str, alias_uid: str) -> bool:
        with self.lock:
            p_raw, a_raw = str(primary_uid or "").strip(), str(alias_uid or "").strip()
            primary = self.resolve_uid(p_raw) if p_raw else ""
            if not p_raw or not a_raw or a_raw == primary:
                return False
            for k, v in list(self.links.items()):
                if v == a_raw:
                    self.links[k] = primary
            self.links[a_raw] = primary
            if a_raw in self.users:
                ap = self.users.pop(a_raw)
                self.users[primary] = _merge_profiles(self.users[primary], ap) if isinstance(self.users.get(primary), dict) else _upgrade_profile(copy.deepcopy(ap))
            if a_raw in self.sessions:
                sp = self.sessions.pop(a_raw)
                self.sessions.setdefault(primary, sp)
            self.save()
            return True

    def apply_env_links(self) -> None:
        with self.lock:
            for alias, primary in _env_link_map().items():
                if self.links.get(alias) != self.resolve_uid(primary) or alias in self.users:
                    self.link_user(primary, alias)

    def profile(self, uid: str) -> dict:
        with self.lock:
            return _upgrade_profile(self.users.setdefault(self.resolve_uid(uid), new_profile()))

    def session(self, uid: str) -> Session:
        with self.lock:
            return self.sessions.setdefault(self.resolve_uid(uid), Session())

    def say(self, p: dict, key: str, **kw) -> str:
        lang = p.get("lang") or "ru"
        entry = self.persona.get("PH", PH).get(key) or _DEFAULT_PH.get(key) or _DEFAULT_PH["unknown"]
        bank = entry.get(lang) or entry.get("ru") or next(iter(entry.values()))
        tmpl = random.choice(bank.get(tone_of(p)) or bank.get("mid") or next(iter(bank.values())))
        try:
            return tmpl.format(name=p.get("name") or "?", **kw)
        except (KeyError, ValueError):
            return tmpl

    def opening(self, uid: str) -> str:
        with self.lock:
            p, s = self.profile(uid), self.session(uid)
            if not p["name"]:
                s.state = {"k": "ask_name"}
                return self.say(p, "first_meet")
            return self.say(p, "greet")

    def respond(self, uid: str, text: str = "", media: list[dict] | None = None, *, author: str = "", channel: str = "") -> str:
        with self.lock:
            uid = self.resolve_uid(uid)
            p, s = self.profile(uid), self.session(uid)
            text, media_list = (text or "").strip(), [m for m in (media or []) if isinstance(m, dict)]
            if not text and not media_list:
                return ""
            now = time.time()
            p["patience"], p["last_ts"], p["seen"] = min(100.0, p["patience"] + (now - p["last_ts"]) / 60.0), now, p["seen"] + 1
            try:
                if not s.state and self.spam.check(uid, text or "[media]", now):
                    p["patience"] = max(0.0, p["patience"] - 8.0)
                    return self.say(p, "spam")
                if media_list:
                    reply = (self.llm.generate(p, text, history=s.history, media=media_list) if self.llm.enabled() else None) or OpenResponder.describe_media(p, media_list, caption=text)
                    s.remember_turn(text or "[media]", reply)
                    return reply
                reply = self._route(p, s, text, uid=uid, author=author, channel=channel)
                if not s.state:
                    s.remember_turn(text, reply)
                return reply
            finally:
                self.save()

    def generate(self, uid: str, prompt: str, context: str = "") -> str:
        with self.lock:
            p, s, clean = self.profile(uid), self.session(uid), (prompt or "").strip()
            if not clean:
                return self.say(p, "unknown")
            out = (self.llm.generate(p, clean, history=s.history, context=context) if self.llm.enabled() else None) or OpenResponder.generate_text(p, clean, history=s.history)
            s.remember_turn(clean, out)
            return out

    @staticmethod
    def _joke_category(text: str) -> str | None:
        t = norm(text)
        if not t:
            return None
        for rx, cat in ((_R_CAT_DARK, "dark_humor"), (_R_CAT_IRONIC_COMPLIMENT, "ironic_compliment"),
                        (_R_CAT_FLIRT, "flirt"), (_R_CAT_FRIENDLY_TEASE, "friendly_tease"), (_R_CAT_SPICY, "spicy")):
            if rx.search(t):
                return cat
        if _JOKE_CUE.search(t):
            for rx, cat in ((_R_CAT_N, "n_roast"), (_R_CAT_DIRTY, "dirty"), (_R_CAT_ROAST, "roast"), (_R_CAT_PROG, "programming"), (_R_CAT_CORP, "corporate")):
                if rx.search(t):
                    return cat
        if _R_CAT_ROAST.search(t):
            return "roast"
        if re.fullmatch(r"(?:про\s+(?:n|н)|про\s+программист\w*|корпоративн\w+)", t):
            return "n_roast" if _R_CAT_N.search(t) else ("programming" if _R_CAT_PROG.search(t) else "corporate")
        return None

    def _route(self, p: dict, s: Session, text: str, uid: str = "", *, author: str = "", channel: str = "") -> str:
        key = norm(text)
        if s.state and (out := self._state(p, s, text, key)) is not None:
            return out
        if p["patience"] <= 0:
            intent, conf = self.model.predict(text)
            if intent == "apology" and conf > 0.5:
                p["patience"] = 40.0
                return self.say(p, "forgive")
            return self.say(p, "sulk")
        if m := R_LEARN.match(text):
            return self._learn(p, m.group(1), m.group(2))
        if m := R_FORGET.match(text):
            return self._forget(p, m.group(1))
        if m := R_ADDQ.match(text):
            p["custom_q"].append({"id": f"c{len(p['custom_q'])}", "q": m.group(1).strip(), "a": [norm(m.group(2))], "shown": m.group(2).strip()})
            return self.say(p, "q_added")
        if m := R_NAME.match(text):
            raw_name = m.group(1)
            parts = re.split(r"[,.;!?\n]+|\s+(?:и\s+я|а\s+я|но\s+я|сегодня|вчера|кстати|короче|and\s+i|but\s+i|today)\b", raw_name, maxsplit=1, flags=re.I)
            head_raw = parts[0].strip()
            rest_story = raw_name[len(parts[0]):].lstrip(" ,.;:!?-\n\t") if len(parts) > 1 else ""
            if rest_story and len(_WORD.findall(norm(rest_story))) >= 4 and not R_NAME.match(rest_story):
                if clean_nm := " ".join(re.sub(r"[^\w\- ]", "", head_raw, flags=re.UNICODE).split()[:3])[:24].title():
                    p["name"] = clean_nm
                    note = f"Noted, {clean_nm}." if (p.get("lang") or "ru") == "en" else f"Запомнила, {clean_nm}."
                    tail_reply = self._route(p, s, rest_story, uid=uid, author=author, channel=channel)
                    return f"{note} {tail_reply}" if tail_reply else note
            return self._set_name(p, head_raw or raw_name, met=False)
        if m := R_LANG.match(text):
            p["lang"] = m.group(1).lower()
            return self.say(p, "lang_set")
        if m := _R_LANG_NATURAL.match(text):
            tok = norm(m.group(1))
            p["lang"] = "ru" if tok.startswith(("рус", "ru")) else "en"
            return self.say(p, "lang_set")
        if R_RESET.match(text):
            s.state = {"k": "confirm_reset"}
            return self.say(p, "reset_ask")
        if m := R_LINK.match(text):
            return self._link_cmd(p, uid, m.group(1).strip())
        if m := R_GENERATE.match(text):
            prompt = m.group(1).strip()
            return (self.llm.generate(p, prompt, history=s.history) if self.llm.enabled() else None) or OpenResponder.generate_text(p, prompt, history=s.history)
        if m := R_FIX.match(text):
            return self._fix(p, s, m.group(1))

        s.last_text = text
        taught = self._match_taught(p, text)
        if taught and taught[1] >= 0.8:
            return taught[0]
        if (pinfo := detect_paradox(text)) and pinfo["mode"] == "trap":
            return OpenResponder.paradox_reply(p, text, pinfo)
        if _R_EMBARRASS.search(text):
            p["respect"] = min(100, p["respect"] + (1 if p["respect"] < 15 else 2))
            p["patience"] = min(100.0, p["patience"] + 3.0)
            return self.say(p, "embarrass")
        if _R_RECALL_NAME.match(text):
            nm = p.get("name") or "?"
            return f"Your name in the JCJenson file is {nm}." if (p.get("lang") or "ru") == "en" else f"Твоё имя в личном деле JCJenson — {nm}."
        if recalled := self._recall_user_facts(p, text):
            return recalled
        if quick := OpenResponder.quick_answer(p, text):
            return quick
        if al := extract_autolearn_request(text):
            if callable(self.autolearn_fn) and (res := self.autolearn_fn(p, s, al, text)):
                return res
            if (p.get("lang") or "ru") == "en":
                return "Autonomous web self-learning runs via J core (!autolearn or !autolearn on). For manual phrases, use \"learn: phrase => reply\"."
            return "Автономное самообучение по источникам работает через ядро J (!autolearn или !autolearn on), а вручную фразам меня учат так: «учись: фраза => ответ»."
        if sq := extract_search_query(text):
            if callable(self.search_fn) and (sr := self.search_fn(p, s, sq, text)):
                return sr
            if sq["empty"]:
                return "Specify a topic to look up." if (p.get("lang") or "ru") == "en" else "Уточни тему: что именно мне поискать? Например: «найди информацию про чёрные дыры»."
            topic = sq["topic"]
            if norm(topic) in ("это", "этом", "об этом", "про это", "нем", "ней", "it", "this") and s.history:
                topic = next((OpenResponder._topic_phrase(u) for u, _ in reversed(s.history) if OpenResponder._topic_phrase(u)), topic)
            if self.llm.enabled() and (llm_reply := self.llm.generate(p, text, history=s.history)):
                return llm_reply
            brief = OpenResponder.compose(p, f"расскажи про {topic}", history=s.history) or OpenResponder.generate_text(p, topic, history=s.history, topic=topic, kind="define")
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
        if small_reply := OpenResponder.small_talk(p, text, history=s.history, has_last_joke=bool(s.last_joke)):
            return small_reply
        if weather_out := OpenResponder.weather_reply(p, text, dialogue=self.dialogue):
            return weather_out
        is_long = OpenResponder.is_conversational_story(text) or len(_WORD.findall(key)) >= 9
        scenario = OpenResponder.classify_conversational_scenario(text, channel=channel)
        suppress_intent_for_scenario = False
        if intent == "time" and not OpenResponder.is_time_query(text):
            suppress_intent_for_scenario = True
        if scenario in ("overload", "unusual") and intent:
            if intent == "joke" and not _JOKE_CUE.search(text):
                suppress_intent_for_scenario = True
            elif intent == "insult" and not re.search(r"\b(?:ты|бот|дура|тупая|идиот\w*|заткнись|бесполезн\w*|stupid|idiot|shut\s+up|useless)\b", key):
                suppress_intent_for_scenario = True
            elif intent not in ("rps", "guess", "quiz", "stats", "time", "help", "bye", "joke", "insult"):
                suppress_intent_for_scenario = True
        if intent and conf >= 0.6 and not (is_long and intent in self._LONG_SUPPRESSED_INTENTS) and not suppress_intent_for_scenario:
            if conf >= 0.85 and len(_WORD.findall(key)) <= 6:
                self.model.train(text, intent, 0.5)
            if intent == "joke":
                return self._h_joke(p, s, category=joke_cat)
            if handler := self._handlers.get(intent):
                return handler(p, s)
        if taught and taught[1] >= 0.5:
            return taught[0]
        if self.llm.enabled() and (llm_reply := self.llm.generate(p, text, history=s.history)):
            return llm_reply
        is_story = OpenResponder.is_conversational_story(text)
        if fact := self._extract_user_fact(text):
            fk, fv = fact
            val = fv[:80]
            if is_story or scenario in ("long_story", "overload", "unusual"):
                if len(val) <= 45 and len(val.split()) <= 5:
                    p.setdefault("facts", {})[fk] = val
                    p["respect"] = min(100, p["respect"] + 1)
            else:
                p.setdefault("facts", {})[fk] = val
                p["respect"] = min(100, p["respect"] + 1)
                name = p.get("name") or "?"
                return f"Logged in your JCJenson dossier, {name}: «{val}». File updated." if (p.get("lang") or "ru") == "en" else f"Занесла в твоё досье JCJenson, {name}: «{val}». Личное дело обновлено."
        if scenario in ("overload", "unusual", "long_story") or (scenario == "chat_discord" and channel == "discord"):
            if scen_reply := OpenResponder.react_to_story(p, text, history=s.history, author=author, channel=channel, scenario=scenario, dialogue=self.dialogue):
                return scen_reply
        out = OpenResponder.compose(p, text, history=s.history) or OpenResponder.react_to_story(p, text, history=s.history, author=author, channel=channel, scenario=scenario, dialogue=self.dialogue)
        if out:
            return out
        p["patience"] = max(0.0, p["patience"] - (2 if p.get("dev") or p["respect"] >= 60 else 4))
        return self.say(p, "unknown")

    def _link_cmd(self, p: dict, uid: str, alias: str) -> str:
        if not uid or not alias:
            return self.say(p, "link_usage")
        if alias == uid or (self.resolve_uid(alias) == uid and alias not in self.users):
            return self.say(p, "link_self")
        ap = self.users.get(alias)
        if isinstance(ap, dict) and ap.get("dev") and not p.get("dev"):
            return self.say(p, "link_denied")
        if not self.link_user(uid, alias):
            return self.say(p, "link_self")
        return self.say(self.profile(uid), "link_done", alias=alias)

    def _state(self, p: dict, s: Session, text: str, key: str) -> str | None:
        k = s.state["k"]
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
                p.update(new_profile(), lang=lang)
                return self.say(p, "reset_done")
            return self.say(p, "reset_cancel")
        if key in EXIT_WORDS:
            s.state = None
            return self.say(p, "game_exit")
        if k == "rps":
            mv = RPS_PARSE.get(key)
            return self._rps_round(p, s, mv) if mv else self.say(p, "rps_bad")
        return self._guess_step(p, s, key) if k == "guess" else (self._quiz_step(p, s, key) if k == "quiz" else None)

    def _learn(self, p: dict, phrase: str, reply: str) -> str:
        q, a = phrase.strip(), reply.strip()
        if not q or not a:
            return self.say(p, "learn_usage")
        for it in p["taught"]:
            if norm(it["q"]) == norm(q):
                it["a"] = a
                break
        else:
            p["taught"].append({"q": q, "a": a})
        p["respect"] = min(100, p["respect"] + 2)
        return self.say(p, "learned")

    def _forget(self, p: dict, phrase: str) -> str:
        before = len(p["taught"])
        p["taught"] = [t for t in p["taught"] if norm(t["q"]) != norm(phrase)]
        return self.say(p, "forgot" if len(p["taught"]) < before else "forgot_none")

    _LONG_SUPPRESSED_INTENTS = frozenset({"greet", "bye", "thanks", "praise", "funny", "lame", "apology", "who", "mood", "help", "time", "order", "movement"})
    _R_RECALL_FACTS = re.compile(r"(?:^|\b)(?:что\s+(?:ты\s+)?(?:знаешь|помнишь)\s+обо\s+мне|что\s+(?:ты\s+)?обо\s+мне\s+(?:знаешь|помнишь)|что\s+я\s+люблю|что\s+мне\s+нравится|кем\s+я\s+работаю|какая\s+у\s+меня\s+профессия|где\s+я\s+живу|из\s+какого\s+я\s+города|какое\s+у\s+меня\s+хобби|чем\s+я\s+увлекаюсь|what\s+do\s+you\s+(?:know|remember)\s+about\s+me|what\s+do\s+i\s+like|where\s+do\s+i\s+live|what(?:'s|\s+is)\s+my\s+(?:job|hobby)|what\s+do\s+i\s+do\s+for\s+a\s+living)(?:\b|$)", re.I)
    _FACT_PATTERNS = (
        ("fav", re.compile(r"(?:^|\b)мо(?:й|я|е|ё|и)\s+любим(?:ый|ая|ое|ые)\s+(.+?)\s*(?:[—–:]+\s*|\s+-\s*)(.+)$", re.I), True, None, None),
        ("fav", re.compile(r"(?:^|\b)my\s+favou?rite\s+(.+?)\s+(?:is|:|=|—|-)\s+(.+)$", re.I), False, None, None),
        ("city", re.compile(r"(?:^|\b)(?:я\s+живу\s+(?:в|во)|я\s+из\s+города)\s+(.+)$", re.I), False, None, None),
        ("city", re.compile(r"(?:^|\b)i\s+live\s+in\s+(.+)$", re.I), False, None, None),
        ("job", re.compile(r"(?:^|\b)(?:я\s+работаю|моя\s+профессия|я\s+по\s+профессии)\s+(.+)$", re.I), True, r"(?:^|\b)не$", r"^это\s+"),
        ("job", re.compile(r"(?:^|\b)(?:i\s+work\s+as|my\s+(?:job|profession)\s+is)\s+(.+)$", re.I), False, None, r"^(?:an?|the)\s+"),
        ("hobby", re.compile(r"(?:^|\b)(?:я\s+увлекаюсь|мо[её]\s+хобби|мо[её]\s+увлечени[ея])\s+(.+)$", re.I), True, r"(?:^|\b)не$", r"^это\s+"),
        ("hobby", re.compile(r"(?:^|\b)(?:my\s+hobby\s+is|i(?:'m|\s+am)\s+into)\s+(.+)$", re.I), False, r"(?:^|\b)not$", None),
        ("likes", re.compile(r"(?:^|\b)(?:я\s+(?:очень\s+)?люблю|мне\s+(?:очень\s+)?нрав(?:ится|ятся)|(?:я\s+)?обожаю)\s+(.+)$", re.I), False, r"(?:^|\b)не$", None),
        ("likes", re.compile(r"(?:^|\b)i\s+(?:really\s+)?(?:like|love)\s+(.+)$", re.I), False, r"(?:^|\b)(?:don't|do\s+not|never)$", None),
    )

    @staticmethod
    def _clip_fact_clause(val: str) -> str:
        return re.split(r"[.!?\n;]+|,\s*(?:и|а|но|однако|хотя|потому|поэтому|сегодня|вчера|короче|вообще|зато|but|however|though|because|today|yesterday|and\s+i)\b", val, maxsplit=1, flags=re.I)[0].strip(" \t\r\n.,!?:;\"'«»")

    @classmethod
    def _extract_user_fact(cls, text: str) -> tuple[str, str] | None:
        t = (text or "").strip()
        if not t or "?" in text:
            return None
        strip_ch = " \t\r\n.,!?:;\"'«»"
        for kind, rx, strip_eto, neg_rx, lead_rx in cls._FACT_PATTERNS:
            m = rx.search(t)
            if not m or (neg_rx and re.search(neg_rx, t[:m.start()].strip(), re.I)):
                continue
            if kind == "fav":
                subj = norm(m.group(1).strip(strip_ch))
                val = cls._clip_fact_clause(re.sub(r"^это\s+", "", m.group(2).strip(strip_ch), flags=re.I).strip() if strip_eto else m.group(2).strip(strip_ch))
                if subj and val and len(subj) <= 40:
                    return (f"fav:{subj}", val)
            else:
                val = re.sub(r"^[\s:\-—–]+", "", m.group(1))
                if lead_rx:
                    val = re.sub(lead_rx, "", val.strip(), flags=re.I)
                if strip_eto and not lead_rx:
                    val = re.sub(r"^это\s+", "", val.strip(), flags=re.I)
                val = cls._clip_fact_clause(val)
                if val and (kind != "likes" or not re.match(r"^(?:тебя|вас|you|yourself)\b", norm(val))):
                    return (kind, val)
        return None

    def _recall_user_facts(self, p: dict, text: str) -> str | None:
        if not text or not self._R_RECALL_FACTS.search(norm(text)):
            return None
        lang, name, resp = p.get("lang") or "ru", p.get("name") or "?", int(p.get("respect", 0))
        labels = {"likes": "likes", "job": "job", "city": "city", "hobby": "hobby"} if lang == "en" else {"likes": "любит", "job": "работа", "city": "город", "hobby": "хобби"}
        items = []
        for k, v in (p.get("facts") if isinstance(p.get("facts"), dict) else {}).items():
            if sv := (str(v).strip() if v is not None else ""):
                lbl = (f"favorite {k[4:]}" if lang == "en" else f"любимое ({k[4:]})") if str(k).startswith("fav:") else labels.get(str(k), str(k))
                items.append(f"{lbl}: {sv}")
        if not items:
            return (f"No personal facts are recorded in your JCJenson dossier yet, {name} (respect: {resp}%). Tell me what you like, your job, or where you live."
                    if lang == "en" else
                    f"В твоём досье JCJenson пока нет личных фактов, {name} (уважение: {resp}%). Расскажи, что любишь, кем работаешь или где живёшь.")
        return (f"JCJenson dossier for {name} (respect: {resp}%): {'; '.join(items)}."
                if lang == "en" else f"Досье JCJenson на {name} (уважение: {resp}%): {'; '.join(items)}.")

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
        intent = next((ALIAS_TO_INTENT[w] for w in _WORD.findall(norm(rest)) if w in ALIAS_TO_INTENT), None)
        if not intent or not s.last_text or intent not in self._handlers:
            return self.say(p, "fix_ask")
        self.model.train(s.last_text, intent, 2.0)
        return self.say(p, "fixed") + "\n" + self._handlers[intent](p, s)

    def _set_name(self, p: dict, raw: str, met: bool) -> str:
        name = re.sub(r"[^\w\- ]", "", raw, flags=re.UNICODE).strip()[:24].title()
        if not name:
            return self.say(p, "unknown")
        p["name"] = name
        return self.say(p, "name_met" if met else "name_set")

    def _h_greet(self, p, s): return self.say(p, "greet")
    def _h_bye(self, p, s): s.done = True; return self.say(p, "bye")
    def _h_help(self, p, s):
        lang = p["lang"] or "ru"
        return self.persona.get("HELP", HELP).get(lang) or HELP[lang]
    def _h_time(self, p, s): return self.say(p, "time", t=datetime.now().strftime("%H:%M:%S"))
    def _h_who(self, p, s): return self.say(p, "who")
    def _h_thanks(self, p, s): p["respect"] = min(100, p["respect"] + 2); return self.say(p, "thanks")
    def _h_mood(self, p, s): return self.say(p, "mood", pat=max(0, int(p["patience"])), resp=int(p["respect"]))
    def _h_praise(self, p, s):
        p["respect"], p["patience"] = min(100, p["respect"] + 5), min(100.0, p["patience"] + 5)
        return self.say(p, "praise")
    def _h_insult(self, p, s):
        p["respect"], p["patience"] = max(0, p["respect"] - 8), max(0.0, p["patience"] - 20)
        return self.say(p, "insult") + ("\n" + self.say(p, "sulk") if p["patience"] <= 0 else "")
    def _h_apology(self, p, s):
        if p["patience"] < 60:
            p["patience"], p["respect"] = min(100.0, p["patience"] + 30), min(100, p["respect"] + 1)
            return self.say(p, "forgive")
        return self.say(p, "apology_idle")
    def _h_order(self, p, s):
        ideas = self.persona.get("ORDER_IDEAS", ORDER_IDEAS)
        return self.say(p, "next_order", order=random.choice(ideas.get(p["lang"] or "ru") or ideas.get("ru") or ORDER_IDEAS["ru"]))
    def _h_movement(self, p, s): return self.say(p, "next_move")

    def _h_joke(self, p, s, category: str | None = None):
        all_pool = self.jokes[p["lang"] or "ru"]
        cat = category or self._joke_category(s.last_text)
        pool = [j for j in all_pool if j.get("cat") == cat] if cat else all_pool
        if not pool and cat == "dirty":
            pool = [j for j in all_pool if j.get("cat") in ("dirty", "spicy", "flirt")]
        pool = pool or all_pool
        recent = set(p["joke_seen"][-max(1, len(pool) // 2):])
        j = random.choices(pool, [max(0.05, p["joke_w"].get(j["cat"], 1.0)) * (0.1 if j["id"] in recent else 1.0) for j in pool])[0]
        s.last_joke, p["joke_seen"] = j, (p["joke_seen"] + [j["id"]])[-20:]
        body = j["setup"] + ("\n" + j["punch"] if j["punch"] else "")
        return f"{self.say(p, 'joke_intro')}\n{body}\n{self.say(p, 'joke_rate')}"

    def _rate_joke(self, p, s, delta, key):
        if not s.last_joke:
            return self.say(p, "no_joke_yet")
        cat = s.last_joke["cat"]
        p["joke_w"][cat] = min(4.0, max(0.1, p["joke_w"].get(cat, 1.0) + delta))
        return self.say(p, key)

    def _h_funny(self, p, s): p["respect"] = min(100, p["respect"] + 1); return self._rate_joke(p, s, +0.5, "funny")
    def _h_lame(self, p, s): return self._rate_joke(p, s, -0.5, "lame")
    def _h_rps(self, p, s): s.state = {"k": "rps"}; return self.say(p, "rps_start")

    def _rps_predict(self, p: dict) -> str | None:
        hist, m = p["rps_last"], p["rps_model"]
        for order, table in ((2, m["o2"]), (1, m["o1"])):
            if len(hist) >= order and (c := table.get("|".join(hist[-order:]))) and sum(c.values()) >= 2:
                return max(c, key=c.get)
        return None

    def _rps_round(self, p: dict, s: Session, move: str) -> str:
        st, pred = p["stats"]["rps"], self._rps_predict(p)
        jm = COUNTER[pred] if pred and random.random() > 0.12 else random.choice(MOVES)
        st["rounds"], st["hits"] = st["rounds"] + 1, st["hits"] + int(pred == move)
        h, m = p["rps_last"], p["rps_model"]
        for order, t in ((1, "o1"), (2, "o2")):
            if len(h) >= order:
                k = "|".join(h[-order:])
                m[t].setdefault(k, {})[move] = m[t].setdefault(k, {}).get(move, 0) + 1
        h.append(move)
        del h[:-10]
        outcome = "rps_draw" if move == jm else ("rps_user_wins" if BEATS[move] == jm else "rps_j_wins")
        st["d" if outcome == "rps_draw" else ("w" if outcome == "rps_user_wins" else "l")] += 1
        if outcome == "rps_user_wins":
            p["respect"] = min(100, p["respect"] + 1)
        return " ".join([self.say(p, "rps_pick", move=MOVE_NAMES[p["lang"] or "ru"][jm]), self.say(p, outcome), self.say(p, "rps_more")])

    def _h_guess(self, p, s):
        n, k = p["guess_n"], max(3, math.ceil(math.log2(p["guess_n"])))
        s.state = {"k": "guess", "n": n, "t": random.randint(1, n), "tries": 0, "max": k}
        return self.say(p, "guess_start", n=n, k=k)

    def _guess_step(self, p: dict, s: Session, key: str) -> str:
        st, g = s.state, p["stats"]["guess"]
        if not re.fullmatch(r"\d+", key):
            return self.say(p, "guess_bad", n=st["n"])
        guess, st["tries"] = int(key), st["tries"] + 1
        if guess == st["t"]:
            s.state, g["w"] = None, g["w"] + 1
            if st["tries"] <= max(2, st["max"] - 2):
                p["guess_n"] = min(100, int(p["guess_n"] * 1.5))
            return self.say(p, "guess_win", t=st["t"], tries=st["tries"])
        if st["tries"] >= st["max"]:
            s.state, g["l"], p["guess_n"] = None, g["l"] + 1, max(10, int(p["guess_n"] * 0.75))
            return self.say(p, "guess_lose", t=st["t"])
        return self.say(p, "guess_up" if guess < st["t"] else "guess_down", left=st["max"] - st["tries"])

    def _quiz_bank(self, p: dict) -> dict[str, dict]:
        lang = p["lang"] or "ru"
        bank = {q["id"]: {"q": q.get(lang) or q.get("ru") or q.get("en"), "a": [norm(str(a)) for a in q["a"]]}
                for q in self.persona.get("QUIZ", QUIZ) if isinstance(q, dict) and "id" in q and (q.get(lang) or q.get("ru") or q.get("en")) and isinstance(q.get("a"), list)}
        for c in p["custom_q"]:
            bank[c["id"]] = {"q": c["q"], "a": c["a"], "shown": c.get("shown")}
        return bank

    def _h_quiz(self, p, s):
        bank, chosen = self._quiz_bank(p), []
        for _ in range(min(3, len(bank))):
            pool = [i for i in bank if i not in chosen]
            chosen.append(random.choices(pool, [p["quiz_w"].get(i, 1.0) for i in pool])[0])
        s.state = {"k": "quiz", "ids": chosen, "i": 0, "score": 0}
        return f"{self.say(p, 'quiz_start')}\n1/{len(chosen)}: {bank[chosen[0]]['q']}"

    def _quiz_step(self, p: dict, s: Session, key: str) -> str:
        st, bank = s.state, self._quiz_bank(p)
        qid = st["ids"][st["i"]]
        item = bank.get(qid, {"q": "?", "a": []})
        ok = any(key == a or a in key.split() or (len(a) > 3 and a in key) for a in item["a"])
        w, qs = p["quiz_w"].get(qid, 1.0), p["stats"]["quiz"]
        if ok:
            st["score"], qs["right"], p["quiz_w"][qid] = st["score"] + 1, qs["right"] + 1, max(0.3, w * 0.7)
            out = self.say(p, "quiz_right")
        else:
            qs["wrong"], p["quiz_w"][qid] = qs["wrong"] + 1, min(6.0, w * 1.6)
            out = self.say(p, "quiz_wrong", a=item.get("shown") or (item["a"][0] if item["a"] else "?"))
        st["i"] += 1
        if st["i"] >= len(st["ids"]):
            s.state = None
            return out + "\n" + self.say(p, "quiz_end", s=st["score"], n=len(st["ids"]))
        return f"{out}\n{st['i'] + 1}/{len(st['ids'])}: {bank.get(st['ids'][st['i']], {'q': '?'})['q']}"

    def _h_stats(self, p, s):
        r, g, q = p["stats"]["rps"], p["stats"]["guess"], p["stats"]["quiz"]
        acc = int(100 * r["hits"] / r["rounds"]) if r["rounds"] else 0
        if (p["lang"] or "ru") == "ru":
            return (f"Личное дело: {p['name']}\nСообщений: {p['seen']} | Терпение: {max(0, int(p['patience']))}% | Уважение: {int(p['respect'])}%\n"
                    f"РПС: {r['w']} побед / {r['l']} поражений / {r['d']} ничьих; мои прогнозы твоих ходов: {acc}% ({r['rounds']} раундов)\n"
                    f"Угадай число: {g['w']} побед / {g['l']} поражений, текущий диапазон 1–{p['guess_n']}\n"
                    f"Викторина: {q['right']} верно / {q['wrong']} неверно\nВыученных фраз: {len(p['taught'])}")
        return (f"File: {p['name']}\nMessages: {p['seen']} | Patience: {max(0, int(p['patience']))}% | Respect: {int(p['respect'])}%\n"
                f"RPS: {r['w']} W / {r['l']} L / {r['d']} D; my prediction accuracy: {acc}% ({r['rounds']} rounds)\n"
                f"Guess: {g['w']} W / {g['l']} L, current range 1–{p['guess_n']}\nQuiz: {q['right']} right / {q['wrong']} wrong\nLearned phrases: {len(p['taught'])}")


if PERSONA_FILE.is_file():
    load_persona()


def main() -> None:
    for s in (sys.stdout, sys.stdin):
        try:
            s.reconfigure(encoding="utf-8")
        except (AttributeError, OSError):
            pass
    brain, uid = JBrain(), "console"
    p = brain.profile(uid)
    if not p["lang"]:
        p["lang"] = "en" if input("Выберите язык / Choose language (ru/en): ").strip().lower().startswith("en") else "ru"
        brain.save()
    print("J:", brain.opening(uid))
    sess, prompt = brain.session(uid), "Ты: " if p["lang"] == "ru" else "You: "
    while not sess.done:
        try:
            line = input(prompt)
        except (EOFError, KeyboardInterrupt):
            print("\nJ:", brain.respond(uid, "bye"))
            break
        if reply := brain.respond(uid, line):
            print("J:", reply)


if __name__ == "__main__":
    main()
