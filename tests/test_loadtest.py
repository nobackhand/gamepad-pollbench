"""loadtest: the conclusion from two measurements."""

from pollbench.loadtest import EXIT_CODES, loadtest_verdict
from pollbench.stats import Snapshot


def snap(**kw):
    return Snapshot(**{"median_hz": 8000, "mean_hz": 8000, "nominal": 8000,
                       "n_window": 16384, "n_total": 240_000, "jitter_us": 10,
                       "dev_state": "active", "dev_checked": 200_000, **kw})


def code(idle, load):
    style, text, c = loadtest_verdict(idle, load, 8000)
    assert c in EXIT_CODES
    return c, text


def test_nothing_lost_and_same_rate_holds():
    c, text = code(snap(), snap(jitter_us=80, big_gaps=50))
    assert c == "holds" and "None of 200,000" in text


def test_losses_only_under_load():
    c, text = code(snap(), snap(dev_missed=400))
    assert c == "collapsed" and "400 of" in text


def test_losses_before_the_load():
    c, text = code(snap(dev_missed=50), snap(dev_missed=50))
    assert c == "inconclusive" and "before the load" in text


def test_counter_lost_under_load():
    assert code(snap(), snap(dev_state="disabled"))[0] == "inconclusive"


def test_much_slower_is_never_holding():
    for state in ("active", "off"):
        c, text = code(snap(dev_state=state), snap(dev_state=state, median_hz=1000))
        assert c == "collapsed" and "SLOWER" in text


def test_without_a_counter_the_rate_decides():
    c, text = code(snap(dev_state="off"), snap(dev_state="off", median_hz=7950))
    assert c == "holds" and "went missing" not in text


def test_too_little_data():
    assert code(snap(), snap(n_window=0, median_hz=0))[0] == "inconclusive"
