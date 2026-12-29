"""Load a model the way the service does and time one full photo:
python check_model.py MODEL LABELS WIDTH HEIGHT TILE
"""
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raspberry_pi.camera.model_runner import TFLiteClassifier  # noqa: E402
from raspberry_pi.disease_detector import check_tiles  # noqa: E402

model, labels, (width, height, tile) = sys.argv[1], sys.argv[2], map(int, sys.argv[3:6])
classifier = TFLiteClassifier(model, labels)
photo = np.random.default_rng(0).integers(0, 255, (height, width, 3), np.uint8)
times = []
for _ in range(4):
    started = time.perf_counter()
    result = check_tiles(classifier, photo, tile, 0.72, 2)
    times.append(time.perf_counter() - started)
print(f"Model OK: labels {classifier.labels}, {sum(result['counts'].values())} squares per photo, "
      f"{min(times[1:]):.2f} s per photo")
