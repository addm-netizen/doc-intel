"""Generate the conversion fixtures into tests/fixtures/ (synthetic, no customer data).

Run: .venv/bin/python scripts/make_parser_fixtures.py
Needs python-pptx, Pillow and LibreOffice (soffice).
"""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.util import Inches

OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def make_pptx(path: Path) -> None:
    prs = Presentation()
    for title in ("Lot 1 : Radiologie", "Lot 2 : Stérilisation"):
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = "Fourniture et installation des équipements."
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "Bordereau"
    rows = [
        ("N°", "Désignation", "Quantité"),
        ("1", "Table de radiologie", "1"),
        ("2", "Négatoscope", "15"),
    ]
    table = slide.shapes.add_table(3, 3, Inches(0.5), Inches(2), Inches(9), Inches(2)).table
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            table.cell(r, c).text = value
    prs.save(path)


def soffice(src: Path, target: str, out: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(
            [
                "soffice",
                f"-env:UserInstallation=file://{tmp}/profile",
                "--headless",
                "--norestore",
                "--convert-to",
                target,
                "--outdir",
                tmp,
                str(src),
            ],
            check=True,
            capture_output=True,
            timeout=180,
        )
        shutil.move(Path(tmp) / f"{src.stem}.{target}", out)


def main() -> int:
    pptx = OUT / "deck.pptx"
    make_pptx(pptx)
    soffice(pptx, "ppt", OUT / "deck.ppt")
    soffice(pptx, "odp", OUT / "deck.odp")
    soffice(OUT / "bpu.xlsx", "ods", OUT / "sheet.ods")
    soffice(OUT / "form.docx", "rtf", OUT / "letter.rtf")
    Image.open(OUT / "plan.jpeg").convert("RGB").save(OUT / "photo.webp", "WEBP", quality=90)
    names = ["deck.pptx", "deck.ppt", "deck.odp", "sheet.ods", "letter.rtf", "photo.webp"]
    print(f"{len(names)} files written: {', '.join(names)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
