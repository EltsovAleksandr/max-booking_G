\set ON_ERROR_STOP on
BEGIN;
SET LOCAL TIME ZONE 'UTC';
\ir visit_payments.sql
\ir crm_payments.sql
INSERT INTO pg_temp.crm_members VALUES
 (1,1,true,true,true),(1,2,true,true,false),(1,3,false,true,true),(1,4,false,false,true),
 (2,4,true,true,true);
INSERT INTO pg_temp.vp_booking_fixture(organization_id,booking_id,total_minor,client_id,visited_on)
VALUES(1,1,10000,70,'2025-01-03'),(1,2,5000,71,'2025-01-04'),(2,1,10000,72,'2025-01-03');

INSERT INTO pg_temp.visit_payments
 (organization_id,booking_id,request_key,amount_minor,method,occurred_at,recorded_by,import_source,external_id)
VALUES (1,1,'p',10000,'cash','2025-01-03',3,NULL,NULL),
       (1,2,'imp',5000,'unknown',NULL,3,'csv:branch-a','101');

CREATE FUNCTION pg_temp.check_crm(pass boolean, label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF pass IS NOT TRUE THEN RAISE EXCEPTION 'Failed %',label; END IF;
END $$;

DO $$
DECLARE
    original bigint;
BEGIN
    SELECT id INTO STRICT original FROM pg_temp.visit_payments WHERE request_key='imp';
    PERFORM pg_temp.check_crm((SELECT sum(signed_minor)=15000 AND
       sum(signed_minor) FILTER (WHERE occurred_at IS NULL)=5000 FROM pg_temp.crm_movements),'undated bucket');
    BEGIN
        INSERT INTO pg_temp.visit_payments
         (organization_id,booking_id,request_key,amount_minor,method,recorded_by)
        VALUES(2,1,'bad',100,'cash',4);
        RAISE EXCEPTION 'Undated local payment accepted';
    EXCEPTION WHEN check_violation THEN NULL; END;
    BEGIN
        INSERT INTO pg_temp.visit_payments
         (organization_id,booking_id,request_key,amount_minor,method,recorded_by,import_source,external_id)
        VALUES(1,2,'retry',5000,'unknown',3,'csv:branch-a','101');
        RAISE EXCEPTION 'Reimport accepted';
    EXCEPTION WHEN unique_violation THEN NULL; END;
    BEGIN
        INSERT INTO pg_temp.visit_payments
         (organization_id,booking_id,request_key,amount_minor,method,occurred_at,recorded_by,replaces_id,reason)
        VALUES(1,2,'bad',5000,'unknown','2025-01-05',4,original,'private');
        RAISE EXCEPTION 'Foreign owner allowed';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;

    INSERT INTO pg_temp.visit_payments
     (organization_id,booking_id,request_key,amount_minor,method,occurred_at,recorded_by,replaces_id,reason)
    VALUES(1,2,'date',5000,'unknown','2025-01-05',3,original,'private');
    PERFORM pg_temp.check_crm((SELECT count(*)=1 AND min(owner_id)=1 FROM pg_temp.crm_owner_events),'notification');
    PERFORM pg_temp.check_crm((SELECT count(*)=2 AND bool_and(to_jsonb(h)::text NOT LIKE '%private%')
        FROM pg_temp.crm_history(71) h WHERE visit=2),'client history');
    PERFORM pg_temp.check_crm((SELECT count(*)=2 FROM pg_temp.crm_history(71)),'own visits only');
    PERFORM pg_temp.check_crm(NOT EXISTS(SELECT FROM pg_temp.crm_history(72)),'other client');
    PERFORM pg_temp.check_crm((SELECT count(occurred_at)=2 AND sum(signed_minor)=15000
        FROM pg_temp.crm_movements),'date without duplicated revenue');

    BEGIN
        INSERT INTO pg_temp.visit_payments
         (organization_id,booking_id,request_key,amount_minor,method,occurred_at,recorded_by,replaces_id,reason)
        SELECT 1,1,'empty',7000,'cash','2025-01-03',1,id,chr(9) FROM pg_temp.visit_payments WHERE request_key='p';
        RAISE EXCEPTION 'Blank reason';
    EXCEPTION WHEN check_violation THEN NULL; END;
    INSERT INTO pg_temp.visit_payments
      (organization_id,booking_id,request_key,amount_minor,method,occurred_at,recorded_by,replaces_id,reason)
    SELECT 1,1,'owner',10000,'card','2025-01-03',1,id,'method typo' FROM pg_temp.visit_payments WHERE request_key='p';
    PERFORM pg_temp.check_crm((SELECT count(*)=1 FROM pg_temp.crm_owner_events),'no self alert');
    PERFORM pg_temp.crm_reduce(1,1,1,7000);
    PERFORM pg_temp.check_crm((SELECT refund_due=3000 AND received_minor=10000 AND settlement='refund_due'
      FROM pg_temp.crm_balance WHERE organization_id=1 AND booking_id=1),'refund payable');
    BEGIN
        PERFORM pg_temp.crm_reduce(1,1,1,5000);
        RAISE EXCEPTION 'Overlapping reduction';
    EXCEPTION WHEN check_violation THEN NULL; END;
    INSERT INTO pg_temp.crm_refunds VALUES(1,1,'r1',1,7000,1000,'RUB','2025-01-06',DEFAULT,1,'price');
    PERFORM pg_temp.check_crm((SELECT refund_due=2000 AND outstanding IS NULL
      FROM pg_temp.crm_balance WHERE organization_id=1 AND booking_id=1),'split refund');
    BEGIN
        INSERT INTO pg_temp.crm_refunds VALUES(1,1,'r1',1,7000,1000,'RUB','2025-01-06',DEFAULT,1,'price');
        RAISE EXCEPTION 'Duplicate';
    EXCEPTION WHEN unique_violation THEN NULL; END;
    BEGIN
        INSERT INTO pg_temp.crm_refunds VALUES(1,1,'bad',1,7000,2001,'RUB','2025-01-06',DEFAULT,1,'price');
        RAISE EXCEPTION 'Excess refund';
    EXCEPTION WHEN check_violation THEN NULL; END;
    INSERT INTO pg_temp.crm_refunds VALUES(1,1,'r2',1,7000,2000,'RUB','2025-01-07',DEFAULT,1,'price');
    PERFORM pg_temp.check_crm((SELECT bill_version=2 AND refund_due=0 AND total_minor=7000
        AND received_minor=7000 AND settlement='paid' FROM pg_temp.crm_balance
        WHERE organization_id=1 AND booking_id=1),'reconciled');
    PERFORM pg_temp.check_crm((SELECT sum(signed_minor)=7000 FROM pg_temp.crm_movements
        WHERE booking_id=1),'net');
    PERFORM pg_temp.crm_reduce(1,1,2,0);
    INSERT INTO pg_temp.crm_refunds VALUES(1,1,'r3',2,0,7000,'RUB','2025-01-08',DEFAULT,1,'price');
    PERFORM pg_temp.check_crm((SELECT settlement='not_required' AND received_minor=0 AND refund_due=0
        FROM pg_temp.crm_balance WHERE organization_id=1 AND booking_id=1),'full refund');
    RAISE NOTICE 'CRM checks passed';
END $$;
ROLLBACK;
