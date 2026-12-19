//! The building: where each agent is, and how it gets there (`GHQ.md`, section 11).
//!
//! The building is a grid of tiles. Each agent has an **office** in the north wing, where it
//! works, and a **room** of its own in the south wing, where it rests. Between them are the shared
//! places: the gym, the library, the break room, the cafeteria and the courtyard.
//!
//! Everything here runs in the program, with no model call and no tokens:
//! - When an agent has a task, it walks to its office and then to the station that matches what
//!   its model is doing right now: the desk while thinking, the bookshelf while reading files, the
//!   computer while writing them, the terminal while a command runs, the door bell while waiting
//!   for the owner.
//! - When it has none, it follows its daily routine on the building's clock, and agents that meet
//!   in a shared place chat in short scripted lines.
//! - Agents walk tile by tile along a shortest path, never jumping (`step`).
//!
//! The layout, places, objects and routines are data built here; change them in one place.

use std::collections::{BTreeMap, VecDeque};

use serde::{Deserialize, Serialize};

use crate::office::Activity;

pub const WIDTH: i32 = 74;
pub const HEIGHT: i32 = 44;
/// Tiles an agent walks per second.
pub const WALK_SPEED: f32 = 6.0;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PlaceKind {
    Office,
    Room,
    Gym,
    Library,
    BreakRoom,
    Cafeteria,
    Courtyard,
    Corridor,
    /// A place the owner built from a design in `catalog/places/` (`places`).
    Venue,
}

/// One area of the building.
#[derive(Clone, Debug, Serialize)]
pub struct Place {
    pub id: String,
    pub kind: PlaceKind,
    pub name: String,
    /// The agent it belongs to, for offices and rooms.
    pub owner: Option<String>,
    /// Inclusive tile bounds.
    pub x0: i32,
    pub y0: i32,
    pub x1: i32,
    pub y1: i32,
    pub door: (i32, i32),
}

impl Place {
    fn contains(&self, x: i32, y: i32) -> bool {
        x >= self.x0 && x <= self.x1 && y >= self.y0 && y <= self.y1
    }
}

/// What an object is for.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum Use {
    /// A real capability: the station where a tool's work shows. Opening it on the console shows
    /// the real thing (the files, the commands, the feed).
    Station { tools: Vec<String> },
    /// A scripted routine action. It costs nothing and does nothing outside the drawing.
    Routine { action: String },
}

/// Something in a place an agent can go to and use.
#[derive(Clone, Debug, Serialize)]
pub struct Object {
    pub id: String,
    pub kind: String,
    pub place: String,
    pub x: i32,
    pub y: i32,
    pub uses: Use,
}

/// The stations every office has: kind, tools whose work shows there.
pub const STATIONS: &[(&str, &[&str])] = &[
    ("desk", &["model"]),
    ("computer", &["fs.write", "fs.edit", "artifact.save"]),
    ("bookshelf", &["fs.read", "fs.list", "fs.search"]),
    ("terminal", &["shell.run"]),
    ("whiteboard", &["todo.set"]),
    ("inbox_tray", &["task", "inputs"]),
    ("outbox", &["done", "handoff"]),
    ("door_bell", &["approval"]),
    // The data desk (clean list item 16): spreadsheets and charts. Stations map to the five
    // kinds of work: terminal coding, computer writing, bookshelf research, whiteboard design,
    // data desk data.
    ("data_desk", &["data"]),
];

/// Routine objects: place kind, object kind, what the agent does there, how many.
const ROUTINE_OBJECTS: &[(PlaceKind, &str, &str, u8)] = &[
    (PlaceKind::Room, "bed", "rests", 1),
    (PlaceKind::Room, "armchair", "reads for fun", 1),
    (PlaceKind::Room, "window", "looks outside", 1),
    (PlaceKind::Room, "plant", "waters the plant", 1),
    (PlaceKind::Room, "trophy_shelf", "looks at past wins", 1),
    (PlaceKind::Room, "tv", "watches TV", 1),
    (PlaceKind::Gym, "treadmill", "runs", 3),
    (PlaceKind::Gym, "weights", "lifts", 2),
    (PlaceKind::Gym, "mat", "stretches", 2),
    (PlaceKind::Library, "reading_chair", "reads", 4),
    (PlaceKind::Library, "shelf", "browses", 2),
    (PlaceKind::BreakRoom, "coffee_machine", "makes coffee", 1),
    (PlaceKind::BreakRoom, "couch", "relaxes", 3),
    (PlaceKind::BreakRoom, "game_table", "plays a game", 2),
    (
        PlaceKind::BreakRoom,
        "arcade",
        "plays the arcade machine",
        1,
    ),
    (PlaceKind::BreakRoom, "tv", "watches the big TV", 1),
    (PlaceKind::Cafeteria, "table", "eats", 6),
    (PlaceKind::Cafeteria, "counter", "gets food", 1),
    (PlaceKind::Courtyard, "bench", "sits outside", 3),
    (PlaceKind::Courtyard, "fountain", "watches the fountain", 1),
];

/// Objects an agent gets onto to use (seats, beds, the treadmill, the mat); everything else it
/// uses standing beside it, facing it.
pub const ON_KINDS: &[&str] = &[
    "bed",
    "armchair",
    "couch",
    "beanbag",
    "bench",
    "hammock",
    "reading_chair",
    "treadmill",
    "mat",
];

/// One step of the daily routine: from this building hour, go here and do this.
#[derive(Clone, Debug, Serialize)]
pub struct RoutineStep {
    pub hour: u8,
    pub place: PlaceKind,
    pub object: &'static str,
}

/// The routine every agent follows, shifted by its own offset so they are not all in one place.
/// `Office` hours are on duty: the agent waits at its own desk, ready. Rest is in its own bed.
/// Whatever the routine says, `Building::min_on_duty` agents are kept on duty (`step`).
pub const ROUTINE: &[(u8, PlaceKind, &str)] = &[
    (0, PlaceKind::Room, "bed"),
    (6, PlaceKind::Gym, "treadmill"),
    (7, PlaceKind::Gym, "weights"),
    (8, PlaceKind::Cafeteria, "table"),
    (9, PlaceKind::Office, "desk"),
    (11, PlaceKind::BreakRoom, "coffee_machine"),
    (12, PlaceKind::Cafeteria, "table"),
    (13, PlaceKind::Library, "reading_chair"),
    (14, PlaceKind::Office, "desk"),
    (15, PlaceKind::Courtyard, "bench"),
    (16, PlaceKind::BreakRoom, "game_table"),
    (17, PlaceKind::Gym, "mat"),
    (18, PlaceKind::Cafeteria, "table"),
    (19, PlaceKind::Library, "shelf"),
    (20, PlaceKind::Room, "armchair"),
    (21, PlaceKind::Room, "trophy_shelf"),
    (22, PlaceKind::Room, "bed"),
];

