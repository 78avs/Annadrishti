"""Build prototype training squares from public datasets, until labelled drone photos exist.

    python build_wheat_training_set.py --rust RUST_FOLDER --weedsgalore ZIP --rugd TAR --output PHOTOS

The IARI wheat leaves are cut out on black, which a model would learn instead of the disease. So
healthy and rusty leaves are pasted, in the same way, onto the same real ground photos that are used
for background. Leaves and grounds are divided into train, tune and test before any pasting.
Test squares are made at fixed leaf widths, given in the file name as __leafNN (pixels).

What the model sees depends on how many pixels wide a leaf is, not on the camera itself. The default
range suits a 5 MP Pi camera (OV5647) flown at about 1.5 to 5 m, with its noise and motion blur.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import math
import re
import tarfile
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np

SIZE = 224
SPRITE_WIDTH = 110
TRAIN_WIDTHS = (4, 45)
TEST_WIDTHS = (5, 7, 10, 15, 20, 30)
CLOSE_UPS = 0.08  # share of wheat squares showing the inside of one leaf
PASTED_SCRAPS = 0.35  # share of background squares with leaf-shaped scraps of other ground
PARTS = {"test": "test", "val": "tune", "train": "train"}  # test first, so copies are dropped from train
SKIP_DATES = ("2023-06-15",)  # strong colour cast


def load_leaves(root: Path, only: str) -> dict[str, dict[str, list[np.ndarray]]]:
    """Leaf cut-outs with transparency, all scaled to the same leaf width."""
    leaves, seen = {part: {"healthy": [], "anomaly": []} for part in PARTS.values()}, set()
    for source, part in PARTS.items():
        for folder, name in (("control", "healthy"), ("diseased", "anomaly")):
            for path in sorted((root / source / folder).glob("*.jpg")):
                data = path.read_bytes()
                digest = hashlib.sha256(data).hexdigest()
                if digest in seen:
                    continue
                seen.add(digest)
                if part != only:
                    continue
                leaf = cut_out(cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_REDUCED_COLOR_2))
                if leaf is not None:
                    leaves[part][name].append(leaf)
    return leaves


def cut_out(image: np.ndarray) -> np.ndarray | None:
    mask = (cv2.GaussianBlur(image, (5, 5), 0).max(2) > 28).astype(np.uint8)
    count, regions, stats, _ = cv2.connectedComponentsWithStats(mask)
    if count < 2:
        return None
    biggest = 1 + int(stats[1:, cv2.CC_STAT_AREA].argmax())
    mask = (regions == biggest).astype(np.uint8)
    points = cv2.findNonZero(mask)
    (cx, cy), (w, h), angle = cv2.minAreaRect(points)
    if w > h:
        w, h, angle = h, w, angle + 90
    if w < 40:
        return None
    turn = cv2.getRotationMatrix2D((cx, cy), angle, SPRITE_WIDTH / w)
    size = (SPRITE_WIDTH, int(h * SPRITE_WIDTH / w))
    turn[:, 2] += (size[0] / 2 - cx, size[1] / 2 - cy)
    leaf = cv2.warpAffine(image, turn, size, flags=cv2.INTER_AREA)
    alpha = cv2.warpAffine(cv2.erode(mask, np.ones((3, 3), np.uint8)) * 255, turn, size, flags=cv2.INTER_LINEAR)
    return np.dstack([leaf, alpha])


def load_grounds(weeds: Path, rugd: Path, only: str | None = None) -> dict[str, dict[str, list[np.ndarray]]]:
    """Bare field soil seen from a drone, and paths, gravel, grass and trees seen from the ground."""
    grounds = {part: {"soil": [], "scene": []} for part in PARTS.values()}
    with zipfile.ZipFile(weeds) as archive:
        for source, part in PARTS.items():
            if only not in (None, part):
                continue
            for name in archive.read(f"weedsgalore-dataset/splits/{source}.txt").decode().split():
                date = name.split("_")[0]
                if date in SKIP_DATES:
                    continue
                read = lambda path: cv2.imdecode(np.frombuffer(archive.read(path), np.uint8), cv2.IMREAD_UNCHANGED)
                image = np.dstack([read(f"weedsgalore-dataset/{date}/images/{name}_{band}.png") for band in "BGR"])
                image = (image.astype(np.float32) * 255 / np.percentile(image, 99.5)).clip(0, 255).astype(np.uint8)
                plants = read(f"weedsgalore-dataset/{date}/semantics/{name}.png") > 0
                for y in range(0, 600 - SIZE + 1, 94):
                    for x in range(0, 600 - SIZE + 1, 94):
                        if plants[y:y + SIZE, x:x + SIZE].mean() < 0.03:
                            grounds[part]["soil"].append(image[y:y + SIZE, x:x + SIZE])
    with tarfile.open(rugd) as archive:
        for member in archive:
            match = re.fullmatch(r"(train|val|test)/img/.*\.png", member.name)
            if match and only in (None, PARTS[match[1]]):
                image = cv2.imdecode(np.frombuffer(archive.extractfile(member).read(), np.uint8), cv2.IMREAD_COLOR)
                grounds[PARTS[match[1]]]["scene"].append(image)
    return grounds


def ground(rng: np.random.Generator, choices: dict[str, list[np.ndarray]]) -> np.ndarray:
    image = choices["soil" if rng.random() < 0.65 else "scene"]
    image = image[rng.integers(len(image))]
    if image.shape[0] > SIZE:
        side = int(rng.integers(SIZE, min(image.shape[:2]) + 1))
        y, x = rng.integers(image.shape[0] - side + 1), rng.integers(image.shape[1] - side + 1)
        image = cv2.resize(image[y:y + side, x:x + side], (SIZE, SIZE), interpolation=cv2.INTER_AREA)
    image = np.rot90(image, rng.integers(4))
    return image[:, ::-1].astype(np.float32) if rng.random() < 0.5 else image.astype(np.float32)


def pointed(rng: np.random.Generator, leaf: np.ndarray) -> np.ndarray:
    """Narrow the ends, so leaves do not finish in a straight cut."""
    h, w = leaf.shape[:2]
    along = np.linspace(0, 1, h)[:, None]
    tip, base = rng.uniform(0.15, 0.5), rng.uniform(0.05, 0.2)
    half = np.minimum(1, np.minimum((along / tip) ** 0.7, 0.35 + 0.65 * (1 - along) / base))
    across = np.abs(np.linspace(-1, 1, w))[None]
    leaf = leaf.copy()
    leaf[..., 3] = leaf[..., 3] * np.clip((half - across) * w / 4 + 0.5, 0, 1)
    return leaf


def add_leaves(rng: np.random.Generator, image: np.ndarray, leaves: dict[str, list[np.ndarray]],
               anomaly: bool, width: float, scrap: np.ndarray | None = None) -> np.ndarray:
    """Cover part or all of the square. In an anomaly square most leaves are rusty.

    With scrap, the same shapes are filled with pieces of other ground instead: still background.
    """
    image, covered = image.copy(), np.zeros((SIZE, SIZE), bool)
    dense = rng.random() < 0.4
    target = rng.uniform(0.95, 0.995) if dense else rng.uniform(0.3, 0.95)
    if scrap is not None:
        target = rng.uniform(0.05, 0.6)
    main, spread, rusty = rng.uniform(0, 360), rng.uniform(8, 60), rng.uniform(0.6, 1.0)
    light, shadow = rng.uniform(0.9, 1.7), rng.uniform(0.15, 0.6)
    move = rng.uniform(-0.6, 0.6, 2) * width
    for number in range(6000):
        if number % 20 == 0 and covered.mean() >= target:
            break
        kind = "anomaly" if anomaly and (number == 0 or rng.random() < rusty) else "healthy"
        leaf = pointed(rng, leaves[kind][rng.integers(len(leaves[kind]))])
        scale = width * rng.uniform(0.7, 1.25) / SPRITE_WIDTH
        small = cv2.resize(leaf, None, fx=scale, fy=scale * rng.uniform(1.2, 3.0), interpolation=cv2.INTER_AREA)
        h, w = small.shape[:2]
        half = math.ceil(math.hypot(h, w) / 2) + 2
        turn = cv2.getRotationMatrix2D((w / 2, h / 2), main + rng.normal(0, spread), 1)
        turn[:, 2] += (half - w / 2, half - h / 2)
        # Colour is weighted by transparency first, so the black surround cannot leak into the edge.
        weight = small[..., 3:].astype(np.float32) / 255
        turned = cv2.warpAffine(np.dstack([small[..., :3] * weight, weight]), turn, (2 * half, 2 * half))
        inside = half // 2
        cx, cy = rng.integers(-inside, SIZE + inside, 2) if number else rng.integers(SIZE // 4, 3 * SIZE // 4, 2)

        def window(x: int, y: int):
            x0, y0, x1, y1 = max(0, x - half), max(0, y - half), min(SIZE, x + half), min(SIZE, y + half)
            if x0 >= x1 or y0 >= y1:
                return None
            return (slice(y0, y1), slice(x0, x1)), turned[y0 - y + half:y1 - y + half, x0 - x + half:x1 - x + half]
        below, here = window(cx + int(move[0]), cy + int(move[1])), window(cx, cy)
        if below:
            image[below[0]] *= 1 - shadow * below[1][..., 3:]
        if here:
            place, part = here
            fill = part[..., :3] * light if scrap is None else scrap[place] * part[..., 3:]
            image[place] = image[place] * (1 - part[..., 3:]) + fill * rng.uniform(0.7, 1.15)
            covered[place] |= part[..., 3] > 0.5
    return image


def close_up(rng: np.random.Generator, leaves: list[np.ndarray], rusty: bool) -> np.ndarray | None:
    """The inside of one leaf, with nothing pasted. A rusty one must show some rust."""
    for _ in range(40):
        leaf = leaves[rng.integers(len(leaves))]
        side = int(rng.integers(50, 85))
        if leaf.shape[0] <= side:
            continue
        y, x = rng.integers(leaf.shape[0] - side), rng.integers(SPRITE_WIDTH - side)
        part = leaf[y:y + side, x:x + side]
        colour = part[..., :3].astype(np.float32)
        rust = ((colour[..., 2] > colour[..., 1] * 1.08) & (colour[..., 2] > 60)).mean()
        if part[..., 3].min() > 200 and (rust > 0.03 if rusty else True):
            square = cv2.resize(colour, (SIZE, SIZE), interpolation=cv2.INTER_CUBIC)
            return np.rot90(square, rng.integers(4)).copy() * rng.uniform(0.9, 1.7)
    return None


def finish(rng: np.random.Generator, image: np.ndarray) -> np.ndarray:
    """The same camera effects for every class: light, colour, movement, focus and noise."""
    slope = np.linspace(-1, 1, SIZE, dtype=np.float32) * rng.uniform(0, 0.15)
    image = image * (1 + (slope[None, :, None] if rng.random() < 0.5 else slope[:, None, None]))
    image = image * rng.uniform(0.7, 1.25) * rng.uniform(0.92, 1.08, 3)
    if rng.random() < 0.5:  # drone movement during the exposure
        length, angle = rng.uniform(1, 5), rng.uniform(0, math.pi)
        kernel = np.zeros((9, 9), np.float32)
        end = (math.cos(angle) * length / 2, math.sin(angle) * length / 2)
        cv2.line(kernel, *[(round((4 + sign * end[0]) * 16), round((4 + sign * end[1]) * 16)) for sign in (-1, 1)], 1, 1, cv2.LINE_AA, 4)
        image = cv2.filter2D(image, -1, kernel / kernel.sum())
    if rng.random() < 0.5:
        image = cv2.GaussianBlur(image, (0, 0), rng.uniform(0.3, 0.9))
    return (image + rng.normal(0, rng.uniform(1.5, 6), image.shape)).clip(0, 255).astype(np.uint8)


def make(job: tuple) -> str:
    """Make every square of one class in one part."""
    args, part, name = job
    cv2.setNumThreads(1)
    leaves, grounds = load_leaves(args.rust, part)[part], load_grounds(args.weedsgalore, args.rugd, part)[part]
    rng = np.random.default_rng([("train", "tune", "test").index(part), ("healthy", "anomaly", "background").index(name)])
    if part == "test":
        widths = [w for w in TEST_WIDTHS for _ in range(args.test)]
    else:
        widths = np.exp(rng.uniform(*np.log(TRAIN_WIDTHS), getattr(args, part)))
    folder = args.output / part / name
    folder.mkdir(parents=True)
    for i, width in enumerate(widths):
        image, label = ground(rng, grounds), ""
        if name == "background":
            if rng.random() < PASTED_SCRAPS:
                image = add_leaves(rng, image, leaves, False, width, scrap=ground(rng, grounds))
        else:
            close = close_up(rng, leaves[name], name == "anomaly") if part != "test" and rng.random() < CLOSE_UPS else None
            image = close if close is not None else add_leaves(rng, image, leaves, name == "anomaly", width)
            label = f"__leaf{width:02d}" if part == "test" else ""
        cv2.imwrite(str(folder / f"{name}{i:05d}{label}.jpg"), finish(rng, image), [cv2.IMWRITE_JPEG_QUALITY, 92])
    return f"{part} {name}: {len(widths)} squares from " + str({k: len(v) for k, v in {**leaves, **grounds}.items()})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rust", type=Path, required=True, help="folder holding train, val and test")
    parser.add_argument("--weedsgalore", type=Path, required=True)
    parser.add_argument("--rugd", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--train", type=int, default=2000, help="training squares per class")
    parser.add_argument("--tune", type=int, default=250)
    parser.add_argument("--test", type=int, default=100, help="test squares per class and leaf width")
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        raise SystemExit(f"{args.output} is not empty; choose a new folder")

    jobs = [(args, part, name) for part in ("train", "tune", "test") for name in ("healthy", "anomaly", "background")]
    with ProcessPoolExecutor(4) as pool:
        for line in pool.map(make, jobs):
            print(line, flush=True)


if __name__ == "__main__":
    main()
