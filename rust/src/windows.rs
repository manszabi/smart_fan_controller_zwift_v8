//! Native overlay. All GDI objects belong to the HUD thread.
#![allow(unsafe_op_in_unsafe_fn)]
use crate::{
    ble::FanStatus,
    config::{Hud, Settings, Source},
    control::{Command, Display},
    log,
};
use std::{
    mem::zeroed,
    path::PathBuf,
    ptr::{null, null_mut},
    sync::Arc,
    thread,
    time::{Duration, Instant},
};
use tokio::sync::{mpsc, watch};
use windows_sys::Win32::{
    Foundation::*,
    Graphics::Gdi::*,
    Media::Audio::*,
    Security::Credentials::*,
    System::{Diagnostics::ToolHelp::*, LibraryLoader::GetModuleHandleW},
    UI::WindowsAndMessaging::*,
};
fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain([0]).collect()
}
pub fn password(user: &str) -> Option<String> {
    let key = wide(&format!(
        "SmartFanController/Zwift/{}",
        user.trim().to_lowercase()
    ));
    unsafe {
        let mut cred = null_mut();
        if CredReadW(key.as_ptr(), CRED_TYPE_GENERIC, 0, &mut cred) == 0 {
            return None;
        }
        let c = &*cred;
        let result = if c.CredentialBlob.is_null() || c.CredentialBlobSize % 2 != 0 {
            None
        } else {
            let bytes = std::slice::from_raw_parts(c.CredentialBlob, c.CredentialBlobSize as usize);
            String::from_utf16(
                &bytes
                    .chunks_exact(2)
                    .map(|p| u16::from_le_bytes([p[0], p[1]]))
                    .collect::<Vec<_>>(),
            )
            .ok()
        };
        CredFree(cred.cast());
        result
    }
}
pub fn running(name: &str) -> Option<bool> {
    unsafe {
        let h = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if h == INVALID_HANDLE_VALUE {
            return None;
        }
        let mut p: PROCESSENTRY32W = zeroed();
        p.dwSize = size_of::<PROCESSENTRY32W>() as u32;
        let mut ok = Process32FirstW(h, &mut p);
        let mut found = false;
        while ok != 0 {
            let end = p
                .szExeFile
                .iter()
                .position(|&n| n == 0)
                .unwrap_or(p.szExeFile.len());
            if String::from_utf16_lossy(&p.szExeFile[..end]).eq_ignore_ascii_case(name) {
                found = true;
                break;
            }
            ok = Process32NextW(h, &mut p);
        }
        let valid = found || GetLastError() == ERROR_NO_MORE_FILES;
        CloseHandle(h);
        valid.then_some(found)
    }
}
fn click_launcher(tx: &mpsc::Sender<Command>) -> bool {
    use std::os::windows::process::CommandExt;
    let Some(root) = std::env::var_os("SystemRoot") else {
        return false;
    };
    let ps = PathBuf::from(root).join("System32/WindowsPowerShell/v1.0/powershell.exe");
    let Ok(mut child) = std::process::Command::new(ps)
        .args([
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            include_str!("zwift-launch.ps1"),
        ])
        .env_remove("ZWIFT_PASSWORD")
        .creation_flags(0x08000000)
        .spawn()
    else {
        return false;
    };
    for _ in 0..50 {
        if tx.is_closed() {
            break;
        }
        if let Ok(Some(status)) = child.try_wait() {
            return status.success();
        }
        thread::sleep(Duration::from_millis(100))
    }
    let _ = child.kill();
    let _ = child.wait();
    false
}

