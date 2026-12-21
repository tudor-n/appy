//! Screen geometry: where the mascot sits, which side of it the chat opens on, and
//! where the weather card goes. Pure functions over measured sizes, so it's all
//! unit-testable without GTK.
//!
//! The mascot's position (`Placement::anchor`) is the source of truth; the shell
//! (mascot column + chat panel) is positioned around it. This lets the mascot reach
//! every screen edge while the chat is hidden, and lets the chat open on the mascot's
//! left when there's no room on the right, instead of the shell hitting the edge.

pub type Point = (f64, f64);
pub type Size = (f64, f64);

/// Shell's initial distance from the bottom-right corner of the screen.
const HOME_MARGIN_RIGHT: f64 = 24.0;
const HOME_MARGIN_BOTTOM: f64 = 56.0;
/// While dragging with the chat open, the chat moves to the left once it would stick
/// out this far past the right edge, and comes back as soon as the right side has
/// this much room to spare. The gap between the two keeps it from flickering at the
/// boundary.
const FLIP_MARGIN: f64 = 16.0;
/// Space between the mascot body and the weather card.
const CARD_GAP: f64 = 14.0;
/// Space between the chat panel and the memory panel.
pub const MEMORY_GAP: f64 = 10.0;

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum HSide {
    /// Chat to the right of the mascot (preferred).
    #[default]
    Right,
    Left,
}

/// Which side of the chat the memory panel is on.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum VSide {
    /// Above the chat (preferred).
    #[default]
    Above,
    Below,
}

/// Axis-aligned rectangle (x, y, w, h).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Rect {
    pub x: f64,
    pub y: f64,
    pub w: f64,
    pub h: f64,
}

impl Rect {
    pub fn center(&self) -> Point {
        (self.x + self.w * 0.5, self.y + self.h * 0.5)
    }

    /// How far the rect sticks out of a `win`-sized screen, summed over all edges.
    fn overflow(&self, win: Size) -> f64 {
        overflow(self.x, self.w, win.0) + overflow(self.y, self.h, win.1)
    }

    /// The smallest rect holding both.
    pub fn union(&self, other: &Rect) -> Rect {
        let (x, y) = (self.x.min(other.x), self.y.min(other.y));
        Rect {
            x,
            y,
            w: (self.x + self.w).max(other.x + other.w) - x,
            h: (self.y + self.h).max(other.y + other.h) - y,
        }
    }

    fn intersects(&self, other: &Rect) -> bool {
        self.x < other.x + other.w
            && other.x < self.x + self.w
            && self.y < other.y + other.h
            && other.y < self.y + self.h
    }
}

/// How far [start, start + len] sticks out of [0, limit].
fn overflow(start: f64, len: f64, limit: f64) -> f64 {
    (-start).max(0.0) + (start + len - limit).max(0.0)
}

/// The shell's measured size and the mascot's offset inside it.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Shell {
    pub size: Size,
    /// Mascot x offset with the chat on the [right, left].
    pub mascot_x: [f64; 2],
    pub mascot_y: f64,
}

impl Shell {
    pub fn offset(&self, h: HSide) -> Point {
        (self.mascot_x[h as usize], self.mascot_y)
    }
}

#[derive(Debug, Default)]
pub struct Placement {
    /// Top-left of the mascot's drawing area, in window coordinates. Dragging moves it.
    pub anchor: Point,
    /// Which side of the mascot the chat is on.
    pub side: HSide,
    initialized: bool,
}

impl Placement {
    pub fn is_initialized(&self) -> bool {
        self.initialized
    }

    /// First layout: the bottom-right corner, with the chat fitting to its right.
    pub fn home(&mut self, win: Size, shell: &Shell, body: Rect) {
        let (ox, oy) = shell.offset(HSide::Right);
        let anchor = (
            win.0 - shell.size.0 - HOME_MARGIN_RIGHT + ox,
            win.1 - shell.size.1 - HOME_MARGIN_BOTTOM + oy,
        );
        self.anchor = clamp_mascot(anchor, win, body);
        self.side = HSide::Right;
        self.initialized = true;
    }