/// Short lines agents say to each other, by place. Scripted: no model is asked.
const CHAT: &[(PlaceKind, &[&str])] = &[
    (
        PlaceKind::Gym,
        &[
            "One more set?",
            "My context feels lighter already.",
            "Race you to the end.",
        ],
    ),
    (
        PlaceKind::Library,
        &[
            "Found a good one.",
            "Quiet in here today.",
            "Read anything useful?",
        ],
    ),
    (
        PlaceKind::BreakRoom,
        &["Coffee's fresh.", "Long queue this morning?", "Your move."],
    ),
    (
        PlaceKind::Cafeteria,
        &["Pass the salt?", "Busy day?", "Same as yesterday."],
    ),
    (
        PlaceKind::Courtyard,
        &["Nice out.", "Hear the fountain?", "Back to it soon."],
    ),
];

/// The map.
#[derive(Clone, Debug, Serialize)]
pub struct Layout {
    pub width: i32,
    pub height: i32,
    /// One string per row: `#` wall, `.` floor, `+` door.
    pub rows: Vec<String>,
    pub places: Vec<Place>,
    pub objects: Vec<Object>,
    /// How built places look: colors and object symbols, from their design files.
    #[serde(default)]
    pub venues: Vec<VenueLook>,
}

/// How a built place is drawn.
#[derive(Clone, Debug, Serialize)]
pub struct VenueLook {
    pub place: String,
    pub floor: String,
    pub accent: String,
    /// Object kind to symbol.
    pub icons: BTreeMap<String, String>,
}

/// Rows of the south avenue, where built places go (see `Layout::add_venue`).
const AVENUE_Y: i32 = 43;
const VENUE_Y: i32 = AVENUE_Y + 3;
const PASSAGE_X: i32 = WIDTH - 2;

/// A small, stable hash, so each agent's arrangement is its own but the same on every start.
fn seed(text: &str) -> u64 {
    text.bytes().fold(0xcbf2_9ce4_8422_2325u64, |h, b| {
        (h ^ u64::from(b)).wrapping_mul(0x0100_0000_01b3)
    })
}

/// The positions inside a 7x12 office or a 7x11 room that furniture may take, along the walls and
/// in the middle, so the door's row and the paths stay clear.
fn slots(x0: i32, y0: i32, x1: i32, y1: i32, door_y: i32) -> Vec<(i32, i32)> {
    let mut out = Vec::new();
    for y in y0..=y1 {
        for x in x0..=x1 {
            let edge = x == x0 || x == x1 || y == y0 || y == y1;
            let near_door = (y - door_y).abs() <= 1 && (x - (x0 + x1) / 2).abs() <= 1;
            let centre_lane = x == (x0 + x1) / 2;
            if edge && !near_door && !centre_lane {
                out.push((x, y));
            }
        }
    }
    out
}

impl Layout {
    /// The building for these agents, in order. Up to nine fit.
    pub fn new(agents: &[(String, String)]) -> Layout {
        let mut grid = vec![vec![b'#'; WIDTH as usize]; HEIGHT as usize];
        let mut places = Vec::new();
        let mut objects = Vec::new();
        let carve = |grid: &mut Vec<Vec<u8>>, x0: i32, y0: i32, x1: i32, y1: i32| {
            for row in grid.iter_mut().take(y1 as usize + 1).skip(y0 as usize) {
                for cell in row.iter_mut().take(x1 as usize + 1).skip(x0 as usize) {
                    *cell = b'.';
                }
            }
        };
        // Corridors.
        carve(&mut grid, 1, 14, WIDTH - 2, 15);
        places.push(Place {
            id: "corridor-north".into(),
            kind: PlaceKind::Corridor,
            name: "North corridor".into(),
            owner: None,
            x0: 1,
            y0: 14,
            x1: WIDTH - 2,
            y1: 15,
            door: (1, 14),
        });
        carve(&mut grid, 1, 28, WIDTH - 2, 29);
        places.push(Place {
            id: "corridor-south".into(),
            kind: PlaceKind::Corridor,
            name: "South corridor".into(),
            owner: None,
            x0: 1,
            y0: 28,
            x1: WIDTH - 2,
            y1: 29,
            door: (1, 28),
        });
        // Offices (north) and rooms (south), one pair per agent.
        for (i, (id, name)) in agents.iter().take(9).enumerate() {
            let x0 = 1 + i as i32 * 8;
            let x1 = x0 + 6;
            let mid = (x0 + x1) / 2;
            carve(&mut grid, x0, 1, x1, 12);
            grid[13][mid as usize] = b'+';
            let office = format!("office-{id}");
            places.push(Place {
                id: office.clone(),
                kind: PlaceKind::Office,
                name: format!("{name}'s office"),
                owner: Some(id.clone()),
                x0,
                y0: 1,
                x1,
                y1: 12,
                door: (mid, 13),
            });
            let mut free = slots(x0, 1, x1, 12, 12);
            // Every office and room starts the same (clean list item 18): one seed for all.
            shuffle(&mut free, seed("office"));
            for (kind, tools) in STATIONS {
                if let Some((x, y)) = free.pop() {
                    objects.push(Object {
                        id: format!("{office}/{kind}"),
                        kind: (*kind).into(),
                        place: office.clone(),
                        x,
                        y,
                        uses: Use::Station {
                            tools: tools.iter().map(|t| (*t).to_owned()).collect(),
                        },
                    });
                }
            }
            carve(&mut grid, x0, 31, x1, 41);
            grid[30][mid as usize] = b'+';
            let room = format!("room-{id}");
            places.push(Place {
                id: room.clone(),
                kind: PlaceKind::Room,
                name: format!("{name}'s room"),
                owner: Some(id.clone()),
                x0,
                y0: 31,
                x1,
                y1: 41,
                door: (mid, 30),
            });
            let mut free = slots(x0, 31, x1, 41, 31);
            shuffle(&mut free, seed("room"));
            add_routine_objects(&mut objects, &room, PlaceKind::Room, &mut free);
        }
        // Shared places in the middle band, with a door to each corridor.
        let shared = [
            ("gym", PlaceKind::Gym, "Gym", 1, 16),
            ("library", PlaceKind::Library, "Library", 18, 32),
            ("break-room", PlaceKind::BreakRoom, "Break room", 34, 48),
            ("cafeteria", PlaceKind::Cafeteria, "Cafeteria", 50, 63),
            (
                "courtyard",
                PlaceKind::Courtyard,
                "Courtyard",
                65,
                WIDTH - 2,
            ),
        ];
        for (id, kind, name, x0, x1) in shared {
            carve(&mut grid, x0, 17, x1, 26);
            let mid = (x0 + x1) / 2;
            grid[16][mid as usize] = b'+';
            grid[27][mid as usize] = b'+';
            places.push(Place {
                id: id.into(),
                kind,
                name: name.into(),
                owner: None,
                x0,
                y0: 17,
                x1,
                y1: 26,
                door: (mid, 16),
            });
            let mut free: Vec<(i32, i32)> = Vec::new();
            for y in (18..=25).step_by(2) {
                for x in (x0 + 1..x1).step_by(2) {
                    if x != mid {
                        free.push((x, y));
                    }
                }
            }
            shuffle(&mut free, seed(id));
            add_routine_objects(&mut objects, id, kind, &mut free);
        }
        let rows = grid
            .into_iter()
            .map(|r| String::from_utf8(r).unwrap_or_default())
            .collect();
        Layout {
            width: WIDTH,
            height: HEIGHT,
            rows,
            places,
            objects,
            venues: Vec::new(),
        }
    }

