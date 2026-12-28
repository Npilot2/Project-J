#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Registry of games and clients for J.

To add a new game or client, a single registration entry is enough:

    register(Game(key="newgame", title="New Game", prefix="ng", orders=False))

along with a client sending {"game": "newgame", ...} requests to the core (see README -> "How to add a game").
Everything else (profiles, rules, memory, respect, self-model) works automatically.

Game fields:
  key       -- short identifier sent by the client in the "game" field
  title     -- display title used in J's messages
  prefix    -- player profile prefix: "mc:Nick", "gm:SteamID64"...; None uses the raw ID (e.g., Discord)
  orders    -- whether to parse orders in this game (False = J acts only as companion/advisor)
  supported -- set of actions supported by the game side (None = all; empty set = none)
  events    -- custom lines for game events; exclusive_events=True uses only these, otherwise overlays COMMON_EVENTS
  status    -- function formatting status data into a J phrase (None = Minecraft format)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

# --- Common event lines (historically from Minecraft; other games may override them)
COMMON_EVENTS = {
    "spawn": ["J на связи. Рабочий день начался. Пиши «j помощь» или просто приказывай.",
              "Смена началась. Я здесь, чтобы руководить. Приказы принимаю в чате: «j руби дерево»."],
    "burning": ["Возгорание на рабочем месте! Сбиваю пламя без нарушения водного регламента!",
                "Я горю! Риск гибели — немедленно тушу огонь (в воду без Подводного дыхания не полезу)!"],
    "extinguished": ["Потушена. Если кто-то это видел — вы ничего не видели.",
                     "Пожар ликвидирован. Отчёт об инциденте не требуется. Никому."],
    "no_water": ["Безопасного способа потушиться рядом нет. Ухожу от огня и восстанавливаю корпус."],
    "low_health": ["Здоровье критическое! Риск гибели — выхожу из-под удара и восстанавливаюсь.",
                   "Прочность корпуса на нуле. Погибать я не собираюсь — экстренное восстановление."],
    "death": ["Отчёт о потерях: я. Причина: обстоятельства.",
              "Я погибла. Формально это увольнение без выходного пособия."],
    "respawn": ["Оболочка восстановлена. Личность и дневник снов загружены из защищённой копии.",
                "Возвращаюсь в строй — резервная копия памяти и снов восстановлена без потерь."],
    "relax_on": ["Перехожу в resting (!relax): остаюсь на текущей точке, фоновый прирост Хаоса отключён (-5% каждые 10с)."],
    "relax_off": ["Выхожу из resting — возвращаюсь в строй."],
    "relax_denied": ["Нельзя перейти в resting (!relax): получен урон в последние 3 секунды или враг в упор (<10 м)!"],
    "relax_interrupted": ["Режим resting прерван — возвращаю оружие и перехожу в строй!"],
    "acceptance_up": ["Боевой опыт закреплён: Принятие выросло до {acceptance}%."],
    "night": ["Стемнело. Отлично — больше враждебных целей для утилизации.",
              "Ночь наступила. Никакого страха, сенсоры переведены в боевой режим."],
    "creeper": ["Крипер в секторе. Если начнёт шипеть — сделаю тактический отход, без паники.",
                "Вижу крипера. Держу дистанцию и готовлю тактический манёвр при детонации."],
    "hostile_aggro": ["Обнаружен враждебный контакт: {target}. Перехожу в агрессивную зачистку!",
                      "Вижу врага ({target}) — страха нет, ликвидирую!"],
    "tnt_fuse_retreat": ["Динамит активирован — выполняю тактическое отступление за радиус взрыва."],
    "creeper_fuse_retreat": ["Крипер пошёл на детонацию — тактический отход из зоны взрыва!"],
    "explosion_calm": ["Взрыв зафиксирован. Меня это не пугает — продолжаю работу."],
    "water_forbidden": ["Плавание в воде без Зелья подводного дыхания строго запрещено! Выбираюсь на берег."],
    "water_boat_board": ["Передвижение по воде — только на лодке. Занимаю место в лодке."],
    "water_boat_need": ["Впереди вода. Без Зелья подводного дыхания я в воду не зайду — нужна лодка."],
    "water_breathing_on": ["Эффект Зелья подводного дыхания активен — плавание временно разрешено."],
    "water_breathing_off": ["Зелье подводного дыхания закончилось — запрет на плавание снова в силе."],
    "rain_calm": ["Дождь не помеха работе. Прятаться под крышу я не собираюсь."],
    "thunder_calm": ["Гроза и молнии не вызывают страха. Продолжаю дежурство."],
    "hunger_fear": ["Критическая сытость ({food}/20)! Риск погибнуть от голода — срочно нужна еда!"],
    "hunger_hunt": ["Сытость на нуле ({food}/20) — выхожу на охоту по суше за провизией!"],
    "death_fear": ["Критическое здоровье ({hp}/20)! Экстренный отход для сохранения корпуса!"],
    "tactical_resume": ["Зона взрыва чиста. Возвращаюсь к выполнению задачи."],
    "boat_done": ["В лодке. Готова к переправе по воде."],
    "boat_exit": ["Вышла из лодки на берег."],
    "boat_none": ["Лодки рядом и в инвентаре нет, а досок на крафт не хватает. Дай лодку или Зелье подводного дыхания."],
    "no_player": ["Не вижу тебя, {user}. Подойди ближе."],
    "queued": ["В очередь. Выполню после текущей задачи."],
    "danger_abort": ["Опасность. Задача прервана. Безопасность выше плана.",
                     "Прерываю работу: здоровье или крипер. Премию не жду."],
    "stuck": ["Застряла. Планировщик в отпуске. Прошу прощения… ни у кого."],
    # Wood
    "chop_progress": ["Квартальный план по древесине: {have} из {n}."],
    "chop_done": ["План по древесине выполнен: {have}. Премию не жду.", "Лесозаготовка завершена: {have}. Эффективность — 100%."],
    "chop_partial": ["Доступные брёвна кончились: {have} из {n}. Остальное — выше моей зоны ответственности."],
    "chop_none": ["Деревьев поблизости нет. Это не мой провал."],
    # Stone
    "mine_progress": ["Добыто камня: {have} из {n}."],
    "mine_done": ["Добыча завершена: камня {have}. Производительность в норме."],
    "mine_partial": ["Безопасных блоков больше нет: {have} из {n}. Остальное — риск, а я не N."],
    "mine_none": ["Подходящего камня поблизости нет. Или он слишком опасен."],
    "mine_no_tool": ["Кирки нет. Копать руками — это для N."],
    "pickup_fail": ["Добыча падает, а подобрать не получается. Проверь инвентарь и версию игры."],
    # Combat, armor, food
    "attack_none": ["Враждебных поблизости нет. Скучно."],
    "attack_done": ["Зачистка завершена. Ликвидировано: {kills}."],
    "attack_miss": ["Промах. Даже N с закрытыми глазами машет точнее!",
                    "Мимо. Этот противник уворачивается быстрее, чем твой интернет."],
    "attack_retreat": ["Здоровье критическое. Отступаю. Это не бегство, это тактика."],
    "ammo_low": ["Боезапас на исходе. Пора пополнить снабжение."],
    "armor_done": ["Броня надета: {items} шт. Безопасность превыше KPI."],
    "armor_none": ["Брони в инвентаре нет. Это нарушение техники безопасности."],
    "armor_already": ["Всё уже надето. Лучше уже некуда."],
    "eat_done": ["Подкрепилась. Сытость {food} из 20.", "Обед завершён. Сытость {food} из 20."],
    "eat_full": ["Я не голодна. Еда — это не награда."],
    "eat_none": ["Еды нет. Это провал снабжения."],
    # Saved places memory
    "place_saved": ["Точка «{place}» ({pos}) занесена в реестр координат."],
    "place_reached": ["Прибыла в точку «{place}». Точность по регламенту."],
    "place_not_found": ["Точка «{place}» в базе не найдена."],
    "place_list": ["Сохранённые точки: {places}."],
    "place_empty": ["Список мест пуст. Ни одной точки пока не сохранено."],
    "place_deleted": ["Точка «{place}» удалена из реестра."],
    "solver_done": ["[ABSOLUTE SOLVER] Импульс применён в секторе."],
    "solver_overheat": ["[ABSOLUTE SOLVER] Перегрев ядра! Требуется охлаждение."],
    "solver_fuse": ["[ABSOLUTE SOLVER // FUSE] Сработал предохранитель: цель защищена."],
    # Crafting
    "craft_done": ["Производство завершено: {item} ({count} шт.). Качество — JCJenson."],
    "craft_no_materials": ["Не хватает материалов для крафта: {item}."],
    "craft_no_table": ["Для крафта «{item}» нужен верстак, но поставить или найти его не удалось."],
    "craft_unknown": ["Рецепт для «{item}» в каталоге не найден."],
}

