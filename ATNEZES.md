# Átnézés – 2026. december 31.

- **Branch:** `claude/atnezes-2026-12-31`, a `main` `1a17c70` commitjára épül. Nem készült PR, és semmi nincs beolvasztva.
- **Verzió:** 8.1.1 → 8.2.0. A mellékelt firmware 7.21.0 → 7.22.0, ezt az eszközre neked kell feltöltened.
- **Röviden:** Tizenöt programhibát javítottam. Mindegyiket először a régi kódon idéztem elő, majd ellenőriztem, hogy az újon már nem jön elő. A legtöbb akkor zavart, amikor edzés közben kellett volna magától helyreállnia a programnak. A két kézikönyvből hiányzó részeket is pótoltam. Valódi Windowson, ventilátorral és Zwifttel semmi nem futott.

> **Előbb a `FanController_OTA_debug` branchét olvaszd be, utána ezt.** A mellékelt firmware onnan másolódik, és a CI az `esp32_firmware/UPSTREAM_COMMIT` fájlban megadott commithoz hasonlítja. Ha ott „squash" beolvasztást választasz, írd át ezt a fájlt az új commit azonosítójára.

[Minden változás a GitHubon](https://github.com/manszabi/smart_fan_controller_zwift_v8/compare/main...claude/atnezes-2026-12-31)

## 1. Javított hibák

### Ventilátor és Bluetooth

| # | Mi volt a baj | Mikor jön elő | Javítás |
|---|---|---|---|
| 1 | A program végleg abbahagyta a csatlakozást, és ezt nem jelezte. | Ha a Windows szakít meg egy Bluetooth-műveletet, például mert az eszköz csatlakozás közben eltűnik. A program ezt a saját leállításának hitte. | Hibának számít, és tovább próbálkozik. |
| 2 | Négy hiba után végleg leállt egy részegység, például a ventilátor-kezelés. | Akkor is, ha a hibák között órákig minden jó volt. | Öt perc hibátlan futás után elölről számol. Ha mégis leáll valami, üzenetet kapsz róla. |
| 3 | A HUD `ONLINE`-t mutatott, a ventilátor mégsem mozdult. | Ha a `pin_code` értéke `null`, a vezérlő viszont PIN-t kér. | `PIN FAIL` látszik, és az üzenet megmondja a teendőt. |
| 4 | A program örökké a régi címet hívta. | Vezérlőcsere után, vagy ha az automatikus keresés rossz eszközt talált. | 10 sikertelen próbálkozás után újra keres. |

### Szenzorok és kijelzés

| # | Mi volt a baj | Mikor jön elő | Javítás |
|---|---|---|---|
| 5 | Az 1000 W feletti mérés kimaradt az átlagból, ezért sprintnél alacsonyabb fokozat jött. | A `max_watt` legfeljebb 1000 lehetett. A próbában 1100–1200 W mellett 130 W-os átlag jött ki. | A felső korlát 3000. Az alapérték 1000 maradt, ezt neked kell megemelned. |
| 6 | A 0 bpm friss adatnak számított, így a kiesést semmi nem jelezte. | Elcsúszott vagy száraz pulzuspántnál, BLE-n és ANT+-on. | Kiesésnek számít, ahogy a Zwift-forrásnál eddig is. |
| 7 | A BLE-szenzor kiesésekor nem szólt hang. | Mindig. Az ANT+-szenzoroknál szólt. | Mindkettőnél szól, visszatéréskor is. |
| 8 | Bezáráskor a program majdnem egy másodpercet várt. | Kikapcsolt hangnál is kivárta a leállító hang hosszát. | Ilyenkor azonnal bezár. |

### Zwift

| # | Mi volt a baj | Mikor jön elő | Javítás |
|---|---|---|---|
| 9 | Az egész edzésen nem jött Zwift-adat. | Ha induláskor 4,5 percig nem volt internet, vagy a Zwift szervere nem válaszolt. | A lekérdező ilyenkor újraindul. Rossz jelszónál továbbra is leáll. |
| 10 | Egyáltalán nem jött Zwift-adat. | Ha a programot más mappából indítottad, például parancsikonból vagy ütemezett feladatból. | A lekérdező bárhonnan megtalálja a csomagot. |
| 11 | A program 5 perc után bezárta magát. | Ha a Zwift indítása vagy frissítése ennél tovább tartott. | Amíg az automatikus indítás dolgozik, az 5 perc nem telik. |
| 12 | A program edzés közben bezárta magát. | Ha egyetlen alkalommal nem tudta kiolvasni a futó programok listáját. | A „nem tudom" válasz nem jelent kilépést. |
| 13 | A Zwift korlátozása (429) után 5 másodpercenként újra kérdezett, ami a korlátozást csak fenntartja. | Ha túl sok a lekérdezés. A szerver által kért szünetet is figyelmen kívül hagyta. | A várakozás 5-ről 60 másodpercre nő. A szerver kérését 120 másodpercig betartja. |
| 14 | Bezárás után a program akár fél percig tovább futott a háttérben. | Ha közben a Zwift Launcher ablakára várt. | Azonnal leáll. |
| 15 | Hibakövetés jelent meg a lekérdező ablakában. | Ctrl+C a bejelentkezés közben. | Rendben kilép. |

### Kézikönyvek (`manual.odt`, `mukodes.odt`)

| # | Mi volt a baj | Javítás |
|---|---|---|
| 16 | LibreOffice-ban öt táblázat utolsó oszlopa vagy oszlopai nem látszottak, például a pulzushatárok és a LED-jelzések jelentése. A 2. fejezetből egy felsorolás is hiányzott. | Minden látszik. |
| 17 | Több leírás elavult: 5.2.0-s és 7.14.7-es firmware, titkosítatlan jelszó, 30 perces alvás, PIN nélkül folytatott kapcsolat, visszakapcsolás áramszünet után. | A mai működést írják le. |

A firmware saját hibáit a `FanController_OTA_debug` repó `ATNEZES.md` fájlja sorolja fel.

## 2. Viselkedésváltozások – ezekre figyelj

- **1000 W felett sprintelsz?** Írd át a `settings.json`-ban a `power_zones.max_watt` értékét, például 2000-re.
- **Hiányzó PIN:** a program bontja a kapcsolatot, és újraindításig nem próbálkozik. Rossz PIN-nél eddig is így volt.
- **Hálózati hiba a Zwift-bejelentkezésnél:** a lekérdező ablaka nagyjából 5 percenként bezárul és újra megnyílik, amíg nem sikerül.
- **0 bpm:** a kijelzőn „– – –" és `FAIL` látszik, nem 0.
- **BLE-szenzor:** új hang kieséskor és visszatéréskor.
- **Zwift-korlátozás (429):** hosszabb szünet jöhet az adatokban. A ventilátor közben az utolsó fokozaton marad.

## 3. Modernizálás, rendbetétel

- A csatlakozás a keresésben talált eszközt használja. Eddig Windowson minden csatlakozás előtt egy második keresés is lefutott.
- A lekérdező kilépési kódjai külön fájlban vannak (`smart_fan_controller/exitcodes.py`), és a `CONFIGURATION.md` leírja őket.
- 30 új teszt az alkalmazáshoz. A firmware-hez a teljes vázlat szimulátora is átkerült.
- A `build_exe.bat` figyelmeztet, ha a saját `settings.json` fájlod kerül a csomagba, mert abban PIN és jelszó is lehet.
- A CI a `claude/` ágakra is lefut. OneButton 2.6.2, `actions/checkout@v7`.
- A README, a CONFIGURATION, az ARCHITECTURE, a DEVELOPMENT és a CHANGELOG a kódhoz igazítva.

## 4. Amit nem változtattam meg, de érdemes eldöntened

1. **A `max_watt` alapértéke 1000 maradt.** Javaslom a 2000-et: egy hibás mérést az is kiszűr, a sprintet viszont nem dobja el. A meglévő `settings.json` fájlokat ez nem módosítaná.
2. **A BLE-szenzornál nincs „kapcsolódva, de nincs adat" figyelés.** Ha a szenzor kapcsolatban marad, de elhallgat, a HUD `FAIL`-t mutat, a program viszont nem csatlakozik újra. Az ANT+-nál van ilyen figyelés.
3. **A `build_exe.bat` a saját `settings.json` fájlodat másolja a csomagba.** Biztonságosabb lenne mindig a mintafájlt tenni bele, de akkor az exe mellé neked kellene odamásolnod a sajátodat.
4. **Rossz PIN után újraindításig nincs új próbálkozás.** Ez véd a vezérlő zárolása ellen, viszont a javított beállításhoz újra kell indítani a programot.
5. **A gyári PIN `123456`, és nyilvánosan olvasható.** A cseréje a firmware-ben, a `settings.json`-ban és a `sender/run.bat` fájlban is kell.
6. **A `docs/javitasok.md` egy korábbi átnézés feljegyzése.** Ha már nem kell, törölhető.

## 5. Ellenőrzés

| Mit | Eredmény |
|---|---|
| A 15 programhiba előidézése az eredeti kódon | mind a 15 előjön |
| Ugyanaz a próba az új kódon | egyik sem jön elő |
| Teljes tesztkészlet Linuxon, Python 3.13 és 3.15, HUD-dal és ANT+-szal | 677 átment, 11 kihagyva, 0 hiba |
| Ugyanez Python 3.11-en, HUD és ANT+ nélkül | 609 átment, 13 kihagyva, 0 hiba |
| Az `esp32_firmware/` összevetése a firmware-repóval | 27 fájl egyezik |
| Önálló program készítése PyInstallerrel (Linux) | elkészül, a főprogram és a lekérdező is elindul |
| Mindkét kézikönyv megjelenítése LibreOffice-ban | minden bekezdés látszik |

**Amit nem tudtam kipróbálni:** valódi Windows a HUD-dal és a Bluetooth-szal, valódi ventilátor-vezérlő, ANT+-vevő és szenzorok, valódi Zwift-bejelentkezés, a Zwift Launcher ablaka, a `build_exe.bat`. A Bluetooth, az ANT+, a Zwift szervere és a Launcher a próbákban utánzat volt.
