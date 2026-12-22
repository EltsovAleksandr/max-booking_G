#!/usr/bin/env bash
# Временная проверка цикла Alembic upgrade/downgrade (этап 2.2, итерация v4).
#
# Запуск из корня проекта на машине с запущенной средой:
#   BOOKING_PG_TARGET=test bash scripts/check_alembic_cycle.sh
#
# Принципы:
# - целевая база задаётся ТОЛЬКО явно через BOOKING_PG_TARGET=test;
#   отсутствие цели или dev завершают выполнение до подключения;
# - временная история миграций изолирована: собственный каталог со своим
#   env.py и УНИКАЛЬНОЙ для каждого запуска таблицей версии; постоянная
#   таблица alembic_version не изменяется;
# - имена пробной таблицы и таблицы версии уникальны для каждого запуска,
#   отсутствие конфликтов проверяется до запуска;
# - временные объекты создаются явно в схеме public;
# - перед изменяющими запросами (включая DROP) фактическая база сверяется
#   через current_database() на КАЖДОМ новом соединении;
# - после успешного downgrade проверяется пустота собственной таблицы версии,
#   и удаляется только она; посторонние таблицы не удаляются никогда;
# - базы и Docker volumes скрипт не удаляет и не пересоздаёт;
# - при сбое ПОСЛЕ создания временной истории файлы и снимок СОХРАНЯЮТСЯ
#   (ненулевой код миграции не гарантирует отсутствия изменений в базе),
#   печатается процедура восстановления; при сбое до создания истории
#   временные файлы удаляются; повторный запуск не конфликтует.
set -euo pipefail
cd "$(dirname "$0")/.."

fail() {
  echo "ОШИБКА: $*" >&2
  exit 1
}

# Переменные состояния инициализируются до trap, чтобы cleanup не упал
# при set -u на раннем сбое.
SNAPSHOT=""
TMPDIR_RUN=""
STAGED=0     # временная история создана
APPLIED=0    # upgrade завершился с кодом 0

cleanup_ok() {
  [ -n "$TMPDIR_RUN" ] && rm -rf "$TMPDIR_RUN"
  [ -n "$SNAPSHOT" ] && rm -f "$SNAPSHOT"
}

cleanup_fail() {
  if [ "$STAGED" -eq 1 ]; then
    # Состояние базы недостоверно: ненулевой код миграции не гарантирует
    # отсутствия изменений (миграция могла примениться частично). Файлы
    # и снимок сохраняются до успешного восстановления.
    echo "" >&2
    echo "=== СОХРАНЕНО ДЛЯ ВОССТАНОВЛЕНИЯ ===" >&2
    echo "Временная история миграций: $TMPDIR_RUN" >&2
    echo "Снимок состояния базы:      $SNAPSHOT" >&2
    echo "Идентификаторы запуска:" >&2
    echo "  ревизия:         $REVISION" >&2
    echo "  пробная таблица: public.$TABLE" >&2
    echo "  таблица версии:  public.$VERSION_TABLE" >&2
    echo "" >&2
    if [ "$APPLIED" -eq 1 ]; then
      echo "Миграция успела примениться. Повторный downgrade (безопасно, только временная история):" >&2
    else
      echo "Состояние базы недостоверно: сбой мог произойти до, во время или после применения." >&2
      echo "Проверьте фактическое наличие объектов этого запуска:" >&2
      echo "  psql ... -d booking_test -c \"SELECT to_regclass('public.$TABLE'); SELECT to_regclass('public.$VERSION_TABLE');\"" >&2
      echo "Повторный downgrade (безопасен, только временная история):" >&2
    fi
    echo "  BOOKING_PG_TARGET=test python3 -m alembic -c $TMPDIR_RUN/alembic.ini downgrade base" >&2
    echo "После него таблица версии станет пустой; удалите только её:" >&2
    echo "  psql ... -d booking_test -c 'DROP TABLE IF EXISTS public.$VERSION_TABLE;'" >&2
    echo "Если downgrade не помог, пробная таблица удаляется ТОЛЬКО по имени этого запуска" >&2
    echo "(она отсутствовала в базе до начала запуска — проверено предпроверкой имён):" >&2
    echo "  psql ... -d booking_test -c 'DROP TABLE IF EXISTS public.$TABLE;'" >&2
    echo "Посторонние таблицы не удалялись. После восстановления каталог и снимок можно удалить." >&2
  else
    # Сбой до создания временной истории: база только читалась, файлы чистим.
    [ -n "$TMPDIR_RUN" ] && rm -rf "$TMPDIR_RUN"
    [ -n "$SNAPSHOT" ] && rm -f "$SNAPSHOT"
    echo "Сбой до создания временной истории: база только читалась, временные файлы удалены." >&2
  fi
}

