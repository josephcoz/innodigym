"""Command-line tool for the Innodigym P1 Max.

scan, info, monitor and watch only observe the machine. Nothing here can turn resistance on:
loading is always done by the person, with the handle button.
"""

import argparse
import asyncio
import datetime as dt
import json
import pathlib
import sys

from bleak import BleakClient, BleakScanner

from .ble import NOTIFY_CHAR, WRITE_CHAR, decode, encode
from .device import MODES, Machine

CAPTURES = pathlib.Path(__file__).resolve().parent.parent / "captures"
# "P1MAX-Music" is the machine's speaker, not the control channel.
SPEAKER_HINT = "music"
# Payload VT Fit sends right after connecting; the machine answers with the volume setting.
QUERY_VOLUME = bytes([0x0C, 0x0B])


def stamp() -> str:
    return dt.datetime.now().strftime("%H:%M:%S.%f")[:-3]


async def scan(seconds: float, show_all: bool) -> list:
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    rows = sorted(found.values(), key=lambda pair: pair[1].rssi, reverse=True)
    if not show_all:
        rows = [pair for pair in rows if pair[0].name or pair[1].local_name]
    for device, adv in rows:
        name = adv.local_name or device.name or ""
        print(f"{device.address}  rssi={adv.rssi:>4}  name={name!r}")
        if adv.service_uuids:
            print(f"    services: {', '.join(adv.service_uuids)}")
        for company, data in adv.manufacturer_data.items():
            print(f"    mfr 0x{company:04x}: {data.hex()}")
        for uuid, data in adv.service_data.items():
            print(f"    svc-data {uuid}: {data.hex()}")
    return rows


async def find(target: str, seconds: float):
    """Resolve an address or a name fragment to a device."""
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    matches = []
    for device, adv in found.values():
        name = adv.local_name or device.name or ""
        if device.address.lower() == target.lower():
            return device
        if target.lower() in name.lower() and SPEAKER_HINT not in name.lower():
            matches.append((device, name, adv.rssi))
    if not matches:
        sys.exit(f"No device matching {target!r} seen in {seconds:.0f}s.")
    if len(matches) > 1:
        for device, name, rssi in matches:
            print(f"  {device.address}  rssi={rssi}  name={name!r}")
        sys.exit("More than one match; pass the address instead.")
    return matches[0][0]


async def attach(address: str):
    """Get a device macOS already knows by its ID, without scanning.

    A machine that another app on this Mac is connected to stops advertising, so a scan cannot
    find it; CoreBluetooth can still hand it to us, and then both apps receive its notifications.
    """
    from bleak.backends.corebluetooth.CentralManagerDelegate import CentralManagerDelegate
    from bleak.backends.device import BLEDevice
    from Foundation import NSUUID

    manager = CentralManagerDelegate()
    await manager.wait_until_ready()
    wanted = [NSUUID.alloc().initWithUUIDString_(address)]
    found = manager.central_manager.retrievePeripheralsWithIdentifiers_(wanted)
    if not found:
        sys.exit(f"macOS does not know a device with ID {address}.")
    peripheral = found[0]
    return BLEDevice(address, peripheral.name(), (peripheral, manager))


async def info(target: str, seconds: float) -> None:
    device = await find(target, seconds)
    async with BleakClient(device) as client:
        print(f"Connected to {device.address} ({device.name!r}), mtu={client.mtu_size}")
        for service in client.services:
            print(f"service {service.uuid}  {service.description}")
            for char in service.characteristics:
                props = ",".join(char.properties)
                print(f"  char {char.uuid}  handle={char.handle}  [{props}]")
                if "read" in char.properties:
                    try:
                        value = await client.read_gatt_char(char)
                        print(f"    value: {bytes(value).hex()}  {bytes(value)!r}")
                    except Exception as exc:  # a failed read is itself a finding
                        print(f"    read failed: {exc}")
                for desc in char.descriptors:
                    print(f"    desc {desc.uuid}  handle={desc.handle}")


