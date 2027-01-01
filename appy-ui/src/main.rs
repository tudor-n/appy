//! Appy's desktop body: a transparent layer-shell overlay with the mascot and chat,
//! talking to the Python brain over WebSocket and to the KDE panel pill over HTTP.
//!
//! Module map:
//! - `app`      App: owns the widgets, state and channels
//! - `ui`       widget tree, layer-shell setup, click-through input region
//! - `chat`     message log (bubbles, status pills, smooth scroll)
//! - `input`    message field + effort picker
//! - `mascot`   cairo drawing
//! - `layout`   where the mascot, chat and weather card go (pure geometry)
//! - `weather`  the weather card widget
//! - `shots`    the screenshots card (click to copy, drag out or onto a target)
//! - `state`    plain-data UI state and animation physics
//! - `events`   backend event -> state/UI
//! - `controls` pointer and keyboard handling
//! - `tick`     per-frame loop
//! - `net`      WebSocket client + panel pill HTTP bridge (Tokio thread)
//! - `protocol` wire types

mod app;
mod card;
mod chat;
mod controls;
mod desk;
mod events;
mod input;
mod layout;
mod mascot;
mod memory;
mod music;
mod net;
mod protocol;
mod shots;
mod state;
mod theme;
mod tick;
mod usage;
mod ui;
mod weather;

use gtk4::prelude::*;
use gtk4::{Application, glib};

fn main() -> glib::ExitCode {
    let gtk_app = Application::builder()
        .application_id("dev.appy.overlay")
        .build();

    gtk_app.connect_activate(|gtk_app| {
        // Launching appy-ui again re-activates this instance; keep the single overlay
        // instead of building a second one that fights over the ports.
        if !gtk_app.windows().is_empty() {
            return;
        }
        app::App::build(gtk_app);
    });

    gtk_app.run()
}
