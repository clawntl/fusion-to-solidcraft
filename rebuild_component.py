"""Rebuild ONE Fusion component as a SolidCraft part, checking each step against Fusion.

Reads a schema-18 timeline (ExtractTimeline with EXTRA_CAPTURE and BODY_STATE_EACH_STEP), takes
the steps that belong to one component, and builds them in that component's own space. After
every feature the partial script is run in solidcraft-cli and its bodies are matched to the
bodies Fusion had after the same step (volume and centre of mass); SolidCraft's bodies are then
renamed to Fusion's names, so later steps can name bodies the way Fusion did. Where a step's
inputs were not recorded (combine targets and tools, split tools) the candidates are tried in turn
and the one that reproduces Fusion's bodies is kept.

usage: rebuild_component.py <timeline.json> <component> <out.json> [--report report.json] [--upto N]
"""
import argparse
import copy
import itertools
import json
import math
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import timeline_to_solidcraft as t2sc  # noqa: E402  (sketches, extrudes, fillets, chamfers)

CLI = t2sc.DEFAULT_CLI
WORK = tempfile.mkdtemp(prefix="rebuild_component_")
VOL_TOL = 0.002      # relative volume difference accepted per body
POS_TOL = 0.05       # mm, centre of mass
SKIP_KINDS = {"Occurrence", "Snapshot", "AsBuiltJoint", "Joint", "AssemblyConstraint", None,
              "ConstructionPlane", "ConstructionAxis", "ConstructionPoint"}


# --------------------------------------------------------------------------- running

BOX_TOL = 0.2


def run(cmds, extra_tail=()):
    """Run a script; returns (ok, results list or error text)."""
    path = os.path.join(WORK, "s.json")
    out = os.path.join(WORK, "s.out.json")
    json.dump({"commands": list(cmds) + list(extra_tail)}, open(path, "w", encoding="utf-8"))
    if os.path.exists(out):
        os.remove(out)
    p = subprocess.run([CLI, "run", path, "--results", "--quiet", "--json-out", out],
                       capture_output=True, text=True, timeout=1800)
    if p.returncode != 0:
        return False, ((p.stderr or "") + (p.stdout or "")).strip()[-600:]
    r = json.load(open(out, encoding="utf-8"))
    return True, (r["results"] if isinstance(r, dict) else r)


def measure_all(cmds):
    ok, r = run(cmds, [{"command": "inspect.measure", "params": {}}])
    return (True, [b["name"] for b in r[-1].get("bodies", [])]) if ok else (False, r)


def measure(cmds):
    ok, r = run(cmds, [{"command": "inspect.measure", "params": {}}])
    if not ok:
        return False, r
    return True, [{"name": b["name"], "volume_mm3": b.get("volume_mm3") or 0.0,
                   "centroid": b.get("center_of_mass"), "bbox": b.get("bbox")}
                  for b in r[-1].get("bodies", [])]


# --------------------------------------------------------------------------- matching

def prev_of(bodies):
    return {b["name"]: b for b in bodies}


def _box(b):
    if isinstance(b, dict):
        lo, hi = b.get("min"), b.get("max")
        if isinstance(lo, dict):
            lo, hi = [lo["x"], lo["y"], lo["z"]], [hi["x"], hi["y"], hi["z"]]
        return [lo, hi] if lo and hi else None
    return b


def body_cost(a, b):
    va, vb = a.get("volume_mm3") or 0.0, b.get("volume_mm3") or 0.0
    dv = abs(va - vb) / max(abs(vb), 1e-6)
    ca, cb = a.get("centroid"), b.get("centroid")
    dc = math.dist(ca, cb) if ca and cb else 0.0
    ba, bb = _box(a.get("bbox")), _box(b.get("bbox"))
    if ba and bb and len(ba) == 2 and len(bb) == 2:
        # boxes only count when clearly apart (SolidCraft's may be a little loose)
        db = max(abs(ba[k][i] - bb[k][i]) for k in (0, 1) for i in range(3))
        if db > BOX_TOL:
            dc = max(dc, db)
    return dv, dc


FOREIGN = set()   # bodies of other components present in the script (not matched)


def is_foreign(n):
    return n in FOREIGN or any(n.startswith(f + " (") for f in FOREIGN)


def match(sc, fu):
    """Greedy best pairs SolidCraft body -> Fusion body. Returns (pairs, score, worst)."""
    sc = [b for b in sc if not is_foreign(b["name"])]
    pairs, used_s, used_f = [], set(), set()
    cand = []
    for i, a in enumerate(sc):
        for j, b in enumerate(fu):
            dv, dc = body_cost(a, b)
            cand.append((dv + dc / 10.0, dv, dc, i, j))
    cand.sort()
    for c, dv, dc, i, j in cand:
        if i in used_s or j in used_f:
            continue
        used_s.add(i)
        used_f.add(j)
        pairs.append((sc[i]["name"], fu[j]["name"], dv, dc))
    unmatched = (len(sc) - len(used_s)) + (len(fu) - len(used_f))
    worst_v = max([p[2] for p in pairs] or [0.0])
    worst_c = max([p[3] for p in pairs] or [0.0])
    score = unmatched * 10.0 + sum(p[2] + p[3] / 10.0 for p in pairs)
    good = unmatched == 0 and worst_v <= VOL_TOL and worst_c <= POS_TOL
    return pairs, score, good, (unmatched, worst_v, worst_c)


def renames(pairs):
    """body.rename steps that give every SolidCraft body its Fusion name (via temporary names)."""
    out, todo = [], [(s, f) for s, f, _, _ in pairs if s != f]
    for k, (s, f) in enumerate(todo):
        out.append({"command": "body.rename", "params": {"body": s, "name": "__tmp%d" % k}})
    for k, (s, f) in enumerate(todo):
        out.append({"command": "body.rename", "params": {"body": "__tmp%d" % k, "name": f}})
    return out


# --------------------------------------------------------------------------- geometry helpers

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
    raise t2sc.Skip("axis not usable: {}".format(json.dumps(ag)[:200]))


def plane_param(g):
    if not g:
        return None
    if g.get("origin") and g.get("normal"):
        return {"origin": g["origin"], "normal": g["normal"]}
    return None


# --------------------------------------------------------------------------- the builder

