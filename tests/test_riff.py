"""Riff's MPRIS client, against a fake session bus."""
import contextlib
import io
import unittest

from riff import (BUS_NAME, ActivePlayer, JeepneyBus, Riff, RiffError, RiffNotRunning,
                  SpotifydPlayer, _variant)


class FakeBus:
    def __init__(self, owner=True, props=None):
        self.owner = owner
        self.props = dict(props or {})
        self.calls: list[tuple] = []
        self.sets: list[tuple] = []

    def has_owner(self, name):
        assert name == BUS_NAME
        return self.owner() if callable(self.owner) else self.owner

    def call(self, method, *args, signature=""):
        self.calls.append((method, *args))

    def get(self, prop):
        return self.props[prop]

    def set(self, prop, signature, value):
        self.sets.append((prop, signature, value))
        self.props[prop] = value


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.now += s


class RiffTransportTests(unittest.TestCase):
    def test_transport_calls_mpris_methods(self):
        bus = FakeBus()
        riff = Riff(bus=bus)
        riff.play()
        riff.pause()
        riff.next()
        riff.previous()
        self.assertEqual([c[0] for c in bus.calls], ["Play", "Pause", "Next", "Previous"])

    def test_restart_goes_to_the_start_of_the_song_and_plays(self):
        bus = FakeBus(props={"Metadata": {"mpris:trackid": "/com/spotify/track/abc"}, "Position": 5_000_000})
        Riff(bus=bus).restart()
        self.assertEqual(bus.calls, [("SetPosition", "/com/spotify/track/abc", 0), ("Play",)])

    def test_restart_without_a_track_id_seeks_back(self):
        bus = FakeBus(props={"Metadata": {}, "Position": 5_000_000})
        Riff(bus=bus).restart()
        self.assertEqual(bus.calls, [("Seek", -5_000_000), ("Play",)])

    def test_not_running_raises(self):
        riff = Riff(bus=FakeBus(owner=False))
        with self.assertRaises(RiffNotRunning):
            riff.pause()
        with self.assertRaises(RiffNotRunning):
            riff.volume()
        self.assertFalse(riff.is_playing())
        self.assertFalse(riff.is_running())

    def test_not_running_is_a_riff_error(self):
        self.assertTrue(issubclass(RiffNotRunning, RiffError))

    def test_status_and_is_playing(self):
        bus = FakeBus(props={"PlaybackStatus": "Playing"})
        riff = Riff(bus=bus)
        self.assertEqual(riff.status(), "Playing")
        self.assertTrue(riff.is_playing())
        bus.props["PlaybackStatus"] = "Paused"
        self.assertFalse(riff.is_playing())

    def test_is_playing_never_raises(self):
        class Broken(FakeBus):
            def get(self, prop):
                raise OSError("bus gone")
        self.assertFalse(Riff(bus=Broken()).is_playing())

    def test_set_volume_clamps(self):
        bus = FakeBus(props={"Volume": 0.5})
        riff = Riff(bus=bus)
        riff.set_volume(1.7)
        self.assertEqual(bus.props["Volume"], 1.0)
        riff.set_volume(-1)
        self.assertEqual(bus.props["Volume"], 0.0)
        self.assertEqual(bus.sets[0][1], "d")

    def test_volume_reads_property(self):
        self.assertEqual(Riff(bus=FakeBus(props={"Volume": 0.42})).volume(), 0.42)

    def test_shuffle(self):
        bus = FakeBus()
        Riff(bus=bus).shuffle(True)
        self.assertEqual(bus.sets, [("Shuffle", "b", True)])

    def test_set_loop_sets_loopstatus(self):
        bus = FakeBus(props={"LoopStatus": "None"})
        riff = Riff(bus=bus)
        riff.set_loop("Track")
        self.assertEqual(bus.sets, [("LoopStatus", "s", "Track")])
        self.assertEqual(riff.loop(), "Track")

    def test_now_playing_reads_metadata(self):
        bus = FakeBus(props={"Metadata": {
            "xesam:title": "Karma Police",
            "xesam:artist": ["Radiohead"],
            "xesam:album": "OK Computer",
        }})
        self.assertEqual(Riff(bus=bus).now_playing(),
                         {"title": "Karma Police", "artist": "Radiohead", "album": "OK Computer"})

    def test_now_playing_placeholder_is_none(self):
        # Riff fills Metadata with a placeholder while nothing is loaded (seen live)
        bus = FakeBus(props={"Metadata": {"xesam:title": "Not playing", "xesam:artist": [],
                                          "xesam:album": ""}})
        self.assertIsNone(Riff(bus=bus).now_playing())

    def test_now_playing_empty_metadata_is_none(self):
        self.assertIsNone(Riff(bus=FakeBus(props={"Metadata": {}})).now_playing())


