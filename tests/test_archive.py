import io
import zipfile

import openpyxl
import pytest

from doc_intel.archive import ArchiveRejected, Limits, detect_kind, expand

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
