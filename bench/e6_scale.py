"""E6: scale in the number of member organizations on the live testbed.

For each N it tears the testbed down, brings it up fresh with N organizations (4 Besu validators and
the Indy pool has --indy-nodes nodes, M = ceil(2N/3) agent signatures), runs E3 and summarizes.
Votes are submitted in parallel (one per organization), so large N fits the voting window:

    python bench/e6_scale.py --orgs 4 7 10 13 25 50 100 --reps 5
    python bench/e6_scale.py --orgs 5 --indy-nodes 7 13 25 --out bench/results/e6_nodes.csv

Writes bench/results/e6/e3_N<n>.csv per N, bench/results/e6/up_N<n>.log, and the summary
bench/results/e6_scale.csv (rewritten after every N, so a partial sweep keeps its results).
DESTRUCTIVE: removes the running testbed and testbed/local before each N.
"""

from __future__ import annotations

import argparse
import csv
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTBED = ROOT / "testbed"


def run(cmd: list[str], log: Path | None = None) -> None:
    if log is None:
        subprocess.run(cmd, cwd=ROOT, check=True)
        return
    with log.open("w") as f:
        r = subprocess.run(cmd, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT)
    if r.returncode:
        sys.exit(f"{' '.join(cmd)} failed (exit {r.returncode}); see {log}")


def summarize(n: int, k: int, poll: float, rows: list[dict], t_up: float) -> dict:
    def col(k: str) -> list[float]:
        return [float(r[k]) for r in rows if r.get(k) not in ("", None)]

    enf, gov, tot = col("t_enforce"), col("t_governance"), col("t_total")
    return {
        "orgs": n, "indy_nodes": k, "agent_poll_s": poll, "m": rows[0]["m"], "voters": rows[0]["voters"], "reps": len(rows),
        "applied": sum(r["applied"] == "True" for r in rows),
        "t_up_s": round(t_up, 1),
        "t_governance_median": round(statistics.median(gov), 3),
        "t_enforce_median": round(statistics.median(enf), 3), "t_enforce_min": min(enf), "t_enforce_max": max(enf),
        "t_total_median": round(statistics.median(tot), 3),
        "signatures_median": statistics.median(col("n_signatures")),
        "gas_propose_median": statistics.median(col("gas_propose")),
        "gas_vote_median": statistics.median(col("gas_vote")),
        "gas_vote_per_voter": round(statistics.median(col("gas_vote")) / int(rows[0]["voters"])),
        "gas_queue_median": statistics.median(col("gas_queue")),
        "gas_execute_median": statistics.median(col("gas_execute")),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--orgs", type=int, nargs="+", default=[4, 7, 10, 13])
    ap.add_argument("--indy-nodes", type=int, nargs="+", default=[4])
    ap.add_argument("--poll", type=float, default=1.0, help="agent poll interval (AGENT_POLL)")
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--out", type=Path, default=ROOT / "bench" / "results" / "e6_scale.csv")
    a = ap.parse_args()

    per_n = a.out.parent / "e6"
    per_n.mkdir(parents=True, exist_ok=True)
    summary: list[dict] = []
    for n, k in [(n, k) for k in a.indy_nodes for n in a.orgs]:
        sfx = f"N{n}" if k == 4 else f"N{n}_K{k}"
        print(f"== N = {n}, {k} Indy nodes: fresh testbed", flush=True)
        run([str(TESTBED / "down.sh")], per_n / f"down_{sfx}.log")
        shutil.rmtree(TESTBED / "local", ignore_errors=True)
        t0 = time.time()
        os.environ["AGENT_POLL"] = str(a.poll)
        run([str(TESTBED / "up.sh"), str(n), str(k)], per_n / f"up_{sfx}.log")
        t_up = time.time() - t0
        print(f"   up in {t_up:.0f}s; running E3 x{a.reps}", flush=True)
        out = per_n / f"e3_{sfx}.csv"
        run([sys.executable, "-W", "ignore::UserWarning", str(ROOT / "bench" / "e3_live.py"),
             "--reps", str(a.reps), "--parallel-votes", "--out", str(out)])
        rows = list(csv.DictReader(out.open()))
        summary.append(summarize(n, k, a.poll, rows, t_up))
        with a.out.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(summary[0]))
            w.writeheader()
            w.writerows(summary)
        s = summary[-1]
        print(f"   N={n} K={k} M={s['m']}: enforcement median {s['t_enforce_median']}s, "
              f"governance median {s['t_governance_median']}s, signatures {s['signatures_median']}", flush=True)
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
