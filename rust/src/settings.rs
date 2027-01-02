//! Compatibility layer for the Python v8 configuration. Diagnostics never contain values.
use crate::config::{DEFAULT, Settings};
use anyhow::{Context, Result, bail};
use serde_json::{Value, json};
use std::{fs, io::Write, path::Path};

fn normalize(key: &str, v: &Value, default: &Value) -> Option<Value> {
    let text = || v.as_str().map(str::trim);
    match key {
        "power_source" | "hr_source" => {
            return (v.is_null() || matches!(v.as_str(), Some("antplus" | "ble" | "zwiftudp")))
                .then(|| v.clone());
        }
        "zone_mode" => {
            return matches!(v.as_str(), Some("power_only" | "hr_only" | "higher_wins"))
                .then(|| v.clone());
        }
        "username" | "password" => return v.as_str().map(Value::from),
        "pin_code" => {
            return match v {
                Value::Null => Some(Value::Null),
                Value::String(s)
                    if (1..=20).contains(&s.len()) && s.bytes().all(|b| b.is_ascii_digit()) =>
                {
                    Some(v.clone())
                }
                _ => v
                    .as_u64()
                    .filter(|n| *n <= 999999)
                    .map(|n| Value::String(n.to_string())),
            };
        }
        "window_geometry" => {
            let mut screens = json!({});
            for (name, r) in v.as_object()? {
                let [Some(x), Some(y), Some(w), Some(h)] =
                    ["x", "y", "w", "h"].map(|k| r[k].as_f64().map(|n| n as i32))
                else {
                    continue;
                };
                screens[name] = json!({"x":x,"y":y,"w":w,"h":h});
            }
            return Some(screens);
        }
        "poll_interval" | "sound_volume" => {
            let range = if key == "poll_interval" {
                3.0..=60.0
            } else {
                0.0..=1.0
            };
            return v.as_f64().filter(|n| range.contains(n)).map(Value::from);
        }
        _ if default.is_boolean() => return v.as_bool().map(Value::from),
        _ if default.is_null() => {
            if v.is_null() {
                return Some(Value::Null);
            }
            let s = text()?;
            return Some(
                if s.is_empty()
                    || s.eq_ignore_ascii_case("null")
                    || (key != "log_directory" && s.eq_ignore_ascii_case("none"))
                {
                    Value::Null
                } else {
                    Value::from(s)
                },
            );
        }
        _ if default.is_string() => return text().filter(|s| !s.is_empty()).map(Value::from),
        _ => {}
    }
    let (lo, hi) = match key {
        "ftp" | "min_watt" => (0, 1000),
        "max_watt" => (0, 3000),
        "z1_max_percent" | "z2_max_percent" => (1, 100),
        "max_hr" => (100, 220),
        "resting_hr" | "valid_min_hr" => (30, 100),
        "valid_max_hr" => (150, 300),
        "cooldown_seconds" => (0, 600),
        "command_timeout" => (1, 30),
        "opacity" => (20, 100),
        "zwift_udp_port" => (1024, 65535),
        k if k.ends_with("device_id") => (0, 65535),
        k if k.ends_with("minimum_samples") => (1, 600),
        k if k.ends_with("max_retries") => (1, 100),
        k if k.ends_with("dropout_timeout") => (1, 300),
        _ => (1, 60),
    };
    v.as_f64()
        .filter(|x| x.fract() == 0. && (lo as f64..=hi as f64).contains(x))
        .map(|n| Value::from(n as u64))
}

