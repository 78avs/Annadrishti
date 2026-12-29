"""Save the training curves, confusion matrix, ROC curves and detection by leaf size as PNG files.

    python draw_result_charts.py --photos PHOTOS --model MODEL_FOLDER [--log train.log]

All results come from the exported Pi model on the test squares. Scores are also saved to scores.csv.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.colors import LinearSegmentedColormap
from sklearn.metrics import roc_auc_score, roc_curve

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from train_model import CLASSES, centre, find_parts, load, summarise  # noqa: E402

INK, MUTED, GRID = "#191919", "#666666", "#e6e6e6"
COLOUR = {"healthy": "#257de0", "anomaly": "#f47230", "background": "#00b894"}
SIZES = ["#84b9f3", "#519ced", "#257de0", "#1b64be", "#0f4a96", "#191919"]
SHADES = LinearSegmentedColormap.from_list("blue", ["#ffffff", "#cce3fd", "#6aabf1", "#257de0", "#0e3d7e"])
plt.rcParams.update({"font.family": "Segoe UI", "font.size": 10, "text.color": INK, "axes.labelcolor": MUTED,
                     "xtick.color": MUTED, "ytick.color": MUTED, "axes.edgecolor": GRID, "axes.spines.top": False,
                     "axes.spines.right": False, "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.8,
                     "axes.axisbelow": True, "axes.titleweight": "bold", "axes.titlelocation": "left",
                     "axes.titlesize": 11, "legend.frameon": False, "savefig.dpi": 160, "savefig.bbox": "tight"})


def training_curves(log: Path, target: Path) -> None:
    rows = re.findall(r"round (\d+)/\d+: training loss ([\d.]+), tuning loss ([\d.]+), tuning correct ([\d.]+)%",
                      log.read_text(encoding="utf-8", errors="replace"))
    train, tune, correct = (np.array([float(r[i]) for r in rows]) for i in (1, 2, 3))
    rounds, second = np.arange(1, len(rows) + 1), [i for i, r in enumerate(rows) if r[0] == "1"][-1]
    kept = second + int(tune[second:].argmin())
    figure, (left, right) = plt.subplots(1, 2, figsize=(11, 4))
    left.plot(rounds, train, color=COLOUR["healthy"], lw=2, label="Training")
    left.plot(rounds, tune, color=COLOUR["anomaly"], lw=2, label="Tuning")
    left.set(title="Loss (lower is better)", xlabel="Round", ylim=(0, None))
    left.legend()
    right.plot(rounds, correct, color=COLOUR["anomaly"], lw=2)
    right.set(title="Tuning squares named correctly (%)", xlabel="Round", ylim=(min(correct) - 1, 100.2))
    right.plot(rounds[kept], correct[kept], "o", ms=8, color=COLOUR["anomaly"], mec="white", mew=2)
    right.annotate(f"model kept: {correct[kept]:.1f}%", (rounds[kept], correct[kept]), (0, -62), ha="center",
                   arrowprops={"arrowstyle": "-", "color": MUTED, "shrinkB": 6},
                   textcoords="offset points", color=INK)
    for axis in (left, right):
        axis.axvline(second + 0.5, color=MUTED, lw=1, ls=(0, (3, 3)))
        axis.xaxis.set_major_locator(matplotlib.ticker.MaxNLocator(integer=True))
    left.annotate("fine-tuning starts", (second + 0.5, left.get_ylim()[1]), (5, -12), textcoords="offset points", color=MUTED)
    figure.savefig(target)


def confusion(result: dict, target: Path) -> None:
    order = [CLASSES.index(name) for name in COLOUR]
    counts = np.array(result["matrix"])[np.ix_(order, order)]
    share = 100 * counts / counts.sum(1, keepdims=True)
    figure, axis = plt.subplots(figsize=(6, 5))
    axis.imshow(share, cmap=SHADES, vmin=0, vmax=100)
    for (row, column), value in np.ndenumerate(share):
        ink = "white" if value > 50 else INK
        axis.text(column, row - 0.07, f"{value:.1f}%", ha="center", va="center", color=ink, fontsize=15, fontweight="bold")
        axis.text(column, row + 0.2, f"{counts[row, column]} of {counts[row].sum()}", ha="center", va="center", color=ink)
    axis.set_xticks(range(3), [name.capitalize() for name in COLOUR])
    axis.set_yticks(range(3), [name.capitalize() for name in COLOUR])
    axis.set(xlabel="What the model said", ylabel="True class",
             title=f"Confusion matrix: {result['correct']:.1%} of {result['photos']} test squares correct")
    axis.set_xticks(np.arange(-0.5, 3), minor=True)
    axis.set_yticks(np.arange(-0.5, 3), minor=True)
    axis.grid(False)
    axis.grid(which="minor", color="white", linewidth=3)
    axis.tick_params(which="both", length=0)
    axis.spines[:].set_visible(False)
    figure.savefig(target)


def roc(truth: np.ndarray, scores: np.ndarray, widths: np.ndarray, target: Path) -> None:
    figure, (left, right) = plt.subplots(1, 2, figsize=(11, 5))
    for name, colour in COLOUR.items():
        mine, score = truth == CLASSES.index(name), scores[:, CLASSES.index(name)]
        false, true, _ = roc_curve(mine, score)
        left.plot(100 * false, 100 * true, color=colour, lw=2, label=f"{name.capitalize()} (AUC {roc_auc_score(mine, score):.3f})")
    anomaly, healthy = truth == CLASSES.index("anomaly"), truth == CLASSES.index("healthy")
    score = scores[:, CLASSES.index("anomaly")]
    for width, colour in zip(sorted(set(widths[widths > 0])), SIZES, strict=False):
        pick = (widths == width) & (anomaly | healthy)
        false, true, _ = roc_curve(anomaly[pick], score[pick])
        right.plot(100 * false, 100 * true, color=colour, lw=2, label=f"{width} px (AUC {roc_auc_score(anomaly[pick], score[pick]):.3f})")
    left.set_title("ROC: each class against the other two")
    right.set_title("ROC: anomaly against healthy, by leaf width")
    for axis in (left, right):
        axis.plot([0, 100], [0, 100], color=MUTED, lw=1, ls=(0, (3, 3)))
        axis.annotate("guessing", (60, 60), (6, -12), textcoords="offset points", color=MUTED)
        axis.set(xlabel="False alarms (%)", ylabel="Found (%)", xlim=(-1.5, 101), ylim=(0, 101.5), aspect="equal")
        axis.legend(loc="lower right")
    figure.savefig(target)


def leaf_sizes(truth: np.ndarray, scores: np.ndarray, widths: np.ndarray, threshold: float, target: Path) -> None:
    found, alarms, sizes = [], [], sorted(set(widths[widths > 0]))
    for width in sizes:
        result = summarise(truth[widths == width], scores[widths == width], threshold)
        found.append(100 * result["found"] / result["anomalies"])
        alarms.append(100 * result["false_alarms"] / result["normal"])
    figure, axis = plt.subplots(figsize=(7, 4))
    for values, name, label, above in ((found, "anomaly", "Rusty squares reported", True), (alarms, "healthy", "Healthy squares wrongly reported", True)):
        axis.plot(range(len(sizes)), values, "o-", color=COLOUR[name], lw=2, ms=8, mec="white", mew=2, label=label)
        for x, value in enumerate(values):
            axis.annotate(f"{value:.0f}%", (x, value), (0, 9 if above else -17), textcoords="offset points", ha="center")
    axis.set_xticks(range(len(sizes)), [f"{w} px" for w in sizes])
    axis.set(title=f"Detection by leaf width in the photo (alarm at {threshold})", xlabel="Leaf width", ylabel="Squares (%)", ylim=(-3, 112))
    axis.legend(loc="center right")
    figure.savefig(target)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--photos", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--log", type=Path)
    parser.add_argument("--threshold", type=float, default=0.72)
    args = parser.parse_args()
    from raspberry_pi.camera.model_runner import TFLiteClassifier
    classifier = TFLiteClassifier(str(next(args.model.glob("*.tflite"))), str(args.model / "labels.json"))
    test = find_parts(args.photos)["test"]
    images, truth = load(test, 0)
    scores = np.array([[classifier.predict(image[..., ::-1])["probabilities"][name] for name in CLASSES] for image in centre(images)])
    widths = np.array([int(m[1]) if (m := re.search(r"__leaf(\d+)$", p["path"].stem)) else 0 for p in test])
    plots = args.model / "plots"
    plots.mkdir(exist_ok=True)
    with (plots / "scores.csv").open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["square", "true_class", *CLASSES, "leaf_width_px"])
        writer.writerows([p["path"].name, CLASSES[t], *np.round(s, 4), w or ""] for p, t, s, w in zip(test, truth, scores, widths))
    if args.log:
        training_curves(args.log, plots / "training_curves.png")
    confusion(summarise(truth, scores, args.threshold), plots / "confusion_matrix.png")
    roc(truth, scores, widths, plots / "roc_curves.png")
    if (widths > 0).any():
        leaf_sizes(truth, scores, widths, args.threshold, plots / "detection_by_leaf_width.png")
    print("Saved", *sorted(p.name for p in plots.iterdir()))


if __name__ == "__main__":
    main()
