"""Read-only SNMP check for a Dell projector, timed against the web UI.

    python tools/snmp_probe.py 192.168.1.100

Asks for the objects this integration uses, walks the system and enterprise
trees, then times SNMP reads against ``/status.htm``.

This script cannot change the projector. It only sends SNMP GetRequest and
GetNextRequest packets, and its only HTTP method is GET. It does not log in.
Requests are sent one at a time, and it gives up when the projector stops
answering.
"""

from __future__ import annotations

import argparse
import asyncio
import http.client
import statistics
import sys
import time
import types
from pathlib import Path

_PKG = Path(__file__).resolve().parents[1] / "custom_components" / "dell_projector"
_dell = types.ModuleType("dell_projector")
_dell.__path__ = [str(_PKG)]
_dell.__package__ = "dell_projector"
sys.modules.setdefault("dell_projector", _dell)

from dell_projector.html_form import HtmlForm  # noqa: E402
from dell_projector.snmp import (  # noqa: E402
    PDM,
    SYS_DESCR,
    SnmpClient,
    SnmpError,
    SnmpTimeout,
)

SYSTEM = "1.3.6.1.2.1.1"
ENTERPRISES = "1.3.6.1.4.1"

KNOWN: dict[str, str] = {
    "sysDescr": SYS_DESCR,
    "sysObjectID": f"{SYSTEM}.2.0",
    "productName": f"{PDM}.2.1.0",
    "firmwareVersion": f"{PDM}.3.1.1.4.1",
    "powerCurrentState": f"{PDM}.4.2.0",
    "powerRequestedState": f"{PDM}.4.3.0",
    "inputSource": f"{PDM}.6.1.1.3.1",
    "brightness": f"{PDM}.6.1.1.4.1",
    "contrast": f"{PDM}.6.1.1.6.1",
    "videoMute": f"{PDM}.6.2.0",
    "displayMode": f"{PDM}.6.3.0",
    "lampStatus": f"{PDM}.7.1.1.3.1",
    "ecoSetting": f"{PDM}.7.1.1.4.1",
    "lampHours": f"{PDM}.7.1.1.5.1",
    "videoCurrInput": f"{PDM}.12.2.0",
    "volume": f"{PDM}.16.2.0",
    "audioMute": f"{PDM}.16.3.0",
}


async def connect(host: str, community: str, timeout: float) -> SnmpClient | None:
    """Return a client for the first SNMP version that answers sysDescr."""
    for version, label in ((0, "v1"), (1, "v2c")):
        client = SnmpClient(host, timeout=timeout, version=version)
        for _attempt in range(2):
            try:
                values = await client.get([SYS_DESCR], community=community)
            except SnmpTimeout:
                print(f"SNMP {label}: no reply in {timeout:g}s")
            except SnmpError as err:
                print(f"SNMP {label}: {err}")
                break
            else:
                print(f"SNMP {label}: {values[0]!r}")
                return client
        client.close()
    return None


async def read_known(
    client: SnmpClient, community: str, delay: float
) -> dict[str, str]:
    print("\nDocumented objects")
    present: dict[str, str] = {}
    timeouts = 0
    for name, oid in KNOWN.items():
        await asyncio.sleep(delay)
        started = time.perf_counter()
        try:
            values = await client.get([oid], community=community)
        except SnmpTimeout:
            print(f"  {name:26} timeout")
            timeouts += 1
            if timeouts >= 3:
                print("  stopping: the projector is not answering")
                break
            continue
        except SnmpError as err:
            print(f"  {name:26} {err}")
            continue
        elapsed = time.perf_counter() - started
        print(f"  {name:26} {values[0]!r}  ({elapsed * 1000:.0f} ms)")
        present[name] = oid
    return present


async def walk(
    client: SnmpClient, root: str, limit: int, community: str, delay: float
) -> int:
    print(f"\nWalk of {root}")
    oid = root
    count = 0
    while count < limit:
        await asyncio.sleep(delay)
        try:
            found, value = await client.get_next(oid, community=community)
        except SnmpTimeout:
            print("  timeout, walk stopped")
            break
        except SnmpError as err:
            print(f"  end: {err}")
            break
        if not found.startswith(root + ".") or value == "endOfMibView":
            print(f"  end of tree (next object is {found})")
            break
        if found == oid:
            print("  the agent repeated an object, walk stopped")
            break
        print(f"  {found} = {value!r}")
        oid = found
        count += 1
    else:
        print(f"  stopped at the {limit} object limit")
    print(f"  {count} objects")
    return count


