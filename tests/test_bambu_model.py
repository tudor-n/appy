"""bambu_model.py: what's open in Bambu Studio and what's printing, as an STL on the plate.
Every STL, 3MF, /proc tree and cache here is made by the test in a temp dir: never the real
/proc, Bambu Studio's files or ~/.cache."""
import io
import json
import os
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import numpy as np

import bambu_model
from bambu_model import BambuModel

NS = ('xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
      'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06"')
ONE = "1 0 0 0 1 0 0 0 1 0 0 0"
BOOT = 1_700_000_000
START = BOOT + 1000          # when the fake Bambu Studio started
HZ = os.sysconf("SC_CLK_TCK")


def at(x=0, y=0, z=0):
    return f"1 0 0 0 1 0 0 0 1 {x} {y} {z}"


def box(sx=2.0, sy=4.0, sz=6.0):
    """A closed box from the origin, wound outward: (vertices, triangles)."""
    v = [(x, y, z) for z in (0, sz) for y in (0, sy) for x in (0, sx)]
    t = [(0, 2, 1), (1, 2, 3), (4, 5, 6), (5, 7, 6), (0, 1, 4), (1, 5, 4),
         (2, 6, 3), (3, 6, 7), (0, 4, 2), (2, 4, 6), (1, 3, 5), (3, 7, 5)]
    return v, t


def binary_stl(mesh, header=b"made by a test"):
    v, t = mesh
    out = [header.ljust(80, b" "), struct.pack("<I", len(t))]
    for tri in t:
        out.append(struct.pack("<12fH", 0, 0, 0, *[c for i in tri for c in v[i]], 0))
    return b"".join(out)


def ascii_stl(mesh, end="endsolid x\n"):
    v, t = mesh
    out = ["solid x"]
    for tri in t:
        out += ["facet normal 0 0 0", " outer loop",
                *["  vertex %g %g %g" % v[i] for i in tri], " endloop", "endfacet"]
    return ("\n".join(out) + "\n" + end).encode()


def mesh_xml(oid, mesh, kind="model"):
    v, t = mesh
    return (f'<object id="{oid}" type="{kind}"><mesh><vertices>'
            + "".join(f'<vertex x="{a}" y="{b}" z="{c}"/>' for a, b, c in v) + "</vertices><triangles>"
            + "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in t)
            + "</triangles></mesh></object>")


def group_xml(oid, *components):
    """components: (objectid, transform[, path])"""
    rows = "".join(f'<component objectid="{c[0]}" transform="{c[1]}"'
                   + (f' p:path="{c[2]}"' if len(c) > 2 else "") + "/>" for c in components)
    return f'<object id="{oid}" type="model"><components>{rows}</components></object>'


def model_xml(objects="", items=()):
    """items: (objectid, transform[, printable])"""
    rows = "".join(f'<item objectid="{i[0]}" transform="{i[1]}" printable="{i[2] if len(i) > 2 else 1}"/>'
                   for i in items)
    return (f'<?xml version="1.0"?><model unit="millimeter" {NS}><resources>{objects}</resources>'
            f"<build>{rows}</build></model>")


def config_xml(objects, plates=(), names=None):
    """objects: {id: (name, [(part id, subtype, matrix)])}; plates: [[(object id, instance id)]];
    names: {plate number: its name}"""
    out = ["<config>"]
    for oid, (name, parts) in objects.items():
        out.append(f'<object id="{oid}"><metadata key="name" value="{name}"/>')
        for pid, subtype, matrix in parts:
            out.append(f'<part id="{pid}" subtype="{subtype}"><metadata key="name" value="a part"/>'
                       f'<metadata key="matrix" value="{matrix}"/></part>')
        out.append("</object>")
    for n, instances in enumerate(plates, 1):
        out.append(f'<plate><metadata key="plater_id" value="{n}"/>'
                   f'<metadata key="plater_name" value="{(names or {}).get(n, "")}"/>')
        out += [f'<model_instance><metadata key="object_id" value="{o}"/>'
                f'<metadata key="instance_id" value="{i}"/></model_instance>' for o, i in instances]
        out.append("</plate>")
    return "".join(out) + "</config>"


def zipped(files):
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return raw.getvalue()


def triangles(stl: bytes) -> np.ndarray:
    n = struct.unpack("<I", stl[80:84])[0]
    assert len(stl) == 84 + 50 * n
    rows = np.frombuffer(stl, bambu_model.FACET, offset=84)
    return rows["v"].astype(float)


def bounds(stl):
    t = triangles(stl).reshape(-1, 3)
    return [round(float(x), 3) for x in (*t.min(0), *t.max(0))]


def volume(stl):
    t = triangles(stl)
    return float(np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum() / 6)


