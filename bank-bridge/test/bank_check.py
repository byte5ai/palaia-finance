"""Run the real bridge against an invented bank behind an authenticated proxy.

    python bank_check.py <directory with classes/ and lib/>

palaia's network route is an HTTP CONNECT proxy with credentials (SPEC-709).
The bank's name resolves nowhere, so an answer from it proves that the bridge
took the route. The bank speaks just enough FinTS over TLS to reject a PIN or a
locked access, to list one account after two rounds of app approval and to
answer the three other reads; every value is invented.
"""

from __future__ import annotations

import asyncio
import base64
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

# ruff: noqa: S603, S607 - fixed toolchain commands on a temporary directory
from palaia_finance.bank import bridge as bridge_module
from palaia_finance.bank.models import ROW_TYPES
from palaia_finance.bank.route import proxy_fields

BANK = "bank.example"
BLZ, LOGIN, PIN = "00000000", "invented-login", "invented-pin-only"
NUMBER, IBAN = "1234567890", "DE79000000001234567890"
USER, PASSWORD = "add-on:finance", "invented/gateway@key"
EXPECTED = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()


def certificate(work: Path) -> Path:
    """A key for the invented bank and a JVM trust store that knows only it."""
    pem, store = work / "bank.pem", work / "trust.p12"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"]
        + ["-subj", f"/CN={BANK}", "-addext", f"subjectAltName=DNS:{BANK}"]
        + ["-keyout", str(work / "key.pem"), "-out", str(work / "cert.pem")],
        check=True,
        capture_output=True,
    )
    pem.write_text((work / "key.pem").read_text() + (work / "cert.pem").read_text())
    subprocess.run(
        ["keytool", "-importcert", "-noprompt", "-alias", "bank", "-storepass", "invented"]
        + ["-file", str(work / "cert.pem"), "-keystore", str(store), "-storetype", "PKCS12"],
        check=True,
        capture_output=True,
    )
    java = work / "java"
    java.write_text(
        f'#!/bin/sh\nexec "{shutil.which("java")}" '
        f'"-Djavax.net.ssl.trustStore={store}" -Djavax.net.ssl.trustStorePassword=invented "$@"\n'
    )
    java.chmod(0o700)
    return java


class Bank:
    """Answers each dialog message with the segments ``reply`` returns for it."""

    def __init__(self, reply):
        self.reply = reply
        self.messages: list[str] = []

    def message(self, request: str) -> str:
        self.messages.append(request)
        number = re.match(r"HNHBK:1:3\+\d{12}\+300\+[^+]*\+(\d+)'", request)[1]
        inner = self.reply(request)
        body = (
            f"HNVSK:998:3+PIN:1+998+1+2::0+1+2:2:13:@8@{'0' * 8}:5:1+280:{BLZ}:{LOGIN}:V:0:0+0'"
            f"HNVSD:999:1+@{len(inner)}@{inner}'"
            if "HNVSK" in request
            else inner
        )
        last = int(re.findall(r"HNHBS:(\d+)", request)[-1])
        tail = f"HNHBS:{last}:1+{number}'"
        head = "HNHBK:1:3+{:012d}+300+DIALOG1+" + f"{number}+DIALOG1:{number}'"
        return head.format(len(head.format(0)) + len(body) + len(tail)) + body + tail

    async def serve(self, reader, writer):
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode()
            length = int(re.search(r"content-length: *(\d+)", head, re.I)[1])
            request = base64.b64decode(await reader.readexactly(length)).decode("latin-1")
            answer = base64.b64encode(self.message(request).encode("latin-1"))
            writer.write(
                b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(answer)
                + answer
            )
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()


