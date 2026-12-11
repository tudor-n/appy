//! The desk card: to-do list, projects list, or one project with tabs, overview first,
//! and a back button to the projects (one card that switches views). It pops out of Appy like the weather and music cards, but stays up
//! until the backend closes it, and a new card replaces its content in place.
//!
//! Also the desk pills' bursts (`DeskBurst`), which chat.rs draws like memory pills.

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::rc::Rc;
use std::time::{Duration, Instant};

use gtk4::prelude::*;
use gtk4::{
    Align, Box as GtkBox, Button, Label, Orientation, PolicyType, Revealer,
    RevealerTransitionType, ScrolledWindow, SizeGroup, SizeGroupMode, Stack,
    StackTransitionType, Widget, glib,
};

use crate::card::CardShell;
use crate::protocol::{ClientEvent, DeskCard, DeskKind, DeskPart, DeskView};

/// A ticked row can be clicked again to un-tick it for this long; then it fades out.
pub const UNDO_WINDOW: Duration = Duration::from_millis(1500);
/// Desk changes this close together share one pill in the chat.
pub const BURST_WINDOW: Duration = Duration::from_secs(4);
/// The to-do and projects views' width, and the project view's (spec lines need room).
const LIST_WIDTH: i32 = 240;
const PROJECT_WIDTH: i32 = 320;
/// The body scrolls past these: the project view ends up about 420 px tall with its
/// header and tabs; a long projects list scrolls too. The to-do list shows about eight
/// rows, the last one cut in half so it reads as "there's more: scroll".
const PROJECT_BODY_MAX: i32 = 340;
const LIST_BODY_MAX: i32 = 360;
const AGENDA_BODY_MAX: i32 = 196;
/// How long a ticked row takes to fade out (matches `.desk-row.fading` in style.css).
const FADE: Duration = Duration::from_millis(300);
/// A row that a refresh adds unfolds in this long (and fades in, style.css `.desk-entry`);
/// one it takes away folds the same way as a ticked row (`FOLD_MS`).
const ENTRY_MS: u32 = 220;
/// A faded row then folds away (its height eases to nothing), in ms.
const FOLD_MS: u32 = 220;
/// A new view or tab crossfades in while the body's height eases to the new one, in ms
/// (the bubbles' and chat's timing).
const SWAP_MS: u32 = 220;
/// A hovered row unfolds to its full text (and folds back), in ms.
const UNFOLD_MS: u32 = 180;
/// How much of the way to its new width the card goes each frame (list ↔ project view);
/// the same exponential ease the cards move with.
const WIDTH_EASE: f64 = 0.28;
const TABS: [(DeskPart, &str); 5] = [
    (DeskPart::Overview, "overview"),
    (DeskPart::Spec, "spec"),
    (DeskPart::Tasks, "tasks"),
    (DeskPart::Journal, "journal"),
    (DeskPart::Notes, "notes"),
];

/// One row of the to-do list (or a project's tasks tab).
#[derive(Debug, Clone, PartialEq)]
pub enum RowModel {
    Item {
        id: String,
        text: String,
        /// Due/remind label ("Fri", "10:00"), maybe empty.
        label: String,
        /// High priority: a `!` after the label.
        high: bool,
        /// The label is drawn in the warning colour.
        overdue: bool,
        /// A reminder due today: the label is drawn in the accent colour.
        accent: bool,
        /// The project's title, only when the list mixes projects.
        project: Option<String>,
    },
    /// "+ N more": items the card has no room for.
    More(u32),
}

/// The to-do rows of an agenda card (or a project's tasks tab, or the next tasks on its
/// overview); none for other views. Every item sent is drawn (the body scrolls), then
/// "+ N more" for the ones the backend left out.
pub fn rows(card: &DeskCard) -> Vec<RowModel> {
    match (card.view, card.part) {
        (DeskView::Agenda | DeskView::Unknown, _) => {}
        (DeskView::Project, DeskPart::Tasks | DeskPart::Overview) => {}
        _ => return Vec::new(),
    }
    let first = card.items.first().map(|i| &i.project);
    let mixed = card.items.iter().any(|i| Some(&i.project) != first);
    let mut rows: Vec<RowModel> = card
        .items
        .iter()
        .map(|i| RowModel::Item {
            id: i.id.clone(),
            text: i.text.clone(),
            label: i.label.clone(),
            high: i.prio == "high",
            overdue: i.overdue,
            accent: i.kind == "reminder" && !i.overdue && (i.label == "today" || is_clock(&i.label)),
            project: i.project.clone().filter(|_| mixed),
        })
        .collect();
    if card.more > 0 {
        rows.push(RowModel::More(card.more));
    }
    rows
}

/// Days since 1970-01-01 of a YYYY-MM-DD date (the civil-from-days algorithm, inverted).
fn day_number(date: &str) -> Option<i64> {
    let mut parts = date.splitn(3, '-').map(|p| p.parse::<i64>().ok());
    let (y, m, d) = (parts.next()??, parts.next()??, parts.next()??);
    if !(1..=12).contains(&m) || !(1..=31).contains(&d) {
        return None;
    }
    let y = if m <= 2 { y - 1 } else { y };
    let era = y.div_euclid(400);
    let yoe = y - era * 400;
    let doy = (153 * ((m + 9) % 12) + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    Some(era * 146_097 + doe - 719_468)
}

/// How long ago `changed` (YYYY-MM-DD) was, from `today`: "today", "2d", "3w", "4mo".
pub fn age(changed: &str, today: &str) -> String {
    let (Some(then), Some(now)) = (day_number(changed), day_number(today)) else {
        return String::new();
    };
    match now - then {
        ..=0 => "today".into(),
        d @ 1..=6 => format!("{d}d"),
        d @ 7..=59 => format!("{}w", d / 7),
        d @ 60..=364 => format!("{}mo", d / 30),
        d => format!("{}y", d / 365),
    }
}

/// A project row's right side: "3 open · 2d" ("—" for no open items).
pub fn project_meta(open: u32, changed: &str, today: &str) -> String {
    let open = if open == 0 { "—".to_string() } else { format!("{open} open") };
    match age(changed, today) {
        ago if ago.is_empty() => open,
        ago => format!("{open} · {ago}"),
    }
}

/// The overview's status line: "3 open · changed 2d ago" ("Nothing open", "changed today").
pub fn overview_status(open: u32, changed: &str, today: &str) -> String {
    let open = if open == 0 { "Nothing open".to_string() } else { format!("{open} open") };
    match age(changed, today) {
        ago if ago.is_empty() => open,
        ago if ago == "today" => format!("{open} · changed today"),
        ago => format!("{open} · changed {ago} ago"),
    }
}

/// "10:00": the label of something due today at a time.
fn is_clock(label: &str) -> bool {
    let b = label.as_bytes();
    b.len() == 5 && b[2] == b':' && [0, 1, 3, 4].iter().all(|&i| b[i].is_ascii_digit())
}

impl RowModel {
    pub fn id(&self) -> Option<&str> {
        match self {
            RowModel::Item { id, .. } => Some(id),
            RowModel::More(_) => None,
        }
    }
}

/// What a click on a to-do row does.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Click {
    Done,
    Undone,
}

/// A ticked row: when, and where it was drawn (so it can stay there until it fades).
#[derive(Debug, Clone)]
struct Struck {
    at: Instant,
    index: usize,
    row: RowModel,
}

/// The card's ticked rows, kept across re-sent cards. A first click strikes a row (send
/// `desk_done`), a second one within `UNDO_WINDOW` un-strikes it (`desk_undone`); after
/// that it fades out and takes no more clicks.
///
/// The backend re-sends the card as soon as the Mac has ticked the item, which is well
/// inside the window, so `draw` keeps rows in their window struck: still struck if the
/// new card has them, put back where they were if it doesn't. Everything else comes
/// from the new card.
#[derive(Debug, Default)]
pub struct Ticked {
    /// Which list the ticks are on (`list_key`): a card showing another one starts afresh.
    list: Option<String>,
    rows: HashMap<String, Struck>,
}

