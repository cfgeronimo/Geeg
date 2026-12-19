//! Geeg Rooms: each agent works in a room built for its model and its task (`ROOMS.md`).
//!
//! A room is a manifest (`spec`), a model behind one plug (`model`), a workspace folder
//! (`workspace`), a set of tools (`tools`), a sandbox for commands (`sandbox`), and a screen that
//! shows every movement of data with its reason (`screen`). `room` runs one task at a time.

pub mod actions;
pub mod building;
pub mod catalog;
pub mod hq;
pub mod life;
pub mod memory;
pub mod model;
pub mod net;
pub mod office;
pub mod profile;
pub mod sandbox;
pub mod screen;
pub mod server;
pub mod spec;
pub mod tools;
pub mod workspace;
