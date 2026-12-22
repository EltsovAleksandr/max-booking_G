#!/usr/bin/env bash
# Проверка локального PostgreSQL; состояние .env обрабатывает Compose.
set -euo pipefail
cd "$(dirname "$0")/.."

CID="$(docker compose ps -q db)"
if [ -z "$CID" ]; then
  echo "ОШИБКА: контейнер не запущен. Выполните docker compose up -d" >&2
  exit 1
fi
STATE="$(docker inspect --format '{{.State.Status}}' "$CID")"
HEALTH="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}unknown{{end}}' "$CID")"
echo "Состояние: $STATE; healthcheck: $HEALTH"
if [ "$STATE" != "running" ] || [ "$HEALTH" != "healthy" ]; then
  echo "ОШИБКА: контейнер не ready. См. docker compose logs db." >&2
  exit 1
fi

# Читаем переменные внутри контейнера; не разбираем и не исполняем .env
# самостоятельно, не передаём пароль в аргументах команд на хосте.
pg_migrator() {
  docker compose exec -T db bash -c '
    export PGPASSWORD="$PG_MIGRATOR_PASSWORD"
    exec psql -X -w -h 127.0.0.1 -U booking_migrator -v ON_ERROR_STOP=1 "$@"
  ' _ "$@"
}

MAPPING="$(docker compose port db 5432)"
if [[ ! "$MAPPING" =~ ^127\.0\.0\.1:[0-9]+$ ]]; then
  echo "ОШИБКА: ожидается публикация порта только на 127.0.0.1." >&2
  exit 1
fi
echo "Публикация порта: $MAPPING (TCP-проверки ниже внутри контейнера)"
for DB in booking_dev booking_test; do
  IDENTITY="$(pg_migrator -d "$DB" -t -A -c "SELECT current_database() || ':' || current_user || ':' || rolsuper::text FROM pg_roles WHERE rolname=current_user;")"
  if [ "$IDENTITY" != "$DB:booking_migrator:false" ]; then
    echo "ОШИБКА: неверная база, роль или привилегии: $DB" >&2
    exit 1
  fi
  EXT="$(pg_migrator -d "$DB" -t -A -c "SELECT count(*) FROM pg_extension WHERE extname='btree_gist';")"
  if [ "$EXT" != 1 ]; then
    echo "ОШИБКА: отсутствует btree_gist в $DB" >&2
    exit 1
  fi
  PROBE="__verify_pg_probe_${RANDOM}_${RANDOM}"
  pg_migrator -d "$DB" -c "BEGIN; CREATE TABLE public.$PROBE (staff_id bigint NOT NULL, period tstzrange NOT NULL, EXCLUDE USING gist (staff_id WITH =, period WITH &&)); ROLLBACK;" >/dev/null
  echo "$DB: мигратор без SUPERUSER, btree_gist и пробный EXCLUDE OK; DDL откачен."
done
echo "OK: проверки PostgreSQL внутри контейнера прошли."
echo "Проверка соединения с хоста через опубликованный порт — отдельно."
