"""SQLAlchemy Core relational models; no engine, DDL or migration on import.

The logical schema is translated to a newly provisioned audit schema by the
test harness. Permanent Alembic revisions remain gated by the project plan.
"""

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    MetaData,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, ExcludeConstraint

SCHEMA = "booking_core"
metadata = MetaData(
    schema=SCHEMA,
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "pk": "pk_%(table_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
    },
)


def id_col():
    return Column("id", BigInteger, Identity(), primary_key=True)


def created():
    return Column(
        "created_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    )


def updated():
    return Column(
        "updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    )


def org_col(*, primary_key=False):
    return Column(
        "organization_id",
        BigInteger,
        ForeignKey(f"{SCHEMA}.organizations.id"),
        nullable=False,
        primary_key=primary_key,
    )


def profile_col(name="profile_id", *, nullable=False, primary_key=False):
    return Column(
        name,
        BigInteger,
        ForeignKey(f"{SCHEMA}.user_profiles.id"),
        nullable=nullable,
        primary_key=primary_key,
    )


def active():
    return Column("is_active", Boolean, nullable=False, server_default=text("true"))


def tenant_fk(columns, table, targets):
    return ForeignKeyConstraint(columns, [f"{SCHEMA}.{table}.{c}" for c in targets])


def name_check(column="name"):
    return CheckConstraint(f"length(btrim({column})) > 0", name=f"{column}_nonblank")


profiles = Table(
    "user_profiles",
    metadata,
    id_col(),
    Column("display_name", Text),
    active(),
    created(),
    updated(),
)
channels = Table(
    "channel_links",
    metadata,
    id_col(),
    profile_col(),
    Column("channel", Text, nullable=False),
    Column("external_user_id", Text, nullable=False),
    active(),
    created(),
    updated(),
    UniqueConstraint("channel", "external_user_id"),
    UniqueConstraint("profile_id", "channel"),
    name_check("channel"),
    name_check("external_user_id"),
)
organizations = Table(
    "organizations",
    metadata,
    id_col(),
    Column("name", Text, nullable=False),
    Column("timezone", Text, nullable=False),
    active(),
    created(),
    updated(),
    name_check(),
    name_check("timezone"),
)
owners = Table(
    "organization_owners",
    metadata,
    org_col(primary_key=True),
    profile_col(primary_key=True),
    Column("is_primary", Boolean, nullable=False, server_default=text("false")),
    active(),
    created(),
    updated(),
)
Index(
    "uq_organization_primary_owner",
    owners.c.organization_id,
    unique=True,
    postgresql_where=owners.c.is_primary & owners.c.is_active,
)
Index("ix_owner_profile_org", owners.c.profile_id, owners.c.organization_id)

staff = Table(
    "staff",
    metadata,
    id_col(),
    org_col(),
    profile_col(nullable=True),
    Column("display_name", Text, nullable=False),
    active(),
    created(),
    updated(),
    UniqueConstraint("organization_id", "id"),
    UniqueConstraint("organization_id", "profile_id"),
    name_check("display_name"),
)
positions = Table(
    "positions",
    metadata,
    id_col(),
    org_col(),
    Column("name", Text, nullable=False),
    Column("schedule_scope", String(5), nullable=False, server_default=text("'none'")),
    active(),
    created(),
    updated(),
    UniqueConstraint("organization_id", "id"),
    UniqueConstraint("organization_id", "name"),
    name_check(),
    CheckConstraint("schedule_scope IN ('none','own','org')", name="schedule_scope"),
)
# Rights are stored separately from profiles and ownership. Only the tested
# own-schedule permission is interpreted by the initial vertical slice.
permissions = Table(
    "position_permissions",
    metadata,
    Column("organization_id", BigInteger, primary_key=True),
    Column("position_id", BigInteger, primary_key=True),
    Column("permission", Text, primary_key=True),
    created(),
    tenant_fk(
        ["organization_id", "position_id"], "positions", ["organization_id", "id"]
    ),
    name_check("permission"),
)
employees = Table(
    "employees",
    metadata,
    id_col(),
    org_col(),
    profile_col(),
    Column("position_id", BigInteger, nullable=False),
    active(),
    created(),
    updated(),
    UniqueConstraint("organization_id", "profile_id"),
    tenant_fk(
        ["organization_id", "position_id"], "positions", ["organization_id", "id"]
    ),
)
cards = Table(
    "client_cards",
    metadata,
    id_col(),
    org_col(),
    profile_col(nullable=True),
    Column("display_name", Text, nullable=False),
    Column("phone", Text),
    created(),
    updated(),
    UniqueConstraint("organization_id", "profile_id"),
    UniqueConstraint("organization_id", "id"),
    UniqueConstraint("organization_id", "id", "profile_id"),
    name_check("display_name"),
)
services = Table(
    "services",
    metadata,
    id_col(),
    org_col(),
    Column("name", Text, nullable=False),
    Column("duration_minutes", Integer, nullable=False),
    Column("price_kopecks", BigInteger, nullable=False),
    active(),
    created(),
    updated(),
    UniqueConstraint("organization_id", "id"),
    name_check(),
    CheckConstraint("duration_minutes > 0", name="duration_positive"),
    CheckConstraint("price_kopecks >= 0", name="price_nonnegative"),
)

assignments = Table(
    "staff_services",
    metadata,
    Column("organization_id", BigInteger, primary_key=True),
    Column("staff_id", BigInteger, primary_key=True),
    Column("service_id", BigInteger, primary_key=True),
    active(),
    created(),
    updated(),
    tenant_fk(["organization_id", "staff_id"], "staff", ["organization_id", "id"]),
    tenant_fk(["organization_id", "service_id"], "services", ["organization_id", "id"]),
)
Index(
    "ix_assignments_service",
    assignments.c.organization_id,
    assignments.c.service_id,
    assignments.c.staff_id,
)
schedule = Table(
    "staff_schedule",
    metadata,
    id_col(),
    org_col(),
    Column("staff_id", BigInteger, nullable=False),
    Column("weekday", SmallInteger, nullable=False),
    Column("start_minute", SmallInteger, nullable=False),
    Column("end_minute", SmallInteger, nullable=False),
    created(),
    updated(),
    tenant_fk(["organization_id", "staff_id"], "staff", ["organization_id", "id"]),
    CheckConstraint("weekday BETWEEN 1 AND 7", name="weekday"),
    CheckConstraint(
        "0 <= start_minute AND start_minute < end_minute AND end_minute <= 1440",
        name="bounds",
    ),
)
schedule.append_constraint(
    ExcludeConstraint(
        (schedule.c.staff_id, "="),
        (schedule.c.weekday, "="),
        (func.int4range(schedule.c.start_minute, schedule.c.end_minute, "[)"), "&&"),
        using="gist",
        name="staff_schedule_no_overlap",
    )
)
exceptions = Table(
    "schedule_exceptions",
    metadata,
    id_col(),
    org_col(),
    Column("staff_id", BigInteger, nullable=False),
    Column("local_date", Date, nullable=False),
    Column("kind", String(10), nullable=False),
    Column("start_minute", SmallInteger),
    Column("end_minute", SmallInteger),
    created(),
    updated(),
    tenant_fk(["organization_id", "staff_id"], "staff", ["organization_id", "id"]),
    CheckConstraint(
        "(kind = 'closed' AND start_minute IS NULL AND end_minute IS NULL) OR "
        "(kind IN ('replace','block') AND start_minute IS NOT NULL AND end_minute IS NOT NULL "
        "AND 0 <= start_minute AND start_minute < end_minute AND end_minute <= 1440)",
        name="kind_bounds",
    ),
)
Index(
    "ix_exceptions_staff_date",
    exceptions.c.organization_id,
    exceptions.c.staff_id,
    exceptions.c.local_date,
)
Index(
    "uq_exception_closed",
    exceptions.c.staff_id,
    exceptions.c.local_date,
    unique=True,
    postgresql_where=exceptions.c.kind == "closed",
)
Index(
    "uq_exception_interval",
    exceptions.c.staff_id,
    exceptions.c.local_date,
    exceptions.c.kind,
    exceptions.c.start_minute,
    exceptions.c.end_minute,
    unique=True,
    postgresql_where=exceptions.c.kind != "closed",
)
bookings = Table(
    "bookings",
    metadata,
    id_col(),
    org_col(),
    profile_col("client_profile_id"),
    Column("staff_id", BigInteger, nullable=False),
    Column("service_id", BigInteger, nullable=False),
    Column("client_card_id", BigInteger, nullable=False),
    Column("starts_at", DateTime(timezone=True), nullable=False),
    Column("ends_at", DateTime(timezone=True), nullable=False),
    Column("organization_timezone", Text, nullable=False),
    Column("status", String(12), nullable=False, server_default=text("'confirmed'")),
    Column("service_duration_minutes", Integer, nullable=False),
    Column("service_price_kopecks", BigInteger, nullable=False),
    Column("client_name", Text, nullable=False),
    Column("client_phone", Text),
    Column("version", Integer, nullable=False, server_default=text("1")),
    Column("cancelled_at", DateTime(timezone=True)),
    created(),
    updated(),
    UniqueConstraint("organization_id", "id"),
    tenant_fk(
        ["organization_id", "staff_id", "service_id"],
        "staff_services",
        ["organization_id", "staff_id", "service_id"],
    ),
    tenant_fk(
        ["organization_id", "client_card_id", "client_profile_id"],
        "client_cards",
        ["organization_id", "id", "profile_id"],
    ),
    CheckConstraint(
        "status IN ('confirmed','completed','no_show','cancelled')", name="status"
    ),
    CheckConstraint(
        "isfinite(starts_at) AND isfinite(ends_at) AND starts_at < ends_at", name="time"
    ),
    CheckConstraint(
        "EXTRACT(EPOCH FROM (ends_at - starts_at)) = service_duration_minutes::bigint * 60",
        name="duration",
    ),
    CheckConstraint(
        "service_duration_minutes > 0 AND service_price_kopecks >= 0 AND version > 0",
        name="values",
    ),
    CheckConstraint(
        "(status = 'cancelled') = (cancelled_at IS NOT NULL)", name="cancelled"
    ),
    name_check("client_name"),
    name_check("organization_timezone"),
)
bookings.append_constraint(
    ExcludeConstraint(
        (bookings.c.staff_id, "="),
        (func.tstzrange(bookings.c.starts_at, bookings.c.ends_at, "[)"), "&&"),
        where=bookings.c.status != "cancelled",
        using="gist",
        name="bookings_no_staff_overlap",
    )
)
Index(
    "ix_bookings_org_start",
    bookings.c.organization_id,
    bookings.c.starts_at,
    bookings.c.id,
)
Index(
    "ix_bookings_client_start",
    bookings.c.client_profile_id,
    bookings.c.starts_at,
    bookings.c.id,
)
Index(
    "ix_bookings_staff_start",
    bookings.c.organization_id,
    bookings.c.staff_id,
    bookings.c.starts_at,
    bookings.c.id,
)
history = Table(
    "booking_history",
    metadata,
    id_col(),
    org_col(),
    Column("booking_id", BigInteger, nullable=False),
    profile_col("actor_profile_id"),
    Column("version", Integer, nullable=False),
    Column("kind", String(20), nullable=False),
    Column("before", JSONB),
    Column("after", JSONB, nullable=False),
    created(),
    tenant_fk(["organization_id", "booking_id"], "bookings", ["organization_id", "id"]),
    UniqueConstraint("booking_id", "version"),
)
operations = Table(
    "booking_operations",
    metadata,
    org_col(primary_key=True),
    profile_col("actor_profile_id", primary_key=True),
    Column("operation_id", String(128), primary_key=True),
    Column("fingerprint", String(64), nullable=False),
    Column("booking_id", BigInteger, nullable=False),
    created(),
    tenant_fk(["organization_id", "booking_id"], "bookings", ["organization_id", "id"]),
)
audit = Table(
    "audit_actions",
    metadata,
    id_col(),
    org_col(),
    profile_col("actor_profile_id"),
    Column("action", Text, nullable=False),
    Column("object_id", BigInteger, nullable=False),
    Column("safe_values", JSONB, nullable=False),
    created(),
)
org_settings = Table(
    "organization_settings",
    metadata,
    org_col(primary_key=True),
    Column("schedule_version", BigInteger, nullable=False, server_default=text("0")),
    Column("offer_version", BigInteger, nullable=False, server_default=text("0")),
    created(),
    updated(),
)
notification_settings = Table(
    "notification_settings",
    metadata,
    org_col(primary_key=True),
    Column("enabled", Boolean, nullable=False, server_default=text("true")),
    Column(
        "reminder_minutes",
        ARRAY(Integer),
        nullable=False,
        server_default=text("ARRAY[1440,120]"),
    ),
    created(),
    updated(),
    CheckConstraint(
        "cardinality(reminder_minutes) <= 3 AND array_position(reminder_minutes,NULL) IS NULL "
        "AND 15 <= ALL(reminder_minutes) AND 10080 >= ALL(reminder_minutes)",
        name="reminder_range",
    ),
    CheckConstraint(
        "(cardinality(reminder_minutes) < 2 OR reminder_minutes[1] <> reminder_minutes[2]) "
        "AND (cardinality(reminder_minutes) < 3 OR (reminder_minutes[1] <> reminder_minutes[3] "
        "AND reminder_minutes[2] <> reminder_minutes[3]))",
        name="reminder_unique",
    ),
)
# Only durable intent; no delivery adapter. No secret or contact copied.
outbox = Table(
    "notification_intents",
    metadata,
    id_col(),
    org_col(),
    Column("booking_id", BigInteger, nullable=False),
    Column("booking_version", Integer, nullable=False),
    profile_col("recipient_profile_id"),
    Column("kind", Text, nullable=False),
    Column("due_at", DateTime(timezone=True), nullable=False),
    Column("superseded", Boolean, nullable=False, server_default=text("false")),
    created(),
    tenant_fk(["organization_id", "booking_id"], "bookings", ["organization_id", "id"]),
    UniqueConstraint("booking_id", "booking_version", "kind"),
)