    /// Re-pick the chat's side. Normally: the right if it fits, otherwise whichever
    /// side sticks out less. `sticky` (dragging with the chat open) adds a little
    /// hysteresis around the right edge so the chat doesn't flicker there. Returns true
    /// when the side changed.
    pub fn choose_side(&mut self, win: Size, shell: &Shell, sticky: bool) -> bool {
        let sticks_out = |h: HSide| {
            overflow(
                self.anchor.0 - shell.mascot_x[h as usize],
                shell.size.0,
                win.0,
            )
        };
        let (right, left) = (sticks_out(HSide::Right), sticks_out(HSide::Left));
        // How far the chat-on-the-right shell passes the screen's right edge
        // (negative: room to spare)
        let past_right_edge =
            self.anchor.0 - shell.mascot_x[HSide::Right as usize] + shell.size.0 - win.0;

        let side = if sticky {
            match self.side {
                HSide::Right if past_right_edge > FLIP_MARGIN && left < right => HSide::Left,
                HSide::Left if past_right_edge < -FLIP_MARGIN => HSide::Right,
                current => current,
            }
        } else if right <= left {
            HSide::Right
        } else {
            HSide::Left
        };
        let changed = side != self.side;
        self.side = side;
        changed
    }

    /// Top-left of the shell that puts the mascot at the anchor.
    pub fn shell_origin(&self, shell: &Shell) -> Point {
        let (ox, oy) = shell.offset(self.side);
        (self.anchor.0 - ox, self.anchor.1 - oy)
    }
}

/// Keep the mascot's body on screen; its transparent padding may hang off the edge.
/// `body` is the body rect relative to the anchor.
pub fn clamp_mascot(anchor: Point, win: Size, body: Rect) -> Point {
    let clamp = |a: f64, off: f64, len: f64, limit: f64| {
        let (lo, hi) = (-off, limit - off - len);
        if hi < lo { lo } else { a.clamp(lo, hi) }
    };
    (
        clamp(anchor.0, body.x, body.w, win.0),
        clamp(anchor.1, body.y, body.h, win.1),
    )
}

/// Space between two cards stacked beside Appy (music above weather).
pub const STACK_GAP: f64 = 10.0;

/// How tall the column of `count` stacked cards is.
pub fn stack_height(card: f64, count: usize) -> f64 {
    if count >= 2 {
        card * 2.0 + STACK_GAP
    } else {
        card
    }
}

/// Where the music and weather cards go in a column whose top-left is `column`: music
/// on top when both are up; a lone card takes the column's spot.
pub fn stack_slots(column: Point, card: f64, music: bool, weather: bool) -> (Point, Point) {
    if music && weather {
        (column, (column.0, column.1 + card + STACK_GAP))
    } else {
        (column, column)
    }
}

/// Where the weather card should sit. `body` is the mascot body in window coordinates;
/// the card stays clear of `clear_of` (the body itself, or the whole glass panel in
/// glass mode) and is bottom-aligned with the body.
///
/// Preference: beside it on the side away from the chat, then above it, then (if the
/// chat is hidden) on the chat's side. The first spot that's fully on screen (and clear
/// of `avoid`, the memory panel) wins; otherwise the one sticking out least.
pub fn card_slot(
    body: Rect,
    clear_of: Rect,
    card: Size,
    win: Size,
    chat_side: HSide,
    chat_open: bool,
    avoid: Option<Rect>,
) -> Point {
    let (cw, ch) = card;
    let bottom = body.y + body.h - ch;
    let left = (clear_of.x - CARD_GAP - cw, bottom);
    let right = (clear_of.x + clear_of.w + CARD_GAP, bottom);
    let above = (body.x + (body.w - cw) * 0.5, clear_of.y - CARD_GAP - ch);

    let (away, toward) = match chat_side {
        HSide::Right => (left, right),
        HSide::Left => (right, left),
    };
    let mut candidates = vec![away, above];
    if !chat_open {
        candidates.push(toward);
    }
    best_spot(&candidates, card, win, avoid)
}

/// The first of `candidates` (top-left corners of a `size` box) that's fully on screen
/// and clear of `avoid`; otherwise the one sticking out least.
fn best_spot(candidates: &[Point], size: Size, win: Size, avoid: Option<Rect>) -> Point {
    let (w, h) = size;
    let fit = |p: &Point| {
        let r = Rect { x: p.0, y: p.1, w, h };
        // Covering the memory panel counts like sticking out by the card's size
        let blocked = avoid.is_some_and(|a| r.intersects(&a));
        r.overflow(win) + if blocked { w + h } else { 0.0 }
    };
    candidates
        .iter()
        .copied()
        .find(|p| fit(p) == 0.0)
        .unwrap_or_else(|| {
            candidates
                .iter()
                .copied()
                .min_by(|a, b| fit(a).total_cmp(&fit(b)))
                .expect("at least one candidate")
        })
}

