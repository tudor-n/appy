//! The Claude usage card: the plan's 5-hour and weekly windows, each a bar with its
//! percentage and when it resets (claude_usage.py sends it). Asked for, it stays until it's
//! put away or clicked; announced (running hot), it flies back like the weather card.
//!
//! ```text
//! ┌ Claude usage ──────────────────┐
//! │ 5 hours  ████████████░░░  81%  │
//! │          resets 16:40          │
//! │ week     ██████░░░░░░░░░  43%  │
//! │          resets Mon 09:00      │
//! └──────────── updated 2 min ago ─┘
//! ```

use std::cell::Cell;
use std::f64::consts::PI;
use std::rc::Rc;

use gtk4::cairo::Context;
use gtk4::glib;
use gtk4::prelude::*;
use gtk4::{Align, Box as GtkBox, DrawingArea, Grid, Label, Orientation};

use crate::card::CardShell;
use crate::protocol::{UsageCard, UsageWindow};
use crate::weather::INK;

/// The card's width; its height follows its rows.
pub const USAGE_WIDTH: i32 = 212;
const BAR_W: i32 = 100;
const BAR_H: i32 = 8;
/// Older numbers than this get "updated N min ago" (they only refresh while a session runs).
const STALE_S: i64 = 600;
/// From here a bar turns warm: Appy warns at 80%.
const HOT_PCT: f64 = 80.0;
const TRACK: (f64, f64, f64) = (209.0 / 255.0, 209.0 / 255.0, 214.0 / 255.0);
const WARM: (f64, f64, f64) = (196.0 / 255.0, 64.0 / 255.0, 52.0 / 255.0);

struct Row {
    bar: DrawingArea,
    fill: Rc<Cell<f64>>,
    pct: Label,
    reset: Label,
}

pub struct UsageCardUi {
    pub shell: CardShell,
    rows: [Row; 2],
    age: Label,
}

impl UsageCardUi {
    pub fn new() -> Self {
        let title = Label::new(Some("Claude usage"));
        title.add_css_class("usage-title");
        title.set_halign(Align::Start);

        // name | bar | pct, and the reset time under the bar
        let grid = Grid::new();
        grid.set_column_spacing(8);
        let rows = [(0, "5 hours"), (2, "week")].map(|(at, name)| row(&grid, at, name));
        let age = Label::new(None);
        age.add_css_class("usage-age");
        age.set_halign(Align::End);
        age.set_visible(false);

        let inner = GtkBox::new(Orientation::Vertical, 4);
        inner.append(&title);
        inner.append(&grid);
        inner.append(&age);

        let shell = CardShell::with_size(USAGE_WIDTH, -1);
        shell.root.add_css_class("usage-card");
        shell.root.append(&inner);
        Self { shell, rows, age }
    }

    pub fn set(&self, card: &UsageCard) {
        let now = glib::DateTime::now_local().map(|d| d.to_unix()).unwrap_or(0);
        for (row, window) in self.rows.iter().zip([&card.five_hour, &card.seven_day]) {
            let pct = window.as_ref().and_then(|w| w.pct);
            row.fill.set(pct.unwrap_or(0.0).clamp(0.0, 100.0));
            row.bar.queue_draw();
            row.pct.set_text(&pct_text(window.as_ref()));
            let reset = reset_text(window.as_ref(), now);
            row.reset.set_visible(!reset.is_empty());
            row.reset.set_text(&reset);
        }
        let age = age_text(card.updated_at, now);
        self.age.set_visible(age.is_some());
        self.age.set_text(age.as_deref().unwrap_or(""));
    }
}

/// One window's two grid rows from `at`: name, bar and percentage; then its reset time.
fn row(grid: &Grid, at: i32, name: &str) -> Row {
    let label = Label::new(Some(name));
    label.add_css_class("usage-name");
    label.set_xalign(0.0);

    let fill = Rc::new(Cell::new(0.0));
    let bar = DrawingArea::new();
    bar.set_content_width(BAR_W);
    bar.set_content_height(BAR_H);
    bar.set_valign(Align::Center);
    bar.set_hexpand(true);
    bar.set_draw_func({
        let fill = fill.clone();
        move |_, cr, w, h| draw_bar(cr, w as f64, h as f64, fill.get())
    });

    let pct = Label::new(None);
    pct.add_css_class("usage-pct");
    pct.set_xalign(1.0);
    pct.set_width_chars(4);

    let reset = Label::new(None);
    reset.add_css_class("usage-reset");
    reset.set_xalign(0.0);

    grid.attach(&label, 0, at, 1, 1);
    grid.attach(&bar, 1, at, 1, 1);
    grid.attach(&pct, 2, at, 1, 1);
    grid.attach(&reset, 1, at + 1, 2, 1);
    Row { bar, fill, pct, reset }
}

