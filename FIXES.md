# Pipeline fixes and next steps

The goal: **every design gets an exact file, and it counts as editable only when it matches
Fusion.** An editable rebuild of every design is not possible, because a design with no
parametric history (direct modelling, imported bodies) has no timeline to translate. STEP is its
only route.

Design counts below come from one corpus of 353 exported designs (351 timelines, schema 18),
measured on 2026-12-13 with `solidcraft-cli` 0.63.0. The counts overlap: one design can need
several fixes. Expect them to move as SolidCraft's kernel changes.

## Status

| # | Fix | Designs affected (first survey) | Needs a re-run in Fusion | Status |
|---|---|---|---|---|
| 1 | Accept a rebuild only when it matches the original | 7 of 16 rebuilds with a body were wrong | No | Done |
| 2 | Translate Through All extrudes | 72 | No | Done |
| 3 | Match sketch profiles by area and centroid | Most build failures | No | Done |
| 4 | Capture and translate sketch text | 111 | Yes | Open |
| 5 | Merge the two translators | 38 to 79 per feature | No | Open |
| 6 | Add the missing feature types | see below | Probably, for some | Open |
| 7 | Offset faces with no faces; revolves about other axes | about 37 and 30 | Yes, for offset faces | Open |
| 8 | Rebuild assemblies | 180 | Not known | Open |

## Results of fixes 1 to 3

| Rebuilt timelines | Before | After |
|---|---|---|
| Volume matches Fusion | 9 | 40 |
| Script fails to build | 283 | 214 |
| Builds, but the volume is wrong | 20 | 58 |

No design that matched before stopped matching. The "wrong" count rose because more designs now
build far enough to be measured, and the library rejects them. 17 of the 40 matches still have
untranslated timeline steps.

The full library build afterwards gave 40 editable, 6 sketch-only, 301 STEP-only and 6 not
migrated. Of the 344 designs with a solid in Fusion, 338 outputs match its volume.

## Done

### 1. The library checks what it accepts (`f2s library`)

- **Problem:** any rebuild with a body was labelled editable, even when it was a different shape.
- **Change:** `check_rebuild` requires the volume to be within 1e-3 of Fusion's and the bounding
  box within 0.1 mm of the STEP export's. A mismatch falls back to the STEP import, and
  `library.json` says why.
- **New routes:** `unverified` (nothing to compare with) and `mismatch` (differs, and there is no
  STEP to use instead).
- **Untranslated steps:** an accepted rebuild that left steps out says how many in its notes.

### Also fixed: empty files labelled "sketch-only"

A design with a solid in Fusion but no history rebuilt as an empty file, and was reported as a
sketch-only design that migrated fully. This affected 39 designs. They now take the STEP route.

### 2. Through All (`translate.py`, `through_all_params`)

Fusion's extractor does not record which way a Through All ran, so the direction is read from the
faces the feature left: the side of the sketch plane they are on. Faces on both sides, or a cut
with no faces recorded, cut both ways. Any other operation with no faces is left untranslated.

This also corrected the XZ frame in `PLANE_FRAMES`: its `y_dir` is world -Z, not +Z.

### 3. Profile matching (`resolve_profiles`, `match_profiles`)

- **Problem:** one point cannot name a region. The centre of a ring lies in its hole, and the
  recorded point is often wrong off the XY plane (see *Known issues*).
- **Change:** the translator draws the needed sketches with `solidcraft-cli`, reads their regions
  with `sketch.inspect`, and picks by area, then by the nearest centroid. Duplicate arcs are tried
  both ways. A profile that cannot be matched is reported, not guessed.
- **Consequence:** translating now needs `solidcraft-cli`. Without it, the old point picks are
  used.
- `component.py` uses the same `match_profiles`.

Changing only the pick point to the centroid was tried first. Build failures fell from 283 to 265
and exact matches barely moved (3 gained, 2 lost), so area matching is what matters.

### Layout and failed-build handling

- The scripts are now one package, `fusion2solidcraft/`, run with `uv run f2s <command>`, with
  one shared `find_cli`.
- `f2s library` and `f2s check-step` count a saved file only when the run succeeded. Before, a
  file left over from an earlier run could be reported as the new output.

After the reorganisation, all 351 translated scripts were identical to those from before it, and a
full run gave the same library counts: 40 editable, 6 sketch-only, 301 STEP-only, 6 not migrated,
with 338 of 344 solids matching Fusion's volume. That run is the first scorecard.

### Tests added (`tests/golden.py`)

A ring profile, Through All in both directions, and the four outcomes of the library check. The
three shape cases fail on the translator from before these fixes.

## Open fixes

### 4. Sketch text (next)

`ExtractTimeline` records an extrude of sketch text as an unmapped profile (`SketchText`, 198
picks) and never captures the words. Their sketches then have no closed profiles, which is the
largest remaining build error (55 scripts).

