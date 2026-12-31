# Konfiguráció – Smart Fan Controller

A program a `settings.json` fájlból olvassa a beállításokat. Ha ez a fájl még nem létezik, az induláskor automatikusan létrejön a beépített **default sablonból** (`settings.default.json`) másolva. A kommentezett referenciát lásd: `settings.example.jsonc`.

A `--settings PATH` a vezérlőnél és a Zwift-segédnél is felülírja az alapértelmezett helyet. A relatív útvonal az indítási könyvtárhoz képest értendő. Forrásból futtatva a projekt gyökerében, hordozható kiadásban az EXE mellett marad a fájl. Telepített csomagnál a felhasználó saját mappája az alapértelmezés.

| Rendszer | Beállításfájl |
|---|---|
| Windows | `%APPDATA%\SmartFanController\settings.json` |
| Linux | `$XDG_CONFIG_HOME/smart-fan-controller/settings.json` vagy `~/.config/smart-fan-controller/settings.json` |
| macOS | `~/Library/Application Support/SmartFanController/settings.json` |

Korábbi pip-telepítésből a meglévő fájlt másold át, vagy add meg az útvonalát. A program nem keres automatikusan jelszót más mappákban.


---

## Konfigurációs fájlok

| Fájl | Szerep |
|------|--------|
| `settings.json` | **A te beállításaid.** Ezt szerkeszted; ezt olvassa a program. Első indításkor jön létre. |
| `smart_fan_controller/config/settings.default.json` | **Beépített default sablon** (package data, verziókövetett). Ebből készül a `settings.json` első indításkor. |
| `settings.example.json` | A default pontos, gép-olvasható másolata (kényelmi sablon). |
| `settings.example.jsonc` | Ugyanazok az értékek **kommentekkel** – ez a dokumentált referencia. |

**Betöltési logika (`load_settings`):**

1. Ha a `settings.json` **nem létezik**, a program megpróbálja átmásolni a default sablont:
   - előbb az aktuális könyvtárban (CWD) lévő `settings.default.json`-t (ha van saját felülíró sablonod),
   - majd a beépített package data sablont.
2. Beolvassa a `settings.json`-t, és minden mezőt validál. **Hibás mező esetén** az adott mező alapértelmezett értéke marad érvényben (figyelmeztetéssel), a többi beállítás betöltődik.
3. Ha semmilyen sablon nem érhető el, a beépített (hardcoded) alapértelmezések lépnek életbe.

> ℹ️ A `settings.example.json` és `.jsonc` mindig a `settings.default.json`-t tükrözi; ezt automatikus teszt is őrzi, így a sablonok nem csúsznak el a tényleges alapértelmezésektől.

### Kétféle hiba – kétféle hatókör

A program kétféleképpen reagál a hibákra, attól függően, hogy **érték-hiba** vagy **szintaxis-hiba** történt:

| | **Rossz ÉRTÉK** (érvényes JSON) | **Rossz JSON SZINTAXIS** |
|---|---|---|
| **Példa** | `"ftp": "kétszáz"` (szöveg szám helyett) | hiányzó vessző, zárójel, lezáratlan idézőjel |
| **JSON értelmezhető?** | ✅ Igen | ❌ Nem |
| **Hatókör** | Csak az érintett **mező** | A **teljes fájl** |
| **Jó értékek sorsa** | ✅ Megmaradnak | ❌ Mind elvész (teljes default) |
| **Log** | mezőnként figyelmeztetés | egyetlen "beolvasási hiba" + sor/oszlop |

> ⚠️ **Gyakorlati tanács:** ha JSON szintaxis hibát látsz a logban, és váratlanul **minden** alapértelmezett, akkor egyetlen elgépelés (hiányzó vessző, zárójel, lezáratlan idézőjel) az egész fájlt blokkolja. A hibaüzenet megadja a pontos sort és oszlopot (pl. `Expecting ',' delimiter: line 5 column 5`) – érdemes JSON-validátorral vagy a megadott sor/oszlop alapján ellenőrizni.

> 💾 **Automatikus mentés szintaxis-hibánál:** ha a `settings.json` JSON szintaxisa hibás – vagy érvényes JSON ugyan, de nem beállítás-objektum (pl. lista került a fájl tetejére) –, a program a default-okra váltás **előtt** félreteszi a hibás fájlt `settings.json.incorrect` néven. Így a sok kézi szerkesztésed **nem vész el** akkor sem, ha a program később (pl. HUD ablakpozíció mentésekor) felülírná a `settings.json`-t a default értékekkel. Teendő: nyisd meg a `settings.json.incorrect` fájlt, javítsd ki a hibát (a logban jelzett sor/oszlop alapján), majd nevezd vissza `settings.json`-ra. Megjegyzés: a `.incorrect` mindig a legutóbbi hibás verziót őrzi (felülíródik).

> 🔤 **Elgépelt szekciónevek:** ha a fájl felső szintjén ismeretlen szekció szerepel (pl. `"power_zone"` a `"power_zones"` helyett), a program ⚠ figyelmeztetéssel nevesíti a logban – így az elgépelés nem veszik el csendben. Ugyanígy figyelmeztet, ha egy létező szekció **értéke** nem objektum (pl. `"power_zones": 42`, vagy egy elcsúszott idézőjel miatt szöveg lett): ilyenkor az egész szekció figyelmen kívül marad, és minden mezője az alapértelmezettre esik vissza.

