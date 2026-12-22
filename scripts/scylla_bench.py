"""Measure the application's event store from the API container."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
import os
from statistics import mean
from time import perf_counter
from uuid import uuid4

from cassandra import ConsistencyLevel, OperationTimedOut, RequestExecutionException
from cassandra.cluster import NoHostAvailable

from app.events import BusinessEvent, ScyllaEventStore


@dataclass(frozen=True)
class Timing:
    seconds: float
    error: str | None = None


def measure(operation):
    start = perf_counter()
    try:
        result = operation()
    except (OperationTimedOut, RequestExecutionException, NoHostAvailable) as error:
        return Timing(perf_counter() - start, type(error).__name__), None
    return Timing(perf_counter() - start), result


def summarize(samples: list[Timing], elapsed: float) -> dict:
    errors = Counter(sample.error for sample in samples if sample.error is not None)
    successful = sorted(sample.seconds * 1000 for sample in samples if sample.error is None)
    return {
        "attempts": len(samples),
        "successes": len(successful),
        "success_pct": round(100 * len(successful) / len(samples), 3),
        "throughput_ops_per_s": round(len(successful) / elapsed, 3),
        "mean_ms": round(mean(successful), 3) if successful else None,
        "p95_ms": round(successful[math.ceil(0.95 * len(successful)) - 1], 3) if successful else None,
        "errors": dict(errors),
    }


def benchmark(store, write_cl: str, operations: int, workers: int) -> dict:
    run_id = uuid4().hex
    result = f"experiment-{run_id}"
    base = datetime.now(timezone.utc)
    step = timedelta(milliseconds=1)
    base = base.replace(microsecond=base.microsecond // 1000 * 1000)
    write_consistency = getattr(ConsistencyLevel, write_cl)

    def transaction(index):
        start = base + step * index
        event = BusinessEvent(
            operation="notification.send",
            result=result,
            user_id=f"{run_id}-{index % 32}",
            occurred_at=start,
        )
        write, _ = measure(lambda: store.record(event, consistency=write_consistency))
        read, page = measure(
            lambda: store.query(
                "result", result, start, start + step, limit=1,
                consistency=ConsistencyLevel.QUORUM,
            )
        )
        visible = any(item.id == event.id for item in page.items) if page else False
        return write, read, visible

    # Prepare the exact statements and prime connections outside the measurement.
    transaction(-1)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        start = perf_counter()
        samples = list(pool.map(transaction, range(operations)))
        elapsed = perf_counter() - start

    writes, reads, _ = zip(*samples)
    ack_and_read = [visible for write, read, visible in samples if not write.error and not read.error]
    read_misses = ack_and_read.count(False)
    visible_pairs = len(ack_and_read) - read_misses
    return {
        "run_id": run_id,
        "write_consistency": write_cl,
        "read_consistency": "QUORUM",
        "workers": workers,
        "elapsed_seconds": round(elapsed, 6),
        "write": summarize(list(writes), elapsed),
        "read": summarize(list(reads), elapsed),
        "read_after_ack_samples": len(ack_and_read),
        "read_after_ack_misses": read_misses,
        "visible_pairs_per_s": round(visible_pairs / elapsed, 3),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-cl", required=True, choices=["ONE", "QUORUM"])
    parser.add_argument("--operations", type=int, required=True)
    parser.add_argument("--workers", type=int, required=True)
    args = parser.parse_args()
    if not 1 <= args.operations <= 100_000 or not 1 <= args.workers <= 256:
        parser.error("operations must be 1..100000 and workers must be 1..256")
    hosts = os.getenv("SCYLLA_CONTACT_POINTS", "scylla1,scylla2,scylla3")
    store = ScyllaEventStore(
        [host.strip() for host in hosts.split(",") if host.strip()],
        port=int(os.getenv("SCYLLA_PORT", "9042")),
        keyspace="cinema_lab_experiment",
    )
    try:
        store.connect()
        print(json.dumps(benchmark(store, args.write_cl, args.operations, args.workers)))
    finally:
        store.close()


if __name__ == "__main__":
    main()
