"""The 3D model for the Lab Hub's Model screen: what's open in Bambu Studio on this machine, and
what the A1 is printing, each as a binary STL in the plate's millimetres (x and y from its front
left corner, z up from 0).

`BambuModel` is the hub's `model` source: its own thread looks every EVERY_S, `read()` is the card
({"open": Model | null, "printing": Model | null}, PROTOCOL.md) and never waits, `path(id)` the
STL for GET /api/tablet/hub/model/<id>.

Bambu Studio is only ever read:
- It's found in /proc (a flatpak with a private /tmp, seen at /proc/<pid>/root/tmp). It keeps the
  open project in /tmp/bamboo_model/<day>/<time>#<pid>#<n>/, written soon after loading and again
  on slicing: `.3mf` (the build items and plates), the meshes in 3D/Objects/, `origin.txt` (the
  saved project's path, when it has one) and `lock.txt`, stamped when this run took the folder. A
  crash leaves its folder behind, and inside the sandbox every run has the same pid, so a folder
  is this run's only when its lock is newer than the process.
- A project opened from a saved file can go minutes without its `.3mf` (2026-12-23): until it's there,
  the saved file `origin.txt` names is read instead, so edits since then don't show yet.
- With no project written yet, the one STL on its command line, in the middle of the plate.
- Files are read again only when one changed. One caught half-written is tried again, and the last
  good model stays meanwhile.

How it lays things out is Bambu Studio's own (src/libslic3r/Format/bbs_3mf.cpp, PartPlate.cpp):
- A 3MF transform is a row-major 4x3 on row vectors: point * component * ... * item.
- A part's `matrix` in model_settings.config repeats its component's transform (it's for "reload
  from disk"), so it isn't applied again.
- Several plates share one world, in a grid with a fifth of a plate between them.

`printing` is never a guess: the printer's file has to have the open project's name, or that and
one plate's (`<project>_plate_2`, `<project>_<the plate's name>`: what Bambu Studio calls a job
from a project with several, Plater.cpp's get_export_gcode_filename). From then on
the job keeps that geometry (printing.json beside the STLs, so also when Appy restarts), whatever
Bambu Studio opens next."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import threading
import zipfile
from array import array
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable, Iterator
from xml.parsers import expat

import numpy as np

EVERY_S = 3.0
CACHE = Path.home() / ".cache/appy/models"
KEEP = 6                      # STLs kept in the cache
MAX_TRIANGLES = 300_000       # more than this is `too_big`: said, not served
HARD_TRIANGLES = 5_000_000    # more than this isn't even measured
MAX_BYTES = 256 * 1024 * 1024  # what one model may unpack to, all its files together
MAX_CONFIG = 16 * 1024 * 1024
MAX_PARTS = 5000              # parts placed on a plate
MAX_DEPTH = 16                # components inside components
TRIES = 5                     # reads of a file that won't parse, before waiting for it to change
CHUNK = 1 << 16
PLATE_MM = 256.0              # the A1's bed
PLATE_GAP = 1 / 5             # LOGICAL_PART_PLATE_GAP
FIRST_PROJECT_S = 60.0        # a project made later than this isn't the command line's
ACTIVE = ("preparing", "printing", "paused", "finished")
UNITS = {"micron": 0.001, "millimeter": 1.0, "centimeter": 10.0, "inch": 25.4, "foot": 304.8, "meter": 1000.0}
FACET = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])  # a binary STL's 50 bytes
_ID = re.compile(r"[0-9a-f]{16}")


class Unreadable(Exception):
    """Not a model, or not all of it is there (yet)."""


class TooLarge(Exception):
    """Past what's worth reading: MAX_BYTES, HARD_TRIANGLES, MAX_PARTS."""


# -- meshes ---------------------------------------------------------------------------------------
@dataclass
class Mesh:
    vertices: np.ndarray   # (n, 3) float64
    faces: np.ndarray      # (m, 3) int


@dataclass
class Scene:
    """What's on one plate: meshes and where each goes (a 4x4 on row vectors)."""
    placed: list[tuple[Mesh, np.ndarray]]
    name: str = ""         # what Bambu Studio calls it, which is what the printer is told
    plates: dict[int, str] = field(default_factory=lambda: {1: ""})  # number -> its name, if it has one


