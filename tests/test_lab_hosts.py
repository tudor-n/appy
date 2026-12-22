"""The workstation, the NAS and the Mac mini on the Lab Hub (lab_hosts.py): what /proc,
nvidia-smi, pmproxy, LM Studio and the Mac's ssh script say becomes the `workstation`, `nas` and
`mac` cards, the poller never makes the hub wait and marks a host down only after it missed
twice, and the config. Every file read, nvidia-smi, fetch and ssh call is a fake: nothing here
reads this machine's /proc, runs nvidia-smi, or reaches the NAS, the Mac or the network."""
import contextlib
import io
import json
import threading
import unittest
from pathlib import Path
from unittest import mock

import lab_hosts
import lab_hub
from lab_hosts import (HostPoller, mac_card, mac_reader, mac_stats, nas_card, nas_cpu_percent,
                       nas_reader, workstation_reader)

GB = 1024 ** 3


def pmproxy(mounts=("/", "/boot", "/mnt/vault"), capacity=(59643812, 1992552, 960303848),
            used=(8974396, 205860, 8698836), uptime=39654.77, load=0.0099999998,
            idle=158000000, wait=500000, ncpu=4, physmem=16298700, available=15667060):
    """pmproxy's /pmapi/fetch answer, as the NAS gives it (KB per mount and for the memory, the
    CPUs' idle and iowait in ms summed over them)."""
    inst = lambda vals: [{"instance": i, "value": v} for i, v in enumerate(vals)]
    one = lambda name, v: {"name": name, "instances": [{"instance": None, "value": v}]}
    return {"context": 1, "timestamp": 1.0, "values": [
        one("kernel.all.cpu.idle", idle), one("kernel.all.cpu.wait.total", wait),
        one("hinv.ncpu", ncpu), one("mem.physmem", physmem), one("mem.util.available", available),
        {"name": "filesys.capacity", "instances": inst(capacity)},
        {"name": "filesys.used", "instances": inst(used)},
        {"name": "filesys.mountdir", "instances": inst(mounts)},
        {"name": "kernel.all.uptime", "instances": [{"instance": None, "value": uptime}]},
        {"name": "kernel.all.load", "instances": [{"instance": 1, "value": load},
                                                  {"instance": 5, "value": 0.02},
                                                  {"instance": 15, "value": 0}]},
    ]}


MODELS = {"data": [
    {"id": "gemma", "type": "vlm", "state": "loaded", "loaded_context_length": 24576},
    {"id": "google/gemma-4-26b-a4b", "type": "vlm", "state": "not-loaded"},
    {"id": "text-embedding-nomic-embed-text-v1.5", "type": "embeddings", "state": "loaded"},
]}

LMS = [{"type": "llm", "modelKey": "google/gemma-4-26b-a4b", "displayName": "Gemma 4 26B A4B",
        "identifier": "gemma", "status": "generating", "queued": 1, "contextLength": 24576}]


DF = ("Filesystem     1024-blocks      Used Available Capacity  Mounted on\n"
      "/dev/disk3s5     239362496 151346184  55551544    74%    /System/Volumes/Data")
BOOT = "{ sec = 1797000000, usec = 410731 } Sat Dec 19 08:00:00 2026"
TOP = "CPU usage: 5.12% user, 3.40% sys, 91.48% idle"


def stats_out(lms=LMS, busy=(99, 0, 3, 0, 0), in_use=16495165440, total=25769803776, free=25,
              up=f"{BOOT}\n1797086400", df=DF, cpu=TOP):
    gpu = "\n".join(
        f'      "PerformanceStatistics" = {{"Tiler Utilization %"=0,"Device Utilization %"={b},'
        f'"In use system memory"={in_use}}}' for b in busy)
    mem = f"{total}\nSystem-wide memory free percentage: {free}%" if total else ""
    return (f"@lms\n{json.dumps(lms) if lms is not None else ''}\n\n@gpu\n{gpu}\n@mem\n{mem}\n"
            f"@up\n{up}\n@disk\n{df}\n@cpu\n{cpu}\n")