pub fn watch_zwift(cfg: Arc<Settings>, tx: mpsc::Sender<Command>, hud: bool) {
    thread::spawn(move || {
        let ds = &cfg.datasource;
        let mut seen = running("ZwiftApp.exe") == Some(true);
        let mut launching = false;
        if ds.zwift_auto_launch && !seen {
            launching = running("ZwiftLauncher.exe") == Some(true);
            if !launching {
                let path = ds
                    .zwift_launcher_path
                    .as_ref()
                    .map(PathBuf::from)
                    .or_else(|| {
                        ["ProgramFiles(x86)", "ProgramFiles"]
                            .iter()
                            .filter_map(std::env::var_os)
                            .map(|dir| PathBuf::from(dir).join("Zwift/ZwiftLauncher.exe"))
                            .find(|p| p.exists())
                    });
                if let Some(p) = path.filter(|p| {
                    p.is_absolute()
                        && p.file_name()
                            .is_some_and(|s| s.eq_ignore_ascii_case("ZwiftLauncher.exe"))
                }) {
                    match std::process::Command::new(p)
                        .env_remove("ZWIFT_PASSWORD")
                        .spawn()
                    {
                        Ok(mut child) => {
                            launching = true;
                            thread::spawn(move || {
                                let _ = child.wait();
                            });
                        }
                        Err(_) => log("A ZwiftLauncher nem indítható."),
                    }
                }
            }
        }
        let mut grace = std::time::Instant::now();
        let mut clicked = false;
        let close = hud && cfg.hud.close_at_zwiftapp_exe;
        while (launching || close) && !tx.is_closed() {
            match running("ZwiftApp.exe") {
                Some(true) => {
                    seen = true;
                    launching = false;
                }
                Some(false) if seen && close => break,
                Some(false) if launching => {
                    if !clicked {
                        clicked = click_launcher(&tx)
                    }
                    if grace.elapsed().as_secs() >= 300 {
                        launching = false;
                        grace = std::time::Instant::now();
                    }
                }
                Some(false) if grace.elapsed().as_secs() >= 300 => break,
                _ => {}
            }
            thread::sleep(Duration::from_secs(if launching { 3 } else { 10 }));
        }
        if close {
            let _ = tx.blocking_send(Command::Quit);
        }
    });
}
const W: i32 = 390;
const H: i32 = 174;
fn rgb(v: u32) -> u32 {
    v.swap_bytes() >> 8
}
unsafe fn tile(dc: HDC, rect: [i32; 4], bg: u32, fg: u32, label: &str, size: i32) {
    let [left, top, right, bottom] = rect;
    let mut r = RECT {
        left,
        top,
        right,
        bottom,
    };
    let brush = CreateSolidBrush(rgb(bg));
    FillRect(dc, &r, brush);
    DeleteObject(brush);
    if label.is_empty() {
        return;
    }
    let font = CreateFontW(
        -size,
        0,
        0,
        0,
        700,
        0,
        0,
        0,
        1,
        0,
        0,
        5,
        0,
        wide("Segoe UI").as_ptr(),
    );
    let old = SelectObject(dc, font);
    SetBkMode(dc, TRANSPARENT as i32);
    SetTextColor(dc, rgb(fg));
    DrawTextW(
        dc,
        wide(label).as_ptr(),
        -1,
        &mut r,
        DT_CENTER | DT_VCENTER | DT_SINGLELINE,
    );
    SelectObject(dc, old);
    DeleteObject(font);
}
fn sensor_label(src: Option<Source>, fresh: bool) -> String {
    let name = match src {
        Some(Source::Antplus) => "ANT+",
        Some(Source::Ble) => "BLE",
        Some(Source::Zwiftudp) => "ZWIFT",
        None => return "--".into(),
    };
    format!("{name} {}", if fresh { "OK" } else { "FAIL" })
}
unsafe fn draw(
    hwnd: HWND,
    d: Display,
    fan: FanStatus,
    dry: bool,
    sources: [Option<Source>; 2],
    sent: Option<Instant>,
) {
    let screen = GetDC(hwnd);
    let dc = CreateCompatibleDC(screen);
    let bitmap = CreateCompatibleBitmap(screen, W, H);
    let old = SelectObject(dc, bitmap);
    let black = 0x100f16;
    let colors = [0xb8a5ee, 0x88dada, 0xffbb65, 0xff777b];
    let accent = colors[d.level as usize];
    let value = |v: Option<u16>| v.map_or("--".into(), |x| x.to_string());
    tile(dc, [0, 0, W, H], black, 0, "", 0);
    tile(dc, [8, 8, 113, 31], accent, black, "SMART FAN", 15);
    let status = if dry {
        "TESZT"
    } else if fan.pin_failed {
        "PIN FAIL"
    } else if fan.online {
        "BLE OK"
    } else {
        "BLE ..."
    };
    let mode = if d.manual {
        "KÉZI"
    } else if d.holding {
        "JELKIESÉS"
    } else {
        "AUTO"
    };
    tile(
        dc,
        [117, 8, 350, 31],
        0x282534,
        0xf5ebff,
        &format!("RUST    /    {status}    /    {mode}"),
        14,
    );
    tile(dc, [354, 8, 382, 31], 0xf69090, black, "×", 21);
    tile(
        dc,
        [8, 34, 140, 96],
        black,
        0xffbd70,
        &format!("{} W", value(d.power)),
        31,
    );
    tile(
        dc,
        [142, 34, 277, 96],
        black,
        0xf994a8,
        &format!("{} bpm", value(d.hr)),
        26,
    );
    tile(
        dc,
        [280, 38, 382, 92],
        accent,
        black,
        &if d.decided {
            format!(
                "Z{}  {}",
                d.level,
                d.countdown.map_or(String::new(), |n| format!("{n}s"))
            )
        } else {
            "--".to_owned()
        },
        21,
    );
    for i in 0..5 {
        let x = 8 + i * 76;
        let active = if i == 0 {
            !d.manual
        } else {
            d.decided && i - 1 == d.level as i32
        };
        let label = if i == 0 {
            "AUTO".to_owned()
        } else {
            format!("ZÓNA {}", i - 1)
        };
        tile(
            dc,
            [x, 100, x + 70, 137],
            if active { accent } else { 0x342f43 },
            if active { black } else { 0xd5c8ec },
            &label,
            15,
        );
    }
    let age = sent.map_or("--".into(), |t| {
        format!("{:.0} s", t.elapsed().as_secs_f64())
    });
    tile(
        dc,
        [8, 141, 140, 166],
        0x282534,
        0xffbd70,
        &format!("P {}", sensor_label(sources[0], d.fresh[0])),
        13,
    );
    tile(
        dc,
        [142, 141, 277, 166],
        0x282534,
        0xf994a8,
        &format!("HR {}", sensor_label(sources[1], d.fresh[1])),
        13,
    );
    tile(
        dc,
        [280, 141, 382, 166],
        0x282534,
        0xd5c8ec,
        &format!("TX {age}   ◢"),
        13,
    );
    let mut rect: RECT = zeroed();
    GetClientRect(hwnd, &mut rect);
    SetStretchBltMode(screen, HALFTONE);
    StretchBlt(
        screen,
        0,
        0,
        rect.right,
        rect.bottom,
        dc,
        0,
        0,
        W,
        H,
        SRCCOPY,
    );
    SelectObject(dc, old);
    DeleteObject(bitmap);
    DeleteDC(dc);
    ReleaseDC(hwnd, screen);
}
fn sound(bytes: &'static [u8], cfg: &Hud) {
    if !cfg.sound_enabled || cfg.sound_volume <= 0. {
        return;
    }
    let gain = cfg.sound_volume;
    thread::spawn(move || {
        let mut b = bytes.to_vec();
        for p in b[44..].chunks_exact_mut(2) {
            let scaled = (i16::from_le_bytes([p[0], p[1]]) as f32 * gain) as i16;
            p.copy_from_slice(&scaled.to_le_bytes());
        }
        unsafe {
            PlaySoundA(
                b.as_ptr(),
                null_mut(),
                SND_MEMORY | SND_SYNC | SND_NODEFAULT,
            );
        }
    });
}
macro_rules! wav {
    ($n:literal) => {
        include_bytes!(concat!("../sounds/", $n, ".wav")) as &'static [u8]
    };
}
fn changes(
    cfg: &Hud,
    sources: [Option<Source>; 2],
    previous: (Display, FanStatus),
    current: (Display, FanStatus),
) {
    let (old, prev) = previous;
    let (d, fan) = current;
    if old.decided && d.level != old.level {
        sound(
            if d.level == 0 {
                wav!("zone_standby")
            } else if d.level > old.level {
                wav!("zone_up")
            } else {
                wav!("zone_down")
            },
            cfg,
        );
    }
    if fan.online != prev.online || fan.pin_failed != prev.pin_failed {
        sound(
            if fan.online {
                wav!("sensor_reconnect")
            } else {
                wav!("sensor_dropout")
            },
            cfg,
        );
    }
    for src in [Source::Ble, Source::Antplus, Source::Zwiftudp] {
        let alive = |v: Display| {
            sources
                .iter()
                .enumerate()
                .all(|(i, &s)| s != Some(src) || v.fresh[i])
        };
        if alive(old) == alive(d) {
            continue;
        }
        sound(
            match (src, alive(d)) {
                (Source::Zwiftudp, true) => wav!("zwift_connect"),
                (Source::Zwiftudp, false) => wav!("zwift_disconnect"),
                (_, true) => wav!("sensor_reconnect"),
                (_, false) => wav!("sensor_dropout"),
            },
            cfg,
        );
    }
    if prev.writes != 0 && prev.writes != fan.writes {
        sound(wav!("fan_tx"), cfg);
    }
}
unsafe extern "system" fn proc(h: HWND, m: u32, w: WPARAM, l: LPARAM) -> LRESULT {
    match m {
        WM_ENDSESSION if w != 0 => {
            urgent_stop();
            0
        }
        WM_CLOSE => {
            PostQuitMessage(0);
            0
        }
        WM_ERASEBKGND => 1,
        _ => DefWindowProcW(h, m, w, l),
    }
}
pub fn hud(
    mut cfg: Hud,
    sources: [Option<Source>; 2],
    mut view: watch::Receiver<(Display, FanStatus)>,
    tx: mpsc::Sender<Command>,
    dry: bool,
    file: PathBuf,
) -> tokio::sync::oneshot::Receiver<()> {
    let (done, closed) = tokio::sync::oneshot::channel();
    thread::spawn(move || unsafe {
        let class = wide("SmartFanRust");
        let instance = GetModuleHandleW(null());
        let wc = WNDCLASSW {
            lpfnWndProc: Some(proc),
            hInstance: instance,
            lpszClassName: class.as_ptr(),
            hCursor: LoadCursorW(null_mut(), IDC_ARROW),
            ..zeroed()
        };
        RegisterClassW(&wc);
        let mut x = 50;
        let mut y = 60;
        let (mut width, mut height) = (W, H);
        if let Some(g) = cfg
            .window_geometry
            .as_object()
            .and_then(|m| m.values().next_back())
        {
            x = g["x"].as_i64().unwrap_or(50) as i32;
            y = g["y"].as_i64().unwrap_or(60) as i32;
            width = W.max(g["w"].as_i64().unwrap_or_default() as i32);
            height = H.max(g["h"].as_i64().unwrap_or_default() as i32);
        }
        let mut mon = MonitorFromPoint(POINT { x, y }, MONITOR_DEFAULTTONULL);
        let center = mon.is_null();
        if center {
            mon = MonitorFromPoint(POINT { x: 0, y: 0 }, MONITOR_DEFAULTTOPRIMARY);
        }
        let mut info: MONITORINFO = zeroed();
        info.cbSize = size_of::<MONITORINFO>() as u32;
        if GetMonitorInfoW(mon, &mut info) != 0 {
            let r = info.rcWork;
            width = width.min(r.right - r.left);
            height = height.min(r.bottom - r.top);
            if center {
                x = (r.left + r.right - width) / 2;
                y = (r.top + r.bottom - height) / 2;
            }
            x = x.clamp(r.left, r.right - width);
            y = y.clamp(r.top, r.bottom - height);
        }
        let h = CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            class.as_ptr(),
            wide("Smart Fan • Rust").as_ptr(),
            WS_POPUP,
            x,
            y,
            width,
            height,
            null_mut(),
            null_mut(),
            instance,
            null(),
        );
        if h.is_null() {
            log("HUD hiba, terminálos vezérlés aktív");
            return;
        }
        SetLayeredWindowAttributes(h, 0, (cfg.opacity as u16 * 255 / 100) as u8, LWA_ALPHA);
        ShowWindow(h, SW_SHOWNOACTIVATE);
        SetTimer(h, 1, 150, None);
        let mut msg: MSG = zeroed();
        let mut last = (Display::default(), FanStatus::default());
        let mut sent = None;
        sound(wav!("hud_startup"), &cfg);
        while GetMessageW(&mut msg, null_mut(), 0, 0) > 0 {
            let (d, fan) = *view.borrow_and_update();
            let mut r: RECT = zeroed();
            GetClientRect(h, &mut r);
            let x = (msg.lParam as i16 as i32) * W / r.right.max(1);
            let y = ((msg.lParam >> 16) as i16 as i32) * H / r.bottom.max(1);
            match msg.message {
                WM_TIMER => {
                    if view.has_changed().is_err() {
                        break;
                    }
                    if fan.writes != last.1.writes {
                        sent = Some(Instant::now());
                    }
                    draw(h, d, fan, dry, sources, sent);
                    changes(&cfg, sources, last, (d, fan));
                    last = (d, fan);
                }
                WM_LBUTTONDOWN if x >= W - 22 && y >= H - 22 => {
                    SendMessageW(h, WM_SYSCOMMAND, (SC_SIZE + 8) as usize, 0);
                    GetWindowRect(h, &mut r);
                    SetWindowPos(
                        h,
                        null_mut(),
                        0,
                        0,
                        W.max(r.right - r.left),
                        H.max(r.bottom - r.top),
                        SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE,
                    );
                }
                WM_LBUTTONDOWN if x >= 354 && y < 32 => break,
                WM_LBUTTONDOWN if (100..137).contains(&y) && (8..382).contains(&x) => {
                    let i = (x - 8) / 76;
                    if (x - 8) % 76 < 70 && (i == 0 || d.manual) {
                        let _ = tx.try_send(if i == 0 {
                            Command::Auto
                        } else {
                            Command::Manual(i as u8 - 1)
                        });
                    }
                }
                WM_LBUTTONDOWN => {
                    SendMessageW(h, WM_NCLBUTTONDOWN, HTCAPTION as usize, 0);
                }
                WM_RBUTTONUP => {
                    let menu = CreatePopupMenu();
                    for (i, label) in [
                        "Automata",
                        "Kézi mód",
                        "Hang be / ki",
                        "Halkabb",
                        "Hangosabb",
                        "Kilépés",
                        "Átlátszóság +",
                        "Átlátszóság –",
                        "Zóna 0",
                        "Zóna 1",
                        "Zóna 2",
                        "Zóna 3",
                    ]
                    .iter()
                    .enumerate()
                    {
                        let mut flags = MF_STRING;
                        if i >= 8 && !d.manual {
                            flags |= MF_GRAYED
                        }
                        if (i == 0 && !d.manual)
                            || (i == 1 && d.manual)
                            || (i == 2 && cfg.sound_enabled)
                            || (i == 8 + d.level as usize && d.manual)
                        {
                            flags |= MF_CHECKED
                        }
                        AppendMenuW(menu, flags, i + 1, wide(label).as_ptr());
                    }
                    let mut pos = zeroed();
                    GetCursorPos(&mut pos);
                    let n = TrackPopupMenu(
                        menu,
                        TPM_RETURNCMD | TPM_RIGHTBUTTON,
                        pos.x,
                        pos.y,
                        0,
                        h,
                        null(),
                    );
                    DestroyMenu(menu);
                    match n {
                        1 => {
                            let _ = tx.try_send(Command::Auto);
                        }
                        2 => {
                            let _ = tx.try_send(Command::Manual(d.level));
                        }
                        3 => cfg.sound_enabled = !cfg.sound_enabled,
                        4 => cfg.sound_volume = (cfg.sound_volume - 0.1).max(0.),
                        5 => cfg.sound_volume = (cfg.sound_volume + 0.1).min(1.),
                        6 => break,
                        7 | 8 => {
                            cfg.opacity = if n == 7 {
                                (cfg.opacity + 5).min(100)
                            } else {
                                (cfg.opacity - 5).max(20)
                            };
                            SetLayeredWindowAttributes(
                                h,
                                0,
                                (cfg.opacity as u16 * 255 / 100) as u8,
                                LWA_ALPHA,
                            );
                        }
                        9..=12 if d.manual => {
                            let _ = tx.try_send(Command::Manual((n - 9) as u8));
                        }
                        _ => {}
                    }
                }
                _ => {
                    TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
            }
        }
        if cfg.save_hud_settings {
            let mut r: RECT = zeroed();
            GetWindowRect(h, &mut r);
            let mut mon: MONITORINFOEXW = zeroed();
            mon.monitorInfo.cbSize = size_of::<MONITORINFOEXW>() as u32;
            GetMonitorInfoW(
                MonitorFromWindow(h, MONITOR_DEFAULTTONEAREST),
                &mut mon.monitorInfo,
            );
            let len = mon
                .szDevice
                .iter()
                .position(|v| *v == 0)
                .unwrap_or(mon.szDevice.len());
            let name = String::from_utf16_lossy(&mon.szDevice[..len]);
            let result = crate::settings::edit(&file, |doc| {
                use serde_json::json;
                let hud = &mut doc["hud"];
                if !hud.is_object() {
                    *hud = json!({})
                }
                hud["sound_enabled"] = cfg.sound_enabled.into();
                hud["sound_volume"] = json!((cfg.sound_volume * 100.).round() / 100.);
                hud["opacity"] = cfg.opacity.into();
                if !hud["window_geometry"].is_object() {
                    hud["window_geometry"] = json!({})
                }
                hud["window_geometry"][name] =
                    json!({"x":r.left,"y":r.top,"w":r.right-r.left,"h":r.bottom-r.top});
                Ok(())
            });
            if result.is_err() {
                log("A HUD beállításait nem sikerült menteni.")
            }
        }
        DestroyWindow(h);
        sound(wav!("hud_shutdown"), &cfg);
        let _ = tx.try_send(Command::Quit);
        let _ = done.send(());
    });
    closed
}

