# SPDX-License-Identifier: Apache-2.0
"""The `f2s` command: one entry point for every step that runs outside Fusion."""

import importlib
import os
import sys

# command -> (module, what it does)
COMMANDS = {
    "convert": (None, "translate every timeline, then build the library"),
    "translate": ("translate", "timeline JSON -> SolidCraft command script"),
    "scorecard": ("scorecard", "run every design and list matches gained and lost"),
    "library": ("library", "one checked .solidcraft file per design"),
    "check-step": ("check_step", "check every STEP import against Fusion's numbers"),
    "component": ("component", "rebuild one component, checked step by step"),
    "constrain": ("constraints", "apply Fusion's sketch constraints to a component script"),
    "inventory": ("inventory", "HTML contact sheet of .f3d previews"),
}


def usage():
    lines = ["usage: f2s <command> [options]   (f2s <command> --help for the options)", ""]
    lines += ["  %-11s %s" % (name, about) for name, (_m, about) in COMMANDS.items()]
    return "\n".join(lines)


def run(command, args):
    module = importlib.import_module("." + COMMANDS[command][0], __package__)
    sys.argv = ["f2s " + command] + list(args)
    return module.main() or 0


def convert(args):
    """The whole pipeline with the default ~/cad folders."""
    import argparse
    home = os.path.join(os.path.expanduser("~"), "cad")
    ap = argparse.ArgumentParser(prog="f2s convert", description=convert.__doc__)
    ap.add_argument("--timelines", default=os.path.join(home, "fusion-timeline"))
    ap.add_argument("--export", default=os.path.join(home, "fusion-export"))
    ap.add_argument("--scripts", default=os.path.join(home, "rebuilt"))
    ap.add_argument("--out", default=os.path.join(home, "solidcraft-library"))
    ap.add_argument("--overwrite", action="store_true",
                    help="also replace files edited since they were written")
    a = ap.parse_args(args)
    run("translate", [a.timelines, "--all", "--outdir", a.scripts, "--against", a.export])
    return run("library", ["--timelines", a.timelines, "--export", a.export,
                           "--scripts", a.scripts, "--out", a.out]
               + (["--overwrite"] if a.overwrite else []))


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(usage())
        return 0
    if args[0] not in COMMANDS:
        print("unknown command: %s\n\n%s" % (args[0], usage()), file=sys.stderr)
        return 2
    if args[0] == "convert":
        return convert(args[1:])
    return run(args[0], args[1:])
