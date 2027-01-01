//! The scrolling message log: chat bubbles, status pills and smooth scrolling.

use std::cell::{Cell, RefCell};
use std::rc::Rc;
use std::time::Instant;

use gtk4::prelude::*;
use gtk4::{
    Align, Box as GtkBox, Button, EventControllerMotion, Label, Orientation, PolicyType,
    Revealer, RevealerTransitionType, ScrolledWindow, glib,
};

use crate::desk::{DeskBurst, DeskChange};
use crate::memory::MemoryBurst;
use crate::protocol::MemoryKind;
use crate::state::{FRAME_SECS, per_frame};

/// Oldest entries are dropped beyond this many, to bound memory and layout cost.
const MAX_ENTRIES: usize = 500;
const LOG_WIDTH: i32 = 290;
/// How many of Appy's bubbles can still be cut (a turn has at most one per tool round).
const MAX_CUTTABLE: usize = 8;
/// How tall the log grows while you're reading back through the history (it's as tall
/// as the mascot column otherwise).
const LOG_EXPANDED_HEIGHT: f64 = 440.0;
/// Per-frame easing of that growing and shrinking.
const LOG_GROW_EASE: f64 = 0.2;
const PILL_UNFOLD_MS: u32 = 220;
/// Per-frame easing of a wheel/keyboard scroll toward its target.
const SCROLL_EASE: f64 = 0.22;
/// How much of a touchpad fling's speed is kept per frame, and when it stops.
const FLING_FRICTION: f64 = 0.94;
const FLING_STOP: f64 = 0.15;

/// The newest memory (or desk) pill, while changes can still join it.
struct OpenPill<B> {
    burst: B,
    title: Label,
    list: GtkBox,
    /// The `memory_undo`s (`desk_undo`s) the pill's Undo sends (grows with the burst).
    undo_what: Rc<RefCell<Vec<Vec<String>>>>,
}

/// A pill's Undo button: its label (None: no button), the undos it sends (kept up to
/// date as changes join the pill), the flag that stops the pill taking more, and where
/// the undos go.
struct PillUndo {
    label: Option<&'static str>,
    what: Rc<RefCell<Vec<Vec<String>>>>,
    closed: Rc<Cell<bool>>,
    send: Rc<dyn Fn(Vec<String>)>,
}

pub struct ChatLog {
    pub scrolled: ScrolledWindow,
    entries: GtkBox,
    /// Where a manual smooth scroll is heading; advanced each frame by `step_scroll`.
    /// Cells (not SharedState) so appending never contends for that RefCell.
    scroll_target: Cell<Option<f64>>,
    /// A touchpad fling still coasting, in pixels per 60 Hz frame.
    fling: Cell<f64>,
    /// How much taller than its resting height the log is right now (scrolled up into
    /// the history), and that resting height.
    grown: Cell<f64>,
    rest_height: Cell<f64>,
    /// Stick to the bottom: every frame eases toward the *current* bottom, so newly
    /// added entries come into view once GTK has laid them out (their height isn't
    /// known when they're appended). Scrolling up unpins; reaching the bottom re-pins.
    pinned: Cell<bool>,
    /// Undo buttons on memory pills; only the newest one stays enabled.
    undo_buttons: RefCell<Vec<Button>>,
    /// The pill the next memory change may join (any other entry ends it).
    memory: RefCell<Option<OpenPill<MemoryBurst>>>,
    /// The same for desk pills: their own Undo buttons and burst, so a memory Undo and
    /// a desk Undo never take each other's changes.
    desk_undo_buttons: RefCell<Vec<Button>>,
    desk: RefCell<Option<OpenPill<DeskBurst>>>,
    /// Appy's newest bubbles and their text, which `cut_bubbles` may still change.
    replies: RefCell<Vec<(GtkBox, Label)>>,
}

