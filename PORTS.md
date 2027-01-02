# Smart Fan Controller • Rust és Go

A két önálló asztali vezérlő az eredeti [Python v8.2.0 projekt](https://github.com/manszabi/smart_fan_controller_zwift_v8/tree/7734dbb928879b83ee8ba8285a53f07f9eb8dc9b) alapján készült. A Windows x64 csomagok futtatásához elég a mellékelt program és a beállításfájl. Az ESP32 meglévő firmware-e és az OTA-eszközök változatlanok.

## Első próba Windows 10 vagy 11 alatt

1. Csomagold ki az egyik ZIP-et saját mappába. A két változat pontosan ugyanazt a ventilátort tudja vezérelni, ezért egyszerre csak egyet futtass éles módban.
2. Kattints a **Demo.bat** fájlra. A demó 30 másodperces ciklusban változtatja a teljesítményt és a pulzust. Nincs hálózati bejelentkezés, USB-, Bluetooth- vagy Zwift-indítás. Az átlagolás miatt a kijelzett értékek fokozatosan változnak.
3. A lebegő kijelzőn egy zónagomb rögtön kézi módra vált. Az AUTO visszaadja a vezérlést a szenzoroknak. A felső sávval mozgathatod az ablakot. Jobb kattintással a hangerőt is állíthatod.
4. Kilépéshez használd a kijelző × gombját vagy a konzolban a q és Enter billentyűket. A konzol közvetlen bezárása vagy a folyamat kényszerített leállítása megakadályozhatja a kikapcsolási parancsokat.

A konzol parancsai a 0, 1, 2, 3, auto és q. Minden parancs után nyomj Entert.

## Saját beállítások és első éles próba

- Másold a meglévő settings.json fájlodat a kicsomagolt mappába, vagy szerkeszd az ott lévő mintát. Az eredetiről tarts meg egy másolatot. Szabványos UTF-8 JSON-t használj, megjegyzések nélkül.
- Az **Ellenorzes.bat** csak a konfigurációt ellenőrzi. Az **Adatproba.bat** az igazi bemeneteket használja, beleértve a beállított Zwift-fiókot is, de nem kapcsolódik a ventilátorhoz és nem indítja el a Zwiftet.
- Az **Inditas.bat** éles üzemet indít. Kapcsolódás után a program kiadja a ROLLER:1 parancsot, akkor is, ha a ventilátor aktuális fokozata nulla. Az első próbán legyen elérhető a fizikai kikapcsoló. A megjelenített zóna a kért fokozat. A BLE OK a sikeres adatátvitelt jelzi, a relé tényleges állását nem méri.
- A ble_fan.device_name mezőben megadhatod az ESP32 pontos nevét. A null érték az első megfelelő szolgáltatásazonosítójú eszközt választja. Több hasonló eszköznél állíts be egyedi nevet. A ble_fan.pin_code egyezzen a firmware PIN-jével. Vezető nullához szövegként add meg. A null csak PIN nélküli firmware-hez való.
- Kilépéskor a vezérlő megpróbálja elküldeni a ROLLER:0 és LEVEL:0 parancsot, majd vár a ROLLER_OFF válaszra. Ha nem kap visszaigazolást, ellenőrizd a berendezést. Kapcsolatszakadáskor a fizikai leállás az ESP32 viselkedésétől is függ.

## Bemenetek

A datasource.power_source és datasource.hr_source külön állítható. A null kikapcsolja az adott bemenetet. A heart_rate_zones.enabled mező false értéke a pulzusmérést és a pulzus szerinti vezérlést is letiltja.

| Érték | Használat |
|---|---|
| zwiftudp | Megadott felhasználónévvel és jelszóval közvetlen Zwift HTTPS-lekérdezés, legalább 3 másodperces időközzel. Hiányzó belépési adatoknál helyi UDP-fogadás. |
| ble | Szabványos BLE Cycling Power vagy Heart Rate szenzor. A ble_power_device_name és ble_hr_device_name pontos névvel szűrhet. |
| antplus | Garmin ANT USB2 vagy USB-m, 0FCF:1008 vagy 0FCF:1009. Windows alatt WinUSB-kompatibilis illesztőprogram kell. A korábbi libusb0 driver eltérhet. A 0 eszközazonosító automatikus keresést jelent. |

**Zwift** esetén a minta üres fiókadatokkal a 127.0.0.1 gép 7878-as UDP-portján vár. A Zwift önmagában nem küld ide JSON-t. Használhatod a meglévő UDP-segédprogramot vagy a beépített HTTPS-klienst. A várt csomag például `{"power":185,"heartrate":142}`. A --udp-only kapcsoló kényszeríti az UDP-bemenetet. A 127.0.0.1 cím megtartásával a bemenet helyi marad.

A beépített kliens a ZWIFT_USERNAME és ZWIFT_PASSWORD környezeti változókat vagy a zwift_api.username és zwift_api.password mezőket olvassa. Üres jelszónál Windows alatt az eredeti alkalmazás által mentett SmartFanController/Zwift/<kisbetűs felhasználónév> bejegyzést is ellenőrzi. A két új változat nem írja át a hitelesítőadat-tárat, és a JSON-ba írt jelszót nem törli. Lehetőleg hagyd üresen a jelszómezőt. A személyes beállításokat és naplókat ne tedd közzé.

## Szabályozás

A mintában 200 W az FTP, a pozitív teljesítmény zónáinak felső határa 120 és 178 W. A pulzushatárok 60, 129 és 148 bpm. A heart_rate_zones.zone_mode értéke power_only, hr_only vagy higher_wins. A program időablakos, mintaszámban is korlátozott átlagot használ. A felfelé váltás az átlag alapján azonnali. Lefelé az alapvárakozás 120 másodperc. Nagy esésnél vagy nullára váltásnál a hátralévő idő feleződik, visszaemelkedésnél a beállított határig megduplázódhat.

**Jelkieséskor** a lejárt érték eltűnik a kijelzőről. Ha minden döntő forrás kiesik, automata módban a ventilátor az utolsó érvényes mintától számított 30 percig tarthatja az utolsó fokozatot, majd nullára vált. Kézi módban a kiválasztott fokozat jelkieséskor is megmarad.

## Eltérések és ellenőrzés

- A kompakt, fix méretű Win32-kijelző saját elrendezést és az eredeti hangok egy részét használja. A save_hud_settings bekapcsolásával az ablak helye és a hangbeállítások külön hud-state.json vagy hud-go.json fájlba kerülnek. A --headless elrejti a kijelzőt.
- A Zwift API a programon belül fut, a separate_window beállításnak nincs hatása. Az automatikus indítás a ZwiftLaunchert nyitja meg, a Let's Go gombra kézzel kell kattintani. Az indulás után figyelhető a ZwiftApp.exe kilépése. Az újracsatlakozás folyamatos, a max_retries értékek nem korlátozzák a kísérleteket.
- A --settings kapcsolóval saját fájlt választhatsz. A --demo, --dry-run, --check és --udp-only opciók mindkét változatban használhatók. A demó a beépített mintával és négy másodperces alapvárakozással indul.
- A két Windows x64 EXE Linuxon keresztfordítással készült, nincs digitális aláírásuk. A vezérlést Linuxon teszteltem. A Windows-kijelző, a valós ESP32, az ANT+ adapter és az élő Zwift-fiók ellenőrzése még hátravan.

## Fordítás a forráscsomagból

Rust 1.94 és Cargo használatával a rust mappában futtasd a következőket.

```powershell
cargo test --locked
cargo build --release --locked
.\target\release\smart-fan.exe --demo
```

Go 1.26.1 használatával a go mappában futtasd a következőket.

```powershell
go test ./...
go build -trimpath -ldflags="-s -w" -o SmartFan-Go.exe .
.\SmartFan-Go.exe --demo
```

A kijelző és a Zwift-folyamatfigyelés mindkét változatban Windowsra készült. Linuxon a konzol használható. A Go ANT+ USB-illesztője Windowsra készült. A Rust USB-kezelése az nusb könyvtárat használja.

A port-tests/compare.py két natív program elérési útját várja. Helyi UDP-vel ellenőrzi a kézi és automatikus üzemet. A port-tests/reference.py ezen felül az eredeti projekt smart_fan_controller mappáját igényli a port-tests mellett. A három üzemmódban összesen 168 teljesítmény–pulzus párt ellenőriz változatonként. A Python csak ehhez a két összehasonlító teszthez kell.
