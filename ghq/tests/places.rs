//! Tests for places as data: designs, building them on the avenue, paying for them, and agents
//! being able to walk there.

use std::path::PathBuf;
use std::sync::Arc;

use ghq::building::{Layout, PlaceKind, Use};
use ghq::catalog;
use ghq::hq::{Hq, HqConfig, ModelFactory};
use ghq::model::{ModelPort, Scripted};
use ghq::office::system_clock;
use ghq::places::*;
use ghq::server::{App, AppOptions};
use ghq::spec::ModelBinding;

fn temp_dir(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("ghq-places-{}-{name}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn agents() -> Vec<(String, String)> {
    catalog::default_rooms()
        .into_iter()
        .map(|a| (a.id, a.name))
        .collect()
}

fn design(id: &str) -> PlaceDesign {
    templates().into_iter().find(|d| d.id == id).unwrap()
}

#[test]
fn shipped_designs_pass_and_bad_ones_list_every_problem() {
    for d in templates() {
        assert!(d.check().is_empty(), "{}: {:?}", d.id, d.check());
    }
    let mut d = design("arcade");
    d.id = "Bad Id".into();
    d.width = 40;
    d.floor = "green".into();
    d.objects[0].x = 99;
    d.objects[1].action = String::new();
    assert_eq!(d.check().len(), 5, "{:?}", d.check());
}

#[test]
fn a_built_place_joins_the_building_and_agents_can_walk_in() {
    let mut layout = Layout::new(&agents());
    let height = layout.height;
    let id = layout.add_venue(&design("amusement_park")).unwrap();
    assert_eq!(id, "amusement_park");
    assert!(layout.height > height, "the map grows south");
    let park = layout.place(&id).unwrap();
    assert_eq!(park.kind, PlaceKind::Venue);
    let ride = layout
        .objects
        .iter()
        .find(|o| o.place == id && o.kind == "carousel")
        .unwrap();
    assert!(matches!(&ride.uses, Use::Routine { action } if action == "rides the carousel"));
    let bed = layout
        .objects
        .iter()
        .find(|o| o.place == "room-forge" && o.kind == "bed")
        .unwrap();
    let desk = layout
        .objects
        .iter()
        .find(|o| o.place == "office-studio" && o.kind == "desk")
        .unwrap();
    assert!(
        layout.path((bed.x, bed.y), (ride.x, ride.y)).is_some(),
        "room to park"
    );
    assert!(
        layout.path((desk.x, desk.y), (ride.x, ride.y)).is_some(),
        "office to park"
    );
    // A second one of the same goes next to it, with its own id.
    layout.add_venue(&design("arcade")).unwrap();
    assert_eq!(layout.add_venue(&design("arcade")).unwrap(), "arcade-2");
    assert_eq!(layout.venues.len(), 3);
    // The avenue fills up and says so.
    assert_eq!(
        layout.add_venue(&design("amusement_park")).unwrap(),
        "amusement_park-2"
    );
    let err = layout.add_venue(&design("amusement_park")).unwrap_err();
    assert!(err.contains("no room left"), "{err}");
    assert_eq!(layout.venues.len(), 4);
}

#[test]
fn designs_are_files_and_a_new_file_is_a_new_place() {
    let dir = temp_dir("designs");
    assert_eq!(write_defaults(&dir).unwrap().len(), 3);
    assert!(
        write_defaults(&dir).unwrap().is_empty(),
        "never overwritten"
    );
    let mut pond = design("rooftop_garden");
    pond.id = "pond".into();
    pond.name = "Pond".into();
    std::fs::write(dir.join("pond.json"), serde_json::to_string(&pond).unwrap()).unwrap();
    std::fs::write(dir.join("zz.json"), "{ nope").unwrap();
    let (designs, problems) = load_dir(&dir);
    assert_eq!(designs.len(), 4);
    assert_eq!(problems.len(), 1);
}

struct Stand;
impl ModelFactory for Stand {
    fn build(&self, _: &str, b: &ModelBinding) -> Box<dyn ModelPort> {
        Box::new(Scripted::new(b.context_tokens, b.tool_calls))
    }
}

#[test]
fn building_a_place_is_paid_from_the_fund_and_kept() {
    let data = temp_dir("app-data");
    let places = temp_dir("app-places");
    write_defaults(&places).unwrap();
    let start = || {
        let agents = catalog::default_rooms()
            .into_iter()
            .map(|a| (a, None))
            .collect();
        let hq = Hq::start(
            agents,
            Arc::new(Stand),
            HqConfig::new(data.clone()),
            system_clock(),
        )
        .unwrap();
        App::new(
            hq,
            AppOptions {
                data_dir: data.clone(),
                places_dir: places.clone(),
                rules: ghq::life::LifeRules::default(),
                ms_per_hour: 60_000,
                token: None,
                check_health: false,
            },
            system_clock(),
        )
    };
    let app = start();
    let park = app
        .designs
        .iter()
        .find(|d| d.id == "amusement_park")
        .unwrap()
        .clone();
    let (code, why) = app.build_place(&park).unwrap_err();
    assert_eq!(code, 402, "{why}");
    app.life.lock().unwrap().fund = 310.0;
    app.build_place(&park).unwrap();
    assert!((app.life.lock().unwrap().fund - 10.0).abs() < 1e-9);
    assert!(app.free_time_menu().contains(&"amusement_park".to_owned()));
    drop(app);
    // After a restart the park is still there.
    let app = start();
    assert!(
        app.building
            .lock()
            .unwrap()
            .layout
            .place("amusement_park")
            .is_some()
    );
}
