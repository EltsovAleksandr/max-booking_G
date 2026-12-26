-- =====================================================================
-- MAX Booking, задача 2.7: SQL-прототип разграничения прав
-- Файл: org_permissions_operations.sql
--
-- Операции + служебные проверки. Все функции SECURITY INVOKER
-- (никаких SECURITY DEFINER), все объекты в pg_temp. Инициатор (актор)
-- всегда приходит параметром: в рабочей системе он берётся из серверной
-- сессии, а не из клиентского ввода (см. docs/accounts.md).
-- Конвенция негативных кодов: SQLSTATE сверяется тестами (fail-fast).
-- =====================================================================

-- Внутренняя проверка: инициатор — владелец (основной или совладелец)
-- активной организации. Владение — отдельная модель, не должность.
CREATE OR REPLACE FUNCTION pg_temp.op_require_owner(p_actor bigint, p_org bigint, p_revision bigint)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    v_active boolean;
BEGIN
    SELECT is_active INTO v_active FROM pg_temp.tmp_organizations
     WHERE id = p_org FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Organization not found' USING ERRCODE = 'P0002';
    END IF;
    IF NOT v_active THEN
        RAISE EXCEPTION 'Organization is not active' USING ERRCODE = '55006';
    END IF;
    PERFORM 1 FROM pg_temp.tmp_organization_owners w
      JOIN pg_temp.tmp_user_profiles u ON u.id=w.user_profile_id
     WHERE w.organization_id=p_org AND u.id=p_actor AND u.disabled_at IS NULL FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Actor is not an owner of the organization'
            USING ERRCODE = '42501';
    END IF;
    UPDATE pg_temp.tmp_organizations SET revision=revision+1
     WHERE id=p_org AND revision=p_revision;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Stale organization revision' USING ERRCODE='40001';
    END IF;
END $$;

CREATE OR REPLACE FUNCTION pg_temp.op_canonical_role_name(p_name text)
RETURNS text LANGUAGE plpgsql AS $$
BEGIN
    IF p_name IS NULL THEN
        RETURN NULL;
    END IF;
    -- Unicode Cf and whitespace, generated from Python 15.0.0.
    RETURN normalize(btrim(regexp_replace(translate(p_name,
        U&'\00AD\0600\0601\0602\0603\0604\0605\061C\06DD\070F\0890\0891\08E2\180E\200B\200C\200D\200E\200F\202A\202B\202C\202D\202E\2060\2061\2062\2063\2064\2066\2067\2068\2069\206A\206B\206C\206D\206E\206F\FEFF\FFF9\FFFA\FFFB\+0110BD\+0110CD\+013430\+013431\+013432\+013433\+013434\+013435\+013436\+013437\+013438\+013439\+01343A\+01343B\+01343C\+01343D\+01343E\+01343F\+01BCA0\+01BCA1\+01BCA2\+01BCA3\+01D173\+01D174\+01D175\+01D176\+01D177\+01D178\+01D179\+01D17A\+0E0001\+0E0020\+0E0021\+0E0022\+0E0023\+0E0024\+0E0025\+0E0026\+0E0027\+0E0028\+0E0029\+0E002A\+0E002B\+0E002C\+0E002D\+0E002E\+0E002F\+0E0030\+0E0031\+0E0032\+0E0033\+0E0034\+0E0035\+0E0036\+0E0037\+0E0038\+0E0039\+0E003A\+0E003B\+0E003C\+0E003D\+0E003E\+0E003F\+0E0040\+0E0041\+0E0042\+0E0043\+0E0044\+0E0045\+0E0046\+0E0047\+0E0048\+0E0049\+0E004A\+0E004B\+0E004C\+0E004D\+0E004E\+0E004F\+0E0050\+0E0051\+0E0052\+0E0053\+0E0054\+0E0055\+0E0056\+0E0057\+0E0058\+0E0059\+0E005A\+0E005B\+0E005C\+0E005D\+0E005E\+0E005F\+0E0060\+0E0061\+0E0062\+0E0063\+0E0064\+0E0065\+0E0066\+0E0067\+0E0068\+0E0069\+0E006A\+0E006B\+0E006C\+0E006D\+0E006E\+0E006F\+0E0070\+0E0071\+0E0072\+0E0073\+0E0074\+0E0075\+0E0076\+0E0077\+0E0078\+0E0079\+0E007A\+0E007B\+0E007C\+0E007D\+0E007E\+0E007F', ''), U&'[\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680\2000\2001\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000]+', ' ', 'g')), NFC);
