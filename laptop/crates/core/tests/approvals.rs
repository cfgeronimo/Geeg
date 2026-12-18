//! Approvals: one record on the laptop, two screens, the first answer wins
//! (`docs/PROTOCOL.md`, section 10; ADR 0010; `docs/TEST_PLAN.md`, Gate 3, "Offline queue").

mod common;

use common::{Bench, Phone, error_code, frame, kinds, one};
use geeg_core::{ApprovalAsk, ApprovalState, ApprovalView, CoreError, NewTask, Reply};
use geeg_protocol::messages::{
    AnsweredBy, ApprovalDecision, ApprovalRequest, ApprovalResolved, ApprovalResult, ApprovalScope,
    Frame, Kind, SyncSnapshot, ToolClass, WireTier,
};
use geeg_protocol::types::{ErrorCode, State, TaskId};
use serde_json::json;
use uuid::Uuid;

/// A key-shaped string that is no key, put together here so that no file holds it whole.
fn fake_key() -> String {
    format!(
        "sk-{}-{}",
        "ant", "api03-FAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE0000"
    )
}

fn create(bench: &mut Bench, goal: &str) -> TaskId {
    static NEXT: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
    let key = format!(
        "approval-{}",
        NEXT.fetch_add(1, std::sync::atomic::Ordering::SeqCst)
    );
    bench
        .engine
        .create_task(
            bench.now,
            NewTask {
                goal: goal.to_string(),
                idempotency_key: key,
                ..NewTask::default()
            },
        )
        .unwrap()
        .task
        .id
}

/// A task the fake device asks an approval for, at the moment it waits.
fn waiting(bench: &mut Bench) -> (TaskId, ApprovalView) {
    let task = create(bench, "needs a yes fake:approve fake:run=2s");
    for _ in 0..10 {
        if bench.state(task) == State::NeedsApproval {
            break;
        }
        bench.run(1);
    }
    assert_eq!(bench.state(task), State::NeedsApproval);
    let pending = bench.engine.approvals_pending();
    assert_eq!(pending.len(), 1);
    (task, pending[0].clone())
}

fn run_until(bench: &mut Bench, task: TaskId, state: State, limit_s: u32) {
    for _ in 0..limit_s {
        if bench.state(task) == state {
            return;
        }
        bench.run(1);
    }
    panic!(
        "task is {} after {limit_s} s, not {state}",
        bench.state(task)
    );
}

fn answer_text(approval: Uuid, decision: &str, scope: &str) -> (Uuid, String) {
    frame(
        "approval.answer",
        json!({ "approval_id": approval, "decision": decision, "scope": scope }),
    )
}

fn requests(frames: &[Frame]) -> Vec<ApprovalRequest> {
    frames
        .iter()
        .filter(|frame| frame.kind() == Some(Kind::ApprovalRequest))
        .map(|frame| frame.body_as().unwrap())
        .collect()
}

fn resolutions(frames: &[Frame]) -> Vec<ApprovalResolved> {
    frames
        .iter()
        .filter(|frame| frame.kind() == Some(Kind::ApprovalResolved))
        .map(|frame| frame.body_as().unwrap())
        .collect()
}

fn resolved(reply: &Reply) -> ApprovalResolved {
    one(reply, Kind::ApprovalResolved).body_as().unwrap()
}

fn bridge(bench: &mut Bench, seed: u8) -> Phone {
    let mut phone = Phone::bridge(seed);
    bench.pair(&mut phone, WireTier::Personal);
    bench.sign_in(&mut phone);
    phone
}

// ---- on the laptop ----

