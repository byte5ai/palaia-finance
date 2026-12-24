#!/usr/bin/env python3
"""Fetch pinned Maven artifacts and make hbci4java incapable of sending payments.

No Maven/Gradle plugins, dependency resolution or arbitrary upstream build scripts.
The original is never copied into the runtime image. Reproducible modifications
are filtering only; see NOTICE.md for the LGPL source/replacement information.
"""

import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

JOBS = {
    "HBCIJob",
    "HBCIJobImpl",
    "AbstractSEPAGV",
    "GVSEPAInfo",
    "GVSaldoReq",
    "GVKUmsAll",
    "GVKUmsAllCamt",
    "GVWPDepotList",
    "GVWPDepotUms",
    "GVTAN2Step",
    "GVVoP",
    "SepaUtil",
}
OUTGOING = {
    "HKEND",
    "HKIDN",
    "HKVVB",
    "HKSYN",
    "HKTAN",
    "HKTAB",
    "HKSPA",
    "HKSAL",
    "HKKAZ",
    "HKCAZ",
    "HKWPD",
    "HKWDU",
}


def syntax(data: bytes) -> bytes:
    root = ET.fromstring(data)  # noqa: S314 - checksum-verified upstream syntax
    removed = set()
    for parent in root.iter():
        for node in list(parent):
            if node.tag != "SEGdef":
                continue
            code = node.find("value[@path='SegHead.code']")
            if code is not None and (code.text or "").startswith("HK"):
                if code.text not in OUTGOING:
                    removed.add(node.attrib["id"])
                    parent.remove(node)
    for parent in root.iter():
        for node in list(parent):
            if node.tag == "SEG" and node.get("type") in removed:
                parent.remove(node)
            if node.tag == "MSGdef" and node.get("id", "").removesuffix("Res") in {
                "FirstKeyReq",
                "ChangeKeys",
                "LockKeys",
                "SendKeys",
            }:
                parent.remove(node)
    # hbci4java uses DOM getElementById; the internal DTD defines the ID
    # attributes and defaults and must survive the filtering.
    header = data[: data.index(b"<hbci>")]
    return header + ET.tostring(root, encoding="utf-8")


def minimize(source: Path, target: Path) -> None:
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            if name.endswith("/"):
                continue
            if name.startswith("org/kapott/hbci/examples/"):
                continue
            if name.startswith("org/kapott/hbci/GV/") and name.endswith(".class"):
                base = name.rsplit("/", 1)[-1].split("$")[0].removesuffix(".class")
                if "/generators/" in name:
                    if base not in {"ISEPAGenerator", "SEPAGeneratorFactory"}:
                        continue
                elif "/parsers/" in name:
                    if "Pain" in base:
                        continue
                elif base not in JOBS:
                    continue
            if "pain_" in name or re.search(r"pain[./]", name, re.I):
                continue
            # Only FinTS 3.0; older protocols never reach the runtime.
            if re.fullmatch(r"hbci-\d+\.xml", name) and name != "hbci-300.xml":
                continue
            data = src.read(name)
            if name == "hbci-300.xml":
                data = syntax(data)
            dst.writestr(name, data)


CENTRAL = "https://repo.maven.apache.org/maven2/"
#: Google's public mirror of Maven Central; the pinned checksum decides either way.
MIRROR = "https://maven-central.storage-download.googleapis.com/maven2/"


def download(url: str) -> bytes:
    """Maven Central throttles shared build hosts (429); then the mirror answers."""
    sources = [url, url.replace(CENTRAL, MIRROR)]
    for wait in (5, 30, None):
        for source in sources:
            try:
                with urllib.request.urlopen(source, timeout=60) as response:  # noqa: S310 - pinned HTTPS
                    return response.read()
            except urllib.error.HTTPError as exc:
                if exc.code != 429 and exc.code < 500:
                    raise
                failure = exc
        if wait is not None:
            time.sleep(wait)
    raise failure


def main() -> None:
    target = Path(sys.argv[1])
    target.mkdir(parents=True, exist_ok=True)
    for item in json.loads(Path(__file__).with_name("dependencies.json").read_text()):
        url = item["url"]
        data = download(url)
        if hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise SystemExit("Maven artifact checksum mismatch")
        name = url.rsplit("/", 1)[-1]
        if name.startswith("hbci4j-core-"):
            # Never put the unfiltered artifact in a runtime layer.
            import tempfile

            with tempfile.TemporaryDirectory() as scratch:
                original = Path(scratch) / name
                original.write_bytes(data)
                minimize(original, target / "hbci4j-readonly.jar")
        else:
            (target / name).write_bytes(data)


if __name__ == "__main__":
    main()