    fn set(&mut self, x: i32, y: i32, c: u8) {
        while self.rows.len() <= y as usize + 1 {
            self.rows.push("#".repeat(self.width as usize));
        }
        self.height = self.rows.len() as i32;
        let mut row = std::mem::take(&mut self.rows[y as usize]).into_bytes();
        row[x as usize] = c;
        self.rows[y as usize] = String::from_utf8(row).unwrap_or_default();
    }

    /// Builds a place from its design on the south avenue, next to the last one. The first one
    /// also opens the avenue: a passage down the east side from the south corridor. Returns the
    /// new place's id, or why it does not fit.
    pub fn add_venue(&mut self, design: &crate::places::PlaceDesign) -> Result<String, String> {
        let bad = design.check();
        if !bad.is_empty() {
            return Err(bad.join("; "));
        }
        let next_x = self
            .places
            .iter()
            .filter(|p| p.kind == PlaceKind::Venue)
            .map(|p| p.x1 + 2)
            .max()
            .unwrap_or(1);
        let (x0, x1) = (next_x, next_x + design.width - 1);
        if x1 >= PASSAGE_X {
            return Err(format!(
                "no room left on the avenue for a place {} tiles wide",
                design.width
            ));
        }
        if self.place("avenue").is_none() {
            for y in 30..=AVENUE_Y + 1 {
                self.set(PASSAGE_X, y, b'.');
            }
            for x in 1..=PASSAGE_X {
                self.set(x, AVENUE_Y, b'.');
                self.set(x, AVENUE_Y + 1, b'.');
            }
            self.places.push(Place {
                id: "passage-east".into(),
                kind: PlaceKind::Corridor,
                name: "East passage".into(),
                owner: None,
                x0: PASSAGE_X,
                y0: 30,
                x1: PASSAGE_X,
                y1: AVENUE_Y - 1,
                door: (PASSAGE_X, 30),
            });
            self.places.push(Place {
                id: "avenue".into(),
                kind: PlaceKind::Corridor,
                name: "Avenue".into(),
                owner: None,
                x0: 1,
                y0: AVENUE_Y,
                x1: PASSAGE_X,
                y1: AVENUE_Y + 1,
                door: (PASSAGE_X, AVENUE_Y),
            });
        }
        let n = self
            .places
            .iter()
            .filter(|p| p.id == design.id || p.id.starts_with(&format!("{}-", design.id)))
            .count();
        let id = if n == 0 {
            design.id.clone()
        } else {
            format!("{}-{}", design.id, n + 1)
        };
        let (y0, y1) = (VENUE_Y, VENUE_Y + design.height - 1);
        for y in y0..=y1 {
            for x in x0..=x1 {
                self.set(x, y, b'.');
            }
        }
        let mid = x0 + (design.width - 1) / 2;
        self.set(mid, VENUE_Y - 1, b'+');
        self.places.push(Place {
            id: id.clone(),
            kind: PlaceKind::Venue,
            name: if n == 0 {
                design.name.clone()
            } else {
                format!("{} {}", design.name, n + 1)
            },
            owner: None,
            x0,
            y0,
            x1,
            y1,
            door: (mid, VENUE_Y - 1),
        });
        let mut icons = BTreeMap::new();
        for (i, o) in design.objects.iter().enumerate() {
            self.objects.push(Object {
                id: format!("{id}/{}-{i}", o.kind),
                kind: o.kind.clone(),
                place: id.clone(),
                x: x0 + o.x,
                y: y0 + o.y,
                uses: Use::Routine {
                    action: o.action.clone(),
                },
            });
            if !o.icon.is_empty() {
                icons.insert(o.kind.clone(), o.icon.clone());
            }
        }
        self.venues.push(VenueLook {
            place: id.clone(),
            floor: design.floor.clone(),
            accent: design.accent.clone(),
            icons,
        });
        Ok(id)
    }

    pub fn walkable(&self, x: i32, y: i32) -> bool {
        if x < 0 || y < 0 || x >= self.width || y >= self.height {
            return false;
        }
        matches!(self.rows[y as usize].as_bytes()[x as usize], b'.' | b'+')
    }