impl ChatLog {
    pub fn new() -> Self {
        let entries = GtkBox::new(Orientation::Vertical, 6);
        entries.set_valign(Align::End);

        let scrolled = ScrolledWindow::builder()
            .hscrollbar_policy(PolicyType::Never)
            .vscrollbar_policy(PolicyType::External)
            .propagate_natural_height(true)
            .max_content_height(LOG_EXPANDED_HEIGHT as i32)
            .width_request(LOG_WIDTH)
            // All scrolling goes through scroll_by / scroll_direct (see controls.rs), so
            // the log's own kinetic scrolling can't fight the stick-to-bottom easing
            .kinetic_scrolling(false)
            .child(&entries)
            .build();

        Self {
            scrolled,
            entries,
            scroll_target: Cell::new(None),
            fling: Cell::new(0.0),
            grown: Cell::new(0.0),
            rest_height: Cell::new(0.0),
            pinned: Cell::new(true),
            undo_buttons: RefCell::new(Vec::new()),
            memory: RefCell::new(None),
            desk_undo_buttons: RefCell::new(Vec::new()),
            desk: RefCell::new(None),
            replies: RefCell::new(Vec::new()),
        }
    }

    pub fn push_bubble(&self, text: &str, from_user: bool) {
        let bubble = GtkBox::new(Orientation::Vertical, 2);
        bubble.add_css_class("bubble");
        bubble.add_css_class(if from_user {
            "bubble-user"
        } else {
            "bubble-appy"
        });
        bubble.set_halign(if from_user { Align::End } else { Align::Start });

        let msg_label = Label::builder()
            .label(text)
            .xalign(0.0)
            .wrap(true)
            // WordChar so a very long unbroken string wraps instead of forcing the whole
            // overlay wider (the default Word mode can't break inside a word).
            .wrap_mode(gtk4::pango::WrapMode::WordChar)
            .max_width_chars(30)
            .build();
        msg_label.add_css_class("bubble-text");

        let time_label = Label::builder()
            .label(current_timestamp())
            .xalign(1.0)
            .halign(Align::End)
            .build();
        time_label.add_css_class("bubble-time");

        bubble.append(&msg_label);
        bubble.append(&time_label);
        self.push(&bubble);
        if !from_user {
            let mut replies = self.replies.borrow_mut();
            replies.push((bubble, msg_label));
            if replies.len() > MAX_CUTTABLE {
                replies.remove(0);
            }
        }
    }

    /// A note typed on the workbench tablet: a bubble on Appy's side headed "from the tablet",
    /// whose text goes to the clipboard when it's clicked (the header says "copied" for 2 s).
    pub fn push_tablet_note(&self, text: &str, at: &str) {
        let bubble = GtkBox::new(Orientation::Vertical, 2);
        bubble.add_css_class("bubble");
        bubble.add_css_class("bubble-tablet");
        bubble.set_halign(Align::Start);
        bubble.set_tooltip_text(Some("Click to copy"));

        let head_text = tablet_note_head(at, false);
        let head = Label::builder().label(&head_text).xalign(0.0).build();
        head.add_css_class("bubble-head");
        let msg_label = Label::builder()
            .label(text)
            .xalign(0.0)
            .wrap(true)
            .wrap_mode(gtk4::pango::WrapMode::WordChar)
            .max_width_chars(30)
            .build();
        msg_label.add_css_class("bubble-text");
        bubble.append(&head);
        bubble.append(&msg_label);

        let click = gtk4::GestureClick::new();
        click.set_button(1);
        let text = text.to_string();
        let at = at.to_string();
        let widget = bubble.clone();
        click.connect_released(move |_, _, _, _| {
            widget.clipboard().set_text(&text);
            head.set_label(&tablet_note_head(&at, true));
            widget.add_css_class("copied");
            let (head, at, widget) = (head.clone(), at.clone(), widget.clone());
            glib::timeout_add_local_once(std::time::Duration::from_secs(2), move || {
                head.set_label(&tablet_note_head(&at, false));
                widget.remove_css_class("copied");
            });
        });
        bubble.add_controller(click);
        self.push(&bubble);
    }

