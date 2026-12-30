# Готовность к развёртыванию · 2.11 (CHANGE-052)

Аудит исходного `main` c509ecd1078b2dc62cff68603b29075129382d2f, 30.12.2026. Только закрытый тестовый контур с синтетическими данными. Не production.

| Компонент | Состояние / запуск | Проблема | Критичность | Решение / действия Codex |
|---|---|---|---|---|
| FastAPI / miniapp | `backend.main:app`, HTML/CSS/JS из `miniapp`, единый origin | По умолчанию fallback SESSION_SECRET и локальная БД, debug логин, подробные ошибки сервера | P0 | Строгий staging entrypoint до импорта, одна реплика, закрытый proxy, секреты вводить отдельно |
| MAX auth | HMAC initData + токен сессии, TTL 24ч; публичные каталоги | Реальный формат и подпись MAX ещё не независимо сверены; нет общего управления сессиями | P0 для внешнего пилота | Не менять auth, synthetic fixture в тестах, проверка MAX и авторизации обязательна перед открытием |
| SQLite | `BOOKING_DB` или backend/booking.sqlite3, schema.initialize при импорте; engine foreign keys | Два процесса, конкуренция записи, нет защиты пересечений по длительности; резервная копия WAL | P1 | Один worker, один polling, общий изолированный volume, online backup API, rollback только приложения; нагрузка отдельным тестом |
| Bot | `python -m bot.bot`, httpx polling, тот же SessionLocal | Реальные endpoint/формат обновлений TODO, лог raw exception, дубли polling между серверами | P0 для реального bot | Профиль отключён, явное включение только после аудита; отдельный безопасный operational entrypoint, один экземпляр |
| Desktop/PWA | preview с кодом и in-memory ролями/сессиями, одноразовые демоданные | Не production auth, cookie/Host только локальные | P0 | Не копировать в staging image, запрет BOOKING_DESKTOP_PREVIEW, блок маршрута |
| PostgreSQL/Alembic | 17.12 dev/test, миграционный каркас, role/ratings/payment SQL experiments | Нет рабочей схемы v2 и SQLAlchemy моделей/перехода | P1 до пилота v2 | Отдельный профиль PG в staging, не подключать MVP и не мигрировать; отдельная история Alembic после согласования |
| Calendars | 526 тестов, независимый эксперимент | Нет рабочего HTTP endpoint/подписки/уведомлений | P2 | 2.10.6–2.10.8 остаются в плане; не интегрировать |
| Proxy | Нет | Публичный доступ, доверие заголовкам, TLS, размер запросов | P0 | Loopback + SSH tunnel/VPN, Caddy, TLS internal пример; публичный домен только после отдельного решения |
| Обновление/backup | Нет staging процедуры | Перезапись данных, риск несовместимости схемы | P0 | Согласованный backup, проверочный restore отдельно, неизменяемые теги и явный rollback образа |
| CI/мониторинг | В исходном дереве нет .github workflow | Нет CI smoke/скана образов | P2 | Проект CI в документации; без внешнего deploy |
| Ресурсы | Не измерены | Нельзя оценить RPS или количество пользователей | P3 | Измерения на Linux Docker после запуска |

Предпочтительно Caddy (меньше конфигурации HTTPS и обновления сертификатов для одного владельца), Nginx тоже подходит, но обычно требует отдельного управления сертификатами; [Caddy HTTPS](https://caddyserver.com/docs/automatic-https), [reverse proxy](https://caddyserver.com/docs/quick-starts/reverse-proxy), [ограничение тела](https://caddyserver.com/docs/caddyfile/directives/request_body), [Nginx proxy](https://nginx.org/en/docs/http/ngx_http_proxy_module.html), [Nginx WebSocket](https://nginx.org/en/docs/http/websocket.html), [Docker Compose health checks](https://docs.docker.com/reference/compose-file/workload-spec/), [Docker local logging](https://docs.docker.com/engine/logging/drivers/local/). Проверено 30.12.2026.

**Граница доступа.** HTTP через localhost / SSH tunnel, затем частный HTTPS (резервированный домен `.test`; не публичный сертификат). Не Basic Auth поверх всех API: он конфликтует с существующим Bearer в `Authorization`. Не публиковать домен, не создавать внешнюю инфраструктуру. Авторизация MAX, ACL тестовых профилей, ограничения на повторные запросы и интеграция MAX Bridge требуют отдельной проверки. Локальный debug не заменяет авторизацию. Без рабочей подписанной MAX сессии UI показывает ошибку входа, что ожидаемо; smoke проверяет синтетический подписанный запрос без реального MAX.
