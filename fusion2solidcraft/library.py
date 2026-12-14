#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Assemble the migrated library: every design as a .solidcraft file, best route available.

Three tools come before this one -- ExtractTimeline and ExportAllDesigns inside Fusion, and
f2s translate here -- and each answers part of the question. This one answers the
whole of it: for each design, produce the best SolidCraft file obtainable, and say which route it
took and why.

Routes, in order of preference:

  parametric  the timeline rebuilt AND matches the original: volume as Fusion measured it and
              bounding box as the STEP export has it. Sketches, parameters and features intact,
              so changing a dimension still rebuilds the part
  geometry    no usable timeline, or the rebuild failed or did not match; the STEP export is
              imported instead, which is exact but frozen
  approximate the rebuild is editable and the rest of the part checks out, but its text is in
              another font or weight, so the volume differs. The exact STEP import is written
              beside it as <name>.exact.solidcraft. Check the text before printing
  unverified  the rebuild built, but there is no Fusion measurement or STEP to check it against
  mismatch    what was written differs from Fusion: a rebuild with no STEP to fall back on, or a
              STEP import with the wrong volume
  none        neither was available

A design with no timeline in Fusion is not a failure of this tool: in a typical hub many designs
are imported bodies or assemblies that never had modelling history, and for those the STEP route is
the correct answer rather than a consolation.

    f2s library                 build into ~/cad/solidcraft-library
    f2s library --only Bracket  just the ones matching