pub fn parse(input: &str, strict: bool) -> Result<Settings> {
    let raw: Value = serde_json::from_str(input.trim_start_matches('\u{feff}'))?;
    let defaults: Value = serde_json::from_str(DEFAULT)?;
    let mut dst = defaults.clone();
    let invalid = |key: &str| -> Result<()> {
        if strict {
            bail!("Érvénytelen beállítás: {key}")
        }
        eprintln!("Érvénytelen beállítás: {key}. A program javított értéket használ.");
        Ok(())
    };
    for (name, fields) in raw.as_object().context("JSON objektum szükséges")? {
        let section = if name == "ble" {
            if raw["ble_fan"].is_object() {
                continue;
            }
            "ble_fan"
        } else {
            name.as_str()
        };
        let Some(target) = dst[section].as_object_mut() else {
            eprintln!("Ismeretlen szakasz: {name}");
            continue;
        };
        let Some(obj) = fields.as_object() else {
            invalid(section)?;
            continue;
        };
        for (k, v) in obj {
            let key = if section == "hud" && k == "close_at_zwiftapp.exe" {
                if obj.contains_key("close_at_zwiftapp_exe") {
                    continue;
                }
                "close_at_zwiftapp_exe"
            } else {
                k.as_str()
            };
            if let Some(slot) = target.get_mut(key) {
                if let Some(val) = normalize(key, v, slot) {
                    *slot = val
                } else {
                    invalid(&format!("{section}.{key}"))?
                }
            } else if !key.starts_with('_') && !key.starts_with("//") {
                eprintln!("Ismeretlen beállítás: {section}.{key}")
            }
        }
    }
    for (section, a, b) in [
        ("power_zones", "min_watt", "max_watt"),
        ("power_zones", "z1_max_percent", "z2_max_percent"),
        ("heart_rate_zones", "z1_max_percent", "z2_max_percent"),
    ] {
        if dst[section][a].as_u64() >= dst[section][b].as_u64() {
            invalid(section)?;
            for k in [a, b] {
                dst[section][k] = defaults[section][k].clone()
            }
        }
    }
    let h = &mut dst["heart_rate_zones"];
    if h["resting_hr"].as_u64() >= h["max_hr"].as_u64() {
        invalid("resting_hr")?;
        h["resting_hr"] = json!(h["max_hr"].as_u64().unwrap() - 1);
    }
    let mut settings: Settings = serde_json::from_value(dst).context("Hibás konfiguráció")?;
    settings.apply_constraints(strict)?;
    Ok(settings)
}

fn private_copy(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    let mut options = fs::OpenOptions::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options.write(true).create_new(true).open(path)?;
    file.write_all(bytes)?;
    file.sync_all()
}
pub fn load(path: &Path, strict: bool) -> Result<Settings> {
    let bytes = match fs::read(path) {
        Ok(b) => b,
        Err(e) if !strict && e.kind() == std::io::ErrorKind::NotFound => {
            if let Some(dir) = path.parent() {
                fs::create_dir_all(dir)?
            }
            private_copy(path, DEFAULT.as_bytes())?;
            return Settings::parse(DEFAULT);
        }
        Err(e) => return Err(e.into()),
    };
    let text = std::str::from_utf8(&bytes).unwrap_or_default();
    if !strict
        && !serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}'))
            .is_ok_and(|v| v.is_object())
    {
        let mut name = path.as_os_str().to_owned();
        name.push(".incorrect");
        if replace_private(Path::new(&name), &bytes).is_err() {
            eprintln!("A hibás JSON biztonsági másolata nem menthető.");
        }
        eprintln!("Hibás JSON, alapbeállítások használata.");
        return Settings::parse(DEFAULT);
    }
    parse(text, strict)
}

// Use the same companion lock as v8. Merge from disk, never from the startup snapshot.
#[cfg(any(windows, test))]
pub fn edit(path: &Path, change: impl FnOnce(&mut Value) -> Result<()>) -> Result<()> {
    use std::{
        thread,
        time::{Duration, Instant},
    };
    let mut name = path.as_os_str().to_owned();
    name.push(".lock");
    let lock = fs::OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(false)
        .read(true)
        .open(name)?;
    let start = Instant::now();
    loop {
        match lock.try_lock() {
            Ok(()) => break,
            Err(fs::TryLockError::WouldBlock) if start.elapsed() < Duration::from_secs(2) => {
                thread::sleep(Duration::from_millis(25))
            }
            Err(e) => return Err(e.into()),
        }
    }
    let source = fs::read_to_string(path)?;
    let mut value: Value = serde_json::from_str(source.trim_start_matches('\u{feff}'))?;
    if !value.is_object() {
        bail!("Nem írható felül hibás JSON")
    }
    change(&mut value)?;
    let mut data = serde_json::to_vec_pretty(&value)?;
    data.push(b'\n');
    replace_private(path, &data)
}

