//! Tests for the building (walking, stations, routines) and the character record.

use ghq::building::*;
use ghq::model::Usage;
use ghq::office::{Activity, Outcome, Status};
use ghq::profile::*;

fn agents() -> Vec<(String, String)> {
    ghq::catalog::default_rooms()
        .into_iter()
        .map(|a| (a.id, a.name))
        .collect()
}

#[test]
fn every_agent_has_an_office_a_room_and_all_stations() {
    let layout = Layout::new(&agents());
    for (id, _) in agents() {
        let office = format!("office-{id}");
        assert!(layout.place(&office).is_some());
        assert!(layout.place(&format!("room-{id}")).is_some());
        for (kind, _) in STATIONS {
            assert!(
                layout
                    .objects
                    .iter()
                    .any(|o| o.place == office && o.kind == *kind),
                "{office} lacks {kind}"
            );
        }
    }
    for shared in ["gym", "library", "break-room", "cafeteria", "courtyard"] {
        assert!(
            layout.objects.iter().any(|o| o.place == shared),
            "{shared} is empty"
        );
    }
}

/// Clean list item 18 replaced the 1.0 rule (offices arranged differently): every agent starts
/// with the same office and room, then buys and arranges its own.
#[test]
fn every_agent_starts_with_the_same_rooms() {
    let layout = Layout::new(&agents());
    let spots = |id: &str| -> Vec<(i32, i32)> {
        let place = layout.place(&format!("office-{id}")).unwrap();
        layout
            .objects
            .iter()
            .filter(|o| o.place == place.id)
            .map(|o| (o.x - place.x0, o.y - place.y0))
            .collect()
    };
    assert_eq!(spots("forge"), spots("study"));
    let room = |id: &str| -> Vec<(String, i32, i32)> {
        let place = layout.place(&format!("room-{id}")).unwrap();
        layout
            .objects
            .iter()
            .filter(|o| o.place == place.id)
            .map(|o| (o.kind.clone(), o.x - place.x0, o.y - place.y0))
            .collect()
    };
    assert_eq!(room("forge"), room("study"));
    assert!(layout.objects.iter().any(|o| o.kind == "data_desk"));
}

#[test]
fn every_object_can_be_reached_from_every_door() {
    let layout = Layout::new(&agents());
    let start = layout.place("office-forge").unwrap().door;
    for o in &layout.objects {
        let path = layout.path(start, (o.x, o.y));
        assert!(path.is_some(), "{} cannot be reached", o.id);
        // No step jumps: each is one tile from the last.
        let mut at = start;
        for step in path.unwrap() {
            assert_eq!((step.0 - at.0).abs() + (step.1 - at.1).abs(), 1);
            at = step;
        }
    }
}

#[test]
fn a_task_sends_the_agent_walking_to_its_office_station() {
    let mut b = Building::new(&agents(), 60_000);
    let idle = vec![
        Signal {
            has_work: false,
            activity: Activity::Idle
        };
        8
    ];
    b.step(0, 0.1, &idle);
    let mut sig = idle.clone();
    sig[0] = Signal {
        has_work: true,
        activity: Activity::Typing,
    };
    let start = (b.walkers[0].x, b.walkers[0].y);
    b.step(100, 0.1, &sig);
    assert!(b.walkers[0].walking);
    assert_eq!(b.walkers[0].doing, "heads to the office");
    // A tenth of a second moves at most 0.6 tiles: no jumping.
    let moved = ((b.walkers[0].x - start.0).powi(2) + (b.walkers[0].y - start.1).powi(2)).sqrt();
    assert!(moved <= WALK_SPEED * 0.1 + 0.01);
    for t in 0..400 {
        b.step(200 + t * 100, 0.1, &sig);
    }
    let w = &b.walkers[0];
    assert!(!w.walking);
    assert_eq!(w.place, "office-forge");
    assert_eq!(w.target.as_deref(), Some("office-forge/computer"));
    assert_eq!(w.doing, "types at the computer");
}

#[test]
fn idle_agents_follow_their_routine_and_some_stay_on_duty() {
    let b = Building::new(&agents(), 60_000);
    let idle = vec![
        Signal {
            has_work: false,
            activity: Activity::Idle
        };
        8
    ];
    for hour in 0..24u64 {
        let duty = b.on_duty(hour * 60_000, &idle);
        assert!(duty.iter().filter(|d| **d).count() >= 2, "hour {hour}");
    }
    assert_eq!(Building::routine_at(6).0, PlaceKind::Gym);
    assert_eq!(Building::routine_at(23).0, PlaceKind::Room);
}

fn outcome(status: Status, turns: u32, at: u64) -> Outcome {
    Outcome {
        task: "t".into(),
        room: "forge".into(),
        model: "m".into(),
        status,
        summary: "did it".into(),
        artifacts: vec![],
        turns,
        usage: Usage {
            input_tokens: 100,
            output_tokens: 20,
            cached_tokens: 0,
            estimated: true,
        },
        started_ms: at,
        ended_ms: at,
        kind: "coding".into(),
        handoffs: vec![],
    }
}

