//! Keep the UDP receiver alive independently of login failures and API restarts.
use crate::{config::Settings, log, zwift};
use anyhow::Result;
use std::{
    path::Path,
    process::{Child, Command, Stdio},
    sync::Arc,
    time::Duration,
};
use tokio::time::sleep;

struct Monitor(Child);
impl Drop for Monitor {
    fn drop(&mut self) {
        if let Ok(None) = self.0.try_wait() {
            let _ = self.0.kill();
        }
        let _ = self.0.wait();
    }
}

pub fn active() -> bool {
    #[cfg(windows)]
    {
        crate::windows::running("ZwiftApp.exe").unwrap_or(true)
    }
    #[cfg(not(windows))]
    {
        true
    }
}

pub async fn supervise(path: std::path::PathBuf, separate: bool) -> Result<()> {
    loop {
        let mut cmd = Command::new(std::env::current_exe()?);
        cmd.arg("--zwift-helper")
            .arg("--settings")
            .arg(&path)
            .stdin(Stdio::piped());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            if separate {
                cmd.creation_flags(0x10);
            }
        }
        #[cfg(not(windows))]
        let _ = separate;
        let mut proc = Monitor(cmd.spawn()?);
        let code = loop {
            sleep(Duration::from_secs(10)).await;
            if let Some(status) = proc.0.try_wait()? {
                break status.code();
            }
        };
        match code {
            Some(0) => {
                while !active() {
                    sleep(Duration::from_secs(10)).await
                }
            }
            Some(75) => {}
            _ => {
                log("A Zwift segédprogram leállt. Az UDP-bemenet aktív marad.");
                return Ok(());
            }
        }
    }
}

pub async fn run(cfg: Arc<Settings>, path: &Path) -> Result<()> {
    // EOF on the parent-owned pipe also handles abrupt controller termination.
    let (done, closed) = tokio::sync::oneshot::channel();
    std::thread::spawn(move || {
        let _ = std::io::copy(&mut std::io::stdin(), &mut std::io::sink());
        let _ = done.send(());
    });
    let auth = zwift::credentials(&cfg);
    let Some(auth) = auth else {
        anyhow::bail!("Hiányzó Zwift bejelentkezési adatok")
    };
    tokio::select! {
        _=closed=>Ok(()),
        _=tokio::signal::ctrl_c()=>std::process::exit(130),
        result=zwift::api(cfg,auth,path)=>result,
    }
}
