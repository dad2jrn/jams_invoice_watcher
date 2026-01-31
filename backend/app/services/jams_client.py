from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import re
import json
from queue import SimpleQueue
import threading
from typing import Any, Callable, Generic, Iterator, Literal, TypeVar

from functools import lru_cache

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from ..schemas import InvoiceDetails
from ..settings import InvoiceSecretConfig, Settings

T = TypeVar("T")
ProgressStatus = Literal["in_progress", "success", "failure"]
ProgressCallback = Callable[[str, ProgressStatus, str | None], None]


def _observed_holiday(holiday: date) -> date:
    if holiday.weekday() == 5:  # Saturday
        return holiday - timedelta(days=1)
    if holiday.weekday() == 6:  # Sunday
        return holiday + timedelta(days=1)
    return holiday


def _nth_weekday_of_month(year: int, month: int, weekday: int, occurrence: int) -> date:
    current = date(year, month, 1)
    while current.weekday() != weekday:
        current += timedelta(days=1)
    return current + timedelta(weeks=occurrence - 1)


def _last_weekday_of_month(year: int, month: int, weekday: int) -> date:
    if month == 12:
        current = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        current = date(year, month + 1, 1) - timedelta(days=1)
    while current.weekday() != weekday:
        current -= timedelta(days=1)
    return current


@lru_cache(maxsize=None)
def _us_federal_holidays(year: int) -> set[date]:
    holidays: set[date] = set()

    def add_observed(holiday: date) -> None:
        holidays.add(holiday)
        holidays.add(_observed_holiday(holiday))

    add_observed(date(year, 1, 1))  # New Year's Day
    holidays.add(_nth_weekday_of_month(year, 1, 0, 3))  # MLK Day
    holidays.add(_nth_weekday_of_month(year, 2, 0, 3))  # Presidents' Day
    holidays.add(_last_weekday_of_month(year, 5, 0))  # Memorial Day
    add_observed(date(year, 6, 19))  # Juneteenth
    add_observed(date(year, 7, 4))  # Independence Day
    holidays.add(_nth_weekday_of_month(year, 9, 0, 1))  # Labor Day
    holidays.add(_nth_weekday_of_month(year, 10, 0, 2))  # Columbus Day
    add_observed(date(year, 11, 11))  # Veterans Day
    holidays.add(_nth_weekday_of_month(year, 11, 3, 4))  # Thanksgiving Day
    add_observed(date(year, 12, 25))  # Christmas Day

    return holidays


def _business_days_between(start: date, end: date) -> int:
    if start >= end:
        return 0

    day = start
    holidays_cache: dict[int, set[date]] = {}
    business_days = 0

    while day < end:
        if day.weekday() < 5:
            year_holidays = holidays_cache.setdefault(day.year, _us_federal_holidays(day.year))
            if day not in year_holidays:
                business_days += 1
        day += timedelta(days=1)

    return business_days


@dataclass(slots=True)
class StepResult(Generic[T]):
    value: T
    detail: str | None = None


def step_result(value: T, detail: str | None = None) -> StepResult[T]:
    return StepResult(value=value, detail=detail)


class InvoiceLookupError(RuntimeError):
    """Raised when the invoice cannot be found or read."""


def _truncate_detail(detail: str | None) -> str | None:
    if not detail:
        return detail
    detail = detail.strip()
    if len(detail) <= 200:
        return detail
    return f"{detail[:197]}..."


def _format_exception(exc: Exception) -> str:
    message = str(exc).strip()
    return message or exc.__class__.__name__


def _sse_event(payload: dict[str, object]) -> str:
    return f"data: {json.dumps(payload)}\n\n"


