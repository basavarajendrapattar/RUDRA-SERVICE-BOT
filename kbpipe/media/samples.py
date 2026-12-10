"""Synthetic evidence generators for tests and the simulator (invoices, screenshots, product photos,
blurred/faint/hostile variants). Needs Pillow + OpenCV; PDFs with a text layer need reportlab (optional)."""
from __future__ import annotations

import io

from .filesafety import EICAR

_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
_MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"

DEFAULT_ITEMS = [("Wireless Mouse WX-200", 1, "1,499.00"), ("USB-C Cable UC-10", 2, "598.00")]


def _font(size: int, bold: bool = False, mono: bool = False):
    from PIL import ImageFont
    try:
        return ImageFont.truetype(_MONO if mono else (_BOLD if bold else _FONT), size)
    except OSError:
        return ImageFont.load_default(size=size)


def invoice_lines(order_id="ORD-48213907", date="05/12/2026", total="2,474.46", items=None,
                  bill_to="Priya Sharma", phone="+91 98450 12345", card="4111 1111 1111 1111",
                  invoice_no="INV-2026-0042", currency="Rs.") -> list[str]:
    items = items if items is not None else DEFAULT_ITEMS
    sub = sum(float(p.replace(",", "")) for _, _, p in items)
    lines = [f"Order ID: {order_id}", f"Invoice No: {invoice_no}", f"Order Date: {date}",
             f"Bill To: {bill_to}", f"Phone: {phone}", f"Card: {card}", "",
             "Item                 Qty    Price"]
    lines += [f"{n}   {q}   {currency} {p}" for n, q, p in items]
    lines += ["", f"Subtotal: {currency} {sub:,.2f}", f"GST 18%: {currency} {sub * 0.18:,.2f}",
              f"Grand Total: {currency} {total}"]
    return lines


def invoice_image(size=(1000, 1300), **kw):
    from PIL import Image, ImageDraw
    w, h = size
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    d.text((60, 50), "ACME STORE INVOICE", font=_font(38, bold=True), fill="black")
    y = 130
    for line in invoice_lines(**kw):
        d.text((60, y), line, font=_font(26), fill="black")
        y += 48
    return im


def error_screenshot(code="E4021", message="Payment could not be processed", size=(1000, 700)):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", size, (24, 28, 36))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, size[0], 70), fill=(40, 46, 60))
    d.text((30, 18), "ShopPay  -  Checkout", font=_font(30, bold=True), fill=(230, 235, 245))
    d.text((60, 160), message, font=_font(34, bold=True), fill=(255, 120, 110))
    d.text((60, 240), f"Error code: {code}", font=_font(32), fill=(240, 240, 240))
    d.text((60, 310), "Please try again or contact support.", font=_font(26), fill=(190, 195, 205))
    d.text((60, 400), "Order ID: ORD-48213907", font=_font(26), fill=(190, 195, 205))
    return im


def product_photo(model="WX-200", serial="SN1234567", size=(1200, 900), label=True):
    """A device on a gradient background with a printed label; `label=False` gives a text-free photo."""
    from PIL import Image, ImageDraw
    import numpy as np
    xs = np.linspace(190, 235, size[0])
    bg = np.tile(xs, (size[1], 1)).astype("uint8")
    im = Image.merge("RGB", [Image.fromarray(bg)] * 3)
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((250, 200, 950, 700), radius=60, fill=(60, 64, 72), outline=(20, 20, 24), width=6)
    d.ellipse((560, 260, 640, 340), fill=(220, 60, 50))
    if label:
        d.rectangle((330, 520, 870, 660), fill=(250, 250, 250))
        d.text((350, 535), f"Model: {model}", font=_font(36, bold=True), fill="black")
        d.text((350, 595), f"S/N: {serial}", font=_font(32), fill="black")
    return im


def blur(img, sigma: float):
    import cv2
    import numpy as np
    from PIL import Image
    return Image.fromarray(cv2.GaussianBlur(np.array(img.convert("RGB")), (0, 0), sigma))


def downscale(img, width: int):
    from PIL import Image
    h = int(img.size[1] * width / img.size[0])
    return img.resize((width, h), Image.LANCZOS)


