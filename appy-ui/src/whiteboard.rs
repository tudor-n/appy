//! The whiteboard result card: the cleaned photo of the board, what Appy read off it
//! (to-dos, diagrams, where they were filed) and buttons for the notes file. Always
//! sticky: it stays until it's clicked away or the backend closes it.
//!
//! ```text
//! ┌ ▣ Whiteboard · 19 Dec 14:02 ───┐
//! │ ┌────────────────────────────┐ │
//! │ │     cleaned board photo    │ │  click: open the photo
//! │ └────────────────────────────┘ │
//! │ Fifi wiring plan               │
//! │ 3 to-dos · 1 diagram           │
//! │ filed under Fifi               │
//! │ [ open ]   [ copy ]   copied   │
//! └────────────────────────────────┘
//! ```

use std::time::Duration;

use gtk4::gdk::Texture;
use gtk4::gdk_pixbuf::Pixbuf;
use gtk4::prelude::*;
use gtk4::{gio, glib};
use gtk4::{Align, Box as GtkBox, Button, ContentFit, GestureClick, Label, Orientation, Picture};

use crate::card::CardShell;
use crate::protocol::WhiteboardCard;

/// The card's width; its height follows its rows.
pub const WHITEBOARD_WIDTH: i32 = 260;
/// The photo's width, and the tallest it gets (a portrait board is letterboxed).
const PHOTO_W: i32 = 240;
const PHOTO_MAX_H: i32 = 200;
/// How long the footer says "copied" / "file's gone".
const NOTE_FOR: Duration = Duration::from_secs(2);

pub struct WhiteboardCardUi {
    pub shell: CardShell,
    head: Label,
    picture: Picture,
    title: Label,
    lines: Label,
    open: Button,
    copy: Button,
    note: Label,
    /// The files the buttons act on; replaced with every card.
    photo: std::rc::Rc<std::cell::RefCell<String>>,
    md: std::rc::Rc<std::cell::RefCell<Option<String>>>,
}

impl WhiteboardCardUi {
    pub fn new() -> Self {
        let head = Label::new(None);
        head.add_css_class("whiteboard-head");
        head.set_halign(Align::Start);

        let picture = Picture::new();
        picture.add_css_class("whiteboard-photo");
        picture.set_content_fit(ContentFit::Contain);
        picture.set_can_shrink(true);
        picture.set_halign(Align::Center);
        picture.set_cursor_from_name(Some("pointer"));

        let title = Label::new(None);
        title.add_css_class("whiteboard-title");
        title.set_xalign(0.0);
        title.set_wrap(true);
        title.set_max_width_chars(28);
        let lines = Label::new(None);
        lines.add_css_class("whiteboard-lines");
        lines.set_xalign(0.0);
        lines.set_wrap(true);
        lines.set_max_width_chars(32);

        let open = Button::with_label("open");
        let copy = Button::with_label("copy");
        for b in [&open, &copy] {
            b.add_css_class("whiteboard-button");
            // a click must not pull focus out of the chat input
            b.set_focus_on_click(false);
        }
        let note = Label::new(None);
        note.add_css_class("whiteboard-note");
        let buttons = GtkBox::new(Orientation::Horizontal, 6);
        buttons.append(&open);
        buttons.append(&copy);
        buttons.append(&note);

        let inner = GtkBox::new(Orientation::Vertical, 4);
        inner.append(&head);
        inner.append(&picture);
        inner.append(&title);
        inner.append(&lines);
        inner.append(&buttons);

        let shell = CardShell::with_size(WHITEBOARD_WIDTH, -1);
        shell.root.add_css_class("whiteboard-card");
        shell.root.append(&inner);

        let photo = std::rc::Rc::new(std::cell::RefCell::new(String::new()));
        let md: std::rc::Rc<std::cell::RefCell<Option<String>>> = Default::default();

        // The photo opens in the default viewer; it takes its own click (the card's
        // click-away is for the rest of the card)
        let click = GestureClick::new();
        click.connect_pressed({
            let photo = photo.clone();
            move |gesture, _, _, _| {
                gesture.set_state(gtk4::EventSequenceState::Claimed);
                let _ = launch(&photo.borrow());
            }
        });
        picture.add_controller(click);

        let ui = Self { shell, head, picture, title, lines, open, copy, note, photo, md };
        ui.open.connect_clicked({
            let (md, note) = (ui.md.clone(), ui.note.clone());
            move |_| {
                let result = match md.borrow().as_deref() {
                    Some(path) => launch(path),
                    None => Launch::Missing,
                };
                if let Some(text) = launch_note(result) {
                    say(&note, text);
                }
            }
        });
        ui.copy.connect_clicked({
            let (md, note) = (ui.md.clone(), ui.note.clone());
            move |b| match copy_text(md.borrow().as_deref()) {
                Some(text) => {
                    b.clipboard().set_text(&text);
                    say(&note, "copied");
                }
                None => say(&note, "file's gone"),
            }
        });
        ui
    }

    pub fn set(&self, card: &WhiteboardCard) {
        self.head.set_text(&if card.at.is_empty() {
            "▣ Whiteboard".to_string()
        } else {
            format!("▣ Whiteboard · {}", card.at)
        });
        *self.photo.borrow_mut() = card.photo.clone();
        *self.md.borrow_mut() = card.md.clone();

        match load_thumbnail(&card.photo) {
            Some(texture) => {
                let (w, h) = (texture.width().max(1), texture.height().max(1));
                let height = (PHOTO_W * h / w).clamp(1, PHOTO_MAX_H);
                self.picture.set_paintable(Some(&texture));
                self.picture.set_size_request(PHOTO_W, height);
                self.picture.set_visible(true);
            }
            None => {
                self.picture.set_paintable(None::<&Texture>);
                self.picture.set_visible(false);
            }
        }
        self.title.set_text(&card.title);
        self.title.set_visible(!card.title.is_empty());
        self.lines.set_text(&summary(card).join("\n"));
        // nothing to open or copy without the notes file
        self.open.set_visible(card.md.is_some());
        self.copy.set_visible(card.md.is_some());
        self.note.set_text("");
    }
}

