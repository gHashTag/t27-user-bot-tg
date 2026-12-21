# Каталог функций `house_bot` → модули `t27-user-bot-tg`

Read-only инвентаризация `/root/house_bot` на `t27-vps` (`2026-12-21`). Никаких секретов, прод-базы и расписания не изменялись.

## Принятая граница переноса
- **Переносим в первую очередь (ветка `feat/crm-core`):** CRM-ядро (`crm/crm_api.py`, `crm/crm_migrate.py`, `crm/outreach_safety.py`).
- **Не переносим в userbot (остаются отдельными сервисами через API):** постинг в Instagram/Facebook/Threads, оплаты NowPayments, админ-панель, видео-пайплайн, Google Sheets/Drive-бэкапы и серверная инфра.
- **Все будущие отправки из userbot:** только через `runner/ub_runner.py` (allowlist, `--plan → --apply`, аудит `evidence/outgoing-audit.jsonl`) и с сохранением лимитов `outreach_safety.py` (`25/день`, пачки по `8`, пауза `900` с, деградация при `2` флуд-блоках до `15`, полный стоп при `3` за `7` дней, `PeerFloodError` → пауза `48` ч).
- **Примечание по `sla_alerts`:** в живой `crm.db` присутствует таблица `sla_alerts` (создаётся `sla_check.py`, вне исходного `crm_api.py`).

## 1. PM2-процессы (18 `online`)

| PM2-процесс | Скрипт | Зависимости / каналы | Базы / сессии | Куда в новой архитектуре |
|---|---|---|---|---|
| `house-bot` | `bot.py` | Telegram Bot API, `crm_api` | `users.db`, `pm.db` | **CRM-адаптер** (подключение к `crm/`) |
| `lead_receiver` | `lead_receiver.py` | Flask HTTP API, LLM, Bot API, `crm_api` | `bookings.db`, `users.db` | **CRM API** (отдельный HTTP-сервис → `crm/`) |
| `catalog_api` | `catalog_api.py` | Flask HTTP API, Bot API | `catalog_users.db`, `warm.db` | Отдельный сервис (каталог) |
| `parser` | `parser_loop.py` | обёртка над `parser.py` (Telethon) | `parser_session` (прод) | Модуль парсинга (после CRM-ядра, новая сессия) |
| `object_parser` | `object_parser.py` | Telethon, Google Sheets, Bot API | `objects.db`, `posted.db`, `object_parser_session` | Модуль парсинга объектов (отдельно) |
| `developer_verify` | `developer_verify.py` | Telethon, Google Sheets, LLM | `dev_verify.db`, `developer_verify_session` | Модуль верификации (shadow mode позже) |
| `advisor` | `advisor_bot.py` | LLM, Bot API | `pm.db` | Отдельный бот |
| `task-orchestrator` | `task_orchestrator_bot.py` | LLM, Bot API | `task_orchestrator.db` | Отдельный сервис |
| `system-orchestrator` | `system_orchestrator.py` | внутренний | `objects.db`, `orchestrator.db` | Отдельный сервис |
| `healer` | `admin_healer.py` | LLM, Bot API | `healer.db` | Отдельный сервис (мониторинг) |
| `dev-bot` | `dev_bot.py` | Telethon, Bot API, `outreach_safety` | `dev_tasks.db` | Отдельный бот (оставить `/stop_mailing`) |
| `admin-panel` | `admin_panel.py` | Flask HTTP API, LLM, Bot API | — | **Не переносить** (отдельный сервис) |
| `poster` | `poster.py` | Google Sheets, LLM, Bot API | `posted.db`, `image_index.db`, `used_images.db`, `videos.db` | **Не переносить** (контент) |
| `b2b_poster` | `b2b_poster.py` | Bot API | `b2b_posted.db`, `posted.db`, `videos.db` | **Не переносить** (контент) |
| `instagram-poster` | `instagram_poster.py` | Meta IG API, Bot API | `instagram_posted.db` | **Не переносить** |
| `facebook-poster` | `facebook_poster.py` | Meta FB API, Bot API | `facebook_posted.db` | **Не переносить** |
| `threads-poster` | `threads_poster.py` | Meta Threads API | `threads_posted.db` | **Не переносить** |
| `media_server` | `python3 -m http.server 8891` | HTTP `127.0.0.1` | `public_media/` | **Не переносить** (статика) |

## 2. Cron-задачи (user crontab + `/etc/cron.d/giv_*`)