A HUD és a Zwift-segéd az olvasástól a fájlcseréig ugyanazt a `settings.json.lock` fájlt zárolja. Az üres fájl mentés után is megmarad. Az ideiglenes fájl és az új másolat POSIX rendszeren `0600` móddal, Windows alatt a tulajdonosnak hozzáférést adó védett jogosultságlistával készül. A mentés a Zwift-jelszó nyílt szöveges tárolásának kockázatát önmagában nem szünteti meg.

> 🔒 **Atomikus mentés:** amikor a program ír a `settings.json`-ba (HUD beállítások, Zwift belépési adatok), azt temp fájl + átnevezés párossal, atomikusan teszi. Írás közbeni leállás (áramszünet, kill) így nem hagyhat csonka fájlt – vagy a régi, vagy az új teljes tartalom marad meg.

---

## Gyors kezdés

1. Indítsd el a programot egyszer – ekkor automatikusan létrejön a `settings.json` az alapértelmezésekkel. (Vagy másold kézzel a `settings.example.json`-t `settings.json` néven.)
2. Állítsd be az FTP értékedet (`power_zones.ftp`), és szükség esetén a cooldown-t (`global_settings.cooldown_seconds`).
3. Válaszd ki az adatforrást (`datasource.power_source`, `datasource.hr_source`).
4. Ha BLE ventilátort használsz, állítsd be a `ble_fan.device_name` mezőt (vagy hagyd `null`-on az auto-discovery-hez).
5. Indítsd el: `python zwift_fan_controller.py`

---

## Globális beállítások (`global_settings`)

| Mező | Típus | Tartomány | Alapértelmezett | Leírás |
|------|-------|-----------|-----------------|--------|
| `cooldown_seconds` | int | 0–600 | 120 | Cooldown idő zóna csökkentésnél (másodperc). 0 = azonnali váltás (nincs cooldown). |
| `buffer_seconds` | int | 1–60 | 3 | Gördülő átlag ablak **másodpercben** (fallback ha forrás-specifikus nincs). |
| `minimum_samples` | int | 1–600 | 6 | Minimum minta érvényes átlaghoz (fallback). |
| `buffer_rate_hz` | int | 1–60 | 4 | Várt mintavételi frekvencia Hz-ben – a puffer méretkorlátját adja (`buffer_seconds × buffer_rate_hz`), az ablak hosszát nem (fallback). |
| `dropout_timeout` | int | 1–300 | 5 | Adatforrás kiesés timeout másodpercben (fallback). |
| `logging` | bool | – | true | Globális loggolás be/ki. Ha `false`, nincs sem fájl-, sem konzol-loggolás (teljes némaság) – csak az indítási összefoglaló jelenik meg. |
| `log_directory` | string\|null | – | null | Log fájlok könyvtára. `null` = a beállításfájl könyvtára. Fájlok: `smart_fan_controller.log`, `ble_devices.log`, `ant_devices.log`. Ha a megadott könyvtár nem létezik vagy nem írható, automatikusan az alapértelmezett naplómappát használja. |

### Validációs viselkedés

A beállítások betöltésekor minden mező típus- és tartomány-ellenőrzésen megy
keresztül. Érvénytelen érték esetén az **alapértelmezett marad**, és
figyelmeztetés (⚠) kerül a logba.

**Numerikus mezők (`_from_dict_int`):**

| Bemenet | Eredmény | Figyelmeztetés |
|---------|----------|----------------|
| Tartományon belüli egész (pl. `5`) | elfogadva | – |
| Egész értékű float (pl. `5.0`) | konvertálva (`5`) | – |
| Törtrészes float (pl. `5.7`) | default marad | ⚠ törtrész nem elfogadott |
| Tartományon kívül (pl. `9999`, `-1`) | default marad | ⚠ tartomány |
| Bool (`true`/`false`) | default marad | ⚠ (a bool nem egész) |
| String vagy egyéb típus | default marad | ⚠ tartomány |
| Hiányzó kulcs | default marad | – |

**Kereszt-validáció (`__post_init__`):** a `minimum_samples` nem lehet nagyobb
mint `buffer_seconds × buffer_rate_hz`. Ha mégis, akkor a maximumra
(`buffer_seconds × buffer_rate_hz`) csökken + ⚠. Ez minden példányosításnál
érvényesül, nem csak betöltéskor.
_Példa:_ `buffer_seconds=3`, `buffer_rate_hz=2` → max `6`; ha `minimum_samples=100`, akkor `6`-ra korrigálódik. Az első átlag a hatodik mintánál készül. A tényleges minimum az indítási összefoglalóban látható.

**`log_directory` kezelés:**

| Bemenet | Eredmény | Figyelmeztetés |
|---------|----------|----------------|
| `null`, `"null"` string (kis/nagybetű, trimmelt), vagy hiányzó kulcs | beállításfájl könyvtára | – (csendes) |
| Valódi útvonal (pl. `"/var/log"`) | trimmelve elmentve | – |
| Üres / whitespace string (`""`, `"   "`) | beállításfájl könyvtára | ⚠ üres érték |
| Rossz típus (`123`, `true`, lista, dict) | beállításfájl könyvtára | ⚠ string vagy null kell |

