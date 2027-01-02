mod ant;
mod ble;
mod config;
mod control;
mod helper;
mod settings;
#[cfg(windows)]
mod windows;
mod zwift;

use anyhow::{Context, Result, bail};
use config::{ROLES, Settings, Source};
use control::{Command, Controller, Reading};
use std::{
    fs::{self, File, OpenOptions},
    io::{BufRead, Write},
    path::PathBuf,
    sync::{Arc, Mutex, OnceLock},
    time::Duration,
};
use tokio::{
    sync::{mpsc, watch},
    time::{Instant, interval, timeout},
};

static LOG: OnceLock<Mutex<File>> = OnceLock::new();
fn log(s: &str) {
    let _ = writeln!(std::io::stdout(), "{s}");
    if let Some(file) = LOG.get() {
        let time = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs();
        if let Ok(mut f) = file.lock() {
            let _ = writeln!(f, "{time} {s}");
        }
    }
}
#[derive(Default)]
struct Options {
    file: Option<PathBuf>,
    demo: bool,
    dry: bool,
    headless: bool,
    udp: bool,
    check: bool,
    helper: bool,
}
fn options() -> Result<Options> {
    let mut opt = Options::default();
    let mut args = std::env::args_os().skip(1);
    while let Some(a) = args.next() {
        match a.to_str() {
            Some("--settings") => opt.file = Some(args.next().context("Hiányzó fájlnév")?.into()),
            Some("--demo") => {
                opt.demo = true;
                opt.dry = true;
            }
            Some("--dry-run") => opt.dry = true,
            Some("--headless") => opt.headless = true,
            Some("--udp-only") => opt.udp = true,
            Some("--zwift-helper") => opt.helper = true,
            Some("--check") => opt.check = true,
            Some("--help" | "-h") => {
                println!(
                    "smart-fan [--settings FILE] [--check] [--demo] [--dry-run] [--headless] [--udp-only]\nParancsok: 0–3, auto, quit"
                );
                std::process::exit(0)
            }
            _ => bail!("Ismeretlen kapcsoló. Használd a --help opciót."),
        }
    }
    Ok(opt)
}
fn console(tx: mpsc::Sender<Command>) {
    std::thread::spawn(move || {
        for line in std::io::stdin().lock().lines().map_while(Result::ok) {
            let cmd = match line.trim() {
                "auto" | "a" => Command::Auto,
                "quit" | "q" => Command::Quit,
                n => match n.parse::<u8>() {
                    Ok(v @ 0..=3) => Command::Manual(v),
                    _ => continue,
                },
            };
            if tx.blocking_send(cmd).is_err() {
                break;
            }
        }
    });
}
fn demo(t: u64) -> Reading {
    let (p, h) = [
        (0, 55),
        (85, 100),
        (155, 138),
        (270, 163),
        (110, 101),
        (0, 50),
    ][(t / 5 % 6) as usize];
    Reading {
        power: Some(p as f64),
        hr: Some(h as f64),
    }
}
async fn run() -> Result<()> {
    let opt = options()?;
    let file = match &opt.file {
        Some(path) => std::path::absolute(path)?,
        None => std::env::current_exe()?.with_file_name("settings.json"),
    };
    let mut settings = if opt.demo {
        Settings::parse(config::DEFAULT)?
    } else {
        settings::load(&file, opt.check)
            .with_context(|| format!("Beállítások: {}", file.display()))?
    };
    if opt.check {
        log("A beállítások érvényesek.");
        return Ok(());
    }
    if opt.demo {
        settings.global_settings.cooldown_seconds = 4;
    }
    #[cfg(windows)]
    let _console = if opt.helper && settings.zwift_api.separate_window {
        windows::worker_console()
    } else {
        None
    };
    let cfg = Arc::new(settings);
    let base = file.parent().unwrap_or(std::path::Path::new("."));
    if cfg.global_settings.logging && !opt.demo {
        let dir = base.join(cfg.global_settings.log_directory.as_deref().unwrap_or(""));
        if let Ok(f) = fs::create_dir_all(&dir).and_then(|_| {
            OpenOptions::new()
                .create(true)
                .append(true)
                .open(dir.join(if opt.helper {
                    "zwift_api_polling.log"
                } else {
                    "smart_fan_controller.log"
                }))
        }) {
            let _ = LOG.set(Mutex::new(f));
        } else {
            log("A naplófájl nem nyitható meg.")
        }
    }
    if opt.helper {
        return helper::run(cfg, &file).await;
    }
    let mut ctrl = Controller::new(&cfg)?;
    let (tx, mut data) = mpsc::channel(100);
    let (commands, mut input) = mpsc::channel(32);
    let (level, rx) = watch::channel(ble::Target::Waiting);
    let (connected, status) = watch::channel(ble::FanStatus::default());
    let (display, _view) = watch::channel((control::Display::default(), ble::FanStatus::default()));
    let mut sources = tokio::task::JoinSet::<Result<()>>::new();
    let ds = &cfg.datasource;
    if !opt.demo {
        if ds.uses(Source::Zwiftudp) {
            let udp_cfg = cfg.clone();
            let sender = tx.clone();
            let helper_path = (!opt.udp).then(|| file.clone());
            sources.spawn(zwift::receive(udp_cfg, helper_path, sender));
        }
        if ds.uses(Source::Antplus) {
            tokio::spawn(ant::run(cfg.clone(), tx.clone()));
        }
        for role in ROLES {
            if ds.source(role) == Some(Source::Ble) {
                tokio::spawn(ble::sensor(role, ds.sensor(role)?, tx.clone()));
            }
        }
    }
    #[cfg(windows)]
    let _guard = windows::console_close(commands.clone());
    console(commands.clone());
    #[cfg(windows)]
    let hud_done = (!opt.headless).then(|| {
        windows::hud(
            cfg.hud.clone(),
            [ds.power_source, ds.hr_source],
            _view,
            commands.clone(),
            opt.dry,
            file.clone(),
        )
    });
    #[cfg(windows)]
    if !opt.dry {
        windows::watch_zwift(cfg.clone(), commands.clone(), !opt.headless);
    }
    if opt.dry {
        log("SZIMULÁCIÓ • A ventilátor nem kap parancsot.")
    }
    log("Smart Fan • Rust | 0–3 kézi fokozat | auto | q kilépés (+ Enter)");
    let mut fan = if opt.dry {
        None
    } else {
        Some(tokio::spawn(ble::fan(cfg.clone(), rx, connected)))
    };
    let mut tick = interval(Duration::from_millis(200));
    let start = Instant::now();
    let mut next_demo = 0;
    let mut prev = None;
    let shutdown = shutdown_signal();
    tokio::pin!(shutdown);
    let result = loop {
        let mut r = Reading::default();
        tokio::select! {
            _=&mut shutdown=>break Ok(()),
            Some(cmd)=input.recv()=>match cmd{Command::Quit=>break Ok(()),_=>ctrl.command(cmd)},
            Some(reading)=data.recv()=>r=reading,
            Some(res)=sources.join_next()=>if let Err(e)=res.context("Adatforrás").and_then(|v|v){log(&format!("Adatforrás • {e}"))},
            _=tick.tick()=>{
                if fan.as_ref().is_some_and(|t|t.is_finished()) && let Some(task)=fan.take() && let Err(e)=task.await.context("BLE feladat").and_then(|v|v){log(&format!("BLE hiba • {e}"));}
                let t=start.elapsed().as_secs();
                if opt.demo && t>=next_demo{r=demo(t);next_demo=t+1;}
            }
        }
        let d = ctrl.step(start.elapsed().as_secs_f64(), r);
        let state = (d, *status.borrow());
        if prev != Some(state) {
            if d.decided && prev.is_none_or(|(old, _)| !old.decided || old.level != d.level) {
                level.send_replace(ble::Target::Level(d.level));
            }
            display.send_replace(state);
            let value = |v: Option<u16>| v.map_or("--".into(), |x| x.to_string());
            log(&format!(
                "{} W | {} bpm | LEVEL:{} | {} | {} {}",
                value(d.power),
                value(d.hr),
                d.level,
                if d.manual {
                    "KÉZI"
                } else if d.holding {
                    "JELKIESÉS"
                } else {
                    "AUTO"
                },
                if opt.dry {
                    "TESZT"
                } else if state.1.pin_failed {
                    "PIN FAIL"
                } else if state.1.online {
                    "BLE OK"
                } else {
                    "BLE ..."
                },
                d.countdown.map_or(String::new(), |n| format!("{n} s"))
            ));
            prev = Some(state);
        }
    };
    level.send_replace(ble::Target::Stop);
    sources.abort_all();
    drop(display);
    if let Some(mut task) = fan.take() {
        let budget = Duration::from_secs(5);
        timeout(budget, &mut task)
            .await
            .context("A BLE leállítás időtúllépése. Ellenőrizd a ventilátort!")???;
    }
    #[cfg(windows)]
    if let Some(done) = hud_done
        && timeout(Duration::from_secs(1), done).await.is_err()
    {
        log("HUD leállítási időtúllépés");
    }
    result
}
#[tokio::main]
async fn main() -> std::process::ExitCode {
    match run().await {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(e) => {
            log(&format!("Hiba • {e:#}"));
            std::process::ExitCode::FAILURE
        }
    }
}

async fn shutdown_signal() {
    #[cfg(unix)]
    if let Ok(mut term) = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
    {
        tokio::select! {_=tokio::signal::ctrl_c()=>(),_=term.recv()=>()}
        return;
    }
    let _ = tokio::signal::ctrl_c().await;
}
