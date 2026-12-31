"""Type-safe settings models – enums and dataclasses.

This module contains the validated dataclasses mapping the sections of
``settings.json`` (``PowerZonesConfig``, ``GlobalSettingsConfig``, etc.)
and their enums (``DataSource``, ``ZoneMode``).

The load/save logic lives in the sibling ``loader`` module.
"""
from __future__ import annotations

import dataclasses
import enum
import logging
import math
from typing import Any

# User-facing messages go through the logger named "user"; logging is
# configured by the main application (_setup_logging). We only reference
# the existing logger here – same name, same instance.
user_logger = logging.getLogger("user")


def effective_minimum(requested: int, capacity: int) -> int:
    """Keep the requested warm-up sample count up to the full buffer size."""
    return max(1, min(requested, capacity))


# ============================================================
# ENUMS
# ============================================================

# --- Enums replacing the magic strings ---
# StrEnum (3.11+): compatible (==) with string values coming from JSON,
# and str()/f-strings yield the value ("ble"), not the member name.
class DataSource(enum.StrEnum):
    ANTPLUS = "antplus"
    BLE = "ble"
    ZWIFTUDP = "zwiftudp"


class ZoneMode(enum.StrEnum):
    POWER_ONLY = "power_only"
    HR_ONLY = "hr_only"
    HIGHER_WINS = "higher_wins"


VALID_DATA_SOURCES: tuple[DataSource, ...] = tuple(DataSource)
VALID_ZONE_MODES: tuple[ZoneMode, ...] = tuple(ZoneMode)

# The Zwift HTTPS API serves no faster than one poll every 3 seconds, so a
# smaller value only buys rate-limit (429) answers – that is the floor for
# zwift_api.poll_interval.
MIN_ZWIFT_POLL_INTERVAL: float = 3.0
MAX_ZWIFT_POLL_INTERVAL: float = 60.0


# ============================================================
# TYPE-SAFE SETTINGS MODELS
# ============================================================


@dataclasses.dataclass(slots=True)
class PowerZonesConfig:
    """Power zone settings – type-safe, validated.

    Validation in __post_init__:
      - min_watt < max_watt (swapped when necessary)
      - z1_max_percent < z2_max_percent (reordered when necessary)
    """

    ftp: int = 200
    min_watt: int = 0
    max_watt: int = 1000
    z1_max_percent: int = 60
    z2_max_percent: int = 89
    zero_power_immediate: bool = False

    def __post_init__(self) -> None:
        # --- ftp range check: 0–1000 ---
        if self.ftp < 0 or self.ftp > 1000:
            user_logger.warning(
                f"⚠ Érvénytelen 'ftp' érték: {self.ftp} (0–1000 közötti kell). "
                f"Javítva: default {PowerZonesConfig.__dataclass_fields__['ftp'].default}-ra."
            )
            self.ftp = PowerZonesConfig.__dataclass_fields__['ftp'].default

        # --- min_watt range check: 0–1000 ---
        if self.min_watt < 0 or self.min_watt > 1000:
            user_logger.warning(
                f"⚠ Érvénytelen 'min_watt' érték: {self.min_watt} (0–1000 közötti kell). "
                f"Javítva: 0-ra."
            )
            self.min_watt = 0

        # --- max_watt range check: 0–3000 (a sprint may well top 1000 W) ---
        if self.max_watt < 0 or self.max_watt > 3000:
            user_logger.warning(
                f"⚠ Érvénytelen 'max_watt' érték: {self.max_watt} (0–3000 közötti kell). "
                f"Javítva: 1000-re."
            )
            self.max_watt = 1000

        # --- min_watt < max_watt logical check ---
        if self.min_watt >= self.max_watt:
            default_min = PowerZonesConfig.__dataclass_fields__['min_watt'].default
            default_max = PowerZonesConfig.__dataclass_fields__['max_watt'].default
            user_logger.warning(
                f"⚠ Érvénytelen watt tartomány: min_watt ({self.min_watt}) >= max_watt ({self.max_watt}). "
                f"Alapértelmezésre állítva: min_watt={default_min}, max_watt={default_max}."
            )
            self.min_watt = default_min
            self.max_watt = default_max

        # --- z1_max_percent / z2_max_percent range check: 1–100 ---
        if self.z1_max_percent < 1 or self.z1_max_percent > 100:
            default_z1 = PowerZonesConfig.__dataclass_fields__['z1_max_percent'].default
            user_logger.warning(
                f"⚠ Érvénytelen 'z1_max_percent' érték: {self.z1_max_percent} (1–100 közötti kell). "
                f"Javítva: default {default_z1}-re."
            )
            self.z1_max_percent = default_z1

        if self.z2_max_percent < 1 or self.z2_max_percent > 100:
            default_z2 = PowerZonesConfig.__dataclass_fields__['z2_max_percent'].default
            user_logger.warning(
                f"⚠ Érvénytelen 'z2_max_percent' érték: {self.z2_max_percent} (1–100 közötti kell). "
                f"Javítva: default {default_z2}-re."
            )
            self.z2_max_percent = default_z2

        # --- z1_max_percent < z2_max_percent logical check ---
        if self.z1_max_percent >= self.z2_max_percent:
            default_z1 = PowerZonesConfig.__dataclass_fields__['z1_max_percent'].default
            default_z2 = PowerZonesConfig.__dataclass_fields__['z2_max_percent'].default
            user_logger.warning(
                f"⚠ Érvénytelen zóna százalékok: z1_max_percent ({self.z1_max_percent}) >= z2_max_percent ({self.z2_max_percent}). "
                f"Alapértelmezésre állítva: z1_max_percent={default_z1}, z2_max_percent={default_z2}."
            )
            self.z1_max_percent = default_z1
            self.z2_max_percent = default_z2

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "PowerZonesConfig":
        """Create a validated PowerZonesConfig instance from a (JSON) dict.

        Invalid values are ignored (the defaults remain).

        Args:
            raw: The dict loaded from JSON.
        """
        kwargs: dict[str, Any] = dataclasses.asdict(cls())
        _from_dict_int(raw, kwargs, "ftp", 0, 1000)
        _from_dict_int(raw, kwargs, "min_watt", 0, 1000)
        _from_dict_int(raw, kwargs, "max_watt", 0, 3000)
        _from_dict_int(raw, kwargs, "z1_max_percent", 1, 100)
        _from_dict_int(raw, kwargs, "z2_max_percent", 1, 100)
        _from_dict_bool(raw, kwargs, "zero_power_immediate")
        return cls(**kwargs)

    def to_dict(self) -> dict[str, Any]:
        """Return the dict form (for JSON serialization)."""
        return dataclasses.asdict(self)


