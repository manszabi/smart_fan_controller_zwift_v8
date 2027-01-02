use crate::{
    config::{Role, Settings, Source},
    control::Reading,
    log,
};
use anyhow::{Context, Result, bail, ensure};
use prost::Message;
use reqwest::{Client, RequestBuilder, Response, StatusCode};
use serde::Deserialize;
use serde_json::Value;
use std::{sync::Arc, time::Duration};
use tokio::{
    net::UdpSocket,
    sync::mpsc,
    time::{Instant, sleep},
};
const TOKEN: &str = "https://secure.zwift.com/auth/realms/zwift/protocol/openid-connect/token";
const BASE: &str = "https://us-or-rly101.zwift.com";

fn select(cfg: &Settings, r: Reading) -> Reading {
    let active = |role| cfg.datasource.source(role) == Some(Source::Zwiftudp);
    Reading {
        power: r.power.filter(|_| active(Role::Power)),
        hr: r.hr.filter(|_| active(Role::Hr)),
    }
}
pub fn parse(b: &[u8]) -> Option<Reading> {
    let obj: Value = serde_json::from_slice(b).ok()?;
    let fields = obj.as_object()?;
    let value = |k: &str| fields.get(k).and_then(Value::as_f64);
    let r = Reading {
        power: value("power"),
        hr: value("heartrate"),
    };
    (r != Reading::default()).then_some(r)
}
pub async fn receive(
    cfg: Arc<Settings>,
    socket: UdpSocket,
    tx: mpsc::Sender<Reading>,
) -> Result<()> {
    let mut buf = [0; 65536];
    loop {
        let n = socket.recv(&mut buf).await?;
        if let Some(r) = parse(&buf[..n]) {
            tx.send(select(&cfg, r)).await?
        }
    }
}
#[derive(Message)]
struct Player {
    #[prost(uint64, tag = "1")]
    id: u64,
    #[prost(uint64, tag = "6")]
    speed: u64,
    #[prost(uint64, tag = "9")]
    cadence: u64,
    #[prost(uint64, tag = "11")]
    hr: u64,
    #[prost(uint64, tag = "12")]
    power: u64,
}
fn decode(b: &[u8], rider: u64) -> Result<Reading> {
    let player = Player::decode(b)?;
    ensure!(
        player.id != 0 && player.id == rider,
        "Hibás Zwift kerékpáros-azonosító"
    );
    Ok(Reading {
        power: Some(player.power as f64),
        hr: Some(player.hr as f64),
    })
}
#[derive(Deserialize, Default)]
struct Tokens {
    access_token: String,
    #[serde(default)]
    refresh_token: String,
    #[serde(default)]
    expires_in: Option<u32>,
}
#[derive(Default)]
struct Session {
    client: Client,
    tokens: Tokens,
    expires: Option<Instant>,
    rider: Option<u64>,
    world: Option<u64>,
    retry: u64,
    denied: bool,
    stale: Option<u64>,
}
fn id(v: &Value) -> Option<u64> {
    v.as_u64()
        .or_else(|| v.as_str()?.parse().ok())
        .filter(|&n| n > 0)
}
fn world(v: &Value) -> Option<u64> {
    id(&v["worldId"]).or_else(|| id(&v["world_id"]))
}
impl Session {
    async fn request(&mut self, req: RequestBuilder, login: bool) -> Result<Response> {
        let res = req.send().await?;
        let code = res.status();
        if code == StatusCode::TOO_MANY_REQUESTS {
            self.retry = res
                .headers()
                .get("retry-after")
                .and_then(|v| v.to_str().ok()?.parse().ok())
                .unwrap_or(60)
                .clamp(3, 86400);
        } else if login && matches!(code.as_u16(), 400 | 401 | 403) {
            self.denied = self.tokens.refresh_token.is_empty();
            self.tokens = Tokens::default();
        } else if code == StatusCode::UNAUTHORIZED {
            self.expires = None;
        }
        if !code.is_success() && (code != StatusCode::NOT_FOUND || login) {
            bail!("Zwift HTTP {code}")
        }
        Ok(res)
    }
    async fn login(&mut self, user: &str, password: &str) -> Result<()> {
        let mut fields = vec![("client_id", "Zwift_Mobile_Link")];
        if self.tokens.refresh_token.is_empty() {
            fields.extend([
                ("grant_type", "password"),
                ("username", user),
                ("password", password),
            ]);
        } else {
            fields.extend([
                ("grant_type", "refresh_token"),
                ("refresh_token", self.tokens.refresh_token.as_str()),
            ]);
        }
        let req = self.client.post(TOKEN).form(&fields);
        let tokens: Tokens = self.request(req, true).await?.json().await?;
        ensure!(!tokens.access_token.is_empty(), "Üres Zwift token");
        self.expires = Some(
            Instant::now()
                + Duration::from_secs(
                    tokens.expires_in.unwrap_or(3600).saturating_sub(30).max(1) as u64
                ),
        );
        self.tokens = tokens;
        Ok(())
    }
    fn get(&self, path: &str) -> RequestBuilder {
        self.client
            .get(format!("{BASE}{path}"))
            .header("Zwift-Api-Version", "2.6")
            .bearer_auth(&self.tokens.access_token)
    }
    async fn json(&mut self, path: &str) -> Result<Value> {
        let req = self.get(path).header("Accept", "application/json");
        let res = self.request(req, false).await?;
        if res.status() == StatusCode::NOT_FOUND {
            return Ok(Value::Null);
        }
        Ok(res.json().await.unwrap_or_default())
    }
    async fn poll(&mut self, user: &str, password: &str) -> Result<Option<Reading>> {
        if self.expires.is_none_or(|t| Instant::now() >= t) {
            self.login(user, password).await?;
        }
        let rider = match self.rider {
            Some(n) => n,
            None => {
                let n = id(&self.json("/api/profiles/me").await?["id"])
                    .context("Nincs Zwift profil")?;
                self.rider = Some(n);
                n
            }
        };
        if self.world.is_none() {
            if let Some(stale) = self.stale.take() {
                self.world = world(&self.json(&format!("/api/profiles/{rider}")).await?)
                    .filter(|&n| n != stale);
            }
            if self.world.is_none() {
                let activities = self
                    .json(&format!("/api/profiles/{rider}/activities?limit=1"))
                    .await?;
                self.world = world(&activities[0]);
                if self.world.is_none() {
                    self.world = world(&self.json(&format!("/api/profiles/{rider}")).await?);
                }
            }
        }
        let Some(w) = self.world else { return Ok(None) };
        let res = self
            .request(
                self.get(&format!("/relay/worlds/{w}/players/{rider}")),
                false,
            )
            .await?;
        if res.status() == StatusCode::NOT_FOUND || res.status() == StatusCode::NO_CONTENT {
            self.stale = self.world.take();
            return Ok(None);
        }
        let data = res.bytes().await?;
        if data.is_empty() {
            self.stale = self.world.take();
            return Ok(None);
        }
        decode(&data, rider).map(Some)
    }
}
pub fn credentials(cfg: &Settings) -> Option<(String, String)> {
    let user = std::env::var("ZWIFT_USERNAME").unwrap_or_else(|_| cfg.zwift_api.username.clone());
    if user.trim().is_empty() {
        return None;
    }
    let pass = std::env::var("ZWIFT_PASSWORD").unwrap_or_else(|_| cfg.zwift_api.password.clone());
    #[cfg(windows)]
    let pass = if pass.is_empty() {
        crate::windows::password(&user).unwrap_or_default()
    } else {
        pass
    };
    (!pass.is_empty()).then_some((user.trim().to_owned(), pass))
}
pub async fn api(
    cfg: Arc<Settings>,
    tx: mpsc::Sender<Reading>,
    (user, pass): (String, String),
) -> Result<()> {
    let mut s = Session {
        client: Client::builder()
            .timeout(Duration::from_secs(10))
            .redirect(reqwest::redirect::Policy::none())
            .build()?,
        ..Default::default()
    };
    let interval = Duration::from_secs_f64(cfg.zwift_api.poll_interval.max(3.));
    let mut backoff = 3;
    while !tx.is_closed() {
        let start = Instant::now();
        match s.poll(&user, &pass).await {
            Ok(data) => {
                if let Some(r) = data {
                    tx.send(select(&cfg, r)).await?;
                }
                backoff = 3;
                sleep(interval.saturating_sub(start.elapsed())).await;
            }
            Err(e) => {
                if s.denied {
                    bail!("A Zwift elutasította a bejelentkezést. Ellenőrizd a fiókadataidat.")
                }
                let delay = backoff
                    .max(std::mem::take(&mut s.retry))
                    .max(interval.as_secs());
                log(&format!("Zwift • {e}, következő kísérlet {delay} s múlva"));
                sleep(Duration::from_secs(delay)).await;
                backoff = (backoff * 2).min(300);
            }
        }
    }
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn udp() {
        assert_eq!(
            parse(br#"{"power":true,"heartrate":145}"#),
            Some(Reading::single(Role::Hr, 145.))
        );
        assert_eq!(parse(b"[]"), None);
        assert!(parse(b"{").is_none());
    }
    #[test]
    fn player() {
        let b = [8, 42, 88, 150, 1, 96, 200, 1];
        assert_eq!(decode(&b, 42).unwrap().power, Some(200.));
        assert!(decode(&b, 41).is_err());
        assert!(decode(&b[..7], 42).is_err());
        assert!(decode(&[8, 42, 98, 0], 42).is_err());
    }
}
