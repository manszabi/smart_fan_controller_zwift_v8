"""Compare native executables to the Python v8.2 zone functions (run in project root)."""
import itertools
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from smart_fan_controller.core.zones import (
    ZoneMode, calculate_power_zones, calculate_hr_zones, zone_for_power,
    zone_for_hr, apply_zone_mode,
)

P = calculate_power_zones(200, 0, 1000, 60, 89)
H = calculate_hr_zones(185, 60, 70, 80)
inputs = list(itertools.product([0,1,120,121,178,179,1000], [30,59,60,129,130,148,149,220]))

def verify(binary,mode):
    with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        settings = Path(tmp, "input.json")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", 0))
            target = probe.getsockname()
        settings.write_text(json.dumps({
            "global_settings":{"cooldown_seconds":0,"logging":False},
            "heart_rate_zones":{"zone_mode":mode.value},
            "datasource":{"zwift_udp_port":target[1], "zwiftUDP_minimum_samples":1,
                          "zwiftUDP_buffer_seconds":1, "zwiftUDP_buffer_rate_hz":1}
        }))
        with subprocess.Popen([binary,"--dry-run","--udp-only","--headless","--settings",str(settings)],
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT) as proc:
            try:
                time.sleep(0.6)
                for w,h in inputs:
                    sender.sendto(json.dumps({"power":w,"heartrate":h}).encode(),target)
                    time.sleep(0.012)
                time.sleep(0.1)
                out = proc.communicate(b"q\n",timeout=5)[0]
            finally:
                if proc.poll() is None:
                    proc.kill()
        actual = [tuple(map(int,m)) for m in re.findall(rb"(\d+) W \| (\d+) bpm \| LEVEL:(\d)",out)]
        reference = [(w,h,apply_zone_mode(zone_for_power(w,P),zone_for_hr(h,H),mode)) for w,h in inputs]
        assert actual==reference, (actual,reference)
        print(binary,mode,len(actual),"OK")

if __name__=="__main__":
    for executable in sys.argv[1:]:
        for mode in ZoneMode:
            verify(executable,mode)
