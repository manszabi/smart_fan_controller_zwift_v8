"""Run both local binaries against the same UDP samples without BLE or network login."""
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time

def run(binary):
    with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        settings = Path(tmp, "input.json")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", 0))
            target = probe.getsockname()
        settings.write_text(json.dumps({
            "global_settings": {"cooldown_seconds": 0, "logging": False},
            "datasource": {"zwift_udp_port": target[1], "zwiftUDP_minimum_samples": 1,
                           "zwiftUDP_buffer_seconds": 1, "zwiftUDP_buffer_rate_hz": 1},
        }))
        with subprocess.Popen([binary,"--dry-run","--udp-only","--headless","--settings",str(settings)],
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT) as proc:
            try:
                time.sleep(0.7)
                for data in [b"bad json", b'{"power":true}', b'{"power":120,"heartrate":80}',
                             b'{"power":121}', b'{"heartrate":149}', b'{"power":3001,"heartrate":900}',
                             b"1",b'{"power":0,"heartrate":50}',b"auto",b'{"power":179}',b"q"]:
                    if data in (b"1",b"auto",b"q"):
                        proc.stdin.write(data+b"\n")
                        proc.stdin.flush()
                    else:
                        sender.sendto(data,target)
                    time.sleep(0.14)
                out = proc.communicate(timeout=5)[0].decode("utf-8",errors="replace")
            finally:
                if proc.poll() is None:
                    proc.kill()
        print(out)
        assert proc.returncode == 0
        levels = [int(x) for x in re.findall(r"LEVEL:(\d)",out)]
        assert levels == [0,1,2,3,1,1,0,3], levels
        return levels

if __name__=="__main__":
    assert len(sys.argv)==3
    assert run(sys.argv[1])==run(sys.argv[2])
    print("UDP, manual override and auto resume agree.")