    /// Appends a live status pill and returns its label so the caller can animate it.
    pub fn push_status(&self, markup: &str) -> Label {
        let pill = GtkBox::new(Orientation::Horizontal, 0);
        pill.add_css_class("status-pill");
        pill.add_css_class("live");
        pill.set_halign(Align::Start);

        let label = Label::new(None);
        label.set_markup(markup);
        label.add_css_class("status-pill-text");
        pill.append(&label);
        self.push(&pill);
        label
    }

    /// A memory change. Changes in a burst share one centred pill ("Remembered 3 facts")
    /// that unfolds into the facts on hover. Its Undo takes back the whole pill; Undo
    /// always reverts the newest change, so only the newest pill's button is live, and
    /// each works once.
    pub fn push_memory(
        &self,
        kind: MemoryKind,
        summary: &str,
        facts: Vec<String>,
        dropped: Vec<String>,
        commit: &str,
        undo: Rc<dyn Fn(Vec<String>)>,
    ) {
        let now = Instant::now();
        {
            let mut current = self.memory.borrow_mut();
            if let Some(pill) = current.as_mut().filter(|p| p.burst.accepts(kind, now)) {
                pill.burst.add(kind, summary, facts, dropped, commit, now);
                pill.title.set_label(&pill.burst.title());
                fill_facts(&pill.list, &pill.burst.lines());
                *pill.undo_what.borrow_mut() = undo_what(&pill.burst);
                return;
            }
        }
        let burst = MemoryBurst::new(kind, summary, facts, dropped, commit, now);
        let what = Rc::new(RefCell::new(undo_what(&burst)));
        let (title, list) = self.push_pill(
            &burst.title(),
            &burst.lines(),
            PillUndo {
                label: burst.undo_label(),
                what: what.clone(),
                closed: burst.close_handle(),
                send: undo,
            },
            &self.undo_buttons,
        );
        *self.memory.borrow_mut() = Some(OpenPill {
            burst,
            title,
            list,
            undo_what: what,
        });
    }

    /// A desk change (task added, ticked, changed, undone): a pill like the memory
    /// pills, grouped the same way ("Filed 2 tasks"), with its own burst and Undo.
    pub fn push_desk(&self, change: &DeskChange, undo: Rc<dyn Fn(Vec<String>)>) {
        let now = Instant::now();
        {
            let mut current = self.desk.borrow_mut();
            if let Some(pill) = current.as_mut().filter(|p| p.burst.accepts(change.kind, now)) {
                pill.burst.add(change, now);
                pill.title.set_label(&pill.burst.title());
                fill_facts(&pill.list, &pill.burst.lines());
                *pill.undo_what.borrow_mut() = pill.burst.undo_what();
                return;
            }
        }
        let burst = DeskBurst::new(change, now);
        let what = Rc::new(RefCell::new(burst.undo_what()));
        let (title, list) = self.push_pill(
            &burst.title(),
            &burst.lines(),
            PillUndo {
                label: burst.undo_label(),
                what: what.clone(),
                closed: burst.close_handle(),
                send: undo,
            },
            &self.desk_undo_buttons,
        );
        *self.desk.borrow_mut() = Some(OpenPill {
            burst,
            title,
            list,
            undo_what: what,
        });
    }

