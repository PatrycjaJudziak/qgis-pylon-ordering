# -*- coding: utf-8 -*-
"""
QGIS SCRIPT - PYLON / FOUNDATION / WIRE / CENTERLINE ORDERING (version 2)

How to run: QGIS Python Console -> "Show Editor" -> open file -> Run.
Layers in the project must be named:
  <line>_pylons, <line>_foundations, <line>_wires, <line>_centerline
(foundations and centerline are optional).

WHAT IT DOES
------------
1. Builds a pylon connectivity graph from wire geometries and converts it into a TREE
   (cycles are cut at the longest span; disconnected fragments and pylons without
   wires, e.g., portals/gantries, are attached to the nearest pylon).
2. Main line = longest path in the tree. Branches are inserted in full RIGHT AFTER
   their junction pylon, and then the main line continues:

        junction -> entire branch (with its own sub-branches) -> main line continues

3. DIRECTION: out of the possible directions, picks the one in which MOST pylon
   numbers (pylon_id) increase. No hard-coded numbers. Output does not depend on
   current record order (re-running yields the exact same result).
4. Spans (wires, centerlines) are sorted by their "farther" pylon along the line
   order, so a branch always lands right after its junction pylon.
   Wires within a span: G1, G2... then C1, C2, C3...
5. Centerlines can be reversed so their geometry follows the pylon sequence
   (reversal preserves Z and M coordinates).
6. pylon_type (P = suspension / ON = strain) in pylons and foundations — determined
   from gaps between PHASE wires on both sides of the pylon (shield wires G ignored).
   Small gap (up to 0.30 m) = P, large gap (from 1.0 m) = ON, anything in between
   and dead-end/junction pylons = UNCERTAIN (existing attribute value left unchanged).
7. The span field (centerlines, wires) gets a name matching the line direction,
   e.g., 107===1, 1===2, 2===3 (only when the span is confidently resolved from geometry).
8. Other attributes remain untouched.

SAFE SHAPEFILE WRITING
----------------------
* geometry is written without conversion -> Z/M coordinates are preserved,
* writes directly using source layer fields, CRS, and encoding,
* the new file is VERIFIED (feature count, attributes, every XYZ vertex) before
  replacing anything,
* creates a backup before overwriting (in _backups_before_ordering if enabled),
* removes stale spatial index files (.qix, .sbn, .sbx...) and builds a fresh .qix,
* restores the layer to the exact same position and style in the QGIS layer tree.

DRY_RUN = True only prints the report to the console without saving changes.
"""

import os
import re
import gc
import math
import time
import shutil
import tempfile
import datetime
from collections import defaultdict, deque

from qgis.core import (
    QgsProject,
    QgsFeature,
    QgsGeometry,
    QgsWkbTypes,
    QgsVectorLayer,
    QgsVectorFileWriter,
    QgsLineString,
    QgsMultiLineString,
    QgsUnitTypes,
)


# ===========================================================================
# CONFIGURATION
# ===========================================================================

PYLONS_SUFFIX = "_pylons"
FOUNDATIONS_SUFFIX = "_foundations"
WIRES_SUFFIX = "_wires"
CENTERLINE_SUFFIX = "_centerline"

FIELD_PYLON_ID = "pylon_id"
FIELD_WIRE_ID = "wire_id"
FIELD_SEGMENT = "segment"          # e.g., '18===Branch A' (fallback only)
FIELD_SPAN = "span"                # used to break ties in centerlines
SHIELD_WIRE_LETTER = "G"           # wire_id containing G = shield/ground wire

DRY_RUN = False                    # True = console report only, no files modified
CREATE_BACKUPS = False             # True = persistent backup subfolder; False = temp backup only
BACKUP_DIR = "_backups_before_ordering"

REVERSE_CENTERLINES = True         # orient centerlines along the pylon sequence
REVERSE_WIRES = False              # same for wires (usually unnecessary)

# --- pylon_type (P / ON) based on PHASE WIRES (shield wires G ignored)
# Suspension pylon (P): phase wires meet or have a tiny gap.
# Strain pylon (ON): clear gap (tension insulators).
# Values between thresholds = UNCERTAIN -> existing attribute left unchanged.
DETECT_PYLON_TYPE = True
FIELD_PYLON_TYPE = "pylon_type"
VALUE_SUSPENSION = "P"
VALUE_STRAIN = "ON"
GAP_SUSPENSION_MAX = 0.30          # [m] max gap for suspension pylon (P)
GAP_STRAIN_MIN = 1.0               # [m] min gap for strain pylon (ON)

# --- span names matching line direction, e.g., 107===1, 1===2, 2===3
WRITE_SPAN_NAMES = True
SPAN_FIELDS = ("span", "segment")  # first existing text field in the layer

# Force line start (label from pylon_id, e.g., "Portal A").
# None = automatic direction (majority of numbers increasing).
START_LABEL = None

# Preferred line start on ties (e.g., when no numbers are present):
PREFERRED_START = ("Portal A",)

WARN_SNAP_DIST = 10.0              # warning if wire endpoint is farther than this from pylon

BIG = 10 ** 9


# ===========================================================================
# PART 1: PURE LOGIC (no QGIS dependencies) - pylon ordering & span keys
# ===========================================================================

def leading_int(label):
    """'12' -> 12, '57/2' -> 57, '12A' -> 12, 'SUBSTATION' -> None."""
    if label is None:
        return None
    m = re.match(r"^\s*(\d+)", str(label))
    return int(m.group(1)) if m else None


def norm_label(text):
    """Normalize label for comparison: '12'/12.0 -> '12', 'Br. SZO' -> 'brszo'."""
    if text is None:
        return ""
    t = str(text).strip()
    if t == "" or t.upper() == "NULL":
        return ""
    m = re.match(r"^(\d+)(?:[.,]0+)?$", t)
    if m:
        return str(int(m.group(1)))
    return re.sub(r"[\s\.\-_]+", "", t.casefold())