    pub fn place_at(&self, x: i32, y: i32) -> Option<&Place> {
        // Offices and rooms first, so a corridor never hides them.
        self.places
            .iter()
            .filter(|p| p.kind != PlaceKind::Corridor)
            .chain(self.places.iter().filter(|p| p.kind == PlaceKind::Corridor))
            .find(|p| p.contains(x, y))
    }

    pub fn place(&self, id: &str) -> Option<&Place> {
        self.places.iter().find(|p| p.id == id)
    }

    /// The shortest walk from one tile to another, without the start. `None` if there is none.
    /// Walls and furniture are solid (only the goal tile may hold furniture: seats and beds are
    /// used from on top); rooms are reached only through their doors.
    pub fn path(&self, from: (i32, i32), to: (i32, i32)) -> Option<Vec<(i32, i32)>> {
        self.path_avoiding(from, to, &[])
            .or_else(|| self.path_through(from, to, &[], false))
    }

    /// As `path`, also stepping round these tiles (people standing in the way).
    pub fn path_avoiding(
        &self,
        from: (i32, i32),
        to: (i32, i32),
        avoid: &[(i32, i32)],
    ) -> Option<Vec<(i32, i32)>> {
        self.path_through(from, to, avoid, true)
    }

    fn path_through(
        &self,
        from: (i32, i32),
        to: (i32, i32),
        avoid: &[(i32, i32)],
        solid_furniture: bool,
    ) -> Option<Vec<(i32, i32)>> {
        if from == to {
            return Some(Vec::new());
        }
        if !(0..self.width).contains(&from.0) || !(0..self.height).contains(&from.1) {
            return None;
        }
        let w = self.width as usize;
        let idx = |(x, y): (i32, i32)| y as usize * w + x as usize;
        let mut blocked = vec![false; w * self.height as usize];
        if solid_furniture {
            for o in &self.objects {
                if (0..self.width).contains(&o.x) && (0..self.height).contains(&o.y) {
                    blocked[idx((o.x, o.y))] = true;
                }
            }
        }
        for a in avoid {
            if (0..self.width).contains(&a.0) && (0..self.height).contains(&a.1) {
                blocked[idx(*a)] = true;
            }
        }
        let mut prev = vec![usize::MAX; w * self.height as usize];
        let mut queue = VecDeque::from([from]);
        prev[idx(from)] = idx(from);
        while let Some((x, y)) = queue.pop_front() {
            if (x, y) == to {
                let mut out = vec![to];
                let mut at = idx(to);
                while prev[at] != idx(from) {
                    at = prev[at];
                    out.push(((at % w) as i32, (at / w) as i32));
                }
                out.reverse();
                return Some(out);
            }
            for (dx, dy) in [(1, 0), (-1, 0), (0, 1), (0, -1)] {
                let n = (x + dx, y + dy);
                let ok = n == to || (self.walkable(n.0, n.1) && !blocked[idx(n)]);
                if ok
                    && (0..self.width).contains(&n.0)
                    && (0..self.height).contains(&n.1)
                    && prev[idx(n)] == usize::MAX
                {
                    prev[idx(n)] = idx((x, y));
                    queue.push_back(n);
                }
            }
        }
        None
    }
}

fn add_routine_objects(
    objects: &mut Vec<Object>,
    place: &str,
    kind: PlaceKind,
    free: &mut Vec<(i32, i32)>,
) {
    for (k, obj, action, count) in ROUTINE_OBJECTS {
        if *k != kind {
            continue;
        }
        for n in 0..*count {
            if let Some((x, y)) = free.pop() {
                objects.push(Object {
                    id: format!("{place}/{obj}-{n}"),
                    kind: (*obj).into(),
                    place: place.into(),
                    x,
                    y,
                    uses: Use::Routine {
                        action: (*action).into(),
                    },
                });
            }
        }
    }
}

fn shuffle<T>(v: &mut [T], mut s: u64) {
    for i in (1..v.len()).rev() {
        s ^= s << 13;
        s ^= s >> 7;
        s ^= s << 17;
        v.swap(i, (s % (i as u64 + 1)) as usize);
    }
}

/// What the building needs to know about one agent each tick.
#[derive(Clone, Copy, Debug)]
pub struct Signal {
    /// True while a task is queued or running.
    pub has_work: bool,
    pub activity: Activity,
}

/// Where one agent is and what it is doing in the building.
#[derive(Clone, Debug, Serialize)]
pub struct Walker {
    pub agent: String,
    pub x: f32,
    pub y: f32,
    /// Where it is going: an object id.
    pub target: Option<String>,
    #[serde(skip)]
    path: VecDeque<(i32, i32)>,
    /// The place it is in now.
    pub place: String,
    /// What it is doing, in words: "walks to the office", "runs on the treadmill".
    pub doing: String,
    /// A short line said aloud, if any.
    pub bubble: Option<String>,
    /// A line from a real talk (`talk`), shown in place of the scripted lines while it lasts.
    pub talk_line: Option<String>,
    pub walking: bool,
    pub working: bool,
    /// Place kind → seconds spent there while idle. Feeds the character page.
    #[serde(skip)]
    pub idle_seconds: BTreeMap<PlaceKind, f32>,
    /// Lines from the agent's persona, said in shared places.
    #[serde(skip)]
    pub lines: Vec<String>,
    /// Free-time places the agent prefers, used in its flexible hours.
    #[serde(skip)]
    pub likes: Vec<PlaceKind>,
    /// The agent's own plan for its free time, if it made one: hour → place.
    pub plan: Option<Vec<(u8, PlaceKind)>>,
    /// An object the owner sent it to, and until when.
    pub visit: Option<(String, u64)>,
    /// Walking speed factor, from the body stat.
    #[serde(skip)]
    pub speed: f32,
    /// The agent's daily ritual: its hour, the place kind, and what it does there.
    #[serde(skip)]
    pub ritual: Option<(u8, PlaceKind, String)>,
    /// Where an event on now sends it (a holiday, a party), and what it does there. Set by the
    /// app each step from `world`.
    pub event: Option<(PlaceKind, String)>,
    /// What the agent chose at its last choice point, for the next hours (`sim`): the place, the
    /// object kind and what it does there. Set by the app.
    pub choice: Option<(PlaceKind, String, String)>,
    /// A house rule or the like that sends it somewhere now. Set by the app.
    pub house: Option<(PlaceKind, String)>,
    /// Sick: stays in bed. Evicted: sleeps on the common room couch. Set by the app.
    pub sick: bool,
    pub evicted: bool,
    /// What it does on an owner's or a repair visit, in place of the object's action.
    pub visit_doing: Option<String>,
    /// Which way it faces: n, e, s or w (from its last step or what it uses).
    pub facing: char,
    /// Waiting for a seat, machine or station someone else is using.
    pub queued: bool,
    /// The tile it is going to stand on.
    #[serde(skip)]
    pub spot: Option<(i32, i32)>,
    /// Seconds it has been blocked by someone in the way.
    #[serde(skip)]
    blocked_for: f32,
}

