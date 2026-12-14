# SPDX-License-Identifier: Apache-2.0
"""Measure a change: run every design, then list what was gained and lost since the last run.

    f2s scorecard                 run everything, compare with the previous scorecard
    f2s scorecard --library DIR   score a library that is already built
    f2s scorecard --against FILE  compare with a particular scorecard

Each run is kept in its own folder under ~/cad/scorecard. Exit status is 1 when a design that was
right before is not right now.
"""

import argparse
import datetime
import concurrent.futures
import json
import os
import subprocess
import sys

from .solidcraft import find_cli
from .translate import REBUILD_TOL, fusion_volumes

HOME = os.path.expanduser("~")

# What a design can lose. "editable": rebuilt from its timeline and matching the original.
# "exact": the output, by whichever route, has Fusion's volume.
# "survives_edit": an editable design still builds when each length parameter is changed, and at
# least one of them changes its shape.
MEASURES = ("editable", "exact", "survives_edit")

EDIT_FACTOR = 1.05  # how far each length parameter is moved, up and down


def evaluate(cli, path, *params):
    """What `solidcraft-cli eval` says of a design, or None if it does not build."""
    cmd = [cli, "eval", path]
    for p in params:
        cmd += ["--param", p]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return None
    if r.returncode != 0 or not r.stdout.lstrip().startswith("{"):
        return None
    return json.loads(r.stdout)


def edit_test(cli, path):
    """Move each length parameter a little and rebuild.

    Returns {"parameters": how many were tried, "broken": the names it failed for, "inert": the
    names that changed nothing}.
    """
    base = evaluate(cli, path)
    out = {"parameters": 0, "broken": [], "inert": []}
    if not base:
        return out

    def volumes_of(d):
        return [round(b["volume_mm3"], 3) for b in d.get("bodies") or []]

    for p in base.get("params") or []:
        if p.get("model") or p.get("unit") not in ("mm", "cm", "m", "in", "ft"):
            continue
        out["parameters"] += 1
        moved = False
        for factor in (EDIT_FACTOR, 1 / EDIT_FACTOR):
            d = evaluate(cli, path, "{}=({}) * {:.6f}".format(p["name"], p["expression"], factor))
            if not d or len(d.get("bodies") or []) != len(base.get("bodies") or []) \
                    or not all(b.get("closed") for b in d["bodies"]):
                out["broken"].append(p["name"])
                break
            moved = moved or volumes_of(d) != volumes_of(base)
        else:
            if not moved:
                out["inert"].append(p["name"])
    return out


def survives(test):
    """A real edit: some parameter changes the shape, and none of them breaks the build."""
    return not test["broken"] and test["parameters"] > len(test["inert"])


def score(library, volumes):
    """Reduce library.json's records to one small record per design."""
    out = {}
    for r in library:
        # an approximate design has the exact import beside it
        want = volumes.get(r["design"].lower())
        got = r.get("exact_volume_mm3") or r.get("volume_mm3")
        out[r["design"]] = {
            "route": r["route"],
            "editable": r["route"] == "parametric",
            "exact": bool(want and got and abs(got - want) / want <= REBUILD_TOL),
        }
    return out


def compare(before, after):
    """{measure: (gained, lost)} between two scores. A design that vanished counts as lost."""
    out = {}
    for m in MEASURES:
        was = {d for d, r in before.items() if r.get(m)}
        now = {d for d, r in after.items() if r.get(m)}
        out[m] = (sorted(now - was), sorted(was - now))
    return out


def previous_card(root, current):
    """The newest scorecard.json under `root` other than `current`, or None."""
    if not os.path.isdir(root):
        return None
    for name in sorted(os.listdir(root), reverse=True):
        path = os.path.join(root, name, "scorecard.json")
        if os.path.exists(path) and os.path.abspath(path) != os.path.abspath(current):
            return path
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 epilog="Keep scorecards out of the repository: they name designs.")
    ap.add_argument("--timelines", default=os.path.join(HOME, "cad", "fusion-timeline"))
    ap.add_argument("--export", default=os.path.join(HOME, "cad", "fusion-export"))
    ap.add_argument("--runs", default=os.path.join(HOME, "cad", "scorecard"),
                    help="where runs are kept")
    ap.add_argument("--library", default=None,
                    help="score this built library instead of running the pipeline")
    ap.add_argument("--against", default=None, help="scorecard.json to compare with")
    args = ap.parse_args()

    run_dir = os.path.join(args.runs, datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
    library = args.library
    if not library:
        from . import cli
        library = os.path.join(run_dir, "library")
        cli.convert(["--timelines", args.timelines, "--export", args.export,
                     "--scripts", os.path.join(run_dir, "scripts"), "--out", library])

    with open(os.path.join(library, "library.json"), encoding="utf-8") as fh:
        records = json.load(fh)["designs"]
    designs = score(records, fusion_volumes(args.export))

    print("\nchanging parameters in the editable designs ...")
    cli = find_cli()
    editable = [d for d, r in designs.items() if r["editable"]]
    paths = [os.path.join(library, d + ".solidcraft") for d in editable]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for d, t in zip(editable, pool.map(lambda p: edit_test(cli, p), paths)):
            designs[d]["edit"] = t
            designs[d]["survives_edit"] = survives(t)

    card = os.path.join(run_dir, "scorecard.json")
    against = args.against or previous_card(args.runs, card)
    os.makedirs(run_dir, exist_ok=True)
    with open(card, "w", encoding="utf-8") as fh:
        json.dump({"designs": designs}, fh, indent=1)

    print("\n%d designs: %d editable and matching, %d with Fusion's volume" % (
        len(designs), sum(r["editable"] for r in designs.values()),
        sum(r["exact"] for r in designs.values())))
    print("%d more are editable with their text approximated" % sum(
        r["route"] == "approximate" for r in designs.values()))
    tried = [r["edit"] for r in designs.values() if "edit" in r and r["edit"]["parameters"]]
    print("parameter edits: of %d editable designs, %d have length parameters; %d break when one "
          "changes, %d have only parameters that drive nothing, %d can really be edited" % (
              sum(r["editable"] for r in designs.values()), len(tried),
              sum(bool(t["broken"]) for t in tried),
              sum(not t["broken"] and not survives(t) for t in tried),
              sum(survives(t) for t in tried)))
    print("scorecard: %s" % card)
    if not against:
        print("nothing earlier to compare with")
        return 0

    with open(against, encoding="utf-8") as fh:
        before = json.load(fh)["designs"]
    print("compared with: %s" % against)
    lost_any = False
    for measure, (gained, lost) in compare(before, designs).items():
        print("\n%s: %d gained, %d lost" % (measure, len(gained), len(lost)))
        for d in gained:
            print("  + %s" % d)
        for d in lost:
            print("  - %s" % d)
        lost_any = lost_any or bool(lost)
    return 1 if lost_any else 0


if __name__ == "__main__":
    sys.exit(main())
