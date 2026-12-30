"""Builds the add-on from its settings: the active adapters, the router and
the market data tools."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import httpx

from . import indicators as ind
from .adapters import ALL_ADAPTERS
from .adapters.base import Adapter
from .bank import BankService
from .envelope import Envelope, Warning_
from .models import (
    CryptoHistoryRequest,
    CryptoPortfolioRequest,
    CryptoQuoteRequest,
    FxRequest,
    HistoryRequest,
    IndicatorRequest,
    IndicatorSeries,
    QuoteRequest,
    SearchRequest,
)
from .portfolio import PortfolioService, WatchlistService
from .router import Router
from .settings import Settings, load

USER_AGENT = "palaia-finance (self-hosted palaia add-on)"

#: What the owner should activate for which kind of asset, best fit first; the
#: README and catalog-entry.json say the same.
GUIDANCE: list[dict[str, Any]] = [
    {
        "assets": "stocks and ETFs in Germany and Europe",
        "services": ["eodhd", "alphavantage"],
        "note": "Needs a key. alphavantage covers Xetra, Frankfurt and London only.",
    },
    {
        "assets": "stocks and ETFs in the US",
        "services": ["massive", "eodhd", "alphavantage"],
        "note": "Needs a key. massive covers the US only.",
    },
    {"assets": "exchange rates", "services": ["frankfurter"], "note": "No key."},
    {
        "assets": "crypto",
        "services": ["kraken", "coinmarketcap", "coingecko"],
        "note": "Works without a key.",
    },
    {
        "assets": "finding a security by name, ISIN or WKN",
        "services": ["openfigi", "eodhd"],
        "note": "openfigi works without a key and has no prices.",
    },
    {
        "assets": "options and futures on Eurex",
        "services": [],
        "note": "No service of this add-on covers them.",
    },
    {
        "assets": "German certificates, warrants and knock-outs",
        "services": [],
        "note": (
            "No service of this add-on covers them. Supply a price with price_supply, or "
            "read the bank's depot with bank_depot_holdings."
        ),
    },
]


#: Calendar days ``history`` covers when the caller names no start.
DEFAULT_HISTORY_DAYS: dict[str, int] = {
    "1m": 5,
    "5m": 7,
    "1h": 60,
    "1d": 365,
    "1w": 5 * 365,
    "1mo": 20 * 365,
}
#: Bars per answer unless the caller asks for more: about 65,000 characters.
DEFAULT_BARS = 500
MAX_BARS = 20_000


def _latest(env: Envelope, limit: int) -> dict[str, Any]:
    """At most ``limit`` bars, the latest ones, and a warning when some are
    left out."""
    bars = env.data["bars"] if env.data else []
    if len(bars) > limit:
        env.data["bars"] = sorted(bars, key=lambda b: str(b["time"]))[-limit:]
        env.warnings.append(
            Warning_(
                code="truncated",
                message=(
                    f"The period has {len(bars)} bars; these are the latest {limit}, from "
                    f"{str(env.data['bars'][0]['time'])[:10]}. For the rest, set end to an "
                    "earlier date, choose a longer interval or raise limit."
                ),
            )
        )
    return env.model_dump(mode="json")


def make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(20.0, connect=10.0),
        headers={"User-Agent": USER_AGENT},
        follow_redirects=False,
    )


def _check_limit(limit: int) -> None:
    if not 1 <= limit <= MAX_BARS:
        raise ValueError(f"limit must be between 1 and {MAX_BARS}.")


@dataclass
class FinanceApp:
    settings: Settings
    router: Router
    adapters: dict[str, type[Adapter]]
    #: The portfolio data; None when the owner switched off both the
    #: portfolio and the watchlist tools.
    portfolio: PortfolioService | None = None
    #: The watchlist tools; None when the owner switched the group off.
    watchlists: WatchlistService | None = None
    bank: BankService | None = None

    # ------------------------------------------------------------------ tools

    def coverage(self) -> dict[str, Any]:
        active_names = [a.name for a in self.router.active]
        services = []
        for name, cls in self.adapters.items():
            active = name in active_names
            env = self.settings.env
            missing = [
                c.label for c in cls.credentials if c.required and not env.get(c.env, "").strip()
            ]
            services.append(
                {
                    "service": name,
                    "title": cls.title,
                    "active": active,
                    "order": active_names.index(name) + 1 if active else None,
                    "missing_credentials": missing,
                    "ready": active and not missing,
                    "tools": list(cls.coverage.tools),
                    "markets": cls.coverage.markets,
                    "instrument_types": list(cls.coverage.instrument_types),
                    "limits": cls.coverage.limits,
                    "notices": list(cls.notices),
                    "terms_check": cls.terms_doc,
                }
            )
        by_tool: dict[str, list[str]] = {}
        for tool in (
            "search_instrument",
            "quote",
            "history",
            "fx_convert",
            "crypto_quote",
            "crypto_history",
            "crypto_portfolio",
        ):
            by_tool[tool] = [
                a.name for a in self.router.active if a.serves(tool) and not a.missing_credentials()
            ]
        by_tool["indicators"] = sorted(set(by_tool["history"]) | set(by_tool["crypto_history"]))
        return Envelope(
            data={
                "services": services,
                "ready_services_per_tool": by_tool,
                "which_service_for": GUIDANCE,
            },
            provider="palaia-finance",
            warnings=self.router.settings_warnings,
        ).model_dump(mode="json")

    async def search_instrument(self, request: SearchRequest) -> dict[str, Any]:
        env = await self.router.run(
            "search_instrument", request, what=f"instrument search for {request.query!r}"
        )
        return env.model_dump(mode="json")

    async def quote(self, request: QuoteRequest) -> dict[str, Any]:
        env = await self.router.run(
            "quote", request, what=f"quote for {request.instrument.label()}"
        )
        return env.model_dump(mode="json")

    async def history(self, request: HistoryRequest, limit: int = DEFAULT_BARS) -> dict[str, Any]:
        _check_limit(limit)
        default_start = None
        if request.start is None:
            days = DEFAULT_HISTORY_DAYS[request.interval]
            default_start = (request.end or date.today()) - timedelta(days=days)
            request = request.model_copy(update={"start": default_start})
        env = await self.router.run(
            "history", request, what=f"price history for {request.instrument.label()}"
        )
        if default_start is not None and env.data:
            env.warnings.append(
                Warning_(
                    code="default_period",
                    message=(
                        f"No start date given; asked for the time from {default_start.isoformat()}"
                        ". Set start for an earlier one."
                    ),
                )
            )
        return _latest(env, limit)

    async def fx_convert(self, request: FxRequest) -> dict[str, Any]:
        env = await self.router.run(
            "fx_convert",
            request,
            what=f"conversion {request.from_currency} → {request.to_currency}",
        )
        return env.model_dump(mode="json")

    async def crypto_quote(self, request: CryptoQuoteRequest) -> dict[str, Any]:
        env = await self.router.run(
            "crypto_quote", request, what=f"quote for {request.coin} in {request.vs_currency}"
        )
        return env.model_dump(mode="json")

    async def crypto_history(
        self, request: CryptoHistoryRequest, limit: int = DEFAULT_BARS
    ) -> dict[str, Any]:
        _check_limit(limit)
        env = await self.router.run(
            "crypto_history",
            request,
            what=f"price history for {request.coin} in {request.vs_currency}",
        )
        return _latest(env, limit)

    async def crypto_portfolio(self, request: CryptoPortfolioRequest) -> dict[str, Any]:
        env = await self.router.run(
            "crypto_portfolio", request, what=f"crypto portfolio ({request.view})"
        )
        return env.model_dump(mode="json")

    async def indicators(self, request: IndicatorRequest) -> dict[str, Any]:
        """Fetch the history through the active services, then compute the
        indicator locally (own implementation of the standard formulas)."""
        if (request.instrument is None) == (request.coin is None):
            return Envelope(
                error="Name either an instrument (ISIN or symbol) or a coin, not both."
            ).model_dump(mode="json")
        try:
            params = ind.resolve_params(request.indicator, request.params)
        except ValueError as exc:
            return Envelope(error=str(exc)).model_dump(mode="json")
        start = request.start or ind.default_start(
            request.indicator, params, request.end or date.today(), request.interval
        )
        if request.instrument is not None:
            hist_req: Any = HistoryRequest(
                instrument=request.instrument,
                start=start,
                end=request.end,
                interval=request.interval,
                basis="split_adjusted",
            )
            env = await self.router.run(
                "history", hist_req, what=f"price history for {request.instrument.label()}"
            )
            source = request.instrument.label()
        else:
            hist_req = CryptoHistoryRequest(
                coin=request.coin or "",
                vs_currency=request.vs_currency,
                start=start,
                end=request.end,
                interval=request.interval,
            )
            env = await self.router.run(
                "crypto_history",
                hist_req,
                what=f"price history for {request.coin} in {request.vs_currency}",
            )
            source = f"{request.coin} in {request.vs_currency}"
        if env.data is None:
            return env.model_dump(mode="json")
        bars = env.data["bars"]
        basis = env.data.get("basis")
        if basis == "as_traded":
            adjusted = ind.adjust(bars, ind.warmup_bars(request.indicator, params) + 1)
            if adjusted is not None:
                if len(adjusted) < len(bars):
                    env.warnings.append(
                        Warning_(
                            code="row_dropped",
                            message=(
                                f"{len(bars) - len(adjusted)} bar(s) at the start left out: the "
                                "service has no complete adjusted closes there."
                            ),
                            provider=env.provider,
                        )
                    )
                bars, basis = adjusted, "adjusted"
            else:
                jump = ind.split_like_jump(bars)
                env.warnings.append(
                    Warning_(
                        code="price_basis",
                        message=(
                            "Computed from prices as traded; the service delivers none adjusted "
                            "for splits here. A split within the period makes the values wrong."
                            + (f" The price jumps like in a split on {jump}." if jump else "")
                        ),
                        provider=env.provider,
                    )
                )
        try:
            points = ind.compute(request.indicator, params, bars)
        except ValueError as exc:
            env.data = None
            env.error = str(exc)
            return env.model_dump(mode="json")
        if request.indicator == "rsi":
            currency = unit = None
        elif request.instrument is not None:
            currency, unit = env.data["currency"], env.data["unit"]
        else:
            currency = unit = env.data["vs_currency"]
        env.data = IndicatorSeries(
            indicator=request.indicator,
            params=params,
            source=f"{source}, {request.interval}",
            currency=currency,
            unit=unit,
            basis=basis,
            points=points,
        ).model_dump(mode="json")
        return env.model_dump(mode="json")


def build(
    env: dict[str, str],
    client: httpx.AsyncClient,
    adapters: dict[str, type[Adapter]] | None = None,
    factory: Callable[[type[Adapter], dict[str, str], httpx.AsyncClient], Adapter] | None = None,
) -> FinanceApp:
    adapters = dict(ALL_ADAPTERS if adapters is None else adapters)
    settings = load(env, set(adapters))
    make = factory or (lambda cls, e, c: cls(e, c))
    active = [make(adapters[name], settings.env, client) for name in settings.services]
    inactive = [cls for name, cls in adapters.items() if name not in settings.services]
    warnings: list[Warning_] = []
    if settings.unknown_services:
        warnings.append(
            Warning_(
                code="settings",
                message=(
                    "Unknown services in the add-on's settings, ignored: "
                    + ", ".join(settings.unknown_services)
                    + ". Known: "
                    + ", ".join(adapters)
                    + "."
                ),
            )
        )
    for problem in settings.problems:
        warnings.append(Warning_(code="settings", message=problem))
    router = Router(active, inactive, warnings)
    # Watchlists keep their instruments in the portfolio's database, so
    # they need its service even with the portfolio tools switched off.
    groups = settings.tool_groups
    portfolio = (
        PortfolioService(settings, router) if {"portfolio", "watchlists", "bank"} & groups else None
    )
    watchlists = (
        WatchlistService(portfolio) if portfolio is not None and "watchlists" in groups else None
    )
    return FinanceApp(
        settings=settings,
        router=router,
        adapters=adapters,
        portfolio=portfolio,
        watchlists=watchlists,
        bank=BankService(settings, portfolio)
        if portfolio is not None and "bank" in groups
        else None,
    )
