import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "docs" / "report" / "apply_cover.py"


def document_xml(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        return archive.read("word/document.xml").decode("utf-8")


def test_cover_is_rebuilt_without_touching_the_rest_of_the_report(tmp_path):
    report = tmp_path / "report.docx"
    shutil.copy(ROOT / "STMA_Report.docx", report)
    before = document_xml(report)

    subprocess.run([sys.executable, str(SCRIPT), str(report)], check=True, capture_output=True)
    first = report.read_bytes()
    subprocess.run([sys.executable, str(SCRIPT), str(report)], check=True, capture_output=True)

    assert report.read_bytes() == first
    after = document_xml(report)
    outline = after.index("Outline</w:t>")
    cover = after[:outline]
    assert "Final Report" in cover
    assert "Online Summer Training" in cover and "Management Application (STMA)" in cover
    assert "Lab 2" not in cover and "DES on Two Computers" not in cover
    assert after.count("<w:pageBreakBefore/>") == before.count("<w:pageBreakBefore/>")
    body_start = after.rindex("<w:p>", 0, outline)
    assert after[body_start:] == before[before.rindex("<w:p>", 0, before.index("Outline</w:t>")) :]
    with zipfile.ZipFile(report) as archive:
        assert (
            archive.read("word/media/emu_logo.png")
            == (ROOT / "docs" / "report" / "assets" / "emu_logo.png").read_bytes()
        )
        rels = archive.read("word/_rels/document.xml.rels").decode("utf-8")
    assert len(re.findall(r'Target="media/emu_logo.png"', rels)) == 1
