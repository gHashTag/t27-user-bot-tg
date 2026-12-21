# ОТЧЁТ ЦИКЛА №1 — 2026-12-21

Юзербот-диспетчер `t27-user-bot-tg`: слабые места, конкуренты, план, реализация.

## 1. Слабые места и аномалии (найдено — статус)

| # | Аномалия | Статус |
|---|----------|--------|
| 1 | Спека лежала вне git, в папке бота на Mac | ✅ перенесена в `specs/userbot_dispatcher.t27`, репозиторий `gHashTag/t27-user-bot-tg` |
| 2 | Не было исполнителя — только декларация | ✅ `runner/ub_runner.py` (Telethon/MTProto), сценарии `/start`, evidence JSON |
| 3 | Не было релиз-гейта и мониторинга 24/7 | ✅ `loop/loop-run.sh` + `deploy/hermes-ub.timer` (каждые 15 минут, из git) |
| 4 | Не было отката | ✅ `docs/ROLLBACK.md`, `rollback_required` в спеке |
| 5 | Не было чат-админки `/ub` | ✅ `bin/tri ub status|run|runall|last|schedule|pause|resume` |
| 6 | Ложное срабатывание проверки секретов (паттерн матчил сам себя) | ✅ исключены скрипт и `*.md` из grep |
| 7 | Серверные логи юзербот не видит (`book_event insert`) | ⏳ M4: нужен read-only SSH или эндпоинт статуса брони |
| 8 | Тестовый режим брони не подтверждён в `good-time-agency` | ⏳ M4: пометить тестовые брони флагом, исключить из отчётов |
| 9 | Mini App требует `messages.requestAppWebView` + `prolongWebView` | ⏳ M3: юзербот получает адрес, браузерный агент кликает |
| 10 | Граница loopback в `t27b-browser-agent` не расширена | ⏳ M3: отдельная спека + GO владельца |
| 11 | Публичный репозиторий = риск секретов | ✅ `.gitignore` + gitleaks в CI |
| 12 | `tri` CLI отсутствовал | ✅ `bin/tri` с командами `ub` |

## 2. Конкуренты (декабрь 2026)

| Инструмент | Что делает | Чего нет |
|---|---|---|
| **tgtest** (k0te1ch) | YAML-сценарии + pytest, Telethon/MTProto, кнопки, `open_web_app` | нет релиз-гейта, 24/7, отката, чат-админки |
| **tgintegration** (josxa) | Pyrogram, BotController, `collect()`, клики по кнопкам | библиотека, не сервис |
| **tma-test-framework** | MTProto + Playwright + Mini App discovery + initData | нет релиз-контура |
| **graea** (estejosh) | Telethon + Playwright + vision-модель + DuckDB + `graea diff` | нет отката и `/ub`-команд |
| **tg-qa** (c-c0rtex) | source mining → сценарии → YAML → Mini App bridge + MCP | Claude Code плагин, не VPS-демон |
| **Botproof** (ahmardchain) | Telegram Web флоу + fix loop (fail → patch → redeploy → pass) | ручной цикл, нет спеки |
| **telegym** | нагрузочное тестирование (Bot API mock + k6) | не E2E-сценарии |
| **BotMon / MonitorBot / PingBot** | uptime-проверки `/check`/`/start` | только доступность, не сценарии |

**Наше окно:** единый контур «релиз-гейт + мониторинг 24/7 + откат + `.t27`-сценарии + чат-админка». Ни один конкурент не совмещает всё это.

## 3. Pareto: что даёт 80% за 20% усилий

| Приоритет | Действие | Почему |
|---|---|---|
| **P0** | Живой прогон `/start` на VPS с тестовым аккаунтом | доказывает, что бот отвечает; закрывает главный блокер |
| **P0** | systemd-таймер + алерт в админ-канал | ловит сбои без участия человека |
| **P1** | Релиз-гейт после выкладки + откат | не пускает плохой релиз дальше |
| **P1** | `/ub` команды в чате | управление без SSH |
| **P2** | Mini App через `requestAppWebView` + браузер | покрывает второй класс интерфейсов |
| **P2** | Проверка логов брони | закрывает спорный сценарий |

## 4. Декомпозированный план (очередь)

- [x] P0: репозиторий, спека, CI, `.gitignore`, gitleaks
- [x] P0: исполнитель MTProto `/start` + evidence
- [x] P0: loop-инфраструктура (журнал, состояние, регресс, виток)
- [x] P0: systemd-юнит и таймер (из git)
- [x] P1: `tri ub` CLI
- [ ] P0: живой прогон на VPS (нужны `TG_API_ID`/`TG_API_HASH`/`TG_SESSION`)
- [ ] P1: шлюз релиза после выкладки + откат
- [ ] P2: Mini App (`requestAppWebView`, `prolongWebView`, браузер)
- [ ] P2: канал проверки логов брони

## 5. Что проверено вживую

- `bash loop/regression-check.sh` → REGRESS CLEAN (t27c parse + test-report 12/12, JSON, секреты).
- `python -m py_compile runner/ub_runner.py` → OK.
- CI на PR #16: `checks` pass, `secrets` pass, GitGuardian pass → PR смержен.
- Репозиторий: https://github.com/gHashTag/t27-user-bot-tg
- Эпик #1, задачи #2–#15.

## 6. Три варианта сотрудничества на следующий цикл

1. **«Доказать /start»**: я довожу живой прогон `/start` для `@t27ai_bot` и `@hermes_agent_t27_bot` на VPS до PASS с evidence. От вас: тестовый аккаунт уже есть; нужен только один интерактивный логин (код из Telegram) и подтверждение, что `TG_API_ID`/`TG_API_HASH` лежат в `/etc/hermes/ub.env`.
2. **«Релиз-гейт»**: подключаю прогон после каждой выкладки и откат своей выкладки, чтобы плохой релиз не уходил дальше. От вас: GO на то, какие сервисы считаются «своей выкладкой» (hermes-telegam, t27ai_bot, good-time-agency).
3. **«Mini App»**: добавляю `messages.requestAppWebView`, `prolongWebView` и браузерную часть для `@GoodTimeAgency_bot` со скриншотами. От вас: GO на расширение границы loopback в `t27b-browser-agent`.

## 7. Три варианта ускорения по правилу Парето

1. **Один сценарий — один evidence** (P0): не строить матрицу, пока `/start` не зелёный. 20% усилий → 80% уверенности.
2. **Таймер + алерт вместо ручных проверок** (P0): 15-минутный цикл ловит сбои без человека; ручные прогоны — только для отладки.
3. **Переиспользовать `tgtest`-подобный YAML-формат** (P1): не писать свой DSL, а взять проверенный формат сценариев (send/expect/click/timeout) и генерировать его из `.t27`.

## 8. Следующий /goal

**Живой прогон `/start` на VPS: PASS с evidence для `@t27ai_bot`, затем `@hermes_agent_t27_bot`.**
