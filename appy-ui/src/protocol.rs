//! Messages exchanged with the Python backend (WebSocket, port 8001) and the KDE panel
//! pill (HTTP, port 8002), plus the internal events the network thread hands to GTK.
//!
//! Keep these in sync with `ui_bridge.py` / `streaming.py` and `PROTOCOL.md`.

use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

/// A screenshot click or drop that couldn't be written within this long (the socket was
/// down) is dropped: the card already said "Appy didn't answer", and a send minutes
/// later, switching the TV, would be a surprise.
pub const SCREENSHOT_EVENT_TTL: Duration = Duration::from_secs(5);

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AppyState {
    Idle,
    Listening,
    Booting,
    Thinking,
    Compacting,
    Speaking,
}

impl AppyState {
    /// Busy states show the animated dots face and a live status pill in the chat.
    pub fn is_busy(self) -> bool {
        matches!(
            self,
            AppyState::Booting | AppyState::Thinking | AppyState::Compacting
        )
    }

    pub fn live_status_text(self) -> Option<&'static str> {
        match self {
            AppyState::Booting => Some("loading"),
            AppyState::Thinking => Some("thinking"),
            AppyState::Compacting => Some("compacting"),
            _ => None,
        }
    }

    pub fn done_status_text(self) -> &'static str {
        match self {
            AppyState::Booting => "loaded",
            AppyState::Thinking => "thought",
            AppyState::Compacting => "compacted",
            _ => "done",
        }
    }
}

/// Reasoning effort sent to the LLM backend (`reasoning_effort`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
pub enum Effort {
    #[default]
    #[serde(rename = "none")]
    Off,
    #[serde(rename = "low")]
    Low,
    #[serde(rename = "medium")]
    Medium,
    #[serde(rename = "high")]
    High,
}

impl Effort {
    pub const ALL: [Effort; 4] = [Effort::Off, Effort::Low, Effort::Medium, Effort::High];

    pub fn short(self) -> &'static str {
        match self {
            Effort::Off => "off",
            Effort::Low => "low",
            Effort::Medium => "med",
            Effort::High => "high",
        }
    }

    pub fn tooltip(self) -> &'static str {
        match self {
            Effort::Off => "No reasoning (fastest)",
            Effort::Low => "Low reasoning effort",
            Effort::Medium => "Medium reasoning effort",
            Effort::High => "High reasoning effort (slowest)",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Expression {
    #[default]
    Neutral,
    Happy,
    Excited,
    Curious,
    Surprised,
    Focused,
    Skeptical,
    Irritated,
}

/// How Appy talks (tools.VALID_MODES on the Python side). Focus mode shows as the
/// focused face, which the mascot also rests on between replies.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Mode {
    #[default]
    Banter,
    Focus,
}

impl Mode {
    /// The face the mascot relaxes to when nothing else is going on.
    pub fn resting_expression(self) -> Expression {
        match self {
            Mode::Banter => Expression::Neutral,
            Mode::Focus => Expression::Focused,
        }
    }
}

/// Backend -> UI.
#[derive(Debug, Clone, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum BackendEvent {
    /// The mic heard the start of speech.
    Wake,
    /// Whether what's behind Appy is light (theme.rs turns his colours over). None: not
    /// measured yet, so say where he is (`ClientEvent::Placed`).
    Backdrop {
        #[serde(default)]
        light: Option<bool>,
    },
    /// What the user said. `is_final: false` is reserved for live partial transcripts.
    Transcript {
        text: String,
        is_final: bool,
    },
    Status {
        state: AppyState,
        label: String,
    },
    Response {
        text: String,
        #[serde(default)]
        expression: Expression,
    },
    /// He was cut off: his last `bubbles` bubbles become one with what was heard (none if empty).
    ResponseCut {
        text: String,
        bubbles: usize,
    },
    Effort {
        value: Effort,
    },
    /// Appy's mode; sent on connect and whenever it changes.
    Mode {
        value: Mode,
    },
    /// How much of the context the conversation uses; at `limit` it's compacted
    /// automatically. Drives the compact ring on the input pill.
    Context {
        tokens: u64,
        limit: u64,
    },
    /// A card for Appy to pop out next to himself.
    Widget(Widget),
    /// What the consolidator learned and is waiting for review (all of it; empty = none).
    MemoryProposals {
        items: Vec<Proposal>,
    },
    /// Something was just written to long-term memory (or undone): a chat chip.
    MemoryCommitted {
        kind: MemoryKind,
        summary: String,
        /// The sentences the change added and removed (older backends send neither).
        #[serde(default)]
        facts: Vec<String>,
        #[serde(default)]
        dropped: Vec<String>,
        /// The change's commit, so a pill's Undo can name exactly what it holds.
        #[serde(default)]
        commit: String,
    },
    /// A memory action failed (e.g. an undo): shown in the chat.
    MemoryError {
        text: String,
    },
    /// The memory service's settings (sent on connect and after every change).
    MemorySettings {
        auto_approve: bool,
    },
    /// A desk change (task added, ticked, changed, undone...): a chat pill.
    DeskCommitted {
        kind: DeskKind,
        summary: String,
        /// The change's commit, so the pill's Undo can name it.
        #[serde(default)]
        commit: String,
        /// What changed ("task", "note", "spec", "project", ...), for the pill's title.
        #[serde(default)]
        what: String,
        /// The change's line in the unfolded pill ("Fifi: buy tape").
        #[serde(default)]
        detail: String,
        /// The title of a project the change made.
        #[serde(default)]
        new_project: String,
    },
    /// The desk card was asked to close.
    DeskCardClose,
    /// The Claude usage card was asked to close ("put it away").
    UsageCardClose,
    /// A desk action failed: shown in the chat.
    DeskError {
        text: String,
    },
    /// A note typed on the workbench tablet: a "from the tablet" bubble that copies its text
    /// to the clipboard when clicked. `at` is its time ("14:02").
    Note {
        /// The note's id on the tablet (not used by the overlay yet)
        #[allow(dead_code)]
        id: String,
        text: String,
        #[serde(default)]
        at: String,
    },
    /// Open the screenshots card, or refresh it in place (screenshots/panel.py): the
    /// list, newest first, and the thumbnail selected in it.
    Screenshots {
        items: Vec<ScreenshotItem>,
        #[serde(default)]
        selected: Option<String>,
    },
    /// The screenshots card was asked to close.
    ScreenshotsClose,
    /// A screenshot dropped onto a target landed there, or why not (`error`).
    ScreenshotSent {
        /// Which screenshot: the toast answers only the last drop's.
        id: String,
        to: SendTarget,
        #[serde(default)]
        error: Option<String>,
    },
}

