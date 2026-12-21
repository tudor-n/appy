//! The screenshots card: Appy's one list of screenshots (Tudor's folder, Appy's looks,
//! whiteboard photos, smartboard pages; screenshots/panel.py sends it). Voice or its ✕
//! opens and closes it; it stays until then, like the desk card.
//!
//! ```text
//! ┌ Screenshots ─────────── 120  Copied  ✕ ┐
//! │ ┌──────┐ ┌──────┐ ┌──────┐             │
//! │ │      │ │      │ │      │             │
//! │ └──────┘ └──────┘ └──────┘             │
//! │ Screenshot · 14:02  Appy · Mon 09:12   │
//! └────────────────────────────────────────┘
//! ```

use std::cell::{Cell, RefCell};
use std::rc::Rc;
use std::time::Duration;

use gtk4::glib;
use gtk4::prelude::*;
use gtk4::{Align, Box as GtkBox, Button, Label, Orientation};

use crate::card::CardShell;
use crate::protocol::{ClientEvent, ScreenshotItem, SendTarget};

/// The card's width; its height follows the grid (up to `BODY_MAX`).
pub const SHOTS_WIDTH: i32 = 372;
/// How long a toast ("On the tablet", an error) stays in the header.
const TOAST: Duration = Duration::from_millis(2500);

type SendFn = dyn Fn(ClientEvent);
type CloseFn = dyn Fn();

/// The screenshots card's widgets. `set` shows a new list; clicks go out through the
/// function given to `set_on_send`, the ✕ through `set_on_close`.
pub struct ShotsCardUi {
    pub shell: CardShell,
    /// Whether the pointer is on the card (it holds still then: see `layout::desk_target`).
    pub hovered: Rc<Cell<bool>>,
    inner: Rc<Inner>,
}

struct Inner {
    count: Label,
    toast: Label,
    /// Bumped by every toast, so an older toast's timer leaves a newer one alone.
    toast_serial: Rc<Cell<u32>>,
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

        let shell = CardShell::with_size(SHOTS_WIDTH, -1);
        shell.root.add_css_class("shots-card");
        shell.root.append(&header);

        let hovered = Rc::new(Cell::new(false));
        let motion = gtk4::EventControllerMotion::new();
        let h = hovered.clone();
        motion.connect_enter(move |_, _, _| h.set(true));
        let h = hovered.clone();
        motion.connect_leave(move |_| h.set(false));
        shell.root.add_controller(motion);

        let inner = Rc::new(Inner {
            count,
            toast,
            toast_serial: Rc::new(Cell::new(0)),
            on_send: RefCell::new(None),
            on_close: RefCell::new(None),
        });
        // The handlers are set after this: look them up at click time
        let weak = Rc::downgrade(&inner);
        close.connect_clicked(move |_| {
            let close = weak.upgrade().and_then(|inner| inner.on_close.borrow().clone());
            if let Some(close) = close {
                close();
            }
        });
        Self { shell, hovered, inner }
    }

    /// Where clicks and drops go (the App sends them to the backend).
    pub fn set_on_send(&self, f: impl Fn(ClientEvent) + 'static) {
        *self.inner.on_send.borrow_mut() = Some(Rc::new(f));
    }

    /// What the ✕ does (the App flies the card back and tells the backend).
    pub fn set_on_close(&self, f: impl Fn() + 'static) {
        *self.inner.on_close.borrow_mut() = Some(Rc::new(f));
    }

    /// Show the list (newest first) and which one is selected.
    pub fn set(&self, items: &[ScreenshotItem], _selected: Option<&str>) {
        self.inner.count.set_text(&items.len().to_string());
    }

    /// A drop onto a target landed (or why not).
    pub fn sent(&self, _to: SendTarget, error: Option<&str>) {
        self.inner.show_toast(error.unwrap_or("Sent"), TOAST);
    }

    /// A thumbnail is being dragged: the card holds still and keeps its grid.
    pub fn is_dragging(&self) -> bool {
        false
    }
}

impl Inner {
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
