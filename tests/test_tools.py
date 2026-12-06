from decimal import Decimal, localcontext

import pytest
from pydantic import ValidationError

from backend.agent.tools import (
    audit_drip_pricing, calculate_fairness_score, detect_basket_sneaking,
    detect_urgency_and_shaming, lookup_ccpa_guideline,
)
from backend.schemas import (
    AuditReport, CheckoutData, DetectedPattern, ExtraFee, LineItem, UrgencyElement,
)


def checkout(**changes):
    fields = dict(platform_name="Example Shop", items=[dict(name="Tea", listed_price=100)],
                  subtotal=100, final_total=100)
    return CheckoutData.model_validate(fields | changes)


def fee(label, amount, optional=False, preselected=False):
    return ExtraFee(label=label, amount=amount, is_optional=optional, is_preselected=preselected)


def test_clean_checkout():
    data = checkout()
    audit = audit_drip_pricing(data)
    assert audit.base_items_total == audit.listed_sum == 100
    assert audit.extra_fee_total == audit.hidden_fee_pct == audit.difference == 0
    assert audit.matches_final_total
    assert detect_basket_sneaking(data) == detect_urgency_and_shaming(data) == []
    assert calculate_fairness_score([]) == 100


@pytest.mark.parametrize(("final", "difference"), [("4.30", 0), ("5.30", 1), ("2.30", -2)])
def test_drip_pricing_uses_unit_prices_and_charged_fees(final, difference):
    data = checkout(items=[dict(name="Tea", listed_price="0.10", quantity=3),
                           dict(name="Bread", listed_price="3.00")],
                    extra_fees=[fee("Handling", "0.60"), fee("Delivery", "0.40")],
                    subtotal=4, final_total=final)
    audit = audit_drip_pricing(data)
    assert audit.base_items_total == Decimal("3.30")
    assert audit.extra_fee_total == 1
    assert audit.hidden_fee_pct == Decimal("30.30")
    assert audit.listed_sum == Decimal("4.30")
    assert audit.difference == difference
    assert audit.matches_final_total == (difference == 0)


@pytest.mark.parametrize("amount", [0, 12])
def test_zero_base(amount):
    result = audit_drip_pricing(checkout(items=[], extra_fees=[fee("Handling", amount)],
                                         subtotal=0, final_total=amount))
    assert result.hidden_fee_pct is None
    assert result.matches_final_total


def test_rounds_only_final_percentage_and_ignores_ambient_precision():
    data = checkout(items=[dict(name="A", listed_price=32)],
                    extra_fees=[fee("Handling", "0.04")], final_total="32.04")
    with localcontext() as context:
        context.prec = 2
        audit = audit_drip_pricing(data)
    assert audit.hidden_fee_pct == Decimal("0.13")
    assert audit.matches_final_total


@pytest.mark.parametrize("label", ["Donation", "Tip", "Insurance", "Priority delivery"])
def test_basket_sneaking_preserves_charge_and_evidence(label):
    data = checkout(extra_fees=[fee(label, 5, True, True), fee("Tax", 2, False, True),
                                fee("User-selected tip", 3, True), fee("Sample", 0, True, True)],
                    final_total=110)
    [finding] = detect_basket_sneaking(data)
    assert (finding.pattern_key, finding.financial_impact, finding.severity) == (
        "basket_sneaking", 5, "High")
    assert label in finding.evidence
    assert audit_drip_pricing(data).matches_final_total


def test_pressure_evidence_and_neutral_copy():
    elements = [
        ("countdown", "Offer expires in 00:15"), ("scarcity", "Just one left"),
        ("confirm_shaming", "No, I enjoy wasting money"), ("other", "Continue shopping"),
    ]
    data = checkout(urgency_elements=[dict(element_type=k, text=t) for k, t in elements])
    findings = detect_urgency_and_shaming(data)
    assert [p.pattern_key for p in findings] == ["false_urgency", "false_urgency", "confirm_shaming"]
    assert [p.evidence for p in findings] == [t for _, t in elements[:3]]
    assert all(p.financial_impact is None and p.severity == "Medium" for p in findings)


@pytest.mark.parametrize(("key", "number"), [
    ("false_urgency", 1), ("basket_sneaking", 2), ("confirm_shaming", 3),
    ("interface_interference", 6), ("drip_pricing", 8),
])
def test_local_guidelines(key, number, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    rule = lookup_ccpa_guideline(key)
    assert rule["ccpa_name"].lower() == key.replace("_", " ")
    assert rule["source"].endswith(f"Annexure 1({number})")
    assert rule["definition"] and rule["red_flags"][0] and rule["examples"][0]
    rule["red_flags"].clear()
    assert lookup_ccpa_guideline(key)["red_flags"]


def test_unknown_guideline():
    with pytest.raises(KeyError):
        lookup_ccpa_guideline("unknown")


@pytest.mark.parametrize(("levels", "score"), [
    (["Low"], 95), (["Medium"], 85), (["High"], 75),
    (["High", "Medium", "Low"], 55), (["High"] * 4, 0), (["High"] * 5, 0),
])
def test_fairness_score(levels, score):
    findings = [DetectedPattern(pattern_key="drip_pricing", ccpa_name="Drip Pricing",
                                severity=level, evidence="Fee appeared at payment")
                for level in levels]
    assert calculate_fairness_score(findings) == score


@pytest.mark.parametrize("tool", [audit_drip_pricing, detect_basket_sneaking, detect_urgency_and_shaming])
def test_unreadable_checkout(tool):
    data = CheckoutData(platform_name="Example Shop", is_readable=False, unreadable_reason="Blurred")
    with pytest.raises(ValueError, match="Blurred"):
        tool(data)


@pytest.mark.parametrize(("model", "fields"), [
    (CheckoutData, dict(platform_name="Shop")),
    (CheckoutData, dict(platform_name="Shop", is_readable=False)),
    (LineItem, dict(name="Tea", listed_price=-1)),
    (LineItem, dict(name="Tea", listed_price=1, quantity=0)),
    (LineItem, dict(name="Tea", listed_price=1, quantity=1.5)),
    (ExtraFee, dict(label="Tax", amount="NaN", is_optional=False, is_preselected=False)),
    (UrgencyElement, dict(text="Only one left", element_type="unknown")),
    (DetectedPattern, dict(pattern_key="drip_pricing", ccpa_name="Drip Pricing",
                           severity="Critical", evidence="Fee")),
])
def test_schema_rejects_invalid_inputs(model, fields):
    with pytest.raises(ValidationError):
        model.model_validate(fields)


def test_audit_report_round_trip_and_score_bounds():
    report = AuditReport(platform_name="Shop", base_items_total=10, hidden_fees_total=0,
                         hidden_fee_pct=0, final_total=10, fairness_score=100,
                         detected_patterns=[], plain_english_summary="The displayed amounts add up.")
    assert AuditReport.model_validate_json(report.model_dump_json()) == report
    for invalid in (-1, 101):
        with pytest.raises(ValidationError):
            AuditReport.model_validate(report.model_dump() | {"fairness_score": invalid})
