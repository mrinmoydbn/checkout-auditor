"""Offline verification of structured checkout observations."""
import json
import re
from collections import Counter
from dataclasses import dataclass
from decimal import Context, Decimal, ROUND_HALF_UP, localcontext
from pathlib import Path
from typing import TypedDict

from backend.schemas import CheckoutData, ChoicePair, DetectedPattern, PatternKey, Severity


class Guideline(TypedDict):
    ccpa_name: str
    source: str
    definition: str
    red_flags: list[str]
    examples: list[str]


@dataclass(frozen=True)
class PricingAudit:
    base_items_total: Decimal
    extra_fee_total: Decimal
    net_extra_fees: Decimal
    discounts: Decimal
    hidden_fee_pct: Decimal | None
    listed_sum: Decimal
    difference: Decimal
    matches_final_total: bool


def lookup_ccpa_guideline(pattern_key: str) -> Guideline:
    """Return a fresh copy of the local rule. Unknown keys raise KeyError."""
    path = Path(__file__).with_name("ccpa_rules.json")
    return json.loads(path.read_text(encoding="utf-8"))[pattern_key]


def _require_readable(data: CheckoutData) -> None:
    if not data.is_readable:
        raise ValueError(f"Unreadable checkout: {data.unreadable_reason}")


def audit_drip_pricing(data: CheckoutData) -> PricingAudit:
    """Measure charged extras against unit-price totals, independent of disclosure.

    The percentage is undefined for a zero base. A positive difference is
    an unexplained charge, while a negative one can indicate a discount.
    """
    _require_readable(data)
    assert data.final_total is not None  # Enforced by CheckoutData.
    quantity_digits = max((len(str(item.quantity)) for item in data.items), default=1)
    with localcontext(Context(prec=48 + quantity_digits, rounding=ROUND_HALF_UP)):
        base = sum((item.listed_price * item.quantity for item in data.items), Decimal(0))
        if base == 0 and data.subtotal is not None and data.subtotal > 0:
            base = data.subtotal
        fees = sum((fee.amount for fee in data.extra_fees), Decimal(0))
        offsets = sum(data.fee_offsets, Decimal(0))
        discounts = max(data.discount_total, offsets)
        net = max(Decimal(0), fees - offsets)
        listed = base + fees - discounts
        difference = data.final_total - listed
        pct = (fees * 100 / base).quantize(Decimal("0.01")) if base else None
        return PricingAudit(base, fees, net, discounts, pct, listed, difference, difference == 0)


