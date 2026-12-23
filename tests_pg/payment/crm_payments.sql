-- Extension for the isolated visit_payments.sql model. Actor IDs come from
-- a trusted test harness. No application roles or banking APIs are involved.
CREATE TEMP TABLE crm_members (
    org bigint, actor bigint, is_owner boolean NOT NULL,
    can_correct boolean NOT NULL DEFAULT false,
    notify boolean NOT NULL DEFAULT true,
    PRIMARY KEY (org,actor)
);
ALTER TABLE pg_temp.vp_booking_fixture
    ADD COLUMN client_id bigint,
    ADD COLUMN visited_on date,
    ADD COLUMN refund_target bigint,
    ADD COLUMN refund_due bigint GENERATED ALWAYS AS
        (coalesce(received_minor - refund_target, 0)) STORED,
    ADD CHECK (refund_target IS NULL OR refund_target BETWEEN 0 AND received_minor - 1);

-- Only imported historical receipts may lack a payment date.
ALTER TABLE pg_temp.visit_payments
    ADD COLUMN import_source text CHECK (btrim(import_source) <> ''),
    ADD COLUMN external_id text CHECK (btrim(external_id) <> ''),
    ALTER COLUMN occurred_at DROP NOT NULL,
    ADD CHECK ((import_source IS NULL) = (external_id IS NULL)),
    ADD CHECK (occurred_at IS NOT NULL OR import_source IS NOT NULL),
    ADD CHECK (replaces_id IS NULL OR import_source IS NULL),
    ADD UNIQUE (organization_id, import_source, external_id);

CREATE TEMP TABLE crm_owner_events (
    payment_id bigint REFERENCES pg_temp.visit_payments,
    owner_id bigint,
    PRIMARY KEY (payment_id,owner_id)
);

CREATE FUNCTION pg_temp.crm_check_payment() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    owner_action boolean;
    visit_date date;
    target bigint;
BEGIN
    SELECT visited_on, refund_target INTO visit_date, target
      FROM pg_temp.vp_booking_fixture
      WHERE organization_id=NEW.organization_id AND booking_id=NEW.booking_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Missing visit' USING ERRCODE='23503'; END IF;
    IF target IS NOT NULL THEN
        RAISE EXCEPTION 'Refund outstanding' USING ERRCODE='55000';
    END IF;
    IF NEW.import_source IS NOT NULL AND visit_date IS NULL THEN
        RAISE EXCEPTION 'Import requires visit date' USING ERRCODE='23514';
    END IF;
    IF NEW.replaces_id IS NOT NULL THEN
        IF NEW.reason !~ '[^[:space:]]' THEN
            RAISE EXCEPTION 'Missing reason' USING ERRCODE='23514';
        END IF;
        SELECT is_owner INTO owner_action FROM pg_temp.crm_members
        WHERE org=NEW.organization_id AND actor=NEW.recorded_by AND (is_owner OR can_correct)
        FOR SHARE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Correction denied' USING ERRCODE='42501'; END IF;
        IF NOT owner_action THEN
            INSERT INTO pg_temp.crm_owner_events
            SELECT NEW.id,actor FROM pg_temp.crm_members
            WHERE org=NEW.organization_id AND is_owner AND notify;
        END IF;
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER crm_check AFTER INSERT ON pg_temp.visit_payments
FOR EACH ROW EXECUTE FUNCTION pg_temp.crm_check_payment();

-- An approved reduction below net receipts creates a liability. Only the
-- last actual refund activates the lower total. Persist each cash movement.
CREATE TEMP TABLE crm_refunds (
    organization_id bigint, booking_id bigint NOT NULL, request_key text CHECK (btrim(request_key)<>''),
    bill_version integer NOT NULL, target_minor bigint NOT NULL CHECK (target_minor>=0),
    amount_minor bigint NOT NULL CHECK (amount_minor>0), currency_code text NOT NULL,
    occurred_at timestamptz NOT NULL CHECK (isfinite(occurred_at) AND occurred_at<=recorded_at),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by bigint NOT NULL CHECK (recorded_by>0),
    reason text NOT NULL CHECK (btrim(reason)<>''),
    PRIMARY KEY (organization_id,request_key),
    FOREIGN KEY (organization_id,booking_id,currency_code)
        REFERENCES pg_temp.vp_booking_fixture(organization_id,booking_id,currency_code)
);
CREATE TRIGGER crm_refund_stamp BEFORE INSERT OR UPDATE OR DELETE ON pg_temp.crm_refunds
FOR EACH ROW EXECUTE FUNCTION pg_temp.vp_stamp();
CREATE TRIGGER crm_no_truncate BEFORE TRUNCATE ON pg_temp.crm_refunds
FOR EACH STATEMENT EXECUTE FUNCTION pg_temp.vp_stamp();

