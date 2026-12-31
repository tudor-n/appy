"""Appy's background player (spotifyd): command line, start/stop, login."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import player
from player import BackgroundPlayer


class FakeProc:
    pid = 1234

    def __init__(self, exits_on_terminate=True):
        self.exits_on_terminate = exits_on_terminate
        self.terminated = self.killed = False

    def poll(self):
        return 0 if (self.killed or (self.terminated and self.exits_on_terminate)) else None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        if self.poll() is None:
            raise subprocess.TimeoutExpired("spotifyd", timeout)
        return 0

    def kill(self):
        self.killed = True


class BackgroundPlayerTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.binary = self.dir / "spotifyd"
        self.binary.write_text("#!/bin/sh\n")
        self.binary.chmod(0o755)
        self.cache = self.dir / "cache"
        self.launched = []
        self.proc = FakeProc()

    def popen(self, cmd, **kw):
        self.launched.append((cmd, kw))
        return self.proc

    def player(self, binary=None):
        return BackgroundPlayer(binary=binary or self.binary, cache=self.cache, popen=self.popen)

    def login(self):
        (self.cache / "oauth").mkdir(parents=True)
        (self.cache / "oauth" / "credentials.json").write_text("{}")

    def test_command_line(self):
        self.assertEqual(self.player().command(), [
            str(self.binary), "--no-daemon", "--use-mpris", "--device-name", "Appy",
            "--device-type", "computer", "--backend", "pulseaudio", "--bitrate", "320",
            "--volume-normalisation", "--disable-discovery", "--cache-path", str(self.cache),
        ])

    def song(self, name, size, mtime):
        path = self.cache / name[:2] / name[2:]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        os.utime(path, (mtime, mtime))
        return path

    def test_only_the_oldest_songs_go_when_the_cache_is_full(self):
        # spotifyd's own --max-cache-size counts the login and the volume too, and they're the oldest
        # files there: the first to go
        self.login()
        login = self.cache / "oauth" / "credentials.json"
        volume, other = self.cache / "volume", self.cache / "ab" / "notes.txt"
        old, mid, new = (self.song("ab" + c * 38, 100, t) for c, t in (("1", 1000), ("2", 2000), ("3", 3000)))
        for path in (volume, other):
            path.write_bytes(b"x" * 100)
        for path in (login, volume, other):
            os.utime(path, (1, 1))
        with mock.patch.object(player, "MAX_CACHE_BYTES", 250):
            self.assertTrue(self.player().start())
        self.assertEqual([p.exists() for p in (login, volume, other, old, mid, new)],
                         [True, True, True, False, True, True])

    def test_a_song_that_cant_be_deleted_doesnt_stop_the_music(self):
        self.login()
        self.song("ab" + "1" * 38, 100, 1000)
        with mock.patch.object(player, "MAX_CACHE_BYTES", 10), \
                mock.patch.object(player.Path, "unlink", side_effect=PermissionError):
            self.player()._trim_songs()  # no error

    def test_a_long_log_is_set_aside_at_the_start(self):
        # 11 MB in its first month, and nothing ever took any of it away
        self.login()
        log, old = self.dir / "spotifyd.log", self.dir / "spotifyd.log.1"
        log.write_bytes(b"x" * 100)
        self.player().start()
        self.assertEqual((log.stat().st_size, old.exists()), (100, False))
        log.write_bytes(b"x" * 3_000_000)
        self.player().start()
        self.assertEqual((log.stat().st_size, old.stat().st_size), (0, 3_000_000))

    def test_starts_when_installed_and_logged_in(self):
        self.login()
        player = self.player()
        self.assertTrue(player.start())
        self.assertEqual(self.launched[0][0], player.command())
        self.assertTrue(player.running())

    def test_missing_binary_does_not_start(self):
        self.login()
        player = self.player(binary=self.dir / "nope")
        self.assertFalse(player.start())
        self.assertEqual(self.launched, [])
        self.assertIn("not installed", player.problem)

    def test_missing_login_does_not_start(self):
        player = self.player()
        self.assertFalse(player.start())
        self.assertEqual(self.launched, [])
        self.assertIn("spotify-login", player.problem)

    def test_logged_in_means_credentials_exist(self):
        player = self.player()
        self.assertFalse(player.logged_in())
        self.login()
        self.assertTrue(player.logged_in())

    def test_stop_terminates(self):
        self.login()
        player = self.player()
        player.start()
        player.stop()
        self.assertTrue(self.proc.terminated)
        self.assertFalse(self.proc.killed)
        self.assertFalse(player.running())

    def test_stop_kills_a_stuck_player(self):
        self.login()
        self.proc = FakeProc(exits_on_terminate=False)
        player = self.player()
        player.start()
        player.stop()
        self.assertTrue(self.proc.killed)

    def test_stop_without_start_is_harmless(self):
        self.player().stop()

    def test_dies_with_appy(self):
        # PR_SET_PDEATHSIG: if Appy crashes or is killed, the kernel stops spotifyd too
        self.login()
        self.player().start()
        self.assertTrue(callable(self.launched[0][1].get("preexec_fn")))

    def test_pid_and_pidfile(self):
        self.login()
        self.proc.pid = 4242
        player = self.player()
        player.start()
        self.assertEqual(player.pid(), 4242)
        self.assertEqual((self.cache / "spotifyd.pid").read_text(), "4242")
        player.stop()
        self.assertIsNone(player.pid())
        self.assertFalse((self.cache / "spotifyd.pid").exists())

    def test_kills_a_leftover_spotifyd_first(self):
        # One left behind by an Appy that died before it could stop it
        self.login()
        (self.cache / "spotifyd.pid").write_text("777")
        killed = []
        player = BackgroundPlayer(binary=self.binary, cache=self.cache, popen=self.popen,
                                  cmdline=lambda pid: f"{self.binary} --no-daemon --cache-path {self.cache}",
                                  kill=lambda pid, sig: killed.append(pid))
        player.start()
        self.assertEqual(killed, [777])

    def test_leaves_unrelated_processes_alone(self):
        self.login()
        (self.cache / "spotifyd.pid").write_text("777")
        killed = []
        player = BackgroundPlayer(binary=self.binary, cache=self.cache, popen=self.popen,
                                  cmdline=lambda pid: "/usr/bin/firefox",
                                  kill=lambda pid, sig: killed.append(pid))
        player.start()
        self.assertEqual(killed, [])

    def test_authenticate_runs_spotifyd_auth(self):
        runs = []
        ok = self.player().authenticate(run=lambda cmd, **kw: runs.append(cmd) or
                                        subprocess.CompletedProcess(cmd, 0))
        self.assertTrue(ok)
        # its own port: spotifyd's default 8000 is often taken (e.g. by a dev server)
        self.assertEqual(runs, [[str(self.binary), "authenticate", "--cache-path", str(self.cache),
                                 "--oauth-port", "8897"]])

    def test_authenticate_without_binary(self):
        self.assertFalse(self.player(binary=self.dir / "nope").authenticate(
            run=lambda *a, **k: self.fail("must not run")))


if __name__ == "__main__":
    unittest.main()