class NasTests(unittest.TestCase):
    def test_the_share_uptime_and_load(self):
        card = nas_card(pmproxy())
        self.assertEqual(card["share"], {"mount": "/mnt/vault", "used": 8698836 * 1024,
                                         "total": 960303848 * 1024})
        self.assertEqual(card["uptime_s"], 39654)
        self.assertEqual(card["load"], 0.01)

    def test_the_memory_is_what_isnt_available(self):
        self.assertEqual(nas_card(pmproxy())["memory"], {"used": (16298700 - 15667060) * 1024,
                                                         "total": 16298700 * 1024})
        self.assertIsNone(nas_card(pmproxy(physmem=None))["memory"])

    def test_the_cpu_is_what_wasnt_idle_between_two_answers(self):
        before = pmproxy(uptime=1000.0, idle=3_000_000, wait=10_000)
        # 60 s on 4 CPUs is 240,000 ms; 180,000 of them idle and 12,000 waiting: 20% busy
        now = pmproxy(uptime=1060.0, idle=3_180_000, wait=22_000)
        self.assertEqual(nas_cpu_percent(before, now), 20)
        self.assertEqual(nas_card(now, before=before)["cpu"], {"percent": 20})
        self.assertIsNone(nas_card(now)["cpu"])  # the first answer: nothing to compare with
        rebooted = pmproxy(uptime=30.0, idle=100_000)
        self.assertIsNone(nas_cpu_percent(now, rebooted))
        self.assertIsNone(nas_cpu_percent(before, pmproxy(uptime=1060.0, idle=None)))

    def test_the_reader_keeps_the_last_answer_for_the_cpu(self):
        answers = [pmproxy(uptime=1000.0, idle=3_000_000, wait=0),
                   pmproxy(uptime=1010.0, idle=3_036_000, wait=0)]  # 36 of 40 s idle
        read = nas_reader("http://nas:44322", fetch=lambda url: answers.pop(0))
        self.assertIsNone(read()["cpu"])
        self.assertEqual(read()["cpu"], {"percent": 10})

    def test_another_share_and_a_missing_one(self):
        self.assertEqual(nas_card(pmproxy(), share="/")["share"]["total"], 59643812 * 1024)
        self.assertIsNone(nas_card(pmproxy(), share="/mnt/nope")["share"])

    def test_not_a_pmproxy_answer_fails(self):
        with self.assertRaises(ValueError):
            nas_card({"error": "no"})

    def test_the_reader_asks_pmproxy_for_the_metrics(self):
        urls = []
        read = nas_reader("http://nas:44322/", fetch=lambda url: urls.append(url) or pmproxy())
        self.assertEqual(read()["share"]["mount"], "/mnt/vault")
        self.assertEqual(urls, ["http://nas:44322/pmapi/fetch?names=" + lab_hosts.NAS_METRICS])


