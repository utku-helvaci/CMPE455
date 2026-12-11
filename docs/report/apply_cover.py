#!/usr/bin/env python3
"""Puts the cover page into STMA_Report.docx, in the layout of the Lab 2 report.

The cover is built from cover.json and assets/emu_logo.png next to this script. It
replaces everything before the "Outline" heading, so running the script again only
refreshes the cover; the rest of the report is not touched.

    python3 docs/report/apply_cover.py                 # updates STMA_Report.docx
    python3 docs/report/apply_cover.py other.docx      # or another copy of the report

Only the Python standard library is needed.
"""

from __future__ import annotations

import json
import os
import re
import struct
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
REPORT = HERE.parent.parent / "STMA_Report.docx"
COVER = HERE / "cover.json"
LOGO = HERE / "assets" / "emu_logo.png"
LOGO_TARGET = "media/emu_logo.png"
LOGO_WIDTH_CM = 4.6
ACCENT = "1F4E8C"
EMU_PER_CM = 360000
IMAGE_RELATIONSHIP = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
DRAWING_MAIN = "http://schemas.openxmlformats.org/drawingml/2006/main"
DRAWING_PICTURE = "http://schemas.openxmlformats.org/drawingml/2006/picture"
DRAWING_WORD = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
RELATIONSHIPS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PARAGRAPH = r"<w:p\b[^>]*/>|<w:p\b.*?</w:p>"


def run(text: str, size: float, bold: bool = False, color: str | None = None) -> str:
    """A run in Arial; a newline in the text becomes a line break."""
    weight = "<w:b/><w:bCs/>" if bold else '<w:b w:val="0"/><w:bCs w:val="0"/>'
    colour = f'<w:color w:val="{color}"/>' if color else ""
    half_points = round(size * 2)
    lines = "<w:br/>".join(
        f'<w:t xml:space="preserve">{escape(line)}</w:t>' for line in text.split("\n")
    )
    return (
        '<w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:eastAsia="Arial" w:cs="Arial"/>'
        f'{weight}{colour}<w:sz w:val="{half_points}"/><w:szCs w:val="{half_points}"/>'
        f"</w:rPr>{lines}</w:r>"
    )


def line(
    parts: list[tuple[str, bool]],
    size: float,
    after: float = 3,
    before: float = 0,
    color: str | None = None,
) -> str:
    """A centred paragraph; spacing in points, as in the Lab 2 report's cover."""
    runs = "".join(run(text, size, bold, color) for text, bold in parts)
    return (
        f'<w:p><w:pPr><w:spacing w:before="{round(before * 20)}" w:after="{round(after * 20)}" '
        f'w:line="276" w:lineRule="auto"/><w:jc w:val="center"/></w:pPr>{runs}</w:p>'
    )


def png_size(data: bytes) -> tuple[int, int]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise SystemExit(f"{LOGO} is not a PNG file.")
    return struct.unpack(">II", data[16:24])


def logo(relationship_id: str, drawing_id: int, width_px: int, height_px: int) -> str:
    width = round(LOGO_WIDTH_CM * EMU_PER_CM)
    height = round(width * height_px / width_px)
    return (
        '<w:p><w:pPr><w:spacing w:before="480" w:after="360" w:line="276" w:lineRule="auto"/>'
        '<w:jc w:val="center"/></w:pPr><w:r><w:drawing>'
        f'<wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{width}" cy="{height}"/>'
        f'<wp:docPr id="{drawing_id}" name="EMU logo" descr="Eastern Mediterranean University logo"/>'
        f'<wp:cNvGraphicFramePr><a:graphicFrameLocks xmlns:a="{DRAWING_MAIN}" noChangeAspect="1"/>'
        f'</wp:cNvGraphicFramePr><a:graphic xmlns:a="{DRAWING_MAIN}">'
        f'<a:graphicData uri="{DRAWING_PICTURE}"><pic:pic xmlns:pic="{DRAWING_PICTURE}">'
        '<pic:nvPicPr><pic:cNvPr id="0" name="emu_logo.png"/><pic:cNvPicPr/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="{relationship_id}"/><a:stretch><a:fillRect/></a:stretch>'
        '</pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/>'
        f'<a:ext cx="{width}" cy="{height}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/>'
        "</a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline>"
        "</w:drawing></w:r></w:p>"
    )


def cover_page(c: dict, logo_xml: str) -> str:
    """The cover of the Lab 2 report (report/build_reduced_report.py, cover_page)."""
    paragraphs = [
        logo_xml,
        line([(c["university"], True)], 16, after=4),
        line([(c["department"], False)], 13),
        line([(c["program"], False)], 13, after=22),
        line([(c["course"], True)], 12.5, after=22, color=ACCENT),
        line([(c["report"], False)], 13, after=2),
        line([(c["subject"], True)], 24, after=30, color=ACCENT),
        line([("Team members", True)], 11, after=1),
        *(line([(member, False)], 11, after=1) for member in c["team_members"]),
        line([("Lecturer: ", True), (c["lecturer"], False)], 11, before=10),
        line([("Lab Assistant: ", True), (c["lab_assistant"], False)], 11),
        line(
            [
                ("Year: ", True),
                (c["year"], False),
                ("     Semester: ", True),
                (c["semester"], False),
            ],
            11,
            before=10,
        ),
        line(
            [("City: ", True), (c["city"], False), ("     Country: ", True), (c["country"], False)],
            11,
        ),
    ]
    return "".join(paragraphs)


