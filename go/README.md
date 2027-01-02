# Smart Fan Controller • Go

A [Python v8 vezérlő](https://github.com/manszabi/smart_fan_controller_zwift_v8) önálló Go-változata az eredeti ESP32 firmware-hez.

## Első indítás Windows x64-en

1. Csomagold ki a teljes Windows ZIP-et egy írható, külön mappába. A kész programhoz nincs szükség fordítóra. Fordításhoz Go 1.26.1 kell. A forrásból a `build_windows.bat` készíti el a `SmartFan-Go.exe` programot.
2. A `Demo.bat` szimulált adatokkal működik. Sem a ventilátort, sem a Zwiftet nem indítja el.
3. Másold a saját `settings.json` fájlodat a program mellé, vagy szerkeszd a mellékelt mintát. Az `Ellenorzes.bat` szigorúan ellenőrzi a megadott értékeket, a fájlt érintetlenül hagyja.
4. Az `Adatproba.bat` valódi adatforrásokat használ a ventilátor vezérlése és a Zwift automatikus indítása nélkül. A Zwift API-t használó adatpróba is bejelentkezhet. Külső UDP-adóval használd a `SmartFan-Go.exe --dry-run --udp-only` parancsot.
5. Az `Inditas.bat` élesben vezérel. Egyszerre egy vezérlőt futtass. Kilépéshez kattints az × gombra, vagy írj a konzolba `q`-t, majd nyomj Entert. Ellenőrizd a ventilátor és a görgő leállását.

## Használat

- Jobb kattintással válthatsz kézi módra. A fokozatgombok kézi módban aktívak. Az AUTO gomb a friss mérésekből újraszámolja a fokozatot. A konzolban a `0`–`3` számok közvetlenül kézi fokozatot választanak, az `auto` visszakapcsol.
- A kijelzőt húzással mozgathatod, a jobb alsó sarokkal méretezheted. A jobb gombos menüben állítható a hangerő és az átlátszóság. A `hud.save_hud_settings` engedélyezésekor a program a beállításokat és az ablak helyét kilépéskor menti.
- A P és HR sor az adott forrás utolsó érvényes mintáját figyeli. A TX a legutóbbi sikeres fokozatírás óta eltelt időt jelzi. A kapcsolódás után a vezérlő az első érvényes döntésig vár a `LEVEL` paranccsal.
- Az alacsonyabb fokozatra váltás a késleltetés lejárta után friss átlagra vár. Ha az összes döntő forrás kiesik, automata módban a ventilátor a legutolsó érvényes méréstől számítva legfeljebb 30 percig tartja a fokozatot. A kézi fokozat jelkieséskor is érvényben marad.
- Leálláskor a vezérlő megkísérli a `ROLLER:0` és a `LEVEL:0` elküldését. Hiányzó `ROLLER_OFF` visszajelzésnél ellenőrizd az eszközt.

## Beállítások és adatvédelem

Normál indításkor a hibás mezők alapértéket kaphatnak. Sérült JSON esetén a program megkísérli a legutóbbi hibás fájlt `.incorrect` végződéssel menteni. A régi `ble` szakaszt is felismeri. Használd a `--settings` kapcsolót, ha másik fájlt szeretnél megadni. A `--headless` kapcsoló kikapcsolja a kijelzőt.

A `zwiftudp` bemenethez a lekérdező külön folyamatban indul. Ha a bejelentkezés meghiúsul, a vezérlő továbbra is fogadhat UDP-adatot. A `--udp-only` kikapcsolja a lekérdezőt. A `ZWIFT_USERNAME` és `ZWIFT_PASSWORD` környezeti változók elsőbbséget élveznek a JSON értékeivel szemben. Windows alatt sikeres bejelentkezés után a program a fájlból olvasott jelszót a Windows Hitelesítőadat-kezelőbe menti. Csak sikeres visszaolvasás és egyező fiókadatok esetén üríti ki a JSON jelszómezőjét. A beállításfájl és a biztonsági másolat is tartalmazhat jelszót. Egyiket se tedd közzé.

## Ellenőrzés és korlátok

A forrás `go` mappájában futtasd a `go test ./...` és a `go vet ./...` parancsokat. Támogatott rendszeren a `go test -race ./...` az adatelérések ütközéseit is vizsgálja. Az ANT+ USB2 és USB-m kezeléséhez Windows alatt WinUSB, Linuxon USB-eszközhozzáférés szükséges.

A Windowsos kijelző natív Win32 felület. Elrendezése, a hangok időzítése és a többmonitoros visszaállítás eltérhet a Python Qt felületétől. A Linuxon futó tesztek a vezérlést, a protokollokat és a hibakezelést vizsgálják. A Windowsos indítást, a hitelesítőadat-tárolást, a Zwift élő API-ját és a valódi BLE, ANT+ és ESP32 eszközöket külön kell ellenőrizni.
