from pathlib import Path

import numpy as np
import onnx
from onnx.reference import ReferenceEvaluator

INPUT_NAME = "image"
INPUT_SHAPE = (1, 1, 28, 28)
CLASSES = 10


class DigitModel:
    def __init__(self, path: Path):
        graph = onnx.load(path, load_external_data=False)
        onnx.checker.check_model(graph)
        evaluator = ReferenceEvaluator(graph)
        if len(evaluator.input_names) != 1 or len(evaluator.output_names) != 1:
            raise ValueError("Expected a single-input, single-output digit classifier")
        self._evaluator = evaluator
        self._input_name = evaluator.input_names[0]
        self.predict(np.zeros(INPUT_SHAPE, dtype=np.float32))

    def predict(self, image: np.ndarray) -> tuple[int, list[float]]:
        (logits,) = self._evaluator.run(None, {self._input_name: image})
        if logits.shape != (1, CLASSES) or not np.isfinite(logits).all():
            raise ValueError("Model returned invalid logits")
        scores = logits[0].astype(np.float64)
        weights = np.exp(scores - scores.max())
        return int(scores.argmax()), (weights / weights.sum()).tolist()