    /// A centred pill that unfolds into `lines` on hover, with an Undo button (when
    /// `undo.label` is set) that sends what `undo.what` holds by then and closes the
    /// pill. Only the newest pill in `buttons` keeps a live Undo. Returns the title and
    /// the list, for changes that join the pill later.
    fn push_pill(
        &self,
        title_text: &str,
        lines: &[(String, bool)],
        undo: PillUndo,
        buttons: &RefCell<Vec<Button>>,
    ) -> (Label, GtkBox) {
        for old in buttons.take() {
            old.set_sensitive(false);
        }

        let pill = GtkBox::new(Orientation::Vertical, 0);
        pill.add_css_class("status-pill");
        pill.add_css_class("memory-pill");
        pill.set_halign(Align::Center);
        // One line, cut short: a desk pill's title is a whole summary ("Spec: Dummy · ...")
        // and unwrapped it stretched the overlay (the full text is in the unfolded list)
        let title = Label::builder()
            .label(title_text)
            .ellipsize(gtk4::pango::EllipsizeMode::End)
            .max_width_chars(34)
            .build();
        title.add_css_class("status-pill-text");
        pill.append(&title);

        let body = GtkBox::new(Orientation::Vertical, 3);
        body.add_css_class("memory-facts");
        let list = GtkBox::new(Orientation::Vertical, 3);
        fill_facts(&list, lines);
        body.append(&list);
        let PillUndo { label, what, closed, send } = undo;
        if let Some(label) = label {
            let button = Button::with_label(label);
            button.add_css_class("memory-undo");
            button.set_focus_on_click(false);
            button.set_halign(Align::End);
            button.connect_clicked(move |b| {
                b.set_sensitive(false);
                closed.set(true); // what happens next (the undo itself) gets its own pill
                for commits in what.borrow().iter() {
                    send(commits.clone());
                }
            });
            body.append(&button);
            buttons.borrow_mut().push(button);
        }
        let revealer = Revealer::builder()
            .transition_type(RevealerTransitionType::SlideDown)
            .transition_duration(PILL_UNFOLD_MS)
            .child(&body)
            .build();
        pill.append(&revealer);

        let motion = EventControllerMotion::new();
        let r = revealer.clone();
        motion.connect_enter(move |_, _, _| r.set_reveal_child(true));
        let r = revealer.clone();
        motion.connect_leave(move |_| r.set_reveal_child(false));
        pill.add_controller(motion);

        self.push(&pill);
        (title, list)
    }

    /// A one-line notice in the chat (e.g. an undo that didn't happen).
    pub fn push_notice(&self, text: &str) {
        let pill = GtkBox::new(Orientation::Horizontal, 0);
        pill.add_css_class("status-pill");
        pill.add_css_class("memory-notice");
        pill.set_halign(Align::Center);
        let label = Label::builder()
            .label(text)
            .wrap(true)
            .wrap_mode(gtk4::pango::WrapMode::WordChar)
            .max_width_chars(34)
            .build();
        label.add_css_class("status-pill-text");
        pill.append(&label);
        self.push(&pill);
    }

    /// He was cut off: his last `count` bubbles become one that says `text`, or none if it's empty.
    pub fn cut_bubbles(&self, text: &str, count: usize) {
        let mut replies = self.replies.borrow_mut();
        let first = replies.len().saturating_sub(count);
        for (i, (bubble, label)) in replies.split_off(first).into_iter().enumerate() {
            if i == 0 && !text.is_empty() {
                label.set_label(text);
                replies.push((bubble, label));
            } else if bubble.parent().as_ref() == Some(self.entries.upcast_ref()) {
                self.entries.remove(&bubble);
            }
        }
    }

    fn push(&self, entry: &GtkBox) {
        // anything new in the chat ends a memory or desk burst
        self.memory.replace(None);
        self.desk.replace(None);
        self.trim();
        self.entries.append(entry);

        // Add "visible" on the next idle so the CSS entrance transition runs
        let entry = entry.clone();
        glib::idle_add_local_once(move || entry.add_css_class("visible"));

        // Every new message (yours or Appy's) brings the log back to the bottom
        self.pinned.set(true);
        self.scroll_target.set(None);
        self.fling.set(0.0);
    }

    fn trim(&self) {
        let mut count = 0;
        let mut child = self.entries.first_child();
        while let Some(c) = child {
            count += 1;
            child = c.next_sibling();
        }
        if count >= MAX_ENTRIES
            && let Some(first) = self.entries.first_child()
        {
            self.entries.remove(&first);
        }
    }

    fn max_scroll(&self) -> f64 {
        let adj = self.scrolled.vadjustment();
        (adj.upper() - adj.page_size()).max(0.0)
    }