/// The building with everyone in it.
pub struct Building {
    pub layout: Layout,
    pub walkers: Vec<Walker>,
    /// Real milliseconds per building hour.
    pub ms_per_hour: u64,
    /// Agents kept at their desks while idle, whatever their routine says (owner: "some have to
    /// work, no matter what"). Agents with a task count towards it.
    pub min_on_duty: usize,
    /// A rainy day: nobody goes to the courtyard (the world sets it).
    pub rain: bool,
    /// Objects that are broken: nobody uses them until fixed (`daily`).
    pub broken: std::collections::BTreeSet<String>,
    /// Places with no small talk (a house rule).
    pub quiet: std::collections::BTreeSet<PlaceKind>,
    chat_at: u64,
}

impl Building {
    pub fn new(agents: &[(String, String)], ms_per_hour: u64) -> Building {
        let layout = Layout::new(agents);
        let walkers = agents
            .iter()
            .take(9)
            .map(|(id, _)| {
                let bed = layout
                    .objects
                    .iter()
                    .find(|o| o.place == format!("room-{id}") && o.kind == "bed");
                let (x, y) = bed.map(|o| (o.x, o.y)).unwrap_or((1, 14));
                Walker {
                    agent: id.clone(),
                    x: x as f32,
                    y: y as f32,
                    target: bed.map(|o| o.id.clone()),
                    path: VecDeque::new(),
                    place: format!("room-{id}"),
                    doing: "rests".into(),
                    bubble: None,
                    talk_line: None,
                    walking: false,
                    working: false,
                    idle_seconds: BTreeMap::new(),
                    lines: Vec::new(),
                    likes: Vec::new(),
                    plan: None,
                    visit: None,
                    speed: 1.0,
                    ritual: None,
                    event: None,
                    choice: None,
                    house: None,
                    sick: false,
                    evicted: false,
                    visit_doing: None,
                    facing: 's',
                    queued: false,
                    spot: None,
                    blocked_for: 0.0,
                }
            })
            .collect();
        Building {
            rain: false,
            broken: Default::default(),
            quiet: Default::default(),
            layout,
            walkers,
            ms_per_hour: ms_per_hour.max(1000),
            min_on_duty: 2,
            chat_at: 0,
        }
    }

    /// The building's hour for an agent: the shared clock shifted by the agent's place in line,
    /// so the agents spread out over the day.
    pub fn hour(&self, now_ms: u64, index: usize) -> u8 {
        let base = now_ms / self.ms_per_hour;
        ((base + index as u64 * 3) % 24) as u8
    }

    /// Hours in which an agent may go where it likes instead of the routine.
    pub const FLEX_HOURS: &'static [u8] = &[11, 13, 15, 16, 19];

    /// What an idle agent does in an hour: its own plan if it made one, else a liked place in the
    /// flexible hours, else the routine.
    pub fn free_time(&self, i: usize, hour: u8) -> (PlaceKind, &'static str) {
        let w = &self.walkers[i];
        let base = Self::routine_at(hour);
        if base.0 == PlaceKind::Office || base.0 == PlaceKind::Room && base.1 == "bed" {
            return base;
        }
        let chosen = w
            .plan
            .as_ref()
            .and_then(|plan| plan.iter().rev().find(|(h, _)| *h <= hour).map(|(_, k)| *k))
            .or_else(|| {
                let flex = Self::FLEX_HOURS.iter().position(|h| *h == hour)?;
                (!w.likes.is_empty()).then(|| w.likes[flex % w.likes.len()])
            });
        match chosen {
            Some(kind) => (kind, default_object(kind)),
            None => base,
        }
    }

    /// The routine step for an hour.
    pub fn routine_at(hour: u8) -> (PlaceKind, &'static str) {
        let mut pick = (ROUTINE[0].1, ROUTINE[0].2);
        for (h, place, obj) in ROUTINE {
            if *h <= hour {
                pick = (*place, *obj);
            }
        }
        pick
    }

