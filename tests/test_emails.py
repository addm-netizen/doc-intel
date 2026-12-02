from email.message import EmailMessage
from types import SimpleNamespace

from doc_intel import emails
from doc_intel.emails import Email, email_pages, read_email


def _base() -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = "Facture mars"
    msg["From"] = "Alice <alice@example.com>"
    msg["To"] = "bob@example.com"
    msg["Date"] = "Mon, 02 Mar 2026 10:00:00 +0000"
    return msg


def test_eml_headers_and_plain_body():
    msg = _base()
    msg.set_content("Bonjour Bob,\nCi-joint la facture.")
    mail = read_email(msg.as_bytes(), "eml")
    assert mail.subject == "Facture mars"
    assert "alice@example.com" in mail.sender
    assert mail.to == "bob@example.com"
    assert "2026" in mail.date
    assert mail.body_markdown.strip() == "Bonjour Bob,\nCi-joint la facture."


def test_eml_html_only_body_is_converted():
    msg = _base()
    msg.set_content(
        "<h2>Titre</h2><table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>",
        subtype="html",
    )
    mail = read_email(msg.as_bytes(), "eml")
    assert "## Titre" in mail.body_markdown
    assert "| A | B |" in mail.body_markdown


def test_eml_attachments_returned():
    msg = _base()
    msg.set_content("voir pièces")
    msg.add_attachment(b"%PDF-1.4 x", maintype="application", subtype="pdf", filename="a.pdf")
    msg.add_attachment(b"a;b\n1;2\n", maintype="text", subtype="csv", filename="b.csv")
    mail = read_email(msg.as_bytes(), "eml")
    assert mail.attachments == [("a.pdf", b"%PDF-1.4 x"), ("b.csv", b"a;b\n1;2\n")]


def test_attachment_without_filename_gets_one():
    msg = _base()
    msg.set_content("x")
    msg.add_attachment(b"%PDF-1.4 y", maintype="application", subtype="pdf")
    mail = read_email(msg.as_bytes(), "eml")
    assert mail.attachments == [("attachment-1.pdf", b"%PDF-1.4 y")]


def test_inline_images_are_attachments():
    msg = _base()
    msg.set_content("<p>logo <img src='cid:logo1'></p>", subtype="html")
    msg.add_related(b"\x89PNG\r\n", maintype="image", subtype="png", cid="<logo1>")
    mail = read_email(msg.as_bytes(), "eml")
    assert mail.attachments == [("image-1.png", b"\x89PNG\r\n")]


def test_msg_uses_extract_msg(monkeypatch):
    fake = SimpleNamespace(
        subject="Objet",
        sender="a@x.fr",
        to="b@x.fr",
        date="2026-03-02",
        body="texte brut",
        htmlBody=b"<h2>Titre</h2>",
        attachments=[
            SimpleNamespace(longFilename="f.pdf", data=b"%PDF"),
            SimpleNamespace(longFilename=None, shortFilename=None, data=b"zz"),
        ],
        close=lambda: None,
    )
    monkeypatch.setattr(emails, "_open_msg", lambda data: fake)
    mail = read_email(b"ignored", "msg")
    assert (mail.subject, mail.sender, mail.to, mail.date) == (
        "Objet",
        "a@x.fr",
        "b@x.fr",
        "2026-03-02",
    )
    assert mail.body_markdown == "texte brut"
    assert mail.attachments[0] == ("f.pdf", b"%PDF")
    assert mail.attachments[1] == ("attachment-2", b"zz")


def test_email_pages_start_with_headers():
    mail = Email("Facture", "a@x.fr", "b@x.fr", "2026-03-02", "Corps", [])
    md = email_pages(mail)[0].markdown
    assert md.startswith("**De :**")
    assert "## Facture" in md and "Corps" in md


def test_email_pages_empty_fields_and_missing_subject():
    pages = email_pages(Email("", "a@x.fr", "", "", "", []))
    assert pages[0].markdown == "**De :** a@x.fr\n\n## (sans objet)"


def test_msg_html_only_is_converted(monkeypatch):
    fake = SimpleNamespace(
        subject="S",
        sender="a",
        to="b",
        date="d",
        body="",
        htmlBody=b"<h2>Titre</h2>",
        attachments=[],
        close=lambda: None,
    )
    monkeypatch.setattr(emails, "_open_msg", lambda data: fake)
    assert "## Titre" in read_email(b"x", "msg").body_markdown


def test_eml_nested_message_attachment_gets_name():
    inner = _base()
    inner.set_content("inner")
    msg = _base()
    msg.set_content("outer")
    msg.add_attachment(inner)
    mail = read_email(msg.as_bytes(), "eml")
    assert [n for n, _ in mail.attachments] == ["attachment-1.eml"]
    assert b"inner" in mail.attachments[0][1]


def _raw_eml(content_type: str, body: bytes, cte: str = "8bit") -> bytes:
    return (
        b"From: a@x.fr\r\nTo: b@x.fr\r\nSubject: S\r\nMIME-Version: 1.0\r\n"
        b"Content-Type: " + content_type.encode() + b"\r\n"
        b"Content-Transfer-Encoding: " + cte.encode() + b"\r\n\r\n" + body
    )


def test_eml_declared_windows_1256_body():
    raw = _raw_eml('text/plain; charset="windows-1256"', "مرحبا بالعالم".encode("cp1256"))
    assert read_email(raw, "eml").body_markdown.strip() == "مرحبا بالعالم"


def test_eml_declared_windows_1252_body():
    raw = _raw_eml("text/plain; charset=windows-1252", "Café “Paris”".encode("cp1252"))
    assert read_email(raw, "eml").body_markdown.strip() == "Café “Paris”"


def test_eml_unknown_charset_falls_back():
    raw = _raw_eml("text/plain; charset=x-nonexistent", "Café à Paris".encode())
    assert read_email(raw, "eml").body_markdown.strip() == "Café à Paris"


def test_eml_wrong_declared_charset_falls_back():
    raw = _raw_eml("text/plain; charset=us-ascii", "Café à Paris".encode("cp1252"))
    assert read_email(raw, "eml").body_markdown.strip() == "Café à Paris"


def test_eml_undeclared_charset_8bit_body():
    raw = _raw_eml("text/plain", "Café à Paris".encode("cp1252"))
    assert read_email(raw, "eml").body_markdown.strip() == "Café à Paris"


def test_msg_embedded_message_exported_as_msg(monkeypatch):
    embedded = SimpleNamespace(exportBytes=lambda allowBadEmbed=False: b"\xd0\xcf-inner")
    broken = SimpleNamespace(exportBytes=lambda allowBadEmbed=False: 1 / 0)
    fake = SimpleNamespace(
        subject="S",
        sender="a",
        to="b",
        date="d",
        body="corps",
        htmlBody=None,
        close=lambda: None,
        attachments=[
            SimpleNamespace(longFilename=None, shortFilename=None, data=embedded),
            SimpleNamespace(longFilename="fw.msg", data=embedded),
            SimpleNamespace(longFilename="bad", data=broken),
        ],
    )
    monkeypatch.setattr(emails, "_open_msg", lambda data: fake)
    mail = read_email(b"x", "msg")
    assert mail.attachments == [
        ("attachment-1.msg", b"\xd0\xcf-inner"),
        ("fw.msg", b"\xd0\xcf-inner"),
    ]
    assert "illisible : bad" in mail.body_markdown