#[test]
fn a_request_waits_for_the_owner_and_an_approval_lets_the_task_go_on() {
    let mut bench = Bench::new();
    let (task, request) = waiting(&mut bench);
    assert_eq!(request.task_id, task);
    assert_eq!(request.state, ApprovalState::Pending);
    assert_eq!(request.tool, "shell");
    assert_eq!(request.tool_class, ToolClass::SideEffect);
    assert!(request.arguments.get("command").is_some());
    assert!(!request.warnings.is_empty());
    assert_eq!(request.expires_at, request.created_at + 900_000);
    assert_eq!(request.answered_by, None);

    let answered = bench
        .engine
        .answer_approval(
            bench.now,
            request.id,
            ApprovalDecision::Approve,
            ApprovalScope::Once,
        )
        .unwrap();
    assert_eq!(answered.state, ApprovalState::Approved);
    assert_eq!(answered.scope, Some(ApprovalScope::Once));
    assert_eq!(answered.answered_by, Some(AnsweredBy::Laptop));
    assert_eq!(answered.resolved_at, Some(bench.now));
    assert_eq!(bench.state(task), State::Running);
    assert!(bench.engine.approvals_pending().is_empty());
    run_until(&mut bench, task, State::Succeeded, 10);

    let audit = bench.audit();
    let asked = audit
        .iter()
        .find(|row| row.action == "approval.request")
        .expect("the request is audited");
    assert_eq!(asked.subject.as_deref(), Some(task.to_string().as_str()));
    assert!(asked.detail.contains("shell"));
    let answer = audit
        .iter()
        .find(|row| row.action == "approval.answer")
        .expect("the answer is audited");
    assert_eq!(answer.actor, "owner");
    assert!(
        answer.detail.contains("\"decision\":\"approved\""),
        "{}",
        answer.detail
    );
    assert!(
        answer.detail.contains("\"scope\":\"once\""),
        "{}",
        answer.detail
    );
    assert!(
        answer.detail.contains("\"surface\":\"laptop\""),
        "{}",
        answer.detail
    );
    assert_eq!(&bench.engine.replay().unwrap(), bench.engine.orchestrator());
}

#[test]
fn a_denial_fails_the_task_with_the_reason_shown() {
    let mut bench = Bench::new();
    let (task, request) = waiting(&mut bench);
    let answered = bench
        .engine
        .answer_approval(
            bench.now,
            request.id,
            ApprovalDecision::Deny,
            ApprovalScope::Once,
        )
        .unwrap();
    assert_eq!(answered.state, ApprovalState::Denied);
    let view = bench.task(task);
    assert_eq!(view.state, State::Failed);
    assert_eq!(view.error.unwrap().code, ErrorCode::ApprovalDenied);
    bench.run(10);
    assert_eq!(
        bench.state(task),
        State::Failed,
        "the device stopped working on it"
    );
}

#[test]
fn a_second_answer_on_the_laptop_gets_the_first_one_back() {
    let mut bench = Bench::new();
    let (task, request) = waiting(&mut bench);
    bench
        .engine
        .answer_approval(
            bench.now,
            request.id,
            ApprovalDecision::Approve,
            ApprovalScope::Session,
        )
        .unwrap();
    bench.now += 1_000;
    let late = bench
        .engine
        .answer_approval(
            bench.now,
            request.id,
            ApprovalDecision::Deny,
            ApprovalScope::Once,
        )
        .unwrap();
    assert_eq!(
        late.state,
        ApprovalState::Approved,
        "the first answer stands"
    );
    assert_eq!(late.scope, Some(ApprovalScope::Session));
    assert_eq!(late.resolved_at, Some(bench.now - 1_000));
    assert_ne!(bench.state(task), State::Failed);
    let answers = bench
        .audit()
        .into_iter()
        .filter(|row| row.action == "approval.answer")
        .count();
    assert_eq!(answers, 1);
}

#[test]
fn a_request_can_only_be_made_for_a_side_effect_of_a_running_task() {
    let mut bench = Bench::new();
    let task = create(&mut bench, "wait fake:run=300s");
    let ask = |task_id: TaskId, tool_class: ToolClass| ApprovalAsk {
        task_id,
        tool: "shell".to_string(),
        tool_class,
        arguments: json!({ "command": "dir" }).as_object().unwrap().clone(),
        warnings: vec![],
    };
    // Offered, not yet running.
    let early = bench
        .engine
        .request_approval(bench.now, ask(task, ToolClass::SideEffect));
    assert!(matches!(early, Err(CoreError::BadRequest(_))), "{early:?}");
    run_until(&mut bench, task, State::Running, 5);
    let read_only = bench
        .engine
        .request_approval(bench.now, ask(task, ToolClass::ReadOnly));
    assert!(
        matches!(read_only, Err(CoreError::BadRequest(_))),
        "a read-only tool runs without asking"
    );
    let unknown = bench.engine.request_approval(
        bench.now,
        ask(TaskId(Uuid::new_v4()), ToolClass::SideEffect),
    );
    assert!(matches!(unknown, Err(CoreError::NotFound)), "{unknown:?}");
    assert!(bench.engine.approvals_pending().is_empty());

    let made = bench
        .engine
        .request_approval(bench.now, ask(task, ToolClass::SideEffect))
        .unwrap();
    assert_eq!(bench.state(task), State::NeedsApproval);
    let twice = bench
        .engine
        .request_approval(bench.now, ask(task, ToolClass::SideEffect));
    assert!(
        matches!(twice, Err(CoreError::BadRequest(_))),
        "one request at a time for a task"
    );
    assert_eq!(bench.engine.approvals_pending(), [made]);
}