def paragraph_text(paragraph: str) -> str:
    return "".join(re.findall(r"<w:t(?:\s[^>]*)?>([^<]*)</w:t>", paragraph))


def add_logo_relationship(rels: str) -> tuple[str, str]:
    for element in re.findall(r"<Relationship\b[^>]*/>", rels):
        if f'Target="{LOGO_TARGET}"' in element:
            return rels, re.search(r'\bId="([^"]+)"', element).group(1)
    taken = set(re.findall(r'\bId="([^"]+)"', rels))
    relationship_id = next(
        f"rIdCoverLogo{n}" for n in range(1, 1000) if f"rIdCoverLogo{n}" not in taken
    )
    element = (
        f'<Relationship Id="{relationship_id}" Type="{IMAGE_RELATIONSHIP}" Target="{LOGO_TARGET}"/>'
    )
    return rels.replace("</Relationships>", element + "</Relationships>"), relationship_id


def add_png_content_type(types: str) -> str:
    if re.search(r'<Default\b[^>]*Extension="png"', types, re.IGNORECASE):
        return types
    return re.sub(
        r"(<Types\b[^>]*>)", r'\1<Default Extension="png" ContentType="image/png"/>', types, count=1
    )


def declare_namespaces(document: str) -> str:
    root_end = document.index(">", document.index("<w:document"))
    root = document[:root_end]
    for prefix, uri in (("wp", DRAWING_WORD), ("r", RELATIONSHIPS)):
        if f"xmlns:{prefix}=" not in root:
            root += f' xmlns:{prefix}="{uri}"'
    return root + document[root_end:]


def apply_cover(report: Path) -> None:
    cover = json.loads(COVER.read_text(encoding="utf-8"))
    logo_bytes = LOGO.read_bytes()
    with zipfile.ZipFile(report) as archive:
        entries = [(info, archive.read(info.filename)) for info in archive.infolist()]
    files = {info.filename: data for info, data in entries}

    document = declare_namespaces(files["word/document.xml"].decode("utf-8"))
    body_start = document.index("<w:body>") + len("<w:body>")
    outline = next(
        (
            match
            for match in re.finditer(PARAGRAPH, document[body_start:], re.DOTALL)
            if '<w:pStyle w:val="Heading1"/>' in match.group(0)
            and paragraph_text(match.group(0)).strip().endswith("Outline")
        ),
        None,
    )
    if outline is None:
        raise SystemExit("No Outline heading found: the cover is everything before it.")
    rest = document[body_start + outline.start() :]

    # The outline starts on the page after the cover.
    heading = outline.group(0)
    if "<w:pageBreakBefore" not in heading:
        rest = rest.replace(
            heading,
            re.sub(
                r"(<w:pPr>(?:<w:pStyle [^>]*/>)?(?:<w:keepNext[^>]*/>)?(?:<w:keepLines[^>]*/>)?)",
                r"\1<w:pageBreakBefore/>",
                heading,
                count=1,
            ),
            1,
        )

    rels, relationship_id = add_logo_relationship(
        files["word/_rels/document.xml.rels"].decode("utf-8")
    )
    drawing_ids = [int(n) for n in re.findall(r'<wp:docPr id="(\d+)"', rest)]
    drawing_id = max(drawing_ids, default=0) + 1
    new_cover = cover_page(cover, logo(relationship_id, drawing_id, *png_size(logo_bytes)))

    files["word/document.xml"] = (document[:body_start] + new_cover + rest).encode("utf-8")
    files["word/_rels/document.xml.rels"] = rels.encode("utf-8")
    files["[Content_Types].xml"] = add_png_content_type(
        files["[Content_Types].xml"].decode("utf-8")
    ).encode("utf-8")
    logo_part = f"word/{LOGO_TARGET}"
    if logo_part not in files:
        entries.append((zipfile.ZipInfo(logo_part, date_time=entries[0][0].date_time), b""))
    files[logo_part] = logo_bytes

    # Write next to the report first, so a failure never leaves a half-written file.
    handle, temporary = tempfile.mkstemp(dir=report.parent, suffix=".docx")
    os.close(handle)
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for info, _ in entries:
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, files[info.filename])
        os.replace(temporary, report)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    print(f"Cover page updated in {report}")


if __name__ == "__main__":
    apply_cover(Path(sys.argv[1]) if len(sys.argv) > 1 else REPORT)
