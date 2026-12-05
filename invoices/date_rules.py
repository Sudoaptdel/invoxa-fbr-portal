from calendar import monthrange
from datetime import date, datetime
from typing import NamedTuple
from zoneinfo import ZoneInfo

PAKISTAN_TIME_ZONE = ZoneInfo("Asia/Karachi")
PREVIOUS_MONTH_WARNING = "Previous month date"
FBR_PREVIOUS_MONTH_MESSAGE = (
    "Invoice date is from a previous month. FBR only accepts current-month dates. "
    "Edit the invoice date and try again."
)


class CurrentMonth(NamedTuple):
    today: date
    start: date
    end: date

    def contains(self, invoice_date):
        return invoice_date is not None and self.start <= invoice_date <= self.end


def get_current_month_range(reference_date=None):
    """Return today and the calendar-month bounds in Pakistan time."""
    today = reference_date or datetime.now(PAKISTAN_TIME_ZONE).date()
    start = today.replace(day=1)
    end = start.replace(day=monthrange(today.year, today.month)[1])
    return CurrentMonth(today=today, start=start, end=end)


def current_month_validation_message(month=None):
    month = month or get_current_month_range()
    return (
        "Invoice date must be within the current month "
        f"({month.start:%d %b %Y} to {month.end:%d %b %Y})."
    )
