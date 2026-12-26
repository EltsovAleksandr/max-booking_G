BEGIN;
CREATE TEMP TABLE checks(label text PRIMARY KEY);
CREATE OR REPLACE FUNCTION pg_temp.ok(label text, passed boolean) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF passed IS NOT TRUE THEN RAISE EXCEPTION 'Failed: %',label; END IF;
    INSERT INTO pg_temp.checks VALUES(label);
END $$;
CREATE OR REPLACE FUNCTION pg_temp.denied(label text, code text, command text)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    BEGIN
        EXECUTE command;
        RAISE EXCEPTION 'Unexpected success: %',label;
    EXCEPTION WHEN others THEN
        IF SQLSTATE<>code THEN RAISE; END IF;
    END;
    PERFORM pg_temp.ok(label,true);
END $$;

INSERT INTO pg_temp.tmp_user_profiles(id,display_name) SELECT n,'Profile '||n FROM generate_series(1,20) n;
INSERT INTO pg_temp.tmp_platform_admins VALUES(1);
INSERT INTO pg_temp.tmp_organizations(id,name) VALUES(1,'Studio'),(2,'Second');
INSERT INTO pg_temp.tmp_organization_owners(organization_id,user_profile_id) VALUES(1,2),(2,3);
INSERT INTO pg_temp.tmp_client_visits(id,organization_id,client_profile_id,note,attended_at,disputed)
    SELECT n,1,6+n,'private',statement_timestamp()-interval '1 day',n=1 FROM generate_series(1,12) n;
INSERT INTO pg_temp.tmp_client_visits(id,organization_id,client_profile_id,note,attended_at)
    VALUES(13,2,7,'private',statement_timestamp()),(14,1,2,'self',statement_timestamp());
INSERT INTO pg_temp.visit_workers SELECT n,1,4 FROM generate_series(1,12) n;
INSERT INTO pg_temp.visit_workers VALUES(1,1,5),(13,2,4);
UPDATE pg_temp.tmp_client_visits SET imported=true WHERE id=9;
UPDATE pg_temp.tmp_client_visits SET attended_at=NULL WHERE id=10;
UPDATE pg_temp.tmp_client_visits SET attended_at=statement_timestamp()-interval '46 days' WHERE id=11;
SELECT pg_temp.denied('wrong customer','42501','SELECT pg_temp.write_review(8,1,4,0,4)');
SELECT pg_temp.denied('nonparticipant','23503','SELECT pg_temp.write_review(7,1,6,0,4)');
SELECT pg_temp.denied('import','42501','SELECT pg_temp.write_review(15,9,4,0,5)');
SELECT pg_temp.denied('absence','42501','SELECT pg_temp.write_review(16,10,4,0,5)');
SELECT pg_temp.denied('expired','22023','SELECT pg_temp.write_review(17,11,4,0,5)');
SELECT pg_temp.denied('self','42501','SELECT pg_temp.write_review(2,14,NULL,0,5)');
SELECT pg_temp.denied('low reason','23514','SELECT pg_temp.write_review(7,1,4,0,1)');
SELECT pg_temp.denied('scale','23514','SELECT pg_temp.write_review(7,1,4,0,6)');
SELECT pg_temp.denied('photos','23514','SELECT pg_temp.write_review(7,1,4,0,5,NULL,NULL,ARRAY[1,2,3,4,5,6])');

