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
import json
import os
import sys

from .translate import REBUILD_TOL, fusion_volumes

HOME = os.path.expanduser("~")

# What a design can lose. "editable": rebuilt from its timeline and matching the original.
# "exact": the output, by whichever route, has Fusion's volume.
MEASURES = ("editable", "exact")


def score(library, volumes):
    """Reduce library.json's records to one small record per design."""
    out = {}
    for r in library:
        want, got = volumes.get(r["design"].lower()), r.get("volume_mm3")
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
        designs = score(json.load(fh)["designs"], fusion_volumes(args.export))

    card = os.path.join(run_dir, "scorecard.json")
    against = args.against or previous_card(args.runs, card)
    os.makedirs(run_dir, exist_ok=True)
    with open(card, "w", encoding="utf-8") as fh:
        json.dump({"designs": designs}, fh, indent=1)

    print("\n%d designs: %d editable and matching, %d with Fusion's volume" % (
        len(designs), sum(r["editable"] for r in designs.values()),
        sum(r["exact"] for r in designs.values())))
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