**Runtime feloldás** (ha valódi útvonalat adtak meg):

| Helyzet | Eredmény | Figyelmeztetés |
|---------|----------|----------------|
| Könyvtár létezik, írható | használja | – |
| Nem létezik, de létrehozható | létrehozza (szülőkkel), használja | – |
| Nem hozható létre / nem írható | alapértelmezett naplómappa | ⚠ nem elérhető |

---

## Teljesítmény zóna határok (`power_zones`)

| Mező | Típus | Tartomány | Alapértelmezett | Leírás |
|------|-------|-----------|-----------------|--------|
| `ftp` | int | 0–1000 | 200 | Funkcionális küszöbteljesítmény (watt). |
| `min_watt` | int | 0–1000 | 0 | Minimális érvényes watt. |
| `max_watt` | int | 0–3000 | 1000 | Maximális érvényes watt. Az ennél nagyobb mérés hibásnak számít és kimarad. Ha 1000 W felett sprintelsz, emeld meg, például 2000-re. |
| `z1_max_percent` | int | 1–100 | 60 | Z1 felső határ az FTP %-ában. |
| `z2_max_percent` | int | 1–100 | 89 | Z2 felső határ az FTP %-ában. |
| `zero_power_immediate` | bool | – | false | Ha true, 0W → azonnali LEVEL:0 (cooldown nélkül). Csak `power_only` és `higher_wins` módban hat (lásd lent). |

**Zóna kiosztás:**

- **Z0:** 0W – ventilátor kikapcsolva
- **Z1:** 1W – FTP × z1_max_percent%
- **Z2:** FTP × z1_max_percent% + 1 – FTP × z2_max_percent%
- **Z3:** FTP × z2_max_percent% + 1 – max_watt

**Validáció:** 
- Ha `min_watt >= max_watt`, **mindkét** mező az alapértelmezésre áll (`min_watt=0`, `max_watt=1000`) + ⚠. Ugyanígy `z1_max_percent >= z2_max_percent` esetén mindkét százalék a defaultra (`z1=60`, `z2=89`) + ⚠.
- A `power_zones` számmezői **csak egész értéket** fogadnak el (a `200.0` egész float is elutasításra kerül, szemben a `global_settings`-szel) – ez tudatos, szigorúbb ellenőrzés.
- A `zero_power_immediate` mező szigorú típusellenőrzés alatt áll: csak a `true` és `false` logikai értékek (JSON boolean) elfogadottak. 
  - **Hibás érték:** `"true"` (string), `"tue"` (typo), `1` vagy `0` (egész szám), `null`, vagy bármilyen egyéb érték
  - **Viselkedés:** a hibás érték figyelmeztetéssel (`⚠ Érvénytelen 'zero_power_immediate' érték: ...`) az alapértelmezés (false) marad, és a többi beállítás betöltődik
  - **Helyes formátum:** `"zero_power_immediate": true` vagy `"zero_power_immediate": false` (JSON boolean, nem string)

---

## Szívfrekvencia zónák (`heart_rate_zones`)

| Mező | Típus | Tartomány | Alapértelmezett | Leírás |
|------|-------|-----------|-----------------|--------|
| `enabled` | bool | – | true | Ha false, HR adatok csak megjelennek de nem befolyásolják a ventilátort. |
| `max_hr` | int | 100–220 | 185 | Maximális szívfrekvencia (bpm). |
| `resting_hr` | int | 30–100 | 60 | Pihenő szívfrekvencia (bpm). |
| `zone_mode` | string | lásd lent | `"higher_wins"` | Zóna kombináció módja. |
| `z1_max_percent` | int | 1–100 | 70 | Z1 felső határ a max_hr %-ában. |
| `z2_max_percent` | int | 1–100 | 80 | Z2 felső határ a max_hr %-ában. |
| `valid_min_hr` | int | 30–100 | 30 | Érvényes HR alsó határ szűréshez. |
| `valid_max_hr` | int | 150–300 | 220 | Érvényes HR felső határ szűréshez. |
| `zero_hr_immediate` | bool | – | false | Ha true, 0 HR zóna → azonnali LEVEL:0 (cooldown nélkül). Csak `hr_only` és `higher_wins` módban hat (lásd lent). |

**Zóna módok:**

- `"power_only"` – csak a teljesítmény zóna dönt (HR figyelmen kívül) – ilyenkor `hr_source` állítható `null`-ra
- `"hr_only"` – csak a HR zóna dönt (power figyelmen kívül) – ilyenkor `power_source` állítható `null`-ra
- `"higher_wins"` – a kettő közül a magasabb zóna érvényesül

**Az azonnali leállítás (`zero_*_immediate`) hatóköre:**

Mindkét kapcsoló **csak arra a metrikára** vonatkozik, amelyik az adott
zónamódban ténylegesen dönt:

| Zónamód | `zero_power_immediate` | `zero_hr_immediate` |
|---|---|---|
| `power_only` | ✔ hat | ✘ hatástalan |
| `hr_only` | ✘ hatástalan | ✔ hat |
| `higher_wins` | ✔ hat | ✔ hat |