/// The to-do list a card shows (an agenda, a project's tasks or its next ones), if any.
fn list_key(card: &DeskCard) -> Option<String> {
    match (card.view, card.part) {
        (DeskView::Agenda | DeskView::Unknown, _) => Some(format!("agenda:{}", card.title)),
        (DeskView::Project, DeskPart::Tasks) => Some(format!("tasks:{}", card.slug)),
        (DeskView::Project, DeskPart::Overview) => Some(format!("overview:{}", card.slug)),
        _ => None,
    }
}

impl Ticked {
    /// A click on `row`, drawn at `index`: what to send, if anything.
    pub fn click(&mut self, row: &RowModel, index: usize, now: Instant) -> Option<Click> {
        let id = row.id()?;
        match self.rows.get(id) {
            None => {
                let struck = Struck { at: now, index, row: row.clone() };
                self.rows.insert(id.to_string(), struck);
                Some(Click::Done)
            }
            Some(_) if self.should_fade(id, now) => None,
            Some(_) => {
                self.rows.remove(id);
                Some(Click::Undone)
            }
        }
    }

    /// Struck long enough ago that it's on its way out.
    pub fn should_fade(&self, id: &str, now: Instant) -> bool {
        self.rows
            .get(id)
            .is_some_and(|s| now.saturating_duration_since(s.at) >= UNDO_WINDOW)
    }

    /// Drop every tick (a desk action failed: the backend re-sends the card as it is).
    pub fn forget(&mut self) {
        self.rows.clear();
    }

    /// The rows to draw for `card`, each with when it was struck (None: it isn't).
    pub fn draw(&mut self, card: &DeskCard, now: Instant) -> Vec<(RowModel, Option<Instant>)> {
        let list = list_key(card);
        if list != self.list {
            self.rows.clear();
            self.list = list;
        }
        self.rows
            .retain(|_, s| now.saturating_duration_since(s.at) < UNDO_WINDOW);
        let mut drawn: Vec<(RowModel, Option<Instant>)> = rows(card)
            .into_iter()
            .map(|r| {
                let at = r.id().and_then(|id| self.rows.get(id)).map(|s| s.at);
                (r, at)
            })
            .collect();
        let mut gone: Vec<&Struck> = self
            .rows
            .iter()
            .filter(|(id, _)| !drawn.iter().any(|(r, _)| r.id() == Some(id.as_str())))
            .map(|(_, s)| s)
            .collect();
        gone.sort_by_key(|s| s.index);
        for s in gone {
            // back where it was, among the items (the "+ N more" row stays last)
            let items = drawn.iter().take_while(|(r, _)| r.id().is_some()).count();
            drawn.insert(s.index.min(items), (s.row.clone(), Some(s.at)));
        }
        drawn
    }
}

/// One desk change as a pill gets it (a `desk_committed` message).
#[derive(Debug, Clone, PartialEq)]
pub struct DeskChange {
    pub kind: DeskKind,
    /// What changed: "task", "reminder", "note", "journal", "spec", "project" (or "").
    pub what: String,
    /// The pill's unfolded line for it ("Fifi: buy tape"); "" falls back to `summary`.
    pub detail: String,
    /// The title of a project this change made, or "".
    pub new_project: String,
    pub summary: String,
    pub commit: String,
}

/// One pill's worth of desk changes: its title counts them ("Filed 2 tasks", "Marked a
/// task done · created a project"), like the memory pills; hovering lists each one.
#[derive(Debug, Clone)]
pub struct DeskBurst {
    /// A burst of undos (they never mix with changes).
    undo: bool,
    /// Every change was of a kind this UI doesn't know (no Undo for those).
    unknown: bool,
    /// (kind, what, how many), in the order they first came.
    groups: Vec<(DeskKind, String, usize)>,
    new_projects: usize,
    lines: Vec<(String, bool)>,
    /// Each change's commit ("" when the backend sent none).
    commits: Vec<String>,
    /// Set once the pill's Undo was clicked: nothing joins it after that.
    closed: Rc<Cell<bool>>,
    last: Instant,
}

/// "a task" / "2 tasks" (and "an item", "a journal entry").
fn counted(what: &str, n: usize) -> String {
    let (one, many) = match what {
        "task" => ("task", "tasks"),
        "reminder" => ("reminder", "reminders"),
        "note" => ("note", "notes"),
        "journal" => ("journal entry", "journal entries"),
        "spec" => ("spec", "specs"),
        "project" => ("project", "projects"),
        "change" => ("desk change", "desk changes"),
        _ => ("item", "items"),
    };
    match n {
        1 if one.starts_with(['a', 'e', 'i', 'o', 'u']) => format!("an {one}"),
        1 => format!("a {one}"),
        _ => format!("{n} {many}"),
    }
}

/// "Filed 2 tasks", "Marked a task done", "Renamed a project".
fn phrase(kind: DeskKind, what: &str, n: usize) -> String {
    match (kind, what) {
        (DeskKind::Add, "task") => format!("Filed {}", counted(what, n)),
        (DeskKind::Add, "reminder") => format!("Set {}", counted(what, n)),
        (DeskKind::Add, "journal") => format!("Wrote {}", counted(what, n)),
        (DeskKind::Add, "spec") => format!("Updated {}", counted(what, n)),
        (DeskKind::Add, _) => format!("Added {}", counted(what, n)),
        (DeskKind::Done, _) => format!("Marked {} done", counted(what, n)),
        (DeskKind::Undone, _) => format!("Reopened {}", counted(what, n)),
        (DeskKind::Change, "project") => format!("Renamed {}", counted(what, n)),
        (DeskKind::Change, _) => format!("Changed {}", counted(what, n)),
        (DeskKind::Delete, "spec") if n == 1 => "Removed a spec line".to_string(),
        (DeskKind::Delete, "spec") => format!("Removed {n} spec lines"),
        (DeskKind::Delete, _) => format!("Deleted {}", counted(what, n)),
        (DeskKind::Undo, _) => format!("Undid {}", counted("change", n)),
        (DeskKind::Other, _) => format!("Made {}", counted("change", n)),
    }
}

fn lower_first(text: &str) -> String {
    let mut chars = text.chars();
    match chars.next() {
        Some(c) => c.to_lowercase().chain(chars).collect(),
        None => String::new(),
    }
}

impl DeskBurst {
    pub fn new(change: &DeskChange, now: Instant) -> Self {
        let mut burst = Self {
            undo: change.kind == DeskKind::Undo,
            unknown: true,
            groups: Vec::new(),
            new_projects: 0,
            lines: Vec::new(),
            commits: Vec::new(),
            closed: Rc::new(Cell::new(false)),
            last: now,
        };
        burst.add(change, now);
        burst
    }

    /// Whether a change arriving `now` joins this pill.
    pub fn accepts(&self, kind: DeskKind, now: Instant) -> bool {
        (kind == DeskKind::Undo) == self.undo
            && !self.closed.get()
            && now.saturating_duration_since(self.last) <= BURST_WINDOW
    }

    pub fn add(&mut self, change: &DeskChange, now: Instant) {
        let what = if matches!(change.kind, DeskKind::Undo | DeskKind::Other) {
            String::new()
        } else {
            change.what.clone()
        };
        match self.groups.iter_mut().find(|(k, w, _)| *k == change.kind && *w == what) {
            Some(group) => group.2 += 1,
            None => self.groups.push((change.kind, what, 1)),
        }
        let detail = if change.detail.is_empty() { &change.summary } else { &change.detail };
        let struck = matches!(change.kind, DeskKind::Done | DeskKind::Delete);
        self.lines.push((detail.clone(), struck));
        if !change.new_project.is_empty() {
            self.new_projects += 1;
            self.lines.push((format!("New project: {}", change.new_project), false));
        }
        self.commits.push(change.commit.clone());
        self.unknown &= change.kind == DeskKind::Other;
        self.last = now;
    }

    /// "Filed 2 tasks", "Added a note · created a project", or past two kinds of change
    /// the first and a count ("Added a note · 3 more changes").
    pub fn title(&self) -> String {
        let mut parts: Vec<String> =
            self.groups.iter().map(|(kind, what, n)| phrase(*kind, what, *n)).collect();
        if self.new_projects > 0 {
            parts.push(match self.new_projects {
                1 => "Created a project".to_string(),
                n => format!("Created {n} projects"),
            });
        }
        if parts.len() > 2 {
            let rest = self.commits.len() - self.groups[0].2;
            let more = if rest == 1 { "1 more change".into() } else { format!("{rest} more changes") };
            return format!("{} · {more}", parts[0]);
        }
        let mut parts = parts.into_iter();
        let first = parts.next().unwrap_or_default();
        parts.fold(first, |title, part| format!("{title} · {}", lower_first(&part)))
    }

