"""Inspect replicated deletes and tombstone GC on all ScyllaDB replicas."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
from time import monotonic, sleep
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
KS = "cinema_gc_demo"
NODES = ("scylla1", "scylla2", "scylla3")
GRACE = 60


def compose(*args, timeout=90):
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT, timeout=timeout, capture_output=True, text=True, check=True,
    ).stdout


def cql(statement, node="scylla1"):
    return compose("exec", "-T", node, "cqlsh", "-e",
                   "CONSISTENCY ALL; " + statement)


def all_nodes(action):
    with ThreadPoolExecutor(max_workers=len(NODES)) as pool:
        return dict(zip(NODES, pool.map(action, NODES)))


def physical_summary(dump):
    """Count row tombstones once even if they include a shadowable marker."""
    rows = [
        row for partitions in dump["sstables"].values()
        for partition in partitions
        for row in partition.get("clustering_elements", [])
        if row.get("type") == "clustering-row"
    ]
    tombstones = [row for row in rows if row.get("tombstone")]
    live_payloads = sorted(
        payload["value"] for row in rows
        if (payload := row.get("columns", {}).get("payload"))
        and payload.get("is_live")
    )
    return {
        "sstables": len(dump["sstables"]),
        "row_tombstones": len(tombstones),
        "tombstone_row_ids": sorted(str(row["key"]["value"]) for row in tombstones),
        "physical_live_payloads": live_payloads,
        "physical_row_ids": sorted(str(row["key"]["value"]) for row in rows),
    }


def snapshot(schema, table, delete_started=None):
    def dump_node(node):
        # The table has a unique name and disabled autocompaction. Active SSTables
        # are stable for the duration of this dump. Snapshot/backup subfolders
        # are excluded by the top-level glob.
        command = (
            f"cd /var/lib/scylla/data/{KS}/{table}-* && "
            f"printf '%s\n' '{schema}' > /tmp/{table}.cql && "
            f"scylla sstable dump-data --schema-file /tmp/{table}.cql "
            "--output-format json *-Data.db"
        )
        physical = json.loads(compose("exec", "-T", node, "sh", "-ec", command))
        return {"summary": physical_summary(physical), "physical": physical}

    replicas = all_nodes(dump_node)
    logical = cql(f"SELECT * FROM {KS}.{table} WHERE bucket=1;")
    rows = [
        (int(row), payload) for row, payload in
        re.findall(r"^\s*1\s*\|\s*(\d+)\s*\|\s*(\w+)\s*$", logical, re.M)
    ]
    result = {"logical": logical, "logical_rows": rows, "replicas": replicas}
    if delete_started is not None:
        result["seconds_since_delete_started"] = round(monotonic() - delete_started, 3)
    return result


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def verify(stage, *, deleted, tombstone, old_payload, old_row_id):
    expected_rows = [(2, "keep_me")] if deleted else [(1, "remove_me"), (2, "keep_me")]
    require(stage["logical_rows"] == expected_rows, "Unexpected logical SELECT result")
    for node, replica in stage["replicas"].items():
        summary = replica["summary"]
        require(summary["sstables"] >= 1, f"{node}: no SSTables")
        require(summary["physical_live_payloads"].count("keep_me") == 1,
                f"{node}: control row lost or duplicated")
        require(("remove_me" in summary["physical_live_payloads"]) == old_payload,
                f"{node}: unexpected physical presence of deleted payload")
        require(summary["tombstone_row_ids"] == (["1"] if tombstone else []),
                f"{node}: unexpected tombstone state")
        require(("1" in summary["physical_row_ids"]) == old_row_id,
                f"{node}: unexpected physical row identity")


def run(report, table, schema, checkpoint):
    name = f"{KS}.{table}"
    ring = compose("exec", "-T", "scylla1", "nodetool", "status")
    report["ring"] = ring
    require(len(re.findall(r"^UN\s", ring, re.M)) == len(NODES),
            "Experiment requires three healthy replicas")
    report["replication"] = cql(
        "SELECT replication FROM system_schema.keyspaces WHERE keyspace_name = "
        f"'{KS}';"
    )
    require("'datacenter1': '3'" in report["replication"],
            "Expected replication factor 3 in datacenter1")

    report["schema"] = cql(f"DESCRIBE TABLE {name};")
    report["disable_autocompaction"] = all_nodes(
        lambda node: compose("exec", "-T", node, "nodetool",
                             "disableautocompaction", KS, table)
    )

    def maintenance(action):
        return all_nodes(lambda node: compose("exec", "-T", node, "nodetool",
                                              action, KS, table))

    def stage(key, **kwargs):
        report[key] = snapshot(schema, table, **kwargs)
        checkpoint()
        return report[key]

    cql(f"INSERT INTO {name} (bucket,n,payload) VALUES (1,1,'remove_me'); "
        f"INSERT INTO {name} (bucket,n,payload) VALUES (1,2,'keep_me');")
    maintenance("flush")
    verify(stage("before"), deleted=False, tombstone=False,
           old_payload=True, old_row_id=True)

    # Start measuring before DELETE to conservatively bound the age of the marker.
    delete_started = monotonic()
    report["delete_time_utc"] = datetime.now(timezone.utc).isoformat()
    cql(f"DELETE FROM {name} WHERE bucket=1 AND n=1;")
    delete_done = monotonic()
    maintenance("flush")
    verify(stage("deleted", delete_started=delete_started),
           deleted=True, tombstone=True, old_payload=True, old_row_id=True)

    maintenance("compact")
    early_done = monotonic()
    report["early_compaction_completed_seconds"] = round(early_done - delete_started, 3)
    before_grace = stage("compacted_before_grace", delete_started=delete_started)
    require(early_done - delete_started < GRACE - 1,
            "The early compaction did not finish safely before the grace period")
    verify(before_grace, deleted=True, tombstone=True,
           old_payload=False, old_row_id=True)

    # Wait relative to confirmed DELETE completion plus two seconds for clock precision.
    wait = max(0, GRACE + 2 - (monotonic() - delete_done))
    report["wait_seconds"] = round(wait, 3)
    sleep(wait)
    verify(stage("grace_elapsed_without_compaction", delete_started=delete_started),
           deleted=True, tombstone=True, old_payload=False, old_row_id=True)

    maintenance("compact")
    report["late_compaction_completed_seconds"] = round(monotonic() - delete_started, 3)
    verify(stage("compacted_after_grace", delete_started=delete_started),
           deleted=True, tombstone=False, old_payload=False, old_row_id=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "results" / "gc_new.json")
    args = parser.parse_args()
    table = "probe_" + uuid4().hex[:12]
    name = f"{KS}.{table}"
    schema = f"CREATE TABLE {name} (bucket int, n int, payload text, PRIMARY KEY (bucket,n));"
    report = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "nodes": list(NODES),
        "table": name,
        "gc_grace_seconds": GRACE,
        "consistency": "ALL",
        "complete": False,
    }
    target = args.output.resolve()
    target.parent.mkdir(exist_ok=True, parents=True)

    def checkpoint():
        target.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                          encoding="utf-8")

    created = False
    try:
        cql(f"CREATE KEYSPACE IF NOT EXISTS {KS} WITH replication = "
            "{'class':'NetworkTopologyStrategy','datacenter1':3};")
        cql(schema[:-1] + f" WITH gc_grace_seconds = {GRACE} "
            "AND tombstone_gc = {'mode':'timeout'} "
            "AND compaction = {'class':'SizeTieredCompactionStrategy','enabled':'false'};")
        created = True
        run(report, table, schema, checkpoint)
        report["complete"] = True
    except Exception as error:
        report["error"] = str(error)
        if isinstance(error, subprocess.CalledProcessError):
            report["stderr"] = error.stderr
            report["stdout"] = error.stdout
        raise
    finally:
        try:
            if created:
                cql(f"DROP TABLE {name};")
                all_nodes(lambda node: compose("exec", "-T", node, "rm", "-f",
                                               f"/tmp/{table}.cql"))
        finally:
            report["finished_at"] = datetime.now(timezone.utc).isoformat()
            checkpoint()
            print(target)


if __name__ == "__main__":
    main()
