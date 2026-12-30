"""Protect revocation and stable digest tombstones on the storage prototype."""

from experiments.postgres213.migration_helpers import execute, allow_downgrade

revision = "p213_05"
down_revision = "p213_04"
branch_labels = None
depends_on = None


def upgrade():
    execute(
        """
        CREATE FUNCTION booking_core.immutable_recovery_set() RETURNS trigger
          LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
        BEGIN
          IF OLD.profile_id IS DISTINCT FROM NEW.profile_id OR OLD.issued_at IS DISTINCT FROM NEW.issued_at OR
             (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at) THEN
            RAISE EXCEPTION 'Recovery set identity or revocation immutable' USING ERRCODE='23514';
          END IF;
          RETURN NEW;
        END $$""",
        """CREATE TRIGGER immutable_recovery_set BEFORE UPDATE ON booking_core.recovery_code_sets
          FOR EACH ROW EXECUTE FUNCTION booking_core.immutable_recovery_set()""",
        """
        CREATE FUNCTION booking_core.prevent_code_removal() RETURNS trigger
          LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
        BEGIN
          IF EXISTS (SELECT 1 FROM booking_core.recovery_code_sets WHERE id=OLD.set_id)
          THEN RAISE EXCEPTION 'Individual code positions must not be replaced' USING ERRCODE='23514'; END IF;
          RETURN OLD;
        END $$""",
        """CREATE TRIGGER prevent_code_removal BEFORE DELETE ON booking_core.recovery_codes
          FOR EACH ROW EXECUTE FUNCTION booking_core.prevent_code_removal()""",
        """
        CREATE FUNCTION booking_core.immutable_calendar_handle() RETURNS trigger
          LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
        BEGIN
          IF NEW.token_digest IS DISTINCT FROM OLD.token_digest OR NEW.issued_at IS DISTINCT FROM OLD.issued_at
              OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at)
              OR (NEW.profile_id IS DISTINCT FROM OLD.profile_id AND NEW.profile_id IS NOT NULL) THEN
            RAISE EXCEPTION 'Calendar handle revocation or identity immutable' USING ERRCODE='23514';
          END IF;
          RETURN NEW;
        END $$""",
        """CREATE TRIGGER immutable_calendar_handle BEFORE UPDATE ON booking_core.calendar_subscription_handles
          FOR EACH ROW EXECUTE FUNCTION booking_core.immutable_calendar_handle()""",
        # Link removal is an explicit transaction, not a deletion by matching CRM contact.
        # A narrowly-scoped SECURITY DEFINER trigger revokes pending approved requests
        # on session revocation even when the ordinary app role cannot read secrets.
        """
        CREATE FUNCTION booking_core.revoke_session_requests() RETURNS trigger
          LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
        BEGIN
          UPDATE booking_core.login_requests SET revoked_at=greatest(statement_timestamp(),issued_at)
            WHERE approved_profile_id=NEW.profile_id AND approved_session_id=NEW.id
                AND revoked_at IS NULL AND consumed_at IS NULL;
          RETURN NEW;
        END $$""",
        "REVOKE ALL ON FUNCTION booking_core.revoke_session_requests() FROM PUBLIC",
        """CREATE TRIGGER revoke_session_requests AFTER UPDATE OF revoked_at ON booking_core.profile_sessions
          FOR EACH ROW WHEN(OLD.revoked_at IS NULL AND NEW.revoked_at IS NOT NULL) EXECUTE FUNCTION booking_core.revoke_session_requests()""",
    )


def downgrade():
    allow_downgrade()
    execute(
        "DROP TRIGGER revoke_session_requests ON booking_core.profile_sessions",
        "DROP FUNCTION booking_core.revoke_session_requests()",
        "DROP TRIGGER immutable_calendar_handle ON booking_core.calendar_subscription_handles",
        "DROP FUNCTION booking_core.immutable_calendar_handle()",
        "DROP TRIGGER prevent_code_removal ON booking_core.recovery_codes",
        "DROP FUNCTION booking_core.prevent_code_removal()",
        "DROP TRIGGER immutable_recovery_set ON booking_core.recovery_code_sets",
        "DROP FUNCTION booking_core.immutable_recovery_set()",
    )
