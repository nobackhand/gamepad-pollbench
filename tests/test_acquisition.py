"""Messages from the reading process, and finding a controller again."""

from collections import deque

from pollbench.acquisition import apply_message, fresh_state
from pollbench.devices import DeviceInfo, find_again


def apply(*messages):
    sink, state = deque(), fresh_state()
    for m in messages:
        apply_message(m, sink, state)
    return list(sink), state


def test_batches_arrive_in_order():
    sink, state = apply(("ts", 0, [100, 200]), ("ts", 1, [300, None, 400]))
    assert sink == [100, 200, 300, None, 400]
    assert state["lost_batches"] == 0


def test_a_lost_batch_becomes_a_break():
    sink, state = apply(("ts", 0, [100]), ("ts", 3, [900]))
    assert sink == [100, None, 900]
    assert state["lost_batches"] == 2


def test_other_messages():
    sink, state = apply(("break",), ("status", "silent", "move a stick"), ("dropped", 4))
    assert sink == [None]
    assert (state["status"], state["status_detail"]) == ("silent", "move a stick")
    assert state["dropped"] == 4


def pad(path, serial="", vid=0x054C, **kw):
    return DeviceInfo(path=path, vid=vid, pid=0x0CE6, name="Pad", usage_page=1,
                      usage=5, is_known_pad=True, serial=serial, **kw)


def test_second_identical_controller_is_never_mistaken_for_the_first():
    mine = pad(b"port-1", other_paths=(b"port-2",))
    twin = pad(b"port-2")
    assert find_again(mine, [twin, pad(b"port-1")]).path == b"port-1"
    assert find_again(mine, [twin]) is None
    assert find_again(mine, [twin, pad(b"port-3")]).path == b"port-3"


def test_serial_number_decides_when_there_is_one():
    mine = pad(b"port-1", serial="A")
    others = [pad(b"port-3", serial="B"), pad(b"port-4", serial="A")]
    assert find_again(mine, others).path == b"port-4"
    assert find_again(mine, others[:1]) is None


def test_other_models_are_ignored():
    assert find_again(pad(b"port-1"), [pad(b"port-1", vid=0x1234)]) is None


def test_private_details_are_not_in_the_text_form():
    text = repr(pad(b"secret-path", serial="secret-serial"))
    assert "secret" not in text
