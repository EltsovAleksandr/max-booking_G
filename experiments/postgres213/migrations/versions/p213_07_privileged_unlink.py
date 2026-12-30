"""Booking participants may be detached only by the explicit administrative variant."""

from experiments.postgres213.migration_helpers import execute, allow_downgrade

revision = "p213_07"
down_revision = "p213_06"
branch_labels = None
depends_on = None


def upgrade():
    execute("""CREATE OR REPLACE FUNCTION booking_core.booking_card_identity() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
        DECLARE linked bigint;
        BEGIN
          IF TG_OP='INSERT' THEN
            SELECT profile_id INTO linked FROM booking_core.client_cards
              WHERE organization_id=NEW.organization_id AND id=NEW.client_card_id FOR SHARE;
            IF NOT FOUND THEN
              RAISE EXCEPTION 'Card not in organization' USING ERRCODE='23503';
            END IF;
            IF linked IS DISTINCT FROM NEW.client_profile_id THEN
              RAISE EXCEPTION 'Visit participant differs from card at creation' USING ERRCODE='23514';
            END IF;
          ELSE
            -- Do not adopt a historical guest visit or switch its participant
            -- after a card link changes. Deletion experiment may null the link.
            IF NEW.organization_id IS DISTINCT FROM OLD.organization_id
               OR NEW.client_card_id IS DISTINCT FROM OLD.client_card_id
               OR (NEW.client_profile_id IS NOT NULL AND NEW.client_profile_id IS DISTINCT FROM OLD.client_profile_id)
               OR (NEW.client_profile_id IS DISTINCT FROM OLD.client_profile_id
                   AND NEW.client_profile_id IS NULL AND session_user<>'tp213_migrator')
            THEN RAISE EXCEPTION 'Visit identity immutable' USING ERRCODE='23514'; END IF;
          END IF;
          RETURN NEW;
        END $$""")


def downgrade():
    allow_downgrade()
    execute("""CREATE OR REPLACE FUNCTION booking_core.booking_card_identity() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
        DECLARE linked bigint;
        BEGIN
          IF TG_OP='INSERT' THEN
            SELECT profile_id INTO linked FROM booking_core.client_cards
              WHERE organization_id=NEW.organization_id AND id=NEW.client_card_id FOR SHARE;
            IF NOT FOUND THEN
              RAISE EXCEPTION 'Card not in organization' USING ERRCODE='23503';
            END IF;
            IF linked IS DISTINCT FROM NEW.client_profile_id THEN
              RAISE EXCEPTION 'Visit participant differs from card at creation' USING ERRCODE='23514';
            END IF;
          ELSE
            -- Do not adopt a historical guest visit or switch its participant
            -- after a card link changes. Deletion experiment may null the link.
            IF NEW.organization_id IS DISTINCT FROM OLD.organization_id
               OR NEW.client_card_id IS DISTINCT FROM OLD.client_card_id
               OR (NEW.client_profile_id IS NOT NULL AND NEW.client_profile_id IS DISTINCT FROM OLD.client_profile_id)
            THEN RAISE EXCEPTION 'Visit identity immutable' USING ERRCODE='23514'; END IF;
          END IF;
          RETURN NEW;
        END $$""")
