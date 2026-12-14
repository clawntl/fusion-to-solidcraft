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
| 4 | Capture and translate sketch text | 111 | Yes | Capture proven on 3 designs; emboss waits for a run |
| 5 | Merge the two translators | 38 to 79 per feature | No | Open |
| 6 | Add the missing feature types | see below | Probably, for some | Open |
| 7 | Offset faces with no faces; revolves about other axes | about 37 and 30 | Yes, for offset faces | Axes done; faces wait for a Fusion run |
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

## Second round (same day)

| | Before | After |
|---|---|---|
| Editable and matching | 40 | 42 |
| Outputs with Fusion's volume | 338 | 338 |
| STEP imports with a wrong volume, flagged | 0 of 3 | 3 of 3 |

None lost. All 351 translated scripts are the same with the final code as in the scorecard run.

- **STEP volume:** `f2s library` marks a wrong-volume STEP import `mismatch`.
- **Edited files:** a file changed since it was written is kept, and the new output goes beside it
  as `.rebuilt.solidcraft`. `--overwrite` replaces it.
- **Revolve axes:** a sketch line is now read in its sketch's coordinates, and offset axes are
  passed as `{origin, dir}`.
- **Parameter edits:** `f2s scorecard` changes each length parameter and rebuilds.

**Editable does not yet mean parametric.** Of the 42 editable designs, 33 have no length
parameters, 6 have only parameters that drive nothing, 2 break when one changes and **1 can really
be edited**. Sketches are drawn as fixed numbers, so `constraints.py` (or `translate --constraints`)
has to reach the main pipeline before parameters do much.

## Open fixes

### 4. Sketch text and emboss: words and size, not exact letters

Full scorecard after this change: 42 editable and matching and 338 with Fusion's volume, both
unchanged with none lost, plus 3 `approximate`.

Text becomes editable `sketch.text`. It uses Fusion's font where it is available, else Arial, and
fills the box the letters filled. Anything approximated is a warning in the coverage file, the
library record and the sketch's name. The library calls such a design `approximate` when bodies and
box still match and no solid step is missing, and writes the exact STEP import beside it.

Why exact letters are not attempted:

- With a font that Fusion no longer has, it reports the text in a substitute at about 72% of the
  size, although the solid it built is right. Sizes therefore come from the built bodies where the
  text made new ones.
- Bold text is reported in the regular weight.
- Where a text joins or cuts an existing body, or shares a step with other profiles, only the
  text box is available. With a missing font its size is wrong; the warning says so.

The recorded outline is used only to choose which way up the words go. Emboss and outward shell
need a timeline at schema 20, **not yet run inside Fusion**.

Fonts seen in the corpus that were not installed here: Cooper Black, Magneto, Segoe Print, Bookman
Old Style, Grand National, Lucida Bright, Caladea, Artifakt Element. Their texts are drawn in Arial, with a warning.

One text extruded opposite to its sketch normal with no flip flag set. Extrudes otherwise follow
the normal in 470 of 471 cases. Check it after the re-run.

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

- **Offset faces (37 designs):** the extractor now reads them rolled back; it waits for the run.
- **Revolve axes:** done. 26 steps still have no axis recorded.

### 8. Assemblies

`Occurrence` (180 designs) and joints are not translated. Rebuild each component, place it with
its occurrence transform (`component.insert_design`), then add joints (`joint.create`,
`joint.as_built`). This is the largest job, and it depends on the parts rebuilding well.

## Known issues not in the eight fixes

- **Three STEP files import with a wrong volume.** They are now listed as `mismatch`.
- **Three STEP imports fail:** one times out and two fail in SolidCraft's kernel (pcurves). These
  belong upstream.
- **Profile `point` is converted twice.** `profile_picks` passes a centroid that is already in
  sketch space through `modelToSketchSpace`. This only affects translation without
  `solidcraft-cli`.
- **Rotated sketches on origin planes** are emitted by plane name, ignoring their transform (one
  sketch in the corpus).
- **CI does not run the golden tests**, because it has no `solidcraft-cli`.
- **Other build errors:** edges or faces not found for fillet and offset, a cut with no body, and
  extrudes reaching past their target face. Many follow from an earlier untranslated step.

## Found, not fixed

- An extrude of **faces** (no sketch profile, `face_points` recorded) is written as an extrude of
  "all" profiles and counted as translated. It should be translated properly or reported.

## Next steps

1. Review and commit the second round.
2. Re-run `ExtractTimeline` (schema 20) on a design with an emboss, then on all of them.
3. Bring sketch constraints into the main pipeline, so that parameters drive the shape.
4. Then fixes 5, 6 and 8, re-ordered by what the scorecard shows.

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
