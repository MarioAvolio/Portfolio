"""Uploaded files behind a tiny interface; a cloud object store would replace this class."""

import os
import uuid
from pathlib import Path


class BlobStore:
    """Files in a shared volume, addressed by generated keys only."""

    def __init__(self, root: str | None = None) -> None:
        self._root = Path(root or os.environ.get("BLOB_DIR", "/data/blobs"))

    def put(self, data: bytes) -> str:
        key = uuid.uuid4().hex
        self._root.mkdir(parents=True, exist_ok=True)
        (self._root / key).write_bytes(data)
        return key

    def get(self, key: str) -> bytes:
        # A key is what put() returned; anything else is not a path into the volume.
        return (self._root / uuid.UUID(key).hex).read_bytes()
