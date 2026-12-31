# FanController Diagnosztikai & Teszt Eszközök

## Installáció

A Bleak 3.1.0 használatához Python 3.10 vagy újabb szükséges.

```bash
python -m pip install "bleak>=3.1.0"
```

## Eszközök

### 1. `diag_client.py` — Diag napló lekérdezése BLE-n

A `/diag.log` fájlt olvassa le az eszközről. A napló **csak hibákat/diagnosztikát**
tárol (a rutin „sikeres/info" sorok nem), és az **első sora** mindig a stabil
firmware-verzió (`[ver]`, sticky):

```
[ver] 7.22.0
[boot] reason=BROWNOUT(9) heap=... min=...
[boot] loop-break idle n=...
[lowmem] heap=... min=... t=...s
[relay] 3 STUCK zone=...
[relay] no AC (mains/main relay) zone=...
[relay] 2 NOAC zone=...
[ota] bad magic=0x.. size=...
[ota] crc retry
```

A teljes lista magyarázattal a [README-ben](README.md#diagnosztikai-napló) van.

**Használat:**

```bash
# Parancssorból / PowerShell-ből:
python3 diag_client.py

# Paraméterekkel:
python3 diag_client.py --pin 123456 --address AA:BB:CC:DD:EE:FF --clear
```

**Windows SmartScreen blokk:** Ha az inteligens alkalmazáskezelés nem engedi futtatni, használj **PowerShell**-t (Win+X → PowerShell) vagy **cmd**-t, ne kettős kattintást.

**Opciók:**
- `--pin PIN` — BLE AUTH PIN (alapért: 123456)
- `--address MAC` — BLE cím (ha nincs, név alapján keres)
- `--clear` — napló törlése a lekérés után
- `--timeout N` — lekérés timeout másodpercben (alapért: 15)

**Kilépési kód:** `0` sikerült, `1` nincs meg az eszköz, `2` nem válaszol, `3` rossz PIN,
`4` a napló nem érkezett meg, `5` a törlés nem igazolt.

**Tip:** Futtatás közben időnként ellenőrizve (fejlesztéskor/edzéskor) azonnal látható az új reset/lowmem eset.

---

### 2. `fan_stress.py` — Fokozat-edzés / stressz-teszt

Folyamatosan váltogatja a ventilátor fokozatokat BLE-n, hogy gyorsabban reprodukálható legyen a "30-40 perc után leáll" hiba:

- Relé ki/be kapcsolgatás + fokozat-váltás = a legdurvább terhelés (induktív surge + BLE TX)
- Figyeli a BLE kapcsolat-leállás **idejét** és a **váltásszámot**
- Opcionálisan percenkénti diag-napló ellenőrzés: kiírja az új bejegyzéseket

**Használat:**

```bash
# Parancssorból / PowerShell-ből — végtelen edzés, 0→1→2→3 fokozat, 3 mp-enként:
python3 fan_stress.py

# 45 perc, durva relé-stressz, percenkénti reset-ellenőrzés, naplófájllal:
python3 fan_stress.py --duration 2700 --roller-toggle --check-interval 60 --log stress.log

# Gyors edzés újracsatlakozással (leállás után folytatja):
python3 fan_stress.py --dwell 1 --reconnect

# Egyedi fokozat-sorrend:
python3 fan_stress.py --levels 1,1,2,2,3,3
```

**Opciók:**
- `--pin PIN` — BLE AUTH PIN (alapért: 123456)
- `--address MAC` — BLE cím
- `--levels L1,L2,...` — fokozatok sorrendje (alapért: 0,1,2,3; 0 = ki)
- `--dwell N` — másodperc fokozatonként (alapért: 3)
- `--roller-toggle` — ROLLER ki/be a ciklusok között (durvább stressz)
- `--off-dwell N` — OFF állapot hossza (alapért: 1)
- `--cycles N` — ciklusok száma az egész futásra (0 = végtelen)
- `--duration N` — max futásidő másodpercben, újracsatlakozásokkal együtt (0 = korlátlan)
- `--check-interval N` — DIAG napló-ellenőrzés N mp-enként (0 = ki)
- `--reconnect` — leállás után újracsatlakozás
- `--reconnect-wait N` — várakozás újracsatlakozás előtt (alapért: 5)
- `--log FÁJL` — a kiírt sorok mentése szövegfájlba (hozzáfűz)

**Kilépési kód:** `0` a kért ciklusszám vagy futásidő letelt, `1` hiba, rossz PIN vagy
kapcsolatszakadás. Rossz PIN-nél `--reconnect` mellett is megáll, mert a vezérlő öt
próba után 60 mp-re zárol.

**Tipikus eredmények:**

| Kimenet | Jelentés |
|---|---|
| `KAPCSOLAT MEGSZAKADT 32.1 perc után` | reprodukáltad a leállást |
| `ÚJ RESET a diag naplóban! [boot]` + `reason=BROWNOUT` | tápoldali tüske (relé surge) |
| `ÚJ [lowmem]` | memóriaszivárgás |
| nincs szakadás 1+ órán | a javítások működnek |

---

### 3. `ota_diagnostic.py` — firmware .bin ellenőrzése feltöltés előtt

Eldönti, hogy a fájl ép alkalmazás-e, melyik laphoz készült (C3 vagy C6), és belefér-e
az alkalmazás-partícióba:

```bash
python3 ota_diagnostic.py build/c3/bin/FanController_OTA_debug.ino.bin
```

**Miért kell:** az első bájt (0xE9) önmagában nem elég, mert a `.bootloader.bin` és a
`.merged.bin` is ezzel kezdődik. Ellenőrzés nélkül a rossz, a csonka vagy a más laphoz
készült fájl csak a percekig tartó feltöltés után derülne ki. Ugyanezt a `sender/ota.py`
feltöltés előtt magától is ellenőrzi.

**Kilépési kód:** `0` feltölthető, `1` nem tölthető fel, `2` hibás használat vagy hiányzó fájl.

---

### 4. `serial_monitor.py` — soros monitor

Az USB-n küldött sorokat időbélyeggel írja ki, és küldeni is tud (`send`, `hex`). Ha
kihúzod vagy újraindítod az eszközt, magától visszacsatlakozik.

```bash
python -m pip install pyserial
python3 serial_monitor.py
```

A firmware alapból **nem** ír a soros portra, lásd a
[Közvetlen monitorozás](#közvetlen-monitorozás-fejlesztéskor) részt.

---

## Workflow: a "30-40 perc után leáll" hibát keresve

1. **Jelenlegi állapot ellenőrzése:**
   ```bash
   python3 diag_client.py
   ```
   Nézd meg, van-e `[boot] reason=BROWNOUT` → tápoldali instabilitás
   vagy `[lowmem]` → memóriaszivárgás.

2. **Edzés indítása (15-60 perc):**
   ```bash
   python3 fan_stress.py --duration 3600 --check-interval 60 --log stress.log
   ```
   Várd meg, hogy "leálljon", vagy akár 1 órán át fut (akkor jó a javítás).

3. **Eredmény elemzése:**
   - Mikor állt le? Hány váltás után?
   - `stress.log` és `diag_client.py` output → új `[boot] reason=...` vagy `[lowmem]`?

4. **OTA frissítés előtt:**
   ```bash
   python3 ota_diagnostic.py FanController_OTA_debug.ino.bin
   ```
   `✓ Ép alkalmazásfájl` esetén tölthető fel, különben kiírja, mi a baj vele.

---

## Gyakori Problémák

### "ModuleNotFoundError: No module named 'bleak'"
Windows alatt futtasd a `sender\setup_ota.bat` fájlt. A firmware könyvtárából
a `.venv\Scripts\python.exe diag_client.py` paranccsal használhatod ugyanazt
a környezetet. Az [OTA-küldő](sender/README.md#windowsos-indítás) indítója
automatikusan felismeri ezt a környezetet.

### Windows: SmartScreen blokkolja a futtatást
Az "inteligens alkalmazáskezelés" (Windows Defender SmartScreen) blokkolja a letöltött .py és .bat fájlokat.

**Megoldás: PowerShell vagy cmd parancssor használata**

1. **PowerShell megnyitása:**
   - Win+X → PowerShell
   - vagy: Start Menu → "PowerShell" keresés → jobb klikk → "Run as administrator"

2. **Mappához navigálás és futtatás:**
   ```powershell
   cd C:\Users\[felhasználó]\Desktop\FanController_OTA_debug
   python3 diag_client.py
   ```

3. **Alternatíva: cmd parancssor**
   ```cmd
   C:\>
   cd Documents\FanController_OTA_debug
   python3 fan_stress.py --duration 2700
   ```

**Megjegyzés:** Ha az ablak még így is bezáródik, a Python scriptek már pauzálnak az Enterre: nyomj Entert az ablak bezárásához.

### "Nem található a FanController"
- Kézi módban a BLE ki van kapcsolva, három kattintás kapcsolja vissza.
- Alvó eszköz nem látható, a gomb ébreszti. Egyszerre csak egy program csatlakozhat, zárd be a vezérlőt.
- `--address` megadása: `python3 diag_client.py --address AA:BB:CC:DD:EE:FF`

### "AUTH sikertelen"
- Rossz PIN? Alapért: `123456`. Próbáld `--pin`-nel.
- 5 hibás próba után a vezérlő 60 másodpercig semmilyen PIN-t nem fogad el. Várd ki, majd próbáld a helyes PIN-nel.

---

## Közvetlen monitorozás (fejlesztéskor)

USB-kapcsolattal a soros kimenet többet mutat, mint a BLE-napló. Használd a
`serial_monitor.py`-t vagy az Arduino IDE Serial Monitorát, 115200 baud sebességgel.

> **A soros kimenet alapból ki van kapcsolva.** A `Serial.begin(115200)` csak akkor fut
> le, ha a firmware forrásának elején a `DEBUG`, `OTA_DEBUG` vagy `BOOT_DIAG` kapcsolók
> **valamelyike** `1`. Kiadásban mindhárom `0`, ekkor a diagnózist BLE-n a
> `diag_client.py`-vel kell lekérni. Az OTA csomagonkénti részleteihez `OTA_DEBUG=1` kell.

---

## Verzió / Firmware

- **v7.6.3**: Diag napló bevezetése (reset ok, lowmem, sleep source)
- **v7.6.4**: OTA magic-byte ellenőrzés a félrevezető "Decryption error" helyett
- **v7.13.0**: AC-érzékelés a relé **bontó (NC) érintkezőjére** került (soros fan-tekercsek miatt), bekötés-leképezés a `FAN_SENSE_AC_MEANS_ENGAGED=0` makróval; a detektálás **LOW-alapú**, így az opto-kimeneti RC-szűrő kiesése sem ad téves STUCK-ot. A STUCK/NOAC diag-naplózás változatlan. A **soros kimenet egységesítve**: `Serial.begin` csak `DEBUG`/`OTA_DEBUG`/`BOOT_DIAG` valamelyikénél.
- **v7.14.0**: `RELAY_ROLLER`→`RELAY_MAIN` (görgő + ventilátor táp); **bootkori relé-önteszt** beragadt fő relé detektálással (`[relay] main stuck!` → failsafe); **CRC32 önteszt → OTA letiltás** FAIL-nél; **diag.log csak hibák** + sticky `[ver]` verziósor + `[relay]` cimkék (a `[sleep]`/health-check-OK info-sorok kivéve).

- **v7.22.0**: új naplósorok a hálózatkimaradásra (`[relay] no AC`) és a be nem húzó relére (`[relay] N NOAC`).

A további változások a [verhistory.md](verhistory.md) fájlban vannak.
