import pytest

from nutriathena_agent.meal.contract import MealAnalysis, NeedsReview, result_dict
from nutriathena_agent.meal.prompt import build_system_prompt
from nutriathena_agent.meal.runner import normalize_portions


@pytest.mark.parametrize("basis,left,expected", [
    ("before_only", 80, 1), ("before_after", 0, 1), ("before_after", 60, 0.6),
    ("before_after", 157.5, 0), ("before_after", None, 1), ("before_after", 158, "conflict"),
])
def test_portion_baseline_is_never_discounted(basis, left, expected):
    meal = MealAnalysis.model_validate(dict(portion_basis=basis, overall_confidence=1, items=[
        dict(name="rice", weight_grams=150, confidence=1, nutrients=[dict(code="ENERGY_KCAL", value=174)],
             leftover_weight_grams=left, estimated_consumed_ratio=0.99)]))
    result = normalize_portions(meal)
    if expected == "conflict":
        assert isinstance(result, NeedsReview) and result.reason_code == "EVIDENCE_CONFLICT"
        return
    item = result.items[0]
    assert result.portion_basis == ("before_only" if left is None else basis)
    assert item.weight_grams == 150 and item.nutrients[0].value == 174
    assert item.estimated_consumed_ratio == expected
    if basis == "before_only" or left is None:
        assert "leftover_weight_grams" not in result_dict(result)["items"][0]


def test_partial_leftovers_retain_before_after_and_zero_is_evidence():
    item = dict(name="rice", weight_grams=100, confidence=1, nutrients=[dict(code="ENERGY_KCAL", value=50)])
    result = normalize_portions(MealAnalysis.model_validate(dict(
        portion_basis="before_after", overall_confidence=1,
        items=[dict(item, leftover_weight_grams=0), dict(item, name="soup")],
    )))
    assert result.portion_basis == "before_after"
    assert [i.estimated_consumed_ratio for i in result.items] == [1, None]


def test_missing_before_rejection_has_no_items():
    rejection = NeedsReview(status="needs_review", reason_code="MISSING_BEFORE_MEAL_IMAGE", message="缺少餐前照片")
    assert normalize_portions(rejection) is rejection
    assert "items" not in result_dict(rejection)
    assert "diners_count" not in build_system_prompt()
