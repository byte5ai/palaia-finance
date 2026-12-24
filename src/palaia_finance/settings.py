"""The add-on's settings.

palaia hands each field of the add-on's settings form to the container as an
environment variable named after the field, upper-cased; secret fields
arrive the same way, and a boolean or number arrives as its text ("True",
"3"). ``SERVICES`` lists the active services in the order they are asked.

``PALAIA_FINANCE_DATA_DIR`` is not a setting: it is where the portfolio's
database lives, ``/data`` (the add-on's volume) unless a test points it
elsewhere.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: Services active when the owner leaves the field as it is: the ones that
#: need no account and whose terms allow personal automated use.
DEFAULT_SERVICES = ("frankfurter", "openfigi", "kraken", "coinmarketcap")

#: Tool groups (plan 9.4) this version ships, with the setting that switches
#: each on or off.
TOOL_GROUPS = {
    "market_data": "MARKET_DATA_TOOLS",
    "portfolio": "PORTFOLIO_TOOLS",
    "watchlists": "WATCHLIST_TOOLS",
    "bank": "BANK_TOOLS",
}

#: Jump thresholds of the plausibility check (plan section 7), in percent: a
#: bare number is the default for every instrument type, "<type> <percent>"
#: sets one type. Leveraged products move more in a day.
DEFAULT_THRESHOLDS = "50, warrant 150, certificate 150"

DATA_DIR_ENV = "PALAIA_FINANCE_DATA_DIR"
DEFAULT_DATA_DIR = "/data"


@dataclass(frozen=True, slots=True)
class PlainSetting:
    """A setting that is not a secret: its form type and default."""

    type: str
    default: Any


#: Every plain setting the add-on reads, by environment variable. The catalog
#: entry must offer exactly these (script/check-catalog-entry).
PLAIN_SETTINGS: dict[str, PlainSetting] = {
    "SERVICES": PlainSetting("string", ", ".join(DEFAULT_SERVICES)),
    "MARKET_DATA_TOOLS": PlainSetting("boolean", True),
    "PORTFOLIO_TOOLS": PlainSetting("boolean", True),
    "WATCHLIST_TOOLS": PlainSetting("boolean", True),
    "BANK_TOOLS": PlainSetting("boolean", True),
    # Changed by the owner after unlocking the access at the bank with an
    # unchanged PIN: the connection's id and any new value lift its block.
    "BANK_UNLOCKED": PlainSetting("string", ""),
    "SUPPLIED_PRICE_MAX_AGE": PlainSetting("number", 3),
    "PROVISIONAL_MATCH_DAYS": PlainSetting("number", 10),
    "JUMP_THRESHOLDS": PlainSetting("string", DEFAULT_THRESHOLDS),
}

INSTRUMENT_TYPES = (
    "stock",
    "etf",
    "fund",
    "index",
    "bond",
    "certificate",
    "warrant",
    "crypto",
    "currency",
    "commodity",
    "other",
)


@dataclass(frozen=True, slots=True)
class Settings:
    services: tuple[str, ...]
    unknown_services: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict, repr=False)
    tool_groups: frozenset[str] = frozenset(TOOL_GROUPS)
    #: A supplied price older than this many trading days is stale (6.4).
    supplied_price_max_age: int = 3
    #: Window around a booking's date for the automatic replacement of a
    #: provisional transaction (6.2).
    provisional_match_days: int = 10
    #: Plausibility thresholds in percent: per instrument type, and the
    #: default for all others.
    jump_threshold_default: float = 50.0
    jump_thresholds: dict[str, float] = field(default_factory=dict)
    data_dir: Path = Path(DEFAULT_DATA_DIR)
    #: Problems with values in the settings, reported in every answer.
    problems: tuple[str, ...] = ()

    def jump_threshold(self, instrument_type: str) -> float:
        return self.jump_thresholds.get(instrument_type, self.jump_threshold_default)


def parse_services(raw: str | None, known: set[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split the ``SERVICES`` value (commas, spaces or new lines) into known
    services in the given order without duplicates, and unknown names."""
    if raw is None or not raw.strip():
        return DEFAULT_SERVICES, ()
    services: list[str] = []
    unknown: list[str] = []
    for token in re.split(r"[\s,;]+", raw.strip().lower()):
        if not token:
            continue
        if token in known:
            if token not in services:
                services.append(token)
        elif token not in unknown:
            unknown.append(token)
    return tuple(services), tuple(unknown)


def parse_bool(raw: str | None, default: bool, name: str, problems: list[str]) -> bool:
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in ("true", "1", "yes", "on"):
        return True
    if value in ("false", "0", "no", "off"):
        return False
    problems.append(f"{name.lower()}: {raw!r} is not true or false; using {default}.")
    return default


def parse_count(raw: str | None, default: int, name: str, problems: list[str]) -> int:
    """A whole number of days, at least 0."""
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        value = -1.0
    if value < 0 or value != int(value):
        problems.append(f"{name.lower()}: {raw!r} is not a whole number of days; using {default}.")
        return default
    return int(value)


def parse_thresholds(raw: str | None, problems: list[str]) -> tuple[float, dict[str, float]]:
    """``"50, warrant 150, certificate 150"`` → (50.0, {"warrant": 150.0, …})."""
    text = raw if raw is not None and raw.strip() else DEFAULT_THRESHOLDS
    default: float | None = None
    per_type: dict[str, float] = {}
    for part in re.split(r"[,;\n]+", text):
        tokens = part.replace("%", " ").split()
        if not tokens:
            continue
        try:
            if len(tokens) == 1:
                default = _percent(tokens[0])
                continue
            if len(tokens) == 2 and tokens[0].lower() in INSTRUMENT_TYPES:
                per_type[tokens[0].lower()] = _percent(tokens[1])
                continue
        except ValueError:
            pass
        problems.append(
            f"jump_thresholds: {part.strip()!r} is neither a percentage nor "
            f"'<instrument type> <percentage>'; ignored."
        )
    return (50.0 if default is None else default), per_type


def _percent(token: str) -> float:
    value = float(token)
    if value <= 0:
        raise ValueError(token)
    return value


def load(env: dict[str, str], known: set[str]) -> Settings:
    problems: list[str] = []
    services, unknown = parse_services(env.get("SERVICES"), known)
    groups = frozenset(
        group
        for group, name in TOOL_GROUPS.items()
        if parse_bool(env.get(name), PLAIN_SETTINGS[name].default, name, problems)
    )
    default_threshold, thresholds = parse_thresholds(env.get("JUMP_THRESHOLDS"), problems)
    return Settings(
        services=services,
        unknown_services=unknown,
        env=dict(env),
        tool_groups=groups,
        supplied_price_max_age=parse_count(
            env.get("SUPPLIED_PRICE_MAX_AGE"), 3, "SUPPLIED_PRICE_MAX_AGE", problems
        ),
        provisional_match_days=parse_count(
            env.get("PROVISIONAL_MATCH_DAYS"), 10, "PROVISIONAL_MATCH_DAYS", problems
        ),
        jump_threshold_default=default_threshold,
        jump_thresholds=thresholds,
        data_dir=Path(env.get(DATA_DIR_ENV) or DEFAULT_DATA_DIR),
        problems=tuple(problems),
    )
