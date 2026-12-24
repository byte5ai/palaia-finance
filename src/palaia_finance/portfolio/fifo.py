"""Positions from transactions: FIFO per portfolio (plan 6.2, 6.3).

A buy or a delivery in opens a lot; a sell or a delivery out closes the
oldest open lots of that instrument first, as German banks settle. A split
converts the open lots of its instrument; a corporate action with a change
of instrument moves them to the new instrument with converted quantity and
unchanged total cost, so the history stays connected.

Money stays in the currency it was booked in; converting into the
portfolio's base currency is the caller's step. A lot's cost is the price
times quantity plus the buy's fees and taxes; ``None`` when a delivery in
came without a price (unknown cost). A closed lot's result is the proceeds
less its share of the sell's fees, less its cost; taxes on a sale are
reported, not deducted (tax figures are not part of this step, plan 11).

Everything here is computation over rows as the store returns them; nothing
is read or written.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ..units import MINOR_UNITS

#: Quantities closer than this (relative) count as equal: float arithmetic
#: on 8-decimal crypto amounts must not leave dust lots.
EPSILON = 1e-9

OPENING = ("buy", "delivery_in")
CLOSING = ("sell", "delivery_out")


class FifoError(ValueError):
    """The transactions do not add up (for example a sell beyond the holdings)."""


def _eq(a: float, b: float) -> bool:
    return abs(a - b) <= EPSILON * max(1.0, abs(a), abs(b))


@dataclass
class Lot:
    #: The transaction that opened the lot; stays the lot's ID through splits
    #: and changes of instrument.
    id: int
    instrument_id: int
    opened: date
    quantity: float
    #: Total cost in ``currency``; None when unknown.
    cost: float | None
    currency: str | None
    provisional: bool
    #: Instruments the lot was moved from by corporate actions, oldest first.
    history: list[int] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.id,
            "instrument_id": self.instrument_id,
            "opened": self.opened.isoformat(),
            "quantity": self.quantity,
            "cost": self.cost,
            "cost_per_unit": (
                self.cost / self.quantity if self.cost is not None and self.quantity else None
            ),
            "currency": self.currency,
            "provisional": self.provisional,
            "moved_from_instruments": list(self.history),
        }


@dataclass
class ClosedLot:
    lot_id: int
    instrument_id: int
    opened: date
    closed: date
    quantity: float
    cost: float | None
    cost_currency: str | None
    #: "sell" or "delivery_out"; a delivery out has no proceeds and no result.
    kind: str
    closing_transaction_id: int
    proceeds: float | None
    fees: float
    taxes: float
    currency: str | None
    provisional: bool

    @property
    def holding_days(self) -> int:
        return (self.closed - self.opened).days

    @property
    def result(self) -> float | None:
        """Realised result in the booking currency, when it can be computed
        without conversion (same currency, known cost, a sale)."""
        if self.kind != "sell" or self.proceeds is None or self.cost is None:
            return None
        if self.cost_currency != self.currency:
            return None
        return self.proceeds - self.fees - self.cost


@dataclass(frozen=True)
class LotCost:
    """An open lot's cost as it stood at one point in time: in the currency
    it was booked in, with the day the lot was opened (the day of the rate
    that converts it, plan 7.1)."""

    opened: date
    cost: float | None
    currency: str | None


@dataclass
class HoldingState:
    """The holding of one instrument right after one transaction.

    The cost is kept per open lot, not summed: lots booked in different
    currencies only add up after conversion, which is the caller's step.
    """

    instrument_id: int
    date: date
    transaction_id: int
    type: str
    quantity: float
    lots: list[LotCost]
    linked_from: int | None = None

    def booked_in(self) -> dict[str, float]:
        """The known cost of the open lots per booking currency."""
        out: dict[str, float] = {}
        for lot in self.lots:
            if lot.cost is not None and lot.currency:
                out[lot.currency] = out.get(lot.currency, 0.0) + lot.cost
        return dict(sorted(out.items()))

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "date": self.date.isoformat(),
            "transaction_id": self.transaction_id,
            "type": self.type,
            "quantity": self.quantity,
            "cost_booked_in": self.booked_in(),
            "linked_from_instrument_id": self.linked_from,
        }


@dataclass
class Book:
    """The result of replaying a portfolio's transactions."""

    open_lots: list[Lot]
    closed_lots: list[ClosedLot]
    states: list[HoldingState]

    def positions(self) -> dict[int, list[Lot]]:
        """Open lots per instrument, oldest first."""
        out: dict[int, list[Lot]] = {}
        for lot in self.open_lots:
            out.setdefault(lot.instrument_id, []).append(lot)
        return out

    def holdings_on(self, day: date) -> dict[int, float]:
        """Quantity per instrument at the end of ``day``."""
        last: dict[int, float] = {}
        for state in self.states:
            if state.date > day:
                break
            last[state.instrument_id] = state.quantity
        return {k: v for k, v in last.items() if v > 0 and not _eq(v, 0.0)}


