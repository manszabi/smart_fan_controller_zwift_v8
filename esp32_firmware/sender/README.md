# BLE OTA küldő (CRC-s, firmware ≥ 7.9.0)

Ez a projekt **saját OTA-küldője** (`ota.py`), a `FanController_OTA_debug`
firmware párja. Itt, ebben a repóban karbantartott — ez a kanonikus küldő a
**v7.9.0+** firmware-hez (`[FIX-ESP-34]` per-part CRC32 + újraküldés).

> Eredet: a [BLE_OTA_Python](https://github.com/fbiego/ESP32_BLE_OTA_Arduino)
> (fbiego) protokollra épül; innen kiindulva, a firmware CRC-s protokolljához
> igazítva. A küldő mostantól ehhez a repóhoz tartozik — **nincs külön sender
> repó**, a változásokat itt kell követni.

## Mi változott (`[FIX-19]`)

A `send_part()` a `0xFC` part-vége csomagba mostantól **4 byte CRC32-t** is tesz
(big-endian), a part hasznos adatára számolva:

```
[0xFC][len_hi][len_lo][pos_hi][pos_lo][crc24][crc16][crc8][crc0]
```

A CRC `zlib.crc32` — pontosan egyezik a firmware `crc32_zlib()`-jével
(önteszt: `crc32("123456789") == 0xCBF43926`).

Az **újraküldés** külön kód nélkül működik: ha a fogadó CRC-hibát talál, ugyanazt
a partot kéri újra `0xF1`-gyel, amit a meglévő `handle_rx` → `send_part(nxt)`
automatikusan kiszolgál. Hibás vonalon `MAX_PART_RETRY` (firmware: 5) felett az
eszköz abortál (`0x0F "ERR: CRC fail part N"`), amit a küldő kiír és kilép.

## Bontás OTA közben (`[FIX-21]`)

Ha az eszköz a feltöltés közben **eredmény (`0x0F`) nélkül bont** (reset,
áramszünet, hatótávon kívül kerülés), a küldő eddig a `while not ota_done`
ciklusban **örökké várt**. Mostantól az eredményre *vagy* a bontásra vár
(amelyik előbb jön), és bontáskor `OTA FAILED — az eszköz eredmény nélkül
bontott` üzenettel kilép.

## PIN-es hitelesítés (`[FIX-22]`, firmware ≥ 7.19.0)

A v7.19.0 firmware (`[FIX-ESP-66]`) az OTA-karakterisztikán **csak sikeres
`AUTH:<pin>` után** fogad csomagot; enélkül `0x0F "ERR: AUTH_REQUIRED"` a válasz.
Az `ota.py` ezért a feltöltés előtt a ventilátor-karakterisztikára (`ffe1`) elküldi
az `AUTH:<pin>`-t, és csak `AUTH_OK` után kezd. A PIN a `--pin` kapcsolóval adható
meg (alapértelmezés: `123456`, a firmware `BLE_AUTH_PIN`-je):

```bash
python ota.py "01:23:45:67:89:ab" "firmware.bin" --pin 123456
```

Windows-on a `run.bat` elején a `PIN` változót állítsd át. Lehetséges üzenetek:

- `AUTH sikertelen: hibas PIN` — rossz `--pin`.
- `AUTH LEZARVA` — 5 hibás próbálkozás után **60 mp-ig** az eszköz semmilyen PIN-t
  nem fogad el, és ez **újracsatlakozással sem kerülhető meg** (`[FIX-ESP-67]`).
  Várj egy percet, és próbáld újra a helyes PIN-nel.

Az új `ota.py` a régebbi (7.9.0–7.18.x) firmware-rel is működik: ott is létezett
az `AUTH:` parancs, az OTA-csatorna egyszerűen nem kérte.

Mellékesen javítva: sikeres OTA után a 20 s-os „reboot/disconnect" várakozás
lejártakor Python 3.8–3.10 alatt kivétellel összeomlott a script (`asyncio.TimeoutError`
≠ `TimeoutError`), és a konzolra nem kódolható karakter (pl. cp852-es Windows-konzol,
átirányított kimenet) sem dob már hibát.

## ⚠️ Nincs visszafelé kompatibilitás

A v7.9.0 firmware az **5 byte-os** (CRC nélküli) `0xFC`-t **eldobja**. Tehát:
- a **régi** `ota.py` a v7.9.0 firmware-rel **nem** működik,
- ez az **új** `ota.py` a **régi** firmware-rel **nem** működik.

Az új firmware első feltöltése USB-n történjen.

## Használat

```bash
pip install bleak
python ota.py "01:23:45:67:89:ab" "FanController_OTA_debug.ino.bin" --pin 123456
```

A feltöltendő fájl a sima **`*.ino.bin`** app-image (0xE9 magic) legyen — lásd a
fő `OTA_TROUBLESHOOTING.md`-t. Hibakereséshez a fájl tetején `DEBUG = True`.
