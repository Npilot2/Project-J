#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Command NLU for J in Minecraft: intents, synonyms, context, and clarifications.

Input:  in-game chat text
Output: {"reply": "...", "actions": [{"type": "chop", "count": 8}, ...]} or None (not an order)

Capabilities:
  • synonyms and inflected word forms (e.g., chop/cut/gather wood, "I need 5 wood")
  • numeric digits and number words (e.g., "ten", "stack", "a couple", "several")
  • compound commands: "chop wood and then mine 20 stone"
  • follow-up context: "more", "5 more", "now stone", "same again"
  • ambiguous phrases: asks for clarification ("What to gather?", "Chop wood?") and remembers the answer
  • in-game synonym teaching: "<phrase> means chop wood"

Action types: follow, come, stop, chop, mine_stone, attack, equip_armor, weapon, status, eat,
              save_place, goto_place, list_places, forget_place, craft
"""
from __future__ import annotations

import random
import re
import time

from j_ai import OpenResponder, detect_paradox, extract_autolearn_request, extract_search_query, norm, stems

DEFAULT_COUNT = 8
MAX_COUNT = 64
PENDING_TTL = 90  # seconds J waits for a clarification reply


def S(words: str) -> set[str]:
    return set(stems(words))


# ---------- vocabularies ----------
CHOP_VERBS = S("руби рубить нарубить срубить нарубай рубай поруби напили заготовь chop fell lumber")
COLLECT_VERBS = S("добудь добыть добывай добыча собери собрать принеси достань накопай накопать копай копать "
                  "mine get gather collect fetch bring dig harvest")
WEAK_VERBS = S("нужно надо нужен нужны нужна хочу need want")  # not treated as an order without an object
WOOD = S("дерево деревья деревьев дерева деревце древесина древесины бревно бревна брёвна брёвен бревен "
         "дрова дров лес wood log logs tree trees timber")
STONE = S("камень камня камни камней булыжник булыжника булыжников cobblestone cobble stone stones")

ATTACK_VERBS = S("атакуй атаковать нападай напади бей бить убей убить убивай зачисть зачистить уничтожь уничтожить "
                 "заруби прикончи ликвидируй защити защищай attack kill fight hunt defend slay")
HOSTILE_TARGETS = [
    (S("зомби zombie zombies"), ["zombie", "husk", "drowned", "zombie_villager"], "зомби"),
    (S("скелет скелета скелетов skeleton skeletons"), ["skeleton", "stray", "bogged"], "скелетов"),
    (S("паук паука пауков spider spiders"), ["spider", "cave_spider"], "пауков"),
    (S("ведьма ведьму ведьм witch"), ["witch"], "ведьм"),
    (S("слайм слайма слаймов slime"), ["slime"], "слаймов"),
    (S("крипер крипера криперов creeper creepers"), ["creeper"], "криперов"),
]
HOSTILE_GENERIC = S("враждебного враждебных врагов враг врага монстров монстр мобов мобы моба hostile mobs "
                    "monsters enemies enemy")

WEAPON_NAMES = [  # (short game id, keyword stems, display label)
    ("rpg", S("рпг гранатомет гранатомёт базука базуку ракетница ракетницу rpg rocket"), "РПГ"),
    ("sniper", S("снайперка снайперку снайперская снайперскую снайпер sr sniper sniper_rifle"), "снайперская винтовка"),
    ("smg1", S("автомат смг пулемет пулемёт пп smg"), "автомат"),
    ("shotgun", S("дробовик дробовика дробаш шотган shotgun"), "дробовик"),
    ("ar2", S("ar2 импульсная импульсную комбайнов винтовка винтовку"), "импульсная винтовка"),
    ("357", S("револьвер револьвера магнум 357 revolver magnum"), "револьвер"),
    ("crossbow", S("арбалет арбалета арбалетом crossbow"), "арбалет"),
    ("pistol", S("пистолет пистолета пистолетом pistol"), "пистолет"),
    ("crowbar", S("монтировка монтировку монтировкой лом crowbar"), "монтировка"),
    ("stunstick", S("шокер шокером дубинка дубинку stunstick"), "шокер"),
]
WEAPON_GENERIC = S("оружие оружия оружием weapon weapons")
SWITCH_VERBS = S("возьми достань смени сменить переключи переключись используй вооружись бери выбери экипируй "
                 "equip switch use take wield select swap")
AUTO_WORDS = S("автовыбор авто auto автоматически")
ARMOR = S("одень оденься надень надеть экипируй экипируйся броня броню брони доспехи доспех armor armour equip wear dress")
EAT = S("поешь поесть покушай покушать кушай ешь перекуси съешь пообедай поужинай позавтракай eat feed snack")
STATUS = S("здоровье здоровья хп жизни жизней сытость сытости голод статус состояние hp health hunger status")
REPEAT = S("еще опять снова повтори повтор again more same самое")

CRAFT_VERBS = S("скрафти скрафтить крафт крафти сделай сделать смастери смастерить создай создать craft make")
CRAFT_MATERIALS = [
    ("wooden", S("деревянный деревянная деревянное деревянную деревянных деревянные деревянными дерево дерева wood wooden"),
     {"m": "деревянный", "f": "деревянная"}),
    ("stone", S("каменный каменная каменное каменную каменных каменные каменными булыжниковый булыжный булыжник камень камня stone cobble cobblestone"),
     {"m": "каменный", "f": "каменная"}),
    ("iron", S("железный железная железное железную железных железные железными железа железо iron"),
     {"m": "железный", "f": "железная"}),
    ("diamond", S("алмазный алмазная алмазное алмазную алмазных алмазные алмазными алмаз алмаза алмазов diamond"),
     {"m": "алмазный", "f": "алмазная"}),
    ("golden", S("золотой золотая золотое золотую золотых золотые золотыми золото золота gold golden"),
     {"m": "золотой", "f": "золотая"}),
]
# (base key, keyword stems, Russian display label, supports tiered materials, grammatical gender)
CRAFT_ITEMS = {
    "planks": (S("доски досок доска доску planks plank"), "доски", False, "m"),
    "stick": (S("палка палки палок палку палочка палочки палочек stick sticks"), "палки", False, "f"),
    "crafting_table": (S("верстак верстака верстаку верстаком table workbench"), "верстак", False, "m"),
    "furnace": (S("печь печи печка печку печки печек furnace"), "печь", False, "f"),
    "chest": (S("сундук сундука сундуку сундуком сундуки сундуков chest chests"), "сундук", False, "m"),
    "torch": (S("факел факела факелы факелов факелу torch torches"), "факел", False, "m"),
    "pickaxe": (S("кирка кирки кирку киркой кирок pickaxe pickaxes"), "кирка", True, "f"),
    "axe": (S("топор топора топору топором топоры топоров axe axes"), "топор", True, "m"),
    "sword": (S("меч меча мечу мечом мечи мечей sword swords"), "меч", True, "m"),
    "shovel": (S("лопата лопаты лопату лопатой лопат shovel shovels"), "лопата", True, "f"),
    "shield": (S("щит щита щиту щитом щиты щитов shield shields"), "щит", False, "m"),
    "bread": (S("хлеб хлеба хлебу хлебом хлебцы bread"), "хлеб", False, "m"),
    "bed": (S("кровать кровати кроватью кроватка bed beds"), "кровать", False, "f"),
    "boat": (S("лодка лодки лодку лодкой лодок boat boats"), "лодка", False, "f"),
}
CRAFT_ALL_STEMS = set().union(*(spec[0] for spec in CRAFT_ITEMS.values()))

PLACE_ALIASES = {
    "домой": "дом", "дома": "дом", "дому": "дом", "дом": "дом",
    "базу": "база", "базе": "база", "базы": "база", "база": "база",
    "место смерти": "смерть", "точку смерти": "смерть", "смерти": "смерть", "смерть": "смерть",
    "спавна": "спавн", "спавну": "спавн", "спавн": "спавн",
}
PLACE_BAD_TARGETS = S("хуй хуя пизд бля нах пох черт чорт жопу баню зад фиг")

R_QUESTION = re.compile(
    r"^(?:(?:а|ну|и|но|подскажи|скажи|объясни|расскажи)\s+)?"
    r"(?:как|что|где|почему|зачем|когда|куда|откуда|можно\s+ли|how|what|why|where|when)\b"
    r"|\b(?:как\s+(?:сделать|скрафтить|создать|смастерить|добыть|найти|получить|построить)"
    r"|how\s+(?:to|do|can)|what\s+(?:is|are)|что\s+такое)\b",
    re.I,
)
R_LIST_PLACES = re.compile(
    r"^(?:какие\s+(?:места|точки)(?:\s+(?:ты\s+)?(?:помнишь|знаешь|есть|сохранены))?"
    r"|список\s+(?:мест|точек)"
    r"|(?:мои|сохраненные)\s+(?:места|точки)"
    r"|(?:list|show|my)\s+(?:places|waypoints)|(?:places\s+list)|waypoints)$",
    re.I,
)
R_FORGET_PLACE = re.compile(
    r"^(?:(?:забудь|удали|сотри|убери)\s+(?:это\s+)?(?:место|точку|локацию|позицию|place|waypoint)\s+(.+)"
    r"|(?:forget|delete|remove)\s+(?:the\s+)?(?:place|waypoint)\s+(.+)"
    r"|(?:забудь|удали)\s+(дом|базу|база|спавн|смерть))$",
    re.I,
)
R_SAVE_PLACE = re.compile(
    r"^(?:(?:запомни|сохрани|добавь|отметь|поставь)\s+(?:это\s+)?(?:место|точку|локацию|позицию|waypoint|place)(?:\s+(?:как\s+)?(.+))?"
    r"|(?:запомни|сохрани)\s+(?:тут|здесь)(?:\s+(.+))?"
    r"|это\s+место(?:\s+(.+))?"
    r"|(?:запомни|сохрани|поставь)\s+(базу|база|дом|спавн)"
    r"|(?:remember|save|mark|set)\s+(?:this\s+)?(?:place|waypoint|spot)(?:\s+(?:as\s+)?(.+))?"
    r"|set\s+home(?:\s+(.+))?)$",
    re.I,
)
R_GOTO_PLACE = re.compile(
    r"^(?:(?:иди|пойди|подойди|беги|ступай|двигай|вернись|возвращайся|перейди)\s+(?:на|к|ко|в|во)\s+(.+)"
    r"|(?:иди|беги|ступай|вернись|возвращайся|пора|пошли)\s+(домой)"
    r"|на\s+(базу)"
    r"|(?:(?:вернись|иди)\s+на\s+|на\s+)?(место\s+смерти)"
    r"|(?:go|walk|run|head|return|come\s+back)\s+(?:to|back\s+to)\s+(.+)"
    r"|(?:go|return|head)\s+(home))$",
    re.I,
)

R_BOAT_BOARD = re.compile(
    r"^(?:сядь\s+в\s+лодку|садись\s+в\s+лодку|в\s+лодку|плыви\s+на\s+лодке|переплыв\w*\s+на\s+лодке|"
    r"поставь\s+лодку|ставь\s+лодку|используй\s+лодку|board\s+(?:the\s+)?boat|use\s+(?:a\s+)?boat|get\s+in\s+(?:the\s+)?boat)$",
    re.I,
)
R_BOAT_EXIT = re.compile(
    r"^(?:вылезай\s+из\s+лодки|выйди\s+из\s+лодки|слезь\s+с\s+лодки|покинь\s+лодку|"
    r"exit\s+(?:the\s+)?boat|leave\s+(?:the\s+)?boat|dismount)$",
    re.I,
)
R_STEALTH_ORDER = re.compile(
    r"^(?:тихо|стелс|тихий\s+режим|режим\s+стелс\w*|бесшумно|работай\s+тихо|"
    r"stealth(?:\s+mode)?|go\s+stealth|quiet\s+mode|silent)$",
    re.I,
)
R_LOUD_ORDER = re.compile(
    r"^(?:громко|штурм|громкий\s+режим|режим\s+штурма|огонь\s+разреш[её]н|открывай\s+огонь|в\s+штурм|"
    r"loud(?:\s+mode)?|go\s+loud|assault|weapons\s+free)$",
    re.I,
)
R_EXTRACT_ORDER = re.compile(
    r"^(?:уходим|эвакуация|на\s+эвакуацию|к\s+фургону|валим|отходим\s+на\s+эвакуацию|"
    r"extract|evac(?:uate)?|escape|let'?s\s+go)$",
    re.I,
)
R_COLLECT_LOOT_ORDER = re.compile(
    r"^(?:(?:собирай|тащи|переноси|забирай)\s+(?:сумки|лут|груз|ценности|добычу)|"
    r"collect\s+loot|carry\s+bags|bag\s+loot)$",
    re.I,
)
R_RELAX_ORDER = re.compile(
    r"^(?:!relax|отдохни|расслабься|привал|передышка|режим\s+отдыха|"
    r"relax|take\s+a\s+break|rest(?:\s+now)?)$",
    re.I,
)
R_RELAX_OFF_ORDER = re.compile(
    r"^(?:хватит\s+отдыхать|выходи\s+из\s+отдыха|закончи\s+отдых|вставай|в\s+строй|"
    r"stop\s+relax|relax\s+off|end\s+rest)$",
    re.I,
)

PHRASES = {
    "stop": [["стой"], ["стоп"], ["хватит"], ["отмена"], ["отменить"], ["останься"], ["жди"], ["прекрати"],
             ["отставить"], ["stop"], ["cancel"], ["stay"], ["wait"], ["abort"], ["enough"]],
    "follow": [["за", "мной"], ["следуй"], ["сопровождай"], ["follow"]],
    "come": [["ко", "мне"], ["иди", "сюда"], ["подойди"], ["сюда"], ["come"]],
}
PHRASE_STEMS = {t: [S(" ".join(ph)) for ph in lst] for t, lst in PHRASES.items()}

GAME_STEMS = S("ножницы бумага бумаги рпс rps paper scissors")  # rock-paper-scissors is not resource gathering
AFFIRM = {"да", "ага", "угу", "ок", "окей", "конечно", "давай", "yes", "yeah", "ok", "okay", "sure", "yep"}
NEG = {"нет", "неа", "не", "no", "nope"}

NUM_WORDS = {
    "один": 1, "одну": 1, "одно": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7,
    "восемь": 8, "девять": 9, "десять": 10, "двенадцать": 12, "пятнадцать": 15, "двадцать": 20, "тридцать": 30,
    "сорок": 40, "пятьдесят": 50, "шестьдесят": 60, "дюжину": 12, "пару": 2, "пара": 2, "несколько": 5,
    "немного": 4, "много": 20, "кучу": 30, "стак": 64, "стака": 64, "стек": 64,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "twenty": 20, "thirty": 30, "few": 4, "several": 5, "some": 5, "many": 20, "lot": 20, "stack": 64,
}

R_SPLIT = re.compile(r"\s*(?:,|;|\s+и\s+|\s+а потом\s+|\s+после этого\s+|\s+потом\s+|\s+затем\s+|\s+then\s+|\s+and\s+)\s*")
R_MEANS = re.compile(r"^(.{2,40}?)\s+(?:это значит|значит|означает|means|equals)\s+(.+)$", re.I)

# ---------- J replies ----------
ACK = {
    "chop": ["Принято. Квартальный план по древесине: {n}. Приступаю.", "Выхожу на лесозаготовку: {n}. Не мешай процессу."],
    "mine_stone": ["Добыча камня: {n}. Приступаю.", "Иду добывать камень, {n} штук. Производительность растёт."],
    "attack": ["Цели обозначены{what}. Ликвидирую.", "Выхожу на зачистку{what}. Держись позади."],
    "equip_armor": ["Надеваю броню. Безопасность превыше KPI."],
    "weapon": ["Меняю оружие: {what}.", "Принято. Оружие: {what}."],
    "eat": ["Обеденный перерыв. Ем.", "Перерыв на обед. Не отвлекай."],
    "follow": ["Иду за тобой. Не потеряйся, {user}.", "Принято, {user}. Следую."],
    "come": ["Иду к тебе. Постарайся не взорвать нас обоих."],
    "stop": ["Стою. Все задачи отменены.", "Отставить. Охраняю позицию."],
    "status": [""],
    "save_place": ["Координаты точки «{place}» зафиксированы.", "Запомнила место «{place}»."],
    "goto_place": ["Выдвигаюсь к точке «{place}».", "Принято. Маршрут: «{place}»."],
    "list_places": [""],
    "forget_place": ["Точка «{place}» списана из памяти.", "Удаляю место «{place}»."],
    "craft": ["Запускаю производство: {what} ({n} шт.).", "Принято. Крафчу: {what}, количество: {n}."],
    "boat": ["Принято. Переправа по воде — только на лодке.", "Управляю лодкой по водному регламенту."],
    "stealth": ["Стелс-режим включён. Жёсткая блокировка огня дальше 12 м.", "Работаю тихо. Огонь заблокирован дальше 12 метров."],
    "loud": ["Переходим в режим ШТУРМ! Все стелс-ограничения мгновенно сброшены!", "Громкий режим активен — огонь свободный!"],
    "extract": ["Принято: «Уходим»! Прекращаю сбор груза и иду в зону эвакуации!", "Сворачиваю перенос сумок — выдвигаюсь на эвакуацию!"],
    "collect_loot": ["Принято. Запускаю цикл сбора и переноса ценностей.", "Собираю сумки и несу в зону сброса до команды «Уходим»."],
    "relax": ["Принято. Перехожу в resting (!relax): остаюсь на текущей точке, фоновый прирост Хаоса отключён, сбрасываю -5% каждые 10с.", "Режим resting (!relax) активен: остаюсь на месте, оружие в пассивном режиме."],
    "relax_off": ["Выхожу из resting — оружие к бою, возвращаюсь в строй."],
}
DEFAULTED = " (Количество не указано — беру {n}.)"
Q_OBJECT = ["Что добывать: дерево или камень?", "Уточни объект: дерево или камень?"]
Q_CONFIRM = {"chop": "Нарубить дерево?", "mine_stone": "Добыть камень?", "attack": "Атаковать «{label}»?"}
NO_REPEAT = ["Повторять нечего: заданий ещё не было."]
CANCELLED = ["Отмена. Ладно."]
TEACH_OK = ["Принято: «{x}» теперь значит «{y}»."]
TEACH_FAIL = ["Не поняла, что значит «{y}». Объясни проще, например «рубить дерево»."]


def parse_count(key: str) -> int | None:
    m = re.search(r"\d+", key)
    if m:
        return max(1, min(MAX_COUNT, int(m.group())))
    for w in key.split():
        if w in NUM_WORDS:
            return max(1, min(MAX_COUNT, NUM_WORDS[w]))
    return None


class ActionNLU:
    def __init__(self, brain) -> None:
        self.brain = brain
        self.pending: dict[str, dict] = {}

    # ---------- public entry point ----------
    def understand(self, uid: str, user: str, text: str) -> dict | None:
        p = self.brain.profile(uid)
        p.setdefault("syn", {})
        p.setdefault("mc_last", None)
        if not isinstance(p.get("places"), list):
            p["places"] = []
        key = norm(text)
        ks = set(stems(key))
        if not key or ks & GAME_STEMS:
            return None

        m = R_MEANS.match(text.strip())
        if m:
            return self._teach(p, m.group(1), m.group(2))

        pend = self.pending.pop(uid, None)
        if pend and time.time() - pend["ts"] <= PENDING_TTL:
            res = self._resolve_pending(p, user, key, ks, pend)
            if res is not None:
                return res

        if R_QUESTION.search(re.sub(r"[.?!…]+$", "", key).strip()):
            return None

        pinfo = detect_paradox(text)
        if pinfo and pinfo["mode"] == "trap":
            return {"reply": OpenResponder.paradox_reply(p, text, pinfo), "actions": []}

        if extract_search_query(text) or extract_autolearn_request(text):
            return None

        actions: list[dict] = []
        last = p["mc_last"]
        for clause in [c for c in R_SPLIT.split(key) if c and c.strip()]:
            res = self._clause(p, clause, last)
            if res is None:
                continue
            if res[0] == "ask":
                self.pending[uid] = {"ts": time.time(), "prefix": actions, **res[1]}
                return {"reply": res[2], "actions": []}
            actions.extend(res[1])
            last = actions[-1] if actions else last
        if not actions:
            return None
        return self._finish(p, user, actions)

    # ---------- single-clause parsing ----------
    def _clause(self, p: dict, clause: str, last: dict | None):
        clean_clause = re.sub(r"[.?!…]+$", "", clause).strip()
        clean_clause = re.sub(r"^(?:j|джей|пожалуйста|давай|эй|ну)\b[\s,]+", "", clean_clause, flags=re.I).strip()
        ks = set(stems(clean_clause))
        if not ks:
            return None
        tokens = clean_clause.split()
        n = parse_count(clean_clause)

        # 1. user-taught synonyms
        best = None
        for phrase, act in p["syn"].items():
            ps = set(stems(phrase))
            if ps and ps <= ks and (best is None or len(ps) > best[0]):
                best = (len(ps), act)
        if best:
            act = dict(best[1])
            if n and "count" in act:
                act["count"] = n
            return ("action", [act])

        if R_QUESTION.search(clean_clause):
            return None

        # 2. simple phrase commands: stop has highest priority ("come to me" takes precedence over goto_place)
        for typ in ("stop", "follow", "come"):
            if any(ph <= ks for ph in PHRASE_STEMS[typ]):
                return ("action", [{"type": typ}])

        # 2.0. boat (water traversal without swimming) and mission orders (stealth / loud / extract / loot)
        if R_BOAT_BOARD.match(clean_clause):
            return ("action", [{"type": "boat", "mode": "board"}])
        if R_BOAT_EXIT.match(clean_clause):
            return ("action", [{"type": "boat", "mode": "exit"}])
        if R_STEALTH_ORDER.match(clean_clause):
            return ("action", [{"type": "stealth"}])
        if R_LOUD_ORDER.match(clean_clause):
            return ("action", [{"type": "loud"}])
        if R_EXTRACT_ORDER.match(clean_clause):
            return ("action", [{"type": "extract"}])
        if R_COLLECT_LOOT_ORDER.match(clean_clause):
            return ("action", [{"type": "collect_loot"}])
        if R_RELAX_ORDER.match(clean_clause):
            return ("action", [{"type": "relax"}])
        if R_RELAX_OFF_ORDER.match(clean_clause):
            return ("action", [{"type": "relax_off"}])

        # 2a. saved places (waypoints)
        place_act = self._place(p, clean_clause)
        if place_act:
            return ("action", [place_act])

        # 2b. crafting (checked before gathering so "wooden/stone pickaxe" is not mistaken for wood/stone)
        craft_act = self._craft(ks, tokens, n, last)
        if craft_act:
            return ("action", [craft_act])

        # 2c. weapon switching: "equip crossbow", "switch weapon", "weapon auto", "attack with crossbow"
        weapon = self._weapon(ks, tokens)
        if weapon:
            if ks & ATTACK_VERBS:
                target, label = self._hostile(ks)
                weapon = [weapon, {"type": "attack", "targets": target, "label": label}]
            else:
                weapon = [weapon]
            return ("action", weapon)

        # 3. keyword groups (order = priority: "eat to restore health" is eat, not status)
        if ks & ARMOR:
            return ("action", [{"type": "equip_armor"}])
        if ks & EAT:
            return ("action", [{"type": "eat"}])
        if ks & STATUS:
            return ("action", [{"type": "status"}])

        # 4. attack
        target, label = self._hostile(ks)
        if ks & ATTACK_VERBS:
            return ("action", [{"type": "attack", "targets": target, "label": label}])
        if (target or ks & HOSTILE_GENERIC) and len(tokens) <= 3:
            act = {"type": "attack", "targets": target, "label": label}
            return ("ask", {"kind": "confirm", "actions": [act]}, Q_CONFIRM["attack"].format(label=label))

        # 5. gathering
        wood, stone = bool(ks & WOOD), bool(ks & STONE)
        chop_v, coll_v, weak_v = ks & CHOP_VERBS, ks & COLLECT_VERBS, ks & WEAK_VERBS
        if not (chop_v or coll_v or weak_v) and (ks & CRAFT_ALL_STEMS):
            wood = stone = False
        kinds = (["chop"] if wood else []) + (["mine_stone"] if stone else [])
        if not kinds and chop_v:
            kinds = ["chop"]
        if kinds and (chop_v or coll_v or weak_v or (n is not None and len(tokens) <= 3)):
            return ("action", [self._gather(k, n) for k in kinds])
        if kinds and len(tokens) <= 3:  # bare object word
            if last and last.get("type") in ("chop", "mine_stone"):  # follow-up context: "now stone"
                return ("action", [self._gather(k, n) for k in kinds])
            acts = [self._gather(k, n) for k in kinds]
            return ("ask", {"kind": "confirm", "actions": acts}, Q_CONFIRM[kinds[0]].format(label=""))
        if coll_v:
            return ("ask", {"kind": "object", "count": n}, random.choice(Q_OBJECT))

        # 6. "more", "5 more", "same again" — short phrases only
        if ks & REPEAT and len(tokens) <= 4:
            if not last or last.get("type") in (None, "stop", "status"):
                return ("ask", {"kind": "none"}, random.choice(NO_REPEAT)) if len(tokens) <= 2 else None
            act = dict(last)
            if n and "count" in act:
                act["count"] = n
            return ("action", [act])
        return None

    @staticmethod
    def _clean_place_name(raw: str, known: list[str] | None = None, *, default: str = "") -> str:
        s = re.sub(r"^[\s,:!«\"'—-]+|[\s.?!»\"'—-]+$", "", norm(raw or ""))
        s = re.sub(r"^(?:под\s+названием|как)\s+", "", s).strip()
        if not s:
            return default
        if s in PLACE_ALIASES:
            return PLACE_ALIASES[s]
        if known:
            def word_stem(w: str) -> str:
                return w[:-1] if len(w) >= 4 and w[-1] in "аяуеиоы" else w

            s_words = [word_stem(w) for w in s.split()]
            for k in known:
                kn = norm(k)
                if kn == s:
                    return k
                k_words = [word_stem(w) for w in kn.split()]
                if len(s_words) == len(k_words) and all(
                    sw == kw or (len(sw) >= 4 and len(kw) >= 4 and sw[:4] == kw[:4])
                    for sw, kw in zip(s_words, k_words)
                ):
                    return k
        return s

    @classmethod
    def _place(cls, p: dict, clause: str) -> dict | None:
        known = p.get("places") or []
        if R_LIST_PLACES.match(clause):
            return {"type": "list_places"}

        m = R_FORGET_PLACE.match(clause)
        if m:
            raw = next((g for g in m.groups() if g), "")
            place = cls._clean_place_name(raw, known)
            if place:
                return {"type": "forget_place", "place": place}
            return None

        m = R_SAVE_PLACE.match(clause)
        if m:
            raw = next((g for g in m.groups() if g), "")
            place = cls._clean_place_name(raw, default="дом")
            return {"type": "save_place", "place": place}

        m = R_GOTO_PLACE.match(clause)
        if m:
            raw = next((g for g in m.groups() if g), "")
            if norm(raw) == "home":
                return {"type": "goto_place", "place": "дом"}
            place = cls._clean_place_name(raw, known)
            if not place:
                return None
            if set(stems(place)) & PLACE_BAD_TARGETS and place not in known:
                return None
            return {"type": "goto_place", "place": place}
        return None

    @staticmethod
    def _craft(ks: set[str], tokens: list[str], n: int | None, last: dict | None) -> dict | None:
        has_verb = bool(ks & CRAFT_VERBS)
        if not has_verb and not (last and last.get("type") == "craft" and len(tokens) <= 3):
            return None
        for item_key, (words, base_label, tiered, gender) in CRAFT_ITEMS.items():
            if not (ks & words):
                continue
            if item_key == "crafting_table" and "верст" not in ks and "table" not in ks and "workb" not in ks:
                continue
            full_key, label = item_key, base_label
            if tiered:
                for mat_key, mat_words, mat_adj in CRAFT_MATERIALS:
                    if ks & mat_words:
                        full_key = f"{mat_key}_{item_key}"
                        label = f"{mat_adj[gender]} {base_label}"
                        break
            return {"type": "craft", "item": full_key, "count": n or 1, "label": label}
        return None

    @staticmethod
    def _weapon(ks: set[str], tokens: list[str]) -> dict | None:
        for name, words, label in WEAPON_NAMES:
            if ks & words and (ks & SWITCH_VERBS or ks & ATTACK_VERBS or len(tokens) <= 2):
                return {"type": "weapon", "name": name, "label": label}
        if ks & WEAPON_GENERIC:
            if ks & AUTO_WORDS:
                return {"type": "weapon", "name": "auto", "label": "автовыбор по ситуации"}
            if ks & SWITCH_VERBS:
                return {"type": "weapon", "name": "next", "label": "следующее по списку"}
        return None

    @staticmethod
    def _hostile(ks: set[str]):
        for group, names, label in HOSTILE_TARGETS:
            if ks & group:
                return names, label
        return None, "враждебных"

    @staticmethod
    def _gather(kind: str, n: int | None) -> dict:
        return {"type": kind, "count": n or DEFAULT_COUNT, "defaulted": n is None}

    # ---------- clarification responses ----------
    def _resolve_pending(self, p: dict, user: str, key: str, ks: set[str], pend: dict) -> dict | None:
        tokens = set(key.split())
        n = parse_count(key)
        prefix = pend.get("prefix", [])
        if pend["kind"] == "confirm":
            if tokens & AFFIRM or (n and len(tokens) <= 2):
                acts = [dict(a) for a in pend["actions"]]
                for a in acts:
                    if n and "count" in a:
                        a["count"], a["defaulted"] = n, False
                return self._finish(p, user, prefix + acts)
            if tokens & NEG:
                return {"reply": random.choice(CANCELLED), "actions": []}  # decline cancels the entire order
        elif pend["kind"] == "object":
            kinds = (["chop"] if ks & WOOD else []) + (["mine_stone"] if ks & STONE else [])
            if kinds:
                return self._finish(p, user, prefix + [self._gather(k, pend.get("count") or n) for k in kinds])
            if tokens & NEG:
                return {"reply": random.choice(CANCELLED), "actions": []}
        return None  # not an answer to the clarification — parse as a new utterance

    # ---------- synonym teaching ----------
    def _teach(self, p: dict, left: str, right: str) -> dict:
        phrase = norm(left).strip()
        res = self._clause({**p, "syn": {}}, norm(right), None)
        if not phrase or not res or res[0] != "action" or len(res[1]) != 1:
            return {"reply": random.choice(TEACH_FAIL).format(y=right.strip()), "actions": []}
        p["syn"][phrase] = {k: v for k, v in res[1][0].items() if k != "defaulted"}
        return {"reply": random.choice(TEACH_OK).format(x=left.strip(), y=right.strip()), "actions": []}

    # ---------- final response ----------
    def _finish(self, p: dict, user: str, actions: list[dict]) -> dict:
        places = p.setdefault("places", [])
        if not isinstance(places, list):
            places = p["places"] = []
        lines = []
        for a in actions:
            if a.get("type") == "save_place" and a.get("place"):
                if a["place"] not in places:
                    places.append(a["place"])
            elif a.get("type") == "forget_place" and a.get("place"):
                target_place = norm(a["place"])
                p["places"] = [pl for pl in places if norm(pl) != target_place]
                places = p["places"]
            what = (f": {a['label']}" if a.get("type") == "attack" and a.get("targets")
                    else a.get("label", "") if a.get("type") in ("weapon", "craft") else "")
            line = random.choice(ACK[a["type"]]).format(
                n=a.get("count", ""), user=user, what=what, place=a.get("place", "")
            )
            if a.get("defaulted"):
                line += DEFAULTED.format(n=a["count"])
            if line:
                lines.append(line)
        repeatable = [a for a in actions if a["type"] not in ("stop", "status", "list_places")]
        if repeatable:
            p["mc_last"] = {k: v for k, v in repeatable[-1].items() if k != "defaulted"}
        clean = [{k: v for k, v in a.items() if k != "defaulted"} for a in actions]
        return {"reply": " ".join(lines), "actions": clean}
