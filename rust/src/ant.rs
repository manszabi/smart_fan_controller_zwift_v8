//! ANT USB2 / USB-m. One interface, one receive channel per sensor.
use crate::{
    config::{ROLES, Role, Settings, Source},
    control::Reading,
    log,
};
use anyhow::{Context, Result, bail};
use nusb::{Interface, transfer::RequestBuffer};
use std::{sync::Arc, time::Duration};
use tokio::{
    sync::mpsc,
    time::{Instant, sleep, timeout},
};

fn packet(id: u8, payload: &[u8]) -> Vec<u8> {
    let mut b = vec![0xa4, payload.len() as u8, id];
    b.extend_from_slice(payload);
    b.push(b.iter().fold(0, |x, y| x ^ y));
    b
}
fn next(buf: &mut Vec<u8>) -> Option<Vec<u8>> {
    loop {
        let start = buf.iter().position(|&b| b == 0xa4).unwrap_or(buf.len());
        buf.drain(..start);
        let len = *buf.get(1)? as usize + 4;
        if buf.get(..len)?.iter().fold(0, |x, y| x ^ y) == 0 {
            let frame = buf[2..len - 1].to_vec();
            buf.drain(..len);
            return Some(frame);
        }
        buf.remove(0);
    }
}
#[derive(Default)]
struct Meter {
    crank: Option<(u8, u16, u16)>,
    event: Option<u8>,
    last: Option<f64>,
}
impl Meter {
    fn watts(&mut self, b: &[u8], now: f64) -> Option<u16> {
        if b.len() < 8 {
            return None;
        }
        let word = |i: usize| u16::from_le_bytes([b[i], b[i + 1]]);
        let watts = match b[0] {
            0x10 if self.event != Some(b[1]) => {
                self.event = Some(b[1]);
                Some(word(6))
            }
            0x12 if self.crank.is_none_or(|v| v.0 != b[1]) => {
                let (_, period, torque) = self.crank.replace((b[1], word(4), word(6)))?;
                let dt = word(4).wrapping_sub(period);
                (dt != 0).then(|| {
                    (128. * std::f64::consts::PI * word(6).wrapping_sub(torque) as f64 / dt as f64)
                        as u16
                })
            }
            0x10 | 0x12 => None,
            _ => return None,
        };
        if watts.is_some() {
            self.last = Some(now);
        } else if self.last.is_some_and(|t| now - t >= 3.) {
            self.last = Some(now - 2.);
            return Some(0);
        }
        watts
    }
}
struct Stick {
    iface: Interface,
    input: u8,
    output: u8,
}
impl Stick {
    fn connect() -> Result<Self> {
        let device = nusb::list_devices()?
            .find(|d| d.vendor_id() == 0x0fcf && matches!(d.product_id(), 0x1008 | 0x1009))
            .context("ANT+ USB2/USB-m nem található")?
            .open()?;
        let iface = device.claim_interface(0)?;
        let endpoint = |input: bool| {
            iface
                .descriptors()
                .find_map(|d| {
                    d.endpoints()
                        .find(|e| (e.address() & 128 != 0) == input)
                        .map(|e| e.address())
                })
                .context("Hiányzó USB végpont")
        };
        Ok(Self {
            input: endpoint(true)?,
            output: endpoint(false)?,
            iface,
        })
    }
    async fn send(&self, id: u8, data: &[u8]) -> Result<()> {
        timeout(
            Duration::from_secs(2),
            self.iface.bulk_out(self.output, packet(id, data)),
        )
        .await?
        .status?;
        Ok(())
    }
}
async fn session(cfg: &Settings, tx: &mpsc::Sender<Reading>, received: &mut bool) -> Result<()> {
    let stick = tokio::task::spawn_blocking(Stick::connect).await??;
    stick.send(0x4a, &[0]).await?;
    sleep(Duration::from_millis(650)).await;
    // Public ANT+ managed network, network number 0.
    stick
        .send(0x46, &[0, 0xb9, 0xa5, 0x21, 0xfb, 0xbd, 0x72, 0xc3, 0x45])
        .await?;
    for role in ROLES {
        if cfg.datasource.source(role) != Some(Source::Antplus) {
            continue;
        }
        let [lo, hi] = cfg.datasource.sensor(role)?.ant_id.to_le_bytes();
        let (ch, profile, period) = match role {
            Role::Power => (0, 11, 8182u16),
            Role::Hr => (1, 120, 8070u16),
        };
        let [a, b] = period.to_le_bytes();
        for (msg, data) in [
            (0x42, vec![ch, 0, 0]),
            (0x51, vec![ch, lo, hi, profile, 0]),
            (0x43, vec![ch, a, b]),
            (0x45, vec![ch, 57]),
            (0x44, vec![ch, 255]),
            (0x4b, vec![ch]),
        ] {
            sleep(Duration::from_millis(50)).await;
            stick.send(msg, &data).await?;
        }
    }
    log("ANT+ • keresés");
    let start = Instant::now();
    let mut deadline = start + Duration::from_secs(60);
    let mut buf = vec![];
    let mut meter = Meter::default();
    let mut seen = [false; 2];
    loop {
        let data = tokio::time::timeout_at(
            deadline,
            stick.iface.bulk_in(stick.input, RequestBuffer::new(512)),
        )
        .await
        .context("ANT+ időtúllépés")?
        .into_result()?;
        buf.extend(data);
        while let Some(frame) = next(&mut buf) {
            match &frame[..] {
                [0x40, _, msg, code, ..]
                    if (*msg != 1 && *code != 0) || (*msg == 1 && matches!(*code, 1 | 7)) =>
                {
                    bail!("ANT+ válasz {msg:02x}/{code:02x}")
                }
                [0x51, ch, lo, hi, ..] => log(&format!(
                    "ANT+ • {ch}. csatorna, azonosító {}",
                    u16::from_le_bytes([*lo, *hi])
                )),
                [0x4e | 0x4f, ch, page @ ..] if *ch <= 1 && page.len() >= 8 => {
                    let index = *ch as usize;
                    let role = ROLES[index];
                    if cfg.datasource.source(role) != Some(Source::Antplus) {
                        continue;
                    }
                    *received = true;
                    deadline = Instant::now() + Duration::from_secs(30);
                    if !seen[index] {
                        seen[index] = true;
                        stick.send(0x4d, &[*ch, 0x51]).await?;
                    }
                    let value = match role {
                        Role::Power => meter.watts(page, start.elapsed().as_secs_f64()),
                        Role::Hr => Some(page[7] as u16),
                    };
                    if let Some(v) = value {
                        tx.send(Reading::single(role, v.into())).await?;
                    }
                }
                _ => {}
            }
        }
    }
}
pub async fn run(cfg: Arc<Settings>, tx: mpsc::Sender<Reading>) {
    let (delay, limit) = cfg.datasource.ant_retry();
    let mut failures = 0;
    sleep(Duration::from_millis(500)).await;
    while !tx.is_closed() {
        let mut received = false;
        if let Err(e) = session(&cfg, &tx, &mut received).await {
            log(&format!("ANT+ • {e}"))
        }
        failures = if received { 0 } else { failures + 1 };
        if failures >= limit {
            failures = 0;
            sleep(Duration::from_secs(30)).await;
        }
        sleep(delay).await;
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn frames() {
        let mut b = vec![0, 0xa4, 0, 1, 1];
        b.extend(packet(0x4e, &[1, 2]));
        let end = b.pop().unwrap();
        assert_eq!(next(&mut b), None);
        b.push(end);
        assert_eq!(next(&mut b), Some(vec![0x4e, 1, 2]));
    }
    #[test]
    fn coasting_and_wrap() {
        let mut m = Meter::default();
        let p = [16, 1, 0, 0, 0, 0, 44, 1];
        assert_eq!(m.watts(&p, 0.), Some(300));
        assert_eq!(m.watts(&p, 2.), None);
        assert_eq!(m.watts(&p, 3.), Some(0));
        m.watts(&[18, 255, 0, 0, 255, 255, 255, 255], 5.);
        assert_eq!(m.watts(&[18, 0, 0, 0, 127, 0, 63, 0], 6.), Some(201));
    }
}
