"""Opt-in Chromium acceptance check. See README for the browser installation command."""
import json
import os
import subprocess
import sys
import shutil
import socket
import threading
import time
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import requests
import uvicorn
from fastapi.responses import FileResponse
from playwright.sync_api import sync_playwright

from backend import database, main
from backend.agent import extractor, graph
from backend.schemas import CheckoutData

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def local_server(app):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(10)


def fixture_model(schema, instruction, parts):
    if schema is graph.Summary:
        return schema(observation="The listed charges match the total.", next_step="Review your choices before paying.")
    assert schema is CheckoutData and parts[0].inline_data.data.startswith(b"\xff\xd8")
    signals = json.loads(parts[1].text.removeprefix("DOM observations: ")) if len(parts) > 1 else {"checked_checkboxes": []}
    has_tip = any(box["label"].startswith("Tip") for box in signals["checked_checkboxes"])
    fees = [dict(label="Delivery", amount=30, is_optional=False, is_preselected=False)]
    if has_tip:
        fees.append(dict(label="Tip", amount=5, is_optional=True, is_preselected=True))
    return schema(platform_name="Example Grocer", items=[dict(name="Rice basket", listed_price=500)],
                  final_total=535 if has_tip else 530, extra_fees=fees, fee_list_complete=True)


def test_shopper_journey(tmp_path, monkeypatch):
    monkeypatch.setattr(extractor, "generate_structured", fixture_model)
    run_shopper_journey(tmp_path, monkeypatch)


def run_shopper_journey(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "audits.db")
    from fastapi import FastAPI
    app = FastAPI(lifespan=main.lifespan)

    @app.get("/checkout")
    def checkout():
        return FileResponse(ROOT / "demo/checkout.html")

    app.mount("/", main.app)
    with local_server(app) as api, sync_playwright() as playwright:
        extension = Path(shutil.copytree(ROOT / "extension", tmp_path / "extension"))
        (extension / "api.js").write_text(f"const AUDIT_API = {json.dumps(api)};", encoding="utf-8")
        context = playwright.chromium.launch_persistent_context(
            tmp_path / "profile", channel="chromium", headless=True,
            args=[f"--load-extension={extension}", f"--disable-extensions-except={extension}",
                  "--enable-unsafe-extension-debugging"],
        )
        try:
            shop = context.pages[0]
            worker = context.service_workers[0] if context.service_workers else context.wait_for_event("serviceworker")
            extension_id = worker.url.split("/")[2]
            shop.goto(api + "/checkout")
            browser = context.browser.new_browser_cdp_session()
            tabs = browser.send("Target.getTargets", {"filter": [{"type": "tab"}]})["targetInfos"]
            target = next(tab["targetId"] for tab in tabs if tab["url"] == shop.url)
            # A background extension page drives the real toolbar popup without stealing focus.
            driver = context.new_page()
            driver.goto(f"chrome-extension://{extension_id}/popup.html")
            shop.bring_to_front()
            browser.send("Extensions.triggerAction", {"id": extension_id, "targetId": target})
            view = "chrome.extension.getViews({type:'popup'})[0].document"
            def wait_for(expression):
                for _ in range(600):
                    if driver.evaluate(expression):
                        return
                    time.sleep(.1)
                raise AssertionError(driver.evaluate(f"{view}.querySelector('#status').textContent"))

            def click(id_):
                driver.evaluate(f"{view}.getElementById('{id_}').click()")
            def wait_visible(id_):
                wait_for(f"!{view}.getElementById('{id_}').hidden")
            def audit():
                wait_for("chrome.extension.getViews({type:'popup'})[0]?.document.querySelector('#audit')?.onclick != null")
                click("audit")
                wait_visible("preview")
                click("send")
                wait_visible("report")
            audit()
            wait_visible("action")
            assert shop.locator("#tip").is_checked()
            click("uncheck")
            wait_for(f"{view}.querySelector('#observation').textContent.includes('530')")
            assert not shop.locator("#tip").is_checked() and shop.locator("#terms").is_checked()
            assert shop.locator("#amount").inner_text() == "₹530"
            first = requests.get(api + "/history", timeout=4).json()[0]["report"]
            assert first["fairness_score"] == 75 and Decimal(first["itemized_fees_total"]) == 35
            assert "₹ 535 → ₹ 530" in first["removal_observation"]
            driver.evaluate("chrome.extension.getViews({type:'popup'})[0].close()")
            wait_for("chrome.extension.getViews({type:'popup'}).length === 0")
            shop.goto(api + "/checkout?clean")
            shop.bring_to_front()
            browser.send("Extensions.triggerAction", {"id": extension_id, "targetId": target})
            audit()
            clean = requests.get(api + "/history", timeout=4).json()[0]
            assert clean["report"]["fairness_score"] == 100 and not clean["report"]["detected_patterns"]
            assert Decimal(clean["report"]["final_total"]) == 530
            assert requests.delete(api + "/history/" + str(clean["id"]), timeout=4).status_code == 204
            assert len(requests.get(api + "/history", timeout=4).json()) == 1
        finally:
            context.close()


def test_streamlit_upload_compare_history(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "ui.db")
    monkeypatch.setattr(extractor, "generate_structured", fixture_model)
    with local_server(main.app) as api, sync_playwright() as playwright:
        with socket.socket() as free_port:
            free_port.bind(("127.0.0.1", 0))
            port = free_port.getsockname()[1]
        process = subprocess.Popen(
            [sys.executable, "-m", "streamlit", "run", "frontend/app.py",
             "--server.headless=true", "--server.address=127.0.0.1", f"--server.port={port}"],
            cwd=ROOT, env=os.environ | {"CHECKOUT_API_URL": api},
        )
        try:
            url = f"http://127.0.0.1:{port}"
            for _ in range(100):
                try:
                    if requests.get(url + "/_stcore/health", timeout=.5).ok:
                        break
                except requests.ConnectionError:
                    pass
                time.sleep(.1)
            browser = playwright.chromium.launch(channel="chromium")
            page = browser.new_page()
            page.goto((ROOT / "demo/checkout.html").as_uri() + "?clean")
            screenshot = page.screenshot()
            page.goto(url)
            page.locator('input[type="file"]').first.set_input_files(
                {"name": "checkout.png", "mimeType": "image/png", "buffer": screenshot})
            page.get_by_text("Compare an earlier cart screenshot").click()
            page.locator('input[type="file"]').nth(1).set_input_files(
                {"name": "cart.png", "mimeType": "image/png", "buffer": screenshot})
            page.get_by_role("button", name="Audit Checkout", exact=True).click()
            page.get_by_text("Both screens list the same or fewer fees.", exact=True).wait_for()
            page.get_by_text("Final total — INR 530", exact=True).wait_for()
            assert len(requests.get(api + "/history", timeout=4).json()) == 1
            page.get_by_role("button", name="Delete scan", exact=True).click()
            page.get_by_text("Your completed audits will appear here.").wait_for()
            assert requests.get(api + "/history", timeout=4).json() == []
            browser.close()
        finally:
            process.terminate()
            process.wait(15)
