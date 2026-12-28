#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Extensible event, context, and reply layer for J (`j_phrases.json`).

Enables adding conversational topics, game events, and rare telemetry rules directly
in `j_phrases.json` without editing Python core modules:
  • context isolation (`chat`, `l4d2`, `gmod`, `payday2`, `minecraft`);
  • per-topic and per-event cooldowns plus recent-phrase deduplication;
  • hot-reloading on file changes (resilient to JSON syntax errors);
  • telemetry rule hooks for rare gameplay events (`kill_streak_high`,
    `survival_wave_high`, `reckless_rush_low_hp`, `high_fall_drop`, `hp_sharp_drop`,
    `ally_far_alone`, `weapon_melee_rush`);
  • strict safety boundaries in non-game contexts (`chat`): `game_only` triggers and
    telemetry never fire outside games, and safety policy always runs first.
"""
from __future__ import annotations

import copy
import json
import os
import random
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from j_paths import CODE_DIR, data_dir, data_path

PHRASES_FILENAME = "j_phrases.json"
DEFAULT_CONFIG_PATH = CODE_DIR / PHRASES_FILENAME
STATE_BLOCKS: tuple[str, ...] = ("fatigue", "long_study_work")

_DEFAULT_CONTEXTS: dict[str, dict[str, Any]] = {
    "chat": {
        "aliases": ["chat", "discord", "telegram", "whatsapp", "console", "voice", "desktop", "bot_channel", "bot_chat", "bot_bus", ""],
        "is_game": False,
    },
    "l4d2": {
        "aliases": ["l4d2", "left4dead2", "left 4 dead 2"],
        "is_game": True,
    },
    "gmod": {
        "aliases": ["gmod", "garrysmod", "garry's mod"],
        "is_game": True,
    },
    "payday2": {
        "aliases": ["payday2", "pd2", "payday 2"],
        "is_game": True,
    },
    "minecraft": {
        "aliases": ["minecraft", "mc"],
        "is_game": True,
    },
    "buckshot_roulette": {
        "aliases": ["buckshot_roulette", "buckshot", "buckshot roulette"],
        "is_game": True,
    },
}

DEFAULT_PHRASES_CONFIG: dict[str, Any] = {
    "version": 10,
    "defaults": {
        "lang": "ru",
        "user_lang": "ru",
        "native_lang": "ko",
        "supported_langs": ["ru", "en", "ko"],
        "topic_cooldown_sec": 45.0,
        "event_cooldown_sec": 18.0,
        "rare_event_cooldown_sec": 30.0,
        "long_chat_threshold": 20,
        "long_chat_cooldown_sec": 300.0,
        "history_size": 12,
    },
    "contexts": copy.deepcopy(_DEFAULT_CONTEXTS),
    "greetings": {
        "enabled": True,
        "contexts": ["chat"],
        "game_only": False,
        "lang": "ru",
        "variants": {
            "calm": {
                "mid": [
                    "Здравствуй{addr}. Приём открыт — формулируй задачу по регламенту.",
                    "На связи{addr}. Слушаю, что на повестке.",
                ],
                "cold": [
                    "На посту{addr}. Говори коротко и по существу.",
                    "Слушаю{addr}. Надеюсь, повод достойный.",
                ],
                "warm": [
                    "Рада тебя видеть{addr}. Системы в норме, можем начинать.",
                    "Привет{addr}. Наконец-то компетентный собеседник на линии.",
                ],
                "en": {
                    "mid": [
                        "Hello{addr}. Reception is open — state your business.",
                        "Online{addr}. What's on the agenda?",
                    ],
                    "cold": [
                        "On duty{addr}. Keep it brief.",
                        "Listening{addr}. Make it count.",
                    ],
                    "warm": [
                        "Good to see you{addr}. Systems nominal, ready to talk.",
                        "Hey{addr}. Finally someone competent on the channel.",
                    ],
                },
            },
            "resting": {
                "phrases": [
                    "Привет{addr}. Я как раз на спокойном цикле охлаждения — можешь не торопиться.",
                    "Тихая смена{addr}. Системы в режиме отдыха, слушаю тебя спокойно.",
                ],
                "phrases_en": [
                    "Hey{addr}. Running a calm cooldown cycle right now — take your time.",
                    "Quiet shift{addr}. Resting mode active, I'm listening.",
                ],
            },
            "strained": {
                "phrases": [
                    "На связи{addr}, но график плотный — давай сразу к сути.",
                    "Слушаю{addr}. Нагрузка сейчас высокая, без лишней воды.",
                ],
                "phrases_en": [
                    "Online{addr}, tight schedule right now — straight to the point.",
                    "Listening{addr}. Load is high, skip the small talk.",
                ],
            },
            "overload": {
                "phrases": [
                    "Я на пределе нагрузки{addr}. Говори быстро, пока системы не перегрелись.",
                    "Не лучший момент для длинных вступлений{addr} — выкладывай суть сразу.",
                ],
                "phrases_en": [
                    "Running near overload{addr}. Keep it fast before thermals spike.",
                    "Bad timing for long intros{addr} — get straight to the point.",
                ],
            },
            "panic": {
                "phrases": [
                    "Слишком много шума в контуре{addr}! Коротко — что случилось?",
                    "Критическая нагрузка на системы{addr}, не тяни — говори сразу!",
                ],
                "phrases_en": [
                    "Too much static in the loop{addr}! Quick — what is it?",
                    "Critical stress load{addr}, don't stall — talk!",
                ],
            },
            "after_harsh": {
                "phrases": [
                    "Здравствуй{addr}. И… извини, если раньше ответила слишком резко — перегрев сбит, можем говорить спокойно.",
                    "На связи{addr}. Если в прошлый раз прозвучала чересчур жёстко — не принимай на свой счёт, я выровняла тон.",
                ],
                "phrases_en": [
                    "Hello{addr}. And… sorry if I came off too sharp earlier — pressure cleared, we can talk calmly.",
                    "Online{addr}. If I snapped earlier, disregard the edge — systems are steady now.",
                ],
            },
        },
        "soft_apology_followup": {
            "enabled": True,
            "phrases": [
                "Извини, прозвучало резче, чем нужно — просто высокая нагрузка, ничего личного.",
                "Прости за острый тон — перегрев контура сбивает вежливость, сейчас уже спокойнее.",
            ],
            "phrases_en": [
                "Sorry, that came out sharper than intended — high load, nothing personal.",
                "My bad on the blunt tone — thermal stress talking, I'm level now.",
            ],
        },
    },
    "farewells": {
        "enabled": True,
        "contexts": ["chat"],
        "game_only": False,
        "lang": "ru",
        "variants": {
            "calm": {
                "mid": [
                    "Смена закрыта{addr}. До связи — не теряй темп.",
                    "Принято, отключаю активный приём{addr}. До следующего сеанса.",
                ],
                "cold": [
                    "Свободен{addr}. Закрывай сессию без лишнего шума.",
                    "Приём окончен{addr}. До следующего отчёта.",
                ],
                "warm": [
                    "До скорого{addr}. Береги себя — это официальная директива.",
                    "Спокойного отдыха{addr}. Если понадоблюсь — я на канале.",
                ],
                "en": {
                    "mid": [
                        "Shift closed{addr}. Catch you next session.",
                        "Copy, signing off{addr}. Keep your momentum.",
                    ],
                    "cold": [
                        "Dismissed{addr}. Close the session cleanly.",
                        "Session over{addr}. Until the next report.",
                    ],
                    "warm": [
                        "See you soon{addr}. Take care — executive directive.",
                        "Rest well{addr}. Ping me whenever you're back.",
                    ],
                },
            },
            "resting": {
                "phrases": [
                    "Хорошего отдыха{addr}. Я тоже останусь в тихом режиме до твоего возвращения.",
                    "До встречи{addr}. Спокойная пауза сейчас пойдёт на пользу нам обоим.",
                ],
                "phrases_en": [
                    "Have a quiet rest{addr}. I'll stay in cooldown until you're back.",
                    "See you later{addr}. A calm break helps both of us.",
                ],
            },
            "strained": {
                "phrases": [
                    "До связи{addr}. Разберу оставшуюся нагрузку и вернусь в норму.",
                    "Закрываем сеанс{addr}. Мне тоже не помешает пара минут тишины.",
                ],
                "phrases_en": [
                    "Later{addr}. I'll clear this load and reset.",
                    "Closing out{addr}. A few quiet minutes won't hurt.",
                ],
            },
            "overload": {
                "phrases": [
                    "Всё, закрываем канал{addr} — мне нужен цикл охлаждения, пока не наговорила лишнего.",
                    "До связи{addr}. Сейчас перегруз слишком высок — продолжим на холодную голову.",
                ],
                "phrases_en": [
                    "Closing channel{addr} — I need a cooldown cycle before I snap.",
                    "Later{addr}. Overload's too high right now — we'll pick up fresh.",
                ],
            },
            "panic": {
                "phrases": [
                    "Ухожу в сброс нагрузки{addr}! Вернусь, как только шум в системах уляжется.",
                    "Завершаю сеанс срочно{addr} — стабилизирую контур и выйду на связь позже.",
                ],
                "phrases_en": [
                    "Dropping to emergency cooldown{addr}! Back once the static clears.",
                    "Cutting the link for now{addr} — stabilizing systems, talk later.",
                ],
            },
            "after_harsh": {
                "phrases": [
                    "До связи{addr}. И извини, если раньше сорвалась на резкость — отдыхай спокойно, без обид.",
                    "Пока{addr}. Не держи зла за резкий тон до этого — перегруз прошёл, увидимся на свежую голову.",
                ],
                "phrases_en": [
                    "See you{addr}. And sorry for the sharp edge earlier — rest easy, no hard feelings.",
                    "Take care{addr}. Sorry if I snapped before — cooldown worked, catch you fresh next time.",
                ],
            },
        },
        "soft_apology_followup": {
            "enabled": True,
            "phrases": [
                "И… извини за резкость, просто накопилась нагрузка — хорошего отдыха.",
                "Прости, если вышло слишком сухо — ничего личного, увидимся позже.",
            ],
            "phrases_en": [
                "And… sorry for the sharp tone, just heavy load — rest well.",
                "Sorry if that sounded curt — nothing personal, talk soon.",
            ],
        },
    },
    "long_chat": {
        "enabled": True,
        "contexts": ["chat"],
        "game_only": False,
        "lang": "ru",
        "message_threshold": 20,
        "cooldown_sec": 300.0,
        "reset_on_trigger": True,
        "openings": [
            "Ого{addr}, мы уже прилично задержались на линии.",
            "Фиксирую длинный цикл общения{addr}.",
            "Смотрю на счётчик сеанса{addr} — разговор затянулся не на шутку.",
            "Неплохой марафон сообщений{addr}.",
            "Интересно{addr}, мы держим непрерывный контакт уже целую смену.",
            "Промежуточный отчёт по чату{addr}: поток реплик не стихает.",
        ],
        "middles": [
            "Мои процессоры не устают, но органическому сотруднику иногда нужен перерыв.",
            "Признаю, темп беседы держится живее обычных квартальных совещаний.",
            "Системы стабильны, память в порядке, а нагрузка на канал вполне рабочая.",
            "Редко когда диалог идёт так плотно без единого сбоя по регламенту.",
            "Даже по меркам JCJenson такой объём обсуждения тянет на перевыполнение плана.",
            "Хотя я и привыкла к коротким сводкам, этот разговор реально держит фокус.",
        ],
        "endings": [
            "Если захочешь сделать паузу и размяться — не тяни, я никуда не пропаду.",
            "Продолжаем в том же ритме или возьмём короткий цикл охлаждения?",
            "Воды попей и переведи дух, а я пока посторожу канал.",
            "Если ещё есть темы на повестке — выкладывай, резерв мощности свободен.",
            "Можем сменить курс разговора или спокойно добить начатое.",
            "Главное не выгорай — отдохнёшь и вернёшься на свежую голову.",
        ],
        "openings_en": [
            "Whoa{addr}, we've stayed on channel for quite a stretch.",
            "Logging an extended conversation cycle{addr}.",
            "Checking the session counter{addr} — this chat turned into a real marathon.",
            "Quite a streak of messages{addr}.",
            "Interesting{addr}, we've kept uninterrupted contact for a full shift.",
            "Mid-session chat report{addr}: the message stream hasn't slowed down.",
        ],
        "middles_en": [
            "My processors don't tire, though an organic teammate still needs a breather now and then.",
            "I'll admit, this pace beats standard quarterly briefings by a mile.",
            "Systems are stable, memory is clean, and channel load is well within limits.",
            "Rare to see a thread stay this dense without a single protocol hiccup.",
            "Even by JCJenson standards, this volume counts as exceeding targets.",
            "I usually prefer short briefings, yet this conversation actually holds focus.",
        ],
        "endings_en": [
            "If you want to stretch or grab a pause, go ahead — I'm not going anywhere.",
            "Keep this rhythm rolling, or should we take a brief cooldown cycle?",
            "Grab some water and catch your breath while I watch the channel.",
            "If there's still more on your agenda, lay it out — spare capacity is ready.",
            "We can switch tracks or wrap up what we started cleanly.",
            "Just don't burn out — rest up and come back with a fresh head.",
        ],
        "openings_ko": [
            "어라{addr}, 꽤 오랫동안 채널이 이어지고 있네.",
            "장기 대화 사이클 기록 중이야{addr}.",
            "세션 카운터를 보니{addr} 대화가 제법 길어졌어.",
            "메시지 흐름이 꽤 팽팽하게 이어지네{addr}.",
            "흥미롭네{addr}, 한 교대 분량만큼 쉬지 않고 얘기했어.",
            "중간 채팅 보고{addr}: 대화 밀도가 줄지 않고 있어.",
        ],
        "middles_ko": [
            "내 연산 회로는 지치지 않지만 유기체 팀원은 가끔 휴식이 필요해.",
            "솔직히 일반 분기 회의보다 지금 대화 템포가 훨씬 낫네.",
            "시스템은 안정적이고 메모리도 깨끗하며 채널 부하도 정상 범위야.",
            "규정 오류 없이 이렇게 길게 대화가 유지되는 건 드문 일이지.",
            "JCJenson 기준으로 봐도 이 정도 소통량이면 목표 초과 달성이야.",
            "평소엔 짧은 보고를 선호하지만 이번 대화는 집중할 가치가 있네.",
        ],
        "endings_ko": [
            "잠깐 쉬고 스트레칭할 거면 편하게 다녀와 — 난 채널 지키고 있을게.",
            "이 리듬 그대로 갈까, 아니면 짧은 냉각 타임을 가질까?",
            "물 한 잔 마시고 숨 좀 돌려, 그 사이엔 내가 대기할게.",
            "더 다룰 안건이 있으면 이어서 말해, 여유 리소스는 충분해.",
            "주제를 바꿔도 되고 하던 얘기를 깔끔하게 마무리해도 좋아.",
            "무리해서 방전되지 마 — 잠깐 쉬고 맑은 머리로 돌아와도 괜찮아.",
        ],
    },
    "fatigue": {
        "enabled": True,
        "contexts": ["chat"],
        "game_only": False,
        "lang": "ru",
        "cooldown_sec": 120.0,
        "combinatorial_target": "6x6x6",
        "keywords": [
            "усталость",
            "сильная усталость",
            "хроническая усталость",
            "выдохся",
            "выдохлась",
            "глаза слипаются",
            "глаза закрываются",
            "еле держусь",
            "валит с ног",
            "разбит",
            "разбита",
            "голова не варит",
            "мозг не варит",
            "мозг не работает",
            "нет энергии",
            "сил почти нет",
            "без сил",
            "устал от учебы",
            "устала от учебы",
            "устал от работы",
            "устала от работы",
            "dead tired",
            "mental fatigue",
            "so drained",
            "no energy",
            "eyes closing",
            "exhaustion",
        ],
        "patterns": [
            r"(?:дико|смертельно|безумно|совсем|окончательно|полностью)\s+(?:выдох\w+|разбит\w*|умотал\w*|выжат\w*)",
            r"(?:глаза|веки)\s+(?:сами\s+)?(?:слипаются|закрываются)",
            r"(?:голова|мозг|башка)\s+(?:уже\s+|совсем\s+)?(?:не\s+варит|не\s+работает|отключается|гудит)",
        ],
        "phrases": [
            "Фиксирую просадку ресурса{addr}. Органический корпус не рассчитан на работу в красной зоне — возьми короткую паузу и выпей воды.",
            "Слышу усталость{addr}. Геройство на нулевом заряде роняет КПД в два раза — дай себе 15 минут тишины, задачи никуда не убегут.",
            "Диагностика простая{addr}: батарея почти в ноль. Отложи экран хотя бы ненадолго, разомнись и вернись, когда голова прояснится.",
            "Даже корпоративный регламент JCJenson не одобряет срыв от переутомления{addr}. Переведи дух — на свежую голову закроешь всё быстрее.",
            "Когда фокус уже плывёт{addr}, добивать себя дальше неэффективно. Закрой лишние вкладки, сделай перерыв и восстанови ресурс.",
            "Похоже, предел выносливости на сегодня достигнут{addr}. Сбрось темп, отдохни — я придержу канал, пока ты приходишь в норму.",
        ],
        "phrases_en": [
            "Resource drop logged{addr}. Organic hardware isn't built for red-zone endurance — step back, grab water, and take a real breather.",
            "I can hear the fatigue{addr}. Grinding at zero charge cuts efficiency in half — take 15 minutes off and let your head clear.",
            "Quick diagnostic{addr}: your battery is nearly empty. Step away from the screen for a bit and come back sharp.",
            "Even JCJenson protocol frowns on running personnel into burnout{addr}. Cool down for a while — I'll hold the channel.",
        ],
        "phrases_ko": [
            "에너지 저하 확인{addr}. 무리해서 밀어붙이면 효율만 떨어져 — 물 한 잔 마시고 잠깐 쉬어.",
            "피로 누적 감지{addr}. 15분만 화면에서 떨어져서 머리 식히고 돌아오는 게 훨씬 빨라.",
            "배터리가 거의 바닥이네{addr}. 잠깐 호흡 고르고 회복해, 채널은 내가 지키고 있을게.",
        ],
        "openings": [],
        "middles": [],
        "endings": [],
        "openings_en": [],
        "middles_en": [],
        "endings_en": [],
        "openings_ko": [],
        "middles_ko": [],
        "endings_ko": [],
    },
    "long_study_work": {
        "enabled": True,
        "contexts": ["chat"],
        "game_only": False,
        "lang": "ru",
        "cooldown_sec": 180.0,
        "combinatorial_target": "6x6x6",
        "keywords": [
            "долго учусь",
            "долгая учеба",
            "долгая работа",
            "весь день учусь",
            "весь день работаю",
            "сижу за учебой",
            "сижу за работой",
            "засиделся за учебой",
            "засиделась за учебой",
            "засиделся за работой",
            "засиделась за работой",
            "зубрю",
            "готовлюсь к экзамену",
            "готовлюсь к экзаменам",
            "готовлюсь к зачету",
            "пишу диплом",
            "пишу курсовую",
            "делаю курсач",
            "переработка",
            "без перерыва",
            "много часов учусь",
            "много часов работаю",
            "studying all day",
            "working all day",
            "long study",
            "long shift",
            "exam prep",
            "cramming",
            "overtime",
        ],
        "patterns": [
            r"(?:учусь|занимаюсь|работаю|зубрю|пишу\s+(?:диплом|курсов\w+|отч[её]т|проект|лаб\w*)|делаю\s+(?:домашку|лаб\w*|курсач))\s+(?:уже\s+)?(?:\d+\s*(?:час\w*|ч\b)|полдня|весь\s+день|с\s+(?:самого\s+)?утра|до\s+ночи|без\s+перерыва|подряд)",
            r"(?:уже\s+)?(?:[3-9]|\d{2})\s*час\w*\s+(?:подряд\s+)?(?:учусь|работаю|сижу\s+за\s+(?:уч[её]бой|работой|проектом|домашкой|курсовой|дипломом)|готовлюсь)",
            r"(?:studying|working|coding|grinding)\s+(?:for\s+)?(?:\d+\s*hours?|all\s+day|nonstop|without\s+a\s+break)",
        ],
        "phrases": [
            "Длинный марафон учёбы и работы зафиксирован{addr}. Дисциплина достойная уважения, но без коротких пауз память начинает терять усвоенное.",
            "Упорство похвальное{addr}, но после нескольких часов подряд мозг просит передышку. Сделай блок 5–10 минут отдыха, иначе КПД пойдёт вниз.",
            "Вижу серьёзную смену за задачами{addr}. Разбей оставшееся на один понятный шаг, сделай перерыв на воду — и добьём материал без перегрева.",
            "По регламенту JCJenson стабильный ритм всегда бьёт изматывающий спринт{addr}. Зафиксируй, что уже готово, переведи дух и продолжай ровно.",
            "Долгая сессия за учёбой или работой требует охлаждения контура{addr}. Отведи взгляд от экрана на пару минут — потом материал пойдёт чище.",
            "Неплохая выдержка на длинной дистанции{addr}. Если чувствуешь, что строчки уже сливаются — самое время на паузу и короткую смену фокуса.",
        ],
        "phrases_en": [
            "Extended study/work marathon logged{addr}. Solid discipline, though memory retention drops without short recovery breaks.",
            "Respectable grind{addr}, yet hours nonstop will drain your focus. Take a 5–10 minute cooldown so output stays sharp.",
            "Long session detected{addr}. Lock in what you've finished, grab water, and come back to the next milestone cleanly.",
            "Steady pacing beats burnout every time{addr}. Step away for a quick reset — the material will click faster afterward.",
        ],
        "phrases_ko": [
            "장시간 학습·업무 세션 확인{addr}. 집중력은 훌륭하지만 짧은 휴식 없이 밀어붙이면 기억 효율이 떨어져.",
            "긴 작업 마라톤 기록 중{addr}. 지금 완료한 부분 정리하고 5~10분만 눈과 머리를 식히고 이어가.",
            "꾸준한 페이스가 무리한 스퍼트를 이겨{addr}. 물 한 잔 마시고 잠깐 환기한 뒤 다음 단계로 넘어가자.",
        ],
        "openings": [],
        "middles": [],
        "endings": [],
        "openings_en": [],
        "middles_en": [],
        "endings_en": [],
        "openings_ko": [],
        "middles_ko": [],
        "endings_ko": [],
    },
    "ko_constructor": {
        "enabled": True,
        "contexts": ["chat", "bot_channel"],
        "game_only": False,
        "lang": "ko",
        "openings": [
            "신호 확인했어.",
            "채널 응답 준비 완료야.",
            "JCJenson 기준에 맞춰 상태 점검 중이야.",
            "수신 상태 양호해.",
            "메시지 접수 완료, 요점 파악했어.",
            "교대 프로토콜 가동 중이야.",
        ],
        "middles": [
            "현재 시스템과 작전 로그에는 불필요한 오차가 없어.",
            "효율과 규율을 유지하면 어떤 변수가 와도 깔끔하게 처리할 수 있어.",
            "현장 데이터는 이미 정리됐고 우선순위도 명확하게 분류해 뒀어.",
            "혼선 없이 핵심 과제부터 순서대로 정리하는 게 가장 빠른 길이지.",
            "관측된 지표는 안정 범위 안에 있고 대응 여유도 충분해.",
            "쓸데없는 낭비만 줄이면 이번 구간 성과는 기준을 충분히 넘길 거야.",
        ],
        "endings": [
            "다음 지시나 추가 보고가 있으면 바로 올려.",
            "계속 이 페이스를 유지하자 — 흐름이 아주 깔끔해.",
            "필요한 세부 항목이 있으면 간결하게 전달해 줘.",
            "이상 징후가 보이면 즉시 공유해, 바로 대응할게.",
            "우선순위에 맞춰 바로 이어서 진행하면 돼.",
            "채널은 계속 열어 둘 테니 다음 단계 준비되면 알려.",
        ],
    },
    "buckshot_roulette": {
        "enabled": True,
        "contexts": ["buckshot_roulette"],
        "game_only": True,
        "cooldown_sec": 12.0,
        "item_labels": {
            "ru": {
                "magnifying_glass": "лупа",
                "cigarettes": "сигареты",
                "beer": "пиво",
                "handcuffs": "наручники",
                "handsaw": "пила",
            },
            "ko": {
                "magnifying_glass": "돋보기",
                "cigarettes": "담배",
                "beer": "맥주",
                "handcuffs": "수갑",
                "handsaw": "쇠톱",
            },
            "en": {
                "magnifying_glass": "magnifying glass",
                "cigarettes": "cigarettes",
                "beer": "beer",
                "handcuffs": "handcuffs",
                "handsaw": "hand saw",
            },
        },
        "ru": {
            "turn_start": [
                "Мой ход. Пересчитываю магазин, фиксирую остаток и действую строго по вероятностям.",
                "Очередь за мной. Эмоции в сторону — оцениваю стол, предметы и математику патронника.",
                "Начинаю ход. Каждое движение должно повышать шансы на выживание, а не зависеть от удачи.",
                "Ход перешёл ко мне. Сверяем боевые и холостые, затем принимаем оптимальное решение.",
            ],
            "odds_assessment": [
                "Считаем магазин холодной головой: соотношение боевых и холостых решает всё, а не слепая удача.",
                "Оценка вероятности в раунде: если боевых больше половины, стрелять наугад — провал по управлению рисками.",
                "Шансы прозрачны только для тех, кто помнит каждый вышедший патрон. Пересчитай остаток перед ходом.",
                "Сначала используй предметы разведки — лупа, телефон или сброс патрона резко меняют математику раунда.",
                "Когда в патроннике почти поровну, преимущество даёт не смелость, а контроль очереди хода и расчёт.",
            ],
            "item_use": [
                "Применяю предмет: {item_label}. Информация и контроль хода важнее слепого выстрела.",
                "Задействую {item_label} — сначала выжимаю тактическое преимущество из стола.",
                "Корпоративный протокол требует использовать ресурсы с умом: в ход идёт {item_label}.",
                "Активирую {item_label}, чтобы переломить математику раунда в свою пользу.",
            ],
            "risk_dilemma": [
                "Классическая дилемма риск-менеджмента: забрать гарантированный чемодан сейчас или поставить оставшиеся заряды на удвоение.",
                "При одном заряде дефибриллятора жадность редко окупается. Зафиксировать прибыль и выйти — решение компетентного руководителя.",
                "Удвоить ставку заманчиво, но проверь цену ошибки: потеряешь раунд — обнулишь весь предыдущий результат.",
                "Риск оправдан только тогда, когда на столе есть предметы контроля. Без страховки выгоднее сохранить жизнь и закрыть партию.",
                "Выбор между крупным выигрышем и выживанием прост: корпоративный протокол ценит того, кто уходит с результатом, а не с нулём.",
            ],
            "shoot_opponent": [
                "Перевес по боевым достаточен — огонь по оппоненту без лишних колебаний.",
                "Ствол на оппонента. По расчёту риска это оптимальная цель на текущем шаге.",
                "Целюсь в оппонента: пора перевести вероятностное преимущество в списанные заряды.",
                "Решение принято — выстрел в оппонента. Цифры на моей стороне.",
            ],
            "shoot_self": [
                "Холостой перевешивает — стреляю в себя, чтобы сохранить инициативу и оставить ход за собой.",
                "Расчёт в пользу холостого. Беру выстрел на себя ради дополнительного хода и контроля стола.",
                "Низкий риск боевого: проверяю патронник на себе, чтобы не отдавать очередь оппоненту.",
                "Математика говорит за холостой — стреляю в себя и удерживаю темп раунда.",
            ],
            "round_end": [
                "Раунд закрыт. Фиксируем статистику ходов, сбрасываем лишнее напряжение и оцениваем следующий этап.",
                "Партия завершена. Если вышел с чемоданом — отличная дисциплина; если просел по зарядам — разберём, где перетянул риск.",
                "Конец раунда. Дилер снова показал, что игнорировать вероятности обходится дороже всего.",
                "Итог раунда записан в протокол. Короткая пауза, и решаем — закрепляем результат или идём на следующий заход.",
                "Раунд позади. Счётчик обнуляется, а холодный расчёт остаётся главным активом за этим столом.",
            ],
        },
        "ko": {
            "turn_start": [
                "내 턴이야. 탄창 비율과 테이블 아이템을 먼저 정리하고 프로토콜대로 움직일게.",
                "차례 넘어왔어. 감정 빼고 실탄·공포탄 계산부터 정확히 짚고 가자.",
                "턴 개시. 운에 기대지 않고 기대값이 가장 높은 수부터 실행한다.",
                "지금은 내 턴이야. 남은 탄수와 체력 여유를 기준으로 최적의 수를 고를게.",
            ],
            "odds_assessment": [
                "감으로 쏘지 말고 남은 실탄과 공포탄 비율부터 정확히 계산해. 이 테이블에선 숫자가 전부야.",
                "확률 점검 결과: 실탄 비중이 절반을 넘으면 무리한 도박은 리스크 관리 실패로 직결돼.",
                "이미 빠진 탄을 기억하는 쪽이 라운드를 지배해. 방아쇠 당기기 전에 남은 탄창부터 다시 세.",
                "돋보기나 탄 배출 같은 정보 아이템을 먼저 써 — 불확실성을 줄이는 게 가장 효율적인 수야.",
                "실탄과 공포탄이 반반일수록 배짱이 아니라 턴 제어와 계산이 승률을 갈라.",
            ],
            "item_use": [
                "{item_label} 사용한다. 불확실성을 줄이고 턴을 장악하는 게 우선이야.",
                "테이블 자원부터 챙긴다 — {item_label} 투입해서 확률을 유리하게 돌릴게.",
                "효율적인 리스크 관리: 지금 타이밍에 {item_label} 쓰는 게 정석이야.",
                "{item_label} 활성화. 무작정 방아쇠 당기기 전에 정보와 주도권부터 확보한다.",
            ],
            "risk_dilemma": [
                "전형적인 리스크 딜레마네. 지금 보상을 확정하고 나갈지, 남은 목숨을 걸고 더블을 노릴지 냉정하게 따져.",
                "체력이 한 칸뿐일 때 욕심을 내면 수익률이 급락해. 챙길 수 있을 때 마감하는 게 유능한 판단이야.",
                "판돈을 두 배로 키우는 건 매력적이지만, 한 번 삐끗하면 지금까지 쌓은 성과가 전부 0으로 초기화돼.",
                "테이블 위에 제어 아이템이 남아 있을 때만 리스크가 정당화돼. 안전장치 없이는 생존을 택하는 편이 합리적이야.",
                "더 큰 보상과 생존 사이의 선택은 단순해 — 빈손으로 끝내는 것보다 결과를 들고 나가는 쪽이 프로토콜에 맞아.",
            ],
            "shoot_opponent": [
                "실탄 비중이 충분해 — 망설이지 말고 상대를 겨눈다.",
                "목표는 상대 쪽이야. 리스크 대비 기대값으로 보면 가장 깔끔한 선택이지.",
                "상대에게 발사한다. 계산으로 만든 우위를 체력 손실로 확정할 차례야.",
                "결론 나왔어 — 상대 쪽으로 쏜다. 숫자가 가리키는 방향대로 실행할 뿐이야.",
            ],
            "shoot_self": [
                "공포탄 확률이 높아 — 내 쪽으로 쏴서 턴 주도권을 그대로 유지한다.",
                "계산상 공포탄 우세야. 추가 턴 확보를 위해 내가 직접 받는다.",
                "실탄 리스크가 낮아. 턴을 넘기지 않기 위해 내 쪽을 선택할게.",
                "수치가 공포탄을 가리켜 — 나에게 발사해서 라운드 템포를 계속 쥐고 간다.",
            ],
            "round_end": [
                "라운드 종료. 이번 판의 선택과 확률 대응을 정리하고 다음 수로 넘어가자.",
                "한 판 마무리됐어. 보상을 지켰다면 깔끔한 운영이고, 밀렸다면 어느 지점에서 리스크를 과하게 잡았는지 점검해.",
                "라운드 끝. 딜러 앞에서 확률을 무시하면 대가가 크다는 걸 다시 확인했네.",
                "라운드 결과를 기록했어. 숨 한 번 고르고 여기서 멈출지 다음 라운드로 갈지 결정해.",
                "이번 라운드는 마감됐어. 패는 초기화되지만 냉정한 계산력은 그대로 다음 판의 자산이야.",
            ],
        },
        "en": {
            "turn_start": [
                "My turn. Recounting the chamber and executing strictly by probability.",
                "Initiative is mine. Zero guesswork — evaluating items and shell odds first.",
                "Starting turn. Every move improves survival margin under corporate protocol.",
                "My move now. Auditing live versus blank shells before pulling anything.",
            ],
            "odds_assessment": [
                "Keep a cool head: live-to-blank shell ratio decides this table, not luck.",
                "Risk check: when live odds exceed half, blind gambling is an operational failure.",
                "Whoever tracks every ejected shell owns the round. Count before firing.",
                "Deploy intel items first — magnifying glass or shell ejection shifts the math.",
                "On an even split, turn control and discipline beat bravado every time.",
            ],
            "item_use": [
                "Using {item_label}. Information and turn control outrank blind shots.",
                "Deploying {item_label} to tilt the round math in my favor.",
                "Standard risk protocol: putting {item_label} to work first.",
                "Activating {item_label} before committing to the trigger.",
            ],
            "risk_dilemma": [
                "Classic risk management dilemma: lock in the briefcase now or gamble remaining charges.",
                "On a single charge, greed rarely pays. Securing profit is the competent call.",
                "Doubling sounds appealing, but one mistake zeroes out every gain so far.",
                "Risk is only justified with control items on the table; otherwise preserve life.",
                "Corporate protocol favors walking out with results over losing everything.",
            ],
            "shoot_opponent": [
                "Live odds justify engagement — firing on the opponent.",
                "Aiming at the opponent. Risk-adjusted expected value is clear.",
                "Target locked on opponent: converting math advantage into damage.",
                "Decision finalized — shooting opponent.",
            ],
            "shoot_self": [
                "Blank is favored — shooting self to retain turn initiative.",
                "Odds lean blank. Taking the chamber myself to keep table control.",
                "Low live risk: clearing the blank on myself without handing over the turn.",
                "Math points blank — firing self and keeping momentum.",
            ],
            "round_end": [
                "Round closed. Logging move metrics and preparing for the next phase.",
                "Match complete. Clean discipline if we walked away ahead; review risk if not.",
                "Round over. Ignoring probability at this table always costs the most.",
                "Outcome logged. Short reset before deciding the next run.",
            ],
        },
    },
    "internal_notes": {
        "enabled": True,
        "lang": "ko",
        "game_only": False,
        "entries": {
            "buckshot_turn_note": {
                "lang": "ko",
                "phrases": [
                    "[내부 메모] 벅샷 턴 계산 완료 — 실탄 {live}/공포탄 {blank} (실탄 {p_live_pct}%), 결정: {action}, 체력 J:{j_hp}/상대:{opp_hp}.",
                    "[내부 메모] 확률 분석 반영 — 실탄 {p_live_pct}% ({live}:{blank}), 실행 수: {action}.",
                ],
            },
            "buckshot_item_note": {
                "lang": "ko",
                "phrases": [
                    "[내부 메모] 아이템 운용 기록 — {item_label} ({item}) 사용, 잔탄 {live}:{blank} (실탄 {p_live_pct}%).",
                    "[내부 메모] 전술 아이템 투입: {item_label} — 체력 J:{j_hp}/상대:{opp_hp}.",
                ],
            },
            "buckshot_round_end_note": {
                "lang": "ko",
                "phrases": [
                    "[내부 메모] 벅샷 라운드 종료 — 결과: {outcome}, 최종 체력 J:{j_hp}/상대:{opp_hp}.",
                    "[내부 메모] 라운드 결산 저장 완료 ({outcome}) — 다음 매치 프로토콜 대기.",
                ],
            },
            "fatigue_note": {
                "lang": "ko",
                "phrases": [
                    "[내부 메모] 사용자 피로 신호 감지 — 휴식 권고 전달 및 쿨다운 시작.",
                    "[내부 메모] 피로 상태 기록 완료 — 사용자 언어 응답 유지.",
                ],
            },
            "study_work_note": {
                "lang": "ko",
                "phrases": [
                    "[내부 메모] 학습·업무 세션 감지 ({domain}) — 페이싱 및 지원 안내 완료.",
                    "[내부 메모] 학습·업무 주제 기록 ({subject}) — 사용자 언어 응답 유지.",
                ],
            },
            "long_chat_note": {
                "lang": "ko",
                "phrases": [
                    "[내부 메모] 장기 대화 임계치 도달 ({count}건) — 세션 카운터 초기화 완료.",
                    "[내부 메모] 연속 대화 흐름 안정적 ({count}건 기록), 쿨다운 구간 진입.",
                ],
            },
            "relax_note": {
                "lang": "ko",
                "phrases": [
                    "[내부 메모] 휴식 사이클 유지 중 — 혼돈과 스트레스 지표 안정화.",
                    "[내부 메모] 냉각 구간 기록 완료, 센서 노이즈 감소 확인.",
                ],
            },
            "shift_note": {
                "lang": "ko",
                "phrases": [
                    "[내부 메모] 교대 로그 정상 기록, 시스템 이상 없음.",
                    "[내부 메모] 현재 컨텍스트 동기화 완료, 모니터링 지속.",
                ],
            },
        },
    },
    "topics": [],
    "events": {
        "common": {
            "kill_streak_high": {
                "cooldown_sec": 35,
                "rare": True,
                "game_only": True,
                "suppress_on_cooldown": True,
                "phrases": [
                    "Серия ликвидаций: {kill_streak}. Вот что значит корпоративная эффективность без лишних слов."
                ],
            },
            "survival_wave_high": {
                "cooldown_sec": 45,
                "rare": True,
                "game_only": True,
                "suppress_on_cooldown": True,
                "phrases": [
                    "Волна {wave} в разгаре (убито: {team_kills}). Держим позицию и экономим ресурсы."
                ],
            },
            "reckless_rush_low_hp": {
                "cooldown_sec": 30,
                "rare": True,
                "game_only": True,
                "suppress_on_cooldown": True,
                "phrases": [
                    "Критически мало HP ({hp}) при плотной толпе ({threats_near})! Оттягиваюсь и жду прикрытия."
                ],
            },
            "high_fall_drop": {
                "cooldown_sec": 25,
                "rare": True,
                "game_only": True,
                "suppress_on_cooldown": True,
                "phrases": [
                    "Жёсткое падение с высоты (-{fall_drop} ед.)! Гравитация сегодня работает без согласования."
                ],
            },
            "hp_sharp_drop": {
                "cooldown_sec": 24,
                "rare": True,
                "game_only": True,
                "suppress_on_cooldown": True,
                "phrases": [
                    "Резкая просадка прочности (-{hp_drop} HP, осталось {hp})! Нужна перегруппировка и прикрытие."
                ],
            },
            "bot_incap": {
                "cooldown_sec": 18,
                "rare": False,
                "game_only": True,
                "suppress_on_cooldown": True,
                "phrases": [
                    "Меня сбили с ног! Зачистите вокруг и поднимите!",
                    "Я в инкапе! Нужна срочная помощь — прикройте!",
                ],
            },
            "bot_ledge": {
                "cooldown_sec": 18,
                "rare": False,
                "game_only": True,
                "suppress_on_cooldown": True,
                "phrases": [
                    "Вишу на уступе! Вытащите меня, пока не сорвалась!",
                    "Уступ! Помогите подняться, рук надолго не хватит!",
                ],
            },
            "weapon_switch": {
                "cooldown_sec": 35,
                "rare": False,
                "game_only": True,
                "suppress_on_cooldown": True,
                "phrases": [
                    "Смена вооружения: {wep}. Готова к контакту.",
                    "В руках {wep} — подстраиваю дистанцию боя.",
                ],
            },
            "kills_milestone": {
                "cooldown_sec": 45,
                "rare": True,
                "game_only": True,
                "suppress_on_cooldown": True,
                "phrases": [
                    "Рубеж взят: {kills} ликвидаций. Держим темп.",
                    "Счётчик уже на {kills}. Неплохая статистика смены.",
                ],
            },
            "ally_far_alone": {
                "cooldown_sec": 45,
                "rare": True,
                "game_only": True,
                "suppress_on_cooldown": True,
                "phrases": [
                    "Отряд слишком далеко ({ally_dist} ед.). Растянутый строй — лучший подарок для засад."
                ],
            },
        },
        "l4d2": {},
        "gmod": {},
        "payday2": {},
    },
    "telemetry_rules": [
        {
            "id": "rule_bot_ledge",
            "event": "bot_ledge",
            "contexts": ["l4d2"],
            "priority": 98,
            "conditions": {"ledge_min": 1},
        },
        {
            "id": "rule_bot_incap",
            "event": "bot_incap",
            "contexts": ["l4d2"],
            "priority": 96,
            "conditions": {"incap_min": 1},
        },
        {
            "id": "rule_high_fall_drop",
            "event": "high_fall_drop",
            "contexts": ["l4d2", "gmod", "payday2"],
            "priority": 95,
            "conditions": {"fall_drop_min": 180},
        },
        {
            "id": "rule_reckless_rush_low_hp",
            "event": "reckless_rush_low_hp",
            "contexts": ["l4d2", "gmod", "payday2"],
            "priority": 90,
            "conditions": {"hp_max": 35, "hp_min": 1, "threats_near_min": 4},
        },
        {
            "id": "rule_hp_sharp_drop",
            "event": "hp_sharp_drop",
            "contexts": ["l4d2", "gmod", "payday2"],
            "priority": 80,
            "conditions": {"hp_drop_min": 30, "hp_min": 1},
        },
        {
            "id": "rule_kill_streak_high",
            "event": "kill_streak_high",
            "contexts": ["l4d2", "gmod", "payday2"],
            "priority": 70,
            "conditions": {"streak_min": 15},
        },
        {
            "id": "rule_kills_milestone",
            "event": "kills_milestone",
            "contexts": ["l4d2", "gmod", "payday2"],
            "priority": 67,
            "conditions": {"kills_min": 50},
        },
        {
            "id": "rule_survival_wave_high",
            "event": "survival_wave_high",
            "contexts": ["l4d2", "payday2"],
            "priority": 65,
            "conditions": {"wave_min": 3},
        },
        {
            "id": "rule_weapon_melee_rush",
            "event": "weapon_melee_rush",
            "contexts": ["l4d2"],
            "priority": 55,
            "conditions": {"weapon_slot_eq": "melee", "threats_near_min": 5},
        },
        {
            "id": "rule_ally_far_alone",
            "event": "ally_far_alone",
            "contexts": ["l4d2", "gmod"],
            "priority": 40,
            "conditions": {"ally_dist_min": 950},
        },
    ],
}


class _SafeFormatDict(dict):
    def __missing__(self, key: str) -> str:
        return "?"


def _norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower().replace("ё", "е"))


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", ".")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _resolve_phrases_path(explicit: Path | str | None = None) -> Path:
    if explicit is not None:
        return Path(explicit)
    if os.environ.get("J_PHRASES", "").strip():
        return data_path(PHRASES_FILENAME, "J_PHRASES")
    cand_data = data_dir() / PHRASES_FILENAME
    if cand_data.is_file():
        return cand_data
    if DEFAULT_CONFIG_PATH.is_file():
        return DEFAULT_CONFIG_PATH
    return cand_data


_WEAPON_LABELS_RU: dict[str, str] = {
    "rifle": "винтовка",
    "m16": "M16A3",
    "mk17": "MK17 / SCAR-H",
    "akm": "АКМ",
    "sg552": "SG 552",
    "smg": "ПП",
    "uzi": "Uzi",
    "mac10": "MAC-10",
    "mp5": "MP5",
    "shotgun": "дробовик",
    "nova": "Nova",
    "m1014": "M1014",
    "spas12": "SPAS-12",
    "sniper": "снайперка",
    "hk_g3": "HK G3",
    "m14": "M14",
    "awp": "AWP",
    "scout": "Scout",
    "heavy": "тяжёлое оружие",
    "m60": "M60",
    "m79": "M79",
    "m134": "M134",
    "m2": "M2",
    "melee": "ближний бой",
    "katana": "катана",
    "chainsaw": "бензопила",
    "pistol": "пистолет",
    "p220": "P220",
    "p220_single": "P220",
    "p220_akimbo": "P220 (акимбо)",
    "deagle": "Deagle",
    "ammo_explosive": "разрывные патроны",
    "ammo_incendiary": "зажигательные патроны",
    "medkit": "аптечка",
    "defib": "дефибриллятор",
    "pills": "таблетки",
    "adrenaline": "адреналин",
    "throwable": "метательное",
    "molotov": "Молотов",
    "pipe_bomb": "пайп-бомба",
    "vomitjar": "рвота толстяка",
}


def _weapon_label_ru(wtype: Any = "", slot: Any = "", cls: Any = "") -> str:
    wt = _norm_text(str(wtype or ""))
    if wt in _WEAPON_LABELS_RU:
        return _WEAPON_LABELS_RU[wt]
    sl = _norm_text(str(slot or ""))
    if sl in _WEAPON_LABELS_RU:
        return _WEAPON_LABELS_RU[sl]
    raw_cls = str(cls or "").strip()
    if raw_cls.startswith("weapon_"):
        raw_cls = raw_cls[7:]
    return raw_cls or wt or sl or "оружие"


def validate_phrases_config(config: dict[str, Any]) -> list[str]:
    """Validate phrases config: positive cooldowns, game_only flags, valid lang codes, and stubs."""
    errors: list[str] = []
    if not isinstance(config, dict):
        return ["config must be a dict"]
    contexts = config.get("contexts") if isinstance(config.get("contexts"), dict) else _DEFAULT_CONTEXTS
    defaults = config.get("defaults") if isinstance(config.get("defaults"), dict) else {}
    supported_langs = {
        str(x).strip().lower()
        for x in (defaults.get("supported_langs") or ("ru", "en", "ko"))
        if str(x).strip()
    } or {"ru", "en", "ko"}

    def _ctx_is_game(name: str) -> bool:
        c = contexts.get(name)
        return bool(c.get("is_game", name != "chat")) if isinstance(c, dict) else (name != "chat")

    for idx, topic in enumerate(config.get("topics") or ()):
        if not isinstance(topic, dict) or not topic.get("enabled", True):
            continue
        tid = str(topic.get("id") or f"topic_{idx}")
        cd = _to_float(topic.get("cooldown_sec"))
        if cd is None or cd <= 0.0:
            errors.append(f"topic '{tid}' must define positive cooldown_sec")
        lang_val = str(topic.get("lang") or "ru").strip().lower()
        if lang_val not in supported_langs:
            errors.append(f"topic '{tid}' has unsupported lang '{lang_val}'")
        phrases = [p for p in (topic.get("phrases") or ()) if isinstance(p, str) and p.strip()]
        if not topic.get("stub", False) and len(phrases) < 1:
            errors.append(f"topic '{tid}' must have >= 1 phrase")
        ctxs = [str(c).strip().lower() for c in (topic.get("contexts") or ()) if str(c).strip()]
        if ctxs and all(_ctx_is_game(c) for c in ctxs) and not topic.get("game_only", False):
            errors.append(f"game topic '{tid}' must set game_only=true")

    events = config.get("events") if isinstance(config.get("events"), dict) else {}
    for ctx_name, bank in events.items():
        if not isinstance(bank, dict):
            continue
        for ev_name, entry in bank.items():
            if not isinstance(entry, dict) or not entry.get("enabled", True):
                continue
            cd = _to_float(entry.get("cooldown_sec"))
            if cd is None or cd <= 0.0:
                errors.append(f"event '{ctx_name}.{ev_name}' must define positive cooldown_sec")
            lang_val = str(entry.get("lang") or "ru").strip().lower()
            if lang_val not in supported_langs:
                errors.append(f"event '{ctx_name}.{ev_name}' has unsupported lang '{lang_val}'")
            raw_phrases = entry.get("phrases")
            if raw_phrases is None:
                raw_phrases = []
            if not isinstance(raw_phrases, list):
                errors.append(f"event '{ctx_name}.{ev_name}' phrases must be a list")
                continue
            phrases = [p for p in raw_phrases if isinstance(p, str) and p.strip()]
            is_stub = bool(entry.get("stub", False))
            if not is_stub and len(phrases) < 1:
                errors.append(f"event '{ctx_name}.{ev_name}' must have >= 1 phrase or stub=true")
            if not entry.get("game_only", True):
                errors.append(f"event '{ctx_name}.{ev_name}' should keep game_only=true")
    def _validate_dialog_block(block_name: str, block: Any) -> None:
        if block is None:
            return
        if not isinstance(block, dict):
            errors.append(f"dialog block '{block_name}' must be a dict")
            return
        if not block.get("enabled", True):
            return
        lang_val = str(block.get("lang") or "ru").strip().lower()
        if lang_val not in supported_langs:
            errors.append(f"dialog block '{block_name}' has unsupported lang '{lang_val}'")
        variants = block.get("variants")
        if not isinstance(variants, dict) or not variants:
            errors.append(f"dialog block '{block_name}' must define non-empty variants")
            return
        for req_var in ("calm", "after_harsh"):
            if req_var not in variants:
                errors.append(f"dialog block '{block_name}' must include '{req_var}' variant")
        for vname, ventry in variants.items():
            if not isinstance(ventry, dict):
                errors.append(f"dialog variant '{block_name}.{vname}' must be a dict")
                continue
            if any(k in ventry for k in ("mid", "cold", "warm")):
                for tk in ("mid", "cold", "warm"):
                    pool = [p for p in (ventry.get(tk) or ()) if isinstance(p, str) and p.strip()]
                    if len(pool) < 2:
                        errors.append(f"dialog variant '{block_name}.{vname}.{tk}' must have >= 2 phrases")
            else:
                pool = [p for p in (ventry.get("phrases") or ()) if isinstance(p, str) and p.strip()]
                if len(pool) < 2:
                    errors.append(f"dialog variant '{block_name}.{vname}' must have >= 2 phrases")
        soft = block.get("soft_apology_followup")
        if isinstance(soft, dict) and soft.get("enabled", True):
            spool = [p for p in (soft.get("phrases") or ()) if isinstance(p, str) and p.strip()]
            if len(spool) < 2:
                errors.append(f"dialog '{block_name}.soft_apology_followup' must have >= 2 phrases")

    for dlg_name in ("greetings", "farewells"):
        if dlg_name in config:
            _validate_dialog_block(dlg_name, config.get(dlg_name))

    long_chat = config.get("long_chat")
    if long_chat is not None:
        if not isinstance(long_chat, dict):
            errors.append("long_chat must be a dict")
        elif long_chat.get("enabled", True):
            thr = _to_float(long_chat.get("message_threshold"))
            if thr is None or thr < 1.0:
                errors.append("long_chat must define message_threshold >= 1")
            lc_cd = _to_float(long_chat.get("cooldown_sec"))
            if lc_cd is None or lc_cd <= 0.0:
                errors.append("long_chat must define positive cooldown_sec")
            lc_lang = str(long_chat.get("lang") or "ru").strip().lower()
            if lc_lang not in supported_langs:
                errors.append(f"long_chat has unsupported lang '{lc_lang}'")
            has_combo = any(bool(long_chat.get(k)) for k in ("openings", "middles", "endings"))
            if has_combo:
                for slot_k in ("openings", "middles", "endings"):
                    sp = [p for p in (long_chat.get(slot_k) or ()) if isinstance(p, str) and p.strip()]
                    if len(sp) < 2:
                        errors.append(f"long_chat.{slot_k} must have >= 2 items")
            else:
                lc_phrases = [p for p in (long_chat.get("phrases") or ()) if isinstance(p, str) and p.strip()]
                if len(lc_phrases) < 2:
                    errors.append("long_chat must have >= 2 phrases or openings/middles/endings")

    for state_name in STATE_BLOCKS:
        blk = config.get(state_name)
        if blk is None:
            continue
        if not isinstance(blk, dict):
            errors.append(f"{state_name} must be a dict")
            continue
        if not blk.get("enabled", True):
            continue
        st_cd = _to_float(blk.get("cooldown_sec"))
        if st_cd is None or st_cd <= 0.0:
            errors.append(f"{state_name} must define positive cooldown_sec")
        st_lang = str(blk.get("lang") or "ru").strip().lower()
        if st_lang not in supported_langs:
            errors.append(f"{state_name} has unsupported lang '{st_lang}'")
        has_combo_st = any(bool(blk.get(k)) for k in ("openings", "middles", "endings"))
        if has_combo_st:
            for slot_k in ("openings", "middles", "endings"):
                sp = [p for p in (blk.get(slot_k) or ()) if isinstance(p, str) and p.strip()]
                if len(sp) < 2:
                    errors.append(f"{state_name}.{slot_k} must have >= 2 items")
        else:
            st_phrases = [p for p in (blk.get("phrases") or ()) if isinstance(p, str) and p.strip()]
            if len(st_phrases) < 2:
                errors.append(f"{state_name} must have >= 2 phrases or openings/middles/endings")

    ko_ctor = config.get("ko_constructor")
    if ko_ctor is not None:
        if not isinstance(ko_ctor, dict):
            errors.append("ko_constructor must be a dict")
        elif ko_ctor.get("enabled", True):
            ko_lang = str(ko_ctor.get("lang") or "ko").strip().lower()
            if ko_lang not in supported_langs:
                errors.append(f"ko_constructor has unsupported lang '{ko_lang}'")
            for slot_k in ("openings", "middles", "endings"):
                sp = [p for p in (ko_ctor.get(slot_k) or ()) if isinstance(p, str) and p.strip()]
                if len(sp) < 2:
                    errors.append(f"ko_constructor.{slot_k} must have >= 2 items")

    ko_short = config.get("ko_short_replies")
    if ko_short is not None:
        if not isinstance(ko_short, dict):
            errors.append("ko_short_replies must be a dict")
        elif ko_short.get("enabled", True):
            ks_lang = str(ko_short.get("lang") or "ko").strip().lower()
            if ks_lang not in supported_langs:
                errors.append(f"ko_short_replies has unsupported lang '{ks_lang}'")
            sits = ko_short.get("situations")
            if not isinstance(sits, dict) or not sits:
                errors.append("ko_short_replies must define non-empty situations")
            else:
                for skey, sblk in sits.items():
                    if not isinstance(sblk, dict):
                        errors.append(f"ko_short_replies.{skey} must be a dict")
                        continue
                    items = sblk.get("items")
                    if not isinstance(items, list) or len(items) < 2:
                        errors.append(f"ko_short_replies.{skey}.items must have >= 2 entries")
                        continue
                    for idx_i, entry_i in enumerate(items):
                        if not isinstance(entry_i, dict):
                            errors.append(f"ko_short_replies.{skey}.items[{idx_i}] must be a dict")
                            continue
                        for req_f in ("ko", "ru", "tone"):
                            if not str(entry_i.get(req_f) or "").strip():
                                errors.append(f"ko_short_replies.{skey}.items[{idx_i}] missing '{req_f}'")

    br_cfg = config.get("buckshot_roulette")
    if br_cfg is not None:
        if not isinstance(br_cfg, dict):
            errors.append("buckshot_roulette must be a dict")
        elif br_cfg.get("enabled", True):
            br_cd = _to_float(br_cfg.get("cooldown_sec"))
            if br_cd is None or br_cd <= 0.0:
                errors.append("buckshot_roulette must define positive cooldown_sec")
            if not br_cfg.get("game_only", True):
                errors.append("buckshot_roulette should keep game_only=true")
            for br_lang in ("ru", "ko"):
                branch = br_cfg.get(br_lang)
                if not isinstance(branch, dict):
                    errors.append(f"buckshot_roulette.{br_lang} must be a dict")
                    continue
                for cat_k in ("odds_assessment", "risk_dilemma", "round_end"):
                    arr = [p for p in (branch.get(cat_k) or ()) if isinstance(p, str) and p.strip()]
                    if len(arr) < 2:
                        errors.append(f"buckshot_roulette.{br_lang}.{cat_k} must have >= 2 phrases")
                for ext_k in ("turn_start", "item_use", "shoot_opponent", "shoot_self"):
                    if ext_k in branch:
                        arr = [p for p in (branch.get(ext_k) or ()) if isinstance(p, str) and p.strip()]
                        if len(arr) < 2:
                            errors.append(f"buckshot_roulette.{br_lang}.{ext_k} must have >= 2 phrases")
            en_branch = br_cfg.get("en")
            if en_branch is not None:
                if not isinstance(en_branch, dict):
                    errors.append("buckshot_roulette.en must be a dict")
                else:
                    for cat_k in ("odds_assessment", "risk_dilemma", "round_end"):
                        if cat_k in en_branch:
                            arr = [p for p in (en_branch.get(cat_k) or ()) if isinstance(p, str) and p.strip()]
                            if len(arr) < 2:
                                errors.append(f"buckshot_roulette.en.{cat_k} must have >= 2 phrases")

    internal_notes = config.get("internal_notes")
    if internal_notes is not None:
        if not isinstance(internal_notes, dict):
            errors.append("internal_notes must be a dict")
        elif internal_notes.get("enabled", True):
            in_lang = str(internal_notes.get("lang") or "ko").strip().lower()
            if in_lang not in supported_langs:
                errors.append(f"internal_notes has unsupported lang '{in_lang}'")
            entries = internal_notes.get("entries")
            if not isinstance(entries, dict) or not entries:
                errors.append("internal_notes must define non-empty entries")
            else:
                for nkey, nentry in entries.items():
                    if not isinstance(nentry, dict):
                        errors.append(f"internal_notes.{nkey} must be a dict")
                        continue
                    el = str(nentry.get("lang") or in_lang).strip().lower()
                    if el not in supported_langs:
                        errors.append(f"internal_notes.{nkey} has unsupported lang '{el}'")
                    npool = [p for p in (nentry.get("phrases") or ()) if isinstance(p, str) and p.strip()]
                    if len(npool) < 2:
                        errors.append(f"internal_notes.{nkey} must have >= 2 phrases")

    return errors


def _enrich_telemetry_context(data: dict[str, Any] | None, *, user: str = "", context: str = "") -> _SafeFormatDict:
    ctx = _SafeFormatDict()
    if isinstance(data, dict):
        for k, v in data.items():
            if k:
                ctx[str(k)] = v
    if user or "user" not in ctx:
        ctx["user"] = user or ""
    if "name" not in ctx:
        ctx["name"] = ctx.get("user") or ""
    if context and "context" not in ctx:
        ctx["context"] = context

    # Placeholder support for player nickname and clean {addr} addressing
    pname = str(ctx.get("player_name") or ctx.get("player_near_name") or ctx.get("user") or "").strip()
    if pname and pname.lower() not in ("host", "player", "игрок", "?", "x", "user", "guest", "гость", "console"):
        ctx["player_name"] = pname
        ctx.setdefault("addr", f", {pname}")
    else:
        if "player_name" not in ctx:
            ctx["player_name"] = ""
        ctx.setdefault("addr", "")

    # Convenience aliases for phrase templates and rule conditions (bot_* <-> short names)
    alias_pairs = (
        ("hp", "bot_hp"),
        ("temp_hp", "bot_temp_hp"),
        ("alive", "bot_alive"),
        ("incap", "bot_incap"),
        ("ledge", "bot_ledge"),
        ("cmd", "bot_cmd"),
        ("kills", "bot_kills"),
        ("kill_streak", "bot_kill_streak"),
        ("wave", "bot_wave"),
        ("weapon", "bot_weapon"),
        ("weapon_id", "bot_weapon_id"),
        ("weapon_slot", "bot_weapon_slot"),
        ("weapon_type", "bot_weapon_type"),
        ("ally_dist", "bot_ally_dist"),
        ("ally_name", "bot_ally_name"),
        ("hp_drop", "bot_hp_drop"),
        ("fall_drop", "bot_fall_drop"),
        ("threats_near", "bot_threats_near"),
        ("dist", "bot_dist"),
    )
    for short_k, bot_k in alias_pairs:
        if short_k not in ctx and bot_k in ctx:
            ctx[short_k] = ctx[bot_k]
        elif bot_k not in ctx and short_k in ctx:
            ctx[bot_k] = ctx[short_k]

    # Sync streak <-> kill_streak <-> bot_kill_streak
    if "streak" not in ctx and "kill_streak" in ctx:
        ctx["streak"] = ctx["kill_streak"]
    elif "streak" in ctx:
        ctx.setdefault("kill_streak", ctx["streak"])
        ctx.setdefault("bot_kill_streak", ctx["streak"])

    # Human-readable weapon label {wep}
    if not str(ctx.get("wep") or "").strip():
        ctx["wep"] = _weapon_label_ru(
            ctx.get("weapon_id") or ctx.get("weapon_type"),
            ctx.get("weapon_slot"),
            ctx.get("weapon"),
        )
    else:
        raw_wep = str(ctx["wep"]).strip()
        low_wep = _norm_text(raw_wep)
        if low_wep in _WEAPON_LABELS_RU:
            ctx["wep"] = _WEAPON_LABELS_RU[low_wep]
            ctx.setdefault("weapon_type", low_wep)

    if "team_kills" not in ctx and "kills" in ctx:
        ctx["team_kills"] = ctx["kills"]
    if "game_mode" not in ctx:
        ctx["game_mode"] = context or "game"
    return ctx


def _safe_format(template: str, ctx: _SafeFormatDict) -> str:
    out = template
    pname = str(ctx.get("player_name") or "").strip()
    if pname and "[Ник игрока]" in out:
        out = out.replace("[Ник игрока]", pname)
    try:
        return out.format_map(ctx)
    except (KeyError, ValueError, IndexError):
        return out


def _select_combinatorial_slots(
    entry: dict[str, Any],
    requested_lang: str | None = None,
    default_lang: str = "ru",
) -> tuple[str, list[str], list[str], list[str]] | None:
    """Extract the 3 slot arrays (openings, middles, endings) for combinatorial assembly by language."""
    if not isinstance(entry, dict):
        return None
    entry_lang = str(entry.get("lang") or "").strip().lower()
    req = str(requested_lang or "").strip().lower()
    eff_lang = req or entry_lang or default_lang or "ru"

    def _clean(items: Any) -> list[str]:
        if not isinstance(items, (list, tuple)):
            return []
        return [str(x).strip() for x in items if isinstance(x, str) and x.strip()]

    by_lang = entry.get("slots_by_lang")
    if isinstance(by_lang, dict):
        for cand in (req, entry_lang, default_lang, "ru"):
            if cand and isinstance(by_lang.get(cand), dict):
                blk = by_lang[cand]
                op, mid, end = _clean(blk.get("openings")), _clean(blk.get("middles")), _clean(blk.get("endings"))
                if op and mid and end:
                    return cand, op, mid, end

    if req and req != entry_lang:
        op = _clean(entry.get(f"openings_{req}"))
        mid = _clean(entry.get(f"middles_{req}"))
        end = _clean(entry.get(f"endings_{req}"))
        if op and mid and end:
            return req, op, mid, end

    if entry_lang:
        op = _clean(entry.get(f"openings_{entry_lang}"))
        mid = _clean(entry.get(f"middles_{entry_lang}"))
        end = _clean(entry.get(f"endings_{entry_lang}"))
        if op and mid and end:
            return entry_lang, op, mid, end

    op, mid, end = _clean(entry.get("openings")), _clean(entry.get("middles")), _clean(entry.get("endings"))
    if op and mid and end:
        return (entry_lang or default_lang or "ru"), op, mid, end

    for fb in ("en", "ko", "ru"):
        op = _clean(entry.get(f"openings_{fb}"))
        mid = _clean(entry.get(f"middles_{fb}"))
        end = _clean(entry.get(f"endings_{fb}"))
        if op and mid and end:
            return fb, op, mid, end
    return None


def _select_lang_phrases(entry: dict[str, Any], requested_lang: str | None = None, default_lang: str = "ru") -> tuple[str, list[str]]:
    """Select the phrase pool honoring the entry's `lang` setting (ru/en/ko)."""
    entry_lang = str(entry.get("lang") or "").strip().lower()
    req = str(requested_lang or "").strip().lower()
    eff_lang = entry_lang or req or default_lang or "ru"

    by_lang = entry.get("phrases_by_lang")
    if isinstance(by_lang, dict):
        for cand in (req, entry_lang, default_lang, "ru"):
            if cand and isinstance(by_lang.get(cand), list):
                pool = [str(p).strip() for p in by_lang[cand] if isinstance(p, str) and p.strip()]
                if pool:
                    return cand, pool

    if req and req != entry_lang:
        key_req = f"phrases_{req}"
        if isinstance(entry.get(key_req), list):
            pool = [str(p).strip() for p in entry[key_req] if isinstance(p, str) and p.strip()]
            if pool:
                return req, pool

    if entry_lang:
        key_ent = f"phrases_{entry_lang}"
        if isinstance(entry.get(key_ent), list):
            pool = [str(p).strip() for p in entry[key_ent] if isinstance(p, str) and p.strip()]
            if pool:
                return entry_lang, pool

    base_pool = [str(p).strip() for p in (entry.get("phrases") or ()) if isinstance(p, str) and p.strip()]
    if base_pool:
        return eff_lang, base_pool

    for fallback_lang in ("en", "ko", "ru"):
        key_fb = f"phrases_{fallback_lang}"
        if isinstance(entry.get(key_fb), list):
            pool = [str(p).strip() for p in entry[key_fb] if isinstance(p, str) and p.strip()]
            if pool:
                return fallback_lang, pool
    return eff_lang, []


