"""SNMP v2c client for the projector objects this integration uses.

The 7609WU answers the PWG projector MIB on UDP 161. Reads use the community
``public``. Writes use ``private`` unless the password page has a different
value. This module does not import Home Assistant.
"""

from __future__ import annotations

import asyncio
import socket
import time
from collections.abc import Sequence

GET = 0xA0
GET_NEXT = 0xA1
SET = 0xA3

SYS_DESCR = "1.3.6.1.2.1.1.1.0"
SYS_OBJECT_ID = "1.3.6.1.2.1.1.2.0"
PDM = "1.3.6.1.4.1.2699.2.4.1"

# sysObjectID read from the reference 7609WU. Other models are left on HTTP
# until their source numbering is checked.
OBJECT_ID_7609WU = "1.3.6.1.4.1.674.10901.200.1"

OID_POWER = f"{PDM}.4.2.0"
OID_POWER_REQUEST = f"{PDM}.4.3.0"
OID_SOURCE = f"{PDM}.6.1.1.3.1"
OID_BRIGHTNESS = f"{PDM}.6.1.1.4.1"
OID_CONTRAST = f"{PDM}.6.1.1.6.1"
OID_VIDEO_MUTE = f"{PDM}.6.2.0"
OID_ASPECT = f"{PDM}.6.3.0"
OID_ECO = f"{PDM}.7.1.1.4.1"
OID_LAMP_HOURS = f"{PDM}.7.1.1.5.1"
OID_VOLUME = f"{PDM}.16.2.0"

READ_COMMUNITY = "public"
WRITE_COMMUNITY = "private"

# Lamp on, warming, cooling, low power, off. 8 showed up briefly after power
# on while the web page already said Lamp ON, and the 4320 document calls it
# low power, which is the page's Power Saving state.
POWER_ON = 11
POWER_WARMING = 10
POWER_COOLING = 9
POWER_LOW = 8
POWER_OFF = 7

MUTED = 1
UNMUTED = 2
ECO_ON = 5
ECO_OFF = 4

# HTTP Aspect 1/2/3 and SNMP displayMode.
ASPECT_TO_SNMP = {1: 3, 2: 7, 3: 5}

_INTEGER_TAGS = {0x02, 0x41, 0x42, 0x43, 0x46}
_V2_MISSING = {0x80: "noSuchObject", 0x81: "noSuchInstance", 0x82: "endOfMibView"}
_ERRORS = {
    1: "tooBig",
    2: "noSuchName",
    3: "badValue",
    4: "readOnly",
    5: "genErr",
}

Value = int | str | None


class SnmpError(Exception):
    """The agent answered with an SNMP error, or the reply was unusable."""


class SnmpTimeout(SnmpError):
    """The agent did not answer in time."""


