use crate::{
    config::{Fan, Role, Sensor},
    control::Reading,
    log,
};
use anyhow::{Context, Result, bail};
use btleplug::{
    api::{
        Central, Characteristic, Manager as _, Peripheral as _, ScanFilter, ValueNotification,
        WriteType,
    },
    platform::{Manager, Peripheral},
};
use futures::{Stream, StreamExt};
use std::{pin::Pin, sync::Arc, time::Duration};
use tokio::{
    sync::{mpsc, watch},
    time::{Instant, sleep, timeout},
};
use uuid::Uuid;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Target {
    Waiting,
    Level(u8),
    Stop,
}

#[derive(Default, Clone, Copy, PartialEq, Eq)]
pub struct FanStatus {
    pub online: bool,
    pub pin_failed: bool,
    pub writes: u64,
}

type Notifications = Pin<Box<dyn Stream<Item = ValueNotification> + Send>>;
struct Link {
    device: Peripheral,
    ch: Characteristic,
    events: Notifications,
    limit: Duration,
}
impl FanIo for Link {
    async fn connected(&mut self) -> Result<bool> {
        Ok(timeout(self.limit, self.device.is_connected()).await??)
    }

    async fn write(&mut self, data: &str) -> Result<()> {
        timeout(
            self.limit,
            self.device
                .write(&self.ch, data.as_bytes(), WriteType::WithResponse),
        )
        .await??;
        Ok(())
    }
    async fn reply(&mut self) -> Result<Vec<u8>> {
        while let Some(n) = self.events.next().await {
            if n.uuid == self.ch.uuid {
                return Ok(n.value);
            }
        }
        bail!("BLE kapcsolat lezárult")
    }
}
impl Link {
    async fn close(&mut self) {
        let _ = timeout(Duration::from_secs(3), self.device.disconnect()).await;
    }
}
trait FanIo {
    async fn write(&mut self, data: &str) -> Result<()>;
    async fn reply(&mut self) -> Result<Vec<u8>>;
    async fn connected(&mut self) -> Result<bool>;
    async fn off(&mut self) -> Result<()> {
        let budget = Duration::from_millis(1750);
        let roller = timeout(budget, self.write("ROLLER:0")).await;
        let level = timeout(budget, self.write("LEVEL:0")).await;
        if !matches!(roller, Ok(Ok(()))) && !matches!(level, Ok(Ok(()))) {
            bail!("Mindkét leállítási parancs sikertelen")
        }
        timeout(Duration::from_millis(500), async {
            while self.reply().await? != b"ROLLER_OFF" {}
            Ok::<_, anyhow::Error>(())
        })
        .await
        .context("Nem érkezett ROLLER_OFF visszajelzés")??;
        log("ESP32 • ROLLER_OFF visszaigazolva");
        Ok(())
    }
}
async fn find(name: Option<&str>, service: Uuid, scan: Duration) -> Result<Peripheral> {
    let manager = Manager::new().await?;
    let adapter = manager
        .adapters()
        .await?
        .into_iter()
        .next()
        .context("Nincs Bluetooth adapter")?;
    adapter.start_scan(ScanFilter::default()).await?;
    let result = timeout(scan, async {
        loop {
            for p in adapter.peripherals().await? {
                if let Ok(Some(props)) = p.properties().await {
                    let matches = match name.filter(|s| !s.is_empty()) {
                        Some(n) => props.local_name.as_deref() == Some(n),
                        None => props.services.contains(&service),
                    };
                    if matches {
                        log(&format!(
                            "BLE • {} ({})",
                            props.local_name.unwrap_or_default(),
                            p.address()
                        ));
                        return Ok::<_, anyhow::Error>(p);
                    }
                }
            }
            sleep(Duration::from_millis(350)).await;
        }
    })
    .await;
    let _ = adapter.stop_scan().await;
    result.context("BLE eszköz nem található")?
}
async fn open(
    name: Option<&str>,
    service: Uuid,
    id: Uuid,
    scan: Duration,
    connect: Duration,
    limit: Duration,
) -> Result<Link> {
    let device = find(name, service, scan).await?;
    let setup = timeout(connect, async {
        if !device.is_connected().await? {
            device.connect().await?;
        }
        device.discover_services().await?;
        let ch = device
            .characteristics()
            .into_iter()
            .find(|c| c.uuid == id && c.service_uuid == service)
            .context("Hiányzó GATT karakterisztika")?;
        let events = device.notifications().await?;
        device.subscribe(&ch).await?;
        Ok::<_, anyhow::Error>((ch, events))
    })
    .await
    .context("BLE kapcsolódási időtúllépés")
    .and_then(|v| v);
    match setup {
        Ok((ch, events)) => Ok(Link {
            device,
            ch,
            events,
            limit,
        }),
        Err(e) => {
            let _ = timeout(limit, device.disconnect()).await;
            Err(e)
        }
    }
}