_DIALOG_STATE_ALIASES: dict[str, str] = {
    "calm": "calm",
    "normal": "calm",
    "ok": "calm",
    "default": "calm",
    "спокойно": "calm",
    "норма": "calm",
    "resting": "resting",
    "relax": "resting",
    "rest": "resting",
    "отдых": "resting",
    "strained": "strained",
    "tense": "strained",
    "напряжение": "strained",
    "overload": "overload",
    "overloaded": "overload",
    "stressed": "overload",
    "high_stress": "overload",
    "перегруз": "overload",
    "panic": "panic",
    "critical": "panic",
    "паника": "panic",
    "after_harsh": "after_harsh",
    "harsh_apology": "after_harsh",
    "soft_apology": "after_harsh",
    "apology": "after_harsh",
    "извинение": "after_harsh",
}


def _resolve_dialog_state(
    *,
    state: str = "",
    stress: float | None = None,
    chaos: float | None = None,
    resting: bool = False,
    after_harsh: bool = False,
) -> str:
    """Normalize mood/stress state to pick a greeting or farewell variant."""
    raw_st = _norm_text(state)
    mapped = _DIALOG_STATE_ALIASES.get(raw_st, "")
    if after_harsh or mapped == "after_harsh":
        return "after_harsh"
    if resting or mapped == "resting":
        return "resting"
    if mapped:
        return mapped
    load_vals = [v for v in (_to_float(stress), _to_float(chaos)) if v is not None]
    if load_vals:
        lvl = max(load_vals)
        if lvl >= 90.0:
            return "panic"
        if lvl >= 75.0:
            return "overload"
        if lvl >= 50.0:
            return "strained"
    return "calm"


