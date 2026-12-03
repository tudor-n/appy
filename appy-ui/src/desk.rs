//! The desk card: to-do list, projects list, or one project with tabs (one card that
//! switches views). It pops out of Appy like the weather and music cards, but stays up
//! until the backend closes it, and a new card replaces its content in place.
//!
//! Also the desk pills' bursts (`DeskBurst`), which chat.rs draws like memory pills.

use std::cell::{Cell, RefCell};
use std::rc::Rc;
use std::time::{Duration, Instant};

use gtk4::prelude::*;
use gtk4::{
    Align, Box as GtkBox, Button, Grid, Label, Orientation, PolicyType, ScrolledWindow, glib,
};

use crate::card::CardShell;
use crate::protocol::{ClientEvent, DeskCard, DeskKind, DeskPart, DeskView};

/// Rows on the to-do card before "+ N more".
pub const AGENDA_ROWS: usize = 6;
/// A ticked row can be clicked again to un-tick it for this long; then it fades out.
pub const UNDO_WINDOW: Duration = Duration::from_millis(1500);
/// Desk changes this close together share one pill in the chat.
pub const BURST_WINDOW: Duration = Duration::from_secs(4);
/// The to-do and projects views' width, and the project view's (spec lines need room).
const LIST_WIDTH: i32 = 240;
const PROJECT_WIDTH: i32 = 320;
/// The body scrolls past these: the project view ends up about 420 px tall with its
/// header and tabs; a long projects list scrolls too.
const PROJECT_BODY_MAX: i32 = 340;
const LIST_BODY_MAX: i32 = 360;
/// How long a ticked row takes to fade out (matches `.desk-row.fading` in style.css).
const FADE: Duration = Duration::from_millis(300);
const TABS: [(DeskPart, &str); 4] = [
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
        /// The project's title, only when the list mixes projects.
        project: Option<String>,
    },
    /// "+ N more": items the card has no room for.
    More(u32),
}

