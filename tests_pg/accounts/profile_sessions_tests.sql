BEGIN;
\ir profile_sessions.sql
DO $$
DECLARE
    a bigint;
    b bigint;
    mail bigint;
    phone bigint;
BEGIN
    INSERT INTO pg_temp.user_profiles(display_name) VALUES ('Demo') RETURNING id INTO a;
    INSERT INTO pg_temp.user_profiles(display_name) VALUES ('Demo') RETURNING id INTO b;
    INSERT INTO pg_temp.channel_links(user_profile_id,channel,external_user_id,verified_at)
        VALUES(a,'email','demo@example.invalid',now()) RETURNING id INTO mail;
    INSERT INTO pg_temp.channel_links(user_profile_id,channel,external_user_id,verified_at)
        VALUES(a,'phone','demo-number',now()) RETURNING id INTO phone;
    INSERT INTO pg_temp.channel_links(user_profile_id,channel,external_user_id,verified_at)
        VALUES (a,'max','101',now()),(a,'telegram','101',now()),(b,'max','202',now());
    BEGIN
        INSERT INTO pg_temp.channel_links(user_profile_id,channel,external_user_id,verified_at)
            VALUES (b,'telegram','101',now());
        RAISE EXCEPTION 'Identity linked twice';
    EXCEPTION WHEN unique_violation THEN NULL; END;
    BEGIN
        INSERT INTO pg_temp.channel_links(user_profile_id,channel,external_user_id,verified_at)
            VALUES (a,'max','303',now());
        RAISE EXCEPTION 'Second account for same channel';
    EXCEPTION WHEN unique_violation THEN NULL; END;
    BEGIN
        INSERT INTO pg_temp.profile_sessions(user_profile_id,link_id,token_digest,device_label,expires_at)
            VALUES (b,mail,sha256('wrong'::bytea),'Wrong',now()+interval '1 hour');
        RAISE EXCEPTION 'Cross-profile session';
    EXCEPTION WHEN foreign_key_violation THEN NULL; END;
    INSERT INTO pg_temp.profile_sessions(user_profile_id,link_id,token_digest,device_label,expires_at)
        VALUES (a,mail,sha256('a'::bytea),'PC',now()+interval '1 hour'),
               (a,phone,sha256('b'::bytea),'Mobile',now()+interval '1 hour'),
               (a,phone,sha256('c'::bytea),'Tablet',now()+interval '1 hour');
    UPDATE pg_temp.profile_sessions SET revoked_at=clock_timestamp() WHERE device_label='Tablet';
    INSERT INTO pg_temp.profile_sessions(user_profile_id,link_id,token_digest,device_label,issued_at,expires_at)
        VALUES (a,mail,sha256('old'::bytea),'Old',now()-interval '2 hours',now()-interval '1 hour');
    IF (SELECT count(*) FROM pg_temp.active_sessions)<>2 THEN RAISE EXCEPTION 'Expiry or revoke'; END IF;
    PERFORM pg_temp.unlink_channel(a,phone);
    IF (SELECT count(*) FROM pg_temp.active_sessions)<>1 OR
       NOT EXISTS (SELECT FROM pg_temp.active_sessions WHERE device_label='PC')
    THEN RAISE EXCEPTION 'Unlink'; END IF;
    BEGIN
        PERFORM pg_temp.unlink_channel(b,(SELECT id FROM pg_temp.channel_links WHERE user_profile_id=b));
        RAISE EXCEPTION 'Removed last sign-in method';
    EXCEPTION WHEN check_violation THEN NULL; END;
    UPDATE pg_temp.user_profiles SET disabled_at=now() WHERE id=a;
    IF EXISTS (SELECT FROM pg_temp.active_sessions) THEN RAISE EXCEPTION 'Disabled session'; END IF;
    BEGIN
        INSERT INTO pg_temp.profile_sessions(user_profile_id,link_id,token_digest,device_label,expires_at)
            VALUES (a,mail,sha256('disabled'::bytea),'Disabled',now()+interval '1 hour');
        RAISE EXCEPTION 'New session for disabled profile';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
    UPDATE pg_temp.user_profiles SET disabled_at=NULL WHERE id=a;
    IF EXISTS (SELECT FROM pg_temp.active_sessions) THEN RAISE EXCEPTION 'Session resurrected'; END IF;
    RAISE NOTICE 'Profile and session checks passed';
END $$;
ROLLBACK;