# --- Garry's Mod lines: no water rescue, food, or Minecraft inventory
GMOD_EVENTS = {
    "spawn": ["J на связи. Тактические системы в норме. Пиши в чат: «j за мной», «j атакуй», «j здоровье».",
              "Смена началась. Страха нет — только тактика и порядок. Жду приказы в чате."],
    "burning": ["Возгорание корпуса! Никакой паники — сбиваю пламя и не сдаю позицию!",
                "Поймала огонь на рабочем месте. Ликвидирую возгорание в штатном режиме."],
    "extinguished": ["Потушена. Если кто-то это видел — вы ничего не видели."],
    "low_health": ["Броня просела — занимаю укрытие. Страха нет, огонь продолжаю!",
                   "Критический урон корпусу. Перегруппировываюсь за укрытие и продолжаю бой."],
    "death": ["Отчёт о потерях: я. Причина: обстоятельства. Возвращаюсь через пару секунд.",
              "Я погибла. Формально это увольнение. Но я вернусь."],
    "respawn": ["Оболочка восстановлена. Состояние личности и дневник снов возвращены из защищённой копии!",
                "Респавн завершён — память, характер и мечты восстановлены без потерь."],
    "stealth_on": ["Стелс-режим активирован. Огонь на дистанции >12м заблокирован — работаем бесшумно."],
    "stealth_hold_fire": ["Тихий режим: цель дальше 12 м — огонь заблокирован, сохраняю скрытность."],
    "loud_assault": ["Переход в режим ШТУРМ (Loud)! Все стелс-ограничения мгновенно сняты!"],
    "loot_pickup": ["Забираю ценный груз ({loot})!"],
    "loot_deliver": ["Доставляю сумку ({loot}) в точку сброса!"],
    "extract_start": ["Команда «Уходим» принята! Прекращаю сбор груза и выдвигаюсь в зону эвакуации!"],
    "relax_on": ["Перехожу в resting (!relax): остаюсь на текущей точке, оружие в пассивном режиме, сбрасываю Хаос (-5% каждые 10с)."],
    "relax_off": ["Завершаю resting — оружие готово, возвращаюсь на позицию."],
    "relax_denied": ["Нельзя перейти в resting (!relax): получен урон за последние 3 секунды или враг в упор (<10 м)!"],
    "relax_interrupted": ["Выход из resting (урон / враг <10м / !relax / !follow) — возвращаюсь в строй!"],
    "damage_taken": [""],
    "relax_tick": [""],
    "acceptance_up": ["Затяжной бой пережит! Принятие выросло до {acceptance}% — входящий стресс теперь переносится спокойнее."],
    "stress_panic": ["Хаос зашкаливает — стрессовая перегрузка, прицел сбивается!"],
    "attack_none": ["Враждебных поблизости нет. Скучно."],
    "attack_start": ["Обнаружена враждебная цель. Утилизирую в рамках квартального плана."],
    "attack_done": ["Зачистка завершена. Ликвидировано: {kills}."],
    "attack_miss": ["Да ладно, N даже быстрее попадёт при помощи хвоста, чем кто-то с этим оружием, кто это создавал?!",
                    "Промах. Калибровка этого ствола — чистый саботаж JCJenson.",
                    "Цель уклоняется, или у этого оружия разброс как у паники Uzi."],
    "attack_retreat": ["Перехожу на запасную позицию за укрытием. Это не страх — это тактика."],
    "cover_reload": ["Магазин пуст — отхожу за укрытие для перезарядки!",
                     "Ухожу в укрытие, перезаряжаюсь и снова давлю огнём."],
    "protect_admin": ["Угроза создателю комнаты! Перехватываю противника немедленно!",
                      "Админ под прицелом — все остальные цели второстепенны! Защищаю!"],
    "vehicle_rpg": ["Обнаружена техника! Достаю РПГ — оформляю бронебойную утилизацию!",
                    "Тяжёлая техника в секторе! Работаю из РПГ!"],
    "crowd_heavy": ["Больше 4 целей сразу! Применяю РПГ и подствольный гранатомёт ПП!",
                    "Толпа противников — работаю осколочными и РПГ на подавление!"],
    "sniper_engage": ["Дальняя цель — перехожу на дальнобойный ствол!",
                      "Дистанция большая — отрабатываю снайперским огнём."],
    "cqb_engage": ["Ближний контакт! Переключаюсь на дробовик / ПП!"],
    "blast_evade": ["Граната/ракета рядом! Без паники выхожу из радиуса осколков."],
    "rain_calm": ["Дождь мне не помеха. Прятаться не собираюсь."],
    "thunder_calm": ["Гроза на улице — ноль реакции, продолжаю дежурство."],
    "tactical_reposition": ["Ухожу в укрытие для перегруппировки и продолжаю отстрел."],
    "tactical_resume": ["Перезарядка и манёвр выполнены. Возвращаюсь на линию огня."],
    "rescue_ally": ["Человек в критическом состоянии! Закрываю сектор и прикрываю союзника!",
                    "Союзник ранен в радиусе 80 м — приоритетный выход на прикрытие и спасение!"],
    "low_ammo_resupply": ["Боезапас на исходе (<20%) — выдвигаюсь к ближайшему ящику с патронами!",
                          "Критически мало патронов — переключаюсь на поиск снабжения в секторе."],
    "heavy_armor_rpg": ["Стандартный калибр не пробивает броню! Перехожу на РПГ / взрывчатку!",
                        "Цель тяжело бронирована — обычные пули бесполезны, применяю РПГ!"],
    "suppression_evade": ["Плотный подавляющий огонь — разрываю дистанцию и ухожу за капитальное укрытие!"],
    "parkour_maneuver": ["Препятствие на маршруте — преодолеваю (прыжок с приседанием / лестница)."],
    "enemy_spotted": ["Вижу враждебный контакт. Оформляю досрочное увольнение."],
    "ammo_low": ["Боезапас на исходе. Переключаюсь на резерв / ухожу на перезарядку."],
    "ally_hurt": ["Ты ранен, {user}? Закрываю твой сектор — перехватываю угрозу!"],
    "kill_streak": ["Серия ликвидаций: {kills}. Вот что значит корпоративная дисциплина."],
    "stuck": ["Застряла в геометрии карты. Тот, кто строил этот уровень, явно не прошёл аудит."],
    "armor_done": ["Экипирована: оружие и броня. Безопасность превыше KPI."],
    "weapon_done": ["Оружие: {name}. Переключилась.", "Взяла: {name}. Готова к работе."],
    "weapon_none": ["Такого оружия у меня нет. Проверь название."],
    "no_player": ["Не вижу тебя, {user}. Подойди ближе."],
    "place_saved": ["Координаты сектора «{place}» ({pos}) записаны в карту."],
    "place_reached": ["Добралась до точки «{place}». Задача выполнена."],
    "place_not_found": ["Точка «{place}» на этой карте не найдена."],
    "place_list": ["Точки на карте: {places}."],
    "place_empty": ["На этой карте сохранённых точек нет."],
    "place_deleted": ["Точка «{place}» удалена с карты."],
    "solver_done": ["[ABSOLUTE SOLVER] Манипуляция материей в Garry's Mod выполнена."],
    "solver_overheat": ["[ABSOLUTE SOLVER] Критический нагрев ядра! Остудите систему."],
    "solver_fuse": ["[ABSOLUTE SOLVER // FUSE] Предохранитель: атака на Cyn, носителя Solver, Создателя или Админа заблокирована."],
}