/// The to-do rows of an agenda card (or a project's tasks tab); none for other views.
/// The agenda shows at most `AGENDA_ROWS`, then "+ N more"; the tasks tab scrolls.
pub fn rows(card: &DeskCard) -> Vec<RowModel> {
    let shown = match (card.view, card.part) {
        (DeskView::Agenda | DeskView::Unknown, _) => AGENDA_ROWS,
        (DeskView::Project, DeskPart::Tasks) => usize::MAX,
        _ => return Vec::new(),
    };
    let first = card.items.first().map(|i| &i.project);
    let mixed = card.items.iter().any(|i| Some(&i.project) != first);
    let mut rows: Vec<RowModel> = card
        .items
        .iter()
        .take(shown)
        .map(|i| RowModel::Item {
            id: i.id.clone(),
            text: i.text.clone(),
            label: i.label.clone(),
            high: i.prio == "high",
            overdue: i.overdue,
            project: i.project.clone().filter(|_| mixed),
        })
        .collect();
    let more = card.more + card.items.len().saturating_sub(shown) as u32;
    if more > 0 {
        rows.push(RowModel::More(more));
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

/// What a click on a to-do row does.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Click {
    Done,
    Undone,
}

/// A to-do row's tick: struck at the first click, un-struck by a second one within
/// `UNDO_WINDOW`; after that it fades out and takes no more clicks.
#[derive(Debug, Default)]
pub struct Tick {
    struck_at: Option<Instant>,
}

impl Tick {
    pub fn click(&mut self, now: Instant) -> Option<Click> {
        match self.struck_at {
            None => {
                self.struck_at = Some(now);
                Some(Click::Done)
            }
            Some(_) if self.should_fade(now) => None,
            Some(_) => {
                self.struck_at = None;
                Some(Click::Undone)
            }
        }
    }

    /// Struck long enough ago that it's on its way out.
    pub fn should_fade(&self, now: Instant) -> bool {
        self.struck_at
            .is_some_and(|t| now.saturating_duration_since(t) >= UNDO_WINDOW)
    }
}

/// One pill's worth of desk changes.
#[derive(Debug, Clone)]
pub struct DeskBurst {
    /// A burst of undos (they never mix with changes).
    undo: bool,
    /// Every change was of a kind this UI doesn't know (no Undo for those).
    unknown: bool,
    summaries: Vec<String>,
    /// Each change's commit ("" when the backend sent none).
    commits: Vec<String>,
    /// Set once the pill's Undo was clicked: nothing joins it after that.
    closed: Rc<Cell<bool>>,
    last: Instant,
}

impl DeskBurst {
    pub fn new(kind: DeskKind, summary: &str, commit: &str, now: Instant) -> Self {
        let mut burst = Self {
            undo: kind == DeskKind::Undo,
            unknown: true,
            summaries: Vec::new(),
            commits: Vec::new(),
            closed: Rc::new(Cell::new(false)),
            last: now,
        };
        burst.add(kind, summary, commit, now);
        burst
    }

    /// Whether a change arriving `now` joins this pill.
    pub fn accepts(&self, kind: DeskKind, now: Instant) -> bool {
        (kind == DeskKind::Undo) == self.undo
            && !self.closed.get()
            && now.saturating_duration_since(self.last) <= BURST_WINDOW
    }

    pub fn add(&mut self, kind: DeskKind, summary: &str, commit: &str, now: Instant) {
        self.summaries.push(summary.to_string());
        self.commits.push(commit.to_string());
        self.unknown &= kind == DeskKind::Other;
        self.last = now;
    }

    /// One change: its summary ("Done: buy tape"); several: "3 desk changes".
    pub fn title(&self) -> String {
        match (self.summaries.as_slice(), self.undo) {
            ([one], _) => one.clone(),
            (all, false) => format!("{} desk changes", all.len()),
            (all, true) => format!("Undid {} desk changes", all.len()),
        }
    }

    /// What the pill unfolds into: every change's summary.
    pub fn lines(&self) -> Vec<(String, bool)> {
        self.summaries.iter().map(|s| (s.clone(), false)).collect()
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
    inner: Rc<Inner>,
}

struct Inner {
    title: Label,
    count: Label,
    tabs: GtkBox,
    scrolled: ScrolledWindow,
    on_send: RefCell<Option<Rc<SendFn>>>,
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
        let header = GtkBox::new(Orientation::Horizontal, 6);
        header.add_css_class("desk-header");
        header.append(&title);
        header.append(&count);

        let tabs = GtkBox::new(Orientation::Horizontal, 2);
        tabs.add_css_class("desk-tabs");
        tabs.set_visible(false);

        let scrolled = ScrolledWindow::builder()
            .hscrollbar_policy(PolicyType::Never)
            .vscrollbar_policy(PolicyType::Automatic)
            .propagate_natural_height(true)
            .max_content_height(LIST_BODY_MAX)
            .build();

        let shell = CardShell::with_size(LIST_WIDTH, -1);
        shell.root.add_css_class("desk-card");
        shell.root.append(&header);
        shell.root.append(&tabs);
        shell.root.append(&scrolled);

        Self {
            shell,
            inner: Rc::new(Inner {
                title,
                count,
                tabs,
                scrolled,
                on_send: RefCell::new(None),
            }),
        }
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

    /// Show `card`, replacing whatever the card showed (a row that's gone from the new
    /// list is simply gone).
    pub fn set(&self, card: &DeskCard) {
        let inner = &self.inner;
        let project = card.view == DeskView::Project;
        self.shell
            .root
            .set_size_request(if project { PROJECT_WIDTH } else { LIST_WIDTH }, -1);
        inner
            .scrolled
            .set_max_content_height(if project { PROJECT_BODY_MAX } else { LIST_BODY_MAX });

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
            for (part, name) in TABS {
                inner.tabs.append(&self.tab(&card.slug, part, name, part == card.part));
            }
        }

        let body = GtkBox::new(Orientation::Vertical, 2);
        body.add_css_class("desk-body");
        match (card.view, card.part) {
            (DeskView::Projects, _) => self.fill_projects(&body, card),
            (DeskView::Project, DeskPart::Spec) => fill_spec(&body, card),
            (DeskView::Project, DeskPart::Journal) => fill_journal(&body, card),
            (DeskView::Project, DeskPart::Notes) => fill_notes(&body, card),
            _ => self.fill_rows(&body, card),
        }
        if body.first_child().is_none() {
            body.append(&dim_label("Nothing here yet."));
        }
        inner.scrolled.set_child(Some(&body));
    }

    fn tab(&self, slug: &str, part: DeskPart, name: &str, current: bool) -> Button {
        let label = if current { name.to_uppercase() } else { name.to_string() };
        let tab = Button::with_label(&label);
        tab.add_css_class("desk-tab");
        tab.set_focus_on_click(false);
        if current {
            tab.add_css_class("current");
        } else {
            let (send, slug) = (self.sender(), slug.to_string());
            tab.connect_clicked(move |_| {
                send(ClientEvent::DeskOpen { slug: slug.clone(), part: Some(part) })
            });
        }
        tab
    }

    /// The to-do list (or a project's tasks): click a row to tick it.
    fn fill_rows(&self, body: &GtkBox, card: &DeskCard) {
        for row in rows(card) {
            match row {
                RowModel::More(n) => {
                    let more = dim_label(&format!("+ {n} more"));
                    more.set_xalign(1.0);
                    more.add_css_class("desk-more");
                    body.append(&more);
                }
                RowModel::Item { id, text, label, high, overdue, project } => {
                    let row = GtkBox::new(Orientation::Horizontal, 6);
                    let mark = Label::new(Some("○"));
                    mark.add_css_class("desk-mark");
                    let text = Label::builder()
                        .label(&text)
                        .xalign(0.0)
                        .hexpand(true)
                        .ellipsize(gtk4::pango::EllipsizeMode::End)
                        .build();
                    text.add_css_class("desk-text");
                    row.append(&mark);
                    row.append(&text);
                    if let Some(project) = project {
                        let project = dim_label(&project);
                        project.set_ellipsize(gtk4::pango::EllipsizeMode::End);
                        project.set_max_width_chars(10);
                        row.append(&project);
                    }
                    if !label.is_empty() {
                        let label = Label::new(Some(&label));
                        label.add_css_class("desk-label");
                        if overdue {
                            label.add_css_class("overdue");
                        }
                        row.append(&label);
                    }
                    if high {
                        let bang = Label::new(Some("!"));
                        bang.add_css_class("desk-bang");
                        row.append(&bang);
                    }
                    let button = row_button(&row);
                    self.tick_on_click(&button, &mark, id);
                    body.append(&button);
                }
            }
        }
    }

    /// Strike the row and send `desk_done`; a second click before it fades sends
    /// `desk_undone`. After `UNDO_WINDOW` it fades out.
    fn tick_on_click(&self, row: &Button, mark: &Label, id: String) {
        let tick = Rc::new(RefCell::new(Tick::default()));
        let send = self.sender();
        let mark = mark.clone();
        row.connect_clicked(move |row| {
            match tick.borrow_mut().click(Instant::now()) {
                Some(Click::Done) => {
                    row.add_css_class("struck");
                    mark.set_text("✓");
                    send(ClientEvent::DeskDone { id: id.clone() });
                    let (tick, row) = (tick.clone(), row.clone());
                    // a little past the window, so the check below can't land early
                    let wait = UNDO_WINDOW + Duration::from_millis(20);
                    glib::timeout_add_local_once(wait, move || {
                        if tick.borrow().should_fade(Instant::now()) {
                            row.add_css_class("fading");
                            glib::timeout_add_local_once(FADE, move || row.set_visible(false));
                        }
                    });
                }
                Some(Click::Undone) => {
                    row.remove_css_class("struck");
                    mark.set_text("○");
                    send(ClientEvent::DeskUndone { id: id.clone() });
                }
                None => {}
            }
        });
    }

    /// One row per project: click it to open that project.
    fn fill_projects(&self, body: &GtkBox, card: &DeskCard) {
        let today = glib::DateTime::now_local()
            .ok()
            .and_then(|d| d.format("%Y-%m-%d").ok())
            .map(|d| d.to_string())
            .unwrap_or_default();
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
            body.append(&button);
        }
    }
}

