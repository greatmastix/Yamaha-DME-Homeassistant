"""A simulated DME that speaks the remote control protocol over asyncio streams."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field


@dataclass
class FakeDme:
    """Minimal DME simulator.

    ``params`` maps index -> raw value for the dB / generic method,
    ``curves`` maps index -> curve position for curve table faders.
    """

    params: dict[int, int] = field(default_factory=dict)
    curves: dict[int, int] = field(default_factory=dict)
    meters: dict[int, list[int]] = field(default_factory=dict)
    scenes: dict[int, str] = field(default_factory=dict)
    current_scene: int = 0
    silent: bool = False  # simulate a powered-off DME
    ignore_next: int = 0  # simulate commands dropped during scene recall
    received: list[str] = field(default_factory=list)
    reader: asyncio.StreamReader | None = None
    closed: bool = False

    async def connect(self) -> tuple[asyncio.StreamReader, FakeWriter]:
        """Connection factory for DmeClient."""
        self.reader = asyncio.StreamReader()
        self.closed = False
        return self.reader, FakeWriter(self)

    def send(self, line: str) -> None:
        """Send an unsolicited line to the controller."""
        assert self.reader is not None
        self.reader.feed_data((line + "\n").encode())

    def disconnect(self) -> None:
        """Simulate the transport going away."""
        if self.reader is not None:
            self.reader.feed_eof()

    def handle(self, line: str) -> None:
        """React to a line from the controller."""
        self.received.append(line)
        if self.silent:
            return
        if self.ignore_next:
            self.ignore_next -= 1
            return
        cmd, *args = line.split()
        reply = getattr(self, f"_cmd_{cmd.lower()}", None)
        if reply is None:
            self.send(f"{cmd} ERR")
            return
        for out in reply(args):
            self.send(out)

    # --- commands ---------------------------------------------------------

    def _cmd_spr(self, args: list[str]) -> list[str]:
        idx, val = int(args[1]), int(args[2])
        if idx not in self.params:
            return ["SPR ERR"]
        self.params[idx] = val
        return ["SPR OK", f"PRM 0 {idx} {val}"]

    def _cmd_svl(self, args: list[str]) -> list[str]:
        idx, val = int(args[1]), int(args[2])
        if idx not in self.curves:
            return ["SVL ERR"]
        self.curves[idx] = max(0, min(1023, val))
        return ["SVL OK", f"VOL 0 {idx} {self.curves[idx]}"]

    def _cmd_gpr(self, args: list[str]) -> list[str]:
        idx = int(args[1])
        if idx not in self.params:
            return ["GPR ERR"]
        return ["GPR OK", f"PRM 0 {idx} {self.params[idx]}"]

    def _cmd_gvl(self, args: list[str]) -> list[str]:
        idx = int(args[1])
        if idx not in self.curves:
            return ["GVL ERR"]
        return ["GVL OK", f"VOL 0 {idx} {self.curves[idx]}"]

    def _cmd_rsc(self, args: list[str]) -> list[str]:
        scene = int(args[1])
        if scene not in self.scenes:
            return ["RSC ERR"]
        self.current_scene = scene
        return ["RSC OK", f"SCN 0 {scene}"]

    def _cmd_gcs(self, args: list[str]) -> list[str]:
        return ["GCS OK", f"CSN 0 {self.current_scene}"]

    def _cmd_gsn(self, args: list[str]) -> list[str]:
        scene = int(args[1])
        if not 1 <= scene <= 999:
            return ["GSN ERR"]
        # Use the spec example format (no reserved 0).
        return ["GSN OK", f"SNM {scene} {self.scenes.get(scene, '')}"]

    def _cmd_smc(self, args: list[str]) -> list[str]:
        return ["SMC OK"]

    def _cmd_gcmt(self, args: list[str]) -> list[str]:
        idx = int(args[1])
        if idx not in self.meters:
            return ["GCMT ERR"]
        return ["GCMT OK", self.meter_line(idx)]

    def _cmd_qcmt(self, args: list[str]) -> list[str]:
        return ["QCMT OK"]

    def meter_line(self, idx: int) -> str:
        """Return an MTR line for a meter index."""
        values = " ".join(str(v) for v in self.meters[idx])
        return f"MTR 0 {idx} CUR {values} HOLD {values}"


class FakeWriter:
    """Writer half handed to the client."""

    def __init__(self, dme: FakeDme) -> None:
        """Initialize."""
        self._dme = dme
        self._buffer = b""

    def write(self, data: bytes) -> None:
        """Receive bytes from the client."""
        self._buffer += data
        while b"\n" in self._buffer:
            line, self._buffer = self._buffer.split(b"\n", 1)
            # Reply asynchronously like a real device would.
            asyncio.get_running_loop().call_soon(self._dme.handle, line.decode())

    async def drain(self) -> None:
        """Nothing to flush."""

    def close(self) -> None:
        """Close."""
        self._dme.closed = True

    async def wait_closed(self) -> None:
        """Nothing to wait for."""
