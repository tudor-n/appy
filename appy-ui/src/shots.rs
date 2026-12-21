//! The screenshots card: Appy's one list of screenshots (Tudor's folder, Appy's looks,
//! whiteboard photos, smartboard pages; screenshots/panel.py sends it). Voice or its ✕
//! opens and closes it; it stays until then, like the desk card.
//!
//! ```text
//! ┌ Screenshots 120 ─────────── Copied  ✕ ┐
//! │ ┌──────┐ ┌──────┐ ┌──────┐            │
//! │ │      │ │      │ │      │            │
//! │ └──────┘ └──────┘ └──────┘            │
//! │ Screenshot · 14:02  Appy · Mon 09:12  │
//! └───────────────────────────────────────┘
//! ```
//!
//! A click selects a thumbnail (the brain hears of it: "send it over" then means that one)
//! and copies its image to the clipboard. Dragging one out offers the file to whatever
//! it's dropped on; while it's dragged, two targets show
//! in a strip just above the card (below it near the top of the screen; never over a
//! thumbnail), Smartboard and Tablet, and a drop on one asks the brain to send it there. The images are local files (the overlay runs beside the brain): the
//! thumbnails load a few per idle callback; a click reads the file's bytes off the main
//! thread and copies them as they are; a drag offers the file.

use std::cell::{Cell, RefCell};
use std::collections::{HashMap, HashSet};
use std::rc::{Rc, Weak};
use std::time::{Duration, Instant};

use gtk4::prelude::*;
use gtk4::{
    gdk, gio, glib, Align, Box as GtkBox, Button, ContentFit, DragSource, DropTarget, FlowBox,
    GestureClick, Label, Orientation, Overlay, Picture, PolicyType, ScrolledWindow,
    SelectionMode, WidgetPaintable,
};

use crate::card::CardShell;
use crate::input::set_class;
use crate::protocol::{ClientEvent, SCREENSHOT_EVENT_TTL, ScreenshotItem, SendTarget};

/// The card's width; its height follows the grid (up to `BODY_MAX`).
pub const SHOTS_WIDTH: i32 = 372;
/// Thumbnails per row, and each one's size (3 × 112 + 2 × 6 spacing = the card's inside).
const COLUMNS: u32 = 3;
const THUMB_W: i32 = 112;
const THUMB_H: i32 = 72;
const GRID_SPACING: u32 = 6;
/// The grid scrolls past this height.
const BODY_MAX: i32 = 420;
/// Thumbnail textures loaded per idle callback: 120 come in over a few frames.
const THUMBS_PER_TICK: usize = 12;
/// How long a toast ("On the tablet", an error) stays in the header; "Copied" is shorter.
const TOAST: Duration = Duration::from_millis(2500);
const COPIED: Duration = Duration::from_millis(1500);
/// A click outlasts a list the brain sent before it heard of the click.
const CLICK_HOLD: Duration = Duration::from_secs(1);
/// After the ✕, a list the brain sent before it heard of it doesn't bring the card back.
const CLOSE_HOLD: Duration = Duration::from_secs(1);
/// A drop onto a target with no `screenshot_sent` by then: "Appy didn't answer". The
/// socket drops the drop itself past the same time (`ClientEvent::is_stale`).
const SEND_WAIT: Duration = SCREENSHOT_EVENT_TTL;

type SendFn = dyn Fn(ClientEvent);
type CloseFn = dyn Fn();

/// "14:02" today, "Mon 14:02" within the last 6 days, else "21 Dec"; "" for no time or
/// one in the future. Local time; the words are English whatever the locale.
pub fn when_text(at: i64, now: i64) -> String {
    const DAYS: [&str; 7] = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
    const MONTHS: [&str; 12] =
        ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    if at <= 0 || at > now {
        return String::new();
    }
    let (Ok(then), Ok(today)) =
        (glib::DateTime::from_unix_local(at), glib::DateTime::from_unix_local(now))
    else {
        return String::new();
    };
    let midnight = |d: &glib::DateTime| {
        glib::DateTime::from_local(d.year(), d.month(), d.day_of_month(), 0, 0, 0.0)
            .map(|m| m.to_unix())
            .unwrap_or(0)
    };
    // calendar days apart (a day is 86400 s give or take a DST hour)
    let days = ((midnight(&today) - midnight(&then)) as f64 / 86400.0).round() as i64;
    let time = format!("{:02}:{:02}", then.hour(), then.minute());
    match days {
        0 => time,
        1..=6 => format!("{} {time}", DAYS[(then.day_of_week() - 1).clamp(0, 6) as usize]),
        _ => format!("{} {}", then.day_of_month(), MONTHS[(then.month() - 1).clamp(0, 11) as usize]),
    }
}

/// What a new list does to the grid on screen.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum UpdatePlan {
    /// The same screenshots in the same order: update the tiles (times, thumbnails, the
    /// selection) where they are.
    InPlace,
    /// Anything else: make the tiles again.
    Rebuild,
}

