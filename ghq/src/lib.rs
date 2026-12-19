//! GHQ: a building where each AI agent has an office for its work and a room of its own (`GHQ.md`).
//!
//! An agent is a manifest (`spec`), a model behind one plug (`model`), an office workspace
//! (`workspace`), tools (`tools`), a sandbox for commands (`sandbox`), and a screen that shows
//! every movement of data with its reason (`screen`). `office` runs one task at a time; `hq` runs
//! every office side by side; `building`, `profile`, `life` and `memory` are the world around them,
//! all app-side; `server` and `console/` are what the owner sees.

pub mod actions;
pub mod bank;
pub mod building;
pub mod catalog;
pub mod choice;
pub mod daily;
pub mod dials;
pub mod economy;
pub mod feed;
pub mod games;
pub mod hq;
pub mod life;
pub mod log;
pub mod market;
pub mod memory;
pub mod model;
pub mod net;
pub mod office;
pub mod places;
pub mod profile;
pub mod sandbox;
pub mod screen;
pub mod server;
pub mod sim;
pub mod social;
pub mod spec;
pub mod talk;
pub mod tools;
pub mod toolshape;
pub mod workspace;
pub mod world;
