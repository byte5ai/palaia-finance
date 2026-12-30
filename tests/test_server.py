"""The MCP surface: tool list and argument handling, in-process."""

from __future__ import annotations

import httpx
import pytest
from mcp import Client

from palaia_finance.app import build
from palaia_finance.bank import tools as bank_tools
from palaia_finance.portfolio import watchlist_tools
from palaia_finance.portfolio.tools import READ_TOOLS, WRITE_TOOLS
from palaia_finance.server import create_server

MARKET_TOOLS = {
    "coverage",
    "search_instrument",
    "quote",
    "history",
    "indicators",
    "fx_convert",
    "crypto_quote",
    "crypto_history",
    "crypto_portfolio",
}
PORTFOLIO_READ = set(READ_TOOLS)
PORTFOLIO_WRITE = set(WRITE_TOOLS)
WATCHLIST_READ = set(watchlist_tools.READ_TOOLS)
WATCHLIST_WRITE = set(watchlist_tools.WRITE_TOOLS)
WATCHLIST = WATCHLIST_READ | WATCHLIST_WRITE
BANK_READ = set(bank_tools.READ_TOOLS)
BANK_WRITE = set(bank_tools.WRITE_TOOLS)
BANK = BANK_READ | BANK_WRITE


def _server(env=None):
    return create_server(build(env or {"SERVICES": "none"}, httpx.AsyncClient(), {}))


@pytest.mark.anyio
async def test_lists_market_data_portfolio_and_watchlist_tools_with_their_annotations():
    async with Client(_server()) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == MARKET_TOOLS | PORTFOLIO_READ | PORTFOLIO_WRITE | WATCHLIST | BANK
    assert WATCHLIST == {
        "watchlist_list",
        "watchlist_create",
        "watchlist_delete",
        "watchlist_add",
        "watchlist_edit",
        "watchlist_remove",
    }
    for name in MARKET_TOOLS | PORTFOLIO_READ | WATCHLIST_READ | BANK_READ:
        assert tools[name].annotations.read_only_hint, name
    for name in PORTFOLIO_WRITE | WATCHLIST_WRITE | BANK_WRITE:
        assert not tools[name].annotations.read_only_hint, name
    destructive = {n for n, t in tools.items() if t.annotations.destructive_hint}
    assert destructive == {
        "portfolio_delete",
        "portfolio_delete_transaction",
        "portfolio_merge_instruments",
        "watchlist_delete",
        "watchlist_remove",
    }


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({"PORTFOLIO_TOOLS": "False"}, MARKET_TOOLS | WATCHLIST),
        ({"WATCHLIST_TOOLS": "off"}, MARKET_TOOLS | PORTFOLIO_READ | PORTFOLIO_WRITE),
        ({"MARKET_DATA_TOOLS": "false"}, PORTFOLIO_READ | PORTFOLIO_WRITE | WATCHLIST),
        ({"PORTFOLIO_TOOLS": "False", "WATCHLIST_TOOLS": "False"}, MARKET_TOOLS),
    ],
)
async def test_tool_groups_are_switched_off_in_the_settings(settings, expected):
    async with Client(_server({"SERVICES": "none", **settings})) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert names == expected | BANK


@pytest.mark.anyio
async def test_portfolio_tools_write_to_the_data_dir_and_report_changes(tmp_path):
    env = {"SERVICES": "none", "PALAIA_FINANCE_DATA_DIR": str(tmp_path / "d")}
    async with Client(_server(env)) as client:
        made = (await client.call_tool("portfolio_create", {"name": "Depot"})).structured_content
        pid = made["data"]["changes"][0]["after"]["id"]
        batch = (
            await client.call_tool(
                "portfolio_add_transactions",
                {
                    "portfolio_id": pid,
                    "transactions": [
                        {"coin": "xmp", "type": "delivery_in", "date": "2026-01-02", "quantity": 1},
                        {"coin": "XMP", "type": "sell", "date": "2026-01-03", "quantity": 1},
                        {"type": "buy", "date": "2026-01-03", "quantity": 1},
                    ],
                },
            )
        ).structured_content
    assert [r["status"] for r in batch["data"]["results"]] == ["booked", "failed", "failed"]
    assert "needs a price" in batch["data"]["results"][1]["error"]
    assert "Name the instrument" in batch["data"]["results"][2]["error"]
    assert (tmp_path / "d" / "portfolio.sqlite3").exists()


@pytest.mark.anyio
async def test_invalid_arguments_come_back_in_the_envelope():
    async with Client(_server()) as client:
        res = await client.call_tool("quote", {})
        out = res.structured_content
        assert out["data"] is None
        assert out["error"].startswith("Invalid arguments: Name the security")
        res = await client.call_tool("quote", {"isin": "NOT-AN-ISIN"})
        assert "isin" in res.structured_content["error"]


@pytest.mark.anyio
async def test_coverage_answers_without_services():
    async with Client(_server()) as client:
        res = await client.call_tool("coverage", {})
    out = res.structured_content
    assert out["provider"] == "palaia-finance"
    assert out["data"]["services"] == []
    assert out["warnings"][0]["code"] == "settings"


def test_request_urls_with_keys_never_reach_the_log(caplog):
    import logging

    from palaia_finance.server import quiet_request_logs

    quiet_request_logs()
    with caplog.at_level(logging.INFO):
        logging.getLogger("httpx").info("HTTP Request: GET https://eodhd.com/api/x?api_token=k")
    assert "api_token" not in caplog.text


def test_sigterm_ends_the_process_with_exit_code_0():
    import signal

    import pytest

    from palaia_finance.server import exit_cleanly_on_sigterm

    before = signal.getsignal(signal.SIGTERM)
    try:
        exit_cleanly_on_sigterm()
        with pytest.raises(SystemExit) as stop:
            signal.raise_signal(signal.SIGTERM)
        assert stop.value.code == 0
    finally:
        signal.signal(signal.SIGTERM, before)
