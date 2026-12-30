"""Indicators against reference values on made-up price series (worked out by
the independent generator fixtures/indicators/make_reference.py from the
textbook definitions) and hand-derived series."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import httpx
import pytest

from palaia_finance import indicators as ind
from palaia_finance.adapters.base import Adapter, Coverage, Result
from palaia_finance.app import build
from palaia_finance.models import (
    Bar,
    CryptoHistory,
    History,
    HistoryRequest,
    IndicatorRequest,
    Instrument,
    InstrumentRef,
)

REF = json.loads((Path(__file__).parent / "fixtures/indicators/reference.json").read_text())


def _bars(closes, highs=None, lows=None):
    start = datetime(2026, 1, 1)
    return [
        {
            "time": (start + timedelta(days=i)).isoformat(),
            "close": c,
            "high": highs[i] if highs else None,
            "low": lows[i] if lows else None,
        }
        for i, c in enumerate(closes)
    ]


def _assert_series(got, expected, tol=5e-4):
    assert len(got) == len(expected)
    for i, (g, e) in enumerate(zip(got, expected, strict=True)):
        if e is None:
            assert g is None, f"index {i}: expected warm-up None, got {g}"
        else:
            assert g == pytest.approx(e, abs=tol), f"index {i}"


def _values(points, key):
    return [p.values[key] for p in points]


def test_rsi_matches_reference():
    ref = REF["rsi14"]
    pts = ind.compute("rsi", ind.resolve_params("rsi", {}), _bars(ref["close"]))
    _assert_series(_values(pts, "rsi"), ref["rsi"])


def test_sma_and_ema_match_reference():
    ref = REF["ma10"]
    bars = _bars(ref["close"])
    _assert_series(_values(ind.compute("sma", {"period": 10}, bars), "sma"), ref["sma"])
    _assert_series(_values(ind.compute("ema", {"period": 10}, bars), "ema"), ref["ema"])


def test_atr_matches_reference():
    ref = REF["atr14"]
    pts = ind.compute("atr", {"period": 14}, _bars(ref["close"], ref["high"], ref["low"]))
    _assert_series(_values(pts, "atr"), ref["atr"])


def test_bollinger_matches_reference():
    ref = REF["bb20_2"]
    pts = ind.compute("bollinger", {"period": 20, "stddev": 2}, _bars(ref["close"]))
    for key in ("middle", "upper", "lower"):
        _assert_series(_values(pts, key), ref[key])


def test_macd_on_a_linear_series():
    # For x_t = t an SMA-seeded EMA(n) is exactly t - (n - 1) / 2 from its
    # first value on, so MACD(12, 26) is (26 - 12) / 2 = 7, the signal line
    # (EMA of a constant) is 7 and the histogram 0.
    closes = [float(t) for t in range(60)]
    pts = ind.compute("macd", ind.resolve_params("macd", {}), _bars(closes))
    line, sig, hist = (_values(pts, k) for k in ("macd", "signal", "histogram"))
    assert all(v is None for v in line[:25]) and line[25] == pytest.approx(7)
    assert all(v is None for v in sig[:33]) and sig[33] == pytest.approx(7)
    assert all(v == pytest.approx(7) for v in line[25:])
    assert all(v == pytest.approx(0, abs=1e-9) for v in hist[33:])


def test_rsi_extremes():
    up = _values(ind.compute("rsi", {"period": 3}, _bars([1, 2, 3, 4, 5])), "rsi")
    assert up == [None, None, None, 100.0, 100.0]
    flat = _values(ind.compute("rsi", {"period": 3}, _bars([5, 5, 5, 5])), "rsi")
    assert flat[3] == 50.0
    down = _values(ind.compute("rsi", {"period": 3}, _bars([5, 4, 3, 2])), "rsi")
    assert down[3] == 0.0


def test_too_few_bars_is_a_clear_error():
    with pytest.raises(ValueError, match="needs at least 15 bars; the service returned 3"):
        ind.compute("rsi", {"period": 14}, _bars([1, 2, 3]))


def test_atr_without_high_low_is_refused():
    with pytest.raises(ValueError, match="high and low"):
        ind.compute("atr", {"period": 2}, _bars([1, 2, 3]))


@pytest.mark.parametrize(
    ("indicator", "params", "message"),
    [
        ("rsi", {"length": 3}, "no parameter length"),
        ("sma", {"period": 0}, "positive"),
        ("ema", {"period": 2.5}, "whole number"),
        ("macd", {"fast": 30}, "fast must be shorter"),
    ],
)
def test_invalid_params(indicator, params, message):
    with pytest.raises(ValueError, match=message):
        ind.resolve_params(indicator, params)


def test_resolve_params_merges_defaults():
    assert ind.resolve_params("macd", {"signal": 5}) == {"fast": 12, "slow": 26, "signal": 5}
    assert ind.resolve_params("bollinger", {"stddev": 2.5}) == {"period": 20, "stddev": 2.5}


def test_default_start_leaves_room_for_warm_up():
    end = date(2026, 12, 10)
    start = ind.default_start("macd", ind.resolve_params("macd", {}), end, "1d")
    # (26 + 9 - 2) * 3 + 100 = 199 trading days ≈ 279 calendar days, + 7.
    assert (end - start).days == 286


class _History(Adapter):
    """Made-up closes: a London listing in pence and a coin in euros."""

    name: ClassVar[str] = "fakehistory"
    title: ClassVar[str] = "Fake history"
    coverage: ClassVar[Coverage] = Coverage(
        tools=("history", "crypto_history"), markets="test", instrument_types=("stock",), limits=""
    )
    terms_doc: ClassVar[str] = "docs/providers/fakehistory.md"

    async def run(self, tool: str, request: Any) -> Result:
        bars = [
            Bar(time=f"2026-12-0{d}T00:00:00Z", close=c)
            for d, c in ((7, 440.0), (8, 460.0), (9, 450.0))
        ]
        if tool == "history":
            return Result(
                data=History(
                    instrument=Instrument(symbol="EXMP.LSE"),
                    interval="1d",
                    currency="GBP",
                    unit="GBX",
                    basis="as_traded",
                    bars=bars,
                )
            )
        return Result(
            data=CryptoHistory(
                coin=request.coin, vs_currency=request.vs_currency, interval="1d", bars=bars
            )
        )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("indicator", "currency", "unit"),
    [("sma", "GBP", "GBX"), ("macd", "GBP", "GBX"), ("rsi", None, None)],
)
async def test_a_price_indicator_keeps_the_unit_of_its_history(indicator, currency, unit):
    app = build({"SERVICES": "fakehistory"}, httpx.AsyncClient(), {"fakehistory": _History})
    out = await app.indicators(
        IndicatorRequest(
            instrument=InstrumentRef(symbol="EXMP.LSE"),
            indicator=indicator,
            params={"period": 2} if indicator != "macd" else {"fast": 1, "slow": 2, "signal": 1},
            start=date(2026, 12, 7),
        )
    )
    assert out["error"] is None
    assert (out["data"]["currency"], out["data"]["unit"]) == (currency, unit)


@pytest.mark.anyio
async def test_a_coin_indicator_is_in_the_quote_currency():
    app = build({"SERVICES": "fakehistory"}, httpx.AsyncClient(), {"fakehistory": _History})
    out = await app.indicators(
        IndicatorRequest(coin="BTC", indicator="sma", params={"period": 2}, start=date(2026, 12, 7))
    )
    assert out["data"]["points"][-1]["values"]["sma"] == 455.0
    assert (out["data"]["currency"], out["data"]["unit"]) == ("EUR", "EUR")


class _Split(Adapter):
    """A 10:1 split 12 bars before the end, the value otherwise unchanged."""

    name: ClassVar[str] = "fakesplit"
    title: ClassVar[str] = "Fake split"
    coverage: ClassVar[Coverage] = Coverage(
        tools=("history",), markets="test", instrument_types=("stock",), limits=""
    )
    terms_doc: ClassVar[str] = "docs/providers/fakesplit.md"
    adjusted: ClassVar[bool] = True
    asked: ClassVar[list[HistoryRequest]] = []
    count: ClassVar[int] = 80

    async def run(self, tool: str, request: Any) -> Result:
        self.asked.append(request)
        bars = []
        for i in range(self.count):
            factor = 10 if i < self.count - 12 else 1
            bars.append(
                Bar(
                    time=datetime(2020, 1, 1, tzinfo=UTC) + timedelta(days=i),
                    high=101.0 * factor,
                    low=99.0 * factor,
                    close=100.0 * factor,
                    adjusted_close=100.0 if self.adjusted else None,
                )
            )
        return Result(
            data=History(
                instrument=Instrument(symbol="EXMP"),
                interval="1d",
                currency="EUR",
                unit="EUR",
                basis="as_traded",
                bars=bars,
            )
        )


def _split_app(**attrs):
    cls = type("_S", (_Split,), {"asked": [], **attrs})
    return build({"SERVICES": "fakesplit"}, httpx.AsyncClient(), {"fakesplit": cls}), cls


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("indicator", "params", "key", "value"),
    [("sma", {"period": 50}, "sma", 100.0), ("rsi", {}, "rsi", 50.0), ("atr", {}, "atr", 2.0)],
)
async def test_indicators_are_computed_from_adjusted_prices(indicator, params, key, value):
    app, cls = _split_app()
    out = await app.indicators(
        IndicatorRequest(
            instrument=InstrumentRef(symbol="EXMP"), indicator=indicator, params=params
        )
    )
    assert out["data"]["points"][-1]["values"][key] == pytest.approx(value)
    assert out["data"]["basis"] == "adjusted" and out["warnings"] == []
    assert cls.asked[0].basis == "split_adjusted"


@pytest.mark.anyio
async def test_indicators_from_prices_as_traded_carry_a_warning_with_the_jump():
    app, _ = _split_app(adjusted=False)
    out = await app.indicators(
        IndicatorRequest(instrument=InstrumentRef(symbol="EXMP"), indicator="rsi")
    )
    assert out["data"]["basis"] == "as_traded"
    (warning,) = out["warnings"]
    assert warning["code"] == "price_basis" and "2020-03-09" in warning["message"]


@pytest.mark.anyio
async def test_a_history_without_start_or_with_many_bars_is_limited_and_says_so():
    app, cls = _split_app(count=700)
    request = HistoryRequest(instrument=InstrumentRef(symbol="EXMP"), end=date(2026, 12, 9))
    out = await app.history(request)
    assert cls.asked[0].start == date(2025, 12, 9)
    assert [w["code"] for w in out["warnings"]] == ["default_period", "truncated"]
    assert len(out["data"]["bars"]) == 500
    assert out["data"]["bars"][-1]["close"] == 100.0  # the latest ones
    whole = await app.history(request.model_copy(update={"start": date(2020, 1, 1)}), 1000)
    assert len(whole["data"]["bars"]) == 700 and whole["warnings"] == []


@pytest.mark.anyio
async def test_a_gap_in_early_adjusted_closes_leaves_the_rest_adjusted():
    class Gap(_Split):
        async def run(self, tool: str, request: Any) -> Result:
            result = await super().run(tool, request)
            result.data.bars[0].adjusted_close = None
            return result

    app = build({"SERVICES": "fakesplit"}, httpx.AsyncClient(), {"fakesplit": Gap})
    out = await app.indicators(
        IndicatorRequest(
            instrument=InstrumentRef(symbol="EXMP"), indicator="sma", params={"period": 50}
        )
    )
    assert out["data"]["points"][-1]["values"]["sma"] == pytest.approx(100.0)
    assert out["data"]["basis"] == "adjusted"
    assert [w["code"] for w in out["warnings"]] == ["row_dropped"]


@pytest.mark.anyio
async def test_the_latest_bars_are_kept_from_a_descending_answer():
    class Descending(_Split):
        async def run(self, tool: str, request: Any) -> Result:
            result = await super().run(tool, request)
            result.data.bars.reverse()
            return result

    app = build({"SERVICES": "fakesplit"}, httpx.AsyncClient(), {"fakesplit": Descending})
    out = await app.history(
        HistoryRequest(instrument=InstrumentRef(symbol="EXMP"), start=date(2020, 1, 1)), 1
    )
    assert out["data"]["bars"][0]["time"].startswith("2020-03-20")