/// The spec by section, as `key  value` lines (a plain bullet without a key).
fn fill_spec(body: &GtkBox, card: &DeskCard) {
    for section in &card.sections {
        if !section.name.is_empty() {
            body.append(&heading(&section.name));
        }
        let grid = key_grid();
        for (row, line) in section.lines.iter().enumerate() {
            let row = row as i32;
            if line.key.is_empty() {
                grid.attach(&wrapped(&format!("• {}", line.value)), 0, row, 2, 1);
            } else {
                grid.attach(&key_label(&line.key), 0, row, 1, 1);
                grid.attach(&wrapped(&line.value), 1, row, 1, 1);
            }
        }
        body.append(&grid);
    }
}

/// The journal, newest day first (as sent).
fn fill_journal(body: &GtkBox, card: &DeskCard) {
    for day in &card.days {
        body.append(&heading(&day.date));
        for entry in &day.entries {
            body.append(&wrapped(&format!("– {entry}")));
        }
    }
}

/// Dated notes.
fn fill_notes(body: &GtkBox, card: &DeskCard) {
    let grid = key_grid();
    for (row, line) in card.lines.iter().enumerate() {
        grid.attach(&key_label(&line.date), 0, row as i32, 1, 1);
        grid.attach(&wrapped(&line.text), 1, row as i32, 1, 1);
    }
    body.append(&grid);
}

