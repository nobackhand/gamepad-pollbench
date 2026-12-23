"""Made-up report times for the tests."""

import random

from pollbench.stats import Engine


def engine_with(interval_ns, n, jitter_ns=0, gap_every=0, gap_ns=0, counter=False,
                **engine_options):
    """An Engine fed with the warm-up and then n reports at a fixed spacing."""
    eng = Engine(**{"window": 1 << 16, **engine_options})
    rng = random.Random(42)
    ts = 1_000_000_000
    warm = max(64, int(0.7e9 / interval_ns) + 64)
    stream = []
    for i in range(warm + n):
        dt = interval_ns
        if jitter_ns:
            dt += rng.randint(-jitter_ns, jitter_ns)
        if gap_every and i > warm and (i - warm) % gap_every == 0:
            dt = gap_ns
        ts += dt
        stream.append((ts, i & 0xFF, i * 1000) if counter else ts)
    eng.feed(stream)
    return eng


def continue_with(eng, intervals_ns):
    """More reports after what the engine has already seen."""
    ts = eng._prev
    stream = []
    for dt in intervals_ns:
        ts += dt
        stream.append(ts)
    return eng.feed(stream)
