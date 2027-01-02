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
    fn limit(&self) -> Duration {
        self.limit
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
    fn limit(&self) -> Duration;
    async fn write(&mut self, data: &str) -> Result<()>;
    async fn reply(&mut self) -> Result<Vec<u8>>;
    async fn connected(&mut self) -> Result<bool>;
    async fn off(&mut self) -> Result<()> {
        let roller = self.write("ROLLER:0").await;
        let level = self.write("LEVEL:0").await;
        if roller.is_err() && level.is_err() {
            bail!("Mindkét leállítási parancs sikertelen")
        }
        timeout(self.limit(), async {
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
        return Ok(auth(&timeout(link.limit(), link.reply()).await??));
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
    rx: &mut watch::Receiver<Option<u8>>,
    connected: &watch::Sender<bool>,
) -> Result<()> {
    if rx.borrow().is_none() {
        return Ok(());
    }
    link.write("ROLLER:1").await?;
    let mut last = None;
    loop {
        let Some(n) = *rx.borrow_and_update() else {
            return Ok(());
        };
        if last != Some(n) {
            link.write(&format!("LEVEL:{n}")).await?;
            connected.send_replace(true);
            log(&format!("BLE • LEVEL:{n} elküldve"));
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
    mut rx: watch::Receiver<Option<u8>>,
    connected: watch::Sender<bool>,
) -> Result<()> {
    let f = &cfg.ble_fan;
    let sec = Duration::from_secs;
    let mut attempts = 0u32;
    while rx.borrow().is_some() {
        let mut wait = sec(f.reconnect_interval);
        let result = tokio::select! {
            _=rx.wait_for(|n|n.is_none())=>break,
            link=open(f.device_name.as_deref(),f.service_uuid.parse()?,f.characteristic_uuid.parse()?,sec(f.scan_timeout),sec(f.connection_timeout),sec(f.command_timeout))=>link,
        };
        match result {
            Err(e) => log(&format!("Ventilátor • {e}")),
            Ok(mut link) => match authenticate(&mut link, f).await {
                Ok(Auth::Ok) => {
                    attempts = 0;
                    let driven = drive(&mut link, &mut rx, &connected).await;
                    connected.send_replace(false);
                    let off = link.off().await;
                    link.close().await;
                    if driven.is_ok() || rx.borrow().is_none() {
                        return off;
                    }
                    if let Err(e) = driven {
                        if e.is::<PinRejected>() {
                            return Err(e);
                        }
                        log(&format!("Ventilátor • {e}"));
                    }
                    if off.is_err() {
                        log("A leállítás nincs visszaigazolva, ellenőrizd a ventilátort.")
                    }
                }
                Ok(Auth::Rejected) => {
                    link.close().await;
                    bail!("Hiányzó vagy hibás BLE PIN")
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
        if attempts == f.max_retries {
            log("A ventilátor még nem elérhető. Folytatom a keresést.")
        }
        tokio::select! {_=rx.wait_for(|n|n.is_none())=>break,_=sleep(wait)=>{}}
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
            Err(e) => log(&format!("BLE {role:?} • {e}")),
        }
        if tx.is_closed() {
            break;
        }
        attempts = attempts.saturating_add(1);
        if attempts == cfg.retries {
            log(&format!("BLE {role:?} • ismételt keresés"))
        }
        sleep(cfg.reconnect).await;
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
        tx: watch::Sender<Option<u8>>,
        messages: Vec<String>,
        ack: Vec<u8>,
    }
    impl FanIo for Fake {
        fn limit(&self) -> Duration {
            Duration::from_secs(1)
        }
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
                    self.tx.send_replace(None);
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
        let (tx, mut rx) = watch::channel(Some(2));
        let (status, _) = watch::channel(false);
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
}
