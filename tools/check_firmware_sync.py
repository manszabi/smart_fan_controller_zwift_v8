"""Compare the bundled sources, Windows tools and tests to the pinned checkout."""
import argparse
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parents[1] / "esp32_firmware"
LOCAL = {"BEVEZETO.md", "UPSTREAM_COMMIT"}
UPSTREAM = {".gitignore", ".gitattributes", "todo", "ATNEZES.md"}


def files(path: Path) -> set[str]:
    listing = subprocess.check_output(
        ["git", "-C", path, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "."]
    )
    return set(listing.decode().split("\0")) - {""}


def content(path: Path) -> bytes:
    data = path.read_bytes()
    # The standalone repo stores CRLF, the application enforces it at checkout.
    return data.replace(b"\r\n", b"\n") if path.suffix == ".bat" else data


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upstream", type=Path)
    upstream = parser.parse_args().upstream.resolve()
    pin = (HERE / "UPSTREAM_COMMIT").read_text().strip()
    head = subprocess.check_output(["git", "-C", upstream, "rev-parse", "HEAD"], text=True).strip()
    if head != pin:
        raise SystemExit(f"Wrong firmware revision {head}, expected {pin}")
    local = files(HERE) - LOCAL
    remote = {f for f in files(upstream) - UPSTREAM
              if not f.startswith((".github/", ".claude/", "build/"))}
    differences = local ^ remote
    for name in local & remote:
        if content(HERE / name) != content(upstream / name):
            differences.add(name)
    if differences:
        raise SystemExit("Firmware mismatch\n" + "\n".join(sorted(differences)))
    print(f"Matched {len(local)} files at {pin}")


if __name__ == "__main__":
    main()
