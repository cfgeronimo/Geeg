//! The console's server: one small local HTTP server for the live view and for tasks from any
//! sender (`GHQ.md`, section 14). It listens on the laptop's own address by default.

use std::collections::BTreeMap;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde::Deserialize;
use serde_json::{Value, json};
use tiny_http::{Header, Method, Request, Response, Server};

use crate::actions::ACTIONS;
use crate::building::{Added, Building, DECOR, Overrides, Signal, place_kind};
use crate::hq::{Hq, TaskState};
use crate::life::{Life, LifeRules, Spot};
use crate::net::{self, Health};
use crate::office::{Activity, TaskPacket};
use crate::profile::{MoodInputs, mood};
use crate::spec::{ModelBinding, Persona};

const CONSOLE: &str = include_str!("../console/index.html");

mod simstep;

pub struct App {
    pub hq: Arc<Hq>,
    pub building: Mutex<Building>,
    pub health: Mutex<Vec<Health>>,
    pub overrides: Mutex<Overrides>,
    pub data_dir: PathBuf,
    /// When set, every POST must carry it.
    pub token: Option<String>,
    pub clock: crate::office::Clock,
    pub life: Mutex<Life>,
    pub rules: LifeRules,
    /// Tasks the owner has graded, so a grade counts once.
    graded: Mutex<std::collections::BTreeSet<String>>,
    /// Pay already given per task, for grading.
    paid: Mutex<std::collections::BTreeMap<String, (String, f64)>>,
    ms_per_hour: u64,
    /// Off in the demo: stand-in models have no server to check.
    pub check_health: bool,
    /// The building day each agent last chose its free time.
    chose_on: Mutex<Vec<u64>>,
    /// Place designs from `catalog/places/`, and the places built from them.
    pub designs: Vec<crate::places::PlaceDesign>,
    pub built: Mutex<Vec<crate::places::Built>>,
    /// The calendar, events and opinions (`world`).
    pub world: Mutex<crate::world::World>,
    /// Real talks between agents, their log and today's counts. Locked last.
    pub talks: Mutex<crate::talk::Talks>,
    /// Building-hour and building-day bookkeeping for the world's hourly and daily steps.
    world_clock: Mutex<WorldClock>,
    /// The manager's dials (`dials`): changed only from the console.
    pub dials: Arc<Mutex<crate::dials::Dials>>,
    /// The one event log (`log`).
    pub log: Mutex<crate::log::Log>,
    /// Everything the clean list added (`sim`). Locked after world, before log and talks.
    pub sim: Mutex<crate::sim::Sim>,
    /// The recorded real-world feed (`feed`), and the market as agents see it now.
    pub feed: Mutex<crate::feed::Store>,
    market: Mutex<simstep::MarketView>,
    /// The sim's own hour and day bookkeeping.
    sim_clock: Mutex<simstep::SimClock>,
}

/// Two agents the world step picked for a real talk.
pub struct TalkStart {
    pub a: String,
    pub b: String,
    pub place: String,
    pub day: u64,
}

/// What the world step has already done, so each thing happens once.
#[derive(Default)]
struct WorldClock {
    hour: Option<u64>,
    /// Per agent: the building day it last went shopping.
    shopped: BTreeMap<String, u64>,
    /// Per agent: the built place it has paid to be in now.
    inside: BTreeMap<String, String>,
    /// (day, giver) pairs that gave a birthday present.
    gifted: std::collections::BTreeSet<(u64, String)>,
    /// Holidays already paid out, by building day.
    holiday_paid: Option<u64>,
    upkeep_paid: Option<u64>,
    /// (day, a, b): pairs that already have today's "spent an hour together" memory.
    together: std::collections::BTreeSet<(u64, String, String)>,
    /// The building hour a talk was last started in.
    talk_hour: Option<u64>,
}

/// What the app is started with.
pub struct AppOptions {
    /// Offices, records, vitals, layout changes and built places.
    pub data_dir: PathBuf,
    /// Place designs (`catalog/places`).
    pub places_dir: PathBuf,
    pub rules: LifeRules,
    /// Real milliseconds per building hour.
    pub ms_per_hour: u64,
    /// When set, every POST must carry it.
    pub token: Option<String>,
    /// Off in the demo: stand-in models have no server to check.
    pub check_health: bool,
}

/// The building as it stands: the shipped plan, then the built places in order, then the owner's
/// furniture changes. Returns what no longer fits.
fn fresh_layout(
    agents: &[(String, String)],
    designs: &[crate::places::PlaceDesign],
    built: &[crate::places::Built],
    overrides: &Overrides,
) -> (crate::building::Layout, Vec<String>) {
    let mut layout = crate::building::Layout::new(agents);
    let mut skipped = Vec::new();
    for b in built {
        match designs.iter().find(|d| d.id == b.design) {
            Some(d) => {
                if layout.add_venue(d).is_err() {
                    skipped.push(b.id.clone());
                }
            }
            None => skipped.push(b.id.clone()),
        }
    }
    skipped.extend(layout.apply(overrides));
    (layout, skipped)
}

impl App {
    pub fn new(hq: Arc<Hq>, o: AppOptions, clock: crate::office::Clock) -> Arc<App> {
        let AppOptions {
            data_dir,
            places_dir,
            rules,
            ms_per_hour,
            token,
            check_health,
        } = o;
        let (data_dir, places_dir) = (data_dir.as_path(), places_dir.as_path());
        let (designs, problems) = crate::places::load_dir(places_dir);
        for p in problems {
            eprintln!("place skipped: {p}");
        }
        let built = crate::places::load_built(&data_dir.join("places.json"));
        let agents: Vec<(String, String)> = hq
            .agents()
            .iter()
            .map(|a| {
                let s = a.spec.lock().expect("spec");
                (s.id.clone(), s.name.clone())
            })
            .collect();
        let mut building = Building::new(&agents, ms_per_hour);
        let overrides: Overrides = std::fs::read_to_string(data_dir.join("building.json"))
            .ok()
            .and_then(|t| serde_json::from_str(&t).ok())
            .unwrap_or_default();
        building.layout = fresh_layout(&agents, &designs, &built, &overrides).0;
        for (i, a) in hq.agents().iter().enumerate() {
            let s = a.spec.lock().expect("spec");
            building.walkers[i].likes = s
                .persona
                .likes
                .iter()
                .filter_map(|l| place_kind(l))
                .collect();
            building.walkers[i].lines = s.persona.lines.clone();
            building.walkers[i].ritual =
                s.persona.ritual.as_ref().and_then(|r| {
                    place_kind(&r.place).map(|k| (r.hour.min(23), k, r.action.clone()))
                });
        }
        let n = hq.agents().len();
        let app = Arc::new(App {
            hq,
            building: Mutex::new(building),
            health: Mutex::new(vec![Health::NotChecked; n]),
            overrides: Mutex::new(overrides),
            data_dir: data_dir.to_path_buf(),
            token,
            clock,
            life: Mutex::new(Life::load(&data_dir.join("life.json"))),
            rules,
            graded: Mutex::default(),
            paid: Mutex::default(),
            ms_per_hour: ms_per_hour.max(1000),
            check_health,
            chose_on: Mutex::new(vec![u64::MAX; n]),
            designs,
            built: Mutex::new(built),
            world: Mutex::new(crate::world::World::load(&data_dir.join("world.json"))),
            talks: Mutex::new(crate::talk::Talks::load(&data_dir.join("talks.json"))),
            world_clock: Mutex::default(),
            dials: Arc::new(Mutex::new(crate::dials::Dials::load(
                &data_dir.join("dials.json"),
            ))),
            log: Mutex::new(crate::log::Log::open(data_dir)),
            sim: Mutex::new(crate::sim::Sim::load(&data_dir.join("sim.json"))),
            feed: Mutex::new(crate::feed::Store::open(&data_dir.join("feed"))),
            market: Mutex::default(),
            sim_clock: Mutex::default(),
        });
        app.after_start();
        app
    }