DO $$
DECLARE rid bigint; base_id bigint; n int; period_name text;
BEGIN
    PERFORM pg_temp.ok('one reminder',pg_temp.queue_invites()=10);
    PERFORM pg_temp.ok('retry',pg_temp.queue_invites()=0);
    rid:=pg_temp.write_review(7,1,4,0,5,NULL,'good',ARRAY[1,2,3,4,5]);
    PERFORM pg_temp.write_review(7,1,5,0,4);
    PERFORM pg_temp.write_review(7,1,NULL,0,3);
    PERFORM pg_temp.ok('dispute and multiple workers',(SELECT count(*)=3 FROM pg_temp.public_reviews));
    PERFORM pg_temp.appeal(2,rid,'incorrect');
    PERFORM pg_temp.ok('appeal',(SELECT count(*)=1 FROM pg_temp.review_appeals));
    PERFORM pg_temp.denied('unrelated appeal','42501',format('SELECT pg_temp.appeal(3,%s,''spam'')',rid));
    PERFORM pg_temp.ok('anonymous',(SELECT author IS NULL FROM pg_temp.public_reviews WHERE id=rid));
    PERFORM pg_temp.denied('duplicate','23505','SELECT pg_temp.write_review(7,1,NULL,0,5)');
    PERFORM pg_temp.write_review(7,1,4,1,5,NULL,'edited',ARRAY[1],false);
    PERFORM pg_temp.ok('edit history',(SELECT body='good' FROM pg_temp.review_edits WHERE review_id=rid)
        AND (SELECT author='Profile 7' FROM pg_temp.public_reviews WHERE id=rid));
    PERFORM pg_temp.denied('stale','40001','SELECT pg_temp.write_review(7,1,4,1,4)');
    PERFORM pg_temp.reply(2,rid,'organization',0,'First');
    PERFORM pg_temp.reply(2,rid,'organization',1,'Second');
    PERFORM pg_temp.reply(4,rid,'worker',0,'Thank you');
    PERFORM pg_temp.ok('reply history',(SELECT count(*)=3 FROM pg_temp.replies)
        AND (SELECT responses->>'organization'='Second' AND responses->>'worker'='Thank you'
             FROM pg_temp.public_reviews WHERE id=rid));
    PERFORM pg_temp.denied('foreign reply','42501',format(
        'SELECT pg_temp.reply(5,%s,''worker'',1,''text'')',rid));
    FOR n IN 2..4 LOOP PERFORM pg_temp.write_review(6+n,n,4,0,5); END LOOP;
    PERFORM pg_temp.ok('threshold',(SELECT votes=4 AND score IS NULL FROM pg_temp.rating(1,4)));
    PERFORM pg_temp.write_review(11,5,4,0,5);
    PERFORM pg_temp.ok('published',(SELECT score=5 FROM pg_temp.rating(1,4)));
    PERFORM pg_temp.denied('owner moderation','42501',format('SELECT pg_temp.moderate(2,%s,2,''hide'',7)',rid));
    PERFORM pg_temp.denied('ticket','22023',format('SELECT pg_temp.moderate(1,%s,2,''hide'',NULL)',rid));
    PERFORM pg_temp.moderate(1,rid,2,'hide_text',7);
    PERFORM pg_temp.ok('text only',(SELECT body IS NULL AND cardinality(photos)=1 FROM pg_temp.public_reviews WHERE id=rid));
    PERFORM pg_temp.moderate(1,rid,3,'hide_photos',7);
    PERFORM pg_temp.ok('keep stars',(SELECT photos IS NULL AND stars=5 FROM pg_temp.public_reviews WHERE id=rid));
    PERFORM pg_temp.moderate(1,rid,4,'hide',7);
    PERFORM pg_temp.ok('hide changes threshold',(SELECT score IS NULL AND votes=4 FROM pg_temp.rating(1,4))
        AND (SELECT votes=1 FROM pg_temp.rating(1,NULL)) AND NOT EXISTS(SELECT FROM pg_temp.public_reviews WHERE id=rid));
    PERFORM pg_temp.moderate(1,rid,5,'restore',7);
    PERFORM pg_temp.ok('restore',(SELECT score=5 FROM pg_temp.rating(1,4)));
    PERFORM pg_temp.ok('audit',(SELECT count(*)=6 AND count(ticket_id)=6 FROM pg_temp.activity_feed(1,NULL))
        AND NOT EXISTS(SELECT FROM pg_temp.activity_feed(2,1)));
    PERFORM pg_temp.denied('owner adjustment','42501','SELECT pg_temp.adjust_rating(2,1,4,false,0,4,7)');
    base_id:=pg_temp.adjust_rating(1,1,4,false,0,4,7);
    PERFORM pg_temp.denied('stale baseline','40001','SELECT pg_temp.adjust_rating(1,1,4,false,0,4,7)');
    PERFORM pg_temp.write_review(12,6,4,0,5);
    PERFORM pg_temp.ok('weighted',(SELECT adjusted AND score=4.17 AND votes=6 FROM pg_temp.rating(1,4)));
    PERFORM pg_temp.ok('raw unchanged',(SELECT avg(stars)=5 FROM pg_temp.reviews WHERE worker=4));
    PERFORM pg_temp.write_review(7,13,4,0,1,'quality');
    PERFORM pg_temp.ok('career',(SELECT votes=7 AND score=4.43 AND NOT adjusted FROM pg_temp.rating(NULL,4))
        AND (SELECT votes=1 AND score IS NULL FROM pg_temp.rating(2,4)));
    PERFORM pg_temp.adjust_rating(1,1,4,false,base_id,NULL,8);
    PERFORM pg_temp.ok('undo',(SELECT NOT adjusted AND score=5 FROM pg_temp.rating(1,4)));
    PERFORM pg_temp.write_review(13,7,4,0,2,'delay');
    PERFORM pg_temp.write_review(14,8,4,0,1,'delay');
    UPDATE pg_temp.reviews SET created_at=CASE WHEN visit<=5 THEN '2026-11-20 12:00+00'::timestamptz
        WHEN visit=6 THEN '2026-11-30 21:00+00'::timestamptz ELSE '2026-12-10 12:00+00'::timestamptz END;
    PERFORM pg_temp.ok('decline',(SELECT votes=3 AND prior_votes=5 AND mean_stars=2.67 AND prior_mean=5
        AND delta=-2.33 AND low_votes=2 AND reasons='{"delay":2}'::jsonb
        FROM pg_temp.calendar_report(2,1,'month','2026-12-10','Europe/Moscow') WHERE worker_id=4));
    FOREACH period_name IN ARRAY ARRAY['week','quarter','year'] LOOP
        PERFORM pg_temp.ok(period_name,(SELECT votes=CASE WHEN period_name='week' THEN 2 ELSE 8 END
            FROM pg_temp.calendar_report(1,1,period_name,'2026-12-10','Europe/Moscow') WHERE worker_id=4));
    END LOOP;
    PERFORM pg_temp.ok('exclusive end',(SELECT votes=1 AND prior_mean IS NULL FROM
        pg_temp.reputation_report(2,1,'2026-11-30 21:00+00','2026-12-10 12:00+00') WHERE worker_id=4));
    PERFORM pg_temp.denied('other org','42501',
        'SELECT * FROM pg_temp.calendar_report(3,1,''month'',''2026-12-01'',''UTC'')');
    UPDATE pg_temp.tmp_organization_owners SET user_profile_id=6 WHERE organization_id=1;
    UPDATE pg_temp.tmp_organizations SET is_active=false WHERE id=1;
    PERFORM pg_temp.ok('archive',(SELECT votes=0 FROM pg_temp.rating(1,4)));
    UPDATE pg_temp.tmp_organizations SET is_active=true WHERE id=1;
    PERFORM pg_temp.ok('new owner',(SELECT votes=8 FROM pg_temp.rating(1,4)));
    UPDATE pg_temp.reviews SET created_at=statement_timestamp()-interval '15 days' WHERE id=rid;
    PERFORM pg_temp.denied('edit expired','42501','SELECT pg_temp.write_review(7,1,4,6,4)');
    PERFORM pg_temp.moderate(1,rid,6,'hide',9);
    UPDATE pg_temp.reviews SET restore_until=statement_timestamp()-interval '1 day' WHERE id=rid;
    PERFORM pg_temp.denied('restore expired','22023',format('SELECT pg_temp.moderate(1,%s,7,''restore'',9)',rid));
    IF (SELECT count(*) FROM pg_temp.checks)<>45 THEN RAISE EXCEPTION 'Missing cases'; END IF;
    RAISE NOTICE 'PASS % rating checks',(SELECT count(*) FROM pg_temp.checks);
END $$;
ROLLBACK;
