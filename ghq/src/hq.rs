//! The headquarters: every agent's office running side by side (`GHQ.md`, section 10).
//!
//! Each agent's office runs on its own thread and takes its tasks in order, one at a time. A
//! task comes from anywhere (the console, Geeg, a script) as a `TaskPacket`, is routed to one
//! office, and ends with one `Outcome` that anyone can read back by the task's id.
//!
//! The HQ also holds what the offices share: the owner's approval queue, the power rule for
//! phones, model swaps, and hand-offs from one agent to another.

use std::collections::{BTreeMap, VecDeque};
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;

use serde::{Deserialize, Serialize};

use crate::model::{ModelPort, ToolCall};
use crate::office::{Approver, Board, Clock, Office, Outcome, SharedBoard, Status, TaskPacket};
use crate::profile::{Record, Records};
use crate::sandbox;
use crate::screen::{EventKind, Movement, Screen, preview};
use crate::spec::{AgentSpec, ModelBinding, Placement};
use crate::workspace::Workspace;

/// Free-time choices waiting for the app: (agent id, the places it picked). Read once per building day.
type Choices = Arc<Mutex<Vec<(String, Vec<String>)>>>;

/// Builds the model a binding names. The real one speaks HTTP (`net::HttpModels`); tests pass a
/// scripted one.
pub trait ModelFactory: Send + Sync {
    fn build(&self, agent: &str, binding: &ModelBinding) -> Box<dyn ModelPort>;
}

/// Where a task stands.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TaskState {
    Queued,
    Running,
    Ended,
}

#[derive(Clone, Debug, Serialize)]
pub struct TaskRecord {
    pub id: String,
    pub agent: String,
    pub source: String,
    pub goal: String,
    pub parent: Option<String>,
    pub state: TaskState,
    pub queued_ms: u64,
    pub outcome: Option<Outcome>,
}

/// What the sender gets back straight away.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Receipt {
    pub task: String,
    pub agent: String,
    /// True when this id was sent before: nothing new was queued.
    pub repeat: bool,
}

// ---- the power rule ----

/// How many phones may work at once (house rule after two power cuts on the laptop).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct PowerRule {
    /// Phones working at the same time.
    pub max_phones: usize,
    /// Milliseconds between two phones starting.
    pub start_gap_ms: u64,
    /// Phones of which only one may work at a time (P1, P2 and P4 share a weak supply).
    pub one_of: Vec<u8>,
}

impl Default for PowerRule {
    fn default() -> PowerRule {
        PowerRule {
            max_phones: 3,
            start_gap_ms: 20_000,
            one_of: vec![1, 2, 4],
        }
    }
}

struct PowerState {
    running: Vec<u8>,
    last_start_ms: Option<u64>,
}

pub struct PowerGate {
    rule: PowerRule,
    state: Mutex<PowerState>,
    changed: Condvar,
    clock: Clock,
}

impl PowerGate {
    pub fn new(rule: PowerRule, clock: Clock) -> PowerGate {
        PowerGate {
            rule,
            state: Mutex::new(PowerState {
                running: Vec::new(),
                last_start_ms: None,
            }),
            changed: Condvar::new(),
            clock,
        }
    }

    /// Why a phone may not start now, or `None` if it may.
    fn blocked(&self, st: &PowerState, slot: u8) -> Option<u64> {
        let now = (self.clock)();
        if st.running.len() >= self.rule.max_phones {
            return Some(500);
        }
        if self.rule.one_of.contains(&slot)
            && st.running.iter().any(|s| self.rule.one_of.contains(s))
        {
            return Some(500);
        }
        if let Some(last) = st.last_start_ms {
            let next = last + self.rule.start_gap_ms;
            if now < next {
                return Some((next - now).min(1000));
            }
        }
        None
    }

    /// Waits for the phone's turn, then counts it as working.
    pub fn acquire(&self, slot: u8) {
        let mut st = self.state.lock().expect("power");
        while let Some(wait) = self.blocked(&st, slot) {
            st = self
                .changed
                .wait_timeout(st, Duration::from_millis(wait))
                .expect("power")
                .0;
        }
        st.running.push(slot);
        st.last_start_ms = Some((self.clock)());
    }

    pub fn release(&self, slot: u8) {
        let mut st = self.state.lock().expect("power");
        st.running.retain(|s| *s != slot);
        self.changed.notify_all();
    }

    pub fn running(&self) -> Vec<u8> {
        self.state.lock().expect("power").running.clone()
    }
}

// ---- approvals ----

#[derive(Clone, Debug, Serialize)]
pub struct PendingApproval {
    pub id: u64,
    pub agent: String,
    pub task: String,
    pub tool: String,
    pub args: String,
    pub asked_ms: u64,
}

#[derive(Default)]
struct ApprovalState {
    next: u64,
    pending: Vec<PendingApproval>,
    answers: BTreeMap<u64, bool>,
}

