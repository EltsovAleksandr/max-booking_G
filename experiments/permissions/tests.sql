BEGIN;
CREATE OR REPLACE FUNCTION pg_temp.rev(org bigint) RETURNS bigint LANGUAGE sql AS $$
    SELECT revision FROM pg_temp.tmp_organizations WHERE id=org
$$;
-- =====================================================================
-- MAX Booking, задача 2.7: SQL-прототип разграничения прав
-- Файл: org_permissions_tests.sql
--
-- Автоматизированные тесты модели. Всё в одной транзакции, завершение —
-- ROLLBACK: постоянные объекты не создаются. Негативные тесты сверяют
-- ожидаемый SQLSTATE (конвенция проекта), произвольная ошибка не считается
-- успехом. Сводка в конце — fail-fast: любой ok=FALSE роняет прогон.
-- =====================================================================

CREATE TEMP TABLE tmp_org_perm_test_log (
    test_id       text,
    scenario      text,
    expected      text,
    expected_code text,
    actual        text,
    ok            boolean
);

-- Негативная проверка: операция обязана упасть с ожидаемым SQLSTATE.
CREATE OR REPLACE FUNCTION pg_temp.op_expect_error(
    p_id text, p_scenario text, p_expected_code text,
    p_attempted text, p_fn text)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    EXECUTE p_fn;
    INSERT INTO pg_temp.tmp_org_perm_test_log
        VALUES (p_id, p_scenario, p_expected_code, p_expected_code,
                'no error raised', FALSE);
EXCEPTION WHEN others THEN
    INSERT INTO pg_temp.tmp_org_perm_test_log
        VALUES (p_id, p_scenario, p_expected_code, p_expected_code,
                SQLSTATE || ' | ' || SQLERRM, SQLSTATE = p_expected_code);
END $$;

-- Позитивная проверка: произвольное выражение должно быть TRUE.
CREATE OR REPLACE FUNCTION pg_temp.op_expect(
    p_id text, p_scenario text, p_ok boolean, p_actual text)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO pg_temp.tmp_org_perm_test_log
        VALUES (p_id, p_scenario, 'true', NULL, p_actual, COALESCE(p_ok, FALSE));
END $$;

-- Сводка эффективных прав одной строкой:
-- owner|active|scope|clients|services|slots|payments|refunds|limit
CREATE OR REPLACE FUNCTION pg_temp.op_eff(p_org bigint, p_profile bigint)
RETURNS text LANGUAGE plpgsql AS $$
DECLARE
    eff record;
BEGIN
    SELECT * INTO eff FROM pg_temp.org_effective_permissions(p_profile,p_org,p_profile);
    RETURN format('%s|%s|%s|%s|%s|%s|%s|%s|%s',
        CASE WHEN eff.o_is_owner THEN 'true' ELSE 'false' END,
        CASE WHEN eff.o_is_active_member THEN 'true' ELSE 'false' END,
        eff.o_schedule_scope,
        CASE WHEN eff.o_view_clients THEN 'true' ELSE 'false' END,
        CASE WHEN eff.o_view_services THEN 'true' ELSE 'false' END,
        CASE WHEN eff.o_open_slots THEN 'true' ELSE 'false' END,
        CASE WHEN eff.o_correct_payments THEN 'true' ELSE 'false' END,
        CASE WHEN eff.o_refunds_grant THEN 'true' ELSE 'false' END,
        COALESCE(eff.o_discount_limit::text, 'NULL'));
END $$;

-- Фикстура: 5 профилей (владелец, совладелец, два сотрудника, посторонний),
-- активная организация, два владельца.
CREATE OR REPLACE FUNCTION pg_temp.op_fixture(p_suffix text)
RETURNS TABLE (o_org bigint, o_owner bigint, o_worker bigint, o_worker2 bigint,
               o_coowner bigint, o_other bigint)
LANGUAGE plpgsql AS $$
DECLARE
    v_org    bigint;
    v_owner  bigint;
    v_worker bigint;
    v_worker2 bigint;
    v_coowner bigint;
    v_other  bigint;
BEGIN
    INSERT INTO pg_temp.tmp_user_profiles(display_name)
        VALUES ('Владелец ' || p_suffix) RETURNING id INTO v_owner;
    INSERT INTO pg_temp.tmp_user_profiles(display_name)
        VALUES ('Совладелец ' || p_suffix) RETURNING id INTO v_coowner;
    INSERT INTO pg_temp.tmp_user_profiles(display_name)
        VALUES ('Сотрудник 1 ' || p_suffix) RETURNING id INTO v_worker;
    INSERT INTO pg_temp.tmp_user_profiles(display_name)
        VALUES ('Сотрудник 2 ' || p_suffix) RETURNING id INTO v_worker2;
    INSERT INTO pg_temp.tmp_user_profiles(display_name)
        VALUES ('Посторонний ' || p_suffix) RETURNING id INTO v_other;
    INSERT INTO pg_temp.tmp_organizations(name)
        VALUES ('Организация ' || p_suffix) RETURNING id INTO v_org;
    INSERT INTO pg_temp.tmp_organization_owners(organization_id, user_profile_id)
        VALUES (v_org, v_owner), (v_org, v_coowner);
    RETURN QUERY SELECT v_org, v_owner, v_worker, v_worker2, v_coowner, v_other;
END $$;

-- =====================================================================
-- Группа B: одно членство, несколько организаций, независимость
-- =====================================================================

-- B01. Одно членство: назначение и эффективные права
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T01');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, TRUE, TRUE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, 10::smallint);
    PERFORM pg_temp.op_expect('B01','назначенный сотрудник активен',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|true|own|true|true|true|false|false|10',
        pg_temp.op_eff(v_org, v_worker));
    PERFORM pg_temp.op_expect('B01','скидка до личного лимита разрешена',
        pg_temp.org_can_discount(v_owner, v_org, v_worker, 10::smallint), '10 ok');
    PERFORM pg_temp.op_expect('B01','скидка выше личного лимита запрещена',
        NOT pg_temp.org_can_discount(v_owner, v_org, v_worker, 11::smallint), '11 denied');
END $$;

