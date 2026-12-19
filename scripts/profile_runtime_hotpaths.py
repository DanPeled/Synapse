#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Profile the CPU-only runtime hot paths with deterministic sample data.

This uses ``cProfile`` on the same operations as
``scripts/benchmark_runtime_hotpaths.py``. It is a diagnostic tool for finding
which functions dominate a case; use the JSON benchmark for before/after
timing comparisons because profiler overhead changes absolute numbers.
"""

from __future__ import annotations

import argparse
import cProfile
import io
import pstats
import sys
from pathlib import Path

# Allow running from any checkout directory without installing the package.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from benchmark_runtime_hotpaths import _benchmarks  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--case",
        action="append",
        choices=sorted(_benchmarks()),
        help="case to profile; repeat for multiple cases (default: all)",
    )
    parser.add_argument("--iterations", type=int, default=200)
    parser.add_argument("--limit", type=int, default=30)
    args = parser.parse_args()

    benchmarks = _benchmarks()
    names = args.case or sorted(benchmarks)
    iterations = max(1, args.iterations)

    def run() -> None:
        for _ in range(iterations):
            for name in names:
                benchmarks[name]()

    profiler = cProfile.Profile()
    profiler.enable()
    try:
        run()
    finally:
        profiler.disable()

    stream = io.StringIO()
    stats = pstats.Stats(profiler, stream=stream).strip_dirs()
    stats.sort_stats("cumulative").print_stats(max(1, args.limit))
    print(f"Cases: {', '.join(names)}")
    print(f"Iterations per case: {iterations}")
    print(stream.getvalue())


if __name__ == "__main__":
    main()
