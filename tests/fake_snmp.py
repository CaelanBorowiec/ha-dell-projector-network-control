"""A UDP stand-in for the 7609WU SNMP agent."""

from __future__ import annotations

import asyncio
from typing import Any

from dell_projector.snmp import (
    ECO_ON,
    GET_NEXT,
    MUTED,
    OBJECT_ID_7609WU,
    OID_ASPECT,
    OID_BRIGHTNESS,
    OID_CONTRAST,
    OID_ECO,
    OID_LAMP_HOURS,
    OID_POWER,
    OID_POWER_REQUEST,
    OID_SOURCE,
    OID_VIDEO_MUTE,
    OID_VOLUME,
    POWER_COOLING,
    POWER_ON,
    SET,
    SYS_DESCR,
    SYS_OBJECT_ID,
    UNMUTED,
    Value,
    _integer,
    _tlv,
    encode_oid,
    parse_message,
)


def build_response(
    request_id: int,
    pairs: list[tuple[str, Value]],
    *,
    community: str = "public",
    error: int = 0,
) -> bytes:
    binds = b""
    for oid, value in pairs:
        if isinstance(value, int):
            encoded = _integer(value)
        elif isinstance(value, str) and value[:1].isdigit() and value.count(".") >= 2:
            encoded = encode_oid(value)
        elif value is None:
            encoded = _tlv(0x80, b"")
        else:
            encoded = _tlv(0x04, str(value).encode("ascii"))
        binds += _tlv(0x30, encode_oid(oid) + encoded)
    pdu = _tlv(
        0xA2,
        _integer(request_id) + _integer(error) + _integer(0) + _tlv(0x30, binds),
    )
    return _tlv(0x30, _integer(1) + _tlv(0x04, community.encode()) + pdu)


class FakeSnmp:
    """Answers GET and SET for the objects the integration reads and writes."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {
            SYS_DESCR: "Dell 7609WU",
            SYS_OBJECT_ID: OBJECT_ID_7609WU,
            OID_POWER: POWER_ON,
            OID_POWER_REQUEST: POWER_ON,
            OID_SOURCE: 7,
            OID_BRIGHTNESS: 67,
            OID_CONTRAST: 62,
            OID_VIDEO_MUTE: UNMUTED,
            OID_ASPECT: 3,
            OID_ECO: ECO_ON,
            OID_LAMP_HOURS: 1017,
            OID_VOLUME: 950,
        }
        self.drop = False
        self.ignore_sets = False
        self.refuse_sets = False
        self.source_reads_zero = False
        self.read_community = "public"
        self.write_community = "private"
        self.sets: list[tuple[str, int]] = []
        self.gets: list[list[str]] = []
        self._transport: asyncio.DatagramTransport | None = None
        self.port = 0

    async def start(self) -> int:
        loop = asyncio.get_running_loop()
        transport, _protocol = await loop.create_datagram_endpoint(
            lambda: _Protocol(self),
            local_addr=("127.0.0.1", 0),
        )
        self._transport = transport
        self.port = transport.get_extra_info("sockname")[1]
        return self.port

    def close(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    def handle(self, data: bytes, addr: tuple[str, int]) -> bytes | None:
        if self.drop:
            return None
        try:
            kind, community, request_id, _status, pairs = parse_message(data)
        except Exception:
            return None
        if kind == SET:
            if community != self.write_community:
                return None  # the 7609WU stays silent
            if self.refuse_sets:
                return build_response(request_id, pairs, error=4)
            oid, value = pairs[0]
            if not isinstance(value, int):
                return build_response(request_id, pairs, error=3)
            self.sets.append((oid, value))
            if not self.ignore_sets:
                self._apply(oid, value)
            echoed = [(oid, self.values.get(oid, value))]
            return build_response(request_id, echoed)
        if community != self.read_community:
            return None
        self.gets.append([oid for oid, _value in pairs])
        if kind == GET_NEXT:
            oid = pairs[0][0]
            nxt = self._next(oid)
            if nxt is None:
                return build_response(request_id, [(oid, None)])
            return build_response(request_id, [nxt])
        answered: list[tuple[str, Any]] = []
        for oid, _value in pairs:
            if oid not in self.values:
                return build_response(request_id, [(oid, None)])
            answered.append((oid, self.values[oid]))
        return build_response(request_id, answered)

    def _apply(self, oid: str, value: int) -> None:
        self.values[oid] = value
        if oid == OID_SOURCE and self.source_reads_zero:
            self.values[oid] = 0
        if oid == OID_POWER_REQUEST:
            self.values[OID_POWER] = POWER_ON if value == POWER_ON else POWER_COOLING
        if oid == OID_VIDEO_MUTE and value not in {MUTED, UNMUTED}:
            self.values[oid] = UNMUTED

    def _next(self, oid: str) -> tuple[str, Any] | None:
        ordered = sorted(
            self.values, key=lambda item: [int(p) for p in item.split(".")]
        )
        for candidate in ordered:
            if [int(p) for p in candidate.split(".")] > [
                int(p) for p in oid.split(".")
            ]:
                return candidate, self.values[candidate]
        return None


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, agent: FakeSnmp) -> None:
        self._agent = agent

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        reply = self._agent.handle(data, addr)
        if reply is not None:
            self._transport.sendto(reply, addr)
