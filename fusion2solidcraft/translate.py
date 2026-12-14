#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Translate a Fusion timeline (from ExtractTimeline.py) into a SolidCraft command script.

This is the part that makes a migrated part *editable* rather than a frozen solid. A STEP import
gives you geometry; this gives you the recipe -- parameters, sketches, and features that still
rebuild when you change a dimension.

    f2s translate part.timeline.json -o part.json
    f2s translate ~/cad/fusion-timeline --all      translate a whole tree
    f2s translate part.timeline.json --verify      build it and report measures

Every step is either translated or recorded as untranslated with a reason. Nothing is dropped
quietly: a half-migrated part that claims to be whole is worse than one that admits the gap.
"""

import argparse
import copy
import json
import math
import re
import os
import subprocess
import sys
import tempfile

from .solidcraft import DEFAULT_CLI

HOME = os.path.expanduser("~")


# Fusion's FeatureOperations enum arrives as a number; these are its documented values.
OPERATION = {
    "0": "join", "1": "cut", "2": "intersect", "3": "new", "4": "new",
    "JoinFeatureOperation": "join", "CutFeatureOperation": "cut",
    "IntersectFeatureOperation": "intersect", "NewBodyFeatureOperation": "new",
    "NewComponentFeatureOperation": "new",
}

# FeatureExtentTypes.
EXTENT = {"0": "one_side", "1": "two_sides", "2": "symmetric"}

ORIGIN_PLANES = {"XY", "XZ", "YZ"}

# The origin planes expressed as frames, so a sketch's plane can be reasoned about uniformly.
PLANE_FRAMES = {
    "XY": {"origin": [0, 0, 0], "x_dir": [1, 0, 0], "y_dir": [0, 1, 0]},
    "XZ": {"origin": [0, 0, 0], "x_dir": [1, 0, 0], "y_dir": [0, 0, -1]},
    "YZ": {"origin": [0, 0, 0], "x_dir": [0, 1, 0], "y_dir": [0, 0, 1]},
}

# Fusion stores lengths in centimetres; everything written here is millimetres.
CM_UNITS = {"cm"}
UNITS = {"mm", "cm", "m", "in", "ft", "deg", "rad"}


def order_parameters(params):
    """Define parameters before whatever uses them.

    Fusion lists user parameters in creation order, which is not dependency order -- a design can
    define "length = cutOut * 2" before "cutOut" exists. Emitting that order verbatim fails on the
    first forward reference, so sort dependencies first and leave genuine cycles in their original
    place for the engine to reject with its own message.
    """
    by_name = {p["name"]: p for p in params if p.get("name")}
    ordered, state = [], {}

    def visit(name):
        if state.get(name) == "done":
            return
        if state.get(name) == "visiting":
            return  # a cycle: leave it, the expression engine will report it properly
        state[name] = "visiting"
        p = by_name[name]
        for tok in re.findall(r"\b[A-Za-z_]\w*\b", p.get("expression") or ""):
            if tok in by_name and tok != name:
                visit(tok)
        state[name] = "done"
        ordered.append(p)

    for p in params:
        if p.get("name"):
            visit(p["name"])
    return ordered



class Skip(Exception):
    """This step cannot be rebuilt faithfully; say why rather than emit something wrong."""


def expr(v, default=None):
    """Prefer Fusion's expression over its number: the expression is what stays parametric."""
    if isinstance(v, dict):
        e = v.get("expression")
        if e:
            return e
        mm = v.get("value_mm")
        if mm is not None:
            return "{} mm".format(round(mm, 9))
    return default


def op_of(step, default="auto"):
    o = step.get("operation")
    return OPERATION.get(str(o), default) if o is not None else default


# ---------------------------------------------------------------------------
# sketches
# ---------------------------------------------------------------------------

def plane_frame(sk):
    """Rebuild a sketch's plane from its own coordinate frame.

    Most sketches in real designs sit on construction planes or faces rather than on XY/XZ/YZ,
    and their identity cannot be carried across. Their *frame* can: Fusion's sketch transform is
    sketch space to model space, so its axes and origin define the plane directly, and the target
    accepts a plane given that way. This is what rescues the majority of real sketches.

    Fusion's matrix is row-major with the translation in the last column, and its lengths are in
    centimetres.
    """
    t = sk.get("transform")
    if not t or len(t) < 12:
        return None
    x_dir = [t[0], t[4], t[8]]
    y_dir = [t[1], t[5], t[9]]
    origin = [t[3] * 10.0, t[7] * 10.0, t[11] * 10.0]
    # A degenerate frame would silently place the sketch somewhere arbitrary.
    for v in (x_dir, y_dir):
        if sum(c * c for c in v) < 0.5:
            return None
    return {"origin": [round(c, 9) for c in origin],
            "x_dir": [round(c, 9) for c in x_dir],
            "y_dir": [round(c, 9) for c in y_dir]}


def ellipse_major_end(c, sk):
    """ExtractTimeline read SketchEllipse.majorAxis (already in sketch space) as a model-space
    vector and mapped it into the sketch again, i.e. recorded R^T * a instead of a. Undo that with
    the sketch's own rotation R (sketch -> model, from its transform): a = R * recorded."""
    ctr, me, maj = c["center"], c["major_end"], c.get("major_radius_mm")
    T = sk.get("transform")
    if not (T and len(T) == 16 and maj):
        return me
    rx, ry = me[0] - ctr[0], me[1] - ctr[1]
    n = (rx * rx + ry * ry) ** 0.5
    if n < 1e-9:
        return me
    rx, ry = rx / n, ry / n
    R = [[T[0], T[1], T[2]], [T[4], T[5], T[6]], [T[8], T[9], T[10]]]
    a = [R[i][0] * rx + R[i][1] * ry for i in range(3)]
    m = (a[0] ** 2 + a[1] ** 2) ** 0.5
    if m < 1e-6:
        return me
    return [ctr[0] + maj * a[0] / m, ctr[1] + maj * a[1] / m]


def spline_command(c, cons):
    """A Fusion spline as SolidCraft draws it: the exact clamped B-spline when SolidCraft can take
    it (non-rational, or a rational quadratic), otherwise a fit through Fusion's samples."""
    nb = c.get("nurbs")
    if nb and not nb.get("periodic"):
        deg, cps, kn = nb["degree"], nb["control_points"], nb["knots"]
        clamped = (len(kn) == len(cps) + deg + 1 and 1 <= deg <= 9
                   and len(set(kn[:deg + 1])) == 1 and len(set(kn[-deg - 1:])) == 1)
        w = nb.get("weights") if nb.get("rational") else None
        if w and all(abs(x - w[0]) < 1e-12 for x in w):
            w = None   # equal weights: not really rational
        distinct = all(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) > 1e-18 for a, b in zip(cps, cps[1:]))
        if clamped and distinct and 2 <= len(cps) <= 500 and (w is None or deg == 2):
            params = {"points": cps, "degree": deg, "knots": kn, "construction": cons}
            if w:
                params["weights"] = w
            return {"command": "sketch.spline.control_knots", "params": params}
    pts = []
    for q in c.get("samples") or []:
        if not pts or ((q[0] - pts[-1][0]) ** 2 + (q[1] - pts[-1][1]) ** 2) > 1e-12:
            pts.append(q)
    if len(pts) < 2:
        raise ValueError("spline has neither a usable NURBS nor samples")
    closed = ((pts[0][0] - pts[-1][0]) ** 2 + (pts[0][1] - pts[-1][1]) ** 2) ** 0.5 < 1e-6
    return {"command": "sketch.spline.fit_tolerance",
            "params": {"points": pts[:-1] if closed else pts, "periodic": closed,
                       "tolerance": 0.002, "construction": cons}}