pub fn save_login(file: &std::path::Path, cfg: &Settings, user: &str, pass: &str) {
    if cfg.zwift_api.password.is_empty()
        || cfg.zwift_api.password != pass
        || std::env::var("ZWIFT_PASSWORD").is_ok_and(|s| !s.is_empty())
        || user.contains('\0')
    {
        return;
    }
    let mut target = wide(&format!(
        "SmartFanController/Zwift/{}",
        user.trim().to_lowercase()
    ));
    let mut username = wide(user.trim());
    let mut blob: Vec<u16> = pass.encode_utf16().collect();
    // Windows copies the blob synchronously. Clear the JSON field only after read-back.
    let saved = unsafe {
        let cred = CREDENTIALW {
            Type: CRED_TYPE_GENERIC,
            TargetName: target.as_mut_ptr(),
            UserName: username.as_mut_ptr(),
            CredentialBlobSize: (blob.len() * 2) as u32,
            CredentialBlob: blob.as_mut_ptr().cast(),
            Persist: CRED_PERSIST_LOCAL_MACHINE,
            ..zeroed()
        };
        CredWriteW(&cred, 0) != 0
    };
    blob.fill(0);
    if !saved || password(user).as_deref() != Some(pass) {
        log("A Zwift-jelszó mentése sikertelen, a JSON változatlan.");
        return;
    }
    if crate::settings::edit(file, |doc| {
        let api = &mut doc["zwift_api"];
        anyhow::ensure!(
            api["password"].as_str() == Some(pass)
                && api["username"].as_str().unwrap_or_default() == cfg.zwift_api.username,
            "Megváltozott a Zwift-fiók"
        );
        api["password"] = "".into();
        if cfg.zwift_api.username.is_empty() {
            api["username"] = user.into()
        }
        Ok(())
    })
    .is_err()
    {
        log("A jelszó megmaradt a beállításfájlban.")
    }
}

