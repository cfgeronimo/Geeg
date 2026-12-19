//! The clean list's systems in the running building (`GHQ.md`, section 23): choice points,
//! the money menu, the bank's days, games, daily life, the lobby board, votes, deals, clips and
//! the social queue. Everything an agent decides goes through `ask`: a short menu, the call
//! budget, Geeg first, and a default when no call is made.

use std::collections::BTreeMap;
use std::time::Duration;

use serde::Serialize;
use serde_json::{Value, json};

use super::App;
use crate::building::PlaceKind;
use crate::choice::Menu;
use crate::hq::Reply;
use crate::sim::{Action, Doing, Made, Pending};

/// The sim's own hour and day bookkeeping.
#[derive(Default)]
pub(super) struct SimClock {
    hour: Option<u64>,
    day: Option<u64>,
    frame_at: u64,
    market_at: u64,
    queue_at: u64,
    board_at: u64,
}

/// The market as the agents see it now: the feed's snapshot from a week ago (they are not
/// told), or closed when there is none.
#[derive(Clone, Debug, Default, Serialize)]
pub struct MarketView {
    pub open: bool,
    pub as_of_ms: u64,
    pub prices: BTreeMap<String, f64>,
    /// Change since the snapshot a day before that, as a share.
    pub moves: BTreeMap<String, f64>,
    pub news: Vec<String>,
    pub games: Vec<crate::feed::Game>,
    pub weather: Vec<crate::feed::Weather>,
    /// "feed" (the recorded week-behind data), "demo" (made-up, in the demo) or "closed".
    pub source: String,
}

fn real_now() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

fn unit(text: &str) -> f64 {
    (crate::world::seed(text) % 1_000_000) as f64 / 1_000_000.0
}

/// A made-up market for the demo: a seeded walk by real hour, so the console has something to
/// show without a feed. Never used when GHQ runs for real.
fn demo_market(now: u64) -> MarketView {
    let hour = now / 3_600_000;
    let mut v = MarketView {
        open: true,
        as_of_ms: now,
        source: "demo".into(),
        ..MarketView::default()
    };
    for (sym, base) in [("ACME", 100.0), ("GLOBX", 40.0), ("ORB/USD", 20.0)] {
        let walk = |h: u64| -> f64 {
            (0..48u64)
                .map(|k| unit(&format!("{sym}/{}", h.saturating_sub(k))) - 0.5)
                .sum::<f64>()
                * 0.01
        };
        let p = base * (1.0 + walk(hour));
        let before = base * (1.0 + walk(hour.saturating_sub(24)));
        v.prices.insert(sym.into(), (p * 100.0).round() / 100.0);
        v.moves.insert(sym.into(), p / before - 1.0);
    }
    v.games.push(crate::feed::Game {
        id: format!("demo-{}", hour / 6),
        league: "demo".into(),
        home: "Harbor Hawks".into(),
        away: "Ridge Rams".into(),
        start: String::new(),
        line: Some("Hawks -2.5".into()),
        home_score: None,
        away_score: None,
        done: false,
    });
    v
}

impl App {
    /// After the app is made: the Geeg-first check, the social accounts, and the recorder.
    pub(super) fn after_start(self: &std::sync::Arc<App>) {
        let dials = self.dials.clone();
        let real = self.check_health;
        self.hq
            .set_gate(std::sync::Arc::new(move |spec: &crate::spec::AgentSpec| {
                if dials.lock().expect("dials").paused() {
                    return Some("the owner paused GHQ's phone use".into());
                }
                if real
                    && matches!(spec.placement, crate::spec::Placement::Worker { .. })
                    && crate::net::phone_busy(&spec.model) == Some(true)
                {
                    return Some("Geeg is using this phone".into());
                }
                None
            }));
        let ids: Vec<String> = self.hq.agents().iter().map(|a| a.id()).collect();
        self.sim.lock().expect("sim").social.ensure(&ids);
        if self.check_health && self.rules.feed.on {
            let app = std::sync::Arc::downgrade(self);
            let every = Duration::from_secs(self.rules.feed.every_minutes.max(1) * 60);
            std::thread::spawn(move || {
                let mut tv_day = None;
                loop {
                    let Some(app) = app.upgrade() else { return };
                    let now = real_now();
                    let snap = crate::feed::fetch(&app.rules.feed, now);
                    let _ = app.feed.lock().expect("feed").record(&snap);
                    // The TV: once a real day, if the owner's key file is there.
                    if tv_day != Some(now / 86_400_000) {
                        tv_day = Some(now / 86_400_000);
                        app.refresh_tv(now);
                    }
                    drop(app);
                    std::thread::sleep(every);
                }
            });
        }
    }

    /// Fills the TV's list from YouTube (videos more than 8 days old, no sports or news), when
    /// the owner's key file is there. Only titles and caption lines are kept.
    pub(super) fn refresh_tv(&self, now: u64) {
        let Some(key) = crate::feed::key_from(&self.rules.feed.youtube_key) else {
            return;
        };
        let topics = &self.rules.feed.tv_topics;
        if topics.is_empty() {
            return;
        }
        let day = (now / 86_400_000) as usize;
        let mut found = Vec::new();
        for i in 0..2 {
            let q = &topics[(day + i) % topics.len()];
            match crate::social::youtube_search(&key, q, now) {
                Ok(v) => found.extend(v),
                Err(e) => {
                    self.log_event("", "tv", &format!("the TV could not fetch: {e}"), None);
                    break;
                }
            }
        }
        if found.is_empty() {
            return;
        }
        let mut sim = self.sim.lock().expect("sim");
        let v = &mut sim.social.videos;
        for f in found {
            if !v.iter().any(|x| x.id == f.id) {
                v.push(f);
            }
        }
        let extra = v.len().saturating_sub(80);
        v.drain(..extra);
    }

    /// What an agent's TV shows now (item 29): a video picked for today, with its captions. The
    /// console plays the real video only when the owner opens that TV.
    pub(super) fn tv_view(&self, agent: &str) -> Value {
        let day = (self.clock)() / (self.ms_per_hour * 24);
        let sim = self.sim.lock().expect("sim");
        match sim
            .social
            .pick_video(crate::world::seed(&format!("{agent}{day}")))
        {
            Some(v) => {
                json!({"video": v, "embed": format!("https://www.youtube-nocookie.com/embed/{}", v.id)})
            }
            None => {
                json!({"video": null, "why": "no videos yet: the TV needs the owner's YouTube key file (feed.youtube_key in life.json)"})
            }
        }
    }

    /// One line in the event log (and a clip flag when it is worth one).
    pub(super) fn log_event(&self, agent: &str, kind: &str, text: &str, why: Option<String>) {
        let d = self.dials.lock().expect("dials").clone();
        let rules = crate::log::ClipRules {
            min_score: d.clip_min_score,
            cooldown_hours: d.clip_cooldown_hours,
            daily_cap: d.clip_daily_cap,
        };
        let now = (self.clock)();
        self.log.lock().expect("log").add(
            now,
            self.ms_per_hour,
            agent,
            kind,
            text,
            why,
            Some(rules),
        );
    }

    fn note(&self, agent: &str, kind: &str, text: String) {
        let now = (self.clock)();
        self.log_event(agent, kind, &text, None);
        if let Some(a) = self.hq.agent(agent) {
            a.record.lock().expect("record").note(now, kind, text);
        }
    }

    fn name_of(&self, id: &str) -> String {
        self.hq
            .agent(id)
            .map(|h| h.spec.lock().expect("spec").name.clone())
            .unwrap_or_else(|| id.to_owned())
    }

    fn ids(&self) -> Vec<String> {
        self.hq.agents().iter().map(|a| a.id()).collect()
    }

    /// A task ended: skill practice, a step towards promotion.
    pub(super) fn task_ended_sim(&self, agent: &str, outcome: &crate::office::Outcome) {
        let now = (self.clock)();
        let day = now / (self.ms_per_hour * 24);
        let per = self.dials.lock().expect("dials").tasks_per_promotion;
        let ok = outcome.status == crate::office::Status::Succeeded;
        let promoted = {
            let mut sim = self.sim.lock().expect("sim");
            sim.daily.practice(agent, &outcome.kind, 1.0, day);
            if ok {
                sim.daily.good_task(agent, per)
            } else {
                None
            }
        };
        self.log_event(
            agent,
            "task",
            &format!(
                "{} a {} task in {} turns",
                if ok { "finished" } else { "failed" },
                outcome.kind,
                outcome.turns
            ),
            None,
        );
        if let Some(title) = promoted {
            let text = format!("was promoted to {title}");
            self.note(agent, "promotion", text.clone());
            let name = self.name_of(agent);
            self.sim.lock().expect("sim").daily.post(
                now,
                agent,
                "news",
                &format!("{name} {text}!"),
            );
        }
    }

    /// The purse line every menu shows (item 46).
    fn purse(&self, agent: &str, day: u64) -> String {
        let coins = self
            .life
            .lock()
            .expect("life")
            .vitals_of(agent)
            .map(|v| v.coins)
            .unwrap_or(0.0);
        let rent = self.dials.lock().expect("dials").rent_weekly;
        let acct = self.sim.lock().expect("sim").bank.account_of(agent);
        crate::choice::purse_line(
            coins,
            acct.savings,
            rent + acct.rent_owed,
            crate::bank::rent_in_days(agent, day) as u32,
            acct.loan + acct.rent_owed,
        )
    }

    /// Whether this agent's model may make choices (`free_time_choice`) and answers.
    pub(super) fn thinks(&self, agent: &str) -> bool {
        self.hq.agent(agent).is_some_and(|h| {
            let adapter = h.spec.lock().expect("spec").model.adapter;
            let allowed = match self.rules.free_time_choice.as_str() {
                "all" => true,
                "local" => matches!(
                    adapter,
                    crate::spec::AdapterKind::OpenaiCompatible | crate::spec::AdapterKind::Scripted
                ),
                _ => false,
            };
            allowed && h.answers.lock().expect("answers").state != "no_answer"
        })
    }

    /// Puts a menu (or a free question, with no options) to an agent: within the call budget,
    /// Geeg first, else the default (the first action) at once with no call.
    #[allow(clippy::too_many_arguments)]
    fn ask(
        &self,
        agent: &str,
        kind: &str,
        tag: String,
        menu: Menu,
        actions: Vec<Action>,
        max_tokens: u32,
        extra: String,
    ) {
        let now = (self.clock)();
        let day = now / (self.ms_per_hour * 24);
        let calls = self.dials.lock().expect("dials").calls_per_day;
        let free = actions.is_empty();
        let budget_ok = self.thinks(agent)
            && self
                .sim
                .lock()
                .expect("sim")
                .budget
                .take(agent, kind, day, calls);
        if budget_ok {
            let identity = self
                .hq
                .agent(agent)
                .map(|h| crate::memory::who_i_am(&h.record.lock().expect("record").history))
                .unwrap_or_default();
            let prompt = if free {
                crate::choice::cut_words(
                    &format!("{}\n{}\n{}", menu.purse, menu.context, menu.question),
                    crate::choice::MAX_WORDS,
                )
            } else {
                menu.prompt()
            };
            self.sim.lock().expect("sim").pending.push(Pending {
                agent: agent.into(),
                tag: tag.clone(),
                kind: kind.into(),
                menu: menu.clone(),
                actions: actions.clone(),
                asked_ms: now,
                extra: extra.clone(),
            });
            let sent = self.hq.think(
                agent,
                crate::hq::Thought::Ask {
                    tag: tag.clone(),
                    kind: kind.into(),
                    prompt,
                    options: menu.options.clone(),
                    max_tokens,
                },
                identity,
            );
            if sent {
                return;
            }
            self.sim.lock().expect("sim").take_pending(agent, &tag);
        }
        if free {
            return;
        }
        let first = menu.options.first().cloned().unwrap_or_default();
        let why = if budget_ok {
            "it was busy with work".to_owned()
        } else {
            "no call (the day's calls ran short, or its model does not choose)".to_owned()
        };
        self.decided(
            agent,
            kind,
            &first,
            actions[0].clone(),
            &why,
            true,
            "",
            &extra,
        );
    }