def emit_sketch(step, out, ctx):
    sk = step.get("sketch") or {}
    plane = (sk.get("plane") or {}).get("name")
    if plane in ORIGIN_PLANES:
        spec = plane
    else:
        spec = plane_frame(sk)
        if spec is None:
            raise Skip(
                "sketch is on {} and carries no usable coordinate frame".format(
                    plane or "an unnamed plane"))

    ctx.setdefault("planes", {})[sk.get("name")] = spec   # a text-only sketch still has a plane
    ctx["sketch_seq"] = ctx.get("sketch_seq", 0) + 1
    sc_name = "{}{} [{}]".format(ctx.get("sketch_prefix", ""), sk.get("name") or "Sketch", ctx["sketch_seq"])
    out.append({"command": "sketch.create", "params": {"plane": spec, "name": sc_name}})

    curves = sk.get("curves") or []
    if not curves:
        raise Skip("sketch has no readable curves")

    made = 0
    unsupported = {}
    # SolidCraft names sketch curves predictably and per type -- l1, l2 for lines, c1 for
    # circles, a1 for arcs -- and addresses their points as "l1.start", "c1.center". Counting
    # as we emit therefore tells us the id of every curve without having to read anything back,
    # which is what lets a constraint be written in the same script that creates its operands.
    seq = {"line": 0, "circle": 0, "arc": 0}
    prefix = {"line": "l", "circle": "c", "arc": "a"}
    ids = {}  # Fusion entity token -> SolidCraft curve id

    seen = {}  # geometry keys of emitted lines/arcs: Fusion keeps exact duplicates
    # (often with start/end swapped) that its profile finder ignores, but two arcs with the
    # same ends swapped close a full circle in SolidCraft and add a region.
    for c in curves:
        kind = c.get("type")
        cons = bool(c.get("construction"))
        if kind in ("line", "arc") and c.get("start") and c.get("end"):
            ends = tuple(sorted((round(c["start"][0], 6), round(c["start"][1], 6),
                                 round(c["end"][0], 6), round(c["end"][1], 6))[i:i + 2]
                                for i in (0, 2)))
            key = (kind, cons, ends, tuple(round(v, 6) for v in (c.get("center") or ())))
            if key in seen:
                k0, c0 = seen[key]
                if kind == "arc" and c0.get("start") != c.get("start"):
                    # same arc ends swapped: in Fusion only one of the two bounds regions, and
                    # which one is not recorded -- the caller may flip the kept arc to try both
                    ctx.setdefault("arc_alts", {}).setdefault(sc_name, []).append(k0)
                continue
            seen[key] = (len(out), c)
        try:
            if kind == "line" and c.get("start") and c.get("end") and (
                    (c["start"][0] - c["end"][0]) ** 2 + (c["start"][1] - c["end"][1]) ** 2) < 1e-12:
                raise ValueError("zero-length line")
            if kind == "line" and c.get("start") and c.get("end"):
                out.append({"command": "sketch.line",
                            "params": {"points": [c["start"], c["end"]], "construction": cons}})
            elif kind == "circle" and c.get("center") and c.get("radius_mm") is not None:
                out.append({"command": "sketch.circle.center",
                            "params": {"center": c["center"], "radius": c["radius_mm"],
                                       "construction": cons}})
            elif kind == "arc" and c.get("center") and c.get("start") and c.get("end"):
                out.append({"command": "sketch.arc.center_point",
                            "params": {"center": c["center"], "start": c["start"],
                                       "end": c["end"], "construction": cons}})
            elif kind in ("fitted_spline", "fixed_spline", "control_spline", "conic") and (
                    c.get("nurbs") or c.get("samples")):
                out.append(spline_command(c, cons))
            elif kind in ("fitted_spline", "fixed_spline", "control_spline") and c.get("points"):
                pts = [p for p in c["points"] if p]
                if len(pts) < 2:
                    raise ValueError("too few points")
                out.append({"command": "sketch.spline.fit_point",
                            "params": {"points": pts, "construction": cons}})
            elif kind == "ellipse" and c.get("center") and c.get("major_end") and c.get("minor_radius_mm"):
                out.append({"command": "sketch.ellipse",
                             "params": {"center": c["center"], "major": ellipse_major_end(c, sk),
                                        "minor_radius": c["minor_radius_mm"], "axes": False,
                                        "construction": cons}})
            elif kind == "ellipse" and c.get("center"):
                raise ValueError("ellipse needs major/minor axes that were not captured")
            else:
                raise ValueError("no mapping")
            made += 1
            if kind in seq:
                seq[kind] += 1
                tok = c.get("token")
                if tok:
                    ids[tok] = "{}{}".format(prefix[kind], seq[kind])
        except Exception as e:
            unsupported[kind] = unsupported.get(kind, 0) + 1
            del e

    if not made:
        raise Skip("no curve in this sketch could be translated ({})".format(
            ", ".join("{}x{}".format(v, k) for k, v in unsupported.items()) or "empty"))

    # Snap coordinates to 1e-6 mm: Fusion keeps ends of curves that should meet a few
    # nanometres apart, which SolidCraft's booleans can trip over.
    for c in (out if ctx.get("snap") else ()):
        if c["command"].startswith("sketch.") and c["command"] not in ("sketch.create",):
            pp = c["params"]
            for k in ("points", "center", "start", "end", "major"):
                v = pp.get(k)
                if isinstance(v, list) and v and isinstance(v[0], (int, float)):
                    pp[k] = [round(x, 6) for x in v]
                elif isinstance(v, list) and v and isinstance(v[0], list) and c["command"] == "sketch.line":
                    pp[k] = [[round(x, 6) for x in q] for q in v]
    ctx["sketches"].add(sk.get("name"))
    ctx.setdefault("sketch_names", {})[sk.get("name")] = sc_name
    ctx.setdefault("frames", {})[sk.get("name")] = (
        spec if isinstance(spec, dict) else PLANE_FRAMES.get(spec))

    extra = {}
    if ctx.get("constraints"):
        extra = emit_sketch_relations(sk, ids, out)
    return dict({"curves_made": made}, **extra) if not unsupported else \
        dict({"curves_made": made, "curves_skipped": unsupported}, **extra)

    return {"curves_made": made, "curves_skipped": unsupported} if unsupported else {"curves_made": made}



# Fusion constraint name -> SolidCraft command, for the ones that take two operands the same way.
CONSTRAINT_CMDS = {
    "parallel": "sketch.constraint.parallel",
    "perpendicular": "sketch.constraint.perpendicular",
    "collinear": "sketch.constraint.collinear",
    "concentric": "sketch.constraint.concentric",
    "equal": "sketch.constraint.equal",
    "tangent": "sketch.constraint.tangent",
    "symmetry": "sketch.constraint.symmetry",
    "midpoint": "sketch.constraint.midpoint",
}

# Dimension class name -> the kind of dimension to place.
DIMENSION_KINDS = {
    "linear": "distance", "offset": "distance", "lineardiameter": "diameter",
    "radial": "radius", "diameter": "diameter", "angular": "angle",
    "distancebetweenlines": "distance", "distancebetweenpointandline": "distance",
}


def emit_sketch_relations(sk, ids, out):
    """Re-apply Fusion's constraints and dimensions to the curves just created.

    Without these the geometry lands in the right place but holds no relationships, so changing a
    parameter moves nothing in the sketch. With them, a dimension driven by "width" still drives
    the part. Coincidence is left to the curve commands, which already join points that meet;
    re-stating it would only risk an over-constrained sketch for no gain.
    """
    made = {"constraints": 0, "dimensions": 0, "skipped": 0}

    for k in sk.get("constraints") or []:
        cmd = CONSTRAINT_CMDS.get((k.get("type") or "").lower())
        refs = [ids.get(t) for t in (k.get("refs") or [])]
        refs = [r for r in refs if r]
        if not cmd or len(refs) < 2:
            made["skipped"] += 1
            continue
        out.append({"command": cmd, "params": {"a": refs[0], "b": refs[1]}})
        made["constraints"] += 1

    for d in sk.get("dimensions") or []:
        kind = DIMENSION_KINDS.get((d.get("type") or "").lower())
        refs = [ids.get(t) for t in (d.get("refs") or [])]
        refs = [r for r in refs if r]
        value = d.get("expression")
        if not kind or not refs or not value:
            made["skipped"] += 1
            continue
        params = {"entities": refs[:2], "type": kind, "value": value}
        out.append({"command": "sketch.dimension", "params": params})
        made["dimensions"] += 1

    return {"relations": made} if (made["constraints"] or made["dimensions"]) else {}