END $$;

-- 1. Создание должности.
CREATE OR REPLACE FUNCTION pg_temp.org_role_create(
    p_actor bigint, p_org bigint, p_revision bigint, p_name text, p_scope text,
    p_view_clients boolean, p_view_services boolean, p_open_slots boolean,
    p_correct_payments boolean, p_refunds boolean, p_discount_limit smallint)
RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE
    v_id    bigint;
    v_name  text;
BEGIN
    PERFORM pg_temp.op_require_owner(p_actor, p_org, p_revision);
    v_name := pg_temp.op_canonical_role_name(p_name);
    IF length(p_name)>48 OR v_name IS NULL OR length(v_name) NOT BETWEEN 1 AND 48 THEN
        RAISE EXCEPTION 'Role name must be 1..48 characters'
            USING ERRCODE = '22023';
    END IF;
    -- Правило демо (docs/roles.md): без области расписания сотруднику не
    -- выдаются клиенты и окна записи. CHECK-таблица не может ссылаться на
    -- другую таблицу, поэтому проверяют операции (код 23514).
    IF p_scope NOT IN ('none','own','org') THEN
        RAISE EXCEPTION 'Unknown schedule scope' USING ERRCODE = '22023';
    END IF;
    IF p_scope = 'none' AND (p_view_clients OR p_open_slots) THEN
        RAISE EXCEPTION 'schedule_scope none excludes clients.view and slots.open'
            USING ERRCODE = '23514';
    END IF;
    IF p_discount_limit IS NULL OR p_discount_limit NOT BETWEEN 0 AND 100 THEN
        RAISE EXCEPTION 'Discount limit must be integer 0..100'
            USING ERRCODE = '22023';
    END IF;
    INSERT INTO pg_temp.tmp_org_roles(organization_id, name, schedule_scope, discount_limit)
        VALUES (p_org, v_name, p_scope, p_discount_limit)
        RETURNING id INTO v_id;
    INSERT INTO pg_temp.tmp_org_role_permissions(role_id, organization_id, permission_key)
        SELECT v_id, p_org, k
          FROM unnest(ARRAY['clients.view','services.view','slots.open',
                            'payments.correct','refunds.grant']) k
         WHERE (k = 'clients.view' AND p_view_clients)
            OR (k = 'services.view' AND p_view_services)
            OR (k = 'slots.open' AND p_open_slots)
            OR (k = 'payments.correct' AND p_correct_payments)
            OR (k = 'refunds.grant' AND p_refunds);
    PERFORM pg_temp.record_role(p_actor,p_org,v_id,'role.created',NULL);
    RETURN v_id;
END $$;

-- 2. Изменение разрешений и лимита должности.
-- Снижение лимита подрезает превышающие личные лимиты; повышение не
-- восстанавливает их (CHANGE-027). Валидация выполняется до изменения.
CREATE OR REPLACE FUNCTION pg_temp.org_role_update(
    p_actor bigint, p_org bigint, p_revision bigint, p_role bigint, p_scope text,
    p_view_clients boolean, p_view_services boolean, p_open_slots boolean,
    p_correct_payments boolean, p_refunds boolean, p_discount_limit smallint)
RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE
    v_id    bigint;
    previous_role jsonb;