/// How to show the `new` list over the `shown` one; None while a thumbnail is being
/// dragged (the newest list waits for the drag's end, so the tile under it survives).
pub fn update_plan(shown: &[String], new: &[String], dragging: bool) -> Option<UpdatePlan> {
    if dragging {
        None
    } else if shown == new {
        Some(UpdatePlan::InPlace)
    } else {
        Some(UpdatePlan::Rebuild)
    }
}

/// The thumbnails still to load, in list order, a batch at a time.
pub struct ThumbQueue {
    paths: Vec<String>,
}

impl ThumbQueue {
    pub fn new(paths: impl IntoIterator<Item = String>) -> Self {
        Self { paths: paths.into_iter().collect() }
    }

    /// The next `THUMBS_PER_TICK` paths that aren't loaded or failed yet (or "": not made).
    pub fn take(&mut self, loaded: &HashSet<String>, failed: &HashSet<String>) -> Vec<String> {
        let mut batch: Vec<String> = Vec::new();
        for path in &self.paths {
            if batch.len() == THUMBS_PER_TICK {
                break;
            }
            if path.is_empty() || loaded.contains(path) || failed.contains(path) || batch.contains(path) {
                continue;
            }
            batch.push(path.clone());
        }
        batch
    }
}

/// Which tile to ring: the brain's `selected`, unless a click here is newer than
/// `CLICK_HOLD` (the list may have left the brain before the click reached it).
pub fn selection_to_show(
    clicked: Option<(&str, Instant)>,
    backend: Option<&str>,
    now: Instant,
) -> Option<String> {
    match clicked {
        Some((id, at)) if now.duration_since(at) < CLICK_HOLD => Some(id.to_string()),
        _ => backend.map(str::to_string),
    }
}

/// The type a copied file's bytes are offered as, by its extension.
pub fn drag_mime(path: &str) -> Option<&'static str> {
    let ext = std::path::Path::new(path).extension()?.to_str()?.to_ascii_lowercase();
    match ext.as_str() {
        "png" => Some("image/png"),
        "jpg" | "jpeg" => Some("image/jpeg"),
        "webp" => Some("image/webp"),
        _ => None,
    }
}

/// What a drag or a copy of `path` offers: the file, and its type when it's one an app can
/// take as image bytes; None (no drag starts) when the file is gone.
pub fn drag_payload(path: &str) -> Option<(String, Option<&'static str>)> {
    if path.is_empty() || !std::path::Path::new(path).is_file() {
        return None;
    }
    Some((path.to_string(), drag_mime(path)))
}

/// The toast after a drop landed, or the brain's reason it didn't.
pub fn sent_text(to: SendTarget, error: Option<&str>) -> String {
    match error {
        Some("") => "Couldn't send it".to_string(),
        Some(error) => error.to_string(),
        None => match to {
            SendTarget::Smartboard => "On the smartboard".to_string(),
            SendTarget::Tablet => "On the tablet".to_string(),
            SendTarget::Unknown => "Sent".to_string(),
        },
    }
}

/// A drop sent at `sent_at` has waited too long for its answer.
pub fn send_wait_expired(sent_at: Instant, answered: bool, now: Instant) -> bool {
    !answered && now.duration_since(sent_at) >= SEND_WAIT
}

/// A list arriving now is one sent before the brain heard of the ✕ at `closed_at`.
pub fn ignores_list(closed_at: Option<Instant>, now: Instant) -> bool {
    closed_at.is_some_and(|at| now.saturating_duration_since(at) < CLOSE_HOLD)
}

/// A `screenshot_sent` for `id` is the answer to the last drop (`last_sent`); any other
/// (an older drop's, a voice send's) leaves the toast alone.
pub fn answers_drop(last_sent: Option<&str>, id: &str) -> bool {
    last_sent == Some(id)
}

/// Numbers handed out in turn; only the newest is current (a copy whose file took longer
/// to read than a later click's is dropped).
#[derive(Default)]
pub struct Latest(Cell<u64>);

impl Latest {
    pub fn next(&self) -> u64 {
        let n = self.0.get().wrapping_add(1);
        self.0.set(n);
        n
    }

    pub fn is_current(&self, n: u64) -> bool {
        self.0.get() == n
    }
}

/// The screenshots card's widgets. `set` shows a new list; clicks go out through the
/// function given to `set_on_send`, the ✕ through `set_on_close`.
pub struct ShotsCardUi {
    pub shell: CardShell,
    /// Whether the pointer is on the card (it holds still then: see `layout::hold_target`).
    pub hovered: Rc<Cell<bool>>,
    /// The Smartboard and Tablet drop targets: a strip of their own on the stage, placed
    /// by tick.rs beside the card (`layout::targets_slot`), shown only during a drag.
    pub targets: GtkBox,
    inner: Rc<Inner>,
}

/// One thumbnail in the grid.
struct Tile {
    item: ScreenshotItem,
    root: GtkBox,
    picture: Picture,
    meta: Label,
}

