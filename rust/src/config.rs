use anyhow::{Context, Result};
use serde::Deserialize;
use serde_json::Value;
use std::time::Duration;
use uuid::Uuid;

pub const DEFAULT: &str = include_str!("../settings.example.json");

#[derive(Deserialize, Clone, Copy, Debug, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Source {
    Antplus,
    Ble,
    Zwiftudp,
}
#[derive(Deserialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Mode {
    PowerOnly,
    HrOnly,
    HigherWins,
}

#[derive(Deserialize)]
pub struct Settings {
    pub global_settings: Global,
    pub power_zones: Power,
    pub heart_rate_zones: Heart,
    pub ble_fan: Fan,
    pub datasource: Inputs,
    pub zwift_api: Api,
    #[cfg(windows)]
    pub hud: Hud,
}
#[derive(Deserialize)]
pub struct Global {
    pub cooldown_seconds: u32,
    pub logging: bool,
    pub log_directory: Option<String>,
}
#[derive(Deserialize)]
pub struct Power {
    pub ftp: u16,
    pub min_watt: u16,
    pub max_watt: u16,
    pub z1_max_percent: u16,
    pub z2_max_percent: u16,
    pub zero_power_immediate: bool,
}
#[derive(Deserialize)]
pub struct Heart {
    pub enabled: bool,
    pub max_hr: u16,
    pub resting_hr: u16,
    pub zone_mode: Mode,
    pub z1_max_percent: u16,
    pub z2_max_percent: u16,
    pub valid_min_hr: u16,
    pub valid_max_hr: u16,
    pub zero_hr_immediate: bool,
}
#[derive(Deserialize)]
pub struct Fan {
    pub device_name: Option<String>,
    pub scan_timeout: u64,
    pub connection_timeout: u64,
    pub reconnect_interval: u64,
    pub max_retries: u32,
    pub command_timeout: u64,
    pub service_uuid: String,
    pub characteristic_uuid: String,
    pub pin_code: Option<String>,
}
#[derive(Deserialize)]
pub struct Inputs {
    pub power_source: Option<Source>,
    pub hr_source: Option<Source>,
    pub zwift_udp_port: u16,
    pub zwift_udp_host: String,
    #[cfg(windows)]
    pub zwift_auto_launch: bool,
    #[cfg(windows)]
    pub zwift_launcher_path: Option<String>,
    #[serde(flatten)]
    options: serde_json::Map<String, Value>,
}
#[derive(Deserialize)]
pub struct Api {
    pub username: String,
    pub password: String,
    pub poll_interval: f64,
    pub separate_window: bool,
}
#[cfg(windows)]
#[derive(Deserialize, Clone)]
pub struct Hud {
    pub sound_volume: f32,
    pub opacity: u8,
    #[cfg(windows)]
    pub sound_enabled: bool,
    #[cfg(windows)]
    pub close_at_zwiftapp_exe: bool,
    #[cfg(windows)]
    pub save_hud_settings: bool,
    #[cfg(windows)]
    pub window_geometry: Value,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Role {
    Power,
    Hr,
}
pub const ROLES: [Role; 2] = [Role::Power, Role::Hr];
#[derive(Clone, Copy)]
pub struct Window {
    pub seconds: f64,
    pub minimum: usize,
    pub capacity: usize,
    pub timeout: f64,
}
pub struct Sensor {
    pub window: Window,
    pub name: Option<String>,
    pub ant_id: u16,
    pub scan: Duration,
    pub reconnect: Duration,
    pub retries: u32,
}
impl Inputs {
    pub fn source(&self, role: Role) -> Option<Source> {
        match role {
            Role::Power => self.power_source,
            Role::Hr => self.hr_source,
        }
    }
    pub fn uses(&self, src: Source) -> bool {
        ROLES.iter().any(|&r| self.source(r) == Some(src))
    }
    pub fn ant_retry(&self) -> (Duration, u64) {
        // Both profiles share the USB stick and the longer retry policy.
        let max = |suffix: &str| {
            ["power", "hr"]
                .map(|id| {
                    self.options[&format!("ant_{id}_{suffix}")]
                        .as_u64()
                        .unwrap()
                })
                .into_iter()
                .max()
                .unwrap()
        };
        (
            Duration::from_secs(max("reconnect_interval")),
            max("max_retries"),
        )
    }
    pub fn sensor(&self, role: Role) -> Result<Sensor> {
        let id = match role {
            Role::Power => "power",
            Role::Hr => "hr",
        };
        let (prefix, kind) = match self.source(role) {
            Some(Source::Antplus) => ("ANT", "ant"),
            Some(Source::Zwiftudp) => ("zwiftUDP", "ble"),
            _ => ("BLE", "ble"),
        };
        let number = |key: String, max: u64| -> Result<u64> {
            self.options
                .get(&key)
                .and_then(Value::as_u64)
                .filter(|n| (1..=max).contains(n))
                .with_context(|| format!("Hibás érték: datasource.{key}"))
        };
        let seconds = number(format!("{prefix}_buffer_seconds"), 3600)?;
        let capacity = (seconds * number(format!("{prefix}_buffer_rate_hz"), 1000)?) as usize;
        let minimum =
            (number(format!("{prefix}_minimum_samples"), 3600000)? as usize).min(capacity);
        let timeout = number(format!("{prefix}_dropout_timeout"), 86400)? as f64;
        let opt = |k: &str| self.options.get(k).cloned().unwrap_or_default();
        Ok(Sensor {
            window: Window {
                seconds: seconds as f64,
                minimum,
                capacity,
                timeout,
            },
            name: serde_json::from_value(opt(&format!("ble_{id}_device_name")))?,
            ant_id: serde_json::from_value(opt(&format!("ant_{id}_device_id")))?,
            scan: Duration::from_secs(number(format!("ble_{id}_scan_timeout"), 300)?),
            reconnect: Duration::from_secs(number(
                format!("{kind}_{id}_reconnect_interval"),
                3600,
            )?),
            retries: serde_json::from_value(opt(&format!("{kind}_{id}_max_retries")))?,
        })
    }
}
impl Settings {
    pub fn parse(json: &str) -> Result<Self> {
        crate::settings::parse(json, true)
    }
    pub fn apply_constraints(&mut self, strict: bool) -> Result<()> {
        let s = self;
        let h = &mut s.heart_rate_zones;
        if !h.enabled {
            h.zone_mode = Mode::PowerOnly;
            s.datasource.hr_source = None;
        }
        let interval = s.zwift_api.poll_interval;
        if s.datasource.uses(Source::Zwiftudp)
            && s.datasource.options["zwiftUDP_dropout_timeout"]
                .as_f64()
                .is_some_and(|t| t <= interval)
        {
            s.datasource.options.insert(
                "zwiftUDP_dropout_timeout".into(),
                Value::from((2. * interval + 5.).ceil() as u64),
            );
        }
        for field in [
            &mut s.ble_fan.service_uuid,
            &mut s.ble_fan.characteristic_uuid,
        ] {
            if matches!(field.len(), 4 | 8) && field.bytes().all(|b| b.is_ascii_hexdigit()) {
                *field = format!("{field:0>8}-0000-1000-8000-00805f9b34fb");
            }
            if strict {
                Uuid::parse_str(field)?;
            }
        }
        for role in ROLES {
            s.datasource.sensor(role)?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn validate_legacy_settings() {
        for raw in [
            "null",
            r#"{"power_zones":{"ftp":-1}}"#,
            r#"{"datasource":{"hr_source":"unknown"}}"#,
            r#"{"ble_fan":{"pin_code":"12x"}}"#,
        ] {
            assert!(Settings::parse(raw).is_err());
        }
        let c =
            Settings::parse(r#"{"ble_fan":{"pin_code":123456},"datasource":{"hr_source":null}}"#)
                .unwrap();
        assert_eq!(c.ble_fan.pin_code.as_deref(), Some("123456"));
        assert!(c.datasource.hr_source.is_none());
    }
}
