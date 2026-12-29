"""Cut drone photos into the squares the Pi checks, ready to sort by hand into class folders.

    python cut_photos_into_squares.py PHOTO_FOLDER OUTPUT_FOLDER

Then move each square into photos/healthy, photos/anomaly or photos/background. Delete unclear ones.
Keep the file names: training uses them to keep squares from one photo together.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PIL import Image, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raspberry_pi.disease_detector import tile_boxes  # noqa: E402

PHOTO_TYPES = {".jpg", ".jpeg", ".png"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("photos", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--size", type=int, default=224, help="must match DETECTION_TILE_PX on the Pi")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    photos = [p for p in sorted(args.photos.rglob("*")) if p.suffix.lower() in PHOTO_TYPES]
    count = 0
    for path in photos:
        image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        name = "_".join(path.relative_to(args.photos).with_suffix("").parts)
        for number, box in enumerate(tile_boxes(*image.size, args.size)):
            target = args.output / f"{name}__tile{number:02d}.jpg"
            if not target.exists():
                image.crop(box).save(target, quality=95)
                count += 1
    print(f"{len(photos)} photos, {count} new squares in {args.output}")


if __name__ == "__main__":
    main()
