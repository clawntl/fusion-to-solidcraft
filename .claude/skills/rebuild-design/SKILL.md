---
name: rebuild-design
description: Rebuild one Fusion design by hand as an editable, parametric SolidCraft file when the automatic pipeline only produces a frozen STEP import or fails. Use when asked to make a particular design editable, or to add a parameter (size or engraved text) to it.
---

# Rebuild one design by hand

Inputs, all under `~/cad`: the design's `.timeline.json` (intent: parameters, sketches, features),
its STEP export (the shape to match) and Fusion's volume and area in `fusion-export/manifest.json`.
Outputs stay under `~/cad`, never in the repository.

1. **Try the pipeline first:** `uv run f2s translate <timeline> --verify`, or `f2s component` for a
   multi-body part. Read the coverage report to see which steps are the problem.
2. **Make a reference:** `solidcraft-cli run --in <design>.step --save ref.solidcraft`, then
   `solidcraft-cli eval ref.solidcraft` for each body's volume, area, faces and bounding box.
3. **Write a command script** (`{"commands": [...]}`) and build it with
   `solidcraft-cli run script.json --save <new name>.solidcraft`. Save under a new name; do not
   overwrite a file the user may have open (`.~<name>.lock` beside it). `solidcraft-cli commands
   <filter>` lists commands and parameters.
   - Define parameters first, keeping Fusion's names and expressions.
   - For exact outlines (logos, splines), project them from the reference with `sketch.project`
     and read them with `sketch.inspect`.
   - Engraved words: a parameter with `"unit": "text"` and `sketch.text` with `text_expression`.
     The font is not a parameter.
4. **Check against the reference:** per body, volume and area, face count, centre of mass and
   bounding box. Run `inspect.interference`. Render with `solidcraft-cli snapshot` and look.
5. **Check it is parametric:** `solidcraft-cli eval <file> --param NAME=EXPR` for each parameter,
   larger and smaller. Every run must succeed with closed bodies.

Known traps: an outward `solid.shell` can be refused. To hollow a closed box before splitting it,
build the outer box and use `solid.shell` inward with `body` and no faces; cutting out an inner box
instead leaves a closed-cavity warning. Delete or suppress any tool body left unused, even a hidden
one. Split bodies need names that survive a size change; fillet order can decide whether a fillet
builds.

Report each check with its numbers, what is approximated or left out, and which sizes are typed
values that no parameter drives.
