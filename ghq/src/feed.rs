//! GHQ's own feed of real-world data, one week behind (`GHQ.md`, section 23, rules 6 and 9,
//! items 40, 42 and 48). A recorder on the laptop fetches stock and crypto prices, games with
//! their lines and scores, and the weather, and keeps every snapshot in `data/feed/`. The market
//! reads the snapshot from a week ago (the dial `feed_delay_days`), so any week can be replayed
//! with another model. Agents never see the internet: they see only this feed, and nothing they
//! are told says it is late. Play coins only.
//!
//! Sources (pick): Alpaca for stocks and crypto (the owner's free key, read at call time from a
//! file like the phone keys; never copied, printed or logged); ESPN's public scoreboard for games
//! and lines (unofficial and unverified); Open-Meteo for the weather (free, no key). Each source
//! can be switched off, and a source that fails leaves the rest. With no snapshot from a week ago
//! yet, the market is simply closed.

use std::collections::BTreeMap;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::spec::AuthFile;

/// One game from a scoreboard.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Game {
    pub id: String,
    pub league: String,
    pub home: String,
    pub away: String,
    pub start: String,
    /// The line as the feed gives it, e.g. "KC -3.5", if any.
    #[serde(default)]
    pub line: Option<String>,
    pub home_score: Option<i64>,
    pub away_score: Option<i64>,
    pub done: bool,
}

/// One city's weather for a day.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Weather {
    pub city: String,
    pub date: String,
    pub rain_mm: f64,
    pub temp_max: f64,
}

/// Everything fetched at one moment.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Snapshot {
    pub at_ms: u64,
    #[serde(default)]
    pub stocks: BTreeMap<String, f64>,
    #[serde(default)]
    pub crypto: BTreeMap<String, f64>,
    #[serde(default)]
    pub games: Vec<Game>,
    #[serde(default)]
    pub weather: Vec<Weather>,
    /// Sources that failed this time, with why (never a key).
    #[serde(default)]
    pub failed: Vec<String>,
}

/// A city for the weather bets.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct City {
    pub name: String,
    pub lat: f64,
    pub lon: f64,
}

/// What the recorder fetches, in `life.json` under `feed`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct FeedRules {
    pub on: bool,
    /// Real minutes between snapshots.
    pub every_minutes: u64,
    pub alpaca: bool,
    /// The owner's Alpaca key file: the key id and the secret, each at a JSON pointer.
    pub alpaca_key: Option<AuthFile>,
    pub alpaca_secret: Option<AuthFile>,
    pub stocks: Vec<String>,
    pub crypto: Vec<String>,
    pub espn: bool,
    /// ESPN paths, sport/league.
    pub leagues: Vec<String>,
    pub weather: bool,
    pub cities: Vec<City>,
    /// The owner's YouTube Data API key file for the TV (his step; light version: captions
    /// only, a real video plays only when the owner opens an agent's TV in the console).
    pub youtube_key: Option<AuthFile>,
    /// What the TV searches for, once a real day. No sports or news.
    pub tv_topics: Vec<String>,
}

impl Default for FeedRules {
    fn default() -> FeedRules {
        let c = |name: &str, lat: f64, lon: f64| City {
            name: name.into(),
            lat,
            lon,
        };
        FeedRules {
            on: true,
            every_minutes: 15,
            alpaca: true,
            alpaca_key: None,
            alpaca_secret: None,
            stocks: ["AAPL", "MSFT", "NVDA", "AMZN", "TSLA", "KO", "DIS", "SPY"]
                .map(String::from)
                .to_vec(),
            crypto: ["BTC/USD", "ETH/USD", "SOL/USD", "DOGE/USD"]
                .map(String::from)
                .to_vec(),
            espn: true,
            leagues: [
                "football/nfl",
                "basketball/nba",
                "hockey/nhl",
                "baseball/mlb",
                "soccer/eng.1",
            ]
            .map(String::from)
            .to_vec(),
            weather: true,
            cities: vec![
                c("New York", 40.71, -74.01),
                c("Chicago", 41.88, -87.63),
                c("Los Angeles", 34.05, -118.24),
                c("Miami", 25.76, -80.19),
                c("Seattle", 47.61, -122.33),
            ],
            youtube_key: None,
            tv_topics: [
                "cooking at home",
                "nature documentary",
                "science explained",
                "woodworking",
                "travel walk",
                "music performance",
            ]
            .map(String::from)
            .to_vec(),
        }
    }
}

fn agent() -> ureq::Agent {
    ureq::AgentBuilder::new()
        .timeout_connect(Duration::from_secs(5))
        .timeout(Duration::from_secs(15))
        .user_agent("ghq-feed/1")
        .build()
}

fn get_json(url: &str, headers: &[(&str, String)]) -> Result<Value, String> {
    let mut req = agent().get(url);
    for (k, v) in headers {
        req = req.set(k, v);
    }
    match req.call() {
        Ok(r) => r.into_json().map_err(|e| format!("unreadable answer: {e}")),
        Err(ureq::Error::Status(code, _)) => Err(format!("answered {code}")),
        Err(e) => Err(format!("no answer: {e}")),
    }
}

