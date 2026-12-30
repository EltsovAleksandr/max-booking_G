"""Read-only, deterministic catalog and data inspection for actual PostgreSQL."""

from __future__ import annotations
from sqlalchemy import text

CORE_TABLES = (
    "user_profiles",
    "channel_links",
    "organizations",
    "organization_owners",
    "staff",
    "positions",
    "position_permissions",
    "employees",
    "client_cards",
    "services",
    "staff_services",
    "staff_schedule",
    "schedule_exceptions",
    "bookings",
    "booking_history",
    "booking_operations",
    "audit_actions",
    "organization_settings",
    "notification_settings",
    "notification_intents",
)


def _normalize(value, schema):
    if isinstance(value, str):
        return value.replace(f'"{schema}".', "SCHEMA.").replace(schema + ".", "SCHEMA.")
    return value


def catalog(conn, schema, tables=None):
    """Compare actual structure, not Python object names or counts alone."""
    q = {
        "columns": """SELECT c.relname,a.attnum,a.attname,format_type(a.atttypid,a.atttypmod),
    a.attnotnull,a.attidentity,a.attgenerated,pg_get_expr(d.adbin,d.adrelid)
    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
    LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
    WHERE n.nspname=:s AND c.relkind IN ('r','p') ORDER BY c.relname,a.attnum""",
        "constraints": """SELECT c.relname,con.conname,con.contype,con.condeferrable,con.condeferred,con.convalidated,
    pg_get_constraintdef(con.oid,true)
    FROM pg_constraint con JOIN pg_class c ON c.oid=con.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname=:s ORDER BY c.relname,con.conname""",
        "indexes": """SELECT c.relname,ic.relname,i.indisunique,i.indisvalid,pg_get_indexdef(i.indexrelid)
    FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid JOIN pg_class ic ON ic.oid=i.indexrelid
    JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=:s
    ORDER BY c.relname,ic.relname""",
        "triggers": """SELECT c.relname,t.tgname,t.tgenabled,pg_get_triggerdef(t.oid,true)
    FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname=:s AND NOT t.tgisinternal ORDER BY c.relname,t.tgname""",
    }
    result = {}
    for k, query in q.items():
        result[k] = [
            tuple(_normalize(v, schema) for v in r)
            for r in conn.execute(text(query), {"s": schema})
            if tables is None or r[0] in tables
        ]
    if tables is None:
        result["functions"] = [
            tuple(_normalize(v, schema) for v in r)
            for r in conn.execute(
                text("""
          SELECT p.proname,pg_get_function_identity_arguments(p.oid),p.prosecdef,
            pg_get_userbyid(p.proowner),coalesce(p.proacl::text,''),pg_get_functiondef(p.oid)
          FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
          WHERE n.nspname=:s ORDER BY p.proname,pg_get_function_identity_arguments(p.oid)
        """),
                {"s": schema},
            )
        ]
        result["views"] = [
            tuple(_normalize(v, schema) for v in r)
            for r in conn.execute(
                text("""
          SELECT c.relname,pg_get_viewdef(c.oid,true) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname=:s AND c.relkind='v' ORDER BY c.relname
        """),
                {"s": schema},
            )
        ]
    return result


def data_snapshot(conn, schema, tables=CORE_TABLES):
    # Identifiers here are the fixed list above or explicitly inspected tables
    # from the same registered synthetic namespace.
    if (
        not schema.startswith(("tp213_", "booking_core_"))
        or not schema.replace("_", "").isalnum()
    ):
        raise ValueError("Invalid snapshot namespace")
    out = {}
    for name in sorted(tables):
        if not name.replace("_", "").isalnum():
            raise ValueError("Invalid table name")
        # to_jsonb supplies canonical key order; sort by row's own text, no IDs omitted.
        query = f'SELECT to_jsonb(t)::text FROM "{schema}"."{name}" t ORDER BY to_jsonb(t)::text'
        out[name] = conn.exec_driver_sql(query).scalars().all()
    return out


def acl_snapshot(conn, schema):
    rows = conn.execute(
        text("""
      SELECT c.relname,c.relkind,pg_get_userbyid(c.relowner),
           coalesce(c.relacl::text,'')
      FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
      WHERE n.nspname=:s AND c.relkind IN ('r','S','v') ORDER BY c.relname
    """),
        {"s": schema},
    )
    return [tuple(r) for r in rows]


def sequence_snapshot(conn, schema):
    names = (
        conn.execute(
            text(
                "select sequencename from pg_sequences where schemaname=:s order by sequencename"
            ),
            {"s": schema},
        )
        .scalars()
        .all()
    )
    return [
        (
            name,
            *conn.exec_driver_sql(
                f'SELECT last_value,is_called FROM "{schema}"."{name}"'
            ).one(),
        )
        for name in names
    ]
