"""Pure-Python helpers for the Yamaha DME remote control protocol (V3.1).

Nothing in this module depends on Home Assistant so it can be unit tested in
isolation. Reference: "DME Remote Control Protocol Specifications V3.1".

Wire format: ASCII, fields separated by spaces, every line terminated by LF.
Fixed serial settings: 38400 baud, 8N1, no flow control.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

BAUDRATE = 38400
TERMINATOR = b"\n"

# Raw protocol value used for -Inf dB (dB method and level meters).
NEG_INF_RAW = -13801
# Level meter value signalling "Over" (and "threshold exceeded" for the Audio Detector).
METER_OVER_RAW = 1

MIN_INDEX = 1
MAX_INDEX = 256

CURVE_MAX_POSITION = 1023

# Notification kinds sent by the DME (unsolicited or as the second line of an ACK).
NOTIFY_PRM = "PRM"  # parameter (non fader, or fader using the dB method)
NOTIFY_VOL = "VOL"  # fader using the curve table method
NOTIFY_SCN = "SCN"  # scene recalled
NOTIFY_CSN = "CSN"  # current scene number (answer to GCS)
NOTIFY_SNM = "SNM"  # scene name (answer to GSN)
NOTIFY_MTR = "MTR"  # level meter
NOTIFY_MUTE = "MUTE"  # global mute

NOTIFICATIONS = frozenset(
    {NOTIFY_PRM, NOTIFY_VOL, NOTIFY_SCN, NOTIFY_CSN, NOTIFY_SNM, NOTIFY_MTR, NOTIFY_MUTE}
)

_ACK_RE = re.compile(r"^([A-Z]+)\s+(OK|ERR)\s*$")


class DmeProtocolError(Exception):
    """Raised for lines that cannot be parsed."""


@dataclass(frozen=True, slots=True)
class Ack:
    """First line of a reply: ``<CMD> OK`` or ``<CMD> ERR``."""

    command: str
    ok: bool


@dataclass(frozen=True, slots=True)
class Notification:
    """A data line sent by the DME (PRM, VOL, SCN, CSN, SNM, MTR, MUTE)."""

    kind: str
    raw: str
    index: int | None = None
    value: float | None = None
    scene: int | None = None
    name: str | None = None
    mute: bool | None = None
    current: tuple[int, ...] = field(default_factory=tuple)
    hold: tuple[int, ...] = field(default_factory=tuple)

    @property
    def key(self) -> tuple[str, int | None]:
        """Key used to match this notification to a pending request."""
        if self.kind in (NOTIFY_PRM, NOTIFY_VOL, NOTIFY_MTR):
            return (self.kind, self.index)
        if self.kind == NOTIFY_SNM:
            return (self.kind, self.scene)
        return (self.kind, None)


def _int(token: str) -> int:
    try:
        return int(token)
    except ValueError as err:
        raise DmeProtocolError(f"Expected an integer, got {token!r}") from err


def _number(token: str) -> float:
    """Parse a parameter value; non-dB parameters may be sent as "2000.000000"."""
    try:
        value = float(token)
    except ValueError as err:
        raise DmeProtocolError(f"Expected a number, got {token!r}") from err
    return int(value) if value.is_integer() else value


def _strip_reserved(tokens: list[str], expected_after: int) -> list[str]:
    """Drop the reserved leading "0" option if it is present.

    The spec always shows a reserved "0" as the first option, but at least one
    example (SNM) omits it. When the number of remaining tokens is ambiguous we
    rely on ``expected_after``: the minimum number of tokens that follow the
    reserved field.
    """
    if tokens and tokens[0] == "0" and len(tokens) > expected_after:
        return tokens[1:]
    return tokens


def parse_line(line: str) -> Ack | Notification | None:
    """Parse one line received from the DME.

    Returns ``None`` for empty lines. Raises :class:`DmeProtocolError` for
    lines that look like a notification but are malformed. Unknown lines are
    returned as ``None`` as well (for example an ECHO of our own command).
    """
    line = line.strip("\r\n\x00 ")
    if not line:
        return None

    if (match := _ACK_RE.match(line)) is not None:
        return Ack(command=match.group(1), ok=match.group(2) == "OK")

    tokens = line.split()
    kind = tokens[0]
    if kind not in NOTIFICATIONS:
        return None
    args = tokens[1:]

    if kind in (NOTIFY_PRM, NOTIFY_VOL):
        args = _strip_reserved(args, 2)
        if len(args) < 2:
            raise DmeProtocolError(f"Malformed {kind}: {line!r}")
        return Notification(kind, line, index=_int(args[0]), value=_number(args[1]))

    if kind in (NOTIFY_SCN, NOTIFY_CSN):
        args = _strip_reserved(args, 1)
        if not args:
            raise DmeProtocolError(f"Malformed {kind}: {line!r}")
        return Notification(kind, line, scene=_int(args[0]))

    if kind == NOTIFY_MUTE:
        args = _strip_reserved(args, 1)
        if not args or args[0] not in ("ON", "OFF"):
            raise DmeProtocolError(f"Malformed MUTE: {line!r}")
        return Notification(kind, line, mute=args[0] == "ON")

    if kind == NOTIFY_SNM:
        return _parse_snm(line)

    # MTR [0] <index> CUR <ch...> HOLD <ch...>
    if "CUR" not in args:
        raise DmeProtocolError(f"Malformed MTR: {line!r}")
    cur_pos = args.index("CUR")
    head = _strip_reserved(args[:cur_pos], 1)
    if not head:
        raise DmeProtocolError(f"Malformed MTR: {line!r}")
    rest = args[cur_pos + 1 :]
    if "HOLD" in rest:
        hold_pos = rest.index("HOLD")
        current, hold = rest[:hold_pos], rest[hold_pos + 1 :]
    else:
        current, hold = rest, []
    return Notification(
        kind,
        line,
        index=_int(head[0]),
        current=tuple(_int(v) for v in current),
        hold=tuple(_int(v) for v in hold),
    )


_SNM_WITH_RESERVED = re.compile(r"^SNM\s+0\s+(\d+)(?:\s(.*))?$")
_SNM_PLAIN = re.compile(r"^SNM\s+(\d+)(?:\s(.*))?$")


def _parse_snm(line: str) -> Notification:
    """Parse a scene name line.

    The spec's table says ``SNM 0 <scene> <name>`` while its example shows
    ``SNM 4 Scene 004``. Scene numbers start at 1, so a leading ``0`` followed by
    a number can only be the reserved field.
    """
    match = _SNM_WITH_RESERVED.match(line)
    if match is None or int(match.group(1)) == 0:
        match = _SNM_PLAIN.match(line)
    if match is None:
        raise DmeProtocolError(f"Malformed SNM: {line!r}")
    name = (match.group(2) or "").strip()
    return Notification(NOTIFY_SNM, line, scene=int(match.group(1)), name=name)


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Command:
    """A command for the DME plus the data line expected after ``OK``."""

    name: str
    args: tuple[str, ...]
    # Key of the notification that completes the reply, or None for one-line replies.
    reply_key: tuple[str, int | None] | None

    def encode(self) -> bytes:
        """Return the bytes to write to the wire."""
        return (" ".join((self.name, *self.args)) + "\n").encode("ascii")

    def __str__(self) -> str:
        return " ".join((self.name, *self.args))


def _check_index(index: int) -> None:
    if not MIN_INDEX <= index <= MAX_INDEX:
        raise ValueError(f"Index must be {MIN_INDEX}-{MAX_INDEX}, got {index}")


def set_parameter(index: int, value: int, *, curve: bool = False) -> Command:
    """SPR (dB / generic parameter) or SVL (curve table fader)."""
    _check_index(index)
    if curve:
        return Command("SVL", ("0", str(index), str(value)), (NOTIFY_VOL, index))
    return Command("SPR", ("0", str(index), str(value)), (NOTIFY_PRM, index))


def set_parameter_relative(index: int, delta: int, *, curve: bool = False) -> Command:
    """RSPR / RSVL."""
    _check_index(index)
    if curve:
        return Command("RSVL", ("0", str(index), str(delta)), (NOTIFY_VOL, index))
    return Command("RSPR", ("0", str(index), str(delta)), (NOTIFY_PRM, index))


def get_parameter(index: int, *, curve: bool = False) -> Command:
    """GPR / GVL."""
    _check_index(index)
    if curve:
        return Command("GVL", ("0", str(index)), (NOTIFY_VOL, index))
    return Command("GPR", ("0", str(index)), (NOTIFY_PRM, index))


def recall_scene(scene: int) -> Command:
    """RSC."""
    if not 1 <= scene <= 999:
        raise ValueError(f"Scene must be 1-999, got {scene}")
    return Command("RSC", ("0", str(scene)), (NOTIFY_SCN, None))


def recall_scene_relative(delta: int) -> Command:
    """RRSC."""
    return Command("RRSC", ("0", str(delta)), (NOTIFY_SCN, None))


def get_current_scene() -> Command:
    """GCS."""
    return Command("GCS", ("0",), (NOTIFY_CSN, None))


def get_scene_name(scene: int) -> Command:
    """GSN."""
    return Command("GSN", ("0", str(scene)), (NOTIFY_SNM, scene))


def get_meter(index: int, meter: int = 0) -> Command:
    """GMT (meter 0 = all channels)."""
    _check_index(index)
    return Command("GMT", ("0", str(index), str(meter)), (NOTIFY_MTR, index))


def start_cyclic_meter(index: int, meter: int = 0) -> Command:
    """GCMT."""
    _check_index(index)
    return Command("GCMT", ("0", str(index), str(meter)), (NOTIFY_MTR, index))


def stop_cyclic_meter(index: int) -> Command:
    """QCMT (meter number must always be 0)."""
    _check_index(index)
    return Command("QCMT", ("0", str(index), "0"), None)


def set_meter_cycle(milliseconds: int) -> Command:
    """SMC (minimum 50 ms per the spec)."""
    return Command("SMC", ("0", str(max(50, milliseconds))), None)


def raw_command(text: str) -> Command:
    """Arbitrary command; reply is considered complete after OK/ERR."""
    text = text.strip()
    if not text or not text.isascii() or "\n" in text:
        raise ValueError("Raw command must be a single ASCII line")
    name, *args = text.split()
    return Command(name.upper(), tuple(args), None)


# --------------------------------------------------------------------------
# Value conversion
# --------------------------------------------------------------------------


def _build_curve(segments: list[tuple[int, int, int, int]]) -> tuple[int, ...]:
    """Build a 1024 entry curve in centi-dB from (first, last, start_cdb, step_cdb)."""
    table = [NEG_INF_RAW] * (CURVE_MAX_POSITION + 1)
    for first, last, start, step in segments:
        for pos in range(first, last + 1):
            table[pos] = start + (pos - first) * step
    return tuple(table)


# Appendix "A Fader Table of -inf to 0 dB" (values in 1/100 dB).
CURVE_0DB: tuple[int, ...] = _build_curve(
    [
        (1, 1, -13800, 0),
        (2, 3, -13600, 200),
        (4, 35, -13300, 100),
        (36, 83, -10150, 50),
        (84, 223, -7780, 20),
        (224, 423, -4990, 10),
        (424, 1023, -2995, 5),
    ]
)

# Appendix "A Fader Table of -inf to 10 dB" (values in 1/100 dB).
CURVE_10DB: tuple[int, ...] = _build_curve(
    [
        (1, 1, -13800, 0),
        (2, 15, -13500, 300),
        (16, 33, -9500, 100),
        (34, 223, -7780, 20),
        (224, 423, -3990, 10),
        (424, 1023, -1995, 5),
    ]
)


def curve_table(max_db: float) -> tuple[int, ...]:
    """Return the curve table for a fader whose maximum is 0 dB or 10 dB."""
    return CURVE_10DB if max_db > 5 else CURVE_0DB


def curve_position_to_db(position: int, max_db: float) -> float:
    """Convert a curve table position (0-1023) to dB (-inf as NEG_INF_RAW/100)."""
    position = max(0, min(CURVE_MAX_POSITION, position))
    return curve_table(max_db)[position] / 100


def db_to_curve_position(db: float, max_db: float) -> int:
    """Return the curve position whose dB value is closest to ``db``."""
    table = curve_table(max_db)
    target = round(db * 100)
    if target <= NEG_INF_RAW:
        return 0
    # Table is monotonic; a linear scan over 1024 ints is cheap and simple.
    best = 1
    best_diff = abs(table[1] - target)
    for pos in range(2, CURVE_MAX_POSITION + 1):
        diff = abs(table[pos] - target)
        if diff < best_diff:
            best, best_diff = pos, diff
        elif table[pos] > target:
            break
    return best


def meter_to_db(raw: int) -> float | None:
    """Convert a meter value to dB. Returns None for -Inf."""
    if raw <= NEG_INF_RAW:
        return None
    return raw / 100
