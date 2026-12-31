"""Stage 2.12.1 regressions in real Chromium contexts and isolated PostgreSQL."""

from __future__ import annotations

import argparse
import os
import time
from datetime import timedelta
from pathlib import Path
from sqlalchemy import insert, select, func
from playwright.sync_api import sync_playwright, expect
from backend.booking_core import schema as m
from backend.booking_core.audit_database import create_test_schema
from backend.booking_core.service import BookingCore, ident
from scripts.booking_core_preview import preview
from scripts.check_booking_core_browser import NOW, serve, login, must

DAY = "2027-01-02"


def info(engine):
    with engine.connect() as c:
        return dict(
            c.execute(
                select(m.channels.c.external_user_id, m.channels.c.profile_id).where(
                    m.channels.c.channel == "core-preview"
                )
            ).all()
        )


def fixture(core, profiles, name):
    org = core.create_organization(profiles["owner"], name, "Europe/Moscow", NOW)
    staff = core.create_staff(
        profiles["owner"], org, "Master " + name, NOW, profiles["master"]
    )
    svc = core.create_service(
        profiles["owner"], org, "Service " + name, 60, 250000, NOW
    )
    core.assign(profiles["owner"], org, staff, svc, NOW)
    member = core.grant_own_schedule(profiles["owner"], org, staff, NOW)
    core.set_weekly(profiles["owner"], org, staff, [(6, 540, 1080)], NOW)
    return org, staff, svc, member


def choose(page, org, day=DAY):
    page.locator("#org").select_option(str(org))
    page.locator("#day").fill(day)
    expect(page.locator("#availability")).to_be_enabled()


def checked_count(engine, org, actor):
    with engine.connect() as c:
        return c.execute(
            select(func.count())
            .select_from(m.bookings)
            .where(
                m.bookings.c.organization_id == org,
                m.bookings.c.client_profile_id == actor,
            )
        ).scalar_one()


def post_owner(context, url, credential, path, payload):
    response = context.request.put(
        url + "/api/v2/" + path,
        headers={"Authorization": "Bearer " + credential},
        data=payload,
    )
    assert response.status == 200, response.status


def await_held(page, held):
    deadline = time.monotonic() + 10
    while not held and time.monotonic() < deadline:
        # Explicit route interception is the barrier, not the delay.
        page.wait_for_timeout(20)
    assert held, "expected request not intercepted"


