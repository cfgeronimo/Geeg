//! Tests for the HQ: routing, repeats, the power rule, approvals, model swaps and hand-offs.

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use ghq::catalog;
use ghq::hq::*;
use ghq::model::*;
use ghq::office::*;
use ghq::spec::*;
use serde_json::json;

fn temp_dir(name: &str) -> PathBuf {
    static N: AtomicU64 = AtomicU64::new(0);
    let dir = std::env::temp_dir().join(format!(
        "ghq-hq-{}-{}-{}",
        std::process::id(),
        name,
        N.fetch_add(1, Ordering::SeqCst)
    ));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

/// Hands each agent the next script queued for it, or one that just answers "ok".
#[derive(Default)]
struct Scripts(Mutex<HashMap<String, Vec<Scripted>>>);

impl Scripts {
    fn queue(&self, agent: &str, s: Scripted) {
        self.0
            .lock()
            .unwrap()
            .entry(agent.into())
            .or_default()
            .push(s);
    }
}

struct Factory(Arc<Scripts>);

impl ModelFactory for Factory {
    fn build(&self, agent: &str, binding: &ModelBinding) -> Box<dyn ModelPort> {
        let mut map = (self.0).0.lock().unwrap();
        match map.get_mut(agent).filter(|v| !v.is_empty()) {
            Some(v) => Box::new(v.remove(0)),
            None => {
                let mut s = Scripted::new(binding.context_tokens, binding.tool_calls)
                    .labelled(&format!("stand-in:{}", binding.model));
                for _ in 0..20 {
                    s = s.say("ok");
                }
                Box::new(s)
            }
        }
    }
}

fn start(scripts: Arc<Scripts>, name: &str) -> Arc<Hq> {
    let mut config = HqConfig::new(temp_dir(name));
    config.power.start_gap_ms = 0;
    config.approval_timeout = Duration::from_millis(300);
    let agents = catalog::default_rooms()
        .into_iter()
        .chain([catalog::workshop()])
        .map(|a| (a, None))
        .collect();
    Hq::start(agents, Arc::new(Factory(scripts)), config, system_clock()).unwrap()
}

fn packet(goal: &str, sensitivity: Sensitivity) -> TaskPacket {
    TaskPacket {
        id: String::new(),
        goal: goal.into(),
        sensitivity,
        source: "test".into(),
        files: vec![],
        data: None,
        room: None,
        specialty: None,
        max_turns: None,
        parent: None,
        depth: 0,
    }
}

fn wait_end(hq: &Hq, id: &str) -> TaskRecord {
    let until = Instant::now() + Duration::from_secs(10);
    loop {
        hq.tick();
        if let Some(r) = hq.task(id)
            && r.state == TaskState::Ended
        {
            return r;
        }
        assert!(Instant::now() < until, "task {id} did not end");
        std::thread::sleep(Duration::from_millis(10));
    }
}

#[test]
fn tasks_go_to_an_agent_that_does_the_work() {
    let hq = start(Arc::default(), "route");
    let mut p = packet("Fix the parser.", Sensitivity::Work);
    p.specialty = Some("math".into());
    let r = hq.submit(p).unwrap();
    assert_eq!(r.agent, "observatory");
    let rec = wait_end(&hq, &r.task);
    assert_eq!(rec.outcome.unwrap().status, Status::Succeeded);
}

#[test]
fn personal_tasks_only_reach_the_laptop() {
    let hq = start(Arc::default(), "personal");
    for _ in 0..3 {
        let r = hq
            .submit(packet("My own words.", Sensitivity::Personal))
            .unwrap();
        assert_eq!(r.agent, "workshop");
    }
    let mut p = packet("My own words.", Sensitivity::Personal);
    p.room = Some("forge".into());
    assert!(hq.submit(p).unwrap_err().contains("work tasks only"));
    let mut p = packet("My own words.", Sensitivity::Personal);
    p.specialty = Some("data".into());
    assert!(
        hq.submit(p).is_err(),
        "only phones do data work, and none may see this"
    );
}

#[test]
fn a_repeated_send_queues_nothing_new() {
    let hq = start(Arc::default(), "repeat");
    let mut p = packet("Once.", Sensitivity::Work);
    p.id = "same-id".into();
    p.room = Some("garden".into());
    let first = hq.submit(p.clone()).unwrap();
    let again = hq.submit(p).unwrap();
    assert!(!first.repeat && again.repeat);
    assert_eq!(first.agent, again.agent);
    wait_end(&hq, "same-id");
    assert_eq!(hq.recent_tasks(10).len(), 1);
}

#[test]
fn work_spreads_to_the_least_busy_agent() {
    // The first agent stays busy for a moment, so the second task cannot find it free again.
    let scripts = Arc::new(Scripts::default());
    for id in [
        "forge",
        "study",
        "lab",
        "archive",
        "garden",
        "dock",
        "observatory",
        "studio",
    ] {
        scripts.queue(
            id,
            Scripted::new(4096, ToolCallStyle::Text).slow(400).say("ok"),
        );
    }
    let hq = start(scripts, "spread");
    let mut agents = Vec::new();
    for _ in 0..2 {
        let mut p = packet("Write code.", Sensitivity::Work);
        p.specialty = Some("coding".into());
        agents.push(hq.submit(p).unwrap().agent);
    }
    assert_ne!(agents[0], agents[1]);
}

#[test]
fn the_power_rule_holds_phones_back() {
    let t = Arc::new(AtomicU64::new(0));
    let tc = t.clone();
    let clock: Clock = Arc::new(move || tc.load(Ordering::SeqCst));
    let gate = Arc::new(PowerGate::new(PowerRule::default(), clock));
    gate.acquire(1);
    t.store(20_000, Ordering::SeqCst);
    gate.acquire(3);
    // P2 shares a supply with P1: it waits until P1 is done, whatever the time.
    let g = gate.clone();
    let waiter = std::thread::spawn(move || {
        g.acquire(2);
    });
    t.store(60_000, Ordering::SeqCst);
    std::thread::sleep(Duration::from_millis(700));
    assert_eq!(gate.running(), vec![1, 3]);
    gate.release(1);
    waiter.join().unwrap();
    assert_eq!(gate.running(), vec![3, 2]);
    // A start right after another waits for the gap.
    let g = gate.clone();
    let late = std::thread::spawn(move || g.acquire(5));
    std::thread::sleep(Duration::from_millis(600));
    assert_eq!(gate.running().len(), 2, "the 20 s gap has not passed");
    t.store(80_001, Ordering::SeqCst);
    late.join().unwrap();
    assert_eq!(gate.running().len(), 3);
}

#[test]
fn approvals_are_answered_or_run_out() {
    let scripts = Arc::new(Scripts::default());
    let mut forge = Scripted::new(4096, ToolCallStyle::Text);
    forge = forge
        .say("CALL shell.run {\"command\": \"echo one\"}")
        .say("CALL shell.run {\"command\": \"echo two\"}")
        .say("CALL done {\"summary\": \"tried both\"}");
    scripts.queue("forge", forge);
    let hq = start(scripts, "approve");
    let mut p = packet("Run two commands.", Sensitivity::Work);
    p.room = Some("forge".into());
    let r = hq.submit(p).unwrap();
    // Answer the first request yes; let the second run out.
    let until = Instant::now() + Duration::from_secs(5);
    let first = loop {
        if let Some(a) = hq.approvals.pending().first().cloned() {
            break a;
        }
        assert!(Instant::now() < until);
        std::thread::sleep(Duration::from_millis(5));
    };
    assert_eq!(first.tool, "shell.run");
    assert!(hq.approvals.answer(first.id, true));
    assert!(
        !hq.approvals.answer(first.id, true),
        "an answer counts once"
    );
    let rec = wait_end(&hq, &r.task);
    assert_eq!(rec.outcome.unwrap().summary, "tried both");
    assert!(
        hq.approvals.pending().is_empty(),
        "the unanswered one expired"
    );
    let board = hq.agent("forge").unwrap().board.clone();
    let answers: Vec<String> = board
        .lock()
        .unwrap()
        .recent(200)
        .iter()
        .filter(|e| e.kind == ghq::screen::EventKind::ApprovalAnswered)
        .map(|e| e.preview.clone())
        .collect();
    assert_eq!(answers, vec!["approved", "denied"]);
}

#[test]
fn a_model_swap_takes_effect_between_tasks_and_lasts() {
    let dir = temp_dir("plug");
    catalog::write_defaults(&dir).unwrap();
    let (rooms, _) = catalog::load_dir(&dir);
    let agents = rooms
        .into_iter()
        .map(|a| {
            let path = std::fs::read_dir(&dir)
                .unwrap()
                .flatten()
                .map(|e| e.path())
                .find(|p| p.to_string_lossy().ends_with(&format!("-{}.json", a.id)));
            (a, path)
        })
        .collect();
    let mut config = HqConfig::new(temp_dir("plug-data"));
    config.power.start_gap_ms = 0;
    let hq = Hq::start(
        agents,
        Arc::new(Factory(Arc::default())),
        config,
        system_clock(),
    )
    .unwrap();
    let mut binding = hq.agent("dock").unwrap().spec.lock().unwrap().model.clone();
    binding.model = "qwen-coder-1.5b".into();
    hq.plug("dock", binding, "the owner tried another model")
        .unwrap();
    let mut p = packet("Sort this.", Sensitivity::Work);
    p.room = Some("dock".into());
    let r = hq.submit(p).unwrap();
    let rec = wait_end(&hq, &r.task);
    assert_eq!(rec.outcome.unwrap().model, "stand-in:qwen-coder-1.5b");
    let text = std::fs::read_to_string(dir.join("5-dock.json")).unwrap();
    assert!(
        text.contains("qwen-coder-1.5b"),
        "the swap was written to the manifest"
    );
    let mut bad = hq.agent("dock").unwrap().spec.lock().unwrap().model.clone();
    bad.max_output_tokens = 0;
    assert!(hq.plug("dock", bad, "bad").is_err());
}

#[test]
fn an_agent_can_hand_work_to_another() {
    let scripts = Arc::new(Scripts::default());
    let workshop = Scripted::new(200_000, ToolCallStyle::Native)
        .call("fs.write", json!({"path": "work/plan.md", "content": "1. add 2 and 2"}))
        .call(
            "handoff",
            json!({"specialty": "math", "goal": "Do step 1 of the plan.", "files": ["work/plan.md"]}),
        )
        .call("done", json!({"summary": "planned and handed on"}));
    scripts.queue("workshop", workshop);
    let observatory = Scripted::new(4096, ToolCallStyle::Text)
        .say("CALL fs.read {\"path\": \"inbox/plan.md\"}")
        .say("CALL done {\"summary\": \"4\"}");
    scripts.queue("observatory", observatory);
    let hq = start(scripts, "handoff");
    let mut p = packet("Plan a sum and get it done.", Sensitivity::Work);
    p.id = "parent".into();
    p.room = Some("workshop".into());
    hq.submit(p).unwrap();
    wait_end(&hq, "parent");
    let child = wait_end(&hq, "parent-h1");
    assert_eq!(child.agent, "observatory");
    assert_eq!(child.parent.as_deref(), Some("parent"));
    assert_eq!(child.source, "handoff:workshop");
    let out = child.outcome.unwrap();
    assert_eq!(out.status, Status::Succeeded, "{}", out.summary);
    assert_eq!(out.summary, "4");
}

#[test]
fn a_personal_task_cannot_be_handed_to_a_phone() {
    let scripts = Arc::new(Scripts::default());
    let workshop = Scripted::new(200_000, ToolCallStyle::Native)
        .call(
            "handoff",
            json!({"agent": "forge", "goal": "Use my words."}),
        )
        .call("done", json!({"summary": "tried"}));
    scripts.queue("workshop", workshop);
    let hq = start(scripts, "handoff-personal");
    let mut p = packet("Mine.", Sensitivity::Personal);
    p.id = "mine".into();
    hq.submit(p).unwrap();
    wait_end(&hq, "mine");
    std::thread::sleep(Duration::from_millis(50));
    hq.tick();
    assert!(hq.task("mine-h1").is_none());
    let summary = hq.task("mine").unwrap().outcome.unwrap().summary;
    assert!(summary.contains("could not be sent"), "{summary}");
}

fn wait_for(mut ok: impl FnMut() -> bool) {
    let until = Instant::now() + Duration::from_secs(15);
    while !ok() {
        assert!(Instant::now() < until, "timed out");
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[test]
fn a_model_is_asked_one_real_question_and_a_failure_is_retried_once_then_kept() {
    let scripts = Arc::new(Scripts::default());
    scripts.queue(
        "forge",
        Scripted::new(4096, ToolCallStyle::Text)
            .labelled("down")
            .fail(ModelError::Unreachable("connection refused".into()))
            .fail(ModelError::Unreachable("connection refused".into())),
    );
    let hq = start(scripts, "probe");
    // The stand-in that answers "ok".
    assert!(hq.probe("study"));
    let study = hq.agent("study").unwrap();
    wait_for(|| study.answers.lock().unwrap().state == "answers");
    assert_eq!(study.answers.lock().unwrap().detail, "ok");
    // The one that is down: tried twice, then shown as not answering, with its own words.
    assert!(hq.probe("forge"));
    let forge = hq.agent("forge").unwrap();
    wait_for(|| forge.answers.lock().unwrap().state == "no_answer");
    assert!(
        forge
            .answers
            .lock()
            .unwrap()
            .detail
            .contains("connection refused")
    );
    let rec = forge.record.lock().unwrap();
    let c = &rec.calls["down"];
    assert_eq!((c.calls, c.failed, c.retried), (1, 1, 1));
    assert!(c.last_error.contains("connection refused"));
}

#[test]
fn a_failed_plan_keeps_the_routine_and_records_the_real_error() {
    let scripts = Arc::new(Scripts::default());
    scripts.queue(
        "lab",
        Scripted::new(4096, ToolCallStyle::Text)
            .labelled("refuses")
            .fail(ModelError::Refused("401 Invalid API Key".into())),
    );
    let hq = start(scripts, "missed");
    let thought = Thought::Plan {
        memories: String::new(),
        menu: vec!["gym".into()],
    };
    assert!(hq.think("lab", thought, "You have learned: x.".into()));
    let lab = hq.agent("lab").unwrap();
    wait_for(|| lab.record.lock().unwrap().latest("missed").is_some());
    let rec = lab.record.lock().unwrap();
    let missed = rec.latest("missed").unwrap();
    assert!(
        missed.text.contains("keeps the usual routine") && missed.text.contains("Invalid API Key")
    );
    // A refused key is not a passing outage: no retry.
    assert_eq!(rec.calls["refuses"].retried, 0);
    assert!(hq.take_choices().is_empty());
}

#[test]
fn an_agent_says_one_line_in_a_talk_and_the_model_is_named() {
    let scripts = Arc::new(Scripts::default());
    scripts.queue(
        "study",
        Scripted::new(4096, ToolCallStyle::Text)
            .labelled("talker")
            .chatting(&["[Say one short line]SAY: \"Hello there, Forge.\""]),
    );
    let hq = start(scripts, "say");
    let (tx, rx) = std::sync::mpsc::channel();
    let prompt = ghq::talk::prompt("Forge", "Library", "Forge is a friend.", &[]);
    assert!(hq.think("study", Thought::Say { prompt, reply: tx }, String::new()));
    let (line, model) = rx.recv_timeout(Duration::from_secs(10)).unwrap().unwrap();
    assert_eq!(line, "Hello there, Forge.");
    assert_eq!(model, "talker");
    let study = hq.agent("study").unwrap();
    assert_eq!(study.record.lock().unwrap().calls["talker"].talks, 1);
}
