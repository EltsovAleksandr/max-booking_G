# Закрытый staging TIMEPOLIS · 2.11

**Кандидат на независимый аудит.** Только SQLite MVP, синтетические данные, один backend, бот по умолчанию не запускается. Не production; не открывать порты наружу. `docker-compose.yml` разработки и PostgreSQL/Alembic не изменены.

## Архитектура

```
браузер владельца -> SSH tunnel -> 127.0.0.1:18080 (или :18443 TLS)
                                   Caddy reverse proxy
                                        | private network
                                      FastAPI (1 worker, UID 10001)
                                        | /data/booking.sqlite3 (named volume)
                   optional bot (1 polling, volume lock, outbound network)
                   optional PostgreSQL 17.12 (isolated pg-private, no host ports)
```

Нет backend-порта на хосте. Только loopback-порты proxy; SSH tunnel — граница закрытого доступа, firewall VPS должен запрещать внешний доступ к этим портам. Бот имеет отдельную сеть исходящего трафика только при явной активации. PG не подключается к SQLite или backend. По умолчанию `backend`, `proxy`; именованные volumes привязаны к имени проекта Compose, не используются volumes разработки. Один процесс и одна polling-реплика; `flock` в общем volume блокирует вторую polling-реплику в рамках того же volume (не между разными серверами). SQLite конкуренция и текущие фиксированные `slots` — ограничение.

Dockerfile копирует только runtime-файлы (не desktop/experiments/миграции/тесты, `.env`, виртуальное окружение и SQLite), UID/GID 10001, read-only rootfs и tmpfs, init process, log rotation `local` 10m × 3. Python 3.12 official multiarch OCI index digest, Caddy 2.10.2 и PostgreSQL 17.12 также зафиксированы. Для Linux amd64/arm64 заранее скачаны все 20 runtime-пакетов с CPython 3.12 wheels, SHA-256 lock и `--require-hashes --only-binary=:all:`. Наличие manifests и wheel packages подтверждено; реальная ARM64-сборка проверена ниже. AMD64 — пока manifests/wheels и native Linux, не Docker-сборка. Потребуется контроль обновлений образов/зависимостей и скан безопасности; старый digest не следует использовать бесконечно.

## Владельцу: пошаговый запуск после независимого аудита