# ---------------------------------------------------------------------------
# features
# ---------------------------------------------------------------------------

def profiles_param(step, ctx):
    """Re-find each profile by a point inside it, which survives parameter changes.

    If the profile's own sketch was not translated, the feature cannot be built either: emitting
    it anyway produces a script that fails halfway, which is worse than one that stops short and
    says why.
    """
    profs = step.get("profiles")
    if not profs:
        return "all"
    wanted = {p.get("sketch") for p in profs if p.get("sketch")}
    missing = {w for w in wanted if w and w not in ctx["sketches"]}
    if missing:
        raise Skip("needs sketch {}, which was not translated".format(
            ", ".join(sorted(missing))))
    picks = []
    for p in profs:
        picks.append({"_fusion": {"sketch": ctx.get("sketch_names", {}).get(p.get("sketch")),
                                  "area": p.get("area_mm2"), "centroid": p.get("centroid_model"),
                                  "point": p.get("point")}})
    return picks or "all"


def through_all_params(step, ctx):
    """A Through All extrude. Fusion does not record which way it ran, but the faces it left do:
    whichever side of the sketch plane they are on is the side it cut."""
    frame = next((f for f in ((ctx.get("frames") or {}).get(p.get("sketch"))
                              for p in step.get("profiles") or []) if f), None)
    sides = set()
    if frame and step.get("face_points"):
        x, y, o = frame["x_dir"], frame["y_dir"], frame["origin"]
        n = [x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]]
        for q in step["face_points"]:
            s = sum((q[i] - o[i]) * n[i] for i in range(3))
            if abs(s) > 1e-4:
                sides.add("positive" if s > 0 else "negative")
    if not sides and op_of(step) != "cut":
        raise Skip("through-all extrude with no faces to tell which way it ran")
    params = {"through_all": True}
    if len(sides) == 1:
        params["direction"] = sides.pop()
    else:
        params["through_all2"] = True   # both sides, or a cut that left no faces to read
    return params


def text_picks(step):
    """The sketch texts a feature was given: those recorded in full, and how many were not."""
    texts = [u for u in step.get("profiles_unmapped") or [] if u.get("type") == "SketchText"]
    return [u for u in texts if u.get("text")], sum(1 for u in texts if not u.get("text"))


def text_targets(step, ctx, params, texts):
    """Where each text of an extrude belongs: ({id(text): (box, built volume)}).

    Letters that made new bodies are sized by those bodies, which are right even when Fusion
    reports the text in a substitute font, and they say which way the extrude went. Otherwise
    the text's own box is all there is.
    """
    out = {id(u): (u.get("bbox_model"), None) for u in texts}
    new = ctx.get("new_bodies")
    sketches = {u["text"].get("sketch") for u in texts}
    if not new or step.get("profiles") or params.get("operation") != "new" or len(sketches) != 1:
        return out
    plane = (ctx.get("planes") or {}).get(sketches.pop())
    frame = plane if isinstance(plane, dict) else PLANE_FRAMES.get(plane)
    if not frame:
        return out
    o, x, y = frame["origin"], frame["x_dir"], frame["y_dir"]
    n = [x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]]
    corners = [(b[i][0], b[j][1], b[k][2]) for b in (body["bbox"] for body in new)
               for i in (0, 1) for j in (0, 1) for k in (0, 1)]
    local = [[sum((p[i] - o[i]) * a[i] for i in range(3)) for p in corners] for a in (x, y, n)]
    if "distance" in params and "direction" not in params \
            and not str(params["distance"]).startswith("-") and max(local[2]) <= 1e-3:
        params["direction"] = "negative"

    lo, hi = [min(local[0]), min(local[1])], [max(local[0]), max(local[1])]
    volumes = [body.get("volume_mm3") for body in new]
    built = None if None in volumes else sum(volumes) / len(texts)
    if len(texts) == 1:
        out[id(texts[0])] = ([lo, hi], built)
        return out
    # Several texts: keep where they sit against each other, scaled to what was built.
    drawn = [_extent(u["text"].get("outline")) or u.get("bbox_model") for u in texts]
    if None in drawn:
        return out
    a = [min(b[0][i] for b in drawn) for i in (0, 1)]
    k = [(hi[i] - lo[i]) / (max(b[1][i] for b in drawn) - a[i]) for i in (0, 1)]
    for u, b in zip(texts, drawn):
        out[id(u)] = ([[lo[i] + (b[j][i] - a[i]) * k[i] for i in (0, 1)] for j in (0, 1)], built)
    return out


def _extent(outline):
    pts = [p for line in outline or [] for p in line]
    if not pts:
        return None
    return [[min(p[i] for p in pts) for i in (0, 1)], [max(p[i] for p in pts) for i in (0, 1)]]


def emit_text_extrude(step, out, ctx, params, texts):
    """Extrude sketch text: the words go into a sketch of their own, so that extruding all of it
    takes the letters and nothing else."""
    by_sketch = {}
    for u in texts:
        by_sketch.setdefault(u["text"].get("sketch"), []).append(u)
    targets = text_targets(step, ctx, params, texts)
    depth = (step.get("distance") or step.get("depth") or {}).get("value_mm")
    for sketch, group in by_sketch.items():
        plane = (ctx.get("planes") or {}).get(sketch)
        if plane is None:
            raise Skip("text on sketch {}, which was not translated".format(sketch))
        ctx["text_seq"] = ctx.get("text_seq", 0) + 1
        name = "{}{} text [{}]".format(ctx.get("sketch_prefix", ""), sketch, ctx["text_seq"])
        out.append({"command": "sketch.create", "params": {"plane": plane, "name": name}})
        for u in group:
            box, built = targets[id(u)]
            out.append({"command": "sketch.text", "params": {"_fusion_text": dict(
                u["text"], box=box, built=built, depth=abs(depth) if depth else None)}})
        out.append({"command": "sketch.finish", "params": {}})
        p = {k: v for k, v in params.items() if k not in ("profiles", "sketch")}
        out.append({"command": "solid.extrude", "params": dict(p, sketch=name)})


def emit_extrude(step, out, ctx):
    texts, lost = text_picks(step)
    if lost and not texts and not step.get("profiles"):
        # "all" would extrude whatever else happens to be drawn in the sketch.
        raise Skip("extrudes sketch text that was not captured: re-run ExtractTimeline")
    d = expr(step.get("distance"))
    to = step.get("to_point")
    through = step.get("extent_definition") == "ThroughAllExtentDefinition"
    if not d and not to and not through:
        raise Skip("no distance expression and no target ({})".format(
            step.get("extent_definition") or "unknown extent"))

    if through and not d and not to:
        params = through_all_params(step, ctx)
    elif d:
        params = {"distance": d}
    else:
        # "To object": the extrude runs until it meets something. Saying where that something is
        # keeps the intent -- it still lands on the face rather than near where the face was.
        params = {"to": to}
        off = expr(step.get("to_offset"))
        if off and not str(off).startswith("0"):
            params["to_offset"] = off
    params["operation"] = op_of(step)
    if step.get("profiles") or not texts:
        params["profiles"] = profiles_param(step, ctx)
    else:
        params["profiles"] = None
    _sk = {(x.get("_fusion") or {}).get("sketch") for x in params["profiles"]} if isinstance(params["profiles"], list) else set()
    if len(_sk) == 1 and None not in _sk:
        params["sketch"] = _sk.pop()
    drawn = params["profiles"] is not None
    if not drawn:
        del params["profiles"]
    t = expr(step.get("taper"))
    if t and not str(t).startswith("0"):
        params["taper"] = t
    if (str(step.get("extent_type")) == "2" or step.get("is_symmetric") in (True, "True")) \
            and "through_all" not in params:
        params["direction"] = "symmetric"
    d2 = expr(step.get("distance_two"))
    if d2:
        params["distance2"] = d2
    if drawn:
        out.append({"command": "solid.extrude", "params": params})
    if texts:
        emit_text_extrude(step, out, ctx, params, texts)
    return {"texts_not_built": lost} if lost else {}


