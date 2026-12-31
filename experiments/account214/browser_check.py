"""Actual Chromium (independent contexts, real migrated PostgreSQL). No screenshots of codes."""

import argparse
from pathlib import Path
from datetime import timedelta
from uuid import uuid4

from playwright.sync_api import sync_playwright, expect
from scripts.check_booking_core_browser import serve
from experiments.account214.guard import fixture_start
from experiments.account214.fixtures import Fixture
from experiments.account214.security import Account, Rules, Denied
from experiments.account214.recovery import RecoveryStore
from experiments.recovery.trusted import Policy
from experiments.account214.preview import preview
from experiments.postgres213.operations import VariantCore

POLICY = Policy(maturity=timedelta(seconds=30), waiting=timedelta(seconds=30))


def note(page, value):
    expect(page.locator("#message")).to_have_text(value)


def click(page, selector, value):
    page.locator(selector).click()
    note(page, value)


def button(page, value):
    return page.get_by_role("button", name=value, exact=True)


def otp(f, p, page, field="#otp"):
    f.clock.advance()
    page.locator(field).fill(p.otp(f.clock()))


def login(f, p, page, device="Mobile"):
    expect(page.locator("#entry")).to_be_visible()
    page.locator("#credential").fill(p.credential)
    page.locator("#device").select_option(device)
    otp(f, p, page)
    click(page, "#login", "Вход выполнен")
    expect(page.locator("#identity")).to_contain_text(f"Профиль {p.id} ·")


def confirm(f, p, page, expected="Действие выполнено"):
    expect(page.locator("#confirmation")).to_be_visible()
    otp(f, p, page, "#actionOtp")
    click(page, "#confirm", expected)


def refresh(page):
    click(page, "#refresh", "Данные обновлены")


def lose_response(page, path, action):
    seen = []

    def intercept(route):
        if not seen:
            response = route.fetch()
            seen.append(response.status)
            route.abort()
        else:
            route.continue_()

    page.route("**" + path, intercept)
    try:
        action()
        note(page, "Связь прервана. Повторите тот же запрос.")
        assert seen == [200], seen
    finally:
        page.unroute("**" + path, intercept)


def old_denied(a, token):
    try:
        a.dashboard(token)
    except Denied as exc:
        assert exc.code == "login_required"
        return
    raise AssertionError("Revoked session accepted")