    /// Life goes on: pay for ended tasks, hunger, rest, training, meals. Runs with the building's
    /// clock. Returns true when something worth saving changed.
    fn live(&self, dt: f32) {
        let hours = f64::from(dt) * 1000.0 / self.ms_per_hour as f64;
        let mut life = self.life.lock().expect("life");
        let rush = self.world.lock().expect("world").is_on("rush_job");
        for (agent, outcome) in self.hq.take_ended() {
            // A part of a job another agent handed on is paid by that agent (hiring), not by
            // the outside: the whole job's pay already reaches the hirer.
            let hirer = self
                .hq
                .task(&outcome.task)
                .and_then(|t| t.parent)
                .and_then(|p| self.hq.task(&p))
                .map(|t| t.agent)
                .filter(|h| h != &agent);
            if let Some(hirer) = hirer {
                let paid = life.hire_paid(&hirer, &agent, &outcome, &self.rules);
                let w = &self.rules.world;
                let good = outcome.status == crate::office::Status::Succeeded && paid > 0.0;
                let by = if good { w.hire_good } else { w.hire_bad };
                let mut world = self.world.lock().expect("world");
                world.nudge_both(&hirer, &agent, by, w);
                let how = if good {
                    "it went well"
                } else {
                    "it did not go well"
                };
                world.people.push((
                    hirer.clone(),
                    agent.clone(),
                    "teamwork",
                    format!("hired {agent} for part of a job; {how}"),
                ));
                world.people.push((
                    agent.clone(),
                    hirer.clone(),
                    "teamwork",
                    format!("did part of a job for {hirer}; {how}"),
                ));
                continue;
            }
            let pay_scale = self.dials.lock().expect("dials").pay_scale;
            let job_factor = self
                .sim
                .lock()
                .expect("sim")
                .daily
                .jobs
                .get(&agent)
                .map(|j| j.pay_factor())
                .unwrap_or(1.0);
            let factor = if rush {
                self.rules.market.rush_factor
            } else {
                1.0
            } * pay_scale
                * job_factor;
            let mine = life.task_ended_at(&agent, &outcome, &self.rules, factor);
            self.task_ended_sim(&agent, &outcome);
            self.paid.lock().expect("paid").insert(
                outcome.task.clone(),
                (agent, mine / (1.0 - self.rules.fund_share).max(0.01)),
            );
        }
        let (heat, cold, outage) = {
            let w = self.world.lock().expect("world");
            (
                w.is_on("heat_wave"),
                w.is_on("cold_snap"),
                w.is_on("power_outage"),
            )
        };
        let mut b = self.building.lock().expect("building");
        let mut eat = Vec::new();
        let mut go_eat = Vec::new();
        for (i, w) in b.walkers.iter().enumerate() {
            let place_kind = b
                .layout
                .place(&w.place)
                .map(|p| p.kind)
                .unwrap_or(crate::building::PlaceKind::Corridor);
            let obj = w
                .target
                .as_ref()
                .and_then(|t| b.layout.objects.iter().find(|o| &o.id == t))
                .map(|o| o.kind.clone())
                .unwrap_or_default();
            let spot = match (w.working || w.walking, Spot::of(&obj, place_kind)) {
                (true, _) => Spot::Other,
                // No power, no treadmill.
                (false, Spot::Gym) if outage => Spot::Other,
                (false, s) => s,
            };
            life.pass(&w.agent, hours, spot, &self.rules);
            if heat {
                life.vitals(&w.agent).hunger += self.rules.hunger_per_hour * 0.25 * hours;
            }
            if cold && matches!(spot, Spot::Bed | Spot::Seat) {
                let v = life.vitals(&w.agent);
                v.energy = (v.energy - self.rules.rest_per_hour_seat * 0.5 * hours).max(0.0);
            }
            let v = life.vitals(&w.agent).clone();
            if !w.working && v.hungry(&self.rules) {
                if place_kind == crate::building::PlaceKind::Cafeteria && !w.walking {
                    eat.push(w.agent.clone());
                } else if w.visit.is_none() {
                    go_eat.push(i);
                }
            }
        }
        let mut sold = Vec::new();
        for agent in eat {
            // Can't pay for food: sell the newest decor back first, then try again.
            if !life.eat(&agent, &self.rules)
                && let Some(id) = life.sell_back(&agent, &self.rules)
            {
                sold.push(id);
                life.eat(&agent, &self.rules);
            }
        }
        let now = (self.clock)();
        for i in go_eat {
            if let Some(table) = b
                .layout
                .objects
                .iter()
                .find(|o| o.kind == "counter")
                .map(|o| o.id.clone())
            {
                b.walkers[i].visit = Some((table, now + self.ms_per_hour));
            }
        }
        {
            let sim = self.sim.lock().expect("sim");
            for w in b.walkers.iter_mut() {
                let groggy = sim.daily.groggy.contains(&w.agent);
                w.speed = life.vitals(&w.agent).speed() * if groggy { 0.75 } else { 1.0 };
            }
        }
        drop(b);
        for id in sold {
            let _ = self.layout_change(|o, _| {
                o.added.retain(|a| a.id != id);
                Ok(())
            });
        }
        // Thinking: once a building day, at the agent's 6 o'clock, it plans its free time from
        // its memories; and when enough has happened, it reflects (capped per day). Only agents
        // whose model is allowed by `free_time_choice` think; the rest keep the scripted routine.
        let day = now / (self.ms_per_hour * 24);
        let mode = self.rules.free_time_choice.as_str();
        let half_life = (self.rules.memory_half_life_hours * self.ms_per_hour as f64) as u64;
        let mut chose = self.chose_on.lock().expect("chose");
        let b = self.building.lock().expect("building");
        for (i, a) in self.hq.agents().iter().enumerate() {
            let spec = a.spec.lock().expect("spec").clone();
            let allowed = match mode {
                "all" => true,
                "local" => matches!(
                    spec.model.adapter,
                    crate::spec::AdapterKind::OpenaiCompatible | crate::spec::AdapterKind::Scripted
                ),
                _ => false,
            };
            if !allowed || b.hour(now, i) < 6 {
                continue;
            }
            let mut rec = a.record.lock().expect("record");
            let plan_due = chose.get(i) != Some(&day);
            let reflections_today = if rec.reflections.0 == day {
                rec.reflections.1
            } else {
                0
            };
            let reflect_due = !plan_due
                && rec.importance_since_reflection >= self.rules.reflect_at_importance
                && reflections_today < self.rules.reflections_per_day;
            if !plan_due && !reflect_due {
                continue;
            }
            let query = if plan_due {
                format!("{} free time", spec.persona.likes.join(" "))
            } else {
                String::new()
            };
            let recalled = crate::memory::recall(
                &rec.history,
                now,
                half_life,
                &query,
                self.rules.memories_in_prompt,
            );
            let identity = crate::memory::who_i_am(&rec.history);
            let thought = if plan_due {
                let mut memories = crate::memory::as_lines(&recalled, self.rules.memory_line_chars);
                // One older memory the scores would not bring back (seeded by day and agent).
                if let Some(old) = crate::memory::older_memory(
                    &rec.history,
                    now,
                    self.ms_per_hour * 24,
                    &recalled,
                    crate::world::seed(&format!("{day}/{}", a.id())),
                ) {
                    memories.push_str(&format!(
                        "\n- From longer ago: {}",
                        crate::screen::preview(&old.text, self.rules.memory_line_chars)
                    ));
                }
                crate::hq::Thought::Plan {
                    memories,
                    menu: self.free_time_menu(),
                }
            } else {
                crate::hq::Thought::Reflect {
                    numbered: crate::memory::as_numbered(&recalled, self.rules.memory_line_chars),
                    count: recalled.len(),
                }
            };
            if self.hq.think(&a.id(), thought, identity) {
                if plan_due {
                    chose[i] = day;
                } else {
                    rec.reflections = (day, reflections_today + 1);
                }
            }
        }
        drop(b);
        drop(chose);
        let picked = self.hq.take_choices();
        if !picked.is_empty() {
            let built = self.built.lock().expect("built").clone();
            let mut b = self.building.lock().expect("building");
            for (agent, places) in picked {
                if let Some(w) = b.walkers.iter_mut().find(|w| w.agent == agent) {
                    let plan: Vec<(u8, crate::building::PlaceKind)> = places
                        .iter()
                        .filter_map(|p| {
                            place_kind(p).or_else(|| {
                                built
                                    .iter()
                                    .any(|b| &b.design == p)
                                    .then_some(crate::building::PlaceKind::Venue)
                            })
                        })
                        .zip(crate::building::Building::FLEX_HOURS.iter())
                        .map(|(k, h)| (*h, k))
                        .collect();
                    w.plan = (!plan.is_empty()).then_some(plan);
                }
            }
        }
        let news = std::mem::take(&mut life.news);
        let people = std::mem::take(&mut self.world.lock().expect("world").people);
        for (agent, kind, text) in news {
            self.log_event(&agent, kind, &text, None);
            if let Some(a) = self.hq.agent(&agent) {
                a.record.lock().expect("record").note(now, kind, text);
            }
        }
        for (agent, other, kind, text) in people {
            self.log_event(&agent, kind, &text, None);
            if let Some(a) = self.hq.agent(&agent) {
                a.record
                    .lock()
                    .expect("record")
                    .note_about(now, kind, text, &other);
            }
        }
    }

