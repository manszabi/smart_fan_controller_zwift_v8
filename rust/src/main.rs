mod ant;
mod ble;
mod config;
mod control;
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
    let file = opt.file.unwrap_or_else(|| {
        let here = PathBuf::from("settings.json");
        if here.exists() {
            return here;
        }
        std::env::current_exe()
            .unwrap_or_default()
            .with_file_name("settings.json")
    });
    let mut settings = if opt.demo {
        Settings::parse(config::DEFAULT)?
    } else {
        Settings::parse(&fs::read_to_string(&file).with_context(|| {
            format!(
                "{} nem olvasható. Másold a settings.example.json fájlt settings.json néven.",
                file.display()
            )
        })?)?
    };
    if opt.check {
        log("A beállítások érvényesek.");
        return Ok(());
    }
    if opt.demo {
        settings.global_settings.cooldown_seconds = 4;
    }
    let cfg = Arc::new(settings);
    let base = file.parent().unwrap_or(std::path::Path::new("."));
    if cfg.global_settings.logging && !opt.demo {
        let dir = base.join(
            cfg.global_settings
                .log_directory
                .as_deref()
                .unwrap_or("logs"),
        );
        if let Ok(f) = fs::create_dir_all(&dir).and_then(|_| {
            OpenOptions::new()
                .create(true)
                .append(true)
                .open(dir.join("smart-fan-rust.log"))
        }) {
            let _ = LOG.set(Mutex::new(f));
        } else {
            log("A naplófájl nem nyitható meg.")
        }
    }
    let mut ctrl = Controller::new(&cfg)?;
    let (tx, mut data) = mpsc::channel(64);
    let (commands, mut input) = mpsc::channel(32);
    let (level, rx) = watch::channel(Some(0u8));
    let (connected, status) = watch::channel(false);
    let (display, _view) = watch::channel((control::Display::default(), false));
    let mut sources = tokio::task::JoinSet::<Result<()>>::new();
    let ds = &cfg.datasource;
    if !opt.demo {
        if ds.uses(Source::Zwiftudp) {
            if let Some(auth) = zwift::credentials(&cfg).filter(|_| !opt.udp) {
                log("Zwift API • közvetlen kapcsolat");
                sources.spawn(zwift::api(cfg.clone(), tx.clone(), auth));
            } else {
                let socket =
                    tokio::net::UdpSocket::bind((ds.zwift_udp_host.as_str(), ds.zwift_udp_port))
                        .await?;
                log(&format!(
                    "Zwift UDP • {} • power / heartrate",
                    socket.local_addr()?
                ));
                sources.spawn(zwift::receive(cfg.clone(), socket, tx.clone()));
            }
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
    console(commands.clone());
    #[cfg(windows)]
    {
        if !opt.headless {
            windows::hud(
                cfg.hud.clone(),
                _view,
                commands.clone(),
                opt.dry,
                base.join("hud-state.json"),
            );
        }
        if !opt.dry && ds.uses(Source::Zwiftudp) {
            windows::watch_zwift(cfg.clone(), commands.clone());
        }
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
    let shutdown = tokio::signal::ctrl_c();
    tokio::pin!(shutdown);
    let result = loop {
        let mut r = Reading::default();
        tokio::select! {
            _=&mut shutdown=>break Ok(()),
            Some(cmd)=input.recv()=>match cmd{Command::Quit=>break Ok(()),_=>ctrl.command(cmd)},
            Some(reading)=data.recv()=>r=reading,
            Some(res)=sources.join_next()=>break res.unwrap_or_else(|e|Err(e.into())),
            _=tick.tick()=>{
                if fan.as_ref().is_some_and(|t|t.is_finished()){break Ok(())}
                let t=start.elapsed().as_secs();
                if opt.demo && t>=next_demo{r=demo(t);next_demo=t+1;}
            }
        }
        let d = ctrl.step(start.elapsed().as_secs_f64(), r);
        let state = (d, *status.borrow());
        if prev != Some(state) {
            if prev.is_none_or(|(old, _)| old.level != d.level) {
                level.send_replace(Some(d.level));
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
                } else if state.1 {
                    "BLE OK"
                } else {
                    "BLE ..."
                },
                d.countdown.map_or(String::new(), |n| format!("{n} s"))
            ));
            prev = Some(state);
        }
    };
    level.send_replace(None);
    sources.abort_all();
    if let Some(mut task) = fan.take() {
        let budget = Duration::from_secs(cfg.ble_fan.command_timeout * 6 + 5);
        timeout(budget, &mut task)
            .await
            .context("A BLE leállítás időtúllépése. Ellenőrizd a ventilátort!")???;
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