@dataclasses.dataclass(slots=True)
class GlobalSettingsConfig:
    """Global settings – type-safe, validated.

    Validation in __post_init__:
      - minimum_samples <= buffer_seconds * buffer_rate_hz (cross-validation)
    """

    cooldown_seconds: int = 120
    buffer_seconds: int = 3
    minimum_samples: int = 6
    buffer_rate_hz: int = 4
    dropout_timeout: int = 5
    logging: bool = True
    log_directory: str | None = None

    def __post_init__(self) -> None:
        # minimum_samples <= buffer_seconds * buffer_rate_hz cross-validation
        if self.buffer_seconds > 0 and self.buffer_rate_hz > 0:
            max_samples = self.buffer_seconds * self.buffer_rate_hz
            applied = effective_minimum(self.minimum_samples, max_samples)
            if self.minimum_samples != applied:
                user_logger.warning(
                    f"⚠ Érvénytelen minimum_samples ({self.minimum_samples}) – "
                    f"az érvényes tartomány 1 és a buffer_seconds * buffer_rate_hz között van "
                    f"({self.buffer_seconds} * {self.buffer_rate_hz} = {max_samples}). "
                    f"minimum_samples {applied}-re állítva."
                )
                self.minimum_samples = applied

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "GlobalSettingsConfig":
        d = cls()
        kwargs: dict[str, Any] = dataclasses.asdict(d)

        # cooldown_seconds: 0–600 (0 = immediate switching, no cooldown)
        _from_dict_int(raw, kwargs, "cooldown_seconds", 0, 600)
        # Domain-based ranges (per fitness sensor characteristics)
        _from_dict_int(raw, kwargs, "buffer_seconds", 1, 60)
        _from_dict_int(raw, kwargs, "minimum_samples", 1, 600)
        _from_dict_int(raw, kwargs, "buffer_rate_hz", 1, 60)
        # dropout_timeout: 1–300 (consistent with the source-specific *_dropout_timeout)
        _from_dict_int(raw, kwargs, "dropout_timeout", 1, 300)

        # logging: bool – global logging on/off
        _from_dict_bool(raw, kwargs, "logging")

        # log_directory: null or non-empty string.
        # null, the string "null", or a missing key → None (program dir), silently.
        if "log_directory" in raw:
            ld = raw["log_directory"]
            if ld is None:
                kwargs["log_directory"] = None
            elif isinstance(ld, str):
                stripped = ld.strip()
                if stripped.lower() == "null":
                    # the string "null" → None (program dir), silently
                    kwargs["log_directory"] = None
                elif not stripped:
                    user_logger.warning(
                        "⚠ Üres 'log_directory' érték – alapértelmezett "
                        "(program könyvtár) használata."
                    )
                else:
                    kwargs["log_directory"] = stripped
            else:
                user_logger.warning(
                    f"⚠ Érvénytelen 'log_directory' érték: {ld!r} "
                    f"(string vagy null kell) – alapértelmezett "
                    f"(program könyvtár) használata."
                )

        return cls(**kwargs)