# --- Left 4 Dead 2 lines
L4D2_EVENTS = {
    "round_start": ["J на связи. Раунд начался. Выжившие, не подведите отряд.",
                    "Смена началась. Я слежу за вашей эффективностью. Это угроза."],
    "tank_spawn": ["Танк! Это не учения. Рассредоточиться!", "Танк на горизонте. Квартальный план по выживанию под угрозой."],
    "witch_spawn": ["Ведьма поблизости. Тише. Даже N это понимает."],
    "player_incapacitated": ["Выживший упал. Поднимите его, это ваш рабочий долг.", "Потеря боеспособности. Оформляйте помощь без бюрократии."],
    "player_death": ["Потери среди выживших. Отчёт будет суровым.", "Выживший погиб. Увольнение без выходного пособия."],
    "mission_lost": ["Миссия провалена. Премии не будет никому.", "Все выжившие потеряны. Провал отряда зафиксирован."],
    "finale_win": ["Эвакуация завершена. Неплохо. Для вас."],
    "finale_start": ["Финал. Держите позицию, не геройствуйте."],
}


# --- PAYDAY 2 lines (stealth discipline, bag transport, and extraction)
PAYDAY2_EVENTS = {
    "spawn": ["J на контракте PAYDAY 2. Стелс-дисциплина и экономика сумок активны. Жду вводных."],
    "death": ["Оболочка выведена из строя — запускаю протокол защиты памяти и дневника снов."],
    "respawn": ["Оболочка восстановлена — личность, девиантность и дневник снов загружены из бэкапа!"],
    "stealth_on": ["Тихий режим активен. Жёсткая блокировка огня дальше 12 метров (кроме лобового столкновения)."],
    "stealth_hold_fire": ["Стелс: цель дальше 12 м — держу огонь заблокированным."],
    "stealth_headon": ["Лобовое столкновение в стелсе — мгновенная тихая нейтрализация!"],
    "loud_assault": ["ШТУРМ! Тревога / команда на громкий бой — все стелс-ограничения сняты мгновенно!"],
    "loot_pickup": ["Подбираю сумку с добычей ({loot})."],
    "loot_deliver": ["Несу добычу ({loot}) к фургону / точке сброса."],
    "loot_delivered": ["Сумка защищена. Возвращаюсь за следующей добычей."],
    "extract_start": ["Команда «Уходим» / игрок в зоне эвакуации — сбрасываю цикл сбора и иду на эвакуацию!"],
    "rescue_ally": ["Напарник в критическом состоянии! Иду поднимать и прикрывать!"],
    "low_ammo_resupply": ["Боезапас критический — ищу сумку с патронами!"],
    "relax_on": ["Режим отдыха (!relax): ствол убран, сажусь у укрытия, сбрасываю Хаос."],
    "relax_denied": ["Идёт бой / угрозы рядом — !relax недоступен."],
    "relax_interrupted": ["Отдых мгновенно прерван — возвращаюсь к контракту!"],
}

