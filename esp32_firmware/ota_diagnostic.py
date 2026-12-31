#!/usr/bin/env python3
"""
ota_diagnostic.py — egy firmware .bin fájl ellenőrzése feltöltés előtt.

Megnézi, hogy a fájl ép, OTA-val feltölthető alkalmazás-e, melyik laphoz készült,
és belefér-e az alkalmazás-partícióba (partitions_custom.csv).

Használat:
    python3 ota_diagnostic.py build/c3/bin/FanController_OTA_debug.ino.bin

Kilépési kód: 0 = feltölthető, 1 = nem tölthető fel, 2 = hibás használat vagy hiányzó fájl.
"""

import argparse
import hashlib
import sys
from pathlib import Path

PARTITIONS = Path(__file__).resolve().parent / "partitions_custom.csv"
BOARDS = {5: "XIAO ESP32-C3", 13: "XIAO ESP32-C6"}  # esp_chip_id_t
APP_DESCRIPTOR = bytes.fromhex("3254cdab")  # esp_app_desc_t, 0x20-nál az alkalmazásfájlban


def app_partitions(csv: Path = PARTITIONS) -> dict[str, int]:
    """Az alkalmazás-partíciók neve és mérete bájtban."""
    sizes = {}
    for line in csv.read_text(encoding="utf-8").splitlines():
        fields = [field.strip() for field in line.partition("#")[0].split(",")]
        if len(fields) >= 5 and fields[1] == "app":
            sizes[fields[0]] = int(fields[4], 0)
    return sizes


def problems(image: bytes, limit: int) -> list[str]:
    """Miért nem tölthető fel a fájl OTA-val. Üres lista: feltölthető."""
    if not image:
        return ["A fájl üres."]
    if image[:2] == b"\x1f\x8b":
        return ["Ez GZIP-tömörített fájl. Csomagold ki, a nyers *.ino.bin kell."]
    if image[0] != 0xE9:
        return [f"Az első bájt 0x{image[0]:02X}, 0xE9 kellene. Ez nem alkalmazásfájl, "
                "az eszköz „rossz firmware” hibával utasítaná el."]
    if image[0x20:0x24] != APP_DESCRIPTOR:
        return ["Ez bootloader vagy összefűzött (merged) fájl. Az OTA-hoz a sima *.ino.bin kell."]
    found = []
    if int.from_bytes(image[12:14], "little") not in BOARDS:
        found.append("Nem XIAO ESP32-C3-hoz vagy ESP32-C6-hoz készült.")
    if hashlib.sha256(image[:-32]).digest() != image[-32:]:
        found.append("Az ellenőrzőösszeg hibás, a fájl csonka vagy sérült.")
    if len(image) > limit:
        found.append(f"Nem fér el az alkalmazás-partícióban ({limit} bájt).")
    return found


def main() -> int:
    sys.stdout.reconfigure(errors="replace")  # ✓/✗ fájlba irányítva Windowson
    ap = argparse.ArgumentParser(description="Firmware .bin ellenőrzése OTA-feltöltés előtt")
    ap.add_argument("file", type=Path, help="pl. build/c3/bin/FanController_OTA_debug.ino.bin")
    path = ap.parse_args().file
    try:
        image = path.read_bytes()
    except OSError as exc:
        print(f"A fájl nem olvasható: {exc}")
        return 2

    partitions = app_partitions()
    limit = min(partitions.values())
    print(f"Fájl:       {path}")
    print(f"Méret:      {len(image)} bájt, az alkalmazás-partíció {len(image) * 100 // limit}%-a")
    for name, size in partitions.items():
        print(f"Partíció:   {name}, {size} bájt")
    found = problems(image, limit)
    for problem in found:
        print(f"✗ {problem}")
    if found:
        return 1
    print(f"Lap:        {BOARDS[int.from_bytes(image[12:14], 'little')]}")
    print("✓ Ép alkalmazásfájl, OTA-val feltölthető. Ellenőrizd, hogy a te lapodhoz készült-e.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
