"""Bank settings are secrets, never tool arguments. Parse errors reveal no input."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

SECRET_SETTINGS = {"BANK_CONNECTIONS", "BANK_PINS", "FINTS_PRODUCT_ID"}
PIN_NOTICE = (
    "The PIN is stored on your palaia server so fetches can run unattended; "
    "this add-on can only read, never pay. palaia encrypts its secret store, but "
    "the encryption key lies next to the data: it protects a lost backup, not a "
    "compromised server. Your bank's conditions may prohibit unsecured electronic PIN storage."
)
REGISTRATION_MISSING = (
    "This build has no FinTS product registration. Official unmodified release images "
    "include one for the owner's own accounts. For a source build or fork, register your "
    "own product at https://www.fints.org/ and enter its number in the secret setting "
    "fints_product_id. No bank was contacted."
)


class Connection(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, frozen=True)
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    label: str = Field(default="Bank", min_length=1, max_length=80)
    blz: str = Field(pattern=r"^\d{8}$")
    url: str = Field(max_length=1024)
    user_id: SecretStr
    customer_id: SecretStr | None = None
    tan_method: str | None = Field(default=None, pattern=r"^9\d{2}$")
    tan_media: SecretStr | None = None

    @field_validator("url")
    @classmethod
    def https(cls, v: str) -> str:
        u = urlsplit(v)
        if u.scheme != "https" or not u.hostname or u.username or u.password or u.fragment:
            raise ValueError("An HTTPS FinTS endpoint without URL credentials is required.")
        if u.port not in (443, None):
            raise ValueError("FinTS PIN/TAN uses HTTPS port 443.")
        return v

    @field_validator("user_id", "customer_id", "tan_media")
    @classmethod
    def not_empty(cls, v: SecretStr | None) -> SecretStr | None:
        if v is not None and not v.get_secret_value().strip():
            raise ValueError("Empty login field.")
        return v

    def bridge(self) -> dict[str, str]:
        out = self.model_dump(exclude_none=True, exclude={"id", "label"})
        return {k: v.get_secret_value() if isinstance(v, SecretStr) else v for k, v in out.items()}

    @property
    def fingerprint(self) -> str:
        fields = self.bridge()
        for k in ("tan_method", "tan_media"):
            fields.pop(k, None)
        # Left out or written out, the bank sees the same login.
        if fields.get("customer_id") == fields["user_id"]:
            del fields["customer_id"]
        return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()

    @property
    def login(self) -> str:
        """What the bank counts rejected PINs for, whatever the address looks like."""
        fields = self.bridge()
        user = fields["user_id"]
        login = [self.blz, user, fields.get("customer_id", user)]
        return hashlib.sha256(json.dumps(login).encode()).hexdigest()

    def unlock_marker(self, setting: str) -> str:
        """This connection's value in bank_unlocked ("bank-a 2026-12-24, bank-b 2")."""
        values = []
        for entry in re.split(r"[,;\n]", setting):
            name, _, value = entry.strip().replace(":", " ", 1).partition(" ")
            if name.lower() == self.id and value.strip():
                values.append(value.strip())
        return ", ".join(values)


@dataclass(repr=False)
class BankConfig:
    connections: dict[str, Connection]
    pins: dict[str, str]
    product: str | None
    problem: str | None

    @property
    def secrets(self) -> list[str]:
        values = list(self.pins.values()) + [self.product or ""]
        for c in self.connections.values():
            values += [
                v for k, v in c.bridge().items() if k in {"user_id", "customer_id", "tan_media"}
            ]
        return sorted({v for v in values if v}, key=len, reverse=True)


def builtin_product() -> str | None:
    """Obfuscation, not cryptographic secrecy: both halves ship in the public image."""
    path = Path(__file__).with_name("product.bin")
    if not path.exists():
        return None
    data = path.read_bytes()
    if len(data) != 50:
        return None
    try:
        return bytes(a ^ b for a, b in zip(data[:25], data[25:], strict=True)).decode("ascii")
    except UnicodeError:
        return None


def load_config(env: dict[str, str]) -> BankConfig:
    connections: dict[str, Connection] = {}
    pins: dict[str, str] = {}
    problem = None
    try:
        raw = json.loads(env.get("BANK_CONNECTIONS") or "[]")
        pin_data = json.loads(env.get("BANK_PINS") or "{}")
        if not isinstance(raw, list) or len(raw) > 16 or not isinstance(pin_data, dict):
            raise ValueError()
        for item in raw:
            c = Connection.model_validate(item)
            if c.id in connections:
                raise ValueError()
            connections[c.id] = c
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in pin_data.items()):
            raise ValueError()
        pins = pin_data
    except (ValueError, TypeError, ValidationError):
        # Never stringify settings validation errors: they can contain credentials.
        problem = "Invalid bank_connections or bank_pins secret setting; see docs/banking.md."
    product = env.get("FINTS_PRODUCT_ID", "").strip() or builtin_product()
    if product and (len(product) != 25 or not product.isascii() or not product.isalnum()):
        product = None
        problem = "Invalid fints_product_id secret setting: expected 25 ASCII letters/digits."
    return BankConfig(connections, pins, product, problem)


#: Fields the bank or a third party writes freely. Amounts, IBANs, account
#: numbers and references stay as they are: a PIN or login can equal some of
#: their digits, and replacing those would falsify the data.
FREE_TEXT = {"name", "text", "usage", "type"}


def redact_text(value: str, secrets: list[str]) -> str:
    for secret in secrets:
        value = value.replace(secret, "[redacted]")
    return value


def redact(value, secrets: list[str], *, free_text: bool = False):
    """Remove secrets a bank echoed into free text, at any depth."""
    if isinstance(value, str):
        return redact_text(value, secrets) if free_text else value
    if isinstance(value, dict):
        return {k: redact(v, secrets, free_text=k in FREE_TEXT) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, secrets, free_text=free_text) for v in value]
    return value
