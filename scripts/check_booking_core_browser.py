"""Actual Chromium integration test; playwright is test-only, supplied externally."""

from __future__ import annotations

import argparse
import contextlib
import os
import socket
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
import uvicorn
from playwright.sync_api import sync_playwright, expect
from backend.booking_core.audit_database import create_test_schema, test_engine
from scripts.booking_core_preview import preview

NOW = datetime(2027, 1, 1, 0, tzinfo=UTC)


@contextlib.contextmanager
def serve(app):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, access_log=False, log_level="warning", proxy_headers=False)
    )
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    try:
        until = time.monotonic() + 15
        while not server.started and thread.is_alive() and time.monotonic() < until:
            time.sleep(0.05)
        if not server.started:
            raise RuntimeError("Local preview failed to start")
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        sock.close()
        if thread.is_alive():
            raise RuntimeError("Preview did not stop")


def login(page, credential):
    page.locator("#token").fill(credential)
    page.locator("#login").click()
    expect(page.locator("#message")).to_have_text("Тестовый профиль подключён")
    expect(page.locator("#workspace")).to_be_visible()


def must(page, button, text):
    page.locator("#" + button).click()
    expect(page.locator("#message")).to_have_text(text)


def run(chrome: Path, output: Path):
    engine, schema = create_test_schema()
    output.mkdir(parents=True, exist_ok=True)
    print("browser schema=" + schema, flush=True)
    try:
        app, credentials, proof = preview(engine, lambda: NOW)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=str(chrome),
                headless=True,
                args=["--disable-background-networking"],
                chromium_sandbox=True,
            )
            print("browser Chrome " + browser.version, flush=True)
            try:
                with serve(app) as url:
                    page = browser.new_page(viewport={"width": 1440, "height": 1080})
                    page.route(
                        "**/*",
                        lambda route: (
                            route.continue_()
                            if route.request.url.startswith(url + "/")
                            else route.abort()
                        ),
                    )
                    errors = []
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    page.goto(url)
                    login(page, credentials["owner"])
                    page.locator("#orgName").fill("Барбершоп «Пример»")
                    must(page, "newOrg", "Организация создана")
                    org = page.locator("#org").input_value()
                    page.locator("#staffName").fill("Александр (тест)")
                    page.locator("#staffProof").fill(proof)
                    must(page, "newStaff", "Мастер добавлен")
                    page.locator("#serviceName").fill("Стрижка")
                    must(page, "newService", "Услуга добавлена")
                    must(page, "assign", "Услуга назначена")
                    must(page, "grant", "Мастер получил доступ к своему расписанию")
                    page.locator("#day").fill("2027-01-02")
                    must(page, "loadSchedule", "График открыт")
                    must(page, "saveSchedule", "График сохранён")
                    page.screenshot(
                        path=str(output / "01-owner-setup.png"), full_page=True
                    )
                    login(page, credentials["customer"])
                    page.locator("#org").select_option(org)
                    page.locator("#day").fill("2027-01-02")
                    must(page, "availability", "Свободных вариантов: 33")
                    old = page.locator("#slots").input_value()
                    page.locator("#clientName").fill("Клиент (тест)")
                    must(page, "book", "Запись создана")
                    expect(page.locator("#mine")).to_contain_text("Подтверждена")
                    assert old not in page.locator("#slots option").evaluate_all(
                        "els=>els.map(x=>x.value)"
                    )
                    login(page, credentials["owner"])
                    page.locator("#org").select_option(org)
                    page.locator("#refreshCalendar").click()
                    expect(page.locator("#calendar")).to_contain_text("Клиент (тест)")
                    page.locator("#refreshCards").click()
                    expect(page.locator("#cards")).to_contain_text("Клиент (тест)")
                    page.screenshot(
                        path=str(output / "02-owner-calendar.png"), full_page=True
                    )
                    login(page, credentials["master"])
                    page.locator("#org").select_option(org)
                    page.locator("#refreshCalendar").click()
                    expect(page.locator("#calendar")).to_contain_text("Занято")
                    expect(page.locator("#calendar")).not_to_contain_text(
                        "Клиент (тест)"
                    )
                    page.screenshot(
                        path=str(output / "03-master-calendar.png"), full_page=True
                    )
                    login(page, credentials["customer"])
                    page.locator("#org").select_option(org)
                    page.locator("#day").fill("2027-01-02")
                    page.get_by_role(
                        "button", name="Подобрать время переноса", exact=True
                    ).click()
                    expect(page.locator("#offerDetails")).to_contain_text(
                        "Перенос по исходным условиям"
                    )
                    expect(page.locator("#slots option").first).to_be_attached()
                    new = page.locator("#slots option").nth(4).get_attribute("value")
                    page.locator("#slots").select_option(new)
                    page.get_by_role("button", name="Перенести", exact=True).click()
                    expect(page.locator("#message")).to_have_text("Запись перенесена")
                    expect(page.locator("#mine")).to_contain_text("версия 2")
                    assert old in page.locator("#slots option").evaluate_all(
                        "els=>els.map(x=>x.value)"
                    )
                    assert new not in page.locator("#slots option").evaluate_all(
                        "els=>els.map(x=>x.value)"
                    )
                    page.set_viewport_size({"width": 390, "height": 844})
                    page.screenshot(
                        path=str(output / "04-mobile-rescheduled.png"), full_page=True
                    )
                    page.get_by_role("button", name="Отменить", exact=True).click()
                    expect(page.locator("#message")).to_have_text("Запись отменена")
                    expect(page.locator("#mine")).to_contain_text("Отменена")
                    assert new in page.locator("#slots option").evaluate_all(
                        "els=>els.map(x=>x.value)"
                    )
                    page.get_by_role("button", name="История", exact=True).click()
                    expect(page.locator("#message")).to_contain_text(
                        "created v1 → rescheduled v2 → cancelled v3"
                    )
                    assert not errors, "Browser JS error"
                    page.close()
                rebuilt = test_engine(schema)
                try:
                    restarted, new_credentials, _ = preview(rebuilt, lambda: NOW)
                    with serve(restarted) as new_url:
                        page = browser.new_page(viewport={"width": 1440, "height": 900})
                        page.route(
                            "**/*",
                            lambda route: (
                                route.continue_()
                                if route.request.url.startswith(new_url + "/")
                                else route.abort()
                            ),
                        )
                        page.goto(new_url)
                        login(page, new_credentials["customer"])
                        page.locator("#mineView").select_option("history")
                        expect(page.locator("#mine")).to_contain_text("Отменена")
                        expect(page.locator("#mine")).to_contain_text("версия 3")
                        page.get_by_role("button", name="История", exact=True).click()
                        expect(page.locator("#message")).to_contain_text(
                            "created v1 → rescheduled v2 → cancelled v3"
                        )
                        page.screenshot(
                            path=str(output / "05-after-restart.png"), full_page=True
                        )
                        page.close()
                finally:
                    rebuilt.dispose()
            finally:
                browser.close()
    finally:
        engine.dispose()
    print(
        "BROWSER PASS: owner setup, customer booking, master private view, move/free, cancel/free, history, actual app restart, 5 screenshots",
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--chrome", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if (
        os.getenv("BOOKING_CORE_PREVIEW") != "1"
        or os.getenv("BOOKING_CORE_TESTS") != "1"
    ):
        parser.error("explicit test and preview flags required")
    run(args.chrome, args.output)


if __name__ == "__main__":
    main()