    fn save_life(&self) {
        let life = self.life.lock().expect("life").clone();
        let _ = life.save(&self.data_dir.join("life.json"));
        let world = self.world.lock().expect("world").clone();
        let _ = world.save(&self.data_dir.join("world.json"));
        let talks = self.talks.lock().expect("talks").clone();
        let _ = talks.save(&self.data_dir.join("talks.json"));
        let sim = self.sim.lock().expect("sim").clone();
        let _ = sim.save(&self.data_dir.join("sim.json"));
        for a in self.hq.agents() {
            let rec = a.record.lock().expect("record").clone();
            let _ = crate::profile::Records::at(&self.hq.memory_dir()).save(&a.id(), &rec);
        }
    }

    fn signals(&self) -> Vec<Signal> {
        self.hq
            .agents()
            .iter()
            .map(|a| {
                let activity = a.board.lock().expect("board").status.activity;
                let busy = a.is_busy() || a.queue_len() > 0;
                Signal {
                    has_work: busy,
                    activity: if busy { activity } else { Activity::Idle },
                }
            })
            .collect()
    }

    /// Starts the building's clock (10 steps a second) and the phone checks (every 30 s).
    pub fn start_background(self: &Arc<App>, health_every: Duration) {
        /// A model that did not answer is asked again after this long.
        const REASK: Duration = Duration::from_secs(300);
        let app = self.clone();
        std::thread::spawn(move || {
            let mut last = Instant::now();
            let mut saved = Instant::now();
            loop {
                std::thread::sleep(Duration::from_millis(100));
                let dt = last.elapsed().as_secs_f32().min(1.0);
                last = Instant::now();
                let signals = app.signals();
                let now = (app.clock)();
                app.building
                    .lock()
                    .expect("building")
                    .step(now, dt, &signals);
                app.hq.tick();
                app.live(dt);
                if let Some(t) = app.world_step() {
                    App::start_talk(&app, t);
                }
                app.sim_step();
                if saved.elapsed() > Duration::from_secs(10) {
                    app.save_life();
                    saved = Instant::now();
                }
            }
        });
        let app = self.clone();
        std::thread::spawn(move || {
            // Every model is asked one real question at start; one that failed is asked again
            // after `REASK` (a model change asks on its own, in `Hq::plug`).
            for a in app.hq.agents() {
                app.hq.probe(&a.id());
            }
            let mut asked: Vec<Instant> = vec![Instant::now(); app.hq.agents().len()];
            loop {
                for (i, a) in app.hq.agents().iter().enumerate() {
                    let failed = a.answers.lock().expect("answers").state == "no_answer";
                    if failed && asked[i].elapsed() >= REASK && app.hq.probe(&a.id()) {
                        asked[i] = Instant::now();
                    }
                }
                let bindings: Vec<ModelBinding> = app
                    .hq
                    .agents()
                    .iter()
                    .map(|a| a.spec.lock().expect("spec").model.clone())
                    .collect();
                let results: Vec<Health> = if app.check_health {
                    bindings.iter().map(net::check).collect()
                } else {
                    vec![Health::NotChecked; bindings.len()]
                };
                *app.health.lock().expect("health") = results;
                std::thread::sleep(health_every);
            }
        });
    }

    /// Everything the overhead view needs, a few times a second. Kept small: the newest five
    /// screen lines per agent, not the whole log.
    pub fn state(&self) -> Value {
        let now = (self.clock)();
        // Locks in the one order used everywhere: life, building, world.
        let mut life = self.life.lock().expect("life");
        let building = self.building.lock().expect("building");
        let world = self.world.lock().expect("world");
        let health = self.health.lock().expect("health").clone();
        let approvals = self.hq.approvals.pending();
        let fund = life.fund;
        let agents: Vec<Value> = self
            .hq
            .agents()
            .iter()
            .enumerate()
            .map(|(i, a)| {
                let spec = a.spec.lock().expect("spec").clone();
                let board = a.board.lock().expect("board");
                let st = &board.status;
                let record = a.record.lock().expect("record");
                let waiting = approvals.iter().any(|p| p.agent == spec.id);
                let vitals = life.vitals(&spec.id).clone();
                let (m, why) = mood(
                    &record,
                    &MoodInputs {
                        working: a.is_busy(),
                        waiting_for_owner: waiting,
                        now_ms: now,
                        tired: vitals.tired(&self.rules),
                        hungry: vitals.hungry(&self.rules),
                    },
                );
                json!({
                    "id": spec.id, "name": spec.name, "placement": spec.placement.label(),
                    "specialties": spec.specialties, "style": spec.style, "model": st.model,
                    "health": health.get(i), "answers": *a.answers.lock().expect("answers"),
                    "queue": a.queue_len(), "busy": a.is_busy(),
                    "status": {"activity": st.activity, "since_ms": st.since_ms, "task": st.task,
                        "goal": st.goal, "source": st.source, "turn": st.turn, "todo": st.todo,
                        "said": st.said, "tokens_in": st.tokens_in, "tokens_out": st.tokens_out,
                        "done": st.tasks_done, "failed": st.tasks_failed},
                    "walker": building.walkers.get(i),
                    "hour": building.hour(now, i),
                    "mood": m, "mood_why": why, "level": record.level(), "xp": record.xp(),
                    "recent": board.recent(5),
                    "vitals": vitals,
                })
            })
            .collect();
        json!({
            "now_ms": now,
            "agents": agents,
            "approvals": approvals,
            "power": self.hq.power.running(),
            "tasks": self.hq.recent_tasks(15),
            "fund": fund,
            "prices": {"furniture": self.rules.furniture_price, "meal": self.rules.meal_price},
            "world": self.world_summary(&world, now),
            "manager": self.manager_walker(now),
            "ms_per_hour": self.ms_per_hour,
        })
    }

    fn agent_detail(&self, id: &str) -> Option<Value> {
        let a = self.hq.agent(id)?;
        let (owned, bets) = {
            let mut life = self.life.lock().expect("life");
            let bets: Vec<crate::market::Bet> = life
                .bets
                .iter()
                .filter(|b| b.agent == id)
                .cloned()
                .collect();
            (life.vitals(id).owned.clone(), bets)
        };
        let opinions: Vec<Value> = self
            .world
            .lock()
            .expect("world")
            .opinions_of(id, &self.rules.world)
            .into_iter()
            .map(
                |(who, score, label)| json!({"agent": who, "score": score.round(), "label": label}),
            )
            .collect();
        let record = a.record.lock().expect("record").clone();
        // A card about each other agent, as the agent itself would use it in a talk.
        let cards: Vec<Value> = {
            let world = self.world.lock().expect("world");
            let talks = self.talks.lock().expect("talks");
            self.hq
                .agents()
                .iter()
                .filter(|o| o.id() != id)
                .map(|o| {
                    let other = o.id();
                    let name = o.spec.lock().expect("spec").name.clone();
                    let label = world.label(id, &other, &self.rules.world);
                    json!({
                        "agent": other, "name": name, "label": label,
                        "score": world.opinion(id, &other).round(),
                        "card": crate::memory::card(&record.history, &other, &name, label,
                            talks.last_said(&other, id)),
                    })
                })
                .collect()
        };
        let answers = a.answers.lock().expect("answers").clone();
        let spec = a.spec.lock().expect("spec").clone();
        let board = a.board.lock().expect("board");
        let building = self.building.lock().expect("building");
        let i = self.hq.agents().iter().position(|x| x.id() == id)?;
        let idle: Vec<(String, f32)> = building.walkers[i]
            .idle_seconds
            .iter()
            .map(|(k, v)| (format!("{k:?}"), *v))
            .collect();
        Some(json!({
            "spec": spec, "status": board.status, "record": record, "level": record.level(),
            "xp": record.xp(), "events": board.recent(200), "files": list_files(&a.workspace_root),
            "free_time": idle, "plan": building.walkers[i].plan,
            "day_plan": record.latest("plan"), "reflections": record.history.iter().rev()
                .filter(|e| e.kind == "reflection").take(4).collect::<Vec<_>>(),
            "memories": crate::memory::recall(&record.history, (self.clock)(),
                (self.rules.memory_half_life_hours * self.ms_per_hour as f64) as u64, "", 8),
            "opinions": opinions, "owned": owned, "bets": bets,
            "cards": cards, "calls": record.calls, "answers": answers,
            "who_i_am": crate::memory::who_i_am(&record.history),
        }))
    }
}

/// Files in an office, for its computer. The room's own folder is left out.
fn list_files(root: &Path) -> Vec<Value> {
    let mut out = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = std::fs::read_dir(&dir) else {
            continue;
        };
        for e in entries.flatten() {
            let p = e.path();
            let rel = p
                .strip_prefix(root)
                .map(|r| r.to_string_lossy().replace('\\', "/"))
                .unwrap_or_default();
            if rel == ".room" || rel.starts_with(".room/") {
                continue;
            }
            let Ok(m) = std::fs::symlink_metadata(&p) else {
                continue;
            };
            if m.is_dir() {
                stack.push(p);
            } else if m.is_file() {
                out.push(json!({"path": rel, "bytes": m.len()}));
            }
            if out.len() >= 300 {
                return out;
            }
        }
    }
    out.sort_by(|a, b| a["path"].as_str().cmp(&b["path"].as_str()));
    out
}