def _http_get(host: str, path: str, cookie: str | None) -> tuple[str, str | None]:
    connection = http.client.HTTPConnection(host, 80, timeout=25)
    try:
        connection.request("GET", path, headers={"Cookie": cookie} if cookie else {})
        response = connection.getresponse()
        text = response.read().decode("iso-8859-1")
        header = response.getheader("Set-Cookie") or ""
        cookie_at = header.find("ATOP=")
        if cookie_at >= 0:
            return text, header[cookie_at:].split(";", 1)[0]
        return text, cookie
    finally:
        connection.close()


def _summary(label: str, samples: list[float]) -> None:
    if not samples:
        print(f"  {label:34} no successful reads")
        return
    print(
        f"  {label:34} median {statistics.median(samples) * 1000:.0f} ms, "
        f"range {min(samples) * 1000:.0f}-{max(samples) * 1000:.0f} ms, "
        f"n={len(samples)}"
    )


def time_http(host: str, samples: int) -> None:
    print("\nWeb UI")
    try:
        _text, cookie = _http_get(host, "/", None)
        if cookie is None:
            _text, cookie = _http_get(host, "/", None)
        for path, count in (("/home.htm", 1), ("/status.htm", samples)):
            times: list[float] = []
            text = ""
            for _ in range(count):
                time.sleep(1)
                started = time.perf_counter()
                text, _cookie = _http_get(host, path, cookie)
                times.append(time.perf_counter() - started)
            _summary(f"GET {path}", times)
            if "/tgi/login.tgi" in text:
                print("  (login page: a password is set, so values are not shown)")
            elif path == "/status.htm":
                form = HtmlForm(text)
                for field in ("PJSTATE2", "DSP_SOURCE", "Bright", "Contrast", "Volume"):
                    value = form.value(field)
                    shown = value.strip() if value else "?"
                    print(f"    {field:12} {shown}")
    except (OSError, http.client.HTTPException) as err:
        print(f"  failed: {type(err).__name__}: {err}")


async def time_snmp(
    client: SnmpClient,
    present: dict[str, str],
    samples: int,
    community: str,
    delay: float,
) -> None:
    print("\nSNMP timing")
    batches = {"GET sysDescr": [SYS_DESCR]}
    for name in ("powerCurrentState", "brightness"):
        if name in present:
            batches[f"GET {name}"] = [present[name]]
    if len(present) > 1:
        batches[f"GET all {len(present)} objects at once"] = list(present.values())
    for label, oids in batches.items():
        times: list[float] = []
        for _ in range(samples):
            await asyncio.sleep(delay)
            started = time.perf_counter()
            try:
                await client.get(oids, community=community)
            except (SnmpTimeout, SnmpError) as err:
                print(f"  {label}: {type(err).__name__} {err}")
                break
            times.append(time.perf_counter() - started)
        _summary(label, times)


async def _run(args: argparse.Namespace) -> int:
    client = await connect(args.host, args.community, args.timeout)
    if client is not None:
        try:
            present = await read_known(client, args.community, args.delay)
            await walk(client, SYSTEM, args.walk_limit, args.community, args.delay)
            await walk(client, ENTERPRISES, args.walk_limit, args.community, args.delay)
            await time_snmp(
                client, present, args.snmp_samples, args.community, args.delay
            )
        finally:
            client.close()
    time_http(args.host, args.http_samples)
    return 0 if client is not None else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--community", default="public", help="SNMP read community")
    parser.add_argument("--timeout", type=float, default=4.0)
    parser.add_argument("--delay", type=float, default=0.1, help="gap between requests")
    parser.add_argument("--walk-limit", type=int, default=400)
    parser.add_argument("--snmp-samples", type=int, default=10)
    parser.add_argument("--http-samples", type=int, default=3)
    args = parser.parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