fn replace_private(path: &Path, data: &[u8]) -> Result<()> {
    use std::{thread, time::Duration};
    let mut name = path.as_os_str().to_owned();
    name.push(format!(
        ".{}.{}.tmp",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)?
            .as_nanos()
    ));
    let tmp = std::path::PathBuf::from(name);
    private_copy(&tmp, data)?;
    for attempt in 0..10 {
        match fs::rename(&tmp, path) {
            Ok(()) => return Ok(()),
            Err(e) if attempt < 9 && e.kind() == std::io::ErrorKind::PermissionDenied => {
                thread::sleep(Duration::from_millis(25))
            }
            Err(e) => {
                let _ = fs::remove_file(tmp);
                return Err(e.into());
            }
        }
    }
    unreachable!()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::{Mode, Role};
    #[test]
    fn v8_settings() {
        let c=Settings::parse(r#"{"ble":{"pin_code":"0099"},"power_zones":{"ftp":0.0},"heart_rate_zones":{"enabled":false},"zwift_api":{"poll_interval":15.2},"datasource":{"ant_hr_max_retries":15,"ant_power_reconnect_interval":12}}"#).unwrap();
        assert_eq!(
            Settings::parse(r#"{"ble_fan":{"service_uuid":"ffe0"}}"#)
                .unwrap()
                .ble_fan
                .service_uuid,
            "0000ffe0-0000-1000-8000-00805f9b34fb"
        );
        assert!(Settings::parse(r#"{"ble_fan":{"service_uuid":"wrong"}}"#).is_err());
        assert_eq!(c.power_zones.ftp, 0);
        assert_eq!(c.ble_fan.pin_code.as_deref(), Some("0099"));
        assert_eq!(
            c.datasource.sensor(Role::Power).unwrap().window.timeout,
            36.
        );
        assert_eq!(c.datasource.hr_source, None);
        assert!(c.heart_rate_zones.zone_mode == Mode::PowerOnly);
        assert_eq!(
            c.datasource.ant_retry(),
            (std::time::Duration::from_secs(12), 15)
        );
        let raw = r#"{"power_zones":{"ftp":201,"z1_max_percent":89,"z2_max_percent":88},"global_settings":{"cooldown_seconds":601}}"#;
        assert!(Settings::parse(raw).is_err());
        let c = parse(raw, false).unwrap();
        let p = c.power_zones;
        assert_eq!(
            (
                p.ftp,
                p.z1_max_percent,
                p.z2_max_percent,
                c.global_settings.cooldown_seconds
            ),
            (201, 60, 89, 120)
        );
    }
    #[test]
    fn settings_backup_and_merge() {
        let dir = std::env::temp_dir().join(format!(
            "fan-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&dir).unwrap();
        let path = dir.join("settings.json");
        let backup = dir.join("settings.json.incorrect");
        assert!(load(&path, true).is_err());
        load(&path, false).unwrap();
        fs::write(&path, "{").unwrap();
        assert!(load(&path, true).is_err());
        assert!(!backup.exists());
        load(&path, false).unwrap();
        fs::write(&path, "[").unwrap();
        load(&path, false).unwrap();
        assert!(edit(&path, |_| Ok(())).is_err());
        for p in [&path, &backup] {
            assert_eq!(fs::read_to_string(p).unwrap(), "[");
        }
        fs::write(
            &path,
            r#"{"extra":9007199254740993,"zwift_api":{"password":"dummy"},"hud":{}}"#,
        )
        .unwrap();
        edit(&path, |doc| {
            doc["hud"]["opacity"] = json!(46);
            Ok(())
        })
        .unwrap();
        let result: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        assert_eq!(
            result,
            json!({"extra":9007199254740993u64,"zwift_api":{"password":"dummy"},"hud":{"opacity":46}})
        );
        fs::remove_dir_all(dir).unwrap();
    }
}
