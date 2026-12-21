# LOOP_STATE — журнал цикла улучшений (append-only)

Одна строка на виток: дата, что проверено, что сделано, что найдено.

- 2026-12-21T06:15Z виток №1: репозиторий создан (gHashTag/t27-user-bot-tg, public), спека перенесена в specs/, эпик #1 и задачи #2-#15 созданы; исполнитель MTProto ub_runner.py + scenarios.json; инфраструктура loop/ заложена. Конкуренты: tgtest, tgintegration, tma-test-framework, graea, tg-qa, Botproof, telegym, BotMon. Ни один не совмещает релиз-гейт + 24/7 + откат + .t27-сценарии — наше окно.