/// The art folders the console looks in (item 21). Tiles are 128x64, furniture 128x128, and
/// character layers 512x768, all PNG; the console tints them. See `art/README.md`.
const ART_FOLDERS: [&str; 8] = [
    "tiles",
    "furniture",
    "skin",
    "body",
    "outfit",
    "hair",
    "face",
    "accessory",
];

/// Art files present, by folder: `folder/name.png`.
fn art_files(dir: &std::path::Path) -> Vec<String> {
    let mut out = Vec::new();
    for sub in ART_FOLDERS {
        if let Ok(rd) = std::fs::read_dir(dir.join(sub)) {
            for e in rd.flatten() {
                let name = e.file_name().to_string_lossy().to_string();
                if name.ends_with(".png") && !name.starts_with('.') {
                    out.push(format!("{sub}/{name}"));
                }
            }
        }
    }
    out.sort();
    out
}

/// A page on this same machine (Geeg's laptop app showing GHQ as a live window, item 53) may
/// read GHQ's answers; nothing else may, and nobody may change anything this way.
fn local_origin(req: &Request) -> Option<String> {
    if *req.method() != Method::Get {
        return None;
    }
    let o = req
        .headers()
        .iter()
        .find(|h| h.field.equiv("Origin"))?
        .value
        .as_str()
        .to_owned();
    let rest = o
        .strip_prefix("http://127.0.0.1:")
        .or_else(|| o.strip_prefix("http://localhost:"))?;
    rest.chars().all(|c| c.is_ascii_digit()).then_some(o)
}

fn respond(req: Request, code: u16, body: &Value) {
    let text = body.to_string();
    let mut resp = Response::from_string(text)
        .with_status_code(code)
        .with_header(Header::from_bytes("Content-Type", "application/json").expect("header"))
        .with_header(Header::from_bytes("Cache-Control", "no-store").expect("header"));
    if let Some(o) = local_origin(&req) {
        resp = resp.with_header(
            Header::from_bytes("Access-Control-Allow-Origin", o.as_bytes()).expect("header"),
        );
    }
    let _ = req.respond(resp);
}

fn error(req: Request, code: u16, why: &str) {
    respond(req, code, &json!({"error": why}));
}

fn read_body<T: for<'de> Deserialize<'de>>(req: &mut Request) -> Result<T, String> {
    let mut text = String::new();
    req.as_reader()
        .take(4 * 1024 * 1024)
        .read_to_string(&mut text)
        .map_err(|e| e.to_string())?;
    serde_json::from_str(&text).map_err(|e| format!("the body is not what was expected: {e}"))
}

fn authorised(app: &App, req: &Request) -> bool {
    let Some(token) = &app.token else { return true };
    req.headers().iter().any(|h| {
        let v = h.value.as_str();
        (h.field.equiv("Authorization") && v == format!("Bearer {token}"))
            || (h.field.equiv("X-GHQ-Token") && v == token)
    })
}

fn query(url: &str, key: &str) -> Option<String> {
    let q = url.split_once('?')?.1;
    q.split('&').find_map(|kv| {
        let (k, v) = kv.split_once('=')?;
        (k == key).then(|| percent_decode(v))
    })
}

