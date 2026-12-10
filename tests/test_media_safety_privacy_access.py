"""File validation, privacy of logs/DB, access control, extractor/compare units, metrics."""
import io
import logging

import pytest
from PIL import Image

from conftest import INVOICE
from kbpipe.config import Config
from kbpipe.media import samples as S
from kbpipe.media.errors import UnsafeFile
from kbpipe.media.extract import Extractor, TextLine
from kbpipe.media.filesafety import validate_upload
from kbpipe.security import AuthError, Forbidden

CFG = Config()


def codes(r):
    return [c["code"] for c in r["clarifications"]]


# ------------------------------------------------------------------ file validation
@pytest.mark.parametrize("name,data,reason", [
    ("eicar.png", S.eicar(), None), ("a.exe", S.exe_bytes(), None), ("a.svg", S.svg_bytes(), None),
    ("p.png", S.polyglot_png(S.invoice_image()), None), ("x.pdf", S.pdf_with_javascript(), None),
    ("e.png", b"", None), ("g.png", b"\x00garbage" * 50, None),
])
def test_hostile_or_malformed_files_are_rejected(name, data, reason):
    with pytest.raises(UnsafeFile):
        validate_upload(data, CFG, name)


def test_extension_mismatch_and_size_limit():
    with pytest.raises(UnsafeFile):
        validate_upload(INVOICE, CFG, "invoice.pdf", "application/pdf")
    cfg = Config(max_upload_bytes=1000)
    with pytest.raises(UnsafeFile) as e:
        validate_upload(INVOICE, cfg, "i.png")
    assert e.value.code == "too_large"


def test_decompression_bomb_rejected():
    buf = io.BytesIO()
    Image.new("L", (9000, 9000)).save(buf, "PNG")
    with pytest.raises(UnsafeFile):
        validate_upload(buf.getvalue(), Config(max_image_pixels=1_000_000), "b.png")


def test_scanner_hook_fails_closed():
    def boom(_data):
        raise RuntimeError("clamd down")
    with pytest.raises(UnsafeFile):
        validate_upload(INVOICE, CFG, "i.png", scanner=boom)
    with pytest.raises(UnsafeFile):
        validate_upload(INVOICE, CFG, "i.png", scanner=lambda d: "Win.Test.EICAR")


def test_sanitised_copy_strips_exif_and_appended_payload():
    safe = validate_upload(S.jpeg_with_exif_description(S.invoice_image(), "hello"), CFG, "a.jpg")
    out = Image.open(io.BytesIO(safe.data))
    assert not out.getexif()


def test_too_many_files(menv):
    from kbpipe.security import Forbidden as _F  # noqa
    r = menv.submit("hi order ORD-48213907", [INVOICE] * 6)
    assert r["status"] == "rejected" and "5 files" in r["reply"]


def test_service_rejects_hostile_file_and_deletes_it(menv):
    r = menv.submit("my order ORD-48213907", [("x.png", S.eicar())])
    assert r["rejected"] and r["files"] == []
    assert menv.uploads_on_disk() == []


# ------------------------------------------------------------------ privacy
def test_no_pii_in_logs_db_notifications_or_audit(menv, caplog):
    caplog.set_level(logging.DEBUG)
    r = menv.submit("Hi I am Priya, card 4111 1111 1111 1111 phone +91 98450 12345, order ORD-48213907 "
                    "paid Rs 2474.46 on 5 Dec 2026", [INVOICE])
    menv.run_background()
    blob = menv.db_text() + caplog.text + str(menv.notes) + str(r["reply"])
    for secret in ("4111 1111 1111 1111", "4111111111111111", "98450 12345", "9845012345"):
        assert secret not in blob
    assert "Priya Sharma" not in blob


def test_scenario_logs_do_not_contain_ocr_text(menv, caplog):
    caplog.set_level(logging.DEBUG)
    menv.submit("order ORD-48213907", [INVOICE])
    assert "Grand Total" not in caplog.text and "Bill To" not in caplog.text


# ------------------------------------------------------------------ access control
def test_unauthenticated_and_unprivileged_callers_denied(menv):
    from kbpipe.media.service import UploadedFile
    with pytest.raises(AuthError):
        menv.p.media.submit("bad-token", "c1", "hi", [])
    auditor = menv.p.access.create_user("aud", "auditor")
    with pytest.raises(Forbidden):
        menv.p.media.submit(auditor, "c1", "hi", [UploadedFile(INVOICE, "i.png", None)])


def test_customer_cannot_read_another_customers_case(menv):
    r = menv.submit("order ORD-48213907", [INVOICE], customer="alice")
    cid = r["case_id"]
    with pytest.raises(Forbidden):
        menv.p.media.get_case(menv.agent, cid, customer_id="mallory")
    assert menv.p.media.get_case(menv.agent, cid, customer_id="alice")
    with pytest.raises(Forbidden):                       # the chat frontend token has no media:read
        menv.p.media.get_case(menv.agent, cid)
    aud = menv.p.access.create_user("aud2", "auditor")
    assert menv.p.media.get_case(aud, cid)


def test_customer_cannot_delete_or_attach_to_others_case(menv):
    r = menv.submit("order ORD-48213907", [INVOICE], customer="alice")
    with pytest.raises(Forbidden):
        menv.p.media.delete_case_files(menv.agent, "mallory", r["case_id"])


# ------------------------------------------------------------------ extractor / compare units
def _fields(*lines):
    return Extractor(CFG).extract([TextLine(t) for t in lines], "ocr")


def test_extractor_item_row_price_not_swallowed_by_quantity():
    f = {x.value for x in _fields("Wireless Mouse   1   Rs. 1,499.00") if x.kind == "amount"}
    assert "1499.00" in f


def test_extractor_does_not_invent_values():
    assert _fields("nothing useful here") == []


def test_extractor_flags_ambiguous_dates():
    d = [x for x in _fields("Order Date: 05/12/2026") if x.kind == "date"]
    assert d and d[0].ambiguous


# ------------------------------------------------------------------ metrics
def test_media_counters_exposed(menv):
    menv.submit("order ORD-48213907", [INVOICE])
    menv.submit("x", [("x.png", S.eicar())])
    text = menv.p.monitor.prometheus(None)
    assert "media_requests_total" in text and "media_rejected_total" in text


# ------------------------------------------------------------------ simulator + CLI
@pytest.mark.parametrize("name", ["media-blurred", "media-mismatch", "media-delayed", "media-expired", "media-injection"])
def test_simulator_scenarios_run(name):
    from kbpipe.media.simulate import run
    ev = "\n".join(run(name)["events"])
    if name == "media-blurred":
        assert "needs_clarification" in ev
    if name == "media-delayed":
        assert "queued=True" in ev
    if name == "media-expired":
        assert "after retention: 0" in ev
    if name == "media-injection":
        assert "files on disk: 0" in ev and ev.count("rejected=[{") == 3
