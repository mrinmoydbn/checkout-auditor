import pytest
from backend.agent import tools
from backend.schemas import CheckoutData


def checkout(**updates):
    fields = dict(platform_name="Grocer", items=[dict(name="Basket", listed_price=500)],
                  fee_list_complete=True, final_total=500)
    return CheckoutData.model_validate(fields | updates)


def test_price_reconciliation_and_comparison():
    fee = dict(label="Delivery", amount=30, is_optional=False, is_preselected=False)
    data = checkout(extra_fees=[fee], discount_total=10, final_total=525)
    assert tools.audit_drip_pricing(data).difference == 5
    note, findings = tools.compare_cart(data, checkout())
    assert findings[0].financial_impact == 30 and "Delivery" in note
    assert not tools.compare_cart(data, data)[1]
    assert not tools.compare_cart(data, checkout(fee_list_complete=False))[1]
    assert not tools.compare_cart(data, checkout(currency="USD"))[1]


@pytest.mark.parametrize(("decline_color", "count"), [("rgb(255, 255, 255)", 1), ("rgb(40, 40, 40)", 0)])
def test_obscured_and_ordinary_alternatives(decline_color, count):
    base = dict(group="dialog", visibility="visible", background="rgb(255, 255, 255)")
    pair = [base | dict(label="Add protection", color="rgb(0, 0, 0)"),
            base | dict(label="Continue without protection", color=decline_color)]
    assert len(tools.measured_choices({"choices": pair})) == count
    pair[1]["group"] = "other"
    assert not tools.measured_choices({"choices": pair})


def test_unique_control_and_duplicate_evidence():
    data = checkout(extra_fees=[dict(label="Tip", amount=5, is_optional=True, is_preselected=True)])
    findings = tools.detect_basket_sneaking(data)
    box = dict(label="Tip ₹5 (optional)", control_id="one", default_checked=True, editable=True)
    tools.bind_controls(findings, {"checked_checkboxes": [box, box | {"control_id": "two"}]})
    assert findings[0].control_id is None
    tools.bind_controls(findings, {"checked_checkboxes": [box]})
    unique, score = tools.score_findings(findings * 2)
    assert score == 75 and len(unique) == 1 and unique[0].control_id == "one"
    assert unique[0].score_deduction == 25


def test_ocr_price_glyph_and_wrong_amount():
    data = checkout(extra_fees=[dict(label="Tip ‹5 (optional)", amount=5, is_optional=True, is_preselected=True)])
    findings = tools.detect_basket_sneaking(data)
    box = dict(label="Tip ₹10", control_id="one", editable=True)
    tools.bind_controls(findings, {"checked_checkboxes": [box]})
    assert findings[0].control_id is None
    tools.bind_controls(findings, {"checked_checkboxes": [box | {"label": "Tip ₹5"}]})
    assert findings[0].control_id == "one"