BEGIN
    PERFORM pg_temp.op_require_owner(p_actor, p_org, p_revision);
    IF p_scope NOT IN ('none','own','org') THEN
        RAISE EXCEPTION 'Unknown schedule scope' USING ERRCODE = '22023';
    END IF;
    SELECT id INTO v_id FROM pg_temp.tmp_org_roles
     WHERE id = p_role AND organization_id = p_org
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Role not found in this organization'
            USING ERRCODE = '23503';
    END IF;
    -- Правило демо: без расписания нет клиентов и окон записи.
    IF p_scope = 'none' AND (p_view_clients OR p_open_slots) THEN
        RAISE EXCEPTION 'schedule_scope none excludes clients.view and slots.open'
            USING ERRCODE = '23514';
    END IF;
    IF p_discount_limit IS NULL OR p_discount_limit NOT BETWEEN 0 AND 100 THEN
        RAISE EXCEPTION 'Discount limit must be integer 0..100'
            USING ERRCODE = '22023';
    END IF;
    previous_role:=pg_temp.role_snapshot(p_org,v_id);
    -- Clamp and record only the assignments of this role before the FK cascade.
    WITH affected AS MATERIALIZED (
        SELECT user_profile_id, personal_discount_limit AS previous
          FROM pg_temp.tmp_org_assignments
         WHERE organization_id=p_org AND role_id=v_id
           AND personal_discount_limit>p_discount_limit
         ORDER BY user_profile_id FOR UPDATE
    ), changed AS (
        UPDATE pg_temp.tmp_org_assignments a SET personal_discount_limit=p_discount_limit
          FROM affected f WHERE a.organization_id=p_org AND a.role_id=v_id
           AND a.user_profile_id=f.user_profile_id
        RETURNING a.user_profile_id, f.previous
    )
    INSERT INTO pg_temp.tmp_org_assignment_history
        (organization_id,user_profile_id,event,role_id,old_role_id,old_personal_limit,new_personal_limit,actor_profile_id)
    SELECT p_org,user_profile_id,'limit_set',v_id,v_id,previous,p_discount_limit,p_actor FROM changed;
    UPDATE pg_temp.tmp_org_roles
       SET schedule_scope = p_scope,
           discount_limit = p_discount_limit
     WHERE id = v_id AND organization_id = p_org;
    DELETE FROM pg_temp.tmp_org_role_permissions
     WHERE role_id = v_id AND organization_id = p_org;
    INSERT INTO pg_temp.tmp_org_role_permissions(role_id, organization_id, permission_key)
        SELECT v_id, p_org, k
          FROM unnest(ARRAY['clients.view','services.view','slots.open',
                            'payments.correct','refunds.grant']) k
         WHERE (k = 'clients.view' AND p_view_clients)
            OR (k = 'services.view' AND p_view_services)
            OR (k = 'slots.open' AND p_open_slots)
            OR (k = 'payments.correct' AND p_correct_payments)
            OR (k = 'refunds.grant' AND p_refunds);
    PERFORM pg_temp.record_role(p_actor,p_org,v_id,'role.updated',previous_role);
    RETURN v_id;
END $$;

-- 3. Добавление сотрудника (членство без назначения).
CREATE OR REPLACE FUNCTION pg_temp.org_member_add(
    p_actor bigint, p_org bigint, p_revision bigint, p_profile bigint)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    v_disabled timestamptz;
BEGIN
    PERFORM pg_temp.op_require_owner(p_actor, p_org, p_revision);
    SELECT disabled_at INTO v_disabled FROM pg_temp.tmp_user_profiles
     WHERE id = p_profile FOR SHARE;
    IF NOT FOUND OR v_disabled IS NOT NULL THEN
        RAISE EXCEPTION 'Profile not found or disabled'
            USING ERRCODE = 'P0002';
    END IF;
    INSERT INTO pg_temp.tmp_org_memberships(organization_id, user_profile_id, status)
        VALUES (p_org, p_profile, 'active');
    INSERT INTO pg_temp.tmp_org_assignment_history
        (organization_id, user_profile_id, event, actor_profile_id)
        VALUES (p_org, p_profile, 'added', p_actor);