class PointLocator(object):
    """Fast nearest-point lookup (grid index). Points: {key: (x, y)}."""

    def __init__(self, pts):
        self.pts = pts
        self.cells = defaultdict(list)
        n = len(pts)
        if n == 0:
            self.minx = self.miny = 0.0
            self.cell = 1.0
            self.gw = self.gh = 0
            return
        xs = [p[0] for p in pts.values()]
        ys = [p[1] for p in pts.values()]
        self.minx, self.miny = min(xs), min(ys)
        span = max(max(xs) - self.minx, max(ys) - self.miny)
        self.cell = (span / max(1.0, math.sqrt(n))) if span > 0 else 1.0
        if self.cell <= 0:
            self.cell = 1.0
        for k, (x, y) in pts.items():
            self.cells[self._cell(x, y)].append(k)
        self.gw = int(span // self.cell) + 1
        self.gh = self.gw

    def _cell(self, x, y):
        return (int((x - self.minx) // self.cell),
                int((y - self.miny) // self.cell))

    def nearest(self, x, y):
        """Returns (distance, key) or None."""
        if not self.pts:
            return None
        cx, cy = self._cell(x, y)
        limit = max(self.gw, abs(cx), abs(cy), abs(cx - self.gw),
                    abs(cy - self.gw)) + self.gw + 2
        best = None
        r = 0
        while r <= limit:
            if r == 0:
                ring = [(cx, cy)]
            else:
                ring = []
                for i in range(cx - r, cx + r + 1):
                    ring.append((i, cy - r))
                    ring.append((i, cy + r))
                for j in range(cy - r + 1, cy + r):
                    ring.append((cx - r, j))
                    ring.append((cx + r, j))
            for c in ring:
                for k in self.cells.get(c, ()):
                    px, py = self.pts[k]
                    d = math.hypot(px - x, py - y)
                    cand = (d, px, py, k)
                    if best is None or cand < best:
                        best = cand
            if best is not None and best[0] <= r * self.cell:
                break
            r += 1
        return (best[0], best[3]) if best else None


def compute_pylon_order(pylons, edges, start_label=None):
    """
    pylons : {fid: (x, y, label)}
    edges  : {(a, b): tier}   tier 0 = phase wire, 1 = shield wire only
    Returns (order, parent, info).
      order  - list of fids in target sequence,
      parent - {fid: parent fid in tree or None},
      info   - diagnostics dictionary.
    """
    info = {"virtual": [], "scores": {}, "components": 1, "cycles_cut": 0}
    if not pylons:
        return [], {}, info

    def pk(f):
        x, y, _ = pylons[f]
        return (x, y, f)

    def dist(a, b):
        return math.hypot(pylons[a][0] - pylons[b][0], pylons[a][1] - pylons[b][1])

    def same_station(a, b):
        """Same non-empty NON-numeric label (e.g., two portals of the same substation)."""
        la, lb = pylons[a][2], pylons[b][2]
        if leading_int(la) is not None or leading_int(lb) is not None:
            return False
        na = norm_label(la)
        return na != "" and na == norm_label(lb)

    # ---------------------------------------------------------- spanning tree (Kruskal)
    uf = {f: f for f in pylons}

    def find(x):
        while uf[x] != x:
            uf[x] = uf[uf[x]]
            x = uf[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra == rb:
            return False
        uf[ra] = rb
        return True

    valid = [((a, b), t) for (a, b), t in edges.items()
             if a in pylons and b in pylons and a != b]
    valid.sort(key=lambda it: (it[1], dist(*it[0]),
                               min(pk(it[0][0]), pk(it[0][1])),
                               max(pk(it[0][0]), pk(it[0][1]))))
    tree = []
    for (a, b), t in valid:
        if union(a, b):
            tree.append((a, b))
        else:
            info["cycles_cut"] += 1

    # attach disconnected fragments / pylons without wires
    while True:
        comps = defaultdict(list)
        for f in pylons:
            comps[find(f)].append(f)
        info["components"] = max(info["components"], len(comps))
        if len(comps) <= 1:
            break
        smallest = min(comps.values(),
                       key=lambda m: (len(m), min(pk(f) for f in m)))
        inside = set(smallest)
        best = None
        for f in smallest:
            for g in pylons:
                if g in inside:
                    continue
                # pylons with identical text labels (same substation) take priority
                cand = (0 if same_station(f, g) else 1, dist(f, g), pk(f), pk(g))
                if best is None or cand < best:
                    best = cand
        f, g = best[2][2], best[3][2]
        union(f, g)
        tree.append((f, g))
        info["virtual"].append((f, g))

    adj = defaultdict(set)
    for a, b in tree:
        adj[a].add(b)
        adj[b].add(a)
    for f in pylons:
        adj.setdefault(f, set())

    # ------------------------------------------------ main path endpoints
    def farthest(src):
        hops = {src: 0}
        length = {src: 0.0}
        q = deque([src])
        while q:
            n = q.popleft()
            for m in adj[n]:
                if m not in hops:
                    hops[m] = hops[n] + 1
                    length[m] = length[n] + dist(n, m)
                    q.append(m)
        far = max(hops, key=lambda k: (hops[k], length[k], pk(k)))
        return far

    first = min(pylons, key=pk)
    u = farthest(first)
    v = farthest(u)
    diameter_ends = {u, v}
    # Start candidates = all tree leaves so a short lead-in before the first junction
    # does not lose to a long branch.
    roots = sorted((f for f in pylons if len(adj[f]) <= 1), key=pk) or [u]

    forced = norm_label(start_label) if start_label else ""
    if forced:
        match = [f for f in pylons if norm_label(pylons[f][2]) == forced]
        if match:
            roots = [min(match, key=pk)]
        else:
            print("[WARNING] START_LABEL '" + str(start_label)
                  + "' not found in pylons - using automatic direction.")

    # -------------------------------------------- preorder traversal from root
    def preorder(root):
        parent = {root: None}
        bfs = [root]
        for n in bfs:
            for m in adj[n]:
                if m not in parent:
                    parent[m] = n
                    bfs.append(m)
        children = defaultdict(list)
        for n in bfs[1:]:
            children[parent[n]].append(n)
        height = {}
        size = {}
        for n in reversed(bfs):
            ch = children[n]
            height[n] = 1 + max((height[c] for c in ch), default=-1)
            size[n] = 1 + sum(size[c] for c in ch)

        def num_key(f):
            n = leading_int(pylons[f][2])
            return n if n is not None else BIG

        ordered_children = {}
        for n in bfs:
            ch = children[n]
            if not ch:
                ordered_children[n] = []
                continue
            heavy = max(ch, key=lambda c: (height[c], size[c], -num_key(c),
                                           tuple(-z for z in pk(c)[:2])))
            lights = sorted((c for c in ch if c != heavy),
                            key=lambda c: (height[c], size[c], num_key(c), pk(c)))
            ordered_children[n] = lights + [heavy]

        order = []
        stack = [root]
        while stack:
            n = stack.pop()
            order.append(n)
            for c in reversed(ordered_children[n]):
                stack.append(c)
        return order, parent

    def score(order):
        nums = [leading_int(pylons[f][2]) for f in order]
        nums = [n for n in nums if n is not None]
        asc = sum(1 for a, b in zip(nums, nums[1:]) if b > a)
        desc = sum(1 for a, b in zip(nums, nums[1:]) if b < a)
        first_num = nums[0] if nums else BIG
        return asc - desc, asc, desc, first_num

    preferred = set(norm_label(x) for x in PREFERRED_START)

    results = []
    for r in roots:
        order, parent = preorder(r)
        sc = score(order)
        info["scores"][r] = sc[:3]
        is_pref = 0 if norm_label(pylons[r][2]) in preferred else 1
        not_end = 0 if r in diameter_ends else 1
        # 1) more ascending numbers than descending, 2) preferred start,
        # 3) diameter endpoint, 4) lower starting number
        results.append((-sc[0], is_pref, not_end, sc[3], pk(r), order, parent, r))
    results.sort(key=lambda t: t[:5])
    _, _, _, _, _, order, parent, root = results[0]
    info["root"] = root
    return order, parent, info


def span_sort_key(pos_a, pos_b):
    """
    Sort key for a span along line order (tree pre-order).
    Span = edge (parent, child); child has the higher index, so key = child index.
    This ensures an entire branch comes before the continuation of the main line.
    """
    if pos_a is None and pos_b is None:
        return (float(BIG), float(BIG))
    if pos_a is None or pos_b is None or pos_a == pos_b:
        p = pos_a if pos_a is not None else pos_b
        return (p + 0.5, float(p))
    return (float(max(pos_a, pos_b)), float(min(pos_a, pos_b)))


def wire_sort_key(value):
    """G1, G2 ... before C1, C2, C3 ..."""
    if value is None:
        return (99, BIG, "")
    text = str(value).strip().upper().replace(" ", "")
    m = re.match(r"^([A-Z]+)(\d+)$", text)
    if m:
        letter, number = m.group(1), int(m.group(2))
        group = 0 if letter.startswith("G") else (1 if letter.startswith("C") else 2)
        return (group, number, text)
    return (98, BIG, text)


def parse_segment(value):
    """'18===Branch A' -> ('18', 'Branch A'); otherwise -> (None, None)."""
    if value is None:
        return None, None
    text = str(value).strip()
    if not text or text.upper() == "NULL":
        return None, None
    parts = [p.strip() for p in re.split(r"\s*=+\s*", text) if p.strip()]
    return (parts[0], parts[1]) if len(parts) == 2 else (None, None)


def pk_of(pylons, f):
    return (pylons[f][0], pylons[f][1], f)


def describe_order(order, pylons, parent):
    """Human-readable sequence summary for the console (branches marked with arrows)."""
    lines = []
    prev = None
    for i, f in enumerate(order):
        label = str(pylons[f][2]) if pylons[f][2] not in (None, "") else "#" + str(f)
        p = parent.get(f)
        mark = ""
        if i > 0 and p is not None and p != prev:
            pl = pylons[p][2]
            mark = "  <- branch from " + (str(pl) if pl not in (None, "") else "#" + str(p))
        lines.append("   %4d. %s%s" % (i + 1, label, mark))
        prev = f
    return lines


def display_label(label):
    """'12.0' -> '12', 'Branch A' -> 'Branch A', empty -> None."""
    if label is None:
        return None
    t = str(label).strip()
    if t == "" or t.upper() == "NULL":
        return None
    m = re.match(r"^(\d+)(?:[.,]0+)?$", t)
    return str(int(m.group(1))) if m else t


def span_name(order, pylons, pos_a, pos_b):
    """Span name in line order: earlier_pylon===later_pylon."""
    lo, hi = min(pos_a, pos_b), max(pos_a, pos_b)
    la = display_label(pylons[order[lo]][2])
    lb = display_label(pylons[order[hi]][2])
    if la is None or lb is None or la == lb:
        return None
    return la + "===" + lb


def norm_wire(value):
    if value is None:
        return None
    t = str(value).strip().upper().replace(" ", "")
    return t if t and t != "NULL" else None


def classify_pylon_types(pylon_ids, edges, ends, p_max, on_min):
    """
    Classify pylon type from gaps between PHASE wires on both sides of the pylon.
    edges : {(a, b): tier} - uses tier 0 only (phase wires)
    ends  : {pylon_fid: [{"nb": neighbor_fid, "cond": wire_id, "pt": (x, y)}]}
    Returns {fid: (type|None, reason, [gaps])}. type=None -> uncertain.
    """
    nb = defaultdict(set)
    for (a, b), tier in edges.items():
        if tier == 0:
            nb[a].add(b)
            nb[b].add(a)
    res = {}
    for p in pylon_ids:
        sides = sorted(nb.get(p, ()))
        if not sides:
            res[p] = (None, "no phase wires", [])
            continue
        if len(sides) == 1:
            res[p] = (None, "dead-end pylon", [])
            continue
        if len(sides) > 2:
            res[p] = (None, "junction / branch (%d directions)" % len(sides), [])
            continue
        per_side = []
        bad = None
        for s_ in sides:
            d = {}
            for w in ends.get(p, ()):
                if w["nb"] != s_:
                    continue
                c = norm_wire(w["cond"])
                if c is None or c in d:
                    bad = "missing or duplicate wire_id"
                    break
                d[c] = w["pt"]
            if bad:
                break
            per_side.append(d)
        if bad:
            res[p] = (None, bad, [])
            continue
        if not per_side[0] or set(per_side[0]) != set(per_side[1]):
            res[p] = (None, "mismatched wire sets on both sides", [])
            continue
        gaps = [math.hypot(per_side[0][c][0] - per_side[1][c][0],
                           per_side[0][c][1] - per_side[1][c][1])
                for c in sorted(per_side[0])]
        if max(gaps) <= p_max:
            res[p] = (VALUE_SUSPENSION, "", gaps)
        elif min(gaps) >= on_min:
            res[p] = (VALUE_STRAIN, "", gaps)
        else:
            res[p] = (None, "gaps in uncertain range", gaps)
    return res


# ===========================================================================
# PART 2: READING QGIS LAYERS
# ===========================================================================

def center_xy(geom):
    if geom is None or geom.isNull() or geom.isEmpty():
        return None
    c = geom.centroid()
    if c is None or c.isNull() or c.isEmpty():
        return None
    p = c.asPoint()
    return (p.x(), p.y())


def line_parts_xy(geom):
    """List of line parts as (x, y) coordinate lists. Z/M ignored for reading only."""
    if geom is None or geom.isNull() or geom.isEmpty():
        return []
    if QgsWkbTypes.geometryType(geom.wkbType()) != QgsWkbTypes.LineGeometry:
        return []
    raw = geom.asMultiPolyline() if geom.isMultipart() else [geom.asPolyline()]
    return [[(p.x(), p.y()) for p in part] for part in raw if len(part) >= 2]


def is_shield_wire(value):
    return value is not None and SHIELD_WIRE_LETTER in str(value).upper()


def read_pylons(layer):
    idx = layer.fields().indexOf(FIELD_PYLON_ID)
    pylons = {}
    no_geom = []
    for f in layer.getFeatures():
        xy = center_xy(f.geometry())
        if xy is None:
            no_geom.append(f.id())
            continue
        lab = f.attribute(idx) if idx != -1 else None
        lab = None if lab is None or str(lab).strip().upper() in ("", "NULL") else str(lab).strip()
        pylons[f.id()] = (xy[0], xy[1], lab)
    return pylons, no_geom


def read_line_features(layer, nr_field=None, seg_field=None, span_field=None):
    items = []
    i_nr = layer.fields().indexOf(nr_field) if nr_field else -1
    i_sg = layer.fields().indexOf(seg_field) if seg_field else -1
    i_sp = layer.fields().indexOf(span_field) if span_field else -1
    for n, f in enumerate(layer.getFeatures()):
        items.append({
            "fid": f.id(),
            "idx": n,
            "geom": f.geometry(),
            "parts": line_parts_xy(f.geometry()),
            "nr": f.attribute(i_nr) if i_nr != -1 else None,
            "seg": f.attribute(i_sg) if i_sg != -1 else None,
            "span": f.attribute(i_sp) if i_sp != -1 else None,
        })
    return items


def snap_part(part, locator, stats):
    (x0, y0), (x1, y1) = part[0], part[-1]
    a = locator.nearest(x0, y0)
    b = locator.nearest(x1, y1)
    if a is None or b is None:
        return None, None
    for d in (a[0], b[0]):
        stats["max_snap"] = max(stats["max_snap"], d)
        if d > WARN_SNAP_DIST:
            stats["far"] += 1
    return a[1], b[1]


def resolve_item(item, locator, pos, label_pos, stats):
    """
    Resolves (pos_a, pos_b, mode, start_pylon_fid, end_pylon_fid).
    mode: geometry | pylon | label | none
    """
    stub = None
    for part in item["parts"]:
        fa, fb = snap_part(part, locator, stats)
        if fa is None:
            continue
        if fa != fb:
            return pos.get(fa), pos.get(fb), "geometry", fa, fb
        if stub is None:
            stub = fa
    la, lb = parse_segment(item["seg"])
    pa = label_pos.get(norm_label(la)) if la is not None else None
    pb = label_pos.get(norm_label(lb)) if lb is not None else None
    if pa is not None and pb is not None and pa != pb:
        return pa, pb, "label", None, None
    if stub is not None:
        return pos.get(stub), None, "pylon", stub, stub
    known = [p for p in (pa, pb) if p is not None]
    if known:
        return known[0], None, "label", None, None
    return None, None, "none", None, None


# ===========================================================================
# PART 3: GEOMETRY REVERSAL PRESERVING Z/M
# ===========================================================================

def _reverse_linestring(ls):
    pts = [ls.pointN(i) for i in range(ls.numPoints())]   # QgsPoint with Z/M
    pts.reverse()
    return QgsLineString(pts)


def reverse_geometry_keep_z(geom):
    """Reverses line geometry WITHOUT dropping Z/M. Returns None if unsupported."""
    try:
        absg = geom.constGet()
        flat = QgsWkbTypes.flatType(geom.wkbType())
        if flat == QgsWkbTypes.LineString:
            new = QgsGeometry(_reverse_linestring(absg))
        elif flat == QgsWkbTypes.MultiLineString:
            if absg.numGeometries() != 1:
                return None            # skip multi-part geometries
            multi = QgsMultiLineString()
            multi.addGeometry(_reverse_linestring(absg.geometryN(0)))
            new = QgsGeometry(multi)
        else:
            return None
        if (QgsWkbTypes.hasZ(new.wkbType()) != QgsWkbTypes.hasZ(geom.wkbType())
                or QgsWkbTypes.hasM(new.wkbType()) != QgsWkbTypes.hasM(geom.wkbType())):
            return None
        old_sig, new_sig = _geom_sig(geom), _geom_sig(new)
        if old_sig is None or new_sig is None or len(old_sig) != len(new_sig):
            return None
        for a_, b_ in zip(old_sig, reversed(new_sig)):
            if not _same_vertex(a_, b_):
                return None
        return new
    except Exception:
        return None


# ===========================================================================
# PART 4: SAFE SHAPEFILE WRITING
# ===========================================================================

STALE_EXT = (".qix", ".sbn", ".sbx", ".idm", ".ind", ".atx", ".fix")
LOCK_EXT = (".lock",)


def _norm_val(v):
    if v is None:
        return ""
    s = str(v).strip()
    return "" if s.upper() == "NULL" else s


def _same_val(a, b):
    a, b = _norm_val(a), _norm_val(b)
    if a == b:
        return True
    try:
        fa, fb = float(a.replace(",", ".")), float(b.replace(",", "."))
        return abs(fa - fb) <= 1e-9 * max(1.0, abs(fa), abs(fb))
    except ValueError:
        return False


def _geom_sig(g):
    if g is None or g.isNull() or g.isEmpty():
        return None
    return [(v.x(), v.y(), v.z() if v.is3D() else None) for v in g.vertices()]


def _same_vertex(v1, v2):
    (x1, y1, z1), (x2, y2, z2) = v1, v2
    if abs(x1 - x2) > 1e-9 or abs(y1 - y2) > 1e-9:
        return False
    if (z1 is None) != (z2 is None):
        return False
    if z1 is None:
        return True
    return abs(z1 - z2) <= 1e-9 or (math.isnan(z1) and math.isnan(z2))


def _same_geom(g1, g2):
    s1, s2 = _geom_sig(g1), _geom_sig(g2)
    if s1 is None or s2 is None:
        return s1 is None and s2 is None
    if len(s1) != len(s2):
        return False
    return all(_same_vertex(a_, b_) for a_, b_ in zip(s1, s2))


def write_shapefile(path, layer, feats, encoding):
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "ESRI Shapefile"
    options.fileEncoding = encoding
    ctx = QgsProject.instance().transformContext()
    try:
        writer = QgsVectorFileWriter.create(
            path, layer.fields(), layer.wkbType(), layer.crs(), ctx, options)
        if writer.hasError() != QgsVectorFileWriter.NoError:
            msg = writer.errorMessage()
            del writer
            return False, msg
        for f in feats:
            if not writer.addFeature(f):
                msg = writer.errorMessage()
                del writer
                return False, msg
        del writer                      # flush and close file
        return True, ""
    except (AttributeError, TypeError):
        # fallback: memory layer (older QGIS versions)
        mem = QgsVectorLayer(
            QgsWkbTypes.displayString(layer.wkbType()), "tmp_mem", "memory")
        mem.setCrs(layer.crs())
        mem.dataProvider().addAttributes(list(layer.fields()))
        mem.updateFields()
        mem.dataProvider().addFeatures(feats)
        mem.updateExtents()
        res = QgsVectorFileWriter.writeAsVectorFormatV3(mem, path, ctx, options)
        code = res[0] if isinstance(res, tuple) else res
        del mem
        return code == QgsVectorFileWriter.NoError, str(res)


def verify_shapefile(path, layer, feats):
    chk = QgsVectorLayer(path, "verify", "ogr")
    if not chk.isValid():
        return False, "written shapefile cannot be loaded"
    if chk.featureCount() != len(feats):
        return False, "feature count mismatch (%d instead of %d)" % (chk.featureCount(), len(feats))
    if QgsWkbTypes.hasZ(chk.wkbType()) != QgsWkbTypes.hasZ(layer.wkbType()):
        return False, "Z dimension changed in geometry type"
    names = [fl.name() for fl in layer.fields()]
    for n, (src, new) in enumerate(zip(feats, chk.getFeatures())):
        if not _same_geom(src.geometry(), new.geometry()):
            return False, "geometry mismatch (record %d)" % (n + 1)
        for name in names:
            if not _same_val(src.attribute(name), new.attribute(name)):
                return False, "attribute mismatch in '%s' (record %d)" % (name, n + 1)
    del chk
    return True, ""


def _release(times=5):
    for _ in range(times):
        gc.collect()
        try:
            from qgis.PyQt.QtWidgets import QApplication
            QApplication.processEvents()
        except Exception:
            pass
    time.sleep(0.3)


def _sidecars(directory, stem):
    pre = stem.lower() + "."
    return [fn for fn in os.listdir(directory)
            if fn.lower().startswith(pre) and not fn.lower().endswith(LOCK_EXT)]


def rewrite_shapefile_layer(layer, ordered_fids, geom_overrides=None, stamp=None,
                            attr_overrides=None):
    """
    Writes layer features in `ordered_fids` order (remaining features appended at the end).
    Returns the reloaded layer (or original layer if skipped/failed).
    """
    if layer is None or not layer.isValid():
        return layer
    project = QgsProject.instance()
    name = layer.name()
    layer_id = layer.id()
    src_path = layer.dataProvider().dataSourceUri().split("|")[0]

    if not src_path.lower().endswith(".shp"):
        print("[WARNING] " + name + ": not a Shapefile - skipping write.")
        return layer
    if layer.isEditable():
        print("[WARNING] " + name + ": layer is in edit mode - save/stop editing and run again.")
        return layer

    geom_overrides = geom_overrides or {}
    attr_overrides = attr_overrides or {}
    by_id = {f.id(): f for f in layer.getFeatures()}
    seen, feats = set(), []
    for fid in ordered_fids:
        f = by_id.get(fid)
        if f is None or fid in seen:
            continue
        seen.add(fid)
        if fid in geom_overrides or fid in attr_overrides:
            f = QgsFeature(f)
            if fid in geom_overrides:
                f.setGeometry(geom_overrides[fid])
            for fname, val in attr_overrides.get(fid, {}).items():
                i = f.fields().indexOf(fname)
                if i != -1:
                    f.setAttribute(i, val)
        feats.append(f)
    for fid, f in by_id.items():
        if fid not in seen:
            feats.append(f)

    enc = layer.dataProvider().encoding()
    if not enc or enc.lower() == "system":
        enc = "UTF-8"

    tmpdir = tempfile.mkdtemp(prefix="ordering_")
    tmp_shp = os.path.join(tmpdir, "output.shp")

    ok, msg = write_shapefile(tmp_shp, layer, feats, enc)
    if not ok:
        print("[ERROR] " + name + ": failed to write temp SHP: " + msg + " - original file untouched.")
        shutil.rmtree(tmpdir, ignore_errors=True)
        return layer
    ok, msg = verify_shapefile(tmp_shp, layer, feats)
    if not ok:
        print("[ERROR] " + name + ": verification failed: " + msg + " - original file untouched.")
        shutil.rmtree(tmpdir, ignore_errors=True)
        return layer

    # --- backup
    directory, base = os.path.split(src_path)
    stem = os.path.splitext(base)[0]
    stamp = stamp or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    if CREATE_BACKUPS:
        bdir = os.path.join(directory, BACKUP_DIR, stamp)
    else:
        bdir = os.path.join(tmpdir, "backup")
    os.makedirs(bdir, exist_ok=True)
    for fn in _sidecars(directory, stem):
        shutil.copy2(os.path.join(directory, fn), os.path.join(bdir, fn))

    # --- save layer style and layer tree position
    temp_qml = os.path.join(tmpdir, "style.qml")
    layer.saveNamedStyle(temp_qml)
    root = project.layerTreeRoot()
    node = root.findLayer(layer_id)
    parent_node, index, visible = None, 0, True
    if node is not None:
        parent_node = node.parent()
        visible = node.itemVisibilityChecked()
        try:
            index = parent_node.children().index(node)
        except ValueError:
            index = 0

    # --- release file lock and replace
    project.removeMapLayer(layer_id)
    del layer
    _release()

    failed = None
    try:
        for fn in _sidecars(directory, stem):          # remove stale spatial indexes
            ext = fn[len(stem):].lower()
            if ext in STALE_EXT:
                os.remove(os.path.join(directory, fn))
        new_files = [fn for fn in os.listdir(tmpdir) if fn.lower().startswith("output.")]
        for attempt in range(10):
            try:
                for fn in new_files:
                    ext = fn[len("output"):]
                    shutil.copy2(os.path.join(tmpdir, fn), os.path.join(directory, stem + ext))
                failed = None
                break
            except PermissionError as e:
                failed = e
                time.sleep(0.4)
                gc.collect()
    except Exception as e:
        failed = e

    if failed is not None:
        print("[ERROR] " + name + ": failed to replace files (" + str(failed)
              + "). Restoring backup.")
        for fn in os.listdir(bdir):
            try:
                shutil.copy2(os.path.join(bdir, fn), os.path.join(directory, fn))
            except Exception:
                pass

    # --- reload layer
    new_layer = QgsVectorLayer(src_path, name, "ogr")
    if not new_layer.isValid():
        print("[ERROR] Failed to reload layer: " + src_path)
        shutil.rmtree(tmpdir, ignore_errors=True)
        return None
    if os.path.exists(temp_qml):
        new_layer.loadNamedStyle(temp_qml)
    try:
        new_layer.dataProvider().createSpatialIndex()      # build fresh .qix
    except Exception:
        pass

    project.addMapLayer(new_layer, False)
    if parent_node is not None:
        parent_node.insertLayer(index, new_layer)
    else:
        root.addLayer(new_layer)
    nn = root.findLayer(new_layer.id())
    if nn is not None:
        nn.setItemVisibilityChecked(visible)
    new_layer.triggerRepaint()

    print("[OK] Saved: " + name + (" (backup: " + bdir + ")" if CREATE_BACKUPS else ""))
    shutil.rmtree(tmpdir, ignore_errors=True)
    return new_layer


# ===========================================================================
# PART 5: PROCESSING A SINGLE POWER LINE
# ===========================================================================

def build_edges(wire_items, locator, stats):
    edges = {}
    for it in wire_items:
        tier = 1 if is_shield_wire(it["nr"]) else 0
        for part in it["parts"]:
            a, b = snap_part(part, locator, stats)
            if a is None or a == b:
                continue
            key = (a, b) if a < b else (b, a)
            edges[key] = min(edges.get(key, tier), tier)
    return edges


def label_positions(pylons, order):
    res = {}
    for pos, f in enumerate(order):
        k = norm_label(pylons[f][2])
        if k and k not in res:
            res[k] = pos
    return res


def collect_phase_ends(wire_items, locator):
    """For every pylon: endpoints of PHASE wires attached to that pylon."""
    ends = defaultdict(list)
    st = {"max_snap": 0.0, "far": 0}
    for it in wire_items:
        if is_shield_wire(it["nr"]):
            continue
        for part in it["parts"]:
            fa, fb = snap_part(part, locator, st)
            if fa is None or fa == fb:
                continue
            ends[fa].append({"nb": fb, "cond": it["nr"], "pt": part[0]})
            ends[fb].append({"nb": fa, "cond": it["nr"], "pt": part[-1]})
    return ends


def text_field_ok(layer, name, value):
    """Returns field index if it exists, is a string type, and fits `value`."""
    idx = layer.fields().indexOf(name)
    if idx == -1:
        return -1
    fld = layer.fields().at(idx)
    if not str(fld.typeName()).lower().startswith(("string", "text", "varchar", "char")):
        return -2
    if fld.length() > 0 and len(value) > fld.length():
        return -3
    return idx


def name_overrides(layer, names, label):
    """names {fid: 'a===b'} -> {fid: {field: value}} only where value changes."""
    if not names:
        return {}
    field = None
    for cand in SPAN_FIELDS:
        if layer.fields().indexOf(cand) != -1:
            field = cand
            break
    if field is None:
        print("[WARNING] %s: missing field %s - span names unchanged." % (label, "/".join(SPAN_FIELDS)))
        return {}
    idx = layer.fields().indexOf(field)
    if text_field_ok(layer, field, "x") < 0:
        print("[WARNING] %s: field '%s' is not a text field - span names unchanged." % (label, field))
        return {}
    cur = {f.id(): f.attribute(idx) for f in layer.getFeatures()}
    res, too_long = {}, 0
    for fid, nm in names.items():
        if _norm_val(cur.get(fid)) == nm:
            continue
        if text_field_ok(layer, field, nm) < 0:
            too_long += 1
            continue
        res[fid] = {field: nm}
    print("[INFO] %s: field '%s' - updating %d of %d resolved spans%s"
          % (label, field, len(res), len(names),
             " (field too short: %d)" % too_long if too_long else ""))
    return res


def detect_pylon_types(pylon_layer, order, pylons, edges, wires, locator):
    """{pylon_fid: 'P'|'ON'} only for confidently classified pylons."""
    try:
        meters = pylon_layer.crs().mapUnits() == QgsUnitTypes.DistanceMeters
    except Exception:
        meters = True
    if not meters:
        print("[WARNING] CRS units are not meters - skipping pylon_type detection.")
        return {}
    ends = collect_phase_ends(wires, locator)
    res = classify_pylon_types(order, edges, ends, GAP_SUSPENSION_MAX, GAP_STRAIN_MIN)
    certain = {f: r[0] for f, r in res.items() if r[0] is not None}
    n_p = sum(1 for v in certain.values() if v == VALUE_SUSPENSION)
    n_on = sum(1 for v in certain.values() if v == VALUE_STRAIN)
    unsure = [(f, r) for f, r in ((f, res[f]) for f in order) if r[0] is None]
    print("[INFO] pylon_type: %s=%d, %s=%d, uncertain (unchanged)=%d"
          % (VALUE_SUSPENSION, n_p, VALUE_STRAIN, n_on, len(unsure)))
    for f, r in unsure[:40]:
        g = (" gaps [m]: " + ", ".join("%.2f" % x for x in r[2])) if r[2] else ""
        print("        pylon %-8s %s%s" % (display_label(pylons[f][2]) or "#" + str(f), r[1], g))
    if len(unsure) > 40:
        print("        ... and %d more" % (len(unsure) - 40))
    return certain


def process_line(pylon_layer, foundation_layer, wire_layer, centerline_layer):
    prefix = pylon_layer.name()[:len(pylon_layer.name()) - len(PYLONS_SUFFIX)] \
        if pylon_layer.name().lower().endswith(PYLONS_SUFFIX) else pylon_layer.name()
    print("")
    print("=" * 72)
    print("[START] Line: " + prefix)
    print("=" * 72)

    pylons, no_geom = read_pylons(pylon_layer)
    if not pylons:
        print("[ERROR] No pylons with valid geometry.")
        return
    if FIELD_PYLON_ID not in [f.name() for f in pylon_layer.fields()]:
        print("[WARNING] Missing field " + FIELD_PYLON_ID + " - direction cannot be determined by numbers.")

    locator = PointLocator({f: (p[0], p[1]) for f, p in pylons.items()})
    stats = {"max_snap": 0.0, "far": 0}

    wires = read_line_features(wire_layer, nr_field=FIELD_WIRE_ID, seg_field=FIELD_SEGMENT)
    edges = build_edges(wires, locator, stats)

    order, parent, info = compute_pylon_order(pylons, edges, START_LABEL)
    pos = {f: i for i, f in enumerate(order)}
    label_pos = label_positions(pylons, order)

    # ---------------------------------------------------------------- report
    print("[INFO] Pylons: %d, spans (pylon pairs): %d" % (len(pylons), len(edges)))
    ranked = sorted(info["scores"].items(), key=lambda kv: (-kv[1][0], pk_of(pylons, kv[0])))
    for r, (sc, asc, desc) in ranked[:4]:
        lab = pylons[r][2] or ("#" + str(r))
        mark = "  <== SELECTED" if r == info.get("root") else ""
        print("[INFO] Start at '%s': ascending=%d, descending=%d%s" % (lab, asc, desc, mark))
    if info["cycles_cut"]:
        print("[WARNING] Cut %d redundant connections forming a loop." % info["cycles_cut"])
    if info["virtual"]:
        print("[WARNING] Geometrically attached (no wires) %d pylons/fragments:" % len(info["virtual"]))
        for a, b in info["virtual"][:15]:
            print("        %s  ->  %s" % (pylons[a][2] or "#" + str(a), pylons[b][2] or "#" + str(b)))
    if stats["far"]:
        print("[WARNING] %d wire endpoints lie farther than %s from nearest pylon (max %.2f)."
              % (stats["far"], WARN_SNAP_DIST, stats["max_snap"]))
    n_branch = sum(1 for i, f in enumerate(order)
                   if i > 0 and parent.get(f) is not None and parent[f] != order[i - 1])
    if n_branch:
        print("[INFO] Branches (branch start count): %d" % n_branch)
    print("[INFO] Pylon sequence:")
    for line in describe_order(order, pylons, parent):
        print(line)

    # -------------------------------------------------- layer ordering
    pylon_order = order + sorted(no_geom)

    # pylon_type (P / ON) from phase wire gaps
    pylon_type = {}
    pylon_attr = {}
    if DETECT_PYLON_TYPE:
        pylon_type = detect_pylon_types(pylon_layer, order, pylons, edges, wires, locator)
        if pylon_type:
            ok_idx = text_field_ok(pylon_layer, FIELD_PYLON_TYPE, VALUE_STRAIN)
            if ok_idx < 0:
                print("[WARNING] %s: missing/non-text/too-short field '%s' - pylon types will not be saved."
                      % (pylon_layer.name(), FIELD_PYLON_TYPE))
            else:
                pylon_attr = {f: {FIELD_PYLON_TYPE: t} for f, t in pylon_type.items()}

    # foundations
    base_order = None
    base_attr = {}
    if foundation_layer is not None and foundation_layer.isValid():
        items = []
        for n, f in enumerate(foundation_layer.getFeatures()):
            xy = center_xy(f.geometry())
            if xy is None:
                items.append((BIG, float(BIG), n, f.id(), None))
                continue
            near = locator.nearest(*xy)
            items.append((pos[near[1]], near[0], n, f.id(), near[1]))
        items.sort()
        base_order = [t[3] for t in items]
        if pylon_type and text_field_ok(foundation_layer, FIELD_PYLON_TYPE, VALUE_STRAIN) >= 0:
            for t in items:
                if len(t) == 5 and t[4] in pylon_type:
                    base_attr[t[3]] = {FIELD_PYLON_TYPE: pylon_type[t[4]]}
        elif pylon_type:
            print("[WARNING] %s: missing/non-text/too-short field '%s' - foundation types will not be saved."
                  % (foundation_layer.name(), FIELD_PYLON_TYPE))

    # wires
    wire_order, wire_geom, wire_names, wire_attr = None, {}, {}, {}
    if wire_layer.isValid():
        keyed, st, unresolved = [], {}, []
        for it in wires:
            pa, pb, mode, fa, fb = resolve_item(it, locator, pos, label_pos, stats)
            st[mode] = st.get(mode, 0) + 1
            if mode in ("none", "label"):
                unresolved.append((str(it["seg"]), str(it["nr"]), mode))
            k = span_sort_key(pa, pb)
            if WRITE_SPAN_NAMES and mode == "geometry" and pa is not None and pb is not None and pa != pb:
                nm = span_name(order, pylons, pa, pb)
                if nm:
                    wire_names[it["fid"]] = nm
            keyed.append((k[0], k[1], wire_sort_key(it["nr"]), it["idx"], it["fid"]))
            if (REVERSE_WIRES and mode == "geometry" and pa is not None
                    and pb is not None and pa > pb):
                g = reverse_geometry_keep_z(it["geom"])
                if g is not None:
                    wire_geom[it["fid"]] = g
        keyed.sort()
        wire_order = [t[4] for t in keyed]
        if WRITE_SPAN_NAMES:
            wire_attr = name_overrides(wire_layer, wire_names, "Wires")
        print("[INFO] Wires - span resolution mode: " + ", ".join(
            "%s=%d" % (k, v) for k, v in sorted(st.items())))
        if unresolved:
            print("[WARNING] Wires resolved by label only or unresolved (check manually):")
            for seg, nr, md in unresolved[:15]:
                print("        %s  %s  [%s]" % (seg, nr, md))
            if len(unresolved) > 15:
                print("        ... and %d more" % (len(unresolved) - 15))

    # centerlines
    axis_order, axis_geom, axis_names, axis_attr = None, {}, {}, {}
    if centerline_layer is not None and centerline_layer.isValid():
        axes = read_line_features(centerline_layer, seg_field=FIELD_SEGMENT, span_field=FIELD_SPAN)
        keyed, st, not_rev = [], {}, 0
        for it in axes:
            pa, pb, mode, fa, fb = resolve_item(it, locator, pos, label_pos, stats)
            st[mode] = st.get(mode, 0) + 1
            k = span_sort_key(pa, pb)
            if WRITE_SPAN_NAMES and mode == "geometry" and pa is not None and pb is not None and pa != pb:
                nm = span_name(order, pylons, pa, pb)
                if nm:
                    axis_names[it["fid"]] = nm
            sn = leading_int(it["span"])
            keyed.append((k[0], k[1], sn if sn is not None else BIG, it["idx"], it["fid"]))
            if REVERSE_CENTERLINES and mode == "geometry" and pa is not None and pb is not None and pa > pb:
                g = reverse_geometry_keep_z(it["geom"])
                if g is not None:
                    axis_geom[it["fid"]] = g
                else:
                    not_rev += 1
        keyed.sort()
        axis_order = [t[4] for t in keyed]
        if WRITE_SPAN_NAMES:
            axis_attr = name_overrides(centerline_layer, axis_names, "Centerlines")
        print("[INFO] Centerlines - span resolution mode: " + ", ".join(
            "%s=%d" % (k, v) for k, v in sorted(st.items())))
        if REVERSE_CENTERLINES:
            print("[INFO] Centerlines reversed to match sequence: %d" % len(axis_geom)
                  + (" (not reversed, multi-part/unsupported: %d)" % not_rev if not_rev else ""))

    if DRY_RUN:
        print("[DRY_RUN] Nothing written.")
        return

    # --------------------------------------------------------------- write
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    rewrite_shapefile_layer(pylon_layer, pylon_order, None, stamp, pylon_attr)
    if base_order is not None:
        rewrite_shapefile_layer(foundation_layer, base_order, None, stamp, base_attr)
    if wire_order is not None:
        rewrite_shapefile_layer(wire_layer, wire_order, wire_geom, stamp, wire_attr)
    if axis_order is not None:
        rewrite_shapefile_layer(centerline_layer, axis_order, axis_geom, stamp, axis_attr)
    print("[OK] Line finished.")


# ===========================================================================
# MAIN
# ===========================================================================

def _by_prefix(project, suffix):
    res = {}
    for l in project.mapLayers().values():
        if isinstance(l, QgsVectorLayer) and l.name().lower().endswith(suffix):
            res[l.name()[:len(l.name()) - len(suffix)].lower()] = l
    return res


def main():
    project = QgsProject.instance()
    pylons = _by_prefix(project, PYLONS_SUFFIX)
    foundations = _by_prefix(project, FOUNDATIONS_SUFFIX)
    wires = _by_prefix(project, WIRES_SUFFIX)
    centerlines = _by_prefix(project, CENTERLINE_SUFFIX)

    if not pylons:
        print("[ERROR] No *_pylons layers found.")
        return

    for prefix, pl in list(pylons.items()):
        wr = wires.get(prefix)
        if wr is None:
            print("[WARNING] No *_wires layer found for " + pl.name() + ".")
            continue
        try:
            process_line(pl, foundations.get(prefix), wr, centerlines.get(prefix))
        except Exception as e:
            import traceback
            print("[ERROR] Line " + prefix + " aborted: " + str(e))
            traceback.print_exc()

    print("")
    print("=" * 72)
    print("DONE.")
    print("=" * 72)


if os.environ.get("ORDERING_NO_AUTORUN") != "1":
    main()
