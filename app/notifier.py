"""
Sending notifications.

In production: push = Firebase Cloud Messaging (FCM), SMS = MSG91/Twilio.
Here they are MOCKS that just log, so the project runs with no API keys.

The important part is the two error types, because they decide what we do next:
  - TemporaryError -> the provider is down/slow (HTTP 5xx, timeout). RETRY later.
  - PermanentError -> retrying won't help (bad device token, invalid number).
                      DON'T retry, use the fallback channel instead.
"""
import logging
import os
import random

log = logging.getLogger("notifier")


class TemporaryError(Exception):
    """Worth retrying (provider outage, timeout, rate limit)."""


class PermanentError(Exception):
    """Not worth retrying (invalid token/number)."""


# For demos/tests: set e.g. MOCK_PUSH_FAILURE_RATE=0.3 to make 30% of pushes fail.
PUSH_FAILURE_RATE = float(os.getenv("MOCK_PUSH_FAILURE_RATE", "0"))


def send_push(user_id: int, title: str, body: str) -> None:
    """Mock FCM call. Real version: POST to FCM with the user's device token."""
    if random.random() < PUSH_FAILURE_RATE:
        raise TemporaryError("FCM returned 503")
    log.info("PUSH -> user %s | %s | %s", user_id, title, body)


def send_sms(phone: str, body: str) -> None:
    """Mock SMS call. Used only when push fails (SMS costs money)."""
    log.info("SMS -> %s | %s", phone, body)


def build_message(category: str, payee_name: str | None, amount_rupees, due_date, days_before: int):
    """
    Example output:
      title: "Cook salary due in 3 days"
      body:  "Pay Sunita Rs 8,000 by 01 Dec."
    """
    label = category.replace("_", " ").capitalize()
    is_salary = category in {"cook", "cleaner", "driver", "dog_walker"}
    what = f"{label} salary" if is_salary else f"{label} bill"
    when = "today" if days_before == 0 else ("tomorrow" if days_before == 1 else f"in {days_before} days")
    who = f" {payee_name}" if payee_name else ""
    amount = f"Rs {amount_rupees:,.0f}" if amount_rupees == int(amount_rupees) else f"Rs {amount_rupees:,.2f}"
    return f"{what} due {when}", f"Pay{who} {amount} by {due_date:%d %b}."