END $$;

-- 4. Reopening membership requires an explicit confirmation.
CREATE OR REPLACE FUNCTION pg_temp.org_member_assign(
    p_actor bigint, p_org bigint, p_revision bigint, p_profile bigint, p_role bigint,
    p_personal_limit smallint, p_confirm_return boolean DEFAULT false)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    v_locked_role record;
    v_membership record;
    v_disabled   timestamptz;
    v_event      text;
    prior_role bigint; prior_cap smallint;
BEGIN
    PERFORM pg_temp.op_require_owner(p_actor, p_org, p_revision);
    IF p_personal_limit IS NOT NULL AND
       p_personal_limit NOT BETWEEN 0 AND 100 THEN
        RAISE EXCEPTION 'Personal limit must be integer 0..100'
            USING ERRCODE = '22023';
    END IF;
    -- Блокировка строки должности: должность обязана принадлежать
    -- этой организации (составная FK ловит и чужую организацию).
    SELECT r.* INTO v_locked_role FROM pg_temp.tmp_org_roles r
     WHERE r.id = p_role AND r.organization_id = p_org
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Role not found in this organization'
            USING ERRCODE = '23503';
    END IF;
    IF p_personal_limit IS NOT NULL AND
       p_personal_limit > v_locked_role.discount_limit THEN
        RAISE EXCEPTION 'Personal limit exceeds role limit'
            USING ERRCODE = '23514';
    END IF;
    SELECT disabled_at INTO v_disabled FROM pg_temp.tmp_user_profiles
     WHERE id = p_profile FOR SHARE;
    IF NOT FOUND OR v_disabled IS NOT NULL THEN
        RAISE EXCEPTION 'Profile not found or disabled'
            USING ERRCODE = 'P0002';
    END IF;
    SELECT m.* INTO v_membership FROM pg_temp.tmp_org_memberships m
     WHERE m.organization_id = p_org AND m.user_profile_id = p_profile
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Member not found' USING ERRCODE = 'P0002';
    END IF;
    SELECT role_id,personal_discount_limit INTO prior_role,prior_cap
      FROM pg_temp.tmp_org_assignments WHERE organization_id=p_org AND user_profile_id=p_profile;
    IF v_membership.status = 'removed' THEN
        IF p_confirm_return IS NOT TRUE THEN
            RAISE EXCEPTION 'Confirm role and cap before reactivation' USING ERRCODE='23514';
        END IF;
        UPDATE pg_temp.tmp_org_memberships
           SET status = 'active', removed_at = NULL
         WHERE organization_id = p_org AND user_profile_id = p_profile;
        v_event := 'reassigned';
    ELSE
        v_event := CASE WHEN EXISTS (
            SELECT FROM pg_temp.tmp_org_assignments WHERE organization_id=p_org
             AND user_profile_id=p_profile AND role_id<>p_role
        ) THEN 'role_changed' ELSE 'assigned' END;
    END IF;
    INSERT INTO pg_temp.tmp_org_assignments
        (organization_id, user_profile_id, role_id, personal_discount_limit)
        VALUES (p_org, p_profile, p_role, p_personal_limit)
        ON CONFLICT (organization_id, user_profile_id) DO UPDATE
           SET role_id = EXCLUDED.role_id,
               personal_discount_limit = EXCLUDED.personal_discount_limit;
    INSERT INTO pg_temp.tmp_org_assignment_history
        (organization_id, user_profile_id, event, role_id,
         old_role_id,old_personal_limit,new_personal_limit,actor_profile_id)
        VALUES (p_org,p_profile,v_event,p_role,prior_role,prior_cap,p_personal_limit,p_actor);
END $$;

-- 5. Установка личного лимита скидки (в пределах максимума должности).
CREATE OR REPLACE FUNCTION pg_temp.org_member_set_limit(
    p_actor bigint, p_org bigint, p_revision bigint, p_profile bigint, p_limit smallint)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    v_locked record;
