"""Explicit live Gemini check using only the bundled synthetic checkout."""
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright
from google.genai.errors import APIError

from backend.agent.graph import run_checkout_audit
from tests.browser_acceptance import run_shopper_journey

ROOT = Path(__file__).resolve().parents[1]


def test_live_extension(tmp_path, monkeypatch):
    run_shopper_journey(tmp_path, monkeypatch)


def test_live_clean_checkout():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chromium")
        page = browser.new_page()
        page.goto((ROOT / "demo/checkout.html").as_uri() + "?clean")
        screenshot = page.screenshot()
        browser.close()
    try:
        report = run_checkout_audit(screenshot)
    except APIError as exc:
        pytest.fail(f"Gemini returned HTTP {exc.code} ({exc.status}). Check model access, quota and credentials.", pytrace=False)
    assert report.base_items_total == 500
    assert report.itemized_fees_total == 30
    assert report.final_total == 530
    assert report.unexplained_difference == 0
    assert report.fairness_score == 100 and not report.detected_patterns
