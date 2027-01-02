use crate::config::{Mode, Role, Settings, Window};
use std::collections::VecDeque;

const HOLD_SECONDS: f64 = 1800.0;

#[derive(Default, Clone, Copy, Debug, PartialEq)]
pub struct Reading {
    pub power: Option<f64>,
    pub hr: Option<f64>,
}
impl Reading {
    pub fn single(role: Role, value: f64) -> Self {
        match role {
            Role::Power => Self {
                power: Some(value),
                hr: None,
            },
            Role::Hr => Self {
                power: None,
                hr: Some(value),
            },
        }
    }
}

struct Average {
    window: Window,
    samples: VecDeque<(f64, u16)>,
    sum: u64,
    last: Option<f64>,
}
impl Average {
    fn new(window: Window) -> Self {
        Self {
            window,
            samples: VecDeque::new(),
            sum: 0,
            last: None,
        }
    }
    fn update(&mut self, now: f64, sample: Option<f64>) -> Option<u16> {
        let w = self.window;
        if !self.samples.is_empty() && self.last.is_some_and(|t| now - t >= w.timeout) {
            self.samples.clear();
            self.sum = 0;
        }
        if let Some(value) = sample {
            let v = value.round_ties_even() as u16;
            self.last = Some(now);
            self.samples.push_back((now, v));
            self.sum += v as u64;
            while self.samples.len() > w.minimum
                && (self.samples.len() > w.capacity || now - self.samples[0].0 > w.seconds)
            {
                self.sum -= self.samples.pop_front().unwrap().1 as u64;
            }
        }
        (self.samples.len() >= w.minimum)
            .then(|| (self.sum as f64 / self.samples.len() as f64).round_ties_even() as u16)
    }
}
#[derive(Clone, Copy)]
struct Pending {
    target: u8,
    deadline: f64,
    halved: bool,
}
#[derive(Default)]
struct Speed {
    level: u8,
    pending: Option<Pending>,
}
impl Speed {
    fn set(&mut self, level: u8) {
        self.pending = None;
        self.level = level;
    }
    fn propose(&mut self, now: f64, target: u8, delay: f64, immediate: bool) {
        if target >= self.level
            || delay == 0.
            || (immediate && target == 0)
            || self.pending.is_some_and(|p| now >= p.deadline)
        {
            self.set(target);
            return;
        }
        let p = self.pending.get_or_insert(Pending {
            target: self.level,
            deadline: now + delay,
            halved: false,
        });
        if p.target == target {
            return;
        }
        let left = p.deadline - now;
        if target > p.target && p.halved {
            p.deadline = now + (left * 2.).min(delay);
            p.halved = false;
        } else if !p.halved && (target == 0 || self.level - target >= 2) {
            p.deadline = now + left / 2.;
            p.halved = true;
        }
        p.target = target;
    }
}
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Display {
    pub power: Option<u16>,
    pub hr: Option<u16>,
    pub level: u8,
    pub manual: bool,
    pub holding: bool,
    pub countdown: Option<u32>,
}
#[derive(Debug, Clone, Copy)]
pub enum Command {
    Auto,
    Manual(u8),
    Quit,
}

