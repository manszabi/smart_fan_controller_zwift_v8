# Az átvizsgálás javításai

Mindkét repóban a `fix/controller-and-firmware-review` ág tartalmazza a módosításokat. A `main` ágak változatlanok.

- [Vezérlő és helyi firmware-másolat](https://github.com/manszabi/smart_fan_controller_zwift_v8/compare/main...fix/controller-and-firmware-review) · `e19bb6a`
- [Önálló firmware és Windows-eszközök](https://github.com/manszabi/FanController_OTA_debug/compare/main...fix/controller-and-firmware-review) · `73b6147`
- [Műszaki források és próbapadi ellenőrzés](https://github.com/manszabi/smart_fan_controller_zwift_v8/blob/e19bb6a3eeef0dd0d0310376ad694111c76bb8a1/DEVELOPMENT.md#ellenőrzött-műszaki-források)

## A 13 hibapont

| Sorszám | Javítás | Ellenőrzés |
|---|---|---|
| 1 | Aktív automatikus fokozatnál a 12 perces védelem reset utáni visszaállításkor is indul. A kézi mód és az önmagában aktív főrelé kivétel. | C++ határérték, újraélesítés, óraátfordulás |
| 2 | Elsőként `ROLLER:0`, utána `LEVEL:0`. A napló megkülönbözteti a kérést, a sikeres írást és a firmware visszaigazolását. | Hiányzó kliens, íráshiba, szimulált `ROLLER_OFF` |
| 3 | Beállított PIN-nél csak `AUTH_OK` engedi a vezérlést. A zárolás átmeneti, rossz PIN-nél leáll az újrapróbálkozás. | Öt BLE-válaszhelyzet |
| 4 | Az ANT+ 0x12 számítás számlálókülönbséget használ. A 0x10 adat egy másodpercig elsőbbséget kap. | OpenANT 1.3.4, 201 W, normál és átforduló számláló, kevert oldalak |
| 5 | A lekérdezési időnél rövidebb vagy vele egyenlő határ futás közben `ceil(2 × periódus + 5)` másodpercre nő. | 3, 15, 20 és 60 másodperces periódus |
| 6 | Célonként külön sketch, partíció- és méretellenőrzés. | XIAO C3 és C6, Arduino CLI 1.6.1, ESP32 core 3.3.11, OneButton 2.6.1 |
| 7 | Közös folyamatközi zár az olvasástól az atomi cseréig. | Külön folyamatból induló HUD-mentés a jelszó törlése alatt |
| 8 | Privát ideiglenes fájl, `fsync` és csere. | POSIX 0600 és Windows tulajdonosi jogosultságlista |
| 9 | A hibás PIN értéke kimarad a naplóból. | Rövid és hibás bemenet naplóellenőrzése |
| 10 | Sérült protobuf esetén a teljes mérés kimarad. | Csonka csomag és érvényes nulla watt |
| 11 | A korábbi világ 404 válasza után a következő ütemezett keresés a profilt vizsgálja. | Szimulált világváltás, 401 és 429 válasz |
| 12 | Kimenetellenőrzés, időkorlát, fájlhibák kezelése, újraküldés, nem nulla hibakód. | Szimulált küldő, CRC, bontás, hibás válasz és elakadás |
| 13 | A BLE-kezelő sorba állítja a kereteket. A főciklus kezeli a puffert és a fájlt. | C++ sorrend- és időkorlátpróba, két firmware-fordítás. A fizikai megszakítási próba hátravan. |

## Hat korszerűsítés

1. A séma és az átlagoló közös mintaszámkorlátot használ. A 3 s × 2 Hz, minimum 6 példában a hatodik minta ad először átlagot.
2. A Bleak és a requests alapfüggőség. A CI új virtuális környezetben telepíti a wheelt és a forrásfán kívül futtatja a két belépési pontot.
3. Közös felhasználói konfiguráció és `--settings` kapcsoló. Forrásból futtatva a repó gyökere, hordozható EXE-nél az EXE mappája maradt az alapértelmezés.
4. A diagnosztikai leírás a `diag_client.py` eszközt jelöli meg.
5. A kritikus feldolgozók leállását `asyncio.TaskGroup` felügyeli. A hibajelzést és a szabályozott leállást konzolos és Qt módban is kipróbáltam szimulált hibával.
6. Az `UPSTREAM_COMMIT` és a szinkronellenőrző 19 közös fájlt fed le. A friss GitHub-másolatok egyeztek. Az ellenőrzés egy szándékosan eltérített tesztpéldányt elutasított.

## Eredmények

- [Alkalmazás CI](https://github.com/manszabi/smart_fan_controller_zwift_v8/actions/runs/50152962257) – 14 sikeres feladat. Windows és Ubuntu, Python 3.11–3.15, Qt, Ruff és a wheel ellenőrzése. A Windows Qt-futásban 579 teszt sikerült, 1 kimaradt.
- [Firmware CI](https://github.com/manszabi/FanController_OTA_debug/actions/runs/50152361556) – 3 sikeres feladat. A küldő és a C++ próbák, valamint a C3 és C6 build is sikerült.
- A helyi Linux-futásokon a teljes készletben 571 sikeres, 9 kihagyott teszt volt Python 3.12 és 3.15 alatt egyaránt. A HUD és OpenANT nélküli futásban 506 sikeres, 12 kihagyott teszt volt.
- Az esptool 5.3.1 mindkét alkalmazáskép chipazonosítóját, ellenőrzőösszegét és hashét érvényesnek találta. A C3 alkalmazásképe 693 600, a C6-é 795 696 bájt, az OTA-hely 1 376 256 bájt.
- Az új főprojektes `firmware.yml` ellenőrzéseit helyben futtattam. A GitHubon az önálló firmware-repóban futott a két fordítás.

## Használati korlátok

A `ROLLER_OFF` szoftveres visszaigazolás. Az érintkezők állapotát és az áramtalanítást nem bizonyítja. Az alkalmazásképek nyilvános gyári PIN-nel készültek. Tartós használathoz válassz saját PIN-t és fordíts újra. A megfelelő lapkához tartozó alkalmazásképet használd.

Fizikai relékapcsolás, rádiós mérés, tényleges OTA, élő Zwift-bejelentkezés és a Windows EXE kézi kipróbálása nem történt.
