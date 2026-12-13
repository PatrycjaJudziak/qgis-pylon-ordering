# QGIS Pylon, Foundation, Wire & Centerline Ordering

🇵🇱 Wersja polska: [README.pl.md](README.pl.md)

PyQGIS script that automatically orders all vector features of an overhead power line along its true topological sequence — using only the wire geometries — and safely rewrites the ESRI Shapefiles in place.

Besides reordering records, it can also:

* orient centerlines (and optionally wires) along the line direction,
* classify pylons as suspension (`P`) or strain (`ON`),
* write standardized span names such as `107===1`, `1===2`, `2===3`.

---

## Table of contents

1. [Key features](#key-features)
2. [Expected layers and fields](#expected-layers-and-fields)
3. [Usage](#usage)
4. [Configuration](#configuration)
5. [How it works (logic and calculations)](#how-it-works-logic-and-calculations)
6. [Z and M coordinates](#z-and-m-coordinates)
7. [Safe shapefile writing](#safe-shapefile-writing)
8. [Console report](#console-report)
9. [Limitations and good practice](#limitations-and-good-practice)

---

## Key features

* **Topology reconstruction:** builds a connectivity graph from wire endpoints, turns it into a tree by cutting loops, and attaches disconnected fragments or wire-less pylons (e.g. portals/gantries) to the nearest pylon.
* **Branch-aware ordering:** the main line is the deepest path of the tree; each branch is inserted in full right after its junction pylon, then the main line continues.
* **Automatic direction:** picks the direction in which most numeric `pylon_id` values increase (or respects `START_LABEL`). No hard-coded numbers.
* **Deterministic:** the result does not depend on the current record order — re-running gives exactly the same output.
* **Span & wire sorting:** spans are ordered along the pylon sequence; conductors inside a span are sorted `G1, G2…` before `C1, C2, C3…`.
* **Geometry reversal with Z/M preserved:** centerlines can be flipped to follow the pylon sequence.
* **Attribute enrichment:** `pylon_type` (`P` / `ON`) inferred from phase-wire gaps; span names written as `<from>===<to>`.
* **Safe shapefile replacement:** verified temporary copy, backup, stale index cleanup, fresh `.qix`, style and layer-tree position restored.

## Expected layers and fields

Layers in the QGIS project are matched by **name suffix** (case-insensitive); the part before the suffix is the line name and must be identical across the layers of one line.

| Layer | Required | Fields used |
|---|---|---|
| `<line>_pylons` | yes | `pylon_id`, `pylon_type` (text, optional – written if present) |
| `<line>_wires` | yes | `wire_id` (e.g. `G1`, `C1`…), `segment` (fallback only, e.g. `18===Branch A`), `span` / `segment` (target of span names) |
| `<line>_foundations` | no | `pylon_type` (text, optional) |
| `<line>_centerline` | no | `segment` (fallback), `span` (tie-breaker and target of span names) |

Several lines can be processed in one run (each `<line>_pylons` + `<line>_wires` pair is processed separately).

## Usage

1. Open your project in **QGIS** and make sure layers are named as above.
2. Make sure the layers are **not in edit mode** and are ESRI Shapefiles (`.shp`).
3. Open the **Python Console** (`Ctrl+Alt+P`) → **Show Editor**.
4. Open `qgis_pylon_ordering/pylon_ordering.py`.
5. Adjust the configuration at the top. Recommended first run: `DRY_RUN = True`.
6. Click **Run Script** and read the report in the console. When happy, set `DRY_RUN = False` and run again.

## Configuration

| Parameter | Default | Meaning |
|---|---|---|
| `PYLONS_SUFFIX`, `WIRES_SUFFIX`, `FOUNDATIONS_SUFFIX`, `CENTERLINE_SUFFIX` | `_pylons`, `_wires`, `_foundations`, `_centerline` | Layer name suffixes |
| `FIELD_PYLON_ID` | `pylon_id` | Pylon label used for direction and span names |
| `FIELD_WIRE_ID` | `wire_id` | Conductor identifier |
| `FIELD_SEGMENT` | `segment` | Text like `18===Branch A`, used only as a fallback |
| `FIELD_SPAN` | `span` | Tie-breaker in centerline sorting |
| `SHIELD_WIRE_LETTER` | `G` | A `wire_id` containing this letter is a shield (ground) wire |
| `DRY_RUN` | `False` | `True` = report only, nothing is written |
| `CREATE_BACKUPS` | `False` | `True` = persistent backup in `BACKUP_DIR`; `False` = temporary backup only (used to roll back a failed replacement) |
| `BACKUP_DIR` | `_backups_before_ordering` | Backup subfolder name |
| `REVERSE_CENTERLINES` | `True` | Flip centerlines to follow the pylon sequence |
| `REVERSE_WIRES` | `False` | Same for wires (usually unnecessary) |
| `DETECT_PYLON_TYPE` | `True` | Enable `P` / `ON` classification |
| `FIELD_PYLON_TYPE` | `pylon_type` | Target field for the type |
| `VALUE_SUSPENSION`, `VALUE_STRAIN` | `P`, `ON` | Values written |
| `GAP_SUSPENSION_MAX` | `0.30` m | Max gap for suspension pylon |
| `GAP_STRAIN_MIN` | `1.0` m | Min gap for strain pylon |
| `WRITE_SPAN_NAMES` | `True` | Write `<from>===<to>` names |
| `SPAN_FIELDS` | `("span", "segment")` | First existing text field in the layer receives the name |
| `START_LABEL` | `None` | Force line start by `pylon_id`; `None` = automatic |
| `PREFERRED_START` | `("Portal A",)` | Preferred start when direction is a tie |
| `WARN_SNAP_DIST` | `10.0` | Warn if a wire endpoint is farther than this (map units) from the nearest pylon |

---

## How it works (logic and calculations)

### 1. Reading pylons

Each pylon is reduced to a single point: the **centroid** of its geometry (`x, y`) plus its `pylon_id` label. Empty labels / `NULL` become "no label". Pylons without geometry are not part of the calculation and are appended at the end of the layer.

Label helpers used throughout:

* `leading_int` – leading number of a label: `'12'` → 12, `'57/2'` → 57, `'12A'` → 12, `'SUBSTATION'` → none.
* `norm_label` – normalization for comparison: `'12'`, `12.0` → `'12'`; text is lower-cased with spaces, dots, dashes and underscores removed (`'Br. SZO'` → `'brszo'`).

### 2. Snapping wire endpoints to pylons

For every wire part, the **first and last vertex** (XY only) is snapped to the **nearest pylon**. The nearest-neighbour lookup uses a grid index (`PointLocator`) that scans rings of cells outward and stops as soon as no closer point can exist; ties are broken by coordinates so the result is deterministic.

If an endpoint lies farther than `WARN_SNAP_DIST` from any pylon, it is still snapped, but counted and reported as a warning.

### 3. Building span edges

Every wire part whose two ends snap to **different** pylons `(a, b)` produces an undirected edge (a span). Wires that start and end at the same pylon produce no edge.

Each edge has a **tier**:

* `0` – at least one **phase** wire runs along this span,
* `1` – only **shield** wires (`wire_id` contains `G`).

If several wires run along the same pair, the lowest tier wins (so phase wires outrank shield wires).

### 4. Turning the graph into a tree

Real lines contain loops (double circuits sharing poles, ring connections, snapping errors). The script builds a **minimum spanning tree (Kruskal with union-find)**. Edges are processed in order:

1. tier (phase before shield-only),
2. length (shorter first),
3. coordinates of the end pylons (deterministic tie-break).

An edge that would close a loop is discarded. Because shorter edges are accepted first, a loop is effectively cut at its **longest span** (within the same tier). The number of cut edges is reported as `cycles_cut`.

### 5. Attaching disconnected fragments and wire-less pylons

If the graph has more than one component (e.g. portals/gantries with no wires, or a gap in the data), the script repeats:

1. take the **smallest** component (by size, then by coordinates),
2. find the pair *(pylon in this component, pylon outside)* with the best key:
   * pylons with the **same non-numeric label** first (two portals of the same substation belong together),
   * then the **shortest distance**,
3. join them with a *virtual* edge and merge the components.

All virtual connections are listed in the report so you can check them.

### 6. Choosing the main line and the order inside the tree

For a chosen root (start pylon) the script computes, for each node, the **height** (number of hops down to the deepest leaf) and **subtree size**. Then, for every node with several children:

* the **heavy child** = the one with the greatest height (then size, then lower number, then coordinates) – this is the **main line continuation**,
* all other children are **light** (branches), sorted by height, size, number, coordinates.

Children are visited as **light branches first, heavy child last** in a depth-first pre-order traversal. The effect:

```
junction -> entire branch (with its own sub-branches) -> main line continues
```

So a branch always lands directly after its junction pylon, and the main line is the deepest path of the tree (measured in pylons).

### 7. Choosing the direction (start pylon)

Candidate roots are **all leaves** of the tree (pylons with ≤ 1 neighbour), so a short lead-in before the first junction cannot lose to a long branch. If `START_LABEL` is set and found, it is the only candidate.

For each candidate the full order is computed and scored using the leading numbers of the labels, in sequence order:

```
asc   = number of consecutive pairs where the next number is larger
desc  = number of consecutive pairs where the next number is smaller
score = asc - desc
```

The winning root is chosen by (in this order):

1. highest `score` (most numbers increasing),
2. label listed in `PREFERRED_START`,
3. being an end of the tree diameter (found by a double BFS: farthest pylon from the first one, then farthest from that),
4. lower first number,
5. coordinates.

The console prints the top candidates with their `ascending / descending` counts and marks the selected one.

### 8. Sorting spans (wires, centerlines)

Every wire / centerline gets the positions `pos_a`, `pos_b` of its two end pylons in the final order. The sort key is:

```
(max(pos_a, pos_b), min(pos_a, pos_b))
```

A span is an edge *(parent, child)* and the child always has the larger position, so the key equals the child's position – which is exactly why an entire branch comes before the continuation of the main line. Special cases:

* both ends at the same pylon, or only one end resolved → key `(pos + 0.5, pos)` (placed right after the span arriving at that pylon),
* nothing resolved → end of the layer.

Final sort of wires: `(span key, conductor key, original record order)`. The conductor key puts **`G` wires first** (`G1, G2…`), then **`C` wires** (`C1, C2, C3…`), then other letters, then unparsable values.
Final sort of centerlines: `(span key, leading number of field span, original record order)`.

### 9. How a span is resolved (`resolve_item`)

In order of reliability:

| Mode | When |
|---|---|
| `geometry` | endpoints of any part snap to two different pylons |
| `label` | geometry failed, but the `segment` text (`A===B`) names two labels found in the pylon order |
| `pylon` | the feature starts and ends at one pylon (stub, e.g. a connection to a portal) |
| `none` | nothing could be determined |

Counts per mode are printed; features resolved only by `label` or `none` are listed for manual checking. **Span names and geometry reversal are applied only for `geometry` mode.**

### 10. Foundations

Each foundation is assigned to the **nearest pylon** and sorted by `(position of that pylon, distance to it, original order)`. Foundations without geometry go to the end. They also receive the `pylon_type` of their nearest pylon (when it was classified confidently).

### 11. Pylon type: `P` (suspension) vs. `ON` (strain)

Based **only on phase wires** (shield wires are ignored). Idea: on a suspension pylon the conductors on both sides meet (or almost); on a strain pylon they are separated by a gap (tension insulators / jumpers).

For every pylon:

1. collect the neighbouring pylons connected by phase wires,
2. classify as **uncertain** (existing attribute is left unchanged) when:
   * there are no phase wires,
   * only one side (dead-end pylon),
   * more than two sides (junction / branch),
   * a phase wire has no `wire_id` or the id is duplicated on one side,
   * the sets of conductor ids on the two sides differ,
3. otherwise, for every conductor, take its endpoint at this pylon on side 1 and on side 2 and compute the **2D distance** between them (the *gap*),
4. decide:

```
max(gaps) <= GAP_SUSPENSION_MAX (0.30 m)  ->  P
min(gaps) >= GAP_STRAIN_MIN     (1.0 m)   ->  ON
anything in between                       ->  uncertain
```

The step is skipped (with a warning) if the CRS units are not meters. The value is written only if `pylon_type` exists, is a text field and is long enough.

### 12. Span names

For spans resolved in `geometry` mode the name is `<earlier pylon>===<later pylon>` in **line order**, regardless of how the wire was digitized, e.g. `107===1`, `1===2`, `2===3`. Labels are displayed normalized (`12.0` → `12`). No name is written if a label is empty or both labels are equal. The name goes to the first existing field from `SPAN_FIELDS`, only when it is a text field long enough, and only when the value actually changes.

### 13. Reversing geometries

When `pos_a > pos_b` (geometry digitized against the line order) the line is reversed — centerlines by default, wires if `REVERSE_WIRES = True`. Multi-part geometries are not reversed (counted in the report). After reversing, every vertex is compared against the original in reverse order, and the change is dropped if anything differs.

---

## Z and M coordinates

* **Z** is the elevation of a vertex.
* **M** ("measure") is an extra value stored with each vertex. It is not a spatial dimension; typically it holds a *linear-referencing* value (distance / chainage along the line), a timestamp, or any other measurement attached to the point. A shapefile of type *PolylineZM* stores X, Y, Z and M for every vertex.

The script never converts geometry to 2D. Coordinates are read in XY only for the calculations (snapping, gaps, distances), while the geometry written back keeps its Z/M dimensions, and reversed lines are rebuilt from the original vertex objects so Z and M are reversed together with X and Y.

> Note: the verification step compares X, Y and Z of every vertex and the presence of the Z/M dimensions in the geometry type; individual M values are not compared separately.

## Safe shapefile writing

For every layer that changes:

1. features are put in the new order (anything not listed is appended at the end) and the attribute/geometry overrides are applied,
2. a **temporary shapefile** is written using the source layer's fields, CRS, geometry type and encoding,
3. the temporary file is **verified**: it loads, feature count matches, Z dimension is unchanged, every vertex matches (XYZ, tolerance 1e-9) and every attribute matches (numbers are compared numerically),
4. only then a **backup** of all sidecar files is made (persistent in `BACKUP_DIR` when `CREATE_BACKUPS = True`, otherwise temporary),
5. the layer style (`.qml`) and its position/visibility in the layer tree are saved, and the layer is removed from the project to release file locks,
6. stale index files (`.qix .sbn .sbx .idm .ind .atx .fix`) are deleted and the new files are copied over the old ones (up to 10 retries on `PermissionError`),
7. if replacement fails, the backup is restored,
8. the layer is reloaded, the style applied, a fresh `.qix` built, and the layer is put back in the same place in the layer tree.

Layers that are not shapefiles, or are in edit mode, are skipped with a warning.

## Console report

For every line the script prints: number of pylons and spans, candidate start pylons with ascending/descending counts, number of cut loops, virtual connections, endpoints farther than `WARN_SNAP_DIST`, number of branches, the full pylon sequence (branches marked `<- branch from X`), `pylon_type` statistics with the list of uncertain pylons and their gaps, span resolution modes for wires and centerlines, and how many centerlines were reversed.

## Limitations and good practice

* Shield wires are recognised only by the letter in `wire_id` (`G` by default).
* Direction relies on numeric `pylon_id` values; without numbers it falls back to `PREFERRED_START`, the tree diameter and coordinates.
* Pylon type uses 2D gaps and requires a CRS in meters, matching conductor ids on both sides and exactly two directions at the pylon.
* Multi-part geometries are never reversed.
* Only ESRI Shapefiles are rewritten.
* Always start with `DRY_RUN = True`, review the pylon sequence and warnings, and work on a copy of the data (or set `CREATE_BACKUPS = True`).