def _mesh(vertices, faces) -> Mesh:
    v = np.asarray(vertices, dtype=np.float64).reshape(-1, 3)
    f = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    if not np.isfinite(v).all() or (len(f) and (f.min() < 0 or f.max() >= len(v))):
        raise Unreadable("a mesh that doesn't hold together")
    return Mesh(v, f)


def _facets(scene: Scene) -> Iterator[np.ndarray]:
    for mesh, m in scene.placed:
        mirrored = np.linalg.det(m[:3, :3]) < 0
        for i in range(0, len(mesh.faces), CHUNK):
            faces = mesh.faces[i:i + CHUNK]
            if mirrored:  # or it would be inside out
                faces = faces[:, [0, 2, 1]]
            v = mesh.vertices[faces] @ m[:3, :3] + m[3, :3]
            n = np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0])
            length = np.linalg.norm(n, axis=1, keepdims=True)
            out = np.zeros(len(v), FACET)
            out["n"] = np.divide(n, length, out=np.zeros_like(n), where=length > 0)
            out["v"] = v
            yield out


def write_stl(scene: Scene) -> tuple[dict, bytes | None]:
    """(what the card says of it: id, triangles, size; the STL, or None when it's too big)."""
    count = sum(len(mesh.faces) for mesh, _ in scene.placed)
    if count > HARD_TRIANGLES:
        raise TooLarge(f"{count} triangles")
    head = b"Appy: millimetres on the plate".ljust(80) + count.to_bytes(4, "little")
    digest, kept = hashlib.sha256(head), [head] if count <= MAX_TRIANGLES else None
    low, high = np.full(3, np.inf), np.full(3, -np.inf)
    for facets in _facets(scene):
        low = np.minimum(low, facets["v"].min(axis=(0, 1)))
        high = np.maximum(high, facets["v"].max(axis=(0, 1)))
        raw = facets.tobytes()
        digest.update(raw)
        if kept is not None:
            kept.append(raw)
    if not (np.isfinite(low).all() and np.isfinite(high).all()):
        raise Unreadable("no size")
    said = {"id": digest.hexdigest()[:16], "triangles": count,
            "size": [round(float(x), 2) for x in high - low]}
    if kept is None:
        return {**said, "too_big": True}, None
    return said, b"".join(kept)


# -- a bare STL -----------------------------------------------------------------------------------
def read_stl(path: Path) -> Scene:
    """Binary or ASCII, told apart by the size (a binary one's header may start with "solid"), set
    down in the middle of the plate."""
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise TooLarge(f"{size} bytes")
    with open(path, "rb") as f:
        head = f.read(84)
        count = int.from_bytes(head[80:84], "little") if len(head) == 84 else -1
        ascii_like = head.lstrip()[:5].lower() == b"solid"
        if count > 0 and (size == 84 + 50 * count or (size > 84 + 50 * count and not ascii_like)):
            if count > HARD_TRIANGLES:
                raise TooLarge(f"{count} triangles")
            corners = np.frombuffer(f.read(50 * count), FACET)["v"].astype(np.float64).reshape(-1, 3)
        elif ascii_like:
            f.seek(0)
            corners = _ascii_corners(f)
        else:
            raise Unreadable("not an STL, or cut short")
    mesh = _mesh(corners, np.arange(len(corners)))
    low, high = mesh.vertices.min(0), mesh.vertices.max(0)
    m = np.eye(4)
    m[3, :3] = PLATE_MM / 2 - (low[0] + high[0]) / 2, PLATE_MM / 2 - (low[1] + high[1]) / 2, -low[2]
    return Scene([(mesh, m)], path.name)


def _ascii_corners(f) -> np.ndarray:
    corners, facets, ended = array("d"), 0, False
    for line in f:
        words = line.split()
        if not words:
            continue
        key = words[0].lower()
        if key == b"vertex":
            corners.extend(map(float, words[1:4]))
        elif key == b"facet":
            facets, ended = facets + 1, False
        elif key == b"endsolid":
            ended = True
    if not facets or not ended or len(corners) != 9 * facets:
        raise Unreadable("an ASCII STL that's cut short")
    return np.frombuffer(corners, dtype=np.float64).reshape(-1, 3)


# -- 3MF ------------------------------------------------------------------------------------------
@dataclass
class _Object:
    kind: str = "model"
    vertices: array = field(default_factory=lambda: array("d"))
    faces: array = field(default_factory=lambda: array("q"))
    components: list = field(default_factory=list)   # (path or None, objectid, 4x4)
    mesh: Mesh | None = None