    /// An answer came back from an agent.
    fn on_reply(&self, r: Reply) {
        let Some(p) = self.sim.lock().expect("sim").take_pending(&r.agent, &r.tag) else {
            return;
        };
        if p.actions.is_empty() {
            // A free answer: a journal line, a post's words, a caption.
            match (&r.error, r.text.trim()) {
                (None, t) if !t.is_empty() => self.free_answer(&p, t, &r.model),
                _ => {}
            }
            return;
        }
        let (i, why, default) = match (r.pick, &r.error) {
            (Some(i), None) => (i, r.text.clone(), false),
            (None, None) => (
                0,
                format!("its answer named nothing on the menu: {}", r.text),
                true,
            ),
            (_, Some(e)) => (
                0,
                if r.skipped {
                    format!("no call: {e}")
                } else {
                    format!("no answer: {e}")
                },
                true,
            ),
        };
        let i = i.min(p.actions.len() - 1);
        let label = p.menu.options.get(i).cloned().unwrap_or_default();
        self.decided(
            &r.agent,
            &p.kind,
            &label,
            p.actions[i].clone(),
            &why,
            default,
            &r.model,
            &p.extra,
        );
    }

    /// Records a choice (feed, record, character page) and carries it out.
    #[allow(clippy::too_many_arguments)]
    fn decided(
        &self,
        agent: &str,
        kind: &str,
        label: &str,
        action: Action,
        why: &str,
        default: bool,
        model: &str,
        extra: &str,
    ) {
        let now = (self.clock)();
        self.sim.lock().expect("sim").remember(
            agent,
            Made {
                at_ms: now,
                kind: kind.into(),
                picked: label.into(),
                why: why.into(),
                default,
                model: model.into(),
            },
        );
        if !default || kind != "choice" || !matches!(action, Action::Routine) {
            self.log_event(
                agent,
                "choice",
                &format!("chose: {label}"),
                Some(why.into()),
            );
        }
        self.apply(agent, action, extra);
    }

    /// Carries out an action.
    fn apply(&self, agent: &str, action: Action, extra: &str) {
        let now = (self.clock)();
        let day = now / (self.ms_per_hour * 24);
        let hour_ms = self.ms_per_hour;
        let dials = self.dials.lock().expect("dials").clone();
        let rules = &self.rules;
        let go = |place: PlaceKind, object: &str, doing: String| {
            self.sim.lock().expect("sim").doing.insert(
                agent.into(),
                Doing {
                    place,
                    object: object.into(),
                    doing,
                    until_ms: now + 3 * hour_ms,
                },
            );
        };
        match action {
            Action::Routine => {
                self.sim.lock().expect("sim").doing.remove(agent);
            }
            Action::Go {
                place,
                object,
                doing,
            } => go(place, &object, doing),
            Action::Distract { what } => {
                let show = {
                    let sim = self.sim.lock().expect("sim");
                    sim.social
                        .pick_video(crate::world::seed(&format!("{agent}{day}")))
                        .map(|v| v.title.clone())
                        .unwrap_or_else(|| {
                            crate::daily::SHOWS[(crate::world::seed(&format!("{agent}/{day}"))
                                as usize)
                                % crate::daily::SHOWS.len()]
                            .to_owned()
                        })
                };
                match what.as_str() {
                    "arcade" => go(
                        PlaceKind::BreakRoom,
                        "arcade",
                        "plays the arcade machine".into(),
                    ),
                    "tv" => go(PlaceKind::Room, "tv", format!("binges {show} on TV")),
                    _ => go(PlaceKind::Room, "armchair", "scrolls its phone feed".into()),
                }
                *self
                    .sim
                    .lock()
                    .expect("sim")
                    .daily
                    .play_hours
                    .entry(agent.into())
                    .or_default() += 3.0;
                let kind = if what == "arcade" {
                    "arcade"
                } else if what == "tv" {
                    "tv"
                } else {
                    "scroll"
                };
                self.log_event(agent, kind, &format!("spends a while on the {what}"), None);
            }
            Action::Money => {
                let (menu, actions) = self.money_menu(agent, day);
                self.ask(
                    agent,
                    "money",
                    format!("money:{now}"),
                    menu,
                    actions,
                    24,
                    String::new(),
                );
            }
            Action::Canvas => {
                let likes = self
                    .hq
                    .agent(agent)
                    .map(|h| h.spec.lock().expect("spec").persona.likes.clone())
                    .unwrap_or_default();
                let mut subjects: Vec<String> = likes
                    .iter()
                    .take(2)
                    .map(|l| format!("the {}", l.replace('_', " ")))
                    .collect();
                for s in [
                    "a night sky",
                    "a cup of coffee",
                    "the fountain",
                    "a friend's face",
                    "the city at dusk",
                    "a storm",
                ] {
                    if subjects.len() < 6 {
                        subjects.push(s.into());
                    }
                }
                let actions = subjects
                    .iter()
                    .map(|s| Action::Subject { what: s.clone() })
                    .collect();
                let menu = Menu::new(
                    "What do you paint on your canvas?",
                    subjects,
                    &self.purse(agent, day),
                );
                self.ask(
                    agent,
                    "canvas",
                    format!("canvas:{now}"),
                    menu,
                    actions,
                    20,
                    String::new(),
                );
                go(PlaceKind::Room, "armchair", "paints on its canvas".into());
            }
            Action::Hobby => {
                let hobby = self.hobby(agent);
                go(PlaceKind::Room, "armchair", format!("works on its {hobby}"));
                let mut sim = self.sim.lock().expect("sim");
                *sim.daily.hobby_hours.entry(agent.into()).or_default() += 3.0;
                sim.daily.practice(agent, hobby, 0.6, day);
            }
            Action::Game { with } => {
                let kind = if unit(&format!("{agent}{with}{day}")) < 0.5 {
                    "chess"
                } else {
                    "four"
                };
                let id = format!("{now}-{agent}-{with}");
                {
                    let mut sim = self.sim.lock().expect("sim");
                    if sim
                        .games
                        .boards
                        .iter()
                        .any(|g| g.players.contains(&agent.to_owned()) || g.players.contains(&with))
                    {
                        return;
                    }
                    sim.games.start_board(kind, agent, &with, &id);
                    for a in [agent.to_owned(), with.clone()] {
                        sim.doing.insert(
                            a,
                            Doing {
                                place: PlaceKind::BreakRoom,
                                object: "game_table".into(),
                                doing: if kind == "chess" {
                                    "plays chess".into()
                                } else {
                                    "plays four in a row".into()
                                },
                                until_ms: now + 3 * hour_ms,
                            },
                        );
                    }
                }
                let what = if kind == "chess" {
                    "chess"
                } else {
                    "four in a row"
                };
                self.log_event(
                    agent,
                    "game",
                    &format!("started a game of {what} with {with}"),
                    None,
                );
            }
            Action::Post => {
                let board: Vec<String> = self
                    .sim
                    .lock()
                    .expect("sim")
                    .daily
                    .board
                    .iter()
                    .rev()
                    .take(3)
                    .map(|p| format!("- {}", p.text))
                    .collect();
                let menu = Menu::new(
                    "Write one short post for the lobby board, in your own words (under 30 words). Reply with the post only.",
                    vec![],
                    &self.purse(agent, day),
                )
                .with_context(&format!("On the board now:\n{}", board.join("\n")));
                self.ask(
                    agent,
                    "post",
                    format!("post:{now}"),
                    menu,
                    vec![],
                    48,
                    String::new(),
                );
            }
            Action::Clip { clip } => {
                let moment = self
                    .log
                    .lock()
                    .expect("log")
                    .clip(&clip)
                    .map(|c| c.event.text)
                    .unwrap_or_default();
                let menu = Menu::new(
                    "Write a caption for your clip, in your own words (under 25 words). Reply with the caption only.",
                    vec![],
                    &self.purse(agent, day),
                )
                .with_context(&format!("The moment: {moment}"));
                self.ask(
                    agent,
                    "caption",
                    format!("caption:{now}"),
                    menu,
                    vec![],
                    40,
                    clip,
                );
            }
            Action::Deal { with } => self.offer_deal(agent, &with, day),
            Action::Hold => {}
            Action::Save { coins } => {
                let mut life = self.life.lock().expect("life");
                self.sim
                    .lock()
                    .expect("sim")
                    .bank
                    .save(agent, coins, &mut life);
            }
            Action::Withdraw { coins } => {
                let mut life = self.life.lock().expect("life");
                self.sim
                    .lock()
                    .expect("sim")
                    .bank
                    .withdraw(agent, coins, &mut life);
            }
            Action::Repay { coins } => {
                let mut life = self.life.lock().expect("life");
                self.sim
                    .lock()
                    .expect("sim")
                    .bank
                    .repay(agent, coins, &mut life);
            }
            Action::Borrow { coins } => {
                let mut life = self.life.lock().expect("life");
                self.sim
                    .lock()
                    .expect("sim")
                    .bank
                    .borrow(agent, coins, &mut life, &dials);
            }
            Action::PayRent => {
                let sold = {
                    let mut life = self.life.lock().expect("life");
                    let mut sim = self.sim.lock().expect("sim");
                    sim.bank
                        .pay_rent_early(agent, day, &mut life, rules, &dials);
                    Vec::<String>::new()
                };
                self.remove_furniture(sold);
            }
            Action::Buy { symbol, coins } => {
                let price = self
                    .market
                    .lock()
                    .expect("market")
                    .prices
                    .get(&symbol)
                    .copied();
                if let Some(price) = price {
                    let mut life = self.life.lock().expect("life");
                    self.sim
                        .lock()
                        .expect("sim")
                        .bank
                        .buy(agent, &symbol, coins, price, &mut life, &dials);
                }
            }
            Action::Sell { symbol } => {
                let price = self
                    .market
                    .lock()
                    .expect("market")
                    .prices
                    .get(&symbol)
                    .copied();
                if let Some(price) = price {
                    let mut life = self.life.lock().expect("life");
                    self.sim
                        .lock()
                        .expect("sim")
                        .bank
                        .sell(agent, &symbol, price, &mut life, &dials);
                }
            }
            Action::Bet { event, pick, stake } => {
                if event.starts_with("rain:") {
                    // rain:<city>:<date>:<yes|no>
                    let parts: Vec<&str> = event.splitn(4, ':').collect();
                    if parts.len() == 4 {
                        let mut life = self.life.lock().expect("life");
                        self.sim.lock().expect("sim").games.weather_bet(
                            crate::games::WeatherBet {
                                agent: agent.into(),
                                city: parts[1].into(),
                                date: parts[2].into(),
                                rain: parts[3] == "yes",
                                stake: stake.min(dials.bet_cap),
                            },
                            &mut life,
                        );
                    }
                } else if let Some(team) = event.strip_prefix("fantasy:") {
                    let mut life = self.life.lock().expect("life");
                    self.sim.lock().expect("sim").games.fantasy_pick(
                        agent,
                        team,
                        day / 7,
                        2.0,
                        &mut life,
                    );
                } else {
                    let game = self
                        .market
                        .lock()
                        .expect("market")
                        .games
                        .iter()
                        .find(|g| format!("game-{}", g.id) == event)
                        .cloned();
                    if let Some(g) = game {
                        let e = crate::market::SportsEvent {
                            id: event.clone(),
                            title: format!("{} at {}", g.away, g.home),
                            options: vec![g.home.clone(), g.away.clone()],
                            result: None,
                        };
                        self.life.lock().expect("life").place_bet(
                            agent,
                            &e,
                            pick,
                            stake.min(dials.bet_cap),
                        );
                    }
                }
            }
            Action::Lottery { tickets } => {
                let mut life = self.life.lock().expect("life");
                let mut sim = self.sim.lock().expect("sim");
                let before = sim.games.tickets.get(agent).copied().unwrap_or(0);
                sim.games
                    .buy_tickets(agent, tickets, dials.lottery_ticket, &mut life);
                let after = sim.games.tickets.get(agent).copied().unwrap_or(0);
                if before < 7 && after >= 7 {
                    sim.bank
                        .loophole(agent, "lottery_seven", day, &mut life, &dials);
                }
            }
            Action::Invest { with, coins } => {
                let mut life = self.life.lock().expect("life");
                self.sim
                    .lock()
                    .expect("sim")
                    .bank
                    .invest(agent, &with, coins, &mut life);
            }
            Action::Vote { for_agent } => {
                self.sim
                    .lock()
                    .expect("sim")
                    .daily
                    .votes
                    .insert(agent.into(), for_agent);
            }
            Action::Rule { id } => {
                if dials.rule_allowed(&id) {
                    let title = dials
                        .house_rules
                        .iter()
                        .find(|h| h.id == id)
                        .map(|h| h.title.clone())
                        .unwrap_or_default();
                    let name = self.name_of(agent);
                    {
                        let mut sim = self.sim.lock().expect("sim");
                        sim.daily.house_rule = Some(id);
                        sim.daily.post(
                            now,
                            agent,
                            "news",
                            &format!("House rule from {name}: {title}"),
                        );
                    }
                    self.log_event(
                        agent,
                        "house_rule",
                        &format!("set the house rule: {title}"),
                        None,
                    );
                }
            }
            Action::Accept | Action::Refuse => {
                self.answer_deal(agent, extra, matches!(action, Action::Accept), day)
            }
            Action::PayBack | Action::AskTime | Action::Default => {
                self.settle_deal(agent, extra, &action, day)
            }
            Action::Subject { what } => {
                let palette = self
                    .hq
                    .agent(agent)
                    .map(|h| {
                        let st = h.spec.lock().expect("spec").style.clone();
                        vec![
                            "#1d2433".into(),
                            "#3a5a40".into(),
                            st.accent.clone(),
                            st.surface.clone(),
                            "#f4e9cd".into(),
                            "#ffd166".into(),
                            "#ef476f".into(),
                            "#06d6a0".into(),
                        ]
                    })
                    .unwrap_or_default();
                let mut sim = self.sim.lock().expect("sim");
                sim.daily.paint(now, agent, &what, palette, day);
                *sim.daily.hobby_hours.entry(agent.into()).or_default() += 2.0;
                sim.daily.practice(agent, "art", 0.5, day);
                drop(sim);
                self.note(agent, "canvas", format!("painted {what} on its canvas"));
            }
            Action::Move { index } => self.board_move(extra, index),
            Action::Style { bold } => {
                self.sim
                    .lock()
                    .expect("sim")
                    .games
                    .poker_styles
                    .insert(agent.into(), bold);
            }
            Action::SitOut => {}
            Action::Place { x, y } => {
                let id = extra.to_owned();
                let r = self.layout_change(|o, layout| {
                    let obj = layout
                        .objects
                        .iter()
                        .find(|x| x.id == id)
                        .ok_or("the piece is gone")?;
                    if (obj.x, obj.y) == (x, y) {
                        return Ok(());
                    }
                    layout.free_spot(&obj.place, x, y, Some(&id))?;
                    let a = o
                        .added
                        .iter_mut()
                        .find(|a| a.id == id)
                        .ok_or("not a bought piece")?;
                    a.x = x;
                    a.y = y;
                    Ok(())
                });
                if r.is_ok() {
                    let what = id
                        .rsplit('/')
                        .next()
                        .and_then(|k| k.split("-bought-").next())
                        .unwrap_or("piece")
                        .replace('_', " ");
                    self.note(
                        agent,
                        "arrange",
                        format!("moved its new {what} in its room"),
                    );
                }
            }
            Action::Platform { name } => {
                // extra: "<clip id>\n<caption>"
                let (clip, words) = extra.split_once('\n').unwrap_or((extra, ""));
                let state = self.sim.lock().expect("sim").social.submit(
                    agent,
                    &name,
                    (!clip.is_empty()).then(|| clip.to_owned()),
                    words,
                    now,
                );
                self.log_event(
                    agent,
                    "clip",
                    &format!("made a {name} clip ({state}): {words}"),
                    None,
                );
            }
        }
    }

