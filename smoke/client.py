"""MCP client for smoke/smoke-test.sh; runs with the image's own Python.

    python - <mcp url> <check> [<unknown service set in SERVICES>]

basic:      initialize, the market data, portfolio and watchlist tools with their
            read-only and write annotations, coverage without services, and
            one live call (fx_convert through the ECB rates) that proves
            egress and TLS work in the image.
registration: the image contains the FinTS product registration (release builds).
book:       create a portfolio and book a transaction (written to /data).
persisted:  after a restart, the portfolio and its transaction are still there.
"""

import asyncio
import sys

from mcp import Client

READ_TOOLS = {
    "bank_accounts",
    "bank_transactions",
    "bank_depot_transactions",
    "bank_sync_proposals",
    "bank_diagnostics",
    "coverage",
    "search_instrument",
    "quote",
    "history",
    "indicators",
    "fx_convert",
    "crypto_quote",
    "crypto_history",
    "crypto_portfolio",
    "portfolio_list",
    "portfolio_closed",
    "portfolio_holdings_history",
    "portfolio_transactions",
    "watchlist_list",
}
WRITE_TOOLS = {
    "bank_depot_holdings",
    "bank_continue",
    "bank_cancel",
    "portfolio_create",
    "portfolio_edit",
    "portfolio_delete",
    "portfolio_add_transaction",
    "portfolio_add_transactions",
    "portfolio_edit_transaction",
    "portfolio_delete_transaction",
    "portfolio_corporate_action",
    "portfolio_confirm_price",
    "portfolio_edit_instrument",
    "portfolio_merge_instruments",
    "portfolio_link_cointracking",
    "price_supply",
    "watchlist_create",
    "watchlist_delete",
    "watchlist_add",
    "watchlist_edit",
    "watchlist_remove",
}


def fail(message: str) -> None:
    print(f"FAIL: {message}", file=sys.stderr)
    sys.exit(1)


async def basic(target, unknown: str | None = None) -> None:
    async with Client(target) as client:
        tools = (await client.list_tools()).tools
        names = {t.name for t in tools}
        if names != READ_TOOLS | WRITE_TOOLS:
            fail(f"tools are {sorted(names)}")
        for t in tools:
            read_only = bool(t.annotations and t.annotations.read_only_hint)
            if read_only != (t.name in READ_TOOLS):
                fail(f"{t.name} is marked read_only={read_only}")
        print(f"tools/list: {len(READ_TOOLS)} read-only and {len(WRITE_TOOLS)} write tools")

        cov = (await client.call_tool("coverage", {})).structured_content
        services = sorted(
            (s for s in cov["data"]["services"] if s["active"]), key=lambda s: s["order"]
        )
        active = [s["service"] for s in services]
        if active != ["frankfurter", "openfigi", "kraken", "coinmarketcap"]:
            fail(f"default active services are {active}")
        print(f"coverage: active {active}")
        cmc = next(s for s in services if s["service"] == "coinmarketcap")
        if not cmc["ready"]:
            fail(f"coinmarketcap is not ready without a key: {cmc}")
        print("coverage: coinmarketcap ready without a key")
        if unknown:
            notes = [w["message"] for w in cov["warnings"] if w["code"] == "settings"]
            if not any(unknown in n for n in notes):
                fail(f"the unknown service {unknown} is not reported: {cov['warnings']}")
            print(f"coverage: reports the unknown service {unknown}")

        bank = (await client.call_tool("bank_accounts", {"bank_id": "example"})).structured_content
        if "missing" not in (bank.get("error") or "").lower():
            fail("bank read without stored connection/PIN did not stop")
        diag = (await client.call_tool("bank_diagnostics", {})).structured_content
        if diag["data"]["library"] != "hbci4java 4.1.17":
            fail("bank diagnostic library/version")
        print("bank tools: missing settings stop before bank contact; safe diagnostic report")

        fx = (
            await client.call_tool(
                "fx_convert", {"from_currency": "EUR", "to_currency": "USD", "amount": 100}
            )
        ).structured_content
        if fx.get("error") or fx.get("provider") != "frankfurter":
            fail(f"fx_convert: {fx}")
        print(f"fx_convert: 100 EUR = {fx['data']['result']} USD ({fx['data']['rate_date']})")


async def registration(target) -> None:
    async with Client(target) as client:
        diag = (await client.call_tool("bank_diagnostics", {})).structured_content
        if diag["data"]["product_registration_available"] is not True:
            fail("the image contains no FinTS product registration")
        print("bank_diagnostics: product registration available")


async def book(target) -> None:
    async with Client(target) as client:
        made = (
            await client.call_tool("portfolio_create", {"name": "Smoke", "base_currency": "EUR"})
        ).structured_content
        if made.get("error"):
            fail(f"portfolio_create: {made}")
        pid = made["data"]["changes"][0]["after"]["id"]
        booked = (
            await client.call_tool(
                "portfolio_add_transaction",
                {
                    "portfolio_id": pid,
                    "coin": "BTC",
                    "type": "delivery_in",
                    "date": "2026-01-02",
                    "quantity": 0.5,
                    "external_ref": "SMOKE-1",
                },
            )
        ).structured_content
        if booked.get("error") or booked["data"]["changes"][-1]["action"] != "added":
            fail(f"portfolio_add_transaction: {booked}")
        again = (
            await client.call_tool(
                "portfolio_add_transaction",
                {
                    "portfolio_id": pid,
                    "coin": "BTC",
                    "type": "delivery_in",
                    "date": "2026-01-02",
                    "quantity": 0.5,
                    "external_ref": "SMOKE-1",
                },
            )
        ).structured_content
        if again["data"]["changes"]:
            fail(f"a second booking with the same reference booked: {again}")
        print(f"portfolio {pid}: one transaction booked, the repeat refused")


async def persisted(target) -> None:
    async with Client(target) as client:
        txs = (await client.call_tool("portfolio_transactions", {})).structured_content
        refs = [t["external_ref"] for t in (txs.get("data") or {}).get("transactions", [])]
        if refs != ["SMOKE-1"]:
            fail(f"after the restart the transactions are {txs}")
        print("after the restart: the transaction is still there")


if __name__ == "__main__":
    url, check, *rest = sys.argv[1:]
    checks = {"basic": basic, "registration": registration, "book": book, "persisted": persisted}
    asyncio.run(checks[check](url, *rest))