@dataclass
class _Model:
    """One .model file."""
    scale: float = 1.0
    objects: dict = field(default_factory=dict)
    items: list = field(default_factory=list)        # (path or None, objectid, 4x4, printable)


def _local(name: str) -> str:
    return name.rsplit(":", 1)[-1]


def _transform(text: str | None) -> np.ndarray:
    m = np.eye(4)
    if text:
        numbers = np.array([float(x) for x in text.split()])
        if numbers.size != 12 or not np.isfinite(numbers).all():
            raise Unreadable("a transform that isn't one")
        m[:, :3] = numbers.reshape(4, 3)
    return m


def _parse_xml(stream, start, end=None) -> None:
    """In pieces, so the rest of Appy gets its turn. No DOCTYPE: entities can blow up."""
    parser = expat.ParserCreate()
    parser.StartElementHandler = start
    if end is not None:
        parser.EndElementHandler = end

    def doctype(*_):
        raise Unreadable("a DOCTYPE")
    parser.StartDoctypeDeclHandler = doctype
    while piece := stream.read(CHUNK):
        parser.Parse(piece, False)
    parser.Parse(b"", True)


def _parse_model(stream) -> _Model:
    model, now = _Model(), [None]

    def start(tag, attrs):
        tag = _local(tag)
        if tag == "vertex":
            now[0].vertices.extend((float(attrs["x"]), float(attrs["y"]), float(attrs["z"])))
        elif tag == "triangle":
            now[0].faces.extend((int(attrs["v1"]), int(attrs["v2"]), int(attrs["v3"])))
        elif tag in ("object", "component", "item", "model"):
            a = {_local(k): v for k, v in attrs.items()}
            if tag == "object":
                now[0] = model.objects[a["id"]] = _Object(a.get("type", "model"))
            elif tag == "component":
                now[0].components.append((a.get("path"), a["objectid"], _transform(a.get("transform"))))
            elif tag == "item":
                model.items.append((a.get("path"), a["objectid"], _transform(a.get("transform")),
                                    a.get("printable", "1") not in ("0", "false")))
            else:
                model.scale = UNITS.get(a.get("unit", "millimeter"), 1.0)
    _parse_xml(stream, start)
    for obj in model.objects.values():
        if obj.faces:
            obj.mesh = _mesh(np.frombuffer(obj.vertices, dtype=np.float64) * model.scale,
                             np.frombuffer(obj.faces, dtype=np.int64))
        obj.vertices = obj.faces = None
    if model.scale != 1.0:
        for _, _, m, *_ in [c for o in model.objects.values() for c in o.components] + model.items:
            m[3, :3] *= model.scale
    return model


@dataclass
class _Settings:
    """Metadata/model_settings.config."""
    names: dict = field(default_factory=dict)     # object id -> name
    parts: dict = field(default_factory=dict)     # object id -> [(part id, subtype)]
    plates: dict = field(default_factory=dict)    # plate number -> {(object id, instance)}
    plate_names: dict = field(default_factory=dict)  # plate number -> its name, or ""


def _parse_settings(stream) -> _Settings:
    s, path, obj, plate = _Settings(), [], [None], [{}]

    def start(tag, a):
        parent = path[-1] if path else ""
        path.append(tag)
        if tag == "object":
            obj[0] = a.get("id")
        elif tag == "part":
            s.parts.setdefault(obj[0], []).append((a.get("id"), a.get("subtype", "normal_part")))
        elif tag == "plate":
            plate[0] = {"n": len(s.plates) + 1, "name": "", "on": []}
        elif tag == "model_instance":
            plate[0]["on"].append({})
        elif tag == "metadata":
            key, value = a.get("key"), a.get("value", "")
            if parent == "object" and key == "name":
                s.names[obj[0]] = value
            elif parent == "plate" and key == "plater_id":
                plate[0]["n"] = int(value)
            elif parent == "plate" and key == "plater_name":
                plate[0]["name"] = value
            elif parent == "model_instance":
                plate[0]["on"][-1][key] = value

    def end(tag):
        path.pop()
        if tag == "plate":
            s.plates[plate[0]["n"]] = {(i.get("object_id"), int(i.get("instance_id", 0))) for i in plate[0]["on"]}
            s.plate_names[plate[0]["n"]] = plate[0]["name"]
    _parse_xml(stream, start, end)
    return s