"""

import argparse
import concurrent.futures
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

from .solidcraft import find_cli
from .translate import REBUILD_TOL, fusion_volumes

HOME = os.path.expanduser("~")

BOX_TOL = 0.1  # mm; boxes of curved faces can differ a little between two builds of one shape
TEXT_BOX_TOL = 0.5  # mm; another font does not reach quite the same edges

# Steps that leave no solid behind, so not translating one cannot hide a missing feature.
NO_SOLID = ("Sketch", "Snapshot", "Occurrence", "AsBuiltJoint", "Joint", "ConstructionPlane",
            "ConstructionAxis", "ConstructionPoint")


def run_cli(cli, args, timeout=600):
    try:
        p = subprocess.run([cli] + args, capture_output=True, text=True, timeout=timeout,
                           cwd=os.path.dirname(cli) or None)
        return p.returncode, p.stdout or "", p.stderr or ""
    except subprocess.TimeoutExpired:
        return 1, "", "timeout"


def measure(cli, path):
    code, out, err = run_cli(cli, ["eval", os.path.abspath(path)])
    txt = out.strip()
    if not txt.startswith("{"):
        return None, (err or out or "no output").strip().splitlines()[0][:200]
    try:
        d = json.loads(txt)
    except json.JSONDecodeError as e:
        return None, str(e)[:120]
    return d, None


SOLID_KINDS = ("Extrude", "Revolve", "Loft", "Sweep", "Fillet", "Chamfer", "Shell",
               "Hole", "Draft", "Combine", "Thread", "Emboss", "Rib", "Web", "Coil",
               "Pipe", "Box", "Cylinder", "Sphere", "Torus", "OffsetFaces", "SplitBody")


def original_shape(timeline_json):
    """What the Fusion design was: "solid", "assembly", "sketches", or None if unreadable.

    This decides what an empty rebuild means. An assembly whose timeline is placements of other
    designs rebuilds to nothing because occurrences are not translated at all -- calling that a
    fully migrated sketch design would be flattering an empty file.
    """
    try:
        with open(timeline_json, encoding="utf-8") as fh:
            d = json.load(fh)
    except Exception:
        return None
    occ = solid = False
    for s in d.get("timeline") or []:
        ent = s.get("entity") or ""
        if any(k in ent for k in SOLID_KINDS):
            solid = True
        if ent == "Occurrence":
            occ = True
    if solid:
        return "solid"
    if occ:
        return "assembly"
    return "sketches"


def bounds(measured):
    """The box round every body, as (min, max), or None."""
    boxes = [b["bbox"] for b in measured.get("bodies") or [] if b.get("bbox")]
    if not boxes:
        return None
    return ([min(b["min"][i] for b in boxes) for i in range(3)],
            [max(b["max"][i] for b in boxes) for i in range(3)])


def check_rebuild(rebuilt, reference, want_volume):
    """Compare a rebuild with the original. Returns (verdict, why).

    `reference` is the measured STEP export (or None), `want_volume` Fusion's own figure (or
    None). Verdict: "match", "mismatch", or "unverified" when there is nothing to compare with.
    """
    want = want_volume or ((reference or {}).get("total") or {}).get("volume_mm3")
    if not want:
        return "unverified", "nothing to compare with"
    got = (rebuilt.get("total") or {}).get("volume_mm3") or 0.0
    drift = abs(got - want) / want
    if drift > REBUILD_TOL:
        return "mismatch", "volume %.3f mm3 against %.3f (%.2f%% off)" % (got, want, 100 * drift)
    a, b = bounds(rebuilt), bounds(reference or {})
    if a and b:
        off = max(abs(a[k][i] - b[k][i]) for k in (0, 1) for i in range(3))
        if off > BOX_TOL:
            return "mismatch", "bounding box off by %.3f mm" % off
    return "match", ""


def text_report(script):
    """What the translator approximated: (warnings, volume of that text, a solid step left out)."""
    try:
        with open(os.path.splitext(script)[0] + ".coverage.json", encoding="utf-8") as fh:
            steps = json.load(fh)["steps"]
    except (OSError, ValueError, KeyError):
        return [], 0.0, False
    warnings, volume, missing = [], 0.0, False
    for s in steps:
        warnings += [w for w in s.get("text_approximated") or [] if w not in warnings]
        volume += s.get("text_volume") or 0.0
        if s["status"] not in ("translated", "skipped") and s.get("entity") not in NO_SOLID:
            missing = True
    return warnings, volume, missing


def approximate_ok(rebuilt, reference, want_volume, text_volume):
    """Is everything but the lettering right? Same bodies, same box, and no more volume astray
    than half the text, so that missing text or a missing feature of any size is not let through.
    """
    want = want_volume or ((reference or {}).get("total") or {}).get("volume_mm3")
    a, b = bounds(rebuilt), bounds(reference or {})
    if not (want and a and b) or rebuilt.get("body_count") != reference.get("body_count"):
        return False
    if max(abs(a[k][i] - b[k][i]) for k in (0, 1) for i in range(3)) > TEXT_BOX_TOL:
        return False
    return abs((rebuilt.get("total") or {}).get("volume_mm3", 0.0) - want) <= 0.5 * text_volume


def untranslated_steps(script):
    """How many timeline steps the translator left out, from the coverage file beside a script."""
    try:
        with open(os.path.splitext(script)[0] + ".coverage.json", encoding="utf-8") as fh:
            return sum(1 for s in json.load(fh)["steps"] if s["status"] != "translated")
    except (OSError, ValueError, KeyError):
        return 0


def file_hash(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def is_ours(path, previous, built_at):
    """Is the file at `path` still what an earlier run wrote there, untouched since?

    `previous` is that run's record for the design. A record with no hash comes from before
    hashes were kept, so the file counts as ours if it is no newer than that run (`built_at`).
    A file with no record at all was not put there by us.
    """
    if not previous:
        return False
    if "sha256" in previous:
        return file_hash(path) == previous["sha256"]
    return built_at is not None and os.path.getmtime(path) <= built_at + 1


def keep_exact(built, final, rec, previous, built_at, overwrite):
    """Put the STEP import that goes with an approximate design beside it, edits left alone."""
    os.makedirs(os.path.dirname(final) or ".", exist_ok=True)
    mine = {"sha256": previous["exact_sha256"]} if (previous or {}).get("exact_sha256") else None
    if overwrite or not os.path.exists(final) or (mine and is_ours(final, mine, built_at)):
        shutil.move(built, final)
        rec["exact_sha256"] = file_hash(final)
    else:
        rec.pop("exact_volume_mm3", None)
        rec["notes"].append("kept the existing " + os.path.basename(final))


def build_one(cli, rel, script, step, out_root, timeline_json=None, want_volume=None,
              previous=None, built_at=None, overwrite=False):
    """Build one design aside, then put it in place without destroying anyone's edits."""
    final = os.path.join(out_root, rel + ".solidcraft")
    with tempfile.TemporaryDirectory() as work:
        rec, built = _build(cli, rel, script, step, work, timeline_json, want_volume)
        exact = rec.pop("exact_built", None)
        if exact:
            keep_exact(exact, final[: -len(".solidcraft")] + ".exact.solidcraft", rec, previous,
                       built_at, overwrite)
        if not built:
            if os.path.exists(final):
                rec["notes"].append("an older file is still there; it was not written by this run")
                if previous and "sha256" in previous:
                    rec["sha256"] = previous["sha256"]
                elif not (previous and is_ours(final, previous, built_at)):
                    rec["sha256"] = ""
            return rec, None
        os.makedirs(os.path.dirname(final) or ".", exist_ok=True)
        if overwrite or not os.path.exists(final) or is_ours(final, previous, built_at):
            shutil.move(built, final)
            rec["sha256"] = file_hash(final)
            return rec, final
        aside = final[: -len(".solidcraft")] + ".rebuilt.solidcraft"
        shutil.move(built, aside)
        # remember what we last wrote there ("" if unknown) so the file stays protected
        rec["sha256"] = (previous or {}).get("sha256", "")
        rec["kept_edited_file"] = True
        rec["notes"].append("kept the edited file; this run's output is " + os.path.basename(aside))
        return rec, aside