1. In `fusion/ExtractTimeline/ExtractTimeline.py`, capture each sketch's texts: words, font,
   style, height, position, rotation, alignment and flips. Confirm the property names against
   Fusion's `SketchText` API. Bump `SCHEMA`.
2. In `translate.py`, emit `sketch.text`, and point the extrude at the text.
3. In `emit_extrude`, refuse a step whose profiles are all unmapped. It currently falls back to
   `"all"`, which extrudes every region in the sketch.
4. Add a golden case, then re-run `ExtractTimeline` in Fusion.

A font must be installed on the machine that builds the design, and letter shapes can differ
slightly between machines.

### 5. One translator

`component.py` handles mirror, circular pattern, combine, split body, remove body, move
body, surface split tools and cuts from other components. `translate.py`, which
feeds the library, handles none of them.

Move those handlers into one engine that works across all of a design's components, checking
each step against `bodies_after`. It is slow (one full run per candidate), so run it only where
the single pass does not match. On 24 designs the single pass failed, `component.py`
fully rebuilt 3, so merging alone will not be enough.

Designs with these steps: split body 79, mirror 78, combine 54, circular pattern 38, move 34.

### 6. Missing features

SolidCraft already has a command for each of these; the translator does not use it.

| Fusion feature | Designs | SolidCraft command |
|---|---|---|
| Sweep | 46 | `solid.sweep` |
| Rectangular pattern | 23 | `solid.pattern.rectangular` |
| Coil | 12 | `solid.coil` |
| Loft | 11 | `solid.loft` |
| Thread | 11 | `solid.thread` |
| Scale | 10 | `solid.scale` |
| Emboss | 9 | `solid.emboss` |
| Hole | 1 | `solid.hole` |

Check what `ExtractTimeline` records for each before translating it. Missing inputs mean a schema
bump and another Fusion run, so batch these with fix 4. Base features (25 designs) are imported
geometry with no inputs, so their designs stay STEP-only.

### 7. Offset faces and revolve axes

- **Offset faces (37 designs):** no face geometry is captured. Read the faces with the timeline
  rolled back, as is done for fillet edges.
- **Revolve axes (about 40):** only world axes through the origin are accepted. `solid.revolve`
  also takes `{"origin": ..., "dir": ...}`, which `axis_param` in `component.py` already
  builds.

### 8. Assemblies

`Occurrence` (180 designs) and joints are not translated. Rebuild each component, place it with
its occurrence transform (`component.insert_design`), then add joints (`joint.create`,
`joint.as_built`). This is the largest job, and it depends on the parts rebuilding well.

## Known issues not in the eight fixes

- **The library does not check STEP imports.** Three import with a wrong volume and are listed as
  `geometry` with no warning. `f2s check-step` catches them.
- **Three STEP imports fail:** one times out and two fail in SolidCraft's kernel (pcurves). These
  belong upstream.
- **Editable is checked for shape, not for editing.** A rebuild that matches is not tested by
  changing a parameter. Volume and bounding box can also miss a feature in the wrong place.
- **Profile `point` is converted twice.** `profile_picks` passes a centroid that is already in
  sketch space through `modelToSketchSpace`. This only affects translation without
  `solidcraft-cli`.
- **Rotated sketches on origin planes** are emitted by plane name, ignoring their transform (one
  sketch in the corpus).
- **`f2s library` overwrites** files of the same name in its output folder, including ones
  edited by hand. Use a new `--out` folder or back them up first.
- **CI does not run the golden tests**, because it has no `solidcraft-cli`.
- **Other build errors:** edges or faces not found for fillet and offset, a cut with no body, and
  extrudes reaching past their target face. Many follow from an earlier untranslated step.

## Next steps

1. Review and commit fixes 1 to 3.
2. Done: `uv run f2s scorecard` runs every design and lists matches gained and lost since the
   previous run.
3. Make `f2s library` check the volume of STEP imports and keep it from overwriting edited
   files.
4. Change a parameter in each editable design and confirm it still builds.
5. Do fix 4, capturing the inputs for fixes 6 and 7 in the same schema bump, so Fusion is re-run
   once.
6. Then fixes 5, 6, 7 and 8, re-ordered by what the scorecard shows.

## How to measure a change

```
uv run python tests/golden.py
uv run f2s scorecard
```

`scorecard` runs every design into its own folder under `~/cad/scorecard` and lists the matches
gained and lost since the previous run. The `verify-fix` skill describes the whole check.

`library.json` in the output folder gives each design's route and why. For the translator's own
numbers, run `uv run f2s translate ~/cad/fusion-timeline --all --verify --outdir <folder>`, which
marks each design's `fidelity` in `rebuild-report.json`. Keep the reports from before the change to
compare. A full run takes well over 10 minutes.

Modules named here are in `fusion2solidcraft/`.

A fix is finished when it has a golden case that fails without it, the golden tests pass, and no
design that matched before has stopped matching. These outputs contain design data, so keep them
out of the repository.
