"""Fetch a model file before the server starts (M8: init container of the llama Container App).

  python -m resolver.serving.fetch_model blob://models/extractor/v3.gguf /models/extractor.gguf
  python -m resolver.serving.fetch_model https://huggingface.co/<you>/<repo>/resolve/main/x.gguf \
      /models/extractor.gguf

blob:// reads the app's private storage with its managed identity over the private endpoint,
like the breach model. The file is streamed to disk (a GGUF is ~1 GB; the init container has
0.5 GiB of memory) and written atomically, so llama.cpp never sees a half-written model.
"""

from __future__ import annotations

import hashlib
import os
import sys
import time
from pathlib import Path

CHUNK = 4 * 1024 * 1024


def _from_blob(uri: str, tmp: Path) -> None:
    from resolver.config import get_settings

    s = get_settings()
    container, _, key = uri.removeprefix("blob://").partition("/")
    if not container or not key:
        raise ValueError(f"expected blob://<container>/<path>, got {uri!r}")
    if s.blob_backend == "local":
        src = Path(s.blob_local_root) / container / key
        with src.open("rb") as fin, tmp.open("wb") as fout:
            while chunk := fin.read(CHUNK):
                fout.write(chunk)
        return
    from azure.identity import DefaultAzureCredential
    from azure.storage.blob import BlobClient

    client = BlobClient(s.blob_account_url, container, key, credential=DefaultAzureCredential())
    with tmp.open("wb") as fout:
        client.download_blob(max_concurrency=4).readinto(fout)


def _from_https(url: str, tmp: Path) -> None:
    import httpx

    headers = {}
    if token := os.environ.get("MODEL_FETCH_TOKEN"):  # e.g. a private Hugging Face repo
        headers["Authorization"] = f"Bearer {token}"
    with httpx.stream("GET", url, headers=headers, follow_redirects=True, timeout=120) as r:
        r.raise_for_status()
        with tmp.open("wb") as fout:
            for chunk in r.iter_bytes(CHUNK):
                fout.write(chunk)


def fetch(src: str, dst: str | Path) -> dict:
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".part")
    t0 = time.time()
    if src.startswith("blob://"):
        _from_blob(src, tmp)
    elif src.startswith("https://"):
        _from_https(src, tmp)
    else:
        raise ValueError(f"unsupported source {src!r} (blob:// or https://)")
    md5 = hashlib.md5(usedforsecurity=False)
    with tmp.open("rb") as f:
        while chunk := f.read(CHUNK):
            md5.update(chunk)
    tmp.replace(dst)
    return {"src": src, "dst": str(dst), "bytes": dst.stat().st_size, "md5": md5.hexdigest(),
            "seconds": round(time.time() - t0, 1)}


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        raise SystemExit("usage: python -m resolver.serving.fetch_model <src> <dst>")
    # the md5 lands in the Container App log: compare with `md5sum models/extractor-v3.gguf`
    print(fetch(args[0], args[1]), flush=True)


if __name__ == "__main__":
    main()