def _build(cli, rel, script, step, out_root, timeline_json=None, want_volume=None):
    """Produce the best .solidcraft for one design."""
    rec = {"design": rel, "route": "none", "notes": []}
    dest = os.path.join(out_root, rel + ".solidcraft")
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)

    # Preferred: the rebuilt timeline, which stays editable.
    if script and os.path.exists(script):
        code, out, err = run_cli(
            cli, ["run", os.path.abspath(script), "--quiet", "--save", os.path.abspath(dest)])
        if code == 0 and os.path.exists(dest):
            d, merr = measure(cli, dest)
            if d is not None:
                bodies = d.get("body_count") or 0
                rec.update(bodies=bodies,
                           volume_mm3=(d.get("total") or {}).get("volume_mm3"),
                           steps=len(d.get("timeline") or []))
                if bodies:
                    ref = None
                    if step and os.path.exists(step):
                        ref, _err = measure(cli, step)
                        if ref and not ref.get("body_count"):
                            ref = None
                    verdict, why = check_rebuild(d, ref, want_volume)
                    warnings, letters, missing = text_report(script)
                    if verdict == "mismatch" and warnings and not missing \
                            and approximate_ok(d, ref, want_volume, letters):
                        verdict = "approximate"
                        exact = dest[: -len(".solidcraft")] + ".exact.solidcraft"
                        code, _o, _e = run_cli(cli, ["run", "--in", os.path.abspath(step), "--quiet",
                                                     "--save", os.path.abspath(exact)])
                        got = measure(cli, exact)[0] if code == 0 and os.path.exists(exact) else None
                        if got:
                            rec["exact_built"] = exact
                            rec["exact_volume_mm3"] = (got.get("total") or {}).get("volume_mm3")
                    rec["notes"] += ["text approximated: " + w for w in warnings]
                    if verdict != "mismatch" or ref is None:
                        rec["route"] = "parametric" if verdict == "match" else verdict
                        if why:
                            rec["notes"].append(why)
                        left_out = untranslated_steps(script)
                        if left_out:
                            rec["notes"].append("%d timeline steps not translated" % left_out)
                        return rec, dest
                    # It built, but it is not the part. An exact frozen solid beats that.
                    rec["notes"].append("timeline rebuild does not match: " + why)
                # No solid. Whether that is right depends on what Fusion had.
                orig = original_shape(timeline_json) if timeline_json and not bodies else None
                if bodies:
                    pass  # the mismatch above: go to the geometry route
                elif want_volume and step and os.path.exists(step):
                    # Fusion has a solid here (often a design with no history), so an empty
                    # rebuild is not "sketch-only".
                    rec["notes"].append("timeline rebuilt empty, using the exported geometry")
                elif orig in ("solid", "assembly") and step and os.path.exists(step):
                    # The rebuild came out empty but real geometry was exported for this
                    # design. A frozen solid beats an empty file that merely loads, so fall
                    # through to the geometry route rather than keeping the shell.
                    try:
                        os.remove(dest)
                    except OSError:
                        pass  # already gone; the geometry route rewrites it anyway
                    rec["notes"].append(
                        "timeline rebuilt empty ({}), using the exported geometry".format(
                            "occurrences not translated" if orig == "assembly"
                            else "solid features did not translate"))
                elif orig == "solid":
                    rec["route"] = "partial"
                    rec["notes"].append(
                        "sketches rebuilt but the solid features did not translate")
                    return rec, dest
                elif orig == "assembly":
                    rec["route"] = "assembly"
                    rec["notes"].append(
                        "an assembly of other designs, and no geometry was exported for it")
                    return rec, dest
                else:
                    rec["route"] = "sketches"
                    rec["notes"].append("sketch-only design, nothing solid to build")
                    return rec, dest
            try:
                os.remove(dest)
            except OSError:
                pass
            if d is None:
                rec["notes"].append("rebuilt file unreadable: %s" % merr)
        else:
            first = (err or out).strip().splitlines()
            rec["notes"].append("timeline build failed: %s" % (first[-1][:150] if first else "?"))

    # Fallback: the exported geometry. Exact, but frozen.
    if step and os.path.exists(step):
        code, out, err = run_cli(
            cli, ["run", "--in", os.path.abspath(step), "--quiet", "--save",
                  os.path.abspath(dest)])
        if code == 0 and os.path.exists(dest):
            d, merr = measure(cli, dest)
            if d and d.get("body_count"):
                rec.update(route="geometry", bodies=d["body_count"],
                           volume_mm3=(d.get("total") or {}).get("volume_mm3"))
                verdict, why = check_rebuild(d, None, want_volume)
                if verdict == "mismatch":
                    rec["route"] = "mismatch"
                    rec["notes"].append("STEP import does not match Fusion: " + why)
                return rec, dest
            os.remove(dest)
        rec["notes"].append("STEP import failed")
    elif not script:
        rec["notes"].append("no timeline and no STEP export")
    else:
        rec["notes"].append("no STEP export to fall back on -- run ExportAllDesigns in Fusion")

    return rec, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--timelines", default=os.path.join(HOME, "cad", "fusion-timeline"))
    ap.add_argument("--scripts", default=os.path.join(HOME, "cad", "rebuilt"))
    ap.add_argument("--export", default=os.path.join(HOME, "cad", "fusion-export"))
    ap.add_argument("--out", default=os.path.join(HOME, "cad", "solidcraft-library"))
    ap.add_argument("--only", default=None)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--overwrite", action="store_true",
                    help="also replace files that were changed since this tool wrote them")
    ap.add_argument("--cli", default=None)
    args = ap.parse_args()

    cli = args.cli or find_cli()
    if not os.path.exists(cli):
        sys.exit("solidcraft-cli not found at %s" % cli)

    # Every design we know about, from either source.
    designs = {}
    volumes = fusion_volumes(args.export)
    for root, _d, files in os.walk(args.timelines):
        for f in files:
            if f.endswith(".timeline.json"):
                rel = os.path.relpath(os.path.join(root, f), args.timelines)
                rel = rel.replace("\\", "/")[: -len(".timeline.json")]
                designs.setdefault(rel, {})["timeline"] = True
    if os.path.isdir(args.export):
        for root, _d, files in os.walk(args.export):
            for f in files:
                if f.lower().endswith((".step", ".stp")):
                    rel = os.path.relpath(os.path.join(root, f), args.export)
                    rel = os.path.splitext(rel.replace("\\", "/"))[0]
                    designs.setdefault(rel, {})["step"] = os.path.join(root, f)

    if args.only:
        designs = {k: v for k, v in designs.items() if args.only.lower() in k.lower()}
    if not designs:
        sys.exit("nothing to build -- run ExtractTimeline and/or ExportAllDesigns in Fusion first")

    print("building %d designs into %s\n" % (len(designs), args.out))
    os.makedirs(args.out, exist_ok=True)
    previous, built_at = {}, None
    index = os.path.join(args.out, "library.json")
    if os.path.exists(index):
        built_at = os.path.getmtime(index)
        with open(index, encoding="utf-8") as fh:
            previous = {r["design"]: r for r in json.load(fh).get("designs", [])}

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futs = {}
        for rel, src in sorted(designs.items()):
            script = os.path.join(args.scripts, rel + ".json")
            tl = os.path.join(args.timelines, rel + ".timeline.json")
            futs[pool.submit(build_one, cli, rel, script, src.get("step"),
                             args.out, tl, volumes.get(rel.lower()),
                             previous.get(rel), built_at, args.overwrite)] = rel
        for fut in concurrent.futures.as_completed(futs):
            rec, _dest = fut.result()
            results.append(rec)
            mark = {"parametric": "timeline", "partial": "PARTIAL ", "sketches": "sketches",
                    "assembly": "assembly", "geometry": "geometry", "approximate": "APPROX",
                    "unverified": "UNCHECKED", "mismatch": "MISMATCH",
                    "none": "  --    "}[rec["route"]]
            print("  %-10s %-54s %s" % (mark, rec["design"][:54],
                                        "; ".join(rec["notes"])[:50]
                                        if rec["route"] in ("none", "partial", "mismatch",
                                                            "approximate") else ""))

    if args.only:
        done = {r["design"] for r in results}
        results += [r for d, r in previous.items() if d not in done]
    results.sort(key=lambda r: r["design"])
    with open(os.path.join(args.out, "library.json"), "w", encoding="utf-8") as fh:
        json.dump({"count": len(results), "designs": results}, fh, indent=2)

    n = {"parametric": 0, "partial": 0, "sketches": 0, "assembly": 0,
         "geometry": 0, "approximate": 0, "unverified": 0, "mismatch": 0, "none": 0}
    for r in results:
        n[r["route"]] += 1
    print("\n%d designs" % len(results))
    print("  %3d solid, with timeline intact (editable) and matching the original" % n["parametric"])
    print("  %3d editable with TEXT APPROXIMATED: check the text before printing" % n["approximate"])
    print("  %3d rebuilt but UNCHECKED: no Fusion measurement or STEP" % n["unverified"])
    print("  %3d MISMATCH: the file differs from Fusion's volume" % n["mismatch"])
    print("  %3d sketch-only designs, fully migrated" % n["sketches"])
    print("  %3d assemblies, rebuilt EMPTY (occurrences not translated)" % n["assembly"])
    print("  %3d PARTIAL: sketches rebuilt, solid features missing" % n["partial"])
    print("  %3d geometry only (exact, frozen)" % n["geometry"])
    print("  %3d not migrated" % n["none"])
    if not os.path.isdir(args.export):
        print("\nNo STEP exports found. Running ExportAllDesigns in Fusion would give the"
              "\ngeometry route to every design that has no usable timeline.")
    kept = sum(1 for r in results if r.get("kept_edited_file"))
    if kept:
        print("\n%d edited files kept; the new output is beside each as *.rebuilt.solidcraft" % kept)
    print("\nlibrary: %s" % args.out)
    return 1 if (n["none"] or n["partial"] or n["assembly"] or n["mismatch"]) else 0


if __name__ == "__main__":
    sys.exit(main())