1. Подготовить Linux VPS **только после согласования** и настроить ключевой SSH-доступ и firewall. Никаких внешних портов 18080/18443/8000/5432. Установить Docker Engine и Compose plugin по [официальной инструкции](https://docs.docker.com/engine/install/) (поддерживаемая версия ОС, нужная архитектура). Python 3.12 и Git нужны для локального release helper; только доверенный checkout. Проверить `docker version`, `docker compose version`, `docker info`. Не использовать удалённый Docker context, не запускать на существующих volumes.
2. На VPS клонировать разрешённый репозиторий и получить проверенный SHA после аудита. До merge — тестировать лишь отдельную ветку. `git status --short` должен быть пуст, `git rev-parse HEAD` совпадает с согласованным SHA. Не копировать старую `.env` или локальную SQLite.
3. Из корня создать новый файл **один раз**; используйте уникальные случайные секреты, не присылайте их в чат. Пример генерации без вывода секретов:

```sh
umask 077
python3 - <<'PY'
import secrets
from pathlib import Path
src = Path('.env.staging.example').read_text()
src = src.replace('SESSION_SECRET=\n', 'SESSION_SECRET='+secrets.token_hex(32)+'\n')
src = src.replace('STAGING_PG_PASSWORD=\n', 'STAGING_PG_PASSWORD='+secrets.token_hex(32)+'\n')
with Path('.env.staging').open('x') as out:
    out.write(src)
PY
chmod 600 .env.staging
```

Файл `.env.staging` игнорируется Git. `SESSION_SECRET` — 256 бит случайных hex; при смене существующие сессии прекращают действие. `ALLOW_DEBUG_LOGIN=0`, `BOOKING_DESKTOP_PREVIEW=0`, `STAGING_ENV=staging` обязательны. Ссылка `MINIAPP_URL` только HTTPS, без credentials/query/fragment. По умолчанию `.test`, не реальный MAX адрес. `BOT_TOKEN` оставьте пустым. При пустом токене MVP обслуживает статику, health и открытый каталог за закрытой границей доступа, но не может провести реальный вход MAX. Реальный бот включать только после независимой проверки MAX auth/API и отдельного решения; не используйте рабочий токен для smoke.
4. Проверить конфигурацию и запустить именно новый проект. Команда `check` не выводит значения переменных. `deploy` требует чистый checkout, точный SHA, локальный Docker socket, отсутствие polling, валидную конфигурацию. При первом запуске БД создаётся в новом volume, не в рабочей папке. Образ получает tag/revision SHA. Процесс обновления и ограничения — [DEPLOYMENT_ROLLBACK](DEPLOYMENT_ROLLBACK.md).

```sh
SHA=$(git rev-parse HEAD)
python3 -m scripts.staging_release check --env-file .env.staging --sha "$SHA"
python3 -m scripts.staging_release deploy --env-file .env.staging --sha "$SHA"
STAGING_IMAGE_REF="$SHA" docker compose --env-file .env.staging -f docker-compose.staging.yml ps
curl --fail http://127.0.0.1:18080/health
```

Если проверка не проходит, остановиться, сохранить volumes и безопасные диагностические сообщения. Не выполнять `down -v`, не включать debug. Владелец Linux должен проверить реальный Compose smoke ниже прежде, чем доверять запуску.
5. На Mac открыть SSH tunnel (`<user>@<host>` — пример заполнителей, не команда для подключения к неизвестному серверу):

```sh
ssh -N -L 18080:127.0.0.1:18080 '<user>@<host>'
```

Открыть `http://localhost:18080/`; внешнего публичного доступа нет. HTTP только внутри loopback/зашифрованного SSH tunnel; не переносить raw HTTP на внешний интерфейс. Не использовать реальные личные данные. Для защищённого автономного теста TLS: в .env.staging `STAGING_PROXY_FILE=Caddyfile.tls`; `STAGING_HTTPS_PORT` можно менять (по умолчанию 18443), Compose передаёт этот же порт в Caddy для HTTP→HTTPS. Внутренний порт контейнера остаётся 8443; пример использует `staging.example.test`, локальный CA, перенаправление HTTP на HTTPS; не настраивать публичный DNS, не получать ACME сертификат. Получить **только публичный корневой сертификат** через явную команду после запуска (не приватный ключ):

```sh
STAGING_IMAGE_REF="$SHA" docker compose --env-file .env.staging -f docker-compose.staging.yml exec -T proxy cat /data/caddy/pki/authorities/local/root.crt > staging-test-root.crt
curl --cacert staging-test-root.crt --resolve staging.example.test:18443:127.0.0.1 https://staging.example.test:18443/health
```

При использовании TLS через VPS нужен также SSH tunnel на выбранный `STAGING_HTTPS_PORT` (18443 в примере) и передача публичного CA по доверенному SSH. Если выбрали другой порт, замените 18443 в обеих частях команды curl и в параметрах SSH tunnel. После изменения `.env.staging` примените `docker compose up -d --no-build backend proxy` с тем же env-файлом и образом (пересоздание proxy при изменении port mapping); обычный restart не обновляет конфигурацию окружения. Не устанавливать тестовый CA глобально в доверенные корни устройства; curl проверяет его только в данном запросе. Native тест адаптировал адрес к localhost и случайным loopback-портам, не меняя системное доверие. Настоящий HTTPS-домен, firewall, SSL/TLS и MAX partner integration — после согласования; ни публичного домена, ни сертификата ACME сейчас нет. Caddy поддерживает WebSocket и streaming proxy; backend ещё не реализует соответствующие API, проверка этих протоколов отложена.
6. Остановить тестовый контур штатно, без удаления volume: `STAGING_IMAGE_REF="$SHA" docker compose --env-file .env.staging -f docker-compose.staging.yml stop`. Обновление и backup описаны отдельно. `/live` проверяет процесс, `/ready` — существующий SQLite, доступность данных и краткий `BEGIN IMMEDIATE`, `/health` proxy проверяет ready; healthcheck process+ready, proxy `/_proxy_health` только процесс. `/live`, `/ready`, `/desktop`, `/docs`, `/redoc`, `/openapi.json` не доступны через proxy. Не доверяем входящему Host (HTTP только localhost/127.0.0.1), backend `proxy_headers=False`, нет доверия forwarded данным. Ограничение тела 1 MB, connect/header timeouts, `no-store`, `no-referrer`, без заголовков, которые бы необоснованно блокировали iframe MAX. Caddy access/runtime logs отключены для приватности; backend пишет JSON UTC, фиксированный тип запроса, request_id, HTTP статус, duration_ms, error_id без URI, тела, headers и токенов. Docker inspection доступен администратору и **может раскрыть env**, поэтому доверять только владельцу VPS; для production перейти на полноценное хранилище секретов/file-based secrets. Не публиковать `docker compose config` без `--quiet`.

## Реальные испытания (запускать только на изолированном окружении)

```sh
python -m unittest -v
python -m unittest discover -s experiments/calendar -t .
python -m scripts.staging_smoke --native-caddy /path/to/verified/caddy
python -m scripts.staging_smoke --compose
```

Native smoke: реальный локальный Uvicorn+Caddy, временный каталог, HTTPS с доверенным только процессу CA, синтетические MAX-подписи, UI assets/API/booking/restart, backup/restore, отрицательные запросы, log canaries. **Не Docker-тест.** Docker smoke строго локальный daemon, уникальный проект/образ и случайные loopback-порты, создаёт только синтетические записи, переключает два образа с одинаковым исходником, но разными метками (это проверка переключения версии, не схемы), проверяет restart, backup/restore, debug, Host/размер, права процесса и отсутствие canaries. Проверяет фактическую Compose-конфигурацию со всеми профилями и ровно `NET_BIND_SERVICE` у proxy (все прочие capability отброшены); затем переключает proxy на TLS и проверяет 308 с путём/query и реальный 200 с проверкой сертификата на нестандартном loopback-порту. Останавливает свой контур, сохраняет volumes; не удаляет другие проекты и не отправляет сообщения MAX. После завершения вручную проверить `docker compose ps`, image size / `docker stats`, результат и место на диске. Если Docker-тест упал, не маскировать ошибку, сохранить статус. Для отдельной проверки `pg-prep` — только новый проект, пароль и новые volumes, `docker compose --profile pg-prep up -d postgres`; это не Alembic и не рабочая PG-схема.

## История первой приёмки 30.12.2026 (до запуска Docker Desktop)

| Проверка | Факт |
|---|---|
| База main | c509ecd1078b2dc62cff68603b29075129382d2f, PR #7 объединён. При разработке main продвинулся до 483ef01376eed7c19da4e2cbe51419334d88afa9: только четыре документа мобильного календаря (владелец подтвердил короткое напоминание на Mac + iPhone в 12:13 МСК). Стадия не меняет календарный код. |
| Среда | macOS 27.0.1 arm64, Python 3.12.10, SQLite 3.49.1, FastAPI 0.170.4, SQLAlchemy 2.0.59, Uvicorn 0.58.0 |
| Docker CLI | 29.10.1, Compose v5.8.1; `config --quiet` обычный и polling+pg-prep: exit 0 |
| Daemon / build / containers | `docker info` exit 1, docker.sock отсутствует. `open -a Docker`, открытие app bundle и `docker desktop start --timeout 60` не запустили Desktop (LS errors). Compose smoke exit 1 на daemon preflight: ни образов, ни контейнеров не было. |
| OCI + зависимости | официальные index manifests amd64+arm64 для всех трёх базовых образов, `pip download --require-hashes` для обеих архитектур exit 0, не сборка |
| Caddy | 2.10.2 официальный mac arm64 tarball, SHA-256 совпал с release checksum, обе конфигурации `validate`: exit 0 |
| Native HTTP/TLS | успешно: assets, 200/401/403/404/409/413/421, подписанная синтетическая сессия, запись, 308 и проверка CA, трафик loopback, не публичный MAX |
| Native persistence/backup | SIGTERM+restart, сохранение записи и прежнего session token, WAL online backup/restore и checksum, concurrent writer, отказ при порче backup |
| Native негативные | debug=1/несуществующий каталог/невалидный секрет/polling без opt-in отказ до подключения; приватные значения в логах не найдены |
| Unit/regressions | baseline 526 календарных +90 основных, 4 PG skipped; кандидат 526 +105 основных (15 новых), 4 PG skipped; 631 OK, exit 0 |
| Обновление/rollback | policy tests и native restart проверены; actual image switch/rollback и Compose persistence ещё НЕ испытаны |
| Измерения | native 25 последовательных GET каталога: в одном прогоне около 1,21 мс среднее; **не** VPS benchmark. RAM/CPU/образ/build/контейнеры не измерены, Docker недоступен. |

### Дополнительная проверка опубликованной версии

После `git push` отдельно клонирован опубликованный код `ee06675507284faf7d02b38496b962c15285ce91`, дерево `91465c5ffd5361133c2a6869469df8915aae2574`. На Mac заново прошли 526 календарных и 105 основных тестов, 4 PG live skipped (exit 0), native Caddy HTTP/HTTPS, backup/restore, сохранение сессии и записи после restart, лог privacy, обе Compose-конфигурации exit 0. На облачном Linux x86_64 (Python 3.12.16, SQLite 3.55.0) **реально установлен** весь runtime lock с `--require-hashes --only-binary=:all:`. Официальный Caddy 2.10.2 linux_amd64 tarball проверен по SHA-512 из release checksums. Native smoke exit 0, 15/15 staging tests exit 0, полный повтор 526 календарных +105 основных, 4 live skipped, exit 0. 25 последовательных GET каталога: среднее 2,25 мс (локальные синтетические данные, не VPS benchmark). На Linux нет `docker`, `dockerd`, `podman` и Docker socket; фактическая сборка/контейнерный запуск/rollback по-прежнему не проверены. Не выдавать native Linux за Docker.

### Повторная реальная Docker-проверка 30.12.2026 · исправление Caddy и внешнего TLS-порта

Docker Desktop запущен на Mac: daemon 29.10.1 linux/arm64, Compose v5.8.1, 8 CPU, 8 319 705 088 байт RAM. Исходный опубликованный `7f4037c` действительно собрал backend, он стал healthy, но Caddy завершался с `exec caddy failed: Operation not permitted`. Проверена причина: `/usr/bin/caddy cap_net_bind_service=ep` в официальном образе 2.10.2. Запуск `caddy version` с `cap_drop: [ALL]` завершился кодом 255; с добавлением только `NET_BIND_SERVICE` — код 0. Решение владельца и Codex: исключительно proxy `cap_drop: [ALL]`, `cap_add: [NET_BIND_SERVICE]`, `no-new-privileges:true` сохраняется; остальные контейнеры не получают новых capability и портов.

В изолированной копии с одной строкой исправления реальный полный Compose smoke завершился кодом 0: Docker image ARM64, две healthy службы, синтетическая авторизация, запись, checksum/restore, отказ невалидного кандидата, restart, переключение на второй image и откат с сохранением записи, проверка nonroot/логов; build/start 32,99 с, backend image 273 318 507 B, Caddy image 79 773 581 B. В отдельном TLS/PG проекте при портe 18443 `308` → HTTPS, TLS с проверенным тестовым CA `200`, `booking_staging|17.12`, все три healthy, PostgreSQL host ports отсутствуют. Idle backend 52,71 MiB (0,27% CPU), proxy 15,72 MiB (0,01%), PG 103,4 MiB (0,15%); SQLite volume 56 KiB, backups 4 KiB, PG volume 47 052 KiB. Это реальные наблюдения тестовых контейнеров на Mac, не VPS или нагрузочный benchmark.

Исправлена вторая проблема: Caddyfile.tls использует `{$STAGING_HTTPS_PORT}`, proxy получает тот же Compose-параметр, которым опубликован порт 8443. Значение по умолчанию задаёт Compose (18443), не Caddyfile. Регрессии: проверка исходной конфигурации и эффективного Compose JSON (все профили), отрицательные изменения capability, no-new-privileges, loopback-портов и redirect environment; Docker smoke требует случайный HTTPS-порт, отличный от 18443, проверяет Location с сохранением пути/query, TLS CA и недоверенный Host. Проверка читает эффективную конфигурацию в память, не печатает её или секреты.

**Итоговый код (capability + параметризованный порт), повтор на Mac:** `python -m unittest -v` exit 0 (107 OK, 4 skipped), 526 календарных OK (exit 0), всего 633 успешно; 17 staging tests, две новые регрессии. Native smoke exit 0, Caddy validate с `STAGING_HTTPS_PORT=25443` exit 0. Полный Docker smoke exit 0: проект `timepolis-smoke-a74b0866d5c9`, `Compose effective security/port configuration OK (profiles included)`, build/start 36,10 с, backup `restore: verified`, invalid candidate refused, image switch + rollback, `Compose HTTPS redirect 308 and verified TLS 200 on custom port 55537 OK`, auth/booking/nonroot/log privacy OK. Backend image 273 343 662 B; idle backend 53,96 MiB (0,31% CPU), proxy 15,52 MiB (0,01%). Отдельный проект `timepolis-smoke-default-47d404fb` c незаданным `STAGING_HTTPS_PORT`: все три healthy, HTTP Location `https://staging.example.test:18443/health`, TLS 200 с проверкой CA, SQL `booking_staging|17.12`, `docker inspect` proxy `CapAdd=[CAP_NET_BIND_SERVICE] CapDrop=[ALL] SecurityOpt=[no-new-privileges:true]`; backend `CapAdd=[] CapDrop=[ALL]`, PG `CapAdd=[]` host ports `map[]`. Exit 0. В Compose не включался реальный polling. Все созданные тестовые контейнеры остановлены, volumes сохранены. Не испытаны реальный MAX, AMD64 Docker build, PG backup/migrations, сценарий реального изменения схемы и VPS под нагрузкой.

### VPS (оценки, не измерения)

| Конфигурация | Оценка до измерений |
|---|---|
| 1 vCPU / 1 GB | Впритык даже для сборки и закрытого теста, не рекомендую как старт |
| 2 vCPU / 2 GB | Возможный минимум закрытого MVP (SQLite + Caddy), после smoke и замеров |
| 2 vCPU / 4 GB | Предпочтительный ориентир для небольшого пилота с будущим PG при подтверждённых замерах |
| 4 vCPU / 8 GB | Резерв на рост, преждевременно без пилотных данных |

Ни количество пользователей, ни реальная пропускная способность VPS под нагрузкой, ни production-ready не подтверждены. Свободное место на Mac при первом аудите около 43 GiB; Docker Desktop выделено 8 CPU и 7,748 GiB RAM. Точные ресурсы VPS неизвестны. Важнее измерить размер образов, RAM/CPU в простое и под нагрузкой, disk growth, p95 и ошибки при одновременных записях. После теста хранить объём/время/логи; PostgreSQL 17.12 и миграции испытать отдельно.

## Проект CI (только предложение, не workflow)

На PR: python3.12, установка зависимостей тестов, оба unit suite; Compose `config --quiet` с новым synthetic env; validate Caddy configs, build amd64 и arm64 на соответствующих runners (либо QEMU с явной отметкой), scan lock/SBOM и секреты, smoke в уникальном project/volumes, разбор логов и публикация только обезличенного отчёта. Никаких GitHub Secrets, registry push или auto-deploy. Runner обязательно с Docker, временными volumes; очистка только своих тестовых ресурсов после ревью (не `down -v` штатного staging). Отдельно проверить `MAX initData`, ACL тестовых профилей, reverse proxy, bot API, PostgreSQL, реальные ресурсы и QR/miniapp запуск. До этого staging не допускать к реальным пользователям.

### Повторный аудит endpoint Docker (30.12.2026)

Codex обнаружил блокирующую ошибку: проверка одного DOCKER_HOST могла пропустить удалённый DOCKER_CONTEXT. Общий модуль `scripts/staging_docker.py` теперь разрешает endpoint по правилам CLI: явный именованный DOCKER_CONTEXT раньше DOCKER_HOST; специальный контекст default проверяется через CLI как host-based; при отсутствии обоих переменных выбранный контекст получается через context show и инспектируется по явному имени. Эти команды читают локальные метаданные, не соединяются с удалённым daemon. Ошибка чтения, пустой, неоднозначный, не локальный endpoint или неуспешный pinned info прекращает операцию до Compose. TCP/SSH, относительные Unix-пути и удалённые named pipes запрещены. Все команды Docker (включая inspect, stats, build, rollback и stop) используют один сохранённый --host, очищенный DOCKER_CONTEXT, DOCKER_HOST с тем же адресом и встроенный default builder; buildx/bake-переопределения не направляют сборку в другой daemon. Не меняется глобальная конфигурация Docker. Проверка не способна доказать, что сам локальный socket не является настроенным администратором туннелем; запускать только на доверенном хосте. Документация: https://docs.docker.com/reference/cli/docker/ и https://docs.docker.com/build/builders/ (проверено 30.12.2026).

**Фактические тесты повторного аудита.** Mac Docker Desktop 29.10.1 / Compose v5.8.1. 9 новых unit-регрессий, 116 основных успешно + 4 PG Live skipped, 526 календарных успешно (642 всего). В отдельном Docker config без изменения текущего контекста созданы метаданные `audit-remote` (вымышленный SSH-host, без соединения) и `audit-local`. Конфликт локального DOCKER_HOST/удалённого DOCKER_CONTEXT: настоящий CLI release deploy и smoke exit 2, тестовый project не создан; default + удалённый host exit 2; обратный конфликт разрешился в локальный context/info exit 0. Полный Docker smoke `timepolis-smoke-8cf0f43910ff` exit 0: effective security, build/start 32,78 с, booking, backup/restore, отказ невалидного кандидата, restart, переключение образа, HTTPS 55773 (308/200), nonroot/privacy; контейнеры остановлены.

**Реальный CLI release**, отдельный проект `timepolis-staging-release-44ffdee259`: исходный опубликованный образ 2d9f3f0 (initial deploy exit 0), синтетическая запись и сеанс; проверка нового чистого кандидатного checkout 3c27061 exit 0, неверный expected-current exit 2 и прежний образ не изменён; deploy с правильным ожидаемым SHA exit 0, backup и отдельная проверка restore (1 файл, verified), прежняя запись/сеанс доступны, label и фактический image подтверждены. Rollback без --confirm-compatible exit 2, образ не изменён; rollback с подтверждением exit 0, вернулся образ 2d9f3f0, запись/сеанс сохранены. Обе службы остановлены, 4 volume сохранены. Проверено переключение разных Git SHA с одной SQLite-схемой, не миграция. После фиксации отчёта повторно перепроверить опубликованный commit. Публичный запуск и удалённые Docker-серверы исключены.
