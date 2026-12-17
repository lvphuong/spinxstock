"""OCR engines for scanned pages.

Default engine: RapidOCR (PaddleOCR PP-OCRv5 models on onnxruntime, Latin recognizer), pip-only,
no system install. On scanned BCTC it reads digits and line-item codes reliably; Vietnamese
diacritics are partly lost, which the parser tolerates (it matches on codes and folded text).
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

import structlog

from spinx_backend.documents.layout import TextBox

if TYPE_CHECKING:
    import numpy as np
    import numpy.typing as npt

log = structlog.get_logger(__name__)


class OcrUnavailableError(RuntimeError):
    """The OCR engine (or its models) cannot be loaded."""


@runtime_checkable
class OcrEngine(Protocol):
    @property
    def engine_id(self) -> str:
        """Stable id of engine + model; part of the OCR cache key."""
        ...

    def recognize(self, image: npt.NDArray[np.uint8], scale: float) -> list[TextBox]:
        """OCR an RGB image; ``scale`` = pixels per PDF point, used to map boxes back."""
        ...


class RapidOcrEngine:
    """Thread-safe, lazily initialised RapidOCR engine."""

    def __init__(self, model_dir: Path | None = None, threads: int = 8) -> None:
        self._model_dir = model_dir
        self._threads = threads
        self._engine: object | None = None
        self._lock = threading.Lock()

    @property
    def engine_id(self) -> str:
        return "rapidocr/PP-OCRv5-latin-mobile"

    def _load(self) -> object:
        try:
            from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise OcrUnavailableError(
                "Chưa cài RapidOCR (pip install rapidocr onnxruntime)"
            ) from exc
        params: dict[str, object] = {
            "Global.log_level": "warning",
            "Global.use_cls": False,  # pages are rendered upright; skip the angle classifier
            "Global.max_side_len": 4000,
            "Det.ocr_version": OCRVersion.PPOCRV5,
            "Det.model_type": ModelType.MOBILE,
            "Rec.ocr_version": OCRVersion.PPOCRV5,
            "Rec.model_type": ModelType.MOBILE,
            "Rec.lang_type": LangRec.LATIN,
            "EngineConfig.onnxruntime.intra_op_num_threads": self._threads,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
        if self._model_dir is not None:
            self._model_dir.mkdir(parents=True, exist_ok=True)
            params["Global.model_root_dir"] = str(self._model_dir)
        try:
            engine = RapidOCR(params=params)
        except Exception as exc:  # model download / onnxruntime failures
            raise OcrUnavailableError(f"Không khởi tạo được RapidOCR: {exc}") from exc
        log.info("ocr_engine_loaded", engine=self.engine_id, model_dir=str(self._model_dir))
        return engine

    def recognize(self, image: npt.NDArray[np.uint8], scale: float) -> list[TextBox]:
        with self._lock:
            if self._engine is None:
                self._engine = self._load()
            result = self._engine(image)  # type: ignore[operator]
        boxes_raw = getattr(result, "boxes", None)
        texts = getattr(result, "txts", None) or ()
        scores = getattr(result, "scores", None) or ()
        if boxes_raw is None:
            return []
        boxes: list[TextBox] = []
        for quad, text, score in zip(boxes_raw, texts, scores, strict=False):
            xs = [float(p[0]) for p in quad]
            ys = [float(p[1]) for p in quad]
            cleaned = str(text).strip()
            if not cleaned:
                continue
            boxes.append(
                TextBox(
                    min(xs) / scale,
                    min(ys) / scale,
                    max(xs) / scale,
                    max(ys) / scale,
                    cleaned,
                    float(score),
                )
            )
        return boxes