def audit_business(browser, output):
    engine, schema = create_test_schema()
    try:
        app, credentials, _ = preview(engine, lambda: NOW)
        profiles = info(engine)
        core = BookingCore(engine)
        a, staff, service, member = fixture(core, profiles, "A")
        b, _, _, _ = fixture(core, profiles, "B")
        with serve(app) as url:
            one = browser.new_context(viewport={"width": 1440, "height": 1080})
            two = browser.new_context(viewport={"width": 1440, "height": 1080})
            try:
                p = one.new_page()
                q = two.new_page()
                for page in (p, q):
                    page.goto(url)
                    login(page, credentials["owner"])
                    choose(page, a)
                    must(page, "loadSchedule", "График открыт")
                p.locator("#to").fill("17:00")
                q.locator("#from").fill("10:00")
                must(p, "saveSchedule", "График сохранён")
                q.locator("#saveSchedule").click()
                expect(q.locator("#message")).to_contain_text(
                    "Другой пользователь изменил график"
                )
                expect(q.locator("#from")).to_have_value("10:00")
                expect(q.locator("#to")).to_have_value("18:00")
                q.screenshot(path=str(output / "schedule-conflict.png"), full_page=True)
                must(
                    q,
                    "refreshSchedule",
                    "Снимок обновлён, введённые значения сохранены",
                )
                expect(q.locator("#editorStatus")).to_contain_text("09:00–17:00")
                expect(q.locator("#from")).to_have_value("10:00")
                expect(q.locator("#to")).to_have_value("18:00")
                must(q, "saveSchedule", "График сохранён")
                assert (
                    core.get_schedule(profiles["owner"], a, staff)["weekly"][0][
                        "start_minute"
                    ]
                    == 600
                )
                for page in (p, q):
                    page.locator("#day").fill("2027-01-03")
                    must(page, "loadSchedule", "График открыт")
                must(p, "closeDay", "Исключения сохранены")
                q.locator("#openDay").click()
                expect(q.locator("#message")).to_contain_text(
                    "Другой пользователь изменил график"
                )
                must(
                    q,
                    "refreshSchedule",
                    "Снимок обновлён, введённые значения сохранены",
                )
                expect(q.locator("#editorStatus")).to_contain_text("закрыта")
                must(q, "openDay", "Исключения сохранены")
                for page in (p, q):
                    must(page, "loadSchedule", "График открыт")
                p.locator("#exceptionFrom").fill("12:15")
                p.locator("#exceptionTo").fill("13:00")
                must(p, "saveException", "Исключения сохранены")
                q.locator("#closeDay").click()
                expect(q.locator("#message")).to_contain_text(
                    "Другой пользователь изменил график"
                )
                expect(q.locator("#exceptionFrom")).to_have_value("13:00")
                must(
                    q,
                    "refreshSchedule",
                    "Снимок обновлён, введённые значения сохранены",
                )
                expect(q.locator("#editorStatus")).to_contain_text("block 12:15–13:00")
                print(
                    "TWO_CONTEXTS: weekly stale 409, draft retained, explicit reload/save; closed/open/block stale 409",
                    flush=True,
                )

                login(q, credentials["customer"])
                choose(q, a)
                q.locator("#availability").click()
                expect(q.locator("#offerDetails")).to_contain_text("60 мин")
                q.locator("#clientName").fill("Synthetic client")
                post_owner(
                    one,
                    url,
                    credentials["owner"],
                    f"organizations/{a}/services/{service}",
                    {
                        "name": "Service A",
                        "duration_minutes": 90,
                        "price_kopecks": 310000,
                        "is_active": True,
                    },
                )
                q.locator("#book").click()
                expect(q.locator("#message")).to_contain_text("Условия изменились")
                expect(q.locator("#offerDetails")).to_contain_text("90 мин")
                expect(q.locator("#offerDetails")).to_contain_text("3 100 ₽")
                expect(q.locator("#book")).to_be_disabled()
                assert checked_count(engine, a, profiles["customer"]) == 0
                q.screenshot(path=str(output / "offer-changed.png"), full_page=True)
                q.locator("#availability").click()
                expect(q.locator("#offerDetails")).to_contain_text("90 мин")
                expect(q.locator("#book")).to_be_enabled()
                q.locator("#book").evaluate("btn=>{btn.click();btn.click()}")
                expect(q.locator("#message")).to_have_text("Запись создана")
                assert checked_count(engine, a, profiles["customer"]) == 1
                # Simulate the exact difficult case: backend commits, response
                # never reaches the browser. Retry must send the original key.
                seen = []
                book_url = f"**/api/v2/organizations/{a}/bookings"

                def lost(route):
                    if route.request.method != "POST":
                        return route.continue_()
                    seen.append(route.request.post_data_json["operation_id"])
                    response = route.fetch()
                    assert response.status == 201
                    route.abort()

                q.route(book_url, lost)
                expect(q.locator("#book")).to_be_enabled()
                q.locator("#book").click()
                expect(q.locator("#message")).to_contain_text(
                    "Результат запроса неизвестен"
                )
                expect(q.locator("#retryBooking")).to_be_visible()
                assert checked_count(engine, a, profiles["customer"]) == 2
                q.unroute(book_url, lost)

                def retry(route):
                    if route.request.method != "POST":
                        return route.continue_()
                    seen.append(route.request.post_data_json["operation_id"])
                    route.continue_()

                q.route(book_url, retry)
                must(q, "retryBooking", "Результат запроса подтверждён")
                q.unroute(book_url, retry)
                assert len(seen) == 2 and seen[0] == seen[1]
                assert checked_count(engine, a, profiles["customer"]) == 2
                print(
                    "OFFER/RETRY: 409 visibly changed terms, explicit new confirmation, double click once, committed response lost then same-key retry",
                    flush=True,
                )

                # Editing catalog duration must not silently change a move's
                # historical price or duration. Real UI uses a separate offer.
                post_owner(
                    one,
                    url,
                    credentials["owner"],
                    f"organizations/{a}/services/{service}",
                    {
                        "name": "Service A",
                        "duration_minutes": 30,
                        "price_kopecks": 1000,
                        "is_active": True,
                    },
                )
                first_row = q.locator("#mine .row").first
                pick = first_row.get_by_role(
                    "button", name="Подобрать время переноса", exact=True
                )
                # Re-selecting even the same organization reloads its catalog.
                # Hold the response to exercise the exact interval when the
                # booking is already visible but move options aren't ready.
                held_catalog = []
                catalog_url = f"**/api/v2/organizations/{a}/catalog"

                def hold_catalog(route):
                    held_catalog.append(route)

                q.route(catalog_url, hold_catalog)
                q.locator("#org").select_option(str(a))
                await_held(q, held_catalog)
                try:
                    expect(pick).to_be_disabled()
                    expect(
                        first_row.get_by_role("button", name="История")
                    ).to_be_enabled()
                finally:
                    held_catalog.pop().continue_()
                    q.unroute(catalog_url, hold_catalog)
                expect(pick).to_be_enabled()
                q.locator("#day").fill(DAY)
                pick.click()
                expect(q.locator("#offerDetails")).to_contain_text("90 мин")
                expect(q.locator("#offerDetails")).to_contain_text("3 100 ₽")
                expect(q.locator("#book")).to_be_disabled()
                q.locator("#slots").select_option(
                    index=q.locator("#slots option").count() - 1
                )
                first_row.get_by_role("button", name="Перенести", exact=True).click()
                expect(q.locator("#message")).to_have_text("Запись перенесена")
                assert checked_count(engine, a, profiles["customer"]) == 2

                # Changing a selected master within the same organization also
                # invalidates a delayed availability response.
                extra = core.create_staff(profiles["owner"], a, "Master extra", NOW)
                core.assign(profiles["owner"], a, extra, service, NOW)
                core.set_weekly(profiles["owner"], a, extra, [(6, 540, 1080)], NOW)
                q.locator("#refreshCatalog").click()
                expect(q.locator("#staff option")).to_have_count(2)
                q.locator("#staff").select_option(str(staff))
                held_staff = []
                staff_pattern = f"**/api/v2/organizations/{a}/availability?*"

                def hold_staff(route):
                    held_staff.append(route)

                q.route(staff_pattern, hold_staff)
                q.locator("#availability").click()
                await_held(q, held_staff)
                q.locator("#staff").select_option(str(extra))
                held_staff.pop().continue_()
                q.wait_for_load_state("networkidle")
                expect(q.locator("#offerDetails")).to_have_text("")
                expect(q.locator("#slots option")).to_have_count(0)
                q.unroute(staff_pattern, hold_staff)

                # Hold an actual old request and change organization while it is
                # in flight. Late responses must never overwrite new controls.
                held = []
                pattern = f"**/api/v2/organizations/{a}/availability?*"

                def hold(route):
                    held.append(route)

                q.route(pattern, hold)
                q.locator("#availability").click()
                await_held(q, held)
                q.locator("#org").select_option(str(b))
                expect(q.locator("#staff option")).to_have_text("Master B")
                held.pop().continue_()
                q.wait_for_load_state("networkidle")
                expect(q.locator("#offerDetails")).to_have_text("")
                expect(q.locator("#slots option")).to_have_count(0)
                q.unroute(pattern, hold)
                pattern = f"**/api/v2/organizations/{a}/catalog"
                q.route(pattern, hold)
                q.locator("#org").select_option(str(a))
                await_held(q, held)
                q.locator("#org").select_option(str(b))
                expect(q.locator("#staff option")).to_have_text("Master B")
                held.pop().continue_()
                q.wait_for_load_state("networkidle")
                expect(q.locator("#staff option")).to_have_text("Master B")
                q.unroute(pattern, hold)
                # A late authorized calendar from A must not populate B's UI.
                choose(p, a)
                cal_pattern = f"**/api/v2/organizations/{a}/calendar?*"
                p.route(cal_pattern, hold)
                p.locator("#refreshCalendar").click()
                await_held(p, held)
                p.locator("#org").select_option(str(b))
                expect(p.locator("#staff option")).to_have_text("Master B")
                held.pop().continue_()
                p.wait_for_load_state("networkidle")
                expect(p.locator("#calendar")).not_to_contain_text("Synthetic client")
                p.unroute(cal_pattern, hold)

                # Revoke while an authenticated master is viewing a calendar.
                login(q, credentials["master"])
                choose(q, a)
                q.locator("#refreshCalendar").click()
                expect(q.locator("#calendar")).to_contain_text("Занято")
                expect(q.locator("#calendar")).not_to_contain_text("Synthetic client")
                core.revoke_access(
                    profiles["owner"], a, staff, profiles["master"], member, NOW
                )
                q.locator("#refreshCalendar").click()
                expect(q.locator("#calendar")).to_contain_text("Нет доступа")
                expect(q.locator("#calendar")).not_to_contain_text("Занято")
                print(
                    "STALE_RESPONSES: delayed offer and catalog discarded; rights rechecked after revoke",
                    flush=True,
                )
            finally:
                two.close()
                one.close()
    finally:
        engine.dispose()