class VariantTests(unittest.TestCase):
    def test_unwraps_metadata_variants(self):
        raw = ("a{sv}", {"xesam:title": ("s", "X"), "xesam:artist": ("as", ["A", "B"])})
        self.assertEqual(_variant(raw), {"xesam:title": "X", "xesam:artist": ["A", "B"]})

    def test_unwraps_plain_variant(self):
        self.assertEqual(_variant(("d", 0.5)), 0.5)


class FakeConnection:
    """jeepney blocking connection stand-in: answers or raises as scripted."""

    def __init__(self, reply=None, raises=None):
        self.reply, self.raises = reply, raises
        self.sent = []
        self.closed = False

    def send_and_get_reply(self, msg, timeout=None):
        msg.serialise(serial=1)  # what the real connection does first
        self.sent.append(msg)
        if self.raises:
            raise self.raises
        return self.reply(msg) if callable(self.reply) else self.reply

    def close(self):
        self.closed = True


def ok_reply(msg):
    from jeepney import new_method_return
    return new_method_return(msg)


class JeepneyBusTests(unittest.TestCase):
    def test_method_calls_without_arguments_serialise(self):
        conn = FakeConnection(reply=ok_reply)
        bus = JeepneyBus(connect=lambda: conn)
        for method in ("Play", "Pause", "Next", "Previous"):
            bus.call(method)
        bus.call("Seek", 5_000_000, signature="x")
        self.assertEqual(len(conn.sent), 5)

    def test_dbus_error_reply_becomes_riff_error(self):
        from jeepney import new_error

        conn = FakeConnection(reply=lambda m: new_error(m, "org.freedesktop.DBus.Error.ServiceUnknown"))
        with self.assertRaises(RiffError):
            JeepneyBus(connect=lambda: conn).call("Play")

    def test_timeout_becomes_riff_error_and_reconnects(self):
        conns = [FakeConnection(raises=TimeoutError()), FakeConnection(reply=ok_reply)]
        made = list(conns)
        bus = JeepneyBus(connect=lambda: made.pop(0))
        with self.assertRaises(RiffError):
            bus.call("Play")
        self.assertTrue(conns[0].closed)
        bus.call("Play")  # a fresh connection
        self.assertEqual(len(conns[1].sent), 1)


class SpotifydBus(FakeBus):
    """A bus where spotifyd's MPRIS name carries its PID."""

    def __init__(self, names, **kw):
        super().__init__(**kw)
        self.names = names
        self.bus_name = None

    def list_names(self):
        return list(self.names)

    def has_owner(self, name):
        return name in self.names