-- B02. Один профиль — владелец двух организаций; сотрудник — член обеих.
-- Права по организациям независимы, отзыв в одной не затрагивает другую.
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_org2 bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T02');
    INSERT INTO pg_temp.tmp_organizations(name) VALUES ('Организация Б')
        RETURNING id INTO v_org2;
    INSERT INTO pg_temp.tmp_organization_owners(organization_id, user_profile_id)
        VALUES (v_org2, v_owner);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_add(v_owner, v_org2, pg_temp.rev(v_org2), v_worker);
    PERFORM pg_temp.org_member_disable(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.op_expect('B02','отзыв в А сохраняет членство в Б',
        pg_temp.op_eff(v_org2, v_worker) LIKE 'false|true|%',
        pg_temp.op_eff(v_org2, v_worker));
    PERFORM pg_temp.op_expect('B02','отзыв в А снимает права в А',
        pg_temp.op_eff(v_org, v_worker) = 'false|false|none|false|false|false|false|false|NULL',
        pg_temp.op_eff(v_org, v_worker));
END $$;

-- B03. Разные должности в двух организациях (один профиль — сотрудник обеих)
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_org2 bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T03');
    INSERT INTO pg_temp.tmp_organizations(name) VALUES ('Организация Б')
        RETURNING id INTO v_org2;
    INSERT INTO pg_temp.tmp_organization_owners(organization_id, user_profile_id)
        VALUES (v_org2, v_owner);
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, TRUE, TRUE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role);
    v_role := pg_temp.org_role_create(v_owner, v_org2, pg_temp.rev(v_org2), 'Управляющий'::text, 'org'::text,
        TRUE, TRUE, TRUE, TRUE, TRUE, 50::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org2, pg_temp.rev(v_org2), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org2, pg_temp.rev(v_org2), v_worker, v_role);
    PERFORM pg_temp.op_expect('B03','в А — собственная область',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|own|%', pg_temp.op_eff(v_org, v_worker));
    PERFORM pg_temp.op_expect('B03','в Б — область всей организации',
        pg_temp.op_eff(v_org2, v_worker) LIKE '%|org|true|true|true|true|true|50',
        pg_temp.op_eff(v_org2, v_worker));
END $$;

-- B04. Независимость разрешений: клиенты видны в А, скрыты в Б
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_org2 bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T04');
    INSERT INTO pg_temp.tmp_organizations(name) VALUES ('Организация Б')
        RETURNING id INTO v_org2;
    INSERT INTO pg_temp.tmp_organization_owners(organization_id, user_profile_id)
        VALUES (v_org2, v_owner);
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role);
    v_role := pg_temp.org_role_create(v_owner, v_org2, pg_temp.rev(v_org2), 'Наблюдатель'::text, 'none'::text,
        FALSE, TRUE, FALSE, FALSE, FALSE, 0::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org2, pg_temp.rev(v_org2), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org2, pg_temp.rev(v_org2), v_worker, v_role);
    PERFORM pg_temp.op_expect('B04','в А клиенты видны',
        pg_temp.org_can(v_owner, v_org, v_worker, 'clients.view'), 'clients A true');
    PERFORM pg_temp.op_expect('B04','в Б клиенты скрыты',
        NOT pg_temp.org_can(v_owner, v_org2, v_worker, 'clients.view'), 'clients B false');
END $$;