/// A list that came while a thumbnail was dragged: shown at the drag's end.
type Pending = (Vec<ScreenshotItem>, Option<String>);

struct Inner {
    /// The card's root (`.dragging` while a thumbnail is dragged out of it).
    card: GtkBox,
    /// The Smartboard and Tablet targets (`ShotsCardUi::targets`).
    targets: GtkBox,
    count: Label,
    toast: Label,
    /// Bumped by every toast, so an older toast's timer leaves a newer one alone.
    toast_serial: Rc<Cell<u32>>,
    flow: FlowBox,
    scrolled: ScrolledWindow,
    empty: Label,
    tiles: RefCell<Vec<Tile>>,
    /// The id of the last click and when, for `selection_to_show`.
    clicked: RefCell<Option<(String, Instant)>>,
    /// Thumbnail textures by thumb path; only the newest list's are kept.
    textures: RefCell<HashMap<String, gdk::Texture>>,
    /// Thumb paths that wouldn't load (a file deleted since): placeholders, not retried.
    failed: RefCell<HashSet<String>>,
    queue: RefCell<ThumbQueue>,
    /// The idle loop filling in thumbnails is running.
    loading: Cell<bool>,
    /// The id of the thumbnail being dragged.
    dragging: RefCell<Option<String>>,
    pending: RefCell<Option<Pending>>,
    /// The newest click's copy (`Latest`).
    copies: Latest,
    /// A drop waiting for its `screenshot_sent`: when it was sent.
    waiting: Cell<Option<Instant>>,
    /// The id of the last drop, until its answer comes (even after "Appy didn't answer").
    last_sent: RefCell<Option<String>>,
    /// When the ✕ was last clicked (`ignores_list`).
    closed_at: Cell<Option<Instant>>,
    on_send: RefCell<Option<Rc<SendFn>>>,
    on_close: RefCell<Option<Rc<CloseFn>>>,
}

impl ShotsCardUi {
    pub fn new() -> Self {
        let title = Label::builder().label("Screenshots").xalign(0.0).build();
        title.add_css_class("shots-title");
        let count = Label::new(None);
        count.add_css_class("shots-count");
        let toast = Label::builder()
            .xalign(1.0)
            .ellipsize(gtk4::pango::EllipsizeMode::End)
            .build();
        toast.add_css_class("shots-toast");
        toast.set_visible(false);
        let close = Button::with_label("✕");
        close.add_css_class("shots-close");
        close.set_focus_on_click(false);
        close.set_valign(Align::Center);
        close.set_tooltip_text(Some("Close"));
        close.set_cursor_from_name(Some("pointer"));

        let header = GtkBox::new(Orientation::Horizontal, 6);
        header.add_css_class("shots-header");
        // title and count on the left; the toast (when there is one) and ✕ on the right
        let spacer = GtkBox::new(Orientation::Horizontal, 0);
        spacer.set_hexpand(true);
        header.append(&title);
        header.append(&count);
        header.append(&spacer);
        header.append(&toast);
        header.append(&close);

        let flow = FlowBox::builder()
            .selection_mode(SelectionMode::None)
            .min_children_per_line(COLUMNS)
            .max_children_per_line(COLUMNS)
            .homogeneous(true)
            .column_spacing(GRID_SPACING)
            .row_spacing(8)
            .valign(Align::Start)
            .build();
        flow.add_css_class("shots-grid");
        let scrolled = ScrolledWindow::builder()
            .hscrollbar_policy(PolicyType::Never)
            .vscrollbar_policy(PolicyType::Automatic)
            .propagate_natural_height(true)
            .max_content_height(BODY_MAX)
            .child(&flow)
            .build();
        // The targets are a strip of their own beside the card, not over its thumbnails:
        // a drag that hardly moved can't land on one
        let targets = GtkBox::new(Orientation::Horizontal, 8);
        targets.add_css_class("shots-targets");
        targets.set_homogeneous(true);
        targets.set_size_request(SHOTS_WIDTH, -1);
        targets.set_can_target(false);

        let empty = Label::new(Some("No screenshots yet"));
        empty.add_css_class("shots-empty");
        empty.set_visible(false);

        let shell = CardShell::with_size(SHOTS_WIDTH, -1);
        shell.root.add_css_class("shots-card");
        shell.root.append(&header);
        shell.root.append(&scrolled);
        shell.root.append(&empty);

        let hovered = Rc::new(Cell::new(false));
        let motion = gtk4::EventControllerMotion::new();
        let h = hovered.clone();
        motion.connect_enter(move |_, _, _| h.set(true));
        let h = hovered.clone();
        motion.connect_leave(move |_| h.set(false));
        shell.root.add_controller(motion);

        let inner = Rc::new(Inner {
            card: shell.root.clone(),
            targets: targets.clone(),
            count,
            toast,
            toast_serial: Rc::new(Cell::new(0)),
            flow,
            scrolled,
            empty,
            tiles: RefCell::new(Vec::new()),
            clicked: RefCell::new(None),
            textures: RefCell::new(HashMap::new()),
            failed: RefCell::new(HashSet::new()),
            queue: RefCell::new(ThumbQueue::new(Vec::new())),
            loading: Cell::new(false),
            dragging: RefCell::new(None),
            pending: RefCell::new(None),
            waiting: Cell::new(None),
            last_sent: RefCell::new(None),
            closed_at: Cell::new(None),
            copies: Latest::default(),
            on_send: RefCell::new(None),
            on_close: RefCell::new(None),
        });
        for (name, to) in [("Smartboard", SendTarget::Smartboard), ("Tablet", SendTarget::Tablet)] {
            targets.append(&make_target(&inner, name, to));
        }
        // The handlers are set after this: look them up at click time
        let weak = Rc::downgrade(&inner);
        close.connect_clicked(move |_| {
            let Some(inner) = weak.upgrade() else { return };
            inner.closed_at.set(Some(Instant::now()));
            let close = inner.on_close.borrow().clone();
            if let Some(close) = close {
                close();
            }
        });
        Self { shell, hovered, targets, inner }
    }