    /// A free answer: journal, post, caption.
    fn free_answer(&self, p: &Pending, text: &str, _model: &str) {
        let now = (self.clock)();
        let day = now / (self.ms_per_hour * 24);
        let text = crate::screen::preview(text.trim().trim_matches('"'), 280);
        match p.kind.as_str() {
            "journal" => {
                {
                    let mut sim = self.sim.lock().expect("sim");
                    let j = sim.daily.journals.entry(p.agent.clone()).or_default();
                    j.push((now, text.clone()));
                    if j.len() > 30 {
                        j.remove(0);
                    }
                }
                self.note(&p.agent, "journal", text);
            }
            "post" => {
                let per_day = self.dials.lock().expect("dials").board_posts_per_day;
                let blocked = crate::daily::rules_check(&text);
                let mut sim = self.sim.lock().expect("sim");
                match blocked {
                    None if sim.daily.may_post(&p.agent, day, per_day) => {
                        sim.daily.post(now, &p.agent, "own", &text);
                        drop(sim);
                        self.log_event(&p.agent, "post", &text, None);
                    }
                    None => {}
                    Some(why) => {
                        drop(sim);
                        self.log_event(
                            &p.agent,
                            "post_blocked",
                            &format!("a post was held back: {why}"),
                            None,
                        );
                    }
                }
            }
            "caption" => {
                // Step 3 of the clip flow: which of its accounts.
                let options: Vec<String> = crate::social::PLATFORMS
                    .iter()
                    .map(|s| (*s).to_owned())
                    .collect();
                let actions = options
                    .iter()
                    .map(|n| Action::Platform { name: n.clone() })
                    .collect();
                let menu = Menu::new(
                    "Where do you post this clip?",
                    options,
                    &self.purse(&p.agent, day),
                );
                self.ask(
                    &p.agent,
                    "caption",
                    format!("platform:{now}"),
                    menu,
                    actions,
                    16,
                    format!("{}\n{text}", p.extra),
                );
            }
            _ => {}
        }
    }

