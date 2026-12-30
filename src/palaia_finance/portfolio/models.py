"""Requests of the portfolio and watchlist tools (plan 6.1–6.5, 9.4)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..models import InstrumentType
from ..units import check_currency, resolve_unit

#: Types booked with ``portfolio_add_transaction``; splits and changes of
#: instrument go through ``portfolio_corporate_action``.
BookingType = Literal["buy", "sell", "delivery_in", "delivery_out", "dividend"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InstrumentInput(_Model):
    """How a caller names an instrument: a stored instrument's ID, or an
    ISIN, WKN or symbol (with an optional exchange MIC) for a security, or a
    coin symbol for a crypto asset."""

    instrument_id: int | None = Field(default=None, ge=1)
    isin: str | None = Field(default=None, pattern=r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
    wkn: str | None = Field(default=None, pattern=r"^[A-Z0-9]{6}$")
    symbol: str | None = Field(default=None, min_length=1, max_length=40)
    exchange: str | None = Field(default=None, pattern=r"^[A-Z0-9]{4}$")
    coin: str | None = Field(default=None, min_length=1, max_length=20)
    #: Only used when the instrument is stored for the first time and no
    #: service resolves its type.
    type: InstrumentType | None = None
    #: The caller has checked that this is not the stored security it
    #: resembles; store it as one of its own.
    separate: bool = False

    @model_validator(mode="after")
    def _named(self) -> InstrumentInput:
        if not any((self.instrument_id, self.isin, self.wkn, self.symbol, self.coin)):
            raise ValueError("Name the instrument by instrument_id, isin, wkn, symbol or coin.")
        if self.coin and any((self.isin, self.wkn, self.symbol, self.exchange)):
            raise ValueError(
                "A coin is named by coin alone, without isin, wkn, symbol or exchange."
            )
        return self

    def label(self) -> str:
        if self.instrument_id:
            return f"instrument {self.instrument_id}"
        parts = [p for p in (self.isin, self.wkn, self.symbol, self.coin) if p]
        text = " / ".join(parts)
        return f"{text} on {self.exchange}" if self.exchange else text


def money_unit(value: str) -> tuple[str, str]:
    """A currency as given ("EUR", "GBX", "GBp") → (major currency, unit)."""
    return resolve_unit(value)


class TransactionInput(_Model):
    portfolio_id: int = Field(ge=1)
    instrument: InstrumentInput
    type: BookingType
    date: date
    quantity: float = Field(gt=0)
    #: Price per unit in ``currency``; empty for a delivery in whose cost is
    #: unknown. For a dividend: the payout per unit.
    price: float | None = Field(default=None, ge=0)
    #: ISO code, or a minor unit such as GBX for prices in pence.
    currency: str | None = None
    #: Fees and taxes: totals in the major currency (pounds for GBX).
    fees: float = Field(default=0.0, ge=0)
    taxes: float = Field(default=0.0, ge=0)
    note: str | None = Field(default=None, max_length=2000)
    external_ref: str | None = Field(default=None, min_length=1, max_length=200)
    provisional: bool = False
    #: The ID of a provisional transaction this booking replaces.
    replaces: int | None = Field(default=None, ge=1)

    @field_validator("currency")
    @classmethod
    def _currency(cls, v: str | None) -> str | None:
        if v is None:
            return None
        money_unit(v)
        return v.strip()

    @model_validator(mode="after")
    def _complete(self) -> TransactionInput:
        check_booking(self.type, self.price, self.currency)
        return self


def check_booking(kind: str, price: float | None, currency: str | None) -> None:
    if kind in ("buy", "sell", "dividend") and price is None:
        raise ValueError(f"A {kind} needs a price.")
    if price is not None and not currency:
        raise ValueError("A price needs its currency.")


class SuppliedPriceInput(_Model):
    instrument: InstrumentInput
    price: float = Field(gt=0)
    currency: str
    source: str = Field(min_length=1, max_length=200)
    time: datetime

    @field_validator("currency")
    @classmethod
    def _currency(cls, v: str) -> str:
        money_unit(v)
        return v.strip()


class PortfolioInput(_Model):
    name: str = Field(min_length=1, max_length=100)
    broker: str | None = Field(default=None, max_length=100)
    base_currency: str = "EUR"

    @field_validator("base_currency")
    @classmethod
    def _base(cls, v: str) -> str:
        return check_currency(v)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("The name is empty.")
        return v


def clean_name(v: str) -> str:
    v = v.strip()
    if not v:
        raise ValueError("The name is empty.")
    return v


class WatchlistInput(_Model):
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return clean_name(v)


class EntryInput(_Model):
    """A new watchlist entry (plan 6.5): the instrument, a note, and an
    optional target and stop price in one currency (section 7 units)."""

    watchlist_id: int = Field(ge=1)
    instrument: InstrumentInput
    note: str | None = Field(default=None, max_length=2000)
    target_price: float | None = Field(default=None, gt=0)
    stop_price: float | None = Field(default=None, gt=0)
    #: ISO code, or a minor unit such as GBX for prices in pence.
    currency: str | None = None

    @field_validator("currency")
    @classmethod
    def _currency(cls, v: str | None) -> str | None:
        if v is None:
            return None
        money_unit(v)
        return v.strip()

    @field_validator("note")
    @classmethod
    def _note(cls, v: str | None) -> str | None:
        return (v.strip() or None) if v is not None else None

    @model_validator(mode="after")
    def _levels(self) -> EntryInput:
        check_levels(self.target_price, self.stop_price, self.currency)
        return self


def check_levels(target: float | None, stop: float | None, currency: str | None) -> None:
    if (target is not None or stop is not None) and not currency:
        raise ValueError("A target or stop price needs its currency.")