Enélkül az *ignorált* forrás nulla értéke is törölte volna a cooldown-t:
`power_only` módban egy levett pulzusmérő azonnal leállította volna a
ventilátort, `hr_only` módban pedig a gurulás közbeni 0 W – mindkét esetben
felülírva a felhasználó cooldown-beállítását.

**HR zóna kiosztás:**

- **Z0:** resting_hr alatt
- **Z1:** resting_hr – max_hr × z1_max_percent%
- **Z2:** max_hr × z1_max_percent% + 1 – max_hr × z2_max_percent%
- **Z3:** max_hr × z2_max_percent% felett

**Validáció:**
- Az `enabled` és `zero_hr_immediate` mezők szigorú típusellenőrzés alatt állnak: csak a `true` és `false` logikai értékek (JSON boolean) elfogadottak.
  - **Helyes formátum:** `"enabled": true` vagy `"zero_hr_immediate": false` (JSON boolean, nem string)
  - **Hibás érték:** `"true"` (string), `1` vagy `0` (egész szám), `null`, vagy bármilyen egyéb érték
  - **Viselkedés:** a hibás érték figyelmeztetéssel az alapértelmezés marad, és a többi beállítás betöltődik

---

## BLE ventilátor kimenet (`ble_fan`)

Az ESP32 BLE vezérlőhöz való csatlakozás beállításai. A program `LEVEL:N` (N=0–3) parancsokat küld a GATT karakterisztikára.

> **Megjegyzés:** ezt a szekciót korábban `ble` néven hívták. A régi `ble` kulcsot a program még elfogadja (deprecation figyelmeztetéssel), de érdemes átnevezni `ble_fan`-ra.

> A mellékelt `FanController_OTA_debug.ino` (XIAO ESP32-C3/C6, 7.22.0) a vezérléshez és az OTA-hoz is PIN-t kér. Cseréld a nyilvános gyári értéket egyedire. Beállított PIN mellett kizárólag az `AUTH_OK` nyitja meg a vezérlést. `AUTH_LOCKED` esetén a program legalább 60 másodpercet vár, `AUTH_FAIL` után javítsd a PIN-t és indítsd újra a programot.


| Mező | Típus | Tartomány | Alapértelmezett | Leírás |
|------|-------|-----------|-----------------|--------|
| `device_name` | string/null | – | null | BLE eszköz neve. `null`, `""`, `"null"` vagy `"none"` → auto-discovery. |
| `scan_timeout` | int | 1–60 | 10 | BLE keresés timeout (mp). |
| `connection_timeout` | int | 1–60 | 15 | Csatlakozási timeout (mp). |
| `reconnect_interval` | int | 1–60 | 5 | Újracsatlakozás várakozási ideje (mp). |
| `max_retries` | int | 1–100 | 10 | Max újrapróbálkozás, utána 30s cooldown, majd új keresés. |
| `command_timeout` | int | 1–30 | 3 | GATT write timeout (mp). |
| `service_uuid` | string | – | `0000ffe0-...` | BLE service UUID. |
| `characteristic_uuid` | string | – | `0000ffe1-...` | BLE characteristic UUID. |
| `pin_code` | int/string/null | – | `"123456"` | Alkalmazás szintű PIN. `null` csak PIN nélküli eszköznél használható. Ha a vezérlő mégis PIN-t kér, a program bontja a kapcsolatot, és a HUD „PIN FAIL”-t mutat. |

**Auto-discovery:** ha `device_name` `null`, üres, `"null"` vagy `"none"` (kis-nagybetű érzéketlen), a program automatikusan megkeresi a `service_uuid`-t hirdető eszközt. A talált eszközök a `ble_devices.log` fájlba kerülnek.

**PIN kód:** megadható int-ként (`123456`) vagy string-ként (`"012345"` ha vezető nulla szükséges). Max 20 karakter. Az ESP32 firmware alapértelmezett PIN-je `123456` – ha módosítod az `FanController_OTA_debug.ino`-ban (`BLE_AUTH_PIN`), itt is frissítsd.

---

## Adatforrás beállítások (`datasource`)

### Forrás kiválasztása

| Mező | Értékek | Alapértelmezett | Leírás |
|------|---------|-----------------|--------|
| `power_source` | `"antplus"`, `"ble"`, `"zwiftudp"`, `null` | `"zwiftudp"` | Teljesítmény adatforrás. `null` = kikapcsolva. |
| `hr_source` | `"antplus"`, `"ble"`, `"zwiftudp"`, `null` | `"zwiftudp"` | Szívfrekvencia adatforrás. `null` = kikapcsolva. |

A power és HR különböző forrásból is jöhet (pl. `power_source: "antplus"`, `hr_source: "ble"`). Ha az érték `null`, az adott szenzorhoz nem csatlakozik semmilyen forrás – hasznos ha a `zone_mode` miatt az egyik adat nem szükséges (pl. `"hr_only"` módban `power_source: null`).

### Forrás-specifikus buffer beállítások

Minden forrásnak saját buffer paraméterei vannak. Ha nincs megadva, a globális fallback értékek érvényesek.