/// The owner's approval queue. An unanswered request is denied after its time runs out.
pub struct Approvals {
    state: Mutex<ApprovalState>,
    changed: Condvar,
    clock: Clock,
    timeout: Duration,
}

impl Approvals {
    pub fn new(clock: Clock, timeout: Duration) -> Arc<Approvals> {
        Arc::new(Approvals {
            state: Mutex::new(ApprovalState::default()),
            changed: Condvar::new(),
            clock,
            timeout,
        })
    }

    pub fn pending(&self) -> Vec<PendingApproval> {
        self.state.lock().expect("approvals").pending.clone()
    }

    /// The owner's answer. False if there is no such request (already answered or expired).
    pub fn answer(&self, id: u64, yes: bool) -> bool {
        let mut st = self.state.lock().expect("approvals");
        let Some(i) = st.pending.iter().position(|p| p.id == id) else {
            return false;
        };
        st.pending.remove(i);
        st.answers.insert(id, yes);
        self.changed.notify_all();
        true
    }

    fn ask(&self, agent: &str, task: &str, call: &ToolCall) -> bool {
        let mut st = self.state.lock().expect("approvals");
        st.next += 1;
        let id = st.next;
        st.pending.push(PendingApproval {
            id,
            agent: agent.to_owned(),
            task: task.to_owned(),
            tool: call.name.clone(),
            args: preview(&call.arguments.to_string(), 400),
            asked_ms: (self.clock)(),
        });
        let deadline = std::time::Instant::now() + self.timeout;
        loop {
            if let Some(yes) = st.answers.remove(&id) {
                return yes;
            }
            let now = std::time::Instant::now();
            if now >= deadline {
                st.pending.retain(|p| p.id != id);
                return false;
            }
            st = self
                .changed
                .wait_timeout(st, deadline - now)
                .expect("approvals")
                .0;
        }
    }
}

struct QueueApprover(Arc<Approvals>);

impl Approver for QueueApprover {
    fn ask(&mut self, agent: &str, task: &str, call: &ToolCall) -> bool {
        self.0.ask(agent, task, call)
    }
}

// ---- the HQ ----

enum Command {
    Task(TaskPacket),
    Plug(ModelBinding, String),
    /// A small call outside any task, with the agent's "who I am now" line.
    Think(Thought, String),
    /// Check that the model answers.
    Probe,
}

/// A small call the app asks an idle agent to make.
pub enum Thought {
    /// Plan the free time of the day, from these remembered lines, choosing from this menu.
    Plan { memories: String, menu: Vec<String> },
    /// Reflect on these numbered lines (`count` of them), citing them.
    Reflect { numbered: String, count: usize },
    /// Say one line in a talk; the line (or why not) goes back on `reply`.
    Say {
        prompt: String,
        /// The line and the label of the model that said it.
        reply: Sender<Result<(String, String), String>>,
    },
    /// A menu choice (`options` not empty: the answer is a number and why) or a short free
    /// answer such as a journal line or a post's words. The answer comes back as a `Reply`.
    Ask {
        tag: String,
        kind: String,
        prompt: String,
        options: Vec<String>,
        max_tokens: u32,
    },
}

/// Whether the agent's model answers a real question (`Command::Probe`), apart from whether
/// its server is reachable (`net::check`).
#[derive(Clone, Debug, Default, PartialEq, Serialize)]
pub struct Answers {
    /// `not_asked`, `answers` or `no_answer`.
    pub state: String,
    pub at_ms: u64,
    /// The reply's first words, or the failure's own words.
    pub detail: String,
}

/// The places an agent may choose for its free time.
pub const FREE_TIME_MENU: &[&str] = &[
    "gym",
    "library",
    "break_room",
    "cafeteria",
    "courtyard",
    "room",
];

/// One agent as the HQ holds it.
pub struct AgentHandle {
    pub spec: Arc<Mutex<AgentSpec>>,
    pub board: SharedBoard,
    pub workspace_root: PathBuf,
    queued: Arc<AtomicUsize>,
    busy: Arc<AtomicUsize>,
    sender: Mutex<Sender<Command>>,
    manifest: Option<PathBuf>,
    /// The agent's life record, for its character page.
    pub record: Mutex<Record>,
    /// Whether its model answers a real question.
    pub answers: Mutex<Answers>,
    /// A check is waiting in the queue.
    probing: AtomicUsize,
}

impl AgentHandle {
    pub fn queue_len(&self) -> usize {
        self.queued.load(Ordering::SeqCst)
    }

    pub fn is_busy(&self) -> bool {
        self.busy.load(Ordering::SeqCst) > 0
    }

    pub fn id(&self) -> String {
        self.spec.lock().expect("spec").id.clone()
    }
}

