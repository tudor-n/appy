import unittest

import presence
from presence import Presence


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class PresenceTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.events = []
        self.p = Presence(on_leave=lambda: self.events.append("leave"),
                          on_arrive=lambda away, voice: self.events.append(
                              ("arrive", away) if not voice else ("arrive by voice", away)),
                          clock=self.clock)

    def test_starts_present_unless_the_screen_is_locked(self):
        self.assertTrue(self.p.is_present())
        self.p.start_state(locked=True)
        self.assertFalse(self.p.is_present())
        self.assertEqual(self.events, [])  # the state at startup is no leaving

    def test_lock_is_leaving_and_unlock_is_arriving_with_the_time_away(self):
        self.p.locked_changed(True)
        self.assertFalse(self.p.is_present())
        self.clock.now += 1500
        self.p.locked_changed(False)
        self.assertTrue(self.p.is_present())
        self.assertEqual(self.events, ["leave", ("arrive", 1500.0)])

    def test_repeated_signals_count_once(self):
        self.p.locked_changed(True)
        self.p.locked_changed(True)
        self.p.locked_changed(False)
        self.p.locked_changed(False)
        self.assertEqual([e if e == "leave" else e[0] for e in self.events], ["leave", "arrive"])

    def test_his_voice_means_hes_here(self):
        # locked, but he talks to Appy (from across the room): he's here, no greeting needed
        self.p.locked_changed(True)
        self.clock.now += 900
        self.p.heard()
        self.assertTrue(self.p.is_present())
        self.assertEqual(self.events, ["leave", ("arrive by voice", 900.0)])
        self.p.heard()  # already here: nothing
        self.assertEqual(len(self.events), 2)

    def test_away_for(self):
        self.assertEqual(self.p.away_for(), 0.0)
        self.p.locked_changed(True)
        self.clock.now += 60
        self.assertEqual(self.p.away_for(), 60.0)

    def test_a_callback_error_doesnt_break_presence(self):
        p = Presence(on_leave=lambda: 1 / 0, on_arrive=lambda away, voice: 1 / 0, clock=self.clock)
        p.locked_changed(True)
        p.locked_changed(False)
        self.assertTrue(p.is_present())


class FakeConn:
    """Just enough of a jeepney blocking connection for ScreenLockWatcher."""

    def __init__(self, active, signals):
        self.active, self.signals, self.sent, self.closed = active, list(signals), [], False

    def send_and_get_reply(self, msg, timeout=None):
        self.sent.append(msg.header.fields)
        return FakeReply((self.active,))

    def filter(self, rule):
        return FakeFilter()

    def recv_until_filtered(self, queue, timeout=None):
        if not self.signals:
            raise TimeoutError
        value = self.signals.pop(0)
        if isinstance(value, Exception):
            raise value
        return FakeReply((value,))

    def close(self):
        self.closed = True


class FakeReply:
    def __init__(self, body):
        self.body = body


class FakeFilter:
    def __enter__(self):
        return "queue"

    def __exit__(self, *exc):
        return False


class ScreenLockWatcherTests(unittest.TestCase):
    def test_reads_the_state_then_follows_the_signals(self):
        seen = []
        conns = [FakeConn(False, [True, False])]
        w = presence.ScreenLockWatcher(on_start=lambda locked: seen.append(("start", locked)),
                                       on_change=lambda locked: seen.append(locked),
                                       connect=lambda: conns.pop(0), unwrap=lambda r: r.body)
        w.run_once(max_waits=3)
        self.assertEqual(seen, [("start", False), True, False])

    def test_a_dropped_bus_ends_the_round_so_it_reconnects(self):
        seen = []
        conn = FakeConn(True, [ConnectionResetError()])
        w = presence.ScreenLockWatcher(on_start=lambda locked: seen.append(("start", locked)),
                                       on_change=seen.append, connect=lambda: conn,
                                       unwrap=lambda r: r.body)
        w.run_once(max_waits=3)
        self.assertEqual(seen, [("start", True)])
        self.assertTrue(conn.closed)


class PresenceTurnTests(unittest.TestCase):
    """What Appy says on a presence change, as a turn for the model (my calls, see
    docs/superpowers/specs/2026-12-04-presence-alarms-proactive-design.md)."""

    def test_a_bye_only_in_banter_and_not_right_after_a_turn(self):
        self.assertIsNotNone(presence.leave_turn(mode="banter", quiet_for=300))
        self.assertIsNone(presence.leave_turn(mode="focus", quiet_for=300))
        self.assertIsNone(presence.leave_turn(mode="banter", quiet_for=20))

    def test_a_greeting_only_after_a_real_break_and_in_banter(self):
        self.assertIsNone(presence.arrive_turn(away=120, mode="banter", hour=10))
        self.assertIsNone(presence.arrive_turn(away=3600, mode="focus", hour=10))
        text = presence.arrive_turn(away=3600 + 1800, mode="banter", hour=10)
        self.assertIn("1 h 30 min", text)
        self.assertIn("morning", text)
        self.assertIn("25 min", presence.arrive_turn(away=1500, mode="banter", hour=15))

    def test_presence_turns_are_marked_as_not_from_tudor(self):
        for text in (presence.leave_turn(mode="banter", quiet_for=300),
                     presence.arrive_turn(away=3600, mode="banter", hour=21)):
            self.assertTrue(text.startswith("[presence]"))
            self.assertIn("one short", text)


class StaleTests(unittest.TestCase):
    def test_a_self_started_turn_is_dropped_if_he_spoke_after_it_or_it_waited(self):
        import main
        self.assertFalse(main.self_started_is_stale(queued_at=100.0, last_user_turn=90.0, now=105.0))
        self.assertTrue(main.self_started_is_stale(queued_at=100.0, last_user_turn=101.0, now=105.0))
        self.assertTrue(main.self_started_is_stale(queued_at=100.0, last_user_turn=0.0,
                                                   now=100.0 + main.SELF_STARTED_FRESH_S + 1))


if __name__ == "__main__":
    unittest.main()
