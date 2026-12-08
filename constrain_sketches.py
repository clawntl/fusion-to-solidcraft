"""Constrain and dimension the sketches of a finished SolidCraft script from Fusion's own sketch
relations, then let AutoConstrain take each sketch to dof 0. Geometry must not move: each sketch's
points are compared before and after, and a relation that moves anything (or is refused) is left
out.

usage: constrain_sketches.py <timeline.json> <component> <in.json> <out.json>"""
import json
import math
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import timeline_to_solidcraft  # noqa: E402

CLI = timeline_to_solidcraft.DEFAULT_CLI
WORK = tempfile.mkdtemp(prefix="cons_")
TOL = 1e-4      # mm: how far a point may move
LOG = []


def run(cmds):
    path, out = os.path.join(WORK, "c.json"), os.path.join(WORK, "c.out.json")
    json.dump({"commands": cmds}, open(path, "w", encoding="utf-8"))
    if os.path.exists(out):
        os.remove(out)
    p = subprocess.run([CLI, "run", path, "--results", "--quiet", "--json-out", out],
                       capture_output=True, text=True, timeout=1800)
    if p.returncode != 0:
        msg = ((p.stderr or "") + (p.stdout or "")).strip()
        m = re.search(r"step (\d+)", msg)
        return False, (int(m.group(1)) if m else None, msg[-300:])
    r = json.load(open(out, encoding="utf-8"))
    return True, (r["results"] if isinstance(r, dict) else r)