async def monitor(target: str, seconds: float, duration: float, attach_only: bool = False) -> None:
    device = await attach(target) if attach_only else await find(target, seconds)
    CAPTURES.mkdir(exist_ok=True)
    path = CAPTURES / f"monitor-{dt.datetime.now():%Y%m%d-%H%M%S}.log"
    with path.open("w") as out:

        def emit(line: str) -> None:
            print(line, flush=True)
            out.write(line + "\n")
            out.flush()

        async with BleakClient(device) as client:
            emit(f"{stamp()} connected {device.address} mtu={client.mtu_size}")
            for service in client.services:
                for char in service.characteristics:
                    if not {"notify", "indicate"} & set(char.properties):
                        continue

                    def on_data(_, data, uuid=char.uuid):
                        raw = bytes(data)
                        try:
                            note = f"   payload {decode(raw).hex(' ')}"
                        except ValueError:
                            note = ""
                        emit(f"{stamp()} {uuid[4:8]} {raw.hex(' ')}{note}")

                    try:
                        await client.start_notify(char, on_data)
                        emit(f"{stamp()} subscribed {char.uuid}")
                    except Exception as exc:
                        emit(f"{stamp()} subscribe failed {char.uuid}: {exc}")
            try:
                await asyncio.sleep(duration)
            finally:
                emit(f"{stamp()} done; saved to {path}")


async def probe(target: str, seconds: float, duration: float) -> None:
    """Send the observed volume query and log whatever comes back."""
    device = await find(target, seconds)
    CAPTURES.mkdir(exist_ok=True)
    path = CAPTURES / f"probe-{dt.datetime.now():%Y%m%d-%H%M%S}.log"
    with path.open("w") as out:

        def emit(line: str) -> None:
            print(line, flush=True)
            out.write(line + "\n")
            out.flush()

        def on_data(_, data):
            raw = bytes(data)
            try:
                note = f"payload {decode(raw).hex(' ')}"
            except ValueError as exc:
                note = f"undecoded ({exc})"
            emit(f"{stamp()} <- {raw.hex(' ')}   {note}")

        async with BleakClient(device) as client:
            emit(f"{stamp()} connected {device.address}")
            await client.start_notify(NOTIFY_CHAR, on_data)
            await asyncio.sleep(3)  # anything unsolicited before we speak?
            frame = encode(QUERY_VOLUME)
            emit(f"{stamp()} -> {frame.hex(' ')}   volume query")
            await client.write_gatt_char(WRITE_CHAR, frame, response=False)
            await asyncio.sleep(duration)
            emit(f"{stamp()} done; saved to {path}")


def frame_logger(path: pathlib.Path):
    out = path.open("w")

    def log(raw: bytes, payload, sent: bool = False) -> None:
        arrow = "->" if sent else "<-"
        note = payload.hex(" ") if payload is not None else "undecoded"
        line = f"{stamp()} {arrow} {raw.hex(' ')}   payload {note}"
        print(line, flush=True)
        out.write(line + "\n")
        out.flush()

    return log


async def set_weight(target: str, seconds: float, kg: int, mode: str, max_kg: int) -> None:
    device = await find(target, seconds)
    CAPTURES.mkdir(exist_ok=True)
    log = frame_logger(CAPTURES / f"set-{dt.datetime.now():%Y%m%d-%H%M%S}.log")
    async with Machine(device, max_kg=max_kg, on_frame=log) as machine:
        await machine.set_weight(kg, mode)
        print(f"Machine acknowledged {kg} kg in {mode} mode.")


async def unload(target: str, seconds: float) -> None:
    device = await find(target, seconds)
    async with Machine(device) as machine:
        await machine.unload()
        print("Machine acknowledged unload.")


async def watch(target: str, seconds: float, duration: float) -> None:
    """Poll telemetry and print changes. Never loads or unloads: use the handle button."""
    device = await find(target, seconds)
    CAPTURES.mkdir(exist_ok=True)
    raw = (CAPTURES / f"watch-raw-{dt.datetime.now():%Y%m%d-%H%M%S}.log").open("w")

    def keep(frame: bytes, payload, sent: bool = False) -> None:
        if not sent and payload is not None:
            raw.write(f"{stamp()} {payload.hex(' ')}\n")
            raw.flush()

    async with Machine(device, on_frame=keep) as machine:
        start = await machine.telemetry()
        print(f"{stamp()} start: set {start.set_kg} kg, mode bytes {start.mode}, "
              f"reps so far L={start.reps[0]} R={start.reps[1]}", flush=True)
        last = None
        end = asyncio.get_running_loop().time() + duration
        while asyncio.get_running_loop().time() < end:
            now = await machine.telemetry()
            seen = (now.loaded, now.reps)
            if seen != last:
                left, right = (now.reps[i] - start.reps[i] for i in (0, 1))
                print(f"{stamp()} loaded={now.loaded}  reps this run: L={left} R={right}", flush=True)
                last = seen
            await asyncio.sleep(0.3)


