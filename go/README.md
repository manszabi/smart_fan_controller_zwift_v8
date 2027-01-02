# Smart Fan Controller • Go

A [Python-vezérlő](../README.md) önálló Go-változata az eredeti ESP32 firmware-hez.

## Gyors próba Windows x64-en

1. A fordításhoz Go 1.26.1 szükséges. A `go` mappában futtasd a `build_windows.bat` fájlt. Elkészíti a `SmartFan-Go.exe` programot, és ha még nincs saját konfigurációd, a mintából létrehozza a `settings.json` fájlt.
2. A `Demo.bat` szimulált adatokkal indul. A ventilátort és a Zwiftet nem indítja el.
3. Állítsd be a saját eszközeidet a `settings.json` fájlban. Az `Ellenorzes.bat` a beállításokat, az `Adatproba.bat` az adatforrásokat ellenőrzi a ventilátor vezérlése nélkül.
4. Az `Inditas.bat` élesben vezérli a ventilátort. Egyszerre egy vezérlőt futtass. Kilépéshez a konzolban nyomd meg a **q** és az **Enter** billentyűt.

A [közös útmutató](../PORTS.md) ismerteti a beállításokat, a jelkiesés kezelését és a teszteket. A Windowsos kijelző és a fizikai eszközök működését még ellenőrizni kell.