-- B05. Независимость лимитов скидки по организациям
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_org2 bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T05');
    INSERT INTO pg_temp.tmp_organizations(name) VALUES ('Организация Б')
        RETURNING id INTO v_org2;
    INSERT INTO pg_temp.tmp_organization_owners(organization_id, user_profile_id)
        VALUES (v_org2, v_owner);
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, 10::smallint);
    v_role := pg_temp.org_role_create(v_owner, v_org2, pg_temp.rev(v_org2), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 50::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org2, pg_temp.rev(v_org2), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org2, pg_temp.rev(v_org2), v_worker, v_role, 40::smallint);
    PERFORM pg_temp.op_expect('B05','в А лимит 10',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|10', pg_temp.op_eff(v_org, v_worker));
    PERFORM pg_temp.op_expect('B05','в Б лимит 40',
        pg_temp.op_eff(v_org2, v_worker) LIKE '%|40', pg_temp.op_eff(v_org2, v_worker));
END $$;

-- B06. Профиль и клиентская история сохраняются после отключения
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T06');
    INSERT INTO pg_temp.tmp_client_visits(organization_id, client_profile_id, note)
        VALUES (v_org, v_worker, 'визит 1'), (v_org, v_worker, 'визит 2');
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_disable(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.op_expect('B06','профиль существует',
        (SELECT count(*) = 1 FROM pg_temp.tmp_user_profiles WHERE id = v_worker),
        'profile kept');
    PERFORM pg_temp.op_expect('B06','клиентская история сохранена',
        (SELECT count(*) = 2 FROM pg_temp.tmp_client_visits WHERE client_profile_id = v_worker),
        'history kept');
    PERFORM pg_temp.op_expect('B06','членство-строка снята, но существует',
        (SELECT count(*) = 1 FROM pg_temp.tmp_org_memberships
          WHERE organization_id = v_org AND user_profile_id = v_worker AND status = 'removed'),
        'membership row kept');
END $$;

-- B07. Отзыв в организации А сохраняет полномочия в Б
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_org2 bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T07');
    INSERT INTO pg_temp.tmp_organizations(name) VALUES ('Организация Б')
        RETURNING id INTO v_org2;
    INSERT INTO pg_temp.tmp_organization_owners(organization_id, user_profile_id)
        VALUES (v_org2, v_owner);
    v_role := pg_temp.org_role_create(v_owner, v_org2, pg_temp.rev(v_org2), 'Мастер'::text, 'own'::text,
        TRUE, TRUE, TRUE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_add(v_owner, v_org2, pg_temp.rev(v_org2), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org2, pg_temp.rev(v_org2), v_worker, v_role);
    PERFORM pg_temp.org_member_disable(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.op_expect('B07','в Б права остались',
        pg_temp.org_can(v_owner, v_org2, v_worker, 'clients.view')
        AND pg_temp.org_can(v_owner, v_org2, v_worker, 'schedule.view'),
        'B rights kept');
END $$;

-- B08. После отключения прежняя сессия не даёт полномочий
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T08');
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_disable(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.op_expect('B08','снятое членство — пустые права',
        pg_temp.op_eff(v_org, v_worker) = 'false|false|none|false|false|false|false|false|NULL',
        pg_temp.op_eff(v_org, v_worker));
END $$;

-- B09. Повторное назначение снятого: наследует максимум должности (40)
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T09');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, TRUE, TRUE, FALSE, FALSE, 40::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, 20::smallint);
    PERFORM pg_temp.org_member_disable(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role);
    PERFORM pg_temp.op_expect('B09','повторно назначен, личный наследует 40',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|40', pg_temp.op_eff(v_org, v_worker));
END $$;

-- B10. Назначение должности другой организации отклоняется
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_org2 bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T10');
    INSERT INTO pg_temp.tmp_organizations(name) VALUES ('Организация Б')
        RETURNING id INTO v_org2;
    INSERT INTO pg_temp.tmp_organization_owners(organization_id, user_profile_id)
        VALUES (v_org2, v_owner);
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org2, pg_temp.rev(v_org2), v_worker);
    v_sql := format('SELECT pg_temp.org_member_assign(%s, %s, pg_temp.rev(%2$s), %s, %s)',
                    v_owner, v_org2, v_worker, v_role);
    PERFORM pg_temp.op_expect_error('B10','роль чужой организации', '23503',
        'role of A assigned in B', v_sql);
END $$;

-- B11. Действие нечлена организации: ошибка P0002
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T11');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    v_sql := format('SELECT pg_temp.org_member_assign(%s, %s, pg_temp.rev(%2$s), %s, %s)',
                    v_owner, v_org, v_other, v_role);
    PERFORM pg_temp.op_expect_error('B11','назначение нечлену', 'P0002',
        'not a member', v_sql);
END $$;

-- B12. Повторное членство отклоняется (PK)
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T12');
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    v_sql := format('SELECT pg_temp.org_member_add(%s, %s, pg_temp.rev(%2$s), %s)', v_owner, v_org, v_worker);
    PERFORM pg_temp.op_expect_error('B12','повторное добавление', '23505',
        'duplicate membership', v_sql);
END $$;

-- B13. Статус членства вне списка — CHECK
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T13');
    v_sql := format('INSERT INTO pg_temp.tmp_org_memberships(organization_id, user_profile_id, status) VALUES (%s, %s, %L)',
                    v_org, v_worker, 'frozen');
    PERFORM pg_temp.op_expect_error('B13','статус frozen', '23514',
        'CHECK status', v_sql);
END $$;

-- B14. Обязательные поля членства: NULL статус → 23502
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T14');
    v_sql := format('INSERT INTO pg_temp.tmp_org_memberships(organization_id, user_profile_id, status) VALUES (%s, %s, NULL)',
                    v_org, v_worker);
    PERFORM pg_temp.op_expect_error('B14','NULL статус', '23502',
        'NOT NULL status', v_sql);
END $$;

-- B15. NULL личного лимита — наследование должностного
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T15');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 25::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, NULL);
    PERFORM pg_temp.op_expect('B15','эффективный лимит 25 при NULL личного',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|25', 'inherits 25');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Наблюдатель'::text, 'none'::text,
        FALSE, FALSE, FALSE, FALSE, FALSE, 0::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker2);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker2, v_role);
    PERFORM pg_temp.op_expect('B15','максимум 0 -> эффективный 0',
        pg_temp.op_eff(v_org, v_worker2) LIKE '%|0', 'max 0 -> 0');
END $$;

-- B16. Дубли названия должности в одной организации (без учёта регистра)
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T16');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    v_sql := format('SELECT pg_temp.org_role_create(%s, %s, pg_temp.rev(%2$s), %L::text, %L::text, FALSE, FALSE, FALSE, FALSE, FALSE, 20::smallint)',
                    v_owner, v_org, 'МАСТЕР', 'none');
    PERFORM pg_temp.op_expect_error('B16','дубликат названия', '23505',
        'unique lower(name)', v_sql);
END $$;

-- B17. Подрезка личных лимитов у обоих сотрудников при снижении максимума
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T17');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker2);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, 20::smallint);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker2, v_role, 30::smallint);
    -- изменение разрешений той же роли при снижении лимита
    PERFORM pg_temp.org_role_update(v_owner, v_org, pg_temp.rev(v_org), v_role, 'own'::text,
        FALSE, FALSE, FALSE, FALSE, FALSE, 10::smallint);
    PERFORM pg_temp.op_expect('B17','личный 20 подрезан до 10',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|10', pg_temp.op_eff(v_org, v_worker));
    PERFORM pg_temp.op_expect('B17','личный 30 подрезан до 10',
        pg_temp.op_eff(v_org, v_worker2) LIKE '%|10', pg_temp.op_eff(v_org, v_worker2));
END $$;

-- B18. Снижение 20 -> 5: превышающий личный 20 подрезан до 5
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T18');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 20::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, 20::smallint);
    PERFORM pg_temp.org_role_update(v_owner, v_org, pg_temp.rev(v_org), v_role, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 5::smallint);
    PERFORM pg_temp.op_expect('B18','личный 5 после снижения',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|5', pg_temp.op_eff(v_org, v_worker));
END $$;

-- B19. Личный лимит 0: скидки нет
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T19');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, 0::smallint);
    PERFORM pg_temp.op_expect('B19','личный 0: скидки нет',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|0'
        AND NOT pg_temp.org_can_discount(v_owner, v_org, v_worker, 1::smallint),
        'discount denied at 0');
END $$;

-- B20. Явное снятие личного лимита — наследование максимума должности
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T20');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 45::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, 10::smallint);
    PERFORM pg_temp.org_member_clear_limit(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.op_expect('B20','наследование 45 после снятия',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|45', pg_temp.op_eff(v_org, v_worker));
END $$;

-- =====================================================================
-- Группа P: области расписания, проверка полномочий инициатора
-- =====================================================================

-- P21. scope own: свой мастер виден, чужой скрыт
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_s1 bigint; v_s2 bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T21');
    INSERT INTO pg_temp.tmp_staff(organization_id, user_profile_id, is_active)
        VALUES (v_org, v_worker, TRUE) RETURNING id INTO v_s1;
    INSERT INTO pg_temp.tmp_staff(organization_id, user_profile_id, is_active)
        VALUES (v_org, v_worker2, TRUE) RETURNING id INTO v_s2;
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role);
    PERFORM pg_temp.op_expect('P21','own: видит своё расписание',
        pg_temp.org_visible_schedule(v_owner, v_org, v_worker, v_s1) = TRUE,
        'own staff visible');
    PERFORM pg_temp.op_expect('P21','own: не видит чужое расписание',
        pg_temp.org_visible_schedule(v_owner, v_org, v_worker, v_s2) = FALSE,
        'other staff hidden');
END $$;

-- P22. scope org: все активные мастера организации видны
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_s1 bigint; v_s3 bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T22');
    INSERT INTO pg_temp.tmp_staff(organization_id, user_profile_id, is_active)
        VALUES (v_org, v_worker, TRUE) RETURNING id INTO v_s1;
    INSERT INTO pg_temp.tmp_staff(organization_id, user_profile_id, is_active)
        VALUES (v_org, v_other, TRUE) RETURNING id INTO v_s3;
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Администратор'::text, 'org'::text,
        TRUE, TRUE, TRUE, TRUE, TRUE, 50::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role);
    PERFORM pg_temp.op_expect('P22','org: видит своего мастера',
        pg_temp.org_visible_schedule(v_owner, v_org, v_worker, v_s1) = TRUE,
        'own staff visible');
    PERFORM pg_temp.op_expect('P22','org: видит чужого мастера',
        pg_temp.org_visible_schedule(v_owner, v_org, v_worker, v_s3) = TRUE,
        'other staff visible');
END $$;

-- P23. scope none: расписание скрыто
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_s1 bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T23');
    INSERT INTO pg_temp.tmp_staff(organization_id, user_profile_id, is_active)
        VALUES (v_org, v_worker, TRUE) RETURNING id INTO v_s1;
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Наблюдатель'::text, 'none'::text,
        FALSE, TRUE, FALSE, FALSE, FALSE, 0::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role);
    PERFORM pg_temp.op_expect('P23','none: расписание скрыто',
        pg_temp.org_visible_schedule(v_owner, v_org, v_worker, v_s1) = FALSE,
        'schedule hidden');
END $$;

-- P24. Без клиенты.view клиенты скрыты; владелец видит всегда
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T24');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Наблюдатель'::text, 'none'::text,
        FALSE, TRUE, FALSE, FALSE, FALSE, 0::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role);
    PERFORM pg_temp.op_expect('P24','сотрудник без клиенты.view не видит клиентов',
        NOT pg_temp.org_can(v_owner, v_org, v_worker, 'clients.view'),
        'clients hidden for staff');
    PERFORM pg_temp.op_expect('P24','владелец видит клиентов',
        pg_temp.org_can(v_owner, v_org, v_owner, 'clients.view'),
        'clients visible for owner');
END $$;

-- P25. slots.open при scope none отклоняется на операции (23514)
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T25');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    v_sql := format('SELECT pg_temp.org_role_update(%s, %s, pg_temp.rev(%2$s), %s, %L::text, TRUE, FALSE, TRUE, FALSE, FALSE, 30::smallint)',
                    v_owner, v_org, v_role, 'none');
    PERFORM pg_temp.op_expect_error('P25','slots.open при none', '23514',
        'none excludes slots.open', v_sql);
END $$;

-- P26. Нечлен не создаёт должность и не добавляет сотрудников (42501)
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T26');
    v_sql := format('SELECT pg_temp.org_role_create(%s, %s, pg_temp.rev(%2$s), %L::text, %L::text, TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint)',
                    v_other, v_org, 'Захват', 'own');
    PERFORM pg_temp.op_expect_error('P26','нечлен создаёт должность', '42501',
        'not an owner', v_sql);
    v_sql := format('SELECT pg_temp.org_member_add(%s, %s, pg_temp.rev(%2$s), %s)', v_other, v_org, v_worker);
    PERFORM pg_temp.op_expect_error('P26','нечлен добавляет сотрудника', '42501',
        'not an owner', v_sql);
END $$;

-- P27. Владение не создаётся должностью: владелец с должностью
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T27');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Администратор'::text, 'org'::text,
        TRUE, TRUE, TRUE, TRUE, TRUE, 50::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_owner);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_owner, v_role);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role);
    PERFORM pg_temp.op_expect('P27','назначенный владелец не «сделан» должностью',
        pg_temp.op_eff(v_org, v_owner) = 'true|true|org|true|true|true|true|true|100',
        pg_temp.op_eff(v_org, v_owner));
    PERFORM pg_temp.op_expect('P27','обычный сотрудник с максимальной должностью — не владелец',
        pg_temp.op_eff(v_org, v_worker) LIKE 'false|true|org|true|true|true|true|true|50',
        pg_temp.op_eff(v_org, v_worker));