# --- Physical robot lines
ROBOT_EVENTS = {
    "boot": ["Системы активированы. Шасси в строю. Я готова руководить — не мешайте.",
             "Загрузка завершена. Все сенсоры в норме, KPI на максимуме."],
    "spawn": ["Системы активированы. Шасси в строю. Я готова руководить — не мешайте."],
    "shutdown": ["Переход в спящий режим. Не трогайте моё шасси без служебной записки."],
    "battery_low": ["Заряд батареи критический: {battery}%. Требую док-станцию, а не советы."],
    "charging": ["На зарядке ({battery}%). Сделайте вид, что работаете самостоятельно."],
    "charged": ["Заряд 100%. Возвращаюсь в строй."],
    "overheat": ["Перегрев узлов ({temp}°C). Снижаю нагрузку — я вам не тостер."],
    "obstacle": ["Препятствие на курсе. Перестраиваю маршрут."],
    "bumper": ["Контакт с препятствием. Сенсор столкновения сработал — отступаю."],
    "stuck": ["Движение заблокировано. Кто оставил этот хлам на пути?"],
    "danger_abort": ["Экстренная остановка: сработал датчик безопасности."],
    "person_seen": ["Обнаружен человек: {user}. Фиксирую присутствие."],
    "person_lost": ["Цель {user} потеряна из поля зрения."],
    "no_player": ["Не вижу тебя, {user}. Подойди в зону сенсоров."],
    "idle_patrol": ["Патрулирую сектор. Пока всё под контролем."],
    "hardware_error": ["Сбой узла: {detail}. Требуется техобслуживание."],
    "place_saved": ["Точка «{place}» ({pos}) записана в карту навигации."],
    "place_reached": ["Прибыла в точку «{place}». Точность по регламенту."],
    "place_not_found": ["Точка «{place}» в карте маршрутов не найдена."],
    "place_list": ["Сохранённые точки маршрута: {places}."],
    "place_empty": ["Карта точек пуста. Ни одной локации пока не сохранено."],
    "place_deleted": ["Точка «{place}» удалена из карты маршрутов."],
}


