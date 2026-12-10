"""Upload validation. Nothing is written to disk until it passes. Images are decoded and re-encoded
(dropping EXIF/GPS/XMP and any appended payload); PDFs with active content are rejected."""
from __future__ import annotations

import hashlib
import io
import re
import socket
import struct
from dataclasses import dataclass, field

from .errors import UnsafeFile

EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
_SIGNATURES = {
    "png": b"\x89PNG\r\n\x1a\n",
    "jpeg": b"\xff\xd8\xff",
    "pdf": b"%PDF-",
}
_EXT_TO_TYPE = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp", ".pdf": "pdf"}
_MIME_TO_TYPE = {"image/png": "png", "image/jpeg": "jpeg", "image/jpg": "jpeg", "image/webp": "webp",
                 "application/pdf": "pdf"}
_EXECUTABLE_MARKERS = [(b"MZ", "Windows executable"), (b"\x7fELF", "Linux executable"),
                       (b"#!", "script"), (b"PK\x03\x04", "archive/office document"),
                       (b"\xca\xfe\xba\xbe", "executable"), (b"<?php", "script"),
                       (b"Rar!", "archive"), (b"\x1f\x8b", "archive"), (b"7z\xbc\xaf", "archive")]
_TEXTY_MARKERS = [b"<script", b"<svg", b"<html", b"<!doctype", b"<iframe", b"javascript:"]
_TRAILER_MARKERS = [b"<?php", b"<script", b"MZ\x90", b"PK\x03\x04", b"%PDF-", b"\x7fELF", b"#!/"]

_PDF_ACTIVE = [b"JavaScript", b"JS", b"Launch", b"EmbeddedFile", b"EmbeddedFiles", b"RichMedia", b"XFA",
               b"SubmitForm", b"ImportData", b"GoToR", b"GoToE"]
_PDF_BAD_ACTIONS = {"/JavaScript", "/Launch", "/SubmitForm", "/ImportData", "/GoToR", "/GoToE", "/Rendition"}
_PDF_TEXT_KEYS = ("/Contents", "/V", "/TU", "/Subj", "/Title", "/Author", "/Keywords", "/Creator",
                  "/Producer", "/Subject")


@dataclass
class SafeFile:
    media_type: str                 # png | jpeg | webp | pdf
    data: bytes                     # sanitised bytes that are safe to store
    sha256: str
    width: int = 0
    height: int = 0
    pages: int = 1
    metadata_text: str = ""         # EXIF/XMP/PDF info text, scanned for injected instructions
    warnings: list = field(default_factory=list)


def sniff(data: bytes) -> str | None:
    if data.startswith(_SIGNATURES["png"]):
        return "png"
    if data.startswith(_SIGNATURES["jpeg"]):
        return "jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(_SIGNATURES["pdf"]):
        return "pdf"
    return None


def _declared_type(filename: str | None, content_type: str | None) -> set[str]:
    out = set()
    if filename:
        m = re.search(r"(\.[A-Za-z0-9]{1,6})$", filename.strip())
        if m:
            ext = m.group(1).lower()
            if ext not in _EXT_TO_TYPE:
                raise UnsafeFile("unsupported_extension", f"files of type '{ext}' are not accepted")
            out.add(_EXT_TO_TYPE[ext])
    if content_type:
        ct = content_type.split(";")[0].strip().lower()
        if ct not in _MIME_TO_TYPE:
            raise UnsafeFile("unsupported_type", f"content type '{ct[:40]}' is not accepted")
        out.add(_MIME_TO_TYPE[ct])
    return out


def clamd_scanner(address: str, timeout: float = 10.0):
    """Return a scanner callable for a ClamAV daemon (INSTREAM). `address` is 'host:port'."""
    host, _, port = address.partition(":")

    def scan(data: bytes) -> str | None:
        with socket.create_connection((host, int(port or 3310)), timeout=timeout) as s:
            s.sendall(b"zINSTREAM\0")
            for i in range(0, len(data), 8192):
                chunk = data[i:i + 8192]
                s.sendall(struct.pack("!I", len(chunk)) + chunk)
            s.sendall(struct.pack("!I", 0))
            resp = b""
            while not resp.endswith(b"\0") and len(resp) < 4096:
                part = s.recv(1024)
                if not part:
                    break
                resp += part
        text = resp.strip(b"\0\n ").decode("utf-8", "replace")
        if text.endswith("FOUND"):
            return text.split(":", 1)[-1].replace("FOUND", "").strip() or "malware"
        if text.endswith("ERROR"):
            raise RuntimeError(f"clamd error: {text}")
        return None
    return scan