| Расписание (UTC) | Скрипт | Статус | Зависимости / каналы | Базы / сессии | Куда |
|---|---|---|---|---|---|
| `*/10 * * * *` | `sla_check.py` | active | `crm_api` | `crm.db` (`sla_alerts`) | **CRM-ядро (SLA)** |
| `*/15 * * * *` | `sync_users.py` | active | Google Sheets | `users.db`, `orchestrator.db` | CRM-интеграция (Sheets) |
| `0 * * * *` | `sync_housebook.py` | active | Google Sheets | `orchestrator.db` | Отдельно (каталог) |
| `0 */2 * * *` | `giv_sheets_to_catalog.py` | active | Google Sheets | каталог | Отдельно (каталог) |
| `15 * * * *` | `catalog_data_export.py` | active | — | `objects.db` | Отдельно (каталог) |
| `0 * * * *` / `0 13 * * *` | `object_status_sync.py` | active | Google Sheets, Bot API | `posted.db` | Отдельно (каталог) |
| `5 * * * *` | `object_parser.py --hourly` | active | Telethon, Sheets, Bot API | `objects.db`, `posted.db` | Сводка парсинга |
| `0 5 * * *` | `import_from_sheets.py` | active | Google Sheets | `objects.db` | Отдельно (каталог) |
| `0 6,10 * * *` | `send_agents.py` | active | Telethon, Bot API, `outreach_safety` | `agent_sender` (прод) | **Outreach** (позже, только через `ub_runner --plan→--apply`) |
| `20 6,14 * * *` | `send_clients_invite.py` | active | Telethon, Bot API, `outreach_safety` | `contacts.db`, `clients_invite_session` | **Outreach** (позже, только с согласием) |
| `0 1-14 * * *` / `0 13 * * *` | `warm_outreach.py` | active | Telethon, Sheets, Bot API | `users.db`, `warm_outreach_session` | **Outreach** (позже) |
| `*/30 1-14 * * *` / `0 13 * * *` | `partner_warmup.py` | active | Bot API | `users.db` | **Outreach** (позже) |
| `0 1-14 * * *` | `brain_followup.py` | active | Bot API | `brain.db` | CRM follow-up (после SLA) |
| `0 2 * * *` | `lead_metrics_daily.py` | active | Bot API | `lead_metrics.db` | CRM аналитика |
| `0 2 * * *` | `daily_claude_summary.py` | active | Bot API | — | Отдельно (отчёты) |
| `0 2 * * *` | `morning_pulse.py` | active | — | сводные БД | Отдельно (отчёты) |
| `0 20 * * *` | `kb_digest.py` | active | LLM | — | Отдельно |
| `0 6 * * *` | `budget_check.py` | active | — | `spend.db` | Отдельно (биллинг LLM) |
| `*/30 * * * *` | `check_killswitch.py` | active | Bot API | `spend.db` | Отдельно (killswitch) |
| `*/30 * * * *` | `storage_monitor.py` | active | Bot API | `storage_monitor.db` | Инфра |
| `*/30 * * * *` | `resource_monitor.py` | active | Bot API | `resource_monitor.db` | Инфра |
| `0 20 * * *` | `cleanup.py` | active | Bot API | — | Инфра |
| `0 3 * * *` | `backup_to_drive.py` | active | Google Drive, Bot API | бэкапы | Инфра |
| `0 7 * * *` | `sold_out_sweep.py` | active | Google Sheets | каталог | Отдельно (каталог) |
| `0 1 * * 1` | `meta_token_guard.py` | active | Meta API | — | **Не переносить** |
| `0 19 * * *` | `video_pipeline.py --batch 4` | active | LLM | `tasks.db`, `video.db`, `video_inventory.db` | **Не переносить** |
| `0 23 * * *` | `warm_parser.py` | active | Google Sheets | `warm.db` | Отдельно (каталог) |
| `30 23 * * *` | `warm_photos.py && build_catalog.py` | active | Google Sheets | `warm.db` | Отдельно (каталог) |
| `30 4 * * *` | `fetch_warm_photos.py` | active | HTTP | `warm.db` | Отдельно (каталог) |
| `0 5 * * *` | `generate_warm_descriptions.py --run` | active | LLM | `warm.db` | Отдельно (каталог) |
| `40 3 * * *` | `purge_news_assets.py` | active | — | `posted.db` | **Не переносить** |
| `0 */4 * * *` | `rss_ingest.py` | active | RSS | `posted.db` | **Не переносить** |
| `17 6 * * *` | `duckdns_update.sh` | active | DuckDNS | — | Инфра |
| `0 4 * * *` | `partner_followup.py` | `DISABLED_20260908` | Bot API | `pm.db` | Отключено |
| `15 * * * *` / `17 * * * *` | `sync_partners_to_sheets.py` | `DISABLED_20260908` | Google Sheets | `partners.db`, `pm.db` | Отключено |
| `0 4 * * *` | `broadcast.py` | `DISABLED_20260908` | Bot API | `broadcast.db`, `partners.db`, `users.db` | Отключено |
| `*/10 * * * *` | `payment_timeout_sweep.py` | `DISABLED_20260908` | NowPayments | `payments.db` | Отключено / **не переносить** |

## 3. Порядок безопасного переключения
1. Копия БД (не в git!) на сервере с предварительным бэкапом.
2. Shadow mode (`--plan` в `ub_runner.py`) на 1 неделю без реальных отправок.
3. Переключение строго по одной cron-задаче: старая строка комментируется `DISABLED_YYYYMMDD`, новая включается.
4. Откат: вернуть строку cron в `house_bot`.