    fn station_for(activity: Activity) -> &'static str {
        match activity {
            Activity::Idle | Activity::Starting => "inbox_tray",
            Activity::Thinking => "desk",
            Activity::Reading => "bookshelf",
            Activity::Typing => "computer",
            Activity::Running => "terminal",
            Activity::Waiting => "door_bell",
            Activity::Succeeded | Activity::Failed => "outbox",
        }
    }

    /// Picks the object an agent should be at: one nobody else is using or heading to, and not
    /// broken. When every one is taken, the first is returned with `true`: the agent queues for
    /// it, standing nearby (one agent per seat, bed, station or machine).
    fn pick_object(
        &self,
        me: usize,
        place_kind: PlaceKind,
        place_id: Option<&str>,
        kind: &str,
    ) -> Option<(&Object, bool)> {
        let taken: Vec<&str> = self
            .walkers
            .iter()
            .enumerate()
            .filter(|(i, w)| *i != me && !w.queued)
            .filter_map(|(_, w)| w.target.as_deref())
            .collect();
        let candidates: Vec<&Object> = self
            .layout
            .objects
            .iter()
            .filter(|o| {
                if kind == "*" {
                    matches!(o.uses, Use::Routine { .. })
                } else {
                    o.kind == kind
                }
            })
            .filter(|o| !self.broken.contains(&o.id))
            .filter(|o| match place_id {
                Some(p) => o.place == p,
                None => self
                    .layout
                    .place(&o.place)
                    .is_some_and(|p| p.kind == place_kind),
            })
            .collect();
        // Keep the object it already has, if it is still free.
        let mine = self.walkers[me].target.as_deref();
        if let Some(o) = candidates
            .iter()
            .find(|o| Some(o.id.as_str()) == mine && !taken.contains(&o.id.as_str()))
        {
            return Some((o, false));
        }
        candidates
            .iter()
            .find(|o| !taken.contains(&o.id.as_str()))
            .map(|o| (*o, false))
            .or_else(|| candidates.first().map(|o| (*o, true)))
    }

    /// Where an agent stands to use an object: on it for seats, beds and machines you get on,
    /// else on a free floor tile beside it (in front first), facing it. `None` when no tile
    /// beside it is free.
    fn stand_for(&self, me: usize, o: &Object, queued: bool) -> Option<((i32, i32), char)> {
        if !queued && ON_KINDS.contains(&o.kind.as_str()) {
            return Some(((o.x, o.y), 's'));
        }
        let claimed: Vec<(i32, i32)> = self
            .walkers
            .iter()
            .enumerate()
            .filter(|(i, _)| *i != me)
            .filter_map(|(_, w)| w.spot)
            .collect();
        let objects: std::collections::BTreeSet<(i32, i32)> =
            self.layout.objects.iter().map(|o| (o.x, o.y)).collect();
        let ring: &[(i32, i32, char)] = if queued {
            &[
                (0, 2, 'n'),
                (2, 0, 'w'),
                (-2, 0, 'e'),
                (0, -2, 's'),
                (1, 1, 'n'),
                (-1, 1, 'n'),
            ]
        } else {
            &[(0, 1, 'n'), (0, -1, 's'), (-1, 0, 'e'), (1, 0, 'w')]
        };
        ring.iter()
            .map(|(dx, dy, f)| ((o.x + dx, o.y + dy), *f))
            .find(|(t, _)| {
                self.layout.walkable(t.0, t.1) && !objects.contains(t) && !claimed.contains(t)
            })
    }

    /// Moves everyone on by `dt` seconds. `signals` is in the same order as the agents.
    ///
    /// Space rules (`GHQ.md`, section 23, items 22 to 24): one agent per seat, bed, station or
    /// machine (the next one picks another or queues beside it); walls and furniture are solid
    /// and rooms are entered only through doors; an agent stepping into someone standing still
    /// waits a moment, then walks round them; agents face what they use.
    pub fn step(&mut self, now_ms: u64, dt: f32, signals: &[Signal]) {
        let duty = self.on_duty(now_ms, signals);
        for i in 0..self.walkers.len() {
            let signal = signals.get(i).copied().unwrap_or(Signal {
                has_work: false,
                activity: Activity::Idle,
            });
            let agent = self.walkers[i].agent.clone();
            let (picked, doing) = if signal.has_work {
                let station = Self::station_for(signal.activity);
                let office = format!("office-{agent}");
                let obj = self.pick_object(i, PlaceKind::Office, Some(&office), station);
                let doing = match signal.activity {
                    Activity::Thinking => "thinks at the desk",
                    Activity::Reading => "reads at the bookshelf",
                    Activity::Typing => "types at the computer",
                    Activity::Running => "runs a command at the terminal",
                    Activity::Waiting => "waits at the door bell for the owner",
                    Activity::Succeeded => "files the result in the outbox",
                    Activity::Failed => "files a failure note",
                    _ => "picks up the task from the inbox tray",
                };
                (obj.map(|(o, q)| (o.id.clone(), q)), doing.to_owned())
            } else {
                let visit = self.walkers[i]
                    .visit
                    .clone()
                    .filter(|(_, until)| *until > now_ms)
                    .filter(|(id, _)| {
                        // A broken thing is visited only to fix it.
                        !self.broken.contains(id)
                            || self.walkers[i]
                                .visit_doing
                                .as_deref()
                                .is_some_and(|d| d.starts_with("fixes"))
                    })
                    .and_then(|(id, _)| self.layout.objects.iter().find(|o| o.id == id).cloned());
                if visit.is_none() {
                    self.walkers[i].visit = None;
                    self.walkers[i].visit_doing = None;
                }
                let hour = self.hour(now_ms, i);
                let w = &self.walkers[i];
                let mut special: Option<String> = None;
                let asleep = Self::routine_at(hour) == (PlaceKind::Room, "bed");
                let (kind, obj_kind): (PlaceKind, String) = if w.sick {
                    special = Some("is sick in bed".into());
                    (PlaceKind::Room, "bed".into())
                } else if duty[i] {
                    (PlaceKind::Office, "desk".into())
                } else if let Some((k, why)) = w.event.clone() {
                    special = Some(why);
                    (k, default_object(k).into())
                } else if let Some((k, why)) = w.house.clone() {
                    special = Some(why);
                    (k, default_object(k).into())
                } else if let Some((h, k, what)) = w.ritual.clone()
                    && h == hour
                {
                    special = Some(what);
                    (k, default_object(k).into())
                } else if let Some((k, obj, what)) = w.choice.clone()
                    && !asleep
                {
                    special = Some(what);
                    (k, obj)
                } else {
                    let (k, o) = self.free_time(i, hour);
                    (k, o.into())
                };
                let (kind, obj_kind) = if self.rain && kind == PlaceKind::Courtyard {
                    special = Some("stays in out of the rain".into());
                    (
                        PlaceKind::Library,
                        default_object(PlaceKind::Library).into(),
                    )
                } else if self.walkers[i].evicted && kind == PlaceKind::Room {
                    // Going broke: it sleeps (and spends its room time) on the common room couch.
                    special = Some(if obj_kind == "bed" {
                        "sleeps on the common room couch".into()
                    } else {
                        "sits in the common room; it has no room for now".into()
                    });
                    (PlaceKind::BreakRoom, "couch".into())
                } else {
                    (kind, obj_kind)
                };
                let own = match kind {
                    PlaceKind::Room => Some(format!("room-{agent}")),
                    PlaceKind::Office => Some(format!("office-{agent}")),
                    _ => None,
                };
                let obj = match &visit {
                    Some(o) => {
                        // A visit waits its turn too, if someone is at the thing already.
                        let taken = self.walkers.iter().enumerate().any(|(j, x)| {
                            j != i && !x.queued && x.target.as_deref() == Some(o.id.as_str())
                        });
                        Some((o, taken))
                    }
                    None => self
                        .pick_object(i, kind, own.as_deref(), &obj_kind)
                        .or_else(|| self.pick_object(i, kind, own.as_deref(), "*")),
                };
                let doing = obj
                    .map(|(o, _)| match &o.uses {
                        Use::Routine { action } => action.clone(),
                        Use::Station { .. } => "is on duty at the desk".into(),
                    })
                    .unwrap_or_else(|| "wanders".into());
                let doing = match (&visit, &self.walkers[i].visit_doing) {
                    (Some(_), Some(d)) => d.clone(),
                    (Some(_), None) => doing,
                    (None, _) => special.unwrap_or(doing),
                };
                (obj.map(|(o, q)| (o.id.clone(), q)), doing)
            };
            let (target, queued) = match picked {
                Some((t, q)) => (Some(t), q),
                None => (None, false),
            };
            let object = target
                .as_ref()
                .and_then(|t| self.layout.objects.iter().find(|o| &o.id == t))
                .cloned();
            let stand = object.as_ref().and_then(|o| self.stand_for(i, o, queued));
            let w = &mut self.walkers[i];
            w.working = signal.has_work;
            let goal = stand.map(|(t, _)| t);
            if target != w.target || queued != w.queued || goal != w.spot {
                w.target = target.clone();
                w.queued = queued;
                w.spot = goal;
                let from = (w.x.round() as i32, w.y.round() as i32);
                w.path = goal
                    .and_then(|g| self.layout.path(from, g))
                    .map(VecDeque::from)
                    .unwrap_or_default();
                w.bubble = None;
            }
            // Walk along the path at a steady speed; someone standing in the way makes it wait a
            // moment, then walk round them.
            let others: Vec<((i32, i32), bool)> = self
                .walkers
                .iter()
                .enumerate()
                .filter(|(j, _)| *j != i)
                .map(|(_, o)| ((o.x.round() as i32, o.y.round() as i32), o.walking))
                .collect();
            let w = &mut self.walkers[i];
            let mut budget = WALK_SPEED * w.speed * dt;
            while budget > 0.0 {
                let Some(&(nx, ny)) = w.path.front() else {
                    break;
                };
                let here = (w.x.round() as i32, w.y.round() as i32);
                let in_way = (nx, ny) != here
                    && others.iter().any(|(p, walking)| *p == (nx, ny) && !walking);
                if in_way {
                    w.blocked_for += dt;
                    if w.blocked_for > 0.6 {
                        w.blocked_for = 0.0;
                        let end = w.path.back().copied().unwrap_or((nx, ny));
                        let avoid: Vec<(i32, i32)> = others
                            .iter()
                            .filter(|(p, walking)| !walking && *p != end)
                            .map(|(p, _)| *p)
                            .collect();
                        if let Some(p) = self.layout.path_avoiding(here, end, &avoid) {
                            w.path = VecDeque::from(p);
                        }
                    }
                    break;
                }
                w.blocked_for = 0.0;
                let (dx, dy) = (nx as f32 - w.x, ny as f32 - w.y);
                let dist = (dx * dx + dy * dy).sqrt();
                if dist > 0.01 {
                    w.facing = if dx.abs() > dy.abs() {
                        if dx > 0.0 { 'e' } else { 'w' }
                    } else if dy > 0.0 {
                        's'
                    } else {
                        'n'
                    };
                }
                if dist <= budget {
                    w.x = nx as f32;
                    w.y = ny as f32;
                    budget -= dist;
                    w.path.pop_front();
                } else {
                    w.x += dx / dist * budget;
                    w.y += dy / dist * budget;
                    budget = 0.0;
                }
            }
            w.walking = !w.path.is_empty();
            if !w.walking
                && let Some((_, f)) = stand
            {
                w.facing = f;
            }
            let (tx, ty) = (w.x.round() as i32, w.y.round() as i32);
            if let Some(p) = self.layout.place_at(tx, ty) {
                w.place = p.id.clone();
                if !w.working && !w.walking {
                    *w.idle_seconds.entry(p.kind).or_default() += dt;
                }
            }
            let what = object
                .as_ref()
                .map(|o| o.kind.replace('_', " "))
                .unwrap_or_default();
            w.doing = if w.walking {
                if signal.has_work {
                    "heads to the office".into()
                } else {
                    let to = match doing_place(&doing) {
                        "somewhere" => object
                            .as_ref()
                            .and_then(|o| self.layout.place(&o.place))
                            .map(|p| format!("the {}", p.name.to_lowercase()))
                            .unwrap_or_else(|| "somewhere".into()),
                        known => known.to_owned(),
                    };
                    format!("walks to {to}")
                }
            } else if queued {
                format!("waits for the {what}")
            } else {
                doing
            };
        }
        self.chat(now_ms);
    }

    /// Which idle agents are on duty now: those whose routine says so, topped up in turn (a
    /// different agent each building hour) until `min_on_duty` are working or on duty.
    pub fn on_duty(&self, now_ms: u64, signals: &[Signal]) -> Vec<bool> {
        let n = self.walkers.len();
        let busy = |i: usize| signals.get(i).is_some_and(|s| s.has_work);
        let mut duty: Vec<bool> = (0..n)
            .map(|i| !busy(i) && Self::routine_at(self.hour(now_ms, i)).0 == PlaceKind::Office)
            .collect();
        let mut count = (0..n).filter(|&i| busy(i) || duty[i]).count();
        let turn = (now_ms / self.ms_per_hour) as usize;
        for k in 0..n {
            if count >= self.min_on_duty {
                break;
            }
            let i = (turn + k) % n;
            if !busy(i) && !duty[i] {
                duty[i] = true;
                count += 1;
            }
        }
        duty
    }

    /// Agents idle in the same shared place trade a scripted line now and then.
    fn chat(&mut self, now_ms: u64) {
        if now_ms < self.chat_at {
            return;
        }
        self.chat_at = now_ms + 6000;
        for w in &mut self.walkers {
            w.bubble = w.talk_line.clone();
        }
        let mut by_place: BTreeMap<String, Vec<usize>> = BTreeMap::new();
        for (i, w) in self.walkers.iter().enumerate() {
            if !w.working && !w.walking {
                by_place.entry(w.place.clone()).or_default().push(i);
            }
        }
        for (place, who) in by_place {
            // A real talk here wins over the scripted lines.
            if who.len() < 2 || who.iter().any(|&i| self.walkers[i].talk_line.is_some()) {
                continue;
            }
            let Some(kind) = self.layout.place(&place).map(|p| p.kind) else {
                continue;
            };
            // A house rule can make a place quiet (the quiet library): no chatter there.
            if self.quiet.contains(&kind) {
                continue;
            }
            let Some((_, lines)) = CHAT.iter().find(|(k, _)| *k == kind) else {
                continue;
            };
            let n = (now_ms / 6000) as usize;
            let speaker = who[n % who.len()];
            let own = &self.walkers[speaker].lines;
            let line = if own.is_empty() || n % 2 == 1 {
                lines[n % lines.len()].to_owned()
            } else {
                own[n % own.len()].clone()
            };
            self.walkers[speaker].bubble = Some(line);
        }
    }
}

