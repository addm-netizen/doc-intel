"""Generate small, public test PDFs into tests/fixtures/.

Run: python scripts/make_fixtures.py
"""

import io
from pathlib import Path

import pikepdf
from PIL import Image
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
STYLES = getSampleStyleSheet()
LOREM = (
    "The supplier shall deliver all goods described in this agreement to the buyer's "
    "warehouse. Delivery dates are binding unless both parties agree otherwise in writing. "
)


def _table(header, rows):
    t = Table([header, *rows])
    t.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
                ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ]
        )
    )
    return t


def _build(path: Path, story) -> None:
    SimpleDocTemplate(str(path), pagesize=A4).build(story)


def born_digital(path: Path) -> None:
    story = [
        Paragraph("Contract", STYLES["Heading1"]),
        Paragraph(LOREM * 3, STYLES["BodyText"]),
        Paragraph("Payment terms", STYLES["Heading2"]),
        Paragraph(
            "Invoices are due within 30 days of receipt. Late payments accrue interest "
            "at one percent per month.",
            STYLES["BodyText"],
        ),
        Spacer(1, 12),
        _table(
            ["Item", "Qty", "Price"],
            [["Steel beams", "40", "1200"], ["Bolts", "500", "75"], ["Cement bags", "120", "960"]],
        ),
        PageBreak(),
        Paragraph("Delivery", STYLES["Heading2"]),
        Paragraph(LOREM * 6, STYLES["BodyText"]),
        PageBreak(),
        Paragraph("Termination", STYLES["Heading2"]),
        Paragraph(LOREM * 4, STYLES["BodyText"]),
    ]
    _build(path, story)


def big_table(path: Path) -> None:
    rows = [[f"Item {i}", str(i * 3), f"{i * 17}.00"] for i in range(1, 61)]
    story = [
        Paragraph("Bill of quantities", STYLES["Heading1"]),
        _table(["Item", "Qty", "Price"], rows),
    ]
    _build(path, story)


def _image_pdf(path: Path, images: list[Image.Image]) -> None:
    images[0].save(path, "PDF", resolution=250, save_all=True, append_images=images[1:])


def scanned(src: Path, path: Path) -> None:
    """Rasterise page 1 of the born-digital PDF at 250 dpi and embed it as an image-only PDF."""
    from liteparse import LiteParse

    shots = LiteParse(dpi=250, quiet=True).screenshot(str(src), page_numbers=[1])
    img = Image.open(io.BytesIO(shots[0].image_bytes)).convert("L")
    _image_pdf(path, [img])


def blank_scan(path: Path) -> None:
    w, h = int(8.27 * 250), int(11.69 * 250)
    _image_pdf(path, [Image.new("L", (w, h), 255)])


def encrypted(src: Path, path: Path) -> None:
    with pikepdf.open(src) as pdf:
        pdf.save(path, encryption=pikepdf.Encryption(user="x", owner="owner-x"))


def corrupt(src: Path, path: Path) -> None:
    path.write_bytes(src.read_bytes()[:2048])


FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FRENCH = {
    "heading": "Conditions générales",
    "body": [
        "Le délai de paiement est de trente jours à compter",
        "de la réception de la facture. Les pénalités de",
        "retard s'appliquent dès le premier jour ouvré.",
    ],
}
ARABIC = {
    "heading": "شروط الدفع",
    "body": [
        "يجب دفع الفواتير خلال ثلاثين يوما من تاريخ الاستلام",
        "تطبق غرامات التأخير من اليوم الأول",
    ],
}


def _text_scan(path: Path, text: dict, rtl: bool) -> None:
    """Render a shaped text page (raqm) as a 250-dpi image-only PDF, like a scan."""
    from PIL import ImageDraw, ImageFont

    w, h = int(8.27 * 250), int(11.69 * 250)
    img = Image.new("L", (w, h), 255)
    draw = ImageDraw.Draw(img)
    head, body = ImageFont.truetype(FONT, 64), ImageFont.truetype(FONT, 40)
    opts = {"direction": "rtl", "language": "ar"} if rtl else {}
    x, anchor = (w - 200, "ra") if rtl else (200, "la")
    draw.text((x, 250), text["heading"], font=head, fill=0, anchor=anchor, **opts)
    y = 400
    for line in text["body"]:
        draw.text((x, y), line, font=body, fill=0, anchor=anchor, **opts)
        y += 70
    _image_pdf(path, [img])


def bpu_xlsx(path: Path) -> None:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "BPU Lot 1"
    for row in (
        ["N°", "Désignation", "Unité", "Quantité"],
        [1, "TABLE DE RADIOLOGIE NUMERIQUE", "U", 1],
        [2, "RADIO MOBILE NUMERIQUE", "U", 1],
        [3, "NEGATOSCOPE A 2 PLAGES", "U", 15],
    ):
        ws.append(row)
    wb.save(path)


def form_docx(path: Path) -> None:
    """A Word form, produced by LibreOffice from HTML (python-docx is not a dependency)."""
    import shutil
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        html = Path(tmp) / "form.html"
        html.write_text(
            "<html><body><h1>ACTE D ENGAGEMENT</h1><p>Le soussigne s engage a executer les "
            "prestations du lot 1 conformement au cahier des prescriptions speciales.</p>"
            "</body></html>"
        )
        subprocess.run(
            [
                "soffice",
                "--headless",
                "--convert-to",
                "docx:MS Word 2007 XML",
                "--outdir",
                tmp,
                str(html),
            ],
            check=True,
            capture_output=True,
            timeout=180,
        )
        shutil.copy(Path(tmp) / "form.docx", path)


def plan_jpeg(path: Path) -> None:
    from PIL import ImageDraw, ImageFont

    img = Image.new("L", (1600, 900), 255)
    draw = ImageDraw.Draw(img)
    draw.rectangle((100, 150, 1500, 800), outline=0, width=6)
    draw.text((200, 60), "PLAN RADIOLOGIE", font=ImageFont.truetype(FONT, 72), fill=0)
    img.save(path, "JPEG", quality=90)


def dossier_zip(path: Path) -> None:
    import zipfile

    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(OUT / "plan.jpeg", "plan.jpeg")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(OUT / "born_digital.pdf", "AO-TEST/CPS.pdf")
        z.write(OUT / "scanned.pdf", "AO-TEST/scan/avis.pdf")
        z.write(OUT / "bpu.xlsx", "AO-TEST/BPU.xlsx")
        z.write(OUT / "form.docx", "AO-TEST/AE.docx")
        z.writestr("AO-TEST/annexes.zip", inner.getvalue())
        z.writestr("__MACOSX/AO-TEST/._CPS.pdf", b"junk")
        z.writestr("AO-TEST/readme.txt", "notes")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    bd = OUT / "born_digital.pdf"
    born_digital(bd)
    big_table(OUT / "table.pdf")
    scanned(bd, OUT / "scanned.pdf")
    blank_scan(OUT / "blank_scan.pdf")
    encrypted(bd, OUT / "encrypted.pdf")
    corrupt(bd, OUT / "corrupt.pdf")
    _text_scan(OUT / "french_scan.pdf", FRENCH, rtl=False)
    _text_scan(OUT / "arabic_scan.pdf", ARABIC, rtl=True)
    bpu_xlsx(OUT / "bpu.xlsx")
    form_docx(OUT / "form.docx")
    plan_jpeg(OUT / "plan.jpeg")
    dossier_zip(OUT / "dossier.zip")
    for p in sorted(OUT.glob("*.pdf")):
        print(f"{p.name}: {p.stat().st_size} bytes")


if __name__ == "__main__":
    main()
