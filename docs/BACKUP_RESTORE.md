# SQLite backup / проверочное восстановление

Операции только на тестовом staging. SQLite online backup API (`Connection.backup`) читает согласованный снимок даже в WAL; не копировать открытую БД через `cp`/архив. `scripts.staging_sqlite` создаёт файл с UTC timestamp и случайным UUID, mode 0600, `O_EXCL`, сначала `.partial`, затем hard-link без перезаписи, SHA-256 sidecar. Успешная команда проверяет `PRAGMA integrity_check`, `foreign_key_check`, checksum и выполняет восстановление в отдельном временном каталоге; рабочий файл не перезаписывается. Тайм-аут прогресса backup 60с, возможный busy-тайм-аут драйвера 5с. При сбое сохранять состояние для расследования; незавершённый снимок без валидного manifest не является резервной копией. Проверка не гарантирует восстановление бизнес-смысла всех записей; контрольные выборки после реального восстановления нужны отдельно.

```sh
SHA=$(git rev-parse HEAD)
STAGING_IMAGE_REF="$SHA" docker compose --env-file .env.staging -f docker-compose.staging.yml exec -T backend python -m scripts.staging_sqlite backup
# Подставить имя из вывода backup (только выбранный файл):
STAGING_IMAGE_REF="$SHA" docker compose --env-file .env.staging -f docker-compose.staging.yml exec -T backend python -m scripts.staging_sqlite verify-restore /backups/booking-...sqlite3
# Настраиваемая политика: вывести кандидатов на ручную очистку после сверки внешней копии.
STAGING_IMAGE_REF="$SHA" docker compose --env-file .env.staging -f docker-compose.staging.yml exec -T backend python -m scripts.staging_sqlite retention-plan --keep 14
```

Никакого автоматического удаления. Снимки в отдельном named volume `backups`; он на том же сервере и не защищает от потери VPS. Будущая зашифрованная внешняя копия с отдельным доступом, проверкой checksum после скачивания, ротацией ключей и регулярным изолированным восстановлением; политику сроков хранения согласовать с владельцем. Не отправлять резервные копии внешним провайдерам сейчас. Хранить backup как конфиденциальные данные.

**Реальное восстановление** в отдельную новую базу/volume и ручной switch после решения Codex: остановить пишущие процессы, сохранить повреждённую базу и WAL, проверить manifest, восстановить в новый каталог, проверить schema и контрольные строки; исходную БД не заменять в автоматизации. Состояние ролей/сессий зависит от текущей архитектуры; SESSION_SECRET хранить защищённо отдельно, rotation инвалидирует сессии. Откат образа не является откатом данных.

**PostgreSQL:** будущий `pg_dump` с минимальными правами и `pg_restore` в отдельную пустую базу, регулярный test restore; далее PITR/WAL archive при необходимости; отдельная копия внешних объектов/ролей и зашифрованное хранилище. Существующий Alembic dev/test не нацелен на `booking_staging`; нужны новая схема, миграционная роль и согласованная процедура. PostgreSQL backup/restore не испытаны.

**Факт:** на Mac с SQLite 3.49.1 испытаны committed WAL data при незакоммиченной записи (попала только committed), параллельный писатель, checksum, corrupt file rejection, две уникальные копии, отказ overwrite, retention dry-run, независимый временный restore и сохранение записи после native restart. В повторном реальном Docker smoke на Mac (ARM64) backup/restore в изолированных volumes завершились успешно (checksum и `restore: verified`), запись сохранена при restart и смене/откате образа; PostgreSQL dump/restore отдельно не испытывался.
