-- PostgreSQL 17 prototype. All records disappear at ROLLBACK.
-- Trusted adapters provide verified canonical identifiers, never CRM contacts.
CREATE TEMP TABLE user_profiles (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    display_name text,
    disabled_at timestamptz
);

CREATE TEMP TABLE channel_links (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_profile_id bigint NOT NULL REFERENCES pg_temp.user_profiles ON DELETE CASCADE,
    channel text NOT NULL CHECK (channel IN ('email','phone','max','telegram')),
    external_user_id text NOT NULL CHECK (external_user_id <> '' AND external_user_id=btrim(external_user_id)),
    verified_at timestamptz NOT NULL CHECK (isfinite(verified_at) AND verified_at <= clock_timestamp()),
    UNIQUE (channel,external_user_id),
    UNIQUE (user_profile_id,channel),
    UNIQUE (user_profile_id,id)
);

CREATE TEMP TABLE profile_sessions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_profile_id bigint NOT NULL,
    link_id bigint NOT NULL,
    token_digest bytea NOT NULL UNIQUE CHECK (octet_length(token_digest)=32),
    device_label text NOT NULL CHECK (length(btrim(device_label)) BETWEEN 1 AND 48),
    issued_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    FOREIGN KEY (user_profile_id,link_id)
        REFERENCES pg_temp.channel_links(user_profile_id,id) ON DELETE CASCADE,
    CHECK (isfinite(issued_at) AND isfinite(expires_at) AND expires_at>issued_at),
    CHECK (revoked_at IS NULL OR (isfinite(revoked_at) AND revoked_at>=issued_at))
);
CREATE INDEX ON pg_temp.profile_sessions (user_profile_id,link_id);

CREATE TEMP VIEW active_sessions AS
SELECT s.id,s.user_profile_id,s.link_id,s.device_label,s.issued_at,s.expires_at
FROM pg_temp.profile_sessions s JOIN pg_temp.user_profiles p ON p.id=s.user_profile_id
WHERE p.disabled_at IS NULL AND s.revoked_at IS NULL
  AND s.issued_at<=statement_timestamp() AND s.expires_at>statement_timestamp();

-- Serialize unlinks for the same profile. A production role must use the
-- operation rather than direct DELETE. Profile deletion has a separate flow.
CREATE FUNCTION pg_temp.unlink_channel(profile bigint, link bigint)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    PERFORM FROM pg_temp.user_profiles WHERE id=profile FOR UPDATE;
    IF NOT EXISTS (SELECT FROM pg_temp.channel_links WHERE user_profile_id=profile AND id<>link)
    THEN RAISE EXCEPTION 'Last sign-in method' USING ERRCODE='23514'; END IF;
    DELETE FROM pg_temp.channel_links WHERE user_profile_id=profile AND id=link;
    IF NOT FOUND THEN RAISE EXCEPTION 'Link missing' USING ERRCODE='P0002'; END IF;
END $$;

-- Re-enabling a profile must not resurrect its earlier sessions.
CREATE FUNCTION pg_temp.revoke_disabled_sessions() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE pg_temp.profile_sessions SET revoked_at=greatest(clock_timestamp(),issued_at)
     WHERE user_profile_id=NEW.id AND revoked_at IS NULL;
    RETURN NULL;
END $$;
CREATE TRIGGER disable_profile AFTER UPDATE OF disabled_at ON pg_temp.user_profiles
FOR EACH ROW WHEN (NEW.disabled_at IS NOT NULL)
EXECUTE FUNCTION pg_temp.revoke_disabled_sessions();

CREATE FUNCTION pg_temp.check_active_profile() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM FROM pg_temp.user_profiles WHERE id=NEW.user_profile_id AND disabled_at IS NULL FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Profile unavailable' USING ERRCODE='42501'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER check_profile BEFORE INSERT ON pg_temp.profile_sessions
FOR EACH ROW EXECUTE FUNCTION pg_temp.check_active_profile();
