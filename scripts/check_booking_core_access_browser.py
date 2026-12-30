"""Real Chromium regression: access belongs to the selected staff, not last grant."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from datetime import date
from playwright.sync_api import sync_playwright, expect
from sqlalchemy import select, update
from backend.booking_core import schema as m
from backend.booking_core.audit_database import create_test_schema
from backend.booking_core.service import BookingCore, ident
from scripts.booking_core_preview import preview
from scripts.check_booking_core_browser import NOW, serve, login, must
from scripts.check_booking_core_audit_browser import info, choose, await_held

NAMES = ("Alpha", "Beta", "Gamma", "Delta", "Epsilon")


def memberships(engine):
    with engine.connect() as c:
        return {
            (r.organization_id, r.profile_id): (r.id, r.is_active)
            for r in c.execute(select(m.employees))
        }


def fixture(engine, owner, master):
    core = BookingCore(engine)
    with engine.begin() as c:
        people = [master] + [
            ident(c, m.profiles, display_name=name) for name in NAMES[1:]
        ]
        clients = [ident(c, m.profiles, display_name=f"Client {i}") for i in range(3)]
    result = []
    for i in range(3):
        org = core.create_organization(owner, f"Org {i + 1}", "Europe/Moscow", NOW)
        staff = [
            core.create_staff(owner, org, f"{name} {i + 1}", NOW, person)
            for name, person in zip(NAMES, people)
        ]
        service = core.create_service(owner, org, f"Service {i + 1}", 60, 200000, NOW)
        for j, sid in enumerate(staff):
            if (i, j) != (0, 0):
                core.grant_own_schedule(owner, org, sid, NOW)
            core.assign(owner, org, sid, service, NOW)
            core.set_weekly(owner, org, sid, [(6, 540, 1080)], NOW)
        result.append((org, staff, service))
    return core, people, clients, result


def select_staff(page, sid):
    page.locator("#staff").select_option(str(sid))


def run(browser, output, reproduce_only=False):
    engine, schema = create_test_schema()
    print("browser access schema=" + schema, flush=True)
    try:
        app, credentials, _ = preview(engine, lambda: NOW)
        ids = info(engine)
        core, people, clients, orgs = fixture(engine, ids["owner"], ids["master"])
        a, aa, _ = orgs[0]
        with serve(app) as url:
            one, two = browser.new_context(), browser.new_context()
            try:
                p, q = one.new_page(), two.new_page()
                for page in (p, q):
                    page.route(
                        "**/*",
                        lambda route: (
                            route.continue_()
                            if route.request.url.startswith(url + "/")
                            else route.abort()
                        ),
                    )
                    page.goto(url)
                    login(page, credentials["owner"])
                    choose(page, a)
                confirmations = []
                accept = True

                def confirm(dialog):
                    confirmations.append(dialog.message)
                    if accept:
                        dialog.accept()
                    else:
                        dialog.dismiss()

                p.on("dialog", confirm)
                q.on("dialog", lambda dialog: dialog.accept())
                select_staff(p, aa[0])
                must(p, "grant", "Мастер получил доступ к своему расписанию")
                before = memberships(engine)
                select_staff(p, aa[1])
                p.locator("#revoke").click()
                expect(p.locator("#message")).to_have_text("Доступ отозван")
                after = memberships(engine)
                print(
                    "ALPHA/BETA actual active:",
                    after[a, people[0]][1],
                    after[a, people[1]][1],
                    flush=True,
                )
                expected = dict(before)
                expected[a, people[1]] = (before[a, people[1]][0], False)
                assert after == expected, (
                    "wrong employee revoked in PostgreSQL (Alpha/Beta)"
                )
                assert confirmations and "Beta 1" in confirmations[-1]
                print("ALPHA/BETA regression PASS", flush=True)
                if reproduce_only:
                    return

                b, bb, bservice = orgs[1]
                cc, cs, cservice = orgs[2]
                expected_state = dict(after)

                def access(page, name, status="Доступ действует"):
                    expect(page.locator("#accessStatus")).to_have_text(
                        f"{name} · {status}"
                    )

                def do_revoke(page, name):
                    page.locator("#revoke").click()
                    access(page, name, "Доступ отозван")
                    expect(page.locator("#message")).to_have_text("Доступ отозван")

                def assert_revoke(org, index):
                    key = (org, people[index])
                    expected_state[key] = (expected_state[key][0], False)
                    assert memberships(engine) == expected_state, key

                # Rapid Alpha → Beta → Gamma and declined confirmation; the
                # authenticated read really comes from PostgreSQL, not a local grant.
                select_staff(p, aa[0])
                access(p, "Alpha 1")
                select_staff(p, aa[1])
                access(p, "Beta 1", "Доступ отозван")
                expect(p.locator("#revoke")).to_be_hidden()
                select_staff(p, aa[2])
                access(p, "Gamma 1")
                accept = False
                p.locator("#revoke").click()
                assert "Gamma 1" in confirmations[-1] and "Org 1" in confirmations[-1]
                assert memberships(engine) == expected_state
                accept = True

                # The preview deliberately does not persist credentials; enter
                # the same runtime-only credential after reload, then revoke.
                p.reload()
                login(p, credentials["owner"])
                choose(p, a)
                select_staff(p, aa[2])
                access(p, "Gamma 1")
                do_revoke(p, "Gamma 1")
                assert_revoke(a, 2)
                access(p, "Gamma 1", "Доступ отозван")

                login(p, credentials["customer"])
                choose(p, a)
                expect(p.locator("#ownerPanel")).to_be_hidden()
                expect(p.locator("#accessStatus")).to_have_text("")
                # No membership access response for either regular customers
                # or a master (even their own membership).
                for credential in (credentials["customer"], credentials["master"]):
                    response = one.request.get(
                        url + f"/api/v2/organizations/{a}/staff/{aa[0]}/access",
                        headers={"Authorization": "Bearer " + credential},
                    )
                    assert response.status == 403 and response.json() == {
                        "error": "forbidden"
                    }
                login(p, credentials["owner"])
                choose(p, a)
                select_staff(p, aa[3])
                access(p, "Delta 1")
                do_revoke(p, "Delta 1")
                assert_revoke(a, 3)

                # Same profile participates independently in all three orgs.
                choose(p, b)
                select_staff(p, bb[1])
                access(p, "Beta 2")  # Beta in A was revoked.
                do_revoke(p, "Beta 2")
                assert_revoke(b, 1)
                choose(p, cc)
                select_staff(p, cs[1])
                access(p, "Beta 3")
                print(
                    "RELOAD/LOGIN/ORG: declined confirmation; Gamma reload, Delta re-login, Beta 2 only",
                    flush=True,
                )

                # Delay the *actual successful GET response*, not merely the
                # request. Switch two times and then release it.
                held = []
                pattern = f"**/api/v2/organizations/{a}/staff/{aa[0]}/access"

                def hold_response(route):
                    response = route.fetch()
                    assert response.status == 200
                    held.append((route, response))

                p.route(pattern, hold_response)
                choose(p, a)
                select_staff(p, aa[0])
                await_held(p, held)
                select_staff(p, aa[1])
                access(p, "Beta 1", "Доступ отозван")
                select_staff(p, aa[4])
                access(p, "Epsilon 1")
                for route, response in held:
                    route.fulfill(response=response)
                held.clear()
                p.unroute(pattern, hold_response)
                p.wait_for_load_state("networkidle")
                access(p, "Epsilon 1")
                # Delay across organization switch, then across authentication.
                pattern = f"**/api/v2/organizations/{a}/staff/{aa[4]}/access"
                p.route(pattern, hold_response)
                p.locator("#refreshAccess").click()
                await_held(p, held)
                choose(p, b)
                select_staff(p, bb[2])
                access(p, "Gamma 2")
                for route, response in held:
                    route.fulfill(response=response)
                held.clear()
                p.unroute(pattern, hold_response)
                p.wait_for_load_state("networkidle")
                access(p, "Gamma 2")
                pattern = f"**/api/v2/organizations/{b}/staff/{bb[2]}/access"
                p.route(pattern, hold_response)
                p.locator("#refreshAccess").click()
                await_held(p, held)
                login(p, credentials["master"])
                for route, response in held:
                    route.fulfill(response=response)
                held.clear()
                p.unroute(pattern, hold_response)
                p.wait_for_load_state("networkidle")
                expect(p.locator("#ownerPanel")).to_be_hidden()
                expect(p.locator("#accessStatus")).to_have_text("")
                assert memberships(engine) == expected_state
                print("DELAYED_200: old staff/org/auth replies discarded", flush=True)

                # Both contexts hold the same real membership snapshot; the
                # first POST is delayed, the other commits. Repeat from the
                # first must be idempotent and audit exactly once.
                login(p, credentials["owner"])
                for page in (p, q):
                    choose(page, cc)
                    select_staff(page, cs[3])
                    access(page, "Delta 3")
                requests = []
                pattern = f"**/api/v2/organizations/{cc}/staff/{cs[3]}/revoke-access"

                def hold_write(route):
                    requests.append(route.request.post_data_json)
                    held.append(route)

                p.route(pattern, hold_write)
                p.locator("#revoke").evaluate("btn=>{btn.click();btn.click()}")
                await_held(p, held)
                assert len(requests) == 1
                assert requests[0] == {
                    "profile_id": people[3],
                    "member_id": expected_state[cc, people[3]][0],
                }
                do_revoke(q, "Delta 3")
                assert_revoke(cc, 3)
                held.pop().continue_()
                expect(p.locator("#message")).to_have_text("Доступ отозван")
                access(p, "Delta 3", "Доступ отозван")
                p.unroute(pattern, hold_write)
                assert memberships(engine) == expected_state
                print(
                    "TWO_CONTEXTS: racing revoke, double click, one transition",
                    flush=True,
                )

                # A pending revoke can outlive a round trip through another
                # organization. Re-read the current exact target after commit,
                # without displaying an old-context mutation notification.
                choose(p, b)
                select_staff(p, bb[4])
                access(p, "Epsilon 2")
                pattern = f"**/api/v2/organizations/{b}/staff/{bb[4]}/revoke-access"
                p.route(pattern, lambda route: held.append(route))
                p.locator("#revoke").click()
                await_held(p, held)
                choose(p, a)
                choose(p, b)
                select_staff(p, bb[4])
                access(p, "Epsilon 2")
                expect(p.locator("#revoke")).to_be_disabled()
                with p.expect_response(
                    lambda r: (
                        r.request.method == "POST" and r.url.endswith("/revoke-access")
                    )
                ) as waiting:
                    held.pop().continue_()
                assert waiting.value.status == 200
                p.unroute(pattern)
                access(p, "Epsilon 2", "Доступ отозван")
                assert_revoke(b, 4)
                print(
                    "DELAYED_REVOKE: org round trip refreshes exact target; no stale controls",
                    flush=True,
                )

                # Additional selection audit. The original assignment still
                # targets its captured staff, but cannot reset a later editor.
                choose(p, b)
                select_staff(p, bb[0])
                extra = core.create_service(
                    ids["owner"], b, "New service B", 60, 170000, NOW
                )
                p.locator("#refreshCatalog").click()
                expect(p.locator("#service option")).to_have_count(2)
                p.locator("#service").select_option(str(extra))
                pattern = f"**/api/v2/organizations/{b}/staff/{bb[0]}/services"
                p.route(pattern, lambda route: held.append(route))
                p.locator("#assign").click()
                await_held(p, held)
                select_staff(p, bb[2])
                p.locator("#day").fill("2027-01-02")
                must(p, "loadSchedule", "График открыт")
                with p.expect_response(
                    lambda r: (
                        r.request.method == "PUT"
                        and r.url.endswith(f"/staff/{bb[0]}/services")
                    )
                ) as waiting:
                    held.pop().continue_()
                assert waiting.value.status == 200
                p.unroute(pattern)
                expect(p.locator("#assign")).to_be_enabled()
                expect(p.locator("#saveSchedule")).to_be_enabled()
                with engine.connect() as c:
                    actual = (
                        c.execute(
                            select(m.assignments.c.staff_id).where(
                                m.assignments.c.organization_id == b,
                                m.assignments.c.service_id == extra,
                            )
                        )
                        .scalars()
                        .all()
                    )
                assert actual == [bb[0]]
                # The assignment bumped the version; explicitly update before editing.
                must(
                    p,
                    "refreshSchedule",
                    "Снимок обновлён, введённые значения сохранены",
                )
                p.locator("#from").fill("10:00")
                must(p, "saveSchedule", "График сохранён")
                with engine.connect() as c:
                    weekly = dict(
                        c.execute(
                            select(
                                m.schedule.c.staff_id, m.schedule.c.start_minute
                            ).where(
                                m.schedule.c.organization_id == b,
                                m.schedule.c.weekday == 6,
                            )
                        ).all()
                    )
                assert weekly == {sid: 600 if sid == bb[2] else 540 for sid in bb}

                must(p, "loadSchedule", "График открыт")
                select_staff(p, bb[3])
                expect(p.locator("#closeDay")).to_be_disabled()
                expect(p.locator("#saveSchedule")).to_be_disabled()
                select_staff(p, bb[2])
                must(p, "loadSchedule", "График открыт")
                must(p, "closeDay", "Исключения сохранены")
                with engine.connect() as c:
                    closed = c.execute(
                        select(m.exceptions.c.staff_id, m.exceptions.c.kind).where(
                            m.exceptions.c.organization_id == b
                        )
                    ).all()
                assert closed == [(bb[2], "closed")]
                must(p, "loadSchedule", "График открыт")
                must(p, "openDay", "Исключения сохранены")
                must(p, "loadSchedule", "График открыт")
                must(p, "saveException", "Исключения сохранены")
                with engine.connect() as c:
                    exceptions = c.execute(
                        select(m.exceptions.c.staff_id, m.exceptions.c.kind).where(
                            m.exceptions.c.organization_id == b
                        )
                    ).all()
                assert exceptions == [(bb[2], "block")]
                # Successful delayed schedule response after A→B→A must not
                # clear a newer editor for the same selected staff.
                must(p, "loadSchedule", "График открыт")
                p.locator("#from").fill("11:00")
                pattern = f"**/api/v2/organizations/{b}/staff/{bb[2]}/schedule"

                def hold_saved(route):
                    if route.request.method != "PUT":
                        return route.continue_()
                    response = route.fetch()
                    assert response.status == 200
                    held.append((route, response))

                p.route(pattern, hold_saved)
                p.locator("#saveSchedule").click()
                await_held(p, held)
                select_staff(p, bb[3])
                select_staff(p, bb[2])
                must(p, "loadSchedule", "График открыт")
                expect(p.locator("#from")).to_have_value("11:00")
                route, response = held.pop()
                route.fulfill(response=response)
                p.unroute(pattern, hold_saved)
                p.wait_for_load_state("networkidle")
                expect(p.locator("#saveSchedule")).to_be_enabled()
                expect(p.locator("#editorStatus")).to_contain_text("11:00–18:00")
                print(
                    "SELECTION: assignment, weekly, close/open/exception and delayed PUT isolated",
                    flush=True,
                )

                # Several client identities and the same employees across
                # organizations. Populate real visits using normal core APIs.
                for i, (oid, staff, service) in enumerate(orgs):
                    day = date(2027, 1, 2)
                    proposal = core.availability_offer(
                        clients[i], oid, staff[0], service, day, NOW
                    )
                    core.create_booking(
                        clients[i],
                        oid,
                        staff[0],
                        service,
                        proposal["starts"][0],
                        f"Fixture client {i + 1}",
                        None,
                        f"fixture-{i}",
                        NOW,
                        offer_token=proposal["offer"]["token"],
                    )
                login(p, credentials["customer"])
                choose(p, b)
                select_staff(p, bb[4])
                p.locator("#service").select_option(str(bservice))
                p.locator("#availability").click()
                expect(p.locator("#offerDetails")).to_contain_text("Epsilon 2")
                select_staff(p, bb[3])
                expect(p.locator("#book")).to_be_disabled()
                expect(p.locator("#slots option")).to_have_count(0)
                p.locator("#availability").click()
                expect(p.locator("#offerDetails")).to_contain_text("Delta 2")
                p.locator("#clientName").fill("Browser client")
                must(p, "book", "Запись создана")
                with engine.connect() as c:
                    booking = (
                        c.execute(
                            select(m.bookings).where(
                                m.bookings.c.client_profile_id == ids["customer"]
                            )
                        )
                        .mappings()
                        .one()
                    )
                assert (
                    booking["organization_id"] == b
                    and booking["staff_id"] == bb[3]
                    and booking["service_id"] == bservice
                )
                first = p.locator("#mine .row").first
                first.get_by_role("button", name="Подобрать время переноса").click()
                expect(p.locator("#offerDetails")).to_contain_text("Перенос")
                select_staff(p, bb[4])
                first.get_by_role("button", name="Перенести", exact=True).click()
                expect(p.locator("#message")).to_contain_text("Сначала подберите")
                first.get_by_role("button", name="Подобрать время переноса").click()
                expect(p.locator("#offerDetails")).to_contain_text("Перенос")
                p.locator("#slots").select_option(
                    index=p.locator("#slots option").count() - 1
                )
                first.get_by_role("button", name="Перенести", exact=True).click()
                expect(p.locator("#message")).to_have_text("Запись перенесена")
                with engine.connect() as c:
                    moved = (
                        c.execute(
                            select(m.bookings).where(m.bookings.c.id == booking["id"])
                        )
                        .mappings()
                        .one()
                    )
                assert (
                    moved["organization_id"] == b
                    and moved["staff_id"] == bb[3]
                    and moved["version"] == 2
                )

                login(q, credentials["owner"])
                choose(q, b)
                select_staff(q, bb[4])
                q.locator("#refreshCalendar").click()
                expect(q.locator("#calendar")).to_contain_text("Fixture client 2")
                expect(q.locator("#calendar")).to_contain_text("Browser client")
                expect(q.locator("#calendar")).not_to_contain_text("Fixture client 1")
                login(q, credentials["master"])
                choose(q, b)
                select_staff(
                    q, bb[4]
                )  # Public booking selection does not change own calendar scope.
                q.locator("#refreshCalendar").click()
                expect(q.locator("#calendar .row")).to_have_count(1)
                expect(q.locator("#calendar")).to_contain_text("Занято")
                expect(q.locator("#calendar")).not_to_contain_text("Browser client")
                expect(q.locator("#calendar")).not_to_contain_text("Fixture client")
                print(
                    "BOOK/MOVE/CALENDAR: exact target in DB; owner org-wide, master own busy only",
                    flush=True,
                )

                # Owner's authorization disappears after reading the target.
                login(p, credentials["owner"])
                choose(p, cc)
                select_staff(p, cs[4])
                access(p, "Epsilon 3")
                with engine.begin() as c:
                    c.execute(
                        update(m.owners)
                        .where(
                            m.owners.c.organization_id == cc,
                            m.owners.c.profile_id == ids["owner"],
                        )
                        .values(is_active=False)
                    )
                p.locator("#revoke").click()
                expect(p.locator("#message")).to_have_text("Нет доступа")
                expect(p.locator("#revoke")).to_be_hidden()
                assert memberships(engine) == expected_state
                with engine.connect() as c:
                    events = (
                        c.execute(
                            select(m.audit).where(
                                m.audit.c.action == "membership.revoked"
                            )
                        )
                        .mappings()
                        .all()
                    )
                    revoked = {(r["organization_id"], r["object_id"]) for r in events}
                expected_revoked = {
                    (oid, member)
                    for (oid, _), (member, active) in expected_state.items()
                    if not active
                }
                assert (
                    len(events) == len(expected_revoked) and revoked == expected_revoked
                )
                for event in events:
                    oid = event["organization_id"]
                    profile = event["safe_values"]["profile_id"]
                    assert (
                        event["actor_profile_id"] == ids["owner"]
                        and event["created_at"] == NOW
                    )
                    assert expected_state[oid, profile] == (event["object_id"], False)
                    staff = next(staff for org, staff, _ in orgs if org == oid)
                    assert event["safe_values"] == {
                        "staff_id": staff[people.index(profile)],
                        "profile_id": profile,
                    }
                print(
                    f"DB AUDIT: {len(expected_state)} memberships; {len(events)} precise revokes; all others intact; unauthorized revoke denied",
                    flush=True,
                )
            finally:
                two.close()
                one.close()
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--chrome", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reproduce-only", action="store_true")
    args = parser.parse_args()
    if (
        os.getenv("BOOKING_CORE_TESTS") != "1"
        or os.getenv("BOOKING_CORE_PREVIEW") != "1"
    ):
        parser.error("explicit test flags required")
    args.output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=str(args.chrome),
            headless=True,
            args=["--disable-background-networking"],
            chromium_sandbox=True,
        )
        try:
            print("access Chrome", browser.version, flush=True)
            run(browser, args.output, args.reproduce_only)
        finally:
            browser.close()
    print("ACCESS BROWSER PASS", flush=True)


if __name__ == "__main__":
    main()