BEGIN
    PERFORM pg_temp.op_require_owner(p_actor, p_org, p_revision);
    IF p_limit IS NULL OR p_limit NOT BETWEEN 0 AND 100 THEN
        RAISE EXCEPTION 'Personal limit must be integer 0..100; NULL is cleared, not set'
            USING ERRCODE = '22023';
    END IF;
    SELECT a.personal_discount_limit, r.discount_limit AS role_max
      INTO v_locked
      FROM pg_temp.tmp_org_assignments a
      JOIN pg_temp.tmp_org_roles r
        ON r.id = a.role_id AND r.organization_id = a.organization_id
     WHERE a.organization_id = p_org AND a.user_profile_id = p_profile
     FOR UPDATE OF a;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Assignment not found' USING ERRCODE = 'P0002';
    END IF;
    IF p_limit > v_locked.role_max THEN
        RAISE EXCEPTION 'Personal limit exceeds role limit'
            USING ERRCODE = '23514';
    END IF;
    UPDATE pg_temp.tmp_org_assignments
       SET personal_discount_limit = p_limit
     WHERE organization_id = p_org AND user_profile_id = p_profile;
    INSERT INTO pg_temp.tmp_org_assignment_history
        (organization_id, user_profile_id, event, role_id,
         old_role_id, old_personal_limit, new_personal_limit, actor_profile_id)
      SELECT organization_id, user_profile_id, 'limit_set', role_id, role_id,
             v_locked.personal_discount_limit, p_limit, p_actor
        FROM pg_temp.tmp_org_assignments
       WHERE organization_id = p_org AND user_profile_id = p_profile;
END $$;

-- 6. Снятие личного лимита: возвращение к наследованию должности.
CREATE OR REPLACE FUNCTION pg_temp.org_member_clear_limit(
    p_actor bigint, p_org bigint, p_revision bigint, p_profile bigint)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    v_role bigint;
    previous smallint;
BEGIN
    PERFORM pg_temp.op_require_owner(p_actor, p_org, p_revision);
    SELECT role_id,personal_discount_limit INTO v_role,previous FROM pg_temp.tmp_org_assignments
     WHERE organization_id = p_org AND user_profile_id = p_profile
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Assignment not found' USING ERRCODE = 'P0002';
    END IF;
    UPDATE pg_temp.tmp_org_assignments
       SET personal_discount_limit = NULL
     WHERE organization_id = p_org AND user_profile_id = p_profile;
    INSERT INTO pg_temp.tmp_org_assignment_history
        (organization_id, user_profile_id, event, role_id,
         old_role_id, old_personal_limit, new_personal_limit, actor_profile_id)
        VALUES (p_org, p_profile, 'limit_cleared', v_role, v_role, previous, NULL, p_actor);
END $$;

-- 7. Отключение сотрудника. Триггер снимает назначение; профиль,
-- членство-строка (как removed) и клиентская история сохраняются.
CREATE OR REPLACE FUNCTION pg_temp.org_member_disable(
    p_actor bigint, p_org bigint, p_revision bigint, p_profile bigint)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    v_status text;
    prior_role bigint; prior_cap smallint;
BEGIN
    PERFORM pg_temp.op_require_owner(p_actor, p_org, p_revision);
    SELECT status INTO v_status FROM pg_temp.tmp_org_memberships
     WHERE organization_id = p_org AND user_profile_id = p_profile
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Member not found' USING ERRCODE = 'P0002';
    END IF;
    IF v_status = 'removed' THEN
        RAISE EXCEPTION 'Member already disabled' USING ERRCODE = '22023';
    END IF;
    SELECT role_id,personal_discount_limit INTO prior_role,prior_cap
      FROM pg_temp.tmp_org_assignments WHERE organization_id=p_org AND user_profile_id=p_profile;
    UPDATE pg_temp.tmp_org_memberships
       SET status = 'removed', removed_at = clock_timestamp()
     WHERE organization_id = p_org AND user_profile_id = p_profile;
    INSERT INTO pg_temp.tmp_org_assignment_history
        (organization_id,user_profile_id,event,actor_profile_id,old_role_id,old_personal_limit)
        VALUES (p_org,p_profile,'disabled',p_actor,prior_role,prior_cap);
