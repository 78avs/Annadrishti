"""Train the healthy / anomaly / background model and export it for the Raspberry Pi.

    python train_model.py --photos PHOTOS --output MODEL_FOLDER

PHOTOS holds one folder per class: healthy, anomaly and background (subfolders are fine).
If it holds train, tune and test folders with those classes inside, that division is used as it is.
The output has the Pi model, labels.json and report.txt. Every result in the report comes from
the exported Pi model on test photos that were not used for training or tuning.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

CLASSES = ["anomaly", "background", "healthy"]
PHOTO_TYPES = {".jpg", ".jpeg", ".png"}
SIZE, STORED = 224, 256
MIN_PHOTOS = 30
CROPS_PER_TRAINING_PHOTO = 4
SEED = 7
BATCH = 16  # keeps training inside a 4 GB graphics card
EDGE = (STORED - SIZE) // 2


def find_photos(root: Path) -> list[dict]:
    """One entry per image. Exact copies are dropped, and squares from one photo share a group."""
    found, seen = [], {}
    for index, name in enumerate(CLASSES):
        # Named squares first, so a renamed copy cannot replace one and hide which photo it came from.
        for path in sorted((root / name).rglob("*"), key=lambda p: ("__tile" not in p.stem, str(p))):
            if path.suffix.lower() not in PHOTO_TYPES:
                continue
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest in seen:
                if seen[digest] != index:
                    raise SystemExit(f"The same photo is in two classes: {path}")
                continue
            seen[digest] = index
            # Tiles share their photo's name even when sorted into different class folders.
            tiled = re.sub(r"__tile\d+$", "", path.stem)
            group = f"photo:{tiled}" if tiled != path.stem else f"{name}:{path.relative_to(root)}"
            found.append({"path": path, "label": index, "group": group})
    return found


def split(photos: list[dict]) -> dict[str, list[dict]]:
    """About 70% training, 15% tuning and 15% test, by group and balanced over the classes."""
    groups: dict[str, list[dict]] = {}
    for photo in photos:
        groups.setdefault(photo["group"], []).append(photo)
    parts: dict[str, list[dict]] = {"train": [], "tune": [], "test": []}
    by_kind: dict[tuple, list[str]] = {}
    for key, members in groups.items():
        by_kind.setdefault(tuple(sorted({m["label"] for m in members})), []).append(key)
    rng = random.Random(SEED)
    for kind in sorted(by_kind):
        keys = sorted(by_kind[kind])
        rng.shuffle(keys)
        for i, key in enumerate(keys):
            place = (i + 0.5) / len(keys)
            parts["test" if place < 0.15 else "tune" if place < 0.30 else "train"].extend(groups[key])
    return parts


def find_parts(root: Path) -> dict[str, list[dict]]:
    if not (root / "train").is_dir():
        return split(find_photos(root))
    parts = {part: find_photos(root / part) for part in ("train", "tune", "test")}
    digests = [{hashlib.sha256(p["path"].read_bytes()).hexdigest() for p in members} for members in parts.values()]
    if len(set.union(*digests)) != sum(map(len, digests)):
        raise SystemExit("The same photo is in more than one of train, tune and test")
    return parts


def crops(path: Path, count: int, rng: random.Random) -> list[np.ndarray]:
    """count=0 gives the middle square; otherwise random squares at different zoom levels."""
    image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    short = min(image.size)
    if image.size == (SIZE, SIZE):  # already what the Pi sees: add a mirrored edge instead of resampling
        return [np.pad(np.asarray(image, np.uint8), ((EDGE, EDGE), (EDGE, EDGE), (0, 0)), "reflect")]
    sides = [short] if not count else [short] + [int(short * rng.uniform(0.5, 1.0)) for _ in range(count - 1)]
    if count and short <= SIZE * 1.5:  # already a small square, so zooming would only blur it
        sides = [short]
    result = []
    for side in sides:
        x = rng.randint(0, image.width - side) if count else (image.width - side) // 2
        y = rng.randint(0, image.height - side) if count else (image.height - side) // 2
        square = image.crop((x, y, x + side, y + side)).resize((STORED, STORED), Image.Resampling.BOX if side > STORED else Image.Resampling.BICUBIC)
        result.append(np.asarray(square, np.uint8))
    return result


def load(photos: list[dict], count: int) -> tuple[np.ndarray, np.ndarray]:
    rng, images, labels = random.Random(SEED), [], []
    for photo in photos:
        for square in crops(photo["path"], count, rng):
            images.append(square)
            labels.append(photo["label"])
    return np.stack(images), np.array(labels)


def by_leaf_width(parts: list[dict], scores: np.ndarray, threshold: float) -> dict[str, dict]:
    """Separate results for test squares whose names end in __leafNN."""
    widths = [m[1] if (m := re.search(r"__leaf(\d+)$", p["path"].stem)) else None for p in parts]
    truth = np.array([p["label"] for p in parts])
    return {w: summarise(truth[pick], scores[pick], threshold)
            for w in sorted({w for w in widths if w}) for pick in [np.array([x == w for x in widths])]}


def summarise(truth: np.ndarray, scores: np.ndarray, threshold: float) -> dict:
    predicted, anomaly = scores.argmax(1), CLASSES.index("anomaly")
    matrix = np.zeros((3, 3), int)
    np.add.at(matrix, (truth, predicted), 1)
    flagged = (predicted == anomaly) & (scores[:, anomaly] >= threshold)
    others = truth != anomaly
    return {"photos": len(truth), "correct": float((predicted == truth).mean()), "matrix": matrix.tolist(),
            "threshold": threshold, "anomalies": int((~others).sum()), "found": int((flagged & ~others).sum()),
            "normal": int(others.sum()), "false_alarms": int((flagged & others).sum())}


def report_text(result: dict, counts: dict) -> str:
    lines = ["Healthy / anomaly / background model", "", "Photos per class (training / tuning / test):"]
    lines += [f"  {name:<11}" + " / ".join(str(counts[part][i]) for part in ("train", "tune", "test"))
              for i, name in enumerate(CLASSES)]
    lines += ["", f"Test photos named correctly: {result['correct']:.1%} of {result['photos']}",
              f"Before shrinking for the Pi: {result['correct_before_export']:.1%} "
              f"(scores moved by {result['export_score_change']:.3f} on average)",
              f"Anomalies found:  {result['found']} of {result['anomalies']}",
              f"False alarms:     {result['false_alarms']} of {result['normal']} healthy and background photos",
              f"(an alarm needs a score of at least {result['threshold']})", "",
              "Rows are the true class, columns what the model said:",
              " " * 13 + "".join(f"{name:>12}" for name in CLASSES)]
    lines += [f"  {name:<11}" + "".join(f"{n:>12}" for n in result["matrix"][i]) for i, name in enumerate(CLASSES)]
    if result["by_leaf_width"]:
        lines += ["", "By leaf width in the photo:   anomalies found   healthy flagged"]
        lines += [f"  {int(w):>3} pixels {r['found']:>18} of {r['anomalies']} {r['false_alarms']:>10} of {r['normal']}"
                  for w, r in result["by_leaf_width"].items()]
    lines += ["", "These results only describe photos like the ones used here. Ground-level leaf photos do not",
              "show how well the model works from the drone; test it on labelled drone photos first."]
    return "\n".join(lines) + "\n"


def centre(images: np.ndarray) -> np.ndarray:
    return images[:, EDGE:EDGE + SIZE, EDGE:EDGE + SIZE]


def fit_model(parts: dict[str, list[dict]], epochs: int, weights: str | None, target: Path) -> None:
    """Train on the graphics card (or the processor if there is none) and save the Keras model.

    Runs in its own process: Keras uses PyTorch here, because TensorFlow has no GPU support on Windows.
    """
    import keras
    import torch
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print("Training on", torch.cuda.get_device_name(0) if device == "cuda" else "the processor (no GPU found)", flush=True)
    keras.utils.set_random_seed(SEED)
    train_x, train_y = load(parts["train"], CROPS_PER_TRAINING_PHOTO)
    tune_x, tune_y = load(parts["tune"], 0)
    train_x, train_y = torch.from_numpy(train_x), torch.from_numpy(train_y)
    tune_x, tune_y = torch.from_numpy(centre(tune_x).copy()), torch.from_numpy(tune_y)

    base = keras.applications.MobileNetV2(input_shape=(SIZE, SIZE, 3), include_top=False, pooling="avg", weights=weights)
    inputs = keras.Input((SIZE, SIZE, 3))
    x = base(keras.layers.Rescaling(1 / 127.5, offset=-1)(inputs), training=False)
    model = keras.Model(inputs, keras.layers.Dense(3, activation="softmax")(keras.layers.Dropout(0.3)(x)))
    model.to(device)
    amounts = torch.bincount(train_y, minlength=3).float()
    balance = (len(train_y) / (3 * amounts)).to(device)
    steps = torch.arange(SIZE, device=device)

    def vary(x):
        """Random position, mirror, light and a very small colour change: yellowing is the signal."""
        n = len(x)
        rows, columns = (torch.randint(0, STORED - SIZE + 1, (n, 1), device=device) + steps for _ in range(2))
        rows = torch.where(torch.rand(n, 1, device=device) < 0.5, rows, rows.flip(1))
        columns = torch.where(torch.rand(n, 1, device=device) < 0.5, columns, columns.flip(1))
        x = x[torch.arange(n, device=device)[:, None, None], rows[:, :, None], columns[:, None, :]].float()

        def between(low, high, channels=1):
            return low + (high - low) * torch.rand(n, 1, 1, channels, device=device)
        mean = x.mean((1, 2, 3), keepdim=True)
        x = (x - mean) * between(0.8, 1.2) + mean + between(-30, 30)
        return (x * between(0.96, 1.04, 3)).clamp(0, 255)

    def loss_of(output, truth):
        return torch.nn.functional.nll_loss(output.clamp_min(1e-7).log(), truth, weight=balance)

    def tune_score() -> tuple[float, float]:
        with torch.no_grad():
            output = torch.cat([model(tune_x[i:i + BATCH].to(device).float(), training=False)
                                for i in range(0, len(tune_x), BATCH)])
        truth = tune_y.to(device)
        return float(loss_of(output, truth)), float((output.argmax(1) == truth).float().mean())

    def fit(rate: float, rounds: int) -> None:
        learned = [variable.value for variable in model.trainable_variables]
        optimizer = torch.optim.Adam(learned, lr=rate)
        best, best_weights, waited = float("inf"), None, 0
        if device == "cuda":
            torch.cuda.empty_cache()
            torch.cuda.reset_peak_memory_stats()
        for number in range(1, rounds + 1):
            started, total = time.perf_counter(), 0.0
            order = torch.randperm(len(train_x))
            for start in range(0, len(order), BATCH):
                pick = order[start:start + BATCH]
                optimizer.zero_grad()
                loss = loss_of(model(vary(train_x[pick].to(device)), training=True), train_y[pick].to(device))
                loss.backward()
                optimizer.step()
                total += loss.item() * len(pick)
            tune_loss, correct = tune_score()
            print(f"  round {number}/{rounds}: training loss {total / len(order):.3f}, tuning loss {tune_loss:.3f}, "
                  f"tuning correct {correct:.1%}, {time.perf_counter() - started:.0f} s"
                  + (f", {torch.cuda.max_memory_reserved() / 1e9:.1f} GB" if device == "cuda" else ""), flush=True)
            if tune_loss < best:
                best, best_weights, waited = tune_loss, model.get_weights(), 0
            else:
                waited += 1
                if waited == 4:
                    break
        model.set_weights(best_weights)

    base.trainable = False
    fit(1e-3, max(1, epochs // 3))
    base.trainable = True
    for layer in base.layers[:-60]:
        layer.trainable = False
    fit(5e-5, epochs)
    target.parent.mkdir(parents=True, exist_ok=True)
    model.save(target)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--photos", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--epochs", type=int, default=20)
    parser.add_argument("--threshold", type=float, default=0.72, help="DISEASE_CONFIDENCE_THRESHOLD on the Pi")
    parser.add_argument("--weights", default="imagenet", choices=["imagenet", "none"],
                        help="imagenet downloads a small pretrained model; none is only for testing this script")
    parser.add_argument("--fit-only", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    parts = find_parts(args.photos)
    photos = [photo for members in parts.values() for photo in members]
    keras_path = args.output / "crop_anomaly.keras"
    if args.fit_only:
        fit_model(parts, args.epochs, None if args.weights == "none" else args.weights, keras_path)
        return
    totals = [sum(p["label"] == i for p in photos) for i in range(3)]
    print("Photos:", dict(zip(CLASSES, totals)))
    short = [name for name, n in zip(CLASSES, totals) if n < MIN_PHOTOS]
    if short:
        raise SystemExit(f"Need at least {MIN_PHOTOS} different photos in: {', '.join(short)}")
    counts = {part: [sum(p["label"] == i for p in members) for i in range(3)] for part, members in parts.items()}
    if any(n == 0 for part in counts.values() for n in part):
        raise SystemExit("One class has no photos in training, tuning or test. Add squares from more different photos.")

    subprocess.run([sys.executable, __file__, *sys.argv[1:], "--fit-only"], check=True,
                   env={**os.environ, "KERAS_BACKEND": "torch"})

    import tensorflow as tf
    model = tf.keras.models.load_model(keras_path)
    test_x, test_y = load(parts["test"], 0)
    test_x = centre(test_x)
    train_x = centre(load(random.Random(SEED).sample(parts["train"], min(200, len(parts["train"]))), 0)[0])

    converter = tf.lite.TFLiteConverter.from_keras_model(model)
    converter.optimizations = [tf.lite.Optimize.DEFAULT]
    converter.representative_dataset = lambda: ([image[None].astype(np.float32)] for image in train_x)
    converter.target_spec.supported_ops = [tf.lite.OpsSet.TFLITE_BUILTINS_INT8]
    converter.inference_input_type = converter.inference_output_type = tf.uint8
    model_path = args.output / "crop_anomaly_int8.tflite"
    model_path.write_bytes(converter.convert())
    (args.output / "labels.json").write_text(json.dumps(CLASSES))

    # Test the exported file through the same code the Pi runs.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from raspberry_pi.camera.model_runner import TFLiteClassifier
    classifier = TFLiteClassifier(str(model_path), str(args.output / "labels.json"))
    scores = np.array([[classifier.predict(image[..., ::-1])["probabilities"][name] for name in CLASSES] for image in test_x])
    result = summarise(test_y, scores, args.threshold)
    result["by_leaf_width"] = by_leaf_width(parts["test"], scores, args.threshold)
    original = model.predict(test_x.astype(np.float32), batch_size=32, verbose=0)
    result["correct_before_export"] = float((original.argmax(1) == test_y).mean())
    result["export_score_change"] = float(np.abs(original - scores).mean())
    text = report_text(result, counts)
    (args.output / "report.txt").write_text(text, encoding="utf-8")
    (args.output / "report.json").write_text(json.dumps({**result, "counts": counts, "classes": CLASSES}, indent=1))
    print("\n" + text)


if __name__ == "__main__":
    main()
