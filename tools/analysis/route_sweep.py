#!/usr/bin/env python3
"""Router tuning sweep: route one leg many ways and compare finish times and run times (#483).

Each case is one leg (length L nm, the mark `rel` degrees off the wind: 0 = dead upwind) in a
made-up wind: steady, a short oscillation (+-10 deg, 12 min), a long one (+-12 deg, 3 h), a
persistent shift (4 deg/h right) or a pattern across the course on the leg's own scale. Every case
is routed once per variant (module constants set on `app.optimizer`; a callable gets L), and each
row prints the finish time and run time per variant as JSON. `--summary` prints, per leg length,
how many cases each variant made faster or slower than the first variant, by how much, and the
total run time.

What #483 found with it (Auto, the bundled test polar, 1-600 nm legs, 6-18 kn):
  * Lanes scaled with the leg (`LANE_NM` x L/ref): 2-30x faster on 200-400 nm legs, but routes
    up to 54 min slower (persistent shift, 400 nm). The fixed 0.5 nm lanes stay.
  * Finer lanes on 1-3 nm legs: 24 of 225 cases faster (up to 79 s), 6 slower (up to 28 s).
    Not taken: not no-worse.
  * `BACKTRACK_NM`, `OVERSTAND_RADIUS_NM`, `LAYLINE_COMMIT_NM` scaled either way: no change, or
    a few seconds either way.
  * Run time grows with the square of the leg: Auto 600 nm took 112-155 s against a 90 s budget,
    hence the scaled budget (`scaled_budget_s`).

Run it in the Lab image from the repo root, e.g.:
    docker run --rm -v $PWD:/repo -w /repo/vps/lab -e PYTHONPATH=/repo/vps/lab:/repo c4-ci-lab \\
      python /repo/tools/analysis/route_sweep.py --variants base,lanes50 --L 60,200 > out.jsonl
    python3 tools/analysis/route_sweep.py --summary out.jsonl
"""
import argparse
import collections
import json
import math
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SLAT, SLON = 44.0, -40.0

# name -> {optimizer constant: value, or f(L) -> value}
VARIANTS = {
    "base": {},
    "lanes50": {"LANE_NM": lambda L: 0.5 * max(1.0, L / 50.0)},
    "lanes_short": {"LANE_NM": lambda L: 0.5 * min(1.0, max(0.1, L / 5.0))},
    "backtrack": {"BACKTRACK_NM": lambda L: max(5.0, L * 0.05)},
    "commit_short": {"LAYLINE_COMMIT_NM": lambda L: min(10.0, max(0.3, L * 0.3))},
    "overstand_short": {"OVERSTAND_RADIUS_NM": lambda L: min(1.0, max(0.2, L * 0.25))},
}


class Field:
    """A made-up wind field (see the module doc)."""

    def __init__(self, kind, tws, twd, L):
        self.kind, self.tws, self.twd, self.L = kind, tws, twd, L

    def wind_at(self, lat, lon, t):
        h, tws, twd = t / 3600.0, self.tws, self.twd
        if self.kind == "osc":
            twd += 10 * math.sin(2 * math.pi * t / 720.0)
        elif self.kind == "osc_long":
            twd += 12 * math.sin(2 * math.pi * h / 3.0)
        elif self.kind == "persist":
            twd += 4 * h
        elif self.kind == "spatial":
            x = (lon - SLON) * 60 * math.cos(math.radians(lat)) / max(self.L, 0.5)
            y = (lat - SLAT) * 60 / max(self.L, 0.5)
            twd += 15 * math.sin(2.5 * x + 1.0) + 8 * math.cos(2 * y)
            tws *= 1 + 0.3 * math.sin(3 * x)
        return (max(0.5, tws), twd % 360)

    def detail_at(self, lat, lon, t):
        w = self.wind_at(lat, lon, t)
        return {"tws": w[0], "twd": w[1], "confidence": 0.7}


def sweep(args):
    sys.path[:0] = [os.path.join(ROOT, "vps", "lab"), ROOT]
    from app import optimizer as OPT
    from app import polars as POL
    import polar_fixture
    polar_fixture.install()
    P = POL.polars_stw()
    names = args.variants.split(",")
    keys = {k for n in names for k in VARIANTS[n]}
    saved = {k: getattr(OPT, k) for k in keys}
    rp = OPT.RESOLUTIONS[args.res]
    for L in [float(x) for x in args.L.split(",")]:
        for kind in args.kinds.split(","):
            for tws in [float(x) for x in args.tws.split(",")]:
                for rel in [float(x) for x in args.rel.split(",")]:
                    row = {"L": L, "kind": kind, "tws": tws, "rel": rel, "res": args.res}
                    dlat = SLAT + L * math.cos(math.radians(rel)) / 60
                    dlon = SLON + L * math.sin(math.radians(rel)) / (60 * math.cos(math.radians(SLAT)))
                    for n in names:
                        for k, v in saved.items():
                            setattr(OPT, k, v)
                        for k, v in VARIANTS[n].items():
                            setattr(OPT, k, v(L) if callable(v) else v)
                        t0 = time.time()
                        r = OPT.route_leg(Field(kind, tws, 0.0, L), P, SLAT, SLON, 0.0, dlat, dlon,
                                          deadline=time.time() + args.cap, hstep=rp["hstep"],
                                          dt_cap=rp["dt_cap"])
                        row[n] = {"eta_s": round(r["eta"], 1) if r["reached"] else None,
                                  "run_s": round(time.time() - t0, 3), "tacks": r["tacks"]}
                    print(json.dumps(row), flush=True)


def summary(paths):
    rows = [json.loads(line) for p in paths for line in open(p)]
    names = [k for k in rows[0] if isinstance(rows[0][k], dict)]
    by_l = collections.defaultdict(list)
    for r in rows:
        by_l[r["L"]].append(r)
    print("L nm  variant          cases slower faster  total_s  worst_s  best_s  unfinished  run_s")
    for L in sorted(by_l):
        for n in names:
            d, unf, run = [], 0, 0.0
            for r in by_l[L]:
                b, e = r[names[0]]["eta_s"], r[n]["eta_s"]
                run += r[n]["run_s"]
                if e is None:
                    unf += 1
                elif b is not None:
                    d.append(e - b)
            print(f"{L:5g}  {n:16} {len(by_l[L]):5} {sum(x > 1 for x in d):6} {sum(x < -1 for x in d):6}"
                  f" {sum(d):8.0f} {max(d, default=0):8.0f} {min(d, default=0):7.0f}"
                  f" {unf:11} {run:6.1f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--summary", nargs="+", metavar="JSONL", help="summarize sweep output files")
    ap.add_argument("--variants", default="base,lanes50", help="first one is the reference")
    ap.add_argument("--L", default="1,3,10,30,100", help="leg lengths, nm")
    ap.add_argument("--kinds", default="steady,osc,osc_long,persist,spatial")
    ap.add_argument("--tws", default="6,12,18")
    ap.add_argument("--rel", default="0,45,90,135,180", help="mark bearing off the wind, deg")
    ap.add_argument("--res", default="auto", choices=["fast", "auto", "fine"])
    ap.add_argument("--cap", type=float, default=600, help="per-case time cap, s")
    a = ap.parse_args()
    summary(a.summary) if a.summary else sweep(a)