def d2(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


class SketchMap:
    """Fusion entity tokens -> SolidCraft curve and point ids, matched by geometry."""

    def __init__(self, fsk, ins):
        self.curve, self.point = {}, {}
        self.ins = ins
        pts = [(p["id"], p["at"]) for p in ins["points"]]
        self.sc_curves = {c["id"]: c for c in ins["curves"]}

        def sc_point(at, prefer_origin=False):
            best = None
            for pid, pat in pts:
                d = d2(pat, at)
                if d < 1e-5:
                    rank = (0 if (pid == "origin") == prefer_origin else 1)
                    if best is None or rank < best[0]:
                        best = (rank, pid)
            return best[1] if best else None

        for c in fsk.get("curves") or []:
            sid = self.match_curve(c)
            if sid and c.get("token"):
                self.curve[c["token"]] = sid
            for role, tok in (c.get("point_tokens") or {}).items():
                at = c.get(role)
                if tok and at:
                    pid = None
                    if sid:  # a point of the matched curve itself
                        sc = self.sc_curves[sid]
                        for r2 in ("start", "end", "center"):
                            if sc.get(r2) and sc.get(r2 + "_at") and d2(sc[r2 + "_at"], at) < 1e-5:
                                pid = sc[r2]
                    self.point[tok] = pid or sc_point(at)
        for p in fsk.get("points") or []:
            if p.get("token") and p["token"] not in self.point and p.get("at"):
                self.point[p["token"]] = sc_point(p["at"], prefer_origin=True)

    def match_curve(self, c):
        kind = c.get("type")
        for sid, s in self.sc_curves.items():
            if bool(s.get("construction")) != bool(c.get("construction")) and kind != "circle":
                pass
            st = s.get("type")
            if kind == "line" and st == "line":
                a, b = c["start"], c["end"]
                if (d2(s["start_at"], a) < 1e-5 and d2(s["end_at"], b) < 1e-5) or \
                        (d2(s["start_at"], b) < 1e-5 and d2(s["end_at"], a) < 1e-5):
                    return sid
            elif kind == "circle" and st == "circle":
                if d2(s["center_at"], c["center"]) < 1e-5 and abs(s["radius"] - c["radius_mm"]) < 1e-5:
                    return sid
            elif kind == "arc" and st == "arc":
                if d2(s["center_at"], c["center"]) < 1e-5 and {
                        tuple(round(v, 4) for v in s["start_at"]), tuple(round(v, 4) for v in s["end_at"])} == {
                        tuple(round(v, 4) for v in c["start"]), tuple(round(v, 4) for v in c["end"])}:
                    return sid
        return None

    def ref(self, tok):
        return self.curve.get(tok) or self.point.get(tok)

    def is_point(self, sid):
        return sid is not None and ("." in sid or sid == "origin")


def at_of(ins, pid):
    for p in ins["points"]:
        if p["id"] == pid:
            return p["at"]
    return None


def relations(fsk, m, sname):
    """Fusion constraints and dimensions as SolidCraft commands (best effort)."""
    out = []
    ins = m.ins

    def add(cmd, params, why):
        params = dict(params, sketch=sname)
        out.append(({"command": cmd, "params": params}, why))

    for k in fsk.get("constraints") or []:
        t = (k.get("type") or "").lower()
        refs = [m.ref(x) for x in k.get("refs") or []]
        if any(r is None for r in refs) or not refs:
            continue
        why = "constraint " + t
        if t == "coincident" and len(refs) == 2 and refs[0] != refs[1]:
            add("sketch.constraint.coincident", {"a": refs[0], "b": refs[1], "if_redundant": "skip"}, why)
        elif t in ("horizontal", "vertical"):
            p = {"line": refs[0]} if len(refs) == 1 else {"points": refs[:2]}
            add("sketch.constraint." + t, dict(p, if_redundant="skip"), why)
        elif t in ("parallel", "perpendicular", "collinear", "equal", "tangent", "concentric") and \
                len(refs) == 2 and refs[0] != refs[1]:
            add("sketch.constraint." + t, {"a": refs[0], "b": refs[1], "if_redundant": "skip"}, why)
        elif t == "midpoint" and len(refs) == 2:
            pt, ln = (refs[0], refs[1]) if m.is_point(refs[0]) else (refs[1], refs[0])
            add("sketch.constraint.midpoint", {"point": pt, "line": ln, "if_redundant": "skip"}, why)
        elif t == "symmetry" and len(refs) == 3:
            p = {"a": refs[0], "b": refs[1], "line": refs[2]}
            if not m.is_point(refs[0]) and not m.is_point(refs[1]):
                # two lines: Fusion mirrors the lines, not necessarily their ends
                p["mode"] = "lines"
            add("sketch.constraint.symmetry", p, why)

    for d in fsk.get("dimensions") or []:
        t = (d.get("type") or "").lower()
        expr, val = d.get("expression"), d.get("value_mm")
        refs = [m.ref(x) for x in d.get("refs") or []]
        if any(r is None for r in refs):
            continue
        why = "dimension {} {}".format(d.get("name"), expr)
        base = {"value": expr, "if_redundant": "driven"}
        if t in ("diameter", "radial") and len(refs) == 1:
            add("sketch.dimension", dict(base, entities=refs, type="diameter" if t == "diameter" else "radius"), why)
        elif t == "angular" and len(refs) == 2:
            add("sketch.dimension", dict(base, entities=refs, type="angle"), why)
        elif t in ("offset", "linear", "distancebetweenlines", "distancebetweenpointandline") and len(refs) == 2:
            # pick the measure that has Fusion's value now (aligned, horizontal or vertical)
            kinds = ["distance"]
            if all(m.is_point(r) for r in refs):
                a, b = at_of(ins, refs[0]), at_of(ins, refs[1])
                if a and b:
                    kinds = [k for k, v in (("distance", d2(a, b)), ("horizontal", abs(a[0] - b[0])),
                                            ("vertical", abs(a[1] - b[1]))) if abs(v - val) < 1e-4] or ["distance"]
            add("sketch.dimension", dict(base, entities=refs, type=kinds[0]), why)
        elif t == "concentriccircle" and not refs:
            # refs not exported: the pair of concentric circles/arcs whose radii differ by the value
            cs = [c for c in ins["curves"] if c["type"] in ("circle", "arc")]
            for i in range(len(cs)):
                for j in range(i + 1, len(cs)):
                    a, b = cs[i], cs[j]
                    if d2(a["center_at"], b["center_at"]) < 1e-5 and abs(abs(a["radius"] - b["radius"]) - val) < 1e-5:
                        add("sketch.dimension", dict(base, entities=[a["id"], b["id"]], type="distance"), why)
    return out


def blocks(cmds):
    """(start, end) of each sketch's run of sketch.* commands."""
    out, i = [], 0
    while i < len(cmds):
        if cmds[i]["command"] == "sketch.create":
            j = i + 1
            while j < len(cmds) and cmds[j]["command"].startswith("sketch.") and cmds[j]["command"] != "sketch.create":
                j += 1
            out.append((i, j))
            i = j
        else:
            i += 1
    return out


def fusion_sketch(doc, comp, scname):
    base = re.sub(r" \[\d+\]$", "", scname)
    for nm in (base, base[len(comp) + 1:] if base.startswith(comp + " ") else None):
        for t in doc["timeline"]:
            if t.get("entity") == "Sketch" and t.get("component") == comp and t.get("name") == nm:
                return t["sketch"]
    return None


def points_of(ins):
    return {p["id"]: p["at"] for p in ins["points"]}


def moved(before, after):
    return max((d2(before[k], after[k]) for k in before if k in after), default=0.0)


def main(tl, comp, src, dst):
    doc = json.load(open(tl, encoding="utf-8"))
    cmds = json.load(open(src, encoding="utf-8"))["commands"]
    out = list(cmds)
    shift = 0
    for (i0, j0) in blocks(cmds):
        i, j = i0 + shift, j0 + shift
        sname = out[i]["params"]["name"]
        fsk = fusion_sketch(doc, comp, sname)
        insp = {"command": "sketch.inspect", "params": {"sketch": sname}}
        ok, r = run(out[:j] + [insp])
        if not ok:
            print("!!", sname, "cannot inspect:", r[1][-120:]); continue
        ins0 = r[-1]
        before = points_of(ins0)
        rels = relations(fsk, SketchMap(fsk, ins0), sname) if fsk else []
        kept, dropped = [], []

        def trial(extra):
            ok, r = run(out[:j] + [c for c, _ in extra] + [insp])
            if not ok:
                return False, r
            mv = moved(before, points_of(r[-1]))
            return (mv <= TOL), (r[-1] if mv <= TOL else (None, "moved %.4g mm" % mv))

        # all at once, dropping whatever the run refuses; when geometry moves, add one by one
        cur = list(rels)
        while True:
            ok, r = trial(cur)
            if ok:
                kept = cur
                break
            step = r[0]
            if step is not None and j <= step < j + len(cur):
                dropped.append((cur[step - j][1], r[1][-100:]))
                cur = cur[:step - j] + cur[step - j + 1:]
                continue
            # moved or unknown: incremental
            kept = []
            for c in cur:
                ok, r = trial(kept + [c])
                if ok:
                    kept.append(c)
                else:
                    dropped.append((c[1], (r[1] if isinstance(r, tuple) else str(r))[-100:]))
            break
        auto = ({"command": "sketch.auto_constrain", "params": {"sketch": sname}}, "auto")
        ok, r = trial(kept + [auto])
        if ok:
            kept.append(auto)
            final = r
        else:
            ok, r = run(out[:j] + [c for c, _ in kept] + [insp])
            final = r[-1] if ok else {}
            dropped.append(("auto_constrain", str(r[1] if isinstance(r, tuple) else r)[-100:]))
        new = [c for c, _ in kept]
        out[j:j] = new
        shift += len(new)
        rec = {"sketch": sname, "fusion_relations": len(rels), "applied": len(kept) - (1 if kept and kept[-1][1] == "auto" else 0),
               "dof_before": ins0.get("dof"), "dof_after": final.get("dof"), "dropped": dropped}
        LOG.append(rec)
        print("{:<22} fusion {:>2} applied {:>2}  dof {:>3} -> {}  dropped {}".format(
            sname, rec["fusion_relations"], rec["applied"], rec["dof_before"], rec["dof_after"],
            [x[0] for x in dropped]), flush=True)
    json.dump({"commands": out}, open(dst, "w", encoding="utf-8"), indent=1)
    json.dump(LOG, open(dst[:-5] + ".cons.json", "w", encoding="utf-8"), indent=1)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split(chr(10) * 2)[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("timeline", help="the design's .timeline.json")
    ap.add_argument("component", help="the Fusion component the script builds")
    ap.add_argument("script", help="a finished SolidCraft command script (e.g. from rebuild_component.py)")
    ap.add_argument("out", help="where to write the constrained script; <out>.cons.json gets the log")
    a = ap.parse_args()
    main(a.timeline, a.component, a.script, a.out)