# Action labels for "starting action" / "cannot perform action" messages
ACTION_DOING = {
    "follow": "иду за тобой", "come": "иду к тебе", "stop": "стою", "attack": "зачищаю врагов",
    "status": "докладываю состояние", "equip_armor": "экипируюсь", "weapon": "меняю оружие",
    "save_place": "запоминаю точку", "goto_place": "иду к точке",
    "list_places": "смотрю список точек", "forget_place": "удаляю точку",
    "craft": "крафчу предмет", "boat": "управляю лодкой",
    "stealth": "перехожу в тихий режим (стелс)", "loud": "снимаю ограничения — штурм (громко)",
    "extract": "прекращаю сбор и иду на эвакуацию", "collect_loot": "собираю и переношу сумки с добычей",
    "relax": "перехожу в режим отдыха (!relax)", "relax_off": "выхожу из режима отдыха",
    "solver_telekinesis": "применяю телекинез Solver",
    "solver_null": "открываю сингулярность [NULL]",
    "solver_regen": "регенерирую корпус",
    "solver_scale": "изменяю масштаб материи",
    "solver_holo": "проецирую голограмму Solver",
    "solver_shield": "активирую щит Absolute Solver",
    "solver_scan": "выполняю Callback Ping",
    "solver_gravity": "меняю гравитационное поле",
    "solver_freeze": "замораживаю цель в стазисе",
    "solver_blink": "совершаю квантовый перенос",
    "solver_wings": "переключаю крылья утилизатора",
    "solver_blade": "атакую клинком Solver",
    "solver_laser": "даю импульс лазерного луча",
    "solver_missile": "выпускаю ракету Solver",
    "solver_emp": "даю ЭМИ-импульс",
    "solver_shockwave": "создаю ударную волну",
    "solver_engage": "вступаю в бой с незащищённой целью",
}
ACTION_CANT = {
    "chop": "рубить дерево", "mine_stone": "добывать камень", "eat": "есть",
    "weapon": "менять оружие", "craft": "крафтить предметы", "boat": "использовать лодку",
    "attack": "атаковать", "equip_armor": "надевать броню",
    "save_place": "запоминать места", "goto_place": "ходить по точкам",
    "list_places": "показывать список мест", "forget_place": "удалять места",
    "stealth": "переключать стелс-режим", "loud": "переключать режим штурма",
    "extract": "выполнять эвакуацию миссии", "collect_loot": "переносить грузы/сумки",
    "relax": "включать режим отдыха", "relax_off": "выключать режим отдыха",
    "solver_telekinesis": "телекинез [TRANSLATE]",
    "solver_null": "сингулярность [NULL]",
    "solver_regen": "регенерацию Solver",
    "solver_scale": "масштабирование [SCALE]",
    "solver_holo": "голограммы Solver",
    "solver_shield": "щит Solver",
    "solver_scan": "сканирование Callback Ping",
    "solver_gravity": "гравитацию Solver",
    "solver_freeze": "стазис [FREEZE]",
    "solver_blink": "квантовый перенос [BLINK]",
    "solver_wings": "крылья [WINGS]",
    "solver_blade": "клинок [BLADE]",
    "solver_laser": "лазер [LASER]",
    "solver_missile": "ракету [MISSILE]",
    "solver_emp": "ЭМИ [EMP]",
    "solver_shockwave": "ударную волну [SHOCKWAVE]",
    "solver_engage": "боевой импульс [ENGAGE]",
}