/// The footer says `text` for a couple of seconds.
fn say(note: &Label, text: &str) {
    note.set_text(text);
    let note = note.clone();
    let text = text.to_string();
    glib::timeout_add_local_once(NOTE_FOR, move || {
        // not if a newer message (or a new card) has taken the footer since
        if note.text() == text {
            note.set_text("");
        }
    });
}

/// How opening a file went.
#[derive(Debug, Clone, Copy, PartialEq)]
enum Launch {
    Opened,
    /// The file isn't there any more.
    Missing,
    /// It's there, but nothing could open it.
    Failed,
}

/// Open a file in its default app.
fn launch(path: &str) -> Launch {
    let file = gio::File::for_path(path);
    if !file.query_exists(gio::Cancellable::NONE) {
        return Launch::Missing;
    }
    launch_result(
        gio::AppInfo::launch_default_for_uri(&file.uri(), gio::AppLaunchContext::NONE).is_ok(),
    )
}

fn launch_result(launched: bool) -> Launch {
    if launched { Launch::Opened } else { Launch::Failed }
}

/// What the footer says about a launch; nothing when it worked.
fn launch_note(result: Launch) -> Option<&'static str> {
    match result {
        Launch::Opened => None,
        Launch::Missing => Some("file's gone"),
        Launch::Failed => Some("can't open it"),
    }
}

/// The photo decoded at thumbnail size (phone photos can be ~12 MP); None if it's gone or
/// not an image.
fn load_thumbnail(path: &str) -> Option<Texture> {
    let pixbuf = Pixbuf::from_file_at_scale(path, 480, 400, true).ok()?;
    Some(Texture::for_pixbuf(&pixbuf))
}

/// The card's text lines under the title: what was found and where it went.
pub fn summary(card: &WhiteboardCard) -> Vec<String> {
    if card.unreadable_board {
        return vec!["couldn't read most of it".into()];
    }
    let mut lines = Vec::new();
    let found: Vec<String> = [(card.todos, "to-do"), (card.diagrams, "diagram")]
        .into_iter()
        .filter(|(n, _)| *n > 0)
        .map(|(n, what)| format!("{n} {what}{}", if n == 1 { "" } else { "s" }))
        .collect();
    if !found.is_empty() {
        lines.push(found.join(" · "));
    }
    match (card.filed, card.project.as_deref()) {
        (true, Some(project)) => lines.push(format!("filed under {project}")),
        (true, None) => {}
        (false, _) => lines.push("not filed".into()),
    }
    if card.unreadable > 0 {
        let n = card.unreadable;
        lines.push(format!("{n} part{} unreadable", if n == 1 { "" } else { "s" }));
    }
    lines
}

/// The notes file's text for the clipboard; None when there's no file or it's gone.
pub fn copy_text(md: Option<&str>) -> Option<String> {
    std::fs::read_to_string(md?).ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn card() -> WhiteboardCard {
        WhiteboardCard::default()
    }

    #[test]
    fn summary_lines() {
        let full = WhiteboardCard {
            todos: 3,
            diagrams: 1,
            project: Some("Fifi".into()),
            filed: true,
            ..card()
        };
        assert_eq!(summary(&full), ["3 to-dos · 1 diagram", "filed under Fifi"]);
        // filed, but not under a named project: nothing to say about it
        let one = WhiteboardCard { todos: 1, filed: true, ..card() };
        assert_eq!(summary(&one), ["1 to-do"]);
        let unfiled = WhiteboardCard { todos: 1, ..card() };
        assert_eq!(summary(&unfiled), ["1 to-do", "not filed"]);
        let partly = WhiteboardCard { diagrams: 2, filed: true, unreadable: 2, ..card() };
        assert_eq!(summary(&partly), ["2 diagrams", "2 parts unreadable"]);
        let one_part = WhiteboardCard { filed: true, unreadable: 1, ..card() };
        assert_eq!(summary(&one_part), ["1 part unreadable"]);
        let blank = WhiteboardCard { unreadable_board: true, todos: 3, ..card() };
        assert_eq!(summary(&blank), ["couldn't read most of it"]);
    }

    #[test]
    fn launch_notes_tell_gone_from_failed() {
        assert_eq!(launch_note(Launch::Opened), None);
        assert_eq!(launch_note(Launch::Missing), Some("file's gone"));
        assert_eq!(launch_note(launch_result(false)), Some("can't open it"));
        assert_eq!(launch_note(launch_result(true)), None);
        assert_eq!(launch("/nonexistent.md"), Launch::Missing);
    }

    #[test]
    fn copy_of_a_missing_file_is_none() {
        assert_eq!(copy_text(Some("/nonexistent.md")), None);
        assert_eq!(copy_text(None), None);
    }

    #[test]
    fn copy_reads_the_file() {
        let path = std::env::temp_dir().join(format!("appy-wb-{}.md", std::process::id()));
        std::fs::write(&path, "# Plan\n- [ ] tape\n").unwrap();
        assert_eq!(copy_text(path.to_str()).as_deref(), Some("# Plan\n- [ ] tape\n"));
        let _ = std::fs::remove_file(path);
    }
}
