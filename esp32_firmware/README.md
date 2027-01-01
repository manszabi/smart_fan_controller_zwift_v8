# FanController_OTA_debug

ESP32-C3/C6 alapú **háromfokozatú ventilátor- és görgővezérlő**, BLE-n keresztül
irányítható, OTA firmware-frissítéssel, és beépített diagnosztikai naplóval.

**Aktuális firmware verzió:** `7.22.0` (2026-12-31)

> **Fő relé (`RELAY_MAIN`):** ez a relé kapcsolja a **görgőt ÉS a ventilátor tápját**
> együtt (egy edzéshez kell a görgő; görgő/táp nélkül a ventilátor haszontalan).
> Korábban `RELAY_ROLLER` néven csak a görgőt kapcsolta. A hozzá tartozó állapotot a
> `mainActive` jelzi, az NVS-kulcs `fan/main`.

---

## Tartalom

- [Áttekintés](#áttekintés)
- [Hardver / pinkiosztás](#hardver--pinkiosztás)
- [Fan relé BONTÓ-érintkező figyelése (H11AA1M)](#fan-relé-bontó-érintkező-figyelése-h11aa1m)
- [Működés](#működés)
  - [Üzemmódok](#üzemmódok)
  - [Gombvezérlés](#gombvezérlés)
  - [BLE vezérlés és parancsok](#ble-vezérlés-és-parancsok)
  - [Relé-kapcsolás (break-before-make)](#relé-kapcsolás-break-before-make)
  - [Failsafe (biztonsági) állapot](#failsafe-biztonsági-állapot)
  - [Deep sleep (energiatakarékos alvás)](#deep-sleep-energiatakarékos-alvás)
- [Bootkori relé-önteszt (beragadt fő relé detektálása)](#bootkori-relé-önteszt-beragadt-fő-relé-detektálása)
- [Fokozat-mentés és visszaállítás (RTC + NVS hibrid)](#fokozat-mentés-és-visszaállítás-rtc--nvs-hibrid)
- [Diagnosztikai napló](#diagnosztikai-napló)
- [OTA firmware-frissítés](#ota-firmware-frissítés)
- [Particionálás](#particionálás)
- [Diagnosztikai eszközök (Python)](#diagnosztikai-eszközök-python)
- [Fordítás (build)](#fordítás-build)
- [Tesztek](#tesztek)
- [Időzítések összefoglaló](#időzítések-összefoglaló)
- [Verziótörténet (kivonat)](#verziótörténet-kivonat)

---

## Áttekintés

Az eszköz egy 230V AC ventilátort vezérel három fokozatban (33% / 66% / 100%),
plusz egy **fő relét** (`RELAY_MAIN`), ami a görgőt és a ventilátor tápját
együtt kapcsolja. A vezérlés történhet:

- **BLE-n** (telefonról / PC-ről, PIN-es hitelesítéssel), vagy
- **fizikai gombbal** (kézi mód).

A firmware kiemelt figyelmet fordít a **tápoldali instabilitásra (BROWNOUT)**,
amit a 230V induktív terhelés relé-kapcsoláskori árama okoz. Ezért:

- a fokozatot **azonnal** és **tartósan** is elmenti (hibrid RTC + NVS),
- hibás reset után **automatikusan visszaáll** a kapcsolás előtti állapotba,
- minden hibás resetet **naplóz**, ami BLE-n lekérdezhető.

---

## Hardver / pinkiosztás

A pinkiosztás **cél-chip szerint** automatikus (a firmware a `CONFIG_IDF_TARGET_ESP32C6`
makró alapján választ — lásd a `build.sh` `TARGET` opcióját):

| Funkció | GPIO (XIAO C3) | GPIO (XIAO C6) |
|---|---|---|
| Ventilátor 1. fokozat relé (`RELAY_FAN1`) | 10 | 23 |
| Ventilátor 2. fokozat relé (`RELAY_FAN2`) | 9 | 22 |
| Ventilátor 3. fokozat relé (`RELAY_FAN3`) | 8 | 21 |
| Fő relé — görgő + ventilátor táp (`RELAY_MAIN`) | 2 | 2 |
| Relé tápengedélyezés (`RELAY_EN`) | 21 | 17 |
| Nyomógomb (`BUTTON_PIN`) | 3 | 1 |
| Sárga LED (`LED_YELLOW`) | 5 | 0 |
| Piros LED (`LED_RED`) | 4 | 16 |
| Fan1 bontó-érintkező-figyelő opto (`FAN1_SENSE_PIN`, H11AA1M) | 6 | 19 |
| Fan2 bontó-érintkező-figyelő opto (`FAN2_SENSE_PIN`, H11AA1M) | 7 | 20 |
| Fan3 bontó-érintkező-figyelő opto (`FAN3_SENSE_PIN`, H11AA1M) | 20 | 18 |

> A relék **aktív-LOW** vezérlésűek (`digitalWrite(..., LOW)` = bekapcsol).
>
> A `FANx_SENSE_PIN` lábak **belső pullup**-pal (`INPUT_PULLUP`) működnek.
> **C3-specifikus megjegyzés:** a GPIO20 az ESP32-C3 U0RXD lába — ez csak akkor
> szabad, ha a `Serial` **USB-CDC** (és nem a hardveres UART0); mivel a `RELAY_EN`
> a GPIO21 (U0TXD) kimenetként van használva, ez teljesül. A C6-os kiosztásnál a
> SENSE lábak (19/20/18) nem ütköznek az USB-CDC-vel.
>
> **C6 antenna:** a XIAO ESP32-C6-on a firmware bootkor a **külső antennát**
> választja az RF-kapcsolón: `RF_SWITCH_EN`=GPIO3 LOW (kapcsoló engedélyezés) +
> `ANT_SELECT`=GPIO14 HIGH (külső antenna; LOW = beépített). Ezek saját `#define`-ok
> a C6 PINS blokkban (a XIAO variáns `WIFI_ENABLE`/`WIFI_ANT_CONFIG` megfelelői), így
> generikus C6 boardra is fordul. A 2,4 GHz rádiót Wi-Fi/BLE/802.15.4 közösen
> használja egy antenna-kapcsolóval, ezért ez a **BLE-re is** vonatkozik.

### Panel passzív alkatrészek

A panelra a stabil boot-/kapcsolási viselkedés és a zajszűrés érdekében az alábbi
passzív alkatrészek kerültek:

| Hely | Alkatrész | Szerep |
|---|---|---|
| Relé-vezérlő GPIO-k (`RELAY_FAN1/2/3`, `RELAY_MAIN`) | 10 kΩ **felhúzó** | boot/tranziens alatt definiált HIGH → relék **OFF** (aktív-LOW), lebegés ellen |
| Relé tápengedély (`RELAY_EN`) | 10 kΩ **lehúzó** | boot alatt biztos LOW → relék tiltva (különösen a C6 GPIO17 belső felhúzása ellen, `[FIX-ESP-39]`) |
| Nyomógomb (`BUTTON_PIN`) | 22 kΩ felhúzó + 100 nF a kapcsolóval **párhuzamosan** | definiált alapszint + hardveres debounce |
| H11AA1M **bemenet** (230V AC oldal) | 2 × 120 kΩ soros | áramkorlátozás az antiparallel LED-párhoz |
| H11AA1M **kimenet** (`FANx_SENSE_PIN`) | 22 kΩ felhúzó + 100 nF ∥ 1 µF | definiált HIGH + RC-szűrés a ~100 Hz-es AC-ripple-re (a belső `INPUT_PULLUP` mellett) |
| LED-ek (sárga / piros) | 330 Ω soros | áramkorlátozás |
| 5V USB táp | 1000 µF ∥ 100 nF | táppuffer/szűrés a relé-kapcsolási áramlökések ellen (brownout-csökkentés) |

> A 10 kΩ felhúzók (relé-vezérlés) és a 10 kΩ lehúzó (`RELAY_EN`) hardveresen is
> biztosítják a `setup()` legelején szoftveresen beállított „minden relé OFF +
> tápengedély LOW" boot-állapotot, így a boot-pillanatbeli áramlökés/brownout-esély
> kisebb. A H11AA1M kimenetén lévő RC-tag (22 kΩ + 100 nF ∥ 1 µF) simítja a
> nullátmeneteknél jelentkező 100 Hz-es ripple-t; a firmware emellett is idő-ablakos
> mintavételt használ (lásd a következő szakaszt).

---

## Fan relé BONTÓ-érintkező figyelése (H11AA1M)

3 db **H11AA1M** AC-bemenetű optocsatoló figyeli a fan relék **bontó (NC)
érintkezőjét**, hogy relénként megállapítható legyen, melyik fokozat-relé húzott be.

> **Miért a bontó-érintkező, és nem a relé kimenete?** A ventilátorban a
> fokozat-tekercsek **sorosak**, ezért **egyetlen** aktív fokozatnál a 230V AC
> **minden** kimeneti ágon megjelenik. A relé KIMENETÉT (NO-ág) figyelve tehát
> minden ágon „van AC" látszana, és nem lehetne megkülönböztetni, melyik relé
> aktív (téves STUCK a nem aktív fokozatokon). A **bontó (NC) érintkező** viszont
> **relénként egyedileg** tükrözi az adott relé saját kapcsolási állapotát,
> függetlenül attól, merre folyik az AC a kimeneteken.
>
> A sense-jelet a `FAN_SENSE_AC_MEANS_ENGAGED` makró képezi le „relé behúzva"-ra
> (**alapból `0`**: NC-bekötés → AC a sense-ágon ⇒ a relé **NINCS** behúzva). Így a
> `fanRelayEngaged[i]` jelentése „az `i`. fokozat aktív" marad, és az alábbi
> `elvárt vs. mért` failsafe-logika érintetlen, továbbra is helyes.

**FONTOS — miért nem elég egy `digitalRead`, és miért LOW-alapú a detektálás:** a
H11AA1M a bemenetén lévő 230V AC-ra **LOW-t** húz (vezet a fototranzisztor), AC nélkül
a belső felhúzó **HIGH**-ra húz. A vezetés viszont **nem folyamatos**: a nullátmenetek
körül ~**100 Hz**-cel rövid időre megszakad (HIGH-tüske). Ezért a program **idő-ablakot**
figyel, és kifejezetten a **LOW mintát** keresi: ha az utóbbi `AC_SENSE_WINDOW_MS`
(**40 ms**, > 1 hálózati periódus) ideje alatt **volt LOW minta**, akkor **van AC** a
sense-ágon; ha végig HIGH, akkor **nincs**. Erre `80 ms` debounce és a relé-parancs
utáni `300 ms` türelmi idő (`FAN_SENSE_GRACE_MS`) épül (~2× a ~150 ms sense-beállásra).

> **Miért robusztus a LOW-alapú detektálás (a HW-szűrőtől függetlenül):** AC
> jelenlétében a jel — akár hardveresen szűrve (stabil LOW), akár szűretlenül
> (túlnyomóan LOW + rövid nullátmeneti HIGH-tüskék) — **mindig ad LOW mintát**; a
> HIGH-tüskéket szándékosan **ignoráljuk**. Így az opto-kimeneti RC-szűrő (lásd a
> *Panel passzív alkatrészek* szakaszt) **kiesése vagy a kondenzátor kiszáradása esetén
> sem keletkezik téves STUCK** → nincs téves failsafe. (Egy korábbi, a HIGH-szintet
> figyelő változat a tüskéktől megzavarodott volna szűrő nélkül.)

A **bontó-érintkezős** bekötésnél: a relé **behúzva** → NC **nyitva** → nincs AC a
sense-ágon → nincs LOW minta → **`fanRelayEngaged[i]=TRUE`**. Vagyis a `TRUE` jelentése
„az `i`. relé behúzva (a fokozat aktív)" — *nem* „van AC a kimeneten".

A mért állapotot (`fanRelayEngaged[]`) a program összeveti az **elvárttal**
(`relaysEnabled && currentZone == fan`), és a két eltérés-irányra **aszimmetrikusan**
reagál (`DIAG?` paranccsal a `diag.log` lekérdezhető):

- **STUCK** – a zóna **OFF**, de a mérés **aktívat** jelez → beragadt/hegedt relé.
  Reakció: **azonnali `STATE_FAILSAFE`** + `diag.log`. Előbb minden kimenet lekapcsol, a
  napló és az NVS írása csak utána jön (`[FIX-ESP-73]`). (A `fanRelayEngaged` ekkor már a
  40 ms ablak + 80 ms debounce-on átment.)
- **no AC** – a bontó-érintkezős bekötésnél a kikapcsolt fokozatok bontóján mindig van
  AC. Ha **egyiken sincs**, akkor a hálózat, a biztosíték vagy a fő relé esett ki, nem egy
  ventilátor-relé ragadt be. A reakció ugyanaz a failsafe, a naplóba
  `[relay] no AC (mains/main relay)` kerül (`[FIX-ESP-74]`).
- **NOAC** – a zóna **ON**, de a mérés **inaktív** → relé/biztosíték/ventilátor/hálózat hiba.
  Reakció: `FAN_SENSE_MISMATCH_CONFIRM_MS` (**300 ms**) debounce után **egyszeri**
  figyelmeztetés + `diag.log`, **failsafe NÉLKÜL** — a rendszer fut tovább. A debounce
  a grace **után** számol (a két relé közti break-before-make átmenetet a grace fedi,
  ezért az nem ad téves NOAC-ot). A `[relay] N NOAC zone=…` sor relénként és bootonként
  **egyszer** kerül a naplóba, hogy ne szorítsa ki a többi bejegyzést (`[FIX-ESP-77]`).

> **Fő relé OFF → nincs értékelés (7.14.0):** mivel a `RELAY_MAIN` adja a ventilátor
> tápját, **kikapcsolt fő relénél nincs AC** a fan-ágakon, így a sense értelmezhetetlen
> (NC-bekötésnél minden relé „behúzva"-nak látszana → téves STUCK; NO-nál téves NOAC).
> Ezért a `checkFanRelayMismatch()` `!mainActive` esetén **kilép** — nincs téves failsafe.
> A fokozatváltás fő relé nélkül is végrehajtódik (a relé kapcsol); a fő relé
> bekapcsolásakor (`activateMain`) türelmi idő (grace) indul, hogy az AC stabilizálódjon.

A teljes funkció a program elején, a `DEBUG`/`OTA_DEBUG`/`BOOT_DIAG` kapcsolók
mellett a **`FAN_SENSE_ENABLE`** makróval ki/be kapcsolható (`1` = be, `0` = ki).
**Jelenleg `1` (bekapcsolva).** Kikapcsolva a hozzá tartozó kód **bele sem fordul**,
és a SENSE lábak szabadon maradnak. Finomhangolás a PINS szekció után:
**`FAN_SENSE_AC_MEANS_ENGAGED`** (bekötés-leképezés, **alapból `0`** a bontó-érintkezős bekötéshez),
`FAN_SENSE_FAILSAFE_ON_STUCK` (STUCK → failsafe),
`FAN_SENSE_WARN_ON_NOAC` (NOAC → figyelmeztetés), valamint az időzítő konstansok.

---

## Működés

### Üzemmódok

- **STATE_NORMAL** – normál működés: BLE vagy kézi vezérlés, fő relé (görgő + táp) + fokozatok.
- **STATE_FAILSAFE** – biztonsági állapot, ha egyszerre **2 vagy több** ventilátor-relé
  aktív (hibás állapot), a bontó-érintkező figyelés **STUCK**-ot jelez, **vagy** a bootkori
  relé-önteszt **beragadt fő relét** észlel, valamint ha görgőzés közben kimarad a hálózat.
  Ekkor minden relé lekapcsol és mindkét LED villog.

### Gombvezérlés

A `OneButton` könyvtár kezeli a gombot:

| Gesztus | Hatás |
|---|---|
| **Egyszeres kattintás** | Ha minden ki: relék + fő relé (görgő/táp) be. Ha aktív ventilátor fokozat: a ventilátor leáll (a fő relé bekapcsolva marad). Ha a fő relé jár és a fokozat 0: fő relé ki + relék ki. |
| **Dupla kattintás** | **Kézi mód** be/léptetés. Belépéskor leállítja a BLE-t, és fokozatot léptet: 1 → 2 → 3 → 0 → 1 … A ventilátorhoz a fő relé is kell. Álló görgőnél a kiválasztott fokozat a görgő indításakor kapcsol be. |
| **3× kattintás** | Vissza **automata módba**: ventilátor ki, BLE advertising újraindul. |
| **5× kattintás** | A reléfigyelés és a bootteszt ki-/bekapcsolása, majd újraindulás. A két LED 1 mp-ig felváltva villog. Amíg a figyelés ki van kapcsolva, minden indulás elején is. A beállítást az NVS tárolja. |
| **Hosszú nyomás (elengedésre)** | **Deep sleep** (`src=button-longpress`). |

Alvásból a gomb ébreszti az eszközt. Ez a nyomás csak ébreszt, akármeddig tartod: a gomb
az első elengedés után fogad parancsot (`[FIX-ESP-75]`).

### BLE vezérlés és parancsok

Az eszköz neve advertisingban: **`FanController`**.

Két BLE szolgáltatás fut:

- **Ventilátor-vezérlés** – Service `0000ffe0-…`, karakterisztika `0000ffe1-…`
- **OTA** – Service `fb1e4001-…` (RX `…4002`, TX `…4003`)

A vezérlő parancsokat a `ffe1` karakterisztikára kell írni (UTF-8 szöveg):

| Parancs | Leírás | Válasz |
|---|---|---|
| `AUTH:<pin>` | Hitelesítés (alapért. PIN: `123456`) | `AUTH_OK` / `AUTH_FAIL` / `AUTH_LOCKED` |
| `LEVEL:<0-3>` | Fokozat: 0 = ki, 1 = 33%, 2 = 66%, 3 = 100% | — (hiba esetén `AUTH_REQUIRED`) |
| `ROLLER:<0/1>` | Fő relé (görgő + ventilátor táp) ki (0) / be (1). A wire-parancs neve maradt `ROLLER:` (app-kompatibilitás). | — |
| `DIAG?` | Diagnosztikai napló lekérése | `0x02"DIAG_BEGIN"` … `0x04"DIAG_END"` |
| `DIAGCLR` | Diagnosztikai napló törlése | `DIAG_CLEARED` |

**Hitelesítés:** minden vezérlő parancs (LEVEL/ROLLER/DIAG) **és v7.19.0 óta az OTA is**
**AUTH-ot igényel** (az AUTH a kapcsolathoz kötött: bontás után újra kell).
Sikertelen kísérletek: **5 próbálkozás után 60 mp-es zárolás** (`AUTH_LOCKED`). A számláló
és a zárolás v7.19.0 óta **bontás után is megmarad** (csak a zárolás lejárta, sikeres AUTH
vagy újraindulás nullázza), így újracsatlakozással nem kerülhető meg.
Egyszerre **egy** kliens csatlakozhat. Aki 60 mp alatt nem küld jó PIN-t, azt az eszköz
leválasztja, hogy ne foglalja a helyet az app elől (`[FIX-ESP-76]`).

A `ROLLER:0` törli a függő fokozatváltást is. A 7.20.0 verzió a kikapcsolási
parancs végrehajtása után `ROLLER_OFF` értesítést küld. Ez szoftveres visszajelzés,
a reléérintkezők tényleges helyzetét külön kell ellenőrizni.
A 12 perces védelem hitelesített kapcsolat nélküli, aktív automatikus fokozatnál indul,
hibás reset utáni visszaállításkor is. Kézi módban vagy csak a főrelé
üzemekor ez az időzítő nem fut.

### Relé-kapcsolás (break-before-make)

Fokozatváltáskor előbb **lekapcsol minden ventilátor-relé**, majd
`RELAY_SWITCH_DELAY_MS` (**10 ms**) szünet után kapcsol be az új fokozat.
Így nincs átfedés („make-before-break"), és a táp-tranziens rövid.

> Megjegyzés: a tényleges break-idő ~20 ms, mert a `handleZoneChange()` csak a
> 20 ms-os `checkInterval` ütemében fut. A 230V AC ventilátor okozta BROWNOUT
> teljes megszüntetése csak **hardveres RC-snubber + MOV varisztor** és nagyobb
> szűrőkondenzátor mellett lehetséges; a firmware csak enyhíti.

### Failsafe (biztonsági) állapot

Ha a `normalMode()` azt észleli, hogy **2 vagy több** ventilátor-relé egyszerre
aktív (beragadt / inkonzisztens relé), vagy a bontó-érintkező figyelés **STUCK**-ot
jelez (zóna OFF, de aktív mérés), vagy a **bootkori relé-önteszt beragadt fő relét**
észlel (lásd lentebb), azonnal `STATE_FAILSAFE`-be vált:

- minden relé lekapcsol (`RELAY_EN` LOW),
- mindkét LED ~5 Hz-cel villog,
- **10 mp** után az eszköz deep sleepbe megy (`FAILSAFE_TIMEOUT_MS`, `src=failsafe-timeout`).

> **Failsafe belépéskor a fő relé (görgő/táp) ÉS a fokozat állapota minden tárolóban
> lenullázódik** (`[FIX-ESP-30b]`): logikai állapot (`currentZone=0`,
> `mainActive=false`), RTC (`savedZone=0`, `savedMain=0`) **és** NVS
> (`zone=0`, `main=0`). Így ha failsafe **közben** egy hibás reset történik
> (akár BROWNOUT, ami az RTC-t is törli), a boot-helyreállítás **semmiképp nem
> indítja újra** a görgőt/ventilátort egy aktív hardverhiba mellett — az eszköz
> `idle` állapotban marad. Az NVS-írás itt egyszer fut le (a failsafe belépésekor).

### Deep sleep (energiatakarékos alvás)

Az eszköz deep sleepbe lép:

- **gombos hosszú nyomásra** (`button-longpress`),
- **1 óra tétlenség** után (`idle-timeout`, csak ha nincs hitelesített BLE-kapcsolat és nincs kézi mód),
- **failsafe** 10 mp után (`failsafe-timeout`).

> **Mi számít „aktivitásnak" (a tétlenség-időzítő nullázásához):** a **fő relé be**
> ÉS megy a ventilátor — automatikus (BLE) módban **hitelesített BLE-kapcsolattal**
> (`mainActive && session.ready() && currentZone≠0`), kézi módban anélkül is
> (`mainActive && manualMode && manualZoneIndex≠0`). A fő relé/görgő futása
> önmagában (ventilátor nélkül) **nem** számít aktivitásnak.

Ébresztés: a **gomb** (GPIO low) megnyomásával.

Az `enterDeepSleep()` a következő sorrendben állítja le az eszközt.

1. Kikapcsolja a főrelét és a ventilátort, törli a mentett aktív állapotot, letiltja a relék tápját.
2. Megállítja a BLE-hirdetést és bontja a kapcsolatot. Kikapcsolja a LED-eket.
3. Ha a gombot az OTA-próba alatt nyomtad meg, kikapcsolt kimenetekkel kivárja a próba végét.
4. Beállítja a gombos ébresztést, rögzíti a kimeneteket és elalszik. Ha az ébresztés beállítása hibát ad, ébren marad, és gombnyomásra újraindul.

#### Kimenetek rögzítése alvás alatt (pad-hold, `[FIX-ESP-55]`)

Deep sleepben a digitális IO tápdomain lekapcsol: a GPIO-k **nagyimpedanciásra
(lebegőre)** váltanak, és az alvás **teljes ideje alatt** lebegve maradnak. A relé-
vezérlés aktív-LOW, a tápengedély (`RELAY_EN`) aktív-HIGH, így lebegő lábon csak a
panel 10 kΩ-os fel-/lehúzói védenek — egy kis szivárgó áram, kapacitív átkötés vagy
zaj már **behúzhatja a görgő reléjét** (`RELAY_MAIN`). Tünet: az ESP „alszik", a
**görgő reléje mégis meghúzva marad**, ébredéskor pedig a bootteszt jogosan
beragadt fő relét jelez → failsafe → az eszköz leáll.

Megoldás: az ESP32 **pad-hold** latch-e az always-on tápdomainben van, ezért az
elalvás pillanatában **aktívan hajtott** szintet (`RELAY_EN`=LOW, minden relé=HIGH)
alvás alatt is tartja. A firmware minden alvás előtt rögzíti az 5 relé-lábat, a
`setup()` pedig — a biztonságos szintre hajtás **után** — feloldja
(`DEEP_SLEEP_PAD_HOLD` makróval kikapcsolható).

| Chip | Mechanizmus | Ébredés után |
| --- | --- | --- |
| **C6** | láb-szintű hold (`gpio_hold_en`); a `RELAY_MAIN` (GPIO2) **RTC(LP)-láb** | a hold a **bootloader alatt is él** → a `setup()` oldja fel (kötelező!) |
| **C3** | láb-szintű hold **+** globális `gpio_deep_sleep_hold_en()` (a C3-on a láb-szintű hold alvás alatt önmagában nem tart) | ébredéskor magától felold, a `setup()` is felold |

> A hold csak a **kimenetet** rögzíti — a bemeneti út él, ezért a **gombos
> GPIO-ébresztés** (a pad bemenetéről, `RTC_CNTL_GPIO_WAKEUP_REG`) változatlanul
> működik. A fordítás a chip képességei alapján választja ki a megfelelő rögzítést.

#### Az alvás „kontrollált kikapcsolás" (`[FIX-ESP-56]`)

A deep sleep nem csak fizikailag kapcsolja le a görgőt/fokozatot: törli a
**„volt-e aktív"** jelzést is (`RTC_NOINIT` + NVS). Enélkül a jelzés túléli az
alvást, és egy későbbi **BROWNOUT/WDT/UNKNOWN** reset boot-helyreállítása
visszakapcsolná a görgőt — miközben az eszköz a felhasználó szerint „alszik".

---

## Bootkori relé-önteszt (beragadt fő relé detektálása)

A `RELAY_TEST_AT_BOOT` kapcsolóval (alapból **`1`**) bekapcsolható önteszt, ami a
`loop()` elején, **a BLE-kapcsolat előtt**, egyszer fut le. Csak akkor, ha az eszköz
**futásra ébredt** — azaz **software reset** (pl. OTA után) vagy **gombébresztés**
esetén; hiba miatti újraindulásnál (brownout/WDT/panic) **nem** fut, hogy ne zavarja
a fokozat-visszaállítást.

Menete:

- `RELAY_EN` be, a **fő relé (`RELAY_MAIN`) végig OFF**, a ventilátor-reléket
  `FAN1 → FAN2 → FAN3` sorban kapcsolja (egyszerre **csak egy** lehet aktív; időzítés:
  `RELAY_TEST_ON_MS`=200 ms, `RELAY_TEST_GAP_MS`=200 ms).
- Mivel a fő relé OFF, a fan-ágakon **nem szabad AC-nak lennie**. A teszt közben
  mintázza a H11AA1M bontó-érintkezőket: ha **mégis van AC**, az a **fő relé
  beragadását** (zárva ragadt → táp átszivárog) jelzi. A figyelt vonal a bekötéshez
  igazodik (`FAN_SENSE_AC_MEANS_ENGAGED`): NC-nél a kikapcsolt fanek bontóján, NO-nál
  a bekapcsolt fan érintkezőjén.
- Beragadás esetén: `DBG("main_relay stuck")` + `diag.log: [relay] main stuck!` +
  azonnali **`STATE_FAILSAFE`**.

A teljes teszt ~1,2 s. Indítás után legfeljebb 15 s-ig vár a futásra, utána elévül.

---

## Fokozat-mentés és visszaállítás (RTC + NVS hibrid)

A ventilátor-fokozatot **és a fő relé (görgő/táp) állapotát** is **két**
mechanizmus tárolja, egymást kiegészítve:

### RTC_NOINIT (gyors, resetet túlél)

- **Mikor:** azonnal — a fokozat a `handleZoneChange()`-ben (**még a relé fizikai
  kapcsolása ELŐTT**, ugyanabban a critical szekcióban), a fő relé (görgő/táp) pedig az
  `activateMain()` / `deactivateMain()`-ben.
- **Mit:** `savedZone` + `savedZoneMagic` (0xFA11A5EE), valamint
  `savedMain` + `savedMainMagic` (0xF0117E55). A magic-ek védik az
  érvényességet a BROWNOUT-törlés ellen.
- **Miért:** BROWNOUT / reset után **azonnal**, biztonságosan visszaáll.
- **Korlát:** **teljes áramtalanításkor elveszik** (az RTC RAM tápigényes).

### NVS (flash, áramtalanítást is túlél)

- **Mikor:** a fokozat csak ha **30 mp-ig stabil** maradt (`NVS_SAVE_STABLE_MS`). Sűrű
  váltogatásnál, amikor sosincs 30 mp nyugalom, legkésőbb **5 perccel az első nem mentett
  váltás után** (`NVS_FORCE_SAVE_MS`, `[FIX-ESP-72]`). A fő relé állapota azonnal, ha eltér
  az NVS-ben tárolttól, és ilyenkor vele együtt a fokozat is. Mindez a `loop()`-ból hívott
  `saveZoneToNvsIfStable()`-ben történik, **csak ha nem fut OTA**.
- **Miért késleltetve / loop-ból:** hogy **ne írjunk flasht** a brownout-veszélyes
  kapcsolási pillanatban (a be-/kikapcsolási áramlökéskor), és kíméljük a flash-kopást.
- **Cache:** `nvsLastSavedZone` / `nvsLastSavedMain` megakadályozza a fölösleges
  újraírást ugyanazzal az értékkel.
- **Korlát:** lassabb írás (~10–50 ms, blokkoló), ezért nem a kapcsolás előtt fut.

### Visszaállítás boot-kor

A fokozat és a fő relé (görgő/táp) **csak hibás reset után** áll vissza automatikusan:

```
ESP_RST_BROWNOUT | ESP_RST_PWR_GLITCH | ESP_RST_UNKNOWN | ESP_RST_INT_WDT | ESP_RST_TASK_WDT | ESP_RST_WDT
```

`PANIC` (programösszeomlás) és `SW` (kért újraindítás) után nem.

**A fő relé dönt először** (`[FIX-ESP-30]`): a visszaállítás **csak akkor** indítja
újra a görgőt + ventilátort, ha a fő relé a reset előtt **tényleg aktív volt**:

1. ha az RTC main-magic érvényes → `savedMain`,
2. különben ha az NVS-ben van érvényes érték (`fan/main`) → onnan (BROWNOUT-fallback),
3. különben **ismeretlen** → **nem indítunk** semmit (idle marad).

Ha a fő relé **nem volt aktív** (vagy ismeretlen), az eszköz **idle** állapotban
marad — így egy spontán hibás reset **nem indít** váratlanul görgőt/ventilátort.
Minden olyan indulás, amely nem állít vissza, a „volt aktív" jelzést is törli, ezért egy
**későbbi** hibás reset sem indítja el a rég álló görgőt (`[FIX-ESP-70]`).

Ha a fő relé **aktív volt**, a fokozat **RTC-elsőbbséggel** áll vissza (a korábbi
„magasabb zóna" heurisztika helyett — az RTC mindig a legfrissebb, az NVS késik):

1. ha az RTC zóna-magic érvényes és `savedZone` 0–3 → onnan (a friss érték),
2. különben ha az NVS-ben van érvényes érték (0–3) → onnan (BROWNOUT-fallback),
3. különben **fallback `LEVEL:2`** (a görgő járt, ne maradjon 0-n).

> **Szándékos** deep sleep utáni ébredésnél (reset ok = `DEEPSLEEP`) **nincs**
> auto-visszaállítás — tiszta lappal indul, ami a kívánt viselkedés.
>
> Ezen felül `[FIX-ESP-56]`: **maga a deep sleep** (és az áramtalanítás utáni
> `POWERON` → alvás) **nullázza** a perzisztens „volt aktív" jelzést RTC-ben és
> NVS-ben is. Így az alvás közben/után jövő hibás reset sem tud görgőt indítani.
>
> **Failsafe után** (beragadt/inkonzisztens relé) szintén **nincs** auto-indítás:
> a failsafe **detektálásakor** (még a `STATE_FAILSAFE` beállítása előtt) minden
> állapot lenullázódik RTC+NVS-ben — így a failsafe melletti hibás reset sem állítja
> vissza a reléket (`zeroStateForFailsafe()`, lásd a Failsafe szakaszt).

---

## Diagnosztikai napló

A firmware egy kis (max **512 byte**, körkörös) naplót vezet a fájlrendszeren
(`/diag.log`), ami BLE-n a `DIAG?` paranccsal lekérdezhető. A naplóba **csak hibák
és diagnosztikai események** kerülnek (a rutin „sikeres/info" bejegyzések — pl.
deep sleep belépés, OTA health-check OK — **nem**):

```
[ver] 7.22.0                             -> stabil firmware-verzió (sticky, lásd lentebb)
[boot] reason=BROWNOUT(9) heap=... min=... -> hibás reset (pl. brownout)
[boot] loop-break idle n=...             -> túl sok gyors hibás reset → idle marad
[boot] CRC32 self-test FAIL -> OTA off. Just serial update!  -> CRC-önteszt bukott → OTA letiltva
[boot] TWDT ... failed: ...              -> a watchdog beállítása nem sikerült
[boot] BLE init failed                   -> a Bluetooth nem indult el
[fs] mount failed -> formatted           -> a fájlrendszert formázni kellett (a korábbi napló elveszett)
[lowmem] heap=... min=... t=...s         -> kevés szabad memória (<20 kB)
[relay] 1 2 ACTIVE ST zone=...           -> ≥2 ventilátorrelé egyszerre aktív → failsafe
[relay] 3 STUCK zone=...                 -> beragadt ventilátorrelé (STUCK) → failsafe
[relay] no AC (mains/main relay) zone=... -> járó görgőnél nincs hálózat a ventilátor ágán → failsafe
[relay] 2 NOAC zone=...                  -> a relé nem húzott be, a rendszer fut tovább
[relay] main stuck! hits=.../...         -> bootkori relé-önteszt: beragadt fő relé → failsafe
[ota] bad magic=0x.. size=...            -> rossz/sérült firmware fájl
[ota] crc retry                          -> OTA part CRC-hiba, újraküldés
[ota] abort: ...                         -> megszakadt OTA és az oka
```

**`[ver]` — sticky firmware-verzió sor:** a napló **első sora** mindig a stabil
firmware-verzió (`[ver] <verzió>`). Akkor íródik, amikor a firmware stabilnak
bizonyul (minden validált bootnál, illetve OTA utáni health-check OK-kor), és
**dedup**-olt (ha már ez az első sor, nem ír újra). A sor **sticky**: sem a
méret-trimmelés, sem a `DIAGCLR` nem törli — csak a hibabejegyzések cserélődnek.

A napló MTU-biztos 20 byte-os darabokban streamel (`DIAG_BEGIN` … `DIAG_END`),
így alapértelmezett BLE MTU mellett is sértetlen.

---

## OTA firmware-frissítés

A frissítés a dedikált OTA BLE szolgáltatáson keresztül történik. Védelem:

- **Per-part CRC32 + újraküldés** (`[FIX-ESP-34]`, 7.9.0): a `0xFC` part-vége
  csomag **4 byte CRC32-t** (zlib-kompatibilis) hordoz a part adataira. A fogadó
  a fájlba írás **előtt** ellenőrzi; eltérésnél **nem ír**, hanem ugyanazt a
  partot kéri újra (`0xF1`), legfeljebb **5×**, utána abort (`0x0F` hibaüzenet +
  `[ota] crc retry/abort` a diag naplóba). A part-feldolgozás **soros**: a
  következő part kérése csak CRC-OK + sikeres írás után megy ki.
  ⚠️ **Nincs visszafelé kompatibilitás**: a régi (CRC nélküli) küldő nem támogatott.
  A hozzá tartozó CRC-s küldő ebben a repóban van: **[`sender/ota.py`](sender/)**.
- **Megszakított átvitel (7.20.0)** – a kimeneteket előbb kapcsold ki, a
  PC-s vezérlőt zárd be. A BLE-kezelő csak sorba állítja a kereteket.
  A főciklus kezeli a puffert és az ideiglenes fájlt. Bontás, 30 másodpercnyi
  elakadás, telt sor vagy íráshiba esetén megszakítja az átvitelt. A már
  megkezdett flash-telepítést a kapcsolat megszakadása nem szakítja félbe.
- **PIN-védett OTA** (`[FIX-ESP-66]`, 7.19.0): az OTA-karakterisztika csak sikeres
  `AUTH:<pin>` után fogad vezérlő-csomagot (BEGIN/méret/part-vége/törlés/formázás);
  enélkül `0x0F "ERR: AUTH_REQUIRED"`. Az `ota.py` az OTA előtt automatikusan
  hitelesít (`--pin`).
- **CRC32 önteszt → OTA letiltás** (7.14.0): bootkor a `crc32_zlib` rutin ismert
  vektorral ellenőrződik (`crc32("123456789")==0xCBF43926`), **release buildben is**.
  Ha **bukik** (a fordítás/optimalizálás elrontotta a rutint), az **OTA BLE-szolgáltatás
  el sem indul** (a firmware-ellenőrzés megbízhatatlan lenne) — a hiba a diag naplóba
  kerül (`[boot] CRC32 self-test FAIL -> OTA off. Just serial update!`). Az eszköz
  egyébként **normálisan fut tovább** (ventilátor, diag-lekérdezés). Frissen OTA-zott,
  még `PENDING_VERIFY` firmware-nél az `OTA_ROLLBACK_ON_CRC_FAIL` kapcsoló (alapból `0`)
  választhatóvá teszi a visszagörgetést (`1` → `[boot] CRC FAIL on fresh OTA -> rollback`).
- **Magic-byte ellenőrzés** (`[FIX-ESP-16]`): az `Update.begin()` előtt ellenőrzi,
  hogy a feltöltött bináris első byte-ja **0xE9** (érvényes ESP32 app image).
  Ha nem, **érthető hibát** ad a félrevezető „Decryption error" helyett, és a
  diag naplóba is bekerül (`[ota] bad magic=0x..`).
- **Rollback health-check**: a bootloaderben engedélyezett app-rollback
  (`CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE`) mellett az újonnan feltöltött firmware
  `PENDING_VERIFY` állapotban indul. A firmware **csak ~30 s stabil futás után**
  jelöli magát érvényesnek. Az idő a BLE-szerver sikeres indulásától számít.
  A próba idején új OTA nem indítható. Hibavédelmi módban nincs jóváhagyás. Ha addig boot- vagy futáshiba (panic/watchdog/brownout) miatt
  újraindul, a visszagörgetést támogató bootloader visszaállítja az előző érvényes képet, ha van ilyen.
  (USB-flashelt buildnél az állapot `UNDEFINED`, ekkor a health-check nem aktív.)
  A health-check sikere a **soros logba** kerül, a diag.log-ba **nem** (csak hibák).

> **Tipp:** mindig az alkalmazás `*.ino.bin` fájlját töltsd fel — ne a
> `*.merged.bin`, `*.bootloader.bin`, `*.partitions.bin` vagy gzip-elt fájlt. A küldő
> ezeket a feltöltés előtt elutasítja, és kiírja, melyik laphoz készült a fájl. Külön
> ellenőrzéshez: `python3 ota_diagnostic.py firmware.bin`.

---

## Particionálás

`partitions_custom.csv` (4 MB flash, dual-OTA):

| Név | Típus | Altípus | Offset | Méret |
|---|---|---|---|---|
| `nvs` | data | nvs | 0x9000 | 0x5000 (20 kB) |
| `otadata` | data | ota | 0xE000 | 0x2000 |
| `app0` | app | ota_0 | 0x10000 | 0x150000 (1,3 MB) |
| `app1` | app | ota_1 | 0x160000 | 0x150000 (1,3 MB) |
| `spiffs` | data | spiffs | 0x2B0000 | 0x150000 (1,3 MB) |

Az `nvs` partíció tárolja a fokozatot (`fan/zone`) és a fő relé állapotát
(`fan/main` — görgő + ventilátor táp), a `spiffs` a diag naplót és az OTA alatt a
staging fájlt (`/update.bin`).

> **A `spiffs` partíción v7.18.0 óta LittleFS van, nem SPIFFS** (`[FIX-ESP-65]`) — a
> partíció **neve és altípusa** marad `spiffs`, mert a `LittleFS.begin()` alapértelmezés
> szerint épp ezt a címkét keresi, így a partíciós tábla változatlan. Miért:
> - **áramszünet-biztonság** — a LittleFS copy-on-write, páros metaadat-blokkokkal:
>   írás közbeni áramtalanítás nem hagy sérült/felcsatolhatatlan fájlrendszert. Ez az
>   eszköz pont rossz pillanatokban ír: a `diag.log` bejegyzés brownout/WDT reset **után**,
>   bootkor születik, az OTA meg egy ~0,7 MB-os `/update.bin`-t stagel;
> - **telített fájlrendszer** — a SPIFFS ~75–80% fölött a szemétgyűjtés miatt drasztikusan
>   belassul, márpedig az OTA jócskán megtölti a partíciót; a LittleFS a nagy fájlt és az
>   append-et lényegesen jobban bírja.
>
> **Egyszeri hatás a frissítéskor:** az első boot a régi, SPIFFS-formátumú partíciót nem
> tudja felcsatolni, ezért **megformázza** — a korábbi `diag.log` elveszik. Ez a napló
> első sorában látszik is (`[fs] mount failed -> formatted`). Ugyanez fordítva is igaz:
> egy SPIFFS-es buildre visszagörgetve az is formázna egyet.

---

## Diagnosztikai eszközök (Python)

A repó Python eszközei (részletek: `TOOLS_README.md`, az OTA-küldőé:
[`sender/README.md`](sender/README.md)).
Windows alatt futtasd a [sender/setup_ota.bat](sender/setup_ota.bat) fájlt a helyi BLE-környezet beállításához.

| Eszköz | Funkció |
|---|---|
| `diag_client.py` | A `/diag.log` lekérése BLE-n (reset okok, relé-hibák, lowmem, OTA-hibák). |
| `fan_stress.py` | Fokozat-edzés / stressz-teszt a BROWNOUT reprodukálásához. |
| `ota_diagnostic.py` | Eldönti, hogy egy firmware `.bin` ép, feltölthető alkalmazás-e, és melyik laphoz készült. |
| `serial_monitor.py` | Soros monitor, amely USB-kihúzás után magától visszacsatlakozik. |

Példák:

```bash
python3 diag_client.py --pin 123456            # napló lekérése
python3 diag_client.py --clear                 # lekérés + törlés
python3 fan_stress.py --duration 3600 --check-interval 60 --log stress.log
python3 ota_diagnostic.py FanController_OTA_debug.ino.bin
```

---

## Fordítás (build)

A 7.22.0 az **Arduino-ESP32 4.0.0** csomaghoz és a **OneButton 2.6.2** könyvtárhoz készült.
A 3.x-es core nem támogatott. A `BLE.h` a 4.0.0 része. Külön BLE-könyvtár telepítése ütközést okozhat.

### Arduino IDE Windows alatt

1. A Boards Managerben telepítsd az **esp32 by Espressif Systems 4.0.0** csomagot. Válaszd a tényleges lapot (`XIAO_ESP32C3` vagy `XIAO_ESP32C6`). A Library Managerben telepítsd a **OneButton 2.6.2** verziót.
2. A `FanController_OTA_debug` mappába másold a `FanController_OTA_debug.ino`, `FanSafety.h` és `FanProtocol.h` fájlokat, valamint a `partitions_custom.csv` fájlt **`partitions.csv`** néven. A régi `build` mappát hagyd ki. Nyisd meg az új `.ino` fájlt.
3. Cseréld a nyilvános `BLE_AUTH_PIN` értéket saját PIN-re, és állítsd be ugyanazt a PC-n. A PIN önmagában nem titkosítja a BLE-forgalmat.
4. Első átálláskor USB-s feltöltés javasolt, hogy a bootloader és a partíciós tábla is frissüljön. Előtte mentsd a szükséges adatokat. OTA-val csak az alkalmazás frissül. A 3.x-es bootloaderrel való átállást külön kell igazolni a hardveren.
5. Először terhelés nélkül ellenőrizd a nyugalmi reléállapotot, a gombos ébresztést, a hitelesítést és újracsatlakozást, a fokozatváltást, a `ROLLER_OFF` választ és az alvást. Ezután teszteld a megszakított és a sikeres OTA-t, majd legalább 30 másodperc után a `[ver]` bejegyzést.

A 4.0.0-s [BLE-szerver](https://github.com/espressif/arduino-esp32/blob/4.0.0/libraries/BLE/examples/Server/Server.ino) az értesítésekhez automatikusan biztosítja a CCCD-t. A kliens az AUTH előtt iratkozzon fel. A firmware az adott kapcsolatra küld választ. Az [Arduino indulási kódjának](https://github.com/espressif/arduino-esp32/blob/4.0.0/cores/esp32/esp32-hal-misc.c) `verifyRollbackLater()` függvényével halasztja el az OTA jóváhagyását.

### Arduino CLI

A firmware könyvtárából futtasd a parancsokat. Az Arduino CLI telepítése után
az ESP32 indexet egyszer kell hozzáadni.

```bash
arduino-cli config add board_manager.additional_urls https://raw.githubusercontent.com/espressif/arduino-esp32/gh-pages/package_esp32_index.json
arduino-cli core update-index
arduino-cli core install esp32:esp32@4.0.0
arduino-cli lib install OneButton@2.6.2
TARGET=c3 ./build.sh
TARGET=c6 ./build.sh
```

A szkript célonként külön sketch-et készít a `build/c3` és `build/c6` alatt,
így a repó könyvtárneve tetszőleges lehet. A saját `partitions.csv` a sketch
mellé kerül. A szkript ellenőrzi a fordításhoz ténylegesen használt táblát
és az 1 376 256 bájtos alkalmazáskorlátot. Tiszta fordításhoz add meg a
`--clean` kapcsolót. OTA-hoz a saját lapkádhoz készült
`build/<cél>/bin/FanController_OTA_debug.ino.bin` fájlt használd.
A régi, verziókezelt `build/esp32.esp32.*` állományok korábbi kiadásokhoz tartoznak.

> **Soros (Serial) napló:** a firmwarenek három, egymástól független debug-csatornája
> van a forrás elején: `DEBUG` (ventilátorvezérlő), `OTA_DEBUG` (OTA-átvitel) és
> `BOOT_DIAG` (boot-diagnosztika). A `Serial.begin(115200)` **csak akkor** fut le, ha
> **legalább az egyik** be van kapcsolva (`SERIAL_ENABLED`). Ha mindhárom `0`, a Serial
> el sem indul és semmilyen kiírás nincs (a debug-mentes build ~9 KB-tal kisebb).
> Alapból mindhárom `0` (release build, Serial ki).

---

## Tesztek

```bash
python -m pip install "bleak>=3.1.0" pyserial pytest
python -m pytest tests
```

A `tests/firmware_sim.cpp` a **teljes vázlatot** futtatja PC-n, C3- és C6-kiosztással
(Linux és `g++` kell hozzá). A `tests/sim_stubs.h` utánozza a lapot, a reléket az
érintkezőikkel, a hálózatot, a gombot, a telefont és az újraindulásokat. A
forgatókönyvek egy-egy használati helyzetet játszanak végig, például beragadt relét,
hálózatkimaradást, brownoutot vagy megszakadt OTA-t. Közben minden ezredmásodpercben
teljesülniük kell az általános szabályoknak, például egyszerre legfeljebb egy fokozat
relé lehet behúzva. Egy forgatókönyv önállóan is indítható, a `--list` felsorolja őket.
A valódi rádiót, a panel elektromos zaját és a relék mechanikáját ez nem pótolja.

---

## Időzítések összefoglaló

| Paraméter | Érték | Szerep |
|---|---|---|
| `checkInterval` | 20 ms | állapotgép ütem |
| `RELAY_SWITCH_DELAY_MS` | 10 ms | break-before-make szünet |
| `RELAY_TEST_ON_MS` / `RELAY_TEST_GAP_MS` | 200 / 200 ms | bootkori relé-önteszt: relé ON / szünet |
| `NVS_SAVE_STABLE_MS` | 30 000 ms | NVS-írás előtti stabilitási idő |
| `NVS_FORCE_SAVE_MS` | 300 000 ms (5 perc) | legkésőbbi NVS-írás sűrű fokozatváltásnál |
| `INACTIVITY_MS` | 3 600 000 ms (1 óra) | tétlenségi deep sleep |
| `BLE_ZONE_TIMEOUT_MS` | 720 000 ms (12 perc) | Hitelesített BLE-kapcsolat nélküli fokozat-időkorlát |
| `FAILSAFE_TIMEOUT_MS` | 10 000 ms | failsafe → deep sleep |
| `FanSession::maxAttempts` / `lockoutMs` | 5 / 60 000 ms | BLE auth védelem |
| `BLE_AUTH_TIMEOUT_MS` | 60 000 ms | PIN nélküli kliens leválasztása |
| `LOW_HEAP_THRESHOLD` | 20 000 byte | lowmem napló küszöb |

---

## Verziótörténet (kivonat)

A teljes, részletes változás-napló ([MOD-x] / [FIX-ESP-x] bejegyzésekkel):
**[verhistory.md](verhistory.md)**.

| Verzió | Változás |
| --- | --- |
| **7.22.0** | **Átvilágítás szimulátorral, tíz javítás** (`[FIX-ESP-69]`–`[FIX-ESP-78]`). Az álló görgőnél kért fokozat a görgő indulásakor bekapcsol. A nem visszaállító indulások törlik a „görgő járt" jelzést, ezért később sem indul el magától. Tápfeszültség-tüske után is van visszaállítás. A flash-írás nem a relékapcsolás pillanatára esik. Hibánál előbb a kimenetek kapcsolnak ki, utána jön a napló. Új naplósorok hálózatkimaradásra és be nem húzó relére. Az ébresztő gombnyomás nem parancs. A PIN nélküli kliens 60 mp után nem foglalja a kapcsolatot. Automata módra váltás után az app első fokozata is érvényes. |
| **7.21.0** | Arduino-ESP32 4.0.0, kapcsolatonkénti BLE-kezelés, új GPIO-ébresztési API és 30 másodperces OTA-próba. |
| **7.20.0** | Visszaállított fokozat időzítése, `ROLLER_OFF`, soros OTA-feldolgozás, időkorlát, hibakódok és hordozható C3/C6 build. |
| **7.19.0** | **BLE-biztonság + OTA-újraindulás.** `[FIX-ESP-66]` **Az OTA-karakterisztika eddig PIN nélkül is mindent elfogadott**: a közelből bárki feltölthetett és telepíttethetett firmware-t, formázhatta vagy törölhette a fájlrendszert. Most ugyanaz az `AUTH:<pin>` kell hozzá (a `ffe1`-en, ugyanabban a kapcsolatban), mint a ventilátor-parancsokhoz; enélkül minden vezérlő-csomagra `0x0F "ERR: AUTH_REQUIRED"` a válasz. **A `sender/ota.py` ezt mostantól automatikusan elküldi** (`--pin`, alapért. `123456`). `[FIX-ESP-67]` **A hibás-PIN zárolás újracsatlakozással kijátszható volt**: bontáskor a számláló és a zárolás is nullázódott. Most csak a zárolás lejárta, sikeres AUTH vagy újraindulás nulláz → legfeljebb 5 próba percenként. `[FIX-ESP-68]` **Sikeres OTA után elmaradhatott az újraindulás**: ha a kliens az eredmény utáni 5 s-on belül bontott, a bontás-kezelő „megszakadt OTA"-nak vette és törölte az ütemezett rebootot → a régi firmware futott tovább. Most a bontás ilyenkor azonnali újraindulást vált ki. |
| **7.18.0** | `[FIX-ESP-65]` **SPIFFS → LittleFS** a `spiffs` partíción (a partíciós tábla változatlan: a `LittleFS.begin()` alapból ezt a címkét keresi). Indok: **áramszünet-biztos** copy-on-write írás (az eszköz pont brownout/WDT után, bootkor naplóz, és OTA alatt ~0,7 MB-ot stagel), és a SPIFFS ~75–80% telítettség fölötti drasztikus lassulásának elkerülése. A mount kétlépcsős lett: előbb formázás nélkül, és ha nem csatolható, formázás **+ napló** (`[fs] mount failed -> formatted`) — így a váltás egyszeri formázása és egy későbbi fájlrendszer-sérülés is látszik. **Frissítéskor a régi `diag.log` egyszer elveszik.** Ár: +6,6 kB flash, +120 B statikus RAM. |
| **7.17.0** | **Karbantarthatóság (viselkedés-semleges).** Két **fordítási idejű** védőháló: `static_assert` a **pin-ütközésre** (a `PINS` blokk kézzel karbantartott C3/C6 listája — a C3-on a GPIO20/21 = U0RXD/U0TXD és a GPIO2/8/9 strapping miatt különösen éles), és arra, hogy a **`BUTTON_PIN` képes-e deep sleepből ébreszteni** (`SOC_GPIO_DEEP_SLEEP_WAKE_VALID_GPIO_MASK`) — rossz láb esetén eddig az eszköz egyszerűen nem ébredt volna fel. Duplikációk kiemelése: `fanRelaysOff()` (8 helyen ismételt hármas) és `ledBlink()`/`ledHeartbeat()` (a piros/sárga ág szó szerint ugyanaz volt; `handleLEDs()` ~100 → ~25 sor). Az **OTA opkódok** néven nevezve (`OTA_RX_*` / `OTA_TX_*`, csomagformátummal), `SPIFFS.` → `FLASH.` egységesítés, halott `bootMagic` törölve. **CI:** `--warnings all`, és a build elbukik, ha a sketch sorára esik `warning:` (ez fogta volna meg magától a NimBLE-váltáskor a deprecated `BLE2902`-t). Flash: C3 685 799 → **685 717**, C6 787 842 → **787 760** bájt. |
| **7.16.2** | `[FIX-ESP-64]` **A watchdog már csak a `loop()`-ot figyeli** (`idle_core_mask = 0`, ami az Arduino gyári beállítása is). Az idle-task bejegyzés nem azt méri, hogy „él-e a program" (azt a `loopTask` bejegyzése teszi), hanem hogy „volt-e a CPU-nak üresjárata"; egymagos chipen ez alig ad pluszt (ha bármi tényleg felzabálja a CPU-t, a `loop()` sem fut, tehát a saját bejegyzésünk amúgy is eldurran), viszont **féloldalassá tette a `performUpdate()` `esp_task_wdt_delete(NULL)` hívását** a hosszú flash-írás alatt, és egy téves pánik `TASK_WDT` reset-okot ad, amit a boot-helyreállítás hibás resetnek tekint → **visszakapcsolhatta volna a görgőt**. Az OTA-leiratkozás így már teljes (nem marad TWDT-bejegyzés, a timer is leáll). |
| **7.16.1** | `[FIX-ESP-63]` **A boot-kori watchdog-konfiguráció némán elbukhatott.** A `setup()` ellenőrzés nélküli `esp_task_wdt_deinit()`+`esp_task_wdt_init()` párral írta felül a TWDT-t; a `deinit()` viszont `ESP_ERR_INVALID_STATE`-tel bukik, ha bárki fel van iratkozva a TWDT-re, és akkor az `init()` is ("already initialized") → **némán a gyári 5 s marad a szándékolt 15 s helyett**. (A mai core-beállítással átmegy — de ez a körülményektől függ, nem a kódtól.) Helyette `esp_task_wdt_reconfigure()` (a futó TWDT-t írja át, `deinit()` nélkül), `init()` csak tartaléknak; minden visszatérési érték ellenőrizve, hiba esetén `diag.log` bejegyzés. Ugyanez a `performUpdate()` négy WDT-visszairatkozására is. |
| **7.16.0** | **Átvilágítás + toolchain a 3.3.11-es core-ra.** `[FIX-ESP-57]` **bukott OTA-telepítés után az eszköz véglegesen OTA-módban ragadt** (nem futott a gomb, a failsafe, a relé-figyelés, a diag és az NVS-mentés sem, csak BLE-bontás/áramtalanítás hozta vissza) — a `performUpdate()` bukó ágai nem állították vissza az `otaMode`-ot; közös `otaResetState()`. `[FIX-ESP-58]` `pServer->disconnect(0)` **hardkódolt** kapcsolat-azonosítóval: NimBLE (core 3.3.x) alatt a `conn_handle` az első újracsatlakozás után már nem `0`, így a bontás elmaradt — a kód mégis `bleConnected=false`-ra állt, az `onDisconnect` nem futott le, és a 12 perces „BLE elszállt" biztonsági lekapcsolás **el sem indult**; javítva `getConnId()`-re. `[FIX-ESP-59]` a **bootkori relé-önteszt elévülése**: eddig a végtelenségig függőben maradhatott, és órákkal később, az első BLE-bontáskor sült el — járó görgő mellett lekapcsolta a fő relét, miközben a `mainActive` igaz maradt → azonnali **téves STUCK-failsafe**; most 15 s-os ablak + üzemi állapotnál elévül, és a teszt a `mainActive`-ot is nullázza. `[FIX-ESP-60]` a failsafe fizikailag lehúzta a tápengedélyt, de a `relaysEnabled` flag `true` maradt. `[FIX-ESP-61]` NimBLE: a kézi `BLE2902` deprecated → csak Bluedroid alatt fordul bele. `[FIX-ESP-62]` OTA: csonka `0xFB`/`0xFE`/`0xFF` csomagnál a fejléc-mezőket a BLE-puffer végén túl olvastuk. **CI/toolchain: `esp32:esp32@3.1.3` → `@3.3.11`** (build.sh, GitHub Actions, SessionStart hook); a hook OneButton-telepítése `git clone`-ra váltott (a tarball-útvonalat a webes környezet tiltja) és jelzi, ha elbukott. |
| **7.15.0** | **Deep sleep alatt beragadó görgő-relé javítása.** `[FIX-ESP-55]` **pad-hold**: alvás előtt a firmware rögzíti (`gpio_hold_en` + C3-on `gpio_deep_sleep_hold_en`) az 5 relé-lábat, így alvás alatt sem lebegnek — eddig a `RELAY_EN`/`RELAY_MAIN` az alvás teljes idejére nagyimpedanciás lett, és a görgő reléje behúzva maradhatott (ébredéskor a bootteszt jogosan beragadt fő relét jelzett → failsafe). A `setup()` a biztonságos szintre hajtás után oldja fel a holdot (C6-on a GPIO2 RTC-holdja az ébredést is túléli). `[FIX-ESP-56]` **kontrollált kikapcsolás**: az `enterDeepSleep()` eddig csak fizikailag kapcsolt le (`disableRelays()`), de a „görgő aktív volt" jelzés `savedMain=1`-en maradt RTC-ben **és** NVS-ben — egy későbbi BROWNOUT/WDT/UNKNOWN reset boot-helyreállítása ebből **magától visszakapcsolta a görgőt**. Most az alvás (és a `POWERON` → alvás) nullázza az állapotot; a `disableRelays()` a `mainActive`-ot is törli, az OTA-reboot pedig a reset előtt biztonságos szintre hajtja a reléket. |
| **7.14.9** | **Átvilágítás.** `[FIX-ESP-50]` **kritikus regresszió**: a hibás reset utáni boot-helyreállítás tévedésből az 5x-kattintásos bypass-kapcsoló alá került, így alapbeállításban (bypass=ki) **egyáltalán nem futott** — visszaállítva feltétel nélkülire. `[FIX-ESP-51]` OTA **heap-túlolvasás**: a `0xFC` ellenőrizetlen hosszmezője a 16 KB-os pufferen túlra olvastatott (a `0xFB` író ág már határ-ellenőrzött volt) → határellenőrzés + abort. `[FIX-ESP-52]` `DIAGCLR` aktív `DIAG?` stream közben csonkolta a naplót nyitott olvasó-handle mellett → a kérés függőben marad. `[FIX-ESP-53]` további `millis()`-túlcsordulásra érzékeny határidők (OTA reboot/telepítés, forrás-prioritás zárolás) wrap-safe-re. Memória/CPU: OTA-csomagonkénti és BLE-parancsonkénti felesleges `String` heap-allokációk megszüntetése (`getLength()`, `constexpr` PIN-ellenőrzés), halott globálisok/include/őrfeltétel törlése. |
| **7.14.0** | **`RELAY_ROLLER` → `RELAY_MAIN`** átnevezés: a fő relé a **görgőt ÉS a ventilátor tápját** kapcsolja (a hozzá tartozó belső nevek `main`-re: `mainActive`, `savedMain`, NVS-kulcs `fan/main` stb.; a BLE `ROLLER:` wire-parancs marad). **Bootkori relé-önteszt** (`RELAY_TEST_AT_BOOT`): SW-reset/gombébresztéskor a fan-reléket sorban kapcsolja (fő relé OFF), és a bontón mért AC-ból **beragadt fő relét** detektál → `[relay] main stuck!` + failsafe. **CRC32 önteszt → OTA letiltás** FAIL esetén (release-ben is) + `OTA_ROLLBACK_ON_CRC_FAIL` kapcsoló. **diag.log: csak hibák** + sticky `[ver]` verziósor (trim/`DIAGCLR` megőrzi) + `[relay]` cimkék; a `[sleep]`/health-check-OK info-sorok kivéve. **Fan-sense konzisztencia** a fő relével: fő relé OFF alatt nincs AC-referencia → a mismatch-figyelés kilép (nincs téves STUCK/NOAC), `activateMain` grace-t állít, `deactivateMain` a fan-reléket+zónát nullázza; a fokozatváltás fő relé nélkül is végrehajtódik. **Aktivitás-definíció**: fő relé be ÉS megy a ventilátor (auto módban BLE-vel, manuál módban anélkül). |
| **7.13.0** | **AC-érzékelés a relé bontó (NC) érintkezőjén** (a soros fan-tekercsek miatt a kimenet-figyelés nem tudta megkülönböztetni a fokozatokat) → bekötés-leképezés a `FAN_SENSE_AC_MEANS_ENGAGED` makróval (alapból **`0`**); a detektálás **LOW-alapú** (opto-vezetés), így az opto-kimeneti RC-szűrő kiesése **sem** ad téves STUCK-ot. A STUCK/NOAC failsafe-logika változatlanul helyes. **Soros kimenet egységesítése**: `Serial.begin` (és `flush`) csak ha `DEBUG`/`OTA_DEBUG`/`BOOT_DIAG` valamelyike aktív; minden debugon kívüli `Serial.print` kapuzott makróra cserélve. Megjegyzések egysorosra húzva. |
| **7.11.1** | Brownout/reset-**hurok-megszakító** (RTC-számláló): rövid időn belül ismétlődő hibás reset → a boot nem állítja vissza a görgőt/ventit, idle marad (30 s stabil futás után nullázódik). Relék **azonnali tiltása** a `setup()` legelején (C6 GPIO17 boot-felhúzás ellen). Főleg a C6 „visszaállítás után furán működik / nincs serial" tünetre. |
| **7.11.0** | RAM-optimalizálás: a kettős, statikus 2×16 KB OTA-buffer helyett **egy, dinamikusan allokált** buffer (csak OTA alatt). Statikus RAM **−32 KB** (globálisok 72→39 KB, szabad RAM ~255→~288 KB). Működés bitre azonos; malloc-hiba esetén az OTA érthető hibával nem indul. |
| **7.10.1** | XIAO ESP32-C6: bootkor a **külső antenna** kiválasztása (RF-switch: `WIFI_ENABLE` GPIO3 LOW + `WIFI_ANT_CONFIG` GPIO14 HIGH), a rádió indítása előtt. Csak C6-on fordul bele; C3 változatlan. |
| **7.10.0** | **XIAO ESP32-C6 támogatás**: a pinkiosztás cél-chip szerint feltételes (`CONFIG_IDF_TARGET_ESP32C6` → C6, egyébként C3). A `build.sh` `TARGET=c3/c6`-tal fordít. C6 GPIO-k: FAN 23/22/21, ROLLER 2, EN 17, BUTTON 1, LED 0/16, SENSE 19/20/18. |
| **7.9.1** | OTA-indítás determinisztikus: a `0xFF`-re a fogadó azonnal `0xF1 0`-t kér (a régi `0xAA`-handshake helyett) → megszűnik a „stuck part 0" verseny. Csonka `0xFC` (<9 byte) → part-újrakérés a csendes eldobás helyett. Közös `otaAbort()` helper. |
| **7.9.0** | OTA per-part **CRC32 + újraküldés**: a `0xFC` 4 byte zlib-CRC32-t hordoz, a fogadó a SPIFFS-írás előtt ellenőrzi, hibánál ugyanazt a partot újrakéri (max 5×, utána abort + diag.log). Soros part-feldolgozás (a kettős-buffer versenyhibák kiváltva), CRC32 boot-önteszt. Régi (CRC nélküli) küldő nem támogatott. |
| **7.8.6** | A failsafe-állapot nullázása (RTC+NVS+logikai) közös `zeroStateForFailsafe()` helperbe került, és már a failsafe **detektálásakor** lefut (a `STATE_FAILSAFE` beállítása előtt). Megszűnik a detektálás és a `failSafeMode()` első lefutása közti időablak → failsafe melletti hibás reset sem állítja vissza a reléket. |
| **7.8.5** | `FAN_SENSE` bekapcsolva (`FAN_SENSE_ENABLE` 0→1): a 3× H11AA1M opto figyeli a relé-kimeneteken a 230V AC-t. STUCK → szinkron `diag.log` + azonnali failsafe; NOAC → egyszeri figyelmeztetés + `diag.log` (failsafe nélkül). |
| **7.8.4** | A relé-kimenet ellenőrzések (2+ relé LOW GPIO-visszaolvasás; FAN_SENSE esetén a 230V AC eltérés) a `normalMode()`-ban a fokozatváltás **után** futnak, hogy a frissen beállított relé-állapotot értékeljék. Failsafe-logika és küszöbök változatlanok. |
| **7.8.3** | Failsafe belépéskor a görgő + fokozat állapota minden tárolóban (logikai + RTC + NVS) lenullázódik — failsafe közbeni hibás reset (akár BROWNOUT) **sem** indítja újra a görgőt/ventilátort. |
| **7.8.2** | Boot-helyreállítás: zóna **RTC-elsőbbséggel** (a „magasabb zóna" heurisztika helyett); a **görgő állapota is perzisztens** (RTC+NVS), és csak akkor áll vissza, ha tényleg aktív volt → nincs idle-ből váratlan indítás; `saveZoneToNvsIfStable()` kritikus szekciós zóna-olvasás. |
| 7.8.1 | Aszimmetrikus reakció a kimenet-figyelésben: STUCK → azonnali failsafe; NOAC → csak egyszeri figyelmeztetés + `diag.log`, failsafe nélkül. |
| **7.8.0** | Fan relé KIMENET figyelése 3× H11AA1M optóval (GPIO6/7/20), AC-tudatos idő-ablakos detektálással; tartós eltérésnél failsafe + `diag.log`. |
| 7.7.3 | Boot-diagnosztika a soros monitorra (RTC/NVS/`diag.log`). |
| 7.7.2 | NVS force-mentés 5 percenként sűrű váltogatásnál is. |
| 7.7.1 | Boot NVS olvasás default −1 (a fallback javítása). |
| **7.7.0** | Interrupt cleanup visszatéve a deep sleep elé (INT_WDT ellen). |
| 7.6.9 | Hosszabb türelmi szünetek az `enterDeepSleep()`-ben (INT_WDT ellen). |
| 7.6.8 | WDT resetek (INT/TASK/WDT) is a görgő + fokozat visszaállításban. |
| 7.6.7 | Hibrid fokozat-mentés: RTC (resetre) + NVS (áramtalanításra). |
| 7.6.6 | BROWNOUT/UNKNOWN reset után görgő + fokozat auto-visszaállítás. |
| 7.6.5 | RELAY_SWITCH_DELAY_MS → 10 ms (rövidebb táp-tranziens). |
| 7.6.4 | OTA magic-byte ellenőrzés a félrevezető „Decryption error" helyett. |
| 7.6.3 | `enterDeepSleep()` forrásának naplózása (`[sleep] src=…`). |
| 7.6.0 | SPIFFS diag napló, BLE-n lekérdezhető (reset ok + lowmem). |
| 7.5.0 | BROWNOUT reset után deep sleep helyett újraindulás. |

---

## Licenc

Lásd a [`LICENSE`](LICENSE) fájlt.
