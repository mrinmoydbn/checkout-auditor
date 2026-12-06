from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from backend import database, main
from backend.agent.graph import UnreadableCheckoutError
from backend.schemas import AuditReport

PNG = b"\x89PNG\r\n\x1a\n" + b"test screenshot"
IMAGE = {"image": ("checkout.png", PNG, "image/png")}


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "audits.db")
    agent = Mock(return_value=AuditReport(
        platform_name="Shop", currency="INR", base_items_total="50.05",
        hidden_fees_total="2.50", hidden_fee_pct="5.00", final_total="52.55",
        fairness_score=75, detected_patterns=[dict(
            pattern_key="basket_sneaking", ccpa_name="Basket Sneaking", severity="High",
            evidence="Tip was preselected.", financial_impact="2.50")],
        plain_english_summary="The tip was preselected. Review it before paying.",
    ))
    monkeypatch.setattr(main, "run_checkout_audit", agent)
    with TestClient(main.app) as client:
        yield client, agent


def test_health_and_empty_history(api):
    client, agent = api
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/history").json() == []
    agent.assert_not_called()


def test_audit_and_durable_recent_history(api):
    client, agent = api
    first = client.post("/audit", files=IMAGE)
    assert first.status_code == 200
    assert first.json() == agent.return_value.model_dump(mode="json")
    agent.assert_called_once_with(PNG, None)
    agent.return_value = agent.return_value.model_copy(update={"platform_name": "Second"})
    second = client.post("/audit", files=IMAGE, data={"dom_signals": '{"checked":["Tip"]}'})
    agent.assert_called_with(PNG, {"checked": ["Tip"]})
    with TestClient(main.app) as reopened:
        history = reopened.get("/history").json()
        assert [entry["report"] for entry in history] == [second.json(), first.json()]
        assert history[0]["id"] > history[1]["id"]
        assert history[0]["created_at"].endswith("Z")
        assert reopened.get("/history?limit=1").json() == history[:1]
        assert reopened.get("/history?limit=0").status_code == 422


@pytest.mark.parametrize("signals", ["{", "[]", "null"])
def test_invalid_signals(api, signals):
    client, agent = api
    assert client.post("/audit", files=IMAGE, data={"dom_signals": signals}).status_code == 422
    agent.assert_not_called()
    assert client.get("/history").json() == []


@pytest.mark.parametrize(("files", "status"), [
    ({}, 422), ({"image": ("bad.png", b"bad", "image/png")}, 415),
    ({"image": ("large.png", PNG + bytes(10 * 1024 * 1024), "image/png")}, 413),
])
def test_invalid_upload(api, files, status):
    client, agent = api
    assert client.post("/audit", files=files).status_code == status
    agent.assert_not_called()


def test_unreadable_screenshot(api):
    client, agent = api
    agent.side_effect = UnreadableCheckoutError("Blurry prices")
    result = client.post("/audit", files=IMAGE)
    assert result.status_code == 422
    assert result.json()["detail"] == "Blurry prices"
    assert client.get("/history").json() == []


@pytest.mark.parametrize("origin", ["http://localhost:8501", "chrome-extension://" + "a" * 32])
def test_cors(api, origin):
    client, _ = api
    response = client.options("/audit", headers={
        "Origin": origin, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "Content-Type",
    })
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