class _Files:
    """The project's files: in the .3mf itself, or beside it in the folder (each a zip too)."""

    def __init__(self, folder: Path, main: Path | None = None):
        self.folder = folder
        self.left = MAX_BYTES
        self.zip = zipfile.ZipFile(main or folder / ".3mf")
        self.models: dict[str, _Model] = {}

    def close(self) -> None:
        self.zip.close()

    def _spend(self, size: int) -> None:
        self.left -= size
        if self.left < 0:
            raise TooLarge("it unpacks to too much")

    def _member(self, z: zipfile.ZipFile, name: str, parse):
        self._spend(z.getinfo(name).file_size)  # zipfile reads no further than this
        with z.open(name) as f:
            return parse(f)

    def config(self, name: str, parse, default):
        """A file of settings, which a 3MF made elsewhere doesn't have."""
        if name not in self.zip.namelist():
            return default
        if self.zip.getinfo(name).file_size > MAX_CONFIG:
            raise TooLarge(name)
        return self._member(self.zip, name, parse)

    def model(self, path: str) -> _Model:
        name = path.lstrip("/")
        if name in self.models:
            return self.models[name]
        if ".." in PurePosixPath(name).parts or not name.endswith(".model"):
            raise Unreadable("a path out of the project")
        if name in self.zip.namelist():
            model = self._member(self.zip, name, _parse_model)
        else:
            file = self.folder / name
            if not stat.S_ISREG(file.stat().st_mode):
                raise Unreadable(name)
            if zipfile.is_zipfile(file):
                with zipfile.ZipFile(file) as z:
                    model = self._member(z, name, _parse_model)
            else:
                self._spend(file.stat().st_size)
                with open(file, "rb") as f:
                    model = _parse_model(f)
        self.models[name] = model
        return model


def _bed(stream) -> tuple[float, float, float, float]:
    """The plate's (left, front, width, depth) from project_settings.config."""
    try:
        points = [tuple(map(float, p.split("x"))) for p in json.load(stream)["printable_area"]]
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        width, depth = max(xs) - min(xs), max(ys) - min(ys)
        if width > 0 and depth > 0:
            return min(xs), min(ys), width, depth
    except (KeyError, TypeError, ValueError, IndexError):
        pass
    return 0.0, 0.0, PLATE_MM, PLATE_MM


def _placed(files: _Files, settings: _Settings, path: str, object_id: str, m: np.ndarray, out: list,
            depth: int = 0) -> None:
    """The object's meshes, each with its whole transform, added to `out`."""
    if depth > MAX_DEPTH:
        raise Unreadable("components without an end")
    obj = files.model(path).objects.get(object_id)
    if obj is None:
        raise Unreadable(f"object {object_id} isn't there")
    if obj.kind in ("other", "support"):  # a modifier or a support blocker: it isn't printed
        return
    if obj.mesh is not None:
        out.append((obj.mesh, m))
        if len(out) > MAX_PARTS:
            raise TooLarge("too many parts")
    parts = settings.parts.get(object_id, []) if depth == 0 else []
    in_order = len(parts) == len(obj.components)
    for i, (sub, sub_id, t) in enumerate(obj.components):
        kind = parts[i][1] if in_order else dict(parts).get(sub_id, "normal_part")
        if kind == "normal_part":
            _placed(files, settings, sub or path, sub_id, t @ m, out, depth + 1)


def read_project(folder: Path, plate: int | None, saved: Path | None = None) -> Scene:
    """One plate of the project (the first unless said), from its own front left corner. `saved`: the
    file it was opened from, read while the folder has no .3mf."""
    files = _Files(folder, saved)
    try:
        main = "3D/3dmodel.model"
        model = files.model(main)
        settings = files.config("Metadata/model_settings.config", _parse_settings, _Settings())
        left, front, width, depth = files.config("Metadata/project_settings.config", _bed,
                                                 (0.0, 0.0, PLATE_MM, PLATE_MM))
        count = len(settings.plates)
        number = plate or (min(settings.plates) if count else 1)
        on = settings.plates.get(number, set()) if count else None
        columns = math.ceil(math.sqrt(count or 1))
        row, column = divmod(number - 1, columns)
        shift = np.eye(4)
        shift[3, :2] = (-left - column * width * (1 + PLATE_GAP), -front + row * depth * (1 + PLATE_GAP))
        placed, seen = [], {}
        for path, object_id, m, printable in model.items:
            instance = seen[object_id] = seen.get(object_id, -1) + 1
            if printable and (on is None and number == 1 or on is not None and (object_id, instance) in on):
                _placed(files, settings, path or main, object_id, m @ shift, placed)
        origin = folder / "origin.txt"
        name = ""
        if origin.is_file():
            name = PurePosixPath(origin.read_text(encoding="utf-8", errors="replace")[:4096].strip()).name
        if not name and model.items:  # never saved: it goes by its first object
            name = settings.names.get(model.items[0][1], "")
        return Scene(placed, name[:200], settings.plate_names or {1: ""})
    finally:
        files.close()


