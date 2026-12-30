"""Technical indicators, computed from a fetched history (plan 9.4).

Own implementation of the standard formulas; nothing is taken from
TradingView/Pine or another product's code. Conventions, as in the common
textbook definitions:

- EMA: smoothing 2 / (period + 1), seeded with the SMA of the first
  ``period`` values.
- RSI and ATR: Wilder's smoothing; the first average is the simple mean of
  the first ``period`` values, then ``(previous * (period - 1) + current) /
  period``. RSI is 100 when the average loss is 0.
- ATR: the first bar's true range is high - low.
- Bollinger: middle band SMA, bands at ``stddev`` population standard
  deviations.
- MACD: EMA(fast) - EMA(slow); signal is the EMA(signal) of the MACD line;
  histogram is MACD - signal.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Any

from .models import IndicatorName, IndicatorPoint, Interval

#: Standard parameters per indicator; the caller may override each.
DEFAULTS: dict[str, dict[str, float]] = {
    "sma": {"period": 20},
    "ema": {"period": 20},
    "rsi": {"period": 14},
    "macd": {"fast": 12, "slow": 26, "signal": 9},
    "bollinger": {"period": 20, "stddev": 2},
    "atr": {"period": 14},
}

_INTEGER_PARAMS = {"period", "fast", "slow", "signal"}
#: Bars shown after warm-up when the caller gives no start date.
_SHOWN_BARS = 100
_CALENDAR_DAYS_PER_BAR: dict[str, float] = {
    "1m": 1 / (60 * 6),
    "5m": 5 / (60 * 6),
    "1h": 1 / 6,
    "1d": 7 / 5,
    "1w": 7,
    "1mo": 31,
}


def resolve_params(indicator: IndicatorName, params: dict[str, float]) -> dict[str, float]:
    """Defaults merged with the caller's values; unknown or invalid
    parameters raise ValueError with a readable message."""
    defaults = DEFAULTS[indicator]
    unknown = sorted(set(params) - set(defaults))
    if unknown:
        raise ValueError(
            f"{indicator} has no parameter {', '.join(unknown)}; it takes {', '.join(defaults)}."
        )
    merged = {**defaults, **params}
    for key, value in merged.items():
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{indicator}: {key} must be a positive number.")
        if key in _INTEGER_PARAMS:
            if value != int(value) or value > 1000:
                raise ValueError(f"{indicator}: {key} must be a whole number up to 1000.")
            merged[key] = int(value)
    if indicator == "macd" and merged["fast"] >= merged["slow"]:
        raise ValueError("macd: fast must be shorter than slow.")
    return merged


def warmup_bars(indicator: IndicatorName, params: dict[str, float]) -> int:
    """How many bars come before the first value."""
    if indicator == "macd":
        return int(params["slow"]) + int(params["signal"]) - 2
    if indicator == "rsi":
        return int(params["period"])
    return int(params["period"]) - 1


def default_start(
    indicator: IndicatorName, params: dict[str, float], end: date, interval: Interval
) -> date:
    """A start date that yields enough bars for the indicator to warm up and
    still show about 100 values. For RSI and the EMA-based indicators more
    history makes the smoothing settle, so the warm-up is counted three
    times."""
    bars = warmup_bars(indicator, params)
    if indicator in ("rsi", "ema", "macd", "atr"):
        bars *= 3
    bars += _SHOWN_BARS
    days = math.ceil(bars * _CALENDAR_DAYS_PER_BAR[interval]) + 7
    return end - timedelta(days=days)


# ------------------------------------------------------------------ formulas


def sma(values: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    total = 0.0
    for i, v in enumerate(values):
        total += v
        if i >= period:
            total -= values[i - period]
        if i >= period - 1:
            out[i] = total / period
    return out


def ema(values: list[float | None], period: int) -> list[float | None]:
    """EMA over a series that may start with None (as MACD's line does)."""
    out: list[float | None] = [None] * len(values)
    k = 2 / (period + 1)
    start = next((i for i, v in enumerate(values) if v is not None), None)
    if start is None or len(values) - start < period:
        return out
    seed_end = start + period - 1
    prev = sum(v for v in values[start : seed_end + 1] if v is not None) / period
    out[seed_end] = prev
    for i in range(seed_end + 1, len(values)):
        v = values[i]
        if v is None:
            raise ValueError("gap in the series")
        prev = (v - prev) * k + prev
        out[i] = prev
    return out


def rsi(closes: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= period:
        return out
    gains = [0.0] * len(closes)
    losses = [0.0] * len(closes)
    for i in range(1, len(closes)):
        change = closes[i] - closes[i - 1]
        gains[i] = max(change, 0.0)
        losses[i] = max(-change, 0.0)
    avg_gain = sum(gains[1 : period + 1]) / period
    avg_loss = sum(losses[1 : period + 1]) / period
    out[period] = _rsi_value(avg_gain, avg_loss)
    for i in range(period + 1, len(closes)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        out[i] = _rsi_value(avg_gain, avg_loss)
    return out


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    return 100 - 100 / (1 + avg_gain / avg_loss)


def atr(
    highs: list[float], lows: list[float], closes: list[float], period: int
) -> list[float | None]:
    n = len(closes)
    out: list[float | None] = [None] * n
    if n < period:
        return out
    tr = [highs[0] - lows[0]]
    for i in range(1, n):
        prev = closes[i - 1]
        tr.append(max(highs[i] - lows[i], abs(highs[i] - prev), abs(lows[i] - prev)))
    value = sum(tr[:period]) / period
    out[period - 1] = value
    for i in range(period, n):
        value = (value * (period - 1) + tr[i]) / period
        out[i] = value
    return out


def bollinger(
    closes: list[float], period: int, k: float
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    middle = sma(closes, period)
    upper: list[float | None] = [None] * len(closes)
    lower: list[float | None] = [None] * len(closes)
    for i, m in enumerate(middle):
        if m is None:
            continue
        window = closes[i - period + 1 : i + 1]
        sd = math.sqrt(sum((v - m) ** 2 for v in window) / period)
        upper[i] = m + k * sd
        lower[i] = m - k * sd
    return middle, upper, lower


def macd(
    closes: list[float], fast: int, slow: int, signal: int
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    fast_ema = ema(list(closes), fast)
    slow_ema = ema(list(closes), slow)
    line: list[float | None] = [
        f - s if f is not None and s is not None else None
        for f, s in zip(fast_ema, slow_ema, strict=True)
    ]
    sig = ema(line, signal)
    hist: list[float | None] = [
        m - s if m is not None and s is not None else None for m, s in zip(line, sig, strict=True)
    ]
    return line, sig, hist


# -------------------------------------------------------------------- entry


def compute(
    indicator: IndicatorName, params: dict[str, float], bars: list[dict[str, Any]]
) -> list[IndicatorPoint]:
    """One point per bar (oldest first). Values are None while the indicator
    is still warming up. ``bars`` are standard-model Bar dicts."""
    ordered = sorted(bars, key=lambda b: _time(b["time"]))
    need = warmup_bars(indicator, params) + 1
    if len(ordered) < need:
        raise ValueError(
            f"{indicator} needs at least {need} bars; the service returned {len(ordered)}. "
            "Choose an earlier start date."
        )
    times = [_time(b["time"]) for b in ordered]
    closes = [float(b["close"]) for b in ordered]
    series: dict[str, list[float | None]]
    if indicator == "sma":
        series = {"sma": sma(closes, int(params["period"]))}
    elif indicator == "ema":
        series = {"ema": ema(list(closes), int(params["period"]))}
    elif indicator == "rsi":
        series = {"rsi": rsi(closes, int(params["period"]))}
    elif indicator == "macd":
        line, sig, hist = macd(
            closes, int(params["fast"]), int(params["slow"]), int(params["signal"])
        )
        series = {"macd": line, "signal": sig, "histogram": hist}
    elif indicator == "bollinger":
        mid, up, low = bollinger(closes, int(params["period"]), float(params["stddev"]))
        series = {"middle": mid, "upper": up, "lower": low}
    elif indicator == "atr":
        missing = [
            i for i, b in enumerate(ordered) if b.get("high") is None or b.get("low") is None
        ]
        if missing:
            raise ValueError(
                "atr needs high and low for every bar; the service did not deliver them."
            )
        highs = [float(b["high"]) for b in ordered]
        lows = [float(b["low"]) for b in ordered]
        series = {"atr": atr(highs, lows, closes, int(params["period"]))}
    else:  # pragma: no cover - Literal guards this
        raise ValueError(f"unknown indicator {indicator}")
    return [
        IndicatorPoint(time=t, values={name: values[i] for name, values in series.items()})
        for i, t in enumerate(times)
    ]


def adjust(bars: list[dict[str, Any]], need: int) -> list[dict[str, Any]] | None:
    """The bars on their adjusted closes, open, high and low scaled alike,
    from the last gap in the adjusted closes on; None when fewer than
    ``need`` are left."""
    out: list[dict[str, Any]] = []
    for bar in sorted(bars, key=lambda b: _time(b["time"])):
        adjusted, close = bar.get("adjusted_close"), float(bar["close"])
        if adjusted is None or float(adjusted) <= 0 or close <= 0:
            out = []
            continue
        factor = float(adjusted) / close
        scaled = {
            k: float(bar[k]) * factor if bar.get(k) is not None else None
            for k in ("open", "high", "low")
        }
        out.append({**bar, **scaled, "close": float(adjusted)})
    return out if len(out) >= need else None


def split_like_jump(bars: list[dict[str, Any]]) -> str | None:
    """The first day whose close is at most 5/9 or at least 9/5 of the one
    before, as a split of 2:1 or more leaves it; None without one."""
    ordered = sorted(bars, key=lambda b: _time(b["time"]))
    for before, bar in zip(ordered, ordered[1:], strict=False):
        a, b = float(before["close"]), float(bar["close"])
        if a > 0 and b > 0 and max(a / b, b / a) >= 1.8:
            return _time(bar["time"]).date().isoformat()
    return None


def _time(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))