    /// What the pill unfolds into: each change (a ticked-off or deleted one struck
    /// through), and any project it made.
    pub fn lines(&self) -> Vec<(String, bool)> {
        self.lines.clone()
    }

    /// The `desk_undo`s the Undo button sends: one naming exactly the pill's commits
    /// (newest first), or one plain undo per change when a commit is missing. An "Undid"
    /// pill's "Undo earlier" is one plain step further back.
    pub fn undo_what(&self) -> Vec<Vec<String>> {
        if self.undo {
            return vec![Vec::new()];
        }
        if self.commits.iter().any(|c| c.is_empty()) {
            return vec![Vec::new(); self.commits.len()];
        }
        vec![self.commits.iter().rev().cloned().collect()]
    }

    /// Shared with the Undo button: set it to stop the pill taking more changes.
    pub fn close_handle(&self) -> Rc<Cell<bool>> {
        self.closed.clone()
    }

    pub fn undo_label(&self) -> Option<&'static str> {
        if self.undo {
            Some("Undo earlier")
        } else if self.unknown {
            None
        } else {
            Some("Undo")
        }
    }
}

type SendFn = dyn Fn(ClientEvent);

/// The desk card's widgets. `set` redraws it for a new `DeskCard`; clicks go out through
/// the function given to `set_on_send`.
pub struct DeskCardUi {
    pub shell: CardShell,
    /// Whether the pointer is on the card (it holds still then: see `layout::desk_target`).
    pub hovered: Rc<Cell<bool>>,
    inner: Rc<Inner>,
}

struct Inner {
    /// The project view's way back to the projects list.
    back: Button,
    title: Label,
    count: Label,
    tabs: GtkBox,
    scrolled: ScrolledWindow,
    /// The body: each view or tab is a page, crossfaded in (see `SWAP_MS`).
    pages: Stack,
    /// What the body shows (view, part, project), to crossfade only when that changes.
    shown: RefCell<Option<(DeskView, DeskPart, String)>>,
    page_serial: Cell<u32>,
    /// The width the card is easing to, and whether that's under way (`WIDTH_EASE`).
    width_to: Rc<Cell<i32>>,
    widening: Rc<Cell<bool>>,
    on_send: RefCell<Option<Rc<SendFn>>>,
    ticked: Rc<RefCell<Ticked>>,
}

impl DeskCardUi {
    pub fn new() -> Self {
        let title = Label::builder()
            .xalign(0.0)
            .hexpand(true)
            .ellipsize(gtk4::pango::EllipsizeMode::End)
            .build();
        title.add_css_class("desk-title");
        let count = Label::new(None);
        count.add_css_class("desk-count");
        let back = Button::with_label("‹");
        back.add_css_class("desk-back");
        back.set_focus_on_click(false);
        back.set_valign(Align::Center);
        back.set_tooltip_text(Some("All projects"));
        back.set_cursor_from_name(Some("pointer"));
        back.set_visible(false);
        let header = GtkBox::new(Orientation::Horizontal, 6);
        header.add_css_class("desk-header");
        header.append(&back);
        header.append(&title);
        header.append(&count);

        let tabs = GtkBox::new(Orientation::Horizontal, 2);
        tabs.add_css_class("desk-tabs");
        tabs.set_visible(false);

        let scrolled = ScrolledWindow::builder()
            .hscrollbar_policy(PolicyType::Never)
            .vscrollbar_policy(PolicyType::Automatic)
            // a real scrollbar beside the rows (only when they overflow), not one drawn
            // over their labels
            .overlay_scrolling(false)
            .propagate_natural_height(true)
            .max_content_height(LIST_BODY_MAX)
            .build();
        let pages = Stack::builder()
            .transition_type(StackTransitionType::Crossfade)
            .transition_duration(SWAP_MS)
            .interpolate_size(true)
            .vhomogeneous(false)
            .hhomogeneous(false)
            .build();
        // Once a crossfade is over, the page it left is dropped
        pages.connect_transition_running_notify(|pages| {
            if !pages.is_transition_running() {
                drop_hidden_pages(pages);
            }
        });
        scrolled.set_child(Some(&pages));

        let shell = CardShell::with_size(LIST_WIDTH, -1);
        shell.root.add_css_class("desk-card");
        shell.root.append(&header);
        shell.root.append(&tabs);
        shell.root.append(&scrolled);

        let hovered = Rc::new(Cell::new(false));
        let motion = gtk4::EventControllerMotion::new();
        let h = hovered.clone();
        motion.connect_enter(move |_, _, _| h.set(true));
        let h = hovered.clone();
        motion.connect_leave(move |_| h.set(false));
        shell.root.add_controller(motion);

        let inner = Rc::new(Inner {
                back,
                title,
                count,
                tabs,
                scrolled,
                pages,
                shown: RefCell::new(None),
                page_serial: Cell::new(0),
                width_to: Rc::new(Cell::new(LIST_WIDTH)),
                widening: Rc::new(Cell::new(false)),
                on_send: RefCell::new(None),
                ticked: Rc::new(RefCell::new(Ticked::default())),
            });
        // The sender is set after this (`set_on_send`): look it up at click time
        let weak = Rc::downgrade(&inner);
        inner.back.connect_clicked(move |_| {
            let send = weak.upgrade().and_then(|inner| inner.on_send.borrow().clone());
            if let Some(send) = send {
                send(ClientEvent::DeskProjects);
            }
        });
        Self { shell, hovered, inner }
    }

    /// Where clicks go (the App sends them to the backend).
    pub fn set_on_send(&self, f: impl Fn(ClientEvent) + 'static) {
        *self.inner.on_send.borrow_mut() = Some(Rc::new(f));
    }

    fn sender(&self) -> Rc<SendFn> {
        self.inner
            .on_send
            .borrow()
            .clone()
            .unwrap_or_else(|| Rc::new(|_| {}))
    }

    /// A desk action failed: forget the ticks, so the rows come back un-struck when the
    /// backend re-sends the card.
    pub fn forget_ticks(&self) {
        self.inner.ticked.borrow_mut().forget();
    }

    /// Show `card`, replacing whatever the card showed, except for rows ticked in the
    /// last `UNDO_WINDOW` (see `Ticked`).
    pub fn set(&self, card: &DeskCard) {
        let inner = &self.inner;
        let project = card.view == DeskView::Project;
        // On screen, everything eases into the new view; popping in, it's just set
        let animate = self.shell.is_present();
        self.ease_width(if project { PROJECT_WIDTH } else { LIST_WIDTH }, animate);
        inner.scrolled.set_max_content_height(match card.view {
            DeskView::Project => PROJECT_BODY_MAX,
            DeskView::Projects => LIST_BODY_MAX,
            DeskView::Agenda | DeskView::Unknown => AGENDA_BODY_MAX,
        });
        inner.back.set_visible(project);

        let (title, count) = match card.view {
            DeskView::Projects => ("Projects", Some(card.projects.len() as u32)),
            DeskView::Project => (or(&card.title, &card.slug), None),
            DeskView::Agenda | DeskView::Unknown => (
                or(&card.title, "To do"),
                Some(card.items.len() as u32 + card.more),
            ),
        };
        inner.title.set_text(&title.to_uppercase());
        inner.count.set_text(&count.map_or(String::new(), |n| n.to_string()));
        inner.count.set_visible(count.is_some());

        clear(&inner.tabs);
        inner.tabs.set_visible(project);
        if project {
            // General isn't a project: it has tasks and notes, no overview, spec or journal
            let general = card.slug == "general";
            for (part, name) in TABS {
                if general && !matches!(part, DeskPart::Tasks | DeskPart::Notes) {
                    continue;
                }
                inner.tabs.append(&self.tab(&card.slug, part, name, part == card.part));
            }
        }

        let body = GtkBox::new(Orientation::Vertical, 2);
        body.add_css_class("desk-body");
        match (card.view, card.part) {
            (DeskView::Projects, _) => self.fill_projects(&body, card),
            (DeskView::Project, DeskPart::Overview) => self.fill_overview(&body, card),
            (DeskView::Project, DeskPart::Spec) => fill_spec(&body, card),
            (DeskView::Project, DeskPart::Journal) => fill_journal(&body, card),
            (DeskView::Project, DeskPart::Notes) => fill_notes(&body, card),
            _ => self.fill_rows(&body, card),
        }
        if body.first_child().is_none() {
            entry(&body, "empty", &dim_label("Nothing here yet."));
        }
        let key = (card.view, card.part, card.slug.clone());
        let moved = inner.shown.replace(Some(key.clone())) != Some(key);
        let serial = inner.page_serial.get().wrapping_add(1);
        inner.page_serial.set(serial);
        let name = format!("page{serial}");
        inner.pages.add_named(&body, Some(&name));
        if animate && moved {
            inner.pages.set_visible_child_full(&name, StackTransitionType::Crossfade);
            if !inner.pages.is_transition_running() {
                // GTK skipped it (animations off, or not mapped yet): no notify will come
                drop_hidden_pages(&inner.pages);
            }
        } else {
            // the same view again (a refresh): swapped in place, and on screen its new
            // rows unfold and the gone ones fold away (they move over from the old page)
            let old = inner.pages.visible_child().and_downcast::<GtkBox>();
            if let (true, Some(old)) = (animate, old) {
                carry_over(&old, &body);
            }
            inner.pages.set_visible_child_full(&name, StackTransitionType::None);
            drop_hidden_pages(&inner.pages);
        }
    }