class MacTests(unittest.TestCase):
    def test_the_ssh_script_output(self):
        s = mac_stats(stats_out())
        self.assertEqual(s["lms"], LMS)
        # the median: one reading of 99 while idle is noise
        self.assertEqual(s["gpu"], {"percent": 0, "memory": 16495165440})
        self.assertEqual(s["memory"], {"used": round(25769803776 * 0.75), "total": 25769803776})
        self.assertEqual(s["uptime_s"], 86400)  # the Mac's clock minus its boot time
        # the APFS container: its size, and all that isn't available on it
        self.assertEqual(s["disk"], {"mount": "/", "used": (239362496 - 55551544) * 1024,
                                     "total": 239362496 * 1024})
        self.assertEqual(s["cpu"], {"percent": 9})

    def test_uptime_disk_and_cpu_that_didnt_answer_are_null(self):
        s = mac_stats(stats_out(up="1797086400", df="df: /System/Volumes/Data: No such file", cpu=""))
        self.assertEqual((s["uptime_s"], s["disk"], s["cpu"]), (None, None, None))
        self.assertIsNone(mac_stats(stats_out(up=f"{BOOT}\n1700000000"))["uptime_s"])  # a clock behind

    def test_a_busy_gpu(self):
        self.assertEqual(mac_stats(stats_out(busy=(97, 99, 100, 98, 12)))["gpu"]["percent"], 98)

    def test_parts_that_failed_are_null(self):
        nothing = {"lms": None, "gpu": None, "memory": None, "uptime_s": None, "disk": None, "cpu": None}
        s = mac_stats(stats_out(lms=None, busy=(), total=None, up="", df="", cpu=""))
        self.assertEqual(s, nothing)
        self.assertEqual(mac_stats(""), nothing)
        self.assertIsNone(mac_stats("@lms\nnot json\n@gpu\n@mem\n")["lms"])

    def test_the_model_from_lms_says_if_it_is_generating(self):
        card = mac_card(MODELS["data"], mac_stats(stats_out()))
        self.assertTrue(card["lmstudio"])
        self.assertEqual(card["model"], {"id": "gemma", "key": "google/gemma-4-26b-a4b",
                                         "name": "Gemma 4 26B A4B", "state": "generating",
                                         "queued": 1, "context": 24576})

    def test_without_ssh_the_model_comes_from_the_rest_api(self):
        card = mac_card(MODELS["data"], None)
        self.assertEqual(card["model"], {"id": "gemma", "key": None, "name": "gemma", "state": "loaded",
                                         "queued": None, "context": 24576})
        for part in ("gpu", "memory", "uptime_s", "disk", "cpu"):
            self.assertIsNone(card[part])

    def test_nothing_loaded_and_embeddings_dont_count(self):
        models = [m for m in MODELS["data"] if m["type"] == "embeddings"]
        self.assertIsNone(mac_card(models, mac_stats(stats_out(lms=[])))["model"])

    def test_lm_studio_rest_not_answering(self):
        card = mac_card(None, mac_stats(stats_out()))
        self.assertTrue(card["lmstudio"])  # lms ps on the Mac answered
        self.assertEqual(card["model"]["state"], "generating")  # lms on the Mac still says

    def test_the_reader_asks_both_and_is_up_when_either_answers(self):
        calls = []

        def fetch(url):
            calls.append(url)
            return MODELS

        def run(host, script):
            calls.append(host)
            self.assertIn("lms", script)
            return stats_out()
        card = mac_reader("http://mac:1234", "macmini", fetch=fetch, run=run)()
        self.assertEqual(calls, ["http://mac:1234/api/v0/models", "macmini"])
        self.assertEqual(card["gpu"]["percent"], 0)

        def down(*a):
            raise OSError("no route")
        self.assertTrue(mac_reader("http://mac:1234", "macmini", fetch=down, run=run)()["model"])
        self.assertTrue(mac_reader("http://mac:1234", "macmini", fetch=fetch, run=down)()["lmstudio"])
        no_ssh = mac_reader("http://mac:1234", None, fetch=fetch, run=lambda *a: self.fail("ssh"))()
        self.assertIsNone(no_ssh["gpu"])
        with self.assertRaises(ConnectionError):
            mac_reader("http://mac:1234", "macmini", fetch=down, run=down)()

    def test_lm_studio_is_where_appy_sends_his_model_calls(self):
        url = lab_hosts.lmstudio_url
        self.assertEqual(url({"BASE_URL": "http://mac.lan:1234/v1"}), "http://mac.lan:1234")
        self.assertEqual(url({"BASE_URL": "http://mac.lan:1234/v1/"}), "http://mac.lan:1234")
        self.assertEqual(url({}), "http://127.0.0.1:1234")  # main.py's default BASE_URL

    def test_only_a_base_url_that_looks_like_lm_studio(self):
        url = lab_hosts.lmstudio_url
        self.assertIsNone(url({"BASE_URL": "https://api.example.com/v1/chat"}))
        self.assertIsNone(url({"BASE_URL": "http://mac.lan:11434"}))
        self.assertIsNone(url({"BASE_URL": "file:///v1"}))

    def test_lmstudio_url_overrides_and_empty_turns_it_off(self):
        url = lab_hosts.lmstudio_url
        self.assertEqual(url({"LMSTUDIO_URL": "http://lms.lan:1234/", "BASE_URL": "http://x/other"}),
                         "http://lms.lan:1234")
        self.assertIsNone(url({"LMSTUDIO_URL": "", "BASE_URL": "http://mac.lan:1234/v1"}))

    def test_without_lm_studio_only_ssh_is_asked(self):
        card = mac_reader(None, "macmini", fetch=lambda u: self.fail("REST"), run=lambda h, s: stats_out())()
        self.assertTrue(card["lmstudio"])  # from lms ps
        self.assertEqual(card["model"]["state"], "generating")

    def test_lms_ps_answering_means_lm_studio_is_up(self):
        # no REST call (LMSTUDIO_URL empty), lms ps lists nothing: LM Studio runs, nothing loaded
        card = mac_reader(None, "macmini", run=lambda h, s: stats_out(lms=[]))()
        self.assertTrue(card["lmstudio"])
        self.assertIsNone(card["model"])
        # lms ps didn't answer (not JSON) and no REST: nobody said
        self.assertFalse(mac_card(None, mac_stats(stats_out(lms=None)))["lmstudio"])

    def test_the_card_carries_uptime_disk_and_cpu(self):
        card = mac_card(None, mac_stats(stats_out()))
        self.assertEqual(card["uptime_s"], 86400)
        self.assertEqual(card["disk"]["total"], 239362496 * 1024)
        self.assertEqual(card["cpu"], {"percent": 9})

    def test_the_script_only_reads(self):
        self.assertIn("memory_pressure -Q", lab_hosts.MAC_SCRIPT)  # -Q queries; the rest apply pressure
        self.assertNotIn("sudo", lab_hosts.MAC_SCRIPT)
        self.assertIn("top -l 2 -n 0", lab_hosts.MAC_SCRIPT)  # two samples, no process list

    def test_the_script_is_printed_for_the_installer(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            lab_hosts.main(["--mac-script"])
        self.assertEqual(out.getvalue(), lab_hosts.MAC_SCRIPT + "\n")
        with self.assertRaises(SystemExit):
            lab_hosts.main([])

    def test_the_script_fits_an_authorized_keys_command(self):
        # one line, and nothing sshd's quoting would read otherwise: only \" is an escape there
        self.assertNotIn("\n", lab_hosts.MAC_SCRIPT)
        self.assertNotIn("\\", lab_hosts.MAC_SCRIPT)

    def test_ssh_never_asks_and_never_hangs(self):
        done = mock.Mock(returncode=0, stdout="@lms\n", stderr="")
        with mock.patch("lab_hosts.subprocess.run", return_value=done) as run:
            self.assertEqual(lab_hosts.ssh_run("macmini", "true"), "@lms\n")
        args, kw = run.call_args
        self.assertIn("BatchMode=yes", args[0])
        self.assertIn("ConnectTimeout=5", args[0])
        self.assertIn("StrictHostKeyChecking=yes", args[0])  # an unknown host key is refused, not asked or kept
        self.assertEqual(args[0][-3:], ["--", "macmini", "true"])  # the host is never an option
        self.assertEqual(kw["timeout"], lab_hosts.SSH_TIMEOUT_S)
        failed = mock.Mock(returncode=255, stdout="", stderr="Permission denied")
        with mock.patch("lab_hosts.subprocess.run", return_value=failed):
            with self.assertRaises(ConnectionError):
                lab_hosts.ssh_run("macmini", "true")


STAT = "cpu  1000 0 500 8000 500 0 0 0 0 0\ncpu0 500 0 250 4000 250 0 0 0 0 0\nintr 1 2 3\n"
MEMINFO = "MemTotal:       32000000 kB\nMemFree:         1000000 kB\nMemAvailable:   24000000 kB\n"


def proc(files):
    """A fake /proc: path -> text (a callable for one that changes between reads)."""
    def read(path):
        if path not in files:
            raise FileNotFoundError(path)
        got = files[path]
        return got() if callable(got) else got
    return read


def statvfs(path):
    return mock.Mock(f_blocks=1000, f_frsize=4096, f_bavail=250)


GPU = {"name": "NVIDIA GeForce RTX 5050 Laptop GPU", "percent": 7,
       "memory": {"used": 812 * lab_hosts.MIB, "total": 8151 * lab_hosts.MIB}}


class WorkstationTests(unittest.TestCase):
    def reader(self, stats=None, gpu=lambda: GPU, asleep=lambda: False, **files):
        stats = list(stats or [STAT])
        f = {"/proc/uptime": "93784.12 300000.00\n", "/proc/meminfo": MEMINFO,
             "/proc/stat": lambda: stats.pop(0) if len(stats) > 1 else stats[0], **files}
        return workstation_reader(read=proc(f), statvfs=statvfs, gpu=gpu, asleep=asleep)

    def test_the_card(self):
        card = self.reader()()
        self.assertEqual(card["uptime_s"], 93784)
        self.assertIsNone(card["cpu"])  # the first read: nothing to compare with yet
        self.assertEqual(card["memory"], {"used": 8000000 * 1024, "total": 32000000 * 1024})
        self.assertEqual(card["gpu"], GPU)
        self.assertEqual(card["disk"], {"mount": "/", "used": 750 * 4096, "total": 1000 * 4096})

    def test_the_cpu_is_what_wasnt_idle_since_the_last_read(self):
        later = "cpu  1600 0 700 8600 600 0 0 0 0 0\n"  # 1500 ticks went by, 700 of them idle/iowait
        read = self.reader(stats=[STAT, later])
        self.assertIsNone(read()["cpu"])
        self.assertEqual(read()["cpu"], {"percent": 53})
        self.assertIsNone(read()["cpu"])  # no ticks since: nothing to say

    def test_a_part_that_fails_is_null(self):
        read = workstation_reader(read=proc({"/proc/uptime": "5.0 1.0"}),
                                  statvfs=mock.Mock(side_effect=OSError("gone")),
                                  gpu=lambda: None, asleep=lambda: False)
        self.assertEqual(read(), {"uptime_s": 5, "cpu": None, "memory": None, "gpu": None, "disk": None})
        with self.assertRaises(OSError):  # no uptime: the read fails (the poller says stale, then down)
            workstation_reader(read=proc({}), statvfs=statvfs, gpu=lambda: None, asleep=lambda: False)()

    def test_a_sleeping_gpu_is_not_woken(self):
        asked, sleeping = [], [False]
        read = self.reader(gpu=lambda: asked.append(1) or GPU, asleep=lambda: sleeping[0])
        read()
        sleeping[0] = True
        self.assertEqual(read()["gpu"], {"name": GPU["name"], "percent": 0, "memory": None, "asleep": True})
        self.assertEqual(len(asked), 1)  # nvidia-smi only while it was awake

    def test_nvidia_smi(self):
        done = mock.Mock(returncode=0, stdout="NVIDIA GeForce RTX 5050 Laptop GPU, 7, 812, 8151\n")
        run = mock.Mock(return_value=done)
        self.assertEqual(lab_hosts.nvidia_gpu(run), GPU)
        args, kw = run.call_args
        self.assertEqual(args[0][0], "nvidia-smi")
        self.assertEqual(kw["timeout"], lab_hosts.NVIDIA_SMI_TIMEOUT_S)
        self.assertIsNone(lab_hosts.nvidia_gpu(mock.Mock(side_effect=FileNotFoundError("nvidia-smi"))))
        self.assertIsNone(lab_hosts.nvidia_gpu(mock.Mock(
            side_effect=lab_hosts.subprocess.TimeoutExpired("nvidia-smi", 5))))
        self.assertIsNone(lab_hosts.nvidia_gpu(mock.Mock(return_value=mock.Mock(returncode=9, stdout=""))))
        odd = mock.Mock(return_value=mock.Mock(returncode=0, stdout="Some GPU, [N/A], 1, 2\n"))
        self.assertEqual(lab_hosts.nvidia_gpu(odd)["percent"], None)

    def test_asleep_reads_the_nvidia_display_devices_power_state(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            def dev(name, vendor, cls, status):
                d = Path(root) / name
                (d / "power").mkdir(parents=True)
                (d / "vendor").write_text(vendor + "\n")
                (d / "class").write_text(cls + "\n")
                (d / "power" / "runtime_status").write_text(status + "\n")
                return d / "power" / "runtime_status"
            self.assertFalse(lab_hosts.nvidia_asleep(root))  # no NVIDIA GPU: nvidia-smi decides
            dev("0000:05:00.0", "0x1002", "0x030000", "active")  # the iGPU doesn't count
            gpu = dev("0000:01:00.0", "0x10de", "0x030000", "suspended")
            dev("0000:01:00.1", "0x10de", "0x040300", "active")  # its audio function doesn't either
            self.assertTrue(lab_hosts.nvidia_asleep(root))
            gpu.write_text("active\n")
            self.assertFalse(lab_hosts.nvidia_asleep(root))


class PollerTests(unittest.TestCase):
    def poller(self, answers):
        answers = list(answers)

        def fetch():
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        return HostPoller("nas", fetch, 60.0, clock=lambda: 1000.4)

    def test_not_asked_yet_has_no_card(self):
        with self.assertRaises(LookupError):
            self.poller([]).read()

    def test_an_answer_then_one_miss_is_stale_then_down(self):
        p = self.poller([{"load": 1}, OSError("x"), OSError("x"), {"load": 2}])
        p.poll()
        self.assertEqual(p.read(), {"load": 1, "up": True, "seen_at": 1000})
        p.poll()
        with self.assertRaises(ConnectionError):  # the hub keeps the last card, listed as stale
            p.read()
        p.poll()
        self.assertEqual(p.read(), {"up": False, "seen_at": 1000})
        p.poll()
        self.assertEqual(p.read()["load"], 2)

    def test_never_answered_is_down_with_no_last_seen(self):
        p = self.poller([OSError("x"), OSError("x")])
        p.poll()
        with self.assertRaises(ConnectionError):
            p.read()
        p.poll()
        self.assertEqual(p.read(), {"up": False, "seen_at": None})

    def test_after_a_first_miss_it_asks_again_sooner_then_backs_off(self):
        p = self.poller([OSError("x"), OSError("x"), OSError("x"), {"load": 1}, {"load": 2}])
        waits = []

        def wait(s):
            waits.append(s)
            if len(waits) == 5:
                p._stop.set()
            return False
        p._stop.wait = wait
        p._run()
        # a blip: retry fast; down: the usual period, however long it stays down; back: as usual
        self.assertEqual(waits, [lab_hosts.RETRY_S, 60.0, 60.0, 60.0, 60.0])

    def test_it_logs_the_first_miss_and_the_return_once(self):
        p = self.poller([OSError("x"), OSError("y"), OSError("z"), {"load": 1}, {"load": 2}])
        with mock.patch("builtins.print") as out:
            for _ in range(5):
                p.poll()
        lines = [c.args[0] for c in out.call_args_list]
        self.assertEqual(lines, ["[hub] nas: OSError: x", "[hub] nas: answering again"])

    def test_a_slow_host_never_holds_up_the_hub(self):
        release = threading.Event()
        p = HostPoller("mac", lambda: release.wait(5) and {"model": None}, 60.0)
        h = lab_hub.LabHub({"mac": (p.read, 5.0), "fast": lambda: 1})
        h.pollers = [p]
        try:
            h.start()
            h.refresh(force=True)  # the poller is still waiting on its host
            snap = h.snapshot()
            self.assertEqual(snap["cards"], {"fast": 1})
            self.assertIn("mac", snap["stale"])
            release.set()
            for _ in range(100):
                if p._polled:
                    break
                threading.Event().wait(0.02)
            h.refresh(force=True)
            self.assertEqual(h.snapshot()["cards"]["mac"]["model"], None)
            self.assertTrue(h.snapshot()["cards"]["mac"]["up"])
        finally:
            h.stop()
            release.set()


class ConfigTests(unittest.TestCase):
    def setUp(self):
        # this machine's /proc and nvidia-smi are never read here: the workstation's reader is a fake
        patch = mock.patch("lab_hosts.workstation_reader", return_value=lambda: {"uptime_s": 1})
        patch.start()
        self.addCleanup(patch.stop)

    def hosts(self, env):
        return [p for p in lab_hosts.from_env(env) if p.name != "workstation"]

    def test_defaults(self):
        pollers = lab_hosts.from_env({"BASE_URL": "http://mac.lan:1234/v1"})
        self.assertEqual([p.name for p in pollers], ["workstation", "nas", "mac"])
        self.assertEqual(pollers[0].every_s, lab_hosts.WORKSTATION_EVERY_S)

    def test_turning_them_off(self):
        self.assertEqual(lab_hosts.from_env({"APPY_LAB_HOSTS": "0"}), [])
        self.assertEqual([p.name for p in lab_hosts.from_env({"NAS_URL": ""})], ["workstation", "mac"])
        # nothing to ask the Mac: no card (the workstation is always there)
        self.assertEqual([p.name for p in lab_hosts.from_env({"NAS_URL": "", "MAC_SSH": "", "LMSTUDIO_URL": ""})],
                         ["workstation"])

    def test_an_ssh_host_that_looks_like_an_option_is_refused(self):
        with mock.patch("lab_hosts.http_json", side_effect=OSError("down")), \
                mock.patch("lab_hosts.ssh_run", side_effect=AssertionError("ssh")), \
                mock.patch("builtins.print"):
            (mac,) = self.hosts({"NAS_URL": "", "MAC_SSH": "-oProxyCommand=touch /tmp/x"})
            mac.poll()  # LM Studio only (down here); ssh is never run
        self.assertEqual(self.hosts({"NAS_URL": "", "MAC_SSH": "-x", "LMSTUDIO_URL": ""}), [])

    def test_where_they_are_asked(self):
        urls, hosts = [], []
        with mock.patch("lab_hosts.http_json", side_effect=lambda url: urls.append(url) or pmproxy()), \
                mock.patch("lab_hosts.ssh_run", side_effect=lambda host, s: hosts.append(host) or ""):
            pollers = self.hosts({"NAS_URL": "http://nas.lan:44322", "NAS_SHARE": "/srv",
                                          "MAC_SSH": "mini", "BASE_URL": "http://mac.lan:1234/v1"})
            for p in pollers:
                p.poll()
        self.assertEqual(urls[0], "http://nas.lan:44322/pmapi/fetch?names=" + lab_hosts.NAS_METRICS)
        self.assertEqual(urls[1], "http://mac.lan:1234/api/v0/models")
        self.assertEqual(hosts, ["mini"])
        self.assertIsNone(pollers[0].read()["share"])  # no /srv in the fake answer

    def test_no_ssh_host_means_lm_studio_only(self):
        with mock.patch("lab_hosts.http_json", return_value=MODELS), \
                mock.patch("lab_hosts.ssh_run", side_effect=AssertionError("ssh")):
            (mac,) = self.hosts({"NAS_URL": "", "MAC_SSH": ""})
            mac.poll()
        self.assertEqual(mac.read()["model"]["state"], "loaded")


class BuildTests(unittest.TestCase):
    def test_the_hub_reads_the_pollers_and_runs_them(self):
        from tests.test_lab_hub import FakeTablet, BuildTests as HubBuild
        p = HostPoller("nas", lambda: {"share": None}, 60.0, clock=lambda: 5.0)
        p.start = mock.Mock()
        p.stop = mock.Mock()
        h = lab_hub.build({}, version="jv", tablet=FakeTablet(), hosts=[p], parse=HubBuild.parse)
        p.poll()
        h.refresh(force=True)
        self.assertEqual(h.snapshot()["cards"]["nas"], {"share": None, "up": True, "seen_at": 5})
        with mock.patch("threading.Thread"):
            h.start()
        p.start.assert_called_once()
        h.stop()
        p.stop.assert_called_once()

    def test_no_hosts_no_cards(self):
        from tests.test_lab_hub import FakeTablet, BuildTests as HubBuild
        h = lab_hub.build({}, version="jv", tablet=FakeTablet(), parse=HubBuild.parse)
        h.refresh(force=True)
        self.assertNotIn("nas", h.snapshot()["cards"])
        self.assertEqual(h.pollers, [])


if __name__ == "__main__":
    unittest.main()
