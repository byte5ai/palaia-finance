"""script/check-catalog-entry against catalog-entry.json and broken copies of it."""

from __future__ import annotations

import copy
import json
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
check = runpy.run_path(str(ROOT / "script" / "check-catalog-entry"), run_name="check")
ENTRY = json.loads((ROOT / "catalog-entry.json").read_text(encoding="utf-8"))


def test_the_entry_matches_the_add_on():
    assert check["problems_of"](ENTRY) == []


def _services(entry):
    return entry["config_schema"]["properties"]["services"]


def _option(entry, value):
    return next(o for o in _services(entry)["options"] if o["value"] == value)


def _broken(change):
    entry = copy.deepcopy(ENTRY)
    change(entry)
    return " | ".join(check["problems_of"](entry))


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda e: e["container"].update(port=8941), "container is"),
        (lambda e: e["source"].update(value="ghcr.io/byte5ai/palaia-finance:latest"), "image"),
        (lambda e: e.update(permissions=[]), "permissions"),
        (lambda e: e["config_schema"]["properties"].pop("eodhd_api_key"), "reads EODHD_API_KEY"),
        (
            lambda e: e["config_schema"]["properties"]["coinmarketcap_api_key"].update(
                type="string"
            ),
            "must be of type 'secret'",
        ),
        (
            lambda e: e["config_schema"]["properties"].update(extra={"type": "string"}),
            "never reads EXTRA",
        ),
        (
            lambda e: e["config_schema"]["properties"]["services"].update(default="kraken"),
            "services defaults to",
        ),
        (lambda e: _services(e).pop("format"), "ordered-list"),
        (lambda e: _services(e)["options"].pop(), "the add-on has"),
        (lambda e: _option(e, "eodhd").pop("secret"), "eodhd names the key None"),
        (
            lambda e: _option(e, "eodhd").update(secret="massive_api_key"),
            "eodhd names the key 'massive_api_key'",
        ),
        (lambda e: _option(e, "kraken").update(secret="eodhd_api_key"), "kraken names the key"),
        (
            lambda e: _option(e, "cointracking").update(secret="cointracking_api_key"),
            "cointracking names the key 'cointracking_api_key'",
        ),
        (lambda e: _services(e).update(default="kraken, nosuch"), "'nosuch', which is no option"),
        (lambda e: e.pop("data_note"), "data_note"),
        (lambda e: e["translations"].pop("it"), "translations are"),
        (
            lambda e: e["translations"]["de"]["config"]["bank_pins"].pop("description"),
            "de lacks config.bank_pins.description",
        ),
        (
            lambda e: e["translations"]["fr"]["config"]["services"]["options"].pop("kraken"),
            "fr lacks config.services.options.kraken.description",
        ),
        (
            lambda e: e["translations"]["es"]["config"].update(old={"title": "x"}),
            "es has config.old.title",
        ),
    ],
)
def test_each_disagreement_is_found(change, expected):
    assert expected in _broken(change)
