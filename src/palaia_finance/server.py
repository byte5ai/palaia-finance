"""The MCP server: streamable HTTP on :8940/mcp, as palaia's add-on
supervisor expects (ADR-008)."""

from __future__ import annotations

import logging
import os
import signal
import sys
from contextlib import asynccontextmanager
from datetime import date
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import __version__
from .app import DEFAULT_BARS, FinanceApp, build, make_client
from .bank.tools import register_bank_tools
from .envelope import guard
from .models import (
    CryptoHistoryRequest,
    CryptoPortfolioRequest,
    CryptoQuoteRequest,
    FxRequest,
    HistoryRequest,
    IndicatorName,
    IndicatorRequest,
    InstrumentRef,
    InstrumentType,
    Interval,
    QuoteRequest,
    SearchRequest,
)
from .portfolio.tools import register_portfolio_tools
from .portfolio.watchlist_tools import register_watchlist_tools

PORT = 8940
PATH = "/mcp"

INSTRUCTIONS = """\
Market data for securities and crypto assets, fetched from the services the \
owner activated in this add-on's settings, under the owner's own contracts, \
and the owner's portfolio and watchlists kept in palaia (portfolio_* tools, \
price_supply, watchlist_* tools). \
Every tool answers in the same envelope: data, provider (the service that \
answered), warnings, metadata (fetch time, delay, required notices) and error. \
Call `coverage` first to see which services are active and ready for which \
tools. Portfolio and watchlist write tools report every change in data.changes; delete \
only by ID. Pass the notices in metadata on when you show the data, and do not \
save a result whose metadata.extras.storage_allowed is false. Prices carry \
`currency` (ISO code) and `unit` (the same code, or GBX/ZAC/ILA for pence, \
South African cents, agorot). Securities are named by ISIN, or by symbol with \
an optional exchange as ISO 10383 MIC (XETR = Xetra, XFRA = Frankfurt, XSTU = \
Stuttgart, XLON = London, XNAS = Nasdaq, XNYS = NYSE).\
"""

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)


def _ref(isin: str | None, symbol: str | None, exchange: str | None) -> InstrumentRef:
    if not isin and not symbol:
        raise ValueError("Name the security by isin or by symbol.")
    return InstrumentRef(
        isin=isin.strip().upper() if isin else None,
        symbol=symbol.strip() if symbol else None,
        exchange=exchange.strip().upper() if exchange else None,
    )


def create_server(app: FinanceApp) -> MCPServer:
    @asynccontextmanager
    async def lifespan(_: MCPServer):
        try:
            yield
        finally:
            if app.bank is not None:
                await app.bank.close()

    server = MCPServer(
        name="palaia-finance",
        title="palaia finance",
        instructions=INSTRUCTIONS,
        version=__version__,
        lifespan=lifespan,
    )
    if "market_data" in app.settings.tool_groups:
        _market_data_tools(server, app)
    if app.portfolio is not None and "portfolio" in app.settings.tool_groups:
        register_portfolio_tools(server, app.portfolio)
    if app.watchlists is not None:
        register_watchlist_tools(server, app.watchlists)
    if app.bank is not None:
        register_bank_tools(server, app.bank)

    @server.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "version": __version__})

    return server