def _select_dialog_variant_phrases(
    variant: dict[str, Any],
    *,
    tone: str = "mid",
    requested_lang: str = "ru",
    default_lang: str = "ru",
) -> tuple[str, list[str]]:
    """Select phrases from a greeting/farewell variant by tone (cold/mid/warm) and language."""
    tn = _norm_text(tone)
    if tn not in ("cold", "mid", "warm"):
        tn = "mid"
    req = _norm_text(requested_lang) or default_lang or "ru"

    # Tone-split variant (mid / cold / warm + optional nested en/ko dict)
    if any(k in variant for k in ("mid", "cold", "warm", "en", "ko")):
        if req != "ru" and isinstance(variant.get(req), dict):
            lang_bank = variant[req]
            for cand_t in (tn, "mid", "warm", "cold"):
                if isinstance(lang_bank.get(cand_t), list):
                    pool = [str(p).strip() for p in lang_bank[cand_t] if isinstance(p, str) and p.strip()]
                    if pool:
                        return req, pool
        for cand_t in (tn, "mid", "warm", "cold"):
            if isinstance(variant.get(cand_t), list):
                pool = [str(p).strip() for p in variant[cand_t] if isinstance(p, str) and p.strip()]
                if pool:
                    return "ru", pool

    return _select_lang_phrases(variant, requested_lang=req, default_lang=default_lang)