CREATE FUNCTION pg_temp.crm_apply_refund() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE pg_temp.vp_booking_fixture
       SET received_minor=received_minor-NEW.amount_minor,
           total_minor=CASE WHEN refund_due=NEW.amount_minor THEN refund_target ELSE total_minor END,
           bill_version=bill_version+(refund_due=NEW.amount_minor)::int,
           refund_target=CASE WHEN refund_due=NEW.amount_minor THEN NULL ELSE refund_target END
     WHERE organization_id=NEW.organization_id AND booking_id=NEW.booking_id
       AND currency_code=NEW.currency_code AND bill_version=NEW.bill_version
       AND refund_target=NEW.target_minor AND refund_due>=NEW.amount_minor;
    IF NOT FOUND THEN RAISE EXCEPTION 'Invalid refund' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER crm_refund_balance AFTER INSERT ON pg_temp.crm_refunds
FOR EACH ROW EXECUTE FUNCTION pg_temp.crm_apply_refund();

-- Feed for accounting. Group by organization and currency before summing.
CREATE TEMP VIEW crm_movements AS
SELECT organization_id,booking_id,currency_code,occurred_at,amount_minor AS signed_minor
FROM pg_temp.vp_effective
UNION ALL
SELECT organization_id,booking_id,currency_code,occurred_at,-amount_minor FROM pg_temp.crm_refunds;

CREATE TEMP VIEW crm_balance AS
SELECT b.organization_id,b.booking_id,b.bill_version,b.currency_code,b.total_minor,
       b.received_minor,f.refund_due,f.visited_on,
       CASE WHEN refund_due>0 THEN 'refund_due' ELSE payment_status END AS settlement,
       CASE WHEN refund_due>0 OR payment_status='unknown' THEN NULL ELSE b.total_minor-b.received_minor END AS outstanding,
       CASE WHEN payment_status='paid' AND NOT EXISTS (
           SELECT FROM pg_temp.vp_effective p WHERE p.organization_id=b.organization_id
             AND p.booking_id=b.booking_id AND p.occurred_at IS NULL)
            THEN paid_at END AS known_paid_at
FROM pg_temp.vp_summary b JOIN pg_temp.vp_booking_fixture f USING(organization_id,booking_id);

-- Never send reason, staff IDs, external IDs or internal notes to a client.
CREATE FUNCTION pg_temp.crm_history(profile bigint)
RETURNS TABLE(org bigint, visit bigint, kind text, amount bigint, currency text,
              happened timestamptz, entered timestamptz, entry_id bigint, replaces bigint)
LANGUAGE sql STABLE AS $$
    SELECT p.organization_id,p.booking_id,
           CASE WHEN p.replaces_id IS NULL THEN 'payment' ELSE 'correction' END,
           p.amount_minor,p.currency_code,p.occurred_at,p.recorded_at,p.id,p.replaces_id
      FROM pg_temp.visit_payments p JOIN pg_temp.vp_booking_fixture b USING(organization_id,booking_id)
     WHERE b.client_id=profile
    UNION ALL
    SELECT r.organization_id,r.booking_id,'refund',r.amount_minor,r.currency_code,
           r.occurred_at,r.recorded_at,NULL::bigint,NULL::bigint
      FROM pg_temp.crm_refunds r JOIN pg_temp.vp_booking_fixture b USING(organization_id,booking_id)
     WHERE b.client_id=profile
$$;

-- Fixture for an already agreed price change. Only trusted application code
-- should supply the approved revision. No disbursement occurs at this step.
CREATE FUNCTION pg_temp.crm_reduce(org bigint, visit bigint, revision int, target bigint)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    UPDATE pg_temp.vp_booking_fixture SET refund_target=target
    WHERE organization_id=org AND booking_id=visit AND bill_version=revision
      AND refund_target IS NULL AND target>=0 AND target<received_minor;
    IF NOT FOUND THEN RAISE EXCEPTION 'Invalid reduction' USING ERRCODE='23514'; END IF;
END $$;