END $$;

-- 8. Эффективные права профиля в организации. Владельцу — всё (org scope,
-- лимит 100); активному сотруднику — его должность и личный лимит;
-- нечлену или снятому — пусто.

-- Omitted limit preserves an active cap. Explicit NULL requests inheritance.
CREATE OR REPLACE FUNCTION pg_temp.org_member_assign(
    p_actor bigint, p_org bigint, p_revision bigint, p_profile bigint, p_role bigint)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE cap smallint;
BEGIN
    PERFORM 1 FROM pg_temp.tmp_organizations WHERE id=p_org FOR UPDATE;
    SELECT least(a.personal_discount_limit,r.discount_limit) INTO cap
      FROM pg_temp.tmp_org_assignments a
      JOIN pg_temp.tmp_org_roles r ON r.organization_id=a.organization_id AND r.id=p_role
     WHERE a.organization_id=p_org AND a.user_profile_id=p_profile
       AND a.personal_discount_limit IS NOT NULL;
    PERFORM pg_temp.org_member_assign(p_actor,p_org,p_revision,p_profile,p_role,cap);
END $$;

CREATE OR REPLACE FUNCTION pg_temp.org_effective_permissions(
    p_actor bigint, p_org bigint, p_profile bigint)
RETURNS TABLE (o_organization_id bigint, o_is_owner boolean, o_is_active_member boolean,
               o_schedule_scope text, o_view_clients boolean, o_view_services boolean,
               o_open_slots boolean, o_correct_payments boolean, o_refunds_grant boolean,
               o_discount_limit smallint) LANGUAGE plpgsql STABLE AS $$
DECLARE
    v_owner   boolean;
    v_member  text;
    v_scope   text;
    v_role_id bigint;
    v_role_max smallint;
    v_limit   smallint;
BEGIN
    IF NOT EXISTS (SELECT FROM pg_temp.tmp_user_profiles WHERE id=p_actor AND disabled_at IS NULL)
       OR NOT EXISTS (SELECT FROM pg_temp.tmp_user_profiles WHERE id=p_profile AND disabled_at IS NULL)
       OR NOT EXISTS (SELECT FROM pg_temp.tmp_organizations WHERE id=p_org AND is_active)
       OR (p_actor<>p_profile AND NOT EXISTS (
           SELECT FROM pg_temp.tmp_organization_owners
            WHERE organization_id=p_org AND user_profile_id=p_actor)) THEN
        RETURN QUERY SELECT p_org,FALSE,FALSE,'none'::text,FALSE,FALSE,FALSE,FALSE,FALSE,NULL::smallint;
        RETURN;
    END IF;
    SELECT EXISTS (
        SELECT 1 FROM pg_temp.tmp_organization_owners w
         WHERE w.organization_id = p_org AND w.user_profile_id = p_profile)
      INTO v_owner;
    SELECT m.status INTO v_member FROM pg_temp.tmp_org_memberships m
     WHERE m.organization_id = p_org AND m.user_profile_id = p_profile;
    IF v_owner THEN
        RETURN QUERY SELECT p_org, TRUE, coalesce(v_member='active',false), 'org'::text,
               TRUE, TRUE, TRUE, TRUE, TRUE, 100::smallint;
    ELSIF v_member = 'active' THEN
        SELECT a.role_id, r.schedule_scope, r.discount_limit,
               COALESCE(a.personal_discount_limit, r.discount_limit)
          INTO v_role_id, v_scope, v_role_max, v_limit
          FROM pg_temp.tmp_org_assignments a
          JOIN pg_temp.tmp_org_roles r
            ON r.id = a.role_id AND r.organization_id = a.organization_id
         WHERE a.organization_id = p_org AND a.user_profile_id = p_profile;
        RETURN QUERY SELECT p_org,
               FALSE,
               TRUE,
               COALESCE(v_scope, 'none'::text),
               EXISTS (SELECT 1 FROM pg_temp.tmp_org_role_permissions x
                        WHERE x.role_id = v_role_id AND x.permission_key = 'clients.view'),
               EXISTS (SELECT 1 FROM pg_temp.tmp_org_role_permissions x
                        WHERE x.role_id = v_role_id AND x.permission_key = 'services.view'),
               EXISTS (SELECT 1 FROM pg_temp.tmp_org_role_permissions x
                        WHERE x.role_id = v_role_id AND x.permission_key = 'slots.open'),
               EXISTS (SELECT 1 FROM pg_temp.tmp_org_role_permissions x
                        WHERE x.role_id = v_role_id AND x.permission_key = 'payments.correct'),
               EXISTS (SELECT 1 FROM pg_temp.tmp_org_role_permissions x
                        WHERE x.role_id = v_role_id AND x.permission_key = 'refunds.grant'),
               COALESCE(v_limit, v_role_max);
    ELSE
        RETURN QUERY SELECT p_org, FALSE, FALSE, 'none'::text,
               FALSE, FALSE, FALSE, FALSE, FALSE, NULL::smallint;
    END IF;