/// Settings for the whole HQ.
#[derive(Clone)]
pub struct HqConfig {
    pub data_dir: PathBuf,
    pub power: PowerRule,
    pub approval_timeout: Duration,
    /// How deep hand-offs may chain: a task handed on from a handed-on task is depth 2.
    pub max_handoff_depth: u8,
    /// Ended tasks kept for reading back.
    pub keep_tasks: usize,
    /// Where each agent's record (its memory) is kept; `data_dir/agents` when unset.
    pub memory_dir: Option<PathBuf>,
}

impl HqConfig {
    /// The folder of the agents' records.
    pub fn memory_dir(&self) -> PathBuf {
        self.memory_dir
            .clone()
            .unwrap_or_else(|| self.data_dir.join("agents"))
    }

    pub fn new(data_dir: PathBuf) -> HqConfig {
        HqConfig {
            data_dir,
            power: PowerRule::default(),
            approval_timeout: Duration::from_secs(15 * 60),
            max_handoff_depth: 2,
            keep_tasks: 500,
            memory_dir: None,
        }
    }
}

struct Shared {
    tasks: Mutex<(BTreeMap<String, TaskRecord>, VecDeque<String>)>,
    keep_tasks: usize,
    clock: Clock,
    /// Geeg first (rule 2): asked before any call on a phone; `Some(why)` means the phone is not
    /// GHQ's right now, so a small call is skipped and a task waits.
    gate: Mutex<Option<Gate>>,
    /// Answers to `Thought::Ask`, not yet taken by the app.
    replies: Mutex<Vec<Reply>>,
}

/// Decides whether GHQ may use an agent's phone now (`Hq::set_gate`).
pub type Gate = Arc<dyn Fn(&AgentSpec) -> Option<String> + Send + Sync>;

/// The answer to one `Thought::Ask`.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct Reply {
    pub agent: String,
    /// What the app asked it for, so it knows what to do with the answer.
    pub tag: String,
    pub kind: String,
    /// For a menu: the option picked (`None` when the answer named nothing on it).
    pub pick: Option<usize>,
    /// The reason given, or the whole text for a free answer.
    pub text: String,
    pub model: String,
    /// Why there is no answer: the failure's own words, or why the call was skipped.
    pub error: Option<String>,
    /// Skipped without a call (Geeg was using the phone, or the owner paused GHQ).
    pub skipped: bool,
    /// How long the call took and the tokens it wrote (for the speed test).
    pub ms: u64,
    pub tokens_out: u64,
}

impl Shared {
    fn update(&self, id: &str, f: impl FnOnce(&mut TaskRecord)) {
        let mut t = self.tasks.lock().expect("tasks");
        if let Some(rec) = t.0.get_mut(id) {
            f(rec);
        }
    }

    fn insert(&self, rec: TaskRecord) {
        let mut t = self.tasks.lock().expect("tasks");
        t.1.push_back(rec.id.clone());
        t.0.insert(rec.id.clone(), rec);
        while t.1.len() > self.keep_tasks {
            // Only ended tasks are forgotten; a queued or running one stays readable.
            let Some(oldest) = t.1.front().cloned() else {
                break;
            };
            if t.0
                .get(&oldest)
                .is_some_and(|r| r.state != TaskState::Ended)
            {
                break;
            }
            t.1.pop_front();
            t.0.remove(&oldest);
        }
    }
}

pub struct Hq {
    agents: Vec<Arc<AgentHandle>>,
    shared: Arc<Shared>,
    pub approvals: Arc<Approvals>,
    pub power: Arc<PowerGate>,
    factory: Arc<dyn ModelFactory>,
    config: HqConfig,
    /// Hand-offs waiting to be sent, filled by the offices' threads.
    handoffs: Arc<Mutex<Vec<TaskPacket>>>,
    /// Ended tasks not yet seen by the building (pay, hunger, energy).
    ended: Arc<Mutex<Vec<(String, Outcome)>>>,
    /// Free-time choices the agents made, not yet taken by the building.
    choices: Choices,
}

impl Hq {
    /// Where the agents' records (their memory) are kept.
    pub fn memory_dir(&self) -> PathBuf {
        self.config.memory_dir()
    }

