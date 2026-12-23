\set ON_ERROR_STOP on
BEGIN;
SET LOCAL TIME ZONE 'UTC';
\ir payment_sandbox.sql
\ir visit_payments.sql

INSERT INTO pg_temp.vp_booking_fixture(organization_id, booking_id, total_minor, zero_verified)
VALUES (1,1,250000,false),(1,2,0,false),(1,3,200,true),(2,1,900,false),
       (1,4,9223372036854775807,false);

CREATE FUNCTION pg_temp.post_payment(k text, amount bigint, b bigint DEFAULT 1,
    org bigint DEFAULT 1, method text DEFAULT 'cash', dt timestamptz DEFAULT '2025-01-06 09:00Z',
    ccy text DEFAULT 'RUB', prev bigint DEFAULT NULL, why text DEFAULT NULL)
RETURNS void LANGUAGE sql AS $$
    INSERT INTO pg_temp.visit_payments
        (organization_id,booking_id,request_key,amount_minor,method,occurred_at,
         currency_code,recorded_by,replaces_id,reason)
    VALUES (org,b,k,amount,method,dt,ccy,42,prev,why);
$$;

CREATE FUNCTION pg_temp.verify(stage text, b bigint, expected text, amount bigint,
    dt timestamptz DEFAULT NULL) RETURNS void LANGUAGE plpgsql AS $$
DECLARE v record;
BEGIN
    SELECT * INTO STRICT v FROM pg_temp.vp_summary WHERE organization_id=1 AND booking_id=b;
    IF (v.payment_status,v.paid_amount_minor,v.paid_at) IS DISTINCT FROM (expected,amount,dt)
       OR v.received_minor <> (SELECT coalesce(sum(amount_minor),0) FROM pg_temp.vp_effective
                              WHERE organization_id=1 AND booking_id=b) THEN
        RAISE EXCEPTION 'Mismatch at %: %',stage,v;
    END IF;
    INSERT INTO pg_temp.tmp_payments(subtotal_amount_minor,total_amount_minor,paid_amount_minor,
                                    payment_status,paid_at,currency_code)
    VALUES(v.total_minor,v.total_minor,v.paid_amount_minor,v.payment_status,v.paid_at,v.currency_code);
END $$;

CREATE FUNCTION pg_temp.reject(stmt text, code text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    BEGIN
        EXECUTE stmt;
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE <> code THEN RAISE; END IF;
        RETURN;
    END;
    RAISE EXCEPTION 'Expected % for %',code,stmt;
END $$;

DO $$
DECLARE
    first_id bigint;
    corrected bigint;
BEGIN
    PERFORM pg_temp.verify('new',1,'unknown',NULL);
    PERFORM pg_temp.verify('free',2,'not_required',0);
    PERFORM pg_temp.verify('zero checked',3,'unpaid',0);
    -- Enter Tuesday before Monday. Recording order must not affect paid_at.
    PERFORM pg_temp.post_payment('tue',150000,method=>'sbp',dt=>'2025-01-07 10:00Z');
    SELECT id INTO STRICT first_id FROM pg_temp.visit_payments WHERE request_key='tue';
    PERFORM pg_temp.verify('first',1,'partially_paid',150000);
    PERFORM pg_temp.reject($q$SELECT pg_temp.post_payment('tue',150000)$q$,'23505');
    PERFORM pg_temp.post_payment('mon',100000);
    PERFORM pg_temp.verify('combined',1,'paid',250000,'2025-01-07 10:00Z');
    IF (SELECT array_agg(amount_minor ORDER BY occurred_at) FROM pg_temp.vp_effective)
        IS DISTINCT FROM ARRAY[100000,150000]::bigint[]
        OR EXISTS (SELECT FROM pg_temp.vp_effective WHERE recorded_at <= occurred_at) THEN
        RAISE EXCEPTION 'Receipt dates or recording times incorrect';
    END IF;
    UPDATE pg_temp.vp_booking_fixture SET bill_version=2 WHERE organization_id=1 AND booking_id=1;
    PERFORM pg_temp.verify('reissue',1,'paid',250000,'2025-01-07 10:00Z');
    PERFORM pg_temp.reject($q$UPDATE pg_temp.vp_booking_fixture SET total_minor=1
                             WHERE organization_id=1 AND booking_id=1$q$,'23514');
    PERFORM pg_temp.reject($q$SELECT pg_temp.post_payment('extra',1)$q$,'23514');
    PERFORM pg_temp.reject($q$SELECT pg_temp.post_payment('free',1,2)$q$,'23514');
    PERFORM pg_temp.reject($q$SELECT pg_temp.post_payment('zero',0,3)$q$,'23514');
    PERFORM pg_temp.reject($q$SELECT pg_temp.post_payment('neg',-1,3)$q$,'23514');
    PERFORM pg_temp.reject($q$SELECT pg_temp.post_payment('bad',1,3,method=>'bad')$q$,'23514');
    PERFORM pg_temp.reject($q$SELECT pg_temp.post_payment('ccy',1,3,ccy=>'USD')$q$,'23503');
    PERFORM pg_temp.reject($q$SELECT pg_temp.post_payment('future',1,3,dt=>'infinity')$q$,'23514');
    PERFORM pg_temp.reject($q$SELECT pg_temp.post_payment('nodate',1,3,dt=>NULL)$q$,'23502');
    PERFORM pg_temp.reject('TRUNCATE pg_temp.visit_payments','55000');
    PERFORM pg_temp.reject('DELETE FROM pg_temp.visit_payments','55000');
    PERFORM pg_temp.reject('UPDATE pg_temp.visit_payments SET amount_minor=0','55000');
    PERFORM pg_temp.reject(format($q$SELECT pg_temp.post_payment('cross',100,1,2,
                             prev=>%s,why=>'wrong tenant')$q$,first_id),'23503');
    PERFORM pg_temp.reject(format($q$SELECT pg_temp.post_payment('no_reason',100,
                             prev=>%s)$q$,first_id),'23514');
    PERFORM pg_temp.post_payment('fix',120000,prev=>first_id,why=>'input typo');
    SELECT id INTO STRICT corrected FROM pg_temp.visit_payments WHERE request_key='fix';
    PERFORM pg_temp.verify('corrected',1,'partially_paid',220000);
    PERFORM pg_temp.reject(format($q$SELECT pg_temp.post_payment('fork',10,
                             prev=>%s,why=>'fork')$q$,first_id),'23505');
    PERFORM pg_temp.post_payment('void',0,prev=>corrected,why=>'duplicate entry');
    PERFORM pg_temp.verify('void',1,'partially_paid',100000);
    PERFORM pg_temp.post_payment('tue',100,org=>2);
    PERFORM pg_temp.verify('tenant isolation',1,'partially_paid',100000);
    PERFORM pg_temp.post_payment('max',9223372036854775807,4);
    PERFORM pg_temp.reject($q$SELECT pg_temp.post_payment('overflow',1,4)$q$,'23514');
    PERFORM pg_temp.verify('max',4,'paid',9223372036854775807,'2025-01-06 09:00Z');
    IF (SELECT count(*) FROM pg_temp.visit_payments) <> 6 THEN RAISE EXCEPTION 'History mismatch'; END IF;
    RAISE NOTICE 'visit_payments OK';
END $$;
ROLLBACK;
