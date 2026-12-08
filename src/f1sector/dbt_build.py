"""f1sector-dbt: run the dbt project with absolute paths, replaying the driver-team snapshot.

    f1sector-dbt build                 replay new rounds into the snapshot, then dbt build
    f1sector-dbt build --full-refresh  the same, rebuilding every incremental model
    f1sector-dbt lineage               the model graph as a Mermaid flowchart (after a build)
    f1sector-dbt docs generate         any other arguments go straight to dbt

A dbt snapshot records the state of its input once per run, so a season of driver-team
history needs one snapshot run per round, in order. ``build`` finds the rounds the snapshot
has not seen yet and runs ``dbt snapshot --vars '{as_of: yyyyrr}'`` for each before the main
build. Run it after every ingest and only new rounds are replayed.

Paths: the bronze folder and the DuckDB file default to ``bronze/`` and
``warehouse/f1_dbt.duckdb`` under the current directory (``--bronze`` and ``--warehouse``
override them). They are passed to dbt as absolute paths, so the views it creates work from
any working directory.
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

import duckdb

PROJECT = Path(__file__).resolve().parents[2] / "dbt"
log = logging.getLogger(__name__)


# dbt helper: the dbt executable installed next to this Python, else the one on PATH.
def dbt_executable() -> str:
    local = Path(sys.executable).parent / ("dbt.exe" if os.name == "nt" else "dbt")
    return str(local) if local.exists() else (shutil.which("dbt") or "dbt")


# dbt helper: run one dbt command from the project folder; raises if it fails.
def dbt(*args: str) -> None:
    """A subprocess rather than dbt's in-process runner: dbt-duckdb keeps its database file
    open for the life of the process, which would lock out the next dbt command (Dagster's
    runs dbt as a subprocess too)."""
    done = subprocess.run([dbt_executable(), *args, "--project-dir", str(PROJECT), "--profiles-dir", str(PROJECT)],
                          cwd=PROJECT)
    if done.returncode:
        raise RuntimeError(f"dbt {' '.join(args)} failed with exit code {done.returncode}")


# Snapshot replay: the rounds landed in bronze that the snapshot has not recorded yet, in order.
def rounds_to_replay(warehouse: Path) -> list[int]:
    con = duckdb.connect(str(warehouse))
    try:
        rounds = [r[0] for r in con.execute(
            "SELECT DISTINCT round_seq FROM intermediate.int_driver_team_rounds ORDER BY 1").fetchall()]
        done = con.execute("SELECT count(*) FROM information_schema.tables "
                           "WHERE table_schema = 'snapshots' AND table_name = 'snap_driver_team'").fetchone()[0]
        last = con.execute("SELECT max(as_of_round) FROM snapshots.snap_driver_team").fetchone()[0] if done else None
    finally:
        con.close()
    return [r for r in rounds if last is None or r > last]


# Snapshot replay: run the snapshot once per new round, oldest first.
def replay_snapshot(warehouse: Path) -> list[int]:
    dbt("run", "--select", "+int_driver_team_rounds", "stg_jolpica__races")
    rounds = rounds_to_replay(warehouse)
    for k in rounds:
        log.info("snapshot as of round %s", k)
        dbt("snapshot", "--vars", f"{{as_of: {k}}}")
    return rounds


# Lineage: the dbt graph from target/manifest.json as a Mermaid flowchart, one box per layer.
def lineage() -> str:
    import json

    manifest = json.loads((PROJECT / "target" / "manifest.json").read_text(encoding="utf-8"))
    nodes = {**manifest["nodes"], **manifest["sources"]}
    keep = {k: v for k, v in nodes.items() if v["resource_type"] in ("model", "snapshot", "source")}

    def layer(n):
        if n["resource_type"] == "source":
            return "bronze"
        return n["resource_type"] == "snapshot" and "snapshots" or n["fqn"][1]

    def name(n):
        return f"{n['source_name']}.{n['name']}" if n["resource_type"] == "source" else n["name"]

    ids = {k: f"n{i}" for i, k in enumerate(sorted(keep))}
    lines = ["flowchart LR"]
    for group in ("bronze", "staging", "intermediate", "snapshots", "marts", "quality"):
        members = [k for k in sorted(keep) if layer(keep[k]) == group]
        if members:
            lines.append(f"    subgraph {group}")
            lines += [f"        {ids[k]}[{name(keep[k])}]" for k in members]
            lines.append("    end")
    for k, n in sorted(keep.items()):
        for parent in sorted(set(n.get("depends_on", {}).get("nodes", []))):
            if parent in keep:
                lines.append(f"    {ids[parent]} --> {ids[k]}")
    return "\n".join(lines)


# Entry point for f1sector-dbt: set the paths, then build (with replay) or pass through to dbt.
def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="f1sector-dbt", description=__doc__.splitlines()[0])
    p.add_argument("--bronze", type=Path, default=Path("bronze"))
    p.add_argument("--warehouse", type=Path, default=Path("warehouse/f1_dbt.duckdb"))
    args, rest = p.parse_known_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    warehouse = args.warehouse.resolve()
    warehouse.parent.mkdir(parents=True, exist_ok=True)
    os.environ["F1_BRONZE"] = str(args.bronze.resolve()).replace("\\", "/")
    os.environ["F1_WAREHOUSE"] = str(warehouse).replace("\\", "/")
    try:
        if rest[:1] == ["lineage"]:
            print(lineage())
        elif rest[:1] == ["build"]:
            replayed = replay_snapshot(warehouse)
            print(f"snapshot replayed for {len(replayed)} new round(s)")
            if "--exclude" in rest:  # one --exclude flag, with the snapshot added to its values
                i = rest.index("--exclude") + 1
                dbt(*rest[:i], "resource_type:snapshot", *rest[i:])
            else:
                dbt(*rest, "--exclude", "resource_type:snapshot")
        else:
            dbt(*rest)
    except RuntimeError as exc:
        print(exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
