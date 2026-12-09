"""Fictional checkout observations for the offline demos."""
from decimal import Decimal

from backend.agent.graph import AuditState, report_node, tool_audit_node
from backend.schemas import AuditReport, CheckoutData, ExtraFee, LineItem, UrgencyElement


CLEAN = "Clean Checkout"
DRIP = "Drip Pricing & Hidden Fees"
BASKET = "Basket Sneaking & False Urgency"
DEMO_LABELS = (CLEAN, DRIP, BASKET)


def run_demo_checkout(label: str) -> AuditReport:
    cart = CheckoutData(
        platform_name=f"Demo · {label}",
        items=[LineItem(name="Pantry box", listed_price=Decimal("500"))],
        extra_fees=[ExtraFee(label="Delivery", amount=Decimal("30"), is_optional=False, is_preselected=False)],
        final_total=Decimal("530"),
        fee_list_complete=True,
    )
    state: AuditState = {"checkout": cart}
    if label == CLEAN:
        summary = "The listed items and delivery fee reconcile with the displayed total."
    elif label == DRIP:
        state["earlier"] = cart
        state["checkout"] = cart.model_copy(update={
            "extra_fees": [
                *cart.extra_fees,
                ExtraFee(label="Platform fee", amount=Decimal("35"), is_optional=False, is_preselected=False),
            ],
            "final_total": Decimal("570"),
        })
        summary = "A platform fee appears at checkout, and the final total exceeds the itemized amounts."
    elif label == BASKET:
        state["checkout"] = cart.model_copy(update={
            "extra_fees": [
                *cart.extra_fees,
                ExtraFee(label="Order protection", amount=Decimal("20"), is_optional=True, is_preselected=True),
            ],
            "urgency_elements": [UrgencyElement(text="Offer expires in 00:30", element_type="countdown")],
            "final_total": Decimal("550"),
        })
        summary = "Optional order protection is already selected, and an offer countdown creates pressure to pay."
    else:
        raise ValueError(f"Unknown demo checkout: {label}")
    state.update(tool_audit_node(state))
    state["summary"] = summary
    return report_node(state)["report"]
