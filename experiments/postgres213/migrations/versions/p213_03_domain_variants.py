"""Experimental guest, ownership and deletion constraints; not production policy."""

from experiments.postgres213.migration_helpers import execute, allow_downgrade

revision = "p213_03"
down_revision = "p213_02"
branch_labels = None
depends_on = None


def upgrade():
    execute(
        "ALTER TABLE booking_core.bookings ADD CONSTRAINT fk_bookings_card_tenant FOREIGN KEY (organization_id,client_card_id) REFERENCES booking_core.client_cards (organization_id,id)",
        "ALTER TABLE booking_core.bookings DROP CONSTRAINT fk_bookings_organization_id_client_cards",
        "ALTER TABLE booking_core.bookings ALTER COLUMN client_profile_id DROP NOT NULL",
        "ALTER TABLE booking_core.booking_history ALTER COLUMN actor_profile_id DROP NOT NULL",
        "ALTER TABLE booking_core.audit_actions ALTER COLUMN actor_profile_id DROP NOT NULL",
        "CREATE INDEX ix_bookings_card_tenant ON booking_core.bookings (organization_id,client_card_id)",
        """
        CREATE FUNCTION booking_core.booking_card_identity() RETURNS trigger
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
        END $$""",
        """CREATE TRIGGER booking_card_identity BEFORE INSERT OR UPDATE OF organization_id,client_card_id,client_profile_id
           ON booking_core.bookings FOR EACH ROW EXECUTE FUNCTION booking_core.booking_card_identity()""",
        """
        CREATE FUNCTION booking_core.lock_owner_organization() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
        DECLARE oid bigint;
        BEGIN
          IF TG_OP='UPDATE' AND (OLD.organization_id IS DISTINCT FROM NEW.organization_id OR OLD.profile_id IS DISTINCT FROM NEW.profile_id) THEN
            RAISE EXCEPTION 'Ownership identity immutable' USING ERRCODE='23514';
          END IF;
          IF TG_OP='DELETE' THEN oid:=OLD.organization_id; ELSE oid:=NEW.organization_id; END IF;
          PERFORM 1 FROM booking_core.organizations WHERE id=oid FOR UPDATE;
          IF TG_OP='DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
        END $$""",
        """CREATE TRIGGER lock_owner_organization BEFORE INSERT OR UPDATE OR DELETE ON booking_core.organization_owners
          FOR EACH ROW EXECUTE FUNCTION booking_core.lock_owner_organization()""",
        """
        CREATE FUNCTION booking_core.check_primary_owner() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
        DECLARE oid bigint; active boolean; count_primary bigint;
        BEGIN
          IF TG_TABLE_NAME='organizations' THEN
            IF TG_OP='DELETE' THEN oid:=OLD.id; ELSE oid:=NEW.id; END IF;
          ELSE
            IF TG_OP='DELETE' THEN oid:=OLD.organization_id; ELSE oid:=NEW.organization_id; END IF;
          END IF;
          SELECT is_active INTO active FROM booking_core.organizations WHERE id=oid FOR UPDATE;
          IF NOT FOUND OR NOT active THEN RETURN NULL; END IF;
          SELECT count(*) INTO count_primary FROM booking_core.organization_owners
            WHERE organization_id=oid AND is_active AND is_primary;
          IF count_primary<>1 THEN
            RAISE EXCEPTION 'Active organization needs exactly one primary owner' USING ERRCODE='23514';
          END IF;
          RETURN NULL;
        END $$""",
        """CREATE CONSTRAINT TRIGGER organization_primary_commit AFTER INSERT OR UPDATE ON booking_core.organizations
          DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION booking_core.check_primary_owner()""",
        """CREATE CONSTRAINT TRIGGER owner_primary_commit AFTER INSERT OR UPDATE OR DELETE ON booking_core.organization_owners
          DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION booking_core.check_primary_owner()""",
        """
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM booking_core.organizations o WHERE o.is_active AND
              (SELECT count(*) FROM booking_core.organization_owners ow WHERE ow.organization_id=o.id AND ow.is_active AND ow.is_primary)<>1)
          THEN RAISE EXCEPTION 'Existing active organization lacks primary owner' USING ERRCODE='23514'; END IF;
        END $$""",
        """
        CREATE FUNCTION booking_core.exception_closed_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
        DECLARE oid bigint;
        BEGIN
          IF TG_OP='UPDATE' AND OLD.organization_id IS DISTINCT FROM NEW.organization_id THEN
            RAISE EXCEPTION 'Exception organization immutable' USING ERRCODE='23514';
          END IF;
          IF TG_OP='DELETE' THEN oid:=OLD.organization_id; ELSE oid:=NEW.organization_id; END IF;
          PERFORM 1 FROM booking_core.organizations WHERE id=oid FOR UPDATE;
          IF TG_OP='DELETE' THEN RETURN OLD; END IF;
          IF EXISTS(SELECT 1 FROM booking_core.schedule_exceptions e
            WHERE e.organization_id=NEW.organization_id AND e.staff_id=NEW.staff_id
            AND e.local_date=NEW.local_date AND e.id IS DISTINCT FROM NEW.id
            AND (e.kind='closed' OR NEW.kind='closed')) THEN
            RAISE EXCEPTION 'Closed date cannot contain intervals' USING ERRCODE='23514';
          END IF;
          RETURN NEW;
        END $$""",
        """CREATE TRIGGER exception_closed_guard BEFORE INSERT OR UPDATE OR DELETE ON booking_core.schedule_exceptions
          FOR EACH ROW EXECUTE FUNCTION booking_core.exception_closed_guard()""",
        """
        DO $$ BEGIN
          IF EXISTS(SELECT 1 FROM booking_core.schedule_exceptions GROUP BY organization_id,staff_id,local_date
             HAVING bool_or(kind='closed') AND count(*)>1)
          THEN RAISE EXCEPTION 'Existing mixed closed date' USING ERRCODE='23514'; END IF;
        END $$""",
    )


def downgrade():
    allow_downgrade()
    # Restoring stronger old NOT NULL/triple FK never deletes rows or fabricates
    # profiles; refuses if populated data cannot be represented in baseline.
    execute(
        "DROP TRIGGER exception_closed_guard ON booking_core.schedule_exceptions",
        "DROP FUNCTION booking_core.exception_closed_guard()",
        "DROP TRIGGER owner_primary_commit ON booking_core.organization_owners",
        "DROP TRIGGER organization_primary_commit ON booking_core.organizations",
        "DROP FUNCTION booking_core.check_primary_owner()",
        "DROP TRIGGER lock_owner_organization ON booking_core.organization_owners",
        "DROP FUNCTION booking_core.lock_owner_organization()",
        "DROP TRIGGER booking_card_identity ON booking_core.bookings",
        "DROP FUNCTION booking_core.booking_card_identity()",
        "DROP INDEX booking_core.ix_bookings_card_tenant",
        "ALTER TABLE booking_core.audit_actions ALTER COLUMN actor_profile_id SET NOT NULL",
        "ALTER TABLE booking_core.booking_history ALTER COLUMN actor_profile_id SET NOT NULL",
        "ALTER TABLE booking_core.bookings ALTER COLUMN client_profile_id SET NOT NULL",
        "ALTER TABLE booking_core.bookings ADD CONSTRAINT fk_bookings_organization_id_client_cards FOREIGN KEY (organization_id,client_card_id,client_profile_id) REFERENCES booking_core.client_cards (organization_id,id,profile_id)",
        "ALTER TABLE booking_core.bookings DROP CONSTRAINT fk_bookings_card_tenant",
    )
