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
