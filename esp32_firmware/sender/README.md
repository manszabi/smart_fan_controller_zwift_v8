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

## BLE-keresés és diagnosztika

Ébreszd fel a vezérlőt, és zárd be a vele kapcsolatban lévő programot.
A keresés 10 másodpercig tart. A listában a cím, a jelerősség (RSSI, dBm)
és az eszköznév látható. A `<< CÉLESZKÖZ` jelölés a megadott címet azonosítja.
Az azonos név vagy erősebb jel önmagában nem választ ki eszközt.

| `run.bat` beállítása | Parancs a `sender` könyvtárban | Működés |
|---|---|---|
| `set "MODE=scan"` | `run.bat --scan` | Csak listázás. Nincs csatlakozás, PIN vagy feltöltés. |
| `set "MODE=debug"` | `run.bat --debug` | Keresés, majd **feltöltés** a beállított címre. |
| `set "MODE=ota"` | `run.bat` az alapbeállításokkal | Normál feltöltés, külön lista nélkül. |

**Csak a frissített `run.bat` fogad kapcsolókat.** A korábbi változat figyelmen
kívül hagyhatja a `--scan` argumentumot és elindíthatja a feltöltést. Régi
indító mellett a `discover.py` fájlt használd. A frissített indítóban a
parancssori kapcsoló az adott futásra felülírja a `MODE` értékét.

Közvetlenül Pythonból is kereshetsz, a helyi környezet aktiválása után.

```console
python ota.py --scan
python ota.py --scan AA:BB:CC:DD:EE:FF
python discover.py
```

Cím nélkül minden találatot jelölés nélkül listáz. A `--scan` módhoz nem kell
firmware. Sikeres keresésnél üres lista esetén is 0 a kilépési kód, adapterhiba
esetén 1. A `--scan` és `--debug` együtt érvénytelen.

A `python ota.py --debug AA:BB:CC:DD:EE:FF firmware.bin` valódi frissítést indít.
Az `ota.py` eleji `DEBUG = True` ugyanezt kapcsolja be a feltöltésekhez.
Az alapérték `False`. A `--scan` mindkét beállítással csak keres.
Diagnosztikai módban a küldő kiírja a fájlméretet, a részek számát, a kapcsolat
lépéseit és az újraküldéseket. Ha a cél kimaradt a listából, a szokásos
20 másodperces cím szerinti keresést is megpróbálja.

## A fájl ellenőrzése

A küldő a csatlakozás előtt megnézi, hogy a fájl ép alkalmazás-e, és kiírja, melyik
laphoz készült (`XIAO ESP32-C3` vagy `XIAO ESP32-C6`). A bootloader-, a merged-, a csonka
és a más chiphez készült fájlt elutasítja. Azt, hogy a te eszközöd melyik lap, nem tudja
lekérdezni, ezért a kiírt lapnevet hasonlítsd össze a sajátoddal.

## Átvitel és kilépési kódok

Kapcsold ki a görgőt és a ventilátort, zárd be a vezérlőt, majd futtasd a
küldőt. A 7.20.0 firmware aktív kimenettel elutasítja az OTA-t. A küldő
sorrendben dolgozza fel a `0xF1` kéréseket, részenként legfeljebb ötször
ismétel. Írásra vagy a következő kérésre 30, telepítési eredményre 90,
sikerjelzés utáni bontásra 20 másodpercet vár.

- `0` – az összes rész elküldve, `OTA done` megérkezett és a kapcsolat bontva.
  Újracsatlakozás után a `diag_client.py` segítségével ellenőrizd a stabil verziót.
- `1` – hiba, időtúllépés vagy hiányzó nyugta. Ismétlés előtt ellenőrizd az eszközt.
- `2` – hibás argumentum, cím vagy hiányzó fájl. `130` – felhasználói megszakítás.

## Windowsos indítás

1. A `sender` mappában futtasd a `setup_ota.bat` fájlt. Python 3.10 vagy újabb szükséges. A telepítő a firmware mappájában létrehozza vagy újra használja a `.venv` környezetet. Ha a Bleak nem importálható, a telepítéshez internet kell. A telepítő nem indít feltöltést és nem írja át a `run.bat` fájlt.
2. Várd meg az `OK - bleak` üzenetet. A csomag ellenőrzéséhez nem kell bekapcsolni a vezérlőt.
3. Ellenőrizd a `run.bat` fájlban a címet és a jelenleg futó firmware PIN-jét. Az alapbeállítás a `sender` mappában lévő `firmware.bin` fájlt küldi. Csak a megfelelő laphoz készült `.ino.bin` alkalmazásképet másold oda ezen a néven.
4. A `run.bat` alapértelmezésben feltöltést indít. Csak kereséshez állítsd be a `MODE=scan` értéket. A kiválasztott Python útvonalát kiírja, a kilépési kódot továbbadja.

Az indító először a firmware saját `.venv` mappáját keresi, utána a főprojektét,
végül a `py -3` vagy `python` parancsot használja. Ha a kiválasztott környezetből
hiányzik a `bleak`, a feltöltés előtt leáll. A `setup_ota.bat` külön futtatható.

Ellenőrizd a címet és a fájlnevet, az alapértelmezett PIN-t telepítéskor
cseréld egyedire a firmware-ben és a hozzá kapcsolódó programokban.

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
python -m pip install "bleak>=3.1.0"
python ota.py "01:23:45:67:89:ab" "FanController_OTA_debug.ino.bin" --pin 123456
```

A feltöltendő fájl a sima **`*.ino.bin`** app-image (0xE9 magic) legyen — lásd a
fő `OTA_TROUBLESHOOTING.md`-t.
