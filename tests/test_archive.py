import io
import zipfile
from email import message_from_bytes, policy
from email.message import EmailMessage

import openpyxl
import pytest

from doc_intel.archive import ArchiveRejected, Limits, detect_kind, expand
from doc_intel.formats import detect_any

PDF = b"%PDF-1.7\n" + b"x" * 50
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20
JPG = b"\xff\xd8\xff\xe0" + b"x" * 20
TIFF = b"II*\x00" + b"x" * 20
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"x" * 50


def make_zip(members: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            if isinstance(data, dict):
                data = make_zip(data)
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return buf.getvalue()


def xlsx_bytes() -> bytes:
    wb = openpyxl.Workbook()
    wb.active["A1"] = "x"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def docx_bytes() -> bytes:
    return make_zip({"[Content_Types].xml": b"<Types/>", "word/document.xml": b"<w:document/>"})


def odt_bytes() -> bytes:
    mime = b"application/vnd.oasis.opendocument.text"
    return make_zip({"mimetype": mime, "content.xml": b"<x/>"})


def names(entries):
    return [e.file_name for e in entries]


def test_detect_kinds():
    assert detect_kind(PDF, "a.pdf") == "pdf"
    assert detect_kind(make_zip({"a.pdf": PDF}), "d.zip") == "zip"
    assert detect_kind(PNG, "p.png") == "image"
    assert detect_kind(JPG, "p.jpeg") == "image"
    assert detect_kind(TIFF, "p.tif") == "image"
    assert detect_kind(b"hello", "x.txt") == "unsupported"
    assert detect_kind(xlsx_bytes(), "b.xlsx") == "xlsx"
    assert detect_kind(docx_bytes(), "f.docx") == "docx"
    assert detect_kind(odt_bytes(), "f.odt") == "odt"
    assert detect_kind(OLE, "AE LOT 01.doc") == "doc"
    assert detect_kind(OLE, "BPU.XLS") == "xls"
    assert detect_kind(OLE, "x.ppt") == "unsupported"


def test_single_file_passthrough():
    [e] = expand(PDF, "a.pdf", Limits())
    assert (e.file_name, e.path, e.kind, e.status, e.data) == ("a.pdf", "a.pdf", "pdf", "ok", PDF)


def test_nested_zip_expanded_with_paths():
    data = make_zip({"AO/CPS.pdf": PDF, "AO/inner.zip": {"BPU.pdf": PDF}})
    entries = expand(data, "d.zip", Limits())
    assert [(e.file_name, e.path, e.kind) for e in entries] == [
        ("CPS.pdf", "AO/CPS.pdf", "pdf"),
        ("BPU.pdf", "AO/inner.zip/BPU.pdf", "pdf"),
    ]


def test_junk_skipped_silently():
    data = make_zip(
        {
            "__MACOSX/._x.pdf": PDF,
            "AO/.DS_Store": b"junk",
            "AO/Thumbs.db": b"junk",
            "AO/desktop.ini": b"junk",
            "AO/~$x.docx": b"junk",
            "AO/empty.pdf": b"",
            "AO/sub/": b"",
            "AO/real.pdf": PDF,
        }
    )
    assert names(expand(data, "d.zip", Limits())) == ["real.pdf"]


def test_cp437_names_decoded():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        info = zipfile.ZipInfo("placeholder.pdf")
        z.writestr(info, PDF)
    raw = buf.getvalue().replace(b"placeholder.pdf", "Stérilisati.pdf".encode("cp437"))
    [e] = expand(raw, "d.zip", Limits())
    assert e.file_name == "Stérilisati.pdf"


def test_utf8_names_kept():
    [e] = expand(make_zip({"Plan_Stérilisation.jpeg": JPG}), "d.zip", Limits())
    assert e.file_name == "Plan_Stérilisation.jpeg"


def test_duplicate_names_get_suffix():
    data = make_zip({"a/CPS.pdf": PDF, "b/CPS.pdf": PDF, "c/CPS.pdf": PDF})
    assert names(expand(data, "d.zip", Limits())) == ["CPS.pdf", "CPS (2).pdf", "CPS (3).pdf"]


def test_unsupported_member_listed():
    [e] = expand(make_zip({"notes.txt": b"hello"}), "d.zip", Limits())
    assert (e.status, e.error_code, e.data) == ("skipped", "unsupported_type", None)


def set_encrypted_flag(data: bytes) -> bytes:
    """zipfile resets flag bits on write, so set bit 0 in the local and central headers."""
    raw = bytearray(data)
    for sig, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        pos = raw.find(sig)
        raw[pos + offset] |= 0x1
    return bytes(raw)


def test_encrypted_member_listed():
    [e] = expand(set_encrypted_flag(make_zip({"sec.pdf": PDF})), "d.zip", Limits())
    assert (e.status, e.error_code, e.data) == ("skipped", "encrypted", None)


def test_too_many_files_rejected():
    data = make_zip({"a.pdf": PDF, "b.pdf": PDF, "c.pdf": PDF})
    with pytest.raises(ArchiveRejected) as exc:
        expand(data, "d.zip", Limits(max_files=2))
    assert exc.value.code == "too_large"


def test_total_size_rejected():
    data = make_zip({"a.pdf": PDF + b"y" * 2000, "b.pdf": PDF + b"z" * 2000})
    with pytest.raises(ArchiveRejected) as exc:
        expand(data, "d.zip", Limits(max_total_bytes=3000))
    assert exc.value.code == "too_large"


def test_zip_bomb_rejected():
    data = make_zip({"bomb.pdf": PDF + b"\x00" * (5 * 1024 * 1024)})
    with pytest.raises(ArchiveRejected) as exc:
        expand(data, "d.zip", Limits(max_ratio=200))
    assert exc.value.code == "zip_bomb"


def test_corrupt_zip_rejected():
    with pytest.raises(ArchiveRejected) as exc:
        expand(b"PK\x03\x04garbage", "d.zip", Limits())
    assert exc.value.code == "corrupt"


def test_depth_limit():
    data = make_zip({"l1.zip": {"l2.zip": {"deep.pdf": PDF}, "ok.pdf": PDF}})
    entries = expand(data, "d.zip", Limits(max_depth=1))
    by_name = {e.file_name: e for e in entries}
    assert by_name["ok.pdf"].status == "ok"
    assert by_name["l2.zip"].status == "skipped"
    assert by_name["l2.zip"].error_code == "too_large"


def make_eml(*attachments: tuple[str, bytes, str]) -> bytes:
    msg = EmailMessage()
    msg["Subject"] = "hi"
    msg["From"] = "a@example.com"
    msg["To"] = "b@example.com"
    msg.set_content("body")
    for name, data, mime in attachments:
        if mime == "message/rfc822":
            msg.add_attachment(message_from_bytes(data, policy=policy.default), filename=name)
        else:
            maintype, subtype = mime.split("/")
            msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return msg.as_bytes()


def pdf_att(name="a.pdf"):
    return (name, PDF, "application/pdf")


def by_path(entries):
    return {e.path: e for e in entries}


def test_default_detect_is_unchanged():
    data = make_zip({"a.pdf": PDF, "n/b.png": PNG, "c.bin": b"\x00\x01"})
    got = [(e.path, e.kind, e.status) for e in expand(data, "d.zip", Limits())]
    assert got == [
        ("a.pdf", "pdf", "ok"),
        ("n/b.png", "image", "ok"),
        ("c.bin", "unsupported", "skipped"),
    ]


PPTX_PARTS = {"ppt/presentation.xml": b"<p/>", "ppt/slides/s1.xml": b"<a/>"}


def test_legacy_expand_still_skips_new_kinds():
    data = make_zip({"notes.txt": b"hello", "deck.pptx": make_zip(PPTX_PARTS)})
    got = {e.path: e for e in expand(data, "d.zip", Limits())}
    assert got["notes.txt"].status == "skipped"
    assert got["notes.txt"].error_code == "unsupported_type"
    assert got["deck.pptx/ppt/presentation.xml"].status == "skipped"  # expanded as a ZIP


def test_full_detect_reads_new_kinds():
    data = make_zip({"notes.txt": b"hello", "deck.pptx": make_zip(PPTX_PARTS)})
    got = by_path(expand(data, "d.zip", Limits(), detect_any))
    assert got["notes.txt"].kind == "txt"
    assert got["deck.pptx"].kind == "pptx"


def test_email_in_zip_lists_attachments():
    data = make_zip({"zip/mail.eml": make_eml(pdf_att())})
    entries = expand(data, "d.zip", Limits(), detect_any)
    assert [(e.file_name, e.path, e.kind) for e in entries] == [
        ("mail.eml", "zip/mail.eml", "eml"),
        ("a.pdf", "zip/mail.eml/a.pdf", "pdf"),
    ]


def test_top_level_email_expands():
    entries = expand(make_eml(pdf_att()), "m.eml", Limits(), detect_any)
    assert [(e.file_name, e.path, e.kind) for e in entries] == [
        ("m.eml", "m.eml", "eml"),
        ("a.pdf", "m.eml/a.pdf", "pdf"),
    ]
    assert entries[0].data is not None


def test_email_attached_to_email_and_zip_attachment():
    inner = make_eml(("b.csv", b"a,b\n1,2\n", "text/csv"))
    docs = make_zip({"c.txt": b"hello"})
    outer = make_eml(("inner.eml", inner, "message/rfc822"), ("docs.zip", docs, "application/zip"))
    got = by_path(expand(outer, "o.eml", Limits(), detect_any))
    assert got["o.eml/inner.eml"].kind == "eml"
    assert got["o.eml/inner.eml/b.csv"].kind == "csv"
    assert got["o.eml/docs.zip/c.txt"].kind == "txt"
    assert all(e.status == "ok" for e in got.values())


def test_attachment_depth_limit():
    deep = make_eml(pdf_att())
    mid = make_eml(("deep.eml", deep, "message/rfc822"))
    outer = make_eml(("mid.eml", mid, "message/rfc822"))
    got = by_path(expand(outer, "o.eml", Limits(max_depth=1), detect_any))
    assert got["o.eml/mid.eml"].status == "ok"
    skipped = got["o.eml/mid.eml/deep.eml"]
    assert skipped.status == "skipped"
    assert skipped.error_code == "too_large"
    assert "o.eml/mid.eml/deep.eml/a.pdf" not in got


def test_attachment_bytes_count_toward_total():
    outer = make_eml(("a.pdf", PDF + b"y" * 500, "application/pdf"))
    with pytest.raises(ArchiveRejected) as exc:
        expand(outer, "o.eml", Limits(max_total_bytes=100), detect_any)
    assert exc.value.code == "too_large"


def test_unreadable_email_is_skipped_corrupt(monkeypatch):
    def boom(data, kind):
        raise ValueError("bad")

    monkeypatch.setattr("doc_intel.emails.read_email", boom)
    entries = expand(b"x", "m.msg", Limits(), lambda d, n: "msg")
    assert [(e.status, e.error_code) for e in entries] == [("skipped", "corrupt")]


def test_zip_too_deep_message_is_unchanged():
    data = make_zip({"a.zip": {"b.zip": {"c.pdf": PDF}}})
    entries = expand(data, "d.zip", Limits(max_depth=1))
    assert entries[0].error_message == "ZIP nested too deep"


def test_duplicate_attachment_names_are_made_unique():
    outer = make_eml(pdf_att("invoice.pdf"), pdf_att("invoice.pdf"))
    entries = expand(outer, "o.eml", Limits(), detect_any)
    assert [e.file_name for e in entries[1:]] == ["invoice.pdf", "invoice (2).pdf"]
