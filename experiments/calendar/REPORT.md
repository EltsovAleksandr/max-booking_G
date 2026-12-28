# Технический отчёт · 2.10.1 · 26.12.2026

Исторический отчёт исходной изолированной проверки, сохранённый для аудита.
Логи исходной передачи не включены в Git. Повторная проверка от 28.12.2026 — ниже.

1. **Исходник.** Fetch конкретного SHA и detached checkout:
   `05f05bd4ad4d7fabf6fa6da5cbb585df79fc86a3` (CHANGE-032).
   Совпали удалённый HEAD, GitHub commit metadata и локальный rev-parse.
   Никаких новых коммитов и веток.
2. **Изученные файлы.** AGENTS.md, README.md, docs/PROJECT_PLAN.md,
   docs/CHECKPOINTS.md, docs/booking-core-v2-schema.md, docs/accounts.md,
   docs/desktop.md, docs/roles.md, docs/platform-admin.md.
   Изучены структура backend, модели/schema.sql, точки входа desktop/main
   и структура tests_pg, experiments/permissions, experiments/ratings.
   CHANGE-024/WANT-013 требуют единой идентичности, выбора подключений,
   защиты от устаревших версий и минимизации данных. Текущий backend
   использует SQLite/slots, а предметная PG-миграция ещё не является
   частью этого задания. Изменять их не требовалось.
3. **Структура.** calendar_models (immutable DTO), calendar_validation
   (strict validation, timezone), ics_generator (pure serialization),
   example_data (synthetic sample builder), tests, 4 ICS samples,
   requirements-test, README, REPORT. Отдельные логи в archive.
4. **Архитектура.** UTC for non-recurring VEVENT; локальный запрет перехода
   через полночь, стабильный HMAC UID, SEQUENCE из snapshot version,
   самостоятельный VCALENDAR без METHOD, VALARM фильтруется по now.
   Подробности и источники в README.
5. **Зависимости.** Runtime: Python standard library + IANA database.
   Test: icalendar 6.3.2 (BSD-2-Clause), python-dateutil 4.0.0
   (BSD-3-Clause), tzdata 2026.6 (Apache-2.0). Основной requirements не тронут.
6. **Фактическая среда:** Python 3.12.16 (Clang 23.1.3), Linux cloud,
   isolated venv; Git 2.56.1. Не запускались реальные календарные приложения.
7. **Тесты:** 110 отдельных unittest, включая отрицательные проверки
   входов, семь IANA-зон, DST, leap day, UI-independent data,
   повтор экспорта и UID, отмену, folding, emoji, alarms, URL и
   защиту полей. Несколько тестов используют subTest, они не считаются
   отдельными тестами.
8. **Фактический результат:** 110/110 OK, 0 ошибок, 0 пропусков,
   код завершения 0. См. tests.log. Изменения исходных tracked files:
   git diff --exit-code и git diff --cached --exit-code — 0;
   git status --porcelain показывает только новый experiments/calendar/.
   Основной проект, рабочая SQLite/PostgreSQL, Alembic, bot/frontend/backend
   не менялись, приложение не запускалось.
9. **Независимый парсинг:** 4 физических файла, 5 VEVENT, 10 VALARM,
   icalendar 6.3.2, корректные моменты 11:00Z–12:00Z (14–15 MSK),
   русские и английские подписи, две длительности -24h/-2h,
   байтовая длина строк <=75, CRLF; все условия проверены. См. parse.log.
   Парсинг не является сертификацией полной RFC-совместимости.
10. **Совместимость.** README содержит отдельную матрицу Apple, Google,
    Samsung, Huawei, Xiaomi, Honor, Яндекс, Outlook и других. Устройства,
    приложения и учётные записи НЕ тестировались; гарантий поведения импорта,
    уведомлений, обновления/отмены или подписки нет.
11. **Ограничения.** Одноразовые snapshots; не iTIP, не CalDAV, не API,
    нет recurrence, all-day, job scheduling, invite transport, storage,
    UI или авторизации. Нет PII-классификатора, DNS/security проверки ссылки,
    хранения namespace, проверки реальной принадлежности записи и прав:
    будущий серверный слой обязан их обеспечить. Обычный экспорт не
    автоматически обезличивает вид услуги. Существующая документация
    описывает требования будущей синхронизации, но не их реализацию.
12. **Открытые вопросы владельцу/техлиду.** Как хранить stable UID и namespace
    (per deployment vs отдельный opaque UUID в БД)? Что считается изменением
    календарной версии при переносе, смене мастера/услуги и отмене?
    Как отображать completed/no_show в экспортированном событии?
    Какой объём данных и consent по умолчанию (особенно медицинские услуги)?
    Какой approved HTTPS route/domain допустим без секретов? Как поддерживать
    iOS/Android без GMS, какие версии и календарные приложения тестировать
    первыми? Все вопросы — до интеграции, не новые продуктовые решения.
13. **SHA-256 и размер ZIP:** сообщаются в отдельной квитанции передачи
    (самоссылочный хеш не может быть записан внутрь того же архива).
    Включены только файлы этапа 2.10.1, без env/cache/repository/secrets.
14. **Повторная проверка:** из распакованного ZIP выполнить команды README:
    `python -m pip install -r experiments/calendar/requirements-test.txt`;
    `python -m experiments.calendar.example_data`;
    `python -m unittest -v experiments.calendar.test_ics_generator`.

**Точка остановки:** isolated stage 2.10.1, исходный SHA 05f05bd, код и тесты
для независимого аудита. Не начинать интеграцию до явно принятого решения.

## Повторная проверка при переносе в GitHub · 28.12.2026

- База: `05f05bd4ad4d7fabf6fa6da5cbb585df79fc86a3`; ветка `feature/2.10.1-calendar-ics`.
- Все 13 перенесённых файлов первоначально совпали побайтово с исходной поставкой; исходный Python-код, тестовые зависимости и примеры сохранены, README и отчёт уточнены для GitHub.
- Python 3.12.16; `pip check` — OK. `python -m unittest -v`: 94 теста, 90 успешно и 4 live PostgreSQL пропущены, exit 0.
- `python -m unittest -v experiments.calendar.test_ics_generator`: 110/110 OK, exit 0.
- 4 ICS совпали с результатом генератора; `icalendar` 6.3.2 прочёл 5 VEVENT и 10 VALARM; CRLF и предел 75 байт проверены.
- Артефакты запусков (логи, кэш, окружение, БД) не коммитятся. Данные примеров вымышленные.
- Реальный PostgreSQL и реальные календари не запускались; автоматическая синхронизация остаётся будущей задачей.
- На ревью передаётся кандидат 2.10.1. Не сливать и не начинать 2.10.2 без независимого аудита и отдельного задания.
