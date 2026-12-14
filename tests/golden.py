#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Golden tests for the Fusion->SolidCraft timeline translator.

Each case hand-authors a timeline exactly as ExtractTimeline.py emits it, for a part whose volume
can be computed by hand. The translator builds it and we compare against that analytic value, so a
regression shows up as a number rather than as a part that merely looks plausible.

Includes negative controls: a feature type with no mapping, and a suppressed feature. A translator
that silently "handles" those would be worse than one that admits the gap, so the suite fails if
they come back translated.

    uv run python tests/golden.py
"""

import json
import math
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from fusion2solidcraft.component import Builder  # noqa: E402
from fusion2solidcraft.library import approximate_ok, bounds, build_one, check_rebuild  # noqa: E402
from fusion2solidcraft.scorecard import compare, edit_test, score, survives  # noqa: E402
from fusion2solidcraft.solidcraft import find_cli  # noqa: E402
from fusion2solidcraft.translate import Skip, fit_text, measure_letters  # noqa: E402

CLI = find_cli()

# Measured from a control (cylinder r10 h20 reads 1.13e-4 low): curved faces are measured from a
# tessellation, so anything at or below this is the measurement floor, not a translation error.
TOL = 2e-3


def sketch_rect(w, h, name="Sketch1", x0=0.0, y0=0.0):
    c = [[x0, y0], [x0 + w, y0], [x0 + w, y0 + h], [x0, y0 + h]]
    return {
        "name": name,
        "plane": {"name": "XY", "kind": "ConstructionPlane"},
        "curves": [{"type": "line", "construction": False,
                    "start": c[i], "end": c[(i + 1) % 4]} for i in range(4)],
        "constraints": [], "dimensions": [], "profile_count": 1,
    }


def design(name, params, timeline):
    return {"name": name, "id": name, "version": 1, "path": "Golden/" + name,
            "units": "mm", "parameters": params, "timeline": timeline,
            "components": [], "stats": {}}


def case_rounded_plate():
    W, H, T, R = 60.0, 40.0, 12.0, 5.0
    doc = design("RoundedPlate", [
        {"name": "plate_t", "expression": "12 mm", "unit": "mm", "value": 1.2, "comment": ""},
        {"name": "corner_r", "expression": "5 mm", "unit": "mm", "value": 0.5, "comment": ""}], [
        {"index": 0, "name": "Sketch1", "entity": "Sketch", "suppressed": False,
         "sketch": sketch_rect(W, H)},
        {"index": 1, "name": "Extrude1", "entity": "ExtrudeFeature", "suppressed": False,
         "distance": {"expression": "plate_t", "value_mm": T}, "operation": "3",
         "profiles": [{"sketch": "Sketch1", "point": [W / 2, H / 2], "area_mm2": W * H}]},
        {"index": 2, "name": "Fillet1", "entity": "FilletFeature", "suppressed": False,
         "radius": {"expression": "corner_r", "value_mm": R}, "edge_count": 4,
         "edge_points": [[0, 0, T / 2], [W, 0, T / 2], [W, H, T / 2], [0, H, T / 2]]}])
    vol = W * H * T - 4 * (R * R - math.pi * R * R / 4) * T
    return doc, vol, 3


def case_chamfered_block():
    W, H, T, D = 50.0, 30.0, 20.0, 3.0
    doc = design("ChamferedBlock", [
        {"name": "ch", "expression": "3 mm", "unit": "mm", "value": 0.3, "comment": ""}], [
        {"index": 0, "name": "Sketch1", "entity": "Sketch", "suppressed": False,
         "sketch": sketch_rect(W, H)},
        {"index": 1, "name": "Extrude1", "entity": "ExtrudeFeature", "suppressed": False,
         "distance": {"expression": "20 mm", "value_mm": T}, "operation": "3",
         "profiles": [{"sketch": "Sketch1", "point": [W / 2, H / 2], "area_mm2": W * H}]},
        {"index": 2, "name": "Chamfer1", "entity": "ChamferFeature", "suppressed": False,
         "distance": {"expression": "ch", "value_mm": D}, "edge_count": 4,
         "edge_points": [[0, 0, T / 2], [W, 0, T / 2], [W, H, T / 2], [0, H, T / 2]]}])
    vol = W * H * T - 4 * (D * D / 2) * T
    return doc, vol, 3


def case_shelled_box():
    S, T, TH = 40.0, 30.0, 2.0
    doc = design("ShelledBox", [
        {"name": "wall", "expression": "2 mm", "unit": "mm", "value": 0.2, "comment": ""}], [
        {"index": 0, "name": "Sketch1", "entity": "Sketch", "suppressed": False,
         "sketch": sketch_rect(S, S)},
        {"index": 1, "name": "Extrude1", "entity": "ExtrudeFeature", "suppressed": False,
         "distance": {"expression": "30 mm", "value_mm": T}, "operation": "3",
         "profiles": [{"sketch": "Sketch1", "point": [S / 2, S / 2], "area_mm2": S * S}]},
        {"index": 2, "name": "Shell1", "entity": "ShellFeature", "suppressed": False,
         "thickness": {"expression": "wall", "value_mm": TH},
         "face_count": 1, "face_points": [[S / 2, S / 2, T]]}])
    inner = (S - 2 * TH) ** 2 * (T - TH)
    return doc, S * S * T - inner, 3


def case_parametric_rebuild():
    """The point of the whole exercise: the rebuilt part must still be driven by parameters."""
    W, H = 50.0, 25.0
    doc = design("ParametricPlate", [
        {"name": "thk", "expression": "8 mm", "unit": "mm", "value": 0.8, "comment": ""}], [
        {"index": 0, "name": "Sketch1", "entity": "Sketch", "suppressed": False,
         "sketch": sketch_rect(W, H)},
        {"index": 1, "name": "Extrude1", "entity": "ExtrudeFeature", "suppressed": False,
         "distance": {"expression": "thk", "value_mm": 8.0}, "operation": "3",
         "profiles": [{"sketch": "Sketch1", "point": [W / 2, H / 2], "area_mm2": W * H}]}])
    return doc, W * H * 8.0, 2


def case_negative_controls():
    """A feature with no mapping and a suppressed one must both be reported, not absorbed."""
    W, H = 30.0, 20.0
    doc = design("NegativeControls", [], [
        {"index": 0, "name": "Sketch1", "entity": "Sketch", "suppressed": False,
         "sketch": sketch_rect(W, H)},
        {"index": 1, "name": "Extrude1", "entity": "ExtrudeFeature", "suppressed": False,
         "distance": {"expression": "10 mm", "value_mm": 10.0}, "operation": "3",
         "profiles": [{"sketch": "Sketch1", "point": [W / 2, H / 2], "area_mm2": W * H}]},
        {"index": 2, "name": "Loft1", "entity": "LoftFeature", "suppressed": False},
        {"index": 3, "name": "Fillet_off", "entity": "FilletFeature", "suppressed": True,
         "radius": {"expression": "2 mm", "value_mm": 2.0},
         "edge_points": [[0, 0, 5]], "edge_count": 1}])
    return doc, W * H * 10.0, 2  # only sketch+extrude should translate



def case_ring_profile():
    """A ring and the disc inside it share a centre: only area can tell them apart."""
    R, r, T = 10.0, 4.0, 5.0
    sk = sketch_rect(1, 1)
    sk["curves"] = [{"type": "circle", "construction": False, "center": [0.0, 0.0],
                     "radius_mm": v} for v in (R, r)]
    area = math.pi * (R * R - r * r)
    doc = design("RingProfile", [], [
        {"index": 0, "name": "Sketch1", "entity": "Sketch", "suppressed": False, "sketch": sk},
        {"index": 1, "name": "Extrude1", "entity": "ExtrudeFeature", "suppressed": False,
         "distance": {"expression": "5 mm", "value_mm": T}, "operation": "3",
         "profiles": [{"sketch": "Sketch1", "point": [0.0, 0.0],
                       "centroid_model": [0.0, 0.0, 0.0], "area_mm2": area}]}])
    return doc, area * T, 2


def through_all_case(name, cut_plane_z, face_z):
    """A 40 x 30 x 10 plate with a Through All hole, cut from below or from above."""
    W, H, T, r = 40.0, 30.0, 10.0, 5.0
    hole = sketch_rect(1, 1, "Sketch2")
    hole["plane"] = {"name": "Face", "kind": "BRepFace"}
    hole["transform"] = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, cut_plane_z / 10.0, 0, 0, 0, 1]
    hole["curves"] = [{"type": "circle", "construction": False,
                       "center": [W / 2, H / 2], "radius_mm": r}]
    area = math.pi * r * r
    doc = design(name, [], [
        {"index": 0, "name": "Sketch1", "entity": "Sketch", "suppressed": False,
         "sketch": sketch_rect(W, H)},
        {"index": 1, "name": "Extrude1", "entity": "ExtrudeFeature", "suppressed": False,
         "distance": {"expression": "10 mm", "value_mm": T}, "operation": "3",
         "profiles": [{"sketch": "Sketch1", "centroid_model": [W / 2, H / 2, 0.0],
                       "area_mm2": W * H}]},
        {"index": 2, "name": "Sketch2", "entity": "Sketch", "suppressed": False, "sketch": hole},
        {"index": 3, "name": "Extrude2", "entity": "ExtrudeFeature", "suppressed": False,
         "extent_definition": "ThroughAllExtentDefinition", "extent_type": "0",
         "operation": "1", "face_points": [[W / 2 + r, H / 2, face_z]],
         "profiles": [{"sketch": "Sketch2", "centroid_model": [W / 2, H / 2, 0.0],
                       "area_mm2": area}]}])
    return doc, W * H * T - area * T, 4


def case_through_all_up():
    return through_all_case("ThroughAllUp", 0.0, 5.0)


def case_through_all_down():
    return through_all_case("ThroughAllDown", 10.0, 5.0)


def library_gate_check(failures):
    """The library must not call a rebuild editable when it differs from the original."""
    print("\nlibrary match check")

    def shape(volume, top):
        return {"total": {"volume_mm3": volume},
                "bodies": [{"bbox": {"min": [0, 0, 0], "max": [10, 10, top]}}]}

    cases = [("same shape", shape(1000, 10), shape(1000, 10), 1000, "match"),
             ("wrong volume", shape(900, 10), shape(1000, 10), 1000, "mismatch"),
             ("right volume, wrong box", shape(1000, 12), shape(1000, 10), 1000, "mismatch"),
             ("no reference", shape(1000, 10), None, None, "unverified")]
    for label, got, ref, want, verdict in cases:
        have = check_rebuild(got, ref, want)[0]
        print("  {:<28} {:<11} {}".format(label, have, "pass" if have == verdict else "FAIL"))
        if have != verdict:
            failures.append(("LibraryGate", "{}: {} not {}".format(label, have, verdict)))


def stale_file_check(failures):
    """A failed build must not pass off a file left over from an earlier run as its own."""
    with tempfile.TemporaryDirectory() as work:
        script = os.path.join(work, "bad.json")
        with open(script, "w", encoding="utf-8") as fh:
            json.dump({"commands": [{"command": "no.such.command", "params": {}}]}, fh)
        with open(os.path.join(work, "Old.solidcraft"), "w", encoding="utf-8") as fh:
            fh.write("left over")
        route = build_one(CLI, "Old", script, None, work)[0]["route"]
    print("  {:<28} {:<11} {}".format("leftover file", route, "pass" if route == "none" else "FAIL"))
    if route != "none":
        failures.append(("LibraryGate", "leftover file reported as " + route))


def emboss_and_shell_check(failures):
    """Text sunk into and raised from a face, a shell that grows outward, and a text parameter."""
    letters = [(0, 0), (6, 0), (6, 2), (2, 2), (2, 8), (0, 8)]   # an L: area 24
    outline = [[[a[0] + 5, a[1] + 5, 0], [b[0] + 5, b[1] + 5, 0]]
               for a, b in zip(letters, letters[1:] + letters[:1])]
    face = sketch_rect(1, 1, "Sketch2")
    face.update(curves=[], plane={"name": "Face", "kind": "BRepFace"},
                transform=[1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 1.0, 0, 0, 0, 1])
    for label, depth, volume in (("emboss into a face", -1.0, 30 * 20 * 10 - l_area()),
                                 ("emboss out of a face", 1.0, 30 * 20 * 10 + l_area())):
        doc = design("Emboss", [], [
            {"index": 0, "name": "Sketch1", "entity": "Sketch", "sketch": sketch_rect(30, 20)},
            {"index": 1, "name": "Extrude1", "entity": "ExtrudeFeature", "operation": "3",
             "distance": {"expression": "10 mm"},
             "profiles": [{"sketch": "Sketch1", "centroid_model": [15, 10, 0], "area_mm2": 600}]},
            {"index": 2, "name": "Sketch2", "entity": "Sketch", "sketch": face},
            {"index": 3, "name": "Emboss1", "entity": "EmbossFeature",
             "depth": {"expression": "{} mm".format(depth), "value_mm": depth},
             "face_points": [[1, 1, 10]],
             "bodies_after": [{"name": "Body1", "bbox": [[0, 0, 0], [30, 20, 10]]}],
             "profiles_unmapped": [{"type": "SketchText",
                                    "bbox_model": [[5, 5, 0], [11, 13, 0]],
                                    "text": {"sketch": "Sketch2", "words": "L",
                                             "font": "Liberation Sans", "height_mm": 8.0,
                                             "outline": outline}}]}])
        check_translation(failures, label, doc, volume)

    doc = design("OutwardShell",
                 [{"name": "label", "expression": "'GP'", "unit": "Text"}], [
        {"index": 0, "name": "Sketch1", "entity": "Sketch", "sketch": sketch_rect(30, 20)},
        {"index": 1, "name": "Extrude1", "entity": "ExtrudeFeature", "operation": "3",
         "distance": {"expression": "10 mm"},
         "profiles": [{"sketch": "Sketch1", "centroid_model": [15, 10, 0], "area_mm2": 600}]},
        {"index": 2, "name": "Shell1", "entity": "ShellFeature",
         "thickness_outside": {"expression": "2 mm", "value_mm": 2.0}}])
    check_translation(failures, "outward shell", doc, 34 * 24 * 14 - 30 * 20 * 10)


def l_area(width=6.0, height=8.0):
    """The area of an "L" fitted into a box: what the substitute-proof cases must build."""
    trial = {"text": "L", "font": "Liberation Sans", "height": 8.0, "at": [0, 0]}
    lo, hi, area = measure_letters(CLI, [{"command": "sketch.text", "params": trial}])
    scale = height / (hi[1] - lo[1])
    return area * scale * scale


def built_letters_check(failures):
    """A text extrude is sized and aimed by the bodies it made, whatever the text reports."""
    k = 0.6   # the reported letters are a substitute's: too small

    def doc(built_x):
        """"L" extruded 2 mm, built 2 mm down from XY against the sketch normal, then a slab."""
        outline = [[p, q] for p, q in zip(
            *[[[5 + a * k, 5 + b * k, 0] for a, b in
               [(0, 0), (6, 0), (6, 2), (2, 2), (2, 8), (0, 8)]][i:] for i in (0, 1)])]
        outline.append([outline[-1][1], outline[0][0]])
        text = {"index": 1, "name": "Extrude1", "entity": "ExtrudeFeature", "operation": "3",
                "distance": {"expression": "2 mm", "value_mm": 2.0},
                "bodies_after": [{"name": "Body1", "bbox": [[5, 5, -2], [built_x, 13, 0]]}],
                "profiles_unmapped": [{"type": "SketchText",
                                       "bbox_model": [[5, 5, 0], [8.6, 9.8, 0]],
                                       "text": {"sketch": "Sketch1", "words": "L",
                                                "font": "Liberation Sans", "height_mm": 8.0,
                                                "outline": outline}}]}
        base = sketch_rect(1, 1)
        base.update(curves=[])
        return design("Letters", [], [
            {"index": 0, "name": "Sketch1", "entity": "Sketch", "sketch": base}, text,
            {"index": 2, "name": "Sketch2", "entity": "Sketch",
             "sketch": sketch_rect(30, 20, "Sketch2")},
            {"index": 3, "name": "Extrude2", "entity": "ExtrudeFeature", "operation": "0",
             "distance": {"expression": "2 mm"},
             "profiles": [{"sketch": "Sketch2", "centroid_model": [15, 10, 0], "area_mm2": 600}]}])

    lo, hi, _a = measure_letters(CLI, [{"command": "sketch.text", "params": {
        "text": "L", "font": "Liberation Sans", "height": 8.0, "at": [0, 0]}}])
    width = 8.0 * (hi[0] - lo[0]) / (hi[1] - lo[1])
    # slab above and letters below only add up if the letters went down, at the built size
    check_translation(failures, "text sized by built body", doc(5 + width), 1200 + 2 * l_area())


def check_translation(failures, label, doc, volume):
    with tempfile.TemporaryDirectory() as work:
        tl, out = os.path.join(work, "t.timeline.json"), os.path.join(work, "out.json")
        with open(tl, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        run([sys.executable, "-m", "fusion2solidcraft", "translate", tl, "-o", out])
        got = shape_of(out)
    ok = bool(got) and abs(got[0][0] - volume) / volume <= TOL
    print("  {:<28} {:<11} {}".format(label, "", "pass" if ok else "FAIL"))
    if not ok:
        failures.append((label, "volume {} not {}".format(got and got[0][0], volume)))


def font_fallback_check(failures):
    """A missing face or font still gives editable words, and says what was swapped."""
    for label, font, style, said in (
            ("missing bold face", "Arial Black", 1, "regular used"),
            ("missing font", "No Such Font", 0, "Arial used")):
        t = {"words": "L", "font": font, "style": style, "height_mm": 8.0, "box": [[0, 0], [5, 8]]}
        try:
            params, warnings, _v = fit_text(CLI, t)
        except Skip as e:
            params, warnings = {}, [str(e)]
        ok = params.get("text") == "L" and any(said in w for w in warnings)
        print("  {:<28} {:<11} {}".format(label, "", "pass" if ok else "FAIL"))
        if not ok:
            failures.append(("SketchText", "{}: {} {}".format(label, params, warnings)))


def approximate_route_check(failures):
    """Approximate text may differ in volume, but not lose bodies, letters or size."""
    def shape(volume, bodies=1, top=10):
        return {"body_count": bodies, "total": {"volume_mm3": volume},
                "bodies": [{"bbox": {"min": [0, 0, 0], "max": [10, 10, top]}}]}

    for label, got, want in (("lighter letters", shape(960), True),
                             ("text missing", shape(900), False),
                             ("letters came loose", shape(960, 2), False),
                             ("wrong size", shape(960, 1, 12), False)):
        have = approximate_ok(got, shape(1000), 1000, 100)
        print("  {:<28} {:<11} {}".format(label, "", "pass" if have == want else "FAIL"))
        if have != want:
            failures.append(("Approximate", label))


def component_text_check(failures):
    """The component rebuilder shares the extrude, so it must draw texts too."""
    outline = [[[0, 0, 0], [5, 0, 0]], [[5, 0, 0], [5, 8, 0]], [[5, 8, 0], [0, 8, 0]],
               [[0, 8, 0], [0, 0, 0]]]
    step = {"index": 1, "name": "Extrude1", "entity": "ExtrudeFeature", "operation": "3",
            "distance": {"expression": "2 mm", "value_mm": 2.0},
            "profiles_unmapped": [{"type": "SketchText", "bbox_model": [[0, 0, 0], [5, 8, 0]],
                                   "text": {"sketch": "S", "words": "I", "font": "No Such Font",
                                            "height_mm": 8.0, "outline": outline}}]}
    builder = Builder({"timeline": [step]}, "Part")
    builder.ctx["planes"] = {"S": "XY"}
    try:
        cmds = builder.candidates(step)[0]
        ok = not any("_fusion_text" in c["params"] for c in cmds) and \
            any(c["command"] == "sketch.text" for c in cmds)
    except Exception as e:  # noqa: BLE001 - any failure is the test failing
        ok, cmds = False, repr(e)
    print("  {:<28} {:<11} {}".format("component rebuilder text", "", "pass" if ok else "FAIL"))
    if not ok:
        failures.append(("SketchText", "component: {}".format(cmds)))


def keep_edits_check(failures):
    """A rebuild must not destroy a file changed by hand, on this run or the one after."""
    with tempfile.TemporaryDirectory() as work:
        script = os.path.join(work, "box.json")
        with open(script, "w", encoding="utf-8") as fh:
            json.dump({"commands": [{"command": "solid.box",
                                     "params": {"length": 10, "width": 10, "height": 10}}]}, fh)
        path = os.path.join(work, "Box.solidcraft")
        first = build_one(CLI, "Box", script, None, work)[0]
        again = build_one(CLI, "Box", script, None, work, previous=first)[0]
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("edited by hand")
        kept = build_one(CLI, "Box", script, None, work, previous=again)[0]
        later = build_one(CLI, "Box", script, None, work, previous=kept)[0]
        with open(path, encoding="utf-8", errors="replace") as fh:
            survived = fh.read() == "edited by hand"
    ok = (not again.get("kept_edited_file") and survived
          and kept.get("kept_edited_file") and later.get("kept_edited_file"))
    print("  {:<28} {:<11} {}".format("edited file kept", "", "pass" if ok else "FAIL"))
    if not ok:
        failures.append(("LibraryGate", "an edited file was not protected"))

    wrong = {"total": {"volume_mm3": 900.0}, "bodies": []}
    ok = check_rebuild(wrong, None, 1000.0)[0] == "mismatch"
    print("  {:<28} {:<11} {}".format("wrong STEP volume", "", "pass" if ok else "FAIL"))
    if not ok:
        failures.append(("LibraryGate", "wrong STEP volume not flagged"))


def edit_test_check(failures):
    """A parameter that drives the shape, one that drives nothing, one that breaks it."""
    with tempfile.TemporaryDirectory() as work:
        script = os.path.join(work, "p.json")
        with open(script, "w", encoding="utf-8") as fh:
            json.dump({"commands": [
                {"command": "parameters.add", "params": {"name": n, "expression": e, "unit": "mm"}}
                for n, e in (("side", "10 mm"), ("unused", "3 mm"), ("blend", "4.9 mm"))] + [
                {"command": "solid.box",
                 "params": {"length": "side", "width": 10, "height": 10}},
                # a radius just under half the width: 5 % more cannot be built
                {"command": "solid.fillet",
                 "params": {"edges": [[0, 0, 5], [10, 0, 5], [10, 10, 5], [0, 10, 5]],
                            "radius": "blend"}}]}, fh)
        saved = os.path.join(work, "p.solidcraft")
        run([CLI, "run", script, "--quiet", "--save", saved])
        got = edit_test(CLI, saved)
    ok = got["parameters"] == 3 and got["inert"] == ["unused"] and got["broken"] == ["side", "blend"]
    ok = ok and not survives(got) and survives({"parameters": 2, "broken": [], "inert": ["a"]}) \
        and not survives({"parameters": 1, "broken": [], "inert": ["a"]})
    print("  {:<28} {:<11} {}".format("parameter edits", "", "pass" if ok else "FAIL"))
    if not ok:
        failures.append(("Scorecard", "edit test gave {}".format(got)))


def scorecard_check(failures):
    """A design that stops matching must show up as lost."""
    def rec(design, route, volume):
        return {"design": design, "route": route, "volume_mm3": volume}

    volumes = {"a": 100.0, "b": 100.0}
    before = score([rec("A", "parametric", 100.0), rec("B", "geometry", 100.0)], volumes)
    after = score([rec("A", "geometry", 100.0), rec("B", "parametric", 90.0)], volumes)
    got = compare(before, after)
    want = {"editable": (["B"], ["A"]), "exact": ([], ["B"]), "survives_edit": ([], [])}
    print("  {:<28} {:<11} {}".format("scorecard gained and lost", "",
                                      "pass" if got == want else "FAIL"))
    if got != want:
        failures.append(("Scorecard", "got {}".format(got)))


def revolve_case(name, x0, axis):
    """A rectangle on XZ turned about an axis parallel to Z: a tube of known volume."""
    sk = sketch_rect(5.0, 20.0, x0=x0)
    sk["plane"] = {"name": "XZ", "kind": "ConstructionPlane"}
    doc = design(name, [], [
        {"index": 0, "name": "Sketch1", "entity": "Sketch", "suppressed": False, "sketch": sk},
        {"index": 1, "name": "Revolve1", "entity": "RevolveFeature", "suppressed": False,
         "operation": "3", "angle": {"expression": "360 deg"}, "axis": axis,
         "profiles": [{"sketch": "Sketch1", "centroid_model": [x0 + 2.5, 10.0, 0.0],
                       "area_mm2": 100.0}]}])
    return doc, math.pi * (10.0 ** 2 - 5.0 ** 2) * 20.0, 2


def case_revolve_sketch_line():
    # a sketch line is recorded in sketch coordinates: the sketch's y is world -Z here
    return revolve_case("RevolveSketchLine", 5.0, {
        "kind": "SketchLine", "start": [0.0, 0.0, 0.0], "end": [0.0, 20.0, 0.0]})


def case_revolve_offset_axis():
    return revolve_case("RevolveOffsetAxis", 25.0, {
        "kind": "ConstructionAxis", "start": [20.0, 0.0, 0.0], "end": [20.0, 0.0, 1.0]})


def shape_of(path):
    d, err = measure(path)
    if err:
        return None
    b = d["bodies"]
    total = sum(x["volume_mm3"] for x in b)
    com = [sum(x["center_of_mass"][i] * x["volume_mm3"] for x in b) / total for i in range(3)]
    lo, hi = bounds(d)
    return [total], lo + hi, com


def text_check(failures):
    """Sketch text must come back as editable words, the same size, place and way up; where it
    cannot be exact it must say so."""
    print("\nsketch text check")
    for label, angle, mirrored, font, exact in (
            ("FL upright", 0, False, "Liberation Sans", True),
            ("FL at 90 degrees", 90, False, "Liberation Sans", True),
            ("FL at 180 degrees", 180, False, "Liberation Sans", True),
            ("FL mirrored", 0, True, "Liberation Sans", False),
            ("FL, font not installed", 0, False, "No Such Font", False)):
        words = {"text": "FL", "font": "Liberation Sans", "height": 8.0, "at": [12.0, 7.0],
                 "angle": angle}
        with tempfile.TemporaryDirectory() as work:
            # F and L are all straight lines, so their outline can be read back point by point
            ref, res = os.path.join(work, "ref.json"), os.path.join(work, "res.json")
            with open(ref, "w", encoding="utf-8") as fh:
                json.dump({"commands": [
                    {"command": "sketch.create", "params": {"plane": "XY", "name": "t"}},
                    {"command": "sketch.text", "params": words},
                    {"command": "sketch.inspect", "params": {"sketch": "t"}}]}, fh)
            run([CLI, "run", ref, "--results", "--quiet", "--json-out", res])
            with open(res, encoding="utf-8") as fh:
                r = json.load(fh)
            curves = (r["results"] if isinstance(r, dict) else r)[-1]["curves"]
            outline = [[c["start_at"] + [0.0], c["end_at"] + [0.0]]
                       for c in curves if c["type"] == "line" and not c["construction"]]
            if mirrored:
                outline = [[[24.0 - p[0], p[1], p[2]] for p in line] for line in outline]
            direct = os.path.join(work, "direct.json")
            with open(direct, "w", encoding="utf-8") as fh:
                json.dump({"commands": [
                    {"command": "sketch.create", "params": {"plane": "XY", "name": "t"}}] + [
                    {"command": "sketch.line", "params": {"points": [a[:2], b[:2]]}}
                    for a, b in outline] + [
                    {"command": "sketch.finish", "params": {}},
                    {"command": "solid.extrude", "params": {"sketch": "t", "distance": 2}}]}, fh)
            want = shape_of(direct)
            sk = sketch_rect(1, 1)
            sk["curves"] = []
            doc = design("Text", [], [
                {"index": 0, "name": "Sketch1", "entity": "Sketch", "suppressed": False,
                 "sketch": sk},
                {"index": 1, "name": "Extrude1", "entity": "ExtrudeFeature", "suppressed": False,
                 "distance": {"expression": "2 mm", "value_mm": 2.0}, "operation": "3",
                 "profiles_unmapped": [{
                     "type": "SketchText",
                     "bbox_model": [want[1][:2] + [0.0], want[1][3:5] + [0.0]],
                     "text": {"sketch": "Sketch1", "words": "FL", "font": font,
                              # Fusion's height is not SolidCraft's: the box decides the size
                              "height_mm": 9.5, "style": 0, "outline": outline}}]}])
            tl, out = os.path.join(work, "t.timeline.json"), os.path.join(work, "out.json")
            with open(tl, "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
            run([sys.executable, "-m", "fusion2solidcraft", "translate", tl, "-o", out])
            got = shape_of(out)
            with open(out, encoding="utf-8") as fh:
                as_words = any(c["command"] == "sketch.text" for c in json.load(fh)["commands"])
            with open(out.replace(".json", ".coverage.json"), encoding="utf-8") as fh:
                warned = any(s.get("text_approximated") for s in json.load(fh)["steps"])
        same = bool(got) and abs(got[0][0] - want[0][0]) / want[0][0] <= TOL and all(
            abs(a - b) <= 0.05 for a, b in zip(got[1] + got[2], want[1] + want[2]))
        ok = bool(got) and as_words and warned != exact and (same or not exact)
        print("  {:<28} {:<11} {}".format(label, "warned" if warned else "exact",
                                          "pass" if ok else "FAIL"))
        if not ok:
            failures.append(("SketchText", "{}: {} not {}, warned {}".format(label, got, want, warned)))


def case_constrained_sketch():
    """Re-applying Fusion's constraints must not change the solid, or over-constrain it."""
    W, H, T = 45.0, 25.0, 10.0
    sk = sketch_rect(W, H)
    # Tokens are what tie a constraint back to its curves; Fusion supplies them per entity.
    for i, c in enumerate(sk["curves"]):
        c["token"] = "tok%d" % i
    sk["constraints"] = [
        {"type": "parallel", "refs": ["tok0", "tok2"]},
        {"type": "parallel", "refs": ["tok1", "tok3"]},
        {"type": "equal", "refs": ["tok0", "tok2"]},
    ]
    sk["dimensions"] = [
        {"type": "linear", "expression": "plate_w", "value_mm": W, "refs": ["tok0"]},
    ]
    doc = design("ConstrainedSketch", [
        {"name": "plate_w", "expression": "45 mm", "unit": "mm", "value": 4.5, "comment": ""}], [
        {"index": 0, "name": "Sketch1", "entity": "Sketch", "suppressed": False, "sketch": sk},
        {"index": 1, "name": "Extrude1", "entity": "ExtrudeFeature", "suppressed": False,
         "distance": {"expression": "10 mm", "value_mm": T}, "operation": "3",
         "profiles": [{"sketch": "Sketch1", "point": [W / 2, H / 2], "area_mm2": W * H}]}])
    return doc, W * H * T, 2