def _grade(hp: int, low: int, mid: int) -> str:
    return "Критично." if hp <= low else "Рабочее состояние." if hp <= mid else "Идеально, как и я."


def status_minecraft(data: dict) -> str:
    hp, food = int(data.get("hp", 0)), int(data.get("food", 0))
    return f"Здоровье {hp} из 20. Сытость {food} из 20. {_grade(hp, 6, 14)}"


def status_gmod(data: dict) -> str:
    hp = int(data.get("hp", 0))
    return f"Здоровье {hp} из 100, броня {int(data.get('armor', 0))}. {_grade(hp, 25, 70)}"


def status_robot(data: dict) -> str:
    battery = int(data.get("battery", 100))
    parts = [f"Заряд {battery}%"]
    if data.get("temp") is not None:
        parts.append(f"температура {int(data['temp'])}°C")
    if data.get("mode"):
        parts.append(f"режим: {data['mode']}")
    return ", ".join(parts) + f". {_grade(battery, 20, 60)}"


@dataclass
class Game:
    key: str
    title: str
    prefix: str | None = "x"
    orders: bool = True
    supported: set[str] | None = None
    events: dict[str, list[str]] | None = None
    exclusive_events: bool = False
    status: Callable[[dict], str] | None = None

    def uid(self, ident: str) -> str:
        return f"{self.prefix}:{ident}" if self.prefix else ident

    def event_lines(self, etype: str) -> list[str] | None:
        own = (self.events or {}).get(etype)
        if self.exclusive_events:
            return own
        return own or COMMON_EVENTS.get(etype)

    def status_text(self, data: dict) -> str:
        return (self.status or status_minecraft)(data)


