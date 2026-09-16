from datetime import date

from mfp_logger.cdp_direct import (
    BrowserAutomationError,
    DiaryRow,
    SelectedFood,
    add_food_to_mfp_diary,
    parse_food_request,
    rank_food_candidates,
)


class FakeAutomation:
    def __init__(self, *, submit_error=None, submit_result=None, before_rows=None, after_rows=None):
        self.submit_error = submit_error
        self.submit_result = submit_result or {"status": 204, "url": "https://www.myfitnesspal.com/food/add", "redirected": False}
        self.before_rows = before_rows or []
        self.after_rows = after_rows or []
        self.submitted_quantity = None
        self.snapshot_calls = 0

    def ensure_authenticated(self):
        return None

    def snapshot_diary(self, diary_date, meal_index):
        self.snapshot_calls += 1
        if self.snapshot_calls == 1:
            return self.before_rows
        return self.after_rows

    def search_and_select(self, query, requested_calories):
        return SelectedFood(
            food_id="3589872727",
            display_name="Whole eggs",
            serving_text="3 whole egg",
            weight_id="4079884999",
        )

    def submit(self, selected, diary_date, meal_index, quantity):
        self.submitted_quantity = quantity
        if self.submit_error:
            raise self.submit_error
        return self.submit_result


def test_parses_count_when_modifier_is_between_number_and_unit():
    request = parse_food_request("5 Whole Eggs")
    assert request.query == "Whole Eggs"
    assert request.target_count == 5
    assert request.target_grams is None


def test_parses_gram_portion_and_removes_it_from_search_query():
    request = parse_food_request("500gr of raw chicken breast")
    assert request.query == "raw chicken breast"
    assert request.target_count is None
    assert request.target_grams == 500


def test_food_selection_rejects_egg_result_for_raw_chicken_breast():
    candidates = [
        {"index": 0, "name": "Eggs - Chicken, Whole, Raw", "info": "100 g, 143 calories", "calories": 143, "verified": True},
        {"index": 1, "name": "Raw chicken breast- 100g", "info": "100 g, 120 calories", "calories": 120, "verified": False},
    ]
    ranked = rank_food_candidates(parse_food_request("500gr raw chicken breast"), candidates, 600)
    assert ranked[0][2] == 1
    assert all(candidate[2] != 0 for candidate in ranked)


def test_food_selection_requires_all_meaningful_query_terms():
    candidates = [
        {"index": 0, "name": "Chicken breast cooked", "info": "100 g, 165 calories", "calories": 165, "verified": True},
    ]
    ranked = rank_food_candidates(parse_food_request("500gr raw chicken breast"), candidates, 600)
    assert ranked == []


def test_exact_count_scales_multi_item_serving_without_rounding_to_tenths():
    automation = FakeAutomation(
        after_rows=[DiaryRow(entry_id="new-1", name="Whole eggs, 5 whole egg", calories=358.0)]
    )
    result = add_food_to_mfp_diary(
        "5 Whole Eggs",
        calories=360,
        protein=31,
        carbs=2,
        fat=25,
        meal_category="snacks",
        diary_date=date(2026, 8, 29),
        automation=automation,
    )
    assert result["status"] == "succeeded"
    assert automation.submitted_quantity == 5 / 3


def test_existing_matching_entry_blocks_duplicate_write():
    automation = FakeAutomation(
        before_rows=[DiaryRow(entry_id="old-1", name="Whole eggs, 5 whole egg", calories=358.0)]
    )
    result = add_food_to_mfp_diary(
        "5 Whole Eggs",
        calories=360,
        protein=31,
        carbs=2,
        fat=25,
        meal_category="snacks",
        diary_date=date(2026, 8, 29),
        automation=automation,
    )
    assert result["status"] == "duplicate"
    assert automation.submitted_quantity is None


def test_composite_meal_is_rejected_instead_of_searched_as_one_food():
    automation = FakeAutomation()
    result = add_food_to_mfp_diary(
        "Bihun Jagung (300g), Raw Chicken (500g), 5 Whole Eggs",
        calories=2114,
        protein=174,
        carbs=288,
        fat=38,
        meal_category="lunch",
        diary_date=date(2026, 8, 29),
        automation=automation,
    )
    assert result["status"] == "error"
    assert "separately" in result["message"].lower()
    assert automation.snapshot_calls == 0


def test_normal_redirect_back_to_authenticated_diary_can_be_verified():
    automation = FakeAutomation(
        submit_result={"status": 200, "url": "https://www.myfitnesspal.com/food/diary?date=2026-08-29", "redirected": True},
        after_rows=[DiaryRow(entry_id="new-1", name="Whole eggs, 5 whole egg", calories=358.0)],
    )
    result = add_food_to_mfp_diary(
        "5 Whole Eggs",
        calories=360,
        protein=31,
        carbs=2,
        fat=25,
        meal_category="snacks",
        diary_date=date(2026, 8, 29),
        automation=automation,
    )
    assert result["status"] == "succeeded"


def test_redirect_to_login_is_reported_as_error():
    automation = FakeAutomation(
        submit_result={"status": 200, "url": "https://www.myfitnesspal.com/account/login", "redirected": True}
    )
    result = add_food_to_mfp_diary(
        "5 Whole Eggs",
        calories=360,
        protein=31,
        carbs=2,
        fat=25,
        meal_category="snacks",
        diary_date=date(2026, 8, 29),
        automation=automation,
    )
    assert result["status"] == "error"
    assert "login" in result["message"].lower()


def test_submit_error_is_never_reported_as_success():
    automation = FakeAutomation(submit_error=BrowserAutomationError("add request rejected"))
    result = add_food_to_mfp_diary(
        "5 Whole Eggs",
        calories=360,
        protein=31,
        carbs=2,
        fat=25,
        meal_category="snacks",
        diary_date=date(2026, 8, 29),
        automation=automation,
    )
    assert result["status"] == "error"
    assert "rejected" in result["message"]


def test_missing_readback_is_uncertain_not_success():
    automation = FakeAutomation(after_rows=[])
    result = add_food_to_mfp_diary(
        "5 Whole Eggs",
        calories=360,
        protein=31,
        carbs=2,
        fat=25,
        meal_category="snacks",
        diary_date=date(2026, 8, 29),
        automation=automation,
    )
    assert result["status"] == "uncertain"
    assert "verification" in result["message"].lower()
