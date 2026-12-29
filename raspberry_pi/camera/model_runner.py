"""Quantization-aware TensorFlow Lite image classifier."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np

try:
    from tflite_runtime.interpreter import Interpreter

except ImportError:
    try:
        from ai_edge_litert.interpreter import Interpreter

    except ImportError as exc:
        try:
            import tensorflow as tf
            Interpreter = tf.lite.Interpreter
        except ImportError:
            raise RuntimeError("Could not load a TensorFlow Lite / LiteRT interpreter.") from exc


class TFLiteClassifier:
    """Run a uint8 TFLite classifier on OpenCV BGR frames."""

    def __init__(self, model_path: str, labels_path: str):
        self.model_path = Path(model_path)
        self.labels_path = Path(labels_path)

        if not self.model_path.is_file():
            raise FileNotFoundError(f"Model not found: {self.model_path}")
        if not self.labels_path.is_file():
            raise FileNotFoundError(
                f"Labels file not found: {self.labels_path}. "
                "Create it using the exact training class order."
            )

        self.labels = json.loads(self.labels_path.read_text())
        if not isinstance(self.labels, list) or not all(
            isinstance(label, str) for label in self.labels
        ):
            raise ValueError("labels.json must contain a JSON list of strings.")

        self.interpreter = Interpreter(model_path=str(self.model_path), num_threads=3)
        self.interpreter.allocate_tensors()
        self.input_detail = self.interpreter.get_input_details()[0]
        self.output_detail = self.interpreter.get_output_details()[0]

        input_shape = tuple(int(x) for x in self.input_detail["shape"])
        output_shape = tuple(int(x) for x in self.output_detail["shape"])
        if input_shape != (1, 224, 224, 3):
            raise ValueError(f"Unexpected model input shape: {input_shape}")
        if self.input_detail["dtype"] != np.uint8:
            raise ValueError(
                f"Expected uint8 input, got {self.input_detail['dtype']}"
            )
        if output_shape != (1, len(self.labels)):
            raise ValueError(
                f"Model output {output_shape} does not match "
                f"{len(self.labels)} labels."
            )
        if self.output_detail["dtype"] != np.uint8:
            raise ValueError(
                f"Expected uint8 output, got {self.output_detail['dtype']}"
            )

        scale, zero_point = self.output_detail["quantization"]
        if scale <= 0:
            raise ValueError("Invalid output quantization scale.")
        self.output_scale = float(scale)
        self.output_zero_point = int(zero_point)

    def predict(self, bgr_frame: np.ndarray) -> dict:
        """Return label, confidence, and all class probabilities."""
        if bgr_frame is None or bgr_frame.ndim != 3 or bgr_frame.shape[2] != 3:
            raise ValueError("Expected a non-empty HxWx3 BGR image.")

        rgb = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
        resized = cv2.resize(rgb, (224, 224), interpolation=cv2.INTER_AREA)
        input_tensor = np.expand_dims(resized, axis=0).astype(np.uint8)

        self.interpreter.set_tensor(
            self.input_detail["index"], input_tensor
        )
        self.interpreter.invoke()
        quantized = self.interpreter.get_tensor(
            self.output_detail["index"]
        )[0].astype(np.float32)

        probabilities = (
            quantized - self.output_zero_point
        ) * self.output_scale

        # The model has a softmax output. Renormalize small quantization
        # rounding differences so the displayed values sum to one.
        total = float(np.sum(probabilities))
        if total > 0:
            probabilities = probabilities / total

        class_id = int(np.argmax(probabilities))
        return {
            "class_id": class_id,
            "label": self.labels[class_id],
            "confidence": float(probabilities[class_id]),
            "probabilities": {
                label: float(probabilities[i])
                for i, label in enumerate(self.labels)
            },
        }