END $$;

-- 9. Проверка действия: FALSE при отсутствии права, ошибка только для
-- неизвестного действия (22023). Клиентский ввод не несёт полномочий.
CREATE OR REPLACE FUNCTION pg_temp.org_can(
    p_actor bigint, p_org bigint, p_profile bigint, p_action text)
RETURNS boolean LANGUAGE plpgsql STABLE AS $$
DECLARE
    eff record;
BEGIN
    IF p_action NOT IN ('schedule.view','clients.view','services.view',
                        'slots.open','payments.correct','refunds.grant') THEN
        RAISE EXCEPTION 'Unknown action: %', p_action USING ERRCODE = '22023';
    END IF;
    SELECT o_is_owner, o_is_active_member, o_schedule_scope, o_view_clients,
           o_view_services, o_open_slots, o_correct_payments, o_refunds_grant,
           o_discount_limit INTO eff
      FROM pg_temp.org_effective_permissions(p_actor, p_org, p_profile);
    IF eff.o_schedule_scope = 'none' AND
       (p_action = 'clients.view' OR p_action = 'slots.open') THEN
        RETURN FALSE;
    END IF;
    RETURN CASE p_action
        WHEN 'schedule.view'  THEN eff.o_schedule_scope <> 'none'
        WHEN 'clients.view'   THEN eff.o_view_clients
        WHEN 'services.view'  THEN eff.o_view_services
        WHEN 'slots.open'     THEN eff.o_open_slots
        WHEN 'payments.correct' THEN eff.o_correct_payments
        WHEN 'refunds.grant'  THEN eff.o_refunds_grant
        ELSE FALSE END;
END $$;

-- 10. Скидка: requested <= эффективного лимита (CHANGE-027).
CREATE OR REPLACE FUNCTION pg_temp.org_can_discount(
    p_actor bigint, p_org bigint, p_profile bigint, p_requested smallint)
RETURNS boolean LANGUAGE plpgsql STABLE AS $$
DECLARE
    eff record;
BEGIN
    IF p_requested IS NULL OR p_requested < 0 THEN
        RAISE EXCEPTION 'Requested discount must be integer 0..100'
            USING ERRCODE = '22023';
    END IF;
    SELECT o_is_owner, o_is_active_member, o_schedule_scope, o_view_clients,
           o_view_services, o_open_slots, o_correct_payments, o_refunds_grant,
           o_discount_limit INTO eff
      FROM pg_temp.org_effective_permissions(p_actor, p_org, p_profile);
    IF eff.o_discount_limit IS NULL THEN
        RETURN FALSE;
    END IF;
    RETURN p_requested BETWEEN 0 AND eff.o_discount_limit;
END $$;

