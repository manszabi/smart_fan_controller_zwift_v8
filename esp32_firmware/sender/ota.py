"""
BLE OTA kuldo (CRC-s, firmware >= 7.9.0) a FanController_OTA_debug-hoz.
Eredet: fbiego ESP32_BLE_OTA protokoll. Reszletek/valtozasok: sender/README.md.
Hasznalat: python ota.py "01:23:45:67:89:ab" "FanController_OTA_debug.ino.bin" [--pin 123456]
[FIX-22] Firmware >= 7.19.0: az OTA elott AUTH:<pin> kell a ffe1 karakterisztikan.
"""

import argparse
import asyncio
import hashlib
import math
import re
import struct
import sys
import zlib  # per-part CRC32 (zlib.crc32, egyezik a firmware crc32_zlib-jével)
from os import path

try:
    from bleak import BleakClient, BleakScanner
except ModuleNotFoundError as exc:
    if __name__ != "__main__" or exc.name != "bleak":
        raise
    print(
        f'Hiányzik a bleak. Windows alatt futtasd a sender/setup_ota.bat fájlt, '
        f'majd indítsd újra a kívánt parancsot. Közvetlen indításhoz a telepítőparancs\n'
        f'  "{sys.executable}" -m pip install "bleak>=3.1.0"',
        file=sys.stderr,
    )
    sys.exit(1)

header = """#####################################################################
    ------------------------BLE OTA update---------------------
    Arduino code @ https://github.com/fbiego/ESP32_BLE_OTA_Arduino
#####################################################################"""

UART_SERVICE_UUID = "fb1e4001-54ae-4a28-9f74-dfccb248601d"
UART_RX_CHAR_UUID = "fb1e4002-54ae-4a28-9f74-dfccb248601d"
UART_TX_CHAR_UUID = "fb1e4003-54ae-4a28-9f74-dfccb248601d"
# [FIX-22] A ventilator-karakterisztika: itt megy az AUTH:<pin> (ugyanaz, mint diag_client.py)
FAN_CHAR_UUID = "0000ffe1-0000-1000-8000-00805f9b34fb"
DEBUG = False  # True: 10 s keresés és diagnosztika a feltöltés előtt
DEFAULT_PIN = "123456"
AUTH_TIMEOUT = 5.0

PART = 16000
MTU = 100

PROGRESS_TIMEOUT = 30.0
INSTALL_TIMEOUT = 90.0
MAX_RETRIES = 5
BOARDS = {5: "XIAO ESP32-C3", 13: "XIAO ESP32-C6"}  # esp_chip_id_t


def check_image(image: bytes) -> str:
    """The board an application image was built for, ValueError for any other file.

    The controller would find out only after the whole file has been sent.
    ota_diagnostic.py in the main folder explains the same checks in detail.
    """
    if image[:1] != b"\xe9" or image[0x20:0x24] != b"\x32\x54\xcd\xab":
        raise ValueError("Ez nem alkalmazásfájl. A sima *.ino.bin kell, nem a bootloader vagy a merged.")
    if len(image) > 0x150000:
        raise ValueError("A fájl nem fér el az alkalmazás-partícióban.")
    if hashlib.sha256(image[:-32]).digest() != image[-32:]:
        raise ValueError("A fájl csonka vagy sérült.")
    board = BOARDS.get(int.from_bytes(image[12:14], "little"))
    if board is None:
        raise ValueError("A fájl nem XIAO ESP32-C3-hoz vagy ESP32-C6-hoz készült.")
    return board


def normalized_address(address: str) -> str:
    value = address.strip("{}").upper()
    return value.replace("-", ":") if len(value) == 17 else value


async def scan_devices(target=None):
    """List nearby advertisements and return only the exact requested device."""
    print("BLE-eszközök keresése (10 s)...", flush=True)
    devices = await BleakScanner.discover(timeout=10.0, return_adv=True)
    selected = None
    if not devices:
        print("Nem található BLE-eszköz.")
    else:
        print(f"{'Cím':<36}  {'RSSI':>9}  Eszköznév")
    for device, adv in devices.values():
        address = device.address
        match = target and normalized_address(address) == normalized_address(target)
        if match:
            selected = device
        name = adv.local_name or device.name or "(névtelen)"
        # A nearby device can advertise arbitrary text, including terminal controls.
        name = "".join(c if c.isprintable() else " " for c in name)
        signal = f"{adv.rssi} dBm" if adv.rssi is not None else "?"
        marker = "  << CÉLESZKÖZ" if match else ""
        print(f"{address:<36}  {signal:>9}  {name}{marker}")
    if target and selected is None:
        print(f"A megadott cím nem szerepel a listán ({target}).")
    return selected


