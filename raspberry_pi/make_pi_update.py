"""Build pi_update.tar.gz for install_update.sh:  python raspberry_pi/make_pi_update.py [--model FOLDER] [KEY=VALUE ...]

KEY=VALUE pairs become changes to /etc/agridrone/rpi.env on the Pi. Never pass passwords here.
--model adds crop_anomaly_int8.tflite and labels.json from FOLDER and turns detection on.
"""
import io
import re
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
settings, model = sys.argv[1:], None
if settings[:1] == ["--model"]:
    model, settings = Path(settings[1]), settings[2:]
    target = f"/opt/agridrone/model/{model.name}"
    settings += [f"MODEL_PATH={target}/{model.name}.tflite", f"LABELS_PATH={target}/labels.json", "INFERENCE_ENABLED=true",
                 "DETECTION_TILE_PX=224", "DETECTION_MIN_TILES=2", "DISEASE_CONFIDENCE_THRESHOLD=0.72",
                 "CAMERA_WIDTH=1920", "CAMERA_HEIGHT=1080"]
if any(not re.fullmatch(r"[A-Z_]+=[\w./-]+", s) or re.search("PASS|SECRET|TOKEN", s) for s in settings):
    raise SystemExit("Settings must look like KEY=VALUE and must not hold credentials")
files = {f"raspberry_pi/{p.name}": p for p in (ROOT / "raspberry_pi").iterdir()
         if p.is_file() and p.suffix != ".env" and p.name != "make_pi_update.py"}
files |= {f"raspberry_pi/camera/{p.name}": p for p in (ROOT / "raspberry_pi/camera").glob("*.py")}
content = {name: path.read_bytes().replace(b"\r\n", b"\n") for name, path in files.items()}
if model:
    content[f"model/{model.name}/{model.name}.tflite"] = (model / "crop_anomaly_int8.tflite").read_bytes()
    content[f"model/{model.name}/labels.json"] = (model / "labels.json").read_bytes()
if settings:
    content["settings.env"] = ("\n".join(settings) + "\n").encode()
with tarfile.open(ROOT / "pi_update.tar.gz", "w:gz") as archive:
    for name in sorted(content):
        info = tarfile.TarInfo(f"agridrone-update/{name}")
        info.size, info.mode = len(content[name]), 0o755 if name.endswith(".sh") else 0o644
        archive.addfile(info, io.BytesIO(content[name]))
print(f"pi_update.tar.gz: {len(content)} files", *settings, sep="\n  ")
