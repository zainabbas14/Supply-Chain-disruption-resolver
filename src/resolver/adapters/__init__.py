"""Thin ports-and-adapters layer. App code depends on the protocols only; swapping emulators for
real Azure services (M4) is a config change, not a code change."""

from resolver.adapters.blob import BlobStore, get_blob_store
from resolver.adapters.queue import MessageQueue, get_queue

__all__ = ["BlobStore", "MessageQueue", "get_blob_store", "get_queue"]