async def pump(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except ConnectionError:
        pass
    finally:
        writer.close()


def segments(*parts) -> str:
    """Number the answer's segments; each is (code, version, segment answered, content)."""
    return "".join(
        f"{code}:{number}:{version}{f':{answered}' if answered else ''}+{content}'"
        for number, (code, version, answered, content) in enumerate(parts, 2)
    )


def position(request: str, code: str) -> str:
    found = re.search(rf"{code}:(\d+):", request)
    return found[1] if found else ""


def reject_login(code: str):
    return lambda request: segments(
        ("HIRMG", 2, "", "9050::Teilweise fehlerhaft."),
        ("HIRMS", 2, position(request, "HKVVB"), f"{code}::Anmeldung abgelehnt."),
    )


def swift(*lines: str) -> str:
    """A SWIFT statement as a binary data element."""
    text = "\r\n" + "\r\n".join(lines) + "\r\n-"
    return f"@{len(text)}@{text}"


def statement(day: str, amount: str, reference: str) -> str:
    return swift(
        ":20:INVENTED",
        f":25:{BLZ}/{NUMBER}",
        ":28C:1/1",
        ":60F:C261201EUR100,00",
        f":61:26{day}{day}C{amount}NTRFNONREF//{reference}",
        f":86:166?00Invented booking?20Text echoing {PIN}",
        ":62F:C261210EUR125,00",
    )


HOLDINGS = swift(
    ":20:INVENTED",
    ":98A::STAT//20261210",
    f":97A::SAFE//{BLZ}/{NUMBER}",
    ":17B::ACTI//Y",
    ":16R:FIN",
    ":35B:ISIN DE000EXMPA02",
    "Invented Security",
    ":90B::MRKT//ACTU/EUR125,00",
    ":98A::PRIC//20261210",
    ":93B::AGGR//UNIT/12,00",
    ":16S:FIN",
)
DEPOT_TRANSACTIONS = swift(
    ":20:INVENTED",
    ":98A::PREP//20261210",
    f":97A::SAFE//{BLZ}/{NUMBER}",
    ":17B::ACTI//Y",
    ":16R:FIN",
    ":35B:ISIN DE000EXMPA02",
    "Invented Security",
    ":16R:TRAN",
    ":16R:LINK",
    ":20C::RELA//INVENTED-1",
    ":16S:LINK",
    ":16R:TRANSDET",
    ":36B::PSTA//UNIT/2,00",
    ":19A::PSTA//EUR250,00",
    ":22F::TRAN//SETT",
    ":22H::REDE//RECE",
    ":22H::PAYM//APMT",
    ":98A::ESET//20261210",
    ":98A::SETT//20261212",
    ":16S:TRANSDET",
    ":16S:TRAN",
    ":16S:FIN",
)


class Accounts:
    """One account with a balance and a depot; the last login waits for the bank's app."""

    def __init__(self, approval: bool = True):
        # Without an approval at login the bank asks for one to read bookings.
        self.approval_at_login = approval
        self.status_requests = 0

    def __call__(self, request: str) -> str:
        accepted = ("HIRMG", 2, "", "0010::Entgegengenommen.")
        done = "0020::Ausgefuehrt."
        if at := position(request, "HKEND"):
            return segments(accepted, ("HIRMS", 2, at, "0100::Beendet."))
        if at := position(request, "HKSPA"):
            return segments(
                accepted,
                ("HIRMS", 2, at, done),
                ("HISPA", 1, at, f"J:{IBAN}:EXMPDE00XXX:{NUMBER}::280:{BLZ}"),
            )
        if at := position(request, "HKSAL"):
            return segments(
                accepted,
                ("HIRMS", 2, at, done),
                (
                    "HISAL",
                    7,
                    at,
                    f"{IBAN}:EXMPDE00XXX:{NUMBER}::280:{BLZ}+Invented account+EUR"
                    "+C:24,5:EUR:20261210",
                ),
            )
        if at := position(request, "HKVVB"):
            return self.login(request, at)
        if at := position(request, "HKWPD"):
            return segments(accepted, ("HIRMS", 2, at, done), ("HIWPD", 6, at, HOLDINGS))
        if at := position(request, "HKWDU"):
            return segments(accepted, ("HIRMS", 2, at, done), ("HIWDU", 5, at, DEPOT_TRANSACTIONS))
        if at := position(request, "HKKAZ"):
            if "+PAGE2" in request:
                page = ("HIKAZ", 7, at, statement("1210", "5,00", "INVENTED-B"))
                return segments(accepted, ("HIRMS", 2, at, done), page)
            page = ("HIKAZ", 7, at, statement("1209", "20,00", "INVENTED-A"))
            return segments(accepted, ("HIRMS", 2, at, "3040::Weitere Daten.:PAGE2"), page)
        # Only the status request of the app approval is left.
        at = position(request, "HKTAN")
        self.status_requests += 1
        waiting = self.status_requests == 1
        return segments(
            accepted,
            ("HIRMS", 2, at, "3956::Freigabe steht aus." if waiting else done),
            ("HITAN", 7, at, "S++INVENTED-ORDER"),
        )

    def login(self, request: str, at: str) -> str:
        parts = [
            ("HIRMG", 2, "", "3060::Hinweise beachten."),
            ("HIRMS", 2, at, "3920::Zugelassene Verfahren.:920"),
            ("HIBPA", 3, at, f"1+280:{BLZ}+Invented Bank+1+1+300"),
            ("HISALS", 7, at, "1+1+1"),
            ("HISPAS", 1, at, "1+1+1+J:N:N:sepade?:xsd?:pain.001.001.03.xsd"),
            (
                "HITANS",
                7,
                at,
                "1+1+1+N:N:0:920:2:INVENTED:Decoupled::Invented app:::Freigabe:2048:N:1:N:0:0"
                ":N:N:00:0:N:1:10:0:0:J:N",
            ),
            ("HIKAZS", 7, at, "1+1+1+90:N:N"),
            ("HIWPDS", 6, at, "1+1+1+N:N:N"),
            ("HIWDUS", 5, at, "1+1+1+90"),
            (
                "HIPINS",
                1,
                at,
                "1+1+1+5:20:6:Login::HKSAL:N:HKSPA:N:HKTAN:N:HKKAZ:N:HKWPD:N:HKWDU:N",
            ),
            ("HIUPA", 4, at, f"{LOGIN}+1+0"),
            (
                "HIUPD",
                6,
                at,
                f"{NUMBER}::280:{BLZ}+{IBAN}+{LOGIN}+1+EUR+Invented Owner++Invented account"
                "++HKSAL:1+HKSPA:1+HKKAZ:1+HKWPD:1+HKWDU:1",
            ),
        ]
        tan = position(request, "HKTAN")
        if sync := position(request, "HKSYN"):
            parts += [
                ("HIRMS", 2, tan, "3076::Keine starke Authentifizierung noetig."),
                ("HISYN", 4, sync, "INVENTEDSYSTEM"),
            ]
        elif self.status_requests or not self.approval_at_login:
            parts.append(("HIRMS", 2, tan, "3076::Keine starke Authentifizierung noetig."))
        else:
            parts += [
                ("HIRMS", 2, tan, "0030::Freigabe in der App.+3955::Anderer Kanal."),
                ("HITAN", 7, tan, "4++INVENTED-ORDER+Bitte in der App freigeben."),
            ]
        return segments(*parts)


async def attempt(work: Path, bank: Bank, password: str = PASSWORD, **read: str):
    tunnels: list[tuple[str, bool]] = []
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(work / "bank.pem")
    server = await asyncio.start_server(bank.serve, "127.0.0.1", 0, ssl=context)
    bank_port = server.sockets[0].getsockname()[1]

    async def proxy(reader, writer):
        try:
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
                given = re.search(r"^proxy-authorization: *(.*?)\r$", head, re.I | re.M)
                allowed = bool(given) and given[1] == EXPECTED
                tunnels.append((head.split("\r\n")[0], allowed))
                if allowed:
                    break
                writer.write(
                    b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                    b'Proxy-Authenticate: Basic realm="route"\r\nContent-Length: 0\r\n\r\n'
                )
                await writer.drain()
            up_reader, up_writer = await asyncio.open_connection("127.0.0.1", bank_port)
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await asyncio.gather(pump(reader, up_writer), pump(up_reader, writer))
        except (asyncio.IncompleteReadError, ConnectionError):
            writer.close()

    gateway = await asyncio.start_server(proxy, "127.0.0.1", 0)
    address = f"127.0.0.1:{gateway.sockets[0].getsockname()[1]}"
    url = f"https://{BANK}/fints"
    route = proxy_fields(
        {"HTTPS_PROXY": f"http://{quote(USER, safe='')}:{quote(password, safe='')}@{address}"}, url
    )
    with tempfile.TemporaryDirectory(dir=work) as cache:
        fields = {
            "operation": "accounts",
            "pin": PIN,
            "product_id": "EXAMPLE000000000000000001",
            "version": "0.2.0-rc1",
            "blz": BLZ,
            "url": url,
            "user_id": LOGIN,
            "tan_method": "920",
            "cache": str(Path(cache) / "parameters.properties"),
        } | read
        bridge = await bridge_module.Bridge.start(fields | route)
        answer = await bridge.receive()
        approvals = 0
        while answer["status"] == "approval_needed":
            approvals += 1
            answer = await bridge.resume()
    server.close()
    gateway.close()
    assert tunnels, f"the bridge never reached the proxy: {answer}"
    assert {line for line, _ in tunnels} == {f"CONNECT {BANK}:443 HTTP/1.1"}, tunnels
    # Java itself redacts free text; Python does so again for the whole answer.
    assert PASSWORD not in str(answer) and PIN not in str(answer)
    return answer, [allowed for _, allowed in tunnels], approvals


async def main() -> None:
    work = Path(sys.argv[1])
    bridge_module.RUNTIME = work
    java = certificate(work)
    bridge_module.shutil = SimpleNamespace(which=lambda _: str(java))

    bank = Bank(reject_login("9942"))
    answer, tunnels, _ = await attempt(work, bank, "wrong")
    assert not any(tunnels) and not bank.messages, "a refused route carried traffic"
    assert answer["status"] == "bank_error" and answer["error_class"], answer

    # A wrong PIN, and an access the bank has locked.
    for code in ("9942", "9930"):
        bank = Bank(reject_login(code))
        answer, tunnels, _ = await attempt(work, bank)
        assert any(tunnels), "the proxy never got the credentials"
        assert answer["status"] == "authentication_failed", answer
        assert len(bank.messages) == 1, "a rejected PIN was sent again"
    # HKVVB carries the registration and the version, at most five characters.
    assert "+EXAMPLE000000000000000001+0.2.0'" in bank.messages[0]

    bank = Bank(Accounts())
    answer, _, approvals = await attempt(work, bank)
    assert answer["status"] == "ok", answer
    assert approvals == 2, f"{approvals} approval rounds"
    (row,) = answer["rows"]
    assert (row["iban"], row["number"], row["balance"]) == (IBAN, NUMBER, "24.5"), row
    assert not (answer["warnings"] or answer["warning_codes"] or answer["balance_unavailable"])
    account_id = row["account_id"]

    async def read(operation: str) -> tuple[list[dict], str]:
        bank = Bank(Accounts(approval=False))
        answer, _, approvals = await attempt(
            work,
            bank,
            operation=operation,
            account_id=account_id,
            start="2026-12-01",
            end="2026-12-10",
        )
        assert answer["status"] == "ok" and approvals == 0, answer
        assert not (answer["warnings"] or answer["warning_codes"]), answer
        rows = [
            ROW_TYPES[operation].model_validate(row).model_dump(mode="json")
            for row in answer["rows"]
        ]
        return rows, "".join(bank.messages)

    rows, sent = await read("transactions")
    # Both pages, in the period asked for.
    assert [(r["date"], r["amount"], r["reference"]) for r in rows] == [
        ("2026-12-09", 20.0, "INVENTED-A"),
        ("2026-12-10", 5.0, "INVENTED-B"),
    ], rows
    assert "+20261201+20261210" in sent and "[redacted]" in str(rows)
    (row,), _ = await read("holdings")
    assert (row["isin"], row["quantity"], row["price"], row["currency"]) == (
        "DE000EXMPA02",
        12.0,
        125.0,
        "EUR",
    ), row
    (row,), sent = await read("depot_transactions")
    assert (row["reference"], row["type"], row["quantity"], row["amount"], row["date"]) == (
        "INVENTED-1",
        "buy",
        2.0,
        250.0,
        "2026-12-10",
    ), row
    assert "+20261201+20261210" in sent
    print("OK: login, app approval and all four reads through an authenticated proxy route")


asyncio.run(main())
