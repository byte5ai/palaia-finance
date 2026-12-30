"""Plausibility of a valuation price (plan section 7) and age of a supplied
price (6.4).

Every valuation is checked against a reference value of the same
instrument, in this order:

1. the previous close from the same service, when it delivers one;
2. otherwise the stored last valuation price; skipped when the price comes
   from a service whose terms forbid storing it, since such a price is
   never stored and must not be compared as if it were;
3. otherwise the price of the instrument's most recent transaction;
4. otherwise no check: the position is "not checked".

A recorded corporate action (split, change of instrument) resets the
reference: stored prices and transactions dated before it no longer count.
A jump beyond the instrument type's threshold is flagged and kept out of
totals, unless it was confirmed for exactly this reference value. The
confirmation covers prices within the threshold around the confirmed one, so a
price that moves clearly beyond it is flagged again; it expires with the next
reference value.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

from ..units import MINOR_UNITS

ReferenceKind = Literal["previous_close", "last_valuation", "transaction"]
Status = Literal["ok", "flagged", "confirmed", "not_checked"]


def to_major(value: float, unit: str) -> float:
    minor = MINOR_UNITS.get(unit)
    return value / minor.factor if minor is not None else value


@dataclass(frozen=True, slots=True)
class Reference:
    kind: ReferenceKind
    #: In the major currency.
    value: float
    currency: str
    #: What identifies this reference value; a confirmation is bound to it.
    identity: str

    @property
    def key(self) -> str:
        return hashlib.sha256(self.identity.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Check:
    status: Status
    reference: Reference | None = None
    change_pct: float | None = None
    threshold_pct: float | None = None
    #: The change against the price confirmed before, when there is one.
    confirmed_change_pct: float | None = None

    @property
    def counts(self) -> bool:
        """Whether the position counts in totals."""
        return self.status != "flagged"

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"status": self.status}
        if self.reference is not None:
            out["reference"] = {
                "kind": self.reference.kind,
                "value": self.reference.value,
                "currency": self.reference.currency,
            }
        if self.change_pct is not None:
            out["change_pct"] = round(self.change_pct, 2)
        if self.threshold_pct is not None:
            out["threshold_pct"] = self.threshold_pct
        if self.confirmed_change_pct is not None:
            out["change_since_confirmed_pct"] = round(self.confirmed_change_pct)
        return out


@dataclass(frozen=True, slots=True)
class Reset:
    """What the corporate actions on an instrument reset: everything stored
    before the latest one was recorded or took effect, and every transaction
    booked before it."""

    #: The latest effective date of a corporate action.
    date: str
    #: The ID of the latest corporate action on that date.
    id: int
    #: When the latest corporate action was recorded or last edited (UTC).
    recorded: str

    @classmethod
    def of(cls, actions: list[dict[str, Any]]) -> Reset | None:
        if not actions:
            return None
        latest = max(actions, key=lambda a: (str(a["date"]), int(a["id"])))
        return cls(
            date=str(latest["date"]),
            id=int(latest["id"]),
            recorded=max(str(a["updated_at"]) for a in actions),
        )

    def allows_stored(self, stored_at: str) -> bool:
        return stored_at > self.recorded and stored_at[:10] >= self.date

    def allows_transaction(self, row: dict[str, Any]) -> bool:
        return (str(row["date"]), int(row["id"])) > (self.date, self.id)


def choose_reference(
    *,
    instrument_id: int,
    currency: str,
    provider: str,
    storable: bool,
    previous_close: float | None,
    previous_close_unit: str | None,
    quote_day: date | None,
    stored: dict[str, Any] | None,
    last_transaction: dict[str, Any] | None,
    reset: Reset | None,
) -> Reference | None:
    """The reference value by the order above. ``stored`` is the stored last
    valuation price row, ``last_transaction`` the most recent priced
    transaction row; both are ignored when they predate ``reset`` (the
    corporate actions on the instrument) or are kept in another currency."""
    if previous_close is not None and previous_close > 0:
        value = to_major(previous_close, previous_close_unit or currency)
        day = quote_day.isoformat() if quote_day else ""
        return Reference(
            "previous_close",
            value,
            currency,
            f"previous_close|{instrument_id}|{provider}|{value!r}|{day}",
        )
    if storable and stored is not None and stored["currency"] == currency:
        if reset is None or reset.allows_stored(str(stored["stored_at"])):
            value = to_major(float(stored["price"]), str(stored["unit"]))
            return Reference(
                "last_valuation",
                value,
                currency,
                f"last_valuation|{instrument_id}|{value!r}|{stored['stored_at']}",
            )
    if last_transaction is not None and last_transaction.get("currency") == currency:
        if reset is None or reset.allows_transaction(last_transaction):
            value = to_major(
                float(last_transaction["price"]), str(last_transaction.get("unit") or currency)
            )
            return Reference(
                "transaction",
                value,
                currency,
                f"transaction|{last_transaction['id']}|{value!r}|{last_transaction['updated_at']}",
            )
    return None


def check(
    price: float,
    reference: Reference | None,
    threshold_pct: float,
    confirmed: dict[str, float],
) -> Check:
    """``price`` in the major currency of the reference; ``confirmed`` maps a
    confirmed reference to the confirmed price over the reference value."""
    if reference is None or reference.value <= 0:
        return Check("not_checked")
    change = (price / reference.value - 1.0) * 100.0
    near = abs(change) <= threshold_pct
    low = confirmed.get(reference.key)
    if low is not None and low > 0:
        # The confirmed price is the last one known to be right, so it is what
        # counts from now on, also for a fall back to the reference value.
        ratio = price / reference.value
        since = (ratio / low if ratio >= low else ratio / _next_factor(low)) * 100.0 - 100.0
        if abs(since) > threshold_pct:
            return Check("flagged", reference, change, threshold_pct, since)
        return Check("ok" if near else "confirmed", reference, change, threshold_pct, since)
    return Check("ok" if near else "flagged", reference, change, threshold_pct)


def _step(factor: float) -> float:
    return 10.0 ** (math.floor(math.log10(factor)) - 3)


def coarse_factor(factor: float) -> float:
    """Price over reference value, cut to four significant digits: the
    next jump is noticed to a tenth of a percent, and the price is not kept."""
    step = _step(factor)
    return float(f"{math.floor(factor / step + 1e-9) * step:.4g}")


def _next_factor(low: float) -> float:
    """The upper end of what :func:`coarse_factor` cut to ``low``. Comparing a
    fall with it and a rise with ``low`` never lets a jump beyond the
    threshold pass; a fall within a tenth of a point of it is flagged too."""
    return low + _step(low)


def trading_days_between(start: date, end: date) -> int:
    """Weekdays after ``start`` up to and including ``end``. Exchange
    holidays are not known to the add-on and count as trading days."""
    if end <= start:
        return 0
    days = 0
    day = start + timedelta(days=1)
    while day <= end:
        if day.weekday() < 5:
            days += 1
        day += timedelta(days=1)
    return days


def is_stale(price_day: date, today: date, max_age: int) -> bool:
    return trading_days_between(price_day, today) > max_age