    /// Smoothly scroll by `delta` pixels, accumulating onto any scroll in progress
    /// (mouse wheel, keyboard).
    pub fn scroll_by(&self, delta: f64) {
        self.fling.set(0.0);
        let max = self.max_scroll();
        let base = match (self.pinned.get(), self.scroll_target.get()) {
            (true, _) => max,
            (false, Some(target)) => target,
            (false, None) => self.scrolled.vadjustment().value(),
        };
        let target = (base + delta).clamp(0.0, max);
        self.pinned.set(is_at_bottom(target, max));
        self.scroll_target.set(Some(target));
    }

    /// Follow a touchpad exactly: move by `delta` pixels right away, no easing.
    pub fn scroll_direct(&self, delta: f64) {
        self.fling.set(0.0);
        let max = self.max_scroll();
        let base = match (self.pinned.get(), self.scroll_target.get()) {
            (true, _) => max,
            (false, Some(target)) => target,
            (false, None) => self.scrolled.vadjustment().value(),
        };
        let value = (base + delta).clamp(0.0, max);
        self.scrolled.vadjustment().set_value(value);
        self.pinned.set(is_at_bottom(value, max));
        self.scroll_target.set(None);
    }

    /// The fingers left the touchpad mid-swipe: keep coasting at `velocity` px/s.
    pub fn fling(&self, velocity: f64) {
        self.fling.set(velocity * FRAME_SECS);
    }

    /// Back to the newest message (and the compact size), e.g. when the chat is put away.
    pub fn pin_to_bottom(&self) {
        self.pinned.set(true);
        self.scroll_target.set(None);
        self.fling.set(0.0);
    }

    /// Grow the log while you're scrolled up into the history, so more of it shows, and
    /// shrink it back once you're at the newest message again. It grows upward (the
    /// newest end stays put) to at most `room` pixels tall. Advanced every frame.
    pub fn step_height(&self, frames: f64, room: f64) {
        let grown = self.grown.get();
        if grown == 0.0 {
            let h = self.scrolled.height() as f64;
            if h > 0.0 {
                self.rest_height.set(h);
            }
        }
        let rest = self.rest_height.get();
        let target = if self.pinned.get() || rest <= 0.0 {
            0.0
        } else {
            let content = self.scrolled.vadjustment().upper();
            (LOG_EXPANDED_HEIGHT.min(room).min(content) - rest).max(0.0)
        };
        if grown == target {
            return;
        }
        let next = grown + (target - grown) * per_frame(LOG_GROW_EASE, frames);
        let next = if (target - next).abs() < 0.5 { target } else { next };
        self.grown.set(next);

        // Growing at the top: scroll up by as much, so what's on screen stays put and
        // the extra room shows older messages
        let step = next - grown;
        let adj = self.scrolled.vadjustment();
        adj.set_value((adj.value() - step).max(0.0));
        if let Some(t) = self.scroll_target.get() {
            self.scroll_target.set(Some((t - step).max(0.0)));
        }
        self.scrolled.set_min_content_height(if next > 0.0 {
            (rest + next).round() as i32
        } else {
            -1
        });
    }

    /// Advance smooth scrolling by `frames` 60 Hz frames.
    pub fn step_scroll(&self, frames: f64) {
        let max = self.max_scroll();
        let speed = self.fling.get();
        if speed != 0.0 {
            let adj = self.scrolled.vadjustment();
            let value = (adj.value() + speed * frames).clamp(0.0, max);
            adj.set_value(value);
            self.pinned.set(is_at_bottom(value, max));
            let speed = speed * FLING_FRICTION.powf(frames);
            let stopped = speed.abs() < FLING_STOP || value <= 0.0 || value >= max;
            self.fling.set(if stopped { 0.0 } else { speed });
            return;
        }
        let target = if self.pinned.get() {
            max
        } else if let Some(target) = self.scroll_target.get() {
            target.clamp(0.0, max)
        } else {
            return;
        };
        let adj = self.scrolled.vadjustment();
        let (value, done) = ease_toward(adj.value(), target, per_frame(SCROLL_EASE, frames));
        if value != adj.value() {
            adj.set_value(value);
        }
        self.scroll_target.set(if done || self.pinned.get() {
            None
        } else {
            Some(target)
        });
    }
}

