"""Standard models: one fixed request and one fixed result shape per tool (plan 9.1).

Every adapter maps its service onto these models. Fields a service has beyond
them go into ``extras`` (marked as that service's own), never into new
top-level fields.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .units import MINOR_UNITS, check_currency

InstrumentType = Literal[
    "stock",
    "etf",
    "fund",
    "index",
    "bond",
    "certificate",
    "warrant",
    "crypto",
    "currency",
    "commodity",
    "other",
]

Interval = Literal["1m", "5m", "1h", "1d", "1w", "1mo"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Price(_Model):
    """A price with an unambiguous unit (plan section 7).

    ``currency`` is always the ISO 4217 code of the major currency (GBP, ZAR,
    ILS, EUR, …). ``unit`` is either the same code or the minor unit the
    service quoted in (GBX = pence, ZAC = South African cents, ILA = agorot).
    """

    value: float
    currency: str
    unit: str

    @field_validator("currency")
    @classmethod
    def _currency(cls, v: str) -> str:
        return check_currency(v)

    @field_validator("unit")
    @classmethod
    def _unit(cls, v: str) -> str:
        v = v.upper()
        if v not in MINOR_UNITS:
            check_currency(v)
        return v

    def in_major(self) -> float:
        """The value in the major currency (pence → pounds etc.)."""
        minor = MINOR_UNITS.get(self.unit)
        if minor is None:
            return self.value
        return self.value / minor.factor


# ----------------------------------------------------------------- instruments


class InstrumentRef(_Model):
    """How a caller names a security: an ISIN, or a symbol with an optional
    exchange (ISO 10383 MIC such as XETR, XFRA, XSTU, XLON, XNAS, XNYS)."""

    isin: str | None = Field(default=None, pattern=r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
    symbol: str | None = Field(default=None, min_length=1, max_length=40)
    exchange: str | None = Field(default=None, pattern=r"^[A-Z0-9]{4}$")

    def label(self) -> str:
        parts = [p for p in (self.isin, self.symbol) if p]
        text = " / ".join(parts) or "?"
        return f"{text} on {self.exchange}" if self.exchange else text


class Instrument(_Model):
    symbol: str
    name: str | None = None
    isin: str | None = None
    figi: str | None = None
    exchange: str | None = None
    currency: str | None = None
    type: InstrumentType = "other"
    #: The symbol the service itself uses (for example "SAP.XETRA" at EODHD).
    provider_symbol: str | None = None
    extras: dict[str, Any] = Field(default_factory=dict)


class SearchRequest(_Model):
    query: str = Field(min_length=1, max_length=100)
    type: InstrumentType | None = None
    limit: int = Field(default=10, ge=1, le=50)


class SearchResult(_Model):
    instruments: list[Instrument]


# ---------------------------------------------------------------------- quotes


class QuoteRequest(_Model):
    instrument: InstrumentRef


class Quote(_Model):
    instrument: Instrument
    price: Price
    #: When the price was set at the venue (UTC).
    time: datetime | None = None
    #: "last" for a traded or quoted price during the day, "close" for an
    #: end-of-day close.
    kind: Literal["last", "close"] = "last"
    previous_close: float | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    volume: float | None = None
    delay_minutes: int | None = None
    extras: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------- history


#: What a history's open, high, low and close are on: ``as_traded`` the
#: prices as they traded that day, for the shares as they were then;
#: ``split_adjusted`` rescaled to today's share count after later splits.
PriceBasis = Literal["as_traded", "split_adjusted"]


class HistoryRequest(_Model):
    instrument: InstrumentRef
    start: date | None = None
    end: date | None = None
    interval: Interval = "1d"
    #: The basis the caller needs; None leaves it to the service. A service
    #: that can deliver either delivers the one asked for; the result's
    #: ``basis`` always says which one it is.
    basis: PriceBasis | None = None


class Bar(_Model):
    time: datetime
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float
    #: Close adjusted for splits and distributions, where the service has it.
    adjusted_close: float | None = None
    volume: float | None = None


class History(_Model):
    instrument: Instrument
    interval: Interval
    currency: str
    unit: str
    #: The basis of every bar's open, high, low and close (``adjusted_close``
    #: is adjusted in any case). Required, so no service leaves it unsaid.
    basis: PriceBasis
    bars: list[Bar]
    extras: dict[str, Any] = Field(default_factory=dict)


# ------------------------------------------------------------------------- fx


class FxRequest(_Model):
    amount: float = 1.0
    from_currency: str
    to_currency: str
    #: The day whose reference rate is used; None for the latest.
    on_date: date | None = None

    @field_validator("from_currency", "to_currency")
    @classmethod
    def _iso(cls, v: str) -> str:
        return check_currency(v)


class FxConversion(_Model):
    amount: float
    from_currency: str
    to_currency: str
    rate: float
    result: float
    #: The reference date of the rate that was used.
    rate_date: date


# --------------------------------------------------------------------- crypto


class CryptoQuoteRequest(_Model):
    #: Coin symbol such as BTC, ETH.
    coin: str = Field(min_length=1, max_length=20)
    vs_currency: str = "EUR"


class CryptoQuote(_Model):
    coin: str
    vs_currency: str
    price: float
    time: datetime | None = None
    change_24h_pct: float | None = None
    volume_24h: float | None = None
    market_cap: float | None = None
    #: The service's own identifier (Kraken pair, CoinMarketCap id).
    provider_symbol: str | None = None
    extras: dict[str, Any] = Field(default_factory=dict)


class CryptoHistoryRequest(_Model):
    coin: str = Field(min_length=1, max_length=20)
    vs_currency: str = "EUR"
    start: date | None = None
    end: date | None = None
    interval: Interval = "1d"


class CryptoHistory(_Model):
    coin: str
    vs_currency: str
    interval: Interval
    bars: list[Bar]
    provider_symbol: str | None = None
    extras: dict[str, Any] = Field(default_factory=dict)


class CryptoPortfolioRequest(_Model):
    #: "balances": current holdings per coin; "gains": realised and unrealised
    #: gains per coin, as the service computes them.
    view: Literal["balances", "gains"] = "balances"


class CryptoHolding(_Model):
    coin: str
    amount: float
    value: float | None = None
    value_currency: str | None = None
    extras: dict[str, Any] = Field(default_factory=dict)


class CryptoPortfolio(_Model):
    view: Literal["balances", "gains"]
    holdings: list[CryptoHolding]
    total_value: float | None = None
    value_currency: str | None = None
    extras: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------- indicators

IndicatorName = Literal["sma", "ema", "rsi", "macd", "bollinger", "atr"]


class IndicatorRequest(_Model):
    instrument: InstrumentRef | None = None
    #: For a crypto asset instead of a security: coin symbol, priced in
    #: ``vs_currency``.
    coin: str | None = None
    vs_currency: str = "EUR"
    indicator: IndicatorName
    #: Indicator parameters, for example {"period": 14} or
    #: {"fast": 12, "slow": 26, "signal": 9}. Missing ones take the standard
    #: defaults.
    params: dict[str, float] = Field(default_factory=dict)
    start: date | None = None
    end: date | None = None
    interval: Interval = "1d"


class IndicatorPoint(_Model):
    time: datetime
    values: dict[str, float | None]


class IndicatorSeries(_Model):
    indicator: IndicatorName
    params: dict[str, float]
    #: Where the history came from: the symbol or coin and its interval.
    source: str
    #: Currency and unit of the values of a price-based indicator (SMA, EMA,
    #: MACD, Bollinger, ATR): those of the history it was computed from, so a
    #: London listing in pence (GBX) stays distinguishable from pounds. None
    #: for RSI, which has no unit.
    currency: str | None = None
    unit: str | None = None
    #: The prices it was computed from: ``split_adjusted``; ``adjusted`` for
    #: splits and distributions; or ``as_traded``, where a split in the period
    #: distorts the values (a warning says so). None for a coin.
    basis: Literal["split_adjusted", "adjusted", "as_traded"] | None = None
    points: list[IndicatorPoint]