class Bench(unittest.TestCase):
    """A fake /proc with Bambu Studio in it, its private /tmp, and a cache of our own."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.proc, self.cache = self.root / "proc", self.root / "cache"
        self.proc.mkdir()
        (self.proc / "stat").write_text(f"cpu 1 2 3\nbtime {BOOT}\n")
        self.process(77, ["/usr/bin/bash", "bambu-studio"], comm="bash")
        self.job = {"state": "off", "file": "", "job": "", "plate": None}
        self.models = self.make()
        self.saves = 0

    def make(self):
        return BambuModel(lambda: dict(self.job), cache=self.cache, proc=self.proc)

    def process(self, pid, argv, comm="bambustu_main", start=START, inner=2):
        d = self.proc / str(pid)
        (d / "root/tmp").mkdir(parents=True, exist_ok=True)
        (d / "comm").write_text(comm + "\n")
        (d / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in argv))
        fields = ["S"] + ["0"] * 18 + [str((start - BOOT) * HZ)] + ["0"] * 10
        (d / "stat").write_text(f"{pid} (odd ) name) " + " ".join(fields))
        (d / "status").write_text(f"Name:\t{comm}\nNSpid:\t{pid}\t{inner}\n")
        return d

    def studio(self, *args, pid=500, **kw):
        return self.process(pid, ["/app/bin/bambu-studio", *map(str, args)], **kw)

    def close(self, pid=500):
        os.rename(self.proc / str(pid), self.root / f"gone-{pid}")

    def folder(self, name="18_50_25#2#7", pid=500, lock=START + 8):
        d = self.proc / str(pid) / "root/tmp/bamboo_model/Tue_Dec_22" / name
        (d / "3D/Objects").mkdir(parents=True, exist_ok=True)
        (d / "lock.txt").write_text(name.split("#")[1])
        os.utime(d / "lock.txt", (lock, lock))
        return d

    def save(self, folder, files, name=".3mf"):
        """As Bambu Studio does: a new file, a later time."""
        self.saves += 1
        target = folder / name
        target.write_bytes(files if isinstance(files, bytes) else zipped(files))
        when = START + 60 + self.saves
        os.utime(target, (when, when))

    def simple(self, folder, name="part.stl", mesh=None, where=None):
        self.save(folder, {"3D/3dmodel.model": model_xml(mesh_xml(1, mesh or box()), [(1, where or at(100, 90))]),
                           "Metadata/model_settings.config": config_xml({1: (name, [])}, [[(1, 0)]])})

    def poll(self):
        self.models.poll()
        return self.models.read()

    def stl(self, model):
        return self.models.path(model["id"]).read_bytes()

    def open(self):
        card = self.poll()["open"]
        self.assertIsNotNone(card)
        return card, self.stl(card)

    def prints(self, file="part.stl", job="j1", state="printing", plate=None):
        self.job = {"state": state, "file": file, "job": job, "plate": plate}


class FileTests(Bench):
    """The STL on the command line, before there's a project."""

    def load(self, data, name="part.stl"):
        f = self.root / name
        f.write_bytes(data)
        self.studio(f)
        return self.open()

    def test_a_binary_stl_sits_in_the_middle_of_the_plate(self):
        card, stl = self.load(binary_stl(box()))
        self.assertEqual(bounds(stl), [127, 126, 0, 129, 130, 6])
        self.assertEqual({k: v for k, v in card.items() if k != "id"},
                         {"name": "part.stl", "triangles": 12, "size": [2, 4, 6], "source": "file"})
        self.assertRegex(card["id"], r"^[0-9a-f]{16}$")
        self.assertAlmostEqual(volume(stl), 48, places=2)

    def test_a_binary_stl_whose_header_starts_with_solid(self):
        self.assertEqual(bounds(self.load(binary_stl(box(), b"solid part"))[1]), [127, 126, 0, 129, 130, 6])

    def test_an_ascii_stl_is_the_same_model(self):
        a = self.load(ascii_stl(box()))[0]
        b = self.load(binary_stl(box()))[0]
        self.assertEqual(a["id"], b["id"])

    def test_a_cut_short_stl_is_no_model(self):
        for data in (binary_stl(box())[:-30], ascii_stl(box(), end=""), b"", b"not an stl at all" * 9,
                     binary_stl(([(float("nan"), 0, 0), (1, 0, 0), (0, 1, 0)], [(0, 1, 2)]))):
            f = self.root / "part.stl"
            f.write_bytes(data)
            self.studio(f)
            self.assertIsNone(self.poll()["open"], data[:20])

    def test_two_stls_on_the_command_line_is_not_one_model(self):
        for n in "ab":
            (self.root / f"{n}.stl").write_bytes(binary_stl(box()))
        self.studio(self.root / "a.stl", self.root / "b.stl")
        self.assertIsNone(self.poll()["open"])

    def test_a_project_made_long_after_the_start_isnt_the_command_lines(self):
        f = self.root / "part.stl"
        f.write_bytes(binary_stl(box()))
        self.studio(f)
        self.folder(lock=START + 8)
        self.assertEqual(self.poll()["open"]["source"], "file")
        self.folder(lock=START + 3600)
        self.assertIsNone(self.poll()["open"])