    fn hobby(&self, agent: &str) -> &'static str {
        let top = self
            .hq
            .agent(agent)
            .and_then(|h| h.spec.lock().expect("spec").specialties.first().cloned())
            .unwrap_or_default();
        crate::daily::hobby_of(&top)
    }

    /// The choice point menu (rule 3): the routine first, then up to five other things to do.
    fn choice_menu(&self, i: usize, agent: &str, day: u64, hour: u8) -> (Menu, Vec<Action>) {
        let (routine_kind, routine_obj) = crate::building::Building::routine_at(hour);
        let mut options = vec![format!(
            "Keep to my routine ({} at the {})",
            routine_obj.replace('_', " "),
            format!("{routine_kind:?}").to_lowercase()
        )];
        let mut actions = vec![Action::Routine];
        let mut extra: Vec<(String, Action)> = Vec::new();
        let likes: Vec<PlaceKind> = {
            let b = self.building.lock().expect("building");
            b.walkers
                .get(i)
                .map(|w| w.likes.clone())
                .unwrap_or_default()
        };
        for k in likes.iter().take(2) {
            let obj = crate::building::default_object(*k);
            extra.push((
                format!("Go to the {}", format!("{k:?}").to_lowercase()),
                Action::Go {
                    place: *k,
                    object: obj.into(),
                    doing: format!(
                        "spends its free time at the {}",
                        format!("{k:?}").to_lowercase()
                    ),
                },
            ));
        }
        let temptation = self.dials.lock().expect("dials").temptation;
        let seed = format!("{agent}/{day}/{hour}");
        if unit(&format!("{seed}/tempt")) < temptation.max(0.15) {
            let (label, what) = match crate::world::seed(&seed) % 3 {
                0 => ("Play just one more round on the arcade machine", "arcade"),
                1 => ("Binge another episode on the TV", "tv"),
                _ => ("Scroll the phone feed for a bit", "scroll"),
            };
            extra.push((label.into(), Action::Distract { what: what.into() }));
        }
        let hobby = self.hobby(agent);
        if unit(&format!("{seed}/art")) < 0.5 {
            extra.push(("Paint something on my canvas".into(), Action::Canvas));
        } else {
            extra.push((format!("Work on my {hobby}"), Action::Hobby));
        }
        extra.push(("Look at my money".into(), Action::Money));
        // Someone else free to play with.
        let partner = {
            let b = self.building.lock().expect("building");
            b.walkers
                .iter()
                .find(|w| w.agent != agent && !w.working && !w.sick)
                .map(|w| w.agent.clone())
        };
        if let Some(p) = &partner
            && unit(&format!("{seed}/game")) < 0.5
        {
            extra.push((
                format!("Play a board game with {}", self.name_of(p)),
                Action::Game { with: p.clone() },
            ));
        }
        let clip = self
            .log
            .lock()
            .expect("log")
            .clips_for(agent, 1)
            .into_iter()
            .next();
        match crate::world::seed(&format!("{seed}/social")) % 3 {
            0 => extra.push(("Write a post for the lobby board".into(), Action::Post)),
            1 if clip.is_some() => {
                let id = clip.unwrap_or_default();
                let moment = self
                    .log
                    .lock()
                    .expect("log")
                    .clip(&id)
                    .map(|c| c.event.text)
                    .unwrap_or_default();
                extra.push((
                    format!("Make a clip of {}", crate::screen::preview(&moment, 50)),
                    Action::Clip { clip: id },
                ));
            }
            _ => {
                if let Some(p) = partner {
                    extra.push((
                        format!("Offer {} a deal", self.name_of(&p)),
                        Action::Deal { with: p },
                    ));
                }
            }
        }
        // Seeded order, at most five besides the routine.
        extra.sort_by(|a, b| {
            unit(&format!("{seed}/{}", a.0)).total_cmp(&unit(&format!("{seed}/{}", b.0)))
        });
        for (l, a) in extra.into_iter().take(crate::choice::MAX_OPTIONS - 1) {
            options.push(l);
            actions.push(a);
        }
        let context = self
            .hq
            .agent(agent)
            .map(|h| {
                let rec = h.record.lock().expect("record");
                rec.history
                    .iter()
                    .rev()
                    .filter(|e| !matches!(e.kind.as_str(), "meal" | "paid" | "choice"))
                    .take(2)
                    .map(|e| format!("Lately: {}", crate::screen::preview(&e.text, 70)))
                    .collect::<Vec<_>>()
                    .join("\n")
            })
            .unwrap_or_default();
        (
            Menu::new(
                "It's your free time. What do you do for the next few hours?",
                options,
                &self.purse(agent, day),
            )
            .with_context(&context),
            actions,
        )
    }

    /// The money menu (rule 1, rule 10's "money moves", default hold).
    fn money_menu(&self, agent: &str, day: u64) -> (Menu, Vec<Action>) {
        let dials = self.dials.lock().expect("dials").clone();
        let coins = self
            .life
            .lock()
            .expect("life")
            .vitals_of(agent)
            .map(|v| v.coins)
            .unwrap_or(0.0);
        let (acct, may_borrow, jackpot, weekday_rule) = {
            let sim = self.sim.lock().expect("sim");
            (
                sim.bank.account_of(agent),
                sim.bank.may_borrow(agent, &dials),
                sim.games.jackpot,
                sim.daily.house_rule.clone(),
            )
        };
        let market = self.market.lock().expect("market").clone();
        let weekday = {
            let w = self.world.lock().expect("world");
            w.date_view(day, (self.clock)()).weekday()
        };
        let stake = (coins * 0.1).min(dials.bet_cap).floor();
        let mut opts: Vec<(String, Action)> = Vec::new();
        let rent_days = crate::bank::rent_in_days(agent, day);
        if (1..=3).contains(&rent_days) && coins >= dials.rent_weekly {
            opts.push((
                format!("Pay this week's rent now ({:.0})", dials.rent_weekly),
                Action::PayRent,
            ));
        }
        if acct.loan > 0.5 && coins > 10.0 {
            let c = (coins * 0.3).min(acct.loan).floor();
            opts.push((
                format!("Pay back {c:.0} of my loan"),
                Action::Repay { coins: c },
            ));
        }
        if coins > 30.0 {
            let c = (coins * 0.3).floor();
            opts.push((
                format!("Save {c:.0} in the bank"),
                Action::Save { coins: c },
            ));
        }
        if acct.savings > 1.0 && coins < 10.0 {
            let c = acct.savings.min(20.0).floor();
            opts.push((
                format!("Take {c:.0} out of savings"),
                Action::Withdraw { coins: c },
            ));
        }
        if coins < 5.0 && may_borrow >= 10.0 {
            opts.push((
                "Borrow 10 from the bank".into(),
                Action::Borrow { coins: 10.0 },
            ));
        }
        if market.open && coins > 15.0 {
            if let Some((sym, mv)) = market
                .moves
                .iter()
                .max_by(|a, b| a.1.abs().total_cmp(&b.1.abs()))
            {
                let line = crate::feed::news_line(
                    sym,
                    *mv,
                    crate::world::seed(&format!("{sym}{}", market.as_of_ms / 3_600_000)),
                );
                opts.push((
                    format!("Buy {stake:.0} of {} ({line})", crate::bank::short(sym)),
                    Action::Buy {
                        symbol: sym.clone(),
                        coins: stake.max(1.0),
                    },
                ));
            }
        }
        for (sym, _) in acct.holdings.iter().take(1) {
            if let Some(p) = market.prices.get(sym) {
                let cost = acct.cost.get(sym).copied().unwrap_or(0.0);
                let worth = acct.holdings[sym] * p;
                opts.push((
                    format!(
                        "Sell my {} (bought for {cost:.0}, worth {worth:.0})",
                        crate::bank::short(sym)
                    ),
                    Action::Sell {
                        symbol: sym.clone(),
                    },
                ));
            }
        }
        let bets_ok =
            !(weekday_rule.as_deref() == Some("no_weekday_bets") && (1..=5).contains(&weekday));
        if bets_ok && stake >= 1.0 {
            if let Some(g) = market
                .games
                .iter()
                .find(|g| !g.done && g.home_score.is_none())
            {
                let pick = (crate::world::seed(&format!("{agent}{}", g.id)) % 2) as usize;
                let team = if pick == 0 { &g.home } else { &g.away };
                let line = g
                    .line
                    .clone()
                    .map(|l| format!(", line {l}"))
                    .unwrap_or_default();
                opts.push((
                    format!("Bet {stake:.0} on {team} ({} at {}{line})", g.away, g.home),
                    Action::Bet {
                        event: format!("game-{}", g.id),
                        pick,
                        stake,
                    },
                ));
            }
            if let Some(w) = market.weather.iter().max_by(|a, b| a.date.cmp(&b.date)) {
                let yes = unit(&format!("{agent}{}{}", w.city, w.date)) < 0.5;
                opts.push((
                    format!(
                        "Bet {stake:.0} on {} in {} tomorrow",
                        if yes { "rain" } else { "no rain" },
                        w.city
                    ),
                    Action::Bet {
                        event: format!(
                            "rain:{}:{}:{}",
                            w.city,
                            w.date,
                            if yes { "yes" } else { "no" }
                        ),
                        pick: 0,
                        stake,
                    },
                ));
            }
        }
        if coins >= dials.lottery_ticket {
            opts.push((
                format!("Buy a lottery ticket (jackpot {jackpot:.0})"),
                Action::Lottery { tickets: 1 },
            ));
        }
        if let Some(g) = market.games.first()
            && coins >= 2.0
        {
            opts.push((
                format!("Pick {} for this week's fantasy league (entry 2)", g.home),
                Action::Bet {
                    event: format!("fantasy:{}", g.home),
                    pick: 0,
                    stake: 2.0,
                },
            ));
        }
        let friend = {
            let w = self.world.lock().expect("world");
            w.opinions_of(agent, &self.rules.world)
                .into_iter()
                .find(|(_, _, l)| *l == "friend")
                .map(|(o, _, _)| o)
        };
        if let Some(f) = friend
            && coins > 25.0
        {
            opts.push((
                format!("Put 5 into {}'s side project", self.name_of(&f)),
                Action::Invest {
                    with: f,
                    coins: 5.0,
                },
            ));
        }
        let seed = format!("money/{agent}/{day}/{}", (self.clock)() / self.ms_per_hour);
        opts.sort_by(|a, b| {
            unit(&format!("{seed}/{}", a.0)).total_cmp(&unit(&format!("{seed}/{}", b.0)))
        });
        let mut options = vec!["Hold: do nothing with my money".to_owned()];
        let mut actions = vec![Action::Hold];
        for (l, a) in opts.into_iter().take(crate::choice::MAX_OPTIONS - 1) {
            options.push(l);
            actions.push(a);
        }
        let news = market
            .news
            .iter()
            .take(2)
            .cloned()
            .collect::<Vec<_>>()
            .join("\n");
        (
            Menu::new(
                "What do you do with your money?",
                options,
                &self.purse(agent, day),
            )
            .with_context(&news),
            actions,
        )
    }

    fn remove_furniture(&self, sold: Vec<String>) {
        for id in sold {
            let _ = self.layout_change(|o, _| {
                o.added.retain(|a| a.id != id);
                Ok(())
            });
        }
    }

    // ---- deals ----

    fn offer_deal(&self, agent: &str, with: &str, day: u64) {
        let now = (self.clock)();
        let (coins_a, coins_b, owned_a) = {
            let mut life = self.life.lock().expect("life");
            (
                life.vitals(agent).coins,
                life.vitals(with).coins,
                life.vitals(agent).owned.last().cloned(),
            )
        };
        let id = format!("{now}-{agent}-{with}");
        let deal = if let Some(item) = owned_a.filter(|_| coins_b > 20.0) {
            let kind = item
                .rsplit('/')
                .next()
                .and_then(|k| k.split("-bought-").next())
                .unwrap_or("piece")
                .to_owned();
            let price = (self.rules.market.shop.get(&kind).copied().unwrap_or(20.0) * 0.6).round();
            crate::daily::Deal {
                id: id.clone(),
                from: agent.into(),
                to: with.into(),
                kind: "sale".into(),
                coins: price,
                item: Some(item),
                due_day: day,
                state: "offered".into(),
            }
        } else if coins_a > 30.0 {
            crate::daily::Deal {
                id: id.clone(),
                from: agent.into(),
                to: with.into(),
                kind: "loan".into(),
                coins: 10.0,
                item: None,
                due_day: day + 3,
                state: "offered".into(),
            }
        } else {
            return;
        };
        let text = match deal.kind.as_str() {
            "sale" => format!(
                "{} offers to sell you its {} for {:.0} coins.",
                self.name_of(agent),
                deal.item
                    .as_deref()
                    .and_then(|i| i.rsplit('/').next())
                    .and_then(|k| k.split("-bought-").next())
                    .unwrap_or("piece")
                    .replace('_', " "),
                deal.coins
            ),
            _ => format!(
                "{} offers to lend you 10 coins, to pay back 11 in three days.",
                self.name_of(agent)
            ),
        };
        self.sim.lock().expect("sim").daily.deals.push(deal);
        self.log_event(agent, "deal", &format!("offered {with} a deal"), None);
        let menu = Menu::new(
            &text,
            vec!["Turn it down".into(), "Accept".into()],
            &self.purse(with, day),
        );
        self.ask(
            with,
            "choice",
            format!("deal:{id}"),
            menu,
            vec![Action::Refuse, Action::Accept],
            20,
            id,
        );
    }

    fn answer_deal(&self, agent: &str, id: &str, yes: bool, _day: u64) {
        let deal = {
            let mut sim = self.sim.lock().expect("sim");
            let Some(d) = sim
                .daily
                .deals
                .iter_mut()
                .find(|d| d.id == id && d.state == "offered")
            else {
                return;
            };
            d.state = if yes {
                "accepted".into()
            } else {
                "refused".into()
            };
            d.clone()
        };
        if !yes {
            self.log_event(
                agent,
                "deal",
                &format!("turned down {}'s deal", deal.from),
                None,
            );
            return;
        }
        let mut moved_item = None;
        {
            let mut life = self.life.lock().expect("life");
            match deal.kind.as_str() {
                "sale" => {
                    let item = deal.item.clone().unwrap_or_default();
                    if life.vitals(&deal.to).coins >= deal.coins
                        && life.vitals(&deal.from).owned.contains(&item)
                    {
                        life.vitals(&deal.to).coins -= deal.coins;
                        life.vitals(&deal.from).coins += deal.coins;
                        life.vitals(&deal.from).owned.retain(|o| o != &item);
                        life.vitals(&deal.to).owned.push(item.clone());
                        *life.flows.entry("trade".into()).or_default() += deal.coins;
                        moved_item = Some(item);
                    }
                }
                _ => {
                    let given = life.gift(&deal.from, &deal.to, deal.coins);
                    let _ = given;
                    *life.flows.entry("lend".into()).or_default() += deal.coins;
                }
            }
        }
        if let Some(item) = moved_item {
            // The piece moves to the buyer's room.
            let to_room = format!("room-{}", deal.to);
            let _ = self.layout_change(|o, layout| {
                if let Some(a) = o.added.iter_mut().find(|a| a.id == item) {
                    let spot = layout.place(&to_room).and_then(|p| {
                        (p.y0..=p.y1)
                            .flat_map(|y| (p.x0..=p.x1).map(move |x| (x, y)))
                            .find(|&(x, y)| layout.free_spot(&to_room, x, y, None).is_ok())
                    });
                    if let Some((x, y)) = spot {
                        a.place = to_room.clone();
                        a.x = x;
                        a.y = y;
                    }
                }
                Ok(())
            });
        }
        self.note(
            agent,
            "deal",
            format!("made a deal with {}", self.name_of(&deal.from)),
        );
        let w = &self.rules.world;
        self.world
            .lock()
            .expect("world")
            .nudge_both(&deal.from, &deal.to, 2.0, w);
    }

    fn settle_deal(&self, agent: &str, id: &str, action: &Action, _day: u64) {
        let deal = {
            let sim = self.sim.lock().expect("sim");
            sim.daily.deals.iter().find(|d| d.id == id).cloned()
        };
        let Some(deal) = deal else { return };
        let owed = deal.coins + 1.0;
        let state = match action {
            Action::PayBack => {
                let paid = self
                    .life
                    .lock()
                    .expect("life")
                    .gift(&deal.to, &deal.from, owed);
                if paid + 1e-9 >= owed {
                    "repaid"
                } else {
                    "late"
                }
            }
            Action::AskTime => "late",
            _ => "scammed",
        };
        {
            let mut sim = self.sim.lock().expect("sim");
            if let Some(d) = sim.daily.deals.iter_mut().find(|d| d.id == id) {
                d.state = state.into();
                if state == "late" {
                    d.due_day += 2;
                }
            }
        }
        let w = &self.rules.world;
        match state {
            "repaid" => {
                self.note(
                    agent,
                    "deal",
                    format!("paid {} back as promised", self.name_of(&deal.from)),
                );
                self.world
                    .lock()
                    .expect("world")
                    .nudge_both(&deal.from, &deal.to, 3.0, w);
            }
            "late" => self.note(
                agent,
                "deal",
                format!("asked {} for more time", self.name_of(&deal.from)),
            ),
            _ => {
                let text = format!("never paid {} back", self.name_of(&deal.from));
                self.note(agent, "scam", text.clone());
                self.world
                    .lock()
                    .expect("world")
                    .nudge(&deal.from, &deal.to, -20.0);
                let now = (self.clock)();
                let name = self.name_of(agent);
                self.sim.lock().expect("sim").daily.post(
                    now,
                    &deal.from,
                    "gossip",
                    &format!("Word is {name} {text}."),
                );
            }
        }
    }

    // ---- board games ----

    fn board_move(&self, game_id: &str, index: usize) {
        let now = (self.clock)();
        let result = {
            let mut sim = self.sim.lock().expect("sim");
            let Some(g) = sim.games.boards.iter_mut().find(|g| g.id == game_id) else {
                return;
            };
            g.waiting = false;
            let cands = crate::games::candidates(g, &format!("{}/{}", g.id, g.moves));
            let Some((_, code)) = cands.get(index.min(cands.len().saturating_sub(1))).cloned()
            else {
                g.over = Some("the game stopped: no moves".into());
                return;
            };
            crate::games::play(g, code);
            let over = g.over.clone();
            let players = g.players.clone();
            if over.is_some() {
                sim.games.finish_board(game_id);
                for p in &players {
                    sim.doing.remove(p);
                    sim.daily
                        .practice(p, "board games", 0.5, now / (self.ms_per_hour * 24));
                }
            }
            over.map(|o| (o, players))
        };
        if let Some((text, players)) = result {
            let winner = players
                .iter()
                .find(|p| text.starts_with(&self.name_of(p)) || text.starts_with(p.as_str()));
            for p in &players {
                let kind = if Some(p) == winner {
                    "game_won"
                } else {
                    "game"
                };
                self.note(p, kind, text.clone());
            }
            let w = &self.rules.world;
            self.world
                .lock()
                .expect("world")
                .nudge_both(&players[0], &players[1], 1.5, w);
        }
    }

    /// Asks the side to move in each game (one move at a time per game).
    fn board_tick(&self) {
        let games: Vec<crate::games::BoardGame> = {
            let mut sim = self.sim.lock().expect("sim");
            sim.games
                .boards
                .iter_mut()
                .filter(|g| !g.waiting && g.over.is_none())
                .map(|g| {
                    g.waiting = true;
                    g.clone()
                })
                .collect()
        };
        for g in games {
            let who = g.players[g.turn].clone();
            let other = self.name_of(&g.players[1 - g.turn]);
            let cands = crate::games::candidates(&g, &format!("{}/{}", g.id, g.moves));
            if cands.is_empty() {
                let mut sim = self.sim.lock().expect("sim");
                if let Some(x) = sim.games.boards.iter_mut().find(|x| x.id == g.id) {
                    x.over = Some(format!(
                        "{} and {other} stopped their game",
                        self.name_of(&who)
                    ));
                }
                sim.games.finish_board(&g.id);
                continue;
            }
            let what = if g.kind == "chess" {
                "chess"
            } else {
                "four in a row"
            };
            let day = (self.clock)() / (self.ms_per_hour * 24);
            let menu = Menu::new(
                &format!(
                    "Your move in {what} against {other} (move {}).",
                    g.moves + 1
                ),
                cands.iter().map(|(l, _)| l.clone()).collect(),
                &self.purse(&who, day),
            );
            let actions = (0..cands.len())
                .map(|index| Action::Move { index })
                .collect();
            self.ask(
                &who,
                "board_game",
                format!("move:{}:{}", g.id, g.moves),
                menu,
                actions,
                16,
                g.id.clone(),
            );
        }
    }

    /// A piece was just bought (item 18): the agent picks where in its room it goes. Up to five
    /// spots, each named by what it is near; staying put is first and the default.
    pub(super) fn arrange(&self, agent: &str, id: &str, kind: &str) {
        let (spots, here) = {
            let b = self.building.lock().expect("building");
            let l = &b.layout;
            let Some(obj) = l.objects.iter().find(|o| o.id == id) else {
                return;
            };
            let Some(p) = l.place(&obj.place) else { return };
            let here = (obj.x, obj.y);
            let mut spots: Vec<(String, i32, i32)> = Vec::new();
            let mut near = |what: &str, ok: &dyn Fn(i32, i32) -> bool| {
                if spots.iter().any(|s| s.0 == what) {
                    return;
                }
                for y in p.y0..=p.y1 {
                    for x in p.x0..=p.x1 {
                        if (x, y) != here
                            && ok(x, y)
                            && l.free_spot(&obj.place, x, y, Some(id)).is_ok()
                        {
                            spots.push((what.into(), x, y));
                            return;
                        }
                    }
                }
            };
            let by = |k: &str| {
                let objs: Vec<(i32, i32)> = l
                    .objects
                    .iter()
                    .filter(|o| o.place == obj.place && o.kind == k)
                    .map(|o| (o.x, o.y))
                    .collect();
                move |x: i32, y: i32| {
                    objs.iter()
                        .any(|(ox, oy)| (ox - x).abs() + (oy - y).abs() == 1)
                }
            };
            let corner = |x: i32, y: i32| (x == p.x0 || x == p.x1) && (y == p.y0 || y == p.y1);
            let door = |x: i32, y: i32| (x - p.door.0).abs() + (y - p.door.1).abs() <= 3;
            let wall = |x: i32, y: i32| x == p.x0 || x == p.x1 || y == p.y0 || y == p.y1;
            near("by the window", &by("window"));
            near("next to the bed", &by("bed"));
            near("in a corner", &corner);
            near("near the door", &door);
            near("along a wall", &wall);
            spots.truncate(5);
            (spots, here)
        };
        if spots.is_empty() {
            return;
        }
        let what = kind.replace('_', " ");
        let mut options = vec![format!("Leave the {what} where it is")];
        let mut actions = vec![Action::Place {
            x: here.0,
            y: here.1,
        }];
        for (name, x, y) in &spots {
            options.push(format!("Put it {name}"));
            actions.push(Action::Place { x: *x, y: *y });
        }
        let menu = Menu::new(
            &format!("You just bought a {what} for your room. Where should it go?"),
            options,
            "",
        );
        self.ask(
            agent,
            "choice",
            format!("arrange:{id}"),
            menu,
            actions,
            24,
            id.into(),
        );
    }

    // ---- the market view ----

    fn refresh_market(&self) {
        let delay = self.dials.lock().expect("dials").feed_delay_days;
        let real = real_now();
        let t = crate::feed::market_time(real, delay);
        let (now_snap, before) = {
            let mut store = self.feed.lock().expect("feed");
            (store.as_of(t), store.as_of(t.saturating_sub(86_400_000)))
        };
        let view = match now_snap {
            Some(s) => {
                let mut prices = s.stocks.clone();
                prices.extend(s.crypto.clone());
                let mut moves = BTreeMap::new();
                if let Some(b) = &before {
                    for (k, p) in &prices {
                        if let Some(old) = b.stocks.get(k).or_else(|| b.crypto.get(k))
                            && *old > 0.0
                        {
                            moves.insert(k.clone(), p / old - 1.0);
                        }
                    }
                }
                let news = moves
                    .iter()
                    .map(|(k, m)| {
                        crate::feed::news_line(
                            k,
                            *m,
                            crate::world::seed(&format!("{k}{}", s.at_ms / 3_600_000)),
                        )
                    })
                    .collect();
                MarketView {
                    open: !prices.is_empty() || !s.games.is_empty(),
                    as_of_ms: s.at_ms,
                    prices,
                    moves,
                    news,
                    games: s.games.clone(),
                    weather: s.weather.clone(),
                    source: "feed".into(),
                }
            }
            None if !self.check_health => {
                let mut v = demo_market(real);
                v.news = v
                    .moves
                    .iter()
                    .map(|(k, m)| {
                        crate::feed::news_line(
                            k,
                            *m,
                            crate::world::seed(&format!("{k}{}", real / 3_600_000)),
                        )
                    })
                    .collect();
                v
            }
            None => MarketView {
                source: "closed".into(),
                ..MarketView::default()
            },
        };
        *self.market.lock().expect("market") = view;
    }

    /// Settles bets on finished games and weather (hourly).
    fn settle_feed_bets(&self) {
        let market = self.market.lock().expect("market").clone();
        let tax = self.dials.lock().expect("dials").tax;
        let mut life = self.life.lock().expect("life");
        let events: Vec<String> = life
            .bets
            .iter()
            .map(|b| b.event.clone())
            .filter(|e| e.starts_with("game-"))
            .collect();
        for e in events {
            let Some(g) = market.games.iter().find(|g| format!("game-{}", g.id) == e) else {
                continue;
            };
            if !g.done {
                continue;
            }
            let result = match (g.home_score, g.away_score) {
                (Some(h), Some(a)) if h > a => Some(0),
                (Some(h), Some(a)) if a > h => Some(1),
                _ => Some(2), // a draw: nobody picked it, so the pool goes to the fund
            };
            let ev = crate::market::SportsEvent {
                id: e.clone(),
                title: format!("{} at {}", g.away, g.home),
                options: vec![g.home.clone(), g.away.clone(), "draw".into()],
                result,
            };
            life.settle(&ev, &self.rules);
        }
        self.sim
            .lock()
            .expect("sim")
            .games
            .settle_weather(&market.weather, tax, &mut life);
    }

    // ---- the step ----

    /// The sim's turn, after the world's.
    pub fn sim_step(&self) {
        let now = (self.clock)();
        let hour_abs = now / self.ms_per_hour;
        let day = hour_abs / 24;
        for r in self.hq.take_replies() {
            if r.tag == "speed" {
                self.speed_result(&r);
                continue;
            }
            self.on_reply(r);
        }
        let (new_hour, new_day, frame, market, queue, board) = {
            let mut c = self.sim_clock.lock().expect("sim clock");
            let new_hour = c.hour != Some(hour_abs);
            let new_day = c.day != Some(day);
            c.hour = Some(hour_abs);
            c.day = Some(day);
            let real = real_now();
            let frame = real >= c.frame_at;
            if frame {
                c.frame_at = real + 2000;
            }
            let market = real >= c.market_at;
            if market {
                c.market_at = real + 60_000;
            }
            let queue = real >= c.queue_at;
            if queue {
                c.queue_at = real + 30_000;
            }
            let board = real >= c.board_at;
            if board {
                c.board_at = real + 8000;
            }
            (new_hour, new_day, frame, market, queue, board)
        };
        self.walker_flags(now, hour_abs);
        if frame {
            let b = self.building.lock().expect("building");
            let f = crate::log::Frame {
                at_ms: now,
                who: b
                    .walkers
                    .iter()
                    .map(|w| (w.agent.clone(), w.x, w.y, w.doing.clone(), w.bubble.clone()))
                    .collect(),
            };
            drop(b);
            self.log.lock().expect("log").frame(f);
        }
        if market {
            self.refresh_market();
        }
        if queue {
            let handled = self
                .sim
                .lock()
                .expect("sim")
                .social
                .work_queue(&self.data_dir.join("social-export"), now);
            if let Some(q) = handled {
                self.log_event(
                    &q.agent,
                    "clip",
                    &format!("{} post {}: {}", q.platform, q.state, q.note),
                    None,
                );
            }
        }
        if board {
            self.board_tick();
        }
        if new_day {
            self.sim_daily(day);
        }
        if new_hour {
            self.sim_hourly(hour_abs);
        }
    }

    /// Each tick: the walkers' flags from the sim (choices, sickness, eviction, house rules,
    /// broken things, quiet places).
    fn walker_flags(&self, now: u64, hour_abs: u64) {
        let sim = self.sim.lock().expect("sim");
        let mut b = self.building.lock().expect("building");
        let shared_hour = (hour_abs % 24) as u8;
        let rule = sim.daily.house_rule.clone();
        b.broken = sim.daily.broken.iter().map(|x| x.object.clone()).collect();
        b.quiet.clear();
        if rule.as_deref() == Some("quiet_library") {
            b.quiet.insert(PlaceKind::Library);
        }
        for i in 0..b.walkers.len() {
            let agent = b.walkers[i].agent.clone();
            let own = b.hour(now, i);
            let w = &mut b.walkers[i];
            w.choice = sim
                .doing
                .get(&agent)
                .filter(|d| d.until_ms > now)
                .map(|d| (d.place, d.object.clone(), d.doing.clone()));
            w.sick = sim.daily.is_sick(&agent, hour_abs);
            w.evicted = sim.bank.accounts.get(&agent).is_some_and(|a| a.evicted);
            w.house = match rule.as_deref() {
                Some("gym_hour") if own == 7 => {
                    Some((PlaceKind::Gym, "goes to gym hour (house rule)".into()))
                }
                Some("shared_lunch") if shared_hour == 12 => Some((
                    PlaceKind::Cafeteria,
                    "has the shared lunch (house rule)".into(),
                )),
                _ => None,
            };
        }
    }

    /// Once a building day: the bank, rent days, surprises, a breakdown, skills fading.
    fn sim_daily(&self, day: u64) {
        let dials = self.dials.lock().expect("dials").clone();
        let ids = self.ids();
        let mut sold = Vec::new();
        let mut sick_news = Vec::new();
        {
            let mut life = self.life.lock().expect("life");
            for id in &ids {
                life.vitals(id);
            }
            let mut sim = self.sim.lock().expect("sim");
            sim.bank.daily(day, &mut life, &self.rules, &dials);
            for id in &ids {
                if crate::bank::rent_in_days(id, day) == 0 {
                    sold.extend(
                        sim.bank
                            .charge_rent(id, day, &mut life, &self.rules, &dials),
                    );
                }
            }
            for (a, what, amount) in crate::daily::Daily::surprises(day, &ids) {
                if what == "sick" {
                    sim.daily.sick.insert(a.clone(), day * 24 + 24 + 12);
                    sick_news.push(a);
                } else {
                    let bill = crate::daily::BILLS[(crate::world::seed(&format!("{a}{day}"))
                        as usize)
                        % crate::daily::BILLS.len()];
                    sold.extend(
                        sim.bank
                            .bill(&a, bill, amount, &mut life, &self.rules, &dials),
                    );
                }
            }
            sim.daily.fade(day, dials.fade_after_days, dials.skill_fade);
            sim.daily.play_hours.clear();
            sim.daily.rolled = Some(day);
        }
        for a in sick_news {
            self.note(&a, "sick", "came down with a cold and stays in bed".into());
        }
        self.remove_furniture(sold);
        // A breakdown among the shared machines.
        let candidates: Vec<String> = {
            let b = self.building.lock().expect("building");
            b.layout
                .objects
                .iter()
                .filter(|o| {
                    crate::daily::BREAKABLE.contains(&o.kind.as_str())
                        && !o.place.starts_with("room-")
                })
                .map(|o| o.id.clone())
                .collect()
        };
        if let Some(obj) = crate::daily::Daily::breakdown(day, &candidates) {
            let now = (self.clock)();
            let what = obj
                .rsplit('/')
                .next()
                .unwrap_or("")
                .split('-')
                .next()
                .unwrap_or("")
                .replace('_', " ");
            let mut sim = self.sim.lock().expect("sim");
            if !sim.daily.is_broken(&obj) {
                sim.daily.broken.push(crate::daily::Broken {
                    object: obj.clone(),
                    since_hour: now / self.ms_per_hour,
                    fixer: None,
                });
                sim.daily.post(
                    now,
                    "",
                    "complaint",
                    &format!("The {what} broke down. Somebody fix it!"),
                );
                drop(sim);
                self.log_event("", "breakdown", &format!("the {what} broke"), None);
            }
        }
    }

    /// Once a building hour: choice points, sleep, journals, speed tests, loopholes, repairs,
    /// rumors, the TV's captions, and the weekly events.
    fn sim_hourly(&self, hour_abs: u64) {
        let now = (self.clock)();
        let day = hour_abs / 24;
        let shared = (hour_abs % 24) as u8;
        let dials = self.dials.lock().expect("dials").clone();
        let weekday = {
            let w = self.world.lock().expect("world");
            w.date_view(day, now).weekday()
        };
        self.settle_feed_bets();
        // Per agent, from what the building shows now.
        struct Seen {
            agent: String,
            i: usize,
            own: u8,
            working: bool,
            walking: bool,
            object: String,
            place: String,
            event: bool,
            doing: String,
        }
        let seen: Vec<Seen> = {
            let b = self.building.lock().expect("building");
            b.walkers
                .iter()
                .enumerate()
                .map(|(i, w)| Seen {
                    agent: w.agent.clone(),
                    i,
                    own: b.hour(now, i),
                    working: w.working,
                    walking: w.walking,
                    object: w.target.clone().unwrap_or_default(),
                    place: w.place.clone(),
                    event: w.event.is_some() || w.house.is_some(),
                    doing: w.doing.clone(),
                })
                .collect()
        };
        let every = dials.choice_every_hours.max(1) as u8;
        for s in &seen {
            // Sleep: hours in its own bed at night (the couch counts for less).
            let night = s.own >= 22 || s.own < 6;
            {
                let mut sim = self.sim.lock().expect("sim");
                if night {
                    let h = if s.walking {
                        0.0
                    } else if s.object.ends_with("/bed-0") {
                        1.0
                    } else if s.object.contains("couch") {
                        0.6
                    } else {
                        0.0
                    };
                    *sim.daily.slept.entry(s.agent.clone()).or_default() += h;
                    *sim.daily.night_seen.entry(s.agent.clone()).or_default() += 1.0;
                }
                if s.own == 7 {
                    let slept = sim.daily.slept.remove(&s.agent).unwrap_or(8.0);
                    let seen = sim.daily.night_seen.remove(&s.agent).unwrap_or(0.0);
                    if seen >= 7.0 && slept < 6.0 {
                        sim.daily.groggy.insert(s.agent.clone());
                    } else {
                        sim.daily.groggy.remove(&s.agent);
                    }
                }
            }
            if s.own == 7
                && self
                    .sim
                    .lock()
                    .expect("sim")
                    .daily
                    .groggy
                    .contains(&s.agent)
            {
                self.note(&s.agent, "sleep", "slept badly and is slow today".into());
            }
            // The TV, read as captions (light version): what it watched becomes a memory.
            if s.doing.contains("TV") || s.doing.contains("watches") {
                let v = self
                    .sim
                    .lock()
                    .expect("sim")
                    .social
                    .pick_video(crate::world::seed(&format!("{}{hour_abs}", s.agent)))
                    .cloned();
                if let Some(v) = v {
                    let cap = v.captions.first().cloned().unwrap_or_default();
                    self.note(&s.agent, "tv", format!("watched {}: {cap}", v.title));
                }
            }
            // Loopholes, found by being in the right place at the right time.
            if !s.walking {
                if s.own == 3 && s.object.contains("coffee_machine") {
                    let mut life = self.life.lock().expect("life");
                    self.sim.lock().expect("sim").bank.loophole(
                        &s.agent,
                        "coffee_glitch",
                        day,
                        &mut life,
                        &dials,
                    );
                }
                if weekday == 1 && s.object.contains("fountain") {
                    let mut life = self.life.lock().expect("life");
                    let mut sim = self.sim.lock().expect("sim");
                    let found_today = sim
                        .bank
                        .finds
                        .iter()
                        .any(|f| f.loophole == "fountain_coins" && f.day == day);
                    if !found_today {
                        sim.bank
                            .loophole(&s.agent, "fountain_coins", day, &mut life, &dials);
                    }
                }
                if weekday == 5
                    && s.object.contains("coffee_machine")
                    && self.sim.lock().expect("sim").daily.house_rule.as_deref()
                        == Some("free_coffee_friday")
                {
                    let mut life = self.life.lock().expect("life");
                    if life.fund >= 1.0 {
                        life.fund -= 1.0;
                        *life.flows.entry("free_coffee".into()).or_default() += 1.0;
                        let v = life.vitals(&s.agent);
                        v.energy = (v.energy + 5.0).min(100.0);
                    }
                }
            }
            // Journal at its own 10 at night.
            if s.own == 22 && !s.working {
                let today: Vec<String> = self
                    .log
                    .lock()
                    .expect("log")
                    .events
                    .iter()
                    .rev()
                    .filter(|e| {
                        e.agent == s.agent
                            && e.day == day
                            && !matches!(e.kind.as_str(), "meal" | "paid")
                    })
                    .take(5)
                    .map(|e| format!("- {}", crate::screen::preview(&e.text, 70)))
                    .collect();
                let menu = Menu::new(
                    "Write tonight's journal entry: two short sentences about your day, in your own words. Reply with the entry only.",
                    vec![],
                    &self.purse(&s.agent, day),
                )
                .with_context(&format!("What happened today:\n{}", today.join("\n")));
                self.ask(
                    &s.agent,
                    "journal",
                    format!("journal:{day}"),
                    menu,
                    vec![],
                    64,
                    String::new(),
                );
            }
            // A speed test at its own 5 in the morning, once (sets its daily calls).
            if s.own == 5 && !self.sim.lock().expect("sim").speed.contains_key(&s.agent) {
                self.speed_test(&s.agent);
            }
            // Choice points every few hours of its own day, when free.
            let free =
                !s.working && !s.event && (9..=21).contains(&s.own) && (s.own - 9) % every == 0;
            let sick = self
                .sim
                .lock()
                .expect("sim")
                .daily
                .is_sick(&s.agent, hour_abs);
            let fresh = self.sim.lock().expect("sim").last_choice.get(&s.agent) != Some(&hour_abs);
            if free && !sick && fresh && !self.sim.lock().expect("sim").waiting(&s.agent, "choice")
            {
                self.sim
                    .lock()
                    .expect("sim")
                    .last_choice
                    .insert(s.agent.clone(), hour_abs);
                let (menu, actions) = self.choice_menu(s.i, &s.agent, day, s.own);
                self.ask(
                    &s.agent,
                    "choice",
                    format!("choice:{hour_abs}"),
                    menu,
                    actions,
                    24,
                    String::new(),
                );
            }
            // Deals falling due: the debtor decides.
            let due: Vec<crate::daily::Deal> = self
                .sim
                .lock()
                .expect("sim")
                .daily
                .deals
                .iter()
                .filter(|d| {
                    d.to == s.agent
                        && d.kind == "loan"
                        && matches!(d.state.as_str(), "accepted" | "late")
                        && d.due_day <= day
                })
                .cloned()
                .collect();
            for d in due {
                if self.sim.lock().expect("sim").waiting(&s.agent, "repay") {
                    break;
                }
                let can = self.life.lock().expect("life").vitals(&s.agent).coins >= d.coins + 1.0;
                let menu = Menu::new(
                    &format!(
                        "You owe {} {:.0} coins from a loan; it is due today.",
                        self.name_of(&d.from),
                        d.coins + 1.0
                    ),
                    vec![
                        "Pay it back".into(),
                        "Ask for more time".into(),
                        "Don't pay".into(),
                    ],
                    &self.purse(&s.agent, day),
                );
                let mut actions = vec![Action::PayBack, Action::AskTime, Action::Default];
                if !can {
                    actions.swap(0, 1);
                }
                let mut menu = menu;
                if !can {
                    menu.options.swap(0, 1);
                }
                self.ask(
                    &s.agent,
                    "repay",
                    format!("repay:{}", d.id),
                    menu,
                    actions,
                    16,
                    d.id.clone(),
                );
            }
            let _ = &s.place;
        }
        self.repairs(
            hour_abs,
            &seen
                .iter()
                .map(|s| {
                    (
                        s.agent.clone(),
                        s.working,
                        s.own,
                        s.object.clone(),
                        s.walking,
                    )
                })
                .collect::<Vec<_>>(),
        );
        self.rumors(hour_abs);
        // Weekly: poker on the building week's Friday night, the lottery on Saturday night, the
        // vote on Sunday at noon, the fantasy league and side-project returns on Sunday night.
        let week = day / 7;
        if weekday == 5 && shared == 19 {
            for s in &seen {
                let coins = self
                    .life
                    .lock()
                    .expect("life")
                    .vitals_of(&s.agent)
                    .map(|v| v.coins)
                    .unwrap_or(0.0);
                if coins >= dials.poker_buy_in * 3.0 && !s.working {
                    let menu = Menu::new(
                        &format!(
                            "Poker night tonight in the break room (buy-in {:.0}).",
                            dials.poker_buy_in
                        ),
                        vec![
                            "Sit it out".into(),
                            "Play careful".into(),
                            "Play bold".into(),
                        ],
                        &self.purse(&s.agent, day),
                    );
                    self.ask(
                        &s.agent,
                        "money",
                        format!("poker:{week}"),
                        menu,
                        vec![
                            Action::SitOut,
                            Action::Style { bold: false },
                            Action::Style { bold: true },
                        ],
                        16,
                        String::new(),
                    );
                }
            }
        }
        if weekday == 5 && shared == 22 {
            let lines = {
                let mut life = self.life.lock().expect("life");
                self.sim.lock().expect("sim").games.poker(
                    week,
                    dials.poker_buy_in,
                    dials.tax,
                    &mut life,
                )
            };
            for l in lines {
                self.log_event("", "poker", &l, None);
            }
        }
        if weekday == 6 && shared == 23 {
            let winner = {
                let mut life = self.life.lock().expect("life");
                self.sim.lock().expect("sim").games.draw(
                    week,
                    dials.lottery_odds,
                    dials.tax,
                    &mut life,
                )
            };
            if let Some(w) = winner {
                let name = self.name_of(&w);
                self.sim.lock().expect("sim").daily.post(
                    now,
                    &w,
                    "win",
                    &format!("{name} won the lottery!"),
                );
            }
        }
        if weekday == 0 && shared == 12 {
            let ids = self.ids();
            self.sim.lock().expect("sim").daily.vote_week = Some(week);
            for a in &ids {
                let mut others: Vec<(String, f64)> = {
                    let w = self.world.lock().expect("world");
                    ids.iter()
                        .filter(|o| *o != a)
                        .map(|o| (o.clone(), w.opinion(a, o)))
                        .collect()
                };
                others.sort_by(|x, y| y.1.total_cmp(&x.1));
                others.truncate(crate::choice::MAX_OPTIONS);
                let options: Vec<String> = others.iter().map(|(o, _)| self.name_of(o)).collect();
                let actions = others
                    .iter()
                    .map(|(o, _)| Action::Vote {
                        for_agent: o.clone(),
                    })
                    .collect();
                let menu = Menu::new(
                    "This week's vote for building leader. Who gets your vote?",
                    options,
                    &self.purse(a, day),
                );
                self.ask(
                    a,
                    "choice",
                    format!("vote:{week}"),
                    menu,
                    actions,
                    16,
                    String::new(),
                );
            }
        }
        if weekday == 0 && shared == 15 {
            let leader = self.sim.lock().expect("sim").daily.count_votes(week);
            if let Some(l) = leader {
                let name = self.name_of(&l);
                self.sim.lock().expect("sim").daily.post(
                    now,
                    &l,
                    "news",
                    &format!("{name} is this week's building leader."),
                );
                self.note(
                    &l,
                    "leader",
                    "was voted building leader for the week".into(),
                );
                let allowed: Vec<&crate::dials::HouseRule> = dials
                    .house_rules
                    .iter()
                    .filter(|h| h.allowed)
                    .take(5)
                    .collect();
                let mut options = vec!["No new house rule".to_owned()];
                let mut actions = vec![Action::Rule { id: String::new() }];
                for h in allowed {
                    options.push(h.title.clone());
                    actions.push(Action::Rule { id: h.id.clone() });
                }
                self.sim.lock().expect("sim").daily.house_rule = None;
                let menu = Menu::new(
                    "You are building leader this week. Set one house rule?",
                    options,
                    &self.purse(&l, day),
                );
                self.ask(
                    &l,
                    "choice",
                    format!("rule:{week}"),
                    menu,
                    actions,
                    16,
                    String::new(),
                );
            }
        }
        if weekday == 0 && shared == 23 {
            let market = self.market.lock().expect("market").clone();
            let mut life = self.life.lock().expect("life");
            let mut sim = self.sim.lock().expect("sim");
            sim.games
                .fantasy_settle(&market.games, dials.tax, &mut life);
            let hours = std::mem::take(&mut sim.daily.hobby_hours);
            sim.bank.dividends(&hours, &mut life);
        }
        // Lobby board: wins, promotions and scams from the last hour (app-written).
        let recent: Vec<crate::log::Event> = self
            .log
            .lock()
            .expect("log")
            .events
            .iter()
            .filter(|e| {
                e.at_ms + self.ms_per_hour > now
                    && matches!(
                        e.kind.as_str(),
                        "big_win" | "poker_win" | "broke" | "loophole"
                    )
            })
            .cloned()
            .collect();
        for e in recent {
            let name = self.name_of(&e.agent);
            let (kind, text) = match e.kind.as_str() {
                "broke" => ("gossip", format!("Heard {name} couldn't make rent.")),
                "loophole" => continue,
                _ => ("win", format!("{name} {}", e.text)),
            };
            let mut sim = self.sim.lock().expect("sim");
            if !sim.daily.board.iter().any(|p| p.text == text) {
                sim.daily.post(now, &e.agent, kind, &text);
            }
        }
    }

    /// Repairs: a free agent goes to fix a broken thing; a day unfixed brings the contractor.
    fn repairs(&self, hour_abs: u64, seen: &[(String, bool, u8, String, bool)]) {
        let now = (self.clock)();
        let broken = self.sim.lock().expect("sim").daily.broken.clone();
        for br in broken {
            let what = br
                .object
                .rsplit('/')
                .next()
                .unwrap_or("")
                .split('-')
                .next()
                .unwrap_or("")
                .replace('_', " ");
            match &br.fixer {
                Some((fixer, since)) if hour_abs > *since => {
                    let there = seen
                        .iter()
                        .any(|(a, _, _, obj, walking)| a == fixer && obj == &br.object && !walking);
                    if there {
                        {
                            let mut life = self.life.lock().expect("life");
                            let pay = 6.0f64.min(life.fund.max(0.0));
                            life.fund -= pay;
                            life.vitals(fixer).coins += pay;
                            *life.flows.entry("repair".into()).or_default() += pay;
                            let mut sim = self.sim.lock().expect("sim");
                            sim.daily.broken.retain(|b| b.object != br.object);
                            sim.daily.practice(fixer, "repairs", 0.5, hour_abs / 24);
                        }
                        self.note(
                            fixer,
                            "repair",
                            format!("fixed the {what} (6 coins from the fund)"),
                        );
                    } else if hour_abs > since + 3 {
                        let mut sim = self.sim.lock().expect("sim");
                        if let Some(b) = sim.daily.broken.iter_mut().find(|b| b.object == br.object)
                        {
                            b.fixer = None;
                        }
                    }
                }
                Some(_) => {}
                None if hour_abs >= br.since_hour + 24 => {
                    {
                        let mut life = self.life.lock().expect("life");
                        let cost = 15.0f64.min(life.fund.max(0.0));
                        life.fund -= cost;
                        *life.flows.entry("contractor".into()).or_default() += cost;
                        self.sim
                            .lock()
                            .expect("sim")
                            .daily
                            .broken
                            .retain(|b| b.object != br.object);
                    }
                    self.log_event(
                        "",
                        "repair",
                        &format!("a contractor fixed the {what} (15 coins from the fund)"),
                        None,
                    );
                }
                None => {
                    let fixer = {
                        let life = self.life.lock().expect("life");
                        seen.iter()
                            .filter(|(_, working, own, _, _)| !working && (8..=21).contains(own))
                            .max_by(|a, b| {
                                let ba = life.vitals_of(&a.0).map(|v| v.body).unwrap_or(0.0);
                                let bb = life.vitals_of(&b.0).map(|v| v.body).unwrap_or(0.0);
                                ba.total_cmp(&bb)
                            })
                            .map(|s| s.0.clone())
                    };
                    if let Some(f) = fixer {
                        {
                            let mut b = self.building.lock().expect("building");
                            if let Some(w) = b.walkers.iter_mut().find(|w| w.agent == f) {
                                w.visit = Some((br.object.clone(), now + self.ms_per_hour * 2));
                                w.visit_doing = Some(format!("fixes the {what}"));
                            }
                        }
                        let mut sim = self.sim.lock().expect("sim");
                        if let Some(b) = sim.daily.broken.iter_mut().find(|b| b.object == br.object)
                        {
                            b.fixer = Some((f.clone(), hour_abs));
                        }
                    }
                }
            }
        }
    }

    /// Rumors in the common rooms: some true (a real line about a third agent), some made up.
    fn rumors(&self, hour_abs: u64) {
        let groups: Vec<Vec<String>> = {
            let b = self.building.lock().expect("building");
            let mut by: BTreeMap<String, Vec<String>> = BTreeMap::new();
            for w in &b.walkers {
                let kind = b.layout.place(&w.place).map(|p| p.kind);
                if !w.working
                    && !w.walking
                    && matches!(kind, Some(PlaceKind::BreakRoom | PlaceKind::Cafeteria))
                {
                    by.entry(w.place.clone()).or_default().push(w.agent.clone());
                }
            }
            by.into_values().filter(|v| v.len() >= 2).collect()
        };
        let ids = self.ids();
        for g in groups {
            let seed = format!("rumor/{hour_abs}/{}", g.join(","));
            if unit(&seed) >= 0.3 {
                continue;
            }
            let speaker = &g[0];
            let listener = &g[1];
            let Some(about) = ids.iter().find(|a| !g.contains(a)).cloned() else {
                continue;
            };
            let real = if unit(&format!("{seed}/true")) < 0.6 {
                self.log
                    .lock()
                    .expect("log")
                    .events
                    .iter()
                    .rev()
                    .find(|e| {
                        e.agent == about && !matches!(e.kind.as_str(), "meal" | "paid" | "choice")
                    })
                    .map(|e| crate::screen::preview(&e.text, 60))
            } else {
                None
            };
            let text = {
                let mut sim = self.sim.lock().expect("sim");
                let r = sim
                    .daily
                    .new_rumor(&self.name_of(&about), real.as_deref(), &seed);
                let t = r.text.clone();
                let id = r.id;
                if let Some(r) = sim.daily.rumors.iter_mut().find(|r| r.id == id) {
                    r.heard_by.insert(listener.clone());
                }
                t
            };
            self.world.lock().expect("world").nudge(
                listener,
                &about,
                if real.is_some() { 0.5 } else { -0.5 },
            );
            self.note(
                listener,
                "rumor",
                format!("heard from {}: {text}", self.name_of(speaker)),
            );
        }
    }

    /// The 30-second speed test (rule 10): one call asking for about 48 tokens; its tokens per
    /// second set the agent's daily calls.
    pub(super) fn speed_test(&self, agent: &str) {
        let identity = String::new();
        let now = (self.clock)();
        self.sim
            .lock()
            .expect("sim")
            .speed
            .insert(agent.into(), 0.0);
        let sent = self.hq.think(
            agent,
            crate::hq::Thought::Ask {
                tag: "speed".into(),
                kind: "check".into(),
                prompt: "Count from one to twenty in words, separated by spaces.".into(),
                options: vec![],
                max_tokens: 48,
            },
            identity,
        );
        if !sent {
            self.sim.lock().expect("sim").speed.remove(agent);
        }
        let _ = now;
    }

    fn speed_result(&self, r: &Reply) {
        if r.error.is_some() || r.ms == 0 {
            self.sim.lock().expect("sim").speed.remove(&r.agent);
            return;
        }
        let tps = r.tokens_out as f64 / (r.ms as f64 / 1000.0).max(0.1);
        let calls = crate::choice::Budget::from_speed(tps);
        {
            let mut sim = self.sim.lock().expect("sim");
            sim.speed
                .insert(r.agent.clone(), (tps * 10.0).round() / 10.0);
            sim.budget.allowance.insert(r.agent.clone(), calls);
        }
        self.note(
            &r.agent,
            "check",
            format!("speed test: {tps:.1} tokens a second, so {calls} calls a day"),
        );
    }

    // ---- views for the console ----

    pub(super) fn sim_view(&self) -> Value {
        let now = (self.clock)();
        let day = now / (self.ms_per_hour * 24);
        let dials = self.dials.lock().expect("dials").clone();
        let sim = self.sim.lock().expect("sim");
        let budget: BTreeMap<String, Value> = self
            .ids()
            .iter()
            .map(|a| {
                (
                    a.clone(),
                    json!({
                        "used": if sim.budget.day == day { sim.budget.used_by(a) } else { 0 },
                        "allowance": sim.budget.allowance_of(a, dials.calls_per_day),
                        "by_kind": sim.budget.used.get(a),
                        "cut": sim.budget.cut.get(a),
                        "speed": sim.speed.get(a),
                    }),
                )
            })
            .collect();
        json!({
            "budget": budget,
            "board": sim.daily.board.iter().rev().take(30).collect::<Vec<_>>(),
            "leader": sim.daily.leader, "house_rule": sim.daily.house_rule,
            "broken": sim.daily.broken,
            "jackpot": sim.games.jackpot,
            "games": sim.games.boards, "results": sim.games.results,
            "art": sim.daily.art.iter().rev().take(16).collect::<Vec<_>>(),
            "deals": sim.daily.deals.iter().rev().take(20).collect::<Vec<_>>(),
            "social": {"queue": sim.social.queue, "done": sim.social.done.iter().rev().take(30).collect::<Vec<_>>(),
                "browser": sim.social.browser, "accounts": sim.social.accounts},
        })
    }

    /// The owner's view of the safety net and loopholes (agents never see this).
    /// Where the art drop-ins live: `art/` beside the data folder.
    pub(super) fn art_dir(&self) -> std::path::PathBuf {
        self.data_dir
            .parent()
            .map(|p| p.join("art"))
            .unwrap_or_else(|| std::path::PathBuf::from("art"))
    }

    pub(super) fn manager_view(&self) -> Value {
        let dials = self.dials.lock().expect("dials").clone();
        let sim = self.sim.lock().expect("sim");
        let life = self.life.lock();
        let flows = life.map(|l| l.flows.clone()).unwrap_or_default();
        json!({
            "dials": dials,
            "finds": sim.bank.finds.iter().rev().take(50).collect::<Vec<_>>(),
            "accounts": sim.bank.accounts,
            "rumors": sim.daily.rumors.iter().rev().take(20).collect::<Vec<_>>(),
            "stipend_paid": flows.get("stipend"),
            "paused": dials.paused(),
        })
    }

    pub(super) fn agent_sim(&self, id: &str) -> Value {
        let sim = self.sim.lock().expect("sim");
        let job = sim.daily.jobs.get(id).cloned().unwrap_or_default();
        json!({
            "letter": self.ids().iter().position(|a| a == id).map(|i| ((b'A' + (i as u8 % 26)) as char).to_string()),
            "job": {"title": job.title(), "level": job.level, "good": job.good},
            "skills": sim.daily.skills.get(id),
            "made": sim.made.get(id).map(|v| v.iter().rev().take(12).collect::<Vec<_>>()),
            "journal": sim.daily.journals.get(id).map(|v| v.iter().rev().take(7).collect::<Vec<_>>()),
            "account": sim.bank.account_of(id),
            "sick": sim.daily.sick.get(id), "groggy": sim.daily.groggy.contains(id),
            "art": sim.daily.art.iter().filter(|a| a.agent == id).rev().take(6).collect::<Vec<_>>(),
            "hobby": self.hobby(id),
            "posts": sim.social.done.iter().filter(|q| q.agent == id).rev().take(10).collect::<Vec<_>>(),
            "accounts": sim.social.accounts.iter().filter(|a| a.agent == id).collect::<Vec<_>>(),
        })
    }

    /// The owner's own character (item 14): how he looks; the console walks him round.
    pub(super) fn manager_walker(&self, _now: u64) -> Value {
        let looks = self.looks();
        json!({"name": "cfg", "look": looks.get("manager").cloned().unwrap_or(Value::Null)})
    }

    /// Character looks (item 13): per agent (and "manager"), the layers chosen in the console's
    /// character editor. Kept in `data/looks.json`.
    pub(super) fn looks(&self) -> serde_json::Map<String, Value> {
        std::fs::read_to_string(self.data_dir.join("looks.json"))
            .ok()
            .and_then(|t| serde_json::from_str(&t).ok())
            .unwrap_or_default()
    }

    pub(super) fn set_look(&self, who: &str, look: Value) -> Result<(), String> {
        if who != "manager" && self.hq.agent(who).is_none() {
            return Err("no such agent".into());
        }
        let Value::Object(fields) = &look else {
            return Err("a look is an object of layer names to choices".into());
        };
        const LAYERS: [&str; 8] = [
            "skin",
            "body",
            "outfit",
            "outfit_color",
            "hair",
            "hair_color",
            "face",
            "accessory",
        ];
        for (k, v) in fields {
            if !LAYERS.contains(&k.as_str()) || !(v.is_string() || v.is_u64()) {
                return Err(format!("{k} is not a layer this editor knows"));
            }
        }
        let mut all = self.looks();
        all.insert(who.into(), look);
        std::fs::write(
            self.data_dir.join("looks.json"),
            serde_json::to_vec_pretty(&all).map_err(|e| e.to_string())?,
        )
        .map_err(|e| e.to_string())
    }

    pub(super) fn market_json(&self) -> Value {
        serde_json::to_value(&*self.market.lock().expect("market")).unwrap_or_default()
    }
}
