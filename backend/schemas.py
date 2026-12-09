"""Validated inputs and outputs for a checkout audit."""
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, WithJsonSchema, model_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Money = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=4),
                  WithJsonSchema({"type": "string", "description": "Decimal amount without currency symbols or grouping."})]
Percentage = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
PatternKey = Literal[
    "drip_pricing", "basket_sneaking", "false_urgency",
    "confirm_shaming", "interface_interference",
    "trick_question", "subscription_trap", "prior_price_discount",
]
Severity = Literal["High", "Medium", "Low"]


def _omit_unsupported_schema_keyword(schema: dict) -> None:
    # Gemini's response_schema dialect rejects this JSON Schema keyword.
    # Pydantic still enforces the extra-field policy when validating responses.
    schema.pop("additionalProperties", None)
    if "is_readable" in schema.get("properties", {}):
        schema["required"] = list(schema["properties"])


class AuditModel(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_omit_unsupported_schema_keyword)


class LineItem(AuditModel):
    name: Text
    listed_price: Money = Field(description="Listed price per unit.")
    quantity: int = Field(default=1, ge=1, strict=True)


class ExtraFee(AuditModel):
    label: Text
    amount: Money
    is_optional: bool
    is_preselected: bool


class UrgencyElement(AuditModel):
    text: Text
    element_type: Literal["countdown", "scarcity", "confirm_shaming", "other"]


class ChoicePair(AuditModel):
    promoted: Text
    alternative: Text
    observation: Text


class SubscriptionElement(AuditModel):
    text: Text
    is_recurring: bool = False
    is_preselected: bool = False
    is_bundled: bool = False
    is_default_step: bool = False
    terms_clear: bool = False


class DiscountClaim(AuditModel):
    text: Text
    claimed_pct: Money | None = None
    struck_price: Money | None = None
    current_price: Money | None = None
    prior_price_shown: bool = False


class CheckoutData(AuditModel):
    checkbox_wording: list[Text] = Field(default_factory=list)
    subscription_elements: list[SubscriptionElement] = Field(default_factory=list)
    discount_claims: list[DiscountClaim] = Field(default_factory=list)
    fee_offsets: list[Money] = Field(default_factory=list, description="Positive amounts of fee waivers included in discount_total.")
    discount_total: Money = Field(default=Decimal(0), description="Displayed order discounts, entered as a positive amount.")
    interference: list[ChoicePair] = Field(default_factory=list)
    fee_list_complete: bool = Field(default=False, description="All itemized charges and the order total are visible.")
    platform_name: Text
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$")
    items: list[LineItem] = Field(default_factory=list)
    extra_fees: list[ExtraFee] = Field(
        default_factory=list, description="Charges included in the current order."
    )
    subtotal: Money | None = Field(default=None, description="Displayed Items or Item Subtotal amount before extra fees.")
    final_total: Money | None = None
    urgency_elements: list[UrgencyElement] = Field(default_factory=list)
    is_readable: bool = True
    unreadable_reason: Text | None = None

    @model_validator(mode="after")
    def validate_readability(self) -> Self:
        if self.is_readable and self.final_total is None:
            raise ValueError("A readable checkout needs a final total.")
        if not self.is_readable and not self.unreadable_reason:
            raise ValueError("An unreadable checkout needs a reason.")
        return self


class DetectedPattern(AuditModel):
    pattern_key: PatternKey
    ccpa_name: Text
    severity: Severity
    evidence: Text
    financial_impact: Money | None = None
    guideline_source: Text | None = None
    fee_label: Text | None = None
    control_id: Text | None = None
    uncertainty: Text | None = None
    score_deduction: int | None = None


class AuditReport(AuditModel):
    platform_name: Text
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    base_items_total: Decimal = Field(ge=0)
    hidden_fees_total: Decimal = Field(ge=0)
    hidden_fee_pct: Percentage | None
    final_total: Money
    fairness_score: int = Field(ge=0, le=100, strict=True)
    detected_patterns: list[DetectedPattern]
    plain_english_summary: Text
    itemized_fees: list[ExtraFee] = Field(default_factory=list)
    itemized_fees_total: Decimal | None = None
    net_extra_fees: Decimal | None = Field(default=None, ge=0)
    discounts: Decimal | None = None
    unexplained_difference: Decimal | None = None
    comparison_note: Text | None = None
    removal_observation: Text | None = None
