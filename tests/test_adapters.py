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


def test_azure_append_creates_blob_only_if_missing():
    """Regression (Azure window 1): appends must accumulate, not overwrite."""
    from azure.core import MatchConditions
    from azure.core.exceptions import ResourceExistsError

    from resolver.adapters.blob import AzureBlobStore

    class FakeBlob:
        def __init__(self, store, key):
            self.store, self.key = store, key

        def create_append_blob(self, match_condition=None):
            assert match_condition is MatchConditions.IfMissing
            if self.key in self.store:
                raise ResourceExistsError("exists")
            self.store[self.key] = b""

        def append_block(self, data):
            self.store[self.key] += data

    class FakeContainer:
        def __init__(self):
            self.blobs = {}

        def get_blob_client(self, key):
            return FakeBlob(self.blobs, key)

    s = AzureBlobStore.__new__(AzureBlobStore)
    s.container, s._append_ready = FakeContainer(), set()
    for i in range(3):
        s.append_line("inference/x.jsonl", f'{{"i":{i}}}')
    s2 = AzureBlobStore.__new__(AzureBlobStore)  # a second replica / restart, same blob
    s2.container, s2._append_ready = s.container, set()
    s2.append_line("inference/x.jsonl", '{"i":3}')
    assert s.container.blobs["inference/x.jsonl"].decode().splitlines() == [
        '{"i":0}', '{"i":1}', '{"i":2}', '{"i":3}']