#[derive(Debug, PartialEq)]
enum Auth {
    Ok,
    Locked,
    Rejected,
    Unknown,
}
fn auth(reply: &[u8]) -> Auth {
    match reply {
        b"AUTH_OK" => Auth::Ok,
        b"AUTH_LOCKED" => Auth::Locked,
        b"AUTH_REQUIRED" | b"AUTH_FAIL" => Auth::Rejected,
        _ => Auth::Unknown,
    }
}
async fn authenticate(link: &mut impl FanIo, fan: &Fan) -> Result<Auth> {
    if let Some(pin) = fan.pin_code.as_deref().filter(|v| !v.is_empty()) {
        link.write(&format!("AUTH:{pin}")).await?;
        return Ok(auth(
            &timeout(Duration::from_secs(fan.command_timeout), link.reply()).await??,
        ));
    }
    Ok(Auth::Ok)
}
#[derive(Debug)]
struct PinRejected;
impl std::fmt::Display for PinRejected {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("Az ESP32 elutasította a hitelesítést. Ellenőrizd a PIN-t.")
    }
}
impl std::error::Error for PinRejected {}

async fn drive(
    link: &mut impl FanIo,
    rx: &mut watch::Receiver<Target>,
    connected: &watch::Sender<FanStatus>,
) -> Result<()> {
    if *rx.borrow() == Target::Stop {
        return Ok(());
    }
    link.write("ROLLER:1").await?;
    connected.send_modify(|s| s.online = true);
    let mut last = None;
    loop {
        let target = *rx.borrow_and_update();
        if target == Target::Stop {
            return Ok(());
        }
        if let Target::Level(n) = target
            && last != Some(n)
        {
            link.write(&format!("LEVEL:{n}")).await?;

            log(&format!("BLE • LEVEL:{n} elküldve"));
            connected.send_modify(|s| s.writes += 1);
            last = Some(n);
        }
        tokio::select! {
            changed=rx.changed()=>if changed.is_err(){return Ok(())},
            reply=link.reply()=>if matches!(auth(&reply?),Auth::Rejected|Auth::Locked){return Err(PinRejected.into())},
            _=sleep(Duration::from_secs(2))=>if !link.connected().await?{bail!("A ventilátor kapcsolata megszakadt")}
        }
    }
}

pub async fn fan(
    cfg: Arc<crate::Settings>,
    mut rx: watch::Receiver<Target>,
    connected: watch::Sender<FanStatus>,
) -> Result<()> {
    let f = &cfg.ble_fan;
    let sec = Duration::from_secs;
    let mut attempts = 0u32;
    while *rx.borrow() != Target::Stop {
        let mut wait = sec(f.reconnect_interval);
        let result = tokio::select! {
            _=rx.wait_for(|n|*n==Target::Stop)=>break,
            link=open(f.device_name.as_deref(),f.service_uuid.parse()?,f.characteristic_uuid.parse()?,sec(f.scan_timeout),sec(f.connection_timeout),sec(f.command_timeout))=>link,
        };
        match result {
            Err(e) => log(&format!("Ventilátor • {e}")),
            Ok(mut link) => match tokio::select! {
                _=async {let _=rx.wait_for(|n|*n==Target::Stop).await;}=>{link.close().await; return Ok(())},
                result=authenticate(&mut link, f)=>result
            } {
                Ok(Auth::Ok) => {
                    let mut stop = rx.clone();
                    let driven = tokio::select! {
                        result=drive(&mut link, &mut rx, &connected)=>result,
                        _=stop.wait_for(|v|*v==Target::Stop)=>Ok(()),
                    };
                    let online = connected.borrow().online;
                    connected.send_modify(|s| s.online = false);
                    if online {
                        attempts = 0;
                    }
                    if driven.is_ok() || *rx.borrow() == Target::Stop {
                        if let Err(e) = link.off().await {
                            log(&format!("Ellenőrizd a ventilátort • {e}"))
                        }
                        link.close().await;
                        return Ok(());
                    }
                    link.close().await;
                    if let Err(e) = driven {
                        log(&format!("Ventilátor • {e}"));
                        if e.is::<PinRejected>() {
                            connected.send_modify(|s| s.pin_failed = true);
                            return Ok(());
                        }
                    }
                }
                Ok(Auth::Rejected) => {
                    connected.send_modify(|s| s.pin_failed = true);
                    link.close().await;
                    log("Hiányzó vagy hibás BLE PIN. A szenzorok tovább működnek.");
                    return Ok(());
                }
                Ok(Auth::Locked) => {
                    wait = sec(60);
                    link.close().await;
                    log("BLE zárolás, várakozás 60 s");
                }
                _ => {
                    link.close().await;
                    log("Nincs érvényes AUTH_OK válasz");
                }
            },
        }
        attempts = attempts.saturating_add(1);
        if attempts > f.max_retries {
            attempts = 1;
            wait = wait.max(sec(f.reconnect_interval + 30));
            log("BLE ventilátor • elérte a próbálkozási határt, szünet")
        }
        tokio::select! {_=rx.wait_for(|n|*n==Target::Stop)=>break,_=sleep(wait)=>{}}
    }
    log("Nincs aktív BLE kapcsolat. Ellenőrizd a ventilátor állapotát.");
    Ok(())
}

