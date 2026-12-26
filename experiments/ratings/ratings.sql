-- Load after permissions/{schema,audit,operations}. New session per run.
CREATE TEMP TABLE rating_policy (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    submit_days int NOT NULL DEFAULT 45 CHECK(submit_days>0),
    edit_days int NOT NULL DEFAULT 14 CHECK(edit_days>0),
    restore_days int NOT NULL DEFAULT 365 CHECK(restore_days>0)
);
INSERT INTO pg_temp.rating_policy DEFAULT VALUES;

-- Attendance is independent of acceptance of the final price.
ALTER TABLE pg_temp.tmp_client_visits
    ADD COLUMN attended_at timestamptz,
    ADD COLUMN imported boolean NOT NULL DEFAULT false,
    ADD COLUMN disputed boolean NOT NULL DEFAULT false,
    ADD UNIQUE(id,organization_id);

-- Snapshot of actual performers, independent of subsequent employment.
CREATE TEMP TABLE visit_workers (
    visit bigint NOT NULL, org bigint NOT NULL, worker bigint NOT NULL REFERENCES pg_temp.tmp_user_profiles,
    PRIMARY KEY (visit,org,worker),
    FOREIGN KEY (visit,org) REFERENCES pg_temp.tmp_client_visits(id,organization_id)
);

CREATE TEMP SEQUENCE score_order;
CREATE TEMP TABLE reviews (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    visit bigint NOT NULL, org bigint NOT NULL, worker bigint,
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    version bigint NOT NULL DEFAULT 1,
    stars int NOT NULL CHECK(stars BETWEEN 1 AND 5),
    score_seq bigint NOT NULL DEFAULT nextval('pg_temp.score_order'),
    reason text CHECK(reason IN ('quality','delay','price','courtesy','other')),
    body text CHECK(length(body)<=3000),
    photos bigint[] NOT NULL CHECK(cardinality(photos)<=5 AND
        coalesce(array_ndims(photos),1)=1 AND array_position(photos,NULL) IS NULL AND 0<ALL(photos)),
    anonymous boolean NOT NULL,
    hidden_at timestamptz,
    restore_until timestamptz,
    redact_text boolean NOT NULL DEFAULT false,
    redact_photos boolean NOT NULL DEFAULT false,
    CHECK(stars>2 OR reason IS NOT NULL),
    CHECK((hidden_at IS NULL)=(restore_until IS NULL)),
    UNIQUE NULLS NOT DISTINCT (visit,worker),
    FOREIGN KEY (visit,org) REFERENCES pg_temp.tmp_client_visits(id,organization_id),
    FOREIGN KEY (visit,org,worker) REFERENCES pg_temp.visit_workers
);
CREATE INDEX reviews_period ON pg_temp.reviews(org,created_at) WHERE hidden_at IS NULL;
CREATE INDEX reviews_person ON pg_temp.reviews(worker,org) WHERE hidden_at IS NULL;

CREATE TEMP TABLE review_edits (
    review_id bigint REFERENCES pg_temp.reviews, version bigint,
    edited_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    stars int NOT NULL, reason text, body text, photos bigint[], anonymous boolean NOT NULL,
    PRIMARY KEY(review_id,version)
);
CREATE TEMP TABLE replies (
    review_id bigint REFERENCES pg_temp.reviews,
    speaker text CHECK(speaker IN ('organization','worker')),
    version bigint, actor bigint NOT NULL REFERENCES pg_temp.tmp_user_profiles,
    posted_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    body text NOT NULL CHECK(length(btrim(body)) BETWEEN 1 AND 3000),
    PRIMARY KEY(review_id,speaker,version)
);
CREATE TEMP TABLE rating_baselines (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    org bigint REFERENCES pg_temp.tmp_organizations,
    worker bigint REFERENCES pg_temp.tmp_user_profiles,
    cutoff bigint NOT NULL DEFAULT nextval('pg_temp.score_order'),
    base numeric CHECK(base BETWEEN 1 AND 5 AND base=round(base,2)),
    CHECK(org IS NOT NULL OR worker IS NOT NULL)
);
CREATE TRIGGER edits_append BEFORE UPDATE OR DELETE OR TRUNCATE ON pg_temp.review_edits
FOR EACH STATEMENT EXECUTE FUNCTION pg_temp.reject_history_edit();
CREATE TRIGGER replies_append BEFORE UPDATE OR DELETE OR TRUNCATE ON pg_temp.replies
FOR EACH STATEMENT EXECUTE FUNCTION pg_temp.reject_history_edit();
CREATE TRIGGER baseline_append BEFORE UPDATE OR DELETE OR TRUNCATE ON pg_temp.rating_baselines
FOR EACH STATEMENT EXECUTE FUNCTION pg_temp.reject_history_edit();