# -- finding Bambu Studio -------------------------------------------------------------------------
@dataclass(frozen=True)
class Studio:
    pid: int
    started: float         # epoch
    inner_pid: int         # its pid inside the sandbox
    root: Path             # its / as we can see it
    args: tuple[str, ...]


@dataclass(frozen=True)
class Source:
    """What to read: a project's folder, or an STL."""
    kind: str              # "project" | "file"
    path: Path
    saved: Path | None = None  # the file a project was opened from, while its folder has no .3mf

    def signature(self) -> tuple:
        if self.kind == "file":
            files = [self.path]
        else:
            files = [self.saved or self.path / ".3mf", self.path / "origin.txt", *sorted((self.path / "3D/Objects").glob("*.model"))]
        out = []
        for f in files:
            try:
                s = f.stat()
                out.append((f.name, s.st_ino, s.st_size, s.st_mtime_ns))
            except OSError:
                out.append((f.name,))
        return tuple(out)

    def read(self, plate: int | None) -> Scene:
        return read_stl(self.path) if self.kind == "file" else read_project(self.path, plate, self.saved)


def find_studio(proc: Path) -> Studio | None:
    """The Bambu Studio started last, if one is running."""
    found = []
    try:
        booted = next(int(line.split()[1]) for line in (proc / "stat").read_text().splitlines()
                      if line.startswith("btime "))
        pids = [d for d in proc.iterdir() if d.name.isdigit()]
    except (OSError, StopIteration, ValueError):
        return None
    for d in pids:
        try:
            args = (d / "cmdline").read_bytes().split(b"\0")
            if args[0].rsplit(b"/", 1)[-1] != b"bambu-studio":
                continue
            ticks = int((d / "stat").read_text().rsplit(")", 1)[1].split()[19])
            inner = next((line.split()[-1] for line in (d / "status").read_text().splitlines()
                          if line.startswith("NSpid:")), d.name)
            found.append(Studio(int(d.name), booted + ticks / os.sysconf("SC_CLK_TCK"), int(inner), d / "root",
                                tuple(os.fsdecode(a) for a in args[1:] if a)))
        except (OSError, ValueError, IndexError):
            continue  # it went, or it isn't ours to read
    return max(found, key=lambda s: s.started, default=None)


def _saved(studio: Studio, folder: Path) -> Path | None:
    """The saved .3mf a project was opened from, as we can see it."""
    try:
        origin = (folder / "origin.txt").read_text(encoding="utf-8", errors="replace")[:4096].strip()
        file = studio.root / origin.lstrip("/")
        return file if origin.lower().endswith(".3mf") and file.is_file() else None
    except (OSError, ValueError):
        return None


def find_source(studio: Studio) -> Source | None:
    """The project this run has open, or before it has written one, the STL it was started with."""
    projects, newest_lock = [], None
    for lock in (studio.root / "tmp/bamboo_model").glob("*/*#*#*/lock.txt"):
        folder = lock.parent
        try:
            locked = lock.stat().st_mtime
            # btime is in whole seconds: a little slack
            if locked < studio.started - 2 or folder.name.split("#")[1] != str(studio.inner_pid):
                continue
            newest_lock = max(newest_lock or 0, locked)
            own = folder / ".3mf"
            saved = None if own.is_file() else _saved(studio, folder)
            projects.append((locked, (saved or own).stat().st_mtime, folder, saved))
        except OSError:
            continue
    if projects:
        _, _, folder, saved = max(projects, key=lambda p: p[:3])
        return Source("project", folder, saved)
    stls = [a for a in studio.args if a.lower().endswith(".stl")]
    if len(stls) != 1 or (newest_lock is not None and newest_lock > studio.started + FIRST_PROJECT_S):
        return None
    for path in (studio.root / stls[0].lstrip("/"), Path(stls[0])):
        if path.is_file():
            return Source("file", path)
    return None