CASES = [case_rounded_plate, case_chamfered_block, case_shelled_box,
         case_parametric_rebuild, case_negative_controls,
         case_constrained_sketch, case_ring_profile, case_through_all_up,
         case_through_all_down, case_revolve_sketch_line, case_revolve_offset_axis]


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=300)


def measure(path):
    p = run([CLI, "eval", os.path.abspath(path)])
    txt = (p.stdout or "").strip()
    if not txt.startswith("{"):
        return None, (p.stderr or p.stdout or "no output").strip()[:200]
    d = json.loads(txt)
    return d, None


def main():
    if not os.path.exists(CLI):
        sys.exit("solidcraft-cli not found at " + CLI)

    print("{:<20} {:>14} {:>14} {:>10}  {}".format(
        "case", "expected", "built", "drift", "result"))
    print("-" * 78)

    failures = []
    for fn in CASES:
        doc, expected_vol, expected_steps = fn()
        name = doc["name"]
        tj = os.path.join(HERE, name + ".timeline.json")
        sj = os.path.join(HERE, name + ".json")
        with open(tj, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)

        argv = [sys.executable, "-m", "fusion2solidcraft", "translate", tj, "-o", sj]
        if name == "ConstrainedSketch":
            argv.append("--constraints")
        p = run(argv)
        if p.returncode != 0:
            failures.append((name, "translator failed: " + (p.stderr or "")[:160]))
            print("{:<20} {:>14} {:>14} {:>10}  TRANSLATOR FAILED".format(name, "-", "-", "-"))
            continue

        with open(os.path.splitext(sj)[0] + ".coverage.json", encoding="utf-8") as fh:
            cov = json.load(fh)

        if cov["steps_translated"] != expected_steps:
            failures.append((name, "translated {} steps, expected {}".format(
                cov["steps_translated"], expected_steps)))

        d, err = measure(sj)
        if err:
            failures.append((name, "build failed: " + err))
            print("{:<20} {:>14.4f} {:>14} {:>10}  BUILD FAILED".format(name, expected_vol, "-", "-"))
            continue

        got = d["total"]["volume_mm3"]
        drift = abs(got - expected_vol) / expected_vol
        ok = drift <= TOL
        if not ok:
            failures.append((name, "volume drift {:.3e} over tolerance".format(drift)))
        print("{:<20} {:>14.4f} {:>14.4f} {:>10.2e}  {}".format(
            name, expected_vol, got, drift, "pass" if ok else "FAIL"))

    # The parametric case must actually rebuild when the parameter changes.
    print("\nparametric rebuild check")
    sj = os.path.join(HERE, "ParametricPlate.json")
    bump = os.path.join(HERE, "_bump.json")
    with open(bump, "w", encoding="utf-8") as fh:
        json.dump({"commands": [{"command": "parameters.change",
                                 "params": {"name": "thk", "expression": "20 mm"}}]}, fh)
    out = os.path.join(HERE, "_bumped.json")
    run([CLI, "run", os.path.abspath(sj), "--quiet", "--save", os.path.abspath(out)])
    run([CLI, "run", os.path.abspath(bump), "--in", os.path.abspath(out),
         "--quiet", "--save", os.path.abspath(out)])
    d, err = measure(out)
    want = 50.0 * 25.0 * 20.0
    if err or not d:
        failures.append(("ParametricPlate", "rebuild failed: " + str(err)))
        print("  FAILED: {}".format(err))
    else:
        got = d["total"]["volume_mm3"]
        ok = abs(got - want) / want <= TOL
        print("  thk 8mm -> 20mm: expected {:.1f}, got {:.4f}  {}".format(
            want, got, "pass" if ok else "FAIL"))
        if not ok:
            failures.append(("ParametricPlate", "rebuild gave {} not {}".format(got, want)))

    library_gate_check(failures)
    stale_file_check(failures)
    scorecard_check(failures)
    text_check(failures)
    component_text_check(failures)
    emboss_and_shell_check(failures)
    built_letters_check(failures)
    approximate_route_check(failures)
    font_fallback_check(failures)
    keep_edits_check(failures)
    edit_test_check(failures)

    print("\n" + "=" * 78)
    if failures:
        print("{} FAILURE(S)".format(len(failures)))
        for n, why in failures:
            print("  {}: {}".format(n, why))
        return 1
    print("all golden cases pass")
    return 0


if __name__ == "__main__":
    sys.exit(main())
