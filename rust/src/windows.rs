//! Native overlay. All GDI objects belong to the HUD thread.
#![allow(unsafe_op_in_unsafe_fn)]
use crate::{
    config::{Hud, Settings},
    control::{Command, Display},
    log,
};
use std::{
    mem::zeroed,
    path::PathBuf,
    ptr::{null, null_mut},
    sync::Arc,
    thread,
    time::Duration,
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
fn running(name: &str) -> Option<bool> {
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
        CloseHandle(h);
        Some(found)
    }
}
pub fn watch_zwift(cfg: Arc<Settings>, tx: mpsc::Sender<Command>) {
    thread::spawn(move || {
        let ds = &cfg.datasource;
        let mut seen = running("ZwiftApp.exe") == Some(true);
        if ds.zwift_auto_launch && !seen && running("ZwiftLauncher.exe") == Some(false) {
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
                if std::process::Command::new(p).spawn().is_ok() {
                    log("Zwift • kattints a Let's Go gombra.");
                } else {
                    log("A ZwiftLauncher nem indítható.")
                }
            }
        }
        while cfg.hud.close_at_zwiftapp_exe && !tx.is_closed() {
            thread::sleep(Duration::from_secs(3));
            match running("ZwiftApp.exe") {
                Some(true) => seen = true,
                Some(false) if seen => {
                    let _ = tx.blocking_send(Command::Quit);
                    break;
                }
                _ => {}
            }
        }
    });
}
const W: i32 = 390;
const H: i32 = 146;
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
unsafe fn draw(hwnd: HWND, d: Display, ok: bool, dry: bool) {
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
        "DEMO / DRY"
    } else if ok {
        "BLE ON"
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
        &format!(
            "Z{}  {}",
            d.level,
            d.countdown.map_or(String::new(), |n| format!("{n}s"))
        ),
        21,
    );
    for i in 0..5 {
        let x = 8 + i * 76;
        let active = if i == 0 {
            !d.manual
        } else {
            i - 1 == d.level as i32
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
    BitBlt(screen, 0, 0, W, H, dc, 0, 0, SRCCOPY);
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
unsafe extern "system" fn proc(h: HWND, m: u32, w: WPARAM, l: LPARAM) -> LRESULT {
    match m {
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
    mut view: watch::Receiver<(Display, bool)>,
    tx: mpsc::Sender<Command>,
    dry: bool,
    file: PathBuf,
) {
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
        if let Some(g) = cfg
            .window_geometry
            .as_object()
            .and_then(|m| m.values().next())
        {
            x = g["x"].as_i64().unwrap_or(50) as i32;
            y = g["y"].as_i64().unwrap_or(60) as i32;
        }
        if cfg.save_hud_settings
            && let Ok(data) = std::fs::read(&file)
            && let Ok((a, b, s, v)) = serde_json::from_slice::<(i32, i32, bool, f32)>(&data)
        {
            x = a;
            y = b;
            cfg.sound_enabled = s;
            cfg.sound_volume = v.clamp(0., 1.);
        }
        if MonitorFromPoint(POINT { x, y }, MONITOR_DEFAULTTONULL).is_null() {
            x = 50;
            y = 60;
        }
        let h = CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            class.as_ptr(),
            wide("Smart Fan • Rust").as_ptr(),
            WS_POPUP,
            x,
            y,
            W,
            H,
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
        let mut last = Display::default();
        sound(wav!("hud_startup"), &cfg);
        while GetMessageW(&mut msg, null_mut(), 0, 0) > 0 {
            let (d, ok) = *view.borrow_and_update();
            let x = msg.lParam as i16 as i32;
            let y = (msg.lParam >> 16) as i16 as i32;
            match msg.message {
                WM_TIMER => {
                    if view.has_changed().is_err() {
                        break;
                    }
                    draw(h, d, ok, dry);
                    if d.level != last.level || (d.holding && !last.holding) {
                        sound(
                            if d.holding {
                                wav!("sensor_dropout")
                            } else if d.level == 0 {
                                wav!("zone_standby")
                            } else if d.level > last.level {
                                wav!("zone_up")
                            } else {
                                wav!("zone_down")
                            },
                            &cfg,
                        );
                    }
                    last = d;
                }
                WM_LBUTTONDOWN if x >= 354 && y < 32 => break,
                WM_LBUTTONDOWN if (100..137).contains(&y) && (8..382).contains(&x) => {
                    let i = (x - 8) / 76;
                    if (x - 8) % 76 < 70 {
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
                    ]
                    .iter()
                    .enumerate()
                    {
                        AppendMenuW(menu, MF_STRING, i + 1, wide(label).as_ptr());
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
            if let Ok(b) = serde_json::to_vec(&(r.left, r.top, cfg.sound_enabled, cfg.sound_volume))
            {
                let _ = std::fs::write(file, b);
            }
        }
        DestroyWindow(h);
        sound(wav!("hud_shutdown"), &cfg);
        let _ = tx.blocking_send(Command::Quit);
    });
}
