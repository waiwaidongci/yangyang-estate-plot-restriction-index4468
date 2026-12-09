"""Performance contract: 2000 plots, P95 read <= 400 ms, memory <= 96 MiB.

The dataset is built from integer-coordinate rectangles with corridor cuts,
exercising the same exact slab arithmetic and correction-chain logic as
production evidence. Run directly: python3 tests/perf_restriction_scale.py
"""
import json
import os
import resource
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from service.application import Application  # noqa: E402
from service.domain import workflow  # noqa: E402

PLOTS = 2000
ENTRIES_PER_PACKET = 150
P95_LIMIT_MS = 400
MEMORY_LIMIT_MIB = 96


def rect(x1, y1, x2, y2):
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


def build_packets():
    entries = []
    for index in range(PLOTS):
        plot = f'plot-{index:04d}'
        entries.append({'id': f'{plot}-r', 'plot': plot, 'polygon': rect(0, 0, 10, 10),
                        'mode': 'restricted', 'order': 'scale order'})
        corridor_width = (index % 8) + 1
        entries.append({'id': f'{plot}-c', 'plot': plot,
                        'polygon': rect(0, 0, corridor_width, 10), 'mode': 'corridor',
                        'corrects': f'{plot}-r', 'order': 'scale order'})
    packets = []
    for start in range(0, len(entries), ENTRIES_PER_PACKET):
        chunk = entries[start:start + ENTRIES_PER_PACKET]
        packets.append({'packet': f'packet-{start // ENTRIES_PER_PACKET:02d}',
                        'source': f'scale survey {start}', 'entries': chunk})
    return packets


def percentile(samples, pct):
    ordered = sorted(samples)
    return ordered[min(len(ordered) - 1, int(round((pct / 100) * len(ordered))) - 1)]


def main():
    directory = tempfile.mkdtemp()
    db_path = Path(directory) / 'scale.sqlite3'
    app = Application(db_path, workflow.configure, workflow.ACTIONS)
    packets = build_packets()
    expected = 0
    for packet in packets:
        app.dispatch('stage-plot-survey', packet)
        app.dispatch('publish-plot-map', {'packet': packet['packet'], 'expected_version': expected})
        expected += 1

    # Warm the interpreter caches, then measure full-site readback latency.
    app.dispatch('plot-restriction-index', {'limit': 500})
    samples = []
    for _ in range(40):
        began = time.perf_counter()
        result = app.dispatch('plot-restriction-index', {'limit': PLOTS})[0]
        samples.append((time.perf_counter() - began) * 1000)
        assert len(result['plots']) == PLOTS
    p95 = percentile(samples, 95)
    peak_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    site = result['site']
    print(json.dumps({
        'plots': PLOTS,
        'samples': len(samples),
        'p95_ms': round(p95, 2),
        'max_ms': round(max(samples), 2),
        'peak_memory_mib': round(peak_mib, 2),
        'site': site,
    }, indent=2))
    if p95 > P95_LIMIT_MS:
        print(f'FAIL: P95 {p95:.1f} ms exceeds {P95_LIMIT_MS} ms')
        return 1
    if peak_mib > MEMORY_LIMIT_MIB:
        print(f'FAIL: peak memory {peak_mib:.1f} MiB exceeds {MEMORY_LIMIT_MIB} MiB')
        return 1
    print(f'PASS: P95 {p95:.1f} ms <= {P95_LIMIT_MS} ms, peak {peak_mib:.1f} MiB <= {MEMORY_LIMIT_MIB} MiB')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