pub struct Controller<'a> {
    cfg: &'a Settings,
    power: Average,
    hr: Average,
    speed: Speed,
    manual: bool,
}
fn zone(v: u16, start: u16, low: u16, high: u16) -> u8 {
    if v == 0 || v < start {
        0
    } else if v <= low {
        1
    } else if v <= high {
        2
    } else {
        3
    }
}
fn percent(base: u16, pct: u16) -> u16 {
    (base as u32 * pct as u32 / 100) as u16
}
impl<'a> Controller<'a> {
    pub fn new(cfg: &'a Settings) -> anyhow::Result<Self> {
        let window = |role| cfg.datasource.sensor(role).map(|s| Average::new(s.window));
        Ok(Self {
            cfg,
            power: window(Role::Power)?,
            hr: window(Role::Hr)?,
            speed: Speed::default(),
            manual: false,
        })
    }
    pub fn command(&mut self, cmd: Command) {
        match cmd {
            Command::Manual(n) if n <= 3 => {
                self.manual = true;
                self.speed.set(n);
            }
            Command::Auto => {
                self.manual = false;
                self.speed.pending = None;
            }
            _ => {}
        }
    }
    pub fn step(&mut self, now: f64, r: Reading) -> Display {
        let p = &self.cfg.power_zones;
        let h = &self.cfg.heart_rate_zones;
        let power = self.power.update(
            now,
            r.power
                .filter(|&v| v == 0. || (p.min_watt as f64..=p.max_watt as f64).contains(&v)),
        );
        let hr = self.hr.update(
            now,
            r.hr.filter(|&v| (h.valid_min_hr as f64..=h.valid_max_hr as f64).contains(&v)),
        );
        let high = percent(p.ftp, p.z2_max_percent).clamp(2, p.max_watt);
        let low = percent(p.ftp, p.z1_max_percent).clamp(1, high - 1);
        let pz = power.map(|v| zone(v, 1, low, high));
        let hz = hr.map(|v| {
            zone(
                v,
                h.resting_hr,
                percent(h.max_hr, h.z1_max_percent),
                percent(h.max_hr, h.z2_max_percent),
            )
        });
        let (target, last) = match h.zone_mode {
            Mode::PowerOnly => (pz, self.power.last),
            Mode::HrOnly => (hz, self.hr.last),
            Mode::HigherWins => (
                pz.max(hz),
                self.power
                    .last
                    .into_iter()
                    .chain(self.hr.last)
                    .reduce(f64::max),
            ),
        };
        let mut holding = false;
        if !self.manual {
            if let Some(next) = target {
                let immediate =
                    (h.zone_mode != Mode::HrOnly && p.zero_power_immediate && pz == Some(0))
                        || (h.zone_mode != Mode::PowerOnly && h.zero_hr_immediate && hz == Some(0));
                self.speed.propose(
                    now,
                    next,
                    self.cfg.global_settings.cooldown_seconds as f64,
                    immediate,
                );
            } else {
                self.speed.pending = None;
                if last.is_none_or(|t| now - t >= HOLD_SECONDS) {
                    self.speed.set(0);
                } else {
                    holding = self.speed.level != 0;
                }
            }
        }
        Display {
            power,
            hr,
            level: self.speed.level,
            manual: self.manual,
            holding,
            countdown: self.speed.pending.map(|p| (p.deadline - now).ceil() as u32),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn config(mode: &str) -> Settings {
        Settings::parse(&format!(r#"{{"datasource":{{"zwiftUDP_minimum_samples":1,"zwiftUDP_buffer_rate_hz":1,"zwiftUDP_buffer_seconds":1}},"heart_rate_zones":{{"zone_mode":"{mode}"}}}}"#)).unwrap()
    }
    fn both(w: u16, h: u16) -> Reading {
        Reading {
            power: Some(w.into()),
            hr: Some(h.into()),
        }
    }
    #[test]
    fn boundaries() {
        for (mode, levels) in [
            ("power_only", [0, 1, 1, 2, 2, 3]),
            ("hr_only", [0, 1, 1, 2, 2, 3]),
        ] {
            let s = config(mode);
            let mut c = Controller::new(&s).unwrap();
            for ((p, h), level) in [
                (0, 59),
                (1, 60),
                (120, 129),
                (121, 130),
                (178, 148),
                (179, 149),
            ]
            .into_iter()
            .zip(levels)
            {
                assert_eq!(c.step(0., both(p, h)).level, level);
            }
        }
    }
    #[test]
    fn cooling() {
        let mut s = Speed::default();
        s.set(3);
        s.propose(0., 2, 120., false);
        s.propose(20., 1, 120., false);
        assert_eq!(s.pending.unwrap().deadline, 70.);
        s.propose(30., 2, 120., false);
        assert_eq!(s.pending.unwrap().deadline, 110.);
        s.propose(110., 1, 120., false);
        assert_eq!(s.level, 1);
        s.propose(111., 0, 120., true);
        assert_eq!(s.level, 0);
    }
    #[test]
    fn ignored_zero() {
        let mut s = config("hr_only");
        s.power_zones.zero_power_immediate = true;
        let mut c = Controller::new(&s).unwrap();
        c.step(0., both(300, 165));
        assert_eq!(c.step(1., both(0, 55)).countdown, Some(60));
    }
    #[test]
    fn dropout_and_return() {
        let s = config("higher_wins");
        let mut c = Controller::new(&s).unwrap();
        assert_eq!(c.step(0., both(50, 160)).level, 3);
        assert!(c.step(15., both(4000, 255)).holding);
        assert_eq!(
            c.step(20., Reading::single(Role::Power, 120.)).countdown,
            Some(60)
        );
        assert!(c.step(1819., Reading::default()).holding);
        assert_eq!(c.step(1820., Reading::default()).level, 0);
    }
    #[test]
    fn manual_and_auto() {
        let s = config("higher_wins");
        let mut c = Controller::new(&s).unwrap();
        c.command(Command::Manual(1));
        assert_eq!(c.step(2000., both(300, 59)).level, 1);
        c.command(Command::Auto);
        assert_eq!(c.step(2001., Reading::default()).level, 3);
    }
    #[test]
    fn time_window() {
        let mut a = Average::new(Window {
            seconds: 3.,
            capacity: 3,
            minimum: 2,
            timeout: 10.,
        });
        assert_eq!(a.update(0., Some(100.)), None);
        assert_eq!(a.update(1., Some(101.)), Some(100));
        assert_eq!(a.update(6., Some(201.)), Some(151));
        assert_eq!(a.update(16., Some(300.)), None);
    }
}