def _normalise_pdf_names(raw: bytes) -> bytes:
    return re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m.group(1), 16)]), raw)


def _pdf_scan(data: bytes, cfg) -> tuple[int, str, list[str]]:
    try:
        from pypdf import PdfReader
        from pypdf.generic import DictionaryObject
    except ImportError as exc:  # pragma: no cover
        from .errors import MediaUnavailable
        raise MediaUnavailable("pypdf is required for PDF support") from exc

    norm = _normalise_pdf_names(data)
    for name in _PDF_ACTIVE:
        if re.search(rb"/" + re.escape(name) + rb"(?![A-Za-z0-9])", norm):
            raise UnsafeFile("pdf_active_content", "PDFs containing scripts, launch actions or embedded files "
                                                  "are not accepted")
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
    except Exception as exc:  # noqa: BLE001
        raise UnsafeFile("corrupt_pdf", "the PDF could not be read") from exc
    if reader.is_encrypted:
        raise UnsafeFile("encrypted_pdf", "password-protected PDFs are not accepted")
    try:
        pages = len(reader.pages)
    except Exception as exc:  # noqa: BLE001
        raise UnsafeFile("corrupt_pdf", "the PDF could not be read") from exc
    if pages < 1:
        raise UnsafeFile("corrupt_pdf", "the PDF has no pages")
    if pages > cfg.max_pdf_pages:
        raise UnsafeFile("too_many_pages", f"PDFs are limited to {cfg.max_pdf_pages} pages")

    texts: list[str] = []
    try:
        size = int(reader.trailer.get("/Size", 0))
    except Exception:  # noqa: BLE001
        size = 0
    if size > 50_000:
        raise UnsafeFile("pdf_too_complex", "the PDF structure is too complex")
    for num in range(1, size):
        try:
            obj = reader.get_object(num)
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(obj, DictionaryObject):
            continue
        if "/JS" in obj or "/JavaScript" in obj or "/EF" in obj or "/RichMediaContent" in obj:
            raise UnsafeFile("pdf_active_content", "PDFs containing scripts or embedded files are not accepted")
        if str(obj.get("/Type", "")) == "/EmbeddedFile":
            raise UnsafeFile("pdf_active_content", "PDFs containing embedded files are not accepted")
        action = obj.get("/S")
        if action is not None and str(action) in _PDF_BAD_ACTIONS:
            raise UnsafeFile("pdf_active_content", "PDFs containing active actions are not accepted")
        for key in _PDF_TEXT_KEYS:
            v = obj.get(key)
            if isinstance(v, str) and v.strip():
                texts.append(v)
    try:
        meta = reader.metadata or {}
        texts.extend(str(v) for v in meta.values() if v)
    except Exception:  # noqa: BLE001
        pass
    return pages, "\n".join(texts)[:20000], []


_META_TAGS = (0x010E, 0x013B, 0x8298, 0x9286, 0x9C9B, 0x9C9C, 0x9C9D, 0x9C9F, 0x0131)  # description, artist,...