    /// Ease the card to `width` (or set it, when it isn't on screen).
    fn ease_width(&self, width: i32, animate: bool) {
        let inner = &self.inner;
        inner.width_to.set(width);
        if !animate {
            self.shell.root.set_size_request(width, -1);
            return;
        }
        if inner.widening.replace(true) {
            return; // the running ease picks up the new width
        }
        let (to, widening) = (inner.width_to.clone(), inner.widening.clone());
        self.shell.root.add_tick_callback(move |root, _| {
            let (now, target) = (root.width_request(), to.get());
            let next = ease_step(now, target, WIDTH_EASE);
            root.set_size_request(next, -1);
            if next == target {
                widening.set(false);
                glib::ControlFlow::Break
            } else {
                glib::ControlFlow::Continue
            }
        });
    }

    fn tab(&self, slug: &str, part: DeskPart, name: &str, current: bool) -> Button {
        let tab = Button::with_label(name);
        tab.set_widget_name(name);
        tab.add_css_class("desk-tab");
        tab.set_focus_on_click(false);
        if current {
            mark_tab(&tab, true);
        }
        // every tab: after a click lights another one, this one must work again
        {
            let (send, slug) = (self.sender(), slug.to_string());
            tab.connect_clicked(move |tab| {
                if tab.has_css_class("current") {
                    return; // already asked for: its content is on the way
                }
                // Lit at once: the content follows when the backend sends it
                let mut sibling = tab.parent().and_then(|p| p.first_child());
                while let Some(other) = sibling {
                    if let Ok(other) = other.clone().downcast::<Button>() {
                        mark_tab(&other, false);
                    }
                    sibling = other.next_sibling();
                }
                mark_tab(tab, true);
                send(ClientEvent::DeskOpen { slug: slug.clone(), part: Some(part) })
            });
        }
        tab
    }

    /// The to-do list (or a project's tasks): click a row to tick it.
    fn fill_rows(&self, body: &GtkBox, card: &DeskCard) {
        let drawn = self.inner.ticked.borrow_mut().draw(card, Instant::now());
        for (index, (model, struck_at)) in drawn.into_iter().enumerate() {
            let RowModel::Item { id, text, label, high, overdue, accent, project } = &model else {
                if let RowModel::More(n) = model {
                    let more = dim_label(&format!("+ {n} more"));
                    more.set_xalign(1.0);
                    more.add_css_class("desk-more");
                    entry(body, "more", &more);
                }
                continue;
            };
            let row = GtkBox::new(Orientation::Horizontal, 6);
            let mark = Label::new(Some("○"));
            mark.add_css_class("desk-mark");
            let (text_pages, short) = unfolding(text);
            row.append(&mark);
            row.append(&text_pages);
            if let Some(project) = project {
                let project = dim_label(project);
                project.set_ellipsize(gtk4::pango::EllipsizeMode::End);
                project.set_max_width_chars(10);
                row.append(&project);
            }
            if !label.is_empty() {
                let label = Label::new(Some(label));
                label.add_css_class("desk-label");
                if *overdue {
                    label.add_css_class("overdue");
                } else if *accent {
                    label.add_css_class("accent");
                }
                row.append(&label);
            }
            if *high {
                let bang = Label::new(Some("!"));
                bang.add_css_class("desk-bang");
                row.append(&bang);
            }
            let button = row_button(&row);
            unfold_on_hover(&button, &text_pages, &short);
            if let Some(at) = struck_at {
                strike(&button, &mark, true);
                fade_later(&button, &self.inner.ticked, id, at);
            }
            self.tick_on_click(&button, &mark, model.clone(), index);
            // held in a revealer so a faded row folds away instead of vanishing
            entry(body, &format!("item:{id}"), &button);
        }
    }

    /// Strike the row and send `desk_done`; a second click before it fades sends
    /// `desk_undone`. After `UNDO_WINDOW` it fades out.
    fn tick_on_click(&self, button: &Button, mark: &Label, row: RowModel, index: usize) {
        let (ticked, send, mark) = (self.inner.ticked.clone(), self.sender(), mark.clone());
        button.connect_clicked(move |button| {
            let now = Instant::now();
            let click = ticked.borrow_mut().click(&row, index, now);
            let id = row.id().unwrap_or_default().to_string();
            match click {
                Some(Click::Done) => {
                    strike(button, &mark, true);
                    fade_later(button, &ticked, &id, now);
                    send(ClientEvent::DeskDone { id });
                }
                Some(Click::Undone) => {
                    strike(button, &mark, false);
                    send(ClientEvent::DeskUndone { id });
                }
                None => {}
            }
        });
    }

    /// One row per project: click it to open that project.
    fn fill_projects(&self, body: &GtkBox, card: &DeskCard) {
        let today = today();
        for p in &card.projects {
            let row = GtkBox::new(Orientation::Horizontal, 8);
            let title = Label::builder()
                .label(or(&p.title, &p.slug))
                .xalign(0.0)
                .hexpand(true)
                .ellipsize(gtk4::pango::EllipsizeMode::End)
                .build();
            title.add_css_class("desk-text");
            row.append(&title);
            row.append(&dim_label(&project_meta(p.open, &p.changed, &today)));
            let button = row_button(&row);
            let (send, slug) = (self.sender(), p.slug.clone());
            button.connect_clicked(move |_| {
                send(ClientEvent::DeskOpen { slug: slug.clone(), part: None })
            });
            entry(body, &format!("project:{}", p.slug), &button);
        }
    }

    /// What the project is and does (its spec's about line), a few spec facts, how it
    /// stands, the next tasks (tickable, like the to-do list) and the latest journal day.
    fn fill_overview(&self, body: &GtkBox, card: &DeskCard) {
        if card.about.is_empty() {
            let none = wrapped("No description yet. Tell Appy what it's for.");
            none.add_css_class("desk-dim");
            entry(body, "about:", &none);
        } else {
            let about = wrapped(&card.about);
            about.add_css_class("desk-about");
            entry(body, &format!("about:{}", card.about), &about);
        }
        let keys = SizeGroup::new(SizeGroupMode::Horizontal);
        for line in card.sections.iter().flat_map(|s| &s.lines) {
            let row = if line.key.is_empty() {
                key_row(None, &format!("• {}", line.value), &keys)
            } else {
                key_row(Some(&line.key), &line.value, &keys)
            };
            entry(body, &format!("spec:{}:{}", line.key, line.value), &row);
        }
        let status = dim_label(&overview_status(card.open, &card.changed, &today()));
        status.set_xalign(0.0);
        status.add_css_class("desk-status");
        entry(body, &format!("status:{}", status.text()), &status);
        if !card.items.is_empty() {
            entry(body, "heading:next", &heading("Next up"));
            self.fill_rows(body, card);
        }
        for day in card.days.iter().take(1) {
            entry(body, &format!("day:{}", day.date), &heading(&format!("Latest · {}", day.date)));
            for text in &day.entries {
                entry(body, &format!("entry:{}:{text}", day.date), &wrapped(&format!("– {text}")));
            }
        }
    }
}

