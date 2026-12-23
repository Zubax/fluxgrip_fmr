"""FluxGrip Cyphal 1.1 interface backed by the Cynic CLI."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import shutil
from collections.abc import Sequence
from pathlib import Path

DEMAG_VALUE_COUNT = 64


@dataclasses.dataclass(frozen=True)
class FluxGripConfig:
    controller_node_id: int = 1  # Legacy argument. Cynic manages the local node ID.
    target_node_id: int | None = None
    command_subject_id: int = 33172
    feedback_subject_id: int = 26189
    bitrate: int = 1_000_000
    can_iface: str | None = None
    can_iface_index: int = 0
    node_name: str = "com.zubax.fluxgrip"


def normalize_demag_values(values: Sequence[int]) -> list[int]:
    if len(values) != DEMAG_VALUE_COUNT:
        raise ValueError("Demag sequence must contain exactly 64 values")
    result = [int(v) for v in values]
    if any(not -128 <= v <= 127 for v in result):
        raise ValueError("Config.ds requires signed 8-bit values (-128 to 127)")
    return result


def resolve_can_iface(can_iface: str | None, can_iface_index: int) -> str:
    if can_iface:
        return can_iface.removeprefix("socketcan:").removeprefix("slcan:")
    name = f"slcan{can_iface_index}"
    if Path("/sys/class/net", name).exists():
        return name
    adapters = sorted(Path("/dev/serial/by-id").glob("usb-*Zubax*Babel*"))
    if not 0 <= can_iface_index < len(adapters):
        raise RuntimeError(f"No {name} or matching Zubax Babel adapter")
    return str(adapters[can_iface_index])


class FluxGripInterface:
    def __init__(self, config: FluxGripConfig | None = None) -> None:
        self.config = config or FluxGripConfig()
        self.root = Path(os.environ.get("FLUXGRIP_CYNIC", "~/fluxgrip_cynic")).expanduser()
        self.dsdl = self.root / "lib/zubax_dsdl/zubax/fluxgrip"
        local = self.root / ".venv/bin/cn"
        self.cn = str(local) if local.exists() else shutil.which("cn")
        self.topic = ""
        self.remote = None

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, *exc):
        self.close()

    def close(self):
        self.topic = ""
        self.remote = None

    async def _run(self, action, *args, stream=False, timeout=8):
        if not self.cn or not self.root.is_dir():
            raise RuntimeError(f"Install Cynic and set FLUXGRIP_CYNIC (currently {self.root})")
        proc = await asyncio.create_subprocess_exec(
            self.cn, action, "--can", self.iface, "--bitrate", str(self.config.bitrate), *args,
            cwd=self.root, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(timeout):
                if stream:
                    line = await proc.stdout.readline()
                    if line:
                        return [json.loads(line)]
                out, err = await proc.communicate()
                if proc.returncode or stream:
                    raise RuntimeError(f"cn {action} failed: {err.decode().strip()} {out.decode().strip()}")
                return [json.loads(line) for line in out.splitlines() if line.strip()]
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()

    async def _discover(self):
        topics = await self._run("ls", "-t", "2")
        names = {t["name"] for t in topics}
        devices = [n for n in names if n.startswith(self.config.node_name + "/")
                   and n.endswith("/zubax.manage")]
        if len(devices) != 1:
            raise RuntimeError(f"Expected one FluxGrip on {self.iface}, found {devices}")
        expected = {"feedback": self.config.feedback_subject_id, "command.i8": self.config.command_subject_id}
        actual = {t["name"]: t["subject"] for t in topics}
        if any(actual.get(k) != v for k, v in expected.items()):
            raise RuntimeError(f"Missing or unexpected FluxGrip topics: {actual}")
        return devices[0]

    async def _request(self, payload, expected):
        rows = await self._run("req", "-t", "2", "--io", str(self.dsdl / "Manage.0.1.dsdl"),
                               self.topic, "--", json.dumps(payload))
        if len(rows) != 1 or not set(rows[0]).intersection([expected] if isinstance(expected, str) else expected):
            raise RuntimeError(f"Unexpected FluxGrip response: {rows}")
        return rows[0]

    async def _identify(self):
        reply = await self._request({"get_info": {}}, "info")
        info = reply["info"]
        if f"{info['product_name']}/{info['unique_id']:016x}/zubax.manage" != self.topic:
            raise RuntimeError("FluxGrip identity mismatch")
        remote = reply["_meta_"]["remote"]
        if self.config.target_node_id not in (None, remote):
            raise RuntimeError(f"Unexpected FluxGrip node ID {remote}")
        self.remote = remote

    async def start(self):
        if self.remote is not None:
            return
        self.iface = resolve_can_iface(self.config.can_iface, self.config.can_iface_index)
        self.topic = await self._discover()
        await self._identify()

    async def feedback(self):
        if self.remote is None:
            raise RuntimeError("FluxGrip is not connected")
        row, = await self._run("sub", "-o", str(self.dsdl / "Feedback.1.1.dsdl"), "feedback", stream=True)
        if row["_meta_"]["remote"] != self.remote:
            raise RuntimeError("Feedback came from another node")
        return row

    async def magnetize(self, *, timeout_s=10.0):
        await self._command_and_wait(True, timeout_s)

    async def force_magnetize(self, *, timeout_s=10.0):
        """Repeat magnetization while already on and verify the new cycle."""
        async with asyncio.timeout(timeout_s):
            before = await self.feedback()
            if before["error_code"] or before["state"] != 2:
                raise RuntimeError(f"FluxGrip is not ready for forced magnetization: {before}")
            cycles = before["cycles_on_off"][0]
            await self._run("pub", "-t", "3", "command.i8", "--", r"\x02")
            while True:
                msg = await self.feedback()
                if msg["error_code"] or msg["state"] not in (1, 2):
                    raise RuntimeError(f"Unexpected state during forced magnetization: {msg}")
                # The counter increments at cycle start. Wait for completion as well.
                if msg["cycles_on_off"][0] == (cycles + 1) % (1 << 24) and msg["state"] == 2:
                    return

    async def demagnetize(self, *, timeout_s=60.0):
        await self._command_and_wait(False, timeout_s)

    async def _command_and_wait(self, on, timeout_s):
        async with asyncio.timeout(timeout_s):
            sent = False
            while True:
                msg = await self.feedback()
                if msg["error_code"] or msg["state"] == -4:
                    raise RuntimeError(f"FluxGrip fault: {msg}")
                if msg["state"] == (2 if on else -2) and msg["magnetized"] == on and not msg["remagnetization"]:
                    return
                if not sent:
                    await self._run("pub", "-t", "3", "command.i8", "--", r"\x01" if on else r"\x00")
                    sent = True

    async def configuration(self):
        return (await self._request({"configure": []}, "config"))["config"]

    async def set_demag_values(self, values):
        ds = normalize_demag_values(values)
        config = await self.configuration()
        if config["version"] != 2:
            raise RuntimeError("Unsupported FluxGrip configuration version")
        config["ds"] = ds
        await self._request({"configure": [config]}, ("config", "success"))
        await self.restart()
        if await self.configuration() != config:
            raise RuntimeError("FluxGrip configuration readback mismatch")

    async def restart(self, *, allocate=False):
        await self._restart(False)

    async def factory_reset(self):
        await self._restart(True)

    async def _restart(self, factory):
        await self._request({"restart": factory}, "success")
        self.remote = None
        async with asyncio.timeout(60):
            while True:
                await asyncio.sleep(2)
                try:
                    discovered = await self._discover()
                except RuntimeError:
                    continue  # Topic advertisements may be absent while booting.
                if discovered != self.topic:
                    raise RuntimeError("FluxGrip changed after restart")
                await self._identify()
                return
