"""OCR layer. `OCREngine` is a small interface so the real engine can be swapped (cloud OCR, PaddleOCR...)
or wrapped (tests inject delays/faults). The default engine drives the Tesseract CLI."""
from __future__ import annotations

import os
import resource
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .errors import MediaUnavailable, ProcessingTimeout
from .logsafe import get_logger

log = get_logger("kbpipe.media.ocr")


@dataclass
class OCRWord:
    text: str
    conf: float            # 0-100
    left: int = 0
    top: int = 0
    width: int = 0
    height: int = 0


@dataclass
class OCRLine:
    words: list[OCRWord] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    def spans(self) -> list[tuple[int, int, float]]:
        out, pos = [], 0
        for w in self.words:
            out.append((pos, pos + len(w.text), w.conf))
            pos += len(w.text) + 1
        return out


@dataclass
class OCRPage:
    lines: list[OCRLine] = field(default_factory=list)
    width: int = 0
    height: int = 0
    mode: str = "main"

    @property
    def words(self) -> list[OCRWord]:
        return [w for ln in self.lines for w in ln.words]

    @property
    def text(self) -> str:
        return "\n".join(ln.text for ln in self.lines)

    @property
    def word_count(self) -> int:
        return len(self.words)

    @property
    def mean_conf(self) -> float:
        ws = self.words
        return sum(w.conf for w in ws) / len(ws) if ws else 0.0


class OCREngine(Protocol):
    name: str

    def read(self, img, mode: str = "main") -> OCRPage:
        """mode: 'main' (legible text), 'sparse' (tiny text, upscaled) or 'faint' (low-contrast layer)."""

    def read_qr(self, img) -> list[str]: ...


def _imports():
    try:
        import cv2
        import numpy as np
        import pytesseract
        from PIL import Image
        return cv2, np, pytesseract, Image
    except ImportError as exc:  # pragma: no cover
        raise MediaUnavailable(f"OCR dependencies missing: {exc}") from exc