fn draw_bar(cr: &Context, w: f64, h: f64, pct: f64) {
    let r = h * 0.5;
    let pill = |cr: &Context, width: f64| {
        cr.new_sub_path();
        cr.arc(r, r, r, PI * 0.5, PI * 1.5);
        cr.arc((width - r).max(r), r, r, PI * 1.5, PI * 0.5);
        cr.close_path();
    };
    let (r, g, b) = crate::theme::grey(TRACK);
    cr.set_source_rgb(r, g, b);
    pill(cr, w);
    let _ = cr.fill();
    if pct <= 0.0 {
        return;
    }
    let (red, green, blue) = if pct >= HOT_PCT { WARM } else { crate::theme::grey(INK) };
    cr.set_source_rgb(red, green, blue);
    pill(cr, (w * pct / 100.0).max(h));
    let _ = cr.fill();
}

/// "81%"; "0%" once the window has reset; "–" when nothing's known.
pub fn pct_text(window: Option<&UsageWindow>) -> String {
    match window {
        None => "–".into(),
        Some(w) => format!("{:.0}%", w.pct.unwrap_or(0.0)),
    }
}

/// "resets 16:40" today, "resets Mon 09:00" another day, "reset" once it has, "" when unknown.
pub fn reset_text(window: Option<&UsageWindow>, now: i64) -> String {
    let Some(w) = window else {
        return String::new();
    };
    if w.pct.is_none() {
        return "reset".into();
    }
    let Some(at) = w.resets_at else {
        return String::new();
    };
    let (Ok(at), Ok(now)) = (glib::DateTime::from_unix_local(at), glib::DateTime::from_unix_local(now)) else {
        return String::new();
    };
    let same_day = (at.year(), at.day_of_year()) == (now.year(), now.day_of_year());
    let format = if same_day { "resets %H:%M" } else { "resets %a %H:%M" };
    at.format(format).map(|s| s.to_string()).unwrap_or_default()
}

/// "updated 12 min ago" once the numbers are older than STALE_S; hours past 90 minutes.
pub fn age_text(updated_at: Option<i64>, now: i64) -> Option<String> {
    let age = now - updated_at?;
    if age <= STALE_S {
        return None;
    }
    let minutes = (age as f64 / 60.0).round() as i64;
    Some(if minutes < 90 {
        format!("updated {minutes} min ago")
    } else {
        format!("updated {} h ago", (minutes as f64 / 60.0).round() as i64)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn local(y: i32, mo: i32, d: i32, h: i32, mi: i32) -> i64 {
        glib::DateTime::from_local(y, mo, d, h, mi, 0.0).unwrap().to_unix()
    }

    #[test]
    fn percentages() {
        let w = UsageWindow { pct: Some(81.4), resets_at: None };
        assert_eq!(pct_text(Some(&w)), "81%");
        assert_eq!(pct_text(Some(&UsageWindow { pct: None, resets_at: None })), "0%");
        assert_eq!(pct_text(None), "–");
    }

    #[test]
    fn reset_times() {
        let now = local(2026, 12, 12, 14, 0);
        let today = UsageWindow { pct: Some(81.0), resets_at: Some(local(2026, 12, 12, 16, 40)) };
        assert_eq!(reset_text(Some(&today), now), "resets 16:40");
        let monday = UsageWindow { pct: Some(43.0), resets_at: Some(local(2026, 12, 14, 9, 0)) };
        assert_eq!(reset_text(Some(&monday), now), "resets Mon 09:00");
        let gone = UsageWindow { pct: None, resets_at: Some(now - 60) };
        assert_eq!(reset_text(Some(&gone), now), "reset");
        assert_eq!(reset_text(None, now), "");
    }

    #[test]
    fn ages() {
        assert_eq!(age_text(None, 1000), None);
        assert_eq!(age_text(Some(1000), 1000 + 120), None);
        assert_eq!(age_text(Some(1000), 1000 + 12 * 60).as_deref(), Some("updated 12 min ago"));
        assert_eq!(age_text(Some(1000), 1000 + 3 * 3600).as_deref(), Some("updated 3 h ago"));
    }
}
