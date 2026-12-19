//! Places as data: new places the owner builds with the building fund (`GHQ.md`, section 20).
//!
//! A place is a JSON file in `catalog/places/`: its size, floor colors, price, and its objects,
//! each with the routine action an agent does there. `ghq init` writes three to start from; a new
//! file is a new place to build, with no code change. A built place joins the building on a new
//! south avenue, agents can put it in their day plans, and the console draws it from the file.
//!
//! PICKS: the three shipped places (an amusement park, an arcade and a rooftop garden), their
//! prices (300, 150 and 120 coins: about 8, 4 and 3 days of the fund's income at 3 tasks per
//! agent per day; see `ghq economy`), and the
//! size limits (4 to 18 tiles wide, 4 to 9 deep, so the avenue stays one row).

use std::path::Path;

use serde::{Deserialize, Serialize};

/// One object in a place design, at a tile inside the place (0, 0 is its top-left floor tile).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct DesignObject {
    pub kind: String,
    /// What an agent does there, shown under its name ("rides the carousel").
    pub action: String,
    pub x: i32,
    pub y: i32,
    /// A small symbol the console draws on it.
    #[serde(default)]
    pub icon: String,
}

/// A place that can be built.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct PlaceDesign {
    pub id: String,
    pub name: String,
    pub about: String,
    pub price: f64,
    /// Entry ticket an agent pays the fund on each visit; none uses the market's default.
    #[serde(default)]
    pub ticket: Option<f64>,
    pub width: i32,
    pub height: i32,
    pub floor: String,
    pub accent: String,
    pub objects: Vec<DesignObject>,
}

impl PlaceDesign {
    /// Every problem with the design, so a bad file is reported whole.
    pub fn check(&self) -> Vec<String> {
        let mut out = Vec::new();
        if self.id.is_empty()
            || !self
                .id
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
        {
            out.push("id: lowercase letters, digits and _ only".into());
        }
        if !(4..=18).contains(&self.width) || !(4..=9).contains(&self.height) {
            out.push("size: 4 to 18 wide, 4 to 9 deep".into());
        }
        if self.price < 0.0 {
            out.push("price: not below zero".into());
        }
        for c in [&self.floor, &self.accent] {
            if !(c.len() == 7
                && c.starts_with('#')
                && c[1..].bytes().all(|b| b.is_ascii_hexdigit()))
            {
                out.push(format!("color `{c}`: use #rrggbb"));
            }
        }
        if self.objects.is_empty() {
            out.push("objects: a place needs something to do".into());
        }
        let mut seen = Vec::new();
        for o in &self.objects {
            if o.x < 0 || o.y < 0 || o.x >= self.width || o.y >= self.height {
                out.push(format!(
                    "object {} at {},{} is outside the place",
                    o.kind, o.x, o.y
                ));
            }
            // The middle of the top row is kept free: the door opens there.
            if o.y == 0 && (o.x - (self.width - 1) / 2).abs() <= 1 {
                out.push(format!("object {} blocks the door", o.kind));
            }
            if seen.contains(&(o.x, o.y)) {
                out.push(format!("two objects at {},{}", o.x, o.y));
            }
            seen.push((o.x, o.y));
            if o.action.trim().is_empty() {
                out.push(format!("object {} has no action", o.kind));
            }
        }
        out
    }
}

fn obj(kind: &str, action: &str, x: i32, y: i32, icon: &str) -> DesignObject {
    DesignObject {
        kind: kind.into(),
        action: action.into(),
        x,
        y,
        icon: icon.into(),
    }
}