fn measurement(role: Role, b: &[u8]) -> Option<f64> {
    Some(match role {
        Role::Power => i16::from_le_bytes(b.get(2..4)?.try_into().ok()?) as f64,
        Role::Hr if b.first()? & 1 == 0 => *b.get(1)? as f64,
        Role::Hr => u16::from_le_bytes(b.get(1..3)?.try_into().ok()?) as f64,
    })
}
pub async fn sensor(role: Role, cfg: Sensor, tx: mpsc::Sender<Reading>) {
    let (svc, ch) = match role {
        Role::Power => (0x1818, 0x2a63),
        Role::Hr => (0x180d, 0x2a37),
    };
    let uuid = |n: u128| Uuid::from_u128((n << 96) | 0x0000_1000_8000_0080_5f9b_34fb);
    let mut attempts = 0u32;
    loop {
        match open(
            cfg.name.as_deref(),
            uuid(svc),
            uuid(ch),
            cfg.scan,
            Duration::from_secs(15),
            Duration::from_secs(3),
        )
        .await
        {
            Ok(mut link) => {
                attempts = 0;
                let mut last = Instant::now();
                while let Ok(Ok(data)) = timeout(
                    Duration::from_secs_f64(cfg.window.timeout.max(10.)),
                    link.reply(),
                )
                .await
                {
                    if let Some(v) = measurement(role, &data) {
                        attempts = 0;
                        last = Instant::now();
                        if tx.send(Reading::single(role, v)).await.is_err() {
                            break;
                        }
                    } else if last.elapsed().as_secs() > 30 {
                        break;
                    }
                }
                link.close().await;
            }
            Err(e) => {
                attempts += 1;
                log(&format!("BLE {role:?} • {e}"))
            }
        }
        if tx.is_closed() {
            break;
        }
        if attempts >= cfg.retries {
            attempts = 0;
            sleep(Duration::from_secs(30)).await;
            log(&format!("BLE {role:?} • ismételt keresés"))
        } else {
            sleep(cfg.reconnect).await;
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ble_values() {
        assert_eq!(measurement(Role::Power, &[0, 0, 254, 255]), Some(-2.));
        assert_eq!(measurement(Role::Hr, &[0, 167]), Some(167.));
        assert_eq!(measurement(Role::Hr, &[1, 2, 1]), Some(258.));
        assert_eq!(measurement(Role::Hr, &[1, 2]), None);
    }
    #[test]
    fn only_explicit_ok() {
        assert_eq!(auth(b"AUTH_OK"), Auth::Ok);
        assert_eq!(auth(b"AUTH_FAILED"), Auth::Unknown);
        assert_eq!(auth(b"AUTH_REQUIRED"), Auth::Rejected);
    }

    struct Fake {
        tx: watch::Sender<Target>,
        messages: Vec<String>,
        ack: Vec<u8>,
    }
    impl FanIo for Fake {
        async fn connected(&mut self) -> Result<bool> {
            Ok(true)
        }
        async fn reply(&mut self) -> Result<Vec<u8>> {
            if self.ack.is_empty() {
                return std::future::pending().await;
            }
            Ok(std::mem::take(&mut self.ack))
        }
        async fn write(&mut self, s: &str) -> Result<()> {
            self.messages.push(s.to_string());
            match s {
                "LEVEL:2" => {
                    self.tx.send_replace(Target::Stop);
                }
                "ROLLER:0" => self.ack = b"ROLLER_OFF".to_vec(),
                _ => {}
            }
            Ok(())
        }
    }
    #[tokio::test]
    async fn protocol() {
        let cfg = crate::Settings::parse("{}").unwrap();
        let (tx, mut rx) = watch::channel(Target::Level(2));
        let (status, _) = watch::channel(FanStatus::default());
        let mut device = Fake {
            tx,
            messages: vec![],
            ack: b"AUTH_OK".to_vec(),
        };
        assert_eq!(
            authenticate(&mut device, &cfg.ble_fan).await.unwrap(),
            Auth::Ok
        );
        timeout(Duration::from_secs(1), drive(&mut device, &mut rx, &status))
            .await
            .unwrap()
            .unwrap();
        device.off().await.unwrap();
        assert_eq!(
            device.messages,
            ["AUTH:123456", "ROLLER:1", "LEVEL:2", "ROLLER:0", "LEVEL:0"]
        );
    }

    #[tokio::test]
    async fn waiting_fan() {
        let (tx, mut rx) = watch::channel(Target::Waiting);
        let (status, mut online) = watch::channel(FanStatus::default());
        let mut device = Fake {
            tx: tx.clone(),
            messages: vec![],
            ack: vec![],
        };
        let stop = async {
            online.changed().await.unwrap();
            tx.send_replace(Target::Stop);
        };
        timeout(Duration::from_secs(1), async {
            let (r, ()) = tokio::join!(drive(&mut device, &mut rx, &status), stop);
            r.unwrap();
        })
        .await
        .unwrap();
        device.off().await.unwrap();
        assert_eq!(device.messages, ["ROLLER:1", "ROLLER:0", "LEVEL:0"]);
    }
}
