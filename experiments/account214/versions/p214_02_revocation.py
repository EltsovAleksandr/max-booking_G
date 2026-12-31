"""Close revocation paths outside the account service (channel/factor/profile)."""

import os
from experiments.postgres213.migration_helpers import execute, allow_downgrade
from experiments.postgres213.guard import GuardError

revision = "p214_02"
down_revision = "p214_01"
branch_labels = None
depends_on = None


def upgrade():
    if os.getenv("TP214_ENABLE") != "1":
        raise GuardError("Explicit TP214_ENABLE=1 required")
    execute(
        "REVOKE SELECT ON booking_core.user_profiles, booking_core.channel_links, booking_core.organization_owners, booking_core.organizations, booking_core.employees FROM tp214_auth",
        "GRANT SELECT(id,is_active) ON booking_core.user_profiles, booking_core.organizations TO tp214_auth",
        "GRANT SELECT(id,profile_id,channel,is_active,verified_at) ON booking_core.channel_links TO tp214_auth",
        "GRANT SELECT(organization_id,profile_id,is_active) ON booking_core.organization_owners, booking_core.employees TO tp214_auth",
        "REVOKE INSERT,UPDATE ON booking_core.security_factors, booking_core.account_factor_material FROM tp214_auth",
        "GRANT UPDATE(last_counter) ON booking_core.account_factor_material TO tp214_auth",
        *[
            f"REVOKE UPDATE ON booking_core.{name} FROM tp214_auth"
            for name in (
                "profile_sessions",
                "login_requests",
                "recovery_code_sets",
                "recovery_codes",
                "account_request_details",
                "account_stepups",
                "account_recovery_evidence",
            )
        ],
        "GRANT UPDATE(revoked_at) ON booking_core.profile_sessions, booking_core.recovery_code_sets TO tp214_auth",
        "GRANT UPDATE(approved_profile_id,approved_session_id,approved_at,consumed_at,revoked_at) ON booking_core.login_requests TO tp214_auth",
        "GRANT UPDATE(used_at) ON booking_core.recovery_codes, booking_core.account_stepups TO tp214_auth",
        "GRANT UPDATE(redeemed_session) ON booking_core.account_request_details TO tp214_auth",
        "GRANT UPDATE(identity_verified_at,delivery_link_id,delivered_at,revoked_at) ON booking_core.account_recovery_evidence TO tp214_auth",
        "ALTER TABLE booking_core.account_request_details DROP CONSTRAINT account_request_details_link_id_fkey",
        "ALTER TABLE booking_core.account_request_details ADD CONSTRAINT account_request_details_link_id_fkey FOREIGN KEY(link_id) REFERENCES booking_core.channel_links(id) ON DELETE CASCADE",
        """CREATE FUNCTION booking_core.account_revoke_unapproved() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
        BEGIN
          IF NOT NEW.is_active OR NEW.verified_at IS DISTINCT FROM OLD.verified_at THEN
            UPDATE booking_core.login_requests r SET revoked_at=greatest(statement_timestamp(),r.issued_at)
            FROM booking_core.account_request_details d WHERE d.request_id=r.id AND d.link_id=NEW.id
              AND r.profile_id=NEW.profile_id AND r.consumed_at IS NULL AND r.revoked_at IS NULL;
            UPDATE booking_core.account_recovery_evidence SET revoked_at=greatest(statement_timestamp(),delivered_at,identity_verified_at)
            WHERE owner_id=NEW.profile_id AND delivery_link_id=NEW.id AND revoked_at IS NULL;
          END IF;
          RETURN NEW;
        END $$""",
        "REVOKE ALL ON FUNCTION booking_core.account_revoke_unapproved() FROM PUBLIC",
        "CREATE TRIGGER account_revoke_unapproved AFTER UPDATE ON booking_core.channel_links FOR EACH ROW EXECUTE FUNCTION booking_core.account_revoke_unapproved()",
        """CREATE FUNCTION booking_core.account_factor_revoke() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
        BEGIN
          IF OLD.profile_id IS DISTINCT FROM NEW.profile_id OR OLD.kind IS DISTINCT FROM NEW.kind OR OLD.created_at IS DISTINCT FROM NEW.created_at
            OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at) THEN
            RAISE EXCEPTION 'Immutable factor identity/revocation' USING ERRCODE='23514';
          END IF;
          IF NEW.revoked_at IS DISTINCT FROM OLD.revoked_at OR NEW.verified_at IS DISTINCT FROM OLD.verified_at OR NEW.material_ref IS DISTINCT FROM OLD.material_ref THEN
            PERFORM 1 FROM booking_core.user_profiles WHERE id=NEW.profile_id FOR UPDATE;
            UPDATE booking_core.profile_sessions SET revoked_at=greatest(statement_timestamp(),issued_at) WHERE profile_id=NEW.profile_id AND revoked_at IS NULL;
            UPDATE booking_core.login_requests SET revoked_at=greatest(statement_timestamp(),issued_at) WHERE profile_id=NEW.profile_id AND consumed_at IS NULL AND revoked_at IS NULL;
          END IF;
          RETURN NEW;
        END $$""",
        "REVOKE ALL ON FUNCTION booking_core.account_factor_revoke() FROM PUBLIC",
        "CREATE TRIGGER account_factor_revoke BEFORE UPDATE ON booking_core.security_factors FOR EACH ROW EXECUTE FUNCTION booking_core.account_factor_revoke()",
        """CREATE FUNCTION booking_core.account_block_handles() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
        BEGIN
          UPDATE booking_core.calendar_subscription_handles SET revoked_at=greatest(statement_timestamp(),issued_at) WHERE profile_id=NEW.id AND revoked_at IS NULL;
          RETURN NEW;
        END $$""",
        "REVOKE ALL ON FUNCTION booking_core.account_block_handles() FROM PUBLIC",
        "CREATE TRIGGER account_block_handles AFTER UPDATE OF is_active ON booking_core.user_profiles FOR EACH ROW WHEN(OLD.is_active AND NOT NEW.is_active) EXECUTE FUNCTION booking_core.account_block_handles()",
        "ALTER TABLE booking_core.account_audit DROP CONSTRAINT account_audit_owner_id_operation_id_action_key",
        "GRANT SELECT ON booking_core.alembic_version_213 TO tp214_auth",
        "ALTER TABLE booking_core.account_audit ADD UNIQUE(owner_id,actor_id,operation_id,action)",
        """CREATE FUNCTION booking_core.account_role_lock() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
        DECLARE p bigint;
        BEGIN
          IF TG_OP='DELETE' THEN p:=OLD.profile_id; ELSE p:=NEW.profile_id; END IF;
          IF TG_OP='UPDATE' AND NEW.profile_id IS DISTINCT FROM OLD.profile_id THEN RAISE EXCEPTION 'Immutable role principal' USING ERRCODE='23514'; END IF;
          PERFORM 1 FROM booking_core.user_profiles WHERE id=p FOR UPDATE;
          IF TG_OP='DELETE' OR (TG_OP='UPDATE' AND (NOT NEW.active OR NEW.role IS DISTINCT FROM OLD.role)) THEN
            UPDATE booking_core.account_recovery_evidence SET revoked_at=greatest(statement_timestamp(),delivered_at,identity_verified_at)
              WHERE revoked_at IS NULL AND (owner_id=p OR reviewer_id=p);
          END IF;
          IF TG_OP='DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
        END $$""",
        "CREATE TRIGGER account_role_lock BEFORE INSERT OR UPDATE OR DELETE ON booking_core.account_platform_roles FOR EACH ROW EXECUTE FUNCTION booking_core.account_role_lock()",
        """CREATE FUNCTION booking_core.account_request_binding() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
        DECLARE p bigint;
        BEGIN
          SELECT profile_id INTO p FROM booking_core.login_requests WHERE id=NEW.request_id;
          IF p IS NULL OR NOT EXISTS(SELECT FROM booking_core.channel_links WHERE id=NEW.link_id AND profile_id=p) THEN RAISE EXCEPTION 'Mismatched request profile' USING ERRCODE='23514'; END IF;
          IF TG_OP='UPDATE' AND (OLD.request_id IS DISTINCT FROM NEW.request_id OR OLD.public_id IS DISTINCT FROM NEW.public_id OR OLD.link_id IS DISTINCT FROM NEW.link_id OR OLD.device_label IS DISTINCT FROM NEW.device_label OR (OLD.redeemed_session IS NOT NULL AND NEW.redeemed_session IS NOT NULL AND OLD.redeemed_session IS DISTINCT FROM NEW.redeemed_session)) THEN RAISE EXCEPTION 'Immutable request' USING ERRCODE='23514'; END IF;
          IF NEW.redeemed_session IS NOT NULL AND NOT EXISTS(SELECT FROM booking_core.profile_sessions WHERE id=NEW.redeemed_session AND profile_id=p AND link_id=NEW.link_id) THEN RAISE EXCEPTION 'Mismatched redeemed session' USING ERRCODE='23514'; END IF;
          RETURN NEW;
        END $$""",
        "CREATE TRIGGER account_request_binding BEFORE INSERT OR UPDATE ON booking_core.account_request_details FOR EACH ROW EXECUTE FUNCTION booking_core.account_request_binding()",
        """CREATE FUNCTION booking_core.account_material_monotone() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
        BEGIN
          IF NEW.factor_id IS DISTINCT FROM OLD.factor_id OR NEW.encrypted_secret IS DISTINCT FROM OLD.encrypted_secret OR NEW.last_counter<OLD.last_counter THEN RAISE EXCEPTION 'Immutable factor material or counter' USING ERRCODE='23514'; END IF;
          RETURN NEW;
        END $$""",
        "CREATE TRIGGER account_material_monotone BEFORE UPDATE ON booking_core.account_factor_material FOR EACH ROW EXECUTE FUNCTION booking_core.account_material_monotone()",
        "ALTER TABLE booking_core.account_stepups ADD CONSTRAINT account_stepup_used_window CHECK(used_at IS NULL OR (verified_at<=used_at AND used_at<expires_at))",
        """CREATE FUNCTION booking_core.account_stepup_monotone() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
        BEGIN
          IF NEW.id IS DISTINCT FROM OLD.id OR NEW.profile_id IS DISTINCT FROM OLD.profile_id OR NEW.session_id IS DISTINCT FROM OLD.session_id OR NEW.action IS DISTINCT FROM OLD.action OR NEW.target IS DISTINCT FROM OLD.target OR NEW.verified_at IS DISTINCT FROM OLD.verified_at OR NEW.expires_at IS DISTINCT FROM OLD.expires_at OR (OLD.used_at IS NOT NULL AND NEW.used_at IS DISTINCT FROM OLD.used_at) THEN
            RAISE EXCEPTION 'Immutable action confirmation or already consumed' USING ERRCODE='23514';
          END IF;
          RETURN NEW;
        END $$""",
        "CREATE TRIGGER account_stepup_monotone BEFORE UPDATE ON booking_core.account_stepups FOR EACH ROW EXECUTE FUNCTION booking_core.account_stepup_monotone()",
        """CREATE FUNCTION booking_core.account_evidence_monotone() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
        BEGIN
          IF NEW.owner_id IS DISTINCT FROM OLD.owner_id OR NEW.case_id IS DISTINCT FROM OLD.case_id OR NEW.reviewer_id IS DISTINCT FROM OLD.reviewer_id
              OR (OLD.revoked_at IS NOT NULL AND NEW IS DISTINCT FROM OLD)
              OR (OLD.identity_verified_at IS NOT NULL AND NEW.identity_verified_at IS DISTINCT FROM OLD.identity_verified_at)
              OR (OLD.delivered_at IS NOT NULL AND (NEW.delivered_at IS DISTINCT FROM OLD.delivered_at OR NEW.delivery_link_id IS DISTINCT FROM OLD.delivery_link_id)) THEN RAISE EXCEPTION 'Immutable evidence or revoked' USING ERRCODE='23514'; END IF;
          RETURN NEW;
        END $$""",
        "CREATE TRIGGER account_evidence_monotone BEFORE UPDATE ON booking_core.account_recovery_evidence FOR EACH ROW EXECUTE FUNCTION booking_core.account_evidence_monotone()",
        """CREATE FUNCTION booking_core.account_session_lock() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
        BEGIN
          PERFORM 1 FROM booking_core.user_profiles WHERE id=OLD.profile_id FOR UPDATE;
          RETURN NEW;
        END $$""",
        "REVOKE ALL ON FUNCTION booking_core.account_session_lock() FROM PUBLIC",
        "CREATE TRIGGER account_session_lock BEFORE UPDATE OF revoked_at ON booking_core.profile_sessions FOR EACH ROW EXECUTE FUNCTION booking_core.account_session_lock()",
    )


