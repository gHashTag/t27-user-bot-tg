# t27-user-bot-tg

Юзербот-диспетчер для живого тестирования Telegram-ботов: пишет боту, нажимает кнопки,
открывает Mini App, сравнивает ответы со спеками и откатывает неудачные выкладки.

## Контур

Агент вносит изменение → выкладывает из git → юзербот проходит сценарий →
результат (тексты ответов, время, скриншоты Mini App) попадает в отчёт → агент сам
закрывает задачу или откатывает.

## Структура

- `specs/` — спецификации `.t27`: диспетчер, сценарии, правила безопасности, гейты,
  расписание мониторинга.
- `runner/` — исполнитель: `ub_runner.py` (Telethon/MTProto), `scenarios.json`.
- `loop/` — цикл улучшений: журнал, отчёт, состояние, регресс-чек, виток.
- `deploy/` — systemd-юнит и таймер (из git, не crontab).
- `docs/` — шаблон отчёта, откат.
- `.github/workflows/ci.yml` — синтаксис, JSON, секреты (gitleaks), регресс.

## Секреты

`api_id`, `api_hash` и файл сессии хранятся **только на VPS** (`EnvironmentFile`,
права 600, отдельный пользователь). Никаких секретов в чате и в git.

## Запуск

```bash
pip install -r runner/requirements.txt
python runner/ub_runner.py --list
python runner/ub_runner.py --scenario start-t27ai-bot
python runner/ub_runner.py --all
```

Первый сценарий: `/start` для `@t27ai_bot` и `@hermes_agent_t27_bot` (MTProto),
затем живая бронь через `@GoodTimeAgency_bot` (Mini App, Telegram Web).

## Цикл

```bash
bash loop/regression-check.sh   # первый шаг каждого витка
bash loop/loop-run.sh           # виток: регресс → живой прогон → отчёт → журнал
```

Таймер: `deploy/hermes-ub.timer` (каждые 15 минут, из git).