    /// Where clicks and drops go (the App sends them to the backend).
    pub fn set_on_send(&self, f: impl Fn(ClientEvent) + 'static) {
        *self.inner.on_send.borrow_mut() = Some(Rc::new(f));
    }

    /// What the ✕ does (the App flies the card back and tells the backend).
    pub fn set_on_close(&self, f: impl Fn() + 'static) {
        *self.inner.on_close.borrow_mut() = Some(Rc::new(f));
    }

    /// Show the list (newest first) and which one is selected: in place when it's the
    /// same screenshots, else made again; while a thumbnail is dragged, at the drag's end.
    pub fn set(&self, items: &[ScreenshotItem], selected: Option<&str>) {
        self.inner.apply(items, selected);
    }

    /// A drop onto a target landed (or why not).
    pub fn sent(&self, id: &str, to: SendTarget, error: Option<&str>) {
        let inner = &self.inner;
        if !answers_drop(inner.last_sent.borrow().as_deref(), id) {
            return;
        }
        inner.last_sent.borrow_mut().take();
        inner.waiting.set(None);
        inner.show_toast(&sent_text(to, error), TOAST);
    }

    /// The ✕ was clicked a moment ago: a list arriving now was sent before the brain
    /// heard of it, and mustn't bring the card back.
    pub fn just_closed(&self) -> bool {
        ignores_list(self.inner.closed_at.get(), Instant::now())
    }

    /// A thumbnail is being dragged: the card holds still and keeps its grid.
    pub fn is_dragging(&self) -> bool {
        self.inner.dragging.borrow().is_some()
    }
}

/// A tile for `item`: its thumbnail (a placeholder until the texture loads), the
/// "label · when" line, the title as its tooltip; a click selects and copies.
fn make_tile(inner: &Rc<Inner>, item: ScreenshotItem, now: i64) -> Tile {
    // The picture is an overlay child, so the frame's fixed size is the tile's whatever
    // the image's shape (Cover crops it to fill)
    let frame = GtkBox::new(Orientation::Vertical, 0);
    frame.set_size_request(THUMB_W, THUMB_H);
    let picture = Picture::builder()
        .content_fit(ContentFit::Cover)
        .can_shrink(true)
        .halign(Align::Fill)
        .valign(Align::Fill)
        .build();
    let thumb = Overlay::new();
    thumb.add_css_class("shot-thumb");
    thumb.set_overflow(gtk4::Overflow::Hidden);
    thumb.set_child(Some(&frame));
    thumb.add_overlay(&picture);
    // the selection ring, drawn over the image (an outline would be clipped with it)
    let ring = GtkBox::new(Orientation::Vertical, 0);
    ring.add_css_class("shot-ring");
    ring.set_can_target(false);
    thumb.add_overlay(&ring);

    let meta = Label::builder()
        .xalign(0.0)
        .ellipsize(gtk4::pango::EllipsizeMode::End)
        .max_width_chars(1)
        .build();
    meta.add_css_class("shot-meta");

    let root = GtkBox::new(Orientation::Vertical, 3);
    root.add_css_class("shot");
    root.set_cursor_from_name(Some("pointer"));
    root.append(&thumb);
    root.append(&meta);

    let click = GestureClick::new();
    let weak = Rc::downgrade(inner);
    let id = item.id.clone();
    click.connect_released(move |gesture, _, x, y| {
        let Some(widget) = gesture.widget() else { return };
        // released off the tile: not a click
        if !widget.contains(x, y) {
            return;
        }
        if let Some(inner) = weak.upgrade() {
            inner.click(&id, &widget);
        }
    });
    root.add_controller(click);
    root.add_controller(drag_source(inner, &item, &thumb));

    let mut tile = Tile { item, root, picture, meta };
    fill_tile(inner, &mut tile, now, true);
    tile
}

