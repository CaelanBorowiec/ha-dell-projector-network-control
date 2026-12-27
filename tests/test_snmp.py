"""SNMP packet encoding, decoding, and the asyncio client."""

from __future__ import annotations

import pytest
from dell_projector.snmp import (
    GET,
    OID_BRIGHTNESS,
    SYS_DESCR,
    SnmpClient,
    SnmpError,
    SnmpTimeout,
    build_request,
    parse_response,
    source_to_http,
    volume_to_http,
    volume_to_snmp,
)
from fake_snmp import FakeSnmp

# Captured from the reference 7609WU.
_SYSDESCR_REPLY = bytes.fromhex(
    "303302010004067075626c6963a226020330778702010002010030193017"
    "06082b06010201010100040b44656c6c20373630395755"
)
_BRIGHTNESS_REPLY = bytes.fromhex(
    "303102010004067075626c6963a224020330778702010002010030173015"
    "060f2b06010401950b020401060101040102020043"
)
_POWER_REPLY = bytes.fromhex(
    "302f02010004067075626c6963a222020330778802010002010030153013"
    "060d2b06010401950b0204010402000202000b"
)


def test_captured_replies_decode() -> None:
    assert parse_response(_SYSDESCR_REPLY)[2] == [(SYS_DESCR, "Dell 7609WU")]
    assert parse_response(_BRIGHTNESS_REPLY)[2] == [(OID_BRIGHTNESS, 67)]
    assert parse_response(_POWER_REPLY)[2][0][1] == 11


def test_truncated_and_damaged_replies_raise() -> None:
    with pytest.raises(SnmpError):
        parse_response(_SYSDESCR_REPLY[:8])
    with pytest.raises((SnmpError, IndexError, ValueError)):
        parse_response(b"\x30\x03\x02\x01\x00")


def test_get_request_round_trip() -> None:
    packet = build_request(GET, 7, [SYS_DESCR], community="public")
    request_id, status, pairs = parse_response(packet)
    assert request_id == 7
    assert status == 0
    assert pairs[0][0] == SYS_DESCR


def test_source_and_volume_scales() -> None:
    assert source_to_http(7) == 119
    assert source_to_http(0) is None
    assert volume_to_http(950) == 19
    assert volume_to_http(0) == 0
    assert volume_to_http(1000) == 20
    assert volume_to_snmp(19) == 950


async def test_client_reads_and_writes_the_fake_agent() -> None:
    agent = FakeSnmp()
    port = await agent.start()
    client = SnmpClient("127.0.0.1", port=port, timeout=0.5)
    try:
        assert await client.get([SYS_DESCR]) == ["Dell 7609WU"]
        await client.set_int(OID_BRIGHTNESS, 68)
        assert await client.get([OID_BRIGHTNESS]) == [68]
        assert agent.sets == [(OID_BRIGHTNESS, 68)]
    finally:
        client.close()
        agent.close()


async def test_client_times_out_when_the_agent_drops_packets() -> None:
    agent = FakeSnmp()
    agent.drop = True
    port = await agent.start()
    client = SnmpClient("127.0.0.1", port=port, timeout=0.2)
    try:
        with pytest.raises(SnmpTimeout):
            await client.get([SYS_DESCR])
    finally:
        client.close()
        agent.close()


async def test_refused_write_is_an_error() -> None:
    agent = FakeSnmp()
    agent.refuse_sets = True
    port = await agent.start()
    client = SnmpClient("127.0.0.1", port=port, timeout=0.5)
    try:
        with pytest.raises(SnmpError, match="readOnly"):
            await client.set_int(OID_BRIGHTNESS, 10)
        assert agent.values[OID_BRIGHTNESS] == 67
    finally:
        client.close()
        agent.close()