| Prefix | Forrás | Mezők |
|--------|--------|-------|
| `BLE_` | BLE szenzorok | `BLE_buffer_seconds`, `BLE_minimum_samples`, `BLE_buffer_rate_hz`, `BLE_dropout_timeout` |
| `ANT_` | ANT+ szenzorok | `ANT_buffer_seconds`, `ANT_minimum_samples`, `ANT_buffer_rate_hz`, `ANT_dropout_timeout` |
| `zwiftUDP_` | Zwift UDP | `zwiftUDP_buffer_seconds`, `zwiftUDP_minimum_samples`, `zwiftUDP_buffer_rate_hz`, `zwiftUDP_dropout_timeout` |

**Validáció:** `minimum_samples` nem lehet nagyobb mint `buffer_seconds × buffer_rate_hz`.
Tartományok forrásonként: `buffer_seconds` 1–60, `minimum_samples` 1–600,
`buffer_rate_hz` 1–60, `dropout_timeout` 1–300 (azonosak a globális
fallback mezőkével).

A beépített Zwift-lekérdező használatakor a `zwiftUDP_dropout_timeout` legyen hosszabb a `zwift_api.poll_interval` értékénél. Ha kisebb vagy egyenlő, a vezérlő futás közben `ceil(2 × poll_interval + 5)` másodpercre emeli és figyelmeztet. Így 20 s periódus mellett 45 s a határ. Ez késlelteti a kiesés felismerését is. A JSON változatlan marad.

**A `*_dropout_timeout` a HUD-ot is vezérli.** Ennyi csend után a forrás
kijelzett watt/pulzus értéke „– – –” lesz, és ugyanekkor a forrás
szenzorsora (BLE SEN. / ANT+ SEN. / ZWIFT) FAIL-t villog – a kettő együtt
vált (a kiesés-figyelő másodperces ütemezése miatt legfeljebb ~1 s
eltéréssel).

**A ventilátor kiesésnél nem áll le.** Auto módban a ventilátor az utolsó
fokozaton marad, és amint az adat visszajön, az vezérel tovább. Ha 30 percig
egyáltalán nem érkezik döntő adat (`power_only`: watt, `hr_only`: pulzus,
`higher_wins`: egyik sem), biztonsági okból `LEVEL:0` megy ki. Ez fix érték,
nem állítható. `higher_wins` módban egyetlen forrás kiesésekor a megmaradt
forrás dönt tovább. A program bezárása és – `hud.close_at_zwiftapp_exe`
mellett (Windows) – a Zwiftből kilépés továbbra is azonnal leállítja a
ventilátort.

**Az átlagolási ablak időalapú.** A `buffer_seconds` valós másodperceket
jelent: egy minta akkor esik ki, ha ennél régebbi – függetlenül attól,
milyen sűrűn érkezik az adat. A `buffer_rate_hz` csak a puffer
méretkorlátját (`buffer_seconds × buffer_rate_hz` minta) adja.

Ez a különböző sebességű források miatt fontos. A Zwift HTTPS API 3
másodpercenként kérdezhető le (~0.33 Hz), így a 10 s × 3 Hz = 30 mintás
puffer korábban **90 másodpercnyi** adatot tartott – a ventilátor másfél
perces átlagot követett. A BLE/ANT+ forrásoknál (4 Hz, egyezik a
beállítottal) a viselkedés változatlan: ott a 3 s × 4 Hz = 12 minta
tényleg 3 másodpercnyi adat.

Ha egy forrás a vártnál is lassabb, a program mindig megtartja az
`minimum_samples`-nek megfelelő legfrissebb mintát, hogy soha ne maradjon
átlag – és így a ventilátor vezérlés – nélkül.

### ANT+ eszköz beállítások

| Mező | Típus | Tartomány | Alapértelmezett | Leírás |
|------|-------|-----------|-----------------|--------|
| `ant_power_device_id` | int | 0–65535 | 0 | ANT+ power meter device ID. 0 = wildcard (első elérhető). |
| `ant_hr_device_id` | int | 0–65535 | 0 | ANT+ HR monitor device ID. 0 = wildcard. |
| `ant_power_reconnect_interval` | int | 1–60 | 5 | Power reconnect várakozás (mp). |
| `ant_power_max_retries` | int | 1–100 | 10 | Power max újrapróba, utána 30s cooldown. |
| `ant_hr_reconnect_interval` | int | 1–60 | 5 | HR reconnect várakozás (mp). |
| `ant_hr_max_retries` | int | 1–100 | 10 | HR max újrapróba. |

**Device ID:** a talált eszközök az `ant_devices.log` fájlba kerülnek. Első futáskor hagyd 0-n (wildcard), majd a logból kiolvasható a specifikus device ID.

**Watchdog:** ha 30 másodpercig nem érkezik ANT+ broadcast, a program automatikusan újraindítja az ANT+ node-ot (USB dongle kihúzás/lemerülés detektálása).

