"""Compare ScyllaDB consistency with three replicas and with one stopped."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic, sleep


ROOT = Path(__file__).resolve().parents[1]


def compose(*args, timeout=None, capture=True):
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT, timeout=timeout, capture_output=capture, text=True, check=True,
    )


def wait_for_ring(up: int, down: int, timeout: int = 180) -> str:
    deadline = monotonic() + timeout
    status = ""
    while monotonic() < deadline:
        try:
            status = compose("exec", "-T", "scylla1", "nodetool", "status", timeout=15).stdout
            states = re.findall(r"^\s*([UD][NLJM])\s+\S+", status, re.MULTILINE)
            if states.count("UN") == up and states.count("DN") == down and len(states) == up + down:
                return status
        except subprocess.CalledProcessError as error:
            status = error.stderr
        except subprocess.TimeoutExpired as error:
            status = str(error)
        sleep(3)
    raise RuntimeError(f"Expected {up} UN and {down} DN in nodetool status, got:\n{status}")


def benchmark(write_cl: str, operations: int, workers: int) -> dict:
    output = compose(
        "exec", "-T", "-e", "PYTHONPATH=/code", "api", "python",
        "/scripts/scylla_bench.py", "--write-cl", write_cl,
        "--operations", str(operations), "--workers", str(workers),
    )
    return json.loads(output.stdout)


def run(report: dict, operations: int, load_operations: int, workers: int):
    report["ring_before"] = wait_for_ring(3, 0)
    report["healthy"] = {}
    for level in ("ONE", "QUORUM"):
        print(f"3 replicas: {level}/QUORUM", file=sys.stderr, flush=True)
        report["healthy"][level] = benchmark(level, operations, 1)

    try:
        compose("stop", "scylla3", timeout=90, capture=False)
        report["ring_with_one_down"] = wait_for_ring(2, 1)
        report["degraded"] = {}
        for level in ("ONE", "QUORUM"):
            print(f"2 replicas: {level}/QUORUM", file=sys.stderr, flush=True)
            report["degraded"][level] = benchmark(level, operations, 1)
    finally:
        benchmark_failed = sys.exc_info()[0] is not None
        try:
            compose("start", "scylla3", timeout=90, capture=False)
            report["ring_after_recovery"] = wait_for_ring(3, 0)
        except (RuntimeError, subprocess.SubprocessError) as error:
            report["recovery_error"] = str(error)
            print(f"Recovery failed: {error}", file=sys.stderr)
            if not benchmark_failed:
                raise

    print(f"3 replicas: ONE/QUORUM load with {workers} workers", file=sys.stderr, flush=True)
    report["load"] = benchmark("ONE", load_operations, workers)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--consistency-operations", type=int, default=100)
    parser.add_argument("--load-operations", type=int, default=1000)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--output", type=Path, default=ROOT / "results" / "scylla.json")
    args = parser.parse_args()
    if not 1 <= args.consistency_operations <= 100_000 or not 1 <= args.load_operations <= 100_000:
        parser.error("operation counts must be 1..100000")
    if not 1 <= args.workers <= 256:
        parser.error("workers must be 1..256")
    report = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "complete": False,
        "keyspace": "cinema_lab_experiment",
        "replication_factor": 3,
    }
    try:
        run(report, args.consistency_operations, args.load_operations, args.workers)
        report["complete"] = True
    except subprocess.CalledProcessError as error:
        report["error"] = error.stderr.strip() if error.stderr else str(error)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        report["error"] = str(error) or type(error).__name__
    finally:
        args.output.parent.mkdir(exist_ok=True, parents=True)
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Report: {args.output}", file=sys.stderr)
    if not report["complete"]:
        sys.exit(report["error"])


if __name__ == "__main__":
    main()