@dataclasses.dataclass(slots=True)
class HeartRateZonesConfig:
    """Heart-rate zone settings – type-safe, validated.

    Validation in __post_init__:
      - z1_max_percent < z2_max_percent (invalid order → defaults restored)
      - resting_hr < max_hr
      - valid_min_hr < valid_max_hr
    """

    enabled: bool = True
    max_hr: int = 185
    resting_hr: int = 60
    zone_mode: ZoneMode = ZoneMode.HIGHER_WINS
    z1_max_percent: int = 70
    z2_max_percent: int = 80
    valid_min_hr: int = 30
    valid_max_hr: int = 220
    zero_hr_immediate: bool = False

    def __post_init__(self) -> None:
        # z1_max_percent < z2_max_percent logical check
        # (consistent with PowerZonesConfig: invalid order → defaults restored)
        if self.z1_max_percent >= self.z2_max_percent:
            default_z1 = HeartRateZonesConfig.__dataclass_fields__["z1_max_percent"].default
            default_z2 = HeartRateZonesConfig.__dataclass_fields__["z2_max_percent"].default
            user_logger.warning(
                f"⚠ Érvénytelen HR zóna százalékok: z1_max_percent ({self.z1_max_percent}) >= z2_max_percent ({self.z2_max_percent}). "
                f"Alapértelmezésre állítva: z1_max_percent={default_z1}, z2_max_percent={default_z2}."
            )
            self.z1_max_percent = default_z1
            self.z2_max_percent = default_z2

        # resting_hr < max_hr
        if self.resting_hr >= self.max_hr:
            new_rest = max(30, self.max_hr - 1)
            user_logger.warning(
                f"⚠ Érvénytelen HR értékek (resting_hr={self.resting_hr}, max_hr={self.max_hr}). "
                f"resting_hr {new_rest}-re állítva."
            )
            self.resting_hr = new_rest

        # valid_min_hr < valid_max_hr
        if self.valid_min_hr >= self.valid_max_hr:
            user_logger.warning(
                f"⚠ valid_min_hr ({self.valid_min_hr}) >= valid_max_hr ({self.valid_max_hr}), "
                f"alapértelmezés visszaállítva."
            )
            defaults = HeartRateZonesConfig.__dataclass_fields__
            self.valid_min_hr = defaults["valid_min_hr"].default
            self.valid_max_hr = defaults["valid_max_hr"].default

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "HeartRateZonesConfig":
        d = cls()
        kwargs: dict[str, Any] = dataclasses.asdict(d)

        # Int fields with ranges
        _from_dict_int(raw, kwargs, "max_hr", 100, 220)
        _from_dict_int(raw, kwargs, "resting_hr", 30, 100)
        _from_dict_int(raw, kwargs, "z1_max_percent", 1, 100)
        _from_dict_int(raw, kwargs, "z2_max_percent", 1, 100)
        _from_dict_int(raw, kwargs, "valid_min_hr", 30, 100)
        _from_dict_int(raw, kwargs, "valid_max_hr", 150, 300)

        # Bool fields
        for key in ("enabled", "zero_hr_immediate"):
            _from_dict_bool(raw, kwargs, key)

        # Enum field
        if "zone_mode" in raw:
            v = raw["zone_mode"]
            if v in VALID_ZONE_MODES:
                kwargs["zone_mode"] = ZoneMode(v)
            else:
                valid = ", ".join(m.value for m in VALID_ZONE_MODES)
                user_logger.warning(
                    f"⚠ Érvénytelen 'zone_mode' érték: {v!r} ({valid} valamelyike kell, default: {kwargs['zone_mode']})"
                )

        return cls(**kwargs)