/// Reads one games list from an ESPN scoreboard answer.
pub fn parse_espn(league: &str, v: &Value) -> Vec<Game> {
    let mut out = Vec::new();
    for e in v
        .get("events")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        let comp = e.pointer("/competitions/0");
        let mut home = (String::new(), None);
        let mut away = (String::new(), None);
        for c in comp
            .and_then(|c| c.get("competitors"))
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            let name = c
                .pointer("/team/displayName")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_owned();
            let score = c
                .get("score")
                .and_then(|s| s.as_str().and_then(|t| t.parse().ok()).or(s.as_i64()));
            if c.get("homeAway").and_then(Value::as_str) == Some("home") {
                home = (name, score);
            } else {
                away = (name, score);
            }
        }
        if home.0.is_empty() || away.0.is_empty() {
            continue;
        }
        let done = e
            .pointer("/status/type/completed")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let started = e
            .pointer("/status/type/state")
            .and_then(Value::as_str)
            .is_some_and(|s| s != "pre");
        out.push(Game {
            id: e.get("id").and_then(Value::as_str).unwrap_or("").to_owned(),
            league: league.to_owned(),
            home: home.0,
            away: away.0,
            start: e
                .get("date")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_owned(),
            line: comp
                .and_then(|c| c.pointer("/odds/0/details"))
                .and_then(Value::as_str)
                .map(str::to_owned),
            home_score: if started { home.1 } else { None },
            away_score: if started { away.1 } else { None },
            done,
        });
    }
    out
}

/// Reads an Open-Meteo daily answer for one city.
pub fn parse_weather(city: &str, v: &Value) -> Vec<Weather> {
    let daily = v.get("daily");
    let get = |k: &str| {
        daily
            .and_then(|d| d.get(k))
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default()
    };
    let (dates, rain, temp) = (
        get("time"),
        get("precipitation_sum"),
        get("temperature_2m_max"),
    );
    dates
        .iter()
        .enumerate()
        .filter_map(|(i, d)| {
            Some(Weather {
                city: city.to_owned(),
                date: d.as_str()?.to_owned(),
                rain_mm: rain.get(i).and_then(Value::as_f64).unwrap_or(0.0),
                temp_max: temp.get(i).and_then(Value::as_f64).unwrap_or(0.0),
            })
        })
        .collect()
}

/// Reads prices from an Alpaca answer: stock snapshots (`{SYM: {latestTrade: {p}}}`) or crypto
/// bars (`{bars: {SYM: {c}}}`).
pub fn parse_alpaca(v: &Value) -> BTreeMap<String, f64> {
    let mut out = BTreeMap::new();
    if let Some(bars) = v.get("bars").and_then(Value::as_object) {
        for (k, b) in bars {
            if let Some(c) = b.get("c").and_then(Value::as_f64) {
                out.insert(k.clone(), c);
            }
        }
    } else if let Some(map) = v.as_object() {
        for (k, s) in map {
            if let Some(p) = s
                .pointer("/latestTrade/p")
                .or_else(|| s.pointer("/dailyBar/c"))
                .and_then(Value::as_f64)
            {
                out.insert(k.clone(), p);
            }
        }
    }
    out
}

/// Reads a key from its file at call time. The key is never logged or kept.
pub fn key_from(file: &Option<AuthFile>) -> Option<String> {
    let f = file.as_ref()?;
    let text = std::fs::read_to_string(&f.path).ok()?;
    let v: Value = serde_json::from_str(&text).ok()?;
    v.pointer(&f.pointer)
        .and_then(Value::as_str)
        .map(|s| s.trim().to_owned())
        .filter(|s| !s.is_empty())
}

/// Fetches one snapshot from every source that is on. Failures are listed, never fatal.
pub fn fetch(rules: &FeedRules, now_ms: u64) -> Snapshot {
    let mut s = Snapshot {
        at_ms: now_ms,
        ..Snapshot::default()
    };
    if rules.alpaca {
        match (key_from(&rules.alpaca_key), key_from(&rules.alpaca_secret)) {
            (Some(id), Some(secret)) if !rules.stocks.is_empty() => {
                let url = format!(
                    "https://data.alpaca.markets/v2/stocks/snapshots?symbols={}&feed=iex",
                    rules.stocks.join(",")
                );
                match get_json(
                    &url,
                    &[("APCA-API-KEY-ID", id), ("APCA-API-SECRET-KEY", secret)],
                ) {
                    Ok(v) => s.stocks = parse_alpaca(&v),
                    Err(e) => s.failed.push(format!("alpaca stocks {e}")),
                }
            }
            _ => s
                .failed
                .push("alpaca stocks: no key file yet (the owner's step)".into()),
        }
        if !rules.crypto.is_empty() {
            let url = format!(
                "https://data.alpaca.markets/v1beta3/crypto/us/latest/bars?symbols={}",
                rules.crypto.join(",").replace('/', "%2F")
            );
            match get_json(&url, &[]) {
                Ok(v) => s.crypto = parse_alpaca(&v),
                Err(e) => s.failed.push(format!("alpaca crypto {e}")),
            }
        }
    }
    if rules.espn {
        for l in &rules.leagues {
            let url = format!("https://site.api.espn.com/apis/site/v2/sports/{l}/scoreboard");
            match get_json(&url, &[]) {
                Ok(v) => s.games.extend(parse_espn(l, &v)),
                Err(e) => s.failed.push(format!("espn {l} {e}")),
            }
        }
    }
    if rules.weather {
        for c in &rules.cities {
            let url = format!(
                "https://api.open-meteo.com/v1/forecast?latitude={}&longitude={}&daily=precipitation_sum,temperature_2m_max&timezone=auto&past_days=1&forecast_days=2",
                c.lat, c.lon
            );
            match get_json(&url, &[]) {
                Ok(v) => s.weather.extend(parse_weather(&c.name, &v)),
                Err(e) => s.failed.push(format!("weather {} {e}", c.name)),
            }
        }
    }
    s
}

