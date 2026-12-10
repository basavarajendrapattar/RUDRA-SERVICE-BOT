"""Image-quality assessment. Low quality never silently passes: callers must ask for a better file."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .errors import MediaUnavailable

LOW_REASONS = {"low_resolution", "blurry", "low_ocr_confidence", "too_dark", "blank"}


@dataclass
class Quality:
    level: str                                  # "good" | "low"
    reasons: list = field(default_factory=list)  # codes; LOW_REASONS make the level "low"
    metrics: dict = field(default_factory=dict)
    kind: str = "document"                       # "document" (text-heavy) | "photo"

    @property
    def low(self) -> bool:
        return self.level == "low"

    def to_dict(self) -> dict:
        return asdict(self)


def sharpness(img, tiles: int = 8) -> float:
    """90th-percentile Laplacian variance over content-bearing tiles at 1000 px width.
    Whole-page variance is dominated by white background; tiles with no content are ignored."""
    try:
        import cv2
        import numpy as np
    except ImportError as exc:  # pragma: no cover
        raise MediaUnavailable(f"OpenCV/numpy missing: {exc}") from exc
    g = cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2GRAY)
    s = 1000 / g.shape[1]
    g = cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    h, w = g.shape
    vals = []
    for i in range(tiles):
        for j in range(tiles):
            t = g[i * h // tiles:(i + 1) * h // tiles, j * w // tiles:(j + 1) * w // tiles]
            if t.size and t.std() > 8:
                vals.append(float(cv2.Laplacian(t, cv2.CV_64F).var()))
    return float(np.percentile(vals, 90)) if vals else 0.0


def assess(img, page, cfg) -> Quality:
    """`page` is the main-pass OCRPage for this image."""
    import numpy as np
    g = np.array(img.convert("L"))
    w, h = img.size
    sharp = sharpness(img)
    mean_conf = page.mean_conf
    wc = page.word_count
    kind = "document" if wc >= 12 else "photo"
    metrics = {"width": w, "height": h, "sharpness": round(sharp, 1), "mean_ocr_conf": round(mean_conf, 1),
               "word_count": wc, "brightness": round(float(g.mean()), 1), "contrast": round(float(g.std()), 1)}
    reasons: list[str] = []
    if min(w, h) < cfg.min_image_side:
        reasons.append("low_resolution")
    if sharp == 0.0 and g.std() < 8:
        reasons.append("blank")
    elif sharp < cfg.min_sharpness:
        reasons.append("blurry")
    if g.mean() < 45:
        reasons.append("too_dark")
    if kind == "document" and mean_conf < cfg.ocr_min_confidence:
        reasons.append("low_ocr_confidence")
    if g.std() < 20 and "blank" not in reasons:
        reasons.append("low_contrast")           # warning only: OCR confidence decides if it is readable
    level = "low" if set(reasons) & LOW_REASONS else "good"
    return Quality(level, reasons, metrics, kind)


def merge(qualities: list[Quality]) -> Quality:
    """A multi-page PDF is as good as its worst page."""
    if not qualities:
        return Quality("low", ["blank"], {}, "document")
    worst = next((q for q in qualities if q.low), qualities[0])
    reasons = sorted({r for q in qualities for r in q.reasons})
    kind = "document" if any(q.kind == "document" for q in qualities) else "photo"
    return Quality("low" if any(q.low for q in qualities) else "good", reasons, worst.metrics, kind)