def _market_data_tools(server: MCPServer, app: FinanceApp) -> None:
    @server.tool(annotations=READ_ONLY)
    async def coverage() -> dict[str, Any]:
        """Which services are active and ready, which tools, markets and
        instrument types each serves, their plan limits and required notices,
        and which credentials are missing. which_service_for names the services
        that fit each kind of asset, best first, and what no service covers."""
        return app.coverage()

    @server.tool(annotations=READ_ONLY)
    async def search_instrument(
        query: str, type: InstrumentType | None = None, limit: int = 10
    ) -> dict[str, Any]:
        """Find securities by name, ticker, ISIN or WKN. Returns symbol,
        name, ISIN, FIGI, exchange (MIC), currency and type per match."""
        return await guard(
            lambda: app.search_instrument(SearchRequest(query=query, type=type, limit=limit))
        )

    @server.tool(annotations=READ_ONLY)
    async def quote(
        isin: str | None = None, symbol: str | None = None, exchange: str | None = None
    ) -> dict[str, Any]:
        """Current (or latest available) price of a security, with unit,
        time, delay and previous close."""
        return await guard(lambda: app.quote(QuoteRequest(instrument=_ref(isin, symbol, exchange))))

    @server.tool(annotations=READ_ONLY)
    async def history(
        isin: str | None = None,
        symbol: str | None = None,
        exchange: str | None = None,
        start: date | None = None,
        end: date | None = None,
        interval: Interval = "1d",
        limit: int = DEFAULT_BARS,
    ) -> dict[str, Any]:
        """Price history (open, high, low, close, adjusted close, volume) of
        a security, fetched from the service on demand. The result's basis
        says what open, high, low and close are: as_traded (the prices of the
        day, before later splits) or split_adjusted (rescaled for later
        splits, without jumps at a split). Without start: one year of daily
        bars, five years of weekly, 20 of monthly ones, days for intraday. An
        answer has at most limit bars, the latest ones; a warning says when
        bars were left out."""
        return await guard(
            lambda: app.history(
                HistoryRequest(
                    instrument=_ref(isin, symbol, exchange),
                    start=start,
                    end=end,
                    interval=interval,
                ),
                limit,
            )
        )

    @server.tool(annotations=READ_ONLY)
    async def indicators(
        indicator: IndicatorName,
        isin: str | None = None,
        symbol: str | None = None,
        exchange: str | None = None,
        coin: str | None = None,
        vs_currency: str = "EUR",
        params: dict[str, float] | None = None,
        start: date | None = None,
        end: date | None = None,
        interval: Interval = "1d",
    ) -> dict[str, Any]:
        """Technical indicator computed from the fetched history: sma, ema
        (period), rsi (period), macd (fast, slow, signal), bollinger (period,
        stddev), atr (period). For a security give isin or symbol; for a
        crypto asset give coin. basis says which prices it is computed from:
        split_adjusted, adjusted (for splits and distributions) or as_traded,
        where a split in the period distorts the values (with a warning)."""
        instrument = _ref(isin, symbol, exchange) if (isin or symbol) else None
        return await guard(
            lambda: app.indicators(
                IndicatorRequest(
                    instrument=instrument,
                    coin=coin,
                    vs_currency=vs_currency,
                    indicator=indicator,
                    params=params or {},
                    start=start,
                    end=end,
                    interval=interval,
                )
            )
        )

    @server.tool(annotations=READ_ONLY)
    async def fx_convert(
        from_currency: str,
        to_currency: str,
        amount: float = 1.0,
        on_date: date | None = None,
    ) -> dict[str, Any]:
        """Convert an amount between currencies at the reference rate of a
        day (today's latest if no date)."""
        return await guard(
            lambda: app.fx_convert(
                FxRequest(
                    amount=amount,
                    from_currency=from_currency,
                    to_currency=to_currency,
                    on_date=on_date,
                )
            )
        )

    @server.tool(annotations=READ_ONLY)
    async def crypto_quote(coin: str, vs_currency: str = "EUR") -> dict[str, Any]:
        """Current price of a crypto asset (BTC, ETH, …) in a currency."""
        return await guard(
            lambda: app.crypto_quote(
                CryptoQuoteRequest(coin=coin.strip().upper(), vs_currency=vs_currency.upper())
            )
        )

    @server.tool(annotations=READ_ONLY)
    async def crypto_history(
        coin: str,
        vs_currency: str = "EUR",
        start: date | None = None,
        end: date | None = None,
        interval: Interval = "1d",
        limit: int = DEFAULT_BARS,
    ) -> dict[str, Any]:
        """Price history of a crypto asset in a currency: at most limit bars,
        the latest ones; a warning says when bars were left out."""
        return await guard(
            lambda: app.crypto_history(
                CryptoHistoryRequest(
                    coin=coin.strip().upper(),
                    vs_currency=vs_currency.upper(),
                    start=start,
                    end=end,
                    interval=interval,
                ),
                limit,
            )
        )

    @server.tool(annotations=READ_ONLY)
    async def crypto_portfolio(view: str = "balances") -> dict[str, Any]:
        """The owner's own crypto portfolio as CoinTracking computes it:
        "balances" (holdings per coin) or "gains" (realised and unrealised
        gains per coin). Needs CoinTracking's API key in the settings."""
        return await guard(
            lambda: app.crypto_portfolio(CryptoPortfolioRequest.model_validate({"view": view}))
        )


#: Loggers that would write request URLs, and with them keys some services
#: take as a query parameter (EODHD's ``api_token``), into the add-on's log.
QUIET_LOGGERS = ("httpx", "httpcore")


def quiet_request_logs() -> None:
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def exit_cleanly_on_sigterm() -> None:
    """``docker stop`` sends SIGTERM. uvicorn shuts down gracefully on it and
    then raises the signal again against the handler that was set before it
    started; with Python's default that kills the process (exit code 143).
    This handler makes that second delivery a normal exit."""

    def _exit(_sig: int, _frame: object) -> None:
        sys.exit(0)

    signal.signal(signal.SIGTERM, _exit)


def main() -> None:
    quiet_request_logs()
    exit_cleanly_on_sigterm()
    client = make_client()
    app = build(dict(os.environ), client)
    server = create_server(app)
    server.run(
        "streamable-http",
        host="0.0.0.0",  # noqa: S104 - reachable only on the supervisor's add-on network
        port=PORT,
        streamable_http_path=PATH,
    )


if __name__ == "__main__":
    main()