use std::sync::{
    OnceLock,
    atomic::{AtomicBool, Ordering},
};
static CLOSE: OnceLock<mpsc::Sender<Command>> = OnceLock::new();
static DRAINED: AtomicBool = AtomicBool::new(false);
pub struct ShutdownGuard;
impl Drop for ShutdownGuard {
    fn drop(&mut self) {
        DRAINED.store(true, Ordering::Release)
    }
}
fn urgent_stop() {
    if let Some(tx) = CLOSE.get() {
        let start = std::time::Instant::now();
        while !DRAINED.load(Ordering::Acquire) && start.elapsed() < Duration::from_millis(4500) {
            if tx.try_send(Command::Quit).is_ok() {
                break;
            }
            thread::sleep(Duration::from_millis(10));
        }
        while !DRAINED.load(Ordering::Acquire) && start.elapsed() < Duration::from_millis(4500) {
            thread::sleep(Duration::from_millis(10))
        }
    }
}
pub fn console_close(tx: mpsc::Sender<Command>) -> ShutdownGuard {
    unsafe extern "system" fn handler(event: u32) -> i32 {
        if matches!(event, 2 | 5 | 6) {
            urgent_stop();
            1
        } else {
            0
        }
    }
    let _ = CLOSE.set(tx);
    if unsafe { windows_sys::Win32::System::Console::SetConsoleCtrlHandler(Some(handler), 1) } == 0
    {
        log("A konzol bezárásának figyelése sikertelen.")
    }
    ShutdownGuard
}

pub fn worker_console() -> Option<std::fs::File> {
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::System::Console::{STD_OUTPUT_HANDLE, SetStdHandle};
    let file = std::fs::OpenOptions::new()
        .write(true)
        .open("CONOUT$")
        .ok()?;
    unsafe {
        SetStdHandle(STD_OUTPUT_HANDLE, file.as_raw_handle());
    }
    Some(file)
}