def emit_emboss(step, out, ctx):
    """Text embossed into or out of a flat face: the letters, extruded from that face."""
    texts, lost = text_picks(step)
    if not texts or lost or step.get("profiles"):
        raise Skip("only an emboss of recorded sketch text is translated")
    depth = step.get("depth") or {}
    mm = depth.get("value_mm")
    if not mm:
        raise Skip("no emboss depth")
    for key in ("emboss_rotation", "emboss_shift_x", "emboss_shift_y"):
        if abs((step.get(key) or {}).get("value_mm") or 0.0) > 1e-9:
            raise Skip("emboss is moved or turned on its face")
    faces = step.get("face_points") or []
    sketches = {u["text"].get("sketch") for u in texts}
    if len(faces) != 1 or len(sketches) != 1:
        raise Skip("emboss on several faces or sketches")
    plane = (ctx.get("planes") or {}).get(sketches.pop())
    frame = plane if isinstance(plane, dict) else PLANE_FRAMES.get(plane)
    if not frame:
        raise Skip("the text's sketch was not translated")
    x, y, o = frame["x_dir"], frame["y_dir"], frame["origin"]
    n = [x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]]
    if abs(sum((faces[0][i] - o[i]) * n[i] for i in range(3))) > 1e-3:
        raise Skip("the face is not the plane of the text: curved or offset emboss")
    # A sketch on a face looks out of the body; check against the body's box where recorded.
    outward = 1
    boxes = [b["bbox"] for b in step.get("bodies_after") or [] if b.get("bbox")]
    if len(boxes) == 1:
        lo, hi = boxes[0]
        if sum(((lo[i] + hi[i]) / 2.0 - o[i]) * n[i] for i in range(3)) > 0:
            outward = -1
    into = mm < 0
    size = depth.get("expression") or "{} mm".format(mm)
    params = {"distance": "-({})".format(size) if into else size,
              "operation": "cut" if into else "join",
              "direction": "positive" if (outward > 0) != into else "negative"}
    emit_text_extrude(step, out, ctx, params, texts)
    return {"embossed": len(texts)}


def _sets_of(step, size_keys):
    """One record per edge set. A single Fusion fillet can round groups to different radii, so
    each set becomes its own command rather than being flattened to one size."""
    sets = step.get("edge_sets")
    if sets:
        return [(s["edge_points"], next((expr(s.get(k)) for k in size_keys if s.get(k)), None))
                for s in sets if s.get("edge_points")]
    pts = step.get("edge_points")
    if pts:
        return [(pts, next((expr(step.get(k)) for k in size_keys if step.get(k)), None))]
    return []


def emit_fillet(step, out, ctx):
    sets = _sets_of(step, ("radius",))
    if not sets:
        raise Skip("no edge geometry captured ({} edges referenced)".format(
            step.get("edge_count", "?")))
    made = 0
    for pts, size in sets:
        size = size or expr(step.get("radius"))
        if not size:
            continue
        out.append({"command": "solid.fillet", "params": {"edges": pts, "radius": size}})
        made += 1
    if not made:
        raise Skip("no radius expression on any edge set")
    return {"edge_sets": made, "edges": sum(len(p) for p, _ in sets)}


def emit_chamfer(step, out, ctx):
    sets = _sets_of(step, ("distance", "radius"))
    if not sets:
        raise Skip("no edge geometry captured ({} edges referenced)".format(
            step.get("edge_count", "?")))
    made = 0
    for pts, size in sets:
        size = size or expr(step.get("distance")) or expr(step.get("radius"))
        if not size:
            continue
        out.append({"command": "solid.chamfer", "params": {"edges": pts, "distance": size}})
        made += 1
    if not made:
        raise Skip("no chamfer distance on any edge set")
    return {"edge_sets": made, "edges": sum(len(p) for p, _ in sets)}


def emit_shell(step, out, ctx):
    pts = step.get("face_points") or []
    inside, outside = expr(step.get("thickness")), expr(step.get("thickness_outside"))
    if inside and outside and (step.get("thickness") or {}).get("value_mm") \
            and (step.get("thickness_outside") or {}).get("value_mm"):
        raise Skip("shell grows both inward and outward")
    if outside and (step.get("thickness_outside") or {}).get("value_mm"):
        t, direction = outside, "outside"
    else:
        t, direction = inside, "inside"
    if not t:
        raise Skip("no thickness expression")
    out.append({"command": "solid.shell", "params": {"faces": pts, "thickness": t,
                                                     "direction": direction}})
    return {"faces": len(pts)}


def emit_draft(step, out, ctx):
    pts = step.get("face_points")
    if not pts:
        raise Skip("no face geometry captured")
    a = expr(step.get("angle"))
    if not a:
        raise Skip("no draft angle expression")
    out.append({"command": "solid.draft",
                "params": {"faces": pts, "angle": a, "neutral": "XY"}})
    return {"faces": len(pts)}


def world_axis(axis):
    """Name the world axis a revolve turns about, or None if it is not one of them.

    Only X, Y and Z through the origin can be named. A parallel axis offset from the origin is
    a different axis entirely, so it has to be refused rather than rounded to the nearest name --
    the earlier version guessed "x" unconditionally, which silently produced the wrong solid.
    """
    if not axis or not axis.get("start") or not axis.get("end"):
        return None
    s, e = axis["start"], axis["end"]
    d = [e[i] - s[i] for i in range(3)]
    length = sum(c * c for c in d) ** 0.5
    if length < 1e-9:
        return None
    d = [c / length for c in d]
    for i, name in enumerate("XYZ"):
        if abs(abs(d[i]) - 1.0) > 1e-6:
            continue
        # Aligned with this axis; it must also pass through the origin to *be* that axis.
        off = [s[j] for j in range(3) if j != i]
        if max(abs(v) for v in off) <= 1e-6:
            return name
        return None
    return None


def axis_lies_in(frame, name):
    """Is world axis `name` contained in this sketch plane?

    A revolve turns a profile about an axis in its own plane; naming an axis that merely exists
    in the world gets the right-sounding answer and the wrong solid, which the engine then
    rejects with "the Y axis does not lie in the sketch plane".
    """
    if not frame:
        return True  # unknown plane: let the engine judge it rather than refuse wrongly
    i = "XYZ".index(name)
    d = [1.0 if j == i else 0.0 for j in range(3)]
    x, y, o = frame["x_dir"], frame["y_dir"], frame["origin"]
    # Plane normal, then: the direction must be perpendicular to it and the origin must be on it.
    n = [x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]]
    if abs(sum(n[k] * d[k] for k in range(3))) > 1e-6:
        return False
    return abs(sum(n[k] * o[k] for k in range(3))) <= 1e-6


def frame_point(frame, uv):
    o, x, y = frame["origin"], frame["x_dir"], frame["y_dir"]
    return [o[i] + uv[0] * x[i] + uv[1] * y[i] for i in range(3)]


def axis_param(step, ctx):
    """A revolve or pattern axis as SolidCraft takes it, in component space."""
    ag = step.get("axis_geometry") or {}
    obj = ag.get("object")
    if obj in ("SketchLine",) or (step.get("axis") or {}).get("kind") == "SketchLine":
        ax = step.get("axis") or {}
        frame = None
        for p in step.get("profiles") or []:
            frame = (ctx.get("frames") or {}).get(p.get("sketch"))
            if frame:
                break
        s, e = ax.get("start"), ax.get("end")
        if frame and s and e:
            a, b = frame_point(frame, s[:2]), frame_point(frame, e[:2])
            return {"origin": a, "dir": [b[i] - a[i] for i in range(3)]}
    if ag.get("geometry") in ("Cylinder", "Cone", "Torus") and ag.get("origin") and ag.get("axis"):
        return {"origin": ag["origin"], "dir": ag["axis"]}
    if ag.get("geometry") in ("Circle3D", "Arc3D") and ag.get("center") and ag.get("normal"):
        return {"origin": ag["center"], "dir": ag["normal"]}
    if ag.get("geometry") in ("InfiniteLine3D", "Line3D"):
        if ag.get("origin") and ag.get("direction"):
            return {"origin": ag["origin"], "dir": ag["direction"]}
        if ag.get("start") and ag.get("end"):
            return {"origin": ag["start"], "dir": [ag["end"][i] - ag["start"][i] for i in range(3)]}
    raise Skip("axis not usable: {}".format(json.dumps(ag)[:200]))