def run(chrome, output):
    fixture_start()
    f = Fixture()
    o = f.person("superadmin")
    staff = f.person()
    contacts = [f.person(), f.person()]
    reviewers = [f.person("reviewer"), f.person("reviewer")]
    business = f.business(o, staff)
    org2, *_ = f.business(o, staff)
    review_ids = [p.id for p in reviewers]
    store = RecoveryStore(f.a, o.id, review_ids, policy=POLICY)
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=str(chrome),
            headless=True,
            args=["--disable-background-networking"],
            chromium_sandbox=True,
        )
        print("Actual Chromium", browser.version, flush=True)
        contexts = []
        errors = []

        def page(url, narrow=False):
            c = browser.new_context(
                viewport={
                    "width": 390 if narrow else 1440,
                    "height": 844 if narrow else 1000,
                }
            )
            contexts.append(c)
            c.route(
                "**/*",
                lambda r: (
                    r.continue_()
                    if r.request.url.startswith("http://127.0.0.1:")
                    else r.abort()
                ),
            )
            p = c.new_page()
            p.on("pageerror", lambda e: errors.append(str(e)))
            p.goto(url)
            expect(p.locator('html[data-tp-ready="true"]')).to_be_attached()
            expect(p.locator("#message")).to_have_text("Войдите в тестовый профиль")
            return c, p

        try:
            with serve(preview(f.a, store, business)) as url:
                mobile_c, m = page(url, True)
                pc_c, d = page(url)
                login(f, o, m)
                d.locator("#credential").fill(o.credential)
                click(d, "#request", "Ожидает подтверждения второго устройства")
                otp(f, o, d)
                d.locator("#redeem").click()
                note(d, "Запрос ждёт подтверждения на втором устройстве.")
                refresh(m)
                button(m, "Подтвердить вход").click()
                otp(f, o, m, "#actionOtp")
                lose_response(m, "/action", lambda: m.locator("#confirm").click())
                click(m, "#confirm", "Повтор: действие уже выполнено")
                otp(f, o, d)
                click(d, "#redeem", "Вход выполнен")
                expect(d.locator("#identity")).to_contain_text(f"Профиль {o.id} ·")
                assert f.q(
                    "SELECT count(*) FROM S.profile_sessions WHERE profile_id=:p AND revoked_at IS NULL",
                    p=o.id,
                ) == [(2,)]
                assert f.q(
                    "SELECT count(*) FROM S.account_audit WHERE owner_id=:p AND action='approve'",
                    p=o.id,
                ) == [(1,)]
                lose_response(d, "/book", lambda: d.locator("#book").click())
                click(d, "#book", "Запись создана")
                expect(d.locator("#visits")).to_contain_text("confirmed")
                bid = f.q(
                    "SELECT id FROM S.bookings WHERE client_profile_id=:p", p=o.id
                )[0][0]
                button(d, "Отменить №" + str(bid)).click()
                note(d, "Запись отменена")
                expect(d.locator("#visits")).to_contain_text("created, cancelled")
                # Separate device revoked; both main browser contexts stay active.
                extra = f.login(o, "Tablet")
                refresh(m)
                button(m, "Завершить №" + str(extra.id)).click()
                confirm(f, o, m)
                old_denied(f.a, extra.token)
                m.locator("#issueCodes").click()
                confirm(f, o, m)
                expect(m.locator("#codes")).to_be_visible()
                assert len(m.locator("#codes").inner_text().splitlines()) == 11
                m.reload()
                expect(m.locator("#workspace")).to_be_visible()
                expect(m.locator("#codes")).to_be_hidden()
                click(d, "#ownerCheck", "Права владельца подтверждены")
                VariantCore(f.app).transfer_primary(
                    o.id, business[0], o.id, staff.id, f.clock()
                )
                click(d, "#ownerCheck", "Нет доступа к этому действию.")
                # Snapshots after clearing all credential/OTP/request fields.
                d.screenshot(path=str(output / "desktop-history.png"), full_page=True)
                m.screenshot(path=str(output / "mobile-security.png"), full_page=True)
                old_m = next(
                    x["value"]
                    for x in mobile_c.cookies()
                    if x["name"] == "tp214_session"
                )
                old_d = next(
                    x["value"] for x in pc_c.cookies() if x["name"] == "tp214_session"
                )
                m.locator("#block").click()
                confirm(f, o, m, "Доступ закрыт на всех устройствах")
                expect(d.locator("#workspace")).to_be_hidden(timeout=10000)
                old_denied(f.a, old_m)
                old_denied(f.a, old_d)
                m.locator("#credential").fill(o.credential)
                otp(f, o, m)
                click(m, "#recover", "Профиль восстановлен. Выполните новый вход.")
                assert f.q(
                    "SELECT count(*) FROM S.profile_sessions WHERE profile_id=:p AND revoked_at IS NULL",
                    p=o.id,
                ) == [(0,)]
                login(f, o, m)
                expect(m.locator("#visits")).to_contain_text("created, cancelled")
                click(m, "#ownerCheck", "Нет доступа к этому действию.")
                new_token = next(
                    x["value"]
                    for x in mobile_c.cookies()
                    if x["name"] == "tp214_session"
                )
                assert f.a.owner_check(new_token, org2)
                # HTTP origin guard, no self-asserted reviewer/evidence route.
                assert (
                    mobile_c.request.post(
                        url + "/trusted", data={"identity_verified": True}
                    ).status
                    == 403
                )
                assert (
                    mobile_c.request.post(
                        url + "/trusted",
                        headers={"Origin": url},
                        data={
                            "action": "attest",
                            "arg": str(uuid4()),
                            "proof": str(uuid4()),
                            "operation": str(uuid4()),
                            "identity_verified": True,
                            "actor": o.id,
                        },
                    ).status
                    == 422
                )
                assert (
                    mobile_c.request.post(
                        url + "/evidence",
                        headers={"Origin": url},
                        data={"identity_verified": True},
                    ).status
                    == 404
                )
                print(
                    "PASS two contexts: lost responses, OTP, request binding, own visit/history, revoke, role transfer, block and new login",
                    flush=True,
                )
            # Recreate service and connection pools, new local listening port.
            a2 = Account(
                f.provider,
                vault=f.vault,
                clock=f.clock,
                rules=Rules(session=timedelta(hours=2)),
            )
            store2 = RecoveryStore(a2, o.id, review_ids, policy=POLICY)
            try:
                with serve(preview(a2, store2, business)) as url:
                    m.goto(url)
                    expect(m.locator("#visits")).to_contain_text("created, cancelled")
                    d.goto(url)
                    expect(d.locator("#entry")).to_be_visible()
                    old_denied(a2, old_d)
                    # Enroll before full loss; each contact consents in its own context.
                    cpages = []
                    for p in contacts:
                        cp, pp = page(url, True)
                        login(f, p, pp)
                        cpages.append((p, cp, pp))
                        m.locator("#invitePerson").fill(str(p.id))
                        m.locator("#invite").click()
                        confirm(f, o, m)
                        refresh(pp)
                        button(pp, "Согласиться").click()
                        confirm(f, p, pp)
                    refresh(m)
                    m.locator("#arm").click()
                    confirm(f, o, m)
                    f.clock.advance(31)
                    m.locator("#block").click()
                    confirm(f, o, m, "Доступ закрыт на всех устройствах")
                    rpages = []
                    for p in reviewers:
                        rc, rp = page(url)
                        login(f, p, rp)
                        rpages.append((p, rc, rp))
                    a, ac, ap = rpages[0]
                    b, bc, bp = rpages[1]
                    button(ap, "Открыть заявку").click()
                    confirm(f, a, ap)
                    for p, cp, pp in cpages:
                        refresh(pp)
                        expect(pp.locator("#contacts")).to_be_empty()
                        button(pp, "Я подтвердил просьбу").click()
                        confirm(f, p, pp)
                    refresh(bp)
                    case = store2.view(
                        next(
                            x["value"]
                            for x in bc.cookies()
                            if x["name"] == "tp214_session"
                        )
                    )["case"]
                    button(bp, "Подтвердить внешнюю проверку").click()
                    confirm(
                        f,
                        b,
                        bp,
                        "Заявка не готова или полномочия изменились. Проверьте состояние.",
                    )
                    bp.locator("#cancelConfirm").click()
                    # Test-only provider, not an HTTP endpoint/claim supplied by claimant.
                    rt = next(
                        x["value"] for x in bc.cookies() if x["name"] == "tp214_session"
                    )
                    store2.evidence(rt, case, identity=True, operation=uuid4())
                    store2.evidence(rt, case, delivery_link=o.link, operation=uuid4())
                    button(bp, "Подтвердить внешнюю проверку").click()
                    confirm(f, b, bp)
                    f.clock.advance(31)
                    refresh(ap)
                    button(ap, "Передать на проверку").click()
                    confirm(f, a, ap)
                    expect(ap.locator("#trustedInfo")).to_contain_text("Сеанс НЕ выдан")
                    assert f.q(
                        "SELECT count(*) FROM S.profile_sessions WHERE profile_id=:p AND revoked_at IS NULL",
                        p=o.id,
                    ) == [(0,)]
                    ap.screenshot(
                        path=str(output / "referral-no-session.png"), full_page=True
                    )
                    p, cp, pp = cpages[1]
                    refresh(pp)
                    button(pp, "Остановить").click()
                    confirm(f, p, pp)
                    refresh(ap)
                    expect(ap.locator("#trustedInfo")).not_to_contain_text(
                        "Сеанс НЕ выдан"
                    )
                    assert not errors, errors
                    print(
                        "PASS restart; full loss; two verified contacts, two separate reviewers, confirmed synthetic evidence/delivery, referral without session, stop after referral",
                        flush=True,
                    )
            finally:
                a2.db.dispose()
                a2.app.dispose()
        finally:
            for c in contexts:
                c.close()
            browser.close()
            f.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--chrome", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    run(args.chrome, args.output)
