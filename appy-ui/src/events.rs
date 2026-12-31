//! How each backend event changes the state and the chat log.

use std::rc::Rc;
use std::time::{Duration, Instant};

use gtk4::glib;
use gtk4::prelude::*;

use crate::app::App;
use crate::chat::format_live_dots;
use crate::desk::DeskChange;
use crate::protocol::{AppyState, BackendEvent, ClientEvent, Widget};
use crate::state::{ActiveStatus, Card, SharedState, Spot};
use crate::card::CardKind;

/// Lets the card render scaled-down for a couple of frames so its CSS pop-in runs.
const CARD_POP_DELAY: Duration = Duration::from_millis(30);

/// Safety net: stop the talking bounce if the backend never sends the final "idle".
const MAX_SPEAKING: Duration = Duration::from_secs(30);

/// Rough on-screen talking time for a reply, used when the backend doesn't report TTS
/// playback itself (e.g. dev/mock_backend.py). The real backend sends speaking/idle.
fn estimated_speaking_time(text: &str) -> Duration {
    Duration::from_millis((1600 + text.len() as u64 * 35).min(5500))
}

impl App {
    pub fn on_backend(&self, ev: BackendEvent) {
        let now = Instant::now();
        let mut s = self.state.borrow_mut();

        // Activity keeps the chat open for a bit; a silent sync shouldn't
        if !ev.is_silent_sync() {
            s.trigger_voice_cooldown(now);
        }

        match ev {
            BackendEvent::Wake => {
                s.finish_active_status();
                s.state = AppyState::Listening;
            }
            BackendEvent::Backdrop { light: Some(light) } => self.ui.set_inverted(light),
            BackendEvent::Backdrop { light: None } => s.spot = Spot::default(),
            BackendEvent::Transcript { text, is_final } => {
                s.state = AppyState::Listening;
                if is_final {
                    self.ui.input.buffer.set_text("");
                    self.ui.chat.push_bubble(&text, true);
                    s.message_count += 1;
                } else {
                    self.ui.input.buffer.set_text(&text);
                }
            }
            BackendEvent::Status { state, label } => self.apply_status(&mut s, state, &label, now),
            BackendEvent::Response { text, expression } => {
                s.finish_active_status();
                s.expression = expression;
                // Not over "listening": he's talked over, and says nothing for now
                if !matches!(s.state, AppyState::Speaking | AppyState::Listening) {
                    s.state = AppyState::Speaking;
                    s.talk_phase = 0.0;
                    s.speaking_until = Some(now + estimated_speaking_time(&text));
                }
                self.ui.chat.push_bubble(&text, false);
                s.message_count += 1;
            }
            BackendEvent::ResponseCut { text, bubbles } => {
                self.ui.chat.cut_bubbles(&text, bubbles);
            }
            BackendEvent::Effort { value } => {
                s.effort = value;
                self.ui.input.effort.show(value);
            }
            BackendEvent::Mode { value } => {
                // Switch the face right away; the next reply (if any) sets its own
                s.mode = value;
                s.expression = value.resting_expression();
            }
            BackendEvent::Context { tokens, limit } => {
                self.ui.input.compact.set_context(tokens, limit);
            }
            BackendEvent::Widget(Widget::Weather(report)) => {
                self.ui.card.set(&report);
                self.show_card(&mut s, CardKind::Weather, now);
            }
            BackendEvent::Widget(Widget::Music(track)) => {
                self.ui.music_card.set(&track);
                self.show_card(&mut s, CardKind::Music, now);
            }
            BackendEvent::MemoryProposals { items } => self.ui.memory.set_items(&items),
            BackendEvent::MemoryCommitted {
                kind,
                summary,
                facts,
                dropped,
                commit,
            } => {
                let tx = self.sender();
                let undo: Rc<dyn Fn(Vec<String>)> = Rc::new(move |commits| {
                    let _ = tx.send(ClientEvent::MemoryUndo { commits });
                });
                self.ui.chat.push_memory(kind, &summary, facts, dropped, &commit, undo);
            }
            BackendEvent::MemoryError { text } => self.ui.chat.push_notice(&text),
            BackendEvent::MemorySettings { auto_approve } => s.auto_approve = Some(auto_approve),
            // Opens on the first card; later ones replace its content in place
            BackendEvent::Widget(Widget::Desk(card)) => {
                self.ui.desk.set(&card);
                self.show_card(&mut s, CardKind::Desk, now);
            }
            // Asked for, it stays (sticky); announced, it flies back like the weather card
            BackendEvent::Widget(Widget::Usage(card)) => {
                // a card he asked for stays put when a warning refreshes it
                let kept_up = s.cards[CardKind::Usage.index()]
                    .as_ref()
                    .is_some_and(|c| c.sticky && c.leaving_since.is_none());
                self.ui.usage.set(&card);
                self.show_card(&mut s, CardKind::Usage, now);
                if let Some(shown) = s.cards[CardKind::Usage.index()].as_mut() {
                    shown.sticky = card.sticky || kept_up;
                }
            }
            BackendEvent::UsageCardClose => {
                if let Some(card) = s.cards[CardKind::Usage.index()].as_mut() {
                    card.dismiss(now);
                }
            }
            BackendEvent::DeskCardClose => {
                if let Some(card) = s.cards[CardKind::Desk.index()].as_mut() {
                    card.dismiss(now);
                }
            }
            BackendEvent::DeskCommitted {
                kind,
                summary,
                commit,
                what,
                detail,
                new_project,
            } => {
                let tx = self.sender();
                let undo: Rc<dyn Fn(Vec<String>)> = Rc::new(move |commits| {
                    let _ = tx.send(ClientEvent::DeskUndo { commits });
                });
                let change = DeskChange { kind, what, detail, new_project, summary, commit };
                self.ui.chat.push_desk(&change, undo);
            }
            BackendEvent::Note { text, at, .. } => self.ui.chat.push_tablet_note(&text, &at),
            // Opens on the first list; later ones refresh it in place
            BackendEvent::Screenshots { items, selected } => {
                // one sent before the brain heard of the ✕ doesn't bring the card back
                if !self.ui.shots.just_closed() {
                    self.ui.shots.set(&items, selected.as_deref());
                    self.show_card(&mut s, CardKind::Screenshots, now);
                }
            }
            // Also the brain's answer to the ✕: a card already leaving or gone is left be
            BackendEvent::ScreenshotsClose => {
                if let Some(card) = s.cards[CardKind::Screenshots.index()].as_mut() {
                    card.dismiss(now);
                }
            }
            BackendEvent::ScreenshotSent { id, to, error } => {
                self.ui.shots.sent(&id, to, error.as_deref());
            }
            BackendEvent::DeskError { text } => {
                // A failed tick comes back un-struck when the backend re-sends the card
                self.ui.desk.forget_ticks();
                self.ui.chat.push_notice(&text);
            }
        }

        self.sync_pill(&s);
        self.ui.mascot.queue_draw();
    }