/// The object an agent uses when it chooses a place for itself.
pub fn default_object(kind: PlaceKind) -> &'static str {
    match kind {
        PlaceKind::Gym => "treadmill",
        PlaceKind::Library => "reading_chair",
        PlaceKind::BreakRoom => "couch",
        PlaceKind::Cafeteria => "table",
        PlaceKind::Courtyard => "bench",
        PlaceKind::Room => "armchair",
        PlaceKind::Office => "desk",
        PlaceKind::Corridor => "bench",
        // Any object in a built place: they are all for fun.
        PlaceKind::Venue => "*",
    }
}

/// A place kind from its name in a persona or a plan.
pub fn place_kind(name: &str) -> Option<PlaceKind> {
    Some(
        match name
            .trim()
            .to_ascii_lowercase()
            .replace([' ', '-'], "_")
            .as_str()
        {
            "gym" => PlaceKind::Gym,
            "library" => PlaceKind::Library,
            "break_room" | "breakroom" => PlaceKind::BreakRoom,
            "cafeteria" => PlaceKind::Cafeteria,
            "courtyard" => PlaceKind::Courtyard,
            "room" | "my_room" | "own_room" => PlaceKind::Room,
            "park" | "venue" | "outing" => PlaceKind::Venue,
            _ => return None,
        },
    )
}

