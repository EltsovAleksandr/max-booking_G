-- 2.8. The caller identity comes from the trusted server session.
CREATE TEMP TABLE tmp_platform_admins (
    profile_id bigint PRIMARY KEY REFERENCES pg_temp.tmp_user_profiles
);

CREATE TEMP TABLE tmp_activity (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    organization_id bigint NOT NULL REFERENCES pg_temp.tmp_organizations,
    actor_id bigint NOT NULL REFERENCES pg_temp.tmp_user_profiles,
    actor_kind text NOT NULL CHECK (actor_kind IN ('owner','employee','platform')),
    action text NOT NULL,
    object_kind text NOT NULL,
    object_id bigint NOT NULL CHECK (object_id > 0),
    before_state jsonb,
    after_state jsonb NOT NULL,
    revision bigint NOT NULL CHECK (revision > 0),
    ticket_id bigint CHECK (ticket_id > 0),
    CHECK (actor_kind <> 'platform' OR ticket_id IS NOT NULL),
    UNIQUE (organization_id,object_kind,object_id,revision)
);
CREATE INDEX activity_org_recent ON pg_temp.tmp_activity(organization_id,id DESC);
CREATE INDEX activity_actor_recent ON pg_temp.tmp_activity(actor_id,id DESC);
CREATE TRIGGER activity_readonly BEFORE UPDATE OR DELETE OR TRUNCATE
ON pg_temp.tmp_activity FOR EACH STATEMENT EXECUTE FUNCTION pg_temp.reject_history_edit();

CREATE OR REPLACE FUNCTION pg_temp.activity_feed(
    viewer bigint, org bigint, cursor_id bigint DEFAULT NULL, page_size int DEFAULT 50,
    filter_actor bigint DEFAULT NULL, filter_action text DEFAULT NULL)
RETURNS SETOF pg_temp.tmp_activity LANGUAGE plpgsql STABLE AS $$
DECLARE platform_access boolean;
BEGIN
    IF page_size IS NULL OR page_size NOT BETWEEN 1 AND 100 THEN
        RAISE EXCEPTION 'Invalid page size' USING ERRCODE='22023';
    END IF;
    IF NOT EXISTS (SELECT FROM pg_temp.tmp_user_profiles WHERE id=viewer AND disabled_at IS NULL) THEN
        RAISE EXCEPTION 'Inactive viewer' USING ERRCODE='42501';
    END IF;
    platform_access := EXISTS (SELECT FROM pg_temp.tmp_platform_admins WHERE profile_id=viewer);
    IF NOT platform_access AND NOT EXISTS (
        SELECT FROM pg_temp.tmp_organization_owners w JOIN pg_temp.tmp_organizations o
        ON o.id=w.organization_id WHERE o.id=org AND o.is_active AND w.user_profile_id=viewer
    ) THEN
        RAISE EXCEPTION 'Organization access required' USING ERRCODE='42501';
    END IF;
    RETURN QUERY SELECT e.* FROM pg_temp.tmp_activity e
     WHERE (org IS NULL OR e.organization_id=org)
       AND (platform_access OR e.actor_kind <> 'platform')
       AND (cursor_id IS NULL OR e.id<cursor_id)
       AND (filter_actor IS NULL OR e.actor_id=filter_actor)
       AND (filter_action IS NULL OR e.action=filter_action)
     ORDER BY e.id DESC LIMIT page_size;
END $$;

CREATE OR REPLACE FUNCTION pg_temp.role_snapshot(org bigint, role_key bigint)
RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT jsonb_build_object('name',name,'scope',schedule_scope,'cap',discount_limit,
        'permissions',ARRAY(SELECT permission_key FROM pg_temp.tmp_org_role_permissions
            WHERE organization_id=org AND role_id=role_key ORDER BY permission_key))
      FROM pg_temp.tmp_org_roles WHERE organization_id=org AND id=role_key
$$;

CREATE OR REPLACE FUNCTION pg_temp.record_role(
    actor bigint, org bigint, role_key bigint, event_name text, previous jsonb)
RETURNS void LANGUAGE sql AS $$
    INSERT INTO pg_temp.tmp_activity(organization_id,actor_id,actor_kind,action,object_kind,
                                     object_id,before_state,after_state,revision)
    SELECT org,actor,'owner',event_name,'role',role_key,previous,
           pg_temp.role_snapshot(org,role_key),revision FROM pg_temp.tmp_organizations WHERE id=org