async def authenticate(client: BleakClient, pin: str) -> bool:
    """[FIX-22] AUTH:<pin> a ffe1-en; True, ha AUTH_OK jott. A firmware 7.19.0 ota
    az OTA-karakterisztika minden vezerlo-csomagjat elutasitja ('ERR: AUTH_REQUIRED')
    sikeres AUTH nelkul. Az AUTH a kapcsolathoz kotott: bontas utan ujra kell."""
    reply = {"v": None}
    got = asyncio.Event()

    def on_fan_notify(_handle, data: bytearray):
        if data.startswith((b"AUTH_OK", b"AUTH_FAIL", b"AUTH_LOCKED")):
            reply["v"] = bytes(data).decode("ascii", "replace").strip()
            got.set()

    await client.start_notify(FAN_CHAR_UUID, on_fan_notify)
    try:
        await client.write_gatt_char(
            FAN_CHAR_UUID, f"AUTH:{pin}".encode(), response=True
        )
        try:
            await asyncio.wait_for(got.wait(), timeout=AUTH_TIMEOUT)
        except asyncio.TimeoutError:
            print(
                "AUTH timeout: nincs valasz a ffe1 karakterisztikan (hatotav? masik kliens csatlakozva?)."
            )
            return False
    finally:
        try:
            await client.stop_notify(FAN_CHAR_UUID)
        except Exception:
            pass

    if reply["v"] == "AUTH_OK":
        print("AUTH OK")
        return True
    if reply["v"] == "AUTH_LOCKED":
        print(
            "AUTH LEZARVA: tul sok hibas PIN — varj 60 mp-et, majd probald ujra a HELYES PIN-nel."
        )
    else:
        print("AUTH sikertelen: hibas PIN (--pin).")
    return False


async def write_frame(client, frame, response):
    await asyncio.wait_for(
        client.write_gatt_char(UART_RX_CHAR_UUID, frame, response=response),
        PROGRESS_TIMEOUT,
    )


async def send_part(client, image, position):
    part = image[position * PART : (position + 1) * PART]
    for index, offset in enumerate(range(0, len(part), MTU)):
        frame = bytes([0xFB, index]) + part[offset : offset + MTU]
        await write_frame(client, frame, False)
    crc = zlib.crc32(part) & 0xFFFFFFFF
    await write_frame(
        client, struct.pack(">BHHI", 0xFC, len(part), position, crc), True
    )


async def transfer(client, image, events, *, debug=False):
    """One consumer serializes requests, retries and final status."""
    total = math.ceil(len(image) / PART)
    await write_frame(client, bytes([0xFD]), True)
    await write_frame(client, struct.pack(">BI", 0xFE, len(image)), True)
    await write_frame(client, struct.pack(">BHH", 0xFF, total, MTU), True)
    last = -1
    retries = 0
    installing = False
    while True:
        timeout = INSTALL_TIMEOUT if installing else PROGRESS_TIMEOUT
        data = await asyncio.wait_for(events.get(), timeout)
        if data is None:
            raise ConnectionError("Az eszköz eredmény nélkül bontott.")
        if data[:1] == b"\x0f":
            message = data[1:].decode("utf-8", "replace")
            print("OTA result", message)
            return (
                last == total - 1
                and "OTA done" in message.splitlines()
                and not any(
                    word in message for word in ("ERR", "FAILED", "Not finished")
                )
            )
        if installing or len(data) != 3:
            raise ValueError("Érvénytelen OTA válasz")
        position = int.from_bytes(data[1:], "big")
        if data[0] == 0xF2 and last == total - 1 and position == total:
            installing = True
            print("Telepítés folyamatban")
            continue
        if data[0] != 0xF1 or position >= total or position not in (last, last + 1):
            raise ValueError("Érvénytelen OTA rész sorszám")
        retries = retries + 1 if position == last else 0
        if retries > MAX_RETRIES:
            raise RuntimeError("Túl sok OTA újraküldés")
        if debug and retries:
            print(f"\nÚjraküldés, {position + 1}. rész ({retries}/{MAX_RETRIES})")
        await send_part(client, image, position)
        last = position
        print(
            f"\r{last + 1}/{total} rész elküldve",
            end="\n" if last + 1 == total else "",
            flush=True,
        )