@dataclasses.dataclass(slots=True)
class BleConfig:
    """BLE output (fan) settings – type-safe.

    Note: this maps the ``"ble_fan"`` section of settings.json (the BLE fan
    output). The class kept the name ``BleConfig`` for historical reasons.
    The loader also accepts the legacy ``"ble"`` key for compatibility.
    """

    device_name: str | None = None
    scan_timeout: int = 10
    connection_timeout: int = 15
    reconnect_interval: int = 5
    max_retries: int = 10
    command_timeout: int = 3
    service_uuid: str = "0000ffe0-0000-1000-8000-00805f9b34fb"
    characteristic_uuid: str = "0000ffe1-0000-1000-8000-00805f9b34fb"
    pin_code: str | None = "123456"

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "BleConfig":
        d = cls()
        kwargs: dict[str, Any] = dataclasses.asdict(d)

        # device_name: null / "" / "null" / "none" → auto-discovery (silent);
        # non-empty string → the name to use; any other type → warning.
        _from_dict_nullable_str(raw, kwargs, "device_name")

        # Int fields with ranges
        _from_dict_int(raw, kwargs, "scan_timeout", 1, 60)
        _from_dict_int(raw, kwargs, "connection_timeout", 1, 60)
        _from_dict_int(raw, kwargs, "reconnect_interval", 1, 60)
        _from_dict_int(raw, kwargs, "max_retries", 1, 100)
        _from_dict_int(raw, kwargs, "command_timeout", 1, 30)

        # UUIDs: non-empty string required, otherwise warn + keep the default.
        for uuid_key in ("service_uuid", "characteristic_uuid"):
            if uuid_key in raw:
                v = raw[uuid_key]
                if isinstance(v, str) and v.strip():
                    kwargs[uuid_key] = v.strip()
                else:
                    user_logger.warning(f"⚠ Érvénytelen '{uuid_key}' érték: {v!r} (nem-üres string kell)")

        # pin_code
        if "pin_code" in raw:
            pc = raw["pin_code"]
            if pc is None:
                kwargs["pin_code"] = None
            elif isinstance(pc, int) and not isinstance(pc, bool) and 0 <= pc <= 999999:
                kwargs["pin_code"] = str(pc)
                if len(str(pc)) < 6:
                    user_logger.warning(
                        "Rövid számmal megadott PIN. A vezető nullákhoz adj meg szöveget."
                    )
            elif isinstance(pc, str) and pc.isdigit() and 0 < len(pc) <= 20:
                kwargs["pin_code"] = pc
            else:
                user_logger.warning("Érvénytelen pin_code. 1–20 számjegy szükséges.")

        return cls(**kwargs)