def add_volume(engine, profiles, org, staff, service, previous, n):
    with engine.begin() as c:
        first = previous == 0
        if previous == 0:
            card = ident(
                c,
                m.cards,
                organization_id=org,
                profile_id=profiles["customer"],
                display_name="Customer",
            )
            previous = 1
        else:
            card = c.execute(
                select(m.cards.c.id).where(
                    m.cards.c.organization_id == org,
                    m.cards.c.profile_id == profiles["customer"],
                )
            ).scalar_one()
        count = n - previous
        if not count:
            return
        ids = (
            c.execute(
                insert(m.profiles).returning(m.profiles.c.id),
                [{"display_name": f"Card {i}"} for i in range(previous, n)],
            )
            .scalars()
            .all()
        )
        c.execute(
            insert(m.cards),
            [
                {"organization_id": org, "profile_id": a, "display_name": f"Card {i}"}
                for i, a in enumerate(ids)
            ],
        )
        c.execute(
            insert(m.organizations),
            [
                {"name": f"Organization {i}", "timezone": "UTC"}
                for i in range(previous, n)
            ],
        )
        c.execute(
            insert(m.bookings),
            [
                dict(
                    organization_id=org,
                    staff_id=staff,
                    service_id=service,
                    client_profile_id=profiles["customer"],
                    client_card_id=card,
                    client_name=f"Cancelled {i}",
                    starts_at=NOW - timedelta(days=i + 1),
                    ends_at=NOW - timedelta(days=i + 1) + timedelta(hours=1),
                    organization_timezone="Europe/Moscow",
                    service_duration_minutes=60,
                    service_price_kopecks=250000,
                    status="cancelled",
                    cancelled_at=NOW,
                )
                for i in range(previous, n)
            ],
        )

        if first:
            ident(
                c,
                m.bookings,
                organization_id=org,
                staff_id=staff,
                service_id=service,
                client_profile_id=profiles["customer"],
                client_card_id=card,
                client_name="Active",
                starts_at=NOW + timedelta(days=2),
                ends_at=NOW + timedelta(days=2, hours=1),
                organization_timezone="Europe/Moscow",
                service_duration_minutes=60,
                service_price_kopecks=250000,
            )


