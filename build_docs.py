#!/usr/bin/env python3
"""Build the papers' Word files from their Markdown sources.

The .md is the source of truth for each paper; the .docx beside it is built from it.
Edit the .md, then run this script. Never edit the .docx by hand: the next build
overwrites it.

    docs/starlink-monitor-case-study.md -> docs/starlink-monitor-case-study.docx
    docs/starlink-monitor-summary.md    -> docs/starlink-monitor-summary.docx

Usage:
    python build_docs.py            # rebuild both .docx in docs/

Requires: pip install python-docx

The converter handles only what the papers use: # headings, pipe tables, one figure
per ![caption](file.png) line (resolved against docs/, set at the paper's figure
width in PAPERS; the alt text is not printed, so a caption is its own line), bullet
and numbered lists,
> blockquotes, --- rules, and inline **bold**, *italic*, `code`, [text](url) and
<url>. The output is deterministic: the same .md gives a byte-identical .docx, so a
rebuild shows in git only when the text or a figure changed.
"""
import io
import re
import sys
import zipfile
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt, RGBColor

ROOT = Path(__file__).resolve().parent
DOCS = ROOT / "docs"

# (stem, body font size in pt, compact layout, figure width in inches). The summary is
# compact so its text stays on one page: smaller margins, tighter spacing. Its two
# screenshots follow on a second page, at a width that fits both there.
PAPERS = [
    ("starlink-monitor-case-study", 11, False, 6.0),
    ("starlink-monitor-summary", 10.5, True, 4.8),
]

LINK_BLUE = RGBColor(0x1A, 0x5F, 0xB4)
TOKEN = re.compile(
    r"\*\*(.+?)\*\*"            # bold
    r"|\*(.+?)\*"               # italic
    r"|`(.+?)`"                 # code
    r"|\[(.+?)\]\((.+?)\)"      # [text](url)
    r"|<(https?://[^>]+)>"      # <url>
)


def add_runs(paragraph, text):
    """Add text to a paragraph, turning the inline Markdown tokens into runs."""
    pos = 0
    for m in TOKEN.finditer(text):
        if m.start() > pos:
            paragraph.add_run(text[pos:m.start()])
        bold, italic, code, link_text, _url, auto = m.groups()
        if bold is not None:
            paragraph.add_run(bold).bold = True
        elif italic is not None:
            paragraph.add_run(italic).italic = True
        elif code is not None:
            paragraph.add_run(code).font.name = "Consolas"
        elif link_text is not None:
            paragraph.add_run(link_text).font.color.rgb = LINK_BLUE
        elif auto is not None:
            paragraph.add_run(auto).font.color.rgb = LINK_BLUE
        pos = m.end()
    if pos < len(text):
        paragraph.add_run(text[pos:])


def heading(doc, text, level):
    sizes = {1: 17, 2: 13.5, 3: 11.5}
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(12 if level <= 2 else 8)
    p.paragraph_format.space_after = Pt(6)
    p.paragraph_format.keep_with_next = True
    add_runs(p, text)
    for run in p.runs:
        run.bold = True
        run.font.size = Pt(sizes.get(level, 11))
        if level == 1:
            run.font.color.rgb = RGBColor(0, 0, 0)
    return p


def convert(md_path, docx_path, body_pt=11, compact=False, fig_width=6.0):
    md_path, docx_path = Path(md_path), Path(docx_path)
    lines = md_path.read_text(encoding="utf-8").split("\n")
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(body_pt)
    style.paragraph_format.space_after = Pt(4 if compact else 7)
    style.paragraph_format.line_spacing = 1.0 if compact else 1.12
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Inches(8.5), Inches(11)
    margin = Inches(0.75 if compact else 1.0)
    sec.top_margin = sec.bottom_margin = margin
    sec.left_margin = sec.right_margin = margin

    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if not s or s == "---":                         # blank line, horizontal rule
            i += 1
            continue
        hm = re.match(r"^(#{1,6})\s+(.*)$", s)          # heading
        if hm:
            heading(doc, hm.group(2), len(hm.group(1)))
            i += 1
            continue
        im = re.match(r"^!\[(.*?)\]\((.+?)\)$", s)      # figure
        if im:
            img = md_path.parent / im.group(2)
            if not img.exists():
                sys.exit(f"{md_path.name}: figure not found: {img}")
            doc.add_picture(str(img), width=Inches(fig_width))
            doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
            i += 1
            continue
        if (s.startswith("|") and i + 1 < len(lines)   # table: header + |---| row
                and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip())):
            header = [c.strip() for c in s.strip("|").split("|")]
            rows = []
            j = i + 2
            while j < len(lines) and lines[j].strip().startswith("|"):
                rows.append([c.strip() for c in lines[j].strip().strip("|").split("|")])
                j += 1
            t = doc.add_table(rows=1, cols=len(header))
            t.style = "Light Grid Accent 1"
            t.alignment = WD_TABLE_ALIGNMENT.CENTER
            for cell, txt in zip(t.rows[0].cells, header):
                cell.paragraphs[0].text = ""
                add_runs(cell.paragraphs[0], txt)
                for r in cell.paragraphs[0].runs:
                    r.bold = True
                    r.font.size = Pt(body_pt - 1)
            for row in rows:
                for cell, txt in zip(t.add_row().cells, row):
                    cell.paragraphs[0].text = ""
                    add_runs(cell.paragraphs[0], txt)
                    for r in cell.paragraphs[0].runs:
                        r.font.size = Pt(body_pt - 1)
            i = j
            continue
        if s.startswith(">"):                           # blockquote, italic
            buf = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip()[1:].strip())
                i += 1
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.4)
            p.paragraph_format.right_indent = Inches(0.4)
            add_runs(p, " ".join(buf))
            for r in p.runs:
                r.italic = True
            continue
        bm = re.match(r"^[-*]\s+(.*)$", s)              # bullet list item
        if bm:
            add_runs(doc.add_paragraph(style="List Bullet"), bm.group(1))
            i += 1
            continue
        nm = re.match(r"^(\d+)\.\s+(.*)$", s)           # numbered list item
        if nm:
            add_runs(doc.add_paragraph(style="List Number"), nm.group(2))
            i += 1
            continue
        add_runs(doc.add_paragraph(), s)                # plain paragraph (one line)
        i += 1

    data = deterministic_bytes(doc)
    name = docx_path.relative_to(ROOT) if docx_path.is_relative_to(ROOT) else docx_path
    if docx_path.exists() and docx_path.read_bytes() == data:
        print(f"unchanged {name}")
        return
    docx_path.write_bytes(data)
    print(f"wrote {name}")


def deterministic_bytes(doc):
    """The saved .docx with every zip entry stamped 1980-01-01.

    python-docx stamps each part with the build time, so two builds of the same text
    differ in bytes. Re-zipping with a fixed stamp makes the file depend on content only.
    """
    raw = io.BytesIO()
    doc.save(raw)
    out = io.BytesIO()
    with zipfile.ZipFile(raw) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            entry = zipfile.ZipInfo(info.filename, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = info.compress_type
            entry.create_system = 0
            entry.external_attr = info.external_attr
            dst.writestr(entry, src.read(info.filename))
    return out.getvalue()


def main():
    for stem, body_pt, compact, fig_width in PAPERS:
        convert(DOCS / f"{stem}.md", DOCS / f"{stem}.docx", body_pt=body_pt,
                compact=compact, fig_width=fig_width)


if __name__ == "__main__":
    main()