def main() -> None:
    parser = argparse.ArgumentParser(prog="innodigym")
    parser.add_argument("--scan-seconds", type=float, default=8.0)
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="list nearby Bluetooth LE devices")
    p_scan.add_argument("--all", action="store_true", help="include unnamed devices")

    p_info = sub.add_parser("info", help="connect and list services/characteristics")
    p_info.add_argument("target", help="address or part of the device name")

    p_mon = sub.add_parser("monitor", help="log every notification the machine sends")
    p_mon.add_argument("target", help="address or part of the device name")
    p_mon.add_argument("--duration", type=float, default=60.0, help="seconds to listen")
    p_mon.add_argument("--attach", action="store_true",
                       help="target is a device ID; listen alongside another app's connection")

    p_probe = sub.add_parser("probe", help="send VT Fit's read-only volume query and listen")
    p_probe.add_argument("target", help="address or part of the device name")
    p_probe.add_argument("--duration", type=float, default=20.0, help="seconds to listen")

    p_set = sub.add_parser("set-weight", help="set the weight (machine stays unloaded)")
    p_set.add_argument("target")
    p_set.add_argument("kg", type=int)
    p_set.add_argument("--mode", choices=sorted(MODES), default="standard")
    p_set.add_argument("--max-kg", type=int, default=10, help="refuse anything heavier")

    p_unload = sub.add_parser("unload", help="turn resistance off")
    p_unload.add_argument("target")

    p_watch = sub.add_parser("watch", help="show load state and live rep counts")
    p_watch.add_argument("target")
    p_watch.add_argument("--duration", type=float, default=45.0)

    p_workout = sub.add_parser("workout", help="run a guided session from plans/")
    p_workout.add_argument("session", nargs="?", choices=["a", "b", "c", "demo"],
                           help="omit to use today's session from plans/program.yaml; "
                                "demo opens the try-it page for guests")
    p_workout.add_argument("--dry-run", action="store_true", help="no machine; simulated reps")
    p_workout.add_argument("--test", nargs="?", type=int, const=5, metavar="KG",
                           help="real machine, every set at KG (default 5), throwaway log")
    p_workout.add_argument("--terminal", action="store_true", help="no web page; run in this terminal")
    p_workout.add_argument("--no-open", action="store_true", help="start the page without opening a browser")

    p_review = sub.add_parser("review", help="what the analysis makes of a logged session")
    p_review.add_argument("--date", type=dt.date.fromisoformat, help="YYYY-MM-DD (default: the latest logged day)")
    p_review.add_argument("--log", type=pathlib.Path, help="a log file other than logs/sessions.jsonl")
    p_review.add_argument("--json", action="store_true", help="print the facts the notes are worked out from")

    sub.add_parser("coach-sync", help="send the whole workout log to the Coach log Google Sheet")

    args = parser.parse_args()
    if args.command == "scan":
        asyncio.run(scan(args.scan_seconds, args.all))
    elif args.command == "info":
        asyncio.run(info(args.target, args.scan_seconds))
    elif args.command == "workout":
        from . import demo, workout

        if args.session == "demo" and (args.test or args.terminal):
            parser.error("the demo has its own light weights and needs its page: use it without --test or --terminal")
        try:
            if args.session == "demo":
                asyncio.run(demo.main(args.dry_run, not args.no_open))
            else:
                asyncio.run(workout.main(args.session, args.dry_run, args.test, args.terminal, not args.no_open))
        except KeyboardInterrupt:
            print("\nInterrupted.")
    elif args.command == "review":
        from . import analysis

        found = analysis.review(args.log or analysis.LOG, args.date)
        if found is None:
            print(f"Nothing logged on {args.date}." if args.date else "Nothing logged yet.")
        elif args.json:
            print(json.dumps(found[0], indent=2, ensure_ascii=False))
        else:
            facts, notes = found
            print(f"{facts['date']} · {facts['lift']} · week {facts['week']}")
            for number, note in enumerate(notes, 1):  # the first is the one the page shows
                print(f"{number}. {note['headline']}. {note['detail']}")
            if not notes:
                print("No sets were done, so there is nothing to say.")
    elif args.command == "coach-sync":
        from . import coach_feed

        print(f"The Coach log sheet wrote {coach_feed.sync()} sets.")
    elif args.command == "set-weight":
        asyncio.run(set_weight(args.target, args.scan_seconds, args.kg, args.mode, args.max_kg))
    elif args.command == "unload":
        asyncio.run(unload(args.target, args.scan_seconds))
    elif args.command == "watch":
        try:
            asyncio.run(watch(args.target, args.scan_seconds, args.duration))
        except KeyboardInterrupt:
            pass
    elif args.command == "probe":
        asyncio.run(probe(args.target, args.scan_seconds, args.duration))
    elif args.command == "monitor":
        try:
            asyncio.run(monitor(args.target, args.scan_seconds, args.duration, args.attach))
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