def walk_ui(page, key, locator, total):
    count = 0
    number = 1
    while True:
        expect(page.locator("#" + key + "PageInfo")).to_contain_text(
            "Страница " + str(number) + " ·"
        )
        rows = page.locator(locator).count()
        # Organizations keep one explicitly selected detail pinned across pages;
        # count the server page info instead of the extra UI option.
        label = page.locator("#" + key + "PageInfo").inner_text()
        server_count = int(label.split("·")[1].strip().split()[0])
        assert server_count <= 50 and rows <= 52, (key, rows)
        if key != "org" and server_count:
            assert rows == server_count, (key, rows, server_count)
        if key == "org":
            assert server_count + 1 <= rows <= server_count + 2
        count += server_count
        if not page.locator("#" + key + "Next").is_visible():
            break
        page.locator("#" + key + "Next").click()
        number += 1
        assert number <= 21
    assert count == total, (key, count, total)
    if number > 1:
        page.locator("#" + key + "Prev").click()
        expect(page.locator("#" + key + "PageInfo")).to_contain_text(
            "Страница " + str(number - 1) + " ·"
        )
        page.locator("#" + key + "Next").click()
        expect(page.locator("#" + key + "PageInfo")).to_contain_text(
            "Страница " + str(number) + " ·"
        )


