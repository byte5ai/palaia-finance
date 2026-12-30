"""The portfolio (plan 6.1–6.4, section 7): bookings, FIFO, corporate
actions, provisional replacement, external references, supplied prices,
plausibility and totals, against a made-up market behind the real router.

All instruments, prices and rates here are invented.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime
from typing import Any, ClassVar

import httpx
import pytest

from palaia_finance.adapters.base import Adapter, Coverage, NotCovered, Result
from palaia_finance.models import (
    CryptoHolding,
    CryptoPortfolio,
    CryptoQuote,
    FxConversion,
    Instrument,
    Price,
    Quote,
    SearchResult,
)
from palaia_finance.portfolio import fifo
from palaia_finance.portfolio.models import InstrumentInput, SuppliedPriceInput, TransactionInput
from palaia_finance.portfolio.service import PortfolioService
from palaia_finance.portfolio.store import DB_NAME, MIGRATIONS, Store
from palaia_finance.router import Router
from palaia_finance.settings import load

# Made-up ISINs with valid check digits.
ALPHA = "DE000EXMPA02"
BETA = "DE000EXMPB01"
GAMMA = "DE000EXMPC00"
WARRANT = "DE000EXMPW06"
LONDON = "GB00EXMPLD09"

TODAY = date(2026, 12, 9)  # a Wednesday


class Market(Adapter):
    """A made-up service for every tool the portfolio uses."""

    name: ClassVar[str] = "fakemarket"
    title: ClassVar[str] = "Fake market"
    notices: ClassVar[tuple[str, ...]] = ("Made-up test prices.",)
    coverage: ClassVar[Coverage] = Coverage(
        tools=(
            "search_instrument",
            "quote",
            "fx_convert",
            "crypto_quote",
            "crypto_portfolio",
            "history",
            "crypto_history",
        ),
        markets="test",
        instrument_types=("stock",),
        limits="none",
    )
    terms_doc: ClassVar[str] = "docs/providers/fakemarket.md"

    def __init__(self) -> None:
        super().__init__({}, httpx.AsyncClient())
        #: ISIN → (price, currency, unit, previous close)
        self.quotes: dict[str, tuple[float, str, str, float | None]] = {}
        self.crypto: dict[str, float] = {}
        self.crypto_storable = True
        self.fx: dict[tuple[str, str], float] = {}
        #: Rates for one day, ahead of ``fx``: (from, to, day) → rate.
        self.fx_on: dict[tuple[str, str, date], float] = {}
        self.search: list[dict[str, Any]] = []
        self.holdings: list[dict[str, Any]] | None = None
        self.closes: dict[str, list[tuple[str, float]]] = {}
        #: The basis the history delivers; None: the one asked for.
        self.history_basis: str | None = None
        self.history_asked: list[str | None] = []
        self.calls: list[str] = []

    async def run(self, tool: str, request: Any) -> Result:
        self.calls.append(tool)
        if tool == "quote":
            isin = request.instrument.isin
            if isin not in self.quotes:
                raise NotCovered(f"Fake market: no listing of {isin}.")
            value, cur, unit, prev = self.quotes[isin]
            return Result(
                data=Quote(
                    instrument=Instrument(symbol=isin, isin=isin),
                    price=Price(value=value, currency=cur, unit=unit),
                    time=datetime(2026, 12, 9, 16, 0, tzinfo=UTC),
                    previous_close=prev,
                )
            )
        if tool == "crypto_quote":
            if request.coin not in self.crypto:
                raise NotCovered(f"Fake market: no coin {request.coin}.")
            return Result(
                data=CryptoQuote(
                    coin=request.coin,
                    vs_currency=request.vs_currency,
                    price=self.crypto[request.coin],
                ),
                extras={"storage_allowed": self.crypto_storable},
            )
        if tool == "fx_convert":
            dated = (request.from_currency, request.to_currency, request.on_date)
            if request.from_currency == request.to_currency:
                rate = 1.0
            elif dated in self.fx_on:
                rate = self.fx_on[dated]
            elif (request.from_currency, request.to_currency) in self.fx:
                rate = self.fx[(request.from_currency, request.to_currency)]
            else:
                raise NotCovered("Fake market: no such rate.")
            return Result(
                data=FxConversion(
                    amount=request.amount,
                    from_currency=request.from_currency,
                    to_currency=request.to_currency,
                    rate=rate,
                    result=request.amount * rate,
                    rate_date=request.on_date or TODAY,
                )
            )
        if tool == "search_instrument":
            return Result(data=SearchResult(instruments=[Instrument(**m) for m in self.search]))
        if tool == "crypto_portfolio":
            if self.holdings is None:
                raise NotCovered("Fake market: no account.")
            return Result(
                data=CryptoPortfolio(
                    view="balances",
                    holdings=[CryptoHolding(**h) for h in self.holdings],
                    value_currency="EUR",
                )
            )
        if tool == "history":
            from palaia_finance.models import Bar, History

            isin = request.instrument.isin
            self.history_asked.append(request.basis)
            bars = [Bar(time=f"{d}T00:00:00Z", close=c) for d, c in self.closes.get(isin, [])]
            return Result(
                data=History(
                    instrument=Instrument(symbol=isin, isin=isin),
                    interval="1d",
                    currency="EUR",
                    unit="EUR",
                    basis=self.history_basis or request.basis or "as_traded",
                    bars=bars,
                )
            )
        raise NotCovered(f"Fake market: {tool} not served.")


def make(tmp_path, env: dict[str, str] | None = None) -> tuple[PortfolioService, Market]:
    market = Market()
    settings = load({"PALAIA_FINANCE_DATA_DIR": str(tmp_path / "db"), **(env or {})}, set())
    service = PortfolioService(settings, Router([market]), today=lambda: TODAY)
    return service, market


async def new_portfolio(service: PortfolioService, name: str = "Depot", base: str = "EUR") -> int:
    from palaia_finance.portfolio.models import PortfolioInput

    out = await service.create_portfolio(PortfolioInput(name=name, base_currency=base))
    assert out["error"] is None, out
    return out["data"]["changes"][0]["after"]["id"]


async def book(service: PortfolioService, pid: int, **kw: Any) -> dict[str, Any]:
    inst = kw.pop("instrument", None) or InstrumentInput(isin=kw.pop("isin", ALPHA))
    return await service.add_transaction(TransactionInput(portfolio_id=pid, instrument=inst, **kw))


def tx_count(service: PortfolioService) -> int:
    return len(service.store.all_transactions())


def position(out: dict[str, Any], label_part: str, portfolio: int = 0) -> dict[str, Any]:
    positions = out["data"]["portfolios"][portfolio]["positions"]
    return next(p for p in positions if label_part in p["instrument"]["label"])


# ------------------------------------------------------------------ FIFO


def _row(i: int, kind: str, day: str, qty: float | None = None, price: float | None = None, **kw):
    return {
        "id": i,
        "instrument_id": kw.pop("inst", 1),
        "type": kind,
        "date": day,
        "quantity": qty,
        "price": price,
        "currency": kw.pop("currency", "EUR" if price is not None else None),
        "unit": kw.pop("unit", None),
        "fees": kw.pop("fees", 0.0),
        "taxes": kw.pop("taxes", 0.0),
        "provisional": 0,
        **kw,
    }


def test_a_sell_closes_the_oldest_lots_first_with_fees_shared_by_quantity():
    book = fifo.replay(
        [
            _row(1, "buy", "2026-01-10", 10, 100.0, fees=10.0),  # cost 1010
            _row(2, "buy", "2026-02-10", 10, 200.0),  # cost 2000
            _row(3, "sell", "2026-03-10", 15, 300.0, fees=30.0, taxes=15.0),
        ]
    )
    first, second = book.closed_lots
    assert (first.lot_id, first.quantity, first.cost) == (1, 10, 1010.0)
    assert first.proceeds == pytest.approx(3000.0)
    assert first.fees == pytest.approx(20.0)  # 10 of 15 units
    assert first.result == pytest.approx(3000.0 - 20.0 - 1010.0)
    assert first.holding_days == 59
    assert (second.lot_id, second.quantity) == (2, 5)
    assert second.cost == pytest.approx(1000.0)
    assert second.taxes == pytest.approx(5.0)
    (rest,) = book.open_lots
    assert (rest.id, rest.quantity, rest.cost) == (2, 5, pytest.approx(1000.0))


def test_a_sell_beyond_the_holdings_is_refused():
    with pytest.raises(fifo.FifoError, match="only 10 are held"):
        fifo.replay([_row(1, "buy", "2026-01-10", 10, 1.0), _row(2, "sell", "2026-01-11", 11, 1.0)])


def test_unknown_cost_and_delivery_out():
    book = fifo.replay(
        [
            _row(1, "delivery_in", "2020-01-01", 5),
            _row(2, "delivery_out", "2026-01-01", 2),
        ]
    )
    (closed,) = book.closed_lots
    assert closed.cost is None and closed.proceeds is None and closed.result is None
    assert book.open_lots[0].cost is None and book.open_lots[0].quantity == 3


def test_split_and_change_of_instrument_keep_the_total_cost():
    book = fifo.replay(
        [
            _row(1, "buy", "2026-01-10", 100, 2.0),
            _row(2, "split", "2026-02-01", ratio_from=1, ratio_to=4),
            _row(
                3, "corporate_action", "2026-03-01", ratio_from=10, ratio_to=1, new_instrument_id=2
            ),
        ]
    )
    (lot,) = book.open_lots
    assert lot.instrument_id == 2
    assert lot.quantity == pytest.approx(40.0)  # 100 × 4 / 10
    assert lot.cost == pytest.approx(200.0)
    assert lot.history == [1]
    assert lot.opened == date(2026, 1, 10)
    assert book.holdings_on(date(2026, 2, 15)) == {1: pytest.approx(400.0)}
    assert book.holdings_on(date(2026, 3, 1)) == {2: pytest.approx(40.0)}


def test_holding_states_keep_the_cost_per_lot_in_its_booking_currency():
    book = fifo.replay(
        [
            _row(1, "buy", "2026-01-10", 1, 100.0),
            _row(2, "buy", "2026-02-10", 1, 100.0, currency="USD"),
        ]
    )
    last = book.states[-1]
    assert last.lots == [
        fifo.LotCost(date(2026, 1, 10), 100.0, "EUR"),
        fifo.LotCost(date(2026, 2, 10), 100.0, "USD"),
    ]
    out = last.as_dict()
    assert out["cost_booked_in"] == {"EUR": 100.0, "USD": 100.0}
    # No summed cost across currencies; converting is the caller's step.
    assert "cost" not in out


def test_prices_in_pence_cost_pounds():
    book = fifo.replay([_row(1, "buy", "2026-01-10", 10, 250.0, currency="GBP", unit="GBX")])
    assert book.open_lots[0].cost == pytest.approx(25.0)


# ------------------------------------------------------------- storage


def test_the_schema_is_migrated_and_data_survives_a_reopen(tmp_path):
    store = Store.open(tmp_path)
    assert store.version == len(MIGRATIONS)
    store.add_portfolio("Depot", None, "EUR")
    store.close()
    again = Store.open(tmp_path)
    assert [p["name"] for p in again.portfolios()] == ["Depot"]
    assert (tmp_path / DB_NAME).exists()


def test_the_store_refuses_a_price_that_may_not_be_stored(tmp_path):
    from palaia_finance.portfolio.store import NotStorable

    store = Store.open(tmp_path)
    inst = store.add_instrument(kind="crypto", coin="XMP", type="crypto")
    with pytest.raises(NotStorable):
        store.save_valuation_price(inst["id"], 1.5, "EUR", "EUR", "x", None, storable=False)
    assert store.valuation_price(inst["id"]) is None


def test_a_newer_schema_is_refused(tmp_path):
    Store.open(tmp_path).close()
    conn = sqlite3.connect(tmp_path / DB_NAME)
    conn.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")
    conn.close()
    with pytest.raises(Exception, match="newer than this add-on knows"):
        Store.open(tmp_path)


# ------------------------------------------------------------- bookings


@pytest.mark.anyio
async def test_a_new_instrument_is_resolved_once_and_stored(tmp_path):
    service, market = make(tmp_path)
    market.search = [
        {
            "symbol": "EXA",
            "isin": ALPHA,
            "name": "Example Alpha AG",
            "exchange": "XFRA",
            "type": "stock",
        },
        {
            "symbol": "EXA",
            "isin": ALPHA,
            "name": "Example Alpha AG",
            "exchange": "XETR",
            "type": "stock",
            "currency": "EUR",
            "figi": "BBG000EXMPA1",
        },
    ]
    pid = await new_portfolio(service)
    out = await book(
        service,
        pid,
        instrument=InstrumentInput(isin=ALPHA, exchange="XETR"),
        type="buy",
        date=date(2026, 1, 5),
        quantity=10,
        price=100.0,
        currency="EUR",
    )
    added = [c for c in out["data"]["changes"] if c["entity"] == "instrument"]
    assert added[0]["after"]["name"] == "Example Alpha AG"
    assert added[0]["after"]["exchange"] == "XETR"
    assert added[0]["after"]["resolved_by"] == "fakemarket"
    await book(
        service, pid, type="buy", date=date(2026, 1, 6), quantity=1, price=1.0, currency="EUR"
    )
    assert market.calls.count("search_instrument") == 1
    assert len(service.store.instruments()) == 1


@pytest.mark.anyio
async def test_a_second_booking_with_the_same_reference_books_nothing(tmp_path):
    service, _ = make(tmp_path)
    pid = await new_portfolio(service)
    first = await book(
        service,
        pid,
        type="buy",
        date=date(2026, 1, 5),
        quantity=10,
        price=100.0,
        currency="EUR",
        external_ref="CONF-1",
    )
    again = await book(
        service,
        pid,
        type="buy",
        date=date(2026, 1, 5),
        quantity=10,
        price=100.0,
        currency="EUR",
        external_ref="CONF-1",
    )
    assert again["data"]["changes"] == []
    assert again["data"]["existing"]["id"] == first["data"]["changes"][-1]["id"]
    assert any(w["code"] == "duplicate" for w in again["warnings"])
    assert tx_count(service) == 1
    # The same reference in another portfolio is a different booking.
    other = await new_portfolio(service, "Other")
    await book(
        service,
        other,
        type="buy",
        date=date(2026, 1, 5),
        quantity=1,
        price=1.0,
        currency="EUR",
        external_ref="CONF-1",
    )
    assert tx_count(service) == 2


def _items() -> list[TransactionInput | str]:
    def item(ref: str, kind: str, qty: float) -> TransactionInput:
        return TransactionInput(
            portfolio_id=1,
            instrument=InstrumentInput(isin=ALPHA),
            type=kind,
            date=date(2026, 2, 1),
            quantity=qty,
            price=10.0,
            currency="EUR",
            external_ref=ref,
        )

    return [
        item("A-1", "buy", 10),
        item("A-2", "sell", 50),
        "quantity: bad",
        item("A-3", "sell", 4),
    ]


@pytest.mark.anyio
async def test_a_second_batch_run_books_nothing_twice_and_failures_stand_alone(tmp_path):
    service, _ = make(tmp_path)
    pid = await new_portfolio(service)
    assert pid == 1
    out = await service.add_transactions(pid, _items())
    statuses = [r["status"] for r in out["data"]["results"]]
    assert statuses == ["booked", "failed", "failed", "booked"]
    # As it stands after the whole batch, which sold four.
    assert "only 6 are held" in out["data"]["results"][1]["error"]
    assert out["data"]["results"][2]["error"] == "quantity: bad"
    assert tx_count(service) == 2
    again = await service.add_transactions(pid, _items())
    statuses = [r["status"] for r in again["data"]["results"]]
    assert statuses == ["duplicate", "failed", "failed", "duplicate"]
    assert again["data"]["results"][0]["existing"]["external_ref"] == "A-1"
    assert tx_count(service) == 2


@pytest.mark.anyio
async def test_provisional_is_replaced_by_the_one_matching_booking(tmp_path):
    service, _ = make(tmp_path)
    pid = await new_portfolio(service)
    prov = await book(
        service,
        pid,
        type="buy",
        date=date(2026, 3, 1),
        quantity=10,
        price=50.0,
        currency="EUR",
        provisional=True,
        note="from a conversation",
    )
    prov_id = prov["data"]["changes"][-1]["id"]
    out = await book(
        service,
        pid,
        type="buy",
        date=date(2026, 3, 11),
        quantity=10,
        price=50.5,
        currency="EUR",
        fees=4.9,
        external_ref="CONF-7",
    )
    (change,) = [c for c in out["data"]["changes"] if c["entity"] == "transaction"]
    assert change["action"] == "replaced" and change["how"] == "automatic"
    assert change["id"] == prov_id
    assert change["before"]["provisional"] is True and change["after"]["provisional"] is False
    assert change["after"]["price"] == 50.5
    assert tx_count(service) == 1


@pytest.mark.anyio
async def test_no_replacement_outside_the_window_or_with_a_different_quantity(tmp_path):
    service, _ = make(tmp_path)
    pid = await new_portfolio(service)
    await book(
        service,
        pid,
        type="buy",
        date=date(2026, 3, 1),
        quantity=10,
        price=50.0,
        currency="EUR",
        provisional=True,
    )
    out = await book(
        service,
        pid,
        type="buy",
        date=date(2026, 3, 12),
        quantity=10,
        price=50.0,
        currency="EUR",
        external_ref="LATE",
    )
    assert [c["action"] for c in out["data"]["changes"]] == ["added"]
    assert [t["provisional"] for t in out["data"]["open_provisional"]] == [True]
    out = await book(
        service,
        pid,
        type="buy",
        date=date(2026, 3, 2),
        quantity=9,
        price=50.0,
        currency="EUR",
        external_ref="OTHER-QTY",
    )
    assert [c["action"] for c in out["data"]["changes"]] == ["added"]
    assert tx_count(service) == 3


@pytest.mark.anyio
async def test_the_window_is_a_setting(tmp_path):
    service, _ = make(tmp_path, {"PROVISIONAL_MATCH_DAYS": "15"})
    pid = await new_portfolio(service)
    await book(
        service,
        pid,
        type="buy",
        date=date(2026, 3, 1),
        quantity=10,
        price=50.0,
        currency="EUR",
        provisional=True,
    )
    out = await book(
        service,
        pid,
        type="buy",
        date=date(2026, 3, 12),
        quantity=10,
        price=50.0,
        currency="EUR",
        external_ref="LATE",
    )
    assert out["data"]["changes"][0]["action"] == "replaced"


@pytest.mark.anyio
async def test_two_candidates_replace_nothing_and_are_listed(tmp_path):
    service, _ = make(tmp_path)
    pid = await new_portfolio(service)
    ids = []
    for day in (1, 3):
        out = await book(
            service,
            pid,
            type="buy",
            date=date(2026, 3, day),
            quantity=10,
            price=50.0,
            currency="EUR",
            provisional=True,
        )
        ids.append(out["data"]["changes"][-1]["id"])
    out = await book(
        service,
        pid,
        type="buy",
        date=date(2026, 3, 2),
        quantity=10,
        price=50.0,
        currency="EUR",
        external_ref="CONF-9",
    )
    assert out["data"]["changes"][-1]["action"] == "added"
    assert [t["id"] for t in out["data"]["open_provisional"]] == ids
    assert any(w["code"] == "provisional_ambiguous" for w in out["warnings"])
    # Named explicitly, one of them is replaced.
    out = await book(
        service,
        pid,
        type="buy",
        date=date(2026, 3, 2),
        quantity=10,
        price=50.0,
        currency="EUR",
        external_ref="CONF-10",
        replaces=ids[1],
    )
    change = out["data"]["changes"][-1]
    assert (change["action"], change["how"], change["id"]) == ("replaced", "explicit", ids[1])


@pytest.mark.anyio
async def test_only_a_provisional_transaction_can_be_replaced(tmp_path):
    service, _ = make(tmp_path)
    pid = await new_portfolio(service)
    done = await book(
        service, pid, type="buy", date=date(2026, 3, 1), quantity=10, price=5.0, currency="EUR"
    )
    out = await book(
        service,
        pid,
        type="buy",
        date=date(2026, 3, 1),
        quantity=10,
        price=5.0,
        currency="EUR",
        replaces=done["data"]["changes"][-1]["id"],
    )
    assert "not provisional" in out["error"]
    assert tx_count(service) == 1


@pytest.mark.anyio
async def test_edit_and_delete_report_before_and_after_and_keep_fifo_valid(tmp_path):
    service, _ = make(tmp_path)
    pid = await new_portfolio(service)
    out = await book(service, pid, type="delivery_in", date=date(2019, 5, 1), quantity=10)
    tx = out["data"]["changes"][-1]["id"]
    assert out["data"]["changes"][-1]["after"]["cost"] == "unknown"
    sell = await book(
        service, pid, type="sell", date=date(2026, 1, 1), quantity=10, price=9.0, currency="EUR"
    )
    edited = await service.edit_transaction(tx, {"price": 4.0, "currency": "EUR"})
    change = edited["data"]["changes"][0]
    assert change["before"]["price"] is None and change["after"]["price"] == 4.0
    refused = await service.edit_transaction(tx, {"quantity": 5})
    assert "only 5 are held" in refused["error"]
    refused = await service.delete_transaction(tx)
    assert refused["error"] and tx_count(service) == 2
    gone = await service.delete_transaction(sell["data"]["changes"][-1]["id"])
    assert gone["data"]["changes"][0]["action"] == "deleted"
    assert tx_count(service) == 1


# ------------------------------------------------------ corporate actions


@pytest.mark.anyio
async def test_a_change_of_instrument_moves_lots_and_links_the_history(tmp_path):
    service, market = make(tmp_path)
    pid = await new_portfolio(service)
    await book(
        service,
        pid,
        type="buy",
        date=date(2026, 1, 5),
        quantity=100,
        price=3.0,
        currency="EUR",
        fees=5.0,
    )
    out = await service.corporate_action(
        pid,
        InstrumentInput(isin=ALPHA),
        date(2026, 6, 1),
        10,
        1,
        InstrumentInput(isin=BETA),
        note="reverse split with new ISIN",
    )
    (lot,) = out["data"]["open_lots_after"]
    assert lot["quantity"] == pytest.approx(10)
    assert lot["cost"] == pytest.approx(305.0)
    beta = service.store.find_instrument(isin=BETA)
    alpha = service.store.find_instrument(isin=ALPHA)
    assert lot["instrument_id"] == beta["id"]
    txs = await service.transactions(instrument=InstrumentInput(isin=BETA))
    assert [t["type"] for t in txs["data"]["transactions"]] == ["buy", "corporate_action"]
    hist = await service.holdings_history(pid, InstrumentInput(isin=BETA))
    states = [(s["instrument_id"], s["quantity"]) for s in hist["data"]["states"]]
    assert states == [(alpha["id"], 100), (alpha["id"], 0), (beta["id"], pytest.approx(10))]
    market.quotes[BETA] = (40.0, "EUR", "EUR", None)
    listed = await service.portfolio_list(pid)
    pos = listed["data"]["portfolios"][0]["positions"]
    assert [p["instrument"]["isin"] for p in pos] == [BETA]
    assert pos[0]["cost"] == pytest.approx(305.0) and pos[0]["value"] == pytest.approx(400.0)


# ------------------------------------------------------------ valuation


@pytest.mark.anyio
async def test_values_in_the_base_currency_with_cost_at_the_booking_rate(tmp_path):
    service, market = make(tmp_path)
    market.fx[("GBP", "EUR")] = 1.2
    market.quotes[LONDON] = (300.0, "GBP", "GBX", 290.0)
    pid = await new_portfolio(service)
    await book(
        service,
        pid,
        instrument=InstrumentInput(isin=LONDON),
        type="buy",
        date=date(2026, 1, 5),
        quantity=100,
        price=250.0,
        currency="GBX",
    )
    out = await service.portfolio_list(pid)
    pos = position(out, LONDON)
    assert pos["price"]["unit"] == "GBX"
    assert pos["exchange_rate"]["rate"] == 1.2
    assert pos["cost"] == pytest.approx(300.0)  # 250 GBp × 100 = 250 GBP × 1.2
    assert pos["value"] == pytest.approx(360.0)
    assert pos["gain"] == pytest.approx(60.0)
    assert pos["share_pct"] == 100.0
    assert out["metadata"]["notices"] == ["Made-up test prices."]


@pytest.mark.anyio
async def test_totals_name_every_position_they_cannot_fully_count(tmp_path):
    service, market = make(tmp_path)
    pid = await new_portfolio(service)
    market.quotes[ALPHA] = (110.0, "EUR", "EUR", 100.0)  # fine
    market.quotes[BETA] = (500.0, "EUR", "EUR", 100.0)  # +400 %: flagged
    market.quotes[GAMMA] = (20.0, "EUR", "EUR", 20.0)  # delivered, cost unknown
    for isin in (ALPHA, BETA):
        await book(
            service,
            pid,
            instrument=InstrumentInput(isin=isin),
            type="buy",
            date=date(2026, 1, 5),
            quantity=1,
            price=100.0,
            currency="EUR",
        )
    await book(
        service,
        pid,
        instrument=InstrumentInput(isin=GAMMA),
        type="delivery_in",
        date=date(2026, 1, 5),
        quantity=1,
    )
    await book(
        service,
        pid,
        instrument=InstrumentInput(isin=WARRANT, type="warrant"),
        type="buy",
        date=date(2026, 1, 5),
        quantity=1,
        price=1.0,
        currency="EUR",
    )
    await book(
        service,
        pid,
        instrument=InstrumentInput(coin="XMP"),
        type="buy",
        date=date(2026, 1, 5),
        quantity=1,
        price=1.0,
        currency="EUR",
    )  # no price
    await service.supply_price(
        SuppliedPriceInput(
            instrument=InstrumentInput(isin=WARRANT),
            price=1.2,
            currency="EUR",
            source="bank",
            time=datetime(2026, 12, 3, 17, tzinfo=UTC),
        )
    )  # 4 trading days: stale
    out = await service.portfolio_list(pid)
    totals = out["data"]["portfolios"][0]["totals"]
    labels = {
        p["instrument"]["isin"] or p["instrument"]["coin"]: p["instrument"]["label"]
        for p in out["data"]["portfolios"][0]["positions"]
    }
    assert totals["complete"] is False
    assert {(i["position"], i["reason"]) for i in totals["incomplete"]} == {
        (labels[BETA], "implausible"),
        (labels[GAMMA], "unknown_cost"),
        (labels[WARRANT], "stale"),
        (labels["XMP"], "unpriced"),
    }
    # Counted: alpha 110, gamma 20, warrant 1.2; beta and the coin are out.
    assert totals["value"] == pytest.approx(131.2)
    assert totals["cost"] == pytest.approx(101.0)  # alpha and warrant
    assert totals["gain"] == pytest.approx(10.2)
    assert position(out, BETA)["share_pct"] is None
    assert "implausible" in position(out, BETA)["flags"]


@pytest.mark.anyio
async def test_a_complete_portfolio_is_marked_complete(tmp_path):
    service, market = make(tmp_path)
    pid = await new_portfolio(service)
    market.quotes[ALPHA] = (110.0, "EUR", "EUR", 100.0)
    await book(
        service, pid, type="buy", date=date(2026, 1, 5), quantity=2, price=100.0, currency="EUR"
    )
    totals = (await service.portfolio_list(pid))["data"]["portfolios"][0]["totals"]
    assert totals["complete"] is True and totals["incomplete"] == []
    assert totals["gain_pct"] == pytest.approx(10.0)


# ------------------------------------------------------- supplied prices


@pytest.mark.anyio
async def test_supplied_prices_go_stale_after_three_trading_days(tmp_path):
    service, _ = make(tmp_path)
    pid = await new_portfolio(service)
    await book(
        service, pid, type="buy", date=date(2026, 1, 5), quantity=1, price=10.0, currency="EUR"
    )
    friday = datetime(2026, 12, 4, 17, tzinfo=UTC)  # Mon, Tue, Wed after it: 3
    await service.supply_price(
        SuppliedPriceInput(
            instrument=InstrumentInput(isin=ALPHA),
            price=10.5,
            currency="EUR",
            source="bank",
            time=friday,
        )
    )
    pos = position(await service.portfolio_list(pid), ALPHA)
    assert pos["price"]["supplied"] is True and pos["price"]["supplied_by"] == "bank"
    assert pos["price"]["age_trading_days"] == 3
    assert "stale" not in pos["flags"]
    thursday = datetime(2026, 12, 3, 17, tzinfo=UTC)
    out = await service.supply_price(
        SuppliedPriceInput(
            instrument=InstrumentInput(isin=ALPHA),
            price=10.4,
            currency="EUR",
            source="bank",
            time=thursday,
        )
    )
    assert "newer supplied price" in out["error"]
    service.store.put_supplied_price(1, 10.4, "EUR", "EUR", "bank", thursday.isoformat())
    pos = position(await service.portfolio_list(pid), ALPHA)
    assert pos["price"]["age_trading_days"] == 4
    assert "stale" in pos["flags"]


@pytest.mark.anyio
async def test_the_age_is_a_setting(tmp_path):
    service, _ = make(tmp_path, {"SUPPLIED_PRICE_MAX_AGE": "5"})
    pid = await new_portfolio(service)
    await book(
        service, pid, type="buy", date=date(2026, 1, 5), quantity=1, price=10.0, currency="EUR"
    )
    await service.supply_price(
        SuppliedPriceInput(
            instrument=InstrumentInput(isin=ALPHA),
            price=10.5,
            currency="EUR",
            source="bank",
            time=datetime(2026, 12, 2, 17, tzinfo=UTC),
        )
    )
    assert "stale" not in position(await service.portfolio_list(pid), ALPHA)["flags"]


@pytest.mark.anyio
async def test_a_service_price_wins_over_a_supplied_one(tmp_path):
    service, market = make(tmp_path)
    pid = await new_portfolio(service)
    await book(
        service, pid, type="buy", date=date(2026, 1, 5), quantity=1, price=10.0, currency="EUR"
    )
    await service.supply_price(
        SuppliedPriceInput(
            instrument=InstrumentInput(isin=ALPHA),
            price=99.0,
            currency="EUR",
            source="bank",
            time=datetime(2026, 12, 8, tzinfo=UTC),
        )
    )
    market.quotes[ALPHA] = (11.0, "EUR", "EUR", 10.9)
    pos = position(await service.portfolio_list(pid), ALPHA)
    assert pos["price"]["source"] == "fakemarket" and pos["price"]["value"] == 11.0


# ---------------------------------------------------------- plausibility


async def _held(
    service: PortfolioService, isin: str = ALPHA, price: float = 100.0, kind: str | None = None
) -> int:
    pid = await new_portfolio(service)
    await book(
        service,
        pid,
        instrument=InstrumentInput(isin=isin, type=kind),
        type="buy",
        date=date(2026, 1, 5),
        quantity=1,
        price=price,
        currency="EUR",
    )
    return pid


async def _check(service: PortfolioService, pid: int, isin: str = ALPHA) -> dict[str, Any]:
    return position(await service.portfolio_list(pid), isin)["plausibility"]


@pytest.mark.anyio
async def test_step_1_previous_close_of_the_same_service(tmp_path):
    service, market = make(tmp_path)
    pid = await _held(service, price=10.0)  # the transaction alone would flag it
    market.quotes[ALPHA] = (140.0, "EUR", "EUR", 100.0)
    check = await _check(service, pid)
    assert check["status"] == "ok"
    assert check["reference"] == {"kind": "previous_close", "value": 100.0, "currency": "EUR"}
    market.quotes[ALPHA] = (151.0, "EUR", "EUR", 100.0)
    assert (await _check(service, pid))["status"] == "flagged"


@pytest.mark.anyio
async def test_step_2_stored_last_valuation_price(tmp_path):
    service, market = make(tmp_path)
    pid = await _held(service, price=10.0)
    market.quotes[ALPHA] = (10.0, "EUR", "EUR", None)
    assert (await _check(service, pid))["reference"]["kind"] == "transaction"
    assert service.store.valuation_price(1)["price"] == 10.0
    market.quotes[ALPHA] = (14.0, "EUR", "EUR", None)
    check = await _check(service, pid)
    assert check["reference"]["kind"] == "last_valuation" and check["status"] == "ok"
    market.quotes[ALPHA] = (30.0, "EUR", "EUR", None)  # +114 % on 14
    assert (await _check(service, pid))["status"] == "flagged"
    # A flagged price is not kept as the next reference.
    assert service.store.valuation_price(1)["price"] == 14.0


@pytest.mark.anyio
async def test_step_3_transaction_price_and_step_4_not_checked(tmp_path):
    service, market = make(tmp_path)
    pid = await _held(service, price=100.0)
    market.quotes[ALPHA] = (160.0, "EUR", "EUR", None)
    check = await _check(service, pid)
    assert (check["reference"]["kind"], check["status"]) == ("transaction", "flagged")
    service2, market2 = make(tmp_path / "other")
    pid2 = await new_portfolio(service2)
    await book(service2, pid2, type="delivery_in", date=date(2026, 1, 5), quantity=1)
    market2.quotes[ALPHA] = (160.0, "EUR", "EUR", None)
    pos = position(await service2.portfolio_list(pid2), ALPHA)
    assert pos["plausibility"] == {"status": "not_checked"}
    assert "not_checked" in pos["flags"]


@pytest.mark.anyio
async def test_thresholds_per_instrument_type(tmp_path):
    service, market = make(tmp_path)
    pid = await _held(service, isin=WARRANT, kind="warrant")
    market.quotes[WARRANT] = (240.0, "EUR", "EUR", 100.0)  # +140 %: within 150 for warrants
    assert (await _check(service, pid, WARRANT))["status"] == "ok"
    service2, market2 = make(tmp_path / "b", {"JUMP_THRESHOLDS": "20, warrant 100"})
    pid2 = await _held(service2, isin=WARRANT, kind="warrant")
    market2.quotes[WARRANT] = (240.0, "EUR", "EUR", 100.0)
    check = await _check(service2, pid2, WARRANT)
    assert (check["status"], check["threshold_pct"]) == ("flagged", 100.0)


@pytest.mark.anyio
async def test_a_confirmation_holds_for_one_reference_value_only(tmp_path):
    service, market = make(tmp_path)
    pid = await _held(service)
    market.quotes[ALPHA] = (300.0, "EUR", "EUR", 100.0)
    assert (await _check(service, pid))["status"] == "flagged"
    out = await service.confirm_price(InstrumentInput(isin=ALPHA), "capital measure", pid)
    assert out["data"]["changes"][0]["after"]["reason"] == "capital measure"
    listed = await service.portfolio_list(pid)
    pos = position(listed, ALPHA)
    assert pos["plausibility"]["status"] == "confirmed" and "confirmed_jump" in pos["flags"]
    assert listed["data"]["portfolios"][0]["totals"]["value"] == pytest.approx(300.0)
    # Next day: a new previous close, a new jump: checked again.
    market.quotes[ALPHA] = (900.0, "EUR", "EUR", 300.0)
    assert (await _check(service, pid))["status"] == "flagged"
    nothing = await service.confirm_price(InstrumentInput(isin=ALPHA), " ", pid)
    assert nothing["error"]


@pytest.mark.anyio
async def test_a_corporate_action_resets_the_reference(tmp_path):
    service, market = make(tmp_path)
    pid = await _held(service, price=10.0)
    market.quotes[ALPHA] = (10.0, "EUR", "EUR", None)
    await _check(service, pid)  # stores 10 as last valuation price
    await service.corporate_action(
        pid, InstrumentInput(isin=ALPHA), date(2026, 6, 1), 1, 1, None, note="1:1 placeholder"
    )
    market.quotes[ALPHA] = (100.0, "EUR", "EUR", None)
    pos = position(await service.portfolio_list(pid), ALPHA)
    assert pos["plausibility"] == {"status": "not_checked"}


@pytest.mark.anyio
async def test_prices_that_may_not_be_stored_never_reach_the_database(tmp_path):
    service, market = make(tmp_path)
    pid = await new_portfolio(service)
    await book(
        service,
        pid,
        instrument=InstrumentInput(coin="XMP"),
        type="buy",
        date=date(2026, 1, 5),
        quantity=2,
        price=100.0,
        currency="EUR",
    )
    market.crypto["XMP"] = 101.0
    await service.portfolio_list(pid)  # storable: kept as last valuation price
    assert service.store.valuation_price(1)["price"] == 101.0
    market.crypto_storable = False
    market.crypto["XMP"] = 123.456789
    out = await service.portfolio_list(pid)
    pos = position(out, "XMP")
    # Step 2 is skipped; the transaction price is the reference.
    assert pos["plausibility"]["reference"]["kind"] == "transaction"
    assert out["metadata"]["extras"]["storage_allowed"] is False
    await service.confirm_price(InstrumentInput(coin="XMP"), "check", pid)
    assert service.store.valuation_price(1)["price"] == 101.0
    conn = sqlite3.connect(tmp_path / "db" / DB_NAME)
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    for table in tables:
        for row in conn.execute(f"SELECT * FROM {table}"):  # noqa: S608
            assert 123.456789 not in row and "123.456789" not in str(row)


# ---------------------------------------------------- linked CoinTracking


@pytest.mark.anyio
async def test_a_coin_in_cointracking_and_in_transactions_is_double_counted(tmp_path):
    service, market = make(tmp_path)
    pid = await new_portfolio(service)
    await book(
        service,
        pid,
        instrument=InstrumentInput(coin="XMP"),
        type="buy",
        date=date(2026, 1, 5),
        quantity=1,
        price=100.0,
        currency="EUR",
    )
    market.crypto["XMP"] = 100.0
    market.holdings = [
        {
            "coin": "XMP",
            "amount": 3,
            "value": 300.0,
            "value_currency": "EUR",
            "extras": {"cointracking_price": 100.0},
        },
        {
            "coin": "YMP",
            "amount": 1,
            "value": 50.0,
            "value_currency": "EUR",
            "extras": {"cointracking_price": 50.0},
        },
    ]
    linked = await service.link_cointracking("CoinTracking", "EUR")
    ct_id = linked["data"]["changes"][0]["after"]["id"]
    again = await service.link_cointracking("CoinTracking", "EUR")
    assert again["data"]["changes"] == []
    refused = await book(
        service,
        ct_id,
        instrument=InstrumentInput(coin="XMP"),
        type="buy",
        date=date(2026, 1, 5),
        quantity=1,
        price=1.0,
        currency="EUR",
    )
    assert "read-only" in refused["error"]
    out = await service.portfolio_list()
    assert "double_counted" in position(out, "XMP", 0)["flags"]
    assert "double_counted" in position(out, "XMP", 1)["flags"]
    assert "double_counted" not in position(out, "YMP", 1)["flags"]
    total = out["data"]["total"]
    assert total["complete"] is False
    assert {"portfolio": "Depot", "position": "XMP", "reason": "double_counted"} in total[
        "incomplete"
    ]
    single = await service.portfolio_list(pid)
    assert "double_counted" in position(single, "XMP")["flags"]


# -------------------------------------------------------- closed, history


@pytest.mark.anyio
async def test_closed_lots_in_the_base_currency(tmp_path):
    service, market = make(tmp_path)
    market.fx[("USD", "EUR")] = 0.5
    pid = await new_portfolio(service)
    await book(
        service, pid, type="buy", date=date(2026, 1, 5), quantity=10, price=10.0, currency="USD"
    )
    await book(
        service,
        pid,
        type="sell",
        date=date(2026, 2, 5),
        quantity=4,
        price=20.0,
        currency="USD",
        fees=2.0,
    )
    out = await service.closed(pid)
    (lot,) = out["data"]["portfolios"][0]["closed_lots"]
    assert (lot["cost"], lot["proceeds"], lot["fees"], lot["result"]) == (20.0, 40.0, 1.0, 19.0)
    assert lot["holding_days"] == 31
    assert out["data"]["portfolios"][0]["totals"]["realised_result"] == 19.0


@pytest.mark.anyio
async def test_holdings_history_gives_cost_in_the_base_currency_like_the_list(tmp_path):
    service, market = make(tmp_path)
    # The rate of the day the USD lot was opened counts, not today's.
    market.fx_on[("USD", "EUR", date(2026, 2, 5))] = 0.5
    market.fx[("USD", "EUR")] = 0.9
    pid = await new_portfolio(service)
    await book(
        service, pid, type="buy", date=date(2026, 1, 5), quantity=1, price=100.0, currency="EUR"
    )
    await book(
        service, pid, type="buy", date=date(2026, 2, 5), quantity=1, price=100.0, currency="USD"
    )
    listed = await service.portfolio_list(pid)
    assert position(listed, ALPHA)["cost"] == pytest.approx(150.0)
    hist = await service.holdings_history(pid)
    first, last = hist["data"]["states"]
    assert (first["cost"], first["currency"], first["cost_booked_in"]) == (
        100.0,
        "EUR",
        {"EUR": 100.0},
    )
    assert last["cost"] == pytest.approx(150.0) and last["currency"] == "EUR"
    assert last["cost_booked_in"] == {"EUR": 100.0, "USD": 100.0}
    assert "cost_missing" not in last


@pytest.mark.anyio
async def test_holdings_history_cost_is_empty_without_a_rate_or_with_an_unknown_cost(tmp_path):
    service, market = make(tmp_path)
    pid = await new_portfolio(service)
    await book(
        service, pid, type="buy", date=date(2026, 1, 5), quantity=1, price=100.0, currency="USD"
    )
    await book(service, pid, type="delivery_in", date=date(2026, 2, 5), quantity=1)
    await book(
        service, pid, type="sell", date=date(2026, 3, 5), quantity=2, price=90.0, currency="USD"
    )
    hist = await service.holdings_history(pid)
    no_rate, unknown, sold = hist["data"]["states"]
    assert no_rate["cost"] is None and no_rate["cost_missing"] == "no_exchange_rate"
    assert no_rate["cost_booked_in"] == {"USD": 100.0}
    assert unknown["cost"] is None and unknown["cost_missing"] == "unknown_cost"
    assert sold["quantity"] == 0 and sold["cost"] == 0.0 and "cost_missing" not in sold


@pytest.mark.anyio
async def test_valuation_over_time_fetches_closes_and_stores_none(tmp_path):
    service, market = make(tmp_path)
    pid = await new_portfolio(service)
    await book(
        service, pid, type="buy", date=date(2026, 1, 5), quantity=10, price=10.0, currency="EUR"
    )
    await book(
        service, pid, type="sell", date=date(2026, 3, 2), quantity=4, price=12.0, currency="EUR"
    )
    market.closes[ALPHA] = [("2026-01-30", 11.0), ("2026-03-31", 13.0)]
    out = await service.holdings_history(pid, None, [date(2026, 2, 1), date(2026, 4, 1)])
    vals = [(v["date"], v["value"]) for v in out["data"]["valuations"]]
    assert vals == [("2026-02-01", 110.0), ("2026-04-01", 78.0)]
    assert service.store.valuation_price(1) is None
    assert market.history_asked == ["as_traded"]


@pytest.mark.anyio
async def test_split_adjusted_closes_never_value_past_holdings(tmp_path):
    service, market = make(tmp_path)
    pid = await new_portfolio(service)
    await book(
        service, pid, type="buy", date=date(2026, 1, 5), quantity=10, price=10.0, currency="EUR"
    )
    market.closes[ALPHA] = [("2026-01-30", 11.0)]
    # A service that delivers adjusted closes although as-traded ones were
    # asked for: they do not match the quantities held then.
    market.history_basis = "split_adjusted"
    out = await service.holdings_history(pid, None, [date(2026, 2, 1)])
    (val,) = out["data"]["valuations"]
    assert (val["value"], val["complete"]) == (0.0, False)
    assert val["positions"][0]["value"] is None
    assert "price_basis" in [w["code"] for w in out["warnings"]]