class ProjectTests(Bench):
    def setUp(self):
        super().setUp()
        self.studio("/nowhere/part.stl")
        self.dir = self.folder()

    def project(self, model, config=None, **more):
        files = {"3D/3dmodel.model": model, **more}
        if config:
            files["Metadata/model_settings.config"] = config
        self.save(self.dir, files)
        return self.open()

    def test_the_meshes_come_from_the_files_beside_it(self):
        path = "/3D/Objects/object_1.model"
        for data in (zipped({path[1:]: model_xml(mesh_xml(65537, box()))}),
                     model_xml(mesh_xml(65537, box())).encode()):
            self.save(self.dir / "3D/Objects", data, "object_1.model")
            card, stl = self.project(model_xml(group_xml(1, (65537, ONE, path)), [(1, at(128, 128, 0))]),
                                     config_xml({1: ("print_outer_shell.stl", [(65537, "normal_part", ONE)])},
                                                [[(1, 0)]]))
            self.assertEqual(bounds(stl), [128, 128, 0, 130, 132, 6])
            self.assertEqual((card["name"], card["source"]), ("print_outer_shell.stl", "project"))

    def test_a_mesh_not_written_yet_is_waited_for(self):
        path = "/3D/Objects/object_1.model"
        self.save(self.dir, {"3D/3dmodel.model": model_xml(group_xml(1, (5, ONE, path)), [(1, ONE)])})
        for _ in range(8):  # past the retries: the new file is what makes it look again
            self.assertIsNone(self.poll()["open"])
        self.save(self.dir / "3D/Objects", zipped({path[1:]: model_xml(mesh_xml(5, box()))}), "object_1.model")
        self.open()

    def test_a_path_out_of_the_folder_is_refused(self):
        (self.dir.parent / "x.model").write_text(model_xml(mesh_xml(5, box())))
        self.save(self.dir, {"3D/3dmodel.model": model_xml(group_xml(1, (5, ONE, "/3D/../../x.model")), [(1, ONE)])})
        self.assertIsNone(self.poll()["open"])

    def test_transforms_are_rows_times_a_row_vector(self):
        # a quarter turn that takes x to y and y to -x, then a move
        _, stl = self.project(model_xml(mesh_xml(1, box()), [(1, "0 1 0 -1 0 0 0 0 1 50 60 1")]))
        self.assertEqual(bounds(stl), [46, 60, 1, 50, 62, 7])
        self.assertAlmostEqual(volume(stl), 48, places=2)

    def test_several_objects_and_instances(self):
        card, stl = self.project(model_xml(mesh_xml(1, box()) + mesh_xml(2, box(1, 1, 1)),
                                           [(1, at(10, 10)), (1, "2 0 0 0 1 0 0 0 1 30 10 0"), (2, at(50, 50, 2))]),
                                 config_xml({1: ("a", []), 2: ("b", [])}, [[(1, 0), (1, 1), (2, 0)]]))
        self.assertEqual(card["triangles"], 36)
        self.assertEqual(card["name"], "a")
        self.assertEqual(bounds(stl), [10, 10, 0, 51, 51, 6])
        self.assertAlmostEqual(volume(stl), 48 + 96 + 1, places=2)

    def test_nested_components_child_first(self):
        turn = "0 1 0 -1 0 0 0 0 1 0 0 0"
        _, stl = self.project(model_xml(mesh_xml(1, box()) + group_xml(2, (1, at(10, 0, 0))) + group_xml(3, (2, turn)),
                                        [(3, at(100, 100))]))
        self.assertEqual(bounds(stl), [96, 110, 0, 100, 112, 6])

    def test_components_that_loop_or_explode_are_refused(self):
        self.save(self.dir, {"3D/3dmodel.model": model_xml(group_xml(1, (2, ONE)) + group_xml(2, (1, ONE)), [(1, ONE)])})
        self.assertIsNone(self.poll()["open"])
        bomb = mesh_xml(1, box()) + "".join(group_xml(n, *[(n - 1, ONE)] * 10) for n in range(2, 12))
        self.save(self.dir, {"3D/3dmodel.model": model_xml(bomb, [(11, ONE)])})
        self.assertIsNone(self.poll()["open"])

    def test_a_parts_matrix_is_already_in_its_component(self):
        # Bambu Studio's exporter writes a part's place in both; its loader places it by the
        # component's and keeps `matrix` for "reload from disk" (bbs_3mf.cpp)
        _, stl = self.project(model_xml(mesh_xml(5, box()) + group_xml(1, (5, at(7, 0, 0))), [(1, at(20, 20))]),
                              config_xml({1: ("a", [(5, "normal_part", "1 0 0 7 0 1 0 0 0 0 1 0 0 0 0 1")])},
                                         [[(1, 0)]]))
        self.assertEqual(bounds(stl), [27, 20, 0, 29, 24, 6])

    def test_modifiers_and_blockers_arent_part_of_it(self):
        parts = [(5, "normal_part", ONE), (6, "modifier_part", ONE), (6, "negative_part", ONE), (6, "support_blocker", ONE)]
        card, stl = self.project(
            model_xml(mesh_xml(5, box()) + mesh_xml(6, box(50, 50, 50)) + mesh_xml(7, box(60, 60, 60), "other")
                      + group_xml(1, (5, ONE), (6, ONE), (6, ONE), (6, ONE)) + group_xml(2, (7, ONE), (5, ONE)),
                      [(1, at(20, 20)), (2, at(40, 20))]),
            config_xml({1: ("a", parts)}, [[(1, 0), (2, 0)]]))
        self.assertEqual(card["triangles"], 24)
        self.assertEqual(bounds(stl), [20, 20, 0, 42, 24, 6])

    def test_what_isnt_printable_is_left_out(self):
        card, _ = self.project(model_xml(mesh_xml(1, box()), [(1, at(1, 1)), (1, at(9, 9), 0)]))
        self.assertEqual(card["triangles"], 12)

    def test_a_mirrored_part_stays_wound_outward(self):
        _, stl = self.project(model_xml(mesh_xml(1, box()), [(1, "-1 0 0 0 1 0 0 0 1 50 50 0")]))
        self.assertEqual(bounds(stl), [48, 50, 0, 50, 54, 6])
        self.assertAlmostEqual(volume(stl), 48, places=2)
        # mirrored twice (the part and its object) is not mirrored
        flip = "-1 0 0 0 1 0 0 0 1 0 0 0"
        _, stl = self.project(model_xml(mesh_xml(1, box()) + group_xml(2, (1, flip)), [(2, flip)]))
        self.assertAlmostEqual(volume(stl), 48, places=2)

    def test_the_normals_point_outward(self):
        _, stl = self.project(model_xml(mesh_xml(1, box()), [(1, "-1 0 0 0 1 0 0 0 1 50 50 0")]))
        rows = np.frombuffer(stl, bambu_model.FACET, offset=84)
        middle = np.array([49, 52, 3])
        out = np.einsum("ij,ij->i", rows["v"].mean(1) - middle, rows["n"])
        self.assertTrue((out > 0).all())
        self.assertTrue(np.allclose(np.linalg.norm(rows["n"], axis=1), 1))

    def plates(self):
        """Three plates: Bambu Studio lays them out in a grid, a fifth of a plate apart."""
        self.save(self.dir, {
            "3D/3dmodel.model": model_xml(mesh_xml(1, box()) + mesh_xml(2, box(1, 1, 1)),
                                          [(1, at(10, 20)), (2, at(307.2 + 30, 40)), (1, at(50, -307.2 + 60)),
                                           (2, at(900, 900))]),  # off every plate
            "Metadata/project_settings.config": json.dumps({"printable_area": ["0x0", "256x0", "256x256", "0x256"]}),
            "Metadata/model_settings.config": config_xml({1: ("part.stl", []), 2: ("b", [])},
                                                         [[(1, 0)], [(2, 0)], [(1, 1)]])})

    def test_only_the_first_plate_when_no_other_is_printing(self):
        self.plates()
        card, stl = self.open()
        self.assertEqual(bounds(stl), [10, 20, 0, 12, 24, 6])
        self.prints("something else", plate=2)
        self.assertEqual(self.poll()["open"]["id"], card["id"])

    def test_the_printing_plate_in_its_own_place(self):
        self.plates()
        for plate, want in ((2, [30, 40, 0, 31, 41, 1]), (3, [50, 60, 0, 52, 64, 6])):
            self.prints(job=f"j{plate}", plate=plate)
            card = self.poll()
            self.assertEqual(card["open"], card["printing"])
            self.assertEqual(bounds(self.stl(card["printing"])), want)
        self.prints(job="j9", plate=9)  # there's no such plate
        card = self.poll()
        self.assertIsNone(card["printing"])
        self.assertEqual(bounds(self.stl(card["open"])), [10, 20, 0, 12, 24, 6])

    def test_the_plate_heard_of_after_the_print(self):
        self.plates()
        self.prints(state="preparing")
        self.assertEqual(bounds(self.stl(self.poll()["printing"]))[:2], [10, 20])
        self.prints(plate=2)
        self.assertEqual(bounds(self.stl(self.poll()["printing"]))[:2], [30, 40])
        self.prints(plate=None)
        self.assertEqual(bounds(self.stl(self.poll()["printing"]))[:2], [30, 40])

    def test_an_empty_plate_is_no_model(self):
        f = self.root / "part.stl"
        f.write_bytes(binary_stl(box()))
        self.studio(f)
        self.save(self.dir, {"3D/3dmodel.model": model_xml()})
        self.assertIsNone(self.poll()["open"])

    def test_a_saved_project_goes_by_its_files_name(self):
        self.simple(self.dir, "part.stl")
        (self.dir / "origin.txt").write_text("/home/x/My Box.3mf")
        self.assertEqual(self.poll()["open"]["name"], "My Box.3mf")
        self.prints("My Box")
        self.assertEqual(self.poll()["printing"]["name"], "My Box.3mf")
        self.prints("part", job="j2")
        self.assertIsNone(self.poll()["printing"])

    def test_a_file_caught_half_written_keeps_the_last_good_one(self):
        self.simple(self.dir)
        first = self.poll()["open"]
        whole = zipped({"3D/3dmodel.model": model_xml(mesh_xml(1, box(9, 9, 9)), [(1, ONE)])})
        self.save(self.dir, whole[:len(whole) // 2])
        for _ in range(8):
            self.assertEqual(self.poll()["open"], first)
        self.save(self.dir, whole)
        self.assertEqual(self.poll()["open"]["size"], [9, 9, 9])

    def test_a_file_that_changes_while_its_read_isnt_believed(self):
        self.simple(self.dir)
        first = self.poll()["open"]
        self.simple(self.dir, mesh=box(9, 9, 9))
        real, once = bambu_model.read_project, []

        def read(*args):
            got = real(*args)
            if not once:
                once.append(1)
                self.simple(self.dir, mesh=box(8, 8, 8))
            return got
        with mock.patch.object(bambu_model, "read_project", read):
            self.assertEqual(self.poll()["open"], first)
            self.assertEqual(self.poll()["open"]["size"], [8, 8, 8])

    def test_a_print_isnt_tied_to_a_model_known_to_be_old(self):
        self.simple(self.dir)
        self.poll()
        self.save(self.dir, b"half")
        self.prints()
        self.assertIsNone(self.poll()["printing"])
        self.simple(self.dir, mesh=box(9, 9, 9))
        self.assertEqual(self.poll()["printing"]["size"], [9, 9, 9])

    def test_corrupt_and_huge_zips(self):
        good = zipped({"3D/3dmodel.model": model_xml(mesh_xml(1, box()), [(1, ONE)])})
        broken = bytearray(good)
        broken[60:90] = b"\xff" * 30
        entity = model_xml(mesh_xml(1, box()), [(1, ONE)]).replace(
            "<model", '<!DOCTYPE m [<!ENTITY a "aaaa">]><model', 1)
        bad_index = (box()[0], [(0, 1, 99)])
        for data in (b"PK\x03\x04junk", bytes(broken), zipped({"other": "x"}), zipped({"3D/3dmodel.model": "<model>"}),
                     zipped({"3D/3dmodel.model": entity}), zipped({"3D/3dmodel.model": model_xml(mesh_xml(1, bad_index), [(1, ONE)])}),
                     zipped({"3D/3dmodel.model": model_xml(mesh_xml(1, box()), [(1, "1 2 3")])})):
            self.save(self.dir, data)
            self.assertIsNone(self.poll()["open"], data[:40])
        with mock.patch.object(bambu_model, "MAX_BYTES", 500):
            self.save(self.dir, good)
            self.assertLess(len(good), 3000)
            self.assertIsNone(self.poll()["open"])

    def test_a_project_past_the_cap_doesnt_leave_the_old_one_up(self):
        self.simple(self.dir)
        self.assertIsNotNone(self.poll()["open"])
        with mock.patch.object(bambu_model, "MAX_BYTES", 500):
            self.simple(self.dir, mesh=box(9, 9, 9))
            self.assertIsNone(self.poll()["open"])

    def test_too_many_triangles_is_said_and_not_served(self):
        self.prints()
        with mock.patch.object(bambu_model, "MAX_TRIANGLES", 11):
            self.simple(self.dir)
            card = self.poll()
        self.assertIs(card["open"]["too_big"], True)
        self.assertEqual((card["open"]["triangles"], card["open"]["size"]), (12, [2, 4, 6]))
        self.assertEqual(card["printing"], card["open"])
        with self.assertRaises(KeyError):
            self.models.path(card["open"]["id"])


class FolderTests(Bench):
    def test_a_folder_left_by_an_older_run(self):
        self.studio()
        # the same inner pid, as every run in the sandbox has, and a newer project file
        old = self.folder("09_00_00#2#7", lock=START - 500)
        live = self.folder()
        self.simple(live, "live")
        self.simple(old, "old")
        self.assertEqual(self.poll()["open"]["name"], "live")

    def test_only_a_leftover_is_no_model(self):
        self.studio()
        self.simple(self.folder(lock=START - 500), "old")
        self.assertIsNone(self.poll()["open"])

    def test_another_processes_folder(self):
        self.studio()
        self.simple(self.folder("18_50_25#9#7"), "another's")
        self.assertIsNone(self.poll()["open"])

    def test_the_newest_project_of_this_run(self):
        self.studio()
        self.simple(self.folder("19_00_00#2#9", lock=START + 600), "second")
        self.simple(self.folder(), "first")
        self.folder("19_30_00#2#11", lock=START + 900)  # nothing in it: not a project yet
        self.assertEqual(self.poll()["open"]["name"], "second")

    def saved(self, folder, inside="/home/x/My Box.3mf", mesh=None):
        """A project opened from a saved file, before Bambu Studio has written its own .3mf."""
        (folder / "origin.txt").write_text(inside)
        file = self.proc / "500/root" / inside.lstrip("/")
        file.parent.mkdir(parents=True, exist_ok=True)
        self.simple(file.parent, "part.stl", mesh=mesh)
        os.replace(file.parent / ".3mf", file)
        return file

    def test_a_saved_project_before_its_own_3mf_is_written(self):
        # 2026-12-23: opened from Downloads, and still no .3mf in its folder minutes later
        self.studio()
        d = self.folder()
        self.saved(d, mesh=box(5, 5, 5))
        card, _ = self.open()
        self.assertEqual((card["name"], card["size"], card["source"]), ("My Box.3mf", [5, 5, 5], "project"))
        self.simple(d, mesh=box(3, 3, 3))  # its own, once written, is what's really open
        self.assertEqual(self.open()[0]["size"], [3, 3, 3])

    def test_a_saved_project_opened_after_another(self):
        self.studio()
        self.simple(self.folder(), "first")
        self.saved(self.folder("19_00_00#2#9", lock=START + 600))
        self.assertEqual(self.poll()["open"]["name"], "My Box.3mf")

    def test_an_origin_that_isnt_a_saved_3mf(self):
        self.studio()
        d = self.folder()
        for origin in ("", "/home/x/gone.3mf", "/home/x", "/home/x/notes.txt"):
            (d / "origin.txt").write_text(origin)
            (self.proc / "500/root/home/x").mkdir(parents=True, exist_ok=True)
            (self.proc / "500/root/home/x/notes.txt").write_text("no")
            self.assertIsNone(self.poll()["open"], origin)

    def test_no_bambu_studio(self):
        self.assertEqual(self.poll(), {"open": None, "printing": None})

    def test_unreadable_things_in_proc_are_passed_over(self):
        (self.proc / "600").mkdir()
        self.studio(pid=601)
        (self.proc / "601/stat").write_text("garbage")
        self.studio()
        self.simple(self.folder())
        self.open()

    def test_before_the_first_look_there_is_no_card(self):
        with self.assertRaises(LookupError):
            self.models.read()

    def test_nothing_is_parsed_again_until_a_file_changes(self):
        self.studio()
        d = self.folder()
        self.simple(d)
        with mock.patch.object(bambu_model, "read_project", wraps=bambu_model.read_project) as read:
            for _ in range(3):
                self.poll()
            self.assertEqual(read.call_count, 1)
            self.simple(d, mesh=box(3, 3, 3))
            self.poll()
            self.assertEqual(read.call_count, 2)

    def test_bambu_studios_files_are_left_alone(self):
        self.studio()
        self.simple(self.folder())
        state = lambda: sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in self.proc.rglob("*"))
        before = state()
        self.poll()
        self.assertEqual(state(), before)


class PrintingTests(Bench):
    def setUp(self):
        super().setUp()
        self.studio()
        self.dir = self.folder()
        self.simple(self.dir)

    def test_only_while_theres_a_print_and_the_names_match(self):
        for state, shown in (("preparing", True), ("printing", True), ("paused", True), ("finished", True),
                             ("idle", False), ("failed", False), ("cancelled", False), ("off", False)):
            self.prints(state=state)
            card = self.poll()
            self.assertEqual(card["printing"], card["open"] if shown else None, state)
        for file, shown in (("part", True), ("PART.gcode.3mf", True), ("part.gcode", True), ("part2.stl", False),
                            ("", False), (".stl", False), ("part_plate_1", True), ("part_plate_2", False),
                            ("part_plate_", False), ("part_", False), ("another_plate_1", False)):
            self.prints(file, job=f"job {file}")
            self.assertEqual(self.poll()["printing"] is not None, shown, file)

    def test_a_job_keeps_its_geometry(self):
        self.prints()
        first = self.poll()["printing"]
        self.simple(self.dir, mesh=box(9, 9, 9))
        card = self.poll()
        self.assertEqual(card["printing"], first)
        self.assertEqual(card["open"]["size"], [9, 9, 9])
        self.simple(self.dir, "another")
        self.assertEqual(self.poll()["printing"], first)

    def test_the_next_job_of_that_name_is_its_own(self):
        self.prints()
        first = self.poll()["printing"]
        self.simple(self.dir, mesh=box(9, 9, 9))
        self.prints(job="j2")
        second = self.poll()["printing"]
        self.assertEqual(second["size"], [9, 9, 9])
        self.assertNotEqual(first["id"], second["id"])

    def test_a_new_job_reported_before_its_file_name(self):
        self.prints()
        self.poll()
        self.simple(self.dir, "next", mesh=box(9, 9, 9))
        self.prints("part.stl", job="j2")  # still the last one's name
        self.assertIsNone(self.poll()["printing"])
        self.prints("next", job="j2")
        self.assertEqual(self.poll()["printing"]["size"], [9, 9, 9])

    def test_bambu_studio_closing_and_appy_restarting(self):
        self.prints()
        first = self.poll()["printing"]
        self.close()
        self.assertEqual(self.poll(), {"open": None, "printing": first})
        self.models = self.make()
        self.assertEqual(self.poll(), {"open": None, "printing": first})
        self.assertEqual(bounds(self.stl(first)), [100, 90, 0, 102, 94, 6])
        self.job["state"] = "off"  # the printer drops off the Wi-Fi and comes back
        self.assertIsNone(self.poll()["printing"])
        self.job["state"] = "printing"
        self.assertEqual(self.poll()["printing"], first)
        self.prints(job="j2")
        self.assertIsNone(self.poll()["printing"])

    def test_a_memory_that_cant_be_used(self):
        self.prints()
        first = self.poll()["printing"]
        self.close()
        note = self.cache / "printing.json"
        good = note.read_text()
        for text in ("{", "[]", "{}", good.replace(first["id"], "../../etc/passwd")):
            note.write_text(text)
            self.models = self.make()
            self.assertIsNone(self.poll()["printing"], text)
        note.write_text(good)
        (self.cache / f"{first['id']}.stl").unlink()
        self.models = self.make()
        self.assertIsNone(self.poll()["printing"])

    def test_a_printer_that_cant_be_read(self):
        self.models = BambuModel(lambda: 1 / 0, cache=self.cache, proc=self.proc)
        card = self.poll()
        self.assertIsNotNone(card["open"])
        self.assertIsNone(card["printing"])


class PlateNameTests(Bench):
    """A job from a project with several plates: Bambu Studio adds the plate's number or name."""
    SMALL, BIG = [2, 4, 6], [9, 9, 9]

    def setUp(self):
        super().setUp()
        self.studio()
        self.dir = self.folder()

    def two(self, names=None, name="part.stl", small=(2, 4, 6), big=(9, 9, 9)):
        """A box on each of two plates."""
        self.save(self.dir, {
            "3D/3dmodel.model": model_xml(mesh_xml(1, box(*small)) + mesh_xml(2, box(*big)),
                                          [(1, at(10, 20)), (2, at(307.2 + 30, 40))]),
            "Metadata/model_settings.config": config_xml({1: (name, []), 2: ("other", [])},
                                                         [[(1, 0)], [(2, 0)]], names)})

    def size(self, file, job=None, plate=None):
        self.prints(file, job=job or file, plate=plate)
        printing = self.poll()["printing"]
        return printing and printing["size"]

    def test_the_plate_in_the_jobs_name(self):
        self.two()
        self.assertEqual(self.size("part.stl_plate_1"), self.SMALL)
        for file in ("part_plate_2", "part.stl_plate_2", "PART_Plate_2.gcode.3mf"):
            self.assertEqual(self.size(file), self.BIG, file)
            card = self.models.read()
            self.assertEqual(card["printing"]["name"], file)  # what the board compares
            self.assertEqual(bounds(self.stl(card["printing"])), [30, 40, 0, 39, 49, 9])
            # `open` as for any plate known to be printing: that plate, by the project's name
            self.assertEqual(card["open"], {**card["printing"], "name": "part.stl"})

    def test_a_plate_that_isnt_there(self):
        self.two()
        for file in ("part_plate_3", "part_plate_0", "part_plate_02", "part_plate_-1", "part_plate_2x", "part_lid"):
            self.assertIsNone(self.size(file), file)
            card = self.models.read()["open"]
            self.assertEqual((card["name"], card["size"]), ("part.stl", self.SMALL))

    def test_a_named_plate(self):
        self.two({2: "Lid: left/right"})
        self.assertEqual(self.size("part_lid leftright"), self.BIG)  # without what a file name can't have
        self.assertEqual(self.size("part_plate_2"), self.BIG)
        self.assertIsNone(self.size("part_lid"))

    def test_names_that_fit_two_plates(self):
        self.two({1: "lid", 2: "Lid"})
        self.assertIsNone(self.size("part_lid"))
        self.assertEqual(self.models.read()["open"]["size"], self.SMALL)
        self.two({1: "plate_2"})
        self.assertIsNone(self.size("part_plate_2"))

    def test_the_printer_naming_another_plate(self):
        self.two()
        self.assertIsNone(self.size("part_plate_2", plate=1))
        self.assertEqual(self.size("part_plate_2", plate=2), self.BIG)

    def test_a_project_called_that_itself(self):
        self.two(name="part_plate_2")
        self.assertEqual(self.size("part_plate_2"), self.SMALL)  # its whole name, so the first plate
        self.assertEqual(self.models.read()["printing"]["name"], "part_plate_2")
        self.assertEqual(self.size("part_plate_2_plate_2"), self.BIG)

    def test_it_stays_that_plate(self):
        self.two()
        self.assertEqual(self.size("part_plate_2", job="j1"), self.BIG)
        first = self.models.read()["printing"]
        self.two({1: "lid", 2: "lid"}, big=(5, 5, 5))
        self.assertEqual(self.size("part_plate_2", job="j1"), self.BIG)
        self.close()
        self.models = self.make()
        self.assertEqual(self.poll(), {"open": None, "printing": first})


class CacheTests(Bench):
    def setUp(self):
        super().setUp()
        self.studio()
        self.dir = self.folder()

    def test_the_newest_six_and_never_the_one_printing(self):
        self.prints()
        ids = []
        for n in range(1, 10):
            self.simple(self.dir, mesh=box(n, n, n))
            card = self.poll()
            ids.append(card["open"]["id"])
            os.utime(self.cache / f"{ids[-1]}.stl", (n, n))
        self.assertEqual(card["printing"]["id"], ids[0])
        self.assertEqual({p.stem for p in self.cache.glob("*.stl")}, {ids[0], *ids[-5:]})
        self.assertEqual([p for p in self.cache.iterdir() if p.suffix not in (".stl", ".json")], [])

    def test_a_deleted_file_is_made_again(self):
        self.simple(self.dir)
        card = self.poll()["open"]
        self.models.path(card["id"]).unlink()
        self.assertEqual(self.poll()["open"], card)
        self.models.path(card["id"])

    def test_only_an_id_is_a_path(self):
        self.simple(self.dir)
        self.poll()
        (self.root / "x.stl").write_text("x")
        for bad in ("../x", "", None, "0" * 16, "printing"):
            with self.assertRaises(KeyError):
                self.models.path(bad)

    def test_a_cache_that_cant_be_written(self):
        self.cache.write_text("a file")
        self.simple(self.dir)
        self.assertIsNone(self.poll()["open"])


class ThreadTests(Bench):
    def test_it_looks_on_its_own_thread_and_stops(self):
        self.models.start()
        self.models.start()
        self.addCleanup(self.models.stop)
        thread = self.models._thread
        for _ in range(500):
            try:
                self.assertEqual(self.models.read(), {"open": None, "printing": None})
                break
            except LookupError:
                thread.join(0.01)
        else:
            self.fail("no first look")
        self.models.stop()
        thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_off_with_its_switch(self):
        self.assertIsNone(bambu_model.from_env({"APPY_BAMBU_MODEL": "0"}, None))
        printer = mock.Mock()
        printer.summary.return_value = {"state": "printing", "file": "a", "job": "7", "percent": 3}
        printer.detail.return_value = {"plate": 2}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bambu_model, "CACHE", Path(tmp)):  # not his
            models = bambu_model.from_env({}, printer)
            self.assertEqual(models.job(), {"state": "printing", "file": "a", "job": "7", "plate": 2})
            self.assertIsNone(bambu_model.from_env({}, None).job())


if __name__ == "__main__":
    unittest.main()
