-- Isolated prototype. Run inside a fresh transaction, then ROLLBACK.
-- This fixture represents the booking and its current bill, not a second payment table.
CREATE TEMP TABLE vp_booking_fixture (
    organization_id bigint NOT NULL,
    booking_id bigint NOT NULL,
    bill_version integer NOT NULL DEFAULT 1 CHECK (bill_version > 0),
    currency_code text NOT NULL DEFAULT 'RUB' CHECK (currency_code COLLATE "C" ~ '^[A-Z]{3}$'),
    total_minor bigint NOT NULL CHECK (total_minor >= 0),
    zero_verified boolean NOT NULL DEFAULT false,
    received_minor bigint NOT NULL DEFAULT 0 CHECK (received_minor BETWEEN 0 AND total_minor),
    PRIMARY KEY (organization_id, booking_id),
    UNIQUE (organization_id, booking_id, currency_code)
);

CREATE TEMP TABLE visit_payments (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id bigint NOT NULL,
    booking_id bigint NOT NULL,
    request_key text NOT NULL CHECK (btrim(request_key) <> ''),
    amount_minor bigint NOT NULL CHECK (amount_minor >= 0),
    currency_code text NOT NULL DEFAULT 'RUB',
    method text NOT NULL CHECK (method IN ('cash','card','sbp','transfer','other','unknown')),
    occurred_at timestamptz NOT NULL CHECK (isfinite(occurred_at)),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by bigint NOT NULL CHECK (recorded_by > 0),
    replaces_id bigint UNIQUE,
    reason text,
    UNIQUE (organization_id, request_key),
    UNIQUE (organization_id, booking_id, id),
    FOREIGN KEY (organization_id, booking_id, currency_code)
        REFERENCES pg_temp.vp_booking_fixture (organization_id, booking_id, currency_code),
    FOREIGN KEY (organization_id, booking_id, replaces_id)
        REFERENCES pg_temp.visit_payments (organization_id, booking_id, id),
    CHECK (occurred_at <= recorded_at),
    CHECK ((replaces_id IS NULL AND amount_minor > 0 AND reason IS NULL)
        OR (replaces_id IS NOT NULL AND replaces_id < id AND nullif(btrim(reason),'') IS NOT NULL))
);

CREATE FUNCTION pg_temp.vp_stamp() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'Append a correction instead' USING ERRCODE = '55000';
    END IF;
    NEW.recorded_at := clock_timestamp();
    RETURN NEW;
END $$;

CREATE TRIGGER vp_append BEFORE INSERT OR UPDATE OR DELETE ON pg_temp.visit_payments
FOR EACH ROW EXECUTE FUNCTION pg_temp.vp_stamp();
CREATE TRIGGER vp_no_truncate BEFORE TRUNCATE ON pg_temp.visit_payments
FOR EACH STATEMENT EXECUTE FUNCTION pg_temp.vp_stamp();

-- Only successful inserts affect the balance. Concurrent writers update the same
-- booking row. Compare before adding to avoid overflow at the BIGINT boundary.
CREATE FUNCTION pg_temp.vp_apply() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    previous bigint := 0;
    delta bigint;
BEGIN
    IF NEW.replaces_id IS NOT NULL THEN
        SELECT amount_minor INTO previous FROM pg_temp.visit_payments
        WHERE id = NEW.replaces_id AND organization_id = NEW.organization_id
              AND booking_id = NEW.booking_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Missing payment in this booking' USING ERRCODE = '23503';
        END IF;
    END IF;
    delta := NEW.amount_minor - previous;
    UPDATE pg_temp.vp_booking_fixture
       SET received_minor = received_minor + delta, zero_verified = true
     WHERE organization_id = NEW.organization_id AND booking_id = NEW.booking_id
       AND currency_code = NEW.currency_code AND total_minor > 0
       AND delta <= total_minor - received_minor;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Invalid booking, currency or balance' USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END $$;

CREATE TRIGGER vp_apply AFTER INSERT ON pg_temp.visit_payments
FOR EACH ROW EXECUTE FUNCTION pg_temp.vp_apply();

-- Use effective rows for daily receipts. Replaced amounts remain available for audit.
CREATE TEMP VIEW vp_effective AS
SELECT p.* FROM pg_temp.visit_payments p
WHERE p.amount_minor > 0 AND NOT EXISTS (
    SELECT FROM pg_temp.visit_payments r WHERE r.replaces_id = p.id
);

CREATE TEMP VIEW vp_summary AS
SELECT b.*,
    CASE WHEN total_minor = 0 THEN 'not_required'
         WHEN received_minor = total_minor THEN 'paid'
         WHEN received_minor > 0 THEN 'partially_paid'
         WHEN zero_verified THEN 'unpaid' ELSE 'unknown' END AS payment_status,
    CASE WHEN total_minor > 0 AND received_minor = 0 AND NOT zero_verified
         THEN NULL ELSE received_minor END AS paid_amount_minor,
    CASE WHEN received_minor = total_minor AND total_minor > 0 THEN
        (SELECT max(occurred_at) FROM pg_temp.vp_effective p
         WHERE p.organization_id = b.organization_id AND p.booking_id = b.booking_id)
    END AS paid_at
FROM pg_temp.vp_booking_fixture b;