/// The places shipped as files to start from.
pub fn templates() -> Vec<PlaceDesign> {
    vec![
        PlaceDesign {
            id: "amusement_park".into(),
            name: "Amusement park".into(),
            about: "Rides, games and a snack stand for an agent's day off.".into(),
            price: 300.0,
            ticket: Some(5.0),
            width: 16,
            height: 9,
            floor: "#2d3b2a".into(),
            accent: "#ff6fae".into(),
            objects: vec![
                obj("carousel", "rides the carousel", 3, 3, "🎠"),
                obj("big_wheel", "rides the big wheel", 12, 3, "🎡"),
                obj("coaster", "rides the coaster", 7, 6, "🎢"),
                obj("ring_toss", "plays ring toss", 1, 7, "🎯"),
                obj("snack_stand", "buys candy floss", 14, 7, "🍭"),
                obj("bench", "sits by the rides", 10, 7, ""),
                obj("bench", "sits by the rides", 4, 7, ""),
            ],
        },
        PlaceDesign {
            id: "arcade".into(),
            name: "Arcade".into(),
            about: "Game cabinets and a pinball table.".into(),
            price: 150.0,
            ticket: Some(3.0),
            width: 10,
            height: 7,
            floor: "#1d1930".into(),
            accent: "#7c5cff".into(),
            objects: vec![
                obj("cabinet", "plays an arcade game", 1, 1, "🕹"),
                obj("cabinet", "plays an arcade game", 1, 3, "🕹"),
                obj("cabinet", "plays an arcade game", 1, 5, "🕹"),
                obj("pinball", "plays pinball", 8, 2, "⚡"),
                obj("air_hockey", "plays air hockey", 7, 5, "🏒"),
                obj("beanbag", "watches a game", 4, 5, ""),
            ],
        },
        PlaceDesign {
            id: "rooftop_garden".into(),
            name: "Rooftop garden".into(),
            about: "Planters, a hammock and a telescope.".into(),
            price: 120.0,
            ticket: Some(2.0),
            width: 10,
            height: 7,
            floor: "#26402c".into(),
            accent: "#b4e36a".into(),
            objects: vec![
                obj("planter", "tends the planters", 1, 1, "🌿"),
                obj("planter", "tends the planters", 8, 1, "🌿"),
                obj("hammock", "naps in the hammock", 2, 5, ""),
                obj("telescope", "looks through the telescope", 8, 5, "🔭"),
                obj("bench", "sits in the sun", 5, 4, ""),
            ],
        },
    ]
}

/// Writes the shipped places as files, skipping any that exist. Returns the files written.
pub fn write_defaults(dir: &Path) -> std::io::Result<Vec<String>> {
    std::fs::create_dir_all(dir)?;
    let mut written = Vec::new();
    for t in templates() {
        let path = dir.join(format!("{}.json", t.id));
        if path.exists() {
            continue;
        }
        let text = serde_json::to_string_pretty(&t).map_err(std::io::Error::other)?;
        std::fs::write(&path, text + "\n")?;
        written.push(format!("places/{}.json", t.id));
    }
    Ok(written)
}

/// Reads every place design in a folder, in name order, with the problems of any bad file.
pub fn load_dir(dir: &Path) -> (Vec<PlaceDesign>, Vec<String>) {
    let mut designs: Vec<PlaceDesign> = Vec::new();
    let mut problems = Vec::new();
    let mut paths: Vec<_> = std::fs::read_dir(dir)
        .map(|r| {
            r.flatten()
                .map(|e| e.path())
                .filter(|p| p.extension().is_some_and(|x| x == "json"))
                .collect()
        })
        .unwrap_or_default();
    paths.sort();
    for path in paths {
        let name = path
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        match std::fs::read_to_string(&path)
            .map_err(|e| e.to_string())
            .and_then(|t| serde_json::from_str::<PlaceDesign>(&t).map_err(|e| e.to_string()))
        {
            Ok(d) => {
                let bad = d.check();
                if !bad.is_empty() {
                    problems.extend(bad.into_iter().map(|p| format!("{name}: {p}")));
                } else if designs.iter().any(|x| x.id == d.id) {
                    problems.push(format!("{name}: place id `{}` is used twice", d.id));
                } else {
                    designs.push(d);
                }
            }
            Err(e) => problems.push(format!("{name}: {e}")),
        }
    }
    (designs, problems)
}

/// One place the owner has built: which design, and its own id in the building.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Built {
    pub id: String,
    pub design: String,
}

/// The places built so far, kept in `data/places.json`, in the order they were built.
pub fn load_built(path: &Path) -> Vec<Built> {
    std::fs::read_to_string(path)
        .ok()
        .and_then(|t| serde_json::from_str(&t).ok())
        .unwrap_or_default()
}

pub fn save_built(path: &Path, built: &[Built]) -> std::io::Result<()> {
    let tmp = path.with_extension("json.tmp");
    std::fs::write(
        &tmp,
        serde_json::to_vec_pretty(built).map_err(std::io::Error::other)?,
    )?;
    std::fs::rename(tmp, path)
}
