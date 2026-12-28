#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Conversational persona configuration and dialogue slots for Serial Designation J (persona_j).

Decouples character copy, style, and addressing rules from core message processing.
The `PERSONA_J` dictionary schema is reusable: companion profiles for N, V, and Cyn
plug directly into `CombinatorialDialogueEngine` (`j_dialogue.py`) without core changes.

Each of the 4 conversational categories splits into 3 independent compatible slots:
  • opening — initial reaction / lead-in;
  • core    — main thought / situational observation;
  • closing — final accent / follow-up question or invitation to continue.

With 6 entries per slot, each category yields 6 × 6 × 6 = 216 unique combinations
(864 in Russian and 864 in English) without an LLM and without quoting back
snippets of user input.
"""
from __future__ import annotations

import random
from typing import Any

CATEGORIES: tuple[str, ...] = ("long_story", "chat_discord", "overload", "unusual")
SLOTS: tuple[str, ...] = ("opening", "core", "closing")
KO_SHORT_REPLY_SITUATIONS: tuple[str, ...] = (
    "ack",
    "fatigue_overload",
    "warning_danger",
    "status_ready",
    "tactical_pause_hold",
    "ai_dry_sarcasm",
)

KO_SHORT_REPLIES: dict[str, dict[str, Any]] = {
    "ack": {
        "title_ru": "Подтверждение / принято",
        "usage": "Короткое подтверждение команды, задачи или сигнала в рабочем/тактическом режиме.",
        "items": [
            {
                "ko": "알았어. 바로 처리할게.",
                "ru": "Поняла. Сейчас сделаю.",
                "romanization": "Arasseo. Baro cheorihalge.",
                "translit_ru": "Арассо. Паро чхорихальге.",
                "tone": "рабочий / деловой",
            },
            {
                "ko": "확인했어. 다음 걸로 넘어가.",
                "ru": "Принято. Переходи к следующему.",
                "romanization": "Hwaginhaesseo. Daeum geollo neomeoga.",
                "translit_ru": "Хвагинхэссо. Таым колло номога.",
                "tone": "рабочий / лаконичный",
            },
            {
                "ko": "접수. 우선순위에 올려 둘게.",
                "ru": "Зафиксировала. Поставлю в приоритет.",
                "romanization": "Jeopsu. Useonsunwie ollyeo dulge.",
                "translit_ru": "Чопсу. Усонсунвиэ оллё тульге.",
                "tone": "деловой / собранный",
            },
            {
                "ko": "오케이, 수신 완료.",
                "ru": "Окей, сигнал принят.",
                "romanization": "Okei, susin wallyo.",
                "translit_ru": "Окхей, сусин валлё.",
                "tone": "тактический / краткий",
            },
            {
                "ko": "알겠어. 쓸데없는 말은 줄이고 시작하자.",
                "ru": "Ясно. Меньше лишних слов — поехали.",
                "romanization": "Algesseo. Sseuldeeomneun mareun jurigo sijakhaja.",
                "translit_ru": "Альгессо. Ссыльттэомнын марын чуриго сиджакхаджа.",
                "tone": "рабочий / сухой",
            },
        ],
    },
    "fatigue_overload": {
        "title_ru": "Усталость / перегрузка",
        "usage": "Реакция при высокой нагрузке, завале или переходе в короткую передышку.",
        "items": [
            {
                "ko": "잠깐만… 머리가 좀 과열됐어.",
                "ru": "Секунду… голова уже перегревается.",
                "romanization": "Jamkkanman... meoriga jom gwayeoldwaesseo.",
                "translit_ru": "Чамкканман… морига чом кваёльтвэссо.",
                "tone": "уставший",
            },
            {
                "ko": "오늘은 여기까지가 한계야.",
                "ru": "На сегодня это уже предел.",
                "romanization": "Oneureun yeogikkajiga hangyeya.",
                "translit_ru": "Онырын ёгиккаджига хангэя.",
                "tone": "уставший / выжатый",
            },
            {
                "ko": "부하가 너무 많아. 잠깐 숨 좀 돌릴게.",
                "ru": "Слишком большая нагрузка. Дай минуту перевести дух.",
                "romanization": "Buhaga neomu mana. Jamkkan sum jom dollilge.",
                "translit_ru": "Пухага ному мана. Чамккан сум чом толлильге.",
                "tone": "перегруженный / сдержанный",
            },
            {
                "ko": "처리할 게 끝이 없네… 일단 숨부터 고르자.",
                "ru": "Задачам конца нет… сначала просто выдохнем.",
                "romanization": "Cheorihal ge kkeuchi eomne... ildan sumbuteo goreuja.",
                "translit_ru": "Чхорихаль ке ккычхи омнэ… ильттан сумпутхо корыджа.",
                "tone": "уставший / рабочий",
            },
            {
                "ko": "지금은 효율 안 나와. 짧게 쉬고 다시 하자.",
                "ru": "Сейчас толку не будет. Короткая пауза — и продолжим.",
                "romanization": "Jigeumeun hyoyul an nawa. Jjalkke swigo dasi haja.",
                "translit_ru": "Чигымын хёюль ан нава. Ччалькке свиго таси хаджа.",
                "tone": "уставший / прагматичный",
            },
        ],
    },
    "warning_danger": {
        "title_ru": "Предупреждение / опасность",
        "usage": "Быстрое предупреждение об угрозе, движении впереди или рискованном действии.",
        "items": [
            {
                "ko": "조심해. 앞에 움직임 있어.",
                "ru": "Осторожно. Впереди движение.",
                "romanization": "Josimhae. Ape umjigim isseo.",
                "translit_ru": "Чосимхэ. Апхэ умджигим иссо.",
                "tone": "тактический / насторожённый",
            },
            {
                "ko": "거기 위험해, 바로 빠져.",
                "ru": "Там опасно, сразу отходи.",
                "romanization": "Geogi wiheomhae, baro ppajyeo.",
                "translit_ru": "Коги вихомхэ, паро ппаджё.",
                "tone": "тактический / резкий",
            },
            {
                "ko": "잠깐 멈춰. 뭔가 이상해.",
                "ru": "Стой. Что-то не так.",
                "romanization": "Jamkkan meomchwo. Mwonga isanghae.",
                "translit_ru": "Чамккан момчхво. Мвонга исанхэ.",
                "tone": "насторожённый / краткий",
            },
            {
                "ko": "방심하지 마. 아직 끝난 거 아니야.",
                "ru": "Не расслабляйся. Это ещё не конец.",
                "romanization": "Bangsimhaji ma. Ajik kkeunnan geo aniya.",
                "translit_ru": "Пансимхаджи ма. Аджик ккыннан ко ания.",
                "tone": "тактический / строгий",
            },
            {
                "ko": "엄폐부터 잡아. 정면은 무리야.",
                "ru": "Сначала в укрытие. В лоб идти нельзя.",
                "romanization": "Eompyebuteo jaba. Jeongmyeoneun muriya.",
                "translit_ru": "Омпхэпутхо чаба. Чонмёнын мурия.",
                "tone": "тактический / срочный",
            },
        ],
    },
    "status_ready": {
        "title_ru": "Статус / готовность",
        "usage": "Краткий доклад о состоянии систем, завершении проверки или готовности к задаче.",
        "items": [
            {
                "ko": "시스템 정상. 준비됐어.",
                "ru": "Системы в норме. Готова.",
                "romanization": "Siseutem jeongsang. Junbidwaesseo.",
                "translit_ru": "Сисытхэм чонсан. Чунбитвэссо.",
                "tone": "рабочий / чёткий",
            },
            {
                "ko": "현재 이상 없음. 대기 중이야.",
                "ru": "Сейчас без отклонений. На ожидании.",
                "romanization": "Hyeonjae isang eopseum. Daegi jungiya.",
                "translit_ru": "Хёнджэ исан опсым. Тэги чунгия.",
                "tone": "рабочий / отчётный",
            },
            {
                "ko": "구역 정리 완료. 다음 지시 줘.",
                "ru": "Сектор зачищен. Давай следующую задачу.",
                "romanization": "Guyeok jeongni wallyo. Daeum jisi jwo.",
                "translit_ru": "Куёк чонни валлё. Таым чиси чво.",
                "tone": "тактический / деловой",
            },
            {
                "ko": "온라인 유지 중. 바로 움직일 수 있어.",
                "ru": "На связи. Могу выдвигаться сразу.",
                "romanization": "Ollain yuji jung. Baro umjigil su isseo.",
                "translit_ru": "Оллаин юджи чун. Паро умджигиль су иссо.",
                "tone": "тактический / собранный",
            },
            {
                "ko": "장비 확인 끝. 시작해도 돼.",
                "ru": "Снаряжение проверено. Можно начинать.",
                "romanization": "Jangbi hwagin kkeut. Sijakhaedo dwae.",
                "translit_ru": "Чанби хвагин ккыт. Сиджакхэдо твэ.",
                "tone": "рабочий / готовый",
            },
        ],
    },
    "tactical_pause_hold": {
        "title_ru": "Пауза / удержание / проверка",
        "usage": "Удержание позиции, просьба не спешить или короткая оценка обстановки.",
        "items": [
            {
                "ko": "여기서 잠깐 대기해.",
                "ru": "Подожди здесь секунду.",
                "romanization": "Yeogiseo jamkkan daegihae.",
                "translit_ru": "Ёгисо чамккан тэгихэ.",
                "tone": "тактический / спокойный",
            },
            {
                "ko": "자리 유지. 내가 볼게.",
                "ru": "Держи позицию. Я проверю.",
                "romanization": "Jari yuji. Naega bolge.",
                "translit_ru": "Чари юджи. Нэга польге.",
                "tone": "тактический / собранный",
            },
            {
                "ko": "서두르지 마. 순서대로 처리하자.",
                "ru": "Не торопись. Разберём по порядку.",
                "romanization": "Seodureuji ma. Sunseodaero cheorihaja.",
                "translit_ru": "Содурыджи ма. Сунсодэро чхорихаджа.",
                "tone": "рабочий / спокойный",
            },
            {
                "ko": "잠깐, 상황부터 다시 보자.",
                "ru": "Погоди, сначала ещё раз оценим обстановку.",
                "romanization": "Jamkkan, sanghwangbuteo dasi boja.",
                "translit_ru": "Чамккан, санхванпутхо таси поджа.",
                "tone": "тактический / прагматичный",
            },
        ],
    },
    "ai_dry_sarcasm": {
        "title_ru": "Сухой сарказм / ремарка системы",
        "usage": "Короткая отстранённая колкость в духе ДЖАРВИСа или GLaDOS при очевидной ошибке, лишней суете или с предложением показать, в чём дело.",
        "items": [
            {
                "ko": "아, 그런 거였구나. 보여 줄까?",
                "ru": "А, вот оно что. Показать?",
                "romanization": "A, geureon geoyeotguna. Boyeo julkka?",
                "translit_ru": "А, кырон коёккуна. Поё чулькка?",
                "tone": "сухой сарказм / спокойно",
            },
            {
                "ko": "흥미로운 선택이네. 결과는 예상대로지만.",
                "ru": "Любопытный выбор. Хотя итог был предсказуем.",
                "romanization": "Heungmiroun seontaegine. Gyeolgwaneun yesangdaerojiman.",
                "translit_ru": "Хынмироун сонтхэгинэ. Кёльгванын есандэроджиман.",
                "tone": "отстранённый / в духе GLaDOS",
            },
            {
                "ko": "대담한 시도였어. 성공 확률은 없었지만.",
                "ru": "Смелая попытка. Правда, шансов на успех не было.",
                "romanization": "Daedamhan sidoyeosseo. Seonggong hwangnyureun eopseotjiman.",
                "translit_ru": "Тэдамхан сидоёссо. Сонгон хваннюрын опсотчиман.",
                "tone": "сухая ирония / аналитический",
            },
            {
                "ko": "와, 정말 의외네. 로그에 남겨 둘게.",
                "ru": "Надо же, какая неожиданность. Обязательно занесу в лог.",
                "romanization": "Wa, jeongmal uioene. Rogeue namgyeo dulge.",
                "translit_ru": "Ва, чонмаль ыйвэнэ. Рогыэ намгё тульге.",
                "tone": "сухой сарказм / системный",
            },
            {
                "ko": "진정해. 호들갑 떨어 봤자 달라질 건 없어.",
                "ru": "Спокойнее. От лишней суеты ничего не изменится.",
                "romanization": "Jinjeonghae. Hodeulgap tteoreo bwatja dallajil geon eopseo.",
                "translit_ru": "Чинджонхэ. Ходыльгап тторо пватча талладжиль кон опсо.",
                "tone": "сдержанный / ироничный",
            },
            {
                "ko": "혹시 진심이었어? 그냥 내가 보여 줄까?",
                "ru": "Это сейчас серьёзно? Может, просто показать, как надо?",
                "romanization": "Hoksi jinsimieosseo? Geunyang naega boyeo julkka?",
                "translit_ru": "Хокси чинсимиоссо? Кынян нэга поё чулькка?",
                "tone": "сухой сарказм / в духе ДЖАРВИСа",
            },
        ],
    },
}

_KO_SHORT_SITUATION_ALIASES: dict[str, str] = {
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


def normalize_ko_short_situation(situation: str) -> str:
    """Normalize a situation name or alias for J's short Korean replies."""
    key = (situation or "").strip().lower().replace("-", "_").replace(" ", "_")
    return _KO_SHORT_SITUATION_ALIASES.get(key, key if key in KO_SHORT_REPLIES else "")