def _date(value: Any) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def _amount(row: dict[str, Any]) -> float | None:
    if row.get("price") is None:
        return None
    minor = MINOR_UNITS.get(str(row.get("unit") or ""))
    factor = minor.factor if minor is not None else 1
    return float(row["quantity"]) * float(row["price"]) / factor


def settlement(row: dict[str, Any]) -> float | None:
    """The money that moved: costs add to a buy and reduce a sale or payout."""
    amount = _amount(row)
    if amount is None:
        return None
    costs = float(row.get("fees") or 0) + float(row.get("taxes") or 0)
    return amount + costs if row["type"] in OPENING else amount - costs


def replay(rows: Iterable[dict[str, Any]]) -> Book:
    """Replay transactions in booking order (date, then ID).

    Rows carry the store's columns. A price in a minor unit (``unit`` GBX)
    is converted, so lots hold the major currency (``currency``).
    """
    ordered = sorted(rows, key=lambda r: (str(r["date"]), int(r["id"])))
    lots: dict[int, list[Lot]] = {}
    closed: list[ClosedLot] = []
    states: list[HoldingState] = []

    def state(instrument_id: int, row: dict[str, Any], linked_from: int | None = None) -> None:
        open_ = lots.get(instrument_id, [])
        qty = sum(lot.quantity for lot in open_)
        states.append(
            HoldingState(
                instrument_id=instrument_id,
                date=_date(row["date"]),
                transaction_id=int(row["id"]),
                type=str(row["type"]),
                quantity=0.0 if _eq(qty, 0.0) else qty,
                lots=[LotCost(lot.opened, lot.cost, lot.currency) for lot in open_],
                linked_from=linked_from,
            )
        )

    for row in ordered:
        kind = row["type"]
        inst = int(row["instrument_id"])
        day = _date(row["date"])
        provisional = bool(row.get("provisional"))
        if kind in OPENING:
            qty = float(row["quantity"])
            amount = _amount(row)
            cost = None
            if amount is not None:
                cost = amount + float(row.get("fees") or 0) + float(row.get("taxes") or 0)
            lots.setdefault(inst, []).append(
                Lot(
                    id=int(row["id"]),
                    instrument_id=inst,
                    opened=day,
                    quantity=qty,
                    cost=cost,
                    currency=row.get("currency"),
                    provisional=provisional,
                )
            )
            state(inst, row)
        elif kind in CLOSING:
            _close(lots, closed, row, inst, day, provisional)
            state(inst, row)
        elif kind == "split":
            factor = float(row["ratio_to"]) / float(row["ratio_from"])
            for lot in lots.get(inst, []):
                lot.quantity *= factor
            state(inst, row)
        elif kind == "corporate_action":
            factor = float(row["ratio_to"]) / float(row["ratio_from"])
            new = int(row["new_instrument_id"])
            moving = lots.pop(inst, [])
            for lot in moving:
                lot.quantity *= factor
                lot.history.append(lot.instrument_id)
                lot.instrument_id = new
            target = lots.setdefault(new, [])
            target.extend(moving)
            target.sort(key=lambda lot: (lot.opened, lot.id))
            state(inst, row)
            state(new, row, linked_from=inst)
        # dividends change no holdings

    open_lots = [lot for group in lots.values() for lot in group]
    open_lots.sort(key=lambda lot: (lot.instrument_id, lot.opened, lot.id))
    return Book(open_lots=open_lots, closed_lots=closed, states=states)


def _close(
    lots: dict[int, list[Lot]],
    closed: list[ClosedLot],
    row: dict[str, Any],
    inst: int,
    day: date,
    provisional: bool,
) -> None:
    qty = float(row["quantity"])
    open_ = lots.get(inst, [])
    held = sum(lot.quantity for lot in open_)
    if qty > held and not _eq(qty, held):
        raise FifoError(
            f"Transaction {row['id']} ({row['type']} on {day.isoformat()}) takes "
            f"{qty:g} units, but only {held:g} are held at that point."
        )
    proceeds_total = _amount(row) if row["type"] == "sell" else None
    fees_total = float(row.get("fees") or 0)
    taxes_total = float(row.get("taxes") or 0)
    remaining = qty
    while remaining > 0 and open_ and not _eq(remaining, 0.0):
        lot = open_[0]
        take = (
            lot.quantity
            if (remaining > lot.quantity or _eq(remaining, lot.quantity))
            else remaining
        )
        share = take / qty
        lot_share = take / lot.quantity
        cost = lot.cost * lot_share if lot.cost is not None else None
        closed.append(
            ClosedLot(
                lot_id=lot.id,
                instrument_id=inst,
                opened=lot.opened,
                closed=day,
                quantity=take,
                cost=cost,
                cost_currency=lot.currency,
                kind=str(row["type"]),
                closing_transaction_id=int(row["id"]),
                proceeds=proceeds_total * share if proceeds_total is not None else None,
                fees=fees_total * share,
                taxes=taxes_total * share,
                currency=row.get("currency"),
                provisional=provisional or lot.provisional,
            )
        )
        if take == lot.quantity or _eq(take, lot.quantity):
            open_.pop(0)
        else:
            lot.quantity -= take
            if lot.cost is not None:
                lot.cost -= cost or 0.0
        remaining -= take
