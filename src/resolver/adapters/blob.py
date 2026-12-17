from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Protocol

from resolver.config import Settings, get_settings


class BlobStore(Protocol):
    def put(self, key: str, data: bytes) -> None: ...
    def get(self, key: str) -> bytes: ...
    def append_line(self, key: str, line: str) -> None: ...
    def list(self, prefix: str = "") -> list[str]: ...


class LocalBlobStore:
    """Filesystem stand-in. Keys are POSIX paths relative to root."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if not p.is_relative_to(self.root.resolve()):
            raise ValueError(f"key escapes store root: {key}")
        return p

    def put(self, key: str, data: bytes) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def append_line(self, key: str, line: str) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(line.rstrip("\n") + "\n")

    def list(self, prefix: str = "") -> list[str]:
        base = self.root
        return sorted(
            str(p.relative_to(base)).replace("\\", "/")
            for p in base.rglob("*")
            if p.is_file() and str(p.relative_to(base)).replace("\\", "/").startswith(prefix)
        )


class AzureBlobStore:
    """Azure Blob (or Azurite). Uses append blobs for JSONL logs.

    Auth: connection string locally (Azurite); account URL + DefaultAzureCredential in Azure,
    which resolves to the Container App's managed identity - no secrets in config.
    """

    def __init__(self, container: str, connection_string: str = "", account_url: str = ""):
        from azure.storage.blob import BlobServiceClient

        if connection_string:
            svc = BlobServiceClient.from_connection_string(connection_string)
        elif account_url:
            from azure.identity import DefaultAzureCredential

            svc = BlobServiceClient(account_url, credential=DefaultAzureCredential())
        else:
            raise ValueError("AzureBlobStore needs a connection string or an account URL")
        self.container = svc.get_container_client(container)
        if not self.container.exists():
            self.container.create_container()
        self._append_ready: set[str] = set()

    def put(self, key: str, data: bytes) -> None:
        self.container.upload_blob(key, data, overwrite=True)

    def get(self, key: str) -> bytes:
        return self.container.download_blob(key).readall()

    def append_line(self, key: str, line: str) -> None:
        """Append one line to an append blob, creating it only if it doesn't exist.

        Bug found in Azure window 1 (2026-12-17): plain `create_append_blob()` *replaces* an
        existing blob, so every decision overwrote the last - 50 replayed requests left 1 line.
        `MatchConditions.IfMissing` (If-None-Match: *) makes creation conditional instead.
        """
        from azure.core import MatchConditions
        from azure.core.exceptions import ResourceExistsError, ResourceModifiedError

        blob = self.container.get_blob_client(key)
        if key not in self._append_ready:
            with contextlib.suppress(ResourceExistsError, ResourceModifiedError):
                blob.create_append_blob(match_condition=MatchConditions.IfMissing)
            self._append_ready.add(key)
        blob.append_block((line.rstrip("\n") + "\n").encode())

    def list(self, prefix: str = "") -> list[str]:
        return sorted(b.name for b in self.container.list_blobs(name_starts_with=prefix))


def get_blob_store(settings: Settings | None = None) -> BlobStore:
    s = settings or get_settings()
    if s.blob_backend == "azure":
        return AzureBlobStore(s.blob_container, s.blob_connection_string, s.blob_account_url)
    return LocalBlobStore(s.blob_local_root)