    /// Pop a card out of Appy (or keep the current one up longer, or bring it back if
    /// it's on its way back in).
    fn show_card(&self, s: &mut SharedState, kind: CardKind, now: Instant) {
        let shell = self.ui.card_shell(kind);
        if let Some(card) = s.cards[kind.index()].as_mut() {
            card.refresh(now);
        } else {
            // Start inside the mascot and fly out to its slot (see tick.rs). Visible
            // first: a hidden card measures 0 x 0
            shell.appear();
            let body = self.body_on_screen(s);
            let (cx, cy) = body.center();
            let (w, h) = self.ui.card_size(kind);
            let start = (cx - w * 0.5, cy - h * 0.5);
            s.cards[kind.index()] = Some(Card::new(start, now));
            self.ui.move_card(kind, start);

            // A little recoil, as if Appy tossed it
            let toward_left = self.card_slot(s, kind).0 < body.x;
            s.wobble.kick(if toward_left { -7.0 } else { 7.0 }, 5.0);
        }

        let root = shell.root.clone();
        glib::timeout_add_local_once(CARD_POP_DELAY, move || root.add_css_class("shown"));
        s.last_input_region = None;
    }

    fn apply_status(&self, s: &mut SharedState, next: AppyState, label: &str, now: Instant) {
        if next.is_busy() {
            // Repeated "thinking" keeps the existing pill (and its timer) running
            let same_pill = s.active_status.as_ref().is_some_and(|a| a.state == next);
            if !same_pill {
                s.finish_active_status();
                let word = next.live_status_text().unwrap_or(label);
                let pill = self.ui.chat.push_status(&format_live_dots(word, 0));
                s.active_status = Some(ActiveStatus {
                    state: next,
                    label: pill,
                    started: now,
                });
            }
        } else {
            s.finish_active_status();
        }

        match next {
            // The ring stays lit until the smaller context size arrives
            AppyState::Compacting => self.ui.input.compact.set_pending(now),
            AppyState::Speaking => {
                if s.state != AppyState::Speaking {
                    s.talk_phase = 0.0;
                }
                s.speaking_until = Some(now + MAX_SPEAKING);
            }
            AppyState::Idle => {
                s.speaking_until = None;
                s.talk_phase = 0.0;
            }
            _ => {}
        }
        s.state = next;
    }
}
