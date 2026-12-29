"""Common interface for all AnnaDrishta camera backends."""

from abc import ABC, abstractmethod

import numpy as np


class CameraInterface(ABC):
    """Camera backends return OpenCV-compatible BGR uint8 frames."""

    @abstractmethod
    def read(self, timeout: float = 1.0) -> np.ndarray | None:
        """Return the newest BGR frame, or None if no frame is available."""

    @abstractmethod
    def release(self) -> None:
        """Release camera resources."""
