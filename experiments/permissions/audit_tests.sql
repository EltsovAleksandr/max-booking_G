BEGIN;
CREATE TEMP TABLE activity_checks (label text PRIMARY KEY);
CREATE OR REPLACE FUNCTION pg_temp.verify_activity(label text, result boolean)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF result IS NOT TRUE THEN RAISE EXCEPTION 'Failed: %',label; END IF;
    INSERT INTO pg_temp.activity_checks VALUES(label);
END $$;

DO $$
DECLARE
    org bigint; other_org bigint; boss bigint; deputy bigint; worker bigint; admin_id bigint;
    role_key bigint; position_id bigint; previous_count bigint; stmt text;
BEGIN
    INSERT INTO pg_temp.tmp_user_profiles(display_name) VALUES('Boss') RETURNING id INTO boss;
    INSERT INTO pg_temp.tmp_user_profiles(display_name) VALUES('Deputy') RETURNING id INTO deputy;
    INSERT INTO pg_temp.tmp_user_profiles(display_name) VALUES('Private worker') RETURNING id INTO worker;
    INSERT INTO pg_temp.tmp_user_profiles(display_name) VALUES('Platform') RETURNING id INTO admin_id;
    INSERT INTO pg_temp.tmp_platform_admins VALUES(admin_id);
    INSERT INTO pg_temp.tmp_organizations(name) VALUES('One') RETURNING id INTO org;
    INSERT INTO pg_temp.tmp_organizations(name) VALUES('Two') RETURNING id INTO other_org;
    INSERT INTO pg_temp.tmp_organization_owners(organization_id,user_profile_id)
        VALUES(org,boss),(org,deputy),(other_org,deputy);
    role_key:=pg_temp.org_role_create(boss,org,0,'Staff','own',true,true,true,true,false,30::smallint);
    PERFORM pg_temp.org_role_create(deputy,other_org,0,'Other','none',false,false,false,false,false,0::smallint);
    PERFORM pg_temp.org_member_add(boss,org,1,worker);
    PERFORM pg_temp.org_member_assign(boss,org,2,worker,role_key,20::smallint);
    PERFORM pg_temp.org_role_rename(deputy,org,3,role_key,'Senior');
    PERFORM pg_temp.verify_activity('rename snapshot',(SELECT before_state->>'name'='Staff'
        AND after_state->>'name'='Senior' AND actor_id=deputy AND object_id=role_key
        FROM pg_temp.activity_feed(boss,org) WHERE action='role.renamed'));
    PERFORM pg_temp.verify_activity('assignment preserved',(SELECT role_id=role_key
        FROM pg_temp.tmp_org_assignments WHERE organization_id=org));
    BEGIN
        PERFORM pg_temp.org_role_rename(boss,org,4,role_key,' Основной   владелец ');
        RAISE EXCEPTION 'reserved';
    EXCEPTION WHEN check_violation THEN NULL; END;
    PERFORM pg_temp.verify_activity('reserved rollback',(SELECT revision=4 FROM pg_temp.tmp_organizations WHERE id=org));
    PERFORM pg_temp.org_role_update(boss,org,4,role_key,'org',false,false,false,true,false,10::smallint);
    PERFORM pg_temp.verify_activity('role change',(SELECT before_state->>'scope'='own'
        AND after_state->>'scope'='org' AND after_state->'permissions'='["payments.correct"]'::jsonb
        FROM pg_temp.activity_feed(boss,org) WHERE action='role.updated'));
    PERFORM pg_temp.verify_activity('automatic reduction',(SELECT before_state->>'cap'='20'
        AND after_state->>'cap'='10' AND actor_id=boss AND revision=5
        FROM pg_temp.activity_feed(boss,org) WHERE action='member.limit_set'));
    PERFORM pg_temp.org_member_disable(boss,org,5,worker);
    PERFORM pg_temp.verify_activity('disable snapshot',(SELECT before_state->>'cap'='10'
        AND (before_state->>'role')::bigint=role_key AND after_state->>'active'='false'
        FROM pg_temp.activity_feed(boss,org) WHERE action='member.disabled'));
    BEGIN
        PERFORM pg_temp.org_member_assign(boss,org,6,worker,role_key);
        RAISE EXCEPTION 'silent reactivation';
    EXCEPTION WHEN check_violation THEN NULL; END;
    PERFORM pg_temp.verify_activity('still removed',NOT pg_temp.org_can(worker,org,worker,'payments.correct'));
    PERFORM pg_temp.org_member_assign(deputy,org,6,worker,role_key,5::smallint,true);
    PERFORM pg_temp.verify_activity('confirmed return',(SELECT before_state->>'active'='false'
        AND after_state->>'cap'='5' FROM pg_temp.activity_feed(boss,org) WHERE action='member.reassigned'));
    SELECT count(*) INTO previous_count FROM pg_temp.activity_feed(boss,org);
    BEGIN
        PERFORM pg_temp.org_member_set_limit(boss,org,7,worker,7::smallint);
        RAISE EXCEPTION 'cancel transaction' USING ERRCODE='P2801';
    EXCEPTION WHEN SQLSTATE 'P2801' THEN NULL; END;
    PERFORM pg_temp.verify_activity('rollback',(SELECT count(*)=previous_count FROM pg_temp.activity_feed(boss,org))
        AND (SELECT personal_discount_limit=5 FROM pg_temp.tmp_org_assignments WHERE organization_id=org));
    INSERT INTO pg_temp.tmp_activity_examples VALUES
        (org,'booking',1,600,0),(org,'payment',1,12000,0),(org,'review',1,1,0),
        (org,'rating',1,400,0),(org,'rating_override',1,410,0);
    PERFORM pg_temp.example_change(boss,org,'booking',1,0,660);
    PERFORM pg_temp.example_change(worker,org,'payment',1,0,11000);
    PERFORM pg_temp.verify_activity('employee action',(SELECT actor_kind='employee'
        AND before_state->>'value'='12000' AND after_state->>'value'='11000'
        FROM pg_temp.activity_feed(boss,org,NULL,50,worker,'payment.corrected')));
    BEGIN
        PERFORM pg_temp.example_change(boss,org,'review',1,0,0,5);
        RAISE EXCEPTION 'owner moderated';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
    BEGIN
        PERFORM pg_temp.example_change(admin_id,org,'review',1,0,0);
        RAISE EXCEPTION 'missing ticket';
    EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
    PERFORM pg_temp.verify_activity('denials atomic',(SELECT revision=0 AND value=1
        FROM pg_temp.tmp_activity_examples WHERE kind='review'));
    PERFORM pg_temp.example_change(admin_id,org,'review',1,0,0,44);
    PERFORM pg_temp.example_change(admin_id,org,'rating',1,0,420,44);
    PERFORM pg_temp.example_change(admin_id,org,'rating_override',1,0,430,45);
    PERFORM pg_temp.example_change(admin_id,org,'review',1,1,1,46);
    PERFORM pg_temp.verify_activity('platform events',(SELECT count(DISTINCT action)=4 AND count(ticket_id)=4
        FROM pg_temp.activity_feed(admin_id,NULL) WHERE actor_kind='platform'));
    PERFORM pg_temp.verify_activity('owner isolation',NOT EXISTS(SELECT FROM pg_temp.activity_feed(boss,org)
        WHERE actor_kind='platform' OR organization_id<>org));
    PERFORM pg_temp.verify_activity('two organizations',(SELECT count(DISTINCT organization_id)=2
        FROM pg_temp.activity_feed(admin_id,NULL)));
    PERFORM pg_temp.verify_activity('no profile names',NOT EXISTS(SELECT FROM pg_temp.tmp_activity e
        WHERE e::text LIKE '%Private worker%'));
    SELECT id INTO position_id FROM pg_temp.activity_feed(boss,org,NULL,1);
    PERFORM pg_temp.verify_activity('cursor',(SELECT count(*)=previous_count+1 AND max(id)<position_id
        FROM pg_temp.activity_feed(boss,org,position_id)));
    UPDATE pg_temp.tmp_user_profiles SET disabled_at=now() WHERE id=admin_id;
    FOREACH stmt IN ARRAY ARRAY[
        format('SELECT * FROM pg_temp.activity_feed(%s,NULL)',boss),
        format('SELECT * FROM pg_temp.activity_feed(%s,%s)',boss,other_org),
        format('SELECT * FROM pg_temp.activity_feed(%s,%s)',worker,org),
        format('SELECT * FROM pg_temp.activity_feed(%s,NULL)',admin_id),
        'UPDATE pg_temp.tmp_activity SET action=action',
        'DELETE FROM pg_temp.tmp_activity',
        'TRUNCATE pg_temp.tmp_activity'
    ] LOOP
        BEGIN
            EXECUTE stmt;
            RAISE EXCEPTION 'Unexpected success: %',stmt;
        EXCEPTION WHEN insufficient_privilege THEN
            PERFORM pg_temp.verify_activity(stmt,true);
        END;
    END LOOP;
    IF (SELECT count(*) FROM pg_temp.activity_checks)<>23 THEN RAISE EXCEPTION 'Missing checks'; END IF;
    RAISE NOTICE 'PASS 23 activity checks';
END $$;
ROLLBACK;