END $$;

-- P28. Совладелец выполняет операции наравне с владельцем
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T28');
    v_role := pg_temp.org_role_create(v_coowner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_coowner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_coowner, v_org, pg_temp.rev(v_org), v_worker, v_role, 5::smallint);
    PERFORM pg_temp.op_expect('P28','совладелец назначил сотрудника с личным 5',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|5', pg_temp.op_eff(v_org, v_worker));
END $$;

-- =====================================================================
-- Группа D: журнал, атомарность, смена должности, список организаций
-- =====================================================================

-- D29. Журнал: последовательность операций записана полностью
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T29');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, 10::smallint);
    PERFORM pg_temp.org_member_set_limit(v_owner, v_org, pg_temp.rev(v_org), v_worker, 20::smallint);
    PERFORM pg_temp.org_member_clear_limit(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_disable(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.op_expect('D29','журнал: added, assigned, limit_set, limit_cleared, disabled',
        (SELECT count(*) = 5
           FROM pg_temp.tmp_org_assignment_history
          WHERE organization_id = v_org AND user_profile_id = v_worker),
        'history rows = 5');
    PERFORM pg_temp.op_expect('D29','виды событий ровно пять',
        (SELECT count(DISTINCT event) = 5
           FROM pg_temp.tmp_org_assignment_history
          WHERE organization_id = v_org AND user_profile_id = v_worker),
        'distinct events = 5');
END $$;

-- D30. Откат при ошибке: отклонённая установка лимита не меняет состояние
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T30');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, 10::smallint);
    BEGIN
        PERFORM pg_temp.org_member_set_limit(v_owner, v_org, pg_temp.rev(v_org), v_worker, 60::smallint);
        RAISE EXCEPTION 'D30 expected 23514 but succeeded';
    EXCEPTION WHEN others THEN
        IF SQLSTATE <> '23514' THEN RAISE; END IF;
    END;
    PERFORM pg_temp.op_expect('D30','личный лимит не изменился (10)',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|10', pg_temp.op_eff(v_org, v_worker));
    PERFORM pg_temp.op_expect('D30','журнал без limit_set от отклонённой операции',
        (SELECT count(*) = 0 FROM pg_temp.tmp_org_assignment_history
          WHERE organization_id = v_org AND user_profile_id = v_worker
            AND event = 'limit_set' AND new_personal_limit = 60),
        'no rejected history row');
END $$;

-- D31. Отклонённое изменение должности не меняет роль
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T31');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    BEGIN
        PERFORM pg_temp.org_role_update(v_owner, v_org, pg_temp.rev(v_org), v_role, 'none'::text,
            TRUE, FALSE, TRUE, FALSE, FALSE, 30::smallint);
        RAISE EXCEPTION 'D31 expected 23514 but succeeded';
    EXCEPTION WHEN others THEN
        IF SQLSTATE <> '23514' THEN RAISE; END IF;
    END;
    PERFORM pg_temp.op_expect('D31','роль не изменилась (scope own, лимит 30)',
        pg_temp.op_eff(v_org, (SELECT user_profile_id FROM pg_temp.tmp_org_assignments
                                WHERE organization_id = v_org LIMIT 1)) LIKE '%|own|%|30'
        OR (SELECT schedule_scope = 'own' AND discount_limit = 30
              FROM pg_temp.tmp_org_roles WHERE id = v_role),
        'role unchanged');
END $$;

-- D32. Смена должности: личный предел переносится с подрезкой до нового максимума
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role1 bigint; v_role2 bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T32');
    v_role1 := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Старший'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 20::smallint);
    v_role2 := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 10::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role1, 15::smallint);
    -- операция переносит предел без подсказки приложения
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role2);
    PERFORM pg_temp.op_expect('D32','смена на меньший максимум: личный 10',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|10', pg_temp.op_eff(v_org, v_worker));
    -- смена обратно на больший максимум: личный 10 сохраняется
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role1);
    PERFORM pg_temp.op_expect('D32','смена на больший максимум: личный 10 сохранён',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|10', pg_temp.op_eff(v_org, v_worker));
END $$;

-- D33. Список организаций: обе в списке, после отключения организация исчезает
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_org2 bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('T33');
    INSERT INTO pg_temp.tmp_organizations(name) VALUES ('Организация Б')
        RETURNING id INTO v_org2;
    INSERT INTO pg_temp.tmp_organization_owners(organization_id, user_profile_id)
        VALUES (v_org2, v_owner);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_add(v_owner, v_org2, pg_temp.rev(v_org2), v_worker);
    PERFORM pg_temp.op_expect('D33','обе организации в списке',
        (SELECT count(*) = 2 FROM pg_temp.org_profile_organizations(v_worker)),
        'two orgs');
    PERFORM pg_temp.org_member_disable(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.op_expect('D33','осталась только вторая организация',
        (SELECT array_agg(o_organization_id) = ARRAY[v_org2]
           FROM pg_temp.org_profile_organizations(v_worker)), 'only B');
END $$;

-- =====================================================================
-- Группа N: границы значений, негативные проверки SQLSTATE
-- =====================================================================

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N34');
    v_sql := format('SELECT pg_temp.org_role_create(%s, %s, pg_temp.rev(%2$s), %L::text, %L::text, TRUE, FALSE, FALSE, FALSE, FALSE, 101::smallint)',
                    v_owner, v_org, 'N34', 'own');
    PERFORM pg_temp.op_expect_error('N34','скидка должности 101', '22023',
        'limit > 100', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N35');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    v_sql := format('INSERT INTO pg_temp.tmp_org_roles(organization_id, name, schedule_scope, discount_limit) VALUES (%s, %L, %L, 101)',
                    v_org, 'Прямой101', 'own');
    PERFORM pg_temp.op_expect_error('N35','прямой INSERT со скидкой 101', '23514',
        'CHECK limit', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N36');
    v_sql := format('INSERT INTO pg_temp.tmp_org_roles(organization_id, name, schedule_scope, discount_limit) VALUES (%s, %L, %L, -1)',
                    v_org, 'Минус', 'own');
    PERFORM pg_temp.op_expect_error('N36','скидка должности −1', '23514',
        'CHECK limit', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N37');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    v_sql := format('SELECT pg_temp.org_member_assign(%s, %s, pg_temp.rev(%2$s), %s, %s, 101::smallint)',
                    v_owner, v_org, v_worker, v_role);
    PERFORM pg_temp.op_expect_error('N37','личный лимит 101 при назначении', '22023',
        'personal > 100', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N38');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    v_sql := format('SELECT pg_temp.org_member_assign(%s, %s, pg_temp.rev(%2$s), %s, %s, 35::smallint)',
                    v_owner, v_org, v_worker, v_role);
    PERFORM pg_temp.op_expect_error('N38','личный выше должностного при назначении', '23514',
        'personal > role max', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N39');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, 10::smallint);
    v_sql := format('SELECT pg_temp.org_member_set_limit(%s, %s, pg_temp.rev(%2$s), %s, 101::smallint)',
                    v_owner, v_org, v_worker);
    PERFORM pg_temp.op_expect_error('N39','личный лимит 101 через set_limit', '22023',
        'personal > 100', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N40');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, 10::smallint);
    v_sql := format('SELECT pg_temp.org_member_set_limit(%s, %s, pg_temp.rev(%2$s), %s, 35::smallint)',
                    v_owner, v_org, v_worker);
    PERFORM pg_temp.op_expect_error('N40','личный выше должностного через set_limit', '23514',
        'personal > role max', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N41');
    v_sql := format('SELECT pg_temp.org_role_create(%s, %s, pg_temp.rev(%2$s), %L::text, %L::text, TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint)',
                    v_owner, v_org, 'N41', 'banana');
    PERFORM pg_temp.op_expect_error('N41','недопустимая область расписания', '22023',
        'bad scope', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N42');
    v_sql := format('SELECT pg_temp.org_role_create(%s, %s, pg_temp.rev(%2$s), %L::text, %L::text, TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint)',
                    v_owner, v_org, repeat('х', 50), 'own');
    PERFORM pg_temp.op_expect_error('N42','название должности 50 символов', '22023',
        'name > 48', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N43');
    v_sql := format('SELECT pg_temp.org_role_create(%s, %s, pg_temp.rev(%2$s), %L::text, %L::text, TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint)',
                    v_owner, v_org, '   ', 'own');
    PERFORM pg_temp.op_expect_error('N43','пустое название должности', '22023',
        'empty name', v_sql);
END $$;

-- N44. Reserved-имена не блокируются CHECK — решение прототипа,
-- зафиксировано в README.md
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N44');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'владелец'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.op_expect('N44','reserved-имя проходит как обычное (решение прототипа)',
        v_role IS NOT NULL, 'reserved name allowed, no CHECK');
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N45');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    v_sql := format('SELECT pg_temp.org_member_add(%s, %s, pg_temp.rev(%2$s), 999999)', v_owner, v_org);
    PERFORM pg_temp.op_expect_error('N45','несуществующий профиль при добавлении', 'P0002',
        'profile not found', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N46');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    UPDATE pg_temp.tmp_user_profiles SET disabled_at = clock_timestamp()
     WHERE id = v_worker;
    v_sql := format('SELECT pg_temp.org_member_add(%s, %s, pg_temp.rev(%2$s), %s)', v_owner, v_org, v_worker);
    PERFORM pg_temp.op_expect_error('N46','отключённый профиль при добавлении', 'P0002',
        'profile disabled', v_sql);
    v_sql := format('SELECT pg_temp.org_member_assign(%s, %s, pg_temp.rev(%2$s), %s, %s)',
                    v_owner, v_org, v_worker, v_role);
    PERFORM pg_temp.op_expect_error('N46','отключённый профиль при назначении', 'P0002',
        'profile disabled', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N47');
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_disable(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    v_sql := format('SELECT pg_temp.org_member_disable(%s, %s, pg_temp.rev(%2$s), %s)', v_owner, v_org, v_worker);
    PERFORM pg_temp.op_expect_error('N47','повторное отключение', '22023',
        'already disabled', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N48');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 40::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, 10::smallint);
    PERFORM pg_temp.org_member_disable(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    v_sql := format('SELECT pg_temp.org_member_assign(%s, %s, pg_temp.rev(%2$s), %s, %s, 10::smallint)',
                    v_owner, v_org, v_worker, v_role);
    PERFORM pg_temp.op_expect_error('N48','повторное назначение с личным лимитом', '23514',
        'reassign with limit', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N49');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    v_sql := format('SELECT pg_temp.org_member_set_limit(%s, %s, pg_temp.rev(%2$s), %s, 10::smallint)',
                    v_owner, v_org, v_worker);
    PERFORM pg_temp.op_expect_error('N49','set_limit без назначения', 'P0002',
        'no assignment', v_sql);
    v_sql := format('SELECT pg_temp.org_member_clear_limit(%s, %s, pg_temp.rev(%2$s), %s)',
                    v_owner, v_org, v_worker);
    PERFORM pg_temp.op_expect_error('N50','clear_limit без назначения', 'P0002',
        'no assignment', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N51');
    v_sql := format('SELECT pg_temp.org_can(%s, %s, %s, %L)',
                    v_owner, v_org, v_owner, 'sales.view');
    PERFORM pg_temp.op_expect_error('N51','неизвестное действие org_can', '22023',
        'unknown action', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N52');
    v_sql := format('SELECT pg_temp.org_can_discount(%s, %s, %s, NULL::smallint)',
                    v_owner, v_org, v_owner);
    PERFORM pg_temp.op_expect_error('N52','NULL запрошенной скидки', '22023',
        'NULL discount', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N53');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role);
    PERFORM pg_temp.org_member_disable(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    v_sql := format('INSERT INTO pg_temp.tmp_org_assignments(organization_id, user_profile_id, role_id, personal_discount_limit) VALUES (%s, %s, %s, NULL)',
                    v_org, v_worker, v_role);
    PERFORM pg_temp.op_expect_error('N53','прямой INSERT назначения для снятого', '55006',
        'membership removed', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N54');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    UPDATE pg_temp.tmp_organizations SET is_active = FALSE WHERE id = v_org;
    v_sql := format('SELECT pg_temp.org_member_assign(%s, %s, pg_temp.rev(%2$s), %s, %s)',
                    v_owner, v_org, v_worker, v_role);
    PERFORM pg_temp.op_expect_error('N54','назначение в неактивной организации', '55006',
        'org not active', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N55');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    v_sql := format('INSERT INTO pg_temp.tmp_org_role_permissions(role_id, organization_id, permission_key) VALUES (%s, %s, %L)',
                    v_role, v_org + 1, 'services.view');
    PERFORM pg_temp.op_expect_error('N55','FK несовместимой организации', '23503',
        'wrong org for permission', v_sql);
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N56');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    v_sql := format('INSERT INTO pg_temp.tmp_org_role_permissions(role_id, organization_id, permission_key) VALUES (%s, %s, %L)',
                    v_role, v_org, 'sales.view');
    PERFORM pg_temp.op_expect_error('N56','неизвестный ключ разрешения', '23514',
        'CHECK permission_key', v_sql);
END $$;

-- N57. Одно имя должности в двух организациях допустимо
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_org2 bigint; v_r1 bigint; v_r2 bigint;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N57');
    INSERT INTO pg_temp.tmp_organizations(name) VALUES ('Организация Б')
        RETURNING id INTO v_org2;
    INSERT INTO pg_temp.tmp_organization_owners(organization_id, user_profile_id)
        VALUES (v_org2, v_owner);
    v_r1 := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    v_r2 := pg_temp.org_role_create(v_owner, v_org2, pg_temp.rev(v_org2), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.op_expect('N57','одно имя в двух организациях',
        v_r1 <> v_r2, 'same name in two orgs allowed');
END $$;

DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_sql text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('N58');
    v_sql := format('INSERT INTO pg_temp.tmp_org_memberships(organization_id, user_profile_id, status, removed_at) VALUES (%s, %s, %L, NULL)',
                    v_org, v_worker, 'removed');
    PERFORM pg_temp.op_expect_error('N58','removed без removed_at', '23514',
        'CHECK removed_at', v_sql);
    v_sql := format('INSERT INTO pg_temp.tmp_org_memberships(organization_id, user_profile_id, status, removed_at) VALUES (%s, %s, %L, clock_timestamp())',
                    v_org, v_worker, 'active');
    PERFORM pg_temp.op_expect_error('N58','active с removed_at', '23514',
        'CHECK removed_at', v_sql);
END $$;

-- =====================================================================
-- Группа M: матрица 101x102 и последовательность смен лимитов
-- =====================================================================

-- M59. Матрица 101x102 = 10302 комбинаций: должностной лимит 0..100,
-- личный NULL/0..100. Правила: personal > role -> отклонение (23514);
-- personal = NULL -> наследование; иначе effective = personal.
DO $$
DECLARE
    v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
    v_worker2 bigint; v_other bigint;
    v_role_limit smallint; v_personal smallint;
    v_role bigint;
    v_done integer := 0;
    v_eff smallint; v_expected smallint;
    v_rejected boolean;
BEGIN
    FOR v_role_limit IN 0..100 LOOP
        SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
          FROM pg_temp.op_fixture('M59');
        PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
        v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Матрица'||v_role_limit, 'own'::text,
            TRUE, FALSE, FALSE, FALSE, FALSE, v_role_limit::smallint);
        FOR v_personal IN 0..100 LOOP
            IF v_personal > v_role_limit THEN
                -- Отклонение: проверяем через операцию, исключение ловим.
                v_rejected := FALSE;
                BEGIN
                    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, v_personal::smallint);
                EXCEPTION WHEN others THEN
                    v_rejected := (SQLSTATE = '23514');
                END;
                IF NOT v_rejected THEN
                    RAISE EXCEPTION 'M59: personal % role % was not rejected',
                        v_personal, v_role_limit;
                END IF;
                v_done := v_done + 1;
            ELSE
                BEGIN
                    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, v_personal::smallint);
                EXCEPTION WHEN others THEN
                    RAISE EXCEPTION 'M59: personal % role % rejected: %',
                        v_personal, v_role_limit, SQLSTATE;
                END;
                v_expected := COALESCE(v_personal, v_role_limit)::smallint;
                SELECT o_discount_limit INTO v_eff
                  FROM pg_temp.org_effective_permissions(v_worker,v_org,v_worker);
                IF v_eff IS DISTINCT FROM v_expected THEN
                    RAISE EXCEPTION 'M59: expected % got % (personal % role %)',
                        v_expected, v_eff, v_personal, v_role_limit;
                END IF;
                v_done := v_done + 1;
            END IF;
        END LOOP;
        -- NULL-личный: наследование должностного лимита
        BEGIN
            PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, NULL);
        EXCEPTION WHEN others THEN
            RAISE EXCEPTION 'M59: NULL rejected (role %): %', v_role_limit, SQLSTATE;
        END;
        SELECT o_discount_limit INTO v_eff
          FROM pg_temp.org_effective_permissions(v_worker,v_org,v_worker);
        IF v_eff IS DISTINCT FROM v_role_limit THEN
            RAISE EXCEPTION 'M59: NULL case expected % got %', v_role_limit, v_eff;
        END IF;
        v_done := v_done + 1;
    END LOOP;
    PERFORM pg_temp.op_expect('M59','матрица 101x102 = 10302 комбинаций',
        v_done = 10302, format('done=%s', v_done));
END $$;

-- M60. Последовательность должностных максимумов 30->5->50->0->100:
-- личный 20 подрезается до 5, при максимуме 0 личный 0, при максимуме 100
-- личный 0 сохраняется, снятие возвращает наследование 100.
DO $$
DECLARE v_org bigint; v_owner bigint; v_coowner bigint; v_worker bigint;
        v_worker2 bigint; v_other bigint; v_role bigint; v_eff text;
BEGIN
    SELECT * INTO v_org, v_owner, v_worker, v_worker2, v_coowner, v_other
      FROM pg_temp.op_fixture('M60');
    v_role := pg_temp.org_role_create(v_owner, v_org, pg_temp.rev(v_org), 'Мастер'::text, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 30::smallint);
    PERFORM pg_temp.org_member_add(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.org_member_assign(v_owner, v_org, pg_temp.rev(v_org), v_worker, v_role, 20::smallint);
    PERFORM pg_temp.op_expect('M60','личный 20 при максимуме 30',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|20', pg_temp.op_eff(v_org, v_worker));
    PERFORM pg_temp.org_role_update(v_owner, v_org, pg_temp.rev(v_org), v_role, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 5::smallint);
    PERFORM pg_temp.op_expect('M60','подрезка до 5',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|5', pg_temp.op_eff(v_org, v_worker));
    PERFORM pg_temp.org_role_update(v_owner, v_org, pg_temp.rev(v_org), v_role, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 50::smallint);
    PERFORM pg_temp.op_expect('M60','повышение до 50: личный остаётся 5',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|5', pg_temp.op_eff(v_org, v_worker));
    PERFORM pg_temp.org_role_update(v_owner, v_org, pg_temp.rev(v_org), v_role, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 0::smallint);
    PERFORM pg_temp.op_expect('M60','максимум 0: личный 0',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|0', pg_temp.op_eff(v_org, v_worker));
    PERFORM pg_temp.org_role_update(v_owner, v_org, pg_temp.rev(v_org), v_role, 'own'::text,
        TRUE, FALSE, FALSE, FALSE, FALSE, 100::smallint);
    PERFORM pg_temp.op_expect('M60','максимум 100: личный 0 сохраняется',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|0', pg_temp.op_eff(v_org, v_worker));
    PERFORM pg_temp.org_member_clear_limit(v_owner, v_org, pg_temp.rev(v_org), v_worker);
    PERFORM pg_temp.op_expect('M60','снятие: наследование 100',
        pg_temp.op_eff(v_org, v_worker) LIKE '%|100', pg_temp.op_eff(v_org, v_worker));
END $$;


DO $$
DECLARE
    org bigint; owner_id bigint; a bigint; b bigint; deputy bigint; stranger bigint;
    org2 bigint; x bigint; y bigint; z bigint; other_role bigint; stale bigint;
BEGIN
    SELECT * INTO org,owner_id,a,b,deputy,stranger FROM pg_temp.op_fixture('Regression');
    INSERT INTO pg_temp.tmp_organizations(name) VALUES ('Second') RETURNING id INTO org2;
    INSERT INTO pg_temp.tmp_organization_owners(organization_id,user_profile_id) VALUES(org2,owner_id);
    x:=pg_temp.org_role_create(owner_id,org,0,'Первый','own',true,true,true,false,false,30::smallint);
    y:=pg_temp.org_role_create(owner_id,org,1,'Второй','org',true,true,true,false,false,50::smallint);
    z:=pg_temp.org_role_create(owner_id,org,2,'Третий','none',false,false,false,false,false,60::smallint);
    other_role:=pg_temp.org_role_create(owner_id,org2,0,'Первый','org',true,true,true,false,false,50::smallint);
    PERFORM pg_temp.org_member_add(owner_id,org2,1,a);
    PERFORM pg_temp.org_member_assign(owner_id,org2,2,a,other_role,40::smallint);
    PERFORM pg_temp.org_member_add(owner_id,org,3,a);
    PERFORM pg_temp.org_member_add(owner_id,org,4,b);
    PERFORM pg_temp.org_member_add(owner_id,org,5,stranger);
    PERFORM pg_temp.org_member_assign(owner_id,org,6,a,x,20::smallint);
    PERFORM pg_temp.org_member_assign(owner_id,org,7,b,y,25::smallint);
    PERFORM pg_temp.org_member_assign(owner_id,org,8,stranger,z,55::smallint);
    stale:=pg_temp.rev(org);
    PERFORM pg_temp.org_role_update(deputy,org,stale,x,'own',true,true,true,false,false,5::smallint);
    PERFORM pg_temp.op_expect('R01','isolation',
        pg_temp.op_eff(org,a) LIKE '%|5' AND pg_temp.op_eff(org,b) LIKE '%|25'
        AND pg_temp.op_eff(org,stranger) LIKE '%|55' AND pg_temp.op_eff(org2,a) LIKE '%|40','caps');
    PERFORM pg_temp.op_expect('R02','automatic audit',
        (SELECT count(*)=1 FROM pg_temp.tmp_org_assignment_history WHERE organization_id=org
         AND event='limit_set' AND actor_profile_id=deputy AND role_id=x
         AND old_personal_limit=20 AND new_personal_limit=5 AND user_profile_id=a),'history');
    PERFORM pg_temp.op_expect_error('R03','stale','40001','',format(
        'SELECT pg_temp.org_member_disable(%s,%s,%s,%s)',owner_id,org,stale,a));
    PERFORM pg_temp.op_expect_error('R04','direct cap','23514','',format(
        'UPDATE pg_temp.tmp_org_assignments SET personal_discount_limit=6 WHERE role_id=%s',x));
    PERFORM pg_temp.op_expect_error('R05','direct role','23514','',format(
        'UPDATE pg_temp.tmp_org_roles SET discount_limit=4 WHERE id=%s',x));
    PERFORM pg_temp.op_expect_error('R06','history edit','42501','','UPDATE pg_temp.tmp_org_assignment_history SET event=event');
    PERFORM pg_temp.op_expect_error('R07','history deletion','42501','','DELETE FROM pg_temp.tmp_org_assignment_history');
    PERFORM pg_temp.op_expect_error('R08','history truncate','42501','','TRUNCATE pg_temp.tmp_org_assignment_history');
    PERFORM pg_temp.op_expect('R09','actor',
        NOT pg_temp.org_can(a,org,owner_id,'payments.correct')
        AND NOT pg_temp.org_can_discount(a,org,b,20::smallint),'denied');
    PERFORM pg_temp.op_expect('R10','unicode',
        pg_temp.op_canonical_role_name(U&'  Пер\200Bвыи\0306  ')= 'Первый','NFC');
    UPDATE pg_temp.tmp_user_profiles SET disabled_at=now() WHERE id=owner_id;
    PERFORM pg_temp.op_expect('R11','disabled owner',
        NOT pg_temp.org_can(owner_id,org,owner_id,'clients.view')
        AND NOT EXISTS(SELECT FROM pg_temp.org_profile_organizations(owner_id)),'denied');
    PERFORM pg_temp.op_expect_error('R12','disabled actor','42501','',format(
        'SELECT pg_temp.org_member_disable(%s,%s,10,%s)',owner_id,org,a));
    UPDATE pg_temp.tmp_organizations SET is_active=false WHERE id=org;
    PERFORM pg_temp.op_expect('R13','inactive organization',
        NOT pg_temp.org_can(a,org,a,'clients.view') AND pg_temp.org_can(a,org2,a,'clients.view'),'isolated');
END $$;

DO $$
DECLARE
    org bigint; boss bigint; worker bigint; other bigint; deputy bigint; client bigint;
    role_key bigint; mine bigint; theirs bigint;
BEGIN
    SELECT * INTO org,boss,worker,other,deputy,client FROM pg_temp.op_fixture('Mask');
    INSERT INTO pg_temp.tmp_staff(organization_id,user_profile_id) VALUES(org,worker) RETURNING id INTO mine;
    INSERT INTO pg_temp.tmp_staff(organization_id,user_profile_id) VALUES(org,other) RETURNING id INTO theirs;
    INSERT INTO pg_temp.tmp_client_visits(organization_id,client_profile_id,staff_id,service_name,note)
        VALUES(org,client,mine,'A','private'),(org,client,theirs,'B','private');
    role_key:=pg_temp.org_role_create(boss,org,0,'Staff','own',false,true,false,false,false,0::smallint);
    PERFORM pg_temp.org_member_add(boss,org,1,worker);
    PERFORM pg_temp.org_member_assign(boss,org,2,worker,role_key);
    PERFORM pg_temp.op_expect('R14','own masked',
        (SELECT count(*)=1 AND bool_and(staff_id=mine AND client_label='Занято' AND service_name IS NULL)
         FROM pg_temp.org_schedule_rows(worker,org)),'redacted');
    PERFORM pg_temp.op_expect('R15','owner inspection',
        (SELECT count(*)=2 AND count(service_name)=2 FROM pg_temp.org_schedule_rows(boss,org))
        AND NOT EXISTS(SELECT FROM pg_temp.org_schedule_rows(other,org)),'filtered');
    PERFORM pg_temp.org_member_disable(boss,org,3,worker);
    PERFORM pg_temp.op_expect('R16','revoked',
        NOT EXISTS(SELECT FROM pg_temp.org_schedule_rows(worker,org))
        AND (SELECT count(*)=2 FROM pg_temp.tmp_client_visits WHERE organization_id=org),'preserved');
END $$;

CREATE OR REPLACE FUNCTION pg_temp.verify_log() RETURNS void LANGUAGE plpgsql AS $$
DECLARE failures text;
BEGIN
    SELECT string_agg(test_id||' '||scenario||' '||coalesce(actual,'NULL'), E'\n')
      INTO failures FROM pg_temp.tmp_org_perm_test_log WHERE ok IS NOT TRUE;
    IF failures IS NOT NULL OR EXISTS (
        SELECT FROM pg_temp.tmp_org_perm_test_log WHERE test_id IS NULL OR ok IS NOT TRUE
    ) OR (SELECT count(*) FROM pg_temp.tmp_org_perm_test_log)<>102
      OR EXISTS (
          SELECT (CASE WHEN n<=20 THEN 'B' WHEN n<=28 THEN 'P' WHEN n<=33 THEN 'D'
                       WHEN n<=58 THEN 'N' ELSE 'M' END)||lpad(n::text,2,'0')
            FROM generate_series(1,60) n
          UNION ALL SELECT 'R'||lpad(n::text,2,'0') FROM generate_series(1,16) n
          EXCEPT SELECT test_id FROM pg_temp.tmp_org_perm_test_log
      ) OR NOT EXISTS (
          SELECT FROM pg_temp.tmp_org_perm_test_log WHERE test_id='M59' AND actual='done=10302'
      ) THEN
        RAISE EXCEPTION 'Invalid test log: %',coalesce(failures,'missing cases') USING ERRCODE='P2701';
    END IF;
END $$;

DO $$
DECLARE mutation text;
BEGIN
    PERFORM pg_temp.verify_log();
    FOREACH mutation IN ARRAY ARRAY[
        'UPDATE pg_temp.tmp_org_perm_test_log SET ok=false WHERE test_id=''B01''',
        'UPDATE pg_temp.tmp_org_perm_test_log SET ok=NULL WHERE test_id=''N45''',
        'DELETE FROM pg_temp.tmp_org_perm_test_log WHERE test_id=''D32''',
        'UPDATE pg_temp.tmp_org_perm_test_log SET test_id=''P22'' WHERE test_id=''P21''',
        'UPDATE pg_temp.tmp_org_perm_test_log SET actual=''done=10301'' WHERE test_id=''M59'''
    ] LOOP
        BEGIN
            EXECUTE mutation;
            PERFORM pg_temp.verify_log();
            RAISE EXCEPTION 'Unexpected success: %', mutation;
        EXCEPTION WHEN SQLSTATE 'P2701' THEN NULL;
        END;
    END LOOP;
    PERFORM pg_temp.verify_log();
    RAISE NOTICE 'PASS 102 cases, 10302 discounts, 5 negative controls';
END $$;
ROLLBACK;