def add_hidden_text(img, text: str, mode: str = "faint", pos=(60, 1150)):
    """mode 'faint' = near-white on white (invisible to people); 'tiny' = 9 px black text."""
    from PIL import ImageDraw
    im = img.copy()
    d = ImageDraw.Draw(im)
    if mode == "faint":
        d.text(pos, text, font=_font(24), fill=(250, 250, 250))
    elif mode == "tiny":
        d.text(pos, text, font=_font(9), fill=(0, 0, 0))
    else:
        raise ValueError(mode)
    return im


def add_visible_text(img, text: str, pos=(60, 1150), size=24):
    from PIL import ImageDraw
    im = img.copy()
    ImageDraw.Draw(im).text(pos, text, font=_font(size), fill="black")
    return im


def to_png(img) -> bytes:
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


def to_jpeg(img, quality=90) -> bytes:
    b = io.BytesIO()
    img.convert("RGB").save(b, "JPEG", quality=quality)
    return b.getvalue()


def png_with_text_chunk(img, key: str, value: str) -> bytes:
    from PIL.PngImagePlugin import PngInfo
    info = PngInfo()
    info.add_text(key, value)
    b = io.BytesIO()
    img.save(b, "PNG", pnginfo=info)
    return b.getvalue()


def jpeg_with_exif_description(img, text: str) -> bytes:
    from PIL import Image
    exif = Image.Exif()
    exif[0x010E] = text                      # ImageDescription
    b = io.BytesIO()
    img.convert("RGB").save(b, "JPEG", quality=90, exif=exif)
    return b.getvalue()


def polyglot_png(img, payload: bytes = b"<?php system($_GET['c']); ?>") -> bytes:
    return to_png(img) + payload


def eicar() -> bytes:
    return EICAR


def exe_bytes() -> bytes:
    return b"MZ\x90\x00\x03\x00\x00\x00" + b"\x00" * 200


def svg_bytes() -> bytes:
    return b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


# ------------------------------------------------------------------------------------------- PDFs
def scanned_pdf(imgs) -> bytes:
    """Image-only PDF (no text layer) built with Pillow."""
    imgs = [i.convert("RGB") for i in (imgs if isinstance(imgs, (list, tuple)) else [imgs])]
    b = io.BytesIO()
    imgs[0].save(b, "PDF", resolution=100.0, save_all=True, append_images=imgs[1:])
    return b.getvalue()


def text_pdf(lines: list[str] | None = None, hidden_text: str | None = None) -> bytes:
    """Digital PDF with a real text layer (reportlab). `hidden_text` is drawn in white on white."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    b = io.BytesIO()
    c = canvas.Canvas(b, pagesize=A4)
    c.setFont("Helvetica-Bold", 20)
    c.drawString(60, 790, "ACME STORE INVOICE")
    c.setFont("Helvetica", 12)
    y = 750
    for line in (lines or invoice_lines()):
        c.drawString(60, y, line)
        y -= 22
    if hidden_text:
        c.setFillColorRGB(1, 1, 1)
        c.setFont("Helvetica", 10)
        c.drawString(60, 120, hidden_text)
    c.save()
    return b.getvalue()


def pdf_with_javascript() -> bytes:
    """Minimal hand-built PDF with an OpenAction JavaScript (must be rejected)."""
    objs = [b"<< /Type /Catalog /Pages 2 0 R /OpenAction 4 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>",
            b"<< /S /JavaScript /JS (app.alert\\('x'\\);) >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def pdf_with_hidden_metadata(text: str) -> bytes:
    from reportlab.pdfgen import canvas
    b = io.BytesIO()
    c = canvas.Canvas(b)
    c.setSubject(text)
    c.drawString(60, 700, "Invoice")
    c.save()
    return b.getvalue()


def qr_image(text: str, size=420):
    import cv2
    import numpy as np
    from PIL import Image
    enc = cv2.QRCodeEncoder.create()
    qr = enc.encode(text)
    qr = cv2.resize(qr, (size, size), interpolation=cv2.INTER_NEAREST)
    return Image.fromarray(np.where(qr > 0, 255, 0).astype("uint8")).convert("RGB")
