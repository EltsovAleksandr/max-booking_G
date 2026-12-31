"""Protect last verified sign-in; replacement/recovery policy remains open."""

from experiments.postgres213.migration_helpers import execute, allow_downgrade

revision = "p213_06"
down_revision = "p213_05"
branch_labels = None
depends_on = None


def upgrade():
    execute(
        """
      CREATE FUNCTION booking_core.protect_last_verified_link() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
      DECLARE enabled boolean; leaving boolean;
      BEGIN
        IF TG_OP='DELETE' THEN leaving:=true;
        ELSE leaving:=NOT NEW.is_active OR NEW.verified_at IS NULL; END IF;
        IF OLD.is_active AND OLD.verified_at IS NOT NULL AND leaving THEN
          SELECT is_active INTO enabled FROM booking_core.user_profiles WHERE id=OLD.profile_id FOR UPDATE;
          IF enabled AND NOT EXISTS(SELECT 1 FROM booking_core.channel_links WHERE profile_id=OLD.profile_id
             AND id<>OLD.id AND is_active AND verified_at IS NOT NULL) THEN
            RAISE EXCEPTION 'Last verified sign-in method' USING ERRCODE='23514';
          END IF;
        END IF;
        IF TG_OP='DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
      END $$""",
        """CREATE TRIGGER protect_last_verified_link BEFORE DELETE OR UPDATE OF is_active,verified_at
        ON booking_core.channel_links FOR EACH ROW EXECUTE FUNCTION booking_core.protect_last_verified_link()""",
    )


def downgrade():
    allow_downgrade()
    execute(
        "DROP TRIGGER protect_last_verified_link ON booking_core.channel_links",
        "DROP FUNCTION booking_core.protect_last_verified_link()",
    )