trap 'rc=$?; if [ $rc -eq 0 ]; then cleanup_ok; else cleanup_fail; fi' EXIT

# --- 0. Явная цель: только test, без подмены (проверка до подключения) ---
python3 - <<'PY'
import os, sys

raw = os.environ.get("BOOKING_PG_TARGET")
if raw != "test":
    print(
        "ОШИБКА: требуется BOOKING_PG_TARGET=test, задано: "
        + ("нет значения" if raw in (None, "") else "<не выводится>")
        + ". Проверка выполняется до подключения к базе.\n"
          "Запуск: BOOKING_PG_TARGET=test bash scripts/check_alembic_cycle.sh",
        file=sys.stderr,
    )
    sys.exit(1)
PY

# --- 1. Предварительная проверка конфигурации (без подмены цели) ---
python3 - <<'PY'
import sys
from backend import pg_config

try:
    cfg, target = pg_config.resolve_target()
except pg_config.PgConfigError as exc:
    print(f"ОШИБКА: {exc}", file=sys.stderr)
    sys.exit(1)
if target != "test":
    print(f"ОШИБКА: целевая база {target!r}, требуется test.", file=sys.stderr)
    sys.exit(1)
print(f"Предпроверка: цель {target}, база {cfg.dbname}, хост {cfg.host}:{cfg.port}")
PY

# --- 2. Снимок состояния базы до запуска (для контроля неизменности) ---
SNAPSHOT="$(mktemp)"
python3 - <<'PY' > "$SNAPSHOT"
import sys
from backend import pg_config
import psycopg

cfg, _ = pg_config.resolve_target()
try:
    conn = psycopg.connect(**cfg.connection_params(), connect_timeout=5)
except psycopg.OperationalError:
    print("ОШИБКА: PostgreSQL недоступен (OperationalError). Проверьте, что запущен docker compose.", file=sys.stderr)
    sys.exit(1)
with conn:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        if cur.fetchone()[0] != pg_config.TEST_DB_NAME:
            print("ОШИБКА: база не booking_test", file=sys.stderr)
            sys.exit(1)
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
        for (name,) in cur.fetchall():
            print(f"table {name}")
        cur.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' "
            "AND tablename='alembic_version'"
        )
        if cur.fetchone():
            cur.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
            for (rev,) in cur.fetchall():
                print(f"revision {rev}")
PY
echo "Снимок состояния базы получен ($(wc -l < "$SNAPSHOT") строк)."

# --- 3. Временная изолированная история миграций ---
REVISION="t$(python3 -c 'import uuid; print(uuid.uuid4().hex[:31])')"
TABLE="__tmp_probe_${REVISION}"
VERSION_TABLE="tmp_version_cycle_${REVISION}"

TMPDIR_RUN="$(mktemp -d)"
STAGED=1
mkdir -p "$TMPDIR_RUN/versions"

cat > "$TMPDIR_RUN/alembic.ini" <<EOF
[alembic]
script_location = $TMPDIR_RUN
prepend_sys_path = $(pwd)

[loggers]
keys = root,alembic
[handlers]
keys = console
[formatters]
keys = generic
[logger_root]
level = WARNING
handlers = console
[logger_alembic]
level = INFO
handlers =
qualname = alembic
[handler_console]
args = (sys.stderr,)
level = NOTSET
formatter = generic
[formatter_generic]
format = %(levelname)-5.5s [%(name)s] %(message)s
EOF

cat > "$TMPDIR_RUN/env.py" <<EOF
"""Временное окружение Alembic: изолированная история, уникальная таблица версии в public."""
from alembic import context
from sqlalchemy import create_engine, pool