/// Dragging a tile out: the file (a file list: text/uri-list, which browsers and file
/// managers take), the thumbnail as the drag icon; nothing at all when the file is gone.
/// Nothing is read here: `prepare` runs on the main thread as the drag starts. The targets show for the drag's length.
fn drag_source(inner: &Rc<Inner>, item: &ScreenshotItem, thumb: &Overlay) -> DragSource {
    let source = DragSource::new();
    source.set_actions(gdk::DragAction::COPY);
    let path = item.path.clone();
    source.connect_prepare(move |source, _, _| {
        // GTK's Broadway backend (looking at the UI in a browser) has no drag and drop:
        // a drag there aborts the whole overlay
        if source.widget().is_some_and(|w| w.display().type_().name() == "GdkBroadwayDisplay") {
            return None;
        }
        let (path, _) = drag_payload(&path)?;
        let files = gdk::FileList::from_array(&[gio::File::for_path(&path)]);
        Some(gdk::ContentProvider::for_value(&files.to_value()))
    });
    let weak = Rc::downgrade(inner);
    let (id, thumb) = (item.id.clone(), thumb.clone());
    source.connect_drag_begin(move |source, _| {
        source.set_icon(Some(&WidgetPaintable::new(Some(&thumb))), THUMB_W / 2, THUMB_H / 2);
        if let Some(inner) = weak.upgrade() {
            inner.drag_started(&id);
        }
    });
    let weak = Rc::downgrade(inner);
    source.connect_drag_end(move |_, _, _| {
        if let Some(inner) = weak.upgrade() {
            inner.drag_ended();
        }
    });
    source
}

/// A drop target: the thumbnail being dragged goes to `to`.
fn make_target(inner: &Rc<Inner>, name: &str, to: SendTarget) -> GtkBox {
    let label = Label::new(Some(name));
    label.add_css_class("shots-target-name");
    let target = GtkBox::new(Orientation::Vertical, 0);
    target.add_css_class("shots-target");
    target.set_valign(Align::Center);
    label.set_vexpand(true);
    target.append(&label);

    let drop = DropTarget::new(gdk::FileList::static_type(), gdk::DragAction::COPY);
    let t = target.clone();
    drop.connect_enter(move |_, _, _| {
        t.add_css_class("over");
        gdk::DragAction::COPY
    });
    let t = target.clone();
    drop.connect_leave(move |_| t.remove_css_class("over"));
    let (weak, t) = (Rc::downgrade(inner), target.clone());
    drop.connect_drop(move |_, _, _, _| {
        t.remove_css_class("over");
        weak.upgrade().is_some_and(|inner| inner.send_dragged(to))
    });
    target.add_controller(drop);
    target
}

/// Put the item's text (as text) and thumbnail (if loaded) on the tile.
fn fill_tile(inner: &Inner, tile: &mut Tile, now: i64, thumb_changed: bool) {
    let when = when_text(tile.item.at, now);
    let line = if when.is_empty() {
        tile.item.label.clone()
    } else {
        format!("{} · {when}", tile.item.label)
    };
    tile.meta.set_text(&line);
    tile.root.set_tooltip_text(Some(&tile.item.title));
    if thumb_changed {
        let texture = inner.textures.borrow().get(&tile.item.thumb).cloned();
        tile.picture.set_paintable(texture.as_ref());
    }
}

/// Fill in the thumbnails a batch per idle callback, until none are left to load.
fn load_thumbs(inner: &Rc<Inner>) {
    if inner.loading.replace(true) {
        return;
    }
    let weak: Weak<Inner> = Rc::downgrade(inner);
    glib::idle_add_local(move || {
        let Some(inner) = weak.upgrade() else {
            return glib::ControlFlow::Break;
        };
        let batch = {
            let loaded: HashSet<String> = inner.textures.borrow().keys().cloned().collect();
            inner.queue.borrow_mut().take(&loaded, &inner.failed.borrow())
        };
        if batch.is_empty() {
            inner.loading.set(false);
            return glib::ControlFlow::Break;
        }
        for path in batch {
            match gdk::Texture::from_filename(&path) {
                Ok(texture) => {
                    for tile in inner.tiles.borrow().iter().filter(|t| t.item.thumb == path) {
                        tile.picture.set_paintable(Some(&texture));
                    }
                    inner.textures.borrow_mut().insert(path, texture);
                }
                Err(_) => {
                    inner.failed.borrow_mut().insert(path);
                }
            }
        }
        glib::ControlFlow::Continue
    });
}

