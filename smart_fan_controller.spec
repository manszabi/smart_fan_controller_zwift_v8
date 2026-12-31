# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec file for Smart Fan Controller
# Build: pyinstaller smart_fan_controller.spec   (vagy: build_exe.bat)
#
# PyInstaller 6.x: a bytecode-titkosítás (block_cipher / cipher=) és a
# win_no_prefer_redirects / win_private_assemblies argumentumok megszűntek,
# ezért nincsenek már a specben.
#
# UPX szándékosan KIKAPCSOLVA: a UPX-szel tömörített Qt6/Python DLL-ek
# Windows 11 alatt gyakran váltanak ki Defender/SmartScreen téves riasztást,
# és egyes Qt pluginokat (pl. QtMultimedia FFmpeg) el is ronthat. A méret-
# nyereség elhanyagolható a kockázathoz képest.

from PyInstaller.utils.hooks import collect_submodules

# bleak a platform-backendet futásidőben, dinamikusan importálja – a WinRT
# backend minden almodulját (client, scanner, adapter, util, …) explicit
# be kell gyűjteni, különben a frozen exe-ben "No module named
# bleak.backends.winrt…" hibával áll le a BLE. Nem Windows build esetén a
# lista üres marad (a winrt csomagok ott nem importálhatók).
_bleak_winrt = collect_submodules('bleak.backends.winrt')

# --- Main controller exe (v8 – PySide6 HUD) ---
main_a = Analysis(
    ['zwift_fan_controller.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('settings.example.json', '.'),
        ('settings.example.jsonc', '.'),
        # Config package data: a verziókövetett default sablon. A loader.py a
        # __file__-hez képest keresi, ezért a package-beli helyre kell tenni.
        ('smart_fan_controller/config/settings.default.json', 'smart_fan_controller/config'),
        # LCARS Antonio fontok: a hud.py a package-beli fonts/ mappából tölti
        # (az exe mellett: _internal/smart_fan_controller/fonts).
        ('smart_fan_controller/fonts', 'smart_fan_controller/fonts'),
        # LCARS hangeffektek: a hud.py a package-beli sounds/ mappából tölti
        # (az exe mellett: _internal/smart_fan_controller/sounds).
        ('smart_fan_controller/sounds', 'smart_fan_controller/sounds'),
    ],
    hiddenimports=[
        # A belépő script vékony – a tényleges kód a smart_fan_controller csomagban.
        # A fő modulokat expliciten felvesszük, hogy a PyInstaller biztosan bekösse.
        'smart_fan_controller',
        'smart_fan_controller.app',
        'smart_fan_controller.controller',
        'smart_fan_controller.config',
        'smart_fan_controller.core',
        'smart_fan_controller.handlers',
        'smart_fan_controller.processors',
        'smart_fan_controller.ui',
        'smart_fan_controller.zwift_api',
        'PySide6',
        'PySide6.QtWidgets',
        'PySide6.QtCore',
        'PySide6.QtGui',
        'PySide6.QtMultimedia',
        'bleak',
        *_bleak_winrt,
        'openant',
        'openant.easy.node',
        'openant.devices',
        'openant.devices.power_meter',
        'openant.devices.heart_rate',
        'requests',
        # (A standard library modulokat a PyInstaller a statikus importokból
        # magától követi – a korábbi asyncio/json/… felsorolás felesleges volt.)
        'ctypes',
        'winreg',
        'pywinauto',
        'pywinauto.application',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
main_pyz = PYZ(main_a.pure)
main_exe = EXE(
    main_pyz,
    main_a.scripts,
    [],
    exclude_binaries=True,
    name='SmartFanController',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    icon=None,
)

# --- Zwift API polling exe ---
zwift_a = Analysis(
    ['zwift_api_polling.py'],
    pathex=[],
    binaries=[],
    datas=[
        # A config package data: a default sablon (a zwift_api szekcióval) – a
        # loader.py a __file__-hez képest keresi, ezért a package-beli helyre kell.
        ('smart_fan_controller/config/settings.default.json', 'smart_fan_controller/config'),
    ],
    hiddenimports=[
        'requests',
        'urllib3',
        'charset_normalizer',
        'certifi',
        'idna',
        # A tényleges implementáció a smart_fan_controller.zwift_api csomagban van
        # (a zwift_api_polling.py csak vékony belépő), plus a config a settings.json-hoz.
        'smart_fan_controller',
        'smart_fan_controller.zwift_api',
        'smart_fan_controller.zwift_api.__main__',
        'smart_fan_controller.zwift_api.api',
        'smart_fan_controller.zwift_api.decoder',
        'smart_fan_controller.zwift_api.runtime',
        'smart_fan_controller.zwift_api.logsetup',
        'smart_fan_controller.config',
        'smart_fan_controller.config.schemas',
        'smart_fan_controller.config.loader',
        # Gyökérszintű leaf modulok: a runtime.py innen veszi a ZwiftApp.exe
        # figyeléshez a folyamat-ellenőrzést (Toolhelp32, tasklist
        # tartalékkal), a logsetup.py a korlátozott korai log-puffert, a
        # __main__.py pedig a kilépési kódokat.
        # Egyik sem a core csomagban van, így az alfolyamat nem húzza be a
        # teljes domain-réteget (zónák, átlagolás, cooldown, …).
        'smart_fan_controller.procwatch',
        'smart_fan_controller.credstore',
        'smart_fan_controller.earlylog',
        'smart_fan_controller.exitcodes',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
zwift_pyz = PYZ(zwift_a.pure)
zwift_exe = EXE(
    zwift_pyz,
    zwift_a.scripts,
    [],
    exclude_binaries=True,
    name='zwift_api_polling',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    icon=None,
)

# --- Bundle all into one dist folder ---
coll = COLLECT(
    main_exe,
    main_a.binaries,
    main_a.zipfiles,
    main_a.datas,
    zwift_exe,
    zwift_a.binaries,
    zwift_a.zipfiles,
    zwift_a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='SmartFanController',
)