    /// Opens every agent's office and starts its thread. `manifests` pairs each agent with the
    /// file it came from, so a model swap can be written back to it.
    pub fn start(
        agents: Vec<(AgentSpec, Option<PathBuf>)>,
        factory: Arc<dyn ModelFactory>,
        config: HqConfig,
        clock: Clock,
    ) -> std::io::Result<Arc<Hq>> {
        let shared = Arc::new(Shared {
            tasks: Mutex::new((BTreeMap::new(), VecDeque::new())),
            keep_tasks: config.keep_tasks.max(1),
            clock: clock.clone(),
            gate: Mutex::new(None),
            replies: Mutex::new(Vec::new()),
        });
        let approvals = Approvals::new(clock.clone(), config.approval_timeout);
        let power = Arc::new(PowerGate::new(config.power.clone(), clock.clone()));
        let handoffs = Arc::new(Mutex::new(Vec::new()));
        let records = Arc::new(Records::at(&config.memory_dir()));
        let ended = Arc::new(Mutex::new(Vec::new()));
        let choices = Arc::new(Mutex::new(Vec::new()));
        let mut handles = Vec::new();
        for (spec, manifest) in agents {
            let root = config.data_dir.join("offices").join(&spec.id);
            let ws = Workspace::open(&root, spec.workspace)?;
            let screen = Screen::open(
                &ws.private_dir(),
                spec.screen.live_events,
                spec.screen.preview_chars,
            )?;
            let model = factory.build(&spec.id, &spec.model);
            let model_label = model.info().label;
            let board = Board::new(screen, model_label.clone());
            let sb = sandbox::for_spec(spec.sandbox);
            let office = Office::new(
                spec.clone(),
                ws.clone(),
                model,
                sb,
                board.clone(),
                clock.clone(),
            );
            let (tx, rx) = channel();
            let mut record = records.load(&spec.id);
            record.model_plugged(clock(), &model_label);
            let handle = Arc::new(AgentHandle {
                spec: Arc::new(Mutex::new(spec)),
                board,
                workspace_root: ws.root().to_path_buf(),
                queued: Arc::new(AtomicUsize::new(0)),
                busy: Arc::new(AtomicUsize::new(0)),
                sender: Mutex::new(tx),
                manifest,
                record: Mutex::new(record),
                answers: Mutex::new(Answers {
                    state: "not_asked".into(),
                    ..Answers::default()
                }),
                probing: AtomicUsize::new(0),
            });
            spawn_office(
                office,
                rx,
                handle.clone(),
                shared.clone(),
                approvals.clone(),
                power.clone(),
                factory.clone(),
                handoffs.clone(),
                records.clone(),
                ended.clone(),
                choices.clone(),
            );
            handles.push(handle);
        }
        Ok(Arc::new(Hq {
            agents: handles,
            shared,
            approvals,
            power,
            factory,
            config,
            handoffs,
            ended,
            choices,
        }))
    }

    pub fn agents(&self) -> &[Arc<AgentHandle>] {
        &self.agents
    }

    pub fn agent(&self, id: &str) -> Option<&Arc<AgentHandle>> {
        self.agents.iter().find(|a| a.id() == id)
    }

    /// Queues a task from any source. Picks the office: the one named, or else the least busy
    /// office that does this kind of work and may see the task, or else the least busy office that
    /// may see it.
    pub fn submit(&self, mut packet: TaskPacket) -> Result<Receipt, String> {
        self.flush_handoffs();
        if packet.goal.trim().is_empty() {
            return Err("the task has no goal".into());
        }
        if packet.id.trim().is_empty() {
            packet.id = new_id((self.shared.clock)());
        }
        if packet.source.trim().is_empty() {
            packet.source = "unknown".into();
        }
        {
            let t = self.shared.tasks.lock().expect("tasks");
            if let Some(rec) = t.0.get(&packet.id) {
                return Ok(Receipt {
                    task: rec.id.clone(),
                    agent: rec.agent.clone(),
                    repeat: true,
                });
            }
        }
        let agent = self.route(&packet)?;
        let id = agent.id();
        self.shared.insert(TaskRecord {
            id: packet.id.clone(),
            agent: id.clone(),
            source: packet.source.clone(),
            goal: preview(&packet.goal, 300),
            parent: packet.parent.clone(),
            state: TaskState::Queued,
            queued_ms: (self.shared.clock)(),
            outcome: None,
        });
        agent.queued.fetch_add(1, Ordering::SeqCst);
        let task = packet.id.clone();
        agent
            .sender
            .lock()
            .expect("sender")
            .send(Command::Task(packet))
            .map_err(|_| format!("the {id} office has stopped"))?;
        Ok(Receipt {
            task,
            agent: id,
            repeat: false,
        })
    }