# -- the source -----------------------------------------------------------------------------------
def stem(name) -> str:
    """A file's name to compare by: without .stl, .3mf or .gcode, in any case."""
    name = str(name or "").strip().casefold()
    while (cut := re.sub(r"\.(stl|3mf|gcode)$", "", name)) != name:
        name = cut
    return name


def plate_named(file, project: str, plates: dict[int, str]) -> int | None:
    """The plate a job's file name says after the project's name: `_plate_<number>`, or `_<its name>`.
    None when it says none, one that isn't there, or could mean two."""
    # a file name's without these (get_export_gcode_filename)
    clean = lambda text: re.sub(r'[<>\[\]:/\\|?*"]', "", text)
    said = stem(file)
    fits = {number for number, name in plates.items() for base in {clean(project), stem(clean(project))}
            for end in (f"plate_{number}", clean(name)) if end and stem(f"{base}_{end}") == said}
    return fits.pop() if stem(project) and len(fits) == 1 else None


@dataclass
class _Loaded:
    signature: tuple
    model: dict | None = None
    name: str = ""
    plates: dict[int, str] = field(default_factory=dict)
    tries: int = 0         # reads of `signature` that failed; 0: this is what the files say


class BambuModel:
    """`job()` is the printer's {"state", "file", "job", "plate"}, or None without one."""
    name = "model"

    def __init__(self, job: Callable[[], dict | None], cache: Path | None = None, proc: Path = Path("/proc"),
                 every_s: float = EVERY_S):
        self.job, self.cache, self.proc, self.every_s = job, cache or CACHE, proc, every_s
        self._note = self.cache / "printing.json"
        self._lock = threading.Lock()
        self._card: dict | None = None
        self._source: Source | None = None
        self._loaded: dict[int | None, _Loaded] = {}   # by plate, of `_source`
        self._bound = self._recall()                   # {"key", "plate", "plates", "model"}
        self._said = ""
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- for the hub ------------------------------------------------------------------------------
    def read(self) -> dict:
        with self._lock:
            if self._card is None:
                raise LookupError("model: not looked yet")
            return dict(self._card)

    def path(self, model_id) -> Path:
        """The STL's file. KeyError when there's none by that id."""
        if not isinstance(model_id, str) or not _ID.fullmatch(model_id):
            raise KeyError(model_id)
        file = self.cache / f"{model_id}.stl"
        if not file.is_file():
            raise KeyError(model_id)
        return file

    # -- looking ----------------------------------------------------------------------------------
    def poll(self) -> None:
        studio = find_studio(self.proc)
        source = find_source(studio) if studio else None
        if source != self._source:
            self._source, self._loaded = source, {}
        try:
            job = self.job()
        except Exception as exc:
            self._say(f"printer: {type(exc).__name__}: {exc}")
            job = None
        if not job or job.get("state") not in ACTIVE:
            job = None
        first = self._load(None) if source else None
        shown = first
        printing = None
        if job:
            matches = first is not None and bool(stem(job.get("file"))) and stem(first.name) == stem(job["file"])
            plate = job.get("plate") if isinstance(job.get("plate"), int) and job["plate"] > 0 else None
            name = None
            if first is not None and not matches:  # the whole name goes first: a project can be "x_plate_1"
                named = plate_named(job.get("file"), first.name, first.plates)
                if named is not None and plate in (None, named):
                    matches, plate, name = True, named, str(job["file"])
            of_job = first
            if matches and plate not in (None, 1):
                of_job = self._load(plate)
                if of_job.model:
                    shown = of_job
                if of_job.signature != first.signature:  # saved in between: the names were the old one's
                    matches = False
            printing = self._printing(job, plate, of_job if matches else None, name)
        card = {"open": shown.model if shown else None, "printing": printing}
        self._prune({m["id"] for m in (*card.values(), (self._bound or {}).get("model")) if m})
        with self._lock:
            self._card = card

    def _load(self, plate: int | None) -> _Loaded:
        source, signature = self._source, self._source.signature()
        have = self._loaded.get(plate)
        if have and have.signature == signature and self._served(have.model) and (have.tries == 0 or have.tries >= TRIES):
            return have
        try:
            scene = source.read(plate)
            if source.signature() != signature:
                raise Unreadable("it changed while it was read")
            model = None
            if any(len(mesh.faces) for mesh, _ in scene.placed):
                said, stl = write_stl(scene)
                if stl is not None:
                    self._keep(said["id"], stl)
                model = {"id": said["id"], "name": scene.name or "Untitled", "triangles": said["triangles"],
                         "size": said["size"], "source": source.kind}
                if stl is None:
                    model["too_big"] = True
            have = _Loaded(signature, model, scene.name, scene.plates)
        except TooLarge as exc:  # whole, and past reading: the one before it isn't what's open
            self._say(f"{source.path.name}: {exc}")
            have = _Loaded(signature)
        except Exception as exc:  # half-written, corrupt, or gone: the last good one stays
            tries = have.tries + 1 if have and have.signature == signature else 1
            if tries == TRIES:
                self._say(f"{source.path.name}: {type(exc).__name__}: {exc}")
            good = have if have and self._served(have.model) else _Loaded(signature)
            have = _Loaded(signature, good.model, good.name, good.plates, tries)
        self._loaded[plate] = have
        return have

    # -- the print --------------------------------------------------------------------------------
    def _printing(self, job: dict, plate: int | None, now: _Loaded | None,
                  name: str | None = None) -> dict | None:
        """The job's model: the one it was tied to, or `now` (the open project, its name being the
        job's) from here on, called `name` when the job's name has the plate in it."""
        key = f"{job.get('job') or ''}\n{stem(job.get('file'))}"
        bound = self._bound
        if bound and bound["key"] == key and self._served(bound["model"]):
            # tied before the printer said which plate: right if it was the first, or the only one
            if bound["plate"] is not None or plate in (None, 1) or bound["plates"] == 1:
                return bound["model"]
        if now is None or now.model is None or now.tries:
            return None
        model = {**now.model, "name": name} if name else now.model
        self._bound = {"key": key, "plate": plate, "plates": len(now.plates), "model": model}
        self._write(self._note, json.dumps(self._bound).encode())
        return model

    def _recall(self) -> dict | None:
        try:
            note = json.loads(self._note.read_text())
            model = note["model"]
            if (isinstance(note["key"], str) and isinstance(note["plates"], int) and "plate" in note
                    and _ID.fullmatch(model["id"]) and isinstance(model["name"], str)
                    and isinstance(model["triangles"], int) and len(model["size"]) == 3):
                return note
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    # -- the cache --------------------------------------------------------------------------------
    def _served(self, model: dict | None) -> bool:
        """Whether what the card would say is still so: its file is there (or it never had one)."""
        return model is None or bool(model.get("too_big")) or (self.cache / f"{model['id']}.stl").is_file()

    def _write(self, file: Path, data: bytes) -> None:
        self.cache.mkdir(parents=True, exist_ok=True)
        part = file.with_name(file.name + ".part")
        part.write_bytes(data)
        os.replace(part, file)

    def _keep(self, model_id: str, stl: bytes) -> None:
        file = self.cache / f"{model_id}.stl"
        if file.is_file() and file.stat().st_size == len(stl):
            os.utime(file)
        else:
            self._write(file, stl)

    def _prune(self, needed: set[str]) -> None:
        try:
            files = [(f.stem in needed, f.stat().st_mtime, f) for f in self.cache.glob("*.stl")]
            for _, _, f in sorted(files, reverse=True)[KEEP:]:
                f.unlink()
        except OSError:
            pass

    # -- running ----------------------------------------------------------------------------------
    def _say(self, text: str) -> None:
        if text != self._said:
            print(f"[hub] model: {text[:200]}")
            self._said = text

    def start(self) -> None:
        if self._thread:
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="hub-model")
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception as exc:
                self._say(f"{type(exc).__name__}: {exc}")
            self._stop.wait(self.every_s)

    def stop(self) -> None:
        self._stop.set()


def from_env(env, printer) -> BambuModel | None:
    """The source main.py hands lab_hub.build(), or None with APPY_BAMBU_MODEL=0."""
    if env.get("APPY_BAMBU_MODEL", "1").strip() == "0":
        return None

    def job() -> dict | None:
        if printer is None:
            return None
        said = printer.summary()
        return {"state": said.get("state"), "file": said.get("file"), "job": said.get("job"),
                "plate": printer.detail().get("plate")}
    return BambuModel(job)
