//! The pop-out cards Appy throws next to himself (weather, now playing, the desk). Each
//! has the same look and pop-in/out; tick.rs moves them. Weather and music are small
//! squares that stack in one column beside Appy when both are up (music on top) and fly
//! back after a while; the desk card (desk.rs) and the screenshots card (shots.rs) are
//! bigger, sit further out, and stay until they're closed.

use gtk4::prelude::*;
use gtk4::{Box as GtkBox, Orientation};

/// Card edge length in px (they're square).
pub const CARD_SIZE: f64 = 104.0;

/// Which card. The index is its slot in `SharedState::cards`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CardKind {
    Weather,
    Music,
    Desk,
    /// Claude's plan usage (usage.rs): sticky when asked for, flies back when announced.
    Usage,
    /// Appy's screenshots (shots.rs): stays until it's closed, like the desk card.
    Screenshots,
}

impl CardKind {
    pub const ALL: [CardKind; 5] = [
        CardKind::Weather,
        CardKind::Music,
        CardKind::Desk,
        CardKind::Usage,
        CardKind::Screenshots,
    ];

    pub fn index(self) -> usize {
        match self {
            CardKind::Weather => 0,
            CardKind::Music => 1,
            CardKind::Desk => 2,
            CardKind::Usage => 3,
            CardKind::Screenshots => 4,
        }
    }

    /// Flies back on its own after a while (and on a click). The desk card only goes
    /// when the backend closes it, the screenshots card when its ✕ or the backend does;
    /// a usage card asked for (`Card::sticky`) only on a click or when the backend
    /// closes it.
    pub fn times_out(self) -> bool {
        !matches!(self, CardKind::Desk | CardKind::Screenshots)
    }
}

/// The card's square body; its content is appended by the weather or music card.
pub struct CardShell {
    pub root: GtkBox,
}

impl CardShell {
    pub fn new() -> Self {
        Self::with_size(CARD_SIZE as i32, CARD_SIZE as i32)
    }

    /// A card of another size (-1: as big as its content).
    pub fn with_size(width: i32, height: i32) -> Self {
        let root = GtkBox::new(Orientation::Vertical, 0);
        root.add_css_class("card");
        root.set_size_request(width, height);
        root.set_visible(false);
        Self { root }
    }

    /// Make the card present but still scaled down; adding the "shown" class a frame
    /// later runs the CSS pop-in.
    pub fn appear(&self) {
        self.root.remove_css_class("shown");
        self.root.set_visible(true);
    }

    /// Start the exit animation; `hide` once it has run.
    pub fn pop_out(&self) {
        self.root.remove_css_class("shown");
    }

    pub fn hide(&self) {
        self.root.set_visible(false);
    }

    /// On screen and not on its way out: it should catch the pointer.
    pub fn is_present(&self) -> bool {
        self.root.is_visible() && self.root.has_css_class("shown")
    }
}