class SpotifydPlayerTests(unittest.TestCase):
    def test_finds_its_instance_name(self):
        bus = SpotifydBus(["org.freedesktop.DBus", "org.mpris.MediaPlayer2.spotifyd.instance4242"],
                          props={"PlaybackStatus": "Playing"})
        player = SpotifydPlayer(bus=bus)
        self.assertTrue(player.is_running())
        self.assertEqual(bus.bus_name, "org.mpris.MediaPlayer2.spotifyd.instance4242")
        self.assertTrue(player.is_playing())

    def test_uses_only_its_own_instance(self):
        # A leftover or hand-started spotifyd must not be mistaken for Appy's
        bus = SpotifydBus(["org.mpris.MediaPlayer2.spotifyd.instance111",
                           "org.mpris.MediaPlayer2.spotifyd.instance4242"])
        player = SpotifydPlayer(bus=bus, pid=lambda: 4242)
        self.assertTrue(player.is_running())
        self.assertEqual(bus.bus_name, "org.mpris.MediaPlayer2.spotifyd.instance4242")
        self.assertFalse(SpotifydPlayer(bus=bus, pid=lambda: None).is_running())

    def test_track_uri_is_the_song_its_audio_player_has_loaded(self):
        # spotifyd's MPRIS follows the song its audio player loaded; seen live, the Web API
        # named the song a play asked for while spotifyd still played the one before
        name = "org.mpris.MediaPlayer2.spotifyd.instance4242"
        for trackid, uri in (("/spotify/track/5hnyJvgoWiQUYZttV4wXy6", "spotify:track:5hnyJvgoWiQUYZttV4wXy6"),
                             ("spotify:track:abc", "spotify:track:abc"),
                             ("/org/mpris/MediaPlayer2/TrackList/NoTrack", None), ("", None), (None, None)):
            with self.subTest(trackid=trackid):
                meta = {"mpris:trackid": trackid} if trackid is not None else {}
                player = SpotifydPlayer(bus=SpotifydBus([name], props={"Metadata": meta}))
                self.assertEqual(player.track_uri(), uri)

    def test_track_uri_falls_back_to_spotifyd_s_other_name(self):
        # Seen live 2026-12-03: after a network drop spotifyd reconnected without taking
        # its MPRIS name back; the same player stayed on the bus as rs.spotifyd.instance<pid>
        meta = {"Metadata": {"mpris:trackid": "/spotify/track/779ooI3rBd0CLqCiiJmtVo"}}
        for pid in (lambda: 4242, None):
            with self.subTest(pid=pid):
                bus = SpotifydBus(["rs.spotifyd.instance4242"], props=meta)
                player = SpotifydPlayer(bus=bus, pid=pid)
                self.assertEqual(player.track_uri(), "spotify:track:779ooI3rBd0CLqCiiJmtVo")
                self.assertEqual(bus.bus_name, "rs.spotifyd.instance4242")

    def test_the_fallback_is_only_for_its_own_instance(self):
        bus = SpotifydBus(["rs.spotifyd.instance111"], props={"Metadata": {"mpris:trackid": "spotify:track:x"}})
        with self.assertRaises(RiffNotRunning):
            SpotifydPlayer(bus=bus, pid=lambda: 4242).track_uri()

    def test_track_uri_without_either_name_is_not_running(self):
        with self.assertRaises(RiffNotRunning):
            SpotifydPlayer(bus=SpotifydBus([]), pid=lambda: 4242).track_uri()

    def test_not_running_without_the_name(self):
        player = SpotifydPlayer(bus=SpotifydBus(["rs.spotifyd.instance4242"]))
        self.assertFalse(player.is_running())
        with self.assertRaises(RiffNotRunning) as ctx:
            player.pause()
        self.assertEqual(str(ctx.exception), "My music player isn't playing anything.")


class StubPlayer:
    def __init__(self, name, running=True, status="Paused", now=None):
        self.name, self.running, self._status, self.now = name, running, status, now
        self.calls = []

    def now_playing(self):
        if not self.running:
            raise RiffNotRunning()
        return self.now

    def is_running(self):
        return self.running

    def is_playing(self):
        return self.running and self._status == "Playing"

    def status(self):
        if not self.running:
            raise RiffNotRunning()
        return self._status

    def pause(self):
        self.calls.append("pause")

    def volume(self):
        return 0.5