CREATE FUNCTION pg_temp.active_actor(actor bigint) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    PERFORM FROM pg_temp.tmp_user_profiles WHERE id=actor AND disabled_at IS NULL FOR SHARE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE FUNCTION pg_temp.require_moderator(actor bigint,ticket bigint) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_temp.active_actor(actor);
    PERFORM FROM pg_temp.tmp_platform_admins WHERE profile_id=actor FOR SHARE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    IF ticket IS NULL OR ticket<=0 THEN RAISE invalid_parameter_value; END IF;
END $$;

-- Organization first, then stable professional identity across organizations.
CREATE FUNCTION pg_temp.lock_rating(company bigint,person bigint) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    PERFORM FROM pg_temp.tmp_organizations WHERE id=company AND is_active FOR UPDATE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    IF person IS NOT NULL THEN
        PERFORM FROM pg_temp.tmp_user_profiles WHERE id=person FOR NO KEY UPDATE;
        IF NOT FOUND THEN RAISE no_data_found; END IF;
    END IF;
END $$;

CREATE FUNCTION pg_temp.write_review(actor bigint, appointment bigint, person bigint,
    expected bigint, score int, why text DEFAULT NULL, content text DEFAULT NULL,
    files bigint[] DEFAULT '{}', anonymous_name boolean DEFAULT true)
RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE v record; r record; policy record; rid bigint;
BEGIN
    SELECT * INTO v FROM pg_temp.tmp_client_visits WHERE id=appointment FOR SHARE;
    IF NOT FOUND OR actor IS DISTINCT FROM v.client_profile_id OR v.imported
       OR v.attended_at IS NULL OR v.attended_at>statement_timestamp() OR actor=person THEN
        RAISE insufficient_privilege;
    END IF;
    PERFORM pg_temp.lock_rating(v.organization_id,person);
    PERFORM pg_temp.active_actor(actor);
    IF EXISTS (SELECT FROM pg_temp.tmp_organization_owners
        WHERE organization_id=v.organization_id AND user_profile_id=actor)
       OR EXISTS (SELECT FROM pg_temp.tmp_org_memberships WHERE organization_id=v.organization_id
                  AND user_profile_id=actor AND status='active')
       OR EXISTS (SELECT FROM pg_temp.visit_workers WHERE visit=appointment AND worker=actor)
    THEN RAISE insufficient_privilege; END IF;
    SELECT * INTO STRICT policy FROM pg_temp.rating_policy;
    IF expected=0 THEN
        IF statement_timestamp()>v.attended_at+policy.submit_days*interval '24 hours' THEN
            RAISE EXCEPTION 'Review window closed' USING ERRCODE='22023';
        END IF;
        INSERT INTO pg_temp.reviews(visit,org,worker,stars,reason,body,photos,anonymous)
          VALUES(appointment,v.organization_id,person,score,why,content,files,anonymous_name)
          RETURNING id INTO rid;
    ELSE
        SELECT * INTO r FROM pg_temp.reviews WHERE visit=appointment
            AND worker IS NOT DISTINCT FROM person FOR UPDATE;
        IF NOT FOUND OR r.version IS DISTINCT FROM expected THEN RAISE serialization_failure; END IF;
        IF r.hidden_at IS NOT NULL OR statement_timestamp()>r.created_at+policy.edit_days*interval '24 hours'
            THEN RAISE insufficient_privilege; END IF;
        INSERT INTO pg_temp.review_edits(review_id,version,stars,reason,body,photos,anonymous)
            VALUES(r.id,r.version,r.stars,r.reason,r.body,r.photos,r.anonymous);
        UPDATE pg_temp.reviews SET stars=score,reason=why,body=content,photos=files,
            anonymous=anonymous_name,version=version+1,
            score_seq=CASE WHEN stars=score THEN score_seq ELSE nextval('pg_temp.score_order') END
            WHERE id=r.id RETURNING id INTO rid;
    END IF;
    RETURN rid;