impl BackendEvent {
    /// A sync that shouldn't keep the chat open (it isn't Appy saying anything): the
    /// settings, the context size, and the screenshots card's list, close and answers.
    pub fn is_silent_sync(&self) -> bool {
        matches!(
            self,
            BackendEvent::Effort { .. }
                | BackendEvent::Backdrop { .. }
                | BackendEvent::Context { .. }
                | BackendEvent::Mode { .. }
                | BackendEvent::Screenshots { .. }
                | BackendEvent::ScreenshotsClose
                | BackendEvent::ScreenshotSent { .. }
        )
    }
}

/// One screenshot in the panel (`ITEM_FIELDS` in screenshots/library.py). The overlay
/// runs on the brain's machine: `path` and `thumb` are local files it reads itself.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct ScreenshotItem {
    pub id: String,
    pub source: ShotSource,
    /// What the tile says it is ("Screenshot", "Appy", "Whiteboard", "Smartboard").
    pub label: String,
    /// The tooltip (a file name, a caption).
    pub title: String,
    /// When it was taken (Unix seconds).
    pub at: i64,
    /// The full image: copied on a click, dragged out.
    pub path: String,
    /// A small JPEG; "" until the brain has made it (a later list carries it).
    #[serde(default)]
    pub thumb: String,
}

/// Where a screenshot came from.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ShotSource {
    /// Tudor's own screenshots folder.
    Mine,
    /// What Appy took when asked to look.
    Look,
    /// A camera photo of the physical whiteboard.
    Whiteboard,
    /// A page sent back from the Lab Hub's smartboard.
    Smartboard,
    /// Anything newer than this UI: shown with its label like the rest.
    #[serde(other)]
    Other,
}

/// Where a screenshot can be sent (`ui_bridge.SEND_TO`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SendTarget {
    /// The Lab Hub's board on the TV.
    Smartboard,
    /// The workbench tablet.
    Tablet,
    /// A target newer than this UI (in `screenshot_sent`): the toast just says it went.
    #[serde(other)]
    Unknown,
}

/// What a desk pill reports (`DESK_KINDS` in desk_view.py).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DeskKind {
    Add,
    Done,
    Undone,
    Change,
    Delete,
    Undo,
    /// A kind newer than this UI: still shown, without an Undo button.
    #[serde(other)]
    Other,
}

/// One note's pending update: the whole note before and after.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Proposal {
    pub slug: String,
    pub title: String,
    pub summary: String,
    pub before: String,
    pub after: String,
    /// The note changed since this was written; it's being redone against the new one.
    #[serde(default)]
    pub stale: bool,
    /// Why the last decision on it failed (e.g. an edit that broke the note's format).
    #[serde(default)]
    pub error: Option<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MemoryKind {
    Remember,
    Forget,
    Approved,
    Edited,
    Undo,
    /// Committed by the Mac with auto-approve on.
    Auto,
    /// A kind newer than this UI: still shown, without an Undo button.
    #[serde(other)]
    Other,
}

/// What Tudor decided about a proposal.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Decision {
    Accept,
    Deny,
    Edit,
}

/// Cards the backend can ask the UI to show, tagged by `widget`.
#[derive(Debug, Clone, Deserialize)]
#[serde(tag = "widget", rename_all = "snake_case")]
pub enum Widget {
    Weather(WeatherReport),
    Music(MusicReport),
    Desk(DeskCard),
    /// Claude's plan usage (claude_usage.py).
    Usage(UsageCard),
}

/// The Claude usage card: two windows, each with how much is used and when it resets.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct UsageCard {
    /// The 5-hour window; null when nothing's known about it.
    #[serde(default)]
    pub five_hour: Option<UsageWindow>,
    /// The weekly window.
    #[serde(default)]
    pub seven_day: Option<UsageWindow>,
    /// When the numbers came in (Unix seconds); the card says how old they are past 10 min.
    #[serde(default)]
    pub updated_at: Option<i64>,
    /// Asked for: it stays until closed. Announced: it flies back like the weather card.
    #[serde(default)]
    pub sticky: bool,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct UsageWindow {
    /// Percent used; null once the window has reset since the last reading.
    #[serde(default)]
    pub pct: Option<f64>,
    /// When the window resets (Unix seconds).
    #[serde(default)]
    pub resets_at: Option<i64>,
}