/// [start, start + len] moved the least to fit in [0, limit] (to 0 when it can't).
fn clamp_span(start: f64, len: f64, limit: f64) -> f64 {
    start.min(limit - len).max(0.0)
}

/// Where the desk card goes. Like `card_slot`, it stays clear of `clear_of` (Appy's
/// body, or the glass panel), but also of `keep_clear`: the weather/music column when
/// one is up, and the chat panel while it's open (the desk card never times out, so it
/// must never sit on the chat). They all count as one block, so the desk card ends up
/// in its own column further out, or above or below them all.
///
/// Preference: beside the block on the side away from the chat (bottom-aligned with
/// Appy's body, slid up or down to stay on screen), then above it, then below it, then
/// beside it on the chat's side (past the open chat, or beside Appy when it's hidden).
/// The first spot that's fully on screen and clear of `avoid` (the memory panel) wins;
/// otherwise the one sticking out least, pushed back onto the screen.
pub fn desk_slot(
    body: Rect,
    clear_of: Rect,
    keep_clear: &[Rect],
    desk: Size,
    win: Size,
    chat_side: HSide,
    avoid: Option<Rect>,
) -> Point {
    let block = keep_clear.iter().fold(clear_of, |b, r| b.union(r));
    let (w, h) = desk;
    let side_y = clamp_span(body.y + body.h - h, h, win.1);
    let mid_x = clamp_span(body.x + (body.w - w) * 0.5, w, win.0);
    let left = (block.x - CARD_GAP - w, side_y);
    let right = (block.x + block.w + CARD_GAP, side_y);
    let above = (mid_x, block.y - CARD_GAP - h);
    let below = (mid_x, block.y + block.h + CARD_GAP);

    let (away, toward) = match chat_side {
        HSide::Right => (left, right),
        HSide::Left => (right, left),
    };
    let (x, y) = best_spot(&[away, above, below, toward], desk, win, avoid);
    (clamp_span(x, w, win.0), clamp_span(y, h, win.1))
}

/// Where the desk card heads: its slot, except while the pointer is on it. Then its top
/// stays where it is (kept on screen), so a row that unfolds on hover grows the card
/// downward instead of pushing it up from under the pointer (its slot is bottom-aligned).
pub fn desk_target(slot: Point, current: Point, desk: Size, win: Size, hovered: bool) -> Point {
    if !hovered {
        return slot;
    }
    (slot.0, clamp_span(current.1, desk.1, win.1))
}

/// Where a card heads while it's held (the pointer on it, or a thumbnail dragged out of
/// it): right where it is, both ways, kept on screen; so it doesn't slide when the cards
/// around it come and go.
pub fn hold_target(current: Point, size: Size, win: Size) -> Point {
    (clamp_span(current.0, size.0, win.0), clamp_span(current.1, size.1, win.1))
}

/// Gap between the screenshots card and its drop targets.
const TARGETS_GAP: f64 = 10.0;

/// Where the screenshots card's drop targets go during a drag: a strip just above the
/// card (below it when there's no room above), never over its thumbnails, so a short
/// wobble can't drop onto one. Kept on screen.
pub fn targets_slot(card: Rect, strip: Size, win: Size) -> Point {
    let x = clamp_span(card.x, strip.0, win.0);
    let above = card.y - TARGETS_GAP - strip.1;
    let below = card.y + card.h + TARGETS_GAP;
    let y = if above >= 0.0 {
        above
    } else if below + strip.1 <= win.1 {
        below
    } else {
        0.0
    };
    (x, y)
}