/// The recorded snapshots on disk, one file per real day.
pub struct Store {
    dir: PathBuf,
    /// Snapshots of the days read so far, by day file name.
    cache: BTreeMap<String, Vec<Snapshot>>,
}

fn day_name(ms: u64) -> String {
    let d = crate::world::Date::from_ms(ms);
    format!("{:04}-{:02}-{:02}", d.year, d.month, d.day)
}

impl Store {
    pub fn open(dir: &Path) -> Store {
        Store {
            dir: dir.to_path_buf(),
            cache: BTreeMap::new(),
        }
    }

    /// Keeps a snapshot.
    pub fn record(&mut self, s: &Snapshot) -> std::io::Result<()> {
        std::fs::create_dir_all(&self.dir)?;
        let name = day_name(s.at_ms);
        let mut f = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(self.dir.join(format!("{name}.jsonl")))?;
        writeln!(
            f,
            "{}",
            serde_json::to_string(s).map_err(std::io::Error::other)?
        )?;
        self.cache.remove(&name);
        Ok(())
    }

    fn day(&mut self, name: &str) -> &Vec<Snapshot> {
        let dir = self.dir.clone();
        self.cache.entry(name.to_owned()).or_insert_with(|| {
            std::fs::read_to_string(dir.join(format!("{name}.jsonl")))
                .map(|t| {
                    t.lines()
                        .filter_map(|l| serde_json::from_str(l).ok())
                        .collect()
                })
                .unwrap_or_default()
        })
    }

    /// The newest snapshot at or before `t_ms` (looking back up to two days).
    pub fn as_of(&mut self, t_ms: u64) -> Option<Snapshot> {
        for back in 0..3u64 {
            let name = day_name(t_ms.saturating_sub(back * 86_400_000));
            if let Some(s) = self.day(&name).iter().rev().find(|s| s.at_ms <= t_ms) {
                return Some(s.clone());
            }
        }
        None
    }

    /// Days with records, oldest first (weeks that can be replayed).
    pub fn days(&self) -> Vec<String> {
        let mut v: Vec<String> = std::fs::read_dir(&self.dir)
            .map(|d| {
                d.flatten()
                    .filter_map(|e| {
                        e.file_name()
                            .to_str()
                            .and_then(|n| n.strip_suffix(".jsonl"))
                            .map(str::to_owned)
                    })
                    .collect()
            })
            .unwrap_or_default();
        v.sort();
        v
    }
}

/// The time the market shows at real time `now_ms`: `delay_days` behind.
pub fn market_time(now_ms: u64, delay_days: u32) -> u64 {
    now_ms.saturating_sub(u64::from(delay_days) * 86_400_000)
}

/// A made-up line explaining a price move (item 42, "filler"): zero tokens, seeded, so the
/// same move always gets the same line.
pub fn news_line(symbol: &str, change: f64, seed: u64) -> String {
    const UP: &[&str] = &[
        "on talk of a new product",
        "after a strong week of orders",
        "as traders pile in",
        "on rumors of a big partnership",
        "after an upbeat forecast",
        "as a famous investor buys in",
    ];
    const DOWN: &[&str] = &[
        "on supply worries",
        "after a disappointing forecast",
        "as traders take profits",
        "on rumors of a delay",
        "after a court ruling",
        "as a big holder sells",
    ];
    const FLAT: &[&str] = &[
        "in a quiet session",
        "as traders wait for news",
        "with little to report",
    ];
    let name = symbol.split('/').next().unwrap_or(symbol);
    let pct = change * 100.0;
    if pct.abs() < 0.3 {
        format!("{name} flat {}", FLAT[(seed as usize) % FLAT.len()])
    } else if pct > 0.0 {
        format!("{name} up {pct:.1}% {}", UP[(seed as usize) % UP.len()])
    } else {
        format!(
            "{name} down {:.1}% {}",
            -pct,
            DOWN[(seed as usize) % DOWN.len()]
        )
    }
}
