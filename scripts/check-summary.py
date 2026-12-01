"""Check that the consumer's running statistics stay the same size however long the stream is; no physics runs.

Run from the repository root with the prepared Python environment:
    python scripts/check-summary.py
Synthetic interval records with log-normal latencies are fed into stream.StreamStats. The serialized state must not
grow with the number of records (the count of stored numbers is fixed; only the decimal digits of the integer
counts lengthen, which is O(log T) and kept apart from the O(1) claim), and the histogram quantiles must stay within the documented relative error of the
exact values. The state is also saved and restored halfway, as a checkpoint does, and must give the same result.
"""

import json

import numpy as np

from antiflood.stream import LogHistogram, StreamStats, exact_summary

BOUND = 10 ** (1 / (2 * LogHistogram.BINS_PER_DECADE)) - 1


def leaves(value):
    if isinstance(value, dict):
        return sum(leaves(v) for v in value.values())
    if isinstance(value, list):
        return sum(leaves(v) for v in value)
    return 1


def records(count, seed):
    rng = np.random.default_rng(seed)
    calc = rng.lognormal(np.log(0.03), 1.2, count)
    for i in range(count):
        t = i * 2.0
        yield {"gap": i % 97 == 0, "scheduled_at": t, "sent_at": t + 0.001, "received_at": t + 0.002,
               "queued_at": t + 0.003, "dequeued_at": t + 0.004, "queue_length_after_put": i % 5,
               "missing": [], "published_at": t + 0.004 + calc[i], "calculation_seconds": calc[i],
               "storage_seconds": 0.0, "persistence_update_seconds": 0.006, "rss_mb": 400 + (i % 50)}


def main():
    sizes = {}
    for count in (1_000, 10_000, 100_000, 1_000_000):
        stats = StreamStats()
        exact = []
        for index, record in enumerate(records(count, count)):
            if index == count // 2:
                stats = StreamStats(json.loads(json.dumps(stats.state())))  # checkpoint round trip
            stats.add(record, deadline_seconds=2.0)
            if not record["gap"]:
                exact.append(record["calculation_seconds"])
        sizes[count] = (leaves(stats.state()), len(json.dumps(stats.state())))
        truth = exact_summary(exact)
        approx = stats.measures["calculation"].summary()
        assert approx["count"] == truth["count"] and approx["max"] == truth["max"] and approx["min"] == truth["min"]
        assert abs(approx["mean"] - truth["mean"]) <= 1e-9 * truth["mean"]
        for q in ("median", "p95"):
            # Nearest rank versus NumPy's interpolation adds a little on top of the bin width.
            error = abs(approx[f"{q}_approx"] - truth[q]) / truth[q]
            assert error <= BOUND + 0.01, (count, q, error)
        misses = sum(r["published_at"] - r["scheduled_at"] > 2.0 for r in records(count, count) if not r["gap"])
        assert stats.counts["deadline_misses"] == misses
        print(f"{count:>9,} records: {sizes[count][0]} stored numbers, {sizes[count][1]:,} B as JSON, median error "
              f"{(approx['median_approx'] - truth['median']) / truth['median']:+.2%}, P95 error "
              f"{(approx['p95_approx'] - truth['p95']) / truth['p95']:+.2%}")
    assert len({numbers for numbers, _ in sizes.values()}) == 1, sizes
    print(f"OK {sizes[1_000][0]} stored numbers from 1e3 to 1e6 records; quantile bound {BOUND:.1%} per bin")


if __name__ == "__main__":
    main()