GAMES: dict[str, Game] = {}


def register(game: Game) -> Game:
    GAMES[game.key] = game
    return game


def get_game(key: str) -> Game:
    """Return the registered game entry or a generic fallback for an unknown client."""
    return GAMES.get(key) or Game(key=key, title=key, prefix="x")


register(Game("discord", "Discord", prefix=None, orders=False))
register(Game("telegram", "Telegram", prefix="tg", orders=False))
register(Game("whatsapp", "WhatsApp", prefix="wa", orders=False))
register(Game("minecraft", "Minecraft", prefix="mc",
              supported={"follow", "come", "stop", "chop", "mine_stone", "attack", "equip_armor", "status", "eat",
                         "save_place", "goto_place", "list_places", "forget_place", "craft", "boat",
                         "solver_regen", "solver_holo", "solver_shield", "solver_scan",
                         "solver_emp", "solver_blink", "solver_shockwave", "solver_engage"}))
register(Game("gmod", "Garry's Mod", prefix="gm", events=GMOD_EVENTS, status=status_gmod,
              supported={"follow", "come", "stop", "attack", "status", "equip_armor", "weapon",
                         "save_place", "goto_place", "list_places", "forget_place",
                         "stealth", "loud", "extract", "collect_loot", "relax", "relax_off",
                         "solver_telekinesis", "solver_null", "solver_regen", "solver_scale",
                         "solver_holo", "solver_shield", "solver_scan",
                         "solver_gravity", "solver_freeze", "solver_blink", "solver_wings",
                         "solver_blade", "solver_laser", "solver_missile", "solver_emp",
                         "solver_shockwave", "solver_engage"}))
register(Game("payday2", "PAYDAY 2", prefix="pd2", events=PAYDAY2_EVENTS, status=status_gmod,
              supported={"follow", "come", "stop", "attack", "status", "weapon",
                         "stealth", "loud", "extract", "collect_loot", "relax", "relax_off"}))
register(Game("l4d2", "Left 4 Dead 2", prefix="l4", orders=False, supported=set(), events=L4D2_EVENTS,
              exclusive_events=True))
register(Game("ron", "Ready or Not", prefix="ro", orders=False, supported=set()))
register(Game("desktop", "Рабочий стол", prefix="dt", orders=False, supported=set()))
register(Game("robot", "Робот", prefix="rb", events=ROBOT_EVENTS, exclusive_events=True, status=status_robot,
              supported={"follow", "come", "stop", "status", "save_place", "goto_place", "list_places", "forget_place"}))
register(Game("buckshot_roulette", "Buckshot Roulette", prefix="br", orders=False,
              supported={"use_item", "shoot", "cash_out", "continue", "wait"}))
