from __future__ import annotations

import base64
import json
import math
import re
import subprocess
import time
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo


POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"


class BrowserAutomationError(RuntimeError):
    """The browser flow failed before the write outcome became ambiguous."""


class BrowserAutomationUncertain(RuntimeError):
    """A write may have happened, but its outcome could not be proven."""


@dataclass(frozen=True)
class FoodRequest:
    query: str
    target_count: Optional[float] = None
    target_grams: Optional[float] = None


@dataclass(frozen=True)
class SelectedFood:
    food_id: str
    display_name: str
    serving_text: str
    weight_id: str


@dataclass(frozen=True)
class DiaryRow:
    entry_id: str
    name: str
    calories: float


def _run_powershell(script: str, timeout: float = 20.0) -> str:
    try:
        result = subprocess.run(
            [
                POWERSHELL,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BrowserAutomationError(f"Chrome bridge unavailable: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "PowerShell failed").strip()
        raise BrowserAutomationError(detail)
    return result.stdout.strip()


def get_tab_id() -> Optional[str]:
    script = (
        "$ErrorActionPreference='Stop'; "
        "(Invoke-WebRequest -Uri 'http://127.0.0.1:9222/json/list' "
        "-UseBasicParsing -TimeoutSec 5).Content"
    )
    try:
        tabs = json.loads(_run_powershell(script, timeout=10.0))
    except (BrowserAutomationError, json.JSONDecodeError):
        return None
    pages = [
        tab
        for tab in tabs
        if tab.get("type") == "page" and "myfitnesspal.com" in tab.get("url", "")
    ]
    if not pages:
        return None
    diary_pages = [tab for tab in pages if "/food/diary" in tab.get("url", "")]
    return (diary_pages or pages)[0].get("id")


def execute_cdp_in_tab(tab_id: str, js_code: str, timeout: float = 25.0) -> Any:
    """Evaluate JavaScript through Windows Chrome and return its JSON value.

    The expression is base64 encoded so food names and quotes cannot corrupt the
    PowerShell or CDP JSON payload.
    """

    encoded = base64.b64encode(js_code.encode("utf-8")).decode("ascii")
    timeout_ms = int(timeout * 1000)
    script = f"""
$ErrorActionPreference = 'Stop'
$expression = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}'))
$client = [Net.WebSockets.ClientWebSocket]::new()
$cts = [Threading.CancellationTokenSource]::new({timeout_ms})
try {{
  $null = $client.ConnectAsync([Uri]'ws://127.0.0.1:9222/devtools/page/{tab_id}', $cts.Token).GetAwaiter().GetResult()
  $payload = @{{
    id = 1
    method = 'Runtime.evaluate'
    params = @{{ expression = $expression; returnByValue = $true; awaitPromise = $true }}
  }} | ConvertTo-Json -Depth 8 -Compress
  $bytes = [Text.Encoding]::UTF8.GetBytes($payload)
  $null = $client.SendAsync([ArraySegment[byte]]::new($bytes), [Net.WebSockets.WebSocketMessageType]::Text, $true, $cts.Token).GetAwaiter().GetResult()
  $stream = [IO.MemoryStream]::new()
  do {{
    $buffer = [byte[]]::new(65536)
    $received = $client.ReceiveAsync([ArraySegment[byte]]::new($buffer), $cts.Token).GetAwaiter().GetResult()
    $stream.Write($buffer, 0, $received.Count)
  }} until ($received.EndOfMessage)
  [Text.Encoding]::UTF8.GetString($stream.ToArray())
}} finally {{
  if ($client.State -eq [Net.WebSockets.WebSocketState]::Open) {{
    $null = $client.CloseAsync([Net.WebSockets.WebSocketCloseStatus]::NormalClosure, 'Done', [Threading.CancellationToken]::None).GetAwaiter().GetResult()
  }}
  $client.Dispose()
  $cts.Dispose()
}}
"""
    raw = _run_powershell(script, timeout=timeout + 5.0)
    try:
        response = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BrowserAutomationError("Chrome returned an invalid CDP response") from exc
    if "error" in response:
        raise BrowserAutomationError(response["error"].get("message", "CDP evaluation failed"))
    result = response.get("result", {}).get("result", {})
    if result.get("subtype") == "error" or "exceptionDetails" in response.get("result", {}):
        description = result.get("description") or result.get("value") or "JavaScript evaluation failed"
        raise BrowserAutomationError(str(description))
    return result.get("value")


def parse_food_request(food_name: str) -> FoodRequest:
    text = re.sub(r"\s+", " ", food_name).strip()
    gram_match = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:g|gr|grams?|grammes?)\b", text, re.I)
    count_match = re.search(
        r"\b(\d+(?:\.\d+)?)\s*((?:(?:large|medium|small|whole|hard|soft|boiled|raw|cooked)\s+)*"
        r"(?:eggs?|slices?|pcs?|pieces?|cups?|bars?|tbsp|tsp))\b",
        text,
        re.I,
    )
    target_grams = float(gram_match.group(1)) if gram_match else None
    target_count = float(count_match.group(1)) if count_match else None
    query = re.sub(r"\([^)]*\)", " ", text)
    if count_match:
        query = query[: count_match.start()] + count_match.group(2) + query[count_match.end() :]
    query = re.sub(
        r"\b\d+(?:\.\d+)?\s*(?:g|gr|grams?|grammes?|kg|oz|lbs?)\b",
        " ",
        query,
        flags=re.I,
    )
    query = re.sub(r"^\s*(?:of\s+)", "", query, flags=re.I)
    query = re.sub(r"\s+", " ", query).strip(" ,-:")
    return FoodRequest(query=query or text, target_count=target_count, target_grams=target_grams)


def _quantity_for_serving(request: FoodRequest, serving_text: str) -> float:
    serving = serving_text.lower().replace("\u00a0", " ")
    if request.target_count is not None:
        unit = re.search(
            r"(\d+(?:\.\d+)?)\s*(?:large\s+|medium\s+|small\s+|whole\s+)*"
            r"(?:eggs?|slices?|pcs?|pieces?|cups?|bars?|tbsp|tsp)\b",
            serving,
        )
        if not unit:
            raise BrowserAutomationError(f"Selected serving '{serving_text}' is not count-based")
        base_count = float(unit.group(1))
        if base_count <= 0:
            raise BrowserAutomationError("Selected serving has an invalid count")
        return request.target_count / base_count
    if request.target_grams is not None:
        grams = re.search(r"(\d+(?:\.\d+)?)\s*(?:g|gr|grams?|grammes?)\b", serving)
        if grams:
            base_grams = float(grams.group(1))
        else:
            ounces = re.search(r"(\d+(?:\.\d+)?)\s*oz\b", serving)
            if not ounces:
                raise BrowserAutomationError(f"Selected serving '{serving_text}' has no mass unit")
            base_grams = float(ounces.group(1)) * 28.349523125
        if base_grams <= 0:
            raise BrowserAutomationError("Selected serving has an invalid mass")
        return request.target_grams / base_grams
    return 1.0


def _normalise_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def _meaningful_terms(query: str) -> set[str]:
    stop_words = {"a", "an", "and", "of", "the", "with"}
    return {
        term
        for term in _normalise_name(query).split()
        if term not in stop_words and len(term) > 1
    }


def rank_food_candidates(
    request: FoodRequest,
    candidates: list[dict[str, Any]],
    requested_calories: float,
) -> list[tuple[float, bool, int]]:
    """Rank only candidates whose food name contains every requested food term."""
    required_terms = _meaningful_terms(request.query)
    scored: list[tuple[float, bool, int]] = []
    for candidate in candidates:
        candidate_terms = set(_normalise_name(candidate["name"]).split())
        if not required_terms.issubset(candidate_terms):
            continue
        serving_text = candidate["info"].rsplit(",", 1)[0].strip()
        try:
            quantity = _quantity_for_serving(request, serving_text)
        except BrowserAutomationError:
            continue
        projected = (candidate["calories"] or 0) * quantity
        difference = abs(projected - requested_calories) if requested_calories > 0 else 0
        scored.append((difference, not candidate["verified"], candidate["index"]))
    return sorted(scored)


class WindowsChromeAutomation:
    def __init__(self, tab_id: Optional[str] = None):
        self.tab_id = tab_id or get_tab_id()
        if not self.tab_id:
            raise BrowserAutomationError("Authenticated MyFitnessPal page tab not found in Chrome")
        self.request: Optional[FoodRequest] = None
        self.diary_date: Optional[date] = None
        self.meal_index: Optional[int] = None

    def _evaluate(self, expression: str, timeout: float = 25.0) -> Any:
        return execute_cdp_in_tab(self.tab_id, expression, timeout=timeout)

    def _wait_for(self, expression: str, description: str, timeout: float = 12.0) -> Any:
        deadline = time.monotonic() + timeout
        last_value = None
        while time.monotonic() < deadline:
            last_value = self._evaluate(expression)
            if last_value:
                return last_value
            time.sleep(0.25)
        raise BrowserAutomationError(f"Timed out waiting for {description}")

    def _navigate(self, url: str, expected_path: str) -> None:
        encoded_url = json.dumps(url)
        self._evaluate(f"window.location.href = {encoded_url}")
        expected = json.dumps(expected_path)
        self._wait_for(
            f"document.readyState === 'complete' && window.location.pathname.includes({expected})",
            expected_path,
        )

    def ensure_authenticated(self) -> None:
        state = self._evaluate(
            "JSON.stringify({url:location.href, loggedOut:!!document.querySelector('#fancy_login') "
            "&& !document.body.innerText.includes('Log Out')})"
        )
        parsed = json.loads(state)
        if parsed["loggedOut"] or "/account/login" in parsed["url"]:
            raise BrowserAutomationError("MyFitnessPal Chrome session is not authenticated")

    def snapshot_diary(self, diary_date: date, meal_index: int) -> list[DiaryRow]:
        self._navigate(
            f"https://www.myfitnesspal.com/food/diary?date={diary_date.isoformat()}",
            "/food/diary",
        )
        expression = f"""
(() => {{
  const wanted = {meal_index};
  let current = -1;
  const rows = [];
  for (const row of document.querySelectorAll('#diary-table tr')) {{
    if (row.classList.contains('meal_header')) {{ current += 1; continue; }}
    const link = row.querySelector('a[data-food-entry-id]');
    if (!link || current !== wanted) continue;
    const cells = row.querySelectorAll('td');
    const calories = Number((cells[1]?.innerText || '').replace(/,/g, ''));
    rows.push({{entry_id: link.dataset.foodEntryId, name: link.innerText.trim(), calories}});
  }}
  return JSON.stringify(rows);
}})()
"""
        return [DiaryRow(**row) for row in json.loads(self._evaluate(expression))]

    def search_and_select(self, query: str, requested_calories: float) -> SelectedFood:
        if self.diary_date is None or self.meal_index is None:
            raise BrowserAutomationError("Diary target was not prepared")
        self._navigate(
            "https://www.myfitnesspal.com/food/add_to_diary"
            f"?meal={self.meal_index}&date={self.diary_date.isoformat()}",
            "/food/add_to_diary",
        )
        search_result = self._evaluate(
            f"""
(() => {{
  const input = document.querySelector('input#search');
  if (!input || !input.form) return 'missing_search_form';
  input.value = {json.dumps(query)};
  input.form.submit();
  return 'submitted';
}})()
"""
        )
        if search_result != "submitted":
            raise BrowserAutomationError("MyFitnessPal search form was not found")
        self._wait_for(
            "location.pathname.includes('/food/search') && !!document.querySelector('ul#matching li a.search')",
            "food search results",
        )

        candidates = json.loads(
            self._evaluate(
                r"""
JSON.stringify(Array.from(document.querySelectorAll('ul#matching li')).map((li, index) => {
  const link = li.querySelector('a.search');
  const info = li.querySelector('.search-nutritional-info')?.innerText.trim() || '';
  const calorieMatch = info.match(/([0-9,.]+)\s*calories/i);
  return link ? {index, name: link.innerText.trim(), info,
    calories: calorieMatch ? Number(calorieMatch[1].replace(/,/g, '')) : null,
    verified: link.dataset.verified === 'true'} : null;
}).filter(Boolean))
"""
            )
        )
        if not candidates:
            raise BrowserAutomationError(f"No MyFitnessPal food matched '{query}'")

        request = self.request or FoodRequest(query=query)
        scored = rank_food_candidates(request, candidates, requested_calories)
        if not scored:
            raise BrowserAutomationError(
                "No search result matched every requested food term with a compatible serving unit"
            )
        chosen_index = scored[0][2]
        self._evaluate(
            f"document.querySelectorAll('ul#matching li')[{chosen_index}].click(); true"
        )
        details = self._wait_for(
            """
(() => {
  const form = document.querySelector('#food-nutritional-details-form');
  const foodId = form?.querySelector('#food_entry_food_id')?.value;
  const option = form?.querySelector('#food_entry_weight_id option:checked');
  if (!foodId || !option) return null;
  return JSON.stringify({food_id: foodId,
    display_name: form.querySelector('.food-description')?.innerText.trim() || '',
    serving_text: option.innerText.trim(),
    weight_id: String(window.jQuery(option).data('weight-id') || '')});
})()
""",
            "serving details",
        )
        selected = SelectedFood(**json.loads(details))
        if not selected.weight_id:
            raise BrowserAutomationError("Selected food did not expose a valid serving identifier")
        return selected

    def submit(
        self,
        selected: SelectedFood,
        diary_date: date,
        meal_index: int,
        quantity: float,
    ) -> dict[str, Any]:
        if not math.isfinite(quantity) or quantity <= 0:
            raise BrowserAutomationError("Calculated serving quantity is invalid")
        expression = f"""
(async () => {{
  const body = new URLSearchParams();
  body.set('food_entry[food_id]', {json.dumps(selected.food_id)});
  body.set('food_entry[date]', {json.dumps(diary_date.isoformat())});
  body.set('food_entry[quantity]', {json.dumps(format(quantity, '.12g'))});
  body.set('food_entry[weight_id]', {json.dumps(selected.weight_id)});
  body.set('food_entry[meal_id]', {json.dumps(str(meal_index))});
  body.set('ajax', 'true');
  const response = await fetch('/food/add', {{
    method: 'POST', credentials: 'same-origin',
    headers: {{'Accept': 'application/json',
      'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8'}},
    body: body.toString()
  }});
  return {{status: response.status, url: response.url, redirected: response.redirected}};
}})()
"""
        try:
            result = self._evaluate(expression, timeout=30.0)
        except BrowserAutomationError as exc:
            raise BrowserAutomationUncertain(
                f"Diary request outcome is uncertain: {exc}"
            ) from exc
        final_url = result.get("url", "")
        if "/account/login" in final_url:
            raise BrowserAutomationError("MyFitnessPal redirected the diary write to login")
        accepted = result.get("status") == 204 or (
            result.get("redirected")
            and result.get("status") == 200
            and "/food/diary" in final_url
        )
        if not accepted:
            raise BrowserAutomationError(
                f"MyFitnessPal rejected the diary write (HTTP {result.get('status')})"
            )
        return result


def add_food_to_mfp_diary(
    food_name: str,
    calories: float,
    protein: float,
    carbs: float,
    fat: float,
    meal_category: str = "lunch",
    diary_date: Optional[date] = None,
    automation: Optional[Any] = None,
) -> dict[str, Any]:
    del protein, carbs, fat  # Nutrition is used to choose/verify a database food, not quick-add.
    meal_map = {"breakfast": 0, "lunch": 1, "dinner": 2, "snack": 3, "snacks": 3}
    meal_key = meal_category.lower().strip()
    if meal_key not in meal_map:
        return {"status": "error", "message": f"Unknown meal category: {meal_category}"}
    target_date = diary_date or datetime.now(ZoneInfo("Asia/Jakarta")).date()
    if "," in food_name or re.search(r"\s+(?:and|\+)\s+", food_name, re.I):
        return {
            "status": "error",
            "message": "Composite meals must be logged as separately verified food entries.",
        }
    request = parse_food_request(food_name)

    try:
        browser = automation or WindowsChromeAutomation()
        if hasattr(browser, "request"):
            browser.request = request
        if hasattr(browser, "diary_date"):
            browser.diary_date = target_date
        if hasattr(browser, "meal_index"):
            browser.meal_index = meal_map[meal_key]
        browser.ensure_authenticated()
        before = browser.snapshot_diary(target_date, meal_map[meal_key])
        selected = browser.search_and_select(request.query, calories)
        quantity = _quantity_for_serving(request, selected.serving_text)
        selected_name = _normalise_name(selected.display_name)
        tolerance = max(10.0, abs(calories) * 0.10)
        duplicates = [
            row
            for row in before
            if selected_name
            and selected_name in _normalise_name(row.name)
            and (calories <= 0 or abs(row.calories - calories) <= tolerance)
        ]
        if duplicates:
            return {
                "status": "duplicate",
                "message": (
                    f"A matching {selected.display_name} entry already exists in {meal_key} "
                    f"on {target_date.isoformat()}; nothing was added."
                ),
            }
        submit_result = browser.submit(selected, target_date, meal_map[meal_key], quantity)
        final_url = submit_result.get("url", "")
        if "/account/login" in final_url:
            raise BrowserAutomationError("MyFitnessPal redirected the diary write to login")
        accepted = submit_result.get("status") == 204 or (
            submit_result.get("redirected")
            and submit_result.get("status") == 200
            and "/food/diary" in final_url
        )
        if not accepted:
            raise BrowserAutomationError(
                f"MyFitnessPal rejected the diary write (HTTP {submit_result.get('status')})"
            )
    except BrowserAutomationUncertain as exc:
        return {"status": "uncertain", "message": str(exc)}
    except BrowserAutomationError as exc:
        return {"status": "error", "message": str(exc)}
    except Exception as exc:
        return {"status": "error", "message": f"Unexpected browser automation failure: {exc}"}

    try:
        after = browser.snapshot_diary(target_date, meal_map[meal_key])
    except Exception as exc:
        return {
            "status": "uncertain",
            "message": f"Diary write was accepted, but read-back verification failed: {exc}",
        }

    before_ids = {row.entry_id for row in before}
    new_rows = [row for row in after if row.entry_id not in before_ids]
    selected_name = _normalise_name(selected.display_name)
    matching = [
        row
        for row in new_rows
        if selected_name and selected_name in _normalise_name(row.name)
    ]
    verified = [row for row in matching if calories <= 0 or abs(row.calories - calories) <= tolerance]
    if len(verified) != 1 or len(new_rows) != 1:
        return {
            "status": "uncertain",
            "message": (
                "Diary write was accepted, but exact read-back verification did not find "
                "one new matching entry. Inspect the diary before retrying."
            ),
        }
    row = verified[0]
    return {
        "status": "succeeded",
        "message": f"Added and verified {row.name} in {meal_key} on {target_date.isoformat()}",
        "entry_id": row.entry_id,
        "entry_name": row.name,
        "calories": row.calories,
        "quantity": quantity,
    }
