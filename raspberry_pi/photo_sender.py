"""Send selected full-resolution photos to the PC in small, verifiable pieces."""
from __future__ import annotations

import base64
import hashlib
import logging
import queue
import threading
from pathlib import Path
from typing import Any, Callable

from .local_database import EdgeStore

LOG = logging.getLogger("agridrone.photos")
MAX_PHOTOS_PER_REQUEST = 50
# Small pieces let live telemetry through between them on a slow 4G link.
CHUNK_BYTES = 32 * 1024


class PhotoSender:
    def __init__(self, store: EdgeStore, publish: Callable[[dict[str, Any]], None]) -> None:
        self.store, self.publish = store, publish
        self.jobs: queue.Queue[str] = queue.Queue()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="photo-sender", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.thread.join(timeout=12)

    def request(self, image_ids: Any) -> int:
        if not isinstance(image_ids, list) or not image_ids or not all(isinstance(i, str) for i in image_ids):
            raise ValueError("Select at least one photo")
        wanted = list(dict.fromkeys(image_ids))
        if len(wanted) > MAX_PHOTOS_PER_REQUEST:
            raise ValueError(f"Select at most {MAX_PHOTOS_PER_REQUEST} photos at a time")
        for image_id in wanted:
            self.jobs.put(image_id)
        return len(wanted)

    def _run(self) -> None:
        while not self.stop_event.is_set():
            try:
                image_id = self.jobs.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._send(image_id)
            except Exception as exc:
                LOG.warning("Could not send photo %s: %s", image_id, exc)
                try:
                    self.publish({"image_id": image_id, "error": str(exc)})
                except Exception:
                    LOG.warning("Could not report the failed photo transfer")

    def _send(self, image_id: str) -> None:
        # Paths come only from the Pi's own records, never from the request.
        path = self.store.capture_path(image_id)
        if path is None:
            raise ValueError("The Pi has no record of this photo")
        if not Path(path).is_file():
            raise ValueError("The photo file is no longer on the Pi")
        data = Path(path).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        count = max(1, -(-len(data) // CHUNK_BYTES))
        for index in range(count):
            if self.stop_event.is_set():
                return
            piece = data[index * CHUNK_BYTES:(index + 1) * CHUNK_BYTES]
            self.publish({"image_id": image_id, "index": index, "count": count, "sha256": digest,
                          "data_b64": base64.b64encode(piece).decode("ascii")})
        LOG.info("Sent photo %s (%d bytes)", image_id, len(data))
