//! Black or white: Appy's colours are light on a dark desktop and turned over on a light one,
//! so he never fades into what's behind him. The brain measures that (backdrop.py).
//!
//! The turned stylesheet is made from style.css itself: every grey becomes its opposite, and
//! colours that mean something (orange, green, red) stay.

use std::cell::Cell;

pub type Rgb = (f64, f64, f64);

/// Channels this close together are a grey (Apple's greys lean slightly blue).
const GREY_SPREAD: i32 = 12;
/// What turning over alone gets wrong: his black bubble would be white on a white page.
pub const ON_LIGHT: &str = "\n.bubble-user { background-color: #dcdce1; }\n";
/// How much of the way to the other colours the mascot goes per 60 Hz frame.
const EASE: f64 = 0.16;

thread_local! {
    static WANTED: Cell<bool> = const { Cell::new(false) };
    static LEVEL: Cell<f64> = const { Cell::new(0.0) };
}

/// Turn over (or back). True if that's a change.
pub fn set_inverted(on: bool) -> bool {
    WANTED.with(|w| w.replace(on)) != on
}

/// One frame of the mascot's fade between the two. True while it's going.
pub fn step(frames: f64) -> bool {
    let target = if WANTED.with(Cell::get) { 1.0 } else { 0.0 };
    LEVEL.with(|level| {
        let now = level.get();
        if now == target {
            return false;
        }
        let next = now + (target - now) * (1.0 - (1.0 - EASE).powf(frames));
        level.set(if (target - next).abs() < 0.01 { target } else { next });
        true
    })
}

/// A drawn grey as it is right now, part of the way over during the fade.
pub fn grey((r, g, b): Rgb) -> Rgb {
    let level = LEVEL.with(Cell::get);
    let turn = |c: f64| c + (1.0 - c - c) * level;
    (turn(r), turn(g), turn(b))
}

fn turned([r, g, b]: [i32; 3]) -> [i32; 3] {
    let grey = r.max(g).max(b) - r.min(g).min(b) <= GREY_SPREAD;
    if grey { [255 - r, 255 - g, 255 - b] } else { [r, g, b] }
}

/// `css` with every grey (`#rrggbb`, `rgba(r, g, b, …)`) turned over.
pub fn invert_css(css: &str) -> String {
    let mut out = String::with_capacity(css.len());
    let mut rest = css;
    while let Some(at) = rest.find(['#', 'r']) {
        out.push_str(&rest[..at]);
        rest = &rest[at..];
        let used = if let Some(hex) = rest.strip_prefix('#') {
            hex_colour(hex).map(|rgb| {
                let [r, g, b] = turned(rgb);
                out.push_str(&format!("#{r:02x}{g:02x}{b:02x}"));
                7
            })
        } else if let Some(args) = rest.strip_prefix("rgba(") {
            rgba_colour(args).map(|(rgb, len)| {
                let [r, g, b] = turned(rgb);
                out.push_str(&format!("rgba({r}, {g}, {b}"));
                5 + len
            })
        } else {
            None
        };
        let used = used.unwrap_or_else(|| {
            out.push_str(&rest[..1]);
            1
        });
        rest = &rest[used..];
    }
    out.push_str(rest);
    out
}

fn hex_colour(hex: &str) -> Option<[i32; 3]> {
    let digits = hex.get(..6)?;
    if !digits.bytes().all(|b| b.is_ascii_hexdigit()) {
        return None;
    }
    let n = i32::from_str_radix(digits, 16).ok()?;
    Some([n >> 16 & 255, n >> 8 & 255, n & 255])
}

/// The three channels at the start of `rgba(`'s arguments, and how long they are.
fn rgba_colour(args: &str) -> Option<([i32; 3], usize)> {
    let mut rgb = [0; 3];
    let (mut from, mut end) = (0, 0);
    for (i, channel) in rgb.iter_mut().enumerate() {
        end = from + args[from..].find(',')?;
        *channel = args[from..end].trim().parse().ok()?;
        if i < 2 {
            from = end + 1;
        }
    }
    Some((rgb, end))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn greys_turn_over_and_colours_stay() {
        let css = "a { color: #000000; border: 2px solid #ff9f0a; } \
                   b { background: rgba(232, 230, 230, 0.91); color: #8e8e93; }";
        assert_eq!(
            invert_css(css),
            "a { color: #ffffff; border: 2px solid #ff9f0a; } \
             b { background: rgba(23, 25, 25, 0.91); color: #71716c; }"
        );
    }

    #[test]
    fn everything_that_is_no_colour_is_kept() {
        let css = include_str!("style.css");
        assert_eq!(invert_css(&invert_css(css)), css, "turning twice gives the stylesheet back");
        assert_ne!(invert_css(css), css);
        assert_eq!(invert_css("button#id .r { margin: 0 } /* “r” */"), "button#id .r { margin: 0 } /* “r” */");
    }

    #[test]
    fn the_mascot_fades_all_the_way_over_and_back() {
        let white = (1.0, 1.0, 1.0);
        assert_eq!(grey(white), white);
        assert!(set_inverted(true));
        assert!(!set_inverted(true));
        assert!(step(1.0));
        assert!(grey(white).0 < 1.0 && grey(white).0 > 0.0);
        while step(1.0) {}
        assert_eq!(grey(white), (0.0, 0.0, 0.0));
        set_inverted(false);
        while step(1.0) {}
        assert_eq!(grey(white), white);
    }
}