impl Inner {
    /// `ShotsCardUi::set`.
    fn apply(self: &Rc<Self>, items: &[ScreenshotItem], selected: Option<&str>) {
        let shown: Vec<String> = self.tiles.borrow().iter().map(|t| t.item.id.clone()).collect();
        let new: Vec<String> = items.iter().map(|i| i.id.clone()).collect();
        let dragging = self.dragging.borrow().is_some();
        let Some(plan) = update_plan(&shown, &new, dragging) else {
            *self.pending.borrow_mut() = Some((items.to_vec(), selected.map(str::to_string)));
            return;
        };
        let now = glib::DateTime::now_local().map(|d| d.to_unix()).unwrap_or(0);
        self.count.set_text(&items.len().to_string());
        self.empty.set_visible(items.is_empty());
        self.scrolled.set_visible(!items.is_empty());

        // Keep only the textures (and failures) this list still uses
        let thumbs: HashSet<&str> = items.iter().map(|i| i.thumb.as_str()).collect();
        self.textures.borrow_mut().retain(|path, _| thumbs.contains(path.as_str()));
        self.failed.borrow_mut().retain(|path| thumbs.contains(path.as_str()));

        match plan {
            UpdatePlan::Rebuild => {
                while let Some(child) = self.flow.first_child() {
                    self.flow.remove(&child);
                }
                let tiles: Vec<Tile> =
                    items.iter().map(|item| make_tile(self, item.clone(), now)).collect();
                for tile in &tiles {
                    self.flow.append(&tile.root);
                }
                *self.tiles.borrow_mut() = tiles;
            }
            UpdatePlan::InPlace => {
                for (tile, item) in self.tiles.borrow_mut().iter_mut().zip(items) {
                    let thumb_changed = tile.item.thumb != item.thumb;
                    tile.item = item.clone();
                    fill_tile(self, tile, now, thumb_changed);
                }
            }
        }

        let clicked = self.clicked.borrow().clone();
        let ring = selection_to_show(
            clicked.as_ref().map(|(id, at)| (id.as_str(), *at)),
            selected,
            Instant::now(),
        );
        self.ring(ring.as_deref());
        *self.queue.borrow_mut() = ThumbQueue::new(items.iter().map(|i| i.thumb.clone()));
        load_thumbs(self);
    }

    fn drag_started(&self, id: &str) {
        *self.dragging.borrow_mut() = Some(id.to_string());
        self.card.add_css_class("dragging");
        self.targets.add_css_class("dragging");
        self.targets.set_can_target(true);
    }

    /// The drag is over (dropped anywhere, or given up): the targets go, and a list that
    /// came meanwhile is shown.
    fn drag_ended(self: &Rc<Self>) {
        self.dragging.borrow_mut().take();
        self.card.remove_css_class("dragging");
        self.targets.remove_css_class("dragging");
        self.targets.set_can_target(false);
        let pending = self.pending.borrow_mut().take();
        // after this signal has run its course: the tile being dragged may be replaced
        if let Some((items, selected)) = pending {
            let weak = Rc::downgrade(self);
            glib::idle_add_local_once(move || {
                if let Some(inner) = weak.upgrade() {
                    inner.apply(&items, selected.as_deref());
                }
            });
        }
    }

    /// The dragged thumbnail was dropped on `to`'s target: ask the brain to send it, and
    /// say "Appy didn't answer" if nothing comes back in `SEND_WAIT`.
    fn send_dragged(self: &Rc<Self>, to: SendTarget) -> bool {
        let Some(id) = self.dragging.borrow().clone() else {
            return false;
        };
        *self.last_sent.borrow_mut() = Some(id.clone());
        self.sender()(ClientEvent::ScreenshotSend { id, to, at: Instant::now() });
        self.show_toast("Sending…", SEND_WAIT + TOAST);
        let sent_at = Instant::now();
        self.waiting.set(Some(sent_at));
        let weak = Rc::downgrade(self);
        // a moment past the wait, so the check below can't land a hair early
        glib::timeout_add_local_once(SEND_WAIT + Duration::from_millis(50), move || {
            let Some(inner) = weak.upgrade() else { return };
            // only this drop's wait: a newer drop has its own timer
            if inner.waiting.get() != Some(sent_at) {
                return;
            }
            if send_wait_expired(sent_at, false, Instant::now()) {
                inner.waiting.set(None);
                inner.show_toast("Appy didn't answer", TOAST);
            }
        });
        true
    }

    fn sender(&self) -> Rc<SendFn> {
        self.on_send.borrow().clone().unwrap_or_else(|| Rc::new(|_| {}))
    }

    /// Ring the tile with this id (only that one).
    fn ring(&self, id: Option<&str>) {
        for tile in self.tiles.borrow().iter() {
            set_class(&tile.root, "selected", Some(tile.item.id.as_str()) == id);
        }
    }

    /// A click on a tile: it's the selected one (the brain hears so), and its image goes on
    /// the clipboard.
    fn click(self: &Rc<Self>, id: &str, widget: &gtk4::Widget) {
        let Some(path) = self.tiles.borrow().iter().find(|t| t.item.id == id).map(|t| t.item.path.clone())
        else {
            return;
        };
        *self.clicked.borrow_mut() = Some((id.to_string(), Instant::now()));
        self.ring(Some(id));
        self.sender()(ClientEvent::ScreenshotSelect { id: id.to_string(), at: Instant::now() });
        self.copy(path, widget.clipboard());
    }