#[test]
fn a_key_in_the_arguments_is_removed_before_the_request_is_stored_or_sent() {
    let mut bench = Bench::new();
    let mut phone = bridge(&mut bench, 0x11);
    let task = create(&mut bench, "wait fake:run=300s");
    run_until(&mut bench, task, State::Running, 5);
    let made = bench
        .engine
        .request_approval(
            bench.now,
            ApprovalAsk {
                task_id: task,
                tool: "shell".to_string(),
                tool_class: ToolClass::SideEffect,
                arguments: json!({ "command": format!("curl -H 'x-api-key: {}' example.invalid", fake_key()) })
                    .as_object()
                    .unwrap()
                    .clone(),
                warnings: vec![format!("It names {}", fake_key())],
            },
        )
        .unwrap();
    assert!(!format!("{made:?}").contains("FAKEFAKE"));
    let sent = bench.deliver(&mut phone);
    assert_eq!(requests(&sent).len(), 1);
    assert!(
        sent.iter()
            .all(|frame| !frame.to_text().contains("FAKEFAKE"))
    );
    assert!(!bench.everything_written().contains("FAKEFAKE"));
    let row = bench
        .engine
        .database()
        .approval(&made.id.to_string())
        .unwrap()
        .unwrap();
    assert!(!row.arguments.contains("FAKEFAKE") && !row.warnings.contains("FAKEFAKE"));
}

#[test]
fn an_answer_to_a_request_nobody_made_is_refused() {
    let mut bench = Bench::new();
    let unknown = bench.engine.answer_approval(
        bench.now,
        Uuid::new_v4(),
        ApprovalDecision::Approve,
        ApprovalScope::Once,
    );
    assert!(
        matches!(unknown, Err(CoreError::NoSuchApproval)),
        "{unknown:?}"
    );
}

// ---- two screens ----

#[test]
fn the_phone_is_shown_the_same_request_and_its_answer_wins_when_it_is_first() {
    let mut bench = Bench::new();
    let mut phone = bridge(&mut bench, 0x11);
    let (task, request) = waiting(&mut bench);

    let shown = requests(&bench.deliver_and_ack(&mut phone));
    assert_eq!(shown.len(), 1);
    assert_eq!(shown[0].approval_id, request.id, "one record, two screens");
    assert_eq!(shown[0].task_id, task);
    assert_eq!(shown[0].tool, "shell");
    assert_eq!(shown[0].expires_at, request.expires_at);

    let (msg_id, text) = answer_text(request.id, "approve", "once");
    let reply = bench.send_text(&phone, &text);
    assert_eq!(kinds(&reply), ["approval.resolved", "ack"]);
    assert_eq!(one(&reply, Kind::ApprovalResolved).re, Some(msg_id));
    assert_eq!(one(&reply, Kind::Ack).re, Some(msg_id));
    let result = resolved(&reply);
    assert_eq!(result.approval_id, request.id);
    assert_eq!(result.decision, ApprovalResult::Approved);
    assert_eq!(result.scope, Some(ApprovalScope::Once));
    assert_eq!(result.answered_by, AnsweredBy::N30);
    assert_eq!(result.resolved_at, bench.now);

    // The owner clicks "deny" on the laptop a moment later: the screen shows what was decided.
    bench.now += 500;
    let late = bench
        .engine
        .answer_approval(
            bench.now,
            request.id,
            ApprovalDecision::Deny,
            ApprovalScope::Once,
        )
        .unwrap();
    assert_eq!(late.state, ApprovalState::Approved);
    assert_eq!(late.answered_by, Some(AnsweredBy::N30));
    assert_eq!(late.answered_by_device.as_ref(), Some(&phone.id));

    bench.run_with(&phone, 8);
    assert_eq!(bench.state(task), State::Succeeded);
    let answer = bench
        .audit()
        .into_iter()
        .find(|row| row.action == "approval.answer")
        .unwrap();
    assert_eq!(answer.actor, format!("device:{}", phone.id));
    assert!(
        answer.detail.contains("\"surface\":\"n30\""),
        "{}",
        answer.detail
    );
    assert!(
        resolutions(&bench.deliver(&mut phone)).is_empty(),
        "the phone that answered got the result as its reply, not a second time"
    );
    assert_eq!(&bench.engine.replay().unwrap(), bench.engine.orchestrator());
}

