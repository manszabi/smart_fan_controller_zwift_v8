"""The whole sketch on the PC: firmware_sim.cpp built for both boards, every scenario."""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
SCENARIOS = re.findall(r"\bS\((\w{2,})\)", (TESTS / "firmware_sim.cpp").read_text(encoding="utf-8"))

# The simulated reset restores the program's memory with the help of GNU ld symbols.
pytestmark = pytest.mark.skipif(
    not shutil.which("g++") or not sys.platform.startswith("linux"), reason="Linux és g++ szükséges"
)


@pytest.fixture(scope="module", params=["C3", "C6"])
def simulator(request, tmp_path_factory):
    folder = tmp_path_factory.mktemp(request.param)
    sketch = (ROOT / "FanController_OTA_debug.ino").read_text(encoding="utf-8")
    for header in re.findall(r'^#include [<"]([\w./]+)[>"]', sketch, re.M):
        if header != "atomic" and not (ROOT / header).exists():  # Arduino or ESP-IDF
            stub = folder / header
            stub.parent.mkdir(parents=True, exist_ok=True)
            stub.write_text('#include "sim_stubs.h"\n')
    binary = folder / "firmware_sim"
    subprocess.run(
        [
            "g++",
            "-std=c++17",
            "-O1",
            "-Wall",
            "-Wno-format",  # long has 32 bits in the simulation
            f"-DCONFIG_IDF_TARGET_ESP32{request.param}",
            f"-I{folder}",
            f"-I{TESTS}",
            str(TESTS / "firmware_sim.cpp"),
            "-o",
            str(binary),
        ],
        check=True,
    )
    return binary


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_scenario(simulator, scenario):
    result = subprocess.run(
        [simulator, scenario], capture_output=True, text=True, timeout=120, check=False
    )
    assert result.returncode == 0 and "passed" in result.stdout, result.stdout
