"""Exercise the compiled graph and real SDK serialization with an offline transport."""
import base64
import json
from decimal import Decimal

import httpx
import pytest
from google.genai import errors
from pydantic import SecretStr, ValidationError

from backend.agent import extractor, graph


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
    "/x8AAwMCAO+jkasAAAAASUVORK5CYII="
)
READABLE = {
    "platform_name": "Grocer", "items": [{"name": "Tea", "listed_price": "10.10", "quantity": 2}],
    "extra_fees": [{"label": "Tip", "amount": "2", "is_optional": True, "is_preselected": True}],
    "urgency_elements": [{"element_type": "countdown", "text": "Hurry!"}],
    "final_total": "23.20",
}
SUMMARY = {"observation": "The checkout includes a preselected tip.",
           "next_step": "Review the tip before paying."}


@pytest.fixture
def gemini(monkeypatch, tmp_path):
    calls = []
    replies = []
    monkeypatch.setenv("GEMINI_API_KEY", "offline-test")
    monkeypatch.setenv("GEMINI_MODEL", "test-primary")
    monkeypatch.setattr(extractor, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setenv("LANGSMITH_TRACING", "false")

    def send(client, request, **kwargs):
        calls.append((request.url.path, json.loads(request.content)))
        reply = replies.pop(0)
        if isinstance(reply, int):
            return httpx.Response(reply, request=request, json={"error": {"code": reply, "message": "test error"}})
        return httpx.Response(200, request=request, json={
            "candidates": [{"content": {"role": "model", "parts": [{"text": json.dumps(reply)}]}}]
        })

    monkeypatch.setattr(httpx.Client, "send", send)
    return replies, calls


def test_readable_workflow(gemini):
    replies, calls = gemini
    replies.extend([READABLE, SUMMARY])
    report = graph.run_checkout_audit(PNG, {"checked": ["Tip"]})
    assert (report.base_items_total, report.hidden_fees_total, report.hidden_fee_pct,
            report.final_total, report.fairness_score) == (
                Decimal("20.20"), 2, Decimal("9.90"), Decimal("23.20"), 45)
    assert [p.pattern_key for p in report.detected_patterns] == [
        "basket_sneaking", "false_urgency", "drip_pricing"]
    assert report.detected_patterns[-1].financial_impact == 1
    assert all("Annexure 1" in p.guideline_source for p in report.detected_patterns)
    assert report.plain_english_summary == " ".join(SUMMARY.values())
    first, second = [body for _, body in calls]
    parts = first["contents"][0]["parts"]
    assert parts[0]["inlineData"]["mimeType"] == "image/png"
    assert base64.urlsafe_b64decode(parts[0]["inlineData"]["data"]) == PNG
    assert '"checked": ["Tip"]' in parts[1]["text"]
    for body in [first, second]:
        assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert set(second["generationConfig"]["responseSchema"]["properties"]) == set(SUMMARY)
    assert "Hurry!" not in str(second)


def test_unreadable_short_circuits(gemini, monkeypatch):
    replies, calls = gemini
    replies.append({"platform_name": "Unknown", "is_readable": False, "unreadable_reason": "Blurry prices"})
    monkeypatch.setattr(graph.tools, "audit_drip_pricing", lambda _: pytest.fail("audit ran"))
    with pytest.raises(graph.UnreadableCheckoutError, match="Blurry prices"):
        graph.run_checkout_audit(PNG)
    assert len(calls) == 1


def test_invalid_input_stops_locally(gemini):
    with pytest.raises(graph.UnreadableCheckoutError, match="PNG or JPEG"):
        graph.run_checkout_audit(b"")
    assert not gemini[1]


@pytest.mark.parametrize("code", [429, 503])
def test_fallback_and_jpeg(gemini, code):
    replies, calls = gemini
    replies.extend([code, READABLE])
    assert extractor.extract_checkout(b"\xff\xd8\xff\xe0").is_readable
    assert [url.split("/")[-1] for url, _ in calls] == [
        "test-primary:generateContent", "gemini-2.5-flash-lite:generateContent"]
    assert calls[1][1]["contents"][0]["parts"][0]["inlineData"]["mimeType"] == "image/jpeg"


@pytest.mark.parametrize(("model", "code"), [("test-primary", 403), (extractor.FALLBACK_MODEL, 503)])
def test_errors_do_not_trigger_unrelated_or_duplicate_fallback(gemini, monkeypatch, model, code):
    monkeypatch.setenv("GEMINI_MODEL", model)
    replies, calls = gemini
    replies.append(code)
    with pytest.raises(errors.APIError) as error:
        extractor.extract_checkout(PNG)
    assert error.value.code == code and len(calls) == 1


@pytest.mark.parametrize("invalid", [
    SUMMARY | {"fairness_score": 100}, SUMMARY | {"observation": "Your score is 100."},
    SUMMARY | {"next_step": "Review the tip. Pay now."},
])
def test_rejects_summary_overrides_and_extra_sentences(gemini, invalid):
    gemini[0].extend([READABLE, invalid])
    with pytest.raises(ValidationError):
        graph.run_checkout_audit(PNG)


def test_clean_checkout_with_default_model(gemini, monkeypatch):
    monkeypatch.delenv("GEMINI_MODEL")
    replies, calls = gemini
    summary = {"observation": "The listed charges match the total.", "next_step": "Review the order before paying."}
    replies.extend([{"platform_name": "Shop", "items": [{"name": "Rice", "listed_price": "15"}],
                     "final_total": "15"}, summary])
    report = graph.run_checkout_audit(PNG)
    assert report.fairness_score == 100 and report.detected_patterns == []
    assert all("gemini-2.5-flash:" in url for url, _ in calls)


def test_visitor_key_is_used_for_both_images_and_summary_then_discarded(gemini, monkeypatch):
    send = httpx.Client.send
    sent_keys = []

    def record_key(client, request, **kwargs):
        sent_keys.append(request.headers.get("x-goog-api-key"))
        return send(client, request, **kwargs)

    monkeypatch.setattr(httpx.Client, "send", record_key)
    replies, calls = gemini
    replies.extend([READABLE, READABLE, SUMMARY, READABLE, SUMMARY])
    report = graph.run_checkout_audit(PNG, earlier_image=PNG, api_key=SecretStr("visitor-test-key"))
    assert report.fairness_score == 45
    assert "visitor-test-key" not in report.model_dump_json()
    graph.run_checkout_audit(PNG)
    assert sent_keys == ["visitor-test-key"] * 3 + ["offline-test"] * 2
    assert all("visitor-test-key" not in str(body) for _, body in calls)