/// A clickable row: a flat button around the row's labels.
fn row_button(row: &GtkBox) -> Button {
    let button = Button::builder().child(row).focus_on_click(false).build();
    button.add_css_class("desk-row");
    button.set_cursor_from_name(Some("pointer"));
    button
}

fn or<'a>(text: &'a str, fallback: &'a str) -> &'a str {
    if text.is_empty() { fallback } else { text }
}

fn clear(container: &GtkBox) {
    while let Some(child) = container.first_child() {
        container.remove(&child);
    }
}

fn key_grid() -> Grid {
    let grid = Grid::builder().column_spacing(10).row_spacing(2).build();
    grid.add_css_class("desk-lines");
    grid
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
    fn desk_agenda_shows_at_most_six_rows() {
        let items = (0..8).map(|i| item(&format!("t-{i}"), "", "normal", None)).collect();
        let rows = rows(&agenda(items, 1));
        assert_eq!(rows.len(), AGENDA_ROWS + 1);
        assert_eq!(rows[AGENDA_ROWS], RowModel::More(3));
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
    fn desk_tick_undo_window_then_fade() {
        let t0 = Instant::now();
        let ms = |n| t0 + Duration::from_millis(n);
        let mut tick = Tick::default();
        assert!(!tick.should_fade(ms(5_000)));
        assert_eq!(tick.click(t0), Some(Click::Done));
        assert!(!tick.should_fade(ms(1_000)));
        assert_eq!(tick.click(ms(1_000)), Some(Click::Undone));
        assert!(!tick.should_fade(ms(3_000))); // un-struck rows stay
        assert_eq!(tick.click(ms(3_000)), Some(Click::Done));
        assert!(tick.should_fade(ms(4_500)));
        assert_eq!(tick.click(ms(4_600)), None); // fading: too late to undo
    }

    fn burst(kind: DeskKind, summary: &str, commit: &str, at: Instant) -> DeskBurst {
        DeskBurst::new(kind, summary, commit, at)
    }

    #[test]
    fn desk_burst_titles() {
        let t0 = Instant::now();
        let mut b = burst(DeskKind::Add, "Added: buy tape", "c1", t0);
        assert_eq!(b.title(), "Added: buy tape");
        b.add(DeskKind::Done, "Done: flash the ESP32", "c2", t0);
        b.add(DeskKind::Change, "Changed: x", "c3", t0);
        assert_eq!(b.title(), "3 desk changes");
        assert_eq!(
            b.lines(),
            vec![
                ("Added: buy tape".into(), false),
                ("Done: flash the ESP32".into(), false),
                ("Changed: x".into(), false)
            ]
        );
    }

    #[test]
    fn desk_burst_groups_within_four_seconds_and_never_mixes_undos() {
        let t0 = Instant::now();
        let mut b = burst(DeskKind::Add, "a", "c1", t0);
        assert!(b.accepts(DeskKind::Done, t0 + Duration::from_secs(3)));
        b.add(DeskKind::Done, "b", "c2", t0 + Duration::from_secs(3));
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
        b.add(DeskKind::Done, "b", "c2", t0);
        assert_eq!(b.undo_what(), vec![vec!["c2".to_string(), "c1".to_string()]]);
        assert_eq!(b.undo_label(), Some("Undo"));
        // a change without a commit: one plain undo per change
        b.add(DeskKind::Change, "c", "", t0);
        assert_eq!(b.undo_what(), vec![Vec::<String>::new(); 3]);
        // an undo pill's button steps back once more
        let mut u = burst(DeskKind::Undo, "Undid: a", "r1", t0);
        u.add(DeskKind::Undo, "Undid: b", "r2", t0);
        assert_eq!((u.undo_what(), u.undo_label()), (vec![vec![]], Some("Undo earlier")));
        assert_eq!(u.title(), "Undid 2 desk changes");
        // kinds newer than this UI: no Undo
        let o = burst(DeskKind::Other, "x", "c9", t0);
        assert_eq!(o.undo_label(), None);
    }
}