    fn route(&self, packet: &TaskPacket) -> Result<&Arc<AgentHandle>, String> {
        if let Some(name) = &packet.room {
            let agent = self
                .agent(name)
                .ok_or_else(|| format!("there is no agent called {name}"))?;
            let spec = agent.spec.lock().expect("spec");
            if !spec.placement.admits(packet.sensitivity) {
                return Err(format!(
                    "{name} works on a phone and takes work tasks only; this one is personal"
                ));
            }
            drop(spec);
            return Ok(agent);
        }
        let may_see: Vec<&Arc<AgentHandle>> = self
            .agents
            .iter()
            .filter(|a| {
                a.spec
                    .lock()
                    .expect("spec")
                    .placement
                    .admits(packet.sensitivity)
            })
            .collect();
        if may_see.is_empty() {
            return Err("no agent may take this task".into());
        }
        let load = |a: &&Arc<AgentHandle>| a.queue_len() + usize::from(a.is_busy());
        let pick = match &packet.specialty {
            Some(kind) => {
                let skilled: Vec<&Arc<AgentHandle>> = may_see
                    .iter()
                    .copied()
                    .filter(|a| {
                        a.spec
                            .lock()
                            .expect("spec")
                            .specialties
                            .iter()
                            .any(|s| s == kind)
                    })
                    .collect();
                if skilled.is_empty() {
                    return Err(format!("no agent that may take this task does {kind} work"));
                }
                skilled.into_iter().min_by_key(load)
            }
            None => may_see.into_iter().min_by_key(load),
        };
        pick.ok_or_else(|| "no agent may take this task".into())
    }

    /// Hand-offs the offices asked for, sent as new tasks.
    fn flush_handoffs(&self) {
        let waiting: Vec<TaskPacket> =
            std::mem::take(&mut *self.handoffs.lock().expect("handoffs"));
        for packet in waiting {
            let parent = packet.parent.clone().unwrap_or_default();
            if packet.depth > self.config.max_handoff_depth {
                self.shared.update(&parent, |r| {
                    if let Some(o) = r.outcome.as_mut() {
                        o.summary
                            .push_str(" (a hand-off was dropped: too many hand-offs in a row)");
                    }
                });
                continue;
            }
            // A failed hand-off is recorded on the parent; it does not stop anything else.
            if let Err(e) = self.submit(packet) {
                self.shared.update(&parent, |r| {
                    if let Some(o) = r.outcome.as_mut() {
                        o.summary
                            .push_str(&format!(" (a hand-off could not be sent: {e})"));
                    }
                });
            }
        }
    }

    /// Sends waiting hand-offs. The console's poll and every submit call this.
    pub fn tick(&self) {
        self.flush_handoffs();
    }

    /// Asks an idle agent for a small call (a plan, a reflection or a line in a talk), with its
    /// "who I am now" line. Skipped when it has any work: a task comes first.
    pub fn think(&self, agent: &str, thought: Thought, identity: String) -> bool {
        let Some(handle) = self.agent(agent) else {
            return false;
        };
        if handle.is_busy() || handle.queue_len() > 0 {
            return false;
        }
        handle
            .sender
            .lock()
            .expect("sender")
            .send(Command::Think(thought, identity))
            .is_ok()
    }

    /// Asks the agent's model one real question, at most 8 tokens out (in turn with its queue).
    /// Skipped while a check is already waiting.
    pub fn probe(&self, agent: &str) -> bool {
        let Some(handle) = self.agent(agent) else {
            return false;
        };
        if handle.probing.swap(1, Ordering::SeqCst) == 1 {
            return false;
        }
        handle
            .sender
            .lock()
            .expect("sender")
            .send(Command::Probe)
            .is_ok()
    }

    /// Sets the Geeg-first check, asked before every call on a phone.
    pub fn set_gate(&self, gate: Gate) {
        *self.shared.gate.lock().expect("gate") = Some(gate);
    }

    /// Answers to `Thought::Ask` since the last call.
    pub fn take_replies(&self) -> Vec<Reply> {
        std::mem::take(&mut *self.shared.replies.lock().expect("replies"))
    }

    /// Free-time choices made since the last call.
    pub fn take_choices(&self) -> Vec<(String, Vec<String>)> {
        std::mem::take(&mut *self.choices.lock().expect("choices"))
    }

    /// Tasks that ended since the last call, with their agent.
    pub fn take_ended(&self) -> Vec<(String, Outcome)> {
        std::mem::take(&mut *self.ended.lock().expect("ended"))
    }

    pub fn task(&self, id: &str) -> Option<TaskRecord> {
        self.shared.tasks.lock().expect("tasks").0.get(id).cloned()
    }

    /// The newest tasks first.
    pub fn recent_tasks(&self, n: usize) -> Vec<TaskRecord> {
        let t = self.shared.tasks.lock().expect("tasks");
        t.1.iter()
            .rev()
            .take(n)
            .filter_map(|id| t.0.get(id).cloned())
            .collect()
    }