#[test]
fn an_answer_sent_late_gets_the_stored_result_back() {
    let mut bench = Bench::new();
    let mut phone = bridge(&mut bench, 0x11);
    let (task, request) = waiting(&mut bench);
    bench.deliver_and_ack(&mut phone);
    // The phone goes away with the request on its screen. The owner answers on the laptop.
    bench.disconnect(&phone);
    bench
        .engine
        .answer_approval(
            bench.now,
            request.id,
            ApprovalDecision::Deny,
            ApprovalScope::Once,
        )
        .unwrap();
    assert_eq!(bench.state(task), State::Failed);

    // The phone comes back and sends the answer that waited in its outbox.
    bench.now += 60_000;
    bench.sign_in(&mut phone);
    let told = resolutions(&bench.deliver_and_ack(&mut phone));
    assert_eq!(
        told.len(),
        1,
        "it is told what was decided while it was away"
    );
    assert_eq!(told[0].decision, ApprovalResult::Denied);
    assert_eq!(told[0].answered_by, AnsweredBy::Laptop);

    let (msg_id, text) = answer_text(request.id, "approve", "task_class");
    let reply = bench.send_text(&phone, &text);
    assert_eq!(kinds(&reply), ["approval.resolved", "ack"]);
    let result = resolved(&reply);
    assert_eq!(result.decision, ApprovalResult::Denied, "the stored result");
    assert_eq!(result.answered_by, AnsweredBy::Laptop);
    assert_eq!(result.resolved_at, bench.now - 60_000);
    assert_eq!(one(&reply, Kind::ApprovalResolved).re, Some(msg_id));
    assert_eq!(
        bench.state(task),
        State::Failed,
        "the late answer changed nothing"
    );

    // The same message again, as an outbox repeats it.
    let again = bench.send_text(&phone, &text);
    assert_eq!(resolved(&again).decision, ApprovalResult::Denied);
}

#[test]
fn every_personal_phone_is_told_how_a_request_ended() {
    let mut bench = Bench::new();
    let mut phone = bridge(&mut bench, 0x11);
    let mut tablet = bridge(&mut bench, 0x22);
    let (_, request) = waiting(&mut bench);
    assert_eq!(requests(&bench.deliver_and_ack(&mut phone)).len(), 1);
    assert_eq!(requests(&bench.deliver_and_ack(&mut tablet)).len(), 1);

    let (_, text) = answer_text(request.id, "deny", "once");
    bench.send_text(&tablet, &text);
    let told = resolutions(&bench.deliver_and_ack(&mut phone));
    assert_eq!(told.len(), 1);
    assert_eq!(told[0].decision, ApprovalResult::Denied);
    assert_eq!(told[0].answered_by, AnsweredBy::N30);
    assert!(resolutions(&bench.deliver(&mut tablet)).is_empty());
}

#[test]
fn a_worker_is_not_shown_a_request_and_may_not_answer_one() {
    let mut bench = Bench::new();
    let mut worker = Phone::worker(0x44);
    bench.pair(&mut worker, WireTier::Worker);
    bench.sign_in(&mut worker);
    let (task, request) = waiting(&mut bench);
    assert!(bench.deliver(&mut worker).is_empty());

    let (msg_id, text) = answer_text(request.id, "approve", "once");
    let reply = bench.send_text(&worker, &text);
    assert_eq!(kinds(&reply), ["error"]);
    assert_eq!(error_code(&reply), "policy_blocked");
    assert_eq!(one(&reply, Kind::Error).re, Some(msg_id));
    assert_eq!(bench.state(task), State::NeedsApproval);
    assert_eq!(bench.engine.approvals_pending().len(), 1);
    let refused = bench
        .audit()
        .into_iter()
        .find(|row| row.action == "request.refused")
        .expect("the refusal is audited");
    assert_eq!(refused.actor, format!("device:{}", worker.id));

    let snapshot: SyncSnapshot = one(
        &bench.send(&worker, "sync.request", json!({})),
        Kind::SyncSnapshot,
    )
    .body_as()
    .unwrap();
    assert!(snapshot.approvals.is_empty());
}

