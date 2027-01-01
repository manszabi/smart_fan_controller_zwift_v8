#!/usr/bin/env python3
"""Simple serial port monitor for debugging."""

import codecs
import sys
import threading
import time
from datetime import datetime

try:
    import serial
    import serial.tools.list_ports
except ModuleNotFoundError:
    sys.exit("Hiányzik a pyserial. Telepítés: python -m pip install pyserial")


class SerialMonitor:
    def __init__(self, port=None, baudrate=115200, timeout=1, auto_reconnect=True):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.ser = None
        self.running = False
        self.rx_thread = None
        self.auto_reconnect = auto_reconnect
        self.reconnect_delay = 1.0

    def find_arduino_port(self):
        """Automatically find Arduino port."""
        ports = serial.tools.list_ports.comports()
        for port in ports:
            if 'Arduino' in port.description or 'CH340' in port.description or 'USB' in port.description:
                if 'ttyACM' in port.device or 'ttyUSB' in port.device or 'COM' in port.device:
                    return port.device
        return None

    def list_ports(self):
        """List available serial ports."""
        ports = serial.tools.list_ports.comports()
        if not ports:
            print("Nincs elérhető soros port!")
            return []

        print("\nElérhető soros portok:")
        for i, port in enumerate(ports):
            print(f"  {i}: {port.device} - {port.description}")
        return ports

    def _open_port(self, quiet=False):
        """Open (or reopen) the serial port only — does not touch the rx thread."""
        try:
            self.ser = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                timeout=self.timeout,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                bytesize=serial.EIGHTBITS
            )
            print(f"\n✓ Csatlakozva: {self.port} @ {self.baudrate} baud")
            return True
        except serial.SerialException as e:
            if not quiet:
                print(f"✗ Hiba a csatlakozásnál: {e}")
            return False

    def connect(self):
        """Connect to serial port and start the (single) receive thread."""
        if not self._open_port():
            return False
        self.running = True
        # Start receive thread
        self.rx_thread = threading.Thread(target=self.read_loop, daemon=True)
        self.rx_thread.start()
        return True

    def read_loop(self):
        """Read from serial port continuously with auto-reconnect.

        Runs in a single background thread (started once by connect()); on
        reconnect it must only reopen the port via _open_port(), never spawn
        another thread, or every reconnect would leave an extra thread
        reading the same port concurrently.
        """
        # Incremental: a multi-byte character may be split between two reads
        decoder = codecs.getincrementaldecoder("utf-8")(errors="backslashreplace")
        pending = ""  # a line may also arrive in pieces
        while self.running:
            try:
                data = self.ser.read(self.ser.in_waiting or 1)
            except (OSError, TypeError, ValueError) as e:  # unplugged, or closed by close()
                if not self.running:
                    break
                print(f"\n⚠ Kapcsolat megszakadt: {e}")
                if not self.auto_reconnect:
                    break
                print("Újracsatlakozás, amint a port elérhető...")
                # The old handle must be released first, Windows refuses to open the port otherwise.
                self.ser.close()
                while self.running and not self._open_port(quiet=True):
                    time.sleep(self.reconnect_delay)
                continue
            # Non-UTF-8 bytes are shown as \xNN
            *lines, pending = (pending + decoder.decode(data)).split("\n")
            if not data and pending:  # silence: show the unfinished line too
                lines, pending = [pending], ""
            for line in lines:
                timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                print(f"[{timestamp}] RX: {line.rstrip()}")

    def send(self, data):
        """Send data to serial port."""
        if not self.ser or not self.running:
            print("Nincs aktív kapcsolat!")
            return False

        try:
            if isinstance(data, str):
                data = data.encode('utf-8')
            self.ser.write(data)
            timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]

            try:
                text = data.decode('utf-8')
                print(f"[{timestamp}] TX: {text.rstrip()}")
            except UnicodeDecodeError:
                hex_str = ' '.join(f'{b:02x}' for b in data)
                print(f"[{timestamp}] TX: {hex_str}")
            return True
        except Exception as e:
            print(f"Küldési hiba: {e}")
            return False

    def close(self):
        """Close serial connection."""
        self.running = False
        if self.ser:
            self.ser.close()
            print("\nLezárva.")

    def interactive_mode(self):
        """Interactive command prompt."""
        print("\nParancsok:")
        print("  send <szöveg>  - Szöveg küldése")
        print("  hex <hex>      - Hex adat küldése (pl: FF 00 AA)")
        print("  baudrate <szám> - Baud rate módosítása")
        print("  quit           - Kilépés")
        print()

        try:
            while self.running:
                try:
                    cmd = input("> ").strip()

                    if cmd.lower() == "quit" or cmd.lower() == "exit":
                        break
                    elif cmd.lower().startswith("send "):
                        text = cmd[5:]
                        self.send(text + "\n")
                    elif cmd.lower().startswith("hex "):
                        hex_str = cmd[4:]
                        try:
                            data = bytes.fromhex(hex_str.replace(" ", ""))
                            self.send(data)
                        except ValueError:
                            print("Érvénytelen hex formátum!")
                    elif cmd.lower().startswith("baudrate "):
                        try:
                            new_baud = int(cmd[9:])
                            self.baudrate = new_baud
                            if self.ser:
                                self.ser.baudrate = new_baud
                                print(f"Baud rate: {new_baud}")
                        except ValueError:
                            print("Érvénytelen szám!")
                    elif cmd:
                        self.send(cmd + "\n")
                except KeyboardInterrupt:
                    break
        except EOFError:
            pass


def main():
    """Main function."""
    sys.stdout.reconfigure(errors="replace")  # ✓/⚠ redirected to a file on Windows
    print("=== Soros Port Monitor (Auto-reconnect) ===")

    monitor = SerialMonitor(auto_reconnect=True)
    monitor.port = monitor.find_arduino_port()
    if monitor.port:
        print(f"\n✓ Arduino detektálva: {monitor.port}")
        if input("Ezt a portot szeretnéd használni? (I/n): ").strip().lower() == "n":
            monitor.port = None
    else:
        print("\nArduino nem található.")

    if not monitor.port:
        ports = monitor.list_ports()
        if not ports:
            return
        while not monitor.port:
            choice = input("\nA port sorszáma (Enter: 0): ").strip() or "0"
            if choice.isdecimal() and int(choice) < len(ports):
                monitor.port = ports[int(choice)].device
            else:
                print("Érvénytelen választás!")

    baudrate_str = input("Baud rate (alapértelmezett: 115200): ").strip()
    if baudrate_str:
        try:
            monitor.baudrate = int(baudrate_str)
        except ValueError:
            print("Alapértelmezett érték használva: 115200")

    if monitor.connect():
        try:
            monitor.interactive_mode()
        finally:
            monitor.close()


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        print("\nMegszakítva.")