    /// Swaps an agent's model. It takes effect between tasks, in order with the agent's queue,
    /// and is written to the agent's manifest file so it lasts.
    pub fn plug(&self, agent: &str, binding: ModelBinding, why: &str) -> Result<(), String> {
        let handle = self
            .agent(agent)
            .ok_or_else(|| format!("there is no agent called {agent}"))?;
        let mut spec = handle.spec.lock().expect("spec").clone();
        spec.model = binding.clone();
        let problems = spec.check();
        if !problems.is_empty() {
            return Err(problems
                .iter()
                .map(ToString::to_string)
                .collect::<Vec<_>>()
                .join("; "));
        }
        if let Some(path) = &handle.manifest {
            let text = serde_json::to_string_pretty(&spec).map_err(|e| e.to_string())?;
            std::fs::write(path, text + "\n").map_err(|e| format!("{}: {e}", path.display()))?;
        }
        *handle.spec.lock().expect("spec") = spec;
        handle
            .sender
            .lock()
            .expect("sender")
            .send(Command::Plug(binding, why.to_owned()))
            .map_err(|_| format!("the {agent} office has stopped"))?;
        // A new model is asked one real question.
        self.probe(agent);
        Ok(())
    }

    /// Changes an agent's persona and writes it to the manifest file. Takes effect at once: the
    /// persona is never part of a task, so nothing waits.
    pub fn edit_persona(
        &self,
        agent: &str,
        persona: crate::spec::Persona,
    ) -> Result<AgentSpec, String> {
        let handle = self
            .agent(agent)
            .ok_or_else(|| format!("there is no agent called {agent}"))?;
        let mut spec = handle.spec.lock().expect("spec").clone();
        spec.persona = persona;
        if let Some(path) = &handle.manifest {
            let text = serde_json::to_string_pretty(&spec).map_err(|e| e.to_string())?;
            std::fs::write(path, text + "\n").map_err(|e| format!("{}: {e}", path.display()))?;
        }
        *handle.spec.lock().expect("spec") = spec.clone();
        Ok(spec)
    }

    pub fn factory(&self) -> &Arc<dyn ModelFactory> {
        &self.factory
    }
}

fn new_id(now: u64) -> String {
    static N: AtomicUsize = AtomicUsize::new(0);
    format!("t{now:x}-{}", N.fetch_add(1, Ordering::SeqCst))
}

fn worker_slot(office: &Office) -> Option<u8> {
    match office.spec().placement {
        Placement::Worker { slot } => Some(slot),
        Placement::Laptop => None,
    }
}

/// Asks the Geeg-first check about this office's phone.
fn gated(shared: &Shared, office: &Office) -> Option<String> {
    let gate = shared.gate.lock().expect("gate").clone()?;
    gate(office.spec())
}

/// Adds one small call to the model's counts on the character page.
fn count_call(rec: &mut Record, label: &str, report: Option<crate::office::CallReport>) {
    let Some(r) = report else {
        return;
    };
    let c = rec.calls_of(label);
    c.calls += 1;
    c.retried += u64::from(r.retried);
    c.empty += u64::from(r.empty);
    c.tokens_in += r.tokens_in;
    c.tokens_out += r.tokens_out;
    if let Some(e) = r.error {
        c.failed += 1;
        c.last_error = e;
    }
}

/// A small call failed (after its one retry): the agent keeps its routine for the day, the miss
/// goes in its record with the failure's own words, and the model counts as not answering until
/// the next check.
fn missed(rec: &mut Record, handle: &AgentHandle, now: u64, what: &str, error: &str) {
    rec.note(
        now,
        "missed",
        format!("could not {what}, so it keeps the usual routine: {error}"),
    );
    *handle.answers.lock().expect("answers") = Answers {
        state: "no_answer".into(),
        at_ms: now,
        detail: error.to_owned(),
    };
}

