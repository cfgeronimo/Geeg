//! The console's server: one small local HTTP server for the live view and for tasks from any
//! sender (`GHQ.md`, section 14). It listens on the laptop's own address by default.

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
        }
        let n = hq.agents().len();
        Arc::new(App {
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
        })
    }

    /// Life goes on: pay for ended tasks, hunger, rest, training, meals. Runs with the building's
    /// clock. Returns true when something worth saving changed.
    fn live(&self, dt: f32) {
        let hours = f64::from(dt) * 1000.0 / self.ms_per_hour as f64;
        let mut life = self.life.lock().expect("life");
        for (agent, outcome) in self.hq.take_ended() {
            let mine = life.task_ended(&agent, &outcome, &self.rules);
            self.paid.lock().expect("paid").insert(
                outcome.task.clone(),
                (agent, mine / (1.0 - self.rules.fund_share).max(0.01)),
            );
        }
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
            let spot = if w.working || w.walking {
                Spot::Other
            } else {
                Spot::of(&obj, place_kind)
            };
            life.pass(&w.agent, hours, spot, &self.rules);
            let v = life.vitals(&w.agent).clone();
            if !w.working && v.hungry(&self.rules) {
                if place_kind == crate::building::PlaceKind::Cafeteria && !w.walking {
                    eat.push(w.agent.clone());
                } else if w.visit.is_none() {
                    go_eat.push(i);
                }
            }
        }
        for agent in eat {
            life.eat(&agent, &self.rules);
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
        for w in b.walkers.iter_mut() {
            w.speed = life.vitals(&w.agent).speed();
        }
        drop(b);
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
            let memories = crate::memory::as_lines(
                &crate::memory::recall(
                    &rec.history,
                    now,
                    half_life,
                    &query,
                    self.rules.memories_in_prompt,
                ),
                self.rules.memory_line_chars,
            );
            if self
                .hq
                .think(&a.id(), reflect_due, memories, self.free_time_menu())
            {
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
        for (agent, kind, text) in news {
            if let Some(a) = self.hq.agent(&agent) {
                a.record.lock().expect("record").note(now, kind, text);
            }
        }
    }

    fn save_life(&self) {
        let life = self.life.lock().expect("life").clone();
        let _ = life.save(&self.data_dir.join("life.json"));
        for a in self.hq.agents() {
            let rec = a.record.lock().expect("record").clone();
            let _ = crate::profile::Records::new(&self.data_dir).save(&a.id(), &rec);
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
                if saved.elapsed() > Duration::from_secs(10) {
                    app.save_life();
                    saved = Instant::now();
                }
            }
        });
        let app = self.clone();
        std::thread::spawn(move || {
            loop {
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
        let building = self.building.lock().expect("building");
        let health = self.health.lock().expect("health").clone();
        let approvals = self.hq.approvals.pending();
        let mut life = self.life.lock().expect("life");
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
                    "health": health.get(i), "queue": a.queue_len(), "busy": a.is_busy(),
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
        })
    }

    fn agent_detail(&self, id: &str) -> Option<Value> {
        let a = self.hq.agent(id)?;
        let spec = a.spec.lock().expect("spec").clone();
        let board = a.board.lock().expect("board");
        let record = a.record.lock().expect("record").clone();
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

fn respond(req: Request, code: u16, body: &Value) {
    let text = body.to_string();
    let resp = Response::from_string(text)
        .with_status_code(code)
        .with_header(Header::from_bytes("Content-Type", "application/json").expect("header"))
        .with_header(Header::from_bytes("Cache-Control", "no-store").expect("header"));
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
            (Method::Get, [""]) | (Method::Get, ["index.html"]) => {
                let resp = Response::from_string(CONSOLE).with_header(
                    Header::from_bytes("Content-Type", "text/html; charset=utf-8").expect("header"),
                );
                let _ = req.respond(resp);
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
                Some(v) => respond(req, 200, &v),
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