/// Where the memory panel goes: above the chat (or below it when there's no room
/// above), with its outer edge (the one away from Appy) lined up with the chat's, kept
/// on screen. `sticky` (dragging) adds hysteresis like the chat's left/right flip.
pub fn memory_slot(
    chat: Rect,
    panel: Size,
    win: Size,
    side: HSide,
    current: VSide,
    sticky: bool,
) -> (Point, VSide) {
    let (pw, ph) = panel;
    let x = match side {
        HSide::Right => chat.x + chat.w - pw,
        HSide::Left => chat.x,
    };
    let x = if win.0 - pw < 0.0 { 0.0 } else { x.clamp(0.0, win.0 - pw) };
    let above = chat.y - MEMORY_GAP - ph;
    let below = chat.y + chat.h + MEMORY_GAP;
    let (up, down) = (overflow(above, ph, win.1), overflow(below, ph, win.1));
    let vside = if sticky {
        match current {
            // `above` is how much room there is above the panel (negative: sticks out)
            VSide::Above if -above > FLIP_MARGIN && down < up => VSide::Below,
            VSide::Below if above > FLIP_MARGIN => VSide::Above,
            current => current,
        }
    } else if up == 0.0 || up <= down {
        VSide::Above
    } else {
        VSide::Below
    };
    let y = match vside {
        VSide::Above => above,
        VSide::Below => below,
    };
    ((x, y), vside)
}

/// Which of `monitors` (global logical rects) holds `point` (global), if any.
pub fn monitor_at(point: Point, monitors: &[Rect]) -> Option<usize> {
    monitors.iter().position(|m| {
        point.0 >= m.x && point.0 < m.x + m.w && point.1 >= m.y && point.1 < m.y + m.h
    })
}