@dataclasses.dataclass(slots=True)
class DatasourceConfig:
    """Data source settings – type-safe."""

    power_source: DataSource | None = DataSource.ZWIFTUDP
    hr_source: DataSource | None = DataSource.ZWIFTUDP
    BLE_buffer_seconds: int = 3
    BLE_minimum_samples: int = 6
    BLE_buffer_rate_hz: int = 4
    BLE_dropout_timeout: int = 5
    ANT_buffer_seconds: int = 3
    ANT_minimum_samples: int = 6
    ANT_buffer_rate_hz: int = 4
    ANT_dropout_timeout: int = 5
    zwiftUDP_buffer_seconds: int = 10
    zwiftUDP_minimum_samples: int = 2
    zwiftUDP_buffer_rate_hz: int = 3
    zwiftUDP_dropout_timeout: int = 15
    ant_power_device_id: int = 0
    ant_hr_device_id: int = 0
    ant_power_reconnect_interval: int = 5
    ant_power_max_retries: int = 10
    ant_hr_reconnect_interval: int = 5
    ant_hr_max_retries: int = 10
    ble_power_device_name: str | None = None
    ble_power_scan_timeout: int = 10
    ble_power_reconnect_interval: int = 5
    ble_power_max_retries: int = 10
    ble_hr_device_name: str | None = None
    ble_hr_scan_timeout: int = 10
    ble_hr_reconnect_interval: int = 5
    ble_hr_max_retries: int = 10
    zwift_udp_port: int = 7878
    zwift_udp_host: str = "127.0.0.1"
    zwift_auto_launch: bool = True
    zwift_launcher_path: str | None = None

    def __post_init__(self) -> None:
        # minimum_samples <= buffer_seconds * buffer_rate_hz cross-validation
        for prefix in ("BLE", "ANT", "zwiftUDP"):
            bs = getattr(self, f"{prefix}_buffer_seconds")
            ms = getattr(self, f"{prefix}_minimum_samples")
            brz = getattr(self, f"{prefix}_buffer_rate_hz")
            if bs > 0 and brz > 0:
                max_samples = bs * brz
                applied = effective_minimum(ms, max_samples)
                if ms != applied:
                    user_logger.warning(
                        f"⚠ [{prefix}] Érvénytelen minimum_samples ({ms}) – "
                        f"az érvényes tartomány 1 és a buffer_seconds * buffer_rate_hz között van "
                        f"({bs} * {brz} = {max_samples}). "
                        f"{prefix}_minimum_samples {applied}-re állítva."
                    )
                    setattr(self, f"{prefix}_minimum_samples", applied)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "DatasourceConfig":
        d = cls()
        kwargs: dict[str, Any] = dataclasses.asdict(d)

        # power_source / hr_source: a valid data source (antplus/ble/zwiftudp)
        # or null (disabled). Anything else → warn + keep the default.
        for key in ("power_source", "hr_source"):
            if key not in raw:
                continue
            v = raw[key]
            if v is None:
                kwargs[key] = None
            elif v in VALID_DATA_SOURCES:
                kwargs[key] = DataSource(v)
            else:
                valid = ", ".join(src.value for src in VALID_DATA_SOURCES)
                user_logger.warning(
                    f"⚠ Érvénytelen '{key}' érték: {v!r} ({valid} vagy null kell)"
                )

        # ANT+ device IDs
        for key in ("ant_power_device_id", "ant_hr_device_id"):
            _from_dict_int(raw, kwargs, key, 0, 65535)
        for key in ("ant_power_reconnect_interval", "ant_hr_reconnect_interval"):
            _from_dict_int(raw, kwargs, key, 1, 60)
        for key in ("ant_power_max_retries", "ant_hr_max_retries"):
            _from_dict_int(raw, kwargs, key, 1, 100)

        # BLE sensor device names: null/""/"null"/"none" → auto-discovery
        # (silent); non-empty string → trimmed name; wrong type → warning.
        for key in ("ble_power_device_name", "ble_hr_device_name"):
            _from_dict_nullable_str(raw, kwargs, key)
        for key in ("ble_power_scan_timeout", "ble_power_reconnect_interval",
                     "ble_hr_scan_timeout", "ble_hr_reconnect_interval"):
            _from_dict_int(raw, kwargs, key, 1, 60)
        for key in ("ble_power_max_retries", "ble_hr_max_retries"):
            _from_dict_int(raw, kwargs, key, 1, 100)

        # Zwift UDP host: non-empty string required (whitespace trimmed).
        if "zwift_udp_host" in raw:
            v = raw["zwift_udp_host"]
            if isinstance(v, str) and v.strip():
                kwargs["zwift_udp_host"] = v.strip()
            else:
                user_logger.warning(f"⚠ Érvénytelen 'zwift_udp_host' érték: {v!r} (nem-üres string kell)")
        _from_dict_int(raw, kwargs, "zwift_udp_port", 1024, 65535)

        if "zwift_auto_launch" in raw:
            v = raw["zwift_auto_launch"]
            if isinstance(v, bool):
                kwargs["zwift_auto_launch"] = v
            else:
                user_logger.warning(f"⚠ Érvénytelen 'zwift_auto_launch' érték: {v!r} (true/false kell)")

        # zwift_launcher_path: null/""/"null"/"none"/whitespace → None (auto
        # detection); non-empty string → trimmed path; wrong type → warning.
        _from_dict_nullable_str(raw, kwargs, "zwift_launcher_path")

        # Per-source buffer settings. The minimum_samples range matches the
        # global one (GlobalSettingsConfig: 1–600); the per-source fields
        # used to cap at 100 for no reason, so a valid larger value was
        # rejected here but accepted globally.
        for prefix in ("BLE", "ANT", "zwiftUDP"):
            _from_dict_int(raw, kwargs, f"{prefix}_buffer_seconds", 1, 60)
            _from_dict_int(raw, kwargs, f"{prefix}_minimum_samples", 1, 600)
            _from_dict_int(raw, kwargs, f"{prefix}_buffer_rate_hz", 1, 60)
            _from_dict_int(raw, kwargs, f"{prefix}_dropout_timeout", 1, 300)

        return cls(**kwargs)