#[test]
fn a_phones_answer_to_a_request_nobody_made_is_refused() {
    let mut bench = Bench::new();
    let phone = bridge(&mut bench, 0x11);
    let (_, text) = answer_text(Uuid::new_v4(), "approve", "once");
    let reply = bench.send_text(&phone, &text);
    assert_eq!(kinds(&reply), ["error"]);
    assert_eq!(error_code(&reply), "bad_message");
}

#[test]
fn the_snapshot_lists_the_requests_that_wait() {
    let mut bench = Bench::new();
    let phone = bridge(&mut bench, 0x11);
    let (_, request) = waiting(&mut bench);
    let snapshot: SyncSnapshot = one(
        &bench.send(&phone, "sync.request", json!({})),
        Kind::SyncSnapshot,
    )
    .body_as()
    .unwrap();
    assert_eq!(snapshot.approvals.len(), 1);
    assert_eq!(snapshot.approvals[0].approval_id, request.id);

    bench
        .engine
        .answer_approval(
            bench.now,
            request.id,
            ApprovalDecision::Approve,
            ApprovalScope::Once,
        )
        .unwrap();
    let after: SyncSnapshot = one(
        &bench.send(&phone, "sync.request", json!({})),
        Kind::SyncSnapshot,
    )
    .body_as()
    .unwrap();
    assert!(after.approvals.is_empty());
}

// ---- time ----

#[test]
fn a_request_expires_after_fifteen_minutes_and_counts_as_denied() {
    let mut bench = Bench::new();
    let mut phone = bridge(&mut bench, 0x11);
    let (task, request) = waiting(&mut bench);
    bench.deliver_and_ack(&mut phone);

    let left = u32::try_from((request.expires_at - bench.now) / 1_000).unwrap();
    bench.run_with(&phone, left - 1);
    assert_eq!(bench.state(task), State::NeedsApproval);
    bench.run_with(&phone, 2);

    let view = bench.task(task);
    assert_eq!(view.state, State::Failed);
    assert_eq!(view.error.unwrap().code, ErrorCode::ApprovalExpired);
    let stored = bench.engine.approvals(10).unwrap();
    assert_eq!(stored[0].state, ApprovalState::Expired);
    assert_eq!(stored[0].answered_by, Some(AnsweredBy::Nobody));
    assert_eq!(stored[0].scope, None);
    let told = resolutions(&bench.deliver_and_ack(&mut phone));
    assert_eq!(told.len(), 1);
    assert_eq!(told[0].decision, ApprovalResult::Expired);
    assert_eq!(told[0].answered_by, AnsweredBy::Nobody);
    assert_eq!(told[0].scope, None);
    let expired = bench
        .audit()
        .into_iter()
        .find(|row| row.action == "approval.expired")
        .expect("an expired request is audited");
    assert_eq!(expired.actor, "system");

    // An answer after that gets the stored result back.
    let (_, text) = answer_text(request.id, "approve", "once");
    assert_eq!(
        resolved(&bench.send_text(&phone, &text)).decision,
        ApprovalResult::Expired
    );
    let late = bench
        .engine
        .answer_approval(
            bench.now,
            request.id,
            ApprovalDecision::Approve,
            ApprovalScope::Once,
        )
        .unwrap();
    assert_eq!(late.state, ApprovalState::Expired);
}

#[test]
fn a_request_that_waits_keeps_waiting_through_a_restart() {
    let mut bench = Bench::new();
    let (task, request) = waiting(&mut bench);
    bench.restart(60_000);
    let pending = bench.engine.approvals_pending();
    assert_eq!(pending.len(), 1);
    assert_eq!(pending[0].id, request.id);
    assert_eq!(
        pending[0].expires_at, request.expires_at,
        "its time goes on"
    );
    assert_eq!(bench.state(task), State::NeedsApproval);

    let answered = bench
        .engine
        .answer_approval(
            bench.now,
            request.id,
            ApprovalDecision::Approve,
            ApprovalScope::Once,
        )
        .unwrap();
    assert_eq!(answered.state, ApprovalState::Approved);
    assert_eq!(bench.state(task), State::Running);
    assert_eq!(&bench.engine.replay().unwrap(), bench.engine.orchestrator());
}