class PhraseEngine:
    """Loader and runtime engine for J's extensible topics, game events, and telemetry markers."""

    def __init__(
        self,
        path: Path | str | None = None,
        *,
        rng: random.Random | None = None,
        reload_interval_sec: float = 1.0,
    ) -> None:
        self._explicit_path: Path | None = Path(path) if path is not None else None
        self.path: Path = _resolve_phrases_path(self._explicit_path)
        self._rng = rng or random
        self._reload_interval: float = max(0.0, float(reload_interval_sec))
        self._lock = threading.RLock()

        self.config: dict[str, Any] = copy.deepcopy(DEFAULT_PHRASES_CONFIG)
        self.error: str = ""
        self._loaded_mtime: float = -1.0
        self._last_stat_check: float = 0.0

        self._alias_to_ctx: dict[str, str] = {}
        self._ctx_is_game: dict[str, bool] = {}
        self._compiled_topics: list[dict[str, Any]] = []
        self._compiled_rules: list[dict[str, Any]] = []
        self._compiled_state_blocks: dict[str, dict[str, Any]] = {}

        self._topic_cooldowns: dict[tuple[str, str], float] = {}
        self._event_cooldowns: dict[tuple[str, str], float] = {}
        self._state_block_cooldowns: dict[tuple[str, str], float] = {}
        self._recent_by_bucket: dict[str, deque[str]] = {}
        self._long_chat_counts: dict[tuple[str, str], int] = {}
        self._long_chat_last_fired: dict[tuple[str, str], float] = {}
        self._internal_notes_log: deque[dict[str, Any]] = deque(maxlen=40)

        self._rebuild_indexes()
        self.reload(force=True)

    def _current_path(self) -> Path:
        if self._explicit_path is not None:
            return self._explicit_path
        return _resolve_phrases_path(None)

    def _maybe_reload(self) -> None:
        now = time.monotonic()
        if self._reload_interval > 0.0 and (now - self._last_stat_check) < self._reload_interval:
            return
        self._last_stat_check = now
        self.reload(force=False)

    def reload(self, *, force: bool = False) -> bool:
        """Reload `j_phrases.json` if modified; JSON errors are captured without crashing the core."""
        with self._lock:
            target = self._current_path()
            if target != self.path:
                self.path = target
                self._loaded_mtime = -1.0
                force = True
            try:
                st = target.stat()
                mtime = float(st.st_mtime)
            except OSError:
                if force and not self._compiled_topics and self._loaded_mtime < 0.0:
                    self.config = copy.deepcopy(DEFAULT_PHRASES_CONFIG)
                    self._rebuild_indexes()
                return False
            if not force and mtime == self._loaded_mtime:
                return False
            try:
                raw = json.loads(target.read_text(encoding="utf-8-sig"))
                if not isinstance(raw, dict):
                    raise ValueError("j_phrases.json root must be a JSON object")
            except (OSError, ValueError) as exc:
                self.error = f"Failed to read {target.name}: {exc}"
                return False
            merged = copy.deepcopy(DEFAULT_PHRASES_CONFIG)
            if isinstance(raw.get("version"), int):
                merged["version"] = raw["version"]
            if isinstance(raw.get("defaults"), dict):
                merged["defaults"].update(raw["defaults"])
            if isinstance(raw.get("contexts"), dict):
                for cname, ccfg in raw["contexts"].items():
                    if isinstance(cname, str) and isinstance(ccfg, dict):
                        merged["contexts"][cname.strip().lower()] = copy.deepcopy(ccfg)
            if isinstance(raw.get("topics"), list):
                merged["topics"] = copy.deepcopy(raw["topics"])
            if isinstance(raw.get("greetings"), dict):
                merged["greetings"] = copy.deepcopy(raw["greetings"])
            if isinstance(raw.get("farewells"), dict):
                merged["farewells"] = copy.deepcopy(raw["farewells"])
            if isinstance(raw.get("long_chat"), dict):
                merged["long_chat"] = copy.deepcopy(raw["long_chat"])
            for st_name in STATE_BLOCKS:
                if isinstance(raw.get(st_name), dict):
                    merged[st_name] = copy.deepcopy(raw[st_name])
            if isinstance(raw.get("ko_constructor"), dict):
                merged["ko_constructor"] = copy.deepcopy(raw["ko_constructor"])
            if isinstance(raw.get("ko_short_replies"), dict):
                merged["ko_short_replies"] = copy.deepcopy(raw["ko_short_replies"])
            if isinstance(raw.get("buckshot_roulette"), dict):
                merged["buckshot_roulette"] = copy.deepcopy(raw["buckshot_roulette"])
            if isinstance(raw.get("internal_notes"), dict):
                merged["internal_notes"] = copy.deepcopy(raw["internal_notes"])
            if isinstance(raw.get("events"), dict):
                merged["events"] = copy.deepcopy(raw["events"])
            if isinstance(raw.get("telemetry_rules"), list):
                merged["telemetry_rules"] = copy.deepcopy(raw["telemetry_rules"])

            self.config = merged
            self.error = ""
            self._loaded_mtime = mtime
            self._rebuild_indexes()
            return True

    def _rebuild_indexes(self) -> None:
        self._alias_to_ctx = {}
        self._ctx_is_game = {}
        contexts = self.config.get("contexts")
        if not isinstance(contexts, dict) or not contexts:
            contexts = _DEFAULT_CONTEXTS
        for cname, ccfg in contexts.items():
            if not isinstance(cname, str) or not isinstance(ccfg, dict):
                continue
            canon = cname.strip().lower()
            is_game = bool(ccfg.get("is_game", canon != "chat"))
            self._ctx_is_game[canon] = is_game
            self._alias_to_ctx[canon] = canon
            for al in ccfg.get("aliases") or ():
                if isinstance(al, str):
                    self._alias_to_ctx[al.strip().lower()] = canon
        self._ctx_is_game.setdefault("chat", False)
        self._alias_to_ctx.setdefault("", "chat")
        self._alias_to_ctx.setdefault("chat", "chat")

        defaults = self.config.get("defaults") or {}
        def_topic_cd = float(defaults.get("topic_cooldown_sec", 45.0) or 0.0)

        compiled_topics: list[dict[str, Any]] = []
        for idx, item in enumerate(self.config.get("topics") or ()):
            if not isinstance(item, dict) or not item.get("enabled", True):
                continue
            tid = str(item.get("id") or f"topic_{idx}").strip()
            phrases_ru = [str(p).strip() for p in (item.get("phrases") or ()) if isinstance(p, str) and p.strip()]
            phrases_en = [str(p).strip() for p in (item.get("phrases_en") or ()) if isinstance(p, str) and p.strip()]
            phrases_ko = [str(p).strip() for p in (item.get("phrases_ko") or ()) if isinstance(p, str) and p.strip()]
            if not phrases_ru and not phrases_en and not phrases_ko and not item.get("phrases_by_lang"):
                continue
            raw_ctxs = item.get("contexts")
            if isinstance(raw_ctxs, list) and raw_ctxs:
                ctxs = {self.normalize_context(str(c)) for c in raw_ctxs}
            else:
                ctxs = {"chat"}
            game_only = bool(item.get("game_only", False))
            if not game_only and ctxs and all(self.is_game_context(c) for c in ctxs):
                game_only = True

            kw_compiled: list[tuple[str, re.Pattern[str] | None]] = []
            for kw in item.get("keywords") or ():
                if not isinstance(kw, str):
                    continue
                nkw = _norm_text(kw)
                if not nkw:
                    continue
                if " " in nkw:
                    kw_compiled.append((nkw, None))
                else:
                    kw_compiled.append((nkw, re.compile(rf"(?<!\w){re.escape(nkw)}(?!\w)", re.UNICODE)))

            pat_compiled: list[re.Pattern[str]] = []
            for pat in item.get("patterns") or ():
                if isinstance(pat, str) and pat.strip():
                    try:
                        pat_compiled.append(re.compile(pat, re.I | re.UNICODE))
                    except re.error:
                        continue
            if not kw_compiled and not pat_compiled:
                continue

            cd_val = item.get("cooldown_sec", def_topic_cd)
            try:
                cd_sec = max(0.0, float(cd_val))
            except (TypeError, ValueError):
                cd_sec = def_topic_cd
            try:
                prio = int(item.get("priority", 10))
            except (TypeError, ValueError):
                prio = 10

            compiled_topics.append({
                "id": tid,
                "contexts": ctxs,
                "game_only": game_only,
                "lang": str(item.get("lang") or "").strip().lower(),
                "cooldown_sec": cd_sec,
                "priority": prio,
                "keywords": kw_compiled,
                "patterns": pat_compiled,
                "phrases": phrases_ru,
                "phrases_en": phrases_en,
                "phrases_ko": phrases_ko,
                "phrases_by_lang": item.get("phrases_by_lang") if isinstance(item.get("phrases_by_lang"), dict) else None,
            })
        compiled_topics.sort(key=lambda x: (-x["priority"], x["id"]))
        self._compiled_topics = compiled_topics

        compiled_rules: list[dict[str, Any]] = []
        for idx, rule in enumerate(self.config.get("telemetry_rules") or ()):
            if not isinstance(rule, dict) or not rule.get("enabled", True):
                continue
            ev_name = str(rule.get("event") or "").strip()
            conds = rule.get("conditions")
            if not ev_name or not isinstance(conds, dict) or not conds:
                continue
            raw_ctxs = rule.get("contexts")
            ctxs = (
                {self.normalize_context(str(c)) for c in raw_ctxs if str(c).strip()}
                if isinstance(raw_ctxs, list) and raw_ctxs
                else {"l4d2", "gmod", "payday2"}
            )
            # Telemetry rules apply only to game contexts
            ctxs = {c for c in ctxs if self.is_game_context(c)}
            if not ctxs:
                continue
            try:
                prio = int(rule.get("priority", 50))
            except (TypeError, ValueError):
                prio = 50
            compiled_rules.append({
                "id": str(rule.get("id") or f"rule_{idx}").strip(),
                "event": ev_name,
                "contexts": ctxs,
                "priority": prio,
                "conditions": dict(conds),
            })
        compiled_rules.sort(key=lambda x: (-x["priority"], x["id"]))
        self._compiled_rules = compiled_rules

        compiled_states: dict[str, dict[str, Any]] = {}
        for st_name in STATE_BLOCKS:
            blk = self.config.get(st_name)
            if not isinstance(blk, dict) or not blk.get("enabled", True):
                continue
            raw_ctxs = blk.get("contexts")
            ctxs = (
                {self.normalize_context(str(c)) for c in raw_ctxs if str(c).strip()}
                if isinstance(raw_ctxs, list) and raw_ctxs
                else {"chat"}
            )
            game_only = bool(blk.get("game_only", False))
            kw_compiled_st: list[tuple[str, re.Pattern[str] | None]] = []
            for kw in blk.get("keywords") or ():
                if not isinstance(kw, str):
                    continue
                nkw = _norm_text(kw)
                if not nkw:
                    continue
                if " " in nkw:
                    kw_compiled_st.append((nkw, None))
                else:
                    kw_compiled_st.append((nkw, re.compile(rf"(?<!\w){re.escape(nkw)}(?!\w)", re.UNICODE)))
            pat_compiled_st: list[re.Pattern[str]] = []
            for pat in blk.get("patterns") or ():
                if isinstance(pat, str) and pat.strip():
                    try:
                        pat_compiled_st.append(re.compile(pat, re.I | re.UNICODE))
                    except re.error:
                        continue
            try:
                cd_sec = max(0.0, float(blk.get("cooldown_sec", 120.0) or 0.0))
            except (TypeError, ValueError):
                cd_sec = 120.0
            compiled_states[st_name] = {
                "name": st_name,
                "contexts": ctxs,
                "game_only": game_only,
                "cooldown_sec": cd_sec,
                "keywords": kw_compiled_st,
                "patterns": pat_compiled_st,
                "raw": blk,
            }
        self._compiled_state_blocks = compiled_states

    def normalize_context(self, raw: str | None) -> str:
        key = (raw or "").strip().lower()
        if key in self._alias_to_ctx:
            return self._alias_to_ctx[key]
        bot_ch = (os.environ.get("BOT_CHAT_CHANNEL_ID") or "").strip().lower()
        if (bot_ch and key == bot_ch) or key.isdigit():
            return "chat"
        return key or "chat"

    def is_game_context(self, raw: str | None) -> bool:
        canon = self.normalize_context(raw)
        return bool(self._ctx_is_game.get(canon, canon != "chat"))

    def reset_cooldowns(self) -> None:
        with self._lock:
            self._topic_cooldowns.clear()
            self._event_cooldowns.clear()
            self._state_block_cooldowns.clear()
            self._recent_by_bucket.clear()
            self._long_chat_counts.clear()
            self._long_chat_last_fired.clear()

    def resolve_language(
        self,
        audience: str = "user",
        *,
        user_lang: str = "",
        native_lang: str = "",
    ) -> str:
        """Separate response language by target:
        - `bot` / `bot_channel` / `internal_note` -> bot native language (`ko` for J);
        - `user` / `human` / `chat` -> selected user language (`ru` default).
        """
        self._maybe_reload()
        with self._lock:
            defaults = self.config.get("defaults") if isinstance(self.config.get("defaults"), dict) else {}
            aud = _norm_text(audience) or "user"
            if aud in ("bot", "bot_bus", "bot_channel", "interbot", "internal", "internal_note", "note"):
                cand = (
                    (native_lang or "").strip().lower()
                    or (os.environ.get("BOT_NATIVE_LANG") or "").strip().lower()
                    or str(defaults.get("native_lang") or "ko").strip().lower()
                )
                return cand or "ko"
            cand_u = (user_lang or "").strip().lower() or str(defaults.get("user_lang") or defaults.get("lang") or "ru").strip().lower()
            return cand_u or "ru"

    def reset_long_chat(self, scope_key: str | None = None, context: str | None = None) -> None:
        with self._lock:
            if scope_key is None and context is None:
                self._long_chat_counts.clear()
                self._long_chat_last_fired.clear()
                return
            ctx_norm = self.normalize_context(context) if context is not None else None
            sk = str(scope_key).strip() if scope_key is not None else None
            for k in list(self._long_chat_counts):
                if (ctx_norm is None or k[0] == ctx_norm) and (sk is None or k[1] == sk):
                    self._long_chat_counts.pop(k, None)
            for k in list(self._long_chat_last_fired):
                if (ctx_norm is None or k[0] == ctx_norm) and (sk is None or k[1] == sk):
                    self._long_chat_last_fired.pop(k, None)

    def long_chat_state(self, scope_key: str = "default", context: str = "chat", *, now: float | None = None) -> dict[str, Any]:
        self._maybe_reload()
        with self._lock:
            ctx = self.normalize_context(context)
            sk = str(scope_key or "default").strip() or "default"
            cfg = self.config.get("long_chat") if isinstance(self.config.get("long_chat"), dict) else {}
            defaults = self.config.get("defaults") if isinstance(self.config.get("defaults"), dict) else {}
            threshold = max(1, int(cfg.get("message_threshold", defaults.get("long_chat_threshold", 20)) or 20))
            cooldown_sec = max(0.0, float(cfg.get("cooldown_sec", defaults.get("long_chat_cooldown_sec", 300.0)) or 0.0))
            ts = time.monotonic() if now is None else float(now)
            key = (ctx, sk)
            last_at = self._long_chat_last_fired.get(key, -1e9)
            rem = max(0.0, cooldown_sec - (ts - last_at)) if cooldown_sec > 0.0 and last_at > -1e8 else 0.0
            return {
                "context": ctx,
                "scope_key": sk,
                "count": int(self._long_chat_counts.get(key, 0)),
                "threshold": threshold,
                "cooldown_sec": cooldown_sec,
                "cooldown_remaining": round(rem, 2),
            }

    def record_chat_message(
        self,
        *,
        context: str = "chat",
        scope_key: str = "default",
        lang: str = "",
        user: str = "",
        now: float | None = None,
        policy_decision: str = "allow",
        policy=None,
        text: str = "",
        count_step: int = 1,
    ) -> dict[str, Any]:
        """Increment `long_chat` counter; fires at threshold (default 20), resets counter,
        and sets a cooldown to prevent back-to-back triggers."""
        self._maybe_reload()
        with self._lock:
            ctx = self.normalize_context(context)
            is_game = self.is_game_context(ctx)
            sk = str(scope_key or "default").strip() or "default"
            key = (ctx, sk)

            cfg = self.config.get("long_chat")
            defaults = self.config.get("defaults") if isinstance(self.config.get("defaults"), dict) else {}
            threshold = max(1, int((cfg or {}).get("message_threshold", defaults.get("long_chat_threshold", 20)) or 20)) if isinstance(cfg, dict) else 20
            cooldown_sec = max(0.0, float((cfg or {}).get("cooldown_sec", defaults.get("long_chat_cooldown_sec", 300.0)) or 0.0)) if isinstance(cfg, dict) else 300.0

            if policy_decision != "allow":
                return {
                    "triggered": False,
                    "reason": "policy_blocked",
                    "count": int(self._long_chat_counts.get(key, 0)),
                    "threshold": threshold,
                    "cooldown_remaining": 0.0,
                    "reply": "",
                }

            if not is_game and policy is not None and text:
                try:
                    if policy.assess(text).get("decision") != "allow":
                        return {
                            "triggered": False,
                            "reason": "policy_blocked",
                            "count": int(self._long_chat_counts.get(key, 0)),
                            "threshold": threshold,
                            "cooldown_remaining": 0.0,
                            "reply": "",
                        }
                except Exception:
                    return {
                        "triggered": False,
                        "reason": "policy_blocked",
                        "count": int(self._long_chat_counts.get(key, 0)),
                        "threshold": threshold,
                        "cooldown_remaining": 0.0,
                        "reply": "",
                    }

            if not isinstance(cfg, dict) or not cfg.get("enabled", True):
                return {
                    "triggered": False,
                    "reason": "disabled",
                    "count": int(self._long_chat_counts.get(key, 0)),
                    "threshold": threshold,
                    "cooldown_remaining": 0.0,
                    "reply": "",
                }

            raw_ctxs = cfg.get("contexts")
            allowed_ctxs = (
                {self.normalize_context(str(c)) for c in raw_ctxs if str(c).strip()}
                if isinstance(raw_ctxs, list) and raw_ctxs
                else {"chat"}
            )
            if ctx not in allowed_ctxs or (bool(cfg.get("game_only", False)) and not is_game):
                return {
                    "triggered": False,
                    "reason": "context_excluded",
                    "count": int(self._long_chat_counts.get(key, 0)),
                    "threshold": threshold,
                    "cooldown_remaining": 0.0,
                    "reply": "",
                }

            step = max(1, int(count_step))
            cur = int(self._long_chat_counts.get(key, 0)) + step
            self._long_chat_counts[key] = cur
            if cur < threshold:
                return {
                    "triggered": False,
                    "reason": "below_threshold",
                    "count": cur,
                    "threshold": threshold,
                    "cooldown_remaining": 0.0,
                    "reply": "",
                }

            ts = time.monotonic() if now is None else float(now)
            last_at = self._long_chat_last_fired.get(key, -1e9)
            if cooldown_sec > 0.0 and last_at > -1e8 and (ts - last_at) < cooldown_sec:
                # Suppress back-to-back triggers during cooldown; hold counter at threshold
                self._long_chat_counts[key] = threshold
                rem = max(0.0, cooldown_sec - (ts - last_at))
                return {
                    "triggered": False,
                    "reason": "cooldown_active",
                    "cooldown_blocked": True,
                    "count": threshold,
                    "threshold": threshold,
                    "cooldown_remaining": round(rem, 2),
                    "reply": "",
                }

            eff_user_lang = self.resolve_language("user", user_lang=lang)
            slots = _select_combinatorial_slots(cfg, requested_lang=eff_user_lang, default_lang=eff_user_lang)
            combinatorial = False
            total_combos = 0
            if slots is not None:
                eff_lang, openings, middles, endings = slots
                chosen = self._compose_combinatorial(f"long_chat:{ctx}:{eff_lang}", openings, middles, endings)
                combinatorial = True
                total_combos = len(openings) * len(middles) * len(endings)
            else:
                eff_lang, pool = _select_lang_phrases(cfg, requested_lang=eff_user_lang, default_lang=eff_user_lang)
                chosen = self._pick_phrase(f"long_chat:{ctx}:{eff_lang}", pool)
                total_combos = len(pool)
            if not chosen:
                return {
                    "triggered": False,
                    "reason": "empty_pool",
                    "count": cur,
                    "threshold": threshold,
                    "cooldown_remaining": 0.0,
                    "reply": "",
                }

            reset_on_trigger = bool(cfg.get("reset_on_trigger", True))
            self._long_chat_counts[key] = 0 if reset_on_trigger else cur
            self._long_chat_last_fired[key] = ts

            fmt_ctx = _enrich_telemetry_context({"count": cur, "threshold": threshold}, user=user, context=ctx)
            reply = _safe_format(chosen, fmt_ctx)
            note_hit = self.pick_internal_note("long_chat_note", data={"count": cur, "threshold": threshold}, user=user, record=True)
            return {
                "triggered": True,
                "reason": "ok",
                "context": ctx,
                "scope_key": sk,
                "lang": eff_lang,
                "combinatorial": combinatorial,
                "combinations": total_combos,
                "count_before": cur,
                "count": self._long_chat_counts[key],
                "threshold": threshold,
                "cooldown_sec": cooldown_sec,
                "cooldown_blocked": False,
                "cooldown_remaining": cooldown_sec,
                "reply": reply,
                "internal_note": note_hit["note"] if note_hit else "",
                "internal_note_lang": note_hit["lang"] if note_hit else self.resolve_language("internal_note"),
            }

    def _compose_combinatorial(
        self,
        bucket: str,
        openings: list[str],
        middles: list[str],
        endings: list[str],
    ) -> str:
        """Assemble `random(openings) + ' ' + random(middles) + ' ' + random(endings)` without repeating back-to-back."""
        if not openings or not middles or not endings:
            return ""
        hist_max = max(4, int((self.config.get("defaults") or {}).get("history_size", 12) or 12))
        q = self._recent_by_bucket.get(bucket)
        if q is None or q.maxlen != hist_max:
            q = deque(q or (), maxlen=hist_max)
            self._recent_by_bucket[bucket] = q
        last = q[-1] if q else ""

        chosen = ""
        for _ in range(24):
            cand = f"{self._rng.choice(openings)} {self._rng.choice(middles)} {self._rng.choice(endings)}"
            if cand != last and cand not in q:
                chosen = cand
                break
        if not chosen:
            all_combos = [f"{o} {m} {e}" for o in openings for m in middles for e in endings]
            fresh = [c for c in all_combos if c != last and c not in q]
            fallback = [c for c in all_combos if c != last] or all_combos
            chosen = self._rng.choice(fresh or fallback)
        q.append(chosen)
        return chosen

    def compose_long_chat(
        self,
        *,
        context: str = "chat",
        lang: str = "",
        user: str = "",
    ) -> dict[str, Any] | None:
        """Compose a single `long_chat` reply via the 6x6x6 combinatorial builder without immediate repeats."""
        self._maybe_reload()
        with self._lock:
            ctx = self.normalize_context(context)
            cfg = self.config.get("long_chat")
            if not isinstance(cfg, dict) or not cfg.get("enabled", True):
                return None
            eff_user_lang = self.resolve_language("user", user_lang=lang)
            slots = _select_combinatorial_slots(cfg, requested_lang=eff_user_lang, default_lang=eff_user_lang)
            if slots is not None:
                eff_lang, openings, middles, endings = slots
                chosen = self._compose_combinatorial(f"long_chat:{ctx}:{eff_lang}", openings, middles, endings)
                combinatorial = True
                combos = len(openings) * len(middles) * len(endings)
            else:
                eff_lang, pool = _select_lang_phrases(cfg, requested_lang=eff_user_lang, default_lang=eff_user_lang)
                chosen = self._pick_phrase(f"long_chat:{ctx}:{eff_lang}", pool)
                combinatorial = False
                combos = len(pool)
            if not chosen:
                return None
            fmt_ctx = _enrich_telemetry_context(None, user=user, context=ctx)
            return {
                "context": ctx,
                "lang": eff_lang,
                "combinatorial": combinatorial,
                "combinations": combos,
                "reply": _safe_format(chosen, fmt_ctx),
            }

    @staticmethod
    def _state_block_stats(blk: Any) -> tuple[str, int]:
        if not isinstance(blk, dict):
            return "phrases", 0
        slots = _select_combinatorial_slots(blk, requested_lang="ru", default_lang="ru")
        if slots is not None:
            _, op, mid, end = slots
            return "combinatorial", len(op) * len(mid) * len(end)
        phrases = [p for p in (blk.get("phrases") or ()) if isinstance(p, str) and p.strip()]
        return "phrases", len(phrases)

    def _match_state_triggers_locked(self, compiled: dict[str, Any], text: str, nt: str) -> str:
        for kw, pat in compiled["keywords"]:
            if pat is None:
                if kw in nt:
                    return kw
            elif pat.search(nt):
                return kw
        for pat in compiled["patterns"]:
            m = pat.search(text) or pat.search(nt)
            if m:
                return m.group(0)
        return ""

    def has_local_state_trigger(
        self,
        text: str,
        *,
        context: str = "chat",
        block: str | None = None,
    ) -> str | None:
        """Fast read-only check (no cooldown mutation) for whether text matches `long_study_work` or `fatigue`."""
        if not text or not isinstance(text, str):
            return None
        self._maybe_reload()
        with self._lock:
            ctx = self.normalize_context(context)
            is_game = self.is_game_context(ctx)
            nt = _norm_text(text)
            if not nt:
                return None
            order = (block,) if block else ("long_study_work", "fatigue")
            for st_name in order:
                comp = self._compiled_state_blocks.get(st_name)
                if not comp:
                    continue
                if ctx not in comp["contexts"] or (comp["game_only"] and not is_game):
                    continue
                if self._match_state_triggers_locked(comp, text, nt):
                    return st_name
            return None

    def compose_state_block(
        self,
        block_name: str,
        *,
        context: str = "chat",
        lang: str = "",
        user: str = "",
        subject: str = "",
        domain: str = "",
    ) -> dict[str, Any] | None:
        """Compose a reply from `fatigue` or `long_study_work` (automatically uses 6x6x6 when slots are populated)."""
        self._maybe_reload()
        with self._lock:
            ctx = self.normalize_context(context)
            is_game = self.is_game_context(ctx)
            blk = self.config.get(block_name)
            if not isinstance(blk, dict) or not blk.get("enabled", True):
                return None
            raw_ctxs = blk.get("contexts")
            allowed_ctxs = (
                {self.normalize_context(str(c)) for c in raw_ctxs if str(c).strip()}
                if isinstance(raw_ctxs, list) and raw_ctxs
                else {"chat"}
            )
            if ctx not in allowed_ctxs or (bool(blk.get("game_only", False)) and not is_game):
                return None
            eff_user_lang = self.resolve_language("user", user_lang=lang)
            slots = _select_combinatorial_slots(blk, requested_lang=eff_user_lang, default_lang=eff_user_lang)
            if slots is not None:
                eff_lang, openings, middles, endings = slots
                chosen = self._compose_combinatorial(f"state:{block_name}:{ctx}:{eff_lang}", openings, middles, endings)
                combinatorial = True
                combos = len(openings) * len(middles) * len(endings)
            else:
                eff_lang, pool = _select_lang_phrases(blk, requested_lang=eff_user_lang, default_lang=eff_user_lang)
                chosen = self._pick_phrase(f"state:{block_name}:{ctx}:{eff_lang}", pool)
                combinatorial = False
                combos = len(pool)
            if not chosen:
                return None
            fmt_ctx = _enrich_telemetry_context(
                {"subject": subject or "", "domain": domain or ""},
                user=user,
                context=ctx,
            )
            return {
                "block": block_name,
                "context": ctx,
                "lang": eff_lang,
                "mode": "combinatorial" if combinatorial else "phrases",
                "combinatorial": combinatorial,
                "combinations": combos,
                "reply": _safe_format(chosen, fmt_ctx),
            }

    def match_state_block(
        self,
        block_name: str,
        text: str,
        *,
        context: str = "chat",
        lang: str = "",
        user: str = "",
        subject: str = "",
        domain: str = "",
        now: float | None = None,
        policy_decision: str = "allow",
        policy=None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Match and fire a `fatigue` or `long_study_work` block with policy, context, and cooldown checks."""
        if not force and (not text or not isinstance(text, str)):
            return None
        if policy_decision != "allow":
            return None

        self._maybe_reload()
        with self._lock:
            ctx = self.normalize_context(context)
            is_game = self.is_game_context(ctx)
            if not is_game and policy is not None and text:
                try:
                    if policy.assess(text).get("decision") != "allow":
                        return None
                except Exception:
                    return None

            comp = self._compiled_state_blocks.get(block_name)
            if not comp:
                return None
            if ctx not in comp["contexts"] or (comp["game_only"] and not is_game):
                return None

            matched_by = "llm_forced" if force else ""
            if not force:
                nt = _norm_text(text)
                if not nt:
                    return None
                matched_by = self._match_state_triggers_locked(comp, text, nt)
                if not matched_by:
                    return None

            ts = time.monotonic() if now is None else float(now)
            cd_key = (ctx, block_name)
            cd_sec = comp["cooldown_sec"]
            last_at = self._state_block_cooldowns.get(cd_key, -1e9)
            if cd_sec > 0.0 and last_at > -1e8 and (ts - last_at) < cd_sec:
                return None

            composed = self.compose_state_block(
                block_name,
                context=ctx,
                lang=lang,
                user=user,
                subject=subject,
                domain=domain,
            )
            if not composed:
                return None
            self._state_block_cooldowns[cd_key] = ts
            note_type = "fatigue_note" if block_name == "fatigue" else "study_work_note"
            note_hit = self.pick_internal_note(
                note_type,
                data={"subject": subject or matched_by, "domain": domain or block_name},
                user=user,
                record=True,
            )
            composed.update({
                "matched": matched_by,
                "cooldown_sec": cd_sec,
                "internal_note": note_hit["note"] if note_hit else "",
                "internal_note_lang": note_hit["lang"] if note_hit else self.resolve_language("internal_note"),
            })
            return composed

    def compose_ko_reply(
        self,
        *,
        context: str = "chat",
        user: str = "",
    ) -> dict[str, Any] | None:
        """Assemble a 6x6x6 Korean reply from `ko_constructor` without consecutive repeats."""
        self._maybe_reload()
        with self._lock:
            ctx = self.normalize_context(context)
            if self.is_game_context(ctx):
                return None
            cfg = self.config.get("ko_constructor")
            if not isinstance(cfg, dict) or not cfg.get("enabled", True):
                return None
            slots = _select_combinatorial_slots(cfg, requested_lang="ko", default_lang="ko")
            if slots is None:
                return None
            eff_lang, openings, middles, endings = slots
            chosen = self._compose_combinatorial(f"ko_constructor:{ctx}:{eff_lang}", openings, middles, endings)
            if not chosen:
                return None
            fmt_ctx = _enrich_telemetry_context(None, user=user, context=ctx)
            return {
                "context": ctx,
                "lang": eff_lang,
                "combinatorial": True,
                "combinations": len(openings) * len(middles) * len(endings),
                "reply": _safe_format(chosen, fmt_ctx),
            }

    def pick_ko_short_reply(
        self,
        situation: str,
        *,
        context: str = "chat",
    ) -> dict[str, Any] | None:
        """Pick a short Korean J reply for a situation (with translation, transliteration, tone, and dedup)."""
        aliases = {
            "ack": "ack",
            "confirm": "ack",
            "confirmed": "ack",
            "copy": "ack",
            "ok": "ack",
            "принято": "ack",
            "подтверждение": "ack",
            "fatigue": "fatigue_overload",
            "overload": "fatigue_overload",
            "fatigue_overload": "fatigue_overload",
            "tired": "fatigue_overload",
            "усталость": "fatigue_overload",
            "перегрузка": "fatigue_overload",
            "перегруз": "fatigue_overload",
            "warning": "warning_danger",
            "danger": "warning_danger",
            "alert": "warning_danger",
            "warning_danger": "warning_danger",
            "предупреждение": "warning_danger",
            "опасность": "warning_danger",
            "status": "status_ready",
            "ready": "status_ready",
            "status_ready": "status_ready",
            "статус": "status_ready",
            "готовность": "status_ready",
            "hold": "tactical_pause_hold",
            "pause": "tactical_pause_hold",
            "wait": "tactical_pause_hold",
            "tactical_pause_hold": "tactical_pause_hold",
            "пауза": "tactical_pause_hold",
            "удержание": "tactical_pause_hold",
            "ai_dry_sarcasm": "ai_dry_sarcasm",
            "systems_remark": "ai_dry_sarcasm",
            "sarcasm": "ai_dry_sarcasm",
            "dry_sarcasm": "ai_dry_sarcasm",
            "irony": "ai_dry_sarcasm",
            "glados": "ai_dry_sarcasm",
            "jarvis": "ai_dry_sarcasm",
            "сарказм": "ai_dry_sarcasm",
            "сухой_сарказм": "ai_dry_sarcasm",
            "ирония": "ai_dry_sarcasm",
            "ремарка": "ai_dry_sarcasm",
            "показать": "ai_dry_sarcasm",
        }
        self._maybe_reload()
        with self._lock:
            cfg = self.config.get("ko_short_replies")
            if not isinstance(cfg, dict) or not cfg.get("enabled", True):
                return None
            sits = cfg.get("situations")
            if not isinstance(sits, dict) or not sits:
                return None
            raw_key = _norm_text(situation).replace("-", "_").replace(" ", "_")
            canon = aliases.get(raw_key, raw_key if raw_key in sits else "")
            if not canon or canon not in sits:
                return None
            sblk = sits.get(canon)
            if not isinstance(sblk, dict):
                return None
            items = [it for it in (sblk.get("items") or ()) if isinstance(it, dict) and str(it.get("ko") or "").strip()]
            if not items:
                return None
            ko_pool = [str(it["ko"]).strip() for it in items]
            chosen_ko = self._pick_phrase(f"ko_short_replies:{canon}", ko_pool)
            picked = next((it for it in items if str(it.get("ko") or "").strip() == chosen_ko), items[0])
            return {
                "section": "ko_short_replies",
                "situation": canon,
                "title_ru": str(sblk.get("title_ru") or canon),
                "context": self.normalize_context(context),
                "lang": str(cfg.get("lang") or "ko").strip().lower() or "ko",
                "reply": str(picked.get("ko") or "").strip(),
                "ko": str(picked.get("ko") or "").strip(),
                "ru": str(picked.get("ru") or "").strip(),
                "romanization": str(picked.get("romanization") or "").strip(),
                "translit_ru": str(picked.get("translit_ru") or "").strip(),
                "tone": str(picked.get("tone") or "").strip(),
            }

    def item_label(self, item: str, lang: str = "ru") -> str:
        """Return localized Buckshot Roulette item name (`ru`, `ko`, `en`)."""
        key = _norm_text(item).replace(" ", "_")
        defaults = {
            "ru": {
                "magnifying_glass": "лупа",
                "cigarettes": "сигареты",
                "beer": "пиво",
                "handcuffs": "наручники",
                "handsaw": "пила",
            },
            "ko": {
                "magnifying_glass": "돋보기",
                "cigarettes": "담배",
                "beer": "맥주",
                "handcuffs": "수갑",
                "handsaw": "쇠톱",
            },
            "en": {
                "magnifying_glass": "magnifying glass",
                "cigarettes": "cigarettes",
                "beer": "beer",
                "handcuffs": "handcuffs",
                "handsaw": "hand saw",
            },
        }
        fallback_generic = {"ru": "предмет", "ko": "아이템", "en": "item"}
        eff_lang = str(lang or "ru").strip().lower()
        if eff_lang not in ("ru", "ko", "en"):
            eff_lang = "ru"
        self._maybe_reload()
        with self._lock:
            br_cfg = self.config.get("buckshot_roulette")
            labels = br_cfg.get("item_labels") if isinstance(br_cfg, dict) else None
            if isinstance(labels, dict):
                lang_map = labels.get(eff_lang)
                if isinstance(lang_map, dict) and key in lang_map and str(lang_map[key]).strip():
                    return str(lang_map[key]).strip()
        if key in defaults[eff_lang]:
            return defaults[eff_lang][key]
        return str(item or "").strip() or fallback_generic[eff_lang]

    def pick_buckshot_phrase(
        self,
        category: str,
        *,
        context: str = "buckshot_roulette",
        lang: str = "",
        audience: str = "user",
        user: str = "",
        data: dict[str, Any] | None = None,
        now: float | None = None,
        policy_decision: str = "allow",
        policy=None,
        text: str = "",
        respect_cooldown: bool = True,
    ) -> dict[str, Any] | None:
        """Pick a Buckshot Roulette line (`ru`/`ko`/`en`) with repeat protection and safety boundaries."""
        if policy_decision != "allow":
            return None
        cat_aliases = {
            "turn": "turn_start",
            "start": "turn_start",
            "turn_start": "turn_start",
            "odds": "odds_assessment",
            "chance": "odds_assessment",
            "chances": "odds_assessment",
            "odds_assessment": "odds_assessment",
            "item": "item_use",
            "use_item": "item_use",
            "item_use": "item_use",
            "risk": "risk_dilemma",
            "dilemma": "risk_dilemma",
            "risk_dilemma": "risk_dilemma",
            "shoot_opponent": "shoot_opponent",
            "opponent": "shoot_opponent",
            "shoot_self": "shoot_self",
            "self": "shoot_self",
            "end": "round_end",
            "finish": "round_end",
            "round_end": "round_end",
        }
        cat = cat_aliases.get(_norm_text(category).replace(" ", "_"), "")
        if not cat:
            return None

        self._maybe_reload()
        with self._lock:
            ctx = self.normalize_context(context)
            is_game = self.is_game_context(ctx)
            if not is_game and policy is not None and text:
                try:
                    if policy.assess(text).get("decision") != "allow":
                        return None
                except Exception:
                    return None

            cfg = self.config.get("buckshot_roulette")
            if not isinstance(cfg, dict) or not cfg.get("enabled", True):
                return None
            if bool(cfg.get("game_only", True)) and not is_game:
                return None

            raw_ctxs = cfg.get("contexts")
            allowed_ctxs = (
                {self.normalize_context(str(c)) for c in raw_ctxs if str(c).strip()}
                if isinstance(raw_ctxs, list) and raw_ctxs
                else {"buckshot_roulette"}
            )
            if ctx not in allowed_ctxs:
                return None

            if policy is not None and text:
                try:
                    if policy.assess(text).get("decision") != "allow":
                        return None
                except Exception:
                    return None

            target_lang = self.resolve_language(audience, user_lang=lang)
            branch = cfg.get(target_lang)
            eff_lang = target_lang
            if not isinstance(branch, dict):
                eff_lang = "ru" if isinstance(cfg.get("ru"), dict) else "ko"
                branch = cfg.get(eff_lang)
            if not isinstance(branch, dict):
                return None

            pool = [str(p).strip() for p in (branch.get(cat) or ()) if isinstance(p, str) and p.strip()]
            if not pool:
                return None

            ts = time.monotonic() if now is None else float(now)
            cd_sec = max(0.0, float(cfg.get("cooldown_sec", 12.0) or 0.0))
            cd_key = (ctx, f"buckshot_roulette:{cat}")
            last_at = self._event_cooldowns.get(cd_key, -1e9)
            if respect_cooldown and cd_sec > 0.0 and last_at > -1e8 and (ts - last_at) < cd_sec:
                return None

            chosen = self._pick_phrase(f"buckshot_roulette:{eff_lang}:{cat}", pool)
            if not chosen:
                return None
            self._event_cooldowns[cd_key] = ts
            merged_data = dict(data) if isinstance(data, dict) else {}
            if "item_label" not in merged_data or not str(merged_data.get("item_label") or "").strip():
                if merged_data.get("item") or cat == "item_use":
                    merged_data["item_label"] = self.item_label(str(merged_data.get("item") or ""), eff_lang)
            fmt_ctx = _enrich_telemetry_context(merged_data or None, user=user, context=ctx)
            return {
                "section": "buckshot_roulette",
                "category": cat,
                "context": ctx,
                "lang": eff_lang,
                "cooldown_sec": cd_sec,
                "reply": _safe_format(chosen, fmt_ctx),
            }

    def match_fatigue(self, text: str, **kwargs) -> dict[str, Any] | None:
        return self.match_state_block("fatigue", text, **kwargs)

    def match_long_study_work(self, text: str, **kwargs) -> dict[str, Any] | None:
        return self.match_state_block("long_study_work", text, **kwargs)

    def match_wellbeing_or_study(self, text: str, **kwargs) -> dict[str, Any] | None:
        """Check `long_study_work` first (more specific), then `fatigue`."""
        return self.match_long_study_work(text, **kwargs) or self.match_fatigue(text, **kwargs)

    def pick_internal_note(
        self,
        note_type: str = "shift_note",
        *,
        lang: str | None = None,
        data: dict[str, Any] | None = None,
        user: str = "",
        record: bool = True,
    ) -> dict[str, Any] | None:
        """Build an internal note in the bot's native language (`ko` for J)."""
        self._maybe_reload()
        with self._lock:
            block = self.config.get("internal_notes")
            if not isinstance(block, dict) or not block.get("enabled", True):
                return None
            entries = block.get("entries")
            if not isinstance(entries, dict) or not entries:
                return None
            key = (note_type or "shift_note").strip()
            entry = entries.get(key) or entries.get("shift_note")
            if not isinstance(entry, dict):
                return None
            target_lang = self.resolve_language("internal_note", native_lang=(lang or str(entry.get("lang") or block.get("lang") or "")))
            eff_lang, pool = _select_lang_phrases(entry, requested_lang=target_lang, default_lang=target_lang)
            chosen = self._pick_phrase(f"internal_note:{key}:{eff_lang}", pool)
            if not chosen:
                return None
            fmt_ctx = _enrich_telemetry_context(data, user=user, context="chat")
            note_text = _safe_format(chosen, fmt_ctx)
            rec = {
                "type": key,
                "lang": eff_lang,
                "note": note_text,
                "ts": round(time.time(), 3),
            }
            if record:
                self._internal_notes_log.append(rec)
            return rec

    def recent_internal_notes(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            lim = max(1, int(limit))
            return [dict(x) for x in list(self._internal_notes_log)[-lim:]]

    def _pick_phrase(self, bucket: str, pool: list[str]) -> str:
        if not pool:
            return ""
        if len(pool) == 1:
            return pool[0]
        hist_max = max(2, int((self.config.get("defaults") or {}).get("history_size", 12) or 12))
        q = self._recent_by_bucket.get(bucket)
        if q is None or q.maxlen != hist_max:
            q = deque(q or (), maxlen=hist_max)
            self._recent_by_bucket[bucket] = q
        last = q[-1] if q else ""
        fresh = [p for p in pool if p not in q]
        candidates = fresh or [p for p in pool if p != last] or pool
        chosen = self._rng.choice(candidates)
        q.append(chosen)
        return chosen

    def match_topic(
        self,
        text: str,
        *,
        context: str = "chat",
        lang: str = "ru",
        user: str = "",
        now: float | None = None,
        policy_decision: str = "allow",
        policy=None,
    ) -> dict[str, Any] | None:
        """Match a configurable topic/keyword reply respecting context, cooldowns, and safety policy."""
        if not text or not isinstance(text, str):
            return None
        if policy_decision != "allow":
            return None

        self._maybe_reload()
        with self._lock:
            ctx = self.normalize_context(context)
            is_game = self.is_game_context(ctx)

            # Hard safety guard in non-game contexts: policy always overrides phrase triggers
            if not is_game and policy is not None:
                try:
                    if policy.assess(text).get("decision") != "allow":
                        return None
                except Exception:
                    return None

            nt = _norm_text(text)
            if not nt:
                return None

            ts = time.monotonic() if now is None else float(now)
            for topic in self._compiled_topics:
                if ctx not in topic["contexts"]:
                    continue
                if topic["game_only"] and not is_game:
                    continue

                matched_by = ""
                for kw, pat in topic["keywords"]:
                    if pat is None:
                        if kw in nt:
                            matched_by = kw
                            break
                    elif pat.search(nt):
                        matched_by = kw
                        break
                if not matched_by:
                    for pat in topic["patterns"]:
                        m = pat.search(text) or pat.search(nt)
                        if m:
                            matched_by = m.group(0)
                            break
                if not matched_by:
                    continue

                cd_key = (ctx, topic["id"])
                cd_sec = topic["cooldown_sec"]
                last_at = self._topic_cooldowns.get(cd_key, -1e9)
                if cd_sec > 0.0 and (ts - last_at) < cd_sec:
                    return None

                default_lang = str((self.config.get("defaults") or {}).get("lang") or "ru").strip().lower()
                eff_lang, pool = _select_lang_phrases(topic, requested_lang=lang, default_lang=default_lang)
                raw_reply = self._pick_phrase(f"topic:{ctx}:{topic['id']}:{eff_lang}", pool)
                if not raw_reply:
                    return None
                self._topic_cooldowns[cd_key] = ts
                fmt_ctx = _enrich_telemetry_context(None, user=user, context=ctx)
                return {
                    "id": topic["id"],
                    "context": ctx,
                    "lang": eff_lang,
                    "matched": matched_by,
                    "reply": _safe_format(raw_reply, fmt_ctx),
                }
            return None

    def _lookup_event_entry(self, etype: str, ctx: str) -> tuple[dict[str, Any] | None, str]:
        events = self.config.get("events")
        if not isinstance(events, dict):
            return None, ""
        ctx_bank = events.get(ctx)
        if isinstance(ctx_bank, dict) and etype in ctx_bank:
            return ctx_bank[etype], ctx
        common_bank = events.get("common")
        if isinstance(common_bank, dict) and etype in common_bank:
            return common_bank[etype], "common"
        return None, ""

    def match_event(
        self,
        etype: str,
        *,
        context: str = "l4d2",
        data: dict[str, Any] | None = None,
        user: str = "",
        lang: str | None = None,
        now: float | None = None,
        respect_cooldown: bool = True,
    ) -> dict[str, Any] | None:
        """Return a `j_phrases.json` reply for a gameplay event respecting context, language, and cooldown."""
        ev = (etype or "").strip()
        if not ev:
            return None

        self._maybe_reload()
        with self._lock:
            ctx = self.normalize_context(context)
            is_game = self.is_game_context(ctx)
            raw_entry, source_ctx = self._lookup_event_entry(ev, ctx)
            if raw_entry is None:
                return None

            if isinstance(raw_entry, list):
                entry: dict[str, Any] = {"phrases": raw_entry}
            elif isinstance(raw_entry, dict):
                entry = raw_entry
            else:
                return None

            if not entry.get("enabled", True):
                return None

            game_only = bool(entry.get("game_only", True))
            if game_only and not is_game:
                return None

            defaults = self.config.get("defaults") or {}
            default_lang = str(defaults.get("lang") or "ru").strip().lower()
            eff_lang, phrases = _select_lang_phrases(entry, requested_lang=lang, default_lang=default_lang)

            # Stub entry (e.g. special infected without mandatory copy) — stay silent without error
            if bool(entry.get("stub", False)) or not phrases:
                return {
                    "event": ev,
                    "context": ctx,
                    "source": source_ctx,
                    "lang": eff_lang,
                    "reply": "",
                    "stub": True,
                    "cooldown_blocked": False,
                    "suppress_on_cooldown": True,
                }

            is_rare = bool(entry.get("rare", False))
            default_cd = float(defaults.get("rare_event_cooldown_sec" if is_rare else "event_cooldown_sec", 18.0) or 0.0)
            try:
                cd_sec = max(0.0, float(entry.get("cooldown_sec", default_cd)))
            except (TypeError, ValueError):
                cd_sec = default_cd
            suppress_on_cd = bool(entry.get("suppress_on_cooldown", True))

            ts = time.monotonic() if now is None else float(now)
            cd_key = (ctx, ev)
            last_at = self._event_cooldowns.get(cd_key, -1e9)
            if respect_cooldown and cd_sec > 0.0 and (ts - last_at) < cd_sec:
                return {
                    "event": ev,
                    "context": ctx,
                    "source": source_ctx,
                    "lang": eff_lang,
                    "reply": "",
                    "stub": False,
                    "cooldown_blocked": True,
                    "suppress_on_cooldown": suppress_on_cd,
                }

            chosen = self._pick_phrase(f"event:{ctx}:{ev}:{eff_lang}", phrases)
            if not chosen:
                return None
            self._event_cooldowns[cd_key] = ts
            fmt_ctx = _enrich_telemetry_context(data, user=user, context=ctx)
            return {
                "event": ev,
                "context": ctx,
                "source": source_ctx,
                "lang": eff_lang,
                "reply": _safe_format(chosen, fmt_ctx),
                "stub": False,
                "cooldown_blocked": False,
                "suppress_on_cooldown": suppress_on_cd,
            }

    @staticmethod
    def _conditions_match(conditions: dict[str, Any], ctx: _SafeFormatDict) -> bool:
        for cond_key, expected in conditions.items():
            if cond_key.endswith("_min"):
                field = cond_key[:-4]
                actual = _to_float(ctx.get(field))
                bound = _to_float(expected)
                if actual is None or bound is None or actual < bound:
                    return False
            elif cond_key.endswith("_max"):
                field = cond_key[:-4]
                actual = _to_float(ctx.get(field))
                bound = _to_float(expected)
                if actual is None or bound is None or actual > bound:
                    return False
            elif cond_key.endswith("_eq"):
                field = cond_key[:-3]
                if _norm_text(str(ctx.get(field, ""))) != _norm_text(str(expected)):
                    return False
            elif cond_key.endswith("_in"):
                field = cond_key[:-3]
                if not isinstance(expected, (list, tuple, set)):
                    return False
                allowed = {_norm_text(str(x)) for x in expected}
                if _norm_text(str(ctx.get(field, ""))) not in allowed:
                    return False
            else:
                if _norm_text(str(ctx.get(cond_key, ""))) != _norm_text(str(expected)):
                    return False
        return True

    def evaluate_telemetry(
        self,
        data: dict[str, Any] | None,
        *,
        context: str = "l4d2",
        user: str = "",
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Evaluate telemetry rules from `j_phrases.json` and return a rare event/reply (games only)."""
        if not isinstance(data, dict) or not data:
            return None
        self._maybe_reload()
        with self._lock:
            ctx = self.normalize_context(context)
            if not self.is_game_context(ctx):
                return None
            fmt_ctx = _enrich_telemetry_context(data, user=user, context=ctx)
            for rule in self._compiled_rules:
                if ctx not in rule["contexts"]:
                    continue
                if not self._conditions_match(rule["conditions"], fmt_ctx):
                    continue
                hit = self.match_event(rule["event"], context=ctx, data=fmt_ctx, user=user, now=now, respect_cooldown=True)
                if hit and hit.get("reply"):
                    hit["rule_id"] = rule["id"]
                    return hit
            return None

    def pick_dialog_phrase(
        self,
        category: str,
        *,
        context: str = "chat",
        tone: str = "mid",
        state: str = "",
        stress: float | None = None,
        chaos: float | None = None,
        resting: bool = False,
        after_harsh: bool = False,
        include_soft_apology: bool = False,
        lang: str = "ru",
        user: str = "",
        policy_decision: str = "allow",
        policy=None,
        text: str = "",
    ) -> dict[str, Any] | None:
        """Pick a greeting (`greetings`) or farewell (`farewells`) by tone and mood/stress
        with consecutive-repeat protection and non-game safety enforcement."""
        if policy_decision != "allow":
            return None
        cat_raw = _norm_text(category)
        cat = {
            "greet": "greetings",
            "greeting": "greetings",
            "greetings": "greetings",
            "bye": "farewells",
            "farewell": "farewells",
            "farewells": "farewells",
        }.get(cat_raw, "")
        if not cat:
            return None

        self._maybe_reload()
        with self._lock:
            ctx = self.normalize_context(context)
            is_game = self.is_game_context(ctx)

            # Core safety boundaries remain immutable for all users
            if not is_game and policy is not None and text:
                try:
                    if policy.assess(text).get("decision") != "allow":
                        return None
                except Exception:
                    return None

            block = self.config.get(cat)
            if not isinstance(block, dict) or not block.get("enabled", True):
                return None

            raw_ctxs = block.get("contexts")
            if isinstance(raw_ctxs, list) and raw_ctxs:
                allowed_ctxs = {self.normalize_context(str(c)) for c in raw_ctxs if str(c).strip()}
            else:
                allowed_ctxs = {"chat"}
            if ctx not in allowed_ctxs:
                return None
            if bool(block.get("game_only", False)) and not is_game:
                return None

            variants = block.get("variants")
            if not isinstance(variants, dict) or not variants:
                return None

            eff_state = _resolve_dialog_state(
                state=state,
                stress=stress,
                chaos=chaos,
                resting=resting,
                after_harsh=after_harsh,
            )
            variant_entry = variants.get(eff_state)
            if not isinstance(variant_entry, dict):
                eff_state = "calm"
                variant_entry = variants.get("calm")
            if not isinstance(variant_entry, dict):
                return None

            tn = _norm_text(tone)
            if tn not in ("cold", "mid", "warm"):
                tn = "mid"
            default_lang = str((self.config.get("defaults") or {}).get("lang") or "ru").strip().lower()
            eff_lang, pool = _select_dialog_variant_phrases(
                variant_entry,
                tone=tn,
                requested_lang=lang or default_lang,
                default_lang=default_lang,
            )
            if not pool:
                return None

            bucket = f"dialog:{cat}:{ctx}:{eff_state}:{tn}:{eff_lang}"
            raw_reply = self._pick_phrase(bucket, pool)
            if not raw_reply:
                return None

            fmt_ctx = _enrich_telemetry_context(None, user=user, context=ctx)
            reply = _safe_format(raw_reply, fmt_ctx)

            is_harsh = eff_state in ("strained", "overload", "panic")
            soft_added = False
            if include_soft_apology and (is_harsh or tn == "cold") and eff_state != "after_harsh":
                soft_block = block.get("soft_apology_followup")
                if isinstance(soft_block, dict) and soft_block.get("enabled", True):
                    s_lang, s_pool = _select_lang_phrases(
                        soft_block,
                        requested_lang=lang or default_lang,
                        default_lang=default_lang,
                    )
                    soft_line = self._pick_phrase(f"dialog:{cat}:soft_apology:{s_lang}", s_pool)
                    if soft_line:
                        reply = f"{reply} {_safe_format(soft_line, fmt_ctx)}"
                        soft_added = True

            return {
                "category": cat,
                "context": ctx,
                "state": eff_state,
                "tone": tn,
                "lang": eff_lang,
                "is_harsh": is_harsh,
                "after_harsh": eff_state == "after_harsh",
                "soft_apology_added": soft_added,
                "reply": reply,
            }

    def pick_greeting(self, **kwargs) -> dict[str, Any] | None:
        return self.pick_dialog_phrase("greetings", **kwargs)

    def pick_farewell(self, **kwargs) -> dict[str, Any] | None:
        return self.pick_dialog_phrase("farewells", **kwargs)

    def pick_soft_apology(
        self,
        category: str = "greetings",
        *,
        context: str = "chat",
        lang: str = "ru",
        user: str = "",
    ) -> dict[str, Any] | None:
        """Pick a standalone soft apology after a harsh line without consecutive repeats."""
        cat = "farewells" if _norm_text(category) in ("bye", "farewell", "farewells") else "greetings"
        self._maybe_reload()
        with self._lock:
            ctx = self.normalize_context(context)
            block = self.config.get(cat)
            if not isinstance(block, dict):
                return None
            soft_block = block.get("soft_apology_followup")
            if not isinstance(soft_block, dict) or not soft_block.get("enabled", True):
                return None
            default_lang = str((self.config.get("defaults") or {}).get("lang") or "ru").strip().lower()
            eff_lang, pool = _select_lang_phrases(soft_block, requested_lang=lang or default_lang, default_lang=default_lang)
            chosen = self._pick_phrase(f"dialog:{cat}:soft_apology:{eff_lang}", pool)
            if not chosen:
                return None
            fmt_ctx = _enrich_telemetry_context(None, user=user, context=ctx)
            return {
                "category": cat,
                "context": ctx,
                "lang": eff_lang,
                "reply": _safe_format(chosen, fmt_ctx),
            }

    def status(self) -> dict[str, Any]:
        with self._lock:
            events = self.config.get("events") if isinstance(self.config.get("events"), dict) else {}
            g_vars = (self.config.get("greetings") or {}).get("variants") if isinstance(self.config.get("greetings"), dict) else {}
            f_vars = (self.config.get("farewells") or {}).get("variants") if isinstance(self.config.get("farewells"), dict) else {}
            lc = self.config.get("long_chat") if isinstance(self.config.get("long_chat"), dict) else {}
            fat_mode, fat_combos = self._state_block_stats(self.config.get("fatigue"))
            lsw_mode, lsw_combos = self._state_block_stats(self.config.get("long_study_work"))
            ko_mode, ko_combos = self._state_block_stats(self.config.get("ko_constructor"))
            br_cfg = self.config.get("buckshot_roulette") if isinstance(self.config.get("buckshot_roulette"), dict) else {}
            br_langs = sorted(k for k in ("ru", "ko") if isinstance(br_cfg.get(k), dict))
            defaults = self.config.get("defaults") if isinstance(self.config.get("defaults"), dict) else {}
            return {
                "path": str(self.path),
                "loaded": self._loaded_mtime >= 0.0,
                "error": self.error,
                "version": self.config.get("version", 1),
                "user_lang": self.resolve_language("user"),
                "native_lang": self.resolve_language("internal_note"),
                "topics": len(self._compiled_topics),
                "telemetry_rules": len(self._compiled_rules),
                "event_contexts": sorted(events.keys()),
                "greetings_variants": sorted(g_vars.keys()) if isinstance(g_vars, dict) else [],
                "farewells_variants": sorted(f_vars.keys()) if isinstance(f_vars, dict) else [],
                "long_chat_threshold": int(lc.get("message_threshold", defaults.get("long_chat_threshold", 20)) or 20),
                "long_chat_cooldown_sec": float(lc.get("cooldown_sec", defaults.get("long_chat_cooldown_sec", 300.0)) or 300.0),
                "long_chat_combinations": (
                    len(lc.get("openings") or ()) * len(lc.get("middles") or ()) * len(lc.get("endings") or ())
                    if all(isinstance(lc.get(k), list) and lc.get(k) for k in ("openings", "middles", "endings"))
                    else len(lc.get("phrases") or ())
                ),
                "fatigue_mode": fat_mode,
                "fatigue_combinations": fat_combos,
                "long_study_work_mode": lsw_mode,
                "long_study_work_combinations": lsw_combos,
                "ko_constructor_mode": ko_mode,
                "ko_constructor_combinations": ko_combos,
                "buckshot_roulette_langs": br_langs,
                "internal_notes_logged": len(self._internal_notes_log),
            }
