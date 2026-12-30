"""One security, one entry: a security named once by ISIN and once by WKN or
symbol, details added later, corrections and merging. OpenFIGI answers from
its fixtures; everything else is invented."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_portfolio import ALPHA, BETA, TODAY, Market, book, make, new_portfolio

from palaia_finance.adapters.openfigi import OpenFigi
from palaia_finance.portfolio import service as service_module
from palaia_finance.portfolio.models import EntryInput, InstrumentInput, WatchlistInput
from palaia_finance.portfolio.service import PortfolioService
from palaia_finance.portfolio.watchlists import WatchlistService
from palaia_finance.router import Router
from palaia_finance.settings import load

FIXTURES = Path(__file__).parent / "fixtures" / "openfigi"
SAP = "DE0007164600"


def isin(body: str) -> str:
    """``body`` with its check digit."""
    from palaia_finance.adapters.openfigi import isin_valid

    return next(body + str(d) for d in range(10) if isin_valid(body + str(d)))


class Figi:
    """OpenFIGI behind its real adapter."""

    def __init__(self) -> None:
        self.asked: list[Any] = []
        #: An ISIN or WKN → the fixture that answers for it.
        self.answers = {SAP: "isin_sap.json", "716460": "wkn_sap.json"}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.asked.append(body)
        value = body[0]["idValue"] if isinstance(body, list) else body["query"]
        name = self.answers.get(value)
        if name is None:
            empty = (
                [{"warning": "No identifier found."}] if isinstance(body, list) else {"data": []}
            )
            return httpx.Response(200, json=empty)
        return httpx.Response(200, content=(FIXTURES / name).read_bytes())


def with_figi(tmp_path) -> tuple[PortfolioService, Figi, Market]:
    figi, market = Figi(), Market()
    market.fx[("USD", "EUR")] = 0.5
    adapter = OpenFigi({}, httpx.AsyncClient(transport=httpx.MockTransport(figi)))
    settings = load({"PALAIA_FINANCE_DATA_DIR": str(tmp_path / "db")}, set())
    service = PortfolioService(settings, Router([adapter, market]), today=lambda: TODAY)
    return service, figi, market


async def buy(service, pid, qty=10, kind="buy", day=5, **ident) -> dict[str, Any]:
    return await book(
        service,
        pid,
        instrument=InstrumentInput(**ident),
        type=kind,
        date=date(2026, 1, day),
        quantity=qty,
        price=100.0,
        currency="EUR",
    )


NAMES = {
    "isin": {"isin": SAP},
    "wkn": {"wkn": "716460"},
    "symbol": {"symbol": "SAP", "exchange": "XETR"},
}


@pytest.mark.anyio
@pytest.mark.parametrize("first", NAMES)
@pytest.mark.parametrize("second", NAMES)
async def test_isin_wkn_and_listing_name_one_position(tmp_path, first, second):
    service, _, _ = with_figi(tmp_path)
    pid = await new_portfolio(service)
    assert (await buy(service, pid, **NAMES[first]))["error"] is None
    assert (await buy(service, pid, **NAMES[second]))["error"] is None
    sold = await buy(service, pid, 15, "sell", 6, **NAMES["symbol"])
    assert sold["error"] is None
    (row,) = service.store.instruments()
    if "isin" in (first, second):
        assert row["isin"] == SAP
    listed = await service.portfolio_list(pid)
    (pos,) = listed["data"]["portfolios"][0]["positions"]
    assert pos["quantity"] == 5


@pytest.mark.anyio
async def test_a_wkn_without_isin_in_common_is_matched_by_its_figi(tmp_path):
    """A foreign ISIN holds no WKN: only the resolved listing connects them."""
    service, figi, _ = with_figi(tmp_path)
    foreign = isin("US000000011")
    figi.answers = {foreign: "isin_sap.json", "850000": "wkn_sap.json"}
    pid = await new_portfolio(service)
    await buy(service, pid, isin=foreign)
    out = await buy(service, pid, wkn="850000")
    assert out["error"] is None
    assert any(w["code"] == "matched" for w in out["warnings"])
    (row,) = service.store.instruments()
    assert (row["isin"], row["wkn"]) == (foreign, "850000")


@pytest.mark.anyio
async def test_a_bare_symbol_that_resembles_a_stored_security_is_asked_about(tmp_path):
    service, _, _ = with_figi(tmp_path)
    pid = await new_portfolio(service)
    await buy(service, pid, isin=SAP)
    asked = await buy(service, pid, symbol="SAP")
    assert "instrument_id" in asked["error"] and "separate_instrument" in asked["error"]
    assert any(w["code"] == "possible_same_instrument" for w in asked["warnings"])
    assert len(service.store.all_transactions()) == 1
    assert (await buy(service, pid, symbol="SAP", separate=True))["error"] is None
    assert len(service.store.instruments()) == 2
    # From then on the symbol names its own entry.
    assert (await buy(service, pid, symbol="SAP"))["error"] is None
    assert len(service.store.instruments()) == 2


@pytest.mark.anyio
async def test_two_isins_are_never_one_security(tmp_path):
    """A new ISIN after a corporate action can keep name, symbol and FIGI."""
    service, market = make(tmp_path)
    listing = {"symbol": "EXA", "name": "Example AG", "exchange": "XETR", "figi": "BBG000EXMPA1"}
    market.search = [{**listing, "isin": ALPHA}, {**listing, "isin": BETA}]
    pid = await new_portfolio(service)
    await buy(service, pid, isin=ALPHA)
    assert (await buy(service, pid, isin=BETA))["error"] is None
    assert len(service.store.instruments()) == 2


@pytest.mark.anyio
async def test_the_new_security_of_a_corporate_action_is_not_the_old_one(tmp_path):
    service, market = make(tmp_path)
    listing = {"name": "Example AG", "exchange": "XETR", "figi": "BBG000EXMPA1"}
    market.search = [{**listing, "symbol": "OLD"}, {**listing, "symbol": "NEW"}]
    pid = await new_portfolio(service)
    await buy(service, pid, symbol="OLD", exchange="XETR")
    out = await service.corporate_action(
        pid,
        InstrumentInput(symbol="OLD", exchange="XETR"),
        date(2026, 2, 1),
        1,
        1,
        InstrumentInput(symbol="NEW", exchange="XETR"),
    )
    assert out["error"] is None
    assert out["data"]["changes"][-1]["after"]["type"] == "corporate_action"


# ------------------------------------------------- details added later


@pytest.mark.anyio
async def test_a_later_booking_adds_the_symbol_a_price_service_needs(tmp_path):
    service, _ = make(tmp_path)
    pid = await new_portfolio(service)
    await buy(service, pid, isin=ALPHA)
    out = await buy(service, pid, isin=ALPHA, symbol="EXA", exchange="XETR", type="etf")
    (edited,) = [c for c in out["data"]["changes"] if c["entity"] == "instrument"]
    assert edited["action"] == "edited" and edited["before"]["symbol"] is None
    row = service.store.instrument(1)
    assert (row["symbol"], row["exchange"], row["type"]) == ("EXA", "XETR", "etf")


@pytest.mark.anyio
async def test_a_symbol_without_exchange_is_not_added_to_a_foreign_isin(tmp_path):
    service, _ = make(tmp_path)
    pid = await new_portfolio(service)
    await buy(service, pid, isin=ALPHA)
    out = await buy(service, pid, isin=ALPHA, symbol="EXA")
    assert service.store.instrument(1)["symbol"] is None
    assert any("exchange" in w["message"] for w in out["warnings"] if w["code"] == "assumption")


@pytest.mark.anyio
async def test_more_securities_than_the_lookup_limit_are_completed_later(tmp_path, monkeypatch):
    service, figi, _ = with_figi(tmp_path)
    pid = await new_portfolio(service)
    isins = [isin(f"US{i:09d}") for i in range(1, 31)]
    figi.answers = {i: "isin_sap.json" for i in isins}
    # The same fixture for all: distinct ISINs keep them distinct.
    outs = [await buy(service, pid, isin=i) for i in isins]
    limited = [o for o in outs if any(w["code"] == "lookup_limit" for w in o["warnings"])]
    assert len(limited) == 5
    assert not any(w["code"] == "not_resolved" for o in outs for w in o["warnings"])
    assert sum(r["name"] is None for r in service.store.instruments()) == 5

    # Within the minute nothing is asked again; after it, the list completes them.
    asked = len(figi.asked)
    await service.portfolio_list(pid)
    assert len(figi.asked) == asked
    monkeypatch.setattr(service_module, "RETRY_SOON", 0.0)
    service._retry_at.clear()
    service.router.active[0].mapping_limiter._stamps.clear()
    listed = await service.portfolio_list(pid)
    assert len(figi.asked) == asked + 5
    names = {p["instrument"]["name"] for p in listed["data"]["portfolios"][0]["positions"]}
    assert names == {"SAP SE"}
    assert {r["type"] for r in service.store.instruments()} == {"stock"}


# --------------------------------------------------- correct and merge


@pytest.mark.anyio
async def test_a_correction_drops_what_belonged_to_the_former_listing(tmp_path):
    service, market = make(tmp_path)
    market.search = [
        {"symbol": "EXA", "isin": ALPHA, "name": "Alpha", "exchange": "XETR", "type": "stock"},
        {"symbol": "EXB", "isin": BETA, "name": "Beta", "exchange": "XETR", "type": "stock"},
    ]
    pid = await new_portfolio(service)
    await buy(service, pid, isin=ALPHA)
    market.quotes[ALPHA] = (100.0, "EUR", "EUR", None)
    await service.portfolio_list(pid)
    assert service.store.valuation_price(1)
    out = await service.edit_instrument(1, {"isin": BETA})
    assert out["error"] is None
    after = out["data"]["changes"][0]["after"]
    assert (after["isin"], after["name"]) == (BETA, "Beta")
    assert service.store.valuation_price(1) is None
    assert [s["symbol"] for s in service.store.symbols(1)] == ["EXB"]


@pytest.mark.anyio
async def test_a_correction_checks_the_identifiers(tmp_path):
    service, _ = make(tmp_path)
    pid = await new_portfolio(service)
    await buy(service, pid, isin=ALPHA)
    await buy(service, pid, isin=BETA)
    assert "merge" in (await service.edit_instrument(1, {"isin": BETA}))["error"]
    assert "check digit" in (await service.edit_instrument(1, {"isin": ALPHA[:-1] + "9"}))["error"]
    assert "contains the WKN" in (await service.edit_instrument(1, {"wkn": "999999"}))["error"]
    assert "needs an ISIN" in (await service.edit_instrument(1, {}, ["isin"]))["error"]
    named = await service.edit_instrument(1, {"name": "Alpha", "type": "certificate"})
    assert named["data"]["changes"][0]["after"]["name"] == "Alpha"
    assert (await service.edit_instrument(1, {"name": "Alpha"}))["data"]["changes"] == []


async def _twice(tmp_path) -> tuple[PortfolioService, int]:
    """One security as 0.2.0 stored it: by ISIN, and again by symbol."""
    service, _ = make(tmp_path)
    pid = await new_portfolio(service)
    store = service.store
    store.add_instrument(kind="security", isin=ALPHA, name="Alpha", figi="F1", type="stock")
    store.add_instrument(kind="security", symbol="EXA", exchange="XETR", figi="F1", type="other")
    for inst, day in ((1, 5), (2, 7)):
        assert (await buy(service, pid, instrument_id=inst, day=day))["error"] is None
    return service, pid


@pytest.mark.anyio
async def test_entries_stored_twice_are_named_and_merged(tmp_path):
    service, pid = await _twice(tmp_path)
    listed = await service.portfolio_list(pid)
    (hint,) = [w for w in listed["warnings"] if w["code"] == "possible_same_instrument"]
    assert "portfolio_merge_instruments" in hint["message"]
    # The split was recorded for both entries; it happened once.
    for inst in (1, 2):
        await service.corporate_action(
            pid, InstrumentInput(instrument_id=inst), date(2026, 2, 1), 1, 2
        )
    watch = WatchlistService(service)
    await watch.create(WatchlistInput(name="W"))
    for inst, note in ((1, "one"), (2, "two")):
        await watch.add(
            EntryInput(watchlist_id=1, instrument=InstrumentInput(instrument_id=inst), note=note)
        )
    store = service.store
    store.put_supplied_price(1, 40.0, "EUR", "EUR", "old", "2026-03-01T10:00:00+00:00")
    store.put_supplied_price(2, 50.0, "EUR", "EUR", "new", "2026-12-08T10:00:00+00:00")

    out = await service.merge_instruments(2, 1)
    assert out["error"] is None
    (change,) = out["data"]["changes"]
    assert len(change["removed_double_actions"]) == 1
    (row,) = store.instruments()
    assert (row["isin"], row["symbol"], row["exchange"]) == (ALPHA, "EXA", "XETR")
    assert [e["note"] for e in store.entries_of(1)] == ["one\ntwo"]
    listed = await service.portfolio_list(pid)
    (pos,) = listed["data"]["portfolios"][0]["positions"]
    assert (pos["quantity"], pos["value"]) == (40, 2000.0)
    assert not [w for w in listed["warnings"] if w["code"] == "possible_same_instrument"]


@pytest.mark.anyio
async def test_different_securities_are_not_merged(tmp_path):
    service, _ = make(tmp_path)
    pid = await new_portfolio(service)
    await buy(service, pid, isin=ALPHA)
    await buy(service, pid, isin=BETA)
    assert "different" in (await service.merge_instruments(2, 1))["error"]
    await service.corporate_action(
        pid,
        InstrumentInput(isin=ALPHA),
        date(2026, 2, 1),
        1,
        1,
        InstrumentInput(symbol="EXC", exchange="XETR"),
    )
    assert "corporate action" in (await service.merge_instruments(3, 1))["error"]
    assert len(service.store.instruments()) == 3


# ------------------------------------------------- supplied price and split


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("split", "price", "value"),
    [
        (date(2026, 12, 9), 120.0, 12_000.0),  # after the price: converted
        (date(2026, 12, 1), 1200.0, 120_000.0),  # before the price: as supplied
        (date(2026, 12, 8), None, None),  # the price's own day: unknown, not used
    ],
)
async def test_a_supplied_price_is_converted_for_a_later_split(tmp_path, split, price, value):
    from palaia_finance.portfolio.models import SuppliedPriceInput

    service, _ = make(tmp_path)
    inst = InstrumentInput(isin=ALPHA)
    for name in ("One", "Two"):
        pid = await new_portfolio(service, name)
        await buy(service, pid, isin=ALPHA)
    supplied = await service.supply_price(
        SuppliedPriceInput(
            instrument=inst,
            price=1200.0,
            currency="EUR",
            source="bank",
            time=datetime(2026, 12, 8, 17, 0, tzinfo=UTC),
        )
    )
    assert supplied["error"] is None
    for pid in (1, 2):  # one split, recorded in both portfolios
        await service.corporate_action(pid, inst, split, 1, 10)
    listed = await service.portfolio_list()
    for portfolio in listed["data"]["portfolios"]:
        (pos,) = portfolio["positions"]
        assert pos["quantity"] == 100 and pos["value"] == value
        assert portfolio["totals"]["complete"] is (value is not None)
        if price is None:
            assert "unpriced" in pos["flags"]
        else:
            assert pos["price"]["value"] == price
            assert ("converted_for_split" in pos["price"]) is (price == 120.0)
    if price is None:
        assert any(w["code"] == "price_before_split" for w in listed["warnings"])


# ------------------------------------------------------ confirmed jump


@pytest.mark.anyio
async def test_a_confirmed_jump_of_an_unstorable_price_does_not_cover_the_next(tmp_path):
    service, market = make(tmp_path)
    market.crypto_storable = False
    pid = await new_portfolio(service)
    coin = InstrumentInput(coin="XMP")
    await book(
        service,
        pid,
        instrument=coin,
        type="buy",
        date=date(2026, 1, 5),
        quantity=1,
        price=10.0,
        currency="EUR",
    )

    async def status(price: float) -> str:
        market.crypto["XMP"] = price
        listed = await service.portfolio_list(pid)
        (pos,) = listed["data"]["portfolios"][0]["positions"]
        return pos["plausibility"]["status"]

    assert await status(18.0) == "flagged"
    await service.confirm_price(coin, "a real rise", pid)
    assert await status(18.0) == "confirmed"
    assert await status(20.0) == "confirmed"
    assert await status(1800.0) == "flagged"
    await service.confirm_price(coin, "that too", pid)
    assert await status(1800.0) == "confirmed"
    # A confirmation of an earlier version does not say what it covered.
    service.store.conn.execute("UPDATE price_confirmations SET confirmed_factor = NULL")
    assert await status(1800.0) == "flagged"


# ------------------------------------------------- order and answer size


@pytest.mark.anyio
async def test_a_statement_with_the_newest_booking_first_is_booked_by_date(tmp_path):
    from palaia_finance.portfolio.models import TransactionInput

    service, _ = make(tmp_path)
    pid = await new_portfolio(service)

    def item(kind: str, day: int, qty: float) -> TransactionInput:
        return TransactionInput(
            portfolio_id=pid,
            instrument=InstrumentInput(isin=ALPHA),
            type=kind,
            date=date(2026, 2, day),
            quantity=qty,
            price=10.0,
            currency="EUR",
        )

    out = await service.add_transactions(
        pid, [item("sell", 9, 2), "bad", item("buy", 9, 1), item("sell", 5, 5), item("buy", 3, 6)]
    )
    results = out["data"]["results"]
    assert [r["index"] for r in results] == [0, 1, 2, 3, 4]
    assert [r["status"] for r in results] == ["booked", "failed", "booked", "booked", "booked"]
    listed = await service.portfolio_list(pid)
    assert listed["data"]["portfolios"][0]["positions"] == []


@pytest.mark.anyio
async def test_the_list_names_single_purchases_only_on_request(tmp_path):
    service, _ = make(tmp_path)
    pid = await new_portfolio(service)
    for day in (5, 6, 7):
        await buy(service, pid, 1, day=day, isin=ALPHA)
    (short,) = (await service.portfolio_list(pid))["data"]["portfolios"][0]["positions"]
    assert "open_lots" not in short
    assert (short["open_lot_count"], short["cost"]) == (3, 300.0)
    assert short["first_opened"] == "2026-01-05"
    full = await service.portfolio_list(pid, with_lots=True)
    (pos,) = full["data"]["portfolios"][0]["positions"]
    assert [lot["quantity"] for lot in pos["open_lots"]] == [1, 1, 1]
