#!/bin/bash
# ---------------------------------------------------------------------------
# FanController_OTA_debug fordítása Seeed XIAO ESP32-C3 vagy ESP32-C6 boardra.
# Előfeltétel: arduino-cli + esp32 core 4.0.0 + OneButton 2.6.1, lásd a
# README „Fordítás (build)" fejezetét.
#
# Cél kiválasztása a TARGET környezeti változóval (alapértelmezett: c3):
#   TARGET=c3 ./build.sh        # XIAO ESP32-C3 (alapértelmezett)
#   TARGET=c6 ./build.sh        # XIAO ESP32-C6
#
# Használat:
#   ./build.sh                  # fordítás (c3)
#   TARGET=c6 ./build.sh        # fordítás c6-ra
#   ./build.sh --clean          # tiszta build
#   ./build.sh -v               # részletes kimenet
# A pinkiosztást a firmware a cél-chip (CONFIG_IDF_TARGET_ESP32C6) szerint
# automatikusan választja — a TARGET csak a fordítási boardot (FQBN) állítja.
# ---------------------------------------------------------------------------
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"

SKETCH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# app0 partíció mérete a partitions_custom.csv-ből (0x150000) → méretkorlát-ellenőrzés
MAX_APP_SIZE="1376256"

TARGET="${TARGET:-c3}"
case "$TARGET" in
  c3) FQBN="esp32:esp32:XIAO_ESP32C3" ;;
  c6) FQBN="esp32:esp32:XIAO_ESP32C6" ;;
  *) echo "Ismeretlen TARGET='$TARGET' (használható: c3 | c6)"; exit 1 ;;
esac
echo "Build target: $TARGET ($FQBN)"

# Arduino CLI requires the main file and sketch directory to share a name.
# The core's prebuild hook loads partitions.csv directly from the sketch.
BUILD="$SKETCH_DIR/build/$TARGET"
SKETCH="$BUILD/FanController_OTA_debug"
mkdir -p "$SKETCH"
cp "$SKETCH_DIR/FanController_OTA_debug.ino" "$SKETCH_DIR/FanSafety.h" "$SKETCH_DIR/FanProtocol.h" "$SKETCH/"
cp "$SKETCH_DIR/partitions_custom.csv" "$SKETCH/partitions.csv"

arduino-cli compile \
  --fqbn "$FQBN" \
  --build-property "upload.maximum_size=${MAX_APP_SIZE}" \
  --build-path "$BUILD/obj" --output-dir "$BUILD/bin" \
  "$@" "$SKETCH"

cmp "$SKETCH_DIR/partitions_custom.csv" "$BUILD/obj/partitions.csv"
size=$(wc -c < "$BUILD/bin/FanController_OTA_debug.ino.bin")
(( size > 0 && size <= MAX_APP_SIZE )) || { echo "Invalid image size: $size" >&2; exit 1; }
