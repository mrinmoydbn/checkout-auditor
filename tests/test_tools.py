from decimal import Decimal, localcontext

import pytest
from pydantic import ValidationError
from backend.agent import tools
from backend.agent.graph import report_node, tool_audit_node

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


def audit(data, **state):
    state["checkout"] = data
    state.update(tool_audit_node(state))
    state["summary"] = "Review the checkout. Check the listed fees."
    return report_node(state)["report"]


@pytest.mark.parametrize("items", [[], [dict(name="Book", listed_price=0)]])
def test_amazon_india_falls_back_to_visible_item_subtotal(items):
    report = audit(checkout(
        platform_name="Amazon India", items=items, subtotal=649.0,
        extra_fees=[fee("Delivery", 40), fee("Marketplace Fee", 5)],
        discount_total=40.0, fee_offsets=[40], final_total=654.0,
    ))
    assert report.base_items_total == Decimal("649.00")
    assert report.net_extra_fees == Decimal("5.00")
    assert report.unexplained_difference == Decimal("0.00")


def test_amazon_india_free_delivery_and_passive_prime():
    data = checkout(
        platform_name="Amazon India", items=[dict(name="Book", listed_price=649)],
        subtotal=649, final_total=654, extra_fees=[fee("Delivery", 40), fee("Marketplace Fee", 5)],
        fee_offsets=[40], discount_total=40,
        urgency_elements=[dict(element_type="countdown", text="If you order in the next 9 hours and 17 minutes")],
        subscription_elements=[dict(text="Join Prime at ₹399/year", is_recurring=True)],
    )
    report = audit(data)
    assert report.net_extra_fees == 5 and report.unexplained_difference == 0
    assert report.itemized_fees_total == 45 and report.discounts == 40
    assert report.fairness_score == 80
    findings = {p.pattern_key: p for p in report.detected_patterns}
    assert set(findings) == {"drip_pricing", "false_urgency"}
    assert "Marketplace Fee" in findings["drip_pricing"].evidence
    assert findings["drip_pricing"].severity == "Medium"
    assert findings["false_urgency"].severity == "Low"
    assert findings["false_urgency"].score_deduction == 5
    assert "delivery cutoff" in findings["false_urgency"].evidence.lower()


@pytest.mark.parametrize("label", [
    "Marketplace fee", "PLATFORM-FEE", "Handling charges", "Convenience Fee",
    "Processing fee", "Surge fee", "Small-cart fee", "Packaging fee",
])
def test_surcharge_threshold_and_comparison(label):
    data = checkout(extra_fees=[fee(label, 5)], final_total=105)
    assert audit(data).fairness_score == 85
    assert audit(data, earlier=checkout(fee_list_complete=True)).fairness_score == 75
    assert audit(checkout(extra_fees=[fee(label, "5.001")], final_total="105.001")).fairness_score == 75
    assert audit(checkout(extra_fees=[fee(label, 5)], final_total=110)).fairness_score == 75


def test_shipping_and_fee_credits():
    assert audit(checkout(extra_fees=[fee("Shipping Fee", 30)], final_total=130)).fairness_score == 100
    assert audit(checkout(extra_fees=[fee("Packaging fee", 2, True)], final_total=102)).fairness_score == 100
    waived = audit(checkout(extra_fees=[fee("Platform fee", 3)], fee_offsets=[5], final_total=98))
    assert waived.net_extra_fees == 0 and waived.fairness_score == 100
    coupon = audit(checkout(extra_fees=[fee("Platform fee", 3)], discount_total=10, final_total=93))
    assert coupon.net_extra_fees == 3 and coupon.fairness_score == 85


@pytest.mark.parametrize(("text", "kind", "restart", "score"), [
    ("Order within 2 hrs for delivery by Monday", "countdown", False, 95),
    ("Arriving by Tuesday if you order in the next 2 hours", "other", False, 95),
    ("Only 1 left!", "scarcity", False, 85),
    ("Deal ends in 02:59", "countdown", False, 85),
    ("Deal ends in 02:59", "countdown", True, 75),
])
def test_cutoffs_and_resets(text, kind, restart, score):
    data = checkout(urgency_elements=[dict(text=text, element_type=kind)])
    assert audit(data, dom_signals={"timer_restarts": [text] if restart else []}).fairness_score == score


@pytest.mark.parametrize("wording", ["Uncheck if you do not want updates", "Don’t opt out", "Decline to skip"])
def test_trick_questions(wording):
    result = audit(checkout(checkbox_wording=[wording, wording, "Opt out of marketing", "No thanks"]))
    assert result.fairness_score == 85
    assert [p.pattern_key for p in result.detected_patterns] == ["trick_question"]


@pytest.mark.parametrize(("flags", "score"), [
    (dict(is_preselected=True), 75), (dict(is_bundled=True), 75),
    (dict(is_default_step=True), 85), (dict(is_default_step=True, terms_clear=True), 100),
    ({}, 100),
])
def test_recurring_mandates(flags, score):
    data = checkout(subscription_elements=[dict(text="UPI AutoPay mandate", **flags),
                                          dict(text="One-time payment", is_bundled=True)])
    assert audit(data).fairness_score == score


@pytest.mark.parametrize(("claim", "score"), [
    (dict(claimed_pct=50), 95),
    (dict(struck_price=100, current_price=80), 95),
    (dict(struck_price=100, current_price=80, claimed_pct=50), 85),
    (dict(struck_price=100, current_price=80, claimed_pct=20, prior_price_shown=True), 100),
    (dict(struck_price=300, current_price=200, claimed_pct=33, prior_price_shown=True), 100),
    (dict(struck_price=0, current_price=80), 85),
    (dict(struck_price=80, current_price=90, prior_price_shown=True), 85),
])
def test_prior_price_basis_and_math(claim, score):
    data = checkout(discount_claims=[dict(text="Tea promotion", **claim)])
    assert audit(data).fairness_score == score


def test_legacy_report_loads_without_net_fees():
    old = audit(checkout()).model_dump(exclude={"net_extra_fees"})
    assert AuditReport.model_validate(old).net_extra_fees is None


def test_conflicting_duplicate_claims_keep_strongest_evidence():
    result = audit(checkout(discount_claims=[
        dict(text="Tea 50% off", claimed_pct=50),
        dict(text="Tea 50% off", claimed_pct=50, struck_price=100, current_price=80),
    ]))
    assert result.fairness_score == 85 and len(result.detected_patterns) == 1


def test_annual_membership_requires_active_checkout_context():
    offers = [dict(text="Join Prime at ₹399/year", is_bundled=True),
              dict(text="Try another plan at ₹99/month")]
    assert audit(checkout(subscription_elements=offers)).fairness_score == 75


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
