"""The way out palaia gives the add-on (palaia SPEC-709), for the Java bridge.

palaia names its route gateway in the standard proxy variables, credentials
included. The JVM reads none of them, so the bridge gets the route of its one
bank endpoint on private stdin. Nothing here falls back to a direct connection:
a proxy the bridge cannot use is an error.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from urllib.parse import unquote, urlsplit


class RouteError(ValueError):
    """The proxy setting cannot be used; the message never contains its value."""


def _variable(env: Mapping[str, str], name: str) -> str:
    # Lower case wins, as in curl, urllib and httpx.
    return (env.get(name.lower()) or env.get(name.upper()) or "").strip()


def _bypassed(host: str, no_proxy: str) -> bool:
    host = host.lower().strip("[]").rstrip(".")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    for item in no_proxy.lower().split(","):
        # The bank endpoint always uses port 443. "::443" is an address, not a port.
        item = item.strip()
        if item.endswith(":443") and (item.count(":") == 1 or item.endswith("]:443")):
            item = item.removesuffix(":443")
        if not item:
            continue
        if item == "*":
            return True
        if address is not None:
            try:
                if address in ipaddress.ip_network(item.strip("[]"), strict=False):
                    return True
            except ValueError:
                pass
            continue
        # A name covers itself and its subdomains.
        name = item.removeprefix("*").lstrip(".")
        if name and (host == name or host.endswith("." + name)):
            return True
    return False


def proxy_fields(env: Mapping[str, str], bank_url: str) -> dict[str, str]:
    """Bridge fields for the proxy towards ``bank_url``; empty when direct."""
    proxy = _variable(env, "https_proxy") or _variable(env, "all_proxy")
    host = urlsplit(bank_url).hostname or ""
    if not proxy or _bypassed(host, _variable(env, "no_proxy")):
        return {}
    try:
        parts = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
        port = parts.port or 80
    except ValueError:
        raise RouteError() from None
    if parts.scheme != "http" or not parts.hostname:
        raise RouteError()
    fields = {"proxy_host": parts.hostname, "proxy_port": str(port)}
    if parts.username is not None:
        fields["proxy_user"] = unquote(parts.username)
        fields["proxy_password"] = unquote(parts.password or "")
    return fields