#[allow(clippy::too_many_arguments)]
fn spawn_office(
    mut office: Office,
    rx: Receiver<Command>,
    handle: Arc<AgentHandle>,
    shared: Arc<Shared>,
    approvals: Arc<Approvals>,
    power: Arc<PowerGate>,
    factory: Arc<dyn ModelFactory>,
    handoffs: Arc<Mutex<Vec<TaskPacket>>>,
    records: Arc<Records>,
    ended: Arc<Mutex<Vec<(String, Outcome)>>>,
    choices: Choices,
) {
    let name = format!("office-{}", office.spec().id);
    let (err_shared, err_handle) = (shared.clone(), handle.clone());
    let spawned = std::thread::Builder::new().name(name).spawn(move || {
        let mut approver = QueueApprover(approvals);
        while let Ok(cmd) = rx.recv() {
            match cmd {
                Command::Plug(binding, why) => {
                    let id = office.spec().id.clone();
                    let model = factory.build(&id, &binding);
                    office.set_binding(binding);
                    let label = office.plug(model, &why);
                    let mut rec = handle.record.lock().expect("record");
                    rec.model_plugged((shared.clock)(), &label);
                    let _ = records.save(&id, &rec);
                }
                Command::Probe => {
                    handle.probing.store(0, Ordering::SeqCst);
                    if gated(&shared, &office).is_some() {
                        continue;
                    }
                    let slot = worker_slot(&office);
                    if let Some(slot) = slot {
                        power.acquire(slot);
                    }
                    let result = office.probe();
                    if let Some(slot) = slot {
                        power.release(slot);
                    }
                    let now = (shared.clock)();
                    let label = office.model_label();
                    let mut rec = handle.record.lock().expect("record");
                    count_call(&mut rec, &label, office.take_call_report());
                    *handle.answers.lock().expect("answers") = match &result {
                        Ok(text) => Answers {
                            state: "answers".into(),
                            at_ms: now,
                            detail: text.clone(),
                        },
                        Err(e) => Answers {
                            state: "no_answer".into(),
                            at_ms: now,
                            detail: e.clone(),
                        },
                    };
                    let _ = records.save(&office.spec().id, &rec);
                }
                Command::Think(thought, identity) => {
                    if let Some(why) = gated(&shared, &office) {
                        let id = office.spec().id.clone();
                        match thought {
                            Thought::Say { reply, .. } => {
                                let _ = reply.send(Err(format!("skipped: {why}")));
                            }
                            Thought::Ask { tag, kind, .. } => {
                                shared.replies.lock().expect("replies").push(Reply {
                                    agent: id,
                                    tag,
                                    kind,
                                    pick: None,
                                    text: String::new(),
                                    model: office.model_label(),
                                    error: Some(why),
                                    skipped: true,
                                    ms: 0,
                                    tokens_out: 0,
                                });
                            }
                            Thought::Plan { .. } | Thought::Reflect { .. } => {
                                let now = (shared.clock)();
                                let mut rec = handle.record.lock().expect("record");
                                rec.note(
                                    now,
                                    "yield",
                                    format!("left the phone to Geeg and kept its routine: {why}"),
                                );
                                let _ = records.save(&id, &rec);
                            }
                        }
                        continue;
                    }
                    office.set_identity(identity);
                    let slot = worker_slot(&office);
                    if let Some(slot) = slot {
                        power.acquire(slot);
                    }
                    let id = office.spec().id.clone();
                    let label = office.model_label();
                    let now = (shared.clock)();
                    match thought {
                        Thought::Plan { memories, menu } => {
                            let menu: Vec<&str> = menu.iter().map(String::as_str).collect();
                            let result = office.plan_day(&menu, &memories);
                            if let Some(slot) = slot {
                                power.release(slot);
                            }
                            let mut rec = handle.record.lock().expect("record");
                            count_call(&mut rec, &label, office.take_call_report());
                            match result {
                                Ok(day) => {
                                    let c = rec.calls_of(&label);
                                    c.plans += 1;
                                    c.plans_usable += u64::from(day.plan.is_some());
                                    c.places_off_menu += u64::from(day.off_menu);
                                    if let Some(plan) = day.plan {
                                        rec.note(now, "plan", plan);
                                    }
                                    if day.places.is_empty() {
                                        rec.note(now, "free_time", "kept the usual routine".into());
                                    } else {
                                        rec.note(
                                            now,
                                            "free_time",
                                            format!(
                                                "chose its free time: {}",
                                                day.places.join(", ")
                                            ),
                                        );
                                        choices
                                            .lock()
                                            .expect("choices")
                                            .push((id.clone(), day.places));
                                    }
                                }
                                Err(e) => missed(&mut rec, &handle, now, "plan its day", &e),
                            }
                            let _ = records.save(&id, &rec);
                        }
                        Thought::Reflect { numbered, count } => {
                            let result = office.reflect(&numbered, count);
                            if let Some(slot) = slot {
                                power.release(slot);
                            }
                            let mut rec = handle.record.lock().expect("record");
                            count_call(&mut rec, &label, office.take_call_report());
                            match result {
                                Ok((insights, dropped)) => {
                                    let c = rec.calls_of(&label);
                                    c.reflections += 1;
                                    c.insights_dropped += u64::from(dropped);
                                    if insights.is_empty() {
                                        // Nothing usable: reset the pile anyway, so it does not
                                        // ask again at once.
                                        rec.importance_since_reflection = 0;
                                    }
                                    for i in insights {
                                        // An insight it already holds is not a new one.
                                        let known = rec.history.iter().any(|e| {
                                            e.kind == "reflection"
                                                && e.text.eq_ignore_ascii_case(&i)
                                        });
                                        if known {
                                            rec.importance_since_reflection = 0;
                                        } else {
                                            rec.calls_of(&label).insights_kept += 1;
                                            rec.note(now, "reflection", i);
                                        }
                                    }
                                }
                                Err(e) => {
                                    rec.importance_since_reflection = 0;
                                    missed(&mut rec, &handle, now, "reflect", &e);
                                }
                            }
                            let _ = records.save(&id, &rec);
                        }
                        Thought::Say { prompt, reply } => {
                            let result = office.say(&prompt);
                            if let Some(slot) = slot {
                                power.release(slot);
                            }
                            let mut rec = handle.record.lock().expect("record");
                            count_call(&mut rec, &label, office.take_call_report());
                            rec.calls_of(&label).talks += 1;
                            if let Err(e) = &result {
                                missed(&mut rec, &handle, now, "say its line in a talk", e);
                            }
                            drop(rec);
                            let _ = reply.send(result.map(|l| (l, label)));
                        }
                        Thought::Ask {
                            tag,
                            kind,
                            prompt,
                            options,
                            max_tokens,
                        } => {
                            let started = std::time::Instant::now();
                            let result = office.ask(&prompt, max_tokens, &kind);
                            let ms = started.elapsed().as_millis() as u64;
                            if let Some(slot) = slot {
                                power.release(slot);
                            }
                            let mut rec = handle.record.lock().expect("record");
                            let report = office.take_call_report();
                            let tokens_out = report.as_ref().map(|r| r.tokens_out).unwrap_or(0);
                            count_call(&mut rec, &label, report);
                            let reply = match result {
                                Ok(text) => {
                                    let (pick, text) = if options.is_empty() {
                                        (None, text)
                                    } else {
                                        match crate::choice::parse(&text, &options) {
                                            Some((i, why)) => (Some(i), why),
                                            None => (None, crate::screen::preview(&text, 120)),
                                        }
                                    };
                                    Reply {
                                        agent: id.clone(),
                                        tag,
                                        kind,
                                        pick,
                                        text,
                                        model: label.clone(),
                                        error: None,
                                        skipped: false,
                                        ms,
                                        tokens_out,
                                    }
                                }
                                Err(e) => {
                                    missed(&mut rec, &handle, now, &format!("answer ({kind})"), &e);
                                    Reply {
                                        agent: id.clone(),
                                        tag,
                                        kind,
                                        pick: None,
                                        text: String::new(),
                                        model: label.clone(),
                                        error: Some(e),
                                        skipped: false,
                                        ms,
                                        tokens_out,
                                    }
                                }
                            };
                            drop(rec);
                            let _ = records.save(&id, &handle.record.lock().expect("record"));
                            shared.replies.lock().expect("replies").push(reply);
                        }
                    }
                }
                Command::Task(packet) => {
                    handle.busy.fetch_add(1, Ordering::SeqCst);
                    handle.queued.fetch_sub(1, Ordering::SeqCst);
                    let slot = match office.spec().placement {
                        Placement::Worker { slot } => Some(slot),
                        Placement::Laptop => None,
                    };
                    if let Some(slot) = slot {
                        // Geeg first: the task waits while the phone is Geeg's (at most 30
                        // minutes, then it goes).
                        let mut waited = 0;
                        while let Some(why) = gated(&shared, &office) {
                            if waited == 0 {
                                office.note(
                                    EventKind::Waiting,
                                    "wait while Geeg uses this phone",
                                    &why,
                                );
                            }
                            if waited >= 360 {
                                break;
                            }
                            waited += 1;
                            std::thread::sleep(Duration::from_secs(5));
                        }
                        office.note(
                            EventKind::Waiting,
                            "wait for this phone's turn under the power rule",
                            &format!("P{slot}"),
                        );
                        power.acquire(slot);
                    }
                    shared.update(&packet.id, |r| r.state = TaskState::Running);
                    let outcome = office.run(&packet, &mut approver);
                    if let Some(slot) = slot {
                        power.release(slot);
                    }
                    let mut sent = outcome.handoffs.clone();
                    for p in &mut sent {
                        p.parent = Some(packet.id.clone());
                        p.depth = packet.depth + 1;
                        p.sensitivity = packet.sensitivity;
                        p.source = format!("handoff:{}", office.spec().id);
                    }
                    handoffs.lock().expect("handoffs").extend(sent);
                    {
                        let spec = office.spec();
                        let clean = outcome.status == Status::Succeeded && outcome.turns <= 3;
                        let mut rec = handle.record.lock().expect("record");
                        rec.task_ended(&outcome, &spec.specialties, clean);
                        let _ = records.save(&spec.id, &rec);
                    }
                    ended
                        .lock()
                        .expect("ended")
                        .push((office.spec().id.clone(), outcome.clone()));
                    shared.update(&packet.id, |r| {
                        r.state = TaskState::Ended;
                        r.outcome = Some(outcome);
                    });
                    handle.busy.fetch_sub(1, Ordering::SeqCst);
                }
            }
        }
    });
    if let Err(e) = spawned {
        let now = (err_shared.clock)();
        let _ = err_handle.board.lock().map(|mut b| {
            let _ = b.screen.record(
                now,
                Movement::new(
                    EventKind::Error,
                    "the office could not start",
                    &e.to_string(),
                ),
            );
        });
    }
}

/// Whether an outcome ended well, for counts on the console.
pub fn succeeded(record: &TaskRecord) -> bool {
    record
        .outcome
        .as_ref()
        .is_some_and(|o| o.status == Status::Succeeded)
}