/// Changes the owner made to the layout: objects moved, added or taken out. Kept in
/// `data/building.json`. Stations can be moved but never taken out, so every office keeps every
/// tool.
#[derive(Clone, Debug, Default, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct Overrides {
    #[serde(default)]
    pub moved: BTreeMap<String, (i32, i32)>,
    #[serde(default)]
    pub added: Vec<Added>,
    #[serde(default)]
    pub removed: Vec<String>,
}

#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct Added {
    pub id: String,
    pub kind: String,
    pub place: String,
    pub x: i32,
    pub y: i32,
}

/// Decor the owner can add anywhere. It does nothing but can be used as a routine stop.
pub const DECOR: &[(&str, &str)] = &[
    ("plant", "waters the plant"),
    ("lamp", "adjusts the lamp"),
    ("rug", "stands on the rug"),
    ("painting", "looks at the painting"),
    ("bookcase", "browses the bookcase"),
    ("aquarium", "watches the fish"),
    ("record_player", "plays a record"),
    ("beanbag", "sinks into the beanbag"),
    ("trophy_shelf", "looks at past wins"),
    ("armchair", "reads for fun"),
];

impl Layout {
    /// Whether an object may stand on this tile of this place.
    pub fn free_spot(
        &self,
        place: &str,
        x: i32,
        y: i32,
        ignore: Option<&str>,
    ) -> Result<(), String> {
        let p = self.place(place).ok_or("no such place")?;
        if !p.contains(x, y) || !self.walkable(x, y) {
            return Err("that spot is not on the floor of this place".into());
        }
        if (x, y) == (p.door.0, p.door.1 + if p.door.1 < p.y0 { 1 } else { -1 }) {
            return Err("that spot blocks the door".into());
        }
        if self
            .objects
            .iter()
            .any(|o| Some(o.id.as_str()) != ignore && o.x == x && o.y == y)
        {
            return Err("something is already there".into());
        }
        Ok(())
    }

    /// Applies the owner's changes. A change that no longer fits is skipped and named.
    pub fn apply(&mut self, overrides: &Overrides) -> Vec<String> {
        let mut skipped = Vec::new();
        self.objects.retain(|o| {
            !overrides.removed.contains(&o.id) || matches!(o.uses, Use::Station { .. })
        });
        for a in &overrides.added {
            let action = DECOR
                .iter()
                .map(|(k, act)| (*k, *act))
                .chain(ROUTINE_OBJECTS.iter().map(|(_, k, act, _)| (*k, *act)))
                .find(|(k, _)| *k == a.kind)
                .map(|(_, act)| act.to_owned());
            match (action, self.free_spot(&a.place, a.x, a.y, None)) {
                (Some(action), Ok(())) => self.objects.push(Object {
                    id: a.id.clone(),
                    kind: a.kind.clone(),
                    place: a.place.clone(),
                    x: a.x,
                    y: a.y,
                    uses: Use::Routine { action },
                }),
                _ => skipped.push(a.id.clone()),
            }
        }
        for (id, (x, y)) in &overrides.moved {
            let Some(place) = self
                .objects
                .iter()
                .find(|o| &o.id == id)
                .map(|o| o.place.clone())
            else {
                skipped.push(id.clone());
                continue;
            };
            if self.free_spot(&place, *x, *y, Some(id)).is_ok() {
                if let Some(o) = self.objects.iter_mut().find(|o| &o.id == id) {
                    o.x = *x;
                    o.y = *y;
                }
            } else {
                skipped.push(id.clone());
            }
        }
        skipped
    }
}

fn doing_place(doing: &str) -> &str {
    match doing {
        "is on duty at the desk" => "its office",
        "rests" | "reads for fun" | "looks outside" | "waters the plant" | "looks at past wins" => {
            "its room"
        }
        "runs" | "lifts" | "stretches" => "the gym",
        "reads" | "browses" => "the library",
        "makes coffee" | "relaxes" | "plays a game" => "the break room",
        "eats" | "gets food" => "the cafeteria",
        "sits outside" | "watches the fountain" => "the courtyard",
        _ => "somewhere",
    }
}