/// Within a pixel of the bottom counts as "at the bottom".
fn is_at_bottom(value: f64, max: f64) -> bool {
    value >= max - 1.0
}

/// One step of exponential easing. Returns (new value, arrived).
fn ease_toward(current: f64, target: f64, rate: f64) -> (f64, bool) {
    let diff = target - current;
    if diff.abs() < 0.6 {
        (target, true)
    } else {
        (current + diff * rate, false)
    }
}

/// "thinking." / "thinking.." / "thinking..." with the missing dots kept as invisible
/// placeholders so the pill doesn't change width while animating.
pub fn format_live_dots(word: &str, step: u128) -> String {
    match step % 3 {
        0 => format!("{word}.<span alpha=\"1\">..</span>"),
        1 => format!("{word}..<span alpha=\"1\">.</span>"),
        _ => format!("{word}..."),
    }
}

/// The header of a tablet note's bubble.
pub fn tablet_note_head(at: &str, copied: bool) -> String {
    let when = if at.is_empty() { String::new() } else { format!(" \u{b7} {at}") };
    if copied { format!("copied{when}") } else { format!("from the tablet{when}") }
}

fn current_timestamp() -> String {
    glib::DateTime::now_local()
        .ok()
        .and_then(|dt| dt.format("%H:%M").ok())
        .map(|s| s.to_string())
        .unwrap_or_else(|| "now".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tablet_note_head_says_where_and_when() {
        assert_eq!(tablet_note_head("14:02", false), "from the tablet \u{b7} 14:02");
        assert_eq!(tablet_note_head("14:02", true), "copied \u{b7} 14:02");
        assert_eq!(tablet_note_head("", false), "from the tablet");
    }

    #[test]
    fn easing_converges() {
        let (mut v, mut done) = (0.0, false);
        let mut frames = 0;
        while !done {
            (v, done) = ease_toward(v, 300.0, SCROLL_EASE);
            frames += 1;
            assert!(frames < 100);
        }
        assert_eq!(v, 300.0);
    }

    #[test]
    fn bottom_detection() {
        assert!(is_at_bottom(300.0, 300.0));
        assert!(is_at_bottom(299.5, 300.0));
        assert!(!is_at_bottom(250.0, 300.0));
        assert!(is_at_bottom(0.0, 0.0)); // nothing to scroll
    }

    #[test]
    fn live_dots_cycle() {
        assert_eq!(format_live_dots("thinking", 2), "thinking...");
        assert_eq!(
            format_live_dots("thinking", 3),
            format_live_dots("thinking", 0)
        );
    }
}

/// One wrapped line per fact (or desk change); removed ones struck through.
fn fill_facts(list: &GtkBox, lines: &[(String, bool)]) {
    while let Some(child) = list.first_child() {
        list.remove(&child);
    }
    for (text, removed) in lines {
        let label = Label::builder()
            .label(text)
            .xalign(0.0)
            .wrap(true)
            .wrap_mode(gtk4::pango::WrapMode::WordChar)
            .max_width_chars(34)
            .build();
        label.add_css_class("memory-fact");
        if *removed {
            label.add_css_class("dropped");
        }
        list.append(&label);
    }
}

/// The `memory_undo` messages a pill's Undo sends: one naming exactly its commits, or
/// (without commit ids, or for "Undo earlier") one plain undo per step.
fn undo_what(burst: &MemoryBurst) -> Vec<Vec<String>> {
    match burst.undo_commits() {
        Some(commits) => vec![commits],
        None => vec![Vec::new(); burst.undo_count()],
    }
}