class ActivePlayerTests(unittest.TestCase):
    def test_prefers_the_one_playing(self):
        appy, riff = StubPlayer("appy"), StubPlayer("riff", status="Playing")
        active = ActivePlayer([appy, riff])
        self.assertIs(active.current(), riff)
        active.pause()
        self.assertEqual(riff.calls, ["pause"])
        self.assertTrue(active.is_playing())

    def test_remembers_the_last_one_that_played(self):
        appy, riff = StubPlayer("appy"), StubPlayer("riff", status="Playing")
        active = ActivePlayer([appy, riff])
        active.current()
        riff._status = "Paused"  # Tudor paused Riff; "resume" should go back to Riff
        self.assertIs(active.current(), riff)
        self.assertFalse(active.is_playing())

    def test_observe_remembers_what_tudor_played_by_hand(self):
        # Appy's player played last via Appy; then Tudor played Riff himself and paused it.
        # "resume" should go back to Riff.
        appy, riff = StubPlayer("appy", status="Playing"), StubPlayer("riff")
        active = ActivePlayer([appy, riff])
        active.current()
        appy._status, riff._status = "Paused", "Playing"
        active.observe()  # the periodic look
        riff._status = "Paused"
        self.assertIs(active.current(), riff)

    def test_falls_back_to_first_running(self):
        appy, riff = StubPlayer("appy", running=False), StubPlayer("riff")
        self.assertIs(ActivePlayer([appy, riff]).current(), riff)

    def test_nothing_running(self):
        active = ActivePlayer([StubPlayer("appy", running=False), StubPlayer("riff", running=False)])
        self.assertFalse(active.is_running())
        self.assertFalse(active.is_playing())
        with self.assertRaises(RiffNotRunning) as ctx:
            active.pause()
        self.assertEqual(str(ctx.exception), "No music player is open.")

    def test_delegates_reads(self):
        self.assertEqual(ActivePlayer([StubPlayer("riff")]).volume(), 0.5)
        self.assertEqual(ActivePlayer([StubPlayer("riff")]).status(), "Paused")


class WatchTests(unittest.TestCase):
    def test_track_changes_are_reported_per_player(self):
        appy = StubPlayer("appy", status="Playing", now={"title": "A", "artist": "X", "album": ""})
        riff = StubPlayer("riff", now={"title": "R", "artist": "Y", "album": ""})
        active = ActivePlayer([appy, riff])
        changes, ticks = [], []
        look = lambda: active.tick(lambda p, now: changes.append((p.name, now["title"])),  # noqa: E731
                                   lambda: ticks.append(1))
        look()
        self.assertEqual(changes, [("appy", "A")])  # Riff is paused: not a play
        look()
        self.assertEqual(changes, [("appy", "A")])  # same song: no change
        appy.now = {"title": "B", "artist": "X", "album": ""}
        riff._status = "Playing"
        look()
        self.assertEqual(changes, [("appy", "A"), ("appy", "B"), ("riff", "R")])
        self.assertEqual(len(ticks), 3)

    def test_a_song_changed_while_paused_counts_once_it_plays(self):
        appy = StubPlayer("appy", now={"title": "A", "artist": "X", "album": ""})
        active = ActivePlayer([appy])
        changes = []
        active.tick(lambda p, now: changes.append(now["title"]))
        self.assertEqual(changes, [])
        appy._status = "Playing"
        active.tick(lambda p, now: changes.append(now["title"]))
        self.assertEqual(changes, ["A"])

    def test_callback_errors_never_stop_the_watch(self):
        appy = StubPlayer("appy", status="Playing", now={"title": "A", "artist": "X", "album": ""})
        active = ActivePlayer([appy])

        def broken(*args):
            raise RuntimeError("bug")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            active.tick(broken, broken)  # logged, not raised
        self.assertIn("RuntimeError", out.getvalue())


if __name__ == "__main__":
    unittest.main()
