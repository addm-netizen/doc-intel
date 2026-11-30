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


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    bd = OUT / "born_digital.pdf"
    born_digital(bd)
    big_table(OUT / "table.pdf")
    scanned(bd, OUT / "scanned.pdf")
    blank_scan(OUT / "blank_scan.pdf")
    encrypted(bd, OUT / "encrypted.pdf")
    corrupt(bd, OUT / "corrupt.pdf")
    for p in sorted(OUT.glob("*.pdf")):
        print(f"{p.name}: {p.stat().st_size} bytes")


if __name__ == "__main__":
    main()
