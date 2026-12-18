"""
BLE OTA kuldo (CRC-s, firmware >= 7.9.0) a FanController_OTA_debug-hoz.
Eredet: fbiego ESP32_BLE_OTA protokoll. Reszletek/valtozasok: sender/README.md.
Hasznalat: python ota.py "01:23:45:67:89:ab" "FanController_OTA_debug.ino.bin" [--pin 123456]
[FIX-22] Firmware >= 7.19.0: az OTA elott AUTH:<pin> kell a ffe1 karakterisztikan.
"""

from os import path
import argparse
import asyncio
import math
import struct
import sys
import re
import zlib  # per-part CRC32 (zlib.crc32, egyezik a firmware crc32_zlib-jével)

try:
    from bleak import BleakClient, BleakScanner
except ModuleNotFoundError as exc:
    if __name__ != "__main__" or exc.name != "bleak":
        raise
    print(
        f'Hiányzik a bleak. Windows alatt futtasd a sender/setup_ota.bat fájlt, '
        f'majd a run.bat fájlt. Közvetlen indításhoz a telepítőparancs\n'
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
DEFAULT_PIN = "123456"
AUTH_TIMEOUT = 5.0

PART = 16000
MTU = 100

PROGRESS_TIMEOUT = 30.0
INSTALL_TIMEOUT = 90.0
MAX_RETRIES = 5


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


async def transfer(client, image, events):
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
        await send_part(client, image, position)
        last = position
        print(
            f"\r{last + 1}/{total} rész elküldve",
            end="\n" if last + 1 == total else "",
            flush=True,
        )


async def start_ota(ble_address: str, file_name: str, pin: str = DEFAULT_PIN) -> bool:
    with open(file_name, "rb") as f:
        image = f.read()
    if not image.startswith(b"\xe9") or len(image) > 0x150000:
        raise ValueError("Érvénytelen vagy túl nagy alkalmazásfájl")
    device = await BleakScanner.find_device_by_address(ble_address, timeout=20.0)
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

    async with BleakClient(
        device, disconnected_callback=on_disconnect, timeout=20.0
    ) as client:
        if not await asyncio.wait_for(authenticate(client, pin), AUTH_TIMEOUT * 3):
            return False
        await asyncio.wait_for(
            client.start_notify(UART_TX_CHAR_UUID, notify), PROGRESS_TIMEOUT
        )
        if not await transfer(client, image, events):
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
    print(header)
    ap = argparse.ArgumentParser(description="BLE OTA küldő (FanController)")
    ap.add_argument("address", help="BLE cím")
    ap.add_argument("file", help="firmware .bin")
    ap.add_argument("--pin", default=DEFAULT_PIN, help="BLE AUTH PIN")
    args = ap.parse_args(argv)
    if not isValidAddress(args.address):
        print("Invalid Address", args.address)
        return 2
    if not path.isfile(args.file):
        print("File not found", args.file)
        return 2
    try:
        if asyncio.run(start_ota(args.address, args.file, args.pin)):
            print("OTA kész, az eszköz bontott.")
            return 0
    except asyncio.TimeoutError:
        print("Időtúllépés. Ellenőrizd a futó verziót újrapróbálkozás előtt.")
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"OTA hiba ({type(exc).__name__})")
    print("OTA sikertelen vagy nincs visszaigazolás.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