/// Which screen the desk card shows.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DeskView {
    #[default]
    Agenda,
    Projects,
    Project,
    /// A view newer than this UI: drawn as the agenda.
    #[serde(other)]
    Unknown,
}

/// A project's tabs.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DeskPart {
    /// What the project is and does, at a glance (made by desk_view.py).
    Overview,
    #[default]
    Spec,
    Tasks,
    Journal,
    Notes,
}

/// The desk card (desk_view.py): one struct for all three views; each fills only its own
/// fields.
#[derive(Debug, Clone, Deserialize)]
pub struct DeskCard {
    pub view: DeskView,
    #[serde(default)]
    pub title: String,
    /// Agenda and the project's tasks tab.
    #[serde(default)]
    pub items: Vec<DeskItem>,
    /// Items the card has no room for.
    #[serde(default)]
    pub more: u32,
    /// Projects view.
    #[serde(default)]
    pub projects: Vec<DeskProject>,
    /// Project view.
    #[serde(default)]
    pub slug: String,
    #[serde(default)]
    pub part: DeskPart,
    #[serde(default)]
    pub sections: Vec<SpecSection>,
    #[serde(default)]
    pub days: Vec<JournalDay>,
    #[serde(default)]
    pub lines: Vec<NoteLine>,
    /// The overview: what the project is and does (its spec's `about` line, maybe empty),
    /// its open tasks and when it last changed. It also fills `sections` (a few spec
    /// facts), `items` + `more` (the next tasks) and `days` (the newest journal day).
    #[serde(default)]
    pub about: String,
    #[serde(default)]
    pub open: u32,
    #[serde(default)]
    pub changed: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct DeskItem {
    pub id: String,
    pub text: String,
    /// `task` or `reminder` (older backends send neither: drawn like a task).
    #[serde(default)]
    pub kind: String,
    pub label: String,
    /// `high`, `normal` or `low`.
    pub prio: String,
    pub overdue: bool,
    /// The project's title, when the agenda mixes projects.
    #[serde(default)]
    pub project: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct DeskProject {
    pub slug: String,
    pub title: String,
    pub open: u32,
    pub changed: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct SpecSection {
    pub name: String,
    pub lines: Vec<SpecLine>,
}

/// `key` is empty for a plain bullet.
#[derive(Debug, Clone, Deserialize)]
pub struct SpecLine {
    pub key: String,
    pub value: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct JournalDay {
    pub date: String,
    pub entries: Vec<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct NoteLine {
    pub date: String,
    pub text: String,
}

/// What Riff is playing, for the now-playing card (music.rs).
#[derive(Debug, Clone, Deserialize)]
pub struct MusicReport {
    pub title: String,
    pub artist: String,
    pub state: PlaybackState,
    /// The playlist or album it plays from, if any (a small third line on the card).
    #[serde(default)]
    pub context: Option<String>,
    /// The song is on repeat (a small loop mark on the card).
    #[serde(default)]
    pub repeat: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PlaybackState {
    Playing,
    Paused,
    /// Anything newer than this UI: drawn like paused rather than dropping the card.
    #[serde(other)]
    Unknown,
}

/// One day's weather for the card: right now, or a forecast day (`when` set, with the
/// high in `temp_c` and the low in `low_c`).
#[derive(Debug, Clone, Deserialize)]
pub struct WeatherReport {
    pub city: String,
    pub temp_c: f64,
    #[serde(default)]
    pub low_c: Option<f64>,
    /// Short weekday ("Sat") for a forecast; absent or null for right now.
    #[serde(default)]
    pub when: Option<String>,
    pub condition: String,
    pub icon: WeatherIcon,
}

/// Monochrome weather icons the UI knows how to draw (weather.rs).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WeatherIcon {
    Clear,
    ClearNight,
    PartlyCloudy,
    PartlyCloudyNight,
    Cloudy,
    Fog,
    Drizzle,
    Rain,
    Snow,
    Thunder,
    /// Anything newer than this UI: drawn as a cloud rather than dropping the card.
    #[serde(other)]
    Unknown,
}

/// UI -> backend.
#[derive(Debug, Serialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum ClientEvent {
    UserText { text: String },
    SetEffort { effort: Effort },
    /// Fold the conversation so far into a summary now (the input pill's circle button).
    Compact,
    /// Accept, deny or edit (with the full edited note in `text`) one proposal.
    MemoryDecision {
        slug: String,
        decision: Decision,
        #[serde(skip_serializing_if = "Option::is_none")]
        text: Option<String>,
        /// Edit only: the note as the card showed it when editing started.
        #[serde(skip_serializing_if = "Option::is_none")]
        before: Option<String>,
    },
    /// Undo the newest memory change, or exactly `commits` (newest first; the Mac stops
    /// if something newer changed memory in between).
    MemoryUndo {
        #[serde(skip_serializing_if = "Vec::is_empty")]
        commits: Vec<String>,
    },
    /// Turn auto-approve on or off (the panel pill's menu).
    MemoryAutoApprove { on: bool },
    /// Tick an item on the desk card.
    DeskDone { id: String },
    /// Un-tick it again.
    DeskUndone { id: String },
    /// Open a project on the desk card (a project row or tab click).
    DeskOpen {
        slug: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        part: Option<DeskPart>,
    },
    /// Show the projects list (the project view's back button).
    DeskProjects,
    /// Undo the newest desk change, or exactly `commits` (newest first).
    DeskUndo {
        #[serde(skip_serializing_if = "Vec::is_empty")]
        commits: Vec<String>,
    },
    /// The Claude usage card was clicked away, so the backend knows it's no longer up.
    UsageCardClosed,
    /// A thumbnail was clicked: it's the selected one (the overlay copies the image itself).
    /// `at` (not sent) is when, for `is_stale`.
    ScreenshotSelect {
        id: String,
        #[serde(skip)]
        at: Instant,
    },
    /// A thumbnail was dropped onto the Smartboard or Tablet target.
    ScreenshotSend {
        id: String,
        to: SendTarget,
        #[serde(skip)]
        at: Instant,
    },
    /// The screenshots card's ✕ closed it.
    ScreenshotsClosed,
    /// Where Appy is, once he has settled there: `body` and what else of his is up (`avoid`)
    /// as [x, y, w, h] on output `monitor`. The brain looks how light it is around him.
    Placed {
        monitor: String,
        body: [i32; 4],
        avoid: Vec<[i32; 4]>,
    },
}

impl ClientEvent {
    /// Too old to send when the socket finally writes it (a screenshot click or drop past
    /// `SCREENSHOT_EVENT_TTL`); everything else goes out whenever it can.
    pub fn is_stale(&self, now: Instant) -> bool {
        match self {
            ClientEvent::ScreenshotSelect { at, .. } | ClientEvent::ScreenshotSend { at, .. } => {
                now.saturating_duration_since(*at) >= SCREENSHOT_EVENT_TTL
            }
            _ => false,
        }
    }
}

/// Snapshot served to the panel pill at `GET /state`.
#[derive(Debug, Clone, Serialize)]
pub struct PillSyncState {
    pub state: AppyState,
    pub expression: Expression,
    pub msg_count: usize,
    pub minimized: bool,
    /// None until the brain says (or with memory off): the pill hides its toggle.
    pub auto_approve: Option<bool>,
}

impl Default for PillSyncState {
    fn default() -> Self {
        Self {
            state: AppyState::Idle,
            expression: Expression::Neutral,
            msg_count: 0,
            minimized: true,
            auto_approve: None,
        }
    }
}

/// Events delivered from the network thread to the GTK main loop.
#[derive(Debug)]
pub enum UiEvent {
    ToggleOverlay,
    Quit,
    /// The panel pill's "Auto-approve memories" item: flip the current setting.
    ToggleAutoApprove,
    Backend(BackendEvent),
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resting_face_shows_the_mode() {
        assert_eq!(Mode::default(), Mode::Banter);
        assert_eq!(Mode::Banter.resting_expression(), Expression::Neutral);
        assert_eq!(Mode::Focus.resting_expression(), Expression::Focused);
    }

    #[test]
    fn parses_the_irritated_expression() {
        let ev: BackendEvent =
            serde_json::from_str(r#"{"type":"response","text":"Fine.","expression":"irritated"}"#)
                .unwrap();
        assert!(matches!(
            ev,
            BackendEvent::Response {
                expression: Expression::Irritated,
                ..
            }
        ));
    }

    #[test]
    fn parses_backend_events() {
        let ev: BackendEvent =
            serde_json::from_str(r#"{"type":"status","state":"thinking","label":"thinking"}"#)
                .unwrap();
        assert!(matches!(
            ev,
            BackendEvent::Status {
                state: AppyState::Thinking,
                ..
            }
        ));

        let ev: BackendEvent = serde_json::from_str(r#"{"type":"response","text":"hi"}"#).unwrap();
        assert!(matches!(
            ev,
            BackendEvent::Response {
                expression: Expression::Neutral,
                ..
            }
        ));

        let ev: BackendEvent =
            serde_json::from_str(r#"{"type":"response_cut","text":"hi","bubbles":2}"#).unwrap();
        assert!(matches!(ev, BackendEvent::ResponseCut { bubbles: 2, .. }));

        let ev: BackendEvent = serde_json::from_str(r#"{"type":"effort","value":"none"}"#).unwrap();
        assert!(matches!(ev, BackendEvent::Effort { value: Effort::Off }));

        let ev: BackendEvent = serde_json::from_str(r#"{"type":"mode","value":"focus"}"#).unwrap();
        assert!(matches!(ev, BackendEvent::Mode { value: Mode::Focus }));

        let ev: BackendEvent =
            serde_json::from_str(r#"{"type":"context","tokens":4200,"limit":9500}"#).unwrap();
        assert!(matches!(
            ev,
            BackendEvent::Context {
                tokens: 4200,
                limit: 9500
            }
        ));
    }

    #[test]
    fn parses_weather_widget() {
        let ev: BackendEvent = serde_json::from_str(
            r#"{"type":"widget","widget":"weather","city":"Sibiu","temp_c":21.4,"low_c":null,"when":null,"condition":"clear sky","icon":"partly_cloudy_night"}"#,
        )
        .unwrap();
        let BackendEvent::Widget(Widget::Weather(report)) = ev else {
            panic!("wrong variant: {ev:?}");
        };
        assert_eq!(
            (
                report.city.as_str(),
                report.temp_c,
                report.icon,
                report.when
            ),
            ("Sibiu", 21.4, WeatherIcon::PartlyCloudyNight, None)
        );

        // A forecast day; optional fields may also be missing entirely
        let ev: BackendEvent = serde_json::from_str(
            r#"{"type":"widget","widget":"weather","city":"Sibiu","temp_c":5,"low_c":-0.4,"when":"Sat","condition":"light rain","icon":"rain"}"#,
        )
        .unwrap();
        let BackendEvent::Widget(Widget::Weather(report)) = ev else {
            panic!("wrong variant: {ev:?}");
        };
        assert_eq!(
            (report.low_c, report.when.as_deref()),
            (Some(-0.4), Some("Sat"))
        );

        // An icon this UI doesn't know yet still shows the card
        let ev: BackendEvent = serde_json::from_str(
            r#"{"type":"widget","widget":"weather","city":"X","temp_c":1,"condition":"c","icon":"tornado"}"#,
        )
        .unwrap();
        assert!(matches!(
            ev,
            BackendEvent::Widget(Widget::Weather(WeatherReport {
                icon: WeatherIcon::Unknown,
                ..
            }))
        ));
        // Unknown widget kinds are rejected (and logged) rather than misread
        assert!(
            serde_json::from_str::<BackendEvent>(r#"{"type":"widget","widget":"stocks"}"#).is_err()
        );
    }

    #[test]
    fn parses_music_widget() {
        let ev: BackendEvent = serde_json::from_str(
            r#"{"type":"widget","widget":"music","title":"Karma Police","artist":"Radiohead","state":"playing"}"#,
        )
        .unwrap();
        let BackendEvent::Widget(Widget::Music(track)) = ev else {
            panic!("wrong variant: {ev:?}");
        };
        assert_eq!(
            (track.title.as_str(), track.artist.as_str(), track.state),
            ("Karma Police", "Radiohead", PlaybackState::Playing)
        );
    }

    #[test]
    fn music_widget_repeat_defaults_false() {
        let parse = |json: &str| {
            let BackendEvent::Widget(Widget::Music(track)) = serde_json::from_str(json).unwrap()
            else {
                panic!("not a music widget");
            };
            track
        };
        let plain = r#"{"type":"widget","widget":"music","title":"A","artist":"","state":"playing"}"#;
        let looped = r#"{"type":"widget","widget":"music","title":"A","artist":"","state":"playing","repeat":true}"#;
        assert!(!parse(plain).repeat);
        assert!(parse(looped).repeat);
    }

    #[test]
    fn music_widget_context_is_optional() {
        let ev: BackendEvent = serde_json::from_str(
            r#"{"type":"widget","widget":"music","title":"Pain","artist":"Three Days Grace","state":"playing","context":"Gym"}"#,
        )
        .unwrap();
        let BackendEvent::Widget(Widget::Music(track)) = ev else {
            panic!("wrong variant: {ev:?}");
        };
        assert_eq!(track.context.as_deref(), Some("Gym"));
    }

    #[test]
    fn unknown_playback_state_still_parses() {
        let ev: BackendEvent = serde_json::from_str(
            r#"{"type":"widget","widget":"music","title":"A","artist":"","state":"buffering"}"#,
        )
        .unwrap();
        assert!(matches!(
            ev,
            BackendEvent::Widget(Widget::Music(MusicReport {
                state: PlaybackState::Unknown,
                ..
            }))
        ));
    }

    #[test]
    fn unknown_events_fail_to_parse() {
        assert!(serde_json::from_str::<BackendEvent>(r#"{"type":"open_tool"}"#).is_err());
    }

    #[test]
    fn serializes_client_events() {
        let json = serde_json::to_string(&ClientEvent::SetEffort {
            effort: Effort::Medium,
        })
        .unwrap();
        assert_eq!(json, r#"{"type":"set_effort","effort":"medium"}"#);
        let json = serde_json::to_string(&ClientEvent::UserText { text: "yo".into() }).unwrap();
        assert_eq!(json, r#"{"type":"user_text","text":"yo"}"#);
        let json = serde_json::to_string(&ClientEvent::Compact).unwrap();
        assert_eq!(json, r#"{"type":"compact"}"#);
    }

    #[test]
    fn parses_memory_events() {
        let ev: BackendEvent = serde_json::from_str(
            r##"{"type":"memory_proposals","items":[{"slug":"lab","title":"Lab","summary":"added PSU","before":"# Lab\n","after":"# Lab\n- PSU\n","stale":true,"error":"nope"},{"slug":"core","title":"Core","summary":"s","before":"","after":"- a\n"}]}"##,
        )
        .unwrap();
        let BackendEvent::MemoryProposals { items } = ev else {
            panic!("wrong variant: {ev:?}");
        };
        assert_eq!(items.len(), 2);
        assert_eq!((items[0].slug.as_str(), items[0].stale), ("lab", true));
        assert_eq!(items[0].error.as_deref(), Some("nope"));
        assert_eq!((items[1].stale, items[1].error.is_none()), (false, true));

        let ev: BackendEvent = serde_json::from_str(
            r#"{"type":"memory_committed","kind":"approved","summary":"added the HUD"}"#,
        )
        .unwrap();
        assert!(matches!(
            ev,
            BackendEvent::MemoryCommitted {
                kind: MemoryKind::Approved,
                ..
            }
        ));
        let ev: BackendEvent =
            serde_json::from_str(r#"{"type":"memory_committed","kind":"teleported","summary":"x"}"#)
                .unwrap();
        assert!(matches!(
            ev,
            BackendEvent::MemoryCommitted {
                kind: MemoryKind::Other,
                ..
            }
        ));
    }

    #[test]
    fn serializes_memory_client_events() {
        let json = serde_json::to_string(&ClientEvent::MemoryDecision {
            slug: "lab".into(),
            decision: Decision::Accept,
            text: None,
            before: None,
        })
        .unwrap();
        assert_eq!(
            json,
            r#"{"type":"memory_decision","slug":"lab","decision":"accept"}"#
        );
        let json = serde_json::to_string(&ClientEvent::MemoryDecision {
            slug: "lab".into(),
            decision: Decision::Edit,
            text: Some("# Lab\n".into()),
            before: Some("# Old\n".into()),
        })
        .unwrap();
        assert_eq!(
            json,
            r##"{"type":"memory_decision","slug":"lab","decision":"edit","text":"# Lab\n","before":"# Old\n"}"##
        );
        let json = serde_json::to_string(&ClientEvent::MemoryUndo { commits: vec![] }).unwrap();
        assert_eq!(json, r#"{"type":"memory_undo"}"#);
        let json = serde_json::to_string(&ClientEvent::MemoryUndo {
            commits: vec!["c2".into(), "c1".into()],
        })
        .unwrap();
        assert_eq!(json, r#"{"type":"memory_undo","commits":["c2","c1"]}"#);
        let json = serde_json::to_string(&ClientEvent::MemoryAutoApprove { on: true }).unwrap();
        assert_eq!(json, r#"{"type":"memory_auto_approve","on":true}"#);
    }

    #[test]
    fn memory_committed_facts_are_optional() {
        let ev: BackendEvent = serde_json::from_str(
            r#"{"type":"memory_committed","kind":"approved","summary":"s","facts":["A."],"dropped":["B."]}"#,
        )
        .unwrap();
        let BackendEvent::MemoryCommitted { facts, dropped, .. } = ev else {
            panic!("wrong event")
        };
        assert_eq!((facts, dropped), (vec!["A.".to_string()], vec!["B.".to_string()]));
        let ev: BackendEvent =
            serde_json::from_str(r#"{"type":"memory_committed","kind":"undo","summary":"s"}"#)
                .unwrap();
        let BackendEvent::MemoryCommitted { facts, dropped, .. } = ev else {
            panic!("wrong event")
        };
        assert!(facts.is_empty() && dropped.is_empty());
        let ev: BackendEvent = serde_json::from_str(
            r#"{"type":"memory_committed","kind":"auto","summary":"s","commit":"abc"}"#,
        )
        .unwrap();
        assert!(matches!(ev, BackendEvent::MemoryCommitted { ref commit, .. } if commit == "abc"));
        let ev: BackendEvent =
            serde_json::from_str(r#"{"type":"memory_error","text":"Couldn't undo: x"}"#).unwrap();
        assert!(matches!(ev, BackendEvent::MemoryError { ref text } if text == "Couldn't undo: x"));
    }

    #[test]
    fn parses_a_tablet_note() {
        let ev: BackendEvent = serde_json::from_str(
            r#"{"type":"note","id":"n-1","text":"M3 x 12\nfour","at":"14:02"}"#,
        )
        .unwrap();
        assert!(matches!(ev, BackendEvent::Note { ref id, ref text, ref at }
            if id == "n-1" && text == "M3 x 12\nfour" && at == "14:02"));
        let ev: BackendEvent =
            serde_json::from_str(r#"{"type":"note","id":"n-2","text":"x"}"#).unwrap();
        assert!(matches!(ev, BackendEvent::Note { ref at, .. } if at.is_empty()));
    }

    #[test]
    fn parses_memory_settings_and_auto_chips() {
        let ev: BackendEvent =
            serde_json::from_str(r#"{"type":"memory_settings","auto_approve":true}"#).unwrap();
        assert!(matches!(ev, BackendEvent::MemorySettings { auto_approve: true }));
        let ev: BackendEvent =
            serde_json::from_str(r#"{"type":"memory_committed","kind":"auto","summary":"x"}"#)
                .unwrap();
        assert!(matches!(
            ev,
            BackendEvent::MemoryCommitted {
                kind: MemoryKind::Auto,
                ..
            }
        ));
    }

    #[test]
    fn parses_desk_cards() {
        let card = |json: &str| {
            let BackendEvent::Widget(Widget::Desk(card)) = serde_json::from_str(json).unwrap()
            else {
                panic!("not a desk card");
            };
            card
        };
        let agenda = card(
            r#"{"type":"widget","widget":"desk","view":"agenda","title":"TO DO","items":[{"id":"t-1","text":"buy tape","label":"today","prio":"high","overdue":true,"project":null},{"id":"t-2","text":"flash","label":"Fri","prio":"normal","overdue":false,"project":"DUMMY"}],"more":3}"#,
        );
        assert_eq!((agenda.view, agenda.more, agenda.items.len()), (DeskView::Agenda, 3, 2));
        assert!(agenda.items[0].overdue && agenda.items[0].project.is_none());
        assert_eq!(agenda.items[1].project.as_deref(), Some("DUMMY"));

        let projects = card(
            r#"{"type":"widget","widget":"desk","view":"projects","projects":[{"slug":"dummy","title":"DUMMY","open":2,"changed":"2026-12-03"}]}"#,
        );
        assert_eq!(projects.view, DeskView::Projects);
        assert_eq!((projects.projects[0].open, projects.more), (2, 0));

        let spec = card(
            r#"{"type":"widget","widget":"desk","view":"project","slug":"dummy","title":"DUMMY","part":"spec","sections":[{"name":"Servos","lines":[{"key":"count","value":"6"},{"key":"","value":"MG996R"}]}]}"#,
        );
        assert_eq!((spec.view, spec.part), (DeskView::Project, DeskPart::Spec));
        assert_eq!(spec.sections[0].lines[0].key, "count");

        let journal = card(
            r#"{"type":"widget","widget":"desk","view":"project","slug":"dummy","title":"DUMMY","part":"journal","days":[{"date":"2026-12-03","entries":["a","b"]}]}"#,
        );
        assert_eq!((journal.part, journal.days[0].entries.len()), (DeskPart::Journal, 2));

        let notes = card(
            r#"{"type":"widget","widget":"desk","view":"project","slug":"dummy","title":"DUMMY","part":"notes","lines":[{"date":"2026-12-03","text":"hi"}]}"#,
        );
        assert_eq!((notes.part, notes.lines[0].text.as_str()), (DeskPart::Notes, "hi"));

        let tasks = card(
            r#"{"type":"widget","widget":"desk","view":"project","slug":"dummy","title":"DUMMY","part":"tasks","items":[],"more":0}"#,
        );
        assert_eq!(tasks.part, DeskPart::Tasks);

        let overview = card(
            r#"{"type":"widget","widget":"desk","view":"project","slug":"dummy","title":"DUMMY","part":"overview","about":"A robot arm","sections":[],"items":[],"more":0,"open":4,"changed":"2026-12-03","days":[]}"#,
        );
        assert_eq!(
            (overview.part, overview.about.as_str(), overview.open, overview.changed.as_str()),
            (DeskPart::Overview, "A robot arm", 4, "2026-12-03")
        );

        // A view this UI doesn't know still parses
        let odd = card(r#"{"type":"widget","widget":"desk","view":"calendar"}"#);
        assert_eq!(odd.view, DeskView::Unknown);
    }

    #[test]
    fn parses_desk_events() {
        let ev: BackendEvent = serde_json::from_str(
            r#"{"type":"desk_committed","kind":"done","summary":"Done: x","commit":"abc"}"#,
        )
        .unwrap();
        assert!(matches!(
            ev,
            BackendEvent::DeskCommitted { kind: DeskKind::Done, ref commit, .. } if commit == "abc"
        ));
        let ev: BackendEvent =
            serde_json::from_str(r#"{"type":"desk_committed","kind":"teleported","summary":"x"}"#)
                .unwrap();
        assert!(matches!(
            ev,
            BackendEvent::DeskCommitted { kind: DeskKind::Other, ref commit, .. } if commit.is_empty()
        ));
        let ev: BackendEvent = serde_json::from_str(r#"{"type":"desk_card_close"}"#).unwrap();
        assert!(matches!(ev, BackendEvent::DeskCardClose));
        let ev: BackendEvent =
            serde_json::from_str(r#"{"type":"desk_error","text":"Couldn't undo: x"}"#).unwrap();
        assert!(matches!(ev, BackendEvent::DeskError { ref text } if text == "Couldn't undo: x"));
    }

    #[test]
    fn serializes_desk_client_events() {
        let json = serde_json::to_string(&ClientEvent::DeskDone { id: "t-1".into() }).unwrap();
        assert_eq!(json, r#"{"type":"desk_done","id":"t-1"}"#);
        let json = serde_json::to_string(&ClientEvent::DeskUndone { id: "t-1".into() }).unwrap();
        assert_eq!(json, r#"{"type":"desk_undone","id":"t-1"}"#);
        let json = serde_json::to_string(&ClientEvent::DeskProjects).unwrap();
        assert_eq!(json, r#"{"type":"desk_projects"}"#);
        let json = serde_json::to_string(&ClientEvent::DeskOpen {
            slug: "dummy".into(),
            part: None,
        })
        .unwrap();
        assert_eq!(json, r#"{"type":"desk_open","slug":"dummy"}"#);
        let json = serde_json::to_string(&ClientEvent::DeskOpen {
            slug: "dummy".into(),
            part: Some(DeskPart::Journal),
        })
        .unwrap();
        assert_eq!(json, r#"{"type":"desk_open","slug":"dummy","part":"journal"}"#);
        let json = serde_json::to_string(&ClientEvent::DeskUndo { commits: vec![] }).unwrap();
        assert_eq!(json, r#"{"type":"desk_undo"}"#);
        let json = serde_json::to_string(&ClientEvent::DeskUndo {
            commits: vec!["c2".into(), "c1".into()],
        })
        .unwrap();
        assert_eq!(json, r#"{"type":"desk_undo","commits":["c2","c1"]}"#);
    }

    #[test]
    fn parses_usage_card() {
        let json = r#"{"type":"widget","widget":"usage","five_hour":{"pct":81.0,"resets_at":1765550400},
            "seven_day":null,"updated_at":1765540000,"sticky":true}"#;
        let BackendEvent::Widget(Widget::Usage(card)) = serde_json::from_str(json).unwrap() else {
            panic!("not a usage card");
        };
        assert_eq!(
            card,
            UsageCard {
                five_hour: Some(UsageWindow { pct: Some(81.0), resets_at: Some(1765550400) }),
                seven_day: None,
                updated_at: Some(1765540000),
                sticky: true,
            }
        );
        let json = r#"{"type":"widget","widget":"usage","five_hour":{"pct":null,"resets_at":5}}"#;
        let BackendEvent::Widget(Widget::Usage(card)) = serde_json::from_str(json).unwrap() else {
            panic!("not a usage card");
        };
        assert_eq!(card.five_hour.unwrap().pct, None);
        assert!(!card.sticky);
        let ev: BackendEvent = serde_json::from_str(r#"{"type":"usage_card_close"}"#).unwrap();
        assert!(matches!(ev, BackendEvent::UsageCardClose));
        let json = serde_json::to_string(&ClientEvent::UsageCardClosed).unwrap();
        assert_eq!(json, r#"{"type":"usage_card_closed"}"#);
    }

    #[test]
    fn screenshots_messages_parse() {
        let json = r#"{"type":"screenshots","items":[
            {"id":"m-1","source":"mine","label":"Screenshot","title":"cad","at":100,"path":"/x/a.png","thumb":""},
            {"id":"a-2","source":"look","label":"Appy","title":"a look","at":90,"path":"/x/b.jpg"},
            {"id":"p-3","source":"phone","label":"Phone","title":"?","at":80,"path":"/x/c.png","thumb":"/t/c.jpg"}
        ],"selected":null}"#;
        let BackendEvent::Screenshots { items, selected } = serde_json::from_str(json).unwrap() else {
            panic!("not a screenshots list");
        };
        assert_eq!(selected, None);
        assert_eq!(items.len(), 3);
        assert_eq!(items[0].source, ShotSource::Mine);
        assert_eq!(items[0].thumb, "");
        assert_eq!(items[1].thumb, "");
        assert_eq!(items[1].source, ShotSource::Look);
        assert_eq!(items[2].source, ShotSource::Other);
        assert_eq!(items[0].at, 100);
        let ev: BackendEvent = serde_json::from_str(r#"{"type":"screenshots_close"}"#).unwrap();
        assert!(matches!(ev, BackendEvent::ScreenshotsClose));
        let json = r#"{"type":"screenshot_sent","id":"m-1","to":"tablet","error":null}"#;
        let BackendEvent::ScreenshotSent { id, to, error } = serde_json::from_str(json).unwrap() else {
            panic!("not screenshot_sent");
        };
        assert_eq!((id.as_str(), to, error), ("m-1", SendTarget::Tablet, None));
    }

    #[test]
    fn screenshot_client_events_serialize() {
        let v = serde_json::to_value(ClientEvent::ScreenshotSend {
            id: "m-1".into(),
            to: SendTarget::Smartboard,
            at: std::time::Instant::now(),
        })
        .unwrap();
        assert_eq!(v, serde_json::json!({"type":"screenshot_send","id":"m-1","to":"smartboard"}));
        let v = serde_json::to_value(ClientEvent::ScreenshotsClosed).unwrap();
        assert_eq!(v, serde_json::json!({"type":"screenshots_closed"}));
        let v = serde_json::to_value(ClientEvent::ScreenshotSelect {
            id: "m-1".into(),
            at: std::time::Instant::now(),
        })
        .unwrap();
        assert_eq!(v, serde_json::json!({"type":"screenshot_select","id":"m-1"}));
    }

    #[test]
    fn stale_screenshot_events_are_dropped() {
        // a drop that already said "Appy didn't answer" isn't carried out on reconnect
        use std::time::{Duration, Instant};
        let t0 = Instant::now();
        let send = ClientEvent::ScreenshotSend { id: "m-1".into(), to: SendTarget::Tablet, at: t0 };
        assert!(!send.is_stale(t0 + Duration::from_millis(4_900)));
        assert!(send.is_stale(t0 + Duration::from_millis(5_100)));
        let select = ClientEvent::ScreenshotSelect { id: "m-1".into(), at: t0 };
        assert!(select.is_stale(t0 + Duration::from_secs(6)));
        // everything else keeps today's behaviour: sent whenever the socket is back
        assert!(!ClientEvent::ScreenshotsClosed.is_stale(t0 + Duration::from_secs(600)));
        assert!(!ClientEvent::UserText { text: "yo".into() }.is_stale(t0 + Duration::from_secs(600)));
    }

    #[test]
    fn an_unknown_send_target_still_parses() {
        let json = r#"{"type":"screenshot_sent","id":"m-1","to":"fridge","error":null}"#;
        let BackendEvent::ScreenshotSent { to, .. } = serde_json::from_str(json).unwrap() else {
            panic!("not screenshot_sent");
        };
        assert_eq!(to, SendTarget::Unknown);
    }

    #[test]
    fn silent_syncs_leave_the_chat_alone() {
        // the screenshots card's list, its close (the brain answers every ✕ with one) and
        // a drop's answer show on the card, not by popping the chat open
        for json in [
            r#"{"type":"screenshots","items":[],"selected":null}"#,
            r#"{"type":"screenshots_close"}"#,
            r#"{"type":"screenshot_sent","id":"m-1","to":"tablet","error":"not listed"}"#,
            r#"{"type":"effort","value":"low"}"#,
            r#"{"type":"context","tokens":1,"limit":2}"#,
        ] {
            let ev: BackendEvent = serde_json::from_str(json).unwrap();
            assert!(ev.is_silent_sync(), "{json}");
        }
        let ev: BackendEvent = serde_json::from_str(r#"{"type":"wake"}"#).unwrap();
        assert!(!ev.is_silent_sync());
    }

    #[test]
    fn serializes_pill_state() {
        let json = serde_json::to_string(&PillSyncState::default()).unwrap();
        assert_eq!(
            json,
            r#"{"state":"idle","expression":"neutral","msg_count":0,"minimized":true,"auto_approve":null}"#
        );
    }
}