def faint_layer(img, lo: int = 2, hi: int = 60):
    """Isolate pixels that are slightly darker than their surroundings but are not real ink: this is where
    invisible instructions hide. Returns (black-on-white PIL image, faint pixel count)."""
    cv2, np, _, Image = _imports()
    g = np.array(img.convert("L"))
    bg = cv2.morphologyEx(g, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    diff = bg.astype(np.int16) - g.astype(np.int16)
    strong = cv2.dilate((diff > hi).astype(np.uint8), np.ones((7, 7), np.uint8))
    faint = ((diff >= lo) & (diff <= hi) & (strong == 0)).astype(np.uint8)
    n = int(faint.sum())
    return Image.fromarray(np.where(faint > 0, 0, 255).astype(np.uint8)), n


class TesseractEngine:
    name = "tesseract"

    def __init__(self, lang: str = "eng", timeout: float = 25.0):
        cv2, np, pytesseract, Image = _imports()
        os.environ.setdefault("OMP_THREAD_LIMIT", "1")   # one core per OCR call; we parallelise across jobs
        try:
            pytesseract.get_tesseract_version()
        except Exception as exc:  # noqa: BLE001
            raise MediaUnavailable(f"tesseract binary not available: {exc}") from exc
        self.lang, self.timeout = lang, timeout

    # -- helpers --
    def _prepare(self, img, min_width: int, max_dim: int = 3000):
        from PIL import Image
        img = img.convert("RGB")
        w, h = img.size
        scale = 1.0
        if max(w, h) > max_dim:
            scale = max_dim / max(w, h)
        elif w < min_width:
            scale = min(3.0, min_width / w)
        if abs(scale - 1.0) > 0.01:
            img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
        return img.convert("L")

    def _run(self, img, psm: int, mode: str) -> OCRPage:
        _, _, pytesseract, _ = _imports()
        try:
            d = pytesseract.image_to_data(img, lang=self.lang, config=f"--psm {psm}",
                                          output_type=pytesseract.Output.DICT, timeout=self.timeout)
        except RuntimeError as exc:           # pytesseract raises RuntimeError on timeout
            raise ProcessingTimeout(f"OCR exceeded {self.timeout}s") from exc
        groups: dict[tuple, OCRLine] = {}
        for i, txt in enumerate(d["text"]):
            txt = (txt or "").strip()
            try:
                conf = float(d["conf"][i])
            except (TypeError, ValueError):
                continue
            if not txt or conf < 0:
                continue
            key = (d["block_num"][i], d["par_num"][i], d["line_num"][i])
            groups.setdefault(key, OCRLine()).words.append(
                OCRWord(txt, conf, d["left"][i], d["top"][i], d["width"][i], d["height"][i]))
        lines = sorted(groups.values(), key=lambda ln: (ln.words[0].top // 12, ln.words[0].left))
        return OCRPage(lines, img.size[0], img.size[1], mode)

    # -- public --
    def read(self, img, mode: str = "main") -> OCRPage:
        if mode == "main":
            prepared = self._prepare(img, min_width=1000)
            page = self._run(prepared, 6, mode)
            if page.word_count < 5:                 # sparse screenshots/photos segment better with psm 11
                alt = self._run(prepared, 11, mode)
                if alt.word_count > page.word_count:
                    page = alt
            return page
        if mode == "sparse":                         # tiny text anywhere on the page
            return self._run(self._prepare(img, min_width=2500, max_dim=3600), 11, mode)
        if mode == "faint":                          # near-invisible text
            layer, n = faint_layer(self._prepare(img, min_width=1000).convert("RGB"))
            if n < 40:
                return OCRPage([], layer.size[0], layer.size[1], mode)
            return self._run(layer, 6, mode)
        raise ValueError(f"unknown OCR mode {mode!r}")

    def read_qr(self, img) -> list[str]:
        cv2, np, _, _ = _imports()
        try:
            arr = np.array(img.convert("RGB"))
            det = cv2.QRCodeDetector()
            ok, decoded, _, _ = det.detectAndDecodeMulti(arr)
            return [d for d in (decoded if ok else []) if d]
        except Exception:  # noqa: BLE001 - a QR decoder failure must never fail the request
            return []


# --------------------------------------------------------------------------------------------
# PDF helpers (poppler, run as resource-limited subprocesses because PDFs are untrusted input)
# --------------------------------------------------------------------------------------------
def _limits():  # pragma: no cover - runs in the child process
    resource.setrlimit(resource.RLIMIT_CPU, (30, 30))
    resource.setrlimit(resource.RLIMIT_AS, (3 * 1024 ** 3, 3 * 1024 ** 3))
    resource.setrlimit(resource.RLIMIT_FSIZE, (200 * 1024 ** 2, 200 * 1024 ** 2))


def _run_limited(cmd: list[str], timeout: float, input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, input=input_bytes, capture_output=True, timeout=timeout,
                              preexec_fn=_limits, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ProcessingTimeout(f"{Path(cmd[0]).name} exceeded {timeout}s") from exc
    except FileNotFoundError as exc:
        raise MediaUnavailable(f"{cmd[0]} is not installed (poppler-utils)") from exc


def pdf_text_layer(data: bytes, pages: int, timeout: float = 20.0) -> list[str]:
    """Embedded text per page (empty strings for scanned pages)."""
    proc = _run_limited(["pdftotext", "-layout", "-f", "1", "-l", str(pages), "-enc", "UTF-8", "-", "-"],
                        timeout, data)
    if proc.returncode != 0:
        return [""] * pages
    parts = proc.stdout.decode("utf-8", "replace").split("\f")
    parts = (parts + [""] * pages)[:pages]
    return [p[:200_000] for p in parts]


def render_pdf(data: bytes, pages: int, workdir: Path, dpi: int = 150, timeout: float = 40.0) -> list:
    """Rasterise pages into PIL images; the temporary PNGs are removed before returning."""
    from PIL import Image
    pdf_path = workdir / "in.pdf"
    pdf_path.write_bytes(data)
    os.chmod(pdf_path, 0o600)
    proc = _run_limited(["pdftoppm", "-r", str(dpi), "-png", "-f", "1", "-l", str(pages),
                         str(pdf_path), str(workdir / "pg")], timeout)
    images = []
    try:
        if proc.returncode != 0:
            return []
        for p in sorted(workdir.glob("pg-*.png")):
            with Image.open(p) as im:
                images.append(im.convert("RGB").copy())
    finally:
        for p in workdir.glob("*"):
            try:
                p.unlink()
            except OSError:
                pass
    return images


def make_workdir(root: Path) -> tempfile.TemporaryDirectory:
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return tempfile.TemporaryDirectory(dir=root, prefix="w-")