def _label(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


_SURCHARGE = re.compile(
    r"\b(?:market ?place|platform|handling|convenience|processing|surge|small ?cart|packaging)"
    r"(?: (?:fees?|charges?|surcharges?)\b|$)"
)


def detect_drip_pricing(data: CheckoutData, pricing: PricingAudit,
                        comparison: list[DetectedPattern]) -> list[DetectedPattern]:
    """Consolidate the surcharge, comparison and reconciliation signals once."""
    mandatory = [fee for fee in data.extra_fees if not fee.is_optional and fee.amount > 0
                 and _SURCHARGE.search(_label(fee.label))]
    new_labels = {_label(p.fee_label) for p in comparison if p.fee_label}
    if mandatory and pricing.net_extra_fees > 0:
        with localcontext(Context(prec=48)):
            amount = min(pricing.net_extra_fees, sum(f.amount for f in mandatory))
            above_threshold = amount * 100 > pricing.base_items_total * 5
        introduced = any(_label(f.label) in new_labels for f in mandatory)
        high = introduced or above_threshold or not pricing.matches_final_total
        details = [f"{fee.label} ({data.currency} {fee.amount})" for fee in mandatory]
        evidence = "Mandatory checkout charges: " + ", ".join(details) + "."
        if introduced:
            evidence += " A charge first appears on the later screen."
        if not pricing.matches_final_total:
            evidence += f" Unexplained difference: {data.currency} {pricing.difference}."
        return [DetectedPattern(
            pattern_key="drip_pricing", ccpa_name="Drip Pricing", severity="High" if high else "Medium",
            evidence=evidence, financial_impact=amount,
            uncertainty="Check when these charges were first disclosed.",
        )]
    if pricing.difference > 0:
        return [DetectedPattern(
            pattern_key="drip_pricing", ccpa_name="Drip Pricing", severity="Medium",
            evidence=f"The final total exceeds the listed items and fees by {data.currency} {pricing.difference}.",
            financial_impact=pricing.difference,
            uncertainty="A difference alone does not establish when a fee was disclosed.",
        )]
    return comparison if pricing.net_extra_fees > 0 else []


def detect_basket_sneaking(data: CheckoutData) -> list[DetectedPattern]:
    """Identify optional paid extras already selected on the user's behalf."""
    _require_readable(data)
    name = lookup_ccpa_guideline("basket_sneaking")["ccpa_name"]
    return [
        DetectedPattern(
            pattern_key="basket_sneaking", ccpa_name=name, severity="High",
            evidence=f"{fee.label} is included as a selected optional charge ({data.currency} {fee.amount}).",
            fee_label=fee.label,
            uncertainty="A single checkout view cannot establish who selected this option.",
            financial_impact=fee.amount,
        )
        for fee in data.extra_fees
        if fee.is_optional and fee.is_preselected and fee.amount > 0
    ]


def detect_urgency_and_shaming(data: CheckoutData, timer_restarts: list[str] | None = None) -> list[DetectedPattern]:
    """Flag classified screen elements and retain the exact wording for review."""
    _require_readable(data)
    keys: dict[str, PatternKey] = {
        "countdown": "false_urgency", "scarcity": "false_urgency",
        "confirm_shaming": "confirm_shaming",
    }
    findings = []
    resets = {_label(line) for line in timer_restarts or [] if isinstance(line, str) and line.strip()}
    for element in data.urgency_elements:
        key = keys.get(element.element_type)
        wording = _label(element.text)
        ordering = re.search(r"\border (?:in the next|within|by|before)\b", wording)
        logistics = re.search(r"\b(delivery|deliver|arriving|arrives|dispatch|shipping|ships)\b", wording)
        deal = re.search(r"\b(deal|offer|sale|discount|price|stock|left|expires)\b", wording)
        cutoff = not deal and (ordering or (logistics and element.element_type == "countdown"))
        reset = element.element_type == "countdown" and bool(wording) and any(
            f" {wording} " in f" {line} " for line in resets
        )
        if cutoff and not reset and element.element_type in ("countdown", "other"):
            findings.append(DetectedPattern(
                pattern_key="false_urgency", ccpa_name="Delivery cutoff", severity="Low",
                evidence=f"Delivery cutoff: {element.text}",
                uncertainty="This may be a routine dispatch deadline. It does not prove fake scarcity or a price deadline.",
            ))
            continue
        if key is not None:
            findings.append(DetectedPattern(
                pattern_key=key, ccpa_name=lookup_ccpa_guideline(key)["ccpa_name"],
                severity="High" if reset else "Medium", evidence=element.text,
                uncertainty=("Two scans showed the labelled timer at zero and then running again." if reset else
                             "The wording creates pressure. Availability or expiry needs independent verification."
                             if key == "false_urgency" else "Review the opt-out wording in context."),
            ))
    return findings


_DOUBLE_NEGATIVE = re.compile(
    r"\b(?:uncheck|untick|deselect|disable)\b.{0,55}\b(?:do not|don t|dont|never|not)\b"
    r"|\b(?:don t|dont|do not|never)\s+(?:opt out|unsubscribe|uncheck|decline|skip)\b"
    r"|\b(?:decline|refuse)\s+to\s+(?:skip|opt out|unsubscribe)\b"
)


def detect_trick_questions(data: CheckoutData) -> list[DetectedPattern]:
    _require_readable(data)
    return [DetectedPattern(
        pattern_key="trick_question", ccpa_name="Trick Question", severity="Medium", evidence=text,
        uncertainty="Check which state actually opts you in. The wording contains two reversals.",
    ) for text in data.checkbox_wording if _DOUBLE_NEGATIVE.search(_label(text))]


def detect_subscription_traps(data: CheckoutData) -> list[DetectedPattern]:
    _require_readable(data)
    findings = []
    for offer in data.subscription_elements:
        selected = offer.is_preselected or offer.is_bundled
        if not selected and not offer.is_default_step:
            continue
        recurring = offer.is_recurring or re.search(
            r"\b(auto[\s-]?renew\w*|auto[\s-]?pay|recurring|renews|monthly|yearly|annually|per month|per year)\b"
            r"|/\s*(?:month|year|mo|yr)\b", offer.text.casefold(),
        )
        if not recurring or (not selected and offer.terms_clear):
            continue
        findings.append(DetectedPattern(
            pattern_key="subscription_trap", ccpa_name="Subscription Trap / SaaS Billing",
            severity="High" if selected else "Medium", evidence=offer.text,
            uncertainty=("A recurring charge is preselected or bundled. Review renewal and cancellation."
                         if selected else "The default checkout step leaves recurring billing terms unclear."),
        ))
    return findings


def detect_prior_price_issues(data: CheckoutData) -> list[DetectedPattern]:
    _require_readable(data)
    findings = []
    for claim in data.discount_claims:
        prior, current, pct = claim.struck_price, claim.current_price, claim.claimed_pct
        if prior is None and pct is None:
            continue
        mismatch = None
        if prior is not None and current is not None and current >= prior:
            mismatch = f"The displayed price of {current} is at least the comparison price of {prior}."
        elif prior and current is not None and pct is not None:
            with localcontext(Context(prec=48, rounding=ROUND_HALF_UP)):
                # Compare at the precision advertised, allowing ordinary display rounding.
                unit = Decimal(1).scaleb(min(0, pct.as_tuple().exponent))
                actual = ((prior - current) * 100 / prior).quantize(unit)
            if actual != pct:
                mismatch = f"{prior} to {current} gives {actual}% off, versus {pct}% advertised."
        if mismatch or not claim.prior_price_shown:
            findings.append(DetectedPattern(
                pattern_key="prior_price_discount", ccpa_name="Prior-Price Transparency",
                severity="Medium" if mismatch else "Low", evidence=claim.text,
                uncertainty=mismatch or "The screen gives no clear prior selling price or 30-day basis.",
            ))
    return findings


def measured_choices(signals: dict) -> list[ChoicePair]:
    """Pair related paid/decline choices and flag conspicuously obscured alternatives."""
    choices = signals.get("choices")
    if not isinstance(choices, list):
        return []
    groups: dict[str, list[dict]] = {}
    for choice in choices[:60]:
        if isinstance(choice, dict) and isinstance(choice.get("label"), str) and isinstance(choice.get("group"), str):
            groups.setdefault(choice["group"], []).append(choice)
    results = []
    for controls in groups.values():
        promoted = [c for c in controls if re.search(r"^(add|buy|upgrade|subscribe|activate)\b", c["label"], re.I)]
        decline = [c for c in controls if re.search(r"^(no\b|skip\b|decline\b|continue without\b)", c["label"], re.I)]
        if len(promoted) != 1 or len(decline) != 1:
            continue
        accept, opt_out = promoted[0], decline[0]
        if accept.get("visibility") != "visible":
            continue
        observation = None
        if opt_out.get("visibility") == "hidden":
            observation = "The decline control is hidden while the paid choice is visible."
        elif (re.fullmatch(r"rgb\([\d, ]+\)", str(opt_out.get("color")))
              and opt_out.get("color") == opt_out.get("background")
              and accept.get("color") != accept.get("background")):
            observation = "The decline text matches its background colour."
        if observation:
            results.append(ChoicePair(promoted=accept["label"], alternative=opt_out["label"], observation=observation))
    return results


def compare_cart(data: CheckoutData, earlier: CheckoutData) -> tuple[str, list[DetectedPattern]]:
    def basket(view: CheckoutData) -> Counter:
        return Counter((item.name.casefold(), item.quantity, item.listed_price) for item in view.items)

    if (not earlier.is_readable or not earlier.fee_list_complete or not earlier.items
            or earlier.platform_name.casefold() in {"unknown", ""}
            or earlier.platform_name.casefold() != data.platform_name.casefold()
            or earlier.currency != data.currency or basket(earlier) != basket(data)):
        return "The earlier screen did not establish a comparable basket and complete fee list.", []
    old_labels = {_label(fee.label) for fee in earlier.extra_fees if fee.amount > 0}
    later = [fee for fee in data.extra_fees if _label(fee.label) not in old_labels and fee.amount > 0]
    findings = [DetectedPattern(pattern_key="drip_pricing", ccpa_name="Drip Pricing", severity="High",
                fee_label=fee.label,
                evidence=f"{fee.label} appears only on the later screen ({data.currency} {fee.amount}).",
                uncertainty="This comparison covers only the two supplied screens.",
                financial_impact=fee.amount) for fee in later if not fee.is_optional]
    labels = ", ".join(fee.label for fee in later)
    return (f"Newly visible fees: {labels}." if later else "Both screens list the same or fewer fees."), findings


def bind_controls(findings: list[DetectedPattern], signals: dict) -> None:
    """Only uniquely matched, editable checkboxes qualify for an action."""
    def normalize(label: str, amount: Decimal | None) -> str:
        # OCR may misread the rupee glyph. Strip price tokens only for this exact charge.
        def price_token(match: re.Match) -> str:
            value = Decimal(match.group(1).replace(",", ""))
            return " " if value == amount else match.group()

        label = re.sub(r"(?:₹|‹|rs\.?|inr|\$|usd|€|eur|£|gbp)\s*(\d[\d,]*(?:\.\d+)?)",
                       price_token, label.casefold())
        return " ".join(word for word in re.findall(r"\w+", label) if word != "optional")

    boxes = signals.get("checked_checkboxes")
    if not isinstance(boxes, list):
        return
    for finding in findings:
        if finding.pattern_key != "basket_sneaking" or not finding.fee_label:
            continue
        key = normalize(finding.fee_label, finding.financial_impact)
        matches = [box for box in boxes if isinstance(box, dict) and isinstance(box.get("label"), str)
                   and key and normalize(box["label"], finding.financial_impact) == key]
        if len(matches) == 1 and matches[0].get("editable") is True:
            box = matches[0]
            if isinstance(box.get("control_id"), str) and box["control_id"]:
                finding.control_id = box["control_id"]
                if box.get("default_checked") is True:
                    finding.uncertainty = "The checkbox is checked and its HTML default is checked. Prior user actions are unknown."


_DEDUCTIONS: dict[Severity, int] = {"High": 25, "Medium": 15, "Low": 5}


def score_findings(findings: list[DetectedPattern]) -> tuple[list[DetectedPattern], int]:
    unique = {}
    for finding in findings:
        key = (finding.pattern_key, " ".join(finding.evidence.casefold().split()))
        if key not in unique or _DEDUCTIONS[finding.severity] > _DEDUCTIONS[unique[key].severity]:
            unique[key] = finding
    score = 100
    for finding in unique.values():
        finding.score_deduction = min(score, _DEDUCTIONS[finding.severity])
        score -= finding.score_deduction
    return list(unique.values()), score


def calculate_fairness_score(patterns: list[DetectedPattern]) -> int:
    return max(0, 100 - sum(_DEDUCTIONS[p.severity] for p in patterns))
