"""Router, envelope, settings and coverage, with a fake adapter."""

from __future__ import annotations

from typing import ClassVar

import httpx
import pytest

from palaia_finance.adapters import ALL_ADAPTERS
from palaia_finance.adapters.base import (
    Adapter,
    AdapterError,
    Coverage,
    Credential,
    NotCovered,
    QuotaExceeded,
    RateLimiter,
    Result,
)
from palaia_finance.app import build
from palaia_finance.models import FxConversion, FxRequest
from palaia_finance.settings import DEFAULT_SERVICES, parse_services


def _fake(name: str, *, behaviour: str = "ok", key: str | None = None) -> type[Adapter]:
    creds = (Credential(env=key, label=f"{name} API key"),) if key else ()

    class Fake(Adapter):
        title: ClassVar[str] = name.upper()
        credentials: ClassVar[tuple[Credential, ...]] = creds
        notices: ClassVar[tuple[str, ...]] = (f"Data from {name}",)
        coverage: ClassVar[Coverage] = Coverage(
            tools=("fx_convert",), markets="test", instrument_types=("currency",), limits="none"
        )
        terms_doc: ClassVar[str] = f"docs/providers/{name}.md"

        def fx_convert_params(self, request: FxRequest) -> dict:
            if behaviour == "not_covered":
                raise NotCovered(f"{self.title}: no such pair.")
            return {"pair": request.from_currency + request.to_currency}

        async def fx_convert_fetch(self, params: dict) -> dict:
            if behaviour == "error":
                raise AdapterError(f"{self.title}: HTTP 500.")
            if behaviour == "quota":
                raise QuotaExceeded(f"{self.title}: quota used up.")
            return {"rate": 2.0}

        def fx_convert_transform(self, raw: dict, request: FxRequest) -> Result:
            return Result(
                data=FxConversion(
                    amount=request.amount,
                    from_currency=request.from_currency,
                    to_currency=request.to_currency,
                    rate=raw["rate"],
                    result=request.amount * raw["rate"],
                    rate_date="2026-12-10",
                ),
                delay_minutes=0,
            )

    Fake.name = name
    return Fake


def _app(services: str, adapters: dict[str, type[Adapter]], env: dict[str, str] | None = None):
    return build({"SERVICES": services, **(env or {})}, httpx.AsyncClient(), adapters)


REQ = FxRequest(amount=3, from_currency="eur", to_currency="usd")


async def _fx(app):
    return await app.fx_convert(REQ)


@pytest.mark.anyio
async def test_first_ready_service_answers_and_skips_are_reported():
    adapters = {
        "a": _fake("a", key="A_KEY"),
        "b": _fake("b", behaviour="not_covered"),
        "c": _fake("c", behaviour="error"),
        "d": _fake("d"),
    }
    out = await _fx(_app("a, b c,d", adapters))
    assert out["provider"] == "d"
    assert out["data"]["result"] == 6.0
    assert out["error"] is None
    codes = [(w["provider"], w["code"]) for w in out["warnings"]]
    assert codes == [
        ("a", "credentials_missing"),
        ("b", "not_covered"),
        ("c", "service_error"),
    ]
    assert out["metadata"]["tried"] == ["b", "c", "d"]
    assert out["metadata"]["notices"] == ["Data from d"]
    assert out["warnings"][0]["message"].startswith("A: a API key missing")


@pytest.mark.anyio
async def test_inactive_services_are_never_asked_and_named_in_the_error():
    adapters = {"a": _fake("a"), "d": _fake("d")}
    app = build({"SERVICES": "nothing"}, httpx.AsyncClient(), adapters)
    out = await _fx(app)
    assert out["data"] is None and out["provider"] is None
    assert "No active service serves" in out["error"]
    assert "A, D" in out["error"]
    assert out["warnings"][0]["code"] == "settings"
    assert "nothing" in out["warnings"][0]["message"]


@pytest.mark.anyio
async def test_all_failing_gives_error_with_reasons():
    adapters = {"q": _fake("q", behaviour="quota"), "e": _fake("e", behaviour="error")}
    out = await _fx(_app("q e", adapters))
    assert out["data"] is None
    assert [w["code"] for w in out["warnings"]] == ["quota", "service_error"]
    assert "No active service could answer" in out["error"]


def test_coverage_reports_missing_credentials_and_order():
    adapters = {"a": _fake("a", key="A_KEY"), "d": _fake("d"), "x": _fake("x")}
    app = _app("d,a", adapters)
    cov = app.coverage()["data"]
    by = {s["service"]: s for s in cov["services"]}
    assert by["d"]["order"] == 1 and by["a"]["order"] == 2 and by["x"]["active"] is False
    assert by["a"]["missing_credentials"] == ["a API key"] and by["a"]["ready"] is False
    assert cov["ready_services_per_tool"]["fx_convert"] == ["d"]
    # The guidance only names services this add-on has.
    named = {name for row in cov["which_service_for"] for name in row["services"]}
    assert named <= set(ALL_ADAPTERS)
    app2 = _app("d,a", adapters, {"A_KEY": "secret"})
    assert app2.coverage()["data"]["ready_services_per_tool"]["fx_convert"] == ["d", "a"]


def test_parse_services():
    known = {"a", "b", "c"}
    assert parse_services(None, known) == (DEFAULT_SERVICES, ())
    assert parse_services("  ", known) == (DEFAULT_SERVICES, ())
    assert parse_services("B, a\nb;zz", known) == (("b", "a"), ("zz",))


@pytest.mark.anyio
async def test_rate_limiter_refuses_instead_of_waiting_long():
    lim = RateLimiter(2, 3600, max_wait=0.01)
    await lim.wait("X")
    await lim.wait("X")
    with pytest.raises(QuotaExceeded, match="2 calls per 1 h"):
        await lim.wait("X")


def test_every_service_has_its_terms_check_page():
    from pathlib import Path

    from palaia_finance.adapters import ALL_ADAPTERS

    root = Path(__file__).resolve().parent.parent
    index = (root / "docs/providers/README.md").read_text(encoding="utf-8")
    for name, cls in ALL_ADAPTERS.items():
        assert (root / cls.terms_doc).is_file(), cls.terms_doc
        assert f"[{name}]" in index, name


def test_settings_values_are_parsed_and_bad_ones_reported():
    from palaia_finance.settings import load

    s = load(
        {
            "PORTFOLIO_TOOLS": "False",
            "MARKET_DATA_TOOLS": "True",
            "SUPPLIED_PRICE_MAX_AGE": "5.0",
            "PROVISIONAL_MATCH_DAYS": "-2",
            "JUMP_THRESHOLDS": "40; warrant 200%, leveraged 300",
        },
        set(),
    )
    assert s.tool_groups == frozenset({"market_data", "watchlists", "bank"})
    assert s.supplied_price_max_age == 5
    assert s.provisional_match_days == 10
    assert s.jump_threshold("stock") == 40.0
    assert s.jump_threshold("warrant") == 200.0
    assert s.jump_threshold("certificate") == 40.0
    assert len(s.problems) == 2
    assert any("leveraged 300" in p for p in s.problems)
    defaults = load({}, set())
    assert defaults.tool_groups == frozenset({"market_data", "portfolio", "watchlists", "bank"})
    assert defaults.jump_threshold("certificate") == 150.0
    assert defaults.jump_threshold("etf") == 50.0