fn percent_decode(s: &str) -> String {
    let bytes = s.as_bytes();
    let mut out = Vec::new();
    let mut i = 0;
    while i < bytes.len() {
        match bytes[i] {
            b'%' if i + 2 < bytes.len() => {
                if let Some(b) = std::str::from_utf8(&bytes[i + 1..i + 3])
                    .ok()
                    .and_then(|h| u8::from_str_radix(h, 16).ok())
                {
                    out.push(b);
                    i += 3;
                    continue;
                }
                out.push(b'%');
            }
            b'+' => out.push(b' '),
            b => out.push(b),
        }
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

#[derive(Deserialize)]
struct Answer {
    approve: bool,
}

#[derive(Deserialize)]
struct Visit {
    object: String,
    #[serde(default = "default_visit")]
    minutes: u64,
}

fn default_visit() -> u64 {
    5
}

#[derive(Deserialize)]
struct Move {
    id: String,
    x: i32,
    y: i32,
}

#[derive(Deserialize)]
struct Add {
    place: String,
    kind: String,
    x: i32,
    y: i32,
}

#[derive(Deserialize)]
struct Remove {
    id: String,
}

#[derive(Deserialize)]
struct Plug {
    binding: ModelBinding,
    #[serde(default)]
    why: String,
}

/// A task from any sender. Only `goal` and `sensitivity` are required.
#[derive(Deserialize)]
struct NewTask {
    #[serde(default)]
    id: String,
    goal: String,
    sensitivity: crate::spec::Sensitivity,
    #[serde(default)]
    source: String,
    #[serde(default)]
    files: Vec<crate::office::InputFile>,
    #[serde(default)]
    data: Option<Value>,
    #[serde(default, alias = "room")]
    agent: Option<String>,
    #[serde(default)]
    specialty: Option<String>,
    #[serde(default)]
    max_turns: Option<u32>,
}

impl App {
    fn save_overrides(&self, o: &Overrides) -> Result<(), String> {
        std::fs::create_dir_all(&self.data_dir).map_err(|e| e.to_string())?;
        let text = serde_json::to_string_pretty(o).map_err(|e| e.to_string())?;
        std::fs::write(self.data_dir.join("building.json"), text).map_err(|e| e.to_string())
    }

    fn layout_change(
        &self,
        f: impl FnOnce(&mut Overrides, &crate::building::Layout) -> Result<(), String>,
    ) -> Result<Value, String> {
        let mut b = self.building.lock().expect("building");
        let mut o = self.overrides.lock().expect("overrides").clone();
        f(&mut o, &b.layout)?;
        let agents: Vec<(String, String)> = self
            .hq
            .agents()
            .iter()
            .map(|a| {
                let s = a.spec.lock().expect("spec");
                (s.id.clone(), s.name.clone())
            })
            .collect();
        let built = self.built.lock().expect("built").clone();
        let (fresh, skipped) = fresh_layout(&agents, &self.designs, &built, &o);
        if !skipped.is_empty() {
            return Err(format!("that change does not fit: {}", skipped.join(", ")));
        }
        b.layout = fresh;
        self.save_overrides(&o)?;
        *self.overrides.lock().expect("overrides") = o;
        Ok(serde_json::to_value(&b.layout).unwrap_or_default())
    }

    /// Builds a place from its design: pays from the fund, then adds it, refunding if it does
    /// not fit. The fund is locked on its own first, as everywhere, so locks never cross.
    pub fn build_place(&self, design: &crate::places::PlaceDesign) -> Result<Value, (u16, String)> {
        self.life
            .lock()
            .expect("life")
            .spend_fund(design.price)
            .map_err(|e| (402, e))?;
        let mut b = self.building.lock().expect("building");
        let id = match b.layout.add_venue(design) {
            Ok(id) => id,
            Err(e) => {
                drop(b);
                self.life.lock().expect("life").fund += design.price;
                return Err((422, e));
            }
        };
        let mut built = self.built.lock().expect("built");
        built.push(crate::places::Built {
            id,
            design: design.id.clone(),
        });
        let _ = crate::places::save_built(&self.data_dir.join("places.json"), &built);
        Ok(serde_json::to_value(&b.layout).unwrap_or_default())
    }

    /// The free-time menu: the shared places, plus every built place by id.
    pub fn free_time_menu(&self) -> Vec<String> {
        let mut menu: Vec<String> = crate::hq::FREE_TIME_MENU
            .iter()
            .map(|s| (*s).to_owned())
            .collect();
        for b in self.built.lock().expect("built").iter() {
            if !menu.contains(&b.design) {
                menu.push(b.design.clone());
            }
        }
        menu
    }

    fn handle(&self, mut req: Request) {
        let url = req.url().to_owned();
        let path = url.split('?').next().unwrap_or("").to_owned();
        let parts: Vec<&str> = path.trim_matches('/').split('/').collect();
        let method = req.method().clone();
        if method == Method::Post && !authorised(self, &req) {
            return error(req, 401, "this GHQ needs its token on every change");
        }
        match (&method, parts.as_slice()) {
            (Method::Get, [""]) | (Method::Get, ["index.html"]) | (Method::Get, ["embed"]) => {
                let resp = Response::from_string(CONSOLE).with_header(
                    Header::from_bytes("Content-Type", "text/html; charset=utf-8").expect("header"),
                );
                let _ = req.respond(resp);
            }
            (Method::Get, ["art", "manifest.json"]) => {
                respond(req, 200, &json!({"files": art_files(&self.art_dir())}))
            }
            (Method::Get, ["art", sub, file]) => {
                // Art drop-ins (clean list item 21): only .png files in the known folders.
                let ok_name = |s: &str| {
                    !s.is_empty()
                        && s.chars()
                            .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-' || c == '.')
                        && !s.starts_with('.')
                        && !s.contains("..")
                };
                if !ART_FOLDERS.contains(sub) || !ok_name(file) || !file.ends_with(".png") {
                    return error(req, 404, "no such art");
                }
                match std::fs::read(self.art_dir().join(sub).join(file)) {
                    Ok(bytes) => {
                        let resp = Response::from_data(bytes).with_header(
                            Header::from_bytes("Content-Type", "image/png").expect("header"),
                        );
                        let _ = req.respond(resp);
                    }
                    Err(_) => error(req, 404, "no such art"),
                }
            }
            (Method::Get, ["api", "state"]) => respond(req, 200, &self.state()),
            (Method::Get, ["api", "layout"]) => {
                let b = self.building.lock().expect("building");
                let v = json!({"layout": b.layout, "decor": DECOR.iter().map(|(k, _)| k).collect::<Vec<_>>()});
                drop(b);
                respond(req, 200, &v)
            }
            (Method::Get, ["api", "actions"]) => {
                respond(req, 200, &serde_json::to_value(ACTIONS).unwrap_or_default())
            }
            (Method::Get, ["api", "agents", id]) => match self.agent_detail(id) {
                Some(mut v) => {
                    v["sim"] = self.agent_sim(id);
                    respond(req, 200, &v)
                }
                None => error(req, 404, "no such agent"),
            },
            (Method::Get, ["api", "agents", id, "file"]) => {
                let Some(a) = self.hq.agent(id) else {
                    return error(req, 404, "no such agent");
                };
                let Some(rel) = query(&url, "path") else {
                    return error(req, 400, "say which file");
                };
                let spec = a.spec.lock().expect("spec").workspace;
                let Ok(ws) = crate::workspace::Workspace::open(&a.workspace_root, spec) else {
                    return error(req, 500, "the office folder cannot be opened");
                };
                match ws.resolve(&rel).map(std::fs::read) {
                    Ok(Ok(data)) => {
                        let cut = data.len().min(64 * 1024);
                        respond(
                            req,
                            200,
                            &json!({"path": rel, "bytes": data.len(), "text": String::from_utf8_lossy(&data[..cut])}),
                        )
                    }
                    Ok(Err(e)) => error(req, 404, &e.to_string()),
                    Err(e) => error(req, 400, &e.to_string()),
                }
            }
            (Method::Get, ["api", "tasks"]) => respond(
                req,
                200,
                &serde_json::to_value(self.hq.recent_tasks(100)).unwrap_or_default(),
            ),
            (Method::Get, ["api", "tasks", id]) => match self.hq.task(id) {
                Some(t) => respond(req, 200, &serde_json::to_value(t).unwrap_or_default()),
                None => error(req, 404, "no such task"),
            },
            (Method::Post, ["api", "tasks"]) => {
                let t: NewTask = match read_body(&mut req) {
                    Ok(t) => t,
                    Err(e) => return error(req, 400, &e),
                };
                let packet = TaskPacket {
                    id: t.id,
                    goal: t.goal,
                    sensitivity: t.sensitivity,
                    source: if t.source.is_empty() {
                        "api".into()
                    } else {
                        t.source
                    },
                    files: t.files,
                    data: t.data,
                    room: t.agent,
                    specialty: t.specialty,
                    max_turns: t.max_turns,
                    parent: None,
                    depth: 0,
                };
                match self.hq.submit(packet) {
                    Ok(r) => respond(req, 202, &serde_json::to_value(r).unwrap_or_default()),
                    Err(e) => error(req, 422, &e),
                }
            }
            (Method::Post, ["api", "tasks", id, "grade"]) => {
                #[derive(Deserialize)]
                struct Grade {
                    stars: u8,
                }
                let g: Grade = match read_body(&mut req) {
                    Ok(g) => g,
                    Err(e) => return error(req, 400, &e),
                };
                let Some((agent, paid)) = self.paid.lock().expect("paid").get(*id).cloned() else {
                    return error(req, 404, "that task has not ended or paid nothing");
                };
                if !self.graded.lock().expect("graded").insert((*id).to_owned()) {
                    return error(req, 409, "that task was already graded");
                }
                let change = self.rules.grade_change(paid, g.stars);
                self.life
                    .lock()
                    .expect("life")
                    .graded(&agent, change, g.stars);
                respond(req, 200, &json!({"ok": true, "change": change}))
            }
            (Method::Post, ["api", "approvals", id]) => {
                let a: Answer = match read_body(&mut req) {
                    Ok(a) => a,
                    Err(e) => return error(req, 400, &e),
                };
                let Ok(id) = id.parse::<u64>() else {
                    return error(req, 400, "bad id");
                };
                if self.hq.approvals.answer(id, a.approve) {
                    respond(req, 200, &json!({"ok": true}))
                } else {
                    error(req, 404, "that request was already answered or ran out")
                }
            }
            (Method::Post, ["api", "agents", id, "plug"]) => {
                let p: Plug = match read_body(&mut req) {
                    Ok(p) => p,
                    Err(e) => return error(req, 400, &e),
                };
                let why = if p.why.is_empty() {
                    "the owner plugged in another model".into()
                } else {
                    p.why
                };
                match self.hq.plug(id, p.binding, &why) {
                    Ok(()) => respond(
                        req,
                        200,
                        &json!({"ok": true, "note": "takes effect between tasks"}),
                    ),
                    Err(e) => error(req, 422, &e),
                }
            }
            (Method::Post, ["api", "agents", id, "persona"]) => {
                let p: Persona = match read_body(&mut req) {
                    Ok(p) => p,
                    Err(e) => return error(req, 400, &e),
                };
                match self.hq.edit_persona(id, p.clone()) {
                    Ok(_) => {
                        let mut b = self.building.lock().expect("building");
                        if let Some(w) = b.walkers.iter_mut().find(|w| w.agent == *id) {
                            w.likes = p.likes.iter().filter_map(|l| place_kind(l)).collect();
                            w.lines = p.lines.clone();
                        }
                        drop(b);
                        respond(req, 200, &json!({"ok": true}))
                    }
                    Err(e) => error(req, 422, &e),
                }
            }
            (Method::Post, ["api", "agents", id, "visit"]) => {
                let v: Visit = match read_body(&mut req) {
                    Ok(v) => v,
                    Err(e) => return error(req, 400, &e),
                };
                let now = (self.clock)();
                let mut b = self.building.lock().expect("building");
                if !b.layout.objects.iter().any(|o| o.id == v.object) {
                    drop(b);
                    return error(req, 404, "no such object");
                }
                let until = now + v.minutes.clamp(1, 120) * 60_000;
                match b.walkers.iter_mut().find(|w| w.agent == *id) {
                    Some(w) => {
                        w.visit = Some((v.object, until));
                        drop(b);
                        respond(
                            req,
                            200,
                            &json!({"ok": true, "note": "a task still comes first"}),
                        )
                    }
                    None => {
                        drop(b);
                        error(req, 404, "no such agent")
                    }
                }
            }
            (Method::Post, ["api", "layout", "move"]) => {
                let m: Move = match read_body(&mut req) {
                    Ok(m) => m,
                    Err(e) => return error(req, 400, &e),
                };
                let r = self.layout_change(|o, layout| {
                    let obj = layout
                        .objects
                        .iter()
                        .find(|x| x.id == m.id)
                        .ok_or("no such object")?;
                    layout.free_spot(&obj.place, m.x, m.y, Some(&m.id))?;
                    if let Some(a) = o.added.iter_mut().find(|a| a.id == m.id) {
                        a.x = m.x;
                        a.y = m.y;
                    } else {
                        o.moved.insert(m.id.clone(), (m.x, m.y));
                    }
                    Ok(())
                });
                match r {
                    Ok(v) => respond(req, 200, &v),
                    Err(e) => error(req, 422, &e),
                }
            }
            (Method::Get, ["api", "economy"]) => {
                let life = self.life.lock().expect("life").clone();
                let (faucets, sinks) = life.faucets_and_sinks();
                let sports = crate::market::load_sports(&self.data_dir.join("sports.json"));
                respond(
                    req,
                    200,
                    &json!({"flows": life.flows, "faucets": faucets, "sinks": sinks,
                        "fund": life.fund, "bets": life.bets, "sports": sports,
                        "shop": self.rules.market.shop}),
                )
            }
            (Method::Get, ["api", "log"]) => {
                let since = query(&url, "since")
                    .and_then(|v| v.parse().ok())
                    .unwrap_or(0);
                let agent = query(&url, "agent");
                let limit = query(&url, "limit")
                    .and_then(|v| v.parse().ok())
                    .unwrap_or(80usize)
                    .min(500);
                let log = self.log.lock().expect("log");
                let feed: Vec<&crate::log::Event> = log.feed(since, agent.as_deref(), limit);
                let v = json!({"events": feed});
                drop(log);
                respond(req, 200, &v)
            }
            (Method::Get, ["api", "log", "dashboard"]) => {
                let now = (self.clock)();
                let day = query(&url, "day")
                    .and_then(|v| v.parse().ok())
                    .unwrap_or(now / (self.ms_per_hour * 24));
                let v = json!({"day": day, "agents": self.log.lock().expect("log").dashboard(day)});
                respond(req, 200, &v)
            }
            (Method::Get, ["api", "log", "replay"]) => {
                let from = query(&url, "from")
                    .and_then(|v| v.parse().ok())
                    .unwrap_or(0);
                let to = query(&url, "to")
                    .and_then(|v| v.parse().ok())
                    .unwrap_or(u64::MAX);
                let log = self.log.lock().expect("log");
                let v = json!({"events": log.between(from, to).into_iter().take(2000).collect::<Vec<_>>()});
                drop(log);
                respond(req, 200, &v)
            }
            (Method::Get, ["api", "clips"]) => {
                let log = self.log.lock().expect("log");
                let v = json!({"clips": log.clips.iter().rev().take(60).collect::<Vec<_>>()});
                drop(log);
                respond(req, 200, &v)
            }
            (Method::Get, ["api", "clips", id]) => match self.log.lock().expect("log").clip(id) {
                Some(c) => respond(req, 200, &serde_json::to_value(c).unwrap_or_default()),
                None => error(req, 404, "no such clip"),
            },
            (Method::Get, ["api", "sim"]) => respond(req, 200, &self.sim_view()),
            (Method::Get, ["api", "tv", agent]) => {
                if self.hq.agent(agent).is_none() {
                    return error(req, 404, "no such agent");
                }
                respond(req, 200, &self.tv_view(agent))
            }
            (Method::Get, ["api", "market"]) => respond(req, 200, &self.market_json()),
            (Method::Get, ["api", "manager"]) => respond(req, 200, &self.manager_view()),
            (Method::Get, ["api", "dials"]) => {
                let d = self.dials.lock().expect("dials").clone();
                respond(req, 200, &serde_json::to_value(d).unwrap_or_default())
            }
            (Method::Post, ["api", "dials"]) => {
                // The owner's dials: only from the console's Manager view; no agent action
                // reaches this.
                let d: crate::dials::Dials = match read_body(&mut req) {
                    Ok(d) => d,
                    Err(e) => return error(req, 400, &e),
                };
                let bad = d.check();
                if !bad.is_empty() {
                    return error(req, 422, &bad.join("; "));
                }
                if let Err(e) = d.save(&self.data_dir.join("dials.json")) {
                    return error(req, 500, &format!("could not save the dials: {e}"));
                }
                *self.dials.lock().expect("dials") = d;
                respond(req, 200, &json!({"ok": true}))
            }
            (Method::Post, ["api", "agents", id, "speedtest"]) => {
                if self.hq.agent(id).is_none() {
                    return error(req, 404, "no such agent");
                }
                self.speed_test(id);
                respond(
                    req,
                    200,
                    &json!({"ok": true, "note": "the result shows in its record and on the Manager view"}),
                )
            }
            (Method::Post, ["api", "social", agent, platform]) => {
                // The owner's per-account switch and handle (accounts are his step).
                #[derive(Deserialize)]
                struct Acct {
                    on: bool,
                    #[serde(default)]
                    handle: String,
                }
                let a: Acct = match read_body(&mut req) {
                    Ok(a) => a,
                    Err(e) => return error(req, 400, &e),
                };
                let mut sim = self.sim.lock().expect("sim");
                match sim
                    .social
                    .accounts
                    .iter_mut()
                    .find(|x| x.agent == *agent && x.platform == *platform)
                {
                    Some(x) => {
                        x.on = a.on;
                        x.handle = a.handle.trim().to_owned();
                        drop(sim);
                        respond(req, 200, &json!({"ok": true}))
                    }
                    None => {
                        drop(sim);
                        error(req, 404, "no such account")
                    }
                }
            }
            (Method::Get, ["api", "looks"]) => respond(req, 200, &Value::Object(self.looks())),
            (Method::Post, ["api", "looks", who]) => {
                let v: Value = match read_body(&mut req) {
                    Ok(v) => v,
                    Err(e) => return error(req, 400, &e),
                };
                match self.set_look(who, v) {
                    Ok(()) => respond(req, 200, &json!({"ok": true})),
                    Err(e) => error(req, 422, &e),
                }
            }
            (Method::Get, ["api", "system"]) => {
                let cpus = std::thread::available_parallelism()
                    .map(|n| n.get())
                    .unwrap_or(4);
                respond(
                    req,
                    200,
                    &json!({"cpus": cpus, "agents": self.hq.agents().len(),
                    "hint": "the console caps its frame rate and detail to leave room for Geeg and the phone servers"}),
                )
            }
            (Method::Get, ["api", "talks"]) => {
                let talks = self.talks.lock().expect("talks");
                let log: Vec<&crate::talk::Talk> = talks.log.iter().rev().take(60).collect();
                respond(req, 200, &json!({"talks": log, "rules": self.rules.talk}))
            }
            (Method::Post, ["api", "talks", id, "rate"]) => {
                #[derive(Deserialize)]
                struct Rate {
                    up: bool,
                }
                let r: Rate = match read_body(&mut req) {
                    Ok(r) => r,
                    Err(e) => return error(req, 400, &e),
                };
                if self.talks.lock().expect("talks").rate(id, r.up) {
                    respond(req, 200, &json!({"ok": true}))
                } else {
                    error(req, 404, "there is no such talk")
                }
            }
            (Method::Post, ["api", "sports"]) => {
                // The owner (or a script) adds an event, or its result, to data/sports.json.
                let e: crate::market::SportsEvent = match read_body(&mut req) {
                    Ok(e) => e,
                    Err(e) => return error(req, 400, &e),
                };
                if e.id.trim().is_empty() || e.options.len() < 2 {
                    return error(req, 422, "an event needs an id and at least two options");
                }
                if e.result.is_some_and(|r| r >= e.options.len()) {
                    return error(req, 422, "the result must be one of the options");
                }
                let path = self.data_dir.join("sports.json");
                let mut all = crate::market::load_sports(&path);
                match all.iter_mut().find(|x| x.id == e.id) {
                    Some(x) => *x = e,
                    None => all.push(e),
                }
                match serde_json::to_string_pretty(&all)
                    .map_err(|e| e.to_string())
                    .and_then(|t| std::fs::write(&path, t).map_err(|e| e.to_string()))
                {
                    Ok(()) => respond(req, 200, &json!({"events": all})),
                    Err(e) => error(req, 500, &e),
                }
            }
            (Method::Get, ["api", "places"]) => {
                let built = self.built.lock().expect("built").clone();
                let fund = self.life.lock().expect("life").fund;
                respond(
                    req,
                    200,
                    &json!({"designs": self.designs, "built": built, "fund": fund}),
                )
            }
            (Method::Post, ["api", "places", "build"]) => {
                #[derive(Deserialize)]
                struct Build {
                    design: String,
                }
                let a: Build = match read_body(&mut req) {
                    Ok(a) => a,
                    Err(e) => return error(req, 400, &e),
                };
                let Some(design) = self.designs.iter().find(|d| d.id == a.design) else {
                    return error(req, 404, "no such place design in catalog/places");
                };
                match self.build_place(design) {
                    Ok(v) => respond(req, 200, &v),
                    Err((code, e)) => error(req, code, &e),
                }
            }
            (Method::Post, ["api", "layout", "add"]) => {
                let a: Add = match read_body(&mut req) {
                    Ok(a) => a,
                    Err(e) => return error(req, 400, &e),
                };
                let price = self.rules.furniture_price;
                if let Err(e) = self.life.lock().expect("life").spend_fund(price) {
                    return error(req, 402, &e);
                }
                let r = self.layout_change(|o, layout| {
                    layout.free_spot(&a.place, a.x, a.y, None)?;
                    let n = o.added.len() + layout.objects.len();
                    o.added.push(Added {
                        id: format!("{}/{}-added-{n}", a.place, a.kind),
                        kind: a.kind.clone(),
                        place: a.place.clone(),
                        x: a.x,
                        y: a.y,
                    });
                    Ok(())
                });
                match r {
                    Ok(v) => respond(req, 200, &v),
                    Err(e) => {
                        self.life.lock().expect("life").fund += price;
                        error(req, 422, &e)
                    }
                }
            }
            (Method::Post, ["api", "layout", "remove"]) => {
                let rm: Remove = match read_body(&mut req) {
                    Ok(r) => r,
                    Err(e) => return error(req, 400, &e),
                };
                let r = self.layout_change(|o, layout| {
                    let obj = layout
                        .objects
                        .iter()
                        .find(|x| x.id == rm.id)
                        .ok_or("no such object")?;
                    if matches!(obj.uses, crate::building::Use::Station { .. }) {
                        return Err(
                            "stations stay: every office keeps every tool. Move it instead".into(),
                        );
                    }
                    if o.added.iter().any(|a| a.id == rm.id) {
                        o.added.retain(|a| a.id != rm.id);
                    } else {
                        o.removed.push(rm.id.clone());
                    }
                    Ok(())
                });
                match r {
                    Ok(v) => respond(req, 200, &v),
                    Err(e) => error(req, 422, &e),
                }
            }
            _ => error(req, 404, "no such page"),
        }
    }
}

/// Serves until the program stops. Each request is handled on a small pool of threads.
pub fn serve(app: Arc<App>, addr: &str) -> Result<(), String> {
    let server = Arc::new(Server::http(addr).map_err(|e| format!("cannot listen on {addr}: {e}"))?);
    let mut workers = Vec::new();
    for _ in 0..4 {
        let (server, app) = (server.clone(), app.clone());
        workers.push(std::thread::spawn(move || {
            for req in server.incoming_requests() {
                app.handle(req);
            }
        }));
    }
    for w in workers {
        let _ = w.join();
    }
    Ok(())
}

/// Whether a task is still open, for the console's counts.
pub fn open(state: TaskState) -> bool {
    state != TaskState::Ended
}

impl App {
    /// The world's turn, after life's: events move walkers; once a building hour, opinions
    /// grow, bets are placed and settled, and birthday presents are given; once a building day,
    /// the storyteller rolls, holidays are paid, and each agent may go shopping. Zero tokens.
    pub fn world_step(&self) -> Option<TalkStart> {
        let mut talk: Option<TalkStart> = None;
        let now = (self.clock)();
        let hour_abs = now / self.ms_per_hour;
        let day = hour_abs / 24;
        let ids: Vec<String> = self.hq.agents().iter().map(|a| a.id()).collect();
        let w_rules = &self.rules.world;
        let mut life = self.life.lock().expect("life");
        let mut b = self.building.lock().expect("building");
        let mut world = self.world.lock().expect("world");
        let mut clock = self.world_clock.lock().expect("world clock");
        let date = world.date(day, w_rules, now);
        world.new_day(day, date, &ids, w_rules);
        world.tidy(hour_abs);
        b.rain = world.is_on("rainy_day");
        // Events send idle agents where they belong.
        for w in b.walkers.iter_mut() {
            w.event = if w.working {
                None
            } else {
                crate::world::event_place(&world, &w.agent)
            };
        }
        if clock.upkeep_paid != Some(day) {
            clock.upkeep_paid = Some(day);
            life.upkeep(&self.rules);
        }
        if world.is_on("holiday") && clock.holiday_paid != Some(day) {
            clock.holiday_paid = Some(day);
            let name = world
                .happening
                .iter()
                .find(|h| h.kind == "holiday")
                .map(|h| h.title.clone())
                .unwrap_or_default();
            life.holiday(&ids, &name, &self.rules);
        }
        // Tickets: paid on entering a built place; no coins, no entry.
        let mut turned_away = Vec::new();
        for (i, w) in b.walkers.iter().enumerate() {
            let place = b.layout.place(&w.place);
            match place {
                Some(p) if p.kind == crate::building::PlaceKind::Venue && !w.working => {
                    if clock.inside.get(&w.agent) != Some(&p.id) {
                        let design = self
                            .built
                            .lock()
                            .expect("built")
                            .iter()
                            .find(|x| x.id == p.id)
                            .and_then(|x| self.designs.iter().find(|d| d.id == x.design))
                            .map(|d| d.ticket);
                        let price = design.flatten().unwrap_or(self.rules.market.ticket);
                        if life.ticket(&w.agent, &p.name.to_lowercase(), price) {
                            clock.inside.insert(w.agent.clone(), p.id.clone());
                        } else {
                            turned_away.push(i);
                        }
                    }
                }
                _ => {
                    clock.inside.remove(&w.agent);
                }
            }
        }
        for i in turned_away {
            b.walkers[i].plan = None;
        }
        // At most one new real talk a building hour, picked from mid-hour on, when agents have
        // reached their places: two idle agents standing in the same room.
        let into_hour = now % self.ms_per_hour;
        if clock.talk_hour != Some(hour_abs) && into_hour * 10 >= self.ms_per_hour * 4 {
            let mut by_place: BTreeMap<String, Vec<usize>> = BTreeMap::new();
            for (i, w) in b.walkers.iter().enumerate() {
                if !w.working
                    && !w.walking
                    && b.layout.place(&w.place).is_some_and(|p| {
                        p.kind != crate::building::PlaceKind::Corridor && !b.quiet.contains(&p.kind)
                    })
                {
                    by_place.entry(w.place.clone()).or_default().push(i);
                }
            }
            'pick: for (place, who) in &by_place {
                for (x, &i) in who.iter().enumerate() {
                    for &j in &who[x + 1..] {
                        let (a, c) = (&b.walkers[i].agent, &b.walkers[j].agent);
                        if self.may_talk(day, a, c) {
                            clock.talk_hour = Some(hour_abs);
                            talk = Some(TalkStart {
                                a: a.clone(),
                                b: c.clone(),
                                place: b
                                    .layout
                                    .place(place)
                                    .map(|p| p.name.clone())
                                    .unwrap_or_default(),
                                day,
                            });
                            break 'pick;
                        }
                    }
                }
            }
        }
        let new_hour = clock.hour != Some(hour_abs);
        clock.hour = Some(hour_abs);
        let mut buys: Vec<(String, String)> = Vec::new();
        let mut arranges: Vec<(String, String, String)> = Vec::new();
        if new_hour {
            // Opinions grow from time spent together in shared places.
            let mut by_place: BTreeMap<String, Vec<usize>> = BTreeMap::new();
            for (i, w) in b.walkers.iter().enumerate() {
                if !w.working
                    && b.layout.place(&w.place).is_some_and(|p| {
                        p.kind != crate::building::PlaceKind::Corridor && !b.quiet.contains(&p.kind)
                    })
                {
                    by_place.entry(w.place.clone()).or_default().push(i);
                }
            }
            for who in by_place.values() {
                for (x, &i) in who.iter().enumerate() {
                    for &j in &who[x + 1..] {
                        let (a, c) = (&b.walkers[i], &b.walkers[j]);
                        let shared = a.likes.iter().any(|k| c.likes.contains(k));
                        world.together(&a.agent, &c.agent, shared, w_rules);
                        // The first hour together each day is remembered, by both.
                        if clock
                            .together
                            .insert((day, a.agent.clone(), c.agent.clone()))
                        {
                            let place = b
                                .layout
                                .place(&a.place)
                                .map(|p| p.name.clone())
                                .unwrap_or_default();
                            for (me, other) in [(&a.agent, &c.agent), (&c.agent, &a.agent)] {
                                world.people.push((
                                    me.clone(),
                                    other.clone(),
                                    "together",
                                    format!("spent an hour with {other} in the {place}"),
                                ));
                            }
                        }
                    }
                }
            }
            // Birthday presents from friends at the party.
            let parties: Vec<String> = world
                .happening
                .iter()
                .filter(|h| h.kind == "birthday")
                .filter_map(|h| h.agent.clone())
                .collect();
            for host in parties {
                let host_place = b
                    .walkers
                    .iter()
                    .find(|w| w.agent == host)
                    .map(|w| w.place.clone());
                for w in &b.walkers {
                    if w.agent == host
                        || Some(&w.place) != host_place.as_ref()
                        || clock.gifted.contains(&(day, w.agent.clone()))
                        || world.label(&w.agent, &host, w_rules) != "friend"
                    {
                        continue;
                    }
                    if life.gift(&w.agent, &host, self.rules.market.birthday_gift) > 0.0 {
                        clock.gifted.insert((day, w.agent.clone()));
                        world.nudge_both(&w.agent, &host, w_rules.gift, w_rules);
                        world.people.push((
                            w.agent.clone(),
                            host.clone(),
                            "gift",
                            format!("gave {host} a birthday present"),
                        ));
                        world.people.push((
                            host.clone(),
                            w.agent.clone(),
                            "gift",
                            format!("got a birthday present from {}", w.agent),
                        ));
                    }
                }
            }
            // Bets: open events take stakes; events with a result pay out.
            let events = crate::market::load_sports(&self.data_dir.join("sports.json"));
            for e in &events {
                if e.result.is_some() {
                    life.settle(e, &self.rules);
                    continue;
                }
                for a in &ids {
                    // Agents that choose for themselves bet from their money menu (rule 1);
                    // the seeded pick is only for agents on the scripted routine.
                    if self.thinks(a) {
                        continue;
                    }
                    if let Some(stake) = life.bet_stake(a, &self.rules) {
                        let pick = (crate::world::seed(&format!("{a}/{}", e.id)) as usize)
                            % e.options.len().max(1);
                        life.place_bet(a, e, pick, stake);
                    }
                }
            }
            // Shopping: once a building day, at the agent's own noon, if it has no work.
            let mut rules = self.rules.clone();
            if world.is_on("market_day") {
                for p in rules.market.shop.values_mut() {
                    *p = (*p * 0.75).round();
                }
            }
            for (i, w) in b.walkers.iter().enumerate() {
                if w.working || b.hour(now, i) != 12 || clock.shopped.get(&w.agent) == Some(&day) {
                    continue;
                }
                clock.shopped.insert(w.agent.clone(), day);
                if let Some(kind) = life.shop_choice(
                    &w.agent,
                    &rules,
                    crate::world::seed(&format!("{}{day}", w.agent)),
                ) {
                    buys.push((w.agent.clone(), kind));
                }
            }
            for (agent, kind) in &buys {
                let room = format!("room-{agent}");
                let spot = b.layout.place(&room).and_then(|p| {
                    (p.y0..=p.y1)
                        .flat_map(|y| (p.x0..=p.x1).map(move |x| (x, y)))
                        .find(|&(x, y)| b.layout.free_spot(&room, x, y, None).is_ok())
                });
                let Some((x, y)) = spot else { continue };
                let id = format!("{room}/{kind}-bought-{day}");
                if life.bought(agent, &id, kind, &rules) {
                    arranges.push((agent.clone(), id.clone(), kind.clone()));
                    let piece = Added {
                        id,
                        kind: kind.clone(),
                        place: room,
                        x,
                        y,
                    };
                    let mut o = self.overrides.lock().expect("overrides");
                    o.added.push(piece.clone());
                    let o = o.clone();
                    let _ = self.save_overrides(&o);
                    b.layout.apply(&Overrides {
                        added: vec![piece],
                        ..Overrides::default()
                    });
                }
            }
        }
        let news: Vec<(String, &'static str, String)> = std::mem::take(&mut world.news)
            .into_iter()
            .chain(std::mem::take(&mut life.news))
            .collect();
        let people = std::mem::take(&mut world.people);
        drop(clock);
        drop(world);
        drop(b);
        drop(life);
        for (agent, kind, text) in news {
            self.log_event(&agent, kind, &text, None);
            if let Some(a) = self.hq.agent(&agent) {
                a.record.lock().expect("record").note(now, kind, text);
            }
        }
        for (agent, other, kind, text) in people {
            self.log_event(&agent, kind, &text, None);
            if let Some(a) = self.hq.agent(&agent) {
                a.record
                    .lock()
                    .expect("record")
                    .note_about(now, kind, text, &other);
            }
        }
        for (agent, id, kind) in arranges {
            self.arrange(&agent, &id, &kind);
        }
        talk
    }

    /// Whether two agents may start a real talk: talks are on, neither is in one or over its
    /// daily cap, both think with their own model (`free_time_choice`), and both models answer.
    fn may_talk(&self, day: u64, a: &str, b: &str) -> bool {
        let rules = &self.rules.talk;
        if !self.talks.lock().expect("talks").may_talk(day, a, b, rules) {
            return false;
        }
        [a, b].iter().all(|id| {
            self.hq.agent(id).is_some_and(|h| {
                let adapter = h.spec.lock().expect("spec").model.adapter;
                let allowed = match self.rules.free_time_choice.as_str() {
                    "all" => true,
                    "local" => matches!(
                        adapter,
                        crate::spec::AdapterKind::OpenaiCompatible
                            | crate::spec::AdapterKind::Scripted
                    ),
                    _ => false,
                };
                allowed
                    && !h.is_busy()
                    && h.queue_len() == 0
                    && h.answers.lock().expect("answers").state == "answers"
            })
        })
    }

    /// Runs a real talk on its own thread: two lines each, one small call per line, in turn.
    /// It stops early (and is logged as cut) if either gets work or a line fails; the scripted
    /// lines carry on as before. At the end both keep an outcome line, what the other last said
    /// is kept for their cards, and their opinions move by the talk's zero-token score.
    pub fn start_talk(app: &Arc<App>, t: TalkStart) {
        app.talks.lock().expect("talks").start(t.day, &t.a, &t.b);
        let app = app.clone();
        std::thread::spawn(move || {
            let name = |id: &str| {
                app.hq
                    .agent(id)
                    .map(|h| h.spec.lock().expect("spec").name.clone())
                    .unwrap_or_else(|| id.to_owned())
            };
            let rules = app.rules.talk.clone();
            let mut lines: Vec<crate::talk::Line> = Vec::new();
            let mut cut: Option<String> = None;
            for k in 0..rules.lines_each * 2 {
                let (sp, li) = if k % 2 == 0 {
                    (&t.a, &t.b)
                } else {
                    (&t.b, &t.a)
                };
                let Some(h) = app.hq.agent(sp) else {
                    cut = Some(format!("{sp} is gone"));
                    break;
                };
                let label = {
                    let w = app.world.lock().expect("world");
                    w.label(sp, li, &app.rules.world)
                };
                let last = app
                    .talks
                    .lock()
                    .expect("talks")
                    .last_said(li, sp)
                    .map(str::to_owned);
                let (card, identity) = {
                    let rec = h.record.lock().expect("record");
                    (
                        crate::memory::card(&rec.history, li, &name(li), label, last.as_deref()),
                        crate::memory::who_i_am(&rec.history),
                    )
                };
                let so_far: Vec<(String, String)> = lines
                    .iter()
                    .map(|l| (name(&l.speaker), l.text.clone()))
                    .collect();
                let prompt = crate::talk::prompt(&name(li), &t.place, &card, &so_far);
                let (tx, rx) = std::sync::mpsc::channel();
                if !app
                    .hq
                    .think(sp, crate::hq::Thought::Say { prompt, reply: tx }, identity)
                {
                    cut = Some(format!("{} got work", name(sp)));
                    break;
                }
                match rx.recv_timeout(Duration::from_secs(240)) {
                    Ok(Ok((text, model))) => {
                        if let Some(i) = app.hq.agents().iter().position(|x| x.id() == *sp) {
                            let mut b = app.building.lock().expect("building");
                            for w in b.walkers.iter_mut() {
                                w.talk_line = None;
                            }
                            b.walkers[i].talk_line = Some(text.clone());
                        }
                        lines.push(crate::talk::Line {
                            speaker: sp.clone(),
                            model,
                            text,
                        });
                    }
                    Ok(Err(e)) => {
                        cut = Some(e);
                        break;
                    }
                    Err(_) => {
                        cut = Some("no answer in time".into());
                        break;
                    }
                }
            }
            {
                let mut b = app.building.lock().expect("building");
                for w in b.walkers.iter_mut() {
                    if w.agent == t.a || w.agent == t.b {
                        w.talk_line = None;
                    }
                }
            }
            let score = crate::talk::score(&lines);
            let now = (app.clock)();
            if lines.len() >= 2 {
                app.world.lock().expect("world").nudge_both(
                    &t.a,
                    &t.b,
                    f64::from(score) * rules.opinion_per_point,
                    &app.rules.world,
                );
                for (me, other) in [(&t.a, &t.b), (&t.b, &t.a)] {
                    if let Some(h) = app.hq.agent(me) {
                        let line = crate::talk::outcome_line(other, &t.place, &lines);
                        h.record
                            .lock()
                            .expect("record")
                            .note_about(now, "talk", line, other);
                    }
                }
            }
            let talk = crate::talk::Talk {
                id: format!("{now}-{}-{}", t.a, t.b),
                at_ms: now,
                a: t.a.clone(),
                b: t.b.clone(),
                place: t.place.clone(),
                lines,
                score,
                rating: None,
                cut,
            };
            app.talks.lock().expect("talks").finish(talk, rules.keep);
        });
    }

    /// The calendar and what is happening, for the console's top bar.
    fn world_summary(&self, world: &crate::world::World, now: u64) -> Value {
        let day = now / (self.ms_per_hour * 24);
        let date = world.date_view(day, now);
        json!({
            "date": date.text(), "season": date.season(), "holiday": date.holiday(),
            "happening": world.happening,
        })
    }
}