END $$;

CREATE FUNCTION pg_temp.reply(actor bigint,rid bigint,as_role text,expected bigint,content text)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE r record; current_rev bigint;
BEGIN
    PERFORM pg_temp.active_actor(actor);
    SELECT x.* INTO r FROM pg_temp.reviews x JOIN pg_temp.tmp_organizations o ON o.id=x.org
        WHERE x.id=rid AND o.is_active AND x.hidden_at IS NULL FOR UPDATE OF x;
    IF NOT FOUND OR NOT (coalesce(as_role='worker' AND r.worker=actor,false)
        OR coalesce(as_role='organization' AND EXISTS (SELECT FROM pg_temp.tmp_organization_owners
            WHERE organization_id=r.org AND user_profile_id=actor),false))
        THEN RAISE insufficient_privilege; END IF;
    SELECT coalesce(max(version),0) INTO current_rev FROM pg_temp.replies WHERE review_id=rid AND speaker=as_role;
    IF current_rev IS DISTINCT FROM expected THEN RAISE serialization_failure; END IF;
    INSERT INTO pg_temp.replies(review_id,speaker,version,actor,body) VALUES(rid,as_role,current_rev+1,actor,content);
END $$;

CREATE VIEW pg_temp.public_reviews AS
    SELECT r.id,r.org,r.worker,r.stars,r.created_at,
           CASE WHEN NOT r.anonymous THEN u.display_name END AS author,
           CASE WHEN NOT r.redact_text THEN r.body END AS body,
           CASE WHEN NOT r.redact_photos THEN r.photos END AS photos,
           (SELECT jsonb_object_agg(speaker,body) FROM (
              SELECT DISTINCT ON (speaker) speaker,body FROM pg_temp.replies
               WHERE review_id=r.id ORDER BY speaker,version DESC
           ) latest) AS responses
    FROM pg_temp.reviews r JOIN pg_temp.tmp_client_visits v ON v.id=r.visit
    JOIN pg_temp.tmp_user_profiles u ON u.id=v.client_profile_id
    JOIN pg_temp.tmp_organizations o ON o.id=r.org AND o.is_active WHERE r.hidden_at IS NULL;

-- NULL company means career-wide. NULL person means the business itself.
CREATE FUNCTION pg_temp.rating(company bigint,person bigint)
RETURNS TABLE(votes bigint,score numeric,adjusted boolean) LANGUAGE sql STABLE AS $$
    WITH anchor AS (
        SELECT base,cutoff FROM pg_temp.rating_baselines WHERE org IS NOT DISTINCT FROM company
          AND worker IS NOT DISTINCT FROM person ORDER BY cutoff DESC LIMIT 1
    )
    SELECT count(*), CASE WHEN count(*)>=5 THEN
        round(avg(CASE WHEN r.score_seq<a.cutoff THEN coalesce(a.base,r.stars) ELSE r.stars END),2) END,
        count(*)>=5 AND coalesce(bool_or(a.base IS NOT NULL AND r.score_seq<a.cutoff),false)
    FROM pg_temp.reviews r LEFT JOIN anchor a ON true
    JOIN pg_temp.tmp_organizations o ON o.id=r.org
    WHERE r.hidden_at IS NULL AND r.worker IS NOT DISTINCT FROM person
      AND ((company IS NULL AND person IS NOT NULL) OR (company=r.org AND o.is_active))