/// Today as YYYY-MM-DD, local time ("" if the clock can't say).
fn today() -> String {
    glib::DateTime::now_local()
        .ok()
        .and_then(|d| d.format("%Y-%m-%d").ok())
        .map(|d| d.to_string())
        .unwrap_or_default()
}

/// The spec by section, as `key  value` lines (a plain bullet without a key); one entry
/// per line, so a changed line folds out and its new value unfolds in.
fn fill_spec(body: &GtkBox, card: &DeskCard) {
    let keys = SizeGroup::new(SizeGroupMode::Horizontal); // the key column lines up
    for section in &card.sections {
        if !section.name.is_empty() {
            entry(body, &format!("section:{}", section.name), &heading(&section.name));
        }
        for line in &section.lines {
            let row = if line.key.is_empty() {
                key_row(None, &format!("• {}", line.value), &keys)
            } else {
                key_row(Some(&line.key), &line.value, &keys)
            };
            entry(body, &format!("spec:{}:{}", line.key, line.value), &row);
        }
    }
}

/// The journal, newest day first (as sent).
fn fill_journal(body: &GtkBox, card: &DeskCard) {
    for day in &card.days {
        entry(body, &format!("day:{}", day.date), &heading(&day.date));
        for text in &day.entries {
            entry(body, &format!("entry:{}:{text}", day.date), &wrapped(&format!("– {text}")));
        }
    }
}

/// Dated notes.
fn fill_notes(body: &GtkBox, card: &DeskCard) {
    let keys = SizeGroup::new(SizeGroupMode::Horizontal);
    for line in &card.lines {
        let row = key_row(Some(&line.date), &line.text, &keys);
        entry(body, &format!("note:{}:{}", line.date, line.text), &row);
    }
}

/// One `key  value` line; the keys of a list share `keys`, so their column lines up.
fn key_row(key: Option<&str>, value: &str, keys: &SizeGroup) -> GtkBox {
    let row = GtkBox::new(Orientation::Horizontal, 10);
    row.add_css_class("desk-lines");
    if let Some(key) = key {
        let key = key_label(key);
        keys.add_widget(&key);
        row.append(&key);
    }
    row.append(&wrapped(value));
    row
}

/// Append `child` to the card body as an entry: held in a revealer named `key`, so a
/// refresh can tell which entries are new and which are gone (see `carry_over`).
fn entry(body: &GtkBox, key: &str, child: &impl IsA<Widget>) -> Revealer {
    let holder = Revealer::builder()
        .transition_type(RevealerTransitionType::SlideDown)
        .transition_duration(ENTRY_MS)
        .reveal_child(true)
        .child(child)
        .build();
    holder.set_widget_name(key);
    holder.add_css_class("desk-entry");
    body.append(&holder);
    holder
}

/// Fold an entry away (a ticked row once it's faded, or one a refresh took away).
fn fold(holder: &Revealer) {
    holder.set_transition_type(RevealerTransitionType::SlideUp);
    holder.set_transition_duration(FOLD_MS);
    holder.set_sensitive(false);
    holder.add_css_class("leaving");
    holder.set_reveal_child(false);
}

/// Which entries a refresh adds (`entering`, by index in `new`) and takes away (`gone`,
/// by index in `old`). Keys are counted, so two identical lines are two entries.
fn entry_diff(old: &[String], new: &[String]) -> (Vec<usize>, Vec<usize>) {
    let mut left: HashMap<&str, usize> = HashMap::new();
    for key in old {
        *left.entry(key.as_str()).or_default() += 1;
    }
    let mut entering = Vec::new();
    for (i, key) in new.iter().enumerate() {
        match left.get_mut(key.as_str()) {
            Some(n) if *n > 0 => *n -= 1,
            _ => entering.push(i),
        }
    }
    let mut gone = Vec::new();
    for (i, key) in old.iter().enumerate().rev() {
        if let Some(n) = left.get_mut(key.as_str()).filter(|n| **n > 0) {
            *n -= 1;
            gone.push(i);
        }
    }
    gone.reverse();
    (entering, gone)
}

fn entries(body: &GtkBox) -> Vec<Revealer> {
    let mut out = Vec::new();
    let mut child = body.first_child();
    while let Some(widget) = child {
        child = widget.next_sibling();
        if let Ok(holder) = widget.downcast::<Revealer>() {
            out.push(holder);
        }
    }
    out
}

/// A refresh of the page `old` into `new`: entries only `new` has unfold in, and entries
/// only `old` had move over to where they were and fold away (then go).
fn carry_over(old: &GtkBox, new: &GtkBox) {
    let (was, now) = (entries(old), entries(new));
    let key = |h: &Revealer| h.widget_name().to_string();
    let (entering, gone) = entry_diff(
        &was.iter().map(key).collect::<Vec<_>>(),
        &now.iter().map(key).collect::<Vec<_>>(),
    );
    for i in entering {
        let holder = &now[i];
        holder.set_reveal_child(false); // not on screen yet: no animation for this one
        holder.add_css_class("entering");
        holder.add_tick_callback(|holder, _| {
            holder.set_reveal_child(true);
            holder.remove_css_class("entering");
            glib::ControlFlow::Break
        });
    }
    // each gone entry goes back after the one it followed (kept or gone itself)
    let mut after: Option<Widget> = None;
    let mut kept: HashMap<String, Vec<Revealer>> = HashMap::new();
    for holder in now.iter().rev() {
        kept.entry(key(holder)).or_default().push(holder.clone());
    }
    for (i, holder) in was.iter().enumerate() {
        if gone.contains(&i) {
            old.remove(holder);
            new.insert_child_after(holder, after.as_ref());
            if holder.reveals_child() {
                fold(holder);
            }
            let (leaving, page) = (holder.clone(), new.clone());
            glib::timeout_add_local_once(Duration::from_millis(FOLD_MS as u64 + 60), move || {
                if leaving.parent().as_ref() == Some(page.upcast_ref::<Widget>()) {
                    page.remove(&leaving);
                }
            });
            after = Some(holder.clone().upcast());
        } else {
            if let Some(same) = kept.get_mut(&key(holder)).and_then(|v| v.pop()) {
                after = Some(same.upcast());
            }
        }
    }
}

fn strike(row: &Button, mark: &Label, struck: bool) {
    if struck {
        row.add_css_class("struck");
    } else {
        row.remove_css_class("struck");
    }
    mark.set_text(if struck { "✓" } else { "○" });
}

/// Fade the row out once the tick struck at `at` is past its undo window (unless it was
/// un-ticked, or the card has been redrawn since: then this row is gone anyway).
fn fade_later(row: &Button, ticked: &Rc<RefCell<Ticked>>, id: &str, at: Instant) {
    let (row, ticked, id) = (row.clone(), ticked.clone(), id.to_string());
    // a little past the window, so the check below can't land early
    let wait = (at + UNDO_WINDOW).saturating_duration_since(Instant::now()) + Duration::from_millis(20);
    glib::timeout_add_local_once(wait, move || {
        if ticked.borrow().should_fade(&id, Instant::now()) {
            row.add_css_class("fading");
            glib::timeout_add_local_once(FADE, move || {
                match row.parent().and_downcast::<Revealer>() {
                    Some(holder) => fold(&holder),
                    None => row.set_visible(false),
                }
            });
        }
    });
}

/// A clickable row: a flat button around the row's labels.
fn row_button(row: &GtkBox) -> Button {
    let button = Button::builder().child(row).focus_on_click(false).build();
    button.add_css_class("desk-row");
    button.set_cursor_from_name(Some("pointer"));
    button
}

/// A tab shown as the current one (upper case) or not (its plain name).
fn mark_tab(tab: &Button, current: bool) {
    let name = tab.widget_name();
    if current {
        tab.add_css_class("current");
        tab.set_label(&name.to_uppercase());
    } else {
        tab.remove_css_class("current");
        tab.set_label(&name);
    }
}

