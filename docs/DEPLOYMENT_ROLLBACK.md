# Обновление и откат staging

Используйте только отдельный staging-проект и точный SHA из согласованной ветки. Не изменять `main` напрямую, не `git reset --hard`, не `down -v`, не удалять volumes/images автоматически. Скрипт `scripts.staging_release` запускается **на самом доверенном хосте** с локальным Docker socket, а не случайным remote context; файл env должен быть приватным. Скрипт не выводит секреты.

## Initial deploy

После `git checkout` согласованного коммита, пустой `git status`, приватного `.env.staging`:

```sh
SHA=$(git rev-parse HEAD)
python3 -m scripts.staging_release deploy --env-file .env.staging --sha "$SHA"
```

Если уже есть запущенный/остановленный backend, скрипт откажет без `--expected-current`. Проверить текущий образ по безопасной колонке `docker compose ps`; актуальный SHA в tag/OCI label. Не путать SHA исходников с образом. `STAGING_IMAGE_REF` в переменной команды указывает тот же образ для последующих `ps`, `exec`, `stop`. Не запускать одновременно два процесса deploy; для production нужен серверный deployment lock/CI. Если polling был включён, штатно остановить его отдельно, никогда не запускать второй экземпляр.

## Update

1. Сверить текущий образ `timepolis-staging:<старый SHA>` и проверить его сохранность.
2. Получить новый согласованный SHA в этом checkout (`git fetch`, безопасный fast-forward/checkout без потери локальных изменений). Проверить чистую рабочую копию, diff и схему. Скрипт запрещает dirty checkout и неверный SHA.
3. `python3 -m scripts.staging_release deploy --env-file .env.staging --sha <новый SHA> --expected-current <старый SHA>`: проверка Compose, stop polling guard, immutable candidate tag / revision, build, предварительная проверка конфигурации кандидата через одноразовый контейнер, онлайн backup + verify restore действующей БД, запуск нового backend/proxy, wait health + readiness. Старый образ и volumes сохраняются. Проверить `curl --fail http://127.0.0.1:18080/health`, мини-приложение и synthetic API вручную. Не перепривязывать внешний MAX.
4. При сбое остановиться. Сохранить код завершения, безопасную диагностику, backup и исходный volume; не выполнять автоматически DROP/restore. Если ошибка до замены, старый контейнер не заменяется. Если после замены, новая версия может быть нездорова. Нельзя обещать автоматический rollback схемы. Сверить версию schema, данные и совместимость настроек у Codex.

## Explicit image rollback

Только если руководитель подтвердил совместимость текущих SQLite данных и предыдущего образа, конфигурации proxy и окружения. Не меняет рабочую схему или базы, не откатывает файл SQLite. Сначала проверить pre-deploy backup и его manifest. Если старая версия потребует другую схему, не запускать её на этом volume: восстановить отдельно по BACKUP_RESTORE.md и согласовать ручной switch.

```sh
python3 -m scripts.staging_release rollback --env-file .env.staging --sha <старый SHA> --expected-current <новый SHA> --confirm-compatible
```

Предыдущий image должен существовать под точным tag с revision, `no-build`, здоровье проверяется. После переключения проверить бизнес-сценарий. Параметр `--confirm-compatible` означает явное решение оператора, не автоматический анализ схемы. Конфигурация proxy берётся из текущего checkout: отдельно восстановить совместимую конфигурацию через Git, если она менялась (без hard reset). Не путать rollback image и restore данных. Не удалять старые образы до подтверждения работоспособности и политики хранения.

**Испытания:** `check` на Compose конфигурации реально exit 0, валидатор и policy unit-тесты прошли; native smoke отказал невалидной конфигурации/каталогу/polling, остановка SIGTERM и restart сохранили синтетическую запись и сессию. После запуска Docker Desktop реальный Compose smoke (ARM64) подтвердил backup/restore, отказ невалидных candidate-настроек, restart, пересоздание контейнера со вторым образом (тот же код, отдельная revision-метка), явный возврат предыдущего image tag и сохранность записи/сессии. Это проверка фактического Compose image switch, не запуск всего CLI `staging_release deploy/rollback` и не откат схемы. На реальном VPS обязателен полный smoke, включая имитацию ошибочного кандидата, затем явный откат, проверка данных, resource metrics, TLS Caddy в контейнере и backup restore.

Проверка локального Docker общая с Compose smoke: разрешение фактического endpoint учитывает приоритет DOCKER_CONTEXT, далее pin через `docker --host` и очищенное окружение. Неразрешимый контекст, удалённый endpoint или неуспешный локальный preflight блокируют даже check; ошибку нельзя обходить подстановкой локального DOCKER_HOST поверх удалённого DOCKER_CONTEXT. Все дальнейшие команды используют проверенный адрес, в том числе backup, сборка, переключение и откат.