$$;

CREATE FUNCTION pg_temp.moderate(actor bigint,rid bigint,expected bigint,operation text,ticket bigint)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE r record; prior jsonb; updated jsonb; deadline timestamptz;
BEGIN
    PERFORM pg_temp.require_moderator(actor,ticket);
    SELECT * INTO STRICT r FROM pg_temp.reviews WHERE id=rid;
    PERFORM pg_temp.lock_rating(r.org,r.worker);
    SELECT * INTO STRICT r FROM pg_temp.reviews WHERE id=rid FOR UPDATE;
    IF expected IS DISTINCT FROM r.version THEN RAISE serialization_failure; END IF;
    IF operation IS NULL OR operation NOT IN ('hide','restore','hide_text','hide_photos','show_text','show_photos')
        OR (operation='restore')<>(r.hidden_at IS NOT NULL)
        OR (operation='restore' AND statement_timestamp()>=r.restore_until)
        OR (operation='hide_text' AND r.redact_text) OR (operation='show_text' AND NOT r.redact_text)
        OR (operation='hide_photos' AND r.redact_photos) OR (operation='show_photos' AND NOT r.redact_photos)
        THEN RAISE invalid_parameter_value; END IF;
    SELECT jsonb_build_object('local',(SELECT to_jsonb(x) FROM pg_temp.rating(r.org,r.worker) x),
        'career',CASE WHEN r.worker IS NOT NULL THEN (SELECT to_jsonb(x) FROM pg_temp.rating(NULL,r.worker) x) END,
        'hidden',r.hidden_at IS NOT NULL,'text_hidden',r.redact_text,'photos_hidden',r.redact_photos) INTO prior;
    SELECT statement_timestamp()+restore_days*interval '24 hours' INTO STRICT deadline FROM pg_temp.rating_policy;
    UPDATE pg_temp.reviews SET version=version+1,
        hidden_at=CASE WHEN operation='hide' THEN statement_timestamp() END,
        restore_until=CASE WHEN operation='hide' THEN deadline END,
        redact_text=CASE operation WHEN 'hide_text' THEN true WHEN 'show_text' THEN false ELSE redact_text END,
        redact_photos=CASE operation WHEN 'hide_photos' THEN true WHEN 'show_photos' THEN false ELSE redact_photos END
        WHERE id=rid RETURNING * INTO r;
    SELECT jsonb_build_object('local',(SELECT to_jsonb(x) FROM pg_temp.rating(r.org,r.worker) x),
        'career',CASE WHEN r.worker IS NOT NULL THEN (SELECT to_jsonb(x) FROM pg_temp.rating(NULL,r.worker) x) END,
        'hidden',r.hidden_at IS NOT NULL,'text_hidden',r.redact_text,'photos_hidden',r.redact_photos) INTO updated;
    INSERT INTO pg_temp.tmp_activity(organization_id,actor_id,actor_kind,action,object_kind,
            object_id,before_state,after_state,revision,ticket_id)
        VALUES(r.org,actor,'platform','review.'||operation,'customer_review',rid,prior,updated,r.version,ticket);
    IF operation IN ('hide','restore') THEN
        INSERT INTO pg_temp.tmp_activity(organization_id,actor_id,actor_kind,action,object_kind,
            object_id,before_state,after_state,revision,ticket_id)
        VALUES(r.org,actor,'platform','rating.recalculated','review_impact',rid,prior,updated,r.version,ticket);
    END IF;
END $$;

-- expected is the latest baseline id (0 for first). NULL base returns to raw scores.
CREATE FUNCTION pg_temp.adjust_rating(actor bigint,company bigint,person bigint,career boolean,
    expected bigint,new_base numeric,ticket bigint)
RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE scope_org bigint; prior record; next_id bigint; latest bigint;
BEGIN
    PERFORM pg_temp.require_moderator(actor,ticket);
    PERFORM pg_temp.lock_rating(company,person);
    IF career IS NULL OR (career AND person IS NULL) OR NOT EXISTS (
        SELECT FROM pg_temp.reviews WHERE org=company AND worker IS NOT DISTINCT FROM person
    ) THEN RAISE invalid_parameter_value; END IF;
    scope_org:=CASE WHEN NOT career THEN company END;
    SELECT coalesce(max(id),0) INTO latest FROM pg_temp.rating_baselines
        WHERE org IS NOT DISTINCT FROM scope_org AND worker IS NOT DISTINCT FROM person;
    IF latest IS DISTINCT FROM expected THEN RAISE serialization_failure; END IF;
    SELECT * INTO prior FROM pg_temp.rating(scope_org,person);
    IF prior.votes=0 AND new_base IS NOT NULL THEN RAISE invalid_parameter_value; END IF;
    INSERT INTO pg_temp.rating_baselines(org,worker,base) VALUES(scope_org,person,new_base) RETURNING id INTO next_id;
    INSERT INTO pg_temp.tmp_activity(organization_id,actor_id,actor_kind,action,object_kind,
        object_id,before_state,after_state,revision,ticket_id)
    VALUES(company,actor,'platform','rating.adjusted','score_baseline',next_id,
        to_jsonb(prior)||jsonb_build_object('previous_id',latest),
        (SELECT to_jsonb(x) FROM pg_temp.rating(scope_org,person) x)||jsonb_build_object('base',new_base,'worker',person,'career',career),
        1,ticket);
    RETURN next_id;
END $$;

-- Actual stars, one group for the organization and one per professional.
CREATE FUNCTION pg_temp.reputation_report(viewer bigint,company bigint,
    start_at timestamptz,end_at timestamptz,previous_at timestamptz DEFAULT NULL)
RETURNS TABLE(worker_id bigint, votes bigint,mean_stars numeric,prior_votes bigint,
              prior_mean numeric,delta numeric,low_votes bigint,reasons jsonb)
LANGUAGE plpgsql STABLE AS $$
DECLARE earlier timestamptz:=coalesce(previous_at,start_at-(end_at-start_at));
BEGIN
    IF start_at IS NULL OR end_at IS NULL OR start_at>=end_at OR earlier>=start_at
        OR NOT isfinite(earlier) OR NOT isfinite(end_at) THEN RAISE invalid_parameter_value; END IF;
    IF NOT EXISTS(SELECT FROM pg_temp.tmp_user_profiles WHERE id=viewer AND disabled_at IS NULL)
        OR NOT (EXISTS(SELECT FROM pg_temp.tmp_platform_admins WHERE profile_id=viewer)
            OR EXISTS(SELECT FROM pg_temp.tmp_organization_owners w JOIN pg_temp.tmp_organizations o
                ON o.id=w.organization_id WHERE o.id=company AND o.is_active AND w.user_profile_id=viewer))
        THEN RAISE insufficient_privilege; END IF;
    RETURN QUERY
        WITH samples AS (
            SELECT worker,stars,reason,created_at>=start_at AS recent
            FROM pg_temp.reviews WHERE org=company AND hidden_at IS NULL
              AND created_at>=earlier AND created_at<end_at
        ), stats AS (
            SELECT worker,count(*) FILTER(WHERE recent) AS n,
                avg(stars) FILTER(WHERE recent) AS m,count(*) FILTER(WHERE NOT recent) AS pn,
                avg(stars) FILTER(WHERE NOT recent) AS pm,count(*) FILTER(WHERE recent AND stars<=2) AS low
            FROM samples GROUP BY worker
        ), causes AS (
            SELECT worker,reason,count(*) AS qty FROM samples
             WHERE recent AND stars<=2 GROUP BY worker,reason
        )
        SELECT s.worker,s.n,round(s.m,2),s.pn,round(s.pm,2),round(s.m-s.pm,2),s.low,
            coalesce((SELECT jsonb_object_agg(c.reason,c.qty) FROM causes c
                      WHERE c.worker IS NOT DISTINCT FROM s.worker),'{}'::jsonb)
        FROM stats s ORDER BY s.m-s.pm NULLS LAST,s.worker;
