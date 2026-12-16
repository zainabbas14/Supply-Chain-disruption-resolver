import pytest

from resolver.adapters.blob import LocalBlobStore
from resolver.adapters.queue import InMemoryQueue


def test_local_blob_roundtrip(tmp_path):
    s = LocalBlobStore(tmp_path)
    s.put("a/b.bin", b"x")
    s.append_line("logs/dt=1/x.jsonl", '{"a":1}')
    s.append_line("logs/dt=1/x.jsonl", '{"a":2}')
    assert s.get("a/b.bin") == b"x"
    assert s.get("logs/dt=1/x.jsonl").decode().splitlines() == ['{"a":1}', '{"a":2}']
    assert s.list("logs/") == ["logs/dt=1/x.jsonl"]


def test_local_blob_rejects_path_traversal(tmp_path):
    with pytest.raises(ValueError):
        LocalBlobStore(tmp_path / "root").put("../escape.txt", b"no")


def test_in_memory_queue_fifo_and_dead_letter():
    q = InMemoryQueue()
    q.send("n", {"i": 1})
    q.send("n", {"i": 2})
    msgs = q.receive("n", max_messages=1)
    assert [m.body["i"] for m in msgs] == [1]
    q.dead_letter("n", msgs[0], "bad")
    assert q.dead["n"] == [({"i": 1}, "bad")]
    assert q.depth("n") == 1