def audit_volume(browser, output):
    engine, schema = create_test_schema()
    try:
        app, credentials, _ = preview(engine, lambda: NOW)
        profiles = info(engine)
        core = BookingCore(engine)
        org, staff, service, _ = fixture(core, profiles, "Volume")
        with serve(app) as url:
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            try:
                p = context.new_page()
                p.goto(url)
                previous = 0
                for n in (51, 100, 1000):
                    add_volume(engine, profiles, org, staff, service, previous, n)
                    previous = n
                    login(p, credentials["customer"])
                    choose(p, org)
                    expect(p.locator("#mine")).to_contain_text("Active")
                    expect(p.locator("#mine .row")).to_have_count(1)
                    p.locator("#mineView").select_option("history")
                    expect(p.locator("#minePageInfo")).to_contain_text(
                        "Страница 1 · 50"
                    )
                    walk_ui(p, "mine", "#mine .row", n - 1)
                    if n == 1000:
                        p.screenshot(
                            path=str(output / "history-last-page.png"), full_page=True
                        )
                    login(p, credentials["owner"])
                    choose(p, org)
                    p.locator("#refreshCalendar").click()
                    expect(p.locator("#calendar")).to_contain_text("Active")
                    p.locator("#calendarView").select_option("history")
                    walk_ui(p, "calendar", "#calendar .row", n - 1)
                    p.locator("#refreshCards").click()
                    walk_ui(p, "cards", "#cards .row", n)
                    p.locator("#refreshOrgs").click()
                    walk_ui(p, "org", "#org option", n)
                    login(p, credentials["master"])
                    choose(p, org)
                    p.locator("#refreshCalendar").click()
                    expect(p.locator("#calendar")).to_contain_text("Занято")
                    p.locator("#calendarView").select_option("history")
                    walk_ui(p, "calendar", "#calendar .row", n - 1)
                    expect(p.locator("#calendar")).not_to_contain_text("Cancelled")
                    print(
                        f"BROWSER_PAGES rows={n}: mine, owner/master calendar, cards, organizations bounded and traversed",
                        flush=True,
                    )
            finally:
                context.close()
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--chrome", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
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
            print("audit Chrome", browser.version, flush=True)
            audit_business(browser, args.output)
            audit_volume(browser, args.output)
        finally:
            browser.close()
    print("AUDIT BROWSER PASS", flush=True)


if __name__ == "__main__":
    main()
