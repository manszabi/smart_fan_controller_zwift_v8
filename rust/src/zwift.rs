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
// Prefer IPv4 for dual-stack names, matching the Python broadcaster.
async fn udp_address(ds: &crate::config::Inputs) -> Result<std::net::SocketAddr> {
    tokio::net::lookup_host((ds.zwift_udp_host.as_str(), ds.zwift_udp_port))
        .await?
        .min_by_key(|addr| addr.is_ipv6())
        .context("Érvénytelen UDP cím")
}

pub async fn receive(
    cfg: Arc<Settings>,
    helper_path: Option<std::path::PathBuf>,
    tx: mpsc::Sender<Reading>,
) -> Result<()> {
    let ds = &cfg.datasource;
    let mut delay = 0;
    let socket = loop {
        match async { Ok::<_, anyhow::Error>(UdpSocket::bind(udp_address(ds).await?).await?) }.await
        {
            Ok(socket) => break socket,
            Err(e) => {
                delay = (delay + 5).min(60);
                log(&format!("Zwift UDP • {e}. Újrapróbálkozás {delay}s múlva."));
                sleep(Duration::from_secs(delay)).await;
            }
        }
    };
    log(&format!("Zwift UDP • {}", socket.local_addr()?));
    let mut tasks = tokio::task::JoinSet::new();
    if let Some(path) = helper_path {
        let separate = cfg.zwift_api.separate_window;
        tasks.spawn(async move {
            if let Err(e) = crate::helper::supervise(path, separate).await {
                log(&format!("Zwift segédprogram • {e}"))
            }
        });
    }
    let mut buf = [0; 65536];
    loop {
        let n = socket.recv(&mut buf).await?;
        if let Some(r) = parse(&buf[..n]) {
            match tx.try_send(select(&cfg, r)) {
                Err(mpsc::error::TrySendError::Closed(_)) => return Ok(()),
                Ok(()) | Err(mpsc::error::TrySendError::Full(_)) => {}
            }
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
fn decode(b: &[u8], rider: u64) -> Result<Player> {
    let player = Player::decode(b)?;
    ensure!(
        player.id != 0 && player.id == rider,
        "Hibás Zwift kerékpáros-azonosító"
    );
    Ok(player)
}
impl Player {
    fn packet(&self, count: u64, now: f64) -> Value {
        serde_json::json!({"power":self.power,"heartrate":self.hr,
            "cadence":(self.cadence as f64 * 0.00006).round_ties_even() as u64,
            "speed_kmh":(self.speed as f64/100000.).round_ties_even()/10.,
            "rider_id":self.id,"last_update":now,"timestamp":now,"total_packets":count})
    }
}
#[derive(Default)]
struct Backoff {
    network: u32,
    limits: u32,
}
impl Backoff {
    fn delay(&mut self, retry: Option<u64>) -> u64 {
        if let Some(requested) = retry {
            let delay = (5 << self.limits.min(4)).min(60);
            self.limits = self.limits.saturating_add(1);
            return delay.max(requested.min(120));
        }
        self.network = self.network.saturating_add(1);
        (1 << self.network.min(5)).min(30)
    }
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
    retryable: bool,
    #[cfg(test)]
    fixture: Option<String>,
    client: Client,
    tokens: Tokens,
    expires: Option<Instant>,
    rider: Option<u64>,
    world: Option<u64>,
    retry: Option<u64>,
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
        self.retryable = true;
        let res = req.send().await?;
        let code = res.status();
        self.retryable = code.is_server_error() || code == StatusCode::TOO_MANY_REQUESTS;
        if code == StatusCode::TOO_MANY_REQUESTS {
            self.retry = Some(
                res.headers()
                    .get("retry-after")
                    .and_then(|v| v.to_str().ok()?.parse().ok())
                    .unwrap_or(0),
            );
        } else if login && matches!(code.as_u16(), 400 | 401 | 403) {
            self.denied = self.tokens.refresh_token.is_empty();
            self.tokens = Tokens::default();
        } else if code == StatusCode::UNAUTHORIZED {
            self.expires = None;
        }
        if !code.is_success() && (login || !matches!(code.as_u16(), 404 | 406)) {
            bail!("Zwift HTTP {code}")
        }
        Ok(res)
    }
    async fn login(&mut self, user: &str, password: &str) -> Result<()> {
        let refresh = !self.tokens.refresh_token.is_empty();
        let result = self.authenticate(user, password).await;
        if refresh && result.is_err() {
            self.tokens = Tokens::default();
            self.retry = None;
            return self.authenticate(user, password).await;
        }
        result
    }
    async fn authenticate(&mut self, user: &str, password: &str) -> Result<()> {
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
        let url = TOKEN.to_owned();
        #[cfg(test)]
        let url = self
            .fixture
            .as_ref()
            .map(|base| format!("{base}/token"))
            .unwrap_or(url);
        let req = self
            .client
            .post(url)
            .timeout(Duration::from_secs(15))
            .form(&fields);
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
        let base = BASE;
        #[cfg(test)]
        let base = self.fixture.as_deref().unwrap_or(base);
        self.client
            .get(format!("{base}{path}"))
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
    async fn poll(&mut self, user: &str, password: &str) -> Result<Option<Player>> {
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
            if let Some(stale) = self.stale {
                self.world = world(&self.json(&format!("/api/profiles/{rider}")).await?)
                    .filter(|&n| n != stale);
                self.stale = None;
                if self.world.is_none() {
                    return Ok(None);
                }
            }
            if self.world.is_none() {
                let activities = self
                    .json(&format!("/api/profiles/{rider}/activities?limit=1"))
                    .await?;
                self.world = world(&activities[0]).or_else(|| world(&activities));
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
        if res.status() == StatusCode::NOT_FOUND {
            self.stale = self.world.take();
            return Ok(None);
        }
        if matches!(res.status().as_u16(), 204 | 406) {
            self.world = None;
            return Ok(None);
        }
        let data = res.bytes().await?;
        match decode(&data, rider) {
            Ok(p) => Ok(Some(p)),
            Err(_) => {
                self.world = None;
                Ok(None)
            }
        }
    }
}
pub fn credentials(cfg: &Settings) -> Option<(String, String)> {
    let user = std::env::var("ZWIFT_USERNAME")
        .ok()
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| cfg.zwift_api.username.clone());
    if user.trim().is_empty() {
        return None;
    }
    let pass = std::env::var("ZWIFT_PASSWORD")
        .ok()
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| cfg.zwift_api.password.clone());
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
    (user, pass): (String, String),
    _path: &std::path::Path,
) -> Result<()> {
    let mut s = Session {
        client: Client::builder()
            .timeout(Duration::from_secs(10))
            .redirect(reqwest::redirect::Policy::none())
            .build()?,
        ..Default::default()
    };
    // Independent startup retry budgets for login and profile retrieval.
    for login in [true, false] {
        let mut backoff = Backoff::default();
        for attempt in 1..=12 {
            let result = if login {
                s.login(&user, &pass).await
            } else {
                s.json("/api/profiles/me").await.and_then(|profile| {
                    s.rider = id(&profile["id"]);
                    ensure!(s.rider.is_some(), "Hiányzó Zwift profil");
                    Ok(())
                })
            };
            match result {
                Ok(()) => break,
                Err(e) if !s.retryable => return Err(e),
                Err(e) => {
                    if attempt >= 12 {
                        std::process::exit(75)
                    }
                    log(&format!("Zwift bejelentkezés • {e}"));
                    s.retry = None;
                    sleep(Duration::from_secs(backoff.delay(None))).await;
                }
            }
        }
        #[cfg(windows)]
        if login {
            crate::windows::save_login(_path, &cfg, &user, &pass);
        }
    }
    let start = Instant::now();
    while !crate::helper::active() {
        if start.elapsed().as_secs() >= 300 {
            return Ok(());
        }
        sleep(Duration::from_secs(10)).await;
    }
    let destination = udp_address(&cfg.datasource).await?;
    let socket = UdpSocket::bind(if destination.is_ipv4() {
        "0.0.0.0:0"
    } else {
        "[::]:0"
    })
    .await?;
    let interval = Duration::from_secs_f64(cfg.zwift_api.poll_interval);
    let mut count = 0;
    let mut wait = Backoff::default();
    let mut checked = Instant::now();
    loop {
        if checked.elapsed().as_secs() >= 10 {
            if !crate::helper::active() {
                return Ok(());
            }
            checked = Instant::now();
        }
        let start = Instant::now();
        match s.poll(&user, &pass).await {
            Ok(data) => {
                wait = Backoff::default();
                if let Some(p) = data {
                    count += 1;
                    let now = std::time::SystemTime::now()
                        .duration_since(std::time::UNIX_EPOCH)?
                        .as_secs_f64();
                    let buf = serde_json::to_vec(&p.packet(count, now))?;
                    if let Err(e) = socket.send_to(&buf, destination).await {
                        log(&format!("UDP • {e}"))
                    }
                    log(&format!("Zwift • {} W • {} bpm", p.power, p.hr));
                }
                sleep(interval.saturating_sub(start.elapsed())).await;
            }
            Err(e) => {
                if s.denied {
                    bail!("A Zwift elutasította a bejelentkezést.")
                }
                let delay = wait.delay(s.retry.take());
                log(&format!("Zwift • {e}, következő kísérlet {delay} s múlva"));
                sleep(Duration::from_secs(delay)).await
            }
        }
    }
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
        assert_eq!(decode(&b, 42).unwrap().power, 200);
        assert!(decode(&b, 41).is_err());
        assert!(decode(&b[..7], 42).is_err());
        assert!(decode(&[8, 42, 98, 0], 42).is_err());
    }

    #[test]
    fn zwift_packet_and_retry() {
        let mut b = Backoff::default();
        for t in [5, 10, 20, 40, 60, 60] {
            assert_eq!(b.delay(Some(0)), t);
        }
        assert_eq!(b.delay(Some(999)), 120);
        for t in [2, 4, 8, 16, 30, 30] {
            assert_eq!(b.delay(None), t);
        }
        let p = Player {
            id: 42,
            power: 201,
            hr: 140,
            cadence: 1500000,
            speed: 30210000,
        };
        assert_eq!(
            p.packet(7, 123.5),
            serde_json::json!({"power":201,"heartrate":140,"cadence":90,"speed_kmh":30.2,"timestamp":123.5,"last_update":123.5,"total_packets":7,"rider_id":42})
        );
    }
    #[tokio::test]
    async fn refresh_and_changed_world() {
        use std::{
            io::{BufRead, BufReader, Read, Write},
            net::TcpListener,
        };
        let http = TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", http.local_addr().unwrap());
        let server = std::thread::spawn(move || {
            let replies: [(&str, u16, &[u8], &str); 7] = [
                ("/relay/worlds/2/players/42", 401, b"", ""),
                (
                    "/token",
                    200,
                    br#"{"error":"invalid_grant"}"#,
                    "refresh_token",
                ),
                (
                    "/token",
                    200,
                    br#"{"access_token":"second","expires_in":120}"#,
                    "password",
                ),
                ("/relay/worlds/2/players/42", 404, b"", ""),
                ("/api/profiles/42", 429, b"", ""),
                ("/api/profiles/42", 200, br#"{"worldId":3}"#, ""),
                (
                    "/relay/worlds/3/players/42",
                    200,
                    &[8, 42, 88, 150, 1, 96, 200, 1],
                    "",
                ),
            ];
            for (path, status, body, grant) in replies {
                let (mut socket, _) = http.accept().unwrap();
                socket
                    .set_read_timeout(Some(Duration::from_secs(3)))
                    .unwrap();
                let mut reader = BufReader::new(&socket);
                let mut head = String::new();
                while !head.ends_with("\r\n\r\n") {
                    assert!(reader.read_line(&mut head).unwrap() > 0);
                }
                let headers = head.to_ascii_lowercase();
                assert_eq!(headers.split_whitespace().nth(1), Some(path));
                if !grant.is_empty() {
                    let size: usize = headers
                        .lines()
                        .find_map(|s| s.strip_prefix("content-length: "))
                        .unwrap()
                        .parse()
                        .unwrap();
                    let mut data = vec![0; size];
                    reader.read_exact(&mut data).unwrap();
                    assert!(
                        String::from_utf8(data)
                            .unwrap()
                            .contains(&format!("grant_type={grant}"))
                    );
                } else if status != 401 {
                    assert!(headers.contains("authorization: bearer second"))
                }
                write!(socket,"HTTP/1.1 {status} mock\r\nContent-Length: {}\r\nRetry-After: 12\r\nConnection: close\r\n\r\n",body.len()).unwrap();
                socket.write_all(body).unwrap();
            }
        });
        let mut s = Session {
            client: Client::builder()
                .no_proxy()
                .timeout(Duration::from_secs(3))
                .build()
                .unwrap(),
            fixture: Some(base),
            tokens: Tokens {
                access_token: "first".into(),
                refresh_token: "old".into(),
                expires_in: None,
            },
            expires: Some(Instant::now() + Duration::from_secs(60)),
            rider: Some(42),
            world: Some(2),
            ..Default::default()
        };
        assert!(s.poll("", "").await.is_err());
        assert_eq!(s.expires, None);
        assert!(s.poll("", "").await.unwrap().is_none());
        assert_eq!((s.stale, s.world), (Some(2), None));
        assert!(s.poll("", "").await.is_err());
        assert_eq!((s.retry.take(), s.stale), (Some(12), Some(2)));
        let p = s.poll("", "").await.unwrap().unwrap();
        assert_eq!((p.power, p.hr, s.world, s.stale), (200, 150, Some(3), None));
        server.join().unwrap();
    }
}
