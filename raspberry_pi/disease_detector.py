"""Check a photo in squares, so small patches are not lost by shrinking the whole frame."""
from __future__ import annotations

from typing import Any

import cv2

# Labels that are never reported as a problem.
NOT_A_PROBLEM = ("healthy", "background")


def is_problem(label: str) -> bool:
    return not any(word in label.lower() for word in NOT_A_PROBLEM)


def tile_boxes(width: int, height: int, size: int) -> list[tuple[int, int, int, int]]:
    """Whole squares only, centred; survey photos overlap, so the thin border is seen in the next one."""
    columns, rows = width // size, height // size
    if not columns or not rows:
        raise ValueError(f"A {width}x{height} photo is smaller than one {size} px square")
    left, top = (width - columns * size) // 2, (height - rows * size) // 2
    return [(left + c * size, top + r * size, left + (c + 1) * size, top + (r + 1) * size)
            for r in range(rows) for c in range(columns)]


def check_tiles(classifier: Any, frame: Any, size: int, threshold: float, min_tiles: int) -> dict[str, Any]:
    """Return the overall label, its confidence, the squares behind it and a count per label."""
    results = [(box, classifier.predict(frame[box[1]:box[3], box[0]:box[2]]))
               for box in tile_boxes(frame.shape[1], frame.shape[0], size)]
    counts: dict[str, int] = {}
    for _, result in results:
        counts[result["label"]] = counts.get(result["label"], 0) + 1
    problems: dict[str, list] = {}
    for box, result in results:
        if is_problem(result["label"]) and result["confidence"] >= threshold:
            problems.setdefault(result["label"], []).append((box, result["confidence"]))
    label = max(problems, key=lambda name: len(problems[name]), default=None)
    if label and len(problems[label]) >= min_tiles:
        return {"label": label, "confidence": max(conf for _, conf in problems[label]), "problem": True,
                "boxes": [box for box, _ in problems[label]], "counts": counts}
    calm = [r for _, r in results if not is_problem(r["label"])] or [r for _, r in results]
    names = [r["label"] for r in calm]
    label = max(set(names), key=names.count)
    return {"label": label, "confidence": max(r["confidence"] for r in calm if r["label"] == label),
            "problem": False, "boxes": [], "counts": counts}


def mark(frame: Any, boxes: list[tuple[int, int, int, int]]) -> Any:
    """A copy with the suspicious squares outlined, for the review thumbnail."""
    marked = frame.copy()
    for x0, y0, x1, y1 in boxes:
        cv2.rectangle(marked, (x0 + 3, y0 + 3), (x1 - 4, y1 - 4), (0, 0, 255), 6)
    return marked
