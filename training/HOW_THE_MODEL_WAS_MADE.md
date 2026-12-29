# Wheat anomaly model: approach, training and results

> **Version 2 is the current model.** Sections 1 to 11 describe version 1, and most of the method is the same.
> [Section 12](#12-version-2-matched-to-the-current-camera) covers what changed and the new results. For the planned
> Global Shutter camera, see [CHANGING_THE_CAMERA.md](CHANGING_THE_CAMERA.md).

**Model:** `model_wheat_v1`

**Status:** prototype, not ready for field use. It names 95.0% of held-back test squares correctly, but those squares
are artificial: real wheat leaves pasted onto photos of real ground. It has never been tested on a wheat field
photographed from the air.

## 1. What the model does

It puts a 224×224 pixel square of a photo into one of three classes:

| Class | Meaning | Reported to the dashboard? |
|---|---|---|
| Healthy | Green wheat | No |
| Anomaly | Wheat that looks wrong; in this version, leaf rust only | Yes |
| Background | Soil, paths, gravel, grass, trees, sky | No |

It does not name a disease. It is a classifier trained on examples of all three classes, so it can only be expected
to recognise problems like those it was shown, not any unusual plant.

### Why squares

Shrinking a whole 1280×720 photo to the model's 224×224 input would blur away most symptoms. Instead, the Pi code cuts
each photo into 15 full-detail squares (5 across, 3 down). It reports a photo when at least 2 squares are called an
anomaly with a score of 0.72 or more. This code is written and tested but not installed on the Pi.

## 2. Training data

| Source | Used for | Licence |
|---|---|---|
| [IARI wheat leaf rust set](https://data.mendeley.com/datasets/th422bg4yd) | Healthy and rusty wheat leaves | CC BY 4.0 |
| WeedsGalore | Drone photos of field soil | CC BY 4.0 |
| RUGD (part of the full set) | Paths, gravel, grass and trees at ground level | No clear terms in the download; check before commercial use |

### The problem with the leaf photos

The IARI leaves are cut out on a pure black surround. A model trained on them directly could score very well by learning
"black means leaf, anything else is background", and then call every drone photo background.

### The solution: pasted squares

`build_wheat_training_set.py` cuts the leaves out and pastes them onto ground photos:

- All three classes use the same grounds, about 65% drone soil and 35% RUGD scenes. The ground cannot reveal the class.
- Healthy and anomaly squares are built the same way. In an anomaly square, 60–100% of leaves are drawn from the rusty set.
- Leaves cover 35–95% of a square, with random position, direction, size and brightness.
- Training leaves are 5–80 pixels wide, to imitate different flying heights.
- Every class gets the same final changes in brightness, colour, blur and noise.

Soil squares are used only if less than 3% of them is plants. WeedsGalore photos from one of its days were left out for their
strong colour cast.

### Keeping the test fair

Leaves and grounds were divided **before** pasting, following each dataset's own division, and exact copies of leaf
photos were removed.

| | Training | Tuning | Test |
|---|---:|---:|---:|
| Healthy leaves | 343 | 73 | 74 |
| Rusty leaves | 258 | 54 | 54 |
| Drone soil photos | 96 | 24 | 24 |
| RUGD scenes | 401 | 79 | 184 |
| **Squares made, per class** | **1,500** | **250** | **500** |

## 3. The model

- **Network:** MobileNetV2, a small network made for phones and similar devices, with about 2.26 million parameters.
- **Starting point:** weights already trained on ImageNet, a large set of everyday photos. This helps when there are
  only a few hundred different leaves.
- **Output:** a dropout layer (30%) and a final layer giving one score per class. The three scores add up to 1.

## 4. Training

Training ran on an NVIDIA RTX 3050 Laptop GPU (4 GB), with Keras using PyTorch, at 14–24 seconds a round.

| | Stage 1: new final layer | Stage 2: fine-tuning |
|---|---|---|
| What learns | Final layer only | Final layer and the last 60 of 155 network layers |
| Learning rate | 0.001 | 0.00005 |
| Rounds run | 6 of 6 | 11 of up to 20 (stopped early) |

Both stages used the Adam optimiser, 16 squares at a time, and cross-entropy loss balanced across the classes. The
network's batch normalisation statistics stayed fixed.

Each time a square was used, it was varied at random:

- shifted by up to 32 pixels and mirrored
- contrast changed by up to 20% and brightness by up to 30 of 255 levels
- each colour channel changed by at most 4%, because yellowing is itself a sign of disease

![Training curves](results_wheat_v1/training_curves.png)

## 5. Tuning

After every round, the model was checked on the 750 tuning squares, which it never learned from:

- The round with the **lowest tuning loss** was kept: round 7 of fine-tuning, with 99.6% of tuning squares correct.
- Training stopped after 4 rounds without improvement.

**What was not tuned:** learning rates, layer choice, dropout and the other settings are reasonable starting values,
used in a single full training run. No search for better values was made. The 0.72 alarm score is the Pi's existing
default and was not adjusted for this model.

The tuning score is higher than the test score mainly because the test deliberately includes many very small leaves.

## 6. Conversion for the Raspberry Pi

The model was converted to 8-bit TensorFlow Lite, using 200 training squares to set the number ranges. The file is
2.7 MB. Conversion cost little: 95.8% correct before and 95.0% after. **All results below come from the converted
file**, run through the same classifier code the Pi uses. Its speed on the Pi has not been measured.

## 7. Results on the test squares

| Measure | Result |
|---|---|
| Squares named correctly | 95.0% of 1,500 |
| Rusty squares reported (score of at least 0.72) | 418 of 500 (83.6%) |
| False alarms | 1 of 1,000 healthy and background squares |
| ROC AUC: healthy / anomaly / background | 0.996 / 0.994 / 1.000 |

### Confusion matrix

This shows the highest-scoring class for each square, before the 0.72 limit is applied. Most mistakes are rusty squares
called healthy.

![Confusion matrix](results_wheat_v1/confusion_matrix.png)

### ROC curves

These show how many squares are found as more false alarms are accepted. Curves close to the top-left corner are better.

![ROC curves](results_wheat_v1/roc_curves.png)

### Leaf size is the main limit

| Leaf width | Rusty squares reported | Healthy squares wrongly reported | Approximate height |
|---:|---:|---:|---:|
| 5 pixels | 28 of 100 | 1 of 100 | 5 m |
| 10 pixels | 94 of 100 | 0 of 100 | 2.6 m |
| 20 pixels | 100 of 100 | 0 of 100 | 1.3 m |
| 40 pixels | 99 of 100 | 0 of 100 | 0.6 m |
| 80 pixels | 97 of 100 | 0 of 100 | 0.3 m |

The heights are estimates for 1280×720 photos, assuming leaves 15 mm wide and a 41° view across the photo. They have
not been measured with this camera.

![Detection by leaf width](results_wheat_v1/detection_by_leaf_width.png)

Lowering the alarm score does not solve the 5-pixel problem: at 0.50, only 34 of 100 are reported. The detail has to be
in the photo.

## 8. Checks on photos that were not pasted

| Check | Result | What it means |
|---|---|---|
| 26 WeedsGalore drone photos of young maize | No false alarms | Encouraging, but nearly every square was called background |
| 54 rusty leaves, close up with no surround | 1 found | Fails: nearly all were called background |
| 74 healthy leaves, close up | 0 false alarms | Says little, as these were called background too |
| 45 nitrogen-short leaves, close up | 0 found | Expected: not part of the training |
| 3 indoor photos from the drone's camera | All background | Correct |

The close-ups were larger than anything in training, but the result still shows that the model partly relies on **how
the pasted squares look**. It may call real wheat background.

## 9. Known limits

1. Pasted leaves lie flat with cut ends. Real wheat has stems, shadows, overlapping plants and ears.
2. All the leaves come from one source and one camera. If a leaf was photographed twice, both photos could be in
   different parts of the data; only exact copies were removed.
3. The test soil photos come from the same dataset, and mostly the same dates, as the training soil.
4. Only leaf rust was learned: no mustard, nitrogen shortage, pests or other diseases.
5. The tests score single squares. The rule of 2 squares per photo has not been tested on real diseased crops.

## 10. Next steps

1. Photograph real wheat with the drone at 2.5–3 m if that is safe, including healthy and visibly sick patches.
2. Consider 1920×1080 photos. By the same estimate, 10-pixel leaves would then be possible from about 3.9 m.
3. Cut the photos into squares with `cut_photos_into_squares.py` and sort them by hand, with help from someone who knows wheat
   diseases.
4. Test this model on them first, then retrain, keeping whole fields or flights aside for testing.
5. Turn detection on only after good results on those real photos.

## 11. Repeating the training

Version 1 used the scripts as they were in commit `fd158ff`; the current square builder makes version 2.

Run these from the project folder with the training environment's Python (`TRAINING_FOLDER\venv`). See
[README.md](README.md) for the setup.

```powershell
python training/build_wheat_training_set.py --rust RUST_FOLDER --weedsgalore WEEDSGALORE_ZIP --rugd RUGD_TAR --output TRAINING_FOLDER\photos_wheat_v1
python training/train_model.py --photos TRAINING_FOLDER\photos_wheat_v1 --output TRAINING_FOLDER\model_wheat_v1
python training/draw_result_charts.py --photos TRAINING_FOLDER\photos_wheat_v1 --model TRAINING_FOLDER\model_wheat_v1
```

To include the training curves, save the training output to a file and add `--log FILE` to the last command. Results
may differ slightly between runs.

Version 2 of the model is in `disease_model/model_wheat_v2`. The photos and training files are not in Git; keep your training folder backed up separately.

## 12. Version 2: matched to the current camera

`model_wheat_v2`, trained for the 5 MP Pi camera (OV5647). It is **still a prototype**: the squares are
still artificial, and there are still no photos of real wheat from this drone. Only the look of the squares was matched
to the camera.

### What changed in the squares

| Weakness or need | Change |
|---|---|
| Leaves had straight cut ends | Leaves are longer and pointed, with shadows |
| Few full canopies | About 40% of wheat squares are almost completely covered |
| "Looks pasted" could mean "wheat" | 35% of background squares have leaf-shaped scraps of other ground pasted in |
| Single leaves were called background | About 8% of wheat training squares are unpasted close-ups of one leaf |
| Camera noise and drone movement | Noise at least as strong as in this camera's indoor photos, and motion blur of up to 5 pixels |
| Flying height | Leaves 4 to 45 pixels wide, covering roughly 1.5 to 5 m |

There are 2,000 training squares per class instead of 1,500. The network, training settings and division of leaves and
grounds are the same. Round 9 of fine-tuning was kept (99.3% of tuning squares correct).

### Results

Each model was tested on both sets of test squares. The version 2 squares are harder.

| | Version 1 | Version 2 |
|---|---:|---:|
| Correct on version 1 test (1,500) | 95.0% | 94.5% |
| Correct on version 2 test (1,800) | 92.1% | **94.2%** |
| Rust reported, version 2 test | 467 of 600 | **479 of 600** |
| False alarms, version 2 test | 4 of 1,200 | **2 of 1,200** |
| Real close-ups of rusty leaves reported | 0 of 52 | **52 of 52** |
| Real close-ups of healthy leaves wrongly reported | 0 of 74 | 0 of 74 |
| False alarms on 26 real drone photos of young maize | 0 | 0 |

The close-ups come from test leaves and were chosen to show visible rust.

| Leaf width | Version 1 reports rust | Version 2 reports rust |
|---:|---:|---:|
| 5 pixels | 39% | 47% |
| 7 pixels | 56% | 60% |
| 10 pixels | 84% | 86% |
| 15 pixels | 91% | 91% |
| 20 pixels | 97% | 95% |
| 30 pixels | 100% | 100% |

Each row is 100 squares, so differences of a few points may be chance. The clear gain is on close-ups. On pasted squares
the improvement is small.

**A new weakness:** version 2 calls most squares of three dark indoor photos healthy, where version 1 called them
background. That causes no false alarm, but it shows the model is unreliable on scenes unlike its training.

**A correction to section 8:** most squares in the maize photos hold few plants, so "background" was usually right.
Where plants filled more than a quarter of the square, both versions said healthy in 5 of 7.

![Version 2 confusion matrix](results_wheat_v2/confusion_matrix.png)

![Version 2 ROC curves](results_wheat_v2/roc_curves.png)

![Version 2 detection by leaf width](results_wheat_v2/detection_by_leaf_width.png)

![Version 2 training curves](results_wheat_v2/training_curves.png)