#[test]
fn a_request_that_ran_out_while_the_laptop_was_off_expires_when_it_starts() {
    let mut bench = Bench::new();
    let (task, request) = waiting(&mut bench);
    bench.restart(3_600_000);
    bench.run(1);
    assert!(bench.engine.approvals_pending().is_empty());
    assert_eq!(
        bench.engine.approvals(10).unwrap()[0].state,
        ApprovalState::Expired
    );
    assert_eq!(bench.engine.approvals(10).unwrap()[0].id, request.id);
    assert_eq!(bench.state(task), State::Failed);
}

#[test]
fn a_task_that_ends_another_way_closes_its_request() {
    let mut bench = Bench::new();
    let mut phone = bridge(&mut bench, 0x11);
    let (task, request) = waiting(&mut bench);
    bench.deliver_and_ack(&mut phone);

    bench.engine.cancel_task(bench.now, task).unwrap();
    assert_eq!(bench.state(task), State::Canceled);
    assert!(bench.engine.approvals_pending().is_empty());
    let stored = bench.engine.approvals(10).unwrap();
    assert_eq!(stored[0].id, request.id);
    assert_eq!(stored[0].state, ApprovalState::Expired);
    assert_eq!(stored[0].answered_by, Some(AnsweredBy::Nobody));
    let told = resolutions(&bench.deliver_and_ack(&mut phone));
    assert_eq!(told.len(), 1, "the phone's card is closed");
    assert_eq!(told[0].decision, ApprovalResult::Expired);
    assert!(
        bench
            .audit_actions()
            .contains(&"approval.withdrawn".to_string())
    );
}

// ---- found by the review ----

#[test]
fn a_request_that_ended_while_the_phone_was_away_is_not_shown_to_it_afterwards() {
    let mut bench = Bench::new();
    let mut phone = bridge(&mut bench, 0x11);
    bench.disconnect(&phone);
    let (_, request) = waiting(&mut bench);
    bench
        .engine
        .answer_approval(
            bench.now,
            request.id,
            ApprovalDecision::Approve,
            ApprovalScope::Once,
        )
        .unwrap();

    bench.sign_in(&mut phone);
    let frames = bench.deliver_and_ack(&mut phone);
    assert!(
        requests(&frames).is_empty(),
        "a request that is over is not put on the phone's screen"
    );
}

#[test]
fn a_request_too_large_to_show_is_refused() {
    let mut bench = Bench::new();
    let task = create(&mut bench, "wait fake:run=300s");
    run_until(&mut bench, task, State::Running, 5);
    let huge = bench.engine.request_approval(
        bench.now,
        ApprovalAsk {
            task_id: task,
            tool: "shell".to_string(),
            tool_class: ToolClass::SideEffect,
            arguments: json!({ "command": "x".repeat(70_000) })
                .as_object()
                .unwrap()
                .clone(),
            warnings: vec![],
        },
    );
    assert!(matches!(huge, Err(CoreError::BadRequest(_))), "{huge:?}");
    assert_eq!(
        bench.state(task),
        State::Running,
        "the task does not start to wait"
    );
    assert!(bench.engine.approvals_pending().is_empty());
}

#[test]
fn the_snapshot_counts_its_approvals_against_the_size_of_a_frame() {
    let mut bench = Bench::new();
    let phone = bridge(&mut bench, 0x11);
    // Two tasks, each waiting with a request close to the largest one allowed.
    for index in 0..2 {
        let task = create(&mut bench, &format!("wait {index} fake:run=300s"));
        run_until(&mut bench, task, State::Running, 5);
        bench
            .engine
            .request_approval(
                bench.now,
                ApprovalAsk {
                    task_id: task,
                    tool: "shell".to_string(),
                    tool_class: ToolClass::SideEffect,
                    arguments: json!({ "command": "y".repeat(60_000) })
                        .as_object()
                        .unwrap()
                        .clone(),
                    warnings: vec![],
                },
            )
            .unwrap();
    }
    let reply = bench.send(&phone, "sync.request", json!({}));
    let frame = one(&reply, Kind::SyncSnapshot);
    assert!(frame.to_text().len() <= 1_048_576);
    let snapshot: SyncSnapshot = frame.body_as().unwrap();
    assert_eq!(snapshot.approvals.len(), 2);
}