async def start_ota(
    ble_address: str, file_name: str, pin: str = DEFAULT_PIN, *, debug=False
) -> bool:
    with open(file_name, "rb") as f:
        image = f.read()
    print(f"Alkalmazásfájl, {check_image(image)}, {len(image)} bájt")
    address = normalized_address(ble_address)
    device = None
    if debug:
        print(f"Célcím {address} | {len(image)} bájt | {math.ceil(len(image) / PART)} rész")
        device = await scan_devices(address)
        if device is None:
            print("Ismételt keresés a megadott cím alapján (20 s)...")
    if device is None:
        device = await BleakScanner.find_device_by_address(address, timeout=20.0)
    if not device:
        raise ConnectionError("Az eszköz nem található")
    events = asyncio.Queue()
    disconnected = asyncio.Event()

    def on_disconnect(_client):
        disconnected.set()
        events.put_nowait(None)

    def notify(_handle, data):
        if data[:1] != b"\xef":  # informational flash capacity, not progress
            events.put_nowait(bytes(data))

    if debug:
        print(f"Kapcsolódás a vezérlőhöz ({device.address})...")
    async with BleakClient(
        device, disconnected_callback=on_disconnect, timeout=20.0
    ) as client:
        if not await asyncio.wait_for(authenticate(client, pin), AUTH_TIMEOUT * 3):
            return False
        await asyncio.wait_for(
            client.start_notify(UART_TX_CHAR_UUID, notify), PROGRESS_TIMEOUT
        )
        if debug:
            print(f"OTA értesítések engedélyezve. Küldés {MTU} bájtos darabokban.")
        if not await transfer(client, image, events, debug=debug):
            return False
        await asyncio.wait_for(disconnected.wait(), 20.0)
        return True


def isValidAddress(address):
    mac_regex = re.compile(r"^([0-9A-Fa-f]{2}[:\-]){5}[0-9A-Fa-f]{2}$")
    uuid_regex = re.compile(
        r"^[{]?[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}[}]?$"
    )

    if address is None:
        return False

    return bool(mac_regex.match(address)) or bool(uuid_regex.match(address))


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="BLE OTA küldő (FanController)", allow_abbrev=False)
    ap.add_argument("address", nargs="?", help="BLE cím, kereséskor opcionális")
    ap.add_argument("file", nargs="?", help="firmware .bin")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--scan", action="store_true", help="csak BLE-keresés, feltöltés nélkül")
    mode.add_argument("--debug", action="store_true", help="keresés és diagnosztika, majd feltöltés")
    ap.add_argument("--pin", default=DEFAULT_PIN, help="BLE AUTH PIN")
    args = ap.parse_args(argv)
    if args.scan:
        if args.file is not None or (args.address is not None and not isValidAddress(args.address)):
            ap.error("--scan után csak egy opcionális BLE-cím adható meg")
        try:
            asyncio.run(scan_devices(args.address))
            return 0
        except KeyboardInterrupt:
            return 130
        except Exception as exc:
            print(f"BLE-keresési hiba ({type(exc).__name__}: {exc}). Ellenőrizd a Bluetooth-adaptert.")
            return 1
    if not args.address or not args.file:
        ap.error("A feltöltéshez cím és fájl szükséges. Kereséshez használd a --scan kapcsolót.")
    print(header)
    if not isValidAddress(args.address):
        print("Invalid Address", args.address)
        return 2
    if not path.isfile(args.file):
        print("File not found", args.file)
        return 2
    try:
        if asyncio.run(start_ota(args.address, args.file, args.pin, debug=DEBUG or args.debug)):
            print("OTA kész, az eszköz bontott.")
            return 0
    except asyncio.TimeoutError:
        print("Időtúllépés. Ellenőrizd a futó verziót újrapróbálkozás előtt.")
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"OTA hiba ({type(exc).__name__}): {exc}")
    print("OTA sikertelen vagy nincs visszaigazolás.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
