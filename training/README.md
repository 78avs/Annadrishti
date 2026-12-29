# Healthy / anomaly / background model

Trains a small image model for the Raspberry Pi. "Anomaly" means the crop looks wrong (yellowing, rust,
spots, damage); it does not name the disease.

Training photos and new models stay out of Git, in a folder of your choice, here `TRAINING_FOLDER`:

    photos\healthy, photos\anomaly, photos\background   training photos (subfolders are fine)
    venv                                                 Python environment (see requirements.txt)

1. Cut drone photos into the squares the Pi checks, then sort them into the class folders:
   `python training/cut_photos_into_squares.py DRONE_PHOTOS UNSORTED_SQUARES`
2. Train and test: `python training/train_model.py --photos TRAINING_FOLDER\photos --output TRAINING_FOLDER\model`
3. Read `report.txt` in the output folder. Its results come from the exported Pi model on held-back photos.

Leaf photos taken by hand are only good enough for a prototype. Before relying on the model, add labelled
squares from the drone at its real flying height, and keep whole fields or flights aside for testing.

Tests: `python -m unittest tests.test_detection_and_training` in the training environment.

## Prototype model_wheat_v1

Replaced by `model_wheat_v2`, which is also a prototype. Full explanation: [HOW_THE_MODEL_WAS_MADE.md](HOW_THE_MODEL_WAS_MADE.md).
Plans for another camera: [CHANGING_THE_CAMERA.md](CHANGING_THE_CAMERA.md).

Not ready for field use. Made with `build_wheat_training_set.py`: IARI wheat leaves (healthy and leaf rust, CC BY 4.0)
pasted onto WeedsGalore drone soil photos (CC BY 4.0) and RUGD ground photos (check its terms before any
commercial use). `draw_result_charts.py` saves the plots.

- 95.0% of 1500 held-back squares correct; 418 of 500 rusty squares reported, 1 false alarm in 1000.
- Rust is reported in 28% of squares when leaves are 5 pixels wide, and 94% or more from 10 pixels.
- No false alarms on 26 real drone photos of young maize, but nearly all of it was called "background".
- Single rusty leaves filling the picture are also called "background" (1 of 54 found), so the model depends on the
  look of the pasted squares. It has never been tested on a real wheat field from the air.
- Nitrogen shortage is not detected; it was not part of the training.