def emit_revolve(step, out, ctx):
    ax = step.get("axis") or {}
    if not (ax.get("start") and ax.get("end")) and not step.get("axis_geometry"):
        raise Skip("no axis captured")
    # A sketch line is recorded in its sketch's own coordinates, so it cannot be read as a world
    # axis; a construction axis or an edge is recorded in model space.
    in_sketch = ax.get("kind") == "SketchLine" \
        or (step.get("axis_geometry") or {}).get("object") == "SketchLine"
    name = None if in_sketch else world_axis(ax)
    if name:
        for prof in step.get("profiles") or []:
            frame = (ctx.get("frames") or {}).get(prof.get("sketch"))
            if not axis_lies_in(frame, name):
                raise Skip("the {} axis does not lie in sketch {}'s plane".format(
                    name, prof.get("sketch")))
        axis = name
    elif ax.get("start") and ax.get("end") and not in_sketch:
        s, e = ax["start"], ax["end"]
        axis = {"origin": s, "dir": [e[i] - s[i] for i in range(3)]}
    else:
        axis = axis_param(step, ctx)
    params = {"axis": axis, "angle": expr(step.get("angle"), "360 deg"),
              "profiles": profiles_param(step, ctx), "operation": op_of(step)}
    _sk = {(x.get("_fusion") or {}).get("sketch") for x in params["profiles"]} if isinstance(params["profiles"], list) else set()
    if len(_sk) == 1 and None not in _sk:
        params["sketch"] = _sk.pop()
    a2 = expr(step.get("angle2"))
    if a2:
        params["angle2"] = a2
    if str(step.get("extent_type")) == "2" or step.get("is_symmetric") in (True, "True"):
        params["direction"] = "symmetric"
    out.append({"command": "solid.revolve", "params": params})
    return {"axis": name or "line"}


def emit_offset_faces(step, out, ctx):
    pts = step.get("face_points")
    if not pts:
        raise Skip("no face geometry captured ({} faces referenced)".format(
            step.get("face_count", "?")))
    d = expr(step.get("distance"))
    if not d:
        raise Skip("no offset distance expression")
    out.append({"command": "solid.offset_face", "params": {"faces": pts, "distance": d}})
    return {"faces": len(pts)}


HANDLERS = {
    "Sketch": emit_sketch,
    "ExtrudeFeature": emit_extrude,
    "FilletFeature": emit_fillet,
    "ChamferFeature": emit_chamfer,
    "ShellFeature": emit_shell,
    "EmbossFeature": emit_emboss,
    "DraftFeature": emit_draft,
    "RevolveFeature": emit_revolve,
    "OffsetFacesFeature": emit_offset_faces,
}


def plain_profiles(cmds):
    """Profile picks carry Fusion's area and centroid (`_fusion`) so that f2s component can
    match them against the regions SolidCraft finds. A plain translation has no such step: pick
    each profile by the point Fusion recorded inside it."""
    for c in cmds:
        prof = c.get("params", {}).get("profiles")
        if isinstance(prof, list) and prof and isinstance(prof[0], dict) and "_fusion" in prof[0]:
            pts = [{"point": q["_fusion"]["point"]} for q in prof if q["_fusion"].get("point")]
            c["params"]["profiles"] = pts or "all"


# ---------------------------------------------------------------------------
# profiles
# ---------------------------------------------------------------------------

def match_profiles(picks, found):
    """Indices of the SolidCraft regions that are Fusion's picks.

    A single point cannot name a region: the centre of a ring lies in the hole, and a ring and
    the disc inside it share it. Area and centroid together can. `found` maps a sketch name to the
    profiles `sketch.inspect` reports for it.
    """
    out = []
    for pick in picks:
        f = pick["_fusion"]
        cands = found.get(f["sketch"]) or []
        area, cen = f.get("area"), f.get("centroid")
        same = [q for q in cands if area and abs(q["area_mm2"] - area) <= max(0.02, 0.005 * area)]
        if not same:
            raise Skip("profile of area {} not found in {} (have {})".format(
                area, f["sketch"], [round(q["area_mm2"], 3) for q in cands]))
        # Fusion's areaProperties().centroid is in SKETCH space (recorded as "centroid_model").
        best = min(same, key=lambda q: math.dist(q["centroid_sketch"], cen[:2]) if cen else 0)
        if best["index"] not in out:
            out.append(best["index"])
    return out


def inspect_sketches(cli, params_cmds, blocks):
    """Draw each sketch in SolidCraft and ask what regions it has, in as few runs as possible.

    Returns (found, broken): sketch name -> profiles, and sketch name -> why it could not be drawn.
    """
    found, broken = {}, {}
    todo = list(blocks)
    with tempfile.TemporaryDirectory() as work:
        script, out = os.path.join(work, "p.json"), os.path.join(work, "r.json")
        while todo:
            cmds, at, owner = list(params_cmds), {}, {}
            for name in todo:
                for c in blocks[name]:
                    owner[len(cmds)] = name
                    cmds.append(c)
                at[len(cmds)] = name
                cmds.append({"command": "sketch.inspect", "params": {"sketch": name}})
            with open(script, "w", encoding="utf-8") as fh:
                json.dump({"commands": cmds}, fh)
            if os.path.exists(out):
                os.remove(out)
            try:
                subprocess.run([cli, "run", script, "--results", "--quiet", "--json-out", out],
                               capture_output=True, text=True, timeout=300)
                with open(out, encoding="utf-8") as fh:
                    r = json.load(fh)
            except (OSError, ValueError, subprocess.TimeoutExpired) as e:
                broken.update((n, "sketch probe failed: {}".format(type(e).__name__)) for n in todo)
                break
            results = r["results"] if isinstance(r, dict) else r
            for i, name in at.items():
                if i < len(results):
                    found[name] = results[i].get("profiles") or []
            todo = [n for n in todo if n not in found]
            if not todo:
                break
            # A step failed and the run stopped there: drop that sketch and carry on with the rest.
            error = (r.get("error") or {}) if isinstance(r, dict) else {}
            bad = owner.get(error.get("step"), owner.get(len(results), todo[0]))
            broken[bad] = str(error.get("error") or "sketch could not be built")[:200]
            todo = [n for n in todo if n != bad]
    return found, broken


# ---------------------------------------------------------------------------
# sketch text
# ---------------------------------------------------------------------------