def _tlv(tag: int, body: bytes) -> bytes:
    size = len(body)
    if size < 0x80:
        return bytes([tag, size]) + body
    encoded = size.to_bytes((size.bit_length() + 7) // 8, "big")
    return bytes([tag, 0x80 | len(encoded)]) + encoded + body


def _integer(value: int) -> bytes:
    return _tlv(0x02, value.to_bytes(value.bit_length() // 8 + 1, "big", signed=True))


def encode_oid(oid: str) -> bytes:
    arcs = [int(part) for part in oid.split(".")]
    out = bytearray([arcs[0] * 40 + arcs[1]])
    for arc in arcs[2:]:
        chunk = [arc & 0x7F]
        arc >>= 7
        while arc:
            chunk.append(0x80 | (arc & 0x7F))
            arc >>= 7
        out.extend(reversed(chunk))
    return _tlv(0x06, bytes(out))


def decode_oid(body: bytes) -> str:
    if not body:
        return ""
    arcs = [min(body[0] // 40, 2)]
    arcs.append(body[0] - arcs[0] * 40)
    value = 0
    for byte in body[1:]:
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            arcs.append(value)
            value = 0
    return ".".join(map(str, arcs))


def _read(data: bytes, pos: int = 0) -> tuple[int, bytes, int]:
    if pos + 2 > len(data):
        raise SnmpError("truncated SNMP reply")
    tag, size = data[pos], data[pos + 1]
    pos += 2
    if size & 0x80:
        count = size & 0x7F
        if pos + count > len(data):
            raise SnmpError("truncated SNMP reply")
        size = int.from_bytes(data[pos : pos + count], "big")
        pos += count
    if pos + size > len(data):
        raise SnmpError("truncated SNMP reply")
    return tag, data[pos : pos + size], pos + size


def decode_value(tag: int, body: bytes) -> Value:
    if tag in _INTEGER_TAGS:
        return int.from_bytes(body, "big", signed=tag == 0x02)
    if tag == 0x04:
        text = body.rstrip(b"\0")
        if all(32 <= byte < 127 for byte in text):
            return text.decode("ascii")
        return "0x" + body.hex()
    if tag == 0x06:
        return decode_oid(body)
    if tag == 0x40:
        return ".".join(map(str, body))
    if tag == 0x05:
        return None
    return _V2_MISSING.get(tag, f"tag 0x{tag:02x}: {body.hex()}")


def build_request(
    kind: int,
    request_id: int,
    oids: Sequence[str],
    *,
    community: str,
    version: int = 1,
    value: int | None = None,
) -> bytes:
    """Encode one GET, GETNEXT, or SET. SET takes a single integer."""
    if kind == SET:
        if len(oids) != 1 or value is None:
            raise ValueError("SET needs one OID and an integer")
        binds = _tlv(0x30, encode_oid(oids[0]) + _integer(value))
    else:
        binds = b"".join(_tlv(0x30, encode_oid(oid) + _tlv(0x05, b"")) for oid in oids)
    pdu = _tlv(
        kind,
        _integer(request_id) + _integer(0) + _integer(0) + _tlv(0x30, binds),
    )
    return _tlv(0x30, _integer(version) + _tlv(0x04, community.encode()) + pdu)


def parse_message(
    packet: bytes,
) -> tuple[int, str, int, int, list[tuple[str, Value]]]:
    """Return PDU type, community, request id, error status, and pairs."""
    _, message, _ = _read(packet)
    _, _, pos = _read(message)
    _, community, pos = _read(message, pos)
    kind, pdu, _ = _read(message, pos)
    _, request_id, pos = _read(pdu)
    _, status, pos = _read(pdu, pos)
    _, _, pos = _read(pdu, pos)
    _, binds, _ = _read(pdu, pos)
    pairs: list[tuple[str, Value]] = []
    pos = 0
    while pos < len(binds):
        _, bind, pos = _read(binds, pos)
        _, oid, value_pos = _read(bind)
        tag, body, _ = _read(bind, value_pos)
        pairs.append((decode_oid(oid), decode_value(tag, body)))
    return (
        kind,
        community.decode("ascii", "replace"),
        int.from_bytes(request_id, "big", signed=True),
        int.from_bytes(status, "big", signed=True),
        pairs,
    )


def parse_response(reply: bytes) -> tuple[int, int, list[tuple[str, Value]]]:
    """Return request id, error status, and (oid, value) pairs."""
    _kind, _community, request_id, status, pairs = parse_message(reply)
    return request_id, status, pairs


def error_name(status: int) -> str:
    return _ERRORS.get(status, f"error {status}")


def source_to_http(code: int | None) -> int | None:
    """Map SNMP input 1-8 onto the web source codes 113-120."""
    if code is None or code < 1 or code > 8:
        return None
    return code + 112


def source_to_snmp(code: int) -> int:
    return code - 112


def volume_to_http(value: int | None) -> int | None:
    """SNMP volume is 0-1000 in steps of 50; the web page uses 0-20."""
    if value is None or value < 0:
        return None
    return max(0, min(20, round(value / 50)))


def volume_to_snmp(value: int) -> int:
    return value * 50


class SnmpClient:
    """One UDP socket to a projector's SNMP agent."""

    def __init__(
        self,
        host: str,
        *,
        port: int = 161,
        timeout: float = 3.0,
        version: int = 1,
    ) -> None:
        self._host = host
        self._port = port
        self._timeout = timeout
        self._version = version
        self._request_id = int(time.time()) & 0xFFFFFF
        self._socket: socket.socket | None = None

    def close(self) -> None:
        if self._socket is not None:
            self._socket.close()
            self._socket = None

    async def _connect(self) -> socket.socket:
        if self._socket is None:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setblocking(False)
            try:
                await asyncio.get_running_loop().sock_connect(
                    sock, (self._host, self._port)
                )
            except BaseException:
                sock.close()
                raise
            self._socket = sock
        return self._socket

    async def get(
        self, oids: Sequence[str], *, community: str = READ_COMMUNITY
    ) -> list[Value]:
        pairs = await self._request(GET, oids, community=community)
        by_oid = {oid: value for oid, value in pairs}
        values: list[Value] = []
        for oid in oids:
            if oid not in by_oid:
                raise SnmpError(f"SNMP reply missing {oid}")
            value = by_oid[oid]
            if value in _V2_MISSING.values():
                raise SnmpError(f"{oid}: {value}")
            values.append(value)
        return values

    async def get_next(
        self, oid: str, *, community: str = READ_COMMUNITY
    ) -> tuple[str, Value]:
        pairs = await self._request(GET_NEXT, [oid], community=community)
        if not pairs:
            raise SnmpError("empty GETNEXT reply")
        return pairs[0]

    async def set_int(
        self, oid: str, value: int, *, community: str = WRITE_COMMUNITY
    ) -> None:
        await self._request(SET, [oid], community=community, value=value)

    async def _request(
        self,
        kind: int,
        oids: Sequence[str],
        *,
        community: str,
        value: int | None = None,
    ) -> list[tuple[str, Value]]:
        self._request_id = (self._request_id + 1) & 0xFFFFFF
        request_id = self._request_id
        packet = build_request(
            kind,
            request_id,
            oids,
            community=community,
            version=self._version,
            value=value,
        )
        loop = asyncio.get_running_loop()
        try:
            sock = await self._connect()
            await loop.sock_sendall(sock, packet)
            deadline = loop.time() + self._timeout
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise SnmpTimeout(f"SNMP {self._host} did not answer")
                try:
                    reply = await asyncio.wait_for(
                        loop.sock_recv(sock, 65535), remaining
                    )
                except TimeoutError as err:
                    raise SnmpTimeout(f"SNMP {self._host} did not answer") from err
                try:
                    got_id, status, pairs = parse_response(reply)
                except (SnmpError, IndexError, ValueError):
                    continue
                if got_id != request_id:
                    continue
                if status:
                    raise SnmpError(error_name(status))
                return pairs
        except OSError as err:
            raise SnmpError(f"SNMP {self._host}: {err}") from err