    /// Read the file off the main thread, then put it on the clipboard as it is: its
    /// bytes as an image (no decoding, no re-encoding) and the file itself. A read that
    /// finishes after a newer click's is dropped.
    fn copy(self: &Rc<Self>, path: String, clipboard: gdk::Clipboard) {
        let n = self.copies.next();
        let weak = Rc::downgrade(self);
        glib::spawn_future_local(async move {
            let read = gio::spawn_blocking(move || {
                let bytes = drag_payload(&path).map(|_| std::fs::read(&path));
                (path, bytes)
            })
            .await;
            let Some(inner) = weak.upgrade() else { return };
            if !inner.copies.is_current(n) {
                return;
            }
            let copied = match read {
                Ok((path, Some(Ok(bytes)))) => {
                    let files = gdk::FileList::from_array(&[gio::File::for_path(&path)]);
                    let mut offers = Vec::new();
                    if let Some(mime) = drag_mime(&path) {
                        offers.push(gdk::ContentProvider::for_bytes(mime, &glib::Bytes::from_owned(bytes)));
                    }
                    offers.push(gdk::ContentProvider::for_value(&files.to_value()));
                    clipboard.set_content(Some(&gdk::ContentProvider::new_union(&offers))).is_ok()
                }
                _ => false,
            };
            if copied {
                inner.show_toast("Copied", COPIED);
            } else {
                inner.show_toast("Couldn't copy", TOAST);
            }
        });
    }