def measure_letters(cli, draw, mask=None):
    """Draw letters on XY, extrude them 1 mm and measure: (box low, box high, area).

    `draw` is the sketch commands. The extrude takes loops inside loops as holes, so this reads
    a text and a traced outline of it the same way. With `mask`, a second set of sketch commands,
    only what the two have in common is measured.
    """
    cmds = [{"command": "sketch.create", "params": {"plane": "XY", "name": "t"}}] + draw + [
        {"command": "sketch.finish", "params": {}},
        {"command": "solid.extrude", "params": {"sketch": "t", "distance": 1}}]
    if mask:
        cmds += [{"command": "sketch.create", "params": {"plane": "XY", "name": "m"}}] + mask + [
            {"command": "sketch.finish", "params": {}},
            {"command": "solid.extrude",
             "params": {"sketch": "m", "distance": 1, "operation": "intersect"}}]
    cmds.append({"command": "inspect.measure", "params": {}})
    with tempfile.TemporaryDirectory() as work:
        script, out = os.path.join(work, "t.json"), os.path.join(work, "r.json")
        with open(script, "w", encoding="utf-8") as fh:
            json.dump({"commands": cmds}, fh)
        try:
            subprocess.run([cli, "run", script, "--results", "--quiet", "--json-out", out],
                           capture_output=True, text=True, timeout=300)
            with open(out, encoding="utf-8") as fh:
                r = json.load(fh)
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            raise Skip("could not measure the text: {}".format(type(e).__name__))
    if isinstance(r, dict) and r.get("error"):
        raise Skip(str(r["error"].get("error"))[:200])
    bodies = (r["results"] if isinstance(r, dict) else r)[-1]["bodies"]
    if not bodies:
        raise Skip("the text drew nothing")
    area = sum(b["volume_mm3"] for b in bodies)
    return ([min(b["bbox"]["min"][i] for b in bodies) for i in (0, 1)],
            [max(b["bbox"]["max"][i] for b in bodies) for i in (0, 1)], area)


def outline_commands(lines):
    out = []
    for line in lines:
        pts = [p[:2] for i, p in enumerate(line) if not i or p != line[i - 1]]
        out += [{"command": "sketch.line", "params": {"points": [a, b]}}
                for a, b in zip(pts, pts[1:]) if a != b]
    return out


FALLBACK_FONT = "Arial"


def text_fonts(t):
    """Fonts to try for a Fusion text, best first, each with what using it loses."""
    name, style = t.get("font") or "", int(t.get("style") or 0)
    face = {}
    if style & 1:
        face["bold"] = True
    if style & 2:
        face["italic"] = True
    yield dict(face, font=name), None
    if face:
        yield {"font": name}, "no bold or italic face for {} here: regular used".format(name)
    note = "font {} is not available here: {} used".format(name, FALLBACK_FONT)
    heavy = {"bold": True} if style & 1 or "black" in name.lower() else {}
    yield dict(heavy, font=FALLBACK_FONT), note
    yield {}, "font {} is not available here: the default font used".format(name)


def place_text(words, measured, box, quarter):
    """`words`, measured as `measured` = (low, high), sized and turned to fill `box`."""
    (lo, hi), ((x0, y0), (x1, y1)) = measured, ([box[0][0], box[0][1]], [box[1][0], box[1][1]])
    across, up = (x1 - x0, y1 - y0) if quarter % 2 == 0 else (y1 - y0, x1 - x0)
    scale = up / (hi[1] - lo[1])
    height, width = words["height"] * scale, (hi[0] - lo[0]) * scale
    gaps = len(words["text"]) - 1
    spacing = max((across - width) / gaps, -0.25 * height) if gaps > 0 else 0.0
    if abs(spacing) * gaps <= 0.003 * across:
        spacing = 0.0
    width += spacing * gaps
    cx, cy = lo[0] * scale + width / 2.0, (lo[1] + hi[1]) * scale / 2.0
    cos, sin = ((1, 0), (0, 1), (-1, 0), (0, -1))[quarter]
    out = dict(words, height=round(height, 6),
               at=[round((x0 + x1) / 2.0 - (cos * cx - sin * cy), 6),
                   round((y0 + y1) / 2.0 - (sin * cx + cos * cy), 6)])
    if spacing:
        out["letter_spacing"] = round(spacing, 6)
    if quarter:
        out["angle"] = 90 * quarter
    return out


def fit_text(cli, t):
    """Editable `sketch.text` for one Fusion text: (params, warnings, volume it stands for).

    Same font where it can be had, a plain one otherwise, in the box the letters filled. The
    words and size are what matter; anything approximated is said.
    """
    box = t.get("box")
    if not box or not (t.get("words") or "").strip():
        raise Skip("sketch text has no words or no box")
    for face, note in text_fonts(t):
        words = dict(face, text=t["words"].strip(), height=t.get("height_mm") or 10.0, at=[0, 0])
        try:
            lo, hi, _a = measure_letters(cli, [{"command": "sketch.text", "params": words}])
        except Skip as e:
            failed = e
            continue
        break
    else:
        raise failed
    warnings = [note] if note else []
    if t.get("flip_horizontal") or t.get("flip_vertical"):
        warnings.append("mirrored in Fusion, not mirrored here")

    # Which way up: the quarter turn that best covers the letters Fusion drew.
    quarter, outline = 0, [line for line in t.get("outline") or [] if len(line) > 1]
    if outline:
        drawn = outline_commands(outline)
        area = measure_letters(cli, drawn)[2]
        best = 0.0
        frame = _extent(outline)
        for q in range(4):
            trial = place_text(words, (lo, hi), frame, q)
            # A turn the word cannot fill without letters piling up is not the way it lies.
            (x0, y0), (x1, y1) = frame
            across, up = (x1 - x0, y1 - y0) if q % 2 == 0 else (y1 - y0, x1 - x0)
            width = (hi[0] - lo[0]) * up / (hi[1] - lo[1]) \
                + trial.get("letter_spacing", 0.0) * (len(words["text"]) - 1)
            if len(words["text"]) > 1 and width > 1.25 * across:
                continue
            draw = [{"command": "sketch.text", "params": trial}]
            try:
                own = measure_letters(cli, draw)[2]
                both = measure_letters(cli, draw, drawn)[2]
            except Skip:
                continue   # nothing in common
            # shared over combined: extra letters count against a turn as much as missing ones
            score = both / (area + own - both)
            if score > best:
                quarter, best = q, score
            if best >= 0.95:
                break
        if not note and best < 0.85:
            warnings.append("letters do not line up with Fusion's: check for mirrored or turned text")
    else:
        warnings.append("which way up was not recorded: check it")

    if note and "not available" in note and not t.get("built"):
        warnings.append("size is from Fusion's text box, which is unreliable for a missing font")
    params = place_text(words, (lo, hi), box, quarter)
    area = measure_letters(cli, [{"command": "sketch.text", "params": params}])[2]
    built, depth = t.get("built"), t.get("depth")
    drawn_volume = area * depth if depth else 0.0
    if built and depth and abs(drawn_volume - built) > 0.03 * built:
        warnings.append("letters hold {:.0%} of the volume Fusion built".format(drawn_volume / built))
    return params, warnings, built or drawn_volume


def draw_texts(cli, cmds):
    """The commands with each text placeholder filled in: (commands, warnings, text volume).

    Sketches holding an approximated text are renamed to say so.
    """
    out, warnings, volume, renamed, sketch = [], [], 0.0, {}, None
    for c in cmds:
        if c["command"] == "sketch.create":
            sketch = c["params"]
        if "_fusion_text" not in c.get("params", {}):
            out.append(c)
            continue
        if not cli:
            raise Skip("sketch text needs solidcraft-cli to size it")
        params, notes, mm3 = fit_text(cli, c["params"]["_fusion_text"])
        out.append({"command": "sketch.text", "params": params})
        if notes:
            warnings += [n for n in notes if n not in warnings]
            volume += mm3
            renamed[sketch["name"]] = sketch["name"] + " (approximated)"
    for c in out:
        key = {"sketch.create": "name", "solid.extrude": "sketch"}.get(c["command"])
        if key and c["params"].get(key) in renamed:
            c["params"] = dict(c["params"], **{key: renamed[c["params"][key]]})
    return out, warnings, volume


def resolve_texts(cli, cmds, spans):
    """Replace each text placeholder with the words that draw it.

    Returns (commands, spans). A feature whose text cannot be drawn is dropped and reported, and
    one drawn only approximately says how.
    """
    out, moved, at = [], [], 0
    for rec, start, end in spans:
        out += cmds[at:start]
        first, at = len(out), end
        try:
            drawn, warnings, volume = draw_texts(cli, cmds[start:end])
            if warnings:
                rec.update(text_approximated=warnings, text_volume=volume)
            out += drawn
        except Skip as e:
            rec.update(status="untranslated", reason=str(e))
        moved.append((rec, first, len(out)))
    return out + cmds[at:], moved