class Builder:
    def __init__(self, doc, comp):
        self.doc = doc
        self.comp = comp
        self.cmds = []
        self.ctx = {"sketches": set(), "constraints": False, "profiles": {}, "sketch_prefix": comp + " "}
        self.bodies = []          # Fusion bodies after the last step (names = SolidCraft's)
        self.report = []

    # profiles -------------------------------------------------------------
    def probe_sketch(self, name):
        ok, r = run(self.cmds, [{"command": "sketch.inspect", "params": {"sketch": name}}])
        if not ok:
            raise t2sc.Skip("sketch probe failed: " + r[-200:])
        x = r[-1]
        if x.get("id") is not None:
            self.sketch_ids[name] = x["id"]
        frame = x.get("world_plane") or x.get("plane")
        self.ctx["profiles"][name] = [dict(p, world=frame_point(frame, p["centroid_sketch"]))
                                      for p in x.get("profiles") or []]

    def resolve(self, params):
        try:
            return self._resolve(params)
        except t2sc.Skip as first:
            sk = {p["_fusion"]["sketch"] for p in params.get("profiles") or [] if isinstance(p, dict) and "_fusion" in p}
            names = {self.ctx.get("sketch_names", {}).get(x, x) for x in sk}
            for nm in names:
                alts = (self.ctx.get("arc_alts") or {}).get(nm) or []
                if not alts or nm not in self.sketch_start:
                    continue
                at = [self.sketch_start[nm] + k for k in alts[:4]]
                orig = [copy.deepcopy(self.cmds[i]) for i in at]
                for mask in range(1, 1 << len(at)):
                    for j, i in enumerate(at):
                        c = copy.deepcopy(orig[j])
                        if mask >> j & 1:
                            c["params"]["start"], c["params"]["end"] = c["params"]["end"], c["params"]["start"]
                        self.cmds[i] = c
                    self.probe_sketch(nm)
                    try:
                        return self._resolve(params)
                    except t2sc.Skip:
                        pass
                for j, i in enumerate(at):
                    self.cmds[i] = orig[j]
                self.probe_sketch(nm)
            raise first

    def _resolve(self, params):
        prof = params.get("profiles")
        if not (isinstance(prof, list) and prof and isinstance(prof[0], dict) and "_fusion" in prof[0]):
            return params
        picks = []
        for p in prof:
            f = p["_fusion"]
            cands = self.ctx["profiles"].get(f["sketch"]) or []
            area, cen = f.get("area"), f.get("centroid")
            same = [q for q in cands if area and abs(q["area_mm2"] - area) <= max(0.02, 0.005 * area)]
            if not same:
                raise t2sc.Skip("profile of area {} not found in {} (have {})".format(
                    area, f["sketch"], [round(q["area_mm2"], 3) for q in cands]))
            # Fusion's areaProperties().centroid is in SKETCH space (recorded as "centroid_model").
            best = min(same, key=lambda q: math.dist(q["centroid_sketch"], cen[:2]) if cen else 0)
            if best["index"] not in picks:
                picks.append(best["index"])
        params["profiles"] = picks
        params["exact_regions"] = True
        return params

    # candidates per step ---------------------------------------------------
    def candidates(self, step):
        kind = step.get("entity")
        name = step.get("name")
        prev = {b["name"]: b for b in self.bodies}
        after = {b["name"]: b for b in (step.get("bodies_after") or [])} if isinstance(step.get("bodies_after"), list) else None
        new_names = [n for n in (after or {}) if n not in prev]

        if kind == "Sketch":
            out = []
            t2sc.emit_sketch(step, out, self.ctx)
            n = {"sketch.line": "l", "sketch.arc.center_point": "a", "sketch.circle.center": "c"}
            seq, ids = {}, []
            for c in out:
                pre = n.get(c["command"])
                if pre:
                    seq[pre] = seq.get(pre, 0) + 1
                    if not c["params"].get("construction"):
                        ids.append(pre + str(seq[pre]))
            self.sketch_curves[out[0]["params"]["name"]] = ids
            return [out]

        if kind == "ExtrudeFeature" and not step.get("profiles") and any(
                u.get("type") == "PathEntity" for u in step.get("profiles_unmapped") or []):
            return self.surface_extrude(step, new_names)

        if kind in ("ExtrudeFeature", "RevolveFeature"):
            out = []
            if kind == "ExtrudeFeature":
                try:
                    t2sc.emit_extrude(step, out, self.ctx)
                except t2sc.Skip:
                    if not step.get("to_point_missing"):
                        raise
                    st = dict(step, distance={"expression": "1 mm", "value_mm": 1.0})
                    st.pop("to_point_missing", None)
                    t2sc.emit_extrude(st, out, self.ctx)
                    out[-1]["params"]["_box_distance"] = True
                p = out[-1]["params"]
            else:
                try:
                    ax = axis_param(step, self.ctx)
                except t2sc.Skip:
                    ax = None
                p = {"axis": ax or {"origin": [0, 0, 0], "dir": [0, 1, 0]},
                     "angle": t2sc.expr(step.get("angle"), "360 deg"),
                     "profiles": t2sc.profiles_param(step, self.ctx),
                     "operation": t2sc.op_of(step)}
                sk = {(x.get("_fusion") or {}).get("sketch") for x in p["profiles"]} if isinstance(p["profiles"], list) else set()
                if len(sk) == 1 and None not in sk:
                    p["sketch"] = sk.pop()
                if str(step.get("extent_type")) == "2" or step.get("is_symmetric") in (True, "True"):
                    p["direction"] = "symmetric"
                out.append({"command": "solid.revolve", "params": p})
            p["name"] = name
            if kind == "ExtrudeFeature" and not step.get("profiles"):
                cands = self.profileless(step, out, new_names) + self.face_extrudes(step, out, prev, new_names)
                return self.with_participants(step, cands, prev)
            self.resolve(p)
            if p.get("operation") == "new" and len(new_names) == 1:
                p["body_name"] = new_names[0]
            outs = [out]
            if kind == "ExtrudeFeature" and p.pop("_box_distance", False):
                outs = self.box_distance(step, out, after, prev)
            elif kind == "ExtrudeFeature":
                outs += self.extrude_variants(step, out)
            if kind == "RevolveFeature" and ax is None:
                # axis not recorded: the origin axes, Y first
                for d in ([1, 0, 0], [0, 0, 1]):
                    o2 = copy.deepcopy(out)
                    o2[-1]["params"]["axis"] = {"origin": [0, 0, 0], "dir": d}
                    outs.append(o2)
            return [c for o in outs for c in self.with_participants(step, [o], prev)]

        if kind == "FilletFeature":
            out = []
            t2sc.emit_fillet(step, out, self.ctx)
            return self.edge_feature(step, out, name, prev)

        if kind == "ChamferFeature":
            out = []
            t2sc.emit_chamfer(step, out, self.ctx)
            return self.edge_feature(step, out, name, prev)

        if kind == "OffsetFacesFeature":
            out = []
            t2sc.emit_offset_faces(step, out, self.ctx)
            out[-1]["params"]["name"] = name
            return [out]

        if kind == "CombineFeature":
            op = {0: "join", 1: "cut", 2: "intersect"}.get(step.get("combine_operation"), "join")
            keep = bool(step.get("keep_tools"))
            tb = (step.get("target_body") or {}).get("name")
            tools = [t.get("name") for t in (step.get("tool_bodies") or []) if t.get("name")]
            if tb and tools:
                pairs = [(tb, tools)]
            else:
                consumed = [n for n in prev if after is not None and n not in after]
                survivors = [n for n in prev if after is None or n in after]
                changed = [n for n in survivors if after and abs(after[n]["volume_mm3"] - prev[n]["volume_mm3"]) > 1e-3]
                pairs = []
                if not keep and consumed:
                    for t in changed + [s for s in survivors if s not in changed]:
                        pairs.append((t, consumed))
                else:
                    targets = changed or survivors
                    for t in targets:
                        others = [s for s in prev if s != t] + sorted(FOREIGN)
                        # most recently created first: the usual tool
                        for o in reversed(others):
                            pairs.append((t, [o]))
            return [[{"command": "solid.combine", "params": {
                "target": t, "tools": tl, "operation": op, "keep_tools": keep, "name": name}}]
                for t, tl in pairs]

        if kind == "SplitBodyFeature":
            res = step.get("result_bodies") or []
            targets = [r.get("name") for r in (step.get("split_bodies") or []) if r.get("name")] or \
                      [n for n in res if n in prev] or list(prev)
            tool = step.get("splitting_tool") or {}
            pt = tool.get("point") or (step.get("face_points") or [None])[0]
            tools = []
            if plane_param(tool):
                tools.append({"plane": plane_param(tool)})
            for cp in self.planes.values():
                if pt is None or abs(sum((pt[i] - cp["origin"][i]) * cp["normal"][i] for i in range(3))) < 1e-4:
                    tools.append({"plane": cp})
            if pt:
                if FOREIGN:
                    okm, allb = measure_all(self.cmds)
                    for b in (allb if okm else sorted(FOREIGN)):
                        if is_foreign(b):
                            tools.append({"tool": {"body": b, "point": pt}})
                for b in prev:
                    tools.append({"tool": {"body": b, "point": pt}})
                for n in ([1, 0, 0], [0, 1, 0], [0, 0, 1]):
                    tools.append({"plane": {"origin": pt, "normal": n}})
            if not plane_param(tool) and not pt:
                # tool not recorded: origin planes, other bodies, recent sketches' curves
                tools += [{"plane": n} for n in ("XY", "XZ", "YZ")]
                for sk in list(self.sketch_curves)[::-1][:3]:
                    ids = self.sketch_curves[sk]
                    sid = self.sketch_ids.get(sk)
                    if sid is None:
                        continue
                    for cid in ids:
                        tools.append({"sketch": sid, "curves": [cid]} if not cid.startswith("l")
                                     else {"sketch": sid, "line": cid})
                    if len(ids) > 1:
                        tools.append({"sketch": sid, "curves": ids})
                for b in prev:
                    tools.append({"tool_bodies": [b]})
                # faces of the other bodies, extended (planar first)
                others = [b for b in prev if b not in targets]
                ok, r = run(self.cmds, [{"command": "model.faces", "params": {"body": b}} for b in others])
                if ok:
                    got = r[-len(others):] if others else []
                    fl = []
                    for b, x in zip(others, got):
                        for f in (x.get("faces") or [])[:40]:
                            if f.get("point"):
                                fl.append((f.get("surface_type") != "plane", b, f["point"]))
                    fl.sort(key=lambda t: t[0])
                    seenp = set()
                    for _, b, ptf in fl:
                        tools.append({"tool": {"body": b, "point": ptf}})
            cands = []
            if len(targets) > 1:
                # one Fusion split often cuts several bodies with the same tool
                for t in tools:
                    if t.get("tool_bodies") or (t.get("tool") or {}).get("body") in targets:
                        continue
                    seq = []
                    for j, body in enumerate(targets):
                        p = {"body": body, "name": name if j == 0 else "%s.%d" % (name, j)}
                        p.update(t)
                        seq.append({"command": "solid.split_body", "params": p})
                    cands.append(seq)
            for body in targets:
                for t in tools:
                    if t.get("tool_bodies") == [body] or (t.get("tool") or {}).get("body") == body:
                        continue
                    p = {"body": body, "name": name}
                    p.update(t)
                    cands.append([{"command": "solid.split_body", "params": p}])
            return cands

        if kind == "RemoveFeature":
            r = (step.get("removed") or {}).get("name")
            gone = [r] if r else [n for n in prev if after is not None and n not in after]
            if not gone:
                raise t2sc.Skip("nothing to remove")
            return [[{"command": "solid.remove", "params": {"bodies": gone, "name": name}}]]

        if kind == "MirrorFeature":
            return self.pattern_like(step, prev, after, mirror=True)

        if kind == "CircularPatternFeature":
            return self.pattern_like(step, prev, after, mirror=False)

        if kind == "MoveFeature":
            ins = [r.get("name") for r in (step.get("inputs") or []) if r.get("kind") == "BRepBody"] or                   [n for n in (step.get("result_bodies") or []) if n in prev]
            T = step.get("transform")
            if not (ins and T):
                raise t2sc.Skip("move without bodies or transform")
            m = [T[0], T[1], T[2], T[3] * 10.0, T[4], T[5], T[6], T[7] * 10.0,
                 T[8], T[9], T[10], T[11] * 10.0, 0, 0, 0, 1]
            return [[{"command": "solid.move", "params": {"bodies": ins, "matrix": m, "name": name}}]]

        raise t2sc.Skip("no mapping for {}".format(kind))

    def sketch_frame(self, step):
        for pr in step.get("profiles") or []:
            f = (self.ctx.get("frames") or {}).get(pr.get("sketch"))
            if f:
                return f
        return None

    def box_distance(self, step, out, after, prev):
        """A To-object extrude whose target Fusion did not hand over: read the length off the
        bodies it made or changed, along the sketch normal, both ways and both sides."""
        fr = self.sketch_frame(step)
        if not fr or not after:
            raise t2sc.Skip("to-object extrude without target or sketch frame")
        x, y = fr["x_dir"], fr["y_dir"]
        n = [x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]]
        s0 = sum(fr["origin"][i] * n[i] for i in range(3))
        dists = set()
        for nm in (step.get("result_bodies") or list(after)):
            b = after.get(nm)
            if not b or not b.get("bbox"):
                continue
            lo, hi = b["bbox"]
            proj = [sum(c[i] * n[i] for i in range(3)) for c in
                    ([a, bq, cq] for a in (lo[0], hi[0]) for bq in (lo[1], hi[1]) for cq in (lo[2], hi[2]))]
            for v in (min(proj), max(proj)):
                if abs(v - s0) > 1e-6:
                    dists.add(round(v - s0, 6))
        outs = []
        for dv in sorted(dists, key=abs, reverse=True):
            c = copy.deepcopy(out)
            c[-1]["params"]["distance"] = "%.6f mm" % abs(dv)
            if dv < 0:
                c[-1]["params"]["direction"] = "negative"
            outs.append(c)
        if not outs:
            raise t2sc.Skip("to-object extrude: no length to read")
        return outs

    def extrude_variants(self, step, out):
        """Other readings of an extrude's extent where Fusion's record is incomplete or
        SolidCraft's kernel refuses the literal one."""
        p = out[-1]["params"]
        fr = self.sketch_frame(step)
        res = []
        n = o = None
        if fr:
            x, y = fr["x_dir"], fr["y_dir"]
            n = [x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]]
            o = fr["origin"]
        two = step.get("two_sided") or str(step.get("extent_type")) == "1"
        if two and "distance2" not in p and "to2" not in p:
            if step.get("to_point_two"):
                res.append({"to2": step["to_point_two"]})
            if isinstance(p.get("to"), list) and n:
                t = p["to"]
                dd = sum((t[i] - o[i]) * n[i] for i in range(3))
                res.append({"to2": [t[i] - 2 * dd * n[i] for i in range(3)]})
            if p.get("distance"):
                res.append({"distance2": p["distance"]})
        if p.get("direction") == "symmetric":
            res.append({"convention": "legacy_per_side"})
        if isinstance(p.get("to"), list):
            res.append({"extend_to_face": True})
            if n:
                t = p["to"]
                dd = sum((t[i] - o[i]) * n[i] for i in range(3))
                if abs(dd) > 1e-6:
                    v = {"distance": "%.6f mm" % abs(dd), "to": None}
                    if dd < 0:
                        v["direction"] = "negative"
                    res.append(v)
        outs = []
        for v in res:
            c = copy.deepcopy(out)
            for k, val in v.items():
                if val is None:
                    c[-1]["params"].pop(k, None)
                else:
                    c[-1]["params"][k] = val
            outs.append(c)
        # a distance read the other way (sketches on faces flip their normal in Fusion)
        if p.get("distance") and "to" not in p and p.get("direction") != "symmetric":
            res2 = {"direction": "negative" if p.get("direction") != "negative" else "positive"}
            c = copy.deepcopy(out)
            c[-1]["params"].update(res2)
            outs.append(c)
        # a join the kernel refuses: make the new solid apart, then join it
        tgt = [b for b in (step.get("result_bodies") or [])]
        if p.get("operation") == "join" and len(tgt) == 1:
            for v in [{}] + res:
                c = copy.deepcopy(out)
                pp = c[-1]["params"]
                for k, val in v.items():
                    if val is None:
                        pp.pop(k, None)
                    else:
                        pp[k] = val
                pp.update(operation="new", body_name="__join_tmp")
                pp.pop("participants", None)
                c.append({"command": "solid.combine", "params": {
                    "target": tgt[0], "tools": ["__join_tmp"], "operation": "join",
                    "keep_tools": False, "name": "%s join" % p.get("name")}})
                outs.append(c)
        # a profile whose join the kernel refuses while its mirror twin joins fine: make the
        # twin's piece, mirror it across the sketch axis between them, and join that
        if p.get("operation") == "join" and isinstance(p.get("profiles"), list) and fr and len(tgt) == 1:
            profs = {q["index"]: q for q in self.ctx["profiles"].get(p.get("sketch"), [])}
            picks = [i for i in p["profiles"] if i in profs]
            for a in picks:
                for b in picks:
                    if a == b:
                        continue
                    ca, cb = profs[a]["centroid_sketch"], profs[b]["centroid_sketch"]
                    if abs(profs[a]["area_mm2"] - profs[b]["area_mm2"]) > 1e-3 * profs[a]["area_mm2"]:
                        continue
                    for ax in (0, 1):   # mirrored across the sketch's y axis (ax 0) or x axis (ax 1)
                        o_ax = 1 - ax
                        if abs(ca[ax] + cb[ax]) < 0.02 and abs(ca[o_ax] - cb[o_ax]) < 0.02 and abs(ca[ax]) > 0.1:
                            normal = fr["x_dir"] if ax == 0 else fr["y_dir"]
                            plane = {"origin": fr["origin"], "normal": normal}
                            seq = []
                            rest = [i for i in picks if i != a]
                            c0 = copy.deepcopy(out[-1])
                            c0["params"]["profiles"] = rest
                            seq.append(c0)
                            c1 = copy.deepcopy(out[-1])
                            c1["params"].update(profiles=[b], operation="new", body_name="__twin",
                                                name="%s twin" % p.get("name"))
                            c1["params"].pop("participants", None)
                            seq.append(c1)
                            seq.append({"command": "solid.mirror", "params": {
                                "bodies": ["__twin"], "plane": plane, "name": "%s mirror" % p.get("name")}})
                            seq.append({"command": "solid.combine", "params": {
                                "target": tgt[0], "tools": ["__twin (2)"], "operation": "join",
                                "keep_tools": False, "name": "%s join twin" % p.get("name")}})
                            seq.append({"command": "solid.remove", "params": {
                                "bodies": ["__twin"], "name": "%s tidy" % p.get("name")}})
                            outs.append(out[:-1] + seq)
        # a join the kernel refuses as one: each profile on its own, in turn
        if p.get("operation") in ("join", "cut") and isinstance(p.get("profiles"), list) and len(p["profiles"]) > 1:
            seq = []
            for k, pr in enumerate(p["profiles"]):
                c = copy.deepcopy(out[-1])
                c["params"]["profiles"] = [pr]
                if k:
                    c["params"]["name"] = "%s.%d" % (p.get("name"), k)
                seq.append(c)
            outs.append(out[:-1] + seq)
        return outs

    def face_extrudes(self, step, out, prev, new_names):
        """An extrude of a body face (Fusion gives no sketch profile): each planar face of the
        bodies it changed, both ways."""
        d = (step.get("distance") or {}).get("value_mm")
        if not d:
            return []
        bodies = [b for b in (step.get("result_bodies") or []) if b in prev] or list(prev)[:2]
        if not bodies:
            return []
        ok, r = run(self.cmds, [{"command": "model.faces", "params": {"body": b}} for b in bodies])
        if not ok:
            return []
        cands = []
        for b, x in zip(bodies, r[-len(bodies):]):
            for f in (x.get("faces") or [])[:60]:
                if f.get("surface_type") != "plane" or not f.get("point"):
                    continue
                for dirn in (None, "negative"):
                    c = copy.deepcopy(out)
                    pp = c[-1]["params"]
                    for k in ("profiles", "sketch", "exact_regions"):
                        pp.pop(k, None)
                    pp.update(face=f["point"], face_body=b, distance="%g mm" % abs(d))
                    if dirn:
                        pp["direction"] = dirn
                    cands.append(c)
        return cands

    def surface_extrude(self, step, new_names):
        """Fusion extruded sketch curves (a path), giving a surface body: try each curve of the
        latest sketches, both symmetric conventions."""
        dist = abs((step.get("distance") or {}).get("value_mm") or 0.0)
        if not dist:
            raise t2sc.Skip("surface extrude without a distance")
        sym = str(step.get("extent_type")) == "2" or "Symmetric" in str(step.get("extent_definition"))
        cands = []
        for sk in list(self.sketch_curves)[::-1][:2]:
            for cid in self.sketch_curves[sk]:
                for conv in (["legacy_per_side", "total_distance"] if sym else [None]):
                    p = {"sketch": sk, "curves": [cid], "distance": "%g mm" % dist, "name": step["name"]}
                    if sym:
                        p.update(direction="symmetric", convention=conv)
                    elif ((step.get("distance") or {}).get("value_mm") or 0) < 0:
                        p["direction"] = "negative"
                    if len(new_names) == 1:
                        p["body_name"] = new_names[0]
                    cands.append([{"command": "surface.extrude", "params": p}])
        if not cands:
            raise t2sc.Skip("surface extrude: no sketch curves to try")
        return cands

    def foreign_cuts(self, step):
        """Fusion lets a cut in one component reach the bodies of another (assembly context) and
        records it only in the cutting component. When this component's bodies changed with no
        feature of its own, replay the other components' cuts since its last step onto them,
        keeping those that bring each body toward Fusion's volume."""
        fu = step["bodies_after"]
        prevv = {b["name"]: b["volume_mm3"] for b in self.bodies}
        target = {b["name"]: b["volume_mm3"] for b in fu}
        if set(prevv) != set(target) or all(abs(prevv[n] - target[n]) <= 1e-3 * max(1, target[n]) for n in target):
            return
        last = max((r["index"] for r in self.report[:-1]), default=-1)
        tl = self.doc["timeline"]
        feats = [t for t in tl if last < t["index"] < step["index"] and t.get("component") not in (None, self.comp)
                 and t.get("entity") in ("ExtrudeFeature", "RevolveFeature") and str(t.get("operation")) == "1"]
        print("     body changed by another component: trying {} cuts".format(len(feats)), flush=True)
        changed = [n for n in target if abs(prevv[n] - target[n]) > 1e-3 * max(1, target[n])]
        kept = []
        ok, sc = measure(self.cmds)
        cur = {b["name"]: b["volume_mm3"] for b in sc} if ok else {}
        for f in feats:
            sname = (f.get("profiles") or [{}])[0].get("sketch")
            sks = [t for t in tl if t.get("component") == f.get("component") and t.get("entity") == "Sketch"
                   and t.get("name") == sname and t["index"] < f["index"]]
            if not sks:
                continue
            saved = (self.ctx, self.cmds)
            try:
                fctx = {"sketches": set(), "constraints": False, "profiles": {},
                        "sketch_prefix": "x%d " % f["index"], "sketch_seq": 0}
                skc = []
                t2sc.emit_sketch(sks[-1], skc, fctx)
                self.ctx = fctx
                self.cmds = saved[1] + kept + skc
                self.probe_sketch(skc[0]["params"]["name"])
                out = []
                t2sc.emit_extrude(f, out, fctx) if f["entity"] == "ExtrudeFeature" else None
                if not out:
                    continue
                pp = out[-1]["params"]
                self.resolve(pp)
                pp.update(participants=changed, name="%s (into %s)" % (f["name"], self.comp))
                pp.pop("body_name", None)
            except Exception as e:  # noqa: BLE001
                print("       skip", f["name"], str(e)[:80])
                continue
            finally:
                self.ctx, self.cmds = saved
            variants = [out]
            if pp.get("direction") == "symmetric":
                c2 = copy.deepcopy(out)
                c2[-1]["params"]["convention"] = "legacy_per_side"
                variants.append(c2)
            for v in variants:
                ok, sc = measure(self.cmds + kept + skc + v)
                if not ok:
                    continue
                nv = {b["name"]: b["volume_mm3"] for b in sc}
                better = all(nv.get(n, 0) >= target[n] * (1 - VOL_TOL) for n in changed) and                     sum(abs(nv.get(n, 0) - target[n]) for n in changed) < sum(abs(cur.get(n, 0) - target[n]) for n in changed) - 1e-3
                if better:
                    kept += skc + v
                    cur = nv
                    print("       applied", f.get("component"), f["name"], flush=True)
                    break
        if kept:
            self.cmds += kept

    def greedy_edges(self, step, cands, fu):
        """A blend the kernel refuses as a whole: add its edges one at a time (with and without a
        body, with and without tangent propagation), leaving out those it cannot make."""
        base = None
        for c in cands:
            if len(c) == 1 and c[0]["params"].get("edges"):
                base = c[0]
                break
        if base is None:
            return None
        kept, left = [], 0
        bodies = [None] + [b for b in (step.get("result_bodies") or [])]
        for k, e in enumerate(base["params"]["edges"]):
            done = False
            for b in bodies:
                for tc in (None, False):
                    c = copy.deepcopy(base)
                    c["params"]["edges"] = [e]
                    c["params"]["name"] = step["name"] if not kept else "%s.%d" % (step["name"], k)
                    if b:
                        c["params"]["body"] = b
                    if tc is False:
                        c["params"]["tangent_chain"] = False
                    ok, _ = measure(self.cmds + kept + [c])
                    if ok:
                        kept.append(c)
                        done = True
                        break
                if done:
                    break
            if not done:
                left += 1
        if not kept:
            return None
        print("     ({} of {} edges left out of {})".format(left, len(base["params"]["edges"]), step["name"]), flush=True)
        ok, sc = measure(self.cmds + kept)
        pairs, score, good, info = match(sc, fu)
        return ("ok", kept, score, pairs, good, info, "edge-by-edge")

    def face_plus_profiles(self, step, cands, fu, prev):
        """A join whose profile edges lie on the body's own side faces can fail in the boolean
        (SMLib classification). Extrude the body's planar face in the sketch plane instead, plus
        any profiles that face does not cover (a hole it closes)."""
        base = None
        for c in cands:
            pp = c[-1]["params"]
            if c[-1]["command"] == "solid.extrude" and pp.get("sketch") and pp.get("distance") and pp.get("operation") == "join":
                base = c[-1]
                break
        if base is None:
            return None
        pp = base["params"]
        try:
            dist = float(str(pp["distance"]).split()[0])
        except ValueError:
            return None
        if pp.get("direction") == "negative":
            dist = -dist
        sc_cmd = next((c for c in self.cmds if c["command"] == "sketch.create" and c["params"].get("name") == pp["sketch"]), None)
        pl = (sc_cmd or {}).get("params", {}).get("plane")
        if not isinstance(pl, dict) or "x_dir" not in pl:
            return None
        o, xd, yd = pl["origin"], pl["x_dir"], pl["y_dir"]
        n = [xd[1] * yd[2] - xd[2] * yd[1], xd[2] * yd[0] - xd[0] * yd[2], xd[0] * yd[1] - xd[1] * yd[0]]
        bodies = pp.get("participants") or [b for b in (step.get("result_bodies") or []) if b in prev] or list(prev)[:2]
        ok, r = run(self.cmds, [{"command": "model.faces", "params": {"body": b}} for b in bodies])
        if not ok:
            return None
        faces = []
        for b, x in zip(bodies, r[-len(bodies):]):
            for f in x.get("faces") or []:
                p, fn = f.get("point"), f.get("plane_normal")
                if f.get("surface_type") != "plane" or not p or not fn:
                    continue
                if abs(sum((p[i] - o[i]) * n[i] for i in range(3))) < 1e-3 and abs(abs(sum(fn[i] * n[i] for i in range(3))) - 1) < 1e-6:
                    faces.append((b, p, sum(fn[i] * n[i] for i in range(3))))
        profs = list(pp.get("profiles") or [])
        subsets = [[]] + [[q] for q in profs] + [list(c) for r_ in range(2, len(profs)) for c in itertools.combinations(profs, r_)]
        best = None
        for b, p, dn in faces[:6]:
            fx = {"command": "solid.extrude", "params": {"face": p, "face_body": b, "distance": "%g mm" % abs(dist),
                                                         "operation": "join", "name": pp["name"]}}
            if dn * dist < 0:
                fx["params"]["direction"] = "negative"
            for sub in subsets[:16]:
                seq = [fx]
                if sub:
                    e = copy.deepcopy(base)
                    e["params"]["profiles"] = sub
                    e["params"]["name"] = pp["name"] + ".p"
                    seq.append(e)
                ok, sc = measure(self.cmds + seq)
                if not ok:
                    continue
                pairs, score, good, info = match(sc, fu)
                if best is None or score < best[2]:
                    best = ("ok", seq, score, pairs, good, info, "face+profiles")
                if good:
                    return best
        return best

    def multi_split(self, step, prev, fu):
        """One Fusion split cutting several bodies with several tools: chain single splits by
        construction planes (the unused, most recent first), each applied to whichever of the
        pieces it cuts, until the bodies match."""
        res = step.get("result_bodies") or []
        targets = [n for n in res if n in prev]
        if not targets:
            return None
        names = list(self.planes)[::-1]
        planes = [n for n in names if n not in self.used_planes] + [n for n in names if n in self.used_planes]
        combos = []
        for r in (1, 2, 3):
            combos += list(itertools.combinations(planes, r))
        need = len(fu) - len(prev)
        ok0, sc0 = measure(self.cmds)
        if not ok0:
            return None
        for combo in combos[:40]:
            cmds, pieces, sc = [], list(targets), None
            for pn in combo:
                for b in list(pieces):
                    trial = [{"command": "solid.split_body",
                              "params": {"body": b, "plane": self.planes[pn],
                                         "name": "%s.%d" % (step["name"], len(cmds))}}]
                    ok, got = measure(self.cmds + cmds + trial)
                    if not ok:
                        continue
                    before = {x["name"] for x in (sc or sc0)}
                    newn = [x["name"] for x in got if x["name"] not in before]
                    if not newn:
                        continue
                    cmds += trial
                    pieces += newn
                    sc = got
            if sc is None or len(sc) - len(prev) != need:
                continue
            pairs, score, good, info = match(sc, fu)
            if good:
                self.used_planes.update(combo)
                return ("ok", cmds, score, pairs, good, info, "multi:" + "+".join(combo))
        return None

    def with_participants(self, step, cands, prev):
        """Fusion limits a cut or join to its participant bodies; when they were not recorded the
        bodies the feature changed (result_bodies) are the same set. Try that first."""
        parts = [r.get("name") for r in (step.get("participants") or []) if r.get("name")] or                 [n for n in (step.get("result_bodies") or []) if n in prev]
        out = []
        for c in cands:
            pp = c[-1]["params"]
            if parts and pp.get("operation") in ("cut", "join", "intersect") and c[-1]["command"] != "solid.combine":
                alt = copy.deepcopy(c)
                alt[-1]["params"]["participants"] = parts
                out.append(alt)
            out.append(c)
        return out

    def edges_by_body(self, bodies, points):
        """Assign each edge point to the body with an edge nearest it (start-mid-end polyline)."""
        ok, r = run(self.cmds, [{"command": "model.edges", "params": {"body": b}} for b in bodies])
        if not ok:
            return None
        polys = []
        for b, x in zip(bodies, r[-len(bodies):]):
            for e in x.get("edges") or []:
                polys.append((b, [e["start"], e["mid"], e["end"]]))

        def seg_d(p, a, c):
            ab = [c[i] - a[i] for i in range(3)]
            L = sum(v * v for v in ab)
            t = 0.0 if L == 0 else max(0.0, min(1.0, sum((p[i] - a[i]) * ab[i] for i in range(3)) / L))
            return math.dist(p, [a[i] + t * ab[i] for i in range(3)])
        groups = {}
        for p in points:
            best = min(polys, key=lambda bp: min(seg_d(p, bp[1][0], bp[1][1]), seg_d(p, bp[1][1], bp[1][2])),
                       default=None)
            if best is None:
                return None
            groups.setdefault(best[0], []).append(p)
        return groups

    def edge_feature(self, step, out, name, prev):
        for c in out:
            c["params"]["name"] = name
        cands = [out]
        rb = [b for b in (step.get("result_bodies") or []) if b in prev]
        if len(rb) > 1:
            pts = [p for c in out for p in (c["params"].get("edges") or [])]
            groups = self.edges_by_body(rb, pts) if pts and all(isinstance(p, list) for p in pts) else None
            if groups and len(out) == 1:
                split = []
                for k, (b, ps) in enumerate(sorted(groups.items())):
                    c = copy.deepcopy(out[0])
                    c["params"].update(body=b, edges=ps,
                                       name=name if k == 0 else "%s (%s)" % (name, b))
                    split.append(c)
                cands.insert(0, split)
                # a body whose blend the kernel refuses (seams left by joins Fusion merges):
                # keep the others, try that one without tangent propagation, else leave it
                ok, _ = measure(self.cmds + split)
                if not ok:
                    kept = []
                    for c in split:
                        okc, _ = measure(self.cmds + kept + [c])
                        if not okc:
                            c = copy.deepcopy(c)
                            c["params"]["tangent_chain"] = False
                            okc, _ = measure(self.cmds + kept + [c])
                        if okc:
                            kept.append(c)
                        else:
                            print("     (fillet left out on {})".format(c["params"]["body"]), flush=True)
                    if kept:
                        kept[0]["params"]["name"] = name
                        cands.insert(0, kept)
        for b in (step.get("result_bodies") or []) + list(prev):
            c = copy.deepcopy(out)
            for x in c:
                x["params"]["body"] = b
            cands.append(c)
        return cands

    def profileless(self, step, out, new_names):
        """An extrude whose profile Fusion did not hand over (a face, usually): try the regions of
        the most recent sketches, whole and one by one, and let the body check choose."""
        cands = []
        names = list(self.ctx["profiles"].keys())[::-1][:4]
        for sk in names:
            n = len(self.ctx["profiles"][sk])
            opts = [list(range(n))] + [[i] for i in range(n)] if n > 1 else [[0]]
            for prof in opts:
                c = copy.deepcopy(out)
                pp = c[-1]["params"]
                pp.update(sketch=sk, profiles=prof, exact_regions=True)
                if pp.get("operation") == "new" and len(new_names) == 1:
                    pp["body_name"] = new_names[0]
                cands.append(c)
        if not cands:
            raise t2sc.Skip("no profile recorded and no sketch to try")
        return cands

    def pattern_like(self, step, prev, after, mirror):
        name = step.get("name")
        ins = step.get("inputs") or []
        kinds = {r.get("kind") for r in ins}
        if mirror:
            g = plane_param(step.get("mirror_plane"))
            planes = [g] if g else []
            if not g:
                # plane not recorded: construction planes, then mid-planes of the bodies' boxes
                planes += list(self.planes.values())
                for b in prev.values():
                    bb = b.get("bbox")
                    if bb:
                        c = [(bb[0][i] + bb[1][i]) / 2 for i in range(3)]
                        for n in ([0, 1, 0], [1, 0, 0], [0, 0, 1]):
                            planes.append({"origin": [round(v, 6) for v in c], "normal": n})
                        for k in (1, 0):
                            for i, n in enumerate(([1, 0, 0], [0, 1, 0], [0, 0, 1])):
                                o = [0.0, 0.0, 0.0]
                                o[i] = round(bb[k][i], 6)
                                planes.append({"origin": o, "normal": n})
                planes += ["XZ", "YZ", "XY"]
            uniq = []
            for q in planes:
                if q not in uniq:
                    uniq.append(q)
            bases = [dict({"plane": q, "name": name}, **({"combine": True} if step.get("is_combine") else {}))
                     for q in uniq]
        else:
            try:
                axes = [axis_param(step, self.ctx)]
            except t2sc.Skip:
                axes = [{"origin": [0, 0, 0], "dir": d} for d in ([0, 1, 0], [0, 0, 1], [1, 0, 0])]
            bases = [{"axis": ax, "name": name,
                      "count": t2sc.expr(step.get("quantity"), "2").replace(" mm", ""),
                      "angle": t2sc.expr(step.get("total_angle"), "360 deg")} for ax in axes]
        if not ins:
            res = step.get("result_bodies") or []
            src = [n for n in res if n in prev]
            if src and any(n not in prev for n in res):
                ins = [{"kind": "BRepBody", "name": n} for n in src]
            else:
                ins = [{"kind": "BRepFace", "body": n} for n in (src or list(prev)[:1])]
            kinds = {"(inferred)"}
        cands = []
        for base in bases:
            cands += self._pattern_cands(base, ins, mirror)
        if not cands:
            raise t2sc.Skip("no usable inputs: {}".format(sorted(k for k in kinds if k)))
        return cands

    def _pattern_cands(self, base, ins, mirror):
        cands = []
        bodies = [r["name"] for r in ins if r.get("kind") == "BRepBody" and r.get("name")]
        feats = [r["name"] for r in ins if r.get("kind", "").endswith("Feature") and r.get("name")]
        faces = [r for r in ins if r.get("kind") == "BRepFace"]
        if bodies:
            p = dict(base, bodies=bodies)
            cands.append([{"command": "solid.mirror" if mirror else "solid.pattern.circular", "params": p}])
            if not mirror:
                cands.append([{"command": "solid.pattern.circular", "params": dict(p, join=True)}])
        if feats:
            p = dict(base, features=feats)
            cands.append([{"command": "solid.mirror" if mirror else "solid.pattern.circular", "params": p}])
        if faces and not bodies and not feats:
            # Fusion patterned/mirrored faces of a body. SolidCraft patterns features or bodies:
            # try the features that made those faces (the latest features of the face's body),
            # then the whole body joined back.
            fb = {f.get("body") for f in faces if f.get("body")}
            recent = [r["name"] for r in self.report if r.get("status") == "ok"
                      and r.get("entity") not in ("Sketch",) and r.get("name")]
            for k in range(1, min(6, len(recent)) + 1):
                p = dict(base, features=recent[-k:])
                cands.append([{"command": "solid.mirror" if mirror else "solid.pattern.circular", "params": p}])
            for b in fb:
                p = dict(base, bodies=[b])
                if mirror:
                    p["combine"] = True
                else:
                    p["join"] = True
                cands.append([{"command": "solid.mirror" if mirror else "solid.pattern.circular", "params": p}])
        return cands

    # main loop --------------------------------------------------------------
    def build(self, upto=None, start=None, prefix=None, foreign=None):
        """Build this component's steps (index start..upto). With prefix, continue from those
        commands (another component's, or this builder's own earlier run); bodies there that
        are not this component's are `foreign`: usable as tools, never matched."""
        if prefix is None or not hasattr(self, "planes"):
            self.planes = {}
            self.sketch_curves = {}
            self.sketch_start = {}
            self.sketch_ids = {}
            self.used_planes = set()
        if prefix is None:
            # Parameters as the translator writes them (model parameters substituted).
            pcmds, _ = t2sc.translate({"parameters": self.doc.get("parameters", []),
                                       "model_parameters": self.doc.get("model_parameters", []),
                                       "timeline": []})
            self.cmds = [c for c in pcmds["commands"] if c["command"] == "parameters.add"]
        else:
            self.cmds = list(prefix)
        FOREIGN.clear()
        FOREIGN.update(foreign or ())
        steps = [s for s in self.doc["timeline"] if s.get("component") == self.comp
                 or (s.get("entity") == "ConstructionPlane" and s.get("component") in (None, self.comp))]
        for step in steps:
            if step.get("component") != self.comp:
                # a root-level construction plane: only kept for picking split/mirror planes
                if plane_param(step.get("plane")) and (upto is None or step["index"] <= upto):
                    self.planes[step["name"]] = plane_param(step["plane"])
                continue
            if upto is not None and step["index"] > upto:
                break
            if start is not None and step["index"] < start:
                continue
            kind = step.get("entity")
            rec = {"index": step["index"], "name": step.get("name"), "entity": kind}
            self.report.append(rec)
            if kind == "ConstructionPlane" and plane_param(step.get("plane")):
                self.planes[step["name"]] = plane_param(step["plane"])
            if step.get("suppressed"):
                rec["status"] = "suppressed"
                continue
            if kind in SKIP_KINDS:
                rec["status"] = "skipped"
                continue
            try:
                cands = self.candidates(step)
            except t2sc.Skip as e:
                rec.update(status="untranslated", reason=str(e))
                print("  !! {:>3} {:<20} {}".format(step["index"], step.get("name"), e), flush=True)
                continue
            if kind == "Sketch" and isinstance(step.get("bodies_after"), list) and self.bodies:
                self.foreign_cuts(step)
            if kind == "Sketch":
                self.sketch_start[cands[0][0]["params"]["name"]] = len(self.cmds)
                self.cmds += cands[0]
                name = cands[0][0]["params"]["name"]
                try:
                    self.probe_sketch(name)
                    rec["status"] = "ok"
                except t2sc.Skip as e:
                    rec.update(status="failed", reason=str(e))
                continue
            fu = [b for b in step.get("bodies_after") or []] if isinstance(step.get("bodies_after"), list) else None
            best = None
            for k, cand in enumerate(cands[:160]):
                ok, sc = measure(self.cmds + cand)
                if not ok:
                    if best is None or best[0] == "fail":
                        best = ("fail", cand, sc)
                    continue
                if fu is None:
                    best = ("ok", cand, sc, None)
                    break
                pairs, score, good, info = match(sc, fu)
                if best is None or best[0] == "fail" or score < best[2]:
                    best = ("ok", cand, score, pairs, good, info, k)
                if good:
                    break
            if kind in ("FilletFeature", "ChamferFeature") and (best is None or best[0] == "fail") and fu is not None:
                g = self.greedy_edges(step, cands, fu)
                if g:
                    best = g
            if kind == "ExtrudeFeature" and fu is not None and (best is None or best[0] == "fail"):
                fp = self.face_plus_profiles(step, cands, fu, prev_of(self.bodies))
                if fp:
                    best = fp
            if kind == "SplitBodyFeature" and fu is not None and not (best and best[0] == "ok" and best[4]):
                ms = self.multi_split(step, prev_of(self.bodies), fu)
                if ms:
                    best = ms
            if best is None or best[0] == "fail":
                rec.update(status="failed", reason=(best[2] if best else "no candidate")[-300:])
                print("  XX {:>3} {:<20} {}".format(step["index"], step.get("name"), rec["reason"][-160:]), flush=True)
                continue
            cand = best[1]
            self.cmds += cand
            if fu is not None:
                _, _, score, pairs, good, info, k = best
                self.cmds += renames(pairs)
                self.bodies = fu
                rec.update(status="ok" if good else "deviates", candidate=k,
                           unmatched=info[0], vol_dev=round(info[1], 5), com_dev_mm=round(info[2], 4))
                flag = "ok" if good else "~~"
                print("  {} {:>3} {:<20} cand {} unmatched {} vol {:.4%} com {:.3f} mm".format(
                    flag, step["index"], step.get("name"), k, *info), flush=True)
            else:
                rec["status"] = "ok"
        return self.cmds


def main():
    ap = argparse.ArgumentParser(description=__doc__.split(chr(10) * 2)[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("timeline", help="a schema-18 .timeline.json")
    ap.add_argument("component", help="name of the Fusion component to rebuild")
    ap.add_argument("out", help="where to write the SolidCraft command script")
    ap.add_argument("--report", help="per-step JSON report (status, candidate, volume and centroid deviation)")
    ap.add_argument("--upto", type=int, help="stop after this timeline index")
    a = ap.parse_args()
    doc = json.load(open(a.timeline, encoding="utf-8"))
    b = Builder(doc, a.component)
    cmds = b.build(a.upto)
    json.dump({"commands": cmds}, open(a.out, "w", encoding="utf-8"), indent=1)
    if a.report:
        json.dump(b.report, open(a.report, "w", encoding="utf-8"), indent=1)
    bad = [r for r in b.report if r.get("status") not in ("ok", "skipped", "suppressed")]
    print("steps:", len(b.report), "not ok:", len(bad))


if __name__ == "__main__":
    main()