$$;

-- Copy only explicitly allowed fields, never whole source rows.
CREATE OR REPLACE FUNCTION pg_temp.record_membership() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO pg_temp.tmp_activity(organization_id,actor_id,actor_kind,action,object_kind,
                                     object_id,before_state,after_state,revision)
    SELECT NEW.organization_id,NEW.actor_profile_id,'owner','member.'||NEW.event,
           'member',NEW.user_profile_id,
           CASE WHEN NEW.event<>'added' THEN jsonb_build_object(
               'active',NEW.event<>'reassigned','role',NEW.old_role_id,'cap',NEW.old_personal_limit) END,
           jsonb_build_object('active',NEW.event<>'disabled','role',NEW.role_id,'cap',NEW.new_personal_limit),
           revision FROM pg_temp.tmp_organizations WHERE id=NEW.organization_id;
    RETURN NEW;
END $$;
CREATE TRIGGER membership_activity AFTER INSERT ON pg_temp.tmp_org_assignment_history
FOR EACH ROW EXECUTE FUNCTION pg_temp.record_membership();

-- Synthetic source rows only. Exercise the audit contract before integrating
-- real booking, payment and rating services. Scores are in hundredths of a star.
CREATE TEMP TABLE tmp_activity_examples (
    organization_id bigint REFERENCES pg_temp.tmp_organizations,
    kind text CHECK (kind IN ('booking','payment','review','rating','rating_override')),
    object_id bigint CHECK (object_id>0),
    value bigint NOT NULL,
    revision bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (organization_id,kind,object_id),
    CHECK (CASE kind WHEN 'review' THEN value IN (0,1)
                     WHEN 'booking' THEN value BETWEEN 0 AND 1439
                     WHEN 'payment' THEN value>=0
                     ELSE value BETWEEN 100 AND 500 END)
);

CREATE OR REPLACE FUNCTION pg_temp.example_change(
    actor bigint, org bigint, kind_key text, target bigint, expected bigint,
    next_value bigint, ticket bigint DEFAULT NULL)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE previous bigint; who text; label text;
BEGIN
    PERFORM FROM pg_temp.tmp_organizations WHERE id=org AND is_active FOR SHARE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM FROM pg_temp.tmp_user_profiles WHERE id=actor AND disabled_at IS NULL FOR SHARE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM FROM pg_temp.tmp_platform_admins WHERE profile_id=actor FOR SHARE;
    IF FOUND THEN
        who:='platform';
        IF ticket IS NULL OR ticket<=0 THEN RAISE invalid_parameter_value; END IF;
    ELSIF kind_key IN ('booking','payment') AND EXISTS (
        SELECT FROM pg_temp.tmp_organization_owners WHERE organization_id=org AND user_profile_id=actor
    ) THEN who:='owner';
    ELSIF kind_key='payment' AND pg_temp.org_can(actor,org,actor,'payments.correct') THEN
        who:='employee';
    ELSE RAISE insufficient_privilege;
    END IF;
    SELECT value INTO previous FROM pg_temp.tmp_activity_examples
     WHERE organization_id=org AND kind=kind_key AND object_id=target AND revision=expected FOR UPDATE;
    IF NOT FOUND THEN RAISE serialization_failure; END IF;
    IF previous=next_value THEN RAISE invalid_parameter_value; END IF;
    label:=CASE kind_key WHEN 'review' THEN CASE WHEN next_value=0 THEN 'review.hidden' ELSE 'review.restored' END
                         WHEN 'rating' THEN 'rating.recalculated'
                         WHEN 'rating_override' THEN 'rating.adjusted'
                         WHEN 'booking' THEN 'booking.moved'
                         WHEN 'payment' THEN 'payment.corrected' END;
    UPDATE pg_temp.tmp_activity_examples SET value=next_value,revision=revision+1
     WHERE organization_id=org AND kind=kind_key AND object_id=target;
    INSERT INTO pg_temp.tmp_activity(organization_id,actor_id,actor_kind,action,object_kind,
                                     object_id,before_state,after_state,revision,ticket_id)
    VALUES(org,actor,who,label,kind_key,target,jsonb_build_object('value',previous),
           jsonb_build_object('value',next_value),expected+1,
           CASE WHEN who='platform' THEN ticket END);
END $$;