-- 11. Список организаций профиля: владение или любое членство.
CREATE OR REPLACE FUNCTION pg_temp.org_profile_organizations(p_profile bigint)
RETURNS TABLE (o_organization_id bigint, o_org_name text, o_is_owner boolean,
               o_is_active_member boolean, o_schedule_scope text)
LANGUAGE plpgsql STABLE AS $$
BEGIN
    RETURN QUERY
        SELECT o.id,o.name,e.o_is_owner,e.o_is_active_member,e.o_schedule_scope
          FROM pg_temp.tmp_organizations o
          CROSS JOIN LATERAL pg_temp.org_effective_permissions(p_profile,o.id,p_profile) e
         WHERE e.o_is_owner OR e.o_is_active_member ORDER BY o.id;
END $$;

CREATE OR REPLACE FUNCTION pg_temp.org_visible_schedule(
    p_actor bigint, p_org bigint, p_profile bigint, p_staff_id bigint)
RETURNS boolean LANGUAGE plpgsql STABLE AS $$
DECLARE
    eff record;
BEGIN
    SELECT o_is_owner, o_is_active_member, o_schedule_scope, o_view_clients,
           o_view_services, o_open_slots, o_correct_payments, o_refunds_grant,
           o_discount_limit INTO eff
      FROM pg_temp.org_effective_permissions(p_actor, p_org, p_profile);
    IF eff.o_schedule_scope = 'org' THEN
        RETURN EXISTS (SELECT 1 FROM pg_temp.tmp_staff s
                        WHERE s.id = p_staff_id
                          AND s.organization_id = p_org
                          AND s.is_active);
    ELSIF eff.o_schedule_scope = 'own' THEN
        RETURN EXISTS (SELECT 1 FROM pg_temp.tmp_staff s
                        WHERE s.id = p_staff_id
                          AND s.organization_id = p_org
                          AND s.is_active
                          AND s.user_profile_id = p_profile);
    END IF;
    RETURN FALSE;
END $$;

-- Return only permitted data for the caller. Never expose the private note.
CREATE OR REPLACE FUNCTION pg_temp.org_schedule_rows(p_actor bigint,p_org bigint)
RETURNS TABLE (visit_id bigint, staff_id bigint, client_label text, service_name text)
LANGUAGE sql STABLE AS $$
    SELECT v.id,v.staff_id,
        CASE WHEN e.o_view_clients THEN u.display_name ELSE 'Занято' END,
        CASE WHEN e.o_view_clients AND e.o_view_services THEN v.service_name END
    FROM pg_temp.tmp_client_visits v
    JOIN pg_temp.tmp_user_profiles u ON u.id=v.client_profile_id
    CROSS JOIN pg_temp.org_effective_permissions(p_actor,p_org,p_actor) e
    WHERE v.organization_id=p_org
      AND pg_temp.org_visible_schedule(p_actor,p_org,p_actor,v.staff_id)
$$;

ALTER TABLE pg_temp.tmp_org_roles ADD CONSTRAINT reserved_role_name
CHECK (lower(pg_temp.op_canonical_role_name(name)) NOT IN
    ('владелец','основной владелец','совладелец','владелец платформы',
     'суперадминистратор','техническая поддержка платформы','super admin'));

CREATE OR REPLACE FUNCTION pg_temp.org_role_rename(
    actor bigint, org bigint, expected bigint, role_key bigint, new_name text)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE previous jsonb;
BEGIN
    PERFORM pg_temp.op_require_owner(actor,org,expected);
    previous:=pg_temp.role_snapshot(org,role_key);
    IF previous IS NULL THEN RAISE no_data_found; END IF;
    IF length(new_name)>48 OR new_name IS NULL THEN RAISE invalid_parameter_value; END IF;
    UPDATE pg_temp.tmp_org_roles SET name=pg_temp.op_canonical_role_name(new_name)
     WHERE organization_id=org AND id=role_key;
    PERFORM pg_temp.record_role(actor,org,role_key,'role.renamed',previous);
END $$;
