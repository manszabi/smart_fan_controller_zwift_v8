"""Compatibility command for discovery only, even when OTA debug is enabled."""
import sys

try:
    if __package__:
        from .ota import main, scan_devices
    else:
        from ota import main, scan_devices
except ModuleNotFoundError as exc:
    if __name__ != "__main__" or exc.name != "bleak":
        raise
    sys.exit("Hiányzik a bleak. Windows alatt futtasd a sender/setup_ota.bat fájlt.")


async def run():
    await scan_devices()


if __name__ == "__main__":
    sys.exit(main(["--scan", *sys.argv[1:]]))