def downgrade():
    if os.getenv("TP214_ENABLE") != "1":
        raise GuardError("Explicit TP214_ENABLE=1 required")
    allow_downgrade()
    execute(
        "REVOKE SELECT(id,is_active) ON booking_core.user_profiles, booking_core.organizations FROM tp214_auth",
        "REVOKE SELECT(id,profile_id,channel,is_active,verified_at) ON booking_core.channel_links FROM tp214_auth",
        "REVOKE SELECT(organization_id,profile_id,is_active) ON booking_core.organization_owners, booking_core.employees FROM tp214_auth",
        "GRANT SELECT ON booking_core.user_profiles, booking_core.channel_links, booking_core.organization_owners, booking_core.organizations, booking_core.employees TO tp214_auth",
        "REVOKE UPDATE(last_counter) ON booking_core.account_factor_material FROM tp214_auth",
        "REVOKE UPDATE(revoked_at) ON booking_core.profile_sessions, booking_core.recovery_code_sets FROM tp214_auth",
        "REVOKE UPDATE(approved_profile_id,approved_session_id,approved_at,consumed_at,revoked_at) ON booking_core.login_requests FROM tp214_auth",
        "REVOKE UPDATE(used_at) ON booking_core.recovery_codes, booking_core.account_stepups FROM tp214_auth",
        "REVOKE UPDATE(redeemed_session) ON booking_core.account_request_details FROM tp214_auth",
        "REVOKE UPDATE(identity_verified_at,delivery_link_id,delivered_at,revoked_at) ON booking_core.account_recovery_evidence FROM tp214_auth",
        "GRANT INSERT,UPDATE ON booking_core.security_factors, booking_core.account_factor_material TO tp214_auth",
        *[
            f"GRANT UPDATE ON booking_core.{name} TO tp214_auth"
            for name in (
                "profile_sessions",
                "login_requests",
                "recovery_code_sets",
                "recovery_codes",
                "account_request_details",
                "account_stepups",
                "account_recovery_evidence",
            )
        ],
        "DROP TRIGGER account_session_lock ON booking_core.profile_sessions",
        "REVOKE SELECT ON booking_core.alembic_version_213 FROM tp214_auth",
        "DROP FUNCTION booking_core.account_session_lock()",
        "DROP TRIGGER account_evidence_monotone ON booking_core.account_recovery_evidence",
        "DROP FUNCTION booking_core.account_evidence_monotone()",
        "DROP TRIGGER account_stepup_monotone ON booking_core.account_stepups",
        "DROP FUNCTION booking_core.account_stepup_monotone()",
        "ALTER TABLE booking_core.account_stepups DROP CONSTRAINT account_stepup_used_window",
        "DROP TRIGGER account_material_monotone ON booking_core.account_factor_material",
        "DROP FUNCTION booking_core.account_material_monotone()",
        "DROP TRIGGER account_request_binding ON booking_core.account_request_details",
        "DROP FUNCTION booking_core.account_request_binding()",
        "DROP TRIGGER account_role_lock ON booking_core.account_platform_roles",
        "DROP FUNCTION booking_core.account_role_lock()",
        "ALTER TABLE booking_core.account_audit DROP CONSTRAINT account_audit_owner_id_actor_id_operation_id_action_key",
        "ALTER TABLE booking_core.account_audit ADD UNIQUE(owner_id,operation_id,action)",
        "DROP TRIGGER account_block_handles ON booking_core.user_profiles",
        "DROP FUNCTION booking_core.account_block_handles()",
        "DROP TRIGGER account_factor_revoke ON booking_core.security_factors",
        "DROP FUNCTION booking_core.account_factor_revoke()",
        "DROP TRIGGER account_revoke_unapproved ON booking_core.channel_links",
        "DROP FUNCTION booking_core.account_revoke_unapproved()",
        "ALTER TABLE booking_core.account_request_details DROP CONSTRAINT account_request_details_link_id_fkey",
        "ALTER TABLE booking_core.account_request_details ADD CONSTRAINT account_request_details_link_id_fkey FOREIGN KEY(link_id) REFERENCES booking_core.channel_links(id)",
    )
