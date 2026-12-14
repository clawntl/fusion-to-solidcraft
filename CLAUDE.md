# fusion-to-solidcraft

Converts Autodesk Fusion 360 designs to SolidCraft. `README.md` describes the pipeline, `FIXES.md`
what is fixed and what is open.

## Commands

```
uv sync
uv run python tests/golden.py     # needs solidcraft-cli
uv run f2s convert                # translate everything, build ~/cad/solidcraft-library
uv run f2s scorecard              # measure a change against the previous run
```

`fusion/` runs inside Fusion's own Python; everything else is the `fusion2solidcraft` package.

## Rules

- **Design data stays out of git.** Timelines, scripts, reports, scorecards and renders contain
  real designs. Do not put design names in code, tests, docs or commit messages either.
- **Check against Fusion's numbers, not "it built".** A rebuild is correct when its volume and
  bounding box match the original. The one exception is approximated text (another font or
  weight): the library labels it `approximate`, never `parametric`, and keeps the exact STEP import
  beside it.
- **A fix needs a golden case that fails without it.** Use invented shapes with volumes known in
  closed form.
- **No design that matched before may stop matching.** Run the scorecard before and after.
- **Nothing is dropped silently.** An untranslated step is reported with a reason.
- **Do not overwrite hand-edited designs.** `convert` and `library` replace files of the same name
  in their output folder only with `--overwrite`; without it an edited file is kept.
- A change to what `ExtractTimeline` records bumps `SCHEMA` and needs a new run inside Fusion.

## Skills

- `verify-fix`: after changing the translator, rebuilder or library.
- `rebuild-design`: making one design editable by hand when the pipeline cannot.