def resolve_profiles(cli, cmds, spans, ctx):
    """Replace each feature's Fusion profile picks with the SolidCraft regions that match them.

    A feature whose profiles cannot be matched is dropped and reported, never guessed at.
    """
    wanted = {}   # command index -> sketch names its picks come from
    for i, c in enumerate(cmds):
        prof = c.get("params", {}).get("profiles")
        if isinstance(prof, list) and prof and isinstance(prof[0], dict) and "_fusion" in prof[0]:
            wanted[i] = {q["_fusion"]["sketch"] for q in prof}
    if not wanted:
        return cmds

    needed = set().union(*wanted.values())
    blocks, span_of = {}, {}
    for rec, start, end in spans:
        if start < end and cmds[start]["command"] == "sketch.create":
            name = cmds[start]["params"]["name"]
            if name in needed:
                blocks[name] = cmds[start:end]
                span_of[name] = (rec, start, end)
    params_cmds = [c for c in cmds if c["command"] == "parameters.add"]
    found, broken = inspect_sketches(cli, params_cmds, blocks)

    drop = {}   # command index -> (record, reason)
    for name, why in broken.items():
        rec, start, end = span_of[name]
        for i in range(start, end):
            drop[i] = (rec, why)
    for i, names in wanted.items():
        rec = next(r for r, start, end in spans if start <= i < end)
        picks = cmds[i]["params"]["profiles"]
        try:
            if len(names) != 1:
                raise Skip("profiles come from several sketches")
            name = next(iter(names))
            if name in broken:
                raise Skip("its sketch could not be drawn: " + broken[name])
            try:
                indices = match_profiles(picks, found)
            except Skip as first:
                indices = _flip_arcs(cli, cmds, params_cmds, blocks, span_of, ctx, name, picks)
                if indices is None:
                    raise first
            cmds[i]["params"]["profiles"] = indices
            cmds[i]["params"]["exact_regions"] = True
        except Skip as e:
            drop[i] = (rec, str(e))

    for rec, why in drop.values():
        rec.update(status="untranslated", reason=why)
    return [c for i, c in enumerate(cmds) if i not in drop]


def _flip_arcs(cli, cmds, params_cmds, blocks, span_of, ctx, name, picks):
    """Fusion can hold one arc twice with its ends swapped; try the other direction of each."""
    alts = (ctx.get("arc_alts") or {}).get(name) or []
    if not alts or name not in span_of:
        return None
    _rec, start, end = span_of[name]
    at = [k for k in alts[:4] if start <= k < end]
    for mask in range(1, 1 << len(at)):
        trial = copy.deepcopy(cmds[start:end])
        for j, k in enumerate(at):
            if mask >> j & 1:
                p = trial[k - start]["params"]
                p["start"], p["end"] = p["end"], p["start"]
        found, _broken = inspect_sketches(cli, params_cmds, {name: trial})
        try:
            indices = match_profiles(picks, found)
        except Skip:
            continue
        cmds[start:end] = trial
        blocks[name] = trial
        return indices
    return None


def translate(doc, with_constraints=False, cli=None):
    """Timeline document -> (command script, coverage report).

    With `cli`, sketch profiles are matched by area and centroid against what SolidCraft finds;
    without it they are picked by one point each, which is often wrong.
    """
    cmds = []
    steps = []
    spans = []   # (step record, first command, one past last)
    ctx = {"sketches": set(), "constraints": with_constraints}

    # Fusion's auto-named model parameters ("d4") are driven by features, not set by hand, so
    # they cannot be re-created as inputs. Where a user parameter leans on one, substitute its
    # measured value: the number survives even though the link to the feature does not.
    model = {m["name"]: m for m in doc.get("model_parameters", []) if m.get("name")}
    user_names = {p["name"] for p in doc.get("parameters", [])}
    substituted = {}

    def resolve(expression):
        if not expression:
            return expression, []
        used = []

        def sub(m):
            tok = m.group(0)
            if tok in user_names or tok in UNITS or tok not in model:
                return tok
            val = model[tok].get("value")
            if val is None:
                return tok
            used.append(tok)
            # Fusion reports lengths in centimetres; parameters here are written in mm.
            unit = (model[tok].get("unit") or "").strip()
            return "({} {})".format(round(val * (10.0 if unit in CM_UNITS else 1.0), 9),
                                    "mm" if unit in CM_UNITS else unit).rstrip() \
                if unit else "({})".format(round(val, 9))

        return re.sub(r"\b[A-Za-z_]\w*\b", sub, expression), used

    for p in order_parameters(doc.get("parameters", [])):
        expression, used = resolve(p["expression"])
        prm = {"name": p["name"], "expression": expression}
        if p.get("unit"):
            prm["unit"] = p["unit"]
        if (p.get("unit") or "").lower() == "text":
            prm.update(unit="text", expression=p["expression"].strip().strip("'\""))
        if p.get("comment"):
            prm["comment"] = p["comment"]
        if used:
            substituted[p["name"]] = used
        cmds.append({"command": "parameters.add", "params": prm})

    seen_bodies = set()
    for step in doc.get("timeline", []):
        kind = step.get("entity") or "unknown"
        rec = {"index": step.get("index"), "name": step.get("name"), "entity": kind}
        after = step.get("bodies_after") or []
        ctx["new_bodies"] = [b for b in after
                             if b.get("bbox") and b.get("name") not in seen_bodies]
        seen_bodies.update(b.get("name") for b in after)

        if step.get("suppressed"):
            rec.update(status="skipped", reason="suppressed in Fusion")
            steps.append(rec)
            continue

        handler = HANDLERS.get(kind)
        if handler is None:
            rec.update(status="untranslated", reason="no mapping for {} yet".format(kind))
            steps.append(rec)
            continue

        mark = len(cmds)
        try:
            detail = handler(step, cmds, ctx) or {}
            rec.update(status="translated", commands=len(cmds) - mark, **detail)
            spans.append((rec, mark, len(cmds)))
        except Skip as e:
            del cmds[mark:]  # never leave half a feature behind
            rec.update(status="untranslated", reason=str(e))
        except Exception as e:
            del cmds[mark:]
            rec.update(status="error", reason="{}: {}".format(type(e).__name__, e))
        steps.append(rec)

    cmds, spans = resolve_texts(cli, cmds, spans)
    if cli:
        cmds = resolve_profiles(cli, cmds, spans, ctx)
    else:
        plain_profiles(cmds)
    done = sum(1 for s in steps if s["status"] == "translated")
    report = {
        "design": doc.get("name"),
        "path": doc.get("path"),
        "units": doc.get("units"),
        "parameters": len(doc.get("parameters", [])),
        "steps_total": len(steps),
        "steps_translated": done,
        "coverage": round(done / len(steps), 4) if steps else 0.0,
        "commands": len(cmds),
        "substituted_model_params": substituted,
        "steps": steps,
    }
    return {"commands": cmds}, report


def verify(cli, script_path):
    """Build the translated script and report what SolidCraft actually made of it."""
    # The CLI runs from its own directory, so the script must be addressed absolutely.
    script_path = os.path.abspath(script_path)
    try:
        p = subprocess.run([cli, "eval", script_path], capture_output=True, text=True,
                           timeout=300, cwd=os.path.dirname(cli) or None)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "timeout"}
    txt = (p.stdout or "").strip()
    if not txt.startswith("{"):
        err = (p.stderr or p.stdout or "no output").strip().splitlines()
        return {"ok": False, "error": (err[0] if err else "no output")[:300]}
    d = json.loads(txt)
    t = d.get("total") or {}
    # Getting measurements back at all means every command ran: a failing step makes the CLI
    # report the error instead. Zero bodies is a legitimate result -- plenty of real designs are
    # sketch-only references with no solid in them -- so it is reported, not treated as failure.
    return {"ok": True, "bodies": d.get("body_count") or 0,
            "solids": bool(d.get("body_count")),
            "volume_mm3": t.get("volume_mm3"), "area_mm2": t.get("area_mm2"),
            "faces": t.get("faces")}