/// A row's text: one line, cut short (the first page), or all of it wrapped to the card's
/// width (the second). Returns the pages and the short label.
fn unfolding(text: &str) -> (Stack, Label) {
    let short = Label::builder()
        .label(text)
        .xalign(0.0)
        .hexpand(true)
        .ellipsize(gtk4::pango::EllipsizeMode::End)
        .build();
    short.add_css_class("desk-text");
    let full = Label::builder()
        .label(text)
        .xalign(0.0)
        .hexpand(true)
        .wrap(true)
        .wrap_mode(gtk4::pango::WrapMode::WordChar)
        .max_width_chars(1) // the card's width decides, not the text
        .build();
    full.add_css_class("desk-text");
    let pages = Stack::builder()
        .transition_type(StackTransitionType::Crossfade)
        .transition_duration(UNFOLD_MS)
        .interpolate_size(true)
        .vhomogeneous(false)
        .hhomogeneous(false) // sized to the shown text: the row's labels keep their room
        .hexpand(true)
        .build();
    pages.add_named(&short, Some("short"));
    pages.add_named(&full, Some("full"));
    pages.set_visible_child_name("short");
    (pages, short)
}

/// Hovering the row unfolds its text when it's cut short; leaving folds it back.
fn unfold_on_hover(row: &Button, pages: &Stack, short: &Label) {
    let motion = gtk4::EventControllerMotion::new();
    let (p, s) = (pages.clone(), short.clone());
    motion.connect_enter(move |_, _, _| {
        if s.layout().is_ellipsized() {
            p.set_visible_child_name("full");
        }
    });
    let p = pages.clone();
    motion.connect_leave(move |_| p.set_visible_child_name("short"));
    row.add_controller(motion);
}

/// Drop every page but the one shown.
fn drop_hidden_pages(pages: &Stack) {
    let shown = pages.visible_child();
    let mut child = pages.first_child();
    while let Some(page) = child {
        child = page.next_sibling();
        if Some(&page) != shown.as_ref() {
            pages.remove(&page);
        }
    }
}

/// One frame of the width ease: a share of the way to `to`, at least a pixel, landing on it.
fn ease_step(now: i32, to: i32, share: f64) -> i32 {
    let gap = (to - now) as f64;
    if gap.abs() <= 1.0 {
        return to;
    }
    let step = (gap * share).round();
    let step = if step == 0.0 { gap.signum() } else { step };
    now + step as i32
}

fn or<'a>(text: &'a str, fallback: &'a str) -> &'a str {
    if text.is_empty() { fallback } else { text }
}

fn clear(container: &GtkBox) {
    while let Some(child) = container.first_child() {
        container.remove(&child);
    }
}

fn heading(text: &str) -> Label {
    let label = Label::builder().label(text).xalign(0.0).build();
    label.add_css_class("desk-section");
    label
}

fn key_label(text: &str) -> Label {
    let label = Label::builder()
        .label(text)
        .xalign(0.0)
        .valign(Align::Start)
        .ellipsize(gtk4::pango::EllipsizeMode::End)
        .max_width_chars(16)
        .build();
    label.add_css_class("desk-key");
    label
}

fn wrapped(text: &str) -> Label {
    let label = Label::builder()
        .label(text)
        .xalign(0.0)
        .hexpand(true)
        .wrap(true)
        .wrap_mode(gtk4::pango::WrapMode::WordChar)
        .max_width_chars(1) // the card's width decides, not the text
        .build();
    label.add_css_class("desk-value");
    label
}

