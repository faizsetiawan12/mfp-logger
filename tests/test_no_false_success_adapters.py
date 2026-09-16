import asyncio
from datetime import date

from mfp_logger.domain import MealCategory
from mfp_logger.mfp_adapter import DiarySubmissionPayload, SubmissionStatus
from mfp_logger.playwright_adapter import PlaywrightMFPAdapter


def _payload():
    return DiarySubmissionPayload(
        food_id="123",
        name="Whole eggs",
        diary_date=date(2026, 8, 29),
        meal_category=MealCategory.SNACK,
        weight_id="456",
        quantity=5,
        is_custom_food=False,
        calories=360,
        protein_g=31,
        carbs_g=2,
        fat_g=25,
    )


def test_playwright_adapter_does_not_claim_success_without_playwright(monkeypatch):
    real_import = __import__

    def blocked_import(name, *args, **kwargs):
        if name.startswith("playwright"):
            raise ImportError("playwright unavailable")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", blocked_import)
    result = asyncio.run(PlaywrightMFPAdapter()._submit_entry_async(_payload()))
    assert result.status == SubmissionStatus.FAILED


def test_unimplemented_playwright_adapter_never_claims_success():
    result = asyncio.run(PlaywrightMFPAdapter()._submit_entry_async(_payload()))
    assert result.status == SubmissionStatus.FAILED
    assert "submitted" in result.message.lower() or "verified" in result.message.lower()