@dataclass(slots=True)
class InvoiceWatcherService:
    settings: Settings

    def check_invoice(
        self,
        progress_cb: ProgressCallback | None = None,
        secret: InvoiceSecretConfig | None = None,
    ) -> InvoiceDetails:
        if secret is None:
            secret = self.settings.load_secret()

        selectors = self.settings.selectors
        invoice_cfg = secret.invoice

        def notify(label: str, status: ProgressStatus, detail: str | None = None) -> None:
            if progress_cb:
                progress_cb(label, status, _truncate_detail(detail))

        def run_step(label: str, action: Callable[[], StepResult[T] | T]) -> T:
            notify(label, "in_progress")
            try:
                outcome = action()
            except Exception as exc:
                notify(label, "failure", _format_exception(exc))
                raise
            if isinstance(outcome, StepResult):
                result = outcome.value
                detail = outcome.detail
            else:
                result = outcome
                detail = None
            notify(label, "success", detail)
            return result

        with sync_playwright() as playwright:
            browser = None
            context = None
            try:
                browser = run_step(
                    "Launching browser",
                    lambda: playwright.chromium.launch(headless=self.settings.headless),
                )
                context = browser.new_context()
                page = context.new_page()
                page.set_default_timeout(self.settings.navigation_timeout_ms)

                def open_login_page() -> StepResult[Any]:
                    response = page.goto(self.settings.login_url(), wait_until="domcontentloaded")
                    if response is not None and response.status >= 400:
                        raise InvoiceLookupError(
                            f"Login page responded with HTTP {response.status}"
                        )
                    detail = f"HTTP {response.status}" if response is not None else None
                    return step_result(response, detail)

                run_step("Opening login page", open_login_page)

                def submit_credentials() -> StepResult[Any]:
                    page.fill(selectors.username_input, secret.credentials.username)
                    page.fill(selectors.password_input, secret.credentials.password)
                    with page.expect_response(
                        "**/api/jamsware/user/login",
                        timeout=self.settings.navigation_timeout_ms,
                    ) as login_response_info:
                        page.click(selectors.login_button)
                    response = login_response_info.value
                    detail = f"HTTP {response.status}"
                    if response.status >= 400:
                        raise InvoiceLookupError(
                            f"Login failed with HTTP {response.status}"
                        )
                    payload: dict[str, Any] | None = None
                    with suppress(Exception):
                        payload = response.json()
                    if isinstance(payload, dict) and payload.get("error"):
                        raise InvoiceLookupError(
                            payload.get("error_description")
                            or payload.get("message")
                            or "Login rejected by JAMS portal"
                        )
                    with suppress(PlaywrightTimeoutError):
                        page.wait_for_load_state("networkidle")
                    return step_result(response, detail)

                run_step("Submitting credentials", submit_credentials)

                def load_cases_page() -> StepResult[Any]:
                    cases_url = f"{str(self.settings.base_url).rstrip('/')}{selectors.cases_page_url}"
                    response = page.goto(cases_url, wait_until="domcontentloaded")
                    if response is not None and response.status >= 400:
                        raise InvoiceLookupError(
                            f"Failed to load cases page (HTTP {response.status})"
                        )
                    try:
                        page.wait_for_selector(
                            selectors.case_list_rows,
                            timeout=self.settings.navigation_timeout_ms,
                        )
                    except PlaywrightTimeoutError as exc:
                        raise InvoiceLookupError(
                            "Timed out waiting for case list; verify selectors"
                        ) from exc
                    detail = f"HTTP {response.status}" if response is not None else page.url
                    return step_result(response, detail)

                run_step("Loading cases page", load_cases_page)

                def locate_case_by_ref() -> StepResult[Any]:
                    try:
                        page.wait_for_selector(
                            selectors.case_list_rows,
                            timeout=self.settings.navigation_timeout_ms,
                        )
                    except PlaywrightTimeoutError as exc:
                        raise InvoiceLookupError("Timed out waiting for case list") from exc

                    rows = page.locator(selectors.case_list_rows)
                    count = rows.count()
                    target_ref = _normalize_reference(invoice_cfg.case_number)

                    for index in range(count):
                        row = rows.nth(index)
                        try:
                            ref_text = row.locator(selectors.case_ref_cell).inner_text().strip()
                        except Exception:
                            continue
                        normalized = _normalize_reference(ref_text)
                        if target_ref and target_ref in normalized:
                            link_locator = row.locator(selectors.case_link_in_row)
                            if link_locator.count() == 0:
                                raise InvoiceLookupError(
                                    "Located case row lacks clickable link; update selectors.case_link_in_row"
                                )
                            try:
                                with page.expect_navigation(wait_until="domcontentloaded", timeout=self.settings.navigation_timeout_ms):
                                    link_locator.first.click()
                            except PlaywrightTimeoutError:
                                link_locator.first.click()
                            with suppress(PlaywrightTimeoutError):
                                page.wait_for_load_state("networkidle")
                            return step_result(None, ref_text)

                    raise InvoiceLookupError(
                        f"Case with reference {invoice_cfg.case_number} was not found on Case List"
                    )

                run_step(
                    f"Locating case {invoice_cfg.case_number}",
                    locate_case_by_ref,
                )

                def open_invoices_tab() -> StepResult[Any]:
                    locator = page.locator(selectors.invoices_tab_selector)
                    if locator.count() == 0:
                        raise InvoiceLookupError("Unable to locate invoices tab; update selectors.invoices_tab_selector")
                    locator.first.click()
                    detail = selectors.invoices_tab_selector
                    with suppress(PlaywrightTimeoutError):
                        page.wait_for_load_state("networkidle")
                    page.wait_for_selector(
                        selectors.invoice_table_rows,
                        timeout=self.settings.navigation_timeout_ms,
                    )
                    return step_result(None, detail)

                run_step("Opening invoices tab", open_invoices_tab)

                invoice = run_step(
                    f"Scanning invoices for {invoice_cfg.invoice_number}",
                    lambda: step_result(
                        self._extract_invoice(page, invoice_cfg.invoice_number),
                        detail=f"Found {invoice_cfg.invoice_number}",
                    ),
                )
                return invoice
            finally:
                with suppress(Exception):
                    if context is not None:
                        context.close()
                with suppress(Exception):
                    if browser is not None:
                        browser.close()

    def build_response_payload(
        self, secret: InvoiceSecretConfig, invoice_details: InvoiceDetails
    ) -> dict[str, object]:
        today = datetime.now(timezone.utc).date()
        calendar_days_since_invoice = max((today - secret.invoice.invoice_date).days, 0)
        business_days_since_invoice = _business_days_between(secret.invoice.invoice_date, today)
        message = (
            "Game on... Chase paid."
            if invoice_details.is_paid
            else f"Still not paid after {business_days_since_invoice} business days."
        )
        return {
            "message": message,
            "days_since_invoice": calendar_days_since_invoice,
            "business_days_since_invoice": business_days_since_invoice,
            "invoice": json.loads(invoice_details.json()),
        }

    def stream_invoice_check(self) -> Iterator[str]:
        queue: SimpleQueue[str | object] = SimpleQueue()
        sentinel = object()

        def emit_status(
            label: str, status: ProgressStatus, detail: str | None = None
        ) -> None:
            queue.put(
                _sse_event(
                    {
                        "type": "status",
                        "label": label,
                        "status": status,
                        "detail": _truncate_detail(detail),
                    }
                )
            )

        def worker() -> None:
            try:
                secret = self.settings.load_secret()
            except ValueError as exc:
                emit_status("Loading credentials", "failure", str(exc))
                queue.put(_sse_event({"type": "error", "message": str(exc)}))
                queue.put(sentinel)
                return

            try:
                invoice = self.check_invoice(progress_cb=emit_status, secret=secret)
                emit_status("Invoice check", "success", "Complete")
                payload = self.build_response_payload(secret, invoice)
                queue.put(_sse_event({"type": "result", "data": payload}))
            except InvoiceLookupError as exc:
                emit_status("Invoice check", "failure", str(exc))
                queue.put(_sse_event({"type": "error", "message": str(exc)}))
            except Exception as exc:  # pragma: no cover - unexpected failures
                emit_status("Invoice check", "failure", str(exc))
                queue.put(
                    _sse_event(
                        {
                            "type": "error",
                            "message": f"Unexpected error while checking invoice: {exc}",
                        }
                    )
                )
            finally:
                queue.put(sentinel)

        threading.Thread(target=worker, daemon=True).start()

        while True:
            event = queue.get()
            if event is sentinel:
                break
            yield event

    def _extract_invoice(self, page, invoice_number: str) -> InvoiceDetails:
        selectors = self.settings.selectors
        try:
            page.wait_for_selector(
                selectors.invoice_table_rows,
                timeout=self.settings.navigation_timeout_ms,
            )
        except PlaywrightTimeoutError as exc:
            raise InvoiceLookupError("Timed out waiting for invoices table") from exc

        rows = page.locator(selectors.invoice_table_rows)
        count = rows.count()
        target = _normalize_invoice(invoice_number)
        for index in range(count):
            row = rows.nth(index)
            number_locator = row.locator(selectors.invoice_number_cell)
            if number_locator.count() == 0:
                continue
            number = number_locator.first.inner_text().strip()
            normalized_number = _normalize_invoice(number)
            if target and target not in normalized_number and normalized_number not in target:
                continue

            status_text = row.locator(selectors.invoice_status_cell).inner_text().strip()
            amount_paid_raw = row.locator(selectors.invoice_amount_paid_cell).inner_text().strip()
            amount_paid = _parse_currency(amount_paid_raw)

            normalized_status = status_text.lower()
            status_indicates_paid = any(keyword in normalized_status for keyword in ("closed", "paid"))
            is_paid = amount_paid > 0 or status_indicates_paid

            return InvoiceDetails(
                invoice_number=number,
                status_text=status_text,
                amount_paid=amount_paid,
                amount_paid_raw=amount_paid_raw,
                checked_at=datetime.now(timezone.utc),
                is_paid=is_paid,
            )

        raise InvoiceLookupError(f"Invoice {invoice_number} was not found on the Invoices tab")


_CURRENCY_PATTERN = re.compile(r"-?\d+(?:\.\d+)?")


def _parse_currency(value: str) -> float:
    raw = value.replace(" ", " ")
    sanitized = (
        raw.replace(",", "")
        .replace("$", "")
        .replace("USD", "")
        .replace("US", "")
        .strip()
        .strip('"')
        .strip("'")
    )
    if not sanitized or sanitized in {"-", "N/A", "NA"}:
        return 0.0
    match = _CURRENCY_PATTERN.search(sanitized)
    if match:
        return float(match.group())
    with suppress(InvalidOperation):
        return float(Decimal(sanitized))
    raise InvoiceLookupError(f"Unable to parse currency amount: {value}")


def _normalize_reference(value: str) -> str:
    filtered = ''.join(ch for ch in value if ch.isalnum()).lower()
    if filtered.startswith('ref'):
        filtered = filtered[3:]
    return filtered.lstrip('0') or filtered


def _normalize_invoice(value: str) -> str:
    filtered = ''.join(ch for ch in value if ch.isalnum()).lower()
    return filtered