@dataclasses.dataclass(slots=True)
class HudConfig:
    """HUD settings – type-safe."""

    save_hud_settings: bool = False
    sound_enabled: bool = True
    sound_volume: float = 0.5
    close_at_zwiftapp_exe: bool = True
    opacity: int = 92
    # Per-monitor window geometry: {"<screen_name>": {"x": .., "y": .., "w": .., "h": ..}}
    window_geometry: dict[str, dict[str, int]] = dataclasses.field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "HudConfig":
        kwargs: dict[str, Any] = {}
        _from_dict_bool(raw, kwargs, "save_hud_settings")
        _from_dict_bool(raw, kwargs, "sound_enabled")
        _from_dict_float(raw, kwargs, "sound_volume", 0.0, 1.0)
        # close_at_zwiftapp_exe: the new key takes precedence; the legacy
        # "close_at_zwiftapp.exe" key is accepted for backwards compatibility.
        if "close_at_zwiftapp_exe" in raw:
            _from_dict_bool(raw, kwargs, "close_at_zwiftapp_exe")
        elif "close_at_zwiftapp.exe" in raw:
            v = raw["close_at_zwiftapp.exe"]
            if isinstance(v, bool):
                kwargs["close_at_zwiftapp_exe"] = v
            else:
                user_logger.warning(f"⚠ Érvénytelen 'close_at_zwiftapp.exe' érték: {v!r} (true/false kell)")
        _from_dict_int(raw, kwargs, "opacity", 20, 100)
        if "window_geometry" in raw and not isinstance(raw["window_geometry"], dict):
            user_logger.warning("⚠ Érvénytelen 'window_geometry' érték (objektum kell)")
        elif "window_geometry" in raw:
            geo: dict[str, dict[str, int]] = {}
            for screen_name, rect in raw["window_geometry"].items():
                # bool excluded (bool is a subclass of int!) and only finite
                # numbers accepted – json.loads lets NaN through, on which
                # int() would take down the whole load with a ValueError.
                if isinstance(rect, dict) and all(
                    k in rect
                    and isinstance(rect[k], (int, float))
                    and not isinstance(rect[k], bool)
                    and math.isfinite(rect[k])
                    for k in ("x", "y", "w", "h")
                ):
                    geo[str(screen_name)] = {
                        "x": int(rect["x"]), "y": int(rect["y"]),
                        "w": int(rect["w"]), "h": int(rect["h"]),
                    }
                else:
                    user_logger.warning(
                        f"⚠ Érvénytelen 'window_geometry' bejegyzés "
                        f"({screen_name!r}) – kihagyva."
                    )
            kwargs["window_geometry"] = geo
        return cls(**kwargs)

    def to_dict(self) -> dict[str, Any]:
        """JSON-compatible dict.

        Writes the CURRENT key name (``close_at_zwiftapp_exe``) – the one
        from_dict() prefers. Emitting the legacy ``close_at_zwiftapp.exe``
        here silently renamed the user's key on every HUD save. Reading
        stays backwards compatible: from_dict() still accepts the legacy
        name, so a settings.json written by an older version keeps working.
        """
        return {
            "save_hud_settings": self.save_hud_settings,
            "sound_enabled": self.sound_enabled,
            "sound_volume": self.sound_volume,
            "close_at_zwiftapp_exe": self.close_at_zwiftapp_exe,
            "opacity": self.opacity,
            "window_geometry": self.window_geometry,
        }


def _from_dict_int(src: dict[str, Any], dst: dict[str, Any], key: str, lo: int, hi: int) -> None:
    """Helper: read an int field from the raw dict into dst, validated."""
    if key not in src:
        return
    v = src[key]
    if isinstance(v, bool):
        user_logger.warning(f"⚠ Érvénytelen '{key}' érték: {v!r} ({lo}–{hi} közötti egész kell)")
        return
    if isinstance(v, float) and not v.is_integer():
        user_logger.warning(f"⚠ Érvénytelen '{key}' érték: {v!r} (törtrész nem elfogadott, egész kell)")
        return
    if isinstance(v, (int, float)) and lo <= v <= hi:
        dst[key] = int(v)
    else:
        user_logger.warning(f"⚠ Érvénytelen '{key}' érték: {v!r} ({lo}–{hi} közötti egész kell)")


