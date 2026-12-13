---
name: verify-fix
description: Verify a change to the Fusion to SolidCraft pipeline (translator, component rebuilder, library builder) with the golden tests and a before/after scorecard, then record it in FIXES.md. Use after editing anything in fusion2solidcraft/, or when asked whether a fix works or broke something.
---

# Verify a pipeline change

1. **Baseline first.** A scorecard from before the change must exist under `~/cad/scorecard`. If
   none does, stash or check out the unchanged code and run `uv run f2s scorecard`, then restore.
   Never discard uncommitted work to do this.
2. **Golden case.** Add a case to `tests/golden.py` for the behaviour changed, and confirm it
   fails without the change and passes with it.
3. `uv run python tests/golden.py` must pass.
4. `uv run f2s scorecard`, in the background: it takes well over 10 minutes. It exits 1 if a
   design lost its match.
5. **For each lost design**, find the cause in that run's `library/library.json` and the script's
   `.coverage.json`. Fix it, or report it to the user. Do not call the change verified.
6. If `component.py` or `constraints.py` changed, also run `uv run f2s component` (and
   `f2s constrain`) on a few designs that rebuilt fully before: no golden case covers them.
7. Update `FIXES.md`: the status table, the before and after counts, and anything found but not
   fixed. Counts only, no design names.

Report the gained and lost counts and say plainly what was not checked.