def fusion_volumes(export_dir):
    """Fusion's own volume per design, from the export manifest.

    Building without error only proves a script ran; it says nothing about whether the result is
    the part you started with. A rebuilt timeline and the STEP export of the same design should
    agree on how much material there is, and that is the only check here that can actually catch
    a translation that is quietly wrong -- a missed cut, a fillet on the wrong edge, an extrude
    that went the other way.
    """
    manifest = os.path.join(export_dir, "manifest.json")
    if not os.path.exists(manifest):
        return {}
    out = {}
    try:
        with open(manifest, encoding="utf-8") as fh:
            for r in json.load(fh).get("designs", []):
                m = r.get("measure") or {}
                if m.get("volume_mm3") and r.get("step"):
                    stem = os.path.splitext(r["step"].replace("\\", "/"))[0]
                    out[stem.lower()] = m["volume_mm3"]
    except Exception:
        return {}
    return out


# Volume on curved faces is measured from a tessellation; a plain cylinder reads 1.1e-4 under
# analytic, so this sits above that floor and far below anything a real mistranslation costs.
REBUILD_TOL = 1e-3


def compare_to_fusion(report, rel_stem, volumes):
    """Judge a rebuilt design against Fusion's measurement of the original."""
    want = volumes.get(rel_stem.lower())
    v = report.get("verify") or {}
    if want is None or not v.get("ok") or not v.get("volume_mm3"):
        return
    got = v["volume_mm3"]
    drift = abs(got - want) / want if want else None
    report["fusion_volume_mm3"] = want
    report["volume_drift"] = drift
    if drift is not None and drift <= REBUILD_TOL:
        # Only a design whose every step translated can be called a faithful rebuild; a partial
        # one matching by luck is still partial.
        report["fidelity"] = ("exact" if report["coverage"] >= 1.0 else "partial-but-matching")
    else:
        report["fidelity"] = "volume-mismatch"


def one(path, out_path, cli, do_verify, with_constraints=False):
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    script, report = translate(doc, with_constraints, cli if os.path.exists(cli) else None)

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(script, fh, indent=2)
    with open(os.path.splitext(out_path)[0] + ".coverage.json", "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)

    if do_verify:
        report["verify"] = verify(cli, out_path)
        with open(os.path.splitext(out_path)[0] + ".coverage.json", "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2)
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input", help=".timeline.json file, or a folder with --all")
    ap.add_argument("-o", "--out", default=None)
    ap.add_argument("--all", action="store_true", help="translate every timeline under a folder")
    ap.add_argument("--outdir", default=os.path.join(HOME, "cad", "rebuilt"))
    ap.add_argument("--verify", action="store_true", help="build each script and measure it")
    ap.add_argument("--cli", default=DEFAULT_CLI)
    ap.add_argument("--constraints", action="store_true",
                    help="also re-apply sketch constraints and dimensions "
                         "(parametric sketches, but an over-constrained one fails "
                         "the whole script)")
    ap.add_argument("--against", default=os.path.join(HOME, "cad", "fusion-export"),
                    help="export tree whose manifest holds Fusion's own volumes")
    args = ap.parse_args()

    if args.verify and not os.path.exists(args.cli):
        sys.exit("solidcraft-cli not found at {}".format(args.cli))

    if args.all:
        root = os.path.abspath(os.path.expanduser(args.input))
        files = []
        for dp, _d, names in os.walk(root):
            for n in names:
                if n.endswith(".timeline.json"):
                    files.append(os.path.join(dp, n))
        if not files:
            sys.exit(
                "no .timeline.json files under {}\n\n"
                "{}\n"
                "Run the ExtractTimeline script inside Fusion first:\n"
                "  Utilities > ADD-INS > Scripts and Add-Ins > ExtractTimeline > Run\n"
                "It writes one .timeline.json per design to ~/cad/fusion-timeline.".format(
                    root,
                    "That folder does not exist yet." if not os.path.isdir(root)
                    else "That folder exists but is empty.",
                )
            )
        files.sort()

        volumes = fusion_volumes(args.against) if args.verify else {}
        if args.verify:
            print("{} designs have a Fusion volume to check against\n".format(len(volumes))
                  if volumes else
                  "no export manifest at {} -- builds will be checked for success only,\n"
                  "not for correctness. Run ExportAllDesigns in Fusion to enable that.\n"
                  .format(args.against))

        reports = []
        for f in files:
            rel = os.path.relpath(f, root).replace("\\", "/")
            stem = rel[: -len(".timeline.json")]
            out_path = os.path.join(args.outdir, stem + ".json")
            try:
                r = one(f, out_path, args.cli, args.verify, args.constraints)
                # The document's own "path" is its folder, so two designs in one folder share it.
                # Carry the full stem as well, which is what identifies a design everywhere else
                # (the export manifest, the rebuilt scripts, this report).
                r["stem"] = stem
            except Exception as e:
                print("FAIL {} - {}".format(rel, e))
                continue
            if args.verify and volumes:
                compare_to_fusion(r, stem, volumes)
            reports.append(r)
            v = r.get("verify") or {}
            vs = ""
            if args.verify:
                if not v.get("ok"):
                    vs = " | BUILD FAILED"
                elif r.get("fidelity") == "exact":
                    vs = " | MATCHES FUSION"
                elif r.get("fidelity") == "partial-but-matching":
                    vs = " | volume matches (partial)"
                elif r.get("fidelity") == "volume-mismatch":
                    vs = " | VOLUME OFF {:.2%}".format(r.get("volume_drift") or 0)
                else:
                    vs = " | built {} bodies".format(v.get("bodies"))
            print("{:>5.0%}  {:>3}/{:<3} steps  {}{}".format(
                r["coverage"], r["steps_translated"], r["steps_total"], stem[:48], vs))

        os.makedirs(args.outdir, exist_ok=True)
        with open(os.path.join(args.outdir, "rebuild-report.json"), "w", encoding="utf-8") as fh:
            json.dump({"designs": reports}, fh, indent=2)

        tot = sum(r["steps_total"] for r in reports)
        got = sum(r["steps_translated"] for r in reports)
        print("\n{} designs, {}/{} timeline steps translated ({:.0%})".format(
            len(reports), got, tot, (got / tot) if tot else 0))

        checked = [r for r in reports if r.get("fidelity")]
        if checked:
            exact = sum(1 for r in checked if r["fidelity"] == "exact")
            part = sum(1 for r in checked if r["fidelity"] == "partial-but-matching")
            off = sum(1 for r in checked if r["fidelity"] == "volume-mismatch")
            print("\nchecked against Fusion's own volumes: {} faithful, {} matching but "
                  "partial, {} wrong".format(exact, part, off))

        missing = {}
        for r in reports:
            for s in r["steps"]:
                if s["status"] != "translated":
                    missing[s["entity"]] = missing.get(s["entity"], 0) + 1
        if missing:
            print("\nmost common untranslated steps:")
            for k, v in sorted(missing.items(), key=lambda kv: -kv[1])[:12]:
                print("  {:<34} {}".format(k, v))
        print("\nreport: {}".format(os.path.join(args.outdir, "rebuild-report.json")))
        return 0

    out_path = args.out or os.path.splitext(os.path.splitext(args.input)[0])[0] + ".json"
    r = one(args.input, out_path, args.cli, args.verify, args.constraints)
    print("{}: {}/{} steps translated ({:.0%}), {} commands".format(
        r["design"], r["steps_translated"], r["steps_total"], r["coverage"], r["commands"]))
    for s in r["steps"]:
        if s["status"] != "translated":
            print("  {} #{} {} - {}".format(s["status"], s["index"], s["entity"],
                                            s.get("reason", "")[:90]))
    for s in r["steps"]:
        if s.get("text_approximated"):
            print("  WARNING #{} text approximated - {}".format(
                s["index"], "; ".join(s["text_approximated"])))
    if args.verify:
        print("verify:", json.dumps(r.get("verify")))
    print("script: {}".format(out_path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