END $$;

-- Calendar period containing the supplied local date, including previous period.
CREATE FUNCTION pg_temp.calendar_report(viewer bigint,company bigint,period text,
                                        local_day date,zone_name text)
RETURNS TABLE(worker_id bigint, votes bigint,mean_stars numeric,prior_votes bigint,
              prior_mean numeric,delta numeric,low_votes bigint,reasons jsonb)
LANGUAGE plpgsql STABLE AS $$
DECLARE first_day timestamp; span interval;
BEGIN
    span:=CASE period WHEN 'week' THEN interval '1 week' WHEN 'month' THEN interval '1 month'
          WHEN 'quarter' THEN interval '3 months' WHEN 'year' THEN interval '1 year' END;
    IF span IS NULL OR zone_name IS NULL THEN RAISE invalid_parameter_value; END IF;
    first_day:=date_trunc(period,local_day::timestamp);
    RETURN QUERY SELECT * FROM pg_temp.reputation_report(viewer,company,
        first_day AT TIME ZONE zone_name,(first_day+span) AT TIME ZONE zone_name,
        (first_day-span) AT TIME ZONE zone_name);
END $$;

-- Local outbox only. One invitation per attended visit, regardless of worker count.
CREATE TEMP TABLE review_invites (
    visit bigint PRIMARY KEY REFERENCES pg_temp.tmp_client_visits,
    queued_at timestamptz NOT NULL DEFAULT statement_timestamp()
);
CREATE FUNCTION pg_temp.queue_invites() RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE total bigint;
BEGIN
    INSERT INTO pg_temp.review_invites(visit)
    SELECT v.id FROM pg_temp.tmp_client_visits v JOIN pg_temp.tmp_organizations o ON o.id=v.organization_id
    JOIN pg_temp.tmp_user_profiles u ON u.id=v.client_profile_id CROSS JOIN pg_temp.rating_policy p
    WHERE o.is_active AND u.disabled_at IS NULL AND NOT v.imported
      AND v.attended_at BETWEEN statement_timestamp()-p.submit_days*interval '24 hours' AND statement_timestamp()
      AND NOT EXISTS(SELECT FROM pg_temp.reviews r WHERE r.visit=v.id)
      AND NOT EXISTS(SELECT FROM pg_temp.tmp_organization_owners WHERE organization_id=o.id AND user_profile_id=u.id)
      AND NOT EXISTS(SELECT FROM pg_temp.tmp_org_memberships WHERE organization_id=o.id AND user_profile_id=u.id AND status='active')
      AND NOT EXISTS(SELECT FROM pg_temp.visit_workers WHERE visit=v.id AND worker=u.id)
    ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS total=ROW_COUNT;
    RETURN total;
END $$;

CREATE TEMP TABLE review_appeals (
    review_id bigint REFERENCES pg_temp.reviews,
    requester bigint REFERENCES pg_temp.tmp_user_profiles,
    opened_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    reason text NOT NULL CHECK(reason IN ('privacy','spam','abuse','incorrect')),
    PRIMARY KEY (review_id,requester)
);
CREATE FUNCTION pg_temp.appeal(actor bigint,rid bigint,why text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_temp.active_actor(actor);
    INSERT INTO pg_temp.review_appeals(review_id,requester,reason)
    SELECT r.id,actor,why FROM pg_temp.reviews r JOIN pg_temp.tmp_client_visits v ON v.id=r.visit
     WHERE r.id=rid AND (r.worker=actor OR v.client_profile_id=actor OR EXISTS (
        SELECT FROM pg_temp.tmp_organization_owners w WHERE w.user_profile_id=actor AND w.organization_id=r.org));
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
END $$;