def _from_dict_bool(src: dict[str, Any], dst: dict[str, Any], key: str) -> None:
    """Helper: read a bool field, validated. Wrong type → warn, keep default."""
    if key not in src:
        return
    v = src[key]
    if isinstance(v, bool):
        dst[key] = v
    else:
        user_logger.warning(f"⚠ Érvénytelen '{key}' érték: {v!r} (true/false kell)")


def _from_dict_float(src: dict[str, Any], dst: dict[str, Any], key: str, lo: float, hi: float) -> None:
    """Helper: read a float field, range-validated (bool excluded)."""
    if key not in src:
        return
    v = src[key]
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not (lo <= v <= hi):
        user_logger.warning(f"⚠ Érvénytelen '{key}' érték: {v!r} ({lo}–{hi} közötti szám kell)")
        return
    dst[key] = float(v)


def _from_dict_nullable_str(src: dict[str, Any], dst: dict[str, Any], key: str) -> None:
    """Helper: normalize a nullable string field (device name, path, etc.).

    null / "" / "null" / "none" (case-insensitive) → None, silently (for
    these fields it means auto-discovery / automatic detection). Any other
    non-empty string → trimmed value. Wrong type → warn, keep the default
    (None).
    """
    if key not in src:
        return
    v = src[key]
    if v is None:
        dst[key] = None
    elif isinstance(v, str):
        s = v.strip()
        dst[key] = None if (not s or s.lower() in ("null", "none")) else s
    else:
        user_logger.warning(f"⚠ Érvénytelen '{key}' érték: {v!r} (string vagy null kell)")


@dataclasses.dataclass(slots=True)
class ZwiftApiConfig:
    """Zwift API polling settings – type-safe.

    Maps the ``"zwift_api"`` section of settings.json: configuration of the
    ``zwift_api_polling`` helper process – credentials, polling interval and
    the separate-window (own console) option.

    The broadcast target (host/port) is NOT here: it comes from
    ``datasource.zwift_udp_host`` / ``datasource.zwift_udp_port`` to avoid
    duplication. Logging is driven by ``global_settings.logging`` /
    ``log_directory``.

    ``password`` is only an input field on Windows: after the first
    successful login the helper process moves it to the Credential Manager
    (see ``credstore``) and clears it here. On other platforms it stays in
    settings.json in plaintext. The CLI ``--password`` and the
    ``ZWIFT_PASSWORD`` environment variable take precedence.
    """

    username: str = ""
    password: str = ""
    poll_interval: float = 3.0
    # Separate console window (Windows: CREATE_NEW_CONSOLE). When False the
    # subprocess runs in the main program window / in the background.
    separate_window: bool = True

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ZwiftApiConfig":
        kwargs: dict[str, Any] = {}
        for key in ("username", "password"):
            if key in raw:
                v = raw[key]
                if isinstance(v, str):
                    kwargs[key] = v
                else:
                    # Without the value: it would put the password into the log
                    user_logger.warning(
                        f"⚠ Érvénytelen '{key}' érték (idézőjelek közé írt "
                        f"szöveg kell, nem {type(v).__name__})"
                    )
        _from_dict_float(
            raw, kwargs, "poll_interval",
            MIN_ZWIFT_POLL_INTERVAL, MAX_ZWIFT_POLL_INTERVAL,
        )
        _from_dict_bool(raw, kwargs, "separate_window")
        return cls(**kwargs)

    def to_dict(self) -> dict[str, Any]:
        """JSON-compatible dict."""
        return {
            "username": self.username,
            "password": self.password,
            "poll_interval": self.poll_interval,
            "separate_window": self.separate_window,
        }


# ============================================================
# DEFAULT SETTINGS
# ============================================================

DEFAULT_SETTINGS: dict[str, Any] = {
    "global_settings": GlobalSettingsConfig(),
    "power_zones": PowerZonesConfig(),
    "heart_rate_zones": HeartRateZonesConfig(),
    "ble_fan": BleConfig(),
    "datasource": DatasourceConfig(),
    "hud": HudConfig(),
    "zwift_api": ZwiftApiConfig(),
}