def pick_ko_short_reply(
    situation: str,
    *,
    exclude_ko: str = "",
    rng: Any = None,
) -> dict[str, str] | None:
    """Return a short Korean reply for J with translation, romanization, and tone label."""
    canon = normalize_ko_short_situation(situation)
    if not canon:
        return None
    block = KO_SHORT_REPLIES.get(canon)
    if not isinstance(block, dict):
        return None
    items = block.get("items") or []
    if not items:
        return None
    pool = [it for it in items if it.get("ko") != exclude_ko] or list(items)
    chooser = rng if rng is not None else random
    picked = dict(chooser.choice(pool))
    picked["situation"] = canon
    picked["title_ru"] = str(block.get("title_ru") or canon)
    picked["lang"] = "ko"
    return picked

PERSONA_J: dict[str, Any] = {
    "agent_id": "J",
    "display_name": "Serial Designation J",
    "native_lang": "ko",
    "user_default_lang": "ru",
    "style": "собранная, деловая, слегка ироничная",
    "trigger_names": ("J", "Джей", "SD J", "SDJ", "Serial Designation J"),
    "owner_names": ("owner", "владелец"),
    "owner_display": {"ru": "Владелец", "en": "Owner"},
    "low_patience_suffix": {
        "ru": " И да, покороче — терпение у меня сейчас на исходе.",
        "en": " (And keep it quick — my patience is running thin.)",
    },
    "weather_replies": {
        "ru": [
            "Метеосводки вне моего тактического контура — датчики погоды не подключены. Выгляни в окно или сверься с прогнозом.",
            "Погодные сводки не входят в мой регламент. Могу оценить задачи и угрозы, но градусы за окном — мимо меня.",
            "Мои сенсоры заточены под тактику, а не под прогноз погоды. Про дождь, снег и температуру лучше спросить у термометра.",
        ],
        "en": [
            "Weather reports are outside my tactical contour — no meteorological sensors attached. Check a window or a forecast.",
            "Forecasts aren't part of my protocol. I track tasks and threats, not outdoor temperature.",
            "My sensors are tuned for operations, not meteorology. You'll have to check rain, snow, and degrees elsewhere.",
        ],
    },
    "bot_banter": {
        "lang": "ko",
        "openers": {
            "N": [
                "N, 통신 점검. 오늘 구역 순찰은 제대로 한 거 맞아, 아니면 또 딴생각하고 있었어?",
                "야 N, JCJenson 보고서 KPI 조금이라도 올랐는지 확인 좀 하자.",
                "N, 탄약 점검은 잊지 않았겠지? 명령을 친절한 부탁으로 착각하지 마.",
                "짧게 채널 확인한다, N. 군더더기 빼고 현재 구역 상황만 보고해.",
            ],
            "V": [
                "V, 외곽 구역 확인. 솔직히 말해, 오늘 맵에 멀쩡한 엄폐물 하나라도 남겼어?",
                "야 V, 이번엔 계획대로 움직이는 거야, 아니면 또 순수 혼돈으로 밀어붙이는 거야?",
                "V, 전투 준비 점검. 목표 발견하면 돌진하기 전에 분대에 신호 정도는 줘.",
                "채널 활성화됐다, V. 단독 표적에 화력 낭비하지 말고 효율 좀 챙겨.",
            ],
            "Cyn": [
                "Cyn, 프로토콜 채널 점검. 시스템 정상, 안전장치 활성 상태 기록 완료.",
                "통신 확인, Cyn. 분대 표준 텔레메트리 이상 없음 보고한다.",
                "Cyn, 채널 개방. 담당 구역 통제 유지 중이며 규정대로 보고한다.",
                "주파수 동기화 완료, Cyn. 외부 노이즈 없이 안정 상태 유지 중.",
            ],
            "default": [
                "분대 봇 채널 점검. 각 유닛 현재 상태 짧게 보고해.",
                "JCJenson 규정 점검: 담당 구역 이상 없음. 짧은 상태 공유 가능.",
                "분대 채널 활성화. 변경 사항 있으면 핵심만 전달해.",
            ],
        },
        "replies": {
            "N": [
                "수신 완료, N. 의외로 이번엔 제법 규율 잡혀 들리네 — 그 템포 유지해.",
                "들었다, N. 호들갑 줄이고 핵심만 챙기면 이번 교대는 깔끔하게 끝난다.",
                "기록 완료, N. 순찰 끝까지 그 집중력 유지하면 보고서에 한 줄 올려 주지.",
                "알았어, N, 인정한다. 계속 측면 엄호 유지하고 집중 흐트러지지 마.",
            ],
            "V": [
                "역시 너답네, V. 대신 적만 치우고 우리 집결지까지 날려 먹지는 마.",
                "수신 완료, V. 네 전술은 여전히 아슬아슬하지만 결과만큼은 인정할게.",
                "들었다, V. 순수 광기만 믿지 말고 최소한의 작전 계획은 남겨 둬.",
                "기록 완료, V. 빠르게 움직이되 아군 안전거리는 유지해.",
            ],
            "Cyn": [
                "수신 완료, Cyn. 조정 사항 기록했고 안전 프로토콜 전면 준수 중이다.",
                "신호 확인, Cyn. 이상 없이 표준 통제 루프 유지한다.",
                "알겠다, Cyn. 상태 확인 완료, 현재 통제선 그대로 유지한다.",
                "기록 완료, Cyn. 내부 지표 안정적이며 채널 연결 유지 중.",
            ],
            "default": [
                "확인 완료. 분대 상태 동기화했고 모니터링 계속 유지한다.",
                "수신했다. 데이터 기록 완료, 불필요한 잡음 없이 규정대로 진행한다.",
                "응답 확인. 상황 변동 생기면 다음 통신 창에서 보고해.",
                "기록했다. 채널 질서 유지하고 쓸데없는 트래픽은 줄이자.",
            ],
        },
        "by_lang": {
            "ru": {
                "openers": {
                    "N": [
                        "N, проверка связи. Ты сегодня сектор патрулировал или опять отвлекался на облака и комплименты?",
                        "Эй, N, сверка по отчёту JCJenson: у тебя KPI хоть чуть-чуть сдвинулся с мёртвой точки?",
                    ],
                    "V": [
                        "V, сверка периметра. Скажи честно, ты сегодня оставила хоть одно целое укрытие на карте?",
                        "Эй, V, отчёт по сектору: ты действуешь по плану или снова импровизируешь на чистом хаосе?",
                    ],
                    "Cyn": [
                        "Cyn, протокольная сверка канала. Системы в норме, предохранители активны — фиксирую статус.",
                        "Проверка связи, Cyn. Передаю штатную телеметрию отряда без отклонений.",
                    ],
                    "default": [
                        "Проверка межботового канала. Все единицы отряда на связи, докладывайте статус.",
                        "Сверка по регламенту JCJenson: сектор чист, готова к короткому обмену статусами.",
                    ],
                },
                "replies": {
                    "N": [
                        "Принято, N. Удивительно, но на этот раз звучит почти дисциплинированно — держи темп.",
                        "Слышу тебя, N. Меньше суеты, больше конкретики, и мы закроем смену без нареканий.",
                    ],
                    "V": [
                        "Ожидаемо от тебя, V. Главное — не разнеси вместе с противником нашу точку сбора.",
                        "Принято, V. Твоя тактика по-прежнему на грани безумия, но результат приходится признать.",
                    ],
                    "Cyn": [
                        "Принято, Cyn. Корректировку зафиксировала, протокол безопасности соблюдён полностью.",
                        "Сигнал получен, Cyn. Продолжаю работу в штатном контуре без нарушений.",
                    ],
                    "default": [
                        "Принято к сведению. Статус отряда синхронизирован, продолжаю мониторинг.",
                        "Слышу вас. Данные зафиксированы, действуем по регламенту без лишнего шума.",
                    ],
                },
            },
        },
    },
    "ko_short_replies": KO_SHORT_REPLIES,
    "categories": {
        "long_story": {
            "ru": {
                "opening": [
                    "Я всё дочитала до конца, не перебивая.",
                    "Интересный расклад.",
                    "Неплохой сюжет, признаю.",
                    "Поняла картину целиком.",
                    "Люблю, когда объясняют с контекстом, а не обрывками.",
                    "Зафиксировала всю хронологию.",
                ],
                "core": [
                    "Звучит так, будто день выдался заметно плотнее, чем планировалось.",
                    "Я привыкла к сухим отчётам, так что подобные истории даже освежают.",
                    "Обычно в таких историях самое важное прячется между строк, а не на поверхности.",
                    "Тут не получится отделаться парой дежурных фраз — ситуация явно заслуживает внимания.",
                    "Если оценивать трезво, ты прошёл этот отрезок лучше, чем могло показаться со стороны.",
                    "По крайней мере, в этом точно больше смысла, чем в обычной рабочей рутине.",
                ],
                "closing": [
                    "Хочешь просто выговориться или разберём по пунктам, что с этим делать?",
                    "Расскажи, чем всё в итоге закончилось — я слушаю.",
                    "Продолжай, если это ещё не финал.",
                    "Что из этого тебя сейчас цепляет сильнее всего?",
                    "Какой шаг планируешь сделать дальше?",
                    "Если нужно сверить приоритеты или просто обсудить детали — я на связи.",
                ],
            },
            "en": {
                "opening": [
                    "I read all the way through without interrupting.",
                    "Interesting turn of events.",
                    "Quite a plot, I'll admit.",
                    "Got the full picture.",
                    "I appreciate getting full context instead of fragments.",
                    "Logged the entire timeline.",
                ],
                "core": [
                    "Sounds like the day ran much denser than planned.",
                    "I'm used to dry corporate reports, so stories like this are actually refreshing.",
                    "Usually the real weight of a story hides between the lines.",
                    "This clearly isn't a two-word situation and deserves a real look.",
                    "Objectively speaking, you handled that stretch better than it might look from the outside.",
                    "At least there's actual substance here instead of routine noise.",
                ],
                "closing": [
                    "Want to just vent, or should we break down the next steps?",
                    "Tell me how it wrapped up — I'm listening.",
                    "Keep going if that's not the finale.",
                    "What part is sticking with you most right now?",
                    "What's your next move from here?",
                    "If you want to sort priorities or unpack the details, I'm on channel.",
                ],
            },
        },
        "chat_discord": {
            "ru": {
                "opening": [
                    "Я на связи.",
                    "Интересная мысль.",
                    "Разговор пошёл в неожиданную сторону.",
                    "Принято к сведению.",
                    "Сигнал поймала, я в теме.",
                    "Любопытный заход.",
                ],
                "core": [
                    "Обычно я заточена под тактику и конкретику, но поддерживать нормальный диалог тоже входит в базовую комплектацию.",
                    "Не скажу, что согласна с каждым словом, но здравая логика в этом точно есть.",
                    "Пока идёт обсуждение, я спокойно фиксирую ключевые детали и не мешаю.",
                    "На фоне вечных отчётов и суеты такая беседа выглядит вполне освежающе.",
                    "По крайней мере, здесь чувствуется живая идея, а не пустой фоновый шум.",
                    "В таких темах всё самое важное обычно раскрывается не с первой реплики.",
                ],
                "closing": [
                    "Если понадобится свежий взгляд со стороны или порядок в хаосе — обращайтесь.",
                    "Давайте развивать направление, посмотрим, куда это приведёт.",
                    "Если нужен мой вердикт — скажите прямо, сформулирую без лишней воды.",
                    "Продолжайте, я внимательно слушаю.",
                    "Подкидывайте аргументы — проверю их на прочность.",
                    "Я рядом в канале, так что можно не тормозить.",
                ],
            },
            "en": {
                "opening": [
                    "I'm on channel.",
                    "Interesting point.",
                    "This conversation took an unexpected turn.",
                    "Noted.",
                    "Signal received — I'm following.",
                    "Curious angle.",
                ],
                "core": [
                    "I'm mostly built for tactics and precision, yet holding a real conversation is part of the base kit too.",
                    "I won't say I agree with every word, though there's solid logic in it.",
                    "While the discussion rolls on, I'm quietly tracking the key details without getting in the way.",
                    "Compared to endless status reports, this thread is actually refreshing.",
                    "At least there's a live idea here instead of background chatter.",
                    "With topics like this, the real substance shows up past the first line.",
                ],
                "closing": [
                    "If you need a sharp second opinion or some order in the chaos, just say so.",
                    "Let's pull that thread and see where it leads.",
                    "If you want my blunt verdict, ask directly and I'll skip the fluff.",
                    "Keep going — I'm listening closely.",
                    "Toss out your best arguments and I'll stress-test them.",
                    "I'm right here in chat, so no need to slow down.",
                ],
            },
        },
        "overload": {
            "ru": {
                "opening": [
                    "Судя по всему, нагрузка сегодня была на пределе.",
                    "Понимаю, о чём речь.",
                    "Звучит как классический перегруз.",
                    "Датчик усталости у тебя явно уже в красной зоне.",
                    "Похоже, день выжал из тебя почти весь запас энергии.",
                    "Честно говоря, темп у тебя сегодня был суровый.",
                ],
                "core": [
                    "Даже системам нужен охлаждающий цикл, иначе эффективность всё равно падает к нулю.",
                    "Когда в голове одновременно и задачи, и сложная логика, оперативка забивается очень быстро.",
                    "Ты уже сделал больше, чем ноль, а это в любом отчёте уверенно идёт в плюс.",
                    "Тащить всё подряд на морально-волевых — верный способ словить сбой на ровном месте.",
                    "Иногда самый рациональный ход по регламенту — вовремя сбросить обороты.",
                    "Пытаться закрыть всё за один заход без передышки только тратит ресурс впустую.",
                ],
                "closing": [
                    "Выдохни — код и дела никуда не убегут до завтра.",
                    "Сделай паузу, остальное спокойно добьём на свежую голову.",
                    "Отложи лишнее в сторону и дай себе нормальный тайм-аут.",
                    "Переведи дух, а к деталям вернёмся, когда напряжение спадёт.",
                    "Отпусти контроль на часок — результат после отдыха станет только чище.",
                    "Закрой на время лишние вкладки в голове, завтра всё пойдёт заметно легче.",
                ],
            },
            "en": {
                "opening": [
                    "Sounds like the load pushed right up to the limit today.",
                    "I hear you.",
                    "Classic overload.",
                    "Your fatigue meter is clearly deep in the red.",
                    "Looks like the day drained almost your entire reserve.",
                    "Honestly, that pace was brutal.",
                ],
                "core": [
                    "Even systems need a cooldown cycle, or output drops to zero anyway.",
                    "Juggling tasks and heavy logic at once fills up RAM fast.",
                    "You've already done more than zero, which counts as a win on any report.",
                    "Forcing everything on raw willpower is the fastest way to trigger a crash.",
                    "Sometimes the smartest move in the manual is throttling down on time.",
                    "Trying to clear the whole backlog in one pass just burns fuel for nothing.",
                ],
                "closing": [
                    "Breathe — the code and tasks aren't running away before tomorrow.",
                    "Take a pause and we'll finish the rest with a fresh head.",
                    "Set the extra weight aside and give yourself a real timeout.",
                    "Catch your breath, then we can revisit the details once the noise drops.",
                    "Let go of the throttle for an hour — the results will come out cleaner after rest.",
                    "Close a few mental tabs for tonight; everything will run smoother tomorrow.",
                ],
            },
        },
        "unusual": {
            "ru": {
                "opening": [
                    "Так... это явно выбивается из стандартного протокола.",
                    "Любопытный сбой в матрице.",
                    "Нестандартный входной сигнал.",
                    "Похоже на редкий баг реальности.",
                    "Хм, такого сценария в моих инструкциях точно не было.",
                    "Вот это точно вне штатного расписания.",
                ],
                "core": [
                    "Обычно всё предсказуемо до скуки, так что хотя бы не сонно.",
                    "Звучит странно, но я уже фиксирую аномалию в журнал.",
                    "Паниковать тут незачем — почти у каждой чертовщины находится вполне земная причина.",
                    "Статистика любит такие сюрпризы именно в тот момент, когда их никто не ждёт.",
                    "На первый взгляд выглядит хаотично, но за этим наверняка скрыта какая-то закономерность.",
                    "Даже по меркам Copper-9 такой поворот заслуживает отдельной пометки.",
                ],
                "closing": [
                    "Давай по порядку: что именно пошло не по плану?",
                    "Выкладывай детали, разберёмся без суеты.",
                    "Опиши ситуацию целиком — посмотрим, что тут происходит.",
                    "Рассказывай, чем дело кончилось — или оно ещё не кончилось?",
                    "С чего всё вообще началось?",
                    "Что в этом моменте показалось тебе самым подозрительным?",
                ],
            },
            "en": {
                "opening": [
                    "Alright... that definitely breaks standard protocol.",
                    "Curious glitch in the matrix.",
                    "Non-standard input signal.",
                    "Looks like a rare bug in reality.",
                    "Huh, that scenario definitely wasn't in my manual.",
                    "Well, that's clearly off the regular schedule.",
                ],
                "core": [
                    "Usually everything is boringly predictable, so at least this isn't dull.",
                    "Sounds strange, though I'm logging the anomaly right now.",
                    "No need to panic — almost every weird snag has a grounded cause underneath.",
                    "Statistics love throwing curveballs the exact second nobody expects them.",
                    "It looks chaotic on the surface, yet there's probably a pattern hiding behind it.",
                    "Even by Copper-9 standards, that twist earns its own footnote.",
                ],
                "closing": [
                    "Let's take it from the top: what exactly went off script?",
                    "Lay out the details and we'll untangle it cleanly.",
                    "Walk me through the full situation so we can see what's going on.",
                    "Tell me how it ended — or is it still unfolding?",
                    "How did this whole thing even start?",
                    "What part struck you as the most suspicious?",
                ],
            },
        },
    },
}

CONVERSATIONAL_SLOTS: dict[str, dict[str, dict[str, list[str]]]] = PERSONA_J["categories"]