from backend import pg_config

config = context.config

pg_config_item, _ = pg_config.resolve_target()
pg_config.require_test_database(pg_config_item)

target_metadata = None
VERSION_TABLE = "$VERSION_TABLE"


def run_migrations_offline() -> None:
    context.configure(
        url=pg_config_item.sqlalchemy_url(),
        target_metadata=target_metadata,
        version_table=VERSION_TABLE,
        version_table_schema="public",
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(pg_config_item.sqlalchemy_url(), poolclass=pool.NullPool)
    try:
        with connectable.connect() as connection:
            pg_config.assert_actual_database_sqlalchemy(connection, pg_config.TEST_DB_NAME)
            connection.commit()
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                version_table=VERSION_TABLE,
                version_table_schema="public",
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
EOF

cat > "$TMPDIR_RUN/script.py.mako" <<'MAKO'
"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}
"""
from alembic import op
import sqlalchemy as sa

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = None
depends_on = None


def upgrade() -> None:
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    ${downgrades if downgrades else "pass"}
MAKO

cat > "$TMPDIR_RUN/versions/${REVISION}_tmp_probe.py" <<EOF
"""Временная проверочная миграция цикла; каталог удаляется после успешного прогона."""

from alembic import op
import sqlalchemy as sa

revision = "${REVISION}"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "${TABLE}", sa.Column("id", sa.Integer, primary_key=True), schema="public"
    )


def downgrade() -> None:
    op.drop_table("${TABLE}", schema="public")
EOF

# --- 3а. Отсутствие конфликтов имён до запуска (только чтение) ---
python3 - "$TABLE" "$VERSION_TABLE" <<'PY'
import sys
from backend import pg_config
import psycopg

table, version_table = sys.argv[1], sys.argv[2]
cfg, _ = pg_config.resolve_target()
try:
    conn = psycopg.connect(**cfg.connection_params(), connect_timeout=5)
except psycopg.OperationalError:
    print("ОШИБКА: PostgreSQL недоступен (OperationalError). Проверьте, что запущен docker compose.", file=sys.stderr)
    sys.exit(1)
with conn:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        if cur.fetchone()[0] != pg_config.TEST_DB_NAME:
            print("ОШИБКА: база не booking_test", file=sys.stderr)
            sys.exit(1)
        for name in (table, version_table):
            cur.execute("SELECT to_regclass(%s)", (f"public.{name}",))
            if cur.fetchone()[0] is not None:
                print(f"ОШИБКА: таблица {name} уже существует (конфликт имён)", file=sys.stderr)
                sys.exit(1)
print("Конфликтов имён нет.")
PY

echo "--- alembic upgrade head (временная история) ---"
python3 -m alembic -c "$TMPDIR_RUN/alembic.ini" upgrade head
APPLIED=1

# --- 4. После upgrade: таблица существует, ревизия записана (только чтение) ---
python3 - "$REVISION" "$TABLE" "$VERSION_TABLE" <<'PY'
import sys
from backend import pg_config
import psycopg

revision, table, version_table = sys.argv[1:4]
cfg, _ = pg_config.resolve_target()
try:
    conn = psycopg.connect(**cfg.connection_params(), connect_timeout=5)
except psycopg.OperationalError:
    print("ОШИБКА: PostgreSQL недоступен (OperationalError). Проверьте, что запущен docker compose.", file=sys.stderr)
    sys.exit(1)
with conn:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        if cur.fetchone()[0] != pg_config.TEST_DB_NAME:
            print("ОШИБКА: база не booking_test", file=sys.stderr)
            sys.exit(1)
        cur.execute("SELECT to_regclass(%s)", (f"public.{table}",))
        if cur.fetchone()[0] is None:
            print(f"ОШИБКА: таблица {table} не создана", file=sys.stderr)
            sys.exit(1)
        cur.execute(f'SELECT version_num FROM public."{version_table}"')
        revs = [r[0] for r in cur.fetchall()]
        if revision not in revs:
            print(f"ОШИБКА: ревизия {revision} не записана: {revs}", file=sys.stderr)
            sys.exit(1)
print(f"После upgrade: таблица {table} существует, ревизия записана.")
PY

echo "--- alembic downgrade base (временная история) ---"
python3 -m alembic -c "$TMPDIR_RUN/alembic.ini" downgrade base

# --- 5. После downgrade: пробной таблицы нет, таблица версии пуста;
#        проверка current_database перед изменяющим DROP ---
python3 - "$TABLE" "$VERSION_TABLE" <<'PY'
import sys
from backend import pg_config
import psycopg

table, version_table = sys.argv[1], sys.argv[2]
cfg, _ = pg_config.resolve_target()
try:
    conn = psycopg.connect(**cfg.connection_params(), connect_timeout=5)
except psycopg.OperationalError:
    print("ОШИБКА: PostgreSQL недоступен (OperationalError). Проверьте, что запущен docker compose.", file=sys.stderr)
    sys.exit(1)
with conn:
    with conn.cursor() as cur:
        # Обязательная проверка фактической базы перед изменяющим запросом.
        cur.execute("SELECT current_database()")
        if cur.fetchone()[0] != pg_config.TEST_DB_NAME:
            print("ОШИБКА: база не booking_test", file=sys.stderr)
            sys.exit(1)
        cur.execute("SELECT to_regclass(%s)", (f"public.{table}",))
        if cur.fetchone()[0] is not None:
            print(f"ОШИБКА: таблица {table} осталась после downgrade", file=sys.stderr)
            sys.exit(1)
        cur.execute("SELECT to_regclass(%s)", (f"public.{version_table}",))
        if cur.fetchone()[0] is None:
            print(f"ОШИБКА: таблица версии {version_table} не найдена", file=sys.stderr)
            sys.exit(1)
        cur.execute(f'SELECT count(*) FROM public."{version_table}"')
        if cur.fetchone()[0] != 0:
            print(f"ОШИБКА: таблица версии {version_table} не пуста после downgrade", file=sys.stderr)
            sys.exit(1)
        # Удаляется только собственная таблица версии ЭТОГО запуска
        # (отсутствовала в базе до запуска, проверено предпроверкой имён).
        cur.execute(f'DROP TABLE public."{version_table}"')
    conn.commit()
print("После downgrade: пробной таблицы нет; собственная таблица версии удалена.")
PY

# --- 6. Повторная проверка состояния базы: посторонние объекты не изменены ---
python3 - "$SNAPSHOT" "$TABLE" "$VERSION_TABLE" <<'PY'
import sys
from backend import pg_config
import psycopg

snapshot_path, table, version_table = sys.argv[1:4]
with open(snapshot_path, encoding="utf-8") as f:
    before = [line.strip() for line in f if line.strip()]

cfg, _ = pg_config.resolve_target()
try:
    conn = psycopg.connect(**cfg.connection_params(), connect_timeout=5)
except psycopg.OperationalError:
    print("ОШИБКА: PostgreSQL недоступен (OperationalError). Проверьте, что запущен docker compose.", file=sys.stderr)
    sys.exit(1)
with conn:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        if cur.fetchone()[0] != pg_config.TEST_DB_NAME:
            print("ОШИБКА: база не booking_test", file=sys.stderr)
            sys.exit(1)
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
        tables = [f"table {r[0]}" for r in cur.fetchall()]
        cur.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' "
            "AND tablename='alembic_version'"
        )
        revisions = []
        if cur.fetchone():
            cur.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
            revisions = [f"revision {r[0]}" for r in cur.fetchall()]
after = tables + revisions

for name in (table, version_table):
    if f"table {name}" in after:
        print(f"ОШИБКА: собственная таблица {name} осталась в базе", file=sys.stderr)
        sys.exit(1)

if sorted(before) != sorted(after):
    print("ОШИБКА: посторонние таблицы или постоянная история изменились", file=sys.stderr)
    print("До:", sorted(before), file=sys.stderr)
    print("После:", sorted(after), file=sys.stderr)
    sys.exit(1)
print("Список таблиц public и постоянная история не изменились.")
PY

echo "Цикл upgrade/downgrade прошёл успешно во временной изолированной истории."
echo "Повторный запуск возможен без конфликтов (имена уникальны)."
