#!/bin/bash
# Создание тестовой базы, миграционной роли и расширения btree_gist (этап 2.1).
# Выполняется автоматически при первом старте контейнера.
#
# Права:
# - btree_gist устанавливает администратор (POSTGRES_USER) при инициализации
#   обеих баз; SUPERUSER мигратору не предоставляется.
# - booking_migrator получает только CONNECT и USAGE/CREATE на schema public.
#
# Пароль роли передаётся переменной psql: :'migrator_pw' корректно экранирует
# SQL-литерал, прямой подстановки значения в SQL-текст нет.
set -euo pipefail
if [ "$POSTGRES_USER" = booking_migrator ]; then
  echo "POSTGRES_USER должен отличаться от booking_migrator." >&2
  exit 1
fi

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-'EOSQL'
  DO $$
  BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'booking_migrator') THEN
      CREATE ROLE booking_migrator LOGIN;
    END IF;
  END
  $$;
EOSQL

# Пароль передаётся переменной psql (:'migrator_pw' корректно экранирует
# SQL-литерал); SQL подаётся через quoted heredoc, а не параметр -c.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v migrator_pw="$PG_MIGRATOR_PASSWORD" <<-'EOSQL'
    ALTER ROLE booking_migrator PASSWORD :'migrator_pw';
EOSQL

# Обе базы должны существовать до выдачи прав.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -c "CREATE DATABASE booking_test;"
for DB in booking_dev booking_test; do
  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$DB" <<-'EOSQL'
    CREATE EXTENSION IF NOT EXISTS btree_gist;
    GRANT CONNECT ON DATABASE booking_dev TO booking_migrator;
    GRANT CONNECT ON DATABASE booking_test TO booking_migrator;
    GRANT USAGE, CREATE ON SCHEMA public TO booking_migrator;
EOSQL
done