#[test]
fn the_record_grows_and_the_mood_follows_it() {
    let mut r = Record::default();
    let calm = |now| MoodInputs {
        working: false,
        waiting_for_owner: false,
        now_ms: now,
        tired: false,
        hungry: false,
    };
    assert_eq!(mood(&r, &calm(0)).0, Mood::Curious);
    let skills = vec!["coding".to_owned()];
    for i in 0..3 {
        r.task_ended(&outcome(Status::Succeeded, 2, i * 1000), &skills, true);
    }
    assert_eq!(mood(&r, &calm(5000)).0, Mood::Proud);
    assert_eq!(r.skill["coding"], 3);
    assert_eq!(r.xp(), 45);
    r.task_ended(&outcome(Status::Succeeded, 2, 6000), &skills, true);
    assert_eq!(r.level(), 2);
    assert!(r.history.iter().any(|e| e.kind == "level_up"));
    for i in 0..2 {
        r.task_ended(&outcome(Status::Failed, 5, 7000 + i), &skills, false);
    }
    assert_eq!(mood(&r, &calm(8000)).0, Mood::Frustrated);
    // Heavy work in the last hour makes it tired; an hour later it has passed.
    r.task_ended(&outcome(Status::Succeeded, 60, 9000), &skills, false);
    assert_eq!(mood(&r, &calm(9000)).0, Mood::Tired);
    assert_ne!(mood(&r, &calm(9000 + 3_600_001)).0, Mood::Tired);
}

#[test]
fn records_last_across_restarts() {
    let dir = std::env::temp_dir().join(format!("ghq-records-{}", std::process::id()));
    let records = Records::new(&dir);
    let mut r = records.load("forge");
    r.task_ended(&outcome(Status::Succeeded, 1, 1), &["coding".into()], true);
    r.model_plugged(2, "openai_compatible:default");
    records.save("forge", &r).unwrap();
    assert_eq!(records.load("forge"), r);
    let _ = std::fs::remove_dir_all(dir);
}

#[test]
fn the_owner_moves_adds_and_takes_out_furniture_but_never_a_station() {
    let mut layout = Layout::new(&agents());
    let station = layout
        .objects
        .iter()
        .find(|o| o.place == "office-forge" && matches!(o.uses, Use::Station { .. }))
        .unwrap()
        .id
        .clone();
    let decor = layout
        .objects
        .iter()
        .find(|o| o.place == "room-forge" && matches!(o.uses, Use::Routine { .. }))
        .unwrap()
        .id
        .clone();
    let (x, y) = {
        let p = layout.place("room-forge").unwrap();
        (p.y0..=p.y1)
            .flat_map(|y| (p.x0..=p.x1).map(move |x| (x, y)))
            .find(|&(x, y)| layout.free_spot("room-forge", x, y, None).is_ok())
            .expect("a free tile")
    };
    let mut o = Overrides {
        removed: vec![station.clone(), decor.clone()],
        ..Overrides::default()
    };
    o.added.push(Added {
        id: "plant-1".into(),
        kind: "plant".into(),
        place: "room-forge".into(),
        x,
        y,
    });
    o.added.push(Added {
        id: "rocket-1".into(),
        kind: "rocket".into(),
        place: "room-forge".into(),
        x,
        y,
    });
    let skipped = layout.apply(&o);
    assert!(
        layout.objects.iter().any(|o| o.id == station),
        "stations stay"
    );
    assert!(
        !layout.objects.iter().any(|o| o.id == decor),
        "decor can go"
    );
    assert!(layout.objects.iter().any(|o| o.id == "plant-1"));
    assert_eq!(
        skipped,
        vec!["rocket-1"],
        "an unknown kind is skipped, not guessed"
    );
}

#[test]
fn rain_keeps_everyone_out_of_the_courtyard_and_events_move_them() {
    let mut b = Building::new(&agents(), 60_000);
    b.min_on_duty = 0;
    let idle = vec![
        Signal {
            has_work: false,
            activity: Activity::Idle
        };
        8
    ];
    // Hour 12 for walker 0 (the test stays inside it): everyone plans the courtyard all day.
    for w in b.walkers.iter_mut() {
        w.plan = Some(vec![(0, PlaceKind::Courtyard)]);
    }
    let at = 12 * 60_000;
    b.step(at, 0.1, &idle);
    let place = |b: &Building, i: usize| b.layout.place(&b.walkers[i].place).map(|p| p.kind);
    for t in 0..600 {
        b.step(at + 10 + t * 10, 0.1, &idle);
    }
    assert_eq!(place(&b, 0), Some(PlaceKind::Courtyard));
    b.rain = true;
    for t in 0..600 {
        b.step(at + 10_000 + t * 10, 0.1, &idle);
    }
    assert_eq!(place(&b, 0), Some(PlaceKind::Library));
    assert_eq!(b.walkers[0].doing, "stays in out of the rain");
    // An event wins over the plan.
    b.walkers[0].event = Some((PlaceKind::BreakRoom, "is at the open mic".into()));
    for t in 0..600 {
        b.step(at + 20_000 + t * 10, 0.1, &idle);
    }
    assert_eq!(place(&b, 0), Some(PlaceKind::BreakRoom));
    assert_eq!(b.walkers[0].doing, "is at the open mic");
}