**Windows 11 meghajtó:** az ANT+ stickhez **WinUSB** (libusb) meghajtó szükséges. Ha hiányzik, a program egyszeri, célzott figyelmeztetést ír („No backend available" hibánál): telepítsd a meghajtót pl. a [Zadig](https://zadig.akeo.ie/) eszközzel, majd húzd ki és dugd vissza a sticket.

### BLE szenzor bemeneti beállítások

| Mező | Típus | Tartomány | Alapértelmezett | Leírás |
|------|-------|-----------|-----------------|--------|
| `ble_power_device_name` | string/null | – | null | BLE power meter neve. `null`/`""`/`"null"`/`"none"` → auto-discovery. |
| `ble_power_scan_timeout` | int | 1–60 | 10 | Keresés timeout (mp). |
| `ble_power_reconnect_interval` | int | 1–60 | 5 | Újracsatlakozás várakozás (mp). |
| `ble_power_max_retries` | int | 1–100 | 10 | Max újrapróba. |
| `ble_hr_device_name` | string/null | – | null | BLE HR monitor neve. `null`/`""`/`"null"`/`"none"` → auto-discovery. |
| `ble_hr_scan_timeout` | int | 1–60 | 10 | Keresés timeout (mp). |
| `ble_hr_reconnect_interval` | int | 1–60 | 5 | Újracsatlakozás várakozás (mp). |
| `ble_hr_max_retries` | int | 1–100 | 10 | Max újrapróba. |

**Auto-discovery:** a BLE Power a Cycling Power Service (UUID: `0x1818`), a BLE HR a Heart Rate Service (UUID: `0x180D`) alapján keres automatikusan.

**Név alapú keresés:** ha `device_name` meg van adva, a keresés **azonnal** csatlakozik, amint az eszköz felbukkant – a `scan_timeout` csak a felső korlát arra az esetre, ha az eszköz nem hirdet.

### Zwift UDP beállítások

| Mező | Típus | Értékek / Tartomány | Alapértelmezett | Leírás |
|------|-------|---------------------|-----------------|--------|
| `zwift_udp_port` | int | 1024–65535 | 7878 | UDP port, amelyen a háttérprogram adatot küld. |
| `zwift_udp_host` | string | – | `"127.0.0.1"` | UDP host (localhost). |

Ha `power_source` vagy `hr_source` értéke `"zwiftudp"`, a program automatikusan elindítja a Zwift API polling segédprocesszt (`python -m smart_fan_controller.zwift_api`, illetve frozen exe esetén `zwift_api_polling.exe`). A segédprocessz Zwift HTTPS API OAuth2 lekérdezéssel szerzi meg az adatokat (Zwift fiókhoz bejelentkezés szükséges), majd JSON formátumban (power, heartrate, cadence, speed_kmh) továbbítja azokat a `zwift_udp_host:zwift_udp_port` címre.

Ha a segédprocessz nem küld adatot, a szokásos dropout logika lép életbe (a kijelzés „– – –”, a ventilátor 30 percig marad az utolsó fokozaton, utána leáll).

**Ha a segédprocessz leáll**, a program a kilépési kódjából (`smart_fan_controller/exitcodes.py`) dönt:

| Kód | Ok | Mi történik |
|-----|----|-------------|
| 0 | A Zwift kilépett vagy 5 percen belül nem indult el | Újraindul, amint a Zwift fut |
| 75 | A bejelentkezés hálózati vagy szerverhiba miatt kb. 4,5 percig nem sikerült | Azonnal újraindul |
| 1 | Hibás vagy hiányzó bejelentkezési adat, használhatatlan válasz | Leállva marad. Javítsd a beállítást, és indítsd újra a programot |
| 130 | Ctrl+C a segédprocessz ablakában | Leállva marad |

**Túl sűrű lekérdezésnél (429)** a segédprocessz 5, 10, 20, 40, majd 60 másodpercet vár. Ha a szerver a `Retry-After` fejlécben ennél többet kér, azt tartja be, legfeljebb 120 másodpercig.

#### Zwift API polling beállításai (`zwift_api` szekció)

A segédprocessz a fő `settings.json` **`zwift_api`** szekciójából olvas (nincs külön beállításfájl). A fő app a `settings.json` útvonalát adja át neki (`--settings`):

| Mező | Típus | Tartomány | Alapértelmezett | Leírás |
|------|-------|-----------|-----------------|--------|
| `username` | string | – | `""` | Zwift felhasználónév / e-mail. |
| `password` | string | – | `""` | Zwift jelszó. Csak az első bejelentkezésig kell ide: utána a program átteszi a Windows Hitelesítőadat-kezelőbe, és innen kitörli (lásd lent). |
| `poll_interval` | szám | 3.0–60.0 | 3.0 | Lekérdezési intervallum másodpercben. **A Zwift API 3 másodpercnél sűrűbben nem szolgál ki** – kisebb érték csak rate-limit (429) válaszokat eredményezne, ezért a program 3.0-ra korlátoz (a `--poll-interval` CLI kapcsolóra is). |
| `separate_window` | bool | – | true | Ha `true`, a segédprocessz saját konzol-ablakban fut (Windows: `CREATE_NEW_CONSOLE`); ha `false`, a háttérben. |

**A broadcast cél (UDP host/port) nem itt van**, hanem a `datasource.zwift_udp_host` / `zwift_udp_port` mezőkből jön – így nem duplikálódik. A **loggolást** a fő app `global_settings.logging` / `log_directory` vezérli (egységesen): `logging: false` → nem jön létre `zwift_api_polling.log`; `logging: true` → konzol + rotált log fájl (500 KB, 2 backup) a `log_directory`-ban. A `--debug` CLI kapcsoló DEBUG szintre állítja a részletes diagnosztikai logokat.

**Credential prioritás:** `--username`/`--password` CLI > `ZWIFT_USERNAME`/`ZWIFT_PASSWORD` környezeti változó > `settings.json` `zwift_api` szekció > Windows Hitelesítőadat-kezelő (csak a jelszó) > interaktív bekérés (külön ablak esetén).

**A jelszó tárolása:** sikeres bejelentkezés után a `settings.json`-ban megadott vagy bekért jelszó a Windows Hitelesítőadat-kezelőbe kerül (titkosítva, a Windows-fiókodhoz kötve), a `settings.json` `password` mezője pedig kiürül; a `username` ott marad. Sikertelen bejelentkezésnél semmi sem változik, így az elgépelt jelszó a fájlban javítható.

- **Megváltozott a Zwift jelszavad?** Írd az újat a `password` mezőbe – ez elsőbbséget élvez a tárolttal szemben, és a következő sikeres bejelentkezéskor lecseréli azt.
- **Törlés:** Vezérlőpult → Hitelesítőadat-kezelő → Windows rendszerbeli hitelesítő adatok → `SmartFanController/Zwift/<felhasználónév>`.
- **Másik gépen** a jelszót újra meg kell adni; a `settings.json` átmásolása nem viszi magával.
- A jelszó korábbi másolatait (biztonsági mentés, `settings.json.incorrect`) a program nem törli.
- Ha a Hitelesítőadat-kezelő nem elérhető (nem Windows rendszer), a jelszó titkosítatlanul a `settings.json`-ban marad.

### Zwift automatikus indítás

| Mező | Típus | Értékek | Alapértelmezett | Leírás |
|------|-------|---------|-----------------|--------|
| `zwift_auto_launch` | bool | true/false | true | Ha true, a program automatikusan elindítja a Zwift-et ha az nem fut. |
| `zwift_launcher_path` | string/null | – | null | ZwiftLauncher.exe egyedi útvonala. `null`, `""`, `"null"` vagy `"none"` → automatikus keresés (Registry + ismert útvonalak). |

**Működés:** ha a `ZwiftApp.exe` nem fut és `zwift_auto_launch` értéke `true`:

1. A program megkeresi a `ZwiftLauncher.exe`-t (Registry → ismert útvonalak → `zwift_launcher_path` felülírás)
2. Elindítja a launchert
3. Ha a `pywinauto` telepítve van: automatikusan megvárja a „Let's Go" gombot (frissítés esetén akár 5 percet is), majd rákattint
4. Ha a `pywinauto` nincs telepítve: a program megvárja hogy a felhasználó manuálisan kattintson a „Let's Go" gombra (max 6 perc)
5. Megvárja a `ZwiftApp.exe` elindulását (max 4 perc; kilépéskor a várakozás azonnal megszakad)

**Telepítés:** `pip install pywinauto` (opcionális – nélküle manuális kattintás szükséges).

---

## Cooldown logika

A cooldown csak zóna **csökkentésnél** aktív. Zóna **emelkedésnél** azonnali váltás történik.

**Adaptív módosítások:**

- Nagy zónaesés (≥2 szint) vagy 0W cél → cooldown idő **felezése** (gyorsabb leállás)
- Pending zóna visszaemelkedik → cooldown idő **duplázása** (lassabb emelkedés)
- Felezés és duplázás egyszer-egyszer alkalmazható ciklusonként

---

## Automatikus újracsatlakozás

Mind az ANT+, mind a BLE oldalon automatikus reconnect logika működik:

1. Kapcsolat megszakadás detektálása (BLE: bleak disconnect event, ANT+: watchdog timeout)
2. `reconnect_interval` másodperc várakozás
3. Újrapróbálkozás (max `max_retries` alkalommal)
4. Ha elérte a max-ot: 30 másodperc cooldown, majd újrakezdés

A BLE-ventilátort a program a 4. lépés után újra megkeresi. Addig a legutóbb megtalált eszközt hívja, ez gyorsabb a keresésnél.

A 0 bpm-et küldő pulzusmérő (elcsúszott vagy száraz pánt) kiesésnek számít, minden adatforrásnál.

---

## HUD beállítások (`hud`)

A LCARS stílusú HUD ablak viselkedését szabályozó beállítások.

| Mező | Típus | Értékek | Alapértelmezett | Leírás |
|------|-------|---------|-----------------|--------|
| `save_hud_settings` | bool | true/false | false | Ha true, az ablak pozíciója, mérete, átlátszósága és hangerő mentésre kerül a fájlba (ez a flag engedélyezi az automatikus mentést). Ha false, a HUD-on végzett módosítások a memóriában maradnak, fájl nem íródik – a kézi szerkesztések nem lesznek felülírva egy ablak-elhúzással. |
| `sound_enabled` | bool | true/false | true | LCARS hangeffektek be/kikapcsolása. |
| `sound_volume` | float | 0.0–1.0 | 0.5 | Hangeffektek hangereje. Csak akkor mentésre kerül, ha `save_hud_settings=true`. |
| `close_at_zwiftapp_exe` | bool | true/false | true | Ha true, a program automatikusan leáll amikor a ZwiftApp.exe kilép. (A régi, pontos `close_at_zwiftapp.exe` kulcsnevet is elfogadja; ha mindkettő szerepel, az aláhúzásos élvez elsőbbséget. Mentéskor a program az aláhúzásos nevet írja ki.) |
| `opacity` | int | 20–100 | 92 | HUD ablak átlátszósága %-ban. A slider/menüből is módosítható. Csak akkor mentésre kerül, ha `save_hud_settings=true`. |
| `window_geometry` | object | – | `{}` | Per-monitor ablak pozíció/méret. Csak akkor kerül mentésre, ha `save_hud_settings=true`. |

### Ablak pozíció, átlátszóság és hangerő mentése

Az `opacity`, `sound_volume` és `window_geometry` értékek változása **csak akkor** kerül a `settings.json`-ba, ha `save_hud_settings=true`. Ez a mód biztosítja, hogy:

- **Ha `save_hud_settings=true`:** a HUD-on végzett módosítások (ablak elhúzása, átlátszóság állítás, hangerő) automatikusan mentődnek – az elvárt működés.
- **Ha `save_hud_settings=false` (alapértelmezés):** a HUD-on végzett módosítások NEM írják felül a `settings.json`-t – így a kézi szerkesztéseid (pl. egyéb szekciók: `power_zones.ftp`, `ble_fan.device_name` stb.) nem vesznek el egy ablak-elhúzással vagy átlátszóság állítással.

A `window_geometry` mező automatikusan kezelődik: a program **mozgatás/átméretezés után** (pár másodperces késleltetéssel, csendben) és **bezáráskor** is menti az ablak pozícióját és méretét az aktuális monitor nevéhez – így a pozíció váratlan leállás (crash, áramszünet) után sem vész el. Induláskor visszaállítja az **utoljára használt** monitor geometriáját. Ha a monitor nem létezik (pl. külső kijelző lecsatlakoztatva), az elsődleges monitorra kerül az ablak. Több monitor esetén mindegyikhez külön pozíció/méret tárolódik:

```json
"window_geometry": {
  "HDMI-1": {"x": 100, "y": 50, "w": 400, "h": 500},
  "DP-2": {"x": 1920, "y": 0, "w": 340, "h": 460}
}
```

A HUD induláskor bemér egy **legkisebb olvasható ablakméretet** (a betűtípus
tényleges méreteiből), és ez alá az egérrel sem lehet húzni – így egyetlen
felirat vagy érték sem takaródhat ki. Ha a mentett méret ennél kisebb (pl.
korábbi verzióból vagy másik betűtípussal mentve), a visszaállítás felfelé
igazít rá. Az ablak tartalma a mérettel arányosan skálázódik: minél nagyobbra
húzod, annál nagyobb a betű.

### LCARS hangeffektek

A HUD Star Trek-szerű hangeffekteket használ az események jelzésére:

| Hang | Esemény |
|------|---------|
| `hud_startup` | HUD indítás – tricorder kinyitás (emelkedő sweep) |
| `hud_shutdown` | HUD bezárás – tricorder becsukás (ereszkedő sweep) |
| `zone_up` | Zóna emelkedés |
| `zone_down` | Zóna csökkenés |
| `zone_standby` | Standby-ba lépés (Z0) |
| `sensor_dropout` | Szenzor kiesés (hármas csipogás) |
| `sensor_reconnect` | Szenzor visszacsatlakozás |
| `zwift_connect` | Zwift adatfogadás indulása |
| `zwift_disconnect` | Zwift adatfogadás megszakadása |
| `fan_tx` | Ventilátor parancs elküldve |

A hangerő és ki/bekapcsolás a jobb egérgombos menüből is elérhető, és automatikusan mentődik a `settings.json`-ba.

### ZwiftApp.exe figyelés

Ha `close_at_zwiftapp_exe` értéke `true`, a program ~10 másodpercenként ellenőrzi, hogy a `ZwiftApp.exe` fut-e. Ha a Zwift futott és kilép, a program automatikusan leáll (tricorder becsukás hanggal). Ha a Zwift az indítástól számított 5 percen belül el sem indul, a program szintén kilép. Amíg az automatikus indítás a Zwiftre vár (például frissítés közben), az 5 perc nem telik. Ha a folyamatlista éppen nem olvasható, a program nyitva marad.

> **Csak Windows.** A folyamatlista a Windows API-jával (tartalékként a `tasklist` paranccsal) olvasható, ezért a figyelés más rendszeren automatikusan kikapcsol (a beállítás értékétől függetlenül), és a log egy info-sorral jelzi ezt. Nélküle Linuxon/macOS-en a „Zwift nem fut" válasz miatt a program 5 perc után magától leállt volna.

---

## Log fájlok

| Fájl | Tartalom | Max méret |
|------|----------|-----------|
| `smart_fan_controller.log` | Teljes alkalmazás log (zónaváltások, csatlakozás, hibák) | 500 KB (rotált, 2 backup) |
| `ble_devices.log` | Talált BLE eszközök (deduplikált, csak új eszközök kerülnek bele) | max. 2000 bejegyzés |
| `ant_devices.log` | Talált ANT+ eszközök (deduplikált, device_type + device_id alapján) | – |

A log fájlok helye a `global_settings.log_directory` beállítástól függ. Ha nincs megadva vagy nem elérhető, az alapértelmezett naplómappába kerülnek.

A `ble_devices.log` és `ant_devices.log` fájlok hasznosak a device_name / device_id beállításához: első futás wildcard módban, majd a logból kiolvasható a specifikus eszköz azonosító.