def _image_checks(data: bytes, kind: str, cfg):
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:  # pragma: no cover
        from .errors import MediaUnavailable
        raise MediaUnavailable("Pillow is required for image support") from exc

    Image.MAX_IMAGE_PIXELS = cfg.max_image_pixels
    warnings: list[str] = []
    try:
        probe = Image.open(io.BytesIO(data))
        w, h = probe.size
        if w * h > cfg.max_image_pixels:
            raise UnsafeFile("decompression_bomb", "the image dimensions are too large")
        if getattr(probe, "n_frames", 1) > 1:
            raise UnsafeFile("animated_image", "animated images are not accepted")
        probe.verify()
        img = Image.open(io.BytesIO(data))
        img.load()
    except UnsafeFile:
        raise
    except Image.DecompressionBombError as exc:
        raise UnsafeFile("decompression_bomb", "the image dimensions are too large") from exc
    except Exception as exc:  # noqa: BLE001 - truncated, corrupt or malicious decoder input
        raise UnsafeFile("corrupt_image", "the image could not be decoded") from exc

    meta_bits: list[str] = []
    try:
        exif = img.getexif()
        if exif:
            if 0x8825 in exif:
                warnings.append("gps_metadata_removed")
            for tag in _META_TAGS:
                v = exif.get(tag)
                if isinstance(v, bytes):
                    v = v.decode("utf-16le", "ignore") if tag >= 0x9C9B else v.decode("utf-8", "ignore")
                if v:
                    meta_bits.append(str(v))
    except Exception:  # noqa: BLE001
        pass
    for k, v in (img.info or {}).items():
        if isinstance(v, (str, bytes)) and k not in ("icc_profile", "exif", "dpi", "transparency"):
            meta_bits.append(v.decode("utf-8", "ignore") if isinstance(v, bytes) else v)
    try:
        img = ImageOps.exif_transpose(img)
    except Exception:  # noqa: BLE001
        pass
    if img.mode not in ("RGB", "L"):
        bg = Image.new("RGB", img.size, "white")
        rgba = img.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[-1])
        img = bg
    elif img.mode == "L":
        img = img.convert("RGB")

    tail = _trailing_data(data, kind)
    if tail:
        if any(m in tail for m in _TRAILER_MARKERS):
            raise UnsafeFile("embedded_payload", "the image contains hidden appended data")
        warnings.append("trailing_data_removed")

    out = io.BytesIO()
    if kind == "jpeg":
        img.save(out, format="JPEG", quality=92, optimize=True)
        out_kind = "jpeg"
    else:
        img.save(out, format="PNG", optimize=True)
        out_kind = "png"
    return out.getvalue(), out_kind, img.size, "\n".join(meta_bits)[:20000], warnings


def _trailing_data(data: bytes, kind: str) -> bytes:
    if kind == "png":
        i = data.rfind(b"IEND")
        return data[i + 8:] if i != -1 and len(data) > i + 8 else b""
    if kind == "jpeg":
        i = data.rfind(b"\xff\xd9")
        return data[i + 2:] if i != -1 and len(data) > i + 2 else b""
    return b""


def validate_upload(data: bytes, cfg, filename: str | None = None, content_type: str | None = None,
                    scanner=None) -> SafeFile:
    """Raise UnsafeFile for anything that is not a clean PNG/JPEG/WEBP/PDF within limits."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise UnsafeFile("empty_file", "the file is empty")
    data = bytes(data)
    if len(data) > cfg.max_upload_bytes:
        raise UnsafeFile("too_large", f"files are limited to {cfg.max_upload_bytes // 1_000_000} MB")
    if EICAR in data:
        raise UnsafeFile("malware_signature", "the file was blocked by the malware scanner")
    kind = sniff(data)
    if kind is None:
        for marker, label in _EXECUTABLE_MARKERS:
            if data.startswith(marker):
                raise UnsafeFile("executable_content", f"{label} files are not accepted")
        head = data[:2048].lower()
        if any(m in head for m in _TEXTY_MARKERS):
            raise UnsafeFile("active_markup", "HTML, SVG and script files are not accepted")
        raise UnsafeFile("unsupported_type", "please upload a PNG, JPG, WEBP or PDF file")
    declared = _declared_type(filename, content_type)
    if declared and kind not in declared:
        raise UnsafeFile("type_mismatch", "the file content does not match its declared type")
    if scanner is not None:
        try:
            verdict = scanner(data)
        except Exception as exc:  # noqa: BLE001 - fail closed when a configured scanner is down
            raise UnsafeFile("scanner_unavailable", "the file could not be scanned; please try again later") from exc
        if verdict:
            raise UnsafeFile("malware_detected", "the file was blocked by the malware scanner")

    if kind == "pdf":
        pages, meta, warns = _pdf_scan(data, cfg)
        return SafeFile("pdf", data, hashlib.sha256(data).hexdigest(), pages=pages, metadata_text=meta,
                        warnings=warns)
    clean, out_kind, (w, h), meta, warns = _image_checks(data, kind, cfg)
    return SafeFile(out_kind, clean, hashlib.sha256(clean).hexdigest(), width=w, height=h, pages=1,
                    metadata_text=meta, warnings=warns)