fn dim_label(text: &str) -> Label {
    let label = Label::new(Some(text));
    label.add_css_class("desk-dim");
    label
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::protocol::DeskItem;

    fn item(id: &str, label: &str, prio: &str, project: Option<&str>) -> DeskItem {
        DeskItem {
            id: id.into(),
            text: format!("task {id}"),
            kind: if id.starts_with("r-") { "reminder" } else { "task" }.into(),
            label: label.into(),
            prio: prio.into(),
            overdue: false,
            project: project.map(String::from),
        }
    }

    fn agenda(items: Vec<DeskItem>, more: u32) -> DeskCard {
        let json = r#"{"view":"agenda","title":"TO DO"}"#;
        let mut card: DeskCard = serde_json::from_str(json).unwrap();
        card.items = items;
        card.more = more;
        card
    }

    fn row(r: &RowModel) -> (&str, &str, bool, Option<&str>) {
        match r {
            RowModel::Item { id, label, high, project, .. } => {
                (id.as_str(), label.as_str(), *high, project.as_deref())
            }
            RowModel::More(_) => panic!("not an item row"),
        }
    }

    #[test]
    fn desk_agenda_rows_have_labels_and_a_bang_for_high_prio() {
        let mut late = item("t-2", "Mon", "normal", None);
        late.overdue = true;
        let card = agenda(vec![item("t-1", "Fri", "high", None), late, item("t-3", "", "low", None)], 0);
        let rows = rows(&card);
        assert_eq!(rows.len(), 3);
        assert_eq!(row(&rows[0]), ("t-1", "Fri", true, None));
        assert_eq!(row(&rows[1]), ("t-2", "Mon", false, None));
        assert!(matches!(rows[1], RowModel::Item { overdue: true, .. }));
        assert!(matches!(rows[0], RowModel::Item { overdue: false, .. }));
        assert_eq!(row(&rows[2]), ("t-3", "", false, None));
        assert!(matches!(&rows[0], RowModel::Item { text, .. } if text == "task t-1"));
    }

    #[test]
    fn desk_rows_name_the_project_only_when_the_list_is_mixed() {
        let same = agenda(vec![item("t-1", "", "normal", Some("DUMMY")), item("t-2", "", "normal", Some("DUMMY"))], 0);
        assert!(rows(&same).iter().all(|r| row(r).3.is_none()));
        let mixed = agenda(vec![item("t-1", "", "normal", Some("DUMMY")), item("t-2", "", "normal", None)], 0);
        let rows = rows(&mixed);
        assert_eq!(row(&rows[0]).3, Some("DUMMY"));
        assert_eq!(row(&rows[1]).3, None);
    }

    #[test]
    fn desk_more_gives_a_more_row() {
        let card = agenda(vec![item("t-1", "", "normal", None)], 2);
        let rows = rows(&card);
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[1], RowModel::More(2));
        // none: no row
        assert_eq!(super::rows(&agenda(vec![item("t-1", "", "normal", None)], 0)).len(), 1);
    }

    #[test]
    fn desk_agenda_shows_every_row_it_is_sent() {
        let items = (0..20).map(|i| item(&format!("t-{i}"), "", "normal", None)).collect();
        let all = rows(&agenda(items, 0));
        assert_eq!(all.len(), 20);
        assert!(all.iter().all(|r| matches!(r, RowModel::Item { .. })));
        // past the backend's cap: "+ N more" for what it left out
        let items = (0..3).map(|i| item(&format!("t-{i}"), "", "normal", None)).collect();
        let capped = rows(&agenda(items, 5));
        assert_eq!((capped.len(), &capped[3]), (4, &RowModel::More(5)));
    }

    #[test]
    fn desk_overview_status() {
        assert_eq!(overview_status(3, "2026-12-01", "2026-12-03"), "3 open · changed 2d ago");
        assert_eq!(overview_status(0, "2026-12-03", "2026-12-03"), "Nothing open · changed today");
        assert_eq!(overview_status(1, "", "2026-12-03"), "1 open");
    }

    #[test]
    fn desk_overview_rows_are_its_next_tasks() {
        let json = r#"{"view":"project","slug":"dummy","title":"DUMMY","part":"overview",
            "about":"An arm","items":[{"id":"t-1","text":"a","label":"Fri","prio":"normal",
            "overdue":false,"project":null}],"more":2,"open":3}"#;
        let overview: DeskCard = serde_json::from_str(json).unwrap();
        let next = rows(&overview);
        assert_eq!(next.len(), 2);
        assert_eq!(row(&next[0]), ("t-1", "Fri", false, None));
        assert_eq!(next[1], RowModel::More(2));
        assert_eq!(list_key(&overview).as_deref(), Some("overview:dummy"));
    }

    #[test]
    fn desk_tasks_tab_rows_and_other_views_have_none() {
        let json = r#"{"view":"project","slug":"dummy","title":"DUMMY","part":"tasks","items":[
            {"id":"t-1","text":"a","label":"","prio":"high","overdue":false,"project":null}],"more":0}"#;
        let tasks: DeskCard = serde_json::from_str(json).unwrap();
        assert_eq!(rows(&tasks).len(), 1);
        assert_eq!(row(&rows(&tasks)[0]), ("t-1", "", true, None));
        let spec: DeskCard =
            serde_json::from_str(r#"{"view":"project","slug":"dummy","part":"spec","items":[]}"#).unwrap();
        assert!(rows(&spec).is_empty());
        let projects: DeskCard = serde_json::from_str(r#"{"view":"projects","projects":[]}"#).unwrap();
        assert!(rows(&projects).is_empty());
        // a view newer than this UI is drawn as the agenda
        let odd: DeskCard = serde_json::from_str(
            r#"{"view":"calendar","items":[{"id":"t-1","text":"a","label":"","prio":"normal","overdue":false}]}"#,
        )
        .unwrap();
        assert_eq!(rows(&odd).len(), 1);
    }

    #[test]
    fn desk_ages_read_like_the_sketch() {
        assert_eq!(age("2026-12-03", "2026-12-03"), "today");
        assert_eq!(age("2026-12-01", "2026-12-03"), "2d");
        assert_eq!(age("2026-11-26", "2026-12-03"), "1w");
        assert_eq!(age("2026-11-12", "2026-12-03"), "3w");
        assert_eq!(age("2026-08-01", "2026-12-03"), "4mo");
        assert_eq!(age("2024-12-01", "2026-12-03"), "2y");
        assert_eq!(age("2025-12-31", "2026-01-01"), "1d"); // across a year
        assert_eq!(age("", "2026-12-03"), "");
        assert_eq!(age("soon", "2026-12-03"), "");
    }

    #[test]
    fn desk_project_meta() {
        assert_eq!(project_meta(3, "2026-12-03", "2026-12-03"), "3 open · today");
        assert_eq!(project_meta(0, "2026-11-12", "2026-12-03"), "— · 3w");
        assert_eq!(project_meta(1, "", "2026-12-03"), "1 open");
    }

    #[test]
    fn desk_reminders_due_today_get_the_accent() {
        let mut late = item("r-3", "1 Dec", "normal", None);
        late.overdue = true;
        let card = agenda(
            vec![
                item("r-1", "10:00", "normal", None),
                item("r-2", "today", "normal", None),
                late,
                item("r-4", "Fri", "normal", None),
                item("t-5", "10:00", "normal", None),
            ],
            0,
        );
        let accents: Vec<bool> = rows(&card)
            .iter()
            .map(|r| matches!(r, RowModel::Item { accent: true, .. }))
            .collect();
        // overdue keeps the warning colour; tasks and later reminders stay plain
        assert_eq!(accents, [true, true, false, false, false]);
    }

    fn ids(drawn: &[(RowModel, Option<Instant>)]) -> Vec<String> {
        drawn
            .iter()
            .map(|(r, at)| {
                let id = match r {
                    RowModel::Item { id, .. } => id.clone(),
                    RowModel::More(n) => format!("+{n}"),
                };
                if at.is_some() { format!("{id}*") } else { id }
            })
            .collect()
    }

    fn agenda_of(ids: &[&str], more: u32) -> DeskCard {
        agenda(ids.iter().map(|id| item(id, "", "normal", None)).collect(), more)
    }

    /// Click the drawn row with this id.
    fn click(t: &mut Ticked, drawn: &[(RowModel, Option<Instant>)], id: &str, now: Instant) -> Option<Click> {
        let index = drawn.iter().position(|(r, _)| r.id() == Some(id)).unwrap();
        t.click(&drawn[index].0, index, now)
    }

    #[test]
    fn desk_tick_undo_window_then_fade() {
        let t0 = Instant::now();
        let ms = |n| t0 + Duration::from_millis(n);
        let mut t = Ticked::default();
        let drawn = t.draw(&agenda_of(&["t-1"], 0), t0);
        assert!(!t.should_fade("t-1", ms(5_000)));
        assert_eq!(click(&mut t, &drawn, "t-1", t0), Some(Click::Done));
        assert!(!t.should_fade("t-1", ms(1_000)));
        assert_eq!(click(&mut t, &drawn, "t-1", ms(1_000)), Some(Click::Undone));
        assert!(!t.should_fade("t-1", ms(3_000))); // un-struck rows stay
        assert_eq!(click(&mut t, &drawn, "t-1", ms(3_000)), Some(Click::Done));
        assert!(t.should_fade("t-1", ms(4_500)));
        assert_eq!(click(&mut t, &drawn, "t-1", ms(4_600)), None); // fading: too late to undo
    }

    #[test]
    fn desk_a_resent_card_keeps_rows_struck_in_their_window() {
        let t0 = Instant::now();
        let ms = |n| t0 + Duration::from_millis(n);
        let mut t = Ticked::default();
        let drawn = t.draw(&agenda_of(&["t-1", "t-2", "t-3"], 0), t0);
        click(&mut t, &drawn, "t-2", t0);
        // the backend re-sends the card before the Mac has ticked it
        let drawn = t.draw(&agenda_of(&["t-1", "t-2", "t-3"], 0), ms(300));
        assert_eq!(ids(&drawn), ["t-1", "t-2*", "t-3"]);
        assert_eq!(drawn[1].1, Some(t0)); // the same tick: it fades on the same clock
        // and a click on it still un-ticks it
        assert_eq!(click(&mut t, &drawn, "t-2", ms(500)), Some(Click::Undone));
        let drawn = t.draw(&agenda_of(&["t-1", "t-2", "t-3"], 0), ms(600));
        assert_eq!(ids(&drawn), ["t-1", "t-2", "t-3"]);
    }

    #[test]
    fn desk_a_ticked_row_gone_from_the_resent_card_stays_until_it_fades() {
        let t0 = Instant::now();
        let ms = |n| t0 + Duration::from_millis(n);
        let mut t = Ticked::default();
        let drawn = t.draw(&agenda_of(&["t-1", "t-2", "t-3"], 1), t0);
        click(&mut t, &drawn, "t-2", t0);
        let drawn = t.draw(&agenda_of(&["t-1", "t-3"], 1), ms(400));
        assert_eq!(ids(&drawn), ["t-1", "t-2*", "t-3", "+1"]);
        // once its window is over it's simply gone
        let drawn = t.draw(&agenda_of(&["t-1", "t-3"], 1), ms(1_600));
        assert_eq!(ids(&drawn), ["t-1", "t-3", "+1"]);
    }

    #[test]
    fn desk_ticking_a_second_row_during_the_round_trip() {
        // The review's case: tick A, then B; A's re-send must not draw B un-struck, so
        // a second click on B un-ticks it instead of sending another desk_done
        let t0 = Instant::now();
        let ms = |n| t0 + Duration::from_millis(n);
        let mut t = Ticked::default();
        let drawn = t.draw(&agenda_of(&["t-a", "t-b", "t-c", "t-d"], 0), t0);
        assert_eq!(click(&mut t, &drawn, "t-a", t0), Some(Click::Done));
        assert_eq!(click(&mut t, &drawn, "t-c", ms(200)), Some(Click::Done));
        let drawn = t.draw(&agenda_of(&["t-b", "t-c", "t-d"], 0), ms(500)); // A done
        assert_eq!(ids(&drawn), ["t-a*", "t-b", "t-c*", "t-d"]);
        let drawn = t.draw(&agenda_of(&["t-b", "t-d"], 0), ms(700)); // C done
        assert_eq!(ids(&drawn), ["t-a*", "t-b", "t-c*", "t-d"]);
        assert_eq!(click(&mut t, &drawn, "t-c", ms(900)), Some(Click::Undone));
    }

    #[test]
    fn desk_ticks_belong_to_one_list() {
        let t0 = Instant::now();
        let ms = |n| t0 + Duration::from_millis(n);
        let mut t = Ticked::default();
        let drawn = t.draw(&agenda_of(&["t-1", "t-2"], 0), t0);
        click(&mut t, &drawn, "t-1", t0);
        // another view: nothing carried over, and nothing comes back afterwards
        let tasks: DeskCard = serde_json::from_str(
            r#"{"view":"project","slug":"dummy","part":"tasks","items":[
            {"id":"t-1","text":"a","label":"","prio":"normal","overdue":false}]}"#,
        )
        .unwrap();
        assert_eq!(ids(&t.draw(&tasks, ms(200))), ["t-1"]);
        assert_eq!(ids(&t.draw(&agenda_of(&["t-2"], 0), ms(400))), ["t-2"]);
        // a desk_error forgets the ticks, so the failed row comes back un-struck
        let drawn = t.draw(&agenda_of(&["t-1", "t-2"], 0), ms(500));
        click(&mut t, &drawn, "t-2", ms(500));
        t.forget();
        assert_eq!(ids(&t.draw(&agenda_of(&["t-1", "t-2"], 0), ms(600))), ["t-1", "t-2"]);
    }

    fn change(kind: DeskKind, what: &str, detail: &str, commit: &str) -> DeskChange {
        DeskChange {
            kind,
            what: what.into(),
            detail: detail.into(),
            new_project: String::new(),
            summary: format!("summary of {detail}"),
            commit: commit.into(),
        }
    }

    fn burst(kind: DeskKind, summary: &str, commit: &str, at: Instant) -> DeskBurst {
        DeskBurst::new(&change(kind, "task", summary, commit), at)
    }

    #[test]
    fn desk_burst_titles_count_what_changed() {
        // Tudor: a pill that said "Filed under Fifi" and unfolded into the same words
        let t0 = Instant::now();
        let mut b = DeskBurst::new(&change(DeskKind::Add, "task", "Fifi: buy tape", "c1"), t0);
        assert_eq!(b.title(), "Filed a task");
        assert_eq!(b.lines(), vec![("Fifi: buy tape".into(), false)]);
        b.add(&change(DeskKind::Add, "task", "Fifi: flash it", "c2"), t0);
        assert_eq!(b.title(), "Filed 2 tasks");
        let mut d = DeskBurst::new(&change(DeskKind::Done, "task", "Buy tape", "c3"), t0);
        assert_eq!(d.title(), "Marked a task done");
        d.add(&change(DeskKind::Done, "task", "Flash it", "c4"), t0);
        assert_eq!(d.title(), "Marked 2 tasks done");
        assert_eq!(d.lines()[0], ("Buy tape".into(), true)); // done: struck through
        for (kind, what, title) in [
            (DeskKind::Add, "reminder", "Set a reminder"),
            (DeskKind::Add, "note", "Added a note"),
            (DeskKind::Add, "journal", "Wrote a journal entry"),
            (DeskKind::Add, "spec", "Updated a spec"),
            (DeskKind::Undone, "task", "Reopened a task"),
            (DeskKind::Change, "reminder", "Changed a reminder"),
            (DeskKind::Change, "project", "Renamed a project"),
            (DeskKind::Delete, "task", "Deleted a task"),
            (DeskKind::Delete, "project", "Deleted a project"),
            (DeskKind::Delete, "spec", "Removed a spec line"),
            (DeskKind::Undo, "", "Undid a desk change"),
            (DeskKind::Other, "", "Made a desk change"),
            (DeskKind::Add, "", "Added an item"),
        ] {
            assert_eq!(DeskBurst::new(&change(kind, what, "x", "c"), t0).title(), title);
        }
    }

    #[test]
    fn desk_burst_tells_a_new_project_and_mixes_kinds() {
        let t0 = Instant::now();
        let mut first = change(DeskKind::Add, "note", "Lumen: warmer LED", "c1");
        first.new_project = "Lumen".into();
        let mut b = DeskBurst::new(&first, t0);
        assert_eq!(b.title(), "Added a note · created a project");
        assert_eq!(
            b.lines(),
            vec![("Lumen: warmer LED".into(), false), ("New project: Lumen".into(), false)]
        );
        let mut only = change(DeskKind::Change, "task", "Buy tape → Fifi", "c0");
        only.new_project = "Fifi".into();
        let moved = DeskBurst::new(&only, t0);
        assert_eq!(moved.title(), "Changed a task · created a project");
        b.add(&change(DeskKind::Done, "task", "Buy tape", "c2"), t0);
        b.add(&change(DeskKind::Add, "task", "Fifi: x", "c3"), t0);
        assert_eq!(b.title(), "Added a note · 2 more changes");
        // a backend without `what`/`detail`: the summary, and "an item"
        let old = DeskChange {
            kind: DeskKind::Add,
            what: String::new(),
            detail: String::new(),
            new_project: String::new(),
            summary: "Filed under Fifi".into(),
            commit: "c".into(),
        };
        let o = DeskBurst::new(&old, t0);
        assert_eq!((o.title(), o.lines()), ("Added an item".into(), vec![("Filed under Fifi".into(), false)]));
    }

    #[test]
    fn desk_burst_groups_within_four_seconds_and_never_mixes_undos() {
        let t0 = Instant::now();
        let mut b = burst(DeskKind::Add, "a", "c1", t0);
        assert!(b.accepts(DeskKind::Done, t0 + Duration::from_secs(3)));
        b.add(&change(DeskKind::Done, "task", "b", "c2"), t0 + Duration::from_secs(3));
        assert!(b.accepts(DeskKind::Add, t0 + Duration::from_secs(6))); // from the newest
        assert!(!b.accepts(DeskKind::Add, t0 + Duration::from_secs(8)));
        assert!(!b.accepts(DeskKind::Undo, t0 + Duration::from_secs(4)));
        let u = burst(DeskKind::Undo, "Undid: x", "r1", t0);
        assert!(u.accepts(DeskKind::Undo, t0));
        assert!(!u.accepts(DeskKind::Add, t0));
        u.close_handle().set(true);
        assert!(!u.accepts(DeskKind::Undo, t0));
    }

    #[test]
    fn desk_burst_undo_names_its_commits_newest_first() {
        let t0 = Instant::now();
        let mut b = burst(DeskKind::Add, "a", "c1", t0);
        b.add(&change(DeskKind::Done, "task", "b", "c2"), t0);
        assert_eq!(b.undo_what(), vec![vec!["c2".to_string(), "c1".to_string()]]);
        assert_eq!(b.undo_label(), Some("Undo"));
        // a change without a commit: one plain undo per change
        b.add(&change(DeskKind::Change, "task", "c", ""), t0);
        assert_eq!(b.undo_what(), vec![Vec::<String>::new(); 3]);
        // an undo pill's button steps back once more
        let mut u = burst(DeskKind::Undo, "Undid: a", "r1", t0);
        u.add(&change(DeskKind::Undo, "", "Undid: b", "r2"), t0);
        assert_eq!((u.undo_what(), u.undo_label()), (vec![vec![]], Some("Undo earlier")));
        assert_eq!(u.title(), "Undid 2 desk changes");
        // kinds newer than this UI: no Undo
        let o = burst(DeskKind::Other, "x", "c9", t0);
        assert_eq!(o.undo_label(), None);
    }

    #[test]
    fn a_refresh_tells_new_and_gone_entries() {
        let k = |keys: &[&str]| keys.iter().map(|k| k.to_string()).collect::<Vec<_>>();
        // a task added in the middle, another ticked off
        assert_eq!(
            entry_diff(&k(&["item:a", "item:b", "more"]), &k(&["item:a", "item:c", "more"])),
            (vec![1], vec![1])
        );
        // nothing changed: nothing moves
        assert_eq!(entry_diff(&k(&["a", "b"]), &k(&["a", "b"])), (vec![], vec![]));
        // a spec value changed: the old line goes, the new one comes
        assert_eq!(
            entry_diff(&k(&["spec:PSU:5 V", "spec:Frame:alu"]), &k(&["spec:PSU:12 V", "spec:Frame:alu"])),
            (vec![0], vec![0])
        );
        // two identical lines are two entries; one of them going is one change
        assert_eq!(entry_diff(&k(&["x", "x", "y"]), &k(&["x", "y"])), (vec![], vec![1]));
        // the first item on an empty card
        assert_eq!(entry_diff(&k(&["empty"]), &k(&["item:a"])), (vec![0], vec![0]));
    }

    #[test]
    fn the_width_ease_lands_exactly_both_ways() {
        for (from, to) in [(240, 320), (320, 240), (240, 241), (300, 300)] {
            let (mut w, mut frames) = (from, 0);
            while w != to {
                let next = ease_step(w, to, WIDTH_EASE);
                assert!((next - to).abs() < (w - to).abs(), "{from}->{to} stuck at {w}");
                w = next;
                frames += 1;
            }
            assert!(frames <= 20, "{from}->{to} took {frames} frames");
        }
    }
}