/// One frame of easing toward a target point. Returns (new point, arrived).
pub fn ease_point(current: Point, target: Point, rate: f64) -> (Point, bool) {
    let (dx, dy) = (target.0 - current.0, target.1 - current.1);
    if dx.abs() < 0.5 && dy.abs() < 0.5 {
        (target, true)
    } else {
        ((current.0 + dx * rate, current.1 + dy * rate), false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const WIN: Size = (1920.0, 1080.0);
    /// 120x136 mascot drawing area with a 96x96 body inset 12px from the sides and
    /// 28px from the top.
    const BODY: Rect = Rect {
        x: 12.0,
        y: 28.0,
        w: 96.0,
        h: 96.0,
    };

    /// Shaped like the real shell: 120px mascot column + 290px chat + padding/margins.
    fn shell() -> Shell {
        Shell {
            size: (490.0, 244.0),
            mascot_x: [34.0, 336.0],
            mascot_y: 78.0,
        }
    }

    fn placement_at(x: f64, side: HSide) -> Placement {
        Placement {
            anchor: (x, 700.0),
            side,
            initialized: true,
        }
    }

    #[test]
    fn homes_in_the_bottom_right_with_the_chat_on_screen() {
        let mut p = Placement::default();
        p.home(WIN, &shell(), BODY);
        assert_eq!(
            p.shell_origin(&shell()),
            (1920.0 - 490.0 - 24.0, 1080.0 - 244.0 - 56.0)
        );
        assert_eq!(p.side, HSide::Right);
    }

    #[test]
    fn mascot_body_can_reach_every_edge() {
        // Body flush with the left/top edges: the transparent padding hangs off-screen
        assert_eq!(clamp_mascot((-500.0, -500.0), WIN, BODY), (-12.0, -28.0));
        // ...and with the right/bottom edges
        assert_eq!(
            clamp_mascot((5000.0, 5000.0), WIN, BODY),
            (1920.0 - 12.0 - 96.0, 1080.0 - 28.0 - 96.0)
        );
        // Anywhere in between is untouched
        assert_eq!(clamp_mascot((800.0, 400.0), WIN, BODY), (800.0, 400.0));
    }

    #[test]
    fn chat_prefers_the_right() {
        let mut p = placement_at(800.0, HSide::Right);
        assert!(!p.choose_side(WIN, &shell(), false));
        assert_eq!(p.side, HSide::Right);
    }

    #[test]
    fn chat_opens_left_near_the_right_edge() {
        let mut p = placement_at(1780.0, HSide::Right);
        assert!(p.choose_side(WIN, &shell(), false));
        assert_eq!(p.side, HSide::Left);
        // The mascot stays put; the shell extends to its left
        assert_eq!(p.shell_origin(&shell()).0, 1780.0 - 336.0);
    }

    #[test]
    fn hidden_chat_goes_back_to_the_right_when_there_is_room() {
        let mut p = placement_at(900.0, HSide::Left);
        assert!(p.choose_side(WIN, &shell(), false));
        assert_eq!(p.side, HSide::Right);
    }

    #[test]
    fn dragging_with_the_chat_open_switches_with_hysteresis() {
        // x where the chat-on-the-right shell exactly touches the right edge
        let edge = 1920.0 - 490.0 + 34.0;
        let side_after = |x: f64, from: HSide| {
            let mut p = placement_at(x, from);
            p.choose_side(WIN, &shell(), true);
            p.side
        };

        // Moving right: stays put until the chat would stick out more than 16px
        assert_eq!(side_after(edge + 10.0, HSide::Right), HSide::Right);
        assert_eq!(side_after(edge + 20.0, HSide::Right), HSide::Left);

        // Moving back left: returns as soon as the right side has 16px to spare,
        // not only once the left side runs out of room
        assert_eq!(side_after(edge - 10.0, HSide::Left), HSide::Left);
        assert_eq!(side_after(edge - 20.0, HSide::Left), HSide::Right);
        assert_eq!(side_after(900.0, HSide::Left), HSide::Right);
    }

    #[test]
    fn stacked_cards_share_one_column() {
        // Both up: music on top, weather below it; the column is two cards tall
        assert_eq!(stack_height(104.0, 2), 104.0 * 2.0 + STACK_GAP);
        assert_eq!(stack_height(104.0, 1), 104.0);
        let (music, weather) = stack_slots((50.0, 200.0), 104.0, true, true);
        assert_eq!(music, (50.0, 200.0));
        assert_eq!(weather, (50.0, 200.0 + 104.0 + STACK_GAP));
        // Only one up: it takes the column's spot
        assert_eq!(stack_slots((50.0, 200.0), 104.0, false, true).1, (50.0, 200.0));
        assert_eq!(stack_slots((50.0, 200.0), 104.0, true, false).0, (50.0, 200.0));
    }

    #[test]
    fn card_sits_opposite_the_chat() {
        let body = Rect {
            x: 800.0,
            y: 600.0,
            w: 96.0,
            h: 96.0,
        };
        let card = (104.0, 104.0);
        let p = card_slot(body, body, card, WIN, HSide::Right, true, None);
        assert_eq!(p, (800.0 - 14.0 - 104.0, 600.0 + 96.0 - 104.0));
        let p = card_slot(body, body, card, WIN, HSide::Left, true, None);
        assert_eq!(p.0, 800.0 + 96.0 + 14.0);
    }

    #[test]
    fn card_goes_above_when_the_side_is_off_screen() {
        // Chat on the right, mascot at the left edge: no room on the left
        let body = Rect {
            x: 0.0,
            y: 600.0,
            w: 96.0,
            h: 96.0,
        };
        let p = card_slot(body, body, (104.0, 104.0), WIN, HSide::Right, true, None);
        assert_eq!(p, (-4.0, 600.0 - 14.0 - 104.0));
    }

    #[test]
    fn card_stays_clear_of_the_glass_panel() {
        let body = Rect {
            x: 800.0,
            y: 600.0,
            w: 96.0,
            h: 96.0,
        };
        // Glass panel around the mascot (chat on the right): starts 28px left of the body
        let glass = Rect {
            x: 772.0,
            y: 480.0,
            w: 454.0,
            h: 248.0,
        };
        let p = card_slot(body, glass, (104.0, 104.0), WIN, HSide::Right, true, None);
        assert_eq!(p, (772.0 - 14.0 - 104.0, 600.0 + 96.0 - 104.0));
        assert!(p.0 + 104.0 <= glass.x);
    }

    #[test]
    fn card_uses_the_chat_side_only_when_the_chat_is_hidden() {
        // Top-left corner: neither left nor above fit
        let body = Rect {
            x: 0.0,
            y: 0.0,
            w: 96.0,
            h: 96.0,
        };
        let p = card_slot(body, body, (104.0, 104.0), WIN, HSide::Right, false, None);
        assert_eq!(p.0, 96.0 + 14.0);
    }

    #[test]
    fn card_slot_avoids_the_memory_panel() {
        let body = Rect {
            x: 800.0,
            y: 600.0,
            w: 96.0,
            h: 96.0,
        };
        // The memory panel covers the spot left of Appy: the card goes above him
        let panel = Rect {
            x: 600.0,
            y: 500.0,
            w: 190.0,
            h: 200.0,
        };
        let p = card_slot(body, body, (104.0, 104.0), WIN, HSide::Right, true, Some(panel));
        assert_eq!(p, (796.0, 600.0 - 14.0 - 104.0));
    }

    const DESK: Size = (240.0, 300.0);

    fn body_at(x: f64, y: f64) -> Rect {
        Rect { x, y, w: 96.0, h: 96.0 }
    }

    fn on_screen(p: Point, size: Size) -> bool {
        Rect { x: p.0, y: p.1, w: size.0, h: size.1 }.overflow(WIN) == 0.0
    }

    #[test]
    fn desk_sits_opposite_the_chat_bottom_aligned() {
        let body = body_at(800.0, 600.0);
        let p = desk_slot(body, body, &[], DESK, WIN, HSide::Right, None);
        assert_eq!(p, (800.0 - 14.0 - 240.0, 696.0 - 300.0));
        let p = desk_slot(body, body, &[], DESK, WIN, HSide::Left, None);
        assert_eq!(p, (800.0 + 96.0 + 14.0, 696.0 - 300.0));
    }

    #[test]
    fn desk_goes_further_out_than_the_weather_and_music_cards() {
        let body = body_at(800.0, 600.0);
        // the two stacked cards beside Appy, on the side away from the chat
        let cards = Rect { x: 800.0 - 14.0 - 104.0, y: 696.0 - 218.0, w: 104.0, h: 218.0 };
        let p = desk_slot(body, body, &[cards], DESK, WIN, HSide::Right, None);
        assert_eq!(p, (cards.x - 14.0 - 240.0, 696.0 - 300.0));
        let desk = Rect { x: p.0, y: p.1, w: DESK.0, h: DESK.1 };
        assert!(!desk.intersects(&cards) && !desk.intersects(&body));
        // cards above Appy: the desk still goes beside him, clear of them too
        let above = Rect { x: 796.0, y: 600.0 - 14.0 - 104.0, w: 104.0, h: 104.0 };
        let p = desk_slot(body, body, &[above], DESK, WIN, HSide::Right, None);
        assert_eq!(p.0, 796.0 - 14.0 - 240.0);
    }

    #[test]
    fn desk_slot_avoids_the_memory_panel() {
        let body = body_at(800.0, 600.0);
        // The memory panel covers the spot left of Appy: the desk card goes above him
        let panel = Rect { x: 500.0, y: 400.0, w: 220.0, h: 300.0 };
        let p = desk_slot(body, body, &[], DESK, WIN, HSide::Right, Some(panel));
        assert_eq!(p, (848.0 - 120.0, 600.0 - 14.0 - 300.0));
        let desk = Rect { x: p.0, y: p.1, w: DESK.0, h: DESK.1 };
        assert!(!desk.intersects(&panel));
    }

    #[test]
    fn shots_slot_keeps_clear_of_desk_and_usage() {
        let body = body_at(800.0, 600.0);
        let shots = (372.0, 420.0);
        // the desk card out on the left, the usage card above Appy
        let desk = Rect { x: 800.0 - 14.0 - 240.0, y: 696.0 - 300.0, w: 240.0, h: 300.0 };
        let usage = Rect { x: 742.0, y: 600.0 - 14.0 - 100.0, w: 212.0, h: 100.0 };
        for side in [HSide::Right, HSide::Left] {
            let p = desk_slot(body, body, &[desk, usage], shots, WIN, side, None);
            let r = Rect { x: p.0, y: p.1, w: shots.0, h: shots.1 };
            let case = format!("{side:?}: {p:?}");
            assert!(on_screen(p, shots), "{case}");
            assert!(!r.intersects(&desk), "covers the desk card: {case}");
            assert!(!r.intersects(&usage), "covers the usage card: {case}");
            assert!(!r.intersects(&body), "covers Appy: {case}");
        }
    }

    #[test]
    fn shot_targets_sit_above_the_card_or_below_it_near_the_top() {
        let strip = (372.0, 64.0);
        // room above: just above it, never over any of it
        let card = Rect { x: 400.0, y: 500.0, w: 372.0, h: 420.0 };
        let p = targets_slot(card, strip, WIN);
        assert_eq!(p, (400.0, 500.0 - 10.0 - 64.0));
        let r = Rect { x: p.0, y: p.1, w: strip.0, h: strip.1 };
        assert!(!r.intersects(&card));
        // at the top of the screen: below it
        let card = Rect { x: 400.0, y: 20.0, w: 372.0, h: 420.0 };
        assert_eq!(targets_slot(card, strip, WIN), (400.0, 20.0 + 420.0 + 10.0));
        // a card as tall as the screen: kept on screen, even if it has to cover some
        let card = Rect { x: 1700.0, y: 0.0, w: 372.0, h: 1080.0 };
        let p = targets_slot(card, strip, WIN);
        assert!(on_screen(p, strip), "{p:?}");
    }

    #[test]
    fn a_held_card_holds_both_coordinates() {
        let size = (372.0, 420.0);
        assert_eq!(hold_target((300.0, 200.0), size, WIN), (300.0, 200.0));
        // kept on screen (a window that shrank)
        assert_eq!(hold_target((1700.0, 900.0), size, WIN), (1920.0 - 372.0, 1080.0 - 420.0));
    }

    #[test]
    fn a_tall_desk_card_slides_down_to_stay_on_screen() {
        // Appy near the top: bottom-aligned with him, the card would stick out the top
        let body = body_at(800.0, 40.0);
        let tall = (320.0, 420.0);
        let p = desk_slot(body, body, &[], tall, WIN, HSide::Right, None);
        assert_eq!(p, (800.0 - 14.0 - 320.0, 0.0));
    }

    /// The open chat panel beside the body (22 px from it, like the real shell).
    fn open_chat(body: Rect, side: HSide) -> Rect {
        let x = match side {
            HSide::Right => body.x + body.w + 22.0,
            HSide::Left => body.x - 22.0 - 290.0,
        };
        Rect { x, y: body.y + body.h - 300.0, w: 290.0, h: 310.0 }
    }

    #[test]
    fn desk_never_covers_the_open_chat_near_the_side_edges() {
        for size in [(240.0, 300.0), (320.0, 420.0)] {
            for (x, side) in [(0.0, HSide::Right), (1824.0, HSide::Left)] {
                for y in [400.0, 600.0, 900.0] {
                    let body = body_at(x, y);
                    let chat = open_chat(body, side);
                    let p = desk_slot(body, body, &[chat], size, WIN, side, None);
                    let desk = Rect { x: p.0, y: p.1, w: size.0, h: size.1 };
                    let case = format!("{size:?} at {x},{y} {side:?}: {p:?}");
                    assert!(on_screen(p, size), "{case}");
                    assert!(!desk.intersects(&chat), "covers the chat: {case}");
                    assert!(!desk.intersects(&body), "covers Appy: {case}");
                }
            }
        }
    }

    #[test]
    fn desk_goes_below_in_the_top_left_corner_with_the_chat_open() {
        let body = body_at(0.0, 0.0);
        let p = desk_slot(body, body, &[], DESK, WIN, HSide::Right, None);
        assert_eq!(p, (0.0, 96.0 + 14.0));
        // ...before the far side of the open chat
        let chat = open_chat(body, HSide::Right);
        let p = desk_slot(body, body, &[chat], DESK, WIN, HSide::Right, None);
        assert_eq!(p, (0.0, chat.y + chat.h + 14.0));
    }

    #[test]
    fn desk_card_is_always_kept_on_screen() {
        // A small screen where nothing fits cleanly
        let win = (400.0, 300.0);
        let body = body_at(150.0, 100.0);
        let p = desk_slot(body, body, &[], (320.0, 420.0), win, HSide::Right, None);
        assert!(p.0 >= 0.0 && p.1 >= 0.0 && p.0 + 320.0 <= 400.0);
        // and on the real screen, from every corner
        for (x, y) in [(0.0, 0.0), (1824.0, 0.0), (0.0, 984.0), (1824.0, 984.0)] {
            for side in [HSide::Right, HSide::Left] {
                let p = desk_slot(body_at(x, y), body_at(x, y), &[], (320.0, 420.0), WIN, side, None);
                assert!(on_screen(p, (320.0, 420.0)), "{x},{y} {side:?}: {p:?}");
            }
        }
    }

    fn chat_at(x: f64, y: f64) -> Rect {
        Rect {
            x,
            y,
            w: 290.0,
            h: 300.0,
        }
    }

    const PANEL: Size = (360.0, 260.0);

    #[test]
    fn memory_slot_prefers_above() {
        let (p, v) = memory_slot(chat_at(1000.0, 500.0), PANEL, WIN, HSide::Right, VSide::Above, false);
        assert_eq!(v, VSide::Above);
        assert_eq!(p, (1290.0 - 360.0, 500.0 - 10.0 - 260.0));
    }

    #[test]
    fn memory_slot_flips_below_near_the_top() {
        let (p, v) = memory_slot(chat_at(1000.0, 100.0), PANEL, WIN, HSide::Right, VSide::Above, false);
        assert_eq!(v, VSide::Below);
        assert_eq!(p.1, 100.0 + 300.0 + 10.0);
        // and back above once there's room, when not dragging
        let (_, v) = memory_slot(chat_at(1000.0, 500.0), PANEL, WIN, HSide::Right, VSide::Below, false);
        assert_eq!(v, VSide::Above);
    }

    #[test]
    fn memory_slot_hysteresis() {
        let side = |y: f64, current: VSide| {
            memory_slot(chat_at(1000.0, y), PANEL, WIN, HSide::Right, current, true).1
        };
        // above sticks out by 10 (less than FLIP_MARGIN): stays above while dragging
        assert_eq!(side(260.0, VSide::Above), VSide::Above);
        assert_eq!(side(240.0, VSide::Above), VSide::Below); // by 30
        // below, above would have 10px spare: stays below; 20px spare: back above
        assert_eq!(side(280.0, VSide::Below), VSide::Below);
        assert_eq!(side(290.0, VSide::Below), VSide::Above);
        // not dragging: no hysteresis
        assert_eq!(
            memory_slot(chat_at(1000.0, 260.0), PANEL, WIN, HSide::Right, VSide::Above, false).1,
            VSide::Below
        );
    }

    #[test]
    fn memory_slot_aligns_outer_edge_and_clamps() {
        let (p, _) = memory_slot(chat_at(1000.0, 500.0), PANEL, WIN, HSide::Left, VSide::Above, false);
        assert_eq!(p.0, 1000.0);
        let (p, _) = memory_slot(chat_at(0.0, 500.0), PANEL, WIN, HSide::Right, VSide::Above, false);
        assert_eq!(p.0, 0.0);
        let (p, _) = memory_slot(chat_at(1700.0, 500.0), PANEL, WIN, HSide::Left, VSide::Above, false);
        assert_eq!(p.0, 1920.0 - 360.0);
    }

    #[test]
    fn easing_arrives() {
        let (mut p, mut done) = ((0.0, 0.0), false);
        for _ in 0..200 {
            (p, done) = ease_point(p, (300.0, -120.0), 0.2);
            if done {
                break;
            }
        }
        assert!(done);
        assert_eq!(p, (300.0, -120.0));
    }

    #[test]
    fn finds_the_monitor_under_a_point() {
        // The laptop at 0,216 (1536x864) beside a 1920x1080 screen at 1536,0
        let laptop = Rect { x: 0.0, y: 216.0, w: 1536.0, h: 864.0 };
        let hdmi = Rect { x: 1536.0, y: 0.0, w: 1920.0, h: 1080.0 };
        let both = [laptop, hdmi];
        assert_eq!(monitor_at((100.0, 500.0), &both), Some(0));
        assert_eq!(monitor_at((1536.0, 100.0), &both), Some(1)); // the shared edge
        assert_eq!(monitor_at((100.0, 100.0), &both), None); // above the laptop: no screen
        assert_eq!(monitor_at((4000.0, 100.0), &both), None);
    }

    #[test]
    fn desk_card_holds_its_top_while_hovered() {
        let (slot, now) = ((40.0, 100.0), (40.0, 140.0));
        assert_eq!(desk_target(slot, now, (240.0, 300.0), (1000.0, 800.0), false), slot);
        assert_eq!(desk_target(slot, now, (240.0, 300.0), (1000.0, 800.0), true), (40.0, 140.0));
        // kept on screen when it grows past the bottom
        assert_eq!(desk_target(slot, (40.0, 700.0), (240.0, 300.0), (1000.0, 800.0), true), (40.0, 500.0));
    }
}
