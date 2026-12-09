import pytest

from backend.agent import extractor
from frontend.demo_checkouts import BASKET, CLEAN, DRIP, run_demo_checkout


@pytest.mark.parametrize(("label", "score", "fees", "difference", "total", "patterns"), [
    (CLEAN, 100, 30, 0, 530, []),
    (DRIP, 75, 65, 5, 570, ["drip_pricing"]),
    (BASKET, 60, 50, 0, 550, ["basket_sneaking", "false_urgency"]),
])
def test_demo_audits_use_offline_tools(monkeypatch, label, score, fees, difference, total, patterns):
    def unexpected_model_call(*args, **kwargs):
        pytest.fail("A demo tried to call Gemini")

    monkeypatch.setattr(extractor, "generate_structured", unexpected_model_call)
    report = run_demo_checkout(label)
    assert report.fairness_score == score
    assert (report.base_items_total, report.itemized_fees_total, report.unexplained_difference,
            report.final_total) == (500, fees, difference, total)
    assert [finding.pattern_key for finding in report.detected_patterns] == patterns
    assert all("Annexure 1" in finding.guideline_source for finding in report.detected_patterns)
    if label == DRIP:
        assert report.comparison_note == "Newly visible fees: Platform fee."
