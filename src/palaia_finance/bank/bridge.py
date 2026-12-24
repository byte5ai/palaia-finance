"""Bounded private stdin/stdout protocol. No shell, inherited secrets or raw stderr."""

from __future__ import annotations

import asyncio
import base64
import os
import shutil
from pathlib import Path

RUNTIME = Path("/opt/palaia-bank")
MAX_PENDING = 2
TIMEOUT = 120
APPROVAL_TTL = 600
STATUSES = {
    "ok",
    "approval_needed",
    "registration_rejected",
    "authentication_failed",
    "approval_unsupported",
    "tan_method_missing",
    "tan_media_missing",
    "not_supported",
    "too_many_rows",
    "bank_error",
}


class BridgeError(Exception):
    """A status or a safe message; ``error_class`` names the cause, never its text."""

    def __init__(self, message: str, error_class: str | None = None):
        super().__init__(message)
        self.error_class = error_class


def approval_wait(event: dict) -> int:
    """Seconds the bank asks to wait before the next status request."""
    return max(0, min(APPROVAL_TTL, int(event.get("retry_after_seconds") or 0)))


class Bridge:
    def __init__(self, process: asyncio.subprocess.Process):
        self.process = process
        self.expiry: asyncio.TimerHandle | None = None
        self.busy = False

    @classmethod
    async def start(cls, fields: dict[str, str]) -> Bridge:
        java = shutil.which("java")
        if not java or not (RUNTIME / "classes").is_dir():
            raise BridgeError("bridge_unavailable")
        # Explicit environment: BANK_PINS and all other service secrets stay in Python.
        env = {k: os.environ[k] for k in ("PATH", "LANG") if k in os.environ}
        process = await asyncio.create_subprocess_exec(
            java,
            "-Xmx128m",
            "-XX:ActiveProcessorCount=2",
            "-XX:+DisableAttachMechanism",
            "-XX:-UsePerfData",
            "-XX:ErrorFile=/dev/null",
            "-XX:-HeapDumpOnOutOfMemoryError",
            "-XX:-CreateCoredumpOnCrash",
            "-Xlog:disable",
            # Java refuses Basic credentials for an HTTPS tunnel by default; the
            # credentials of palaia's route gateway are exactly that.
            "-Djdk.http.auth.tunneling.disabledSchemes=",
            "-cp",
            f"{RUNTIME}/classes:{RUNTIME}/lib/*",
            "ai.palaia.finance.FinanceBridge",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            limit=8 * 1024 * 1024,
        )
        bridge = cls(process)
        try:
            message = "".join(
                f"{k}={base64.b64encode(v.encode()).decode()}\n" for k, v in fields.items()
            )
            process.stdin.write((message + "\n").encode())
            await process.stdin.drain()
        except BaseException:
            await bridge.close()
            raise
        return bridge

    async def receive(self) -> dict:
        import json

        try:
            try:
                line = await asyncio.wait_for(self.process.stdout.readline(), TIMEOUT)
            except ValueError:
                # The answer exceeds the pipe's line limit.
                event = {"status": "too_many_rows"}
            else:
                event = json.loads(line)
            if not isinstance(event, dict) or event.get("status") not in STATUSES:
                raise ValueError()
            if event["status"] == "approval_needed":
                self.expiry = asyncio.get_running_loop().call_later(
                    # The bank's own waiting time does not eat into the owner's.
                    approval_wait(event) + APPROVAL_TTL,
                    self.expire,
                )
            else:
                await self.close()
            return event
        except asyncio.CancelledError:
            await self.close()
            raise
        except Exception as exc:
            await self.close()
            raise BridgeError("bridge_error", type(exc).__name__) from None

    def expire(self) -> None:
        if self.process.returncode is None:
            self.process.kill()
        # Reap even when no more tool calls arrive.
        asyncio.create_task(self.process.wait())

    async def resume(self) -> dict:
        if self.busy or self.process.returncode is not None:
            raise BridgeError("approval_expired")
        self.busy = True
        if self.expiry:
            self.expiry.cancel()
        try:
            self.process.stdin.write(b"continue\n")
            await self.process.stdin.drain()
            return await self.receive()
        finally:
            self.busy = False

    async def close(self) -> None:
        if self.expiry:
            self.expiry.cancel()
        if self.process.returncode is None:
            self.process.kill()
        await self.process.wait()