    /// A short line in the header for `how_long` (as text, never markup).
    fn show_toast(&self, text: &str, how_long: Duration) {
        let serial = self.toast_serial.get().wrapping_add(1);
        self.toast_serial.set(serial);
        self.toast.set_text(text);
        self.toast.set_tooltip_text(Some(text));
        self.toast.set_visible(true);
        let (toast, current) = (self.toast.clone(), self.toast_serial.clone());
        glib::timeout_add_local_once(how_long, move || {
            if current.get() == serial {
                toast.set_visible(false);
                toast.set_text("");
            }
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Unix seconds of a local wall-clock time.
    fn local(y: i32, mo: i32, d: i32, h: i32, mi: i32) -> i64 {
        glib::DateTime::from_local(y, mo, d, h, mi, 0.0).unwrap().to_unix()
    }

    #[test]
    fn when_text_cases() {
        let now = local(2026, 12, 21, 18, 30); // a Monday
        assert_eq!(when_text(local(2026, 12, 21, 14, 2), now), "14:02");
        assert_eq!(when_text(local(2026, 12, 21, 0, 5), now), "00:05");
        assert_eq!(when_text(local(2026, 12, 18, 9, 7), now), "Fri 09:07");
        assert_eq!(when_text(local(2026, 12, 20, 23, 59), now), "Sun 23:59");
        assert_eq!(when_text(local(2026, 12, 15, 9, 0), now), "Tue 09:00");
        assert_eq!(when_text(local(2026, 11, 11, 9, 0), now), "11 Nov");
        assert_eq!(when_text(local(2025, 12, 21, 9, 0), now), "21 Dec");
        assert_eq!(when_text(0, now), "");
        assert_eq!(when_text(now + 3600, now), "");
    }

    fn ids(list: &[&str]) -> Vec<String> {
        list.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn update_plan_in_place_or_rebuild() {
        let shown = ids(&["m-2", "m-1"]);
        assert_eq!(update_plan(&shown, &ids(&["m-2", "m-1"]), false), Some(UpdatePlan::InPlace));
        assert_eq!(update_plan(&shown, &ids(&["m-3", "m-2", "m-1"]), false), Some(UpdatePlan::Rebuild));
        assert_eq!(update_plan(&shown, &ids(&["m-1", "m-2"]), false), Some(UpdatePlan::Rebuild));
        assert_eq!(update_plan(&shown, &ids(&["m-3", "m-2", "m-1"]), true), None);
        assert_eq!(update_plan(&shown, &shown, true), None);
        assert_eq!(update_plan(&[], &[], false), Some(UpdatePlan::InPlace));
    }

    fn paths(n: usize) -> Vec<String> {
        (0..n).map(|i| format!("/t/{i}.jpg")).collect()
    }

    #[test]
    fn thumb_queue_takes_at_most_a_batch() {
        let all = paths(30);
        let mut queue = ThumbQueue::new(all.clone());
        let none = HashSet::new();
        let first = queue.take(&none, &none);
        assert_eq!(first, all[..THUMBS_PER_TICK].to_vec());
        let loaded: HashSet<String> = first.into_iter().collect();
        assert_eq!(queue.take(&loaded, &none), all[12..24].to_vec());
        let loaded: HashSet<String> = all[..24].iter().cloned().collect();
        assert_eq!(queue.take(&loaded, &none), all[24..].to_vec());
        let loaded: HashSet<String> = all.iter().cloned().collect();
        assert!(queue.take(&loaded, &none).is_empty());
    }

    #[test]
    fn thumb_queue_skips_failed_and_empty() {
        let list = vec!["".to_string(), "/t/gone.jpg".into(), "/t/a.jpg".into(), "".into(), "/t/b.jpg".into()];
        let mut queue = ThumbQueue::new(list);
        let failed: HashSet<String> = ["/t/gone.jpg".to_string()].into_iter().collect();
        let loaded: HashSet<String> = ["/t/a.jpg".to_string()].into_iter().collect();
        assert_eq!(queue.take(&loaded, &failed), vec!["/t/b.jpg".to_string()]);
        let loaded: HashSet<String> = ["/t/a.jpg".to_string(), "/t/b.jpg".into()].into_iter().collect();
        assert!(queue.take(&loaded, &failed).is_empty());
    }

    #[test]
    fn a_click_outlasts_a_stale_refresh() {
        // a list the brain sent before it heard of the click doesn't undo the click
        let t0 = Instant::now();
        let clicked = Some(("m-2", t0));
        assert_eq!(selection_to_show(clicked, Some("m-1"), t0 + Duration::from_millis(300)), Some("m-2".into()));
        assert_eq!(selection_to_show(clicked, None, t0 + Duration::from_millis(300)), Some("m-2".into()));
        // after that, the brain's word stands
        assert_eq!(selection_to_show(clicked, Some("m-1"), t0 + Duration::from_secs(3)), Some("m-1".into()));
        assert_eq!(selection_to_show(clicked, None, t0 + Duration::from_secs(3)), None);
        assert_eq!(selection_to_show(None, Some("m-1"), t0), Some("m-1".into()));
    }

    #[test]
    fn drag_mime_cases() {
        assert_eq!(drag_mime("/x/a.png"), Some("image/png"));
        assert_eq!(drag_mime("/x/a.PNG"), Some("image/png"));
        assert_eq!(drag_mime("/x/a.jpg"), Some("image/jpeg"));
        assert_eq!(drag_mime("/x/a.JPEG"), Some("image/jpeg"));
        assert_eq!(drag_mime("/x/a.webp"), Some("image/webp"));
        assert_eq!(drag_mime("/x/a.bmp"), None);
        assert_eq!(drag_mime("/x/png"), None);
        assert_eq!(drag_mime(""), None);
    }

    #[test]
    fn drag_content_needs_a_file() {
        let dir = std::env::temp_dir().join(format!("appy-shots-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let png = dir.join("a.png");
        let bmp = dir.join("b.bmp");
        std::fs::write(&png, b"not really a png").unwrap();
        std::fs::write(&bmp, b"bmp").unwrap();
        let png = png.to_string_lossy().into_owned();
        let bmp = bmp.to_string_lossy().into_owned();
        assert_eq!(drag_payload(&png), Some((png.clone(), Some("image/png"))));
        assert_eq!(drag_payload(&bmp), Some((bmp.clone(), None)));
        let gone = dir.join("gone.png").to_string_lossy().into_owned();
        assert_eq!(drag_payload(&gone), None);
        assert_eq!(drag_payload(""), None);
        // a directory isn't something to drag either
        assert_eq!(drag_payload(&dir.to_string_lossy()), None);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn sent_text_cases() {
        assert_eq!(sent_text(SendTarget::Smartboard, None), "On the smartboard");
        assert_eq!(sent_text(SendTarget::Tablet, None), "On the tablet");
        assert_eq!(sent_text(SendTarget::Tablet, Some("The tablet isn't set up.")), "The tablet isn't set up.");
        // an empty error still says something went wrong
        assert_eq!(sent_text(SendTarget::Smartboard, Some("")), "Couldn't send it");
    }

    #[test]
    fn send_wait_expires() {
        let t0 = Instant::now();
        let ms = Duration::from_millis;
        assert!(!send_wait_expired(t0, true, t0 + ms(60_000)));
        assert!(!send_wait_expired(t0, false, t0 + ms(4_900)));
        assert!(send_wait_expired(t0, false, t0 + ms(5_100)));
    }

    #[test]
    fn an_older_copy_never_overwrites_a_newer_one() {
        let copies = Latest::default();
        let first = copies.next();
        let second = copies.next();
        // the first file finishes reading last: it's dropped
        assert!(!copies.is_current(first));
        assert!(copies.is_current(second));
    }

    #[test]
    fn a_list_right_after_the_close_button_is_ignored() {
        // one the brain sent before it heard of the ✕ doesn't bring the card back
        let t0 = Instant::now();
        assert!(ignores_list(Some(t0), t0 + Duration::from_millis(400)));
        assert!(!ignores_list(Some(t0), t0 + Duration::from_millis(1_200)));
        assert!(!ignores_list(None, t0));
    }

    #[test]
    fn only_the_awaited_drop_is_answered() {
        assert!(answers_drop(Some("m-2"), "m-2"));
        assert!(!answers_drop(Some("m-2"), "m-1"));
        assert!(!answers_drop(None, "m-2"));
    }
}
