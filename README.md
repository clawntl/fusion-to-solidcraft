# fusion-to-solidcraft

Scripts that move designs from Autodesk Fusion 360 to [SolidCraft](https://github.com/tangency-labs/solidcraft),
an open-source parametric CAD application. Two scripts run inside Fusion and write each design's
geometry (STEP), Fusion's own volume and area for it, and its parametric timeline (parameters,
sketches, constraints and features) as JSON. Scripts run outside Fusion then translate those
timelines into SolidCraft designs and check every result against Fusion's measurements.

Method, verification and results are described in
[Rebuilding a Fusion 360 parametric timeline in SolidCraft with an LLM agent](https://totaloverwatchproductions.com/page/fusion-to-solidcraft-timeline/).

**Status: early, changes often.** Expect the JSON shape (`SCHEMA` in `ExtractTimeline.py`) and
the translator's coverage to move between commits.

## Requirements

- A licensed Fusion 360 installation, signed in to the account that owns the designs. Extraction
  runs inside Fusion.
- Your own designs.
- [uv](https://docs.astral.sh/uv/), which provides Python 3.9+ for everything that runs outside
  Fusion.
- `solidcraft-cli` for translation and verification: on `PATH`, named by `$SOLIDCRAFT_CLI`, or
  (Windows) in SolidCraft's install folder under `Program Files`.
- Optional, for `f2s inventory`: `uv sync --extra inventory`.

The scripts use only Fusion's public Python scripting API. They do not read, parse or
reverse-engineer the `.f3d` format. (`f2s inventory` reads only the preview images that an
`.f3d` archive carries as ordinary zip entries.)

## Set up

```
uv sync                    # creates .venv and installs the f2s command
uv run f2s convert         # translate every timeline and build ~/cad/solidcraft-library
uv run f2s scorecard       # run every design and compare with the previous run
uv run python tests/golden.py
```

`convert` uses the default folders under `~/cad`; `--timelines`, `--export`, `--scripts` and
`--out` change them. A file in the output folder that was edited since it was written is kept, and
the new one is saved beside it as `<name>.rebuilt.solidcraft`; `--overwrite` replaces it. `uv run f2s` lists the other commands.

## Layout

| Path | Holds |
|---|---|
| `fusion/` | the two scripts that run inside Fusion |
| `fusion2solidcraft/` | everything that runs outside it, behind the `f2s` command |
| `tests/golden.py` | the regression suite |
| `FIXES.md` | what is fixed, what is open, and the next steps |

## Install the Fusion scripts

Copy the two folders under `fusion/` into Fusion's scripts folder:

- Windows: `%APPDATA%\Autodesk\Autodesk Fusion 360\API\Scripts\`
- macOS: `~/Library/Application Support/Autodesk/Autodesk Fusion 360/API/Scripts/`

so that you have `Scripts/ExportAllDesigns/ExportAllDesigns.py` and
`Scripts/ExtractTimeline/ExtractTimeline.py`. In Fusion, open
**Utilities → Add-Ins → Scripts and Add-Ins**; both appear under *My Scripts*.

Settings are constants at the top of each script:

| Script | Setting | Meaning |
|---|---|---|
| `ExportAllDesigns` | `OUT_DIR` | Output folder (default `~/cad/fusion-export`) |
| | `EXPORT_STEP`, `EXPORT_F3D` | Which files to write per design |
| | `ALL_HUBS` | Walk every hub you belong to, not only the active one |
| | `SELECT` | `"all"`, or a case-insensitive substring of the design name or its project/folder path; keep it the same as in `ExtractTimeline` |
| | `PROJECT` | Walk only this project (exact name, case-insensitive); `""` walks every project |
| `ExtractTimeline` | `OUT_DIR` | Output folder (default `~/cad/fusion-timeline`) |
| | `SELECT` | `"all"`, a group name from `GROUPS`, `"list"` (paths in `SELECT_LIST`), or a substring of the design name or folder |
| | `PROJECT` | Walk only this project (exact name, case-insensitive); `""` walks every project |
| | `LIMIT` | Stop after this many designs; `0` = no limit. Use a small number for a first run |
| | `ROLLBACK_FOR_EDGES`, `MEASURE_EACH_STEP`, `PROBE_UNMAPPED` | Roll back to read consumed inputs; record measurements after every step; record what unmapped feature types expose |
| | `EXTRA_CAPTURE`, `BODY_STATE_EACH_STEP` | Record the inputs of mirror, pattern, split, combine, remove and move features; record every body of the feature's component after each step. Both are needed by `f2s component`. `MEASURE_EACH_STEP` is off by default: it recomputes the whole design after every step, which is very slow on large assemblies |

## Run

1. **ExportAllDesigns** (in Fusion). Writes one STEP and one F3D per design under
   `OUT_DIR/<Hub>/<Project>/<folders>/`, and `manifest.json` with Fusion's own volume, area and
   body count per design. Only visible bodies are measured, because only visible bodies are
   exported. Resumable: designs already exported are skipped.
2. **ExtractTimeline** (in Fusion). Writes one `<Design>.timeline.json` per design: user
   parameters with their expressions, sketch curves, constraints and dimensions, and each feature
   with its inputs. With `BODY_STATE_EACH_STEP` (on by default) it also rolls the timeline to every
   feature and records each body of that feature's component, which makes a run much slower on
   large assemblies. Resumable: designs already at the current `SCHEMA` are skipped.

Both scripts are meant to be started and left alone. A large hub takes a long time, and Fusion's
window can stay unresponsive for minutes while designs are enumerated.

Then, outside Fusion:

| Script | Reads | Produces |
|---|---|---|
| `f2s check-step` | the export tree and `manifest.json` | imports each STEP with `solidcraft-cli`, compares volume and area with Fusion's, writes `migration-report.json`; `--convert` also saves a `.solidcraft` per design, `--thumbs` a PNG |
| `f2s translate` | a `.timeline.json` or a tree (`--all`) | a SolidCraft command script per design plus a `.coverage.json` naming every step that was or was not translated, and why; `--verify` builds it and compares with the manifest |
| `f2s library` | the timelines and the export | one `.solidcraft` per design by the best route available — the rebuilt timeline (editable) if it matches the original, else the STEP import (exact, not editable) — and `library.json` saying which route each took and why |
| `f2s inventory` | a folder of `.f3d` files | an HTML contact sheet of every design's preview, cross-referenced with the migration report |

Each script prints `--help`.

## Rebuild one component, checked step by step

`f2s translate` translates a whole design in one pass. For multi-body parts and
assemblies, where Fusion does not record every feature input, two further scripts work on one
component at a time. They need a timeline extracted with `EXTRA_CAPTURE` and
`BODY_STATE_EACH_STEP` on (schema 18), which records the inputs of mirror, pattern, split,
combine, remove and move features and every body of the component after each step.

| Script | Reads | Produces |
|---|---|---|
| `f2s component` | a timeline and a component name | a SolidCraft command script for that component, built in its own space, and with `--report` a per-step report |
| `f2s constrain` | the timeline, the component and a script from `f2s component` (sketches are found by the names it gives them) | the same script with Fusion's sketch constraints and dimensions applied (keeping their parameter expressions), each sketch then taken to dof 0 with AutoConstrain |

`f2s component` runs the partial script after every feature and matches SolidCraft's
bodies to the bodies Fusion had after the same step (volume, centre of mass and bounding box),
renaming them to Fusion's names so that later steps can refer to them. Where an input was not
recorded, or the recorded one does not reproduce Fusion's result, it tries candidates in turn and
keeps the one that does. Among them:

- **Mirror, pattern and split:** construction planes, origin planes and planes through the
  bodies' bounding boxes; for a split, faces of other bodies and sketch curves, and chained
  splits when one Fusion split cut several bodies.
- **Extrude:** both sides, Fusion's per-side symmetric convention, `extend_to_face`, a distance
  read from Fusion's bounding box when the "to" entity was not captured, a new body combined
  afterwards, and an extrude of the body's own face when a join fails in the boolean.
- **Fillet and chamfer:** one body at a time, then edge by edge, keeping what the kernel accepts.
- **Cuts from other components:** Fusion records a cut that reaches into another component only
  in the component that made it. When a component's bodies change with no feature of its own,
  the other components' cuts since its last step are replayed onto it, and the ones that bring
  it to Fusion's volume are kept.
- **Duplicate sketch curves:** removed. Where Fusion has the same arc twice with its ends
  swapped, both directions are tried until the profiles match.

Each step is printed as `ok`, `~~` (built, but off Fusion's numbers: the deviation is shown),
`XX` (not built, with the reason) or `!!` (not translatable, with the reason). A component is
finished only when every step is `ok`. Every candidate is a full run of the script so far, so a
long timeline, or a step that falls through many candidates, takes minutes to hours; run several
components in parallel only if memory allows.

`f2s constrain` checks every sketch point before and after: a relation that would move
geometry, or that SolidCraft refuses, is left out and listed in `<out>.cons.json`. Changing a
parameter that a Fusion dimension used then drives the SolidCraft sketch.

```
uv run f2s component Design.timeline.json "Part" part.json --report part.report.json
uv run f2s constrain Design.timeline.json "Part" part.json part_constrained.json
solidcraft-cli run part_constrained.json --save Part.solidcraft
```

## Verification

A rebuild is checked against Fusion's numbers, not against "it built":

- **Whole design:** the rebuilt volume is compared with the volume Fusion reported at export.
  The tolerance (1e-3 relative) was set from a control part: curved-face volumes are measured from
  a tessellation, so a plain cylinder reads about 1e-4 under its analytic value.
- **Per step:** with `MEASURE_EACH_STEP` on (off by default), `ExtractTimeline` rolls the
  timeline marker to each step and records volume, area, body count and bounding box for the
  whole design there; with `BODY_STATE_EACH_STEP` it records each body of the feature's own
  component, which is what `f2s component` compares against. A rebuild is replayed one step at a
  time and compared at each one, so a difference is attributed to the step that introduced it.
  Compare what each step adds, not only the running total, and compare the bounding box as well
  as the volume: a feature built at the wrong height keeps the volume and moves the box.
- **Consumed inputs:** a fillet, chamfer or draft destroys the edges or faces it was given, so
  those are read with the timeline rolled back to just before the feature. They are recorded as
  points on the geometry (and, for faces, area and centroid), which is how SolidCraft selects.
- **Nothing is dropped silently:** an untranslated step is listed in the coverage report with a
  reason; an unreadable selection is recorded as such in the timeline.

`f2s library` calls a rebuild editable (`parametric`) only when its volume is within 1e-3 of
Fusion's and its bounding box is within 0.1 mm of the STEP export's. Otherwise the STEP import is
used. A rebuild with nothing to compare against is marked `unverified`. A file that differs from
Fusion's volume anyway (a rebuild with no STEP to use instead, or a STEP that imports wrongly) is
marked `mismatch`.

A design whose text could only be approximated, and which otherwise matches (same bodies and box,
every solid step translated), is `approximate`: editable, listed with what was changed, with the
exact STEP import beside it as `<name>.exact.solidcraft`. **Check its text before printing.**

`f2s scorecard` also moves each length parameter of every editable design up and down by 5% and
reports the ones that no longer build.

`tests/golden.py` is the regression suite for the translator. It writes timelines for
invented shapes whose volumes are known in closed form (a rounded plate, a chamfered block, a
shelled box, a parametric plate rebuilt at a second thickness, a constrained sketch, a ring profile,
Through All cuts both ways, revolves about a sketch line and an offset axis, sketch text) plus checks
of the library's match test and edit protection, the scorecard, and negative
controls (an unmapped feature type and a suppressed feature, which must be reported, not
translated), translates and builds them, and compares. It needs `solidcraft-cli`; it does not
need Fusion.

## What translates

`f2s translate` (one pass over the whole design), as of the mid-October 2026 survey:

- **Translated:** sketches, extrude (including Through All; its direction is read from the faces
  it left), revolve (including about sketch lines and offset axes), sketch text, fillet, chamfer,
  shell, draft, offset faces. Sketch text becomes editable SolidCraft text: Fusion's words, in its
  font or else Arial, filling the box the letters filled. It is not a letter-for-letter copy, and
  anything approximated is a warning. Text embossed on a flat face, and outward shells, are
  translated too; these two need a timeline at schema 20. Sketch profiles are matched by
  area and centroid against what SolidCraft finds, so translating needs `solidcraft-cli`; without
  it they are picked by a single point, which is often wrong.
  Sketch constraints and dimensions only with `--constraints`, best effort and unchecked; use
  `f2s constrain` for constraints that are checked not to move geometry and that take
  each sketch to dof 0.
- **Not yet translated:** loft, sweep, hole, pattern, mirror, combine, thread, sheet metal,
  assemblies.

`f2s component` (one component, checked against Fusion after every step) also handles:

- mirror and circular pattern (of bodies or features), combine (join, cut, intersect), split
  body, remove body, move body;
- surface extrudes of sketch curves, used as split tools;
- cuts that another component made into this one (assembly-context cuts), replayed when
  Fusion's bodies changed with no feature of the component's own. A cut made by extruding
  another component's face, not a sketch profile, is not replayed yet;
- the bodies of a multi-body part kept apart and named as in Fusion.

Still not handled there: rectangular pattern, loft, sweep, hole, thread, and placing the rebuilt
components as an assembly (each component is built in its own space; place it with its
occurrence transform, e.g. `component.insert_design` with a matrix). A fillet that SolidCraft's
kernel refuses at Fusion's radius is reported as `XX`, not approximated.

Designs with no modelling history (imported bodies, assemblies) have no timeline to translate;
for those the STEP route in `f2s check-step` / `f2s library` is the correct result.
Many build failures are in the SolidCraft kernel rather than in translation, and they change as
SolidCraft changes.

## Design data stays out of this repository

`.gitignore` excludes geometry (`*.f3d`, `*.step`, `*.stl`, SolidCraft's `*.solidcraft` and `*.sc`, …), every JSON/HTML/CSV output of the
pipeline, renders, and the default output folders. Keep it that way in forks: an extracted timeline
contains the full design.

## License

Apache License 2.0 — see `LICENSE` and `NOTICE`. Copyright 2026 Total Overwatch Productions LLC.

Not affiliated with or endorsed by Autodesk, Inc. Fusion 360 is a trademark of Autodesk, Inc.
