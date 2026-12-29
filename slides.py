"""Untrusted document worker. Does not import application configuration."""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pymupdf as fitz
from defusedxml import ElementTree
from pptx import Presentation


def check_zip(data, *, chart_copy=False):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        files = z.infolist()
        if len(files) > 8000 or sum(f.file_size for f in files) > 100 * 1024**2:
            raise ValueError()
        names = set()
        for f in files:
            n = f.filename.lower()
            if (
                n in names
                or f.flag_bits & 1
                or ".." in n.split("/")
                or n.startswith("/")
                or "\\" in n
                or any(x in n for x in ("vba", "activex", "macrosheets/"))
            ):
                raise ValueError()
            if "embeddings/" in n and not (
                chart_copy and re.fullmatch(r"ppt/embeddings/[^/]+\.xlsx", n)
            ):
                raise ValueError("Unsupported embedded object")
            names.add(n)
            if n.endswith((".xml", ".rels")):
                b = z.read(f)
                if b"<!DOCTYPE" in b.upper() or b"macroenabled" in b.lower():
                    raise ValueError()
                if n.endswith(".rels"):
                    for rel in ElementTree.fromstring(b):
                        if rel.get("TargetMode") == "External" and not rel.get(
                            "Type", ""
                        ).endswith("/hyperlink"):
                            raise ValueError()
        if z.testzip():
            raise ValueError()


def office():
    return (
        (
            os.environ["SOFFICE_PATH"]
            if os.getenv("SOFFICE_PATH") and Path(os.environ["SOFFICE_PATH"]).is_file()
            else None
        )
        or shutil.which("soffice")
        or next(
            (
                str(p)
                for p in [
                    Path(__file__).resolve().parent
                    / ".venv/LibreOffice/program/soffice.exe",
                    Path(r"C:\Program Files\LibreOffice\program\soffice.exe"),
                    Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
                ]
                if p.is_file()
            ),
            None,
        )
    )


def convert(src, fmt):
    profile = Path("profile").resolve()
    (profile / "user").mkdir(parents=True, exist_ok=True)
    (profile / "user/registrymodifications.xcu").write_text(
        """<oor:items xmlns:oor="http://openoffice.org/2001/registry"><item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item></oor:items>"""
    )
    subprocess.run(
        [
            office(),
            "-env:UserInstallation=" + profile.as_uri(),
            "--headless",
            "--norestore",
            "--nodefault",
            "--nolockcheck",
            "--convert-to",
            fmt,
            src,
        ],
        timeout=45,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    path = Path(src).with_suffix("." + fmt)
    if not path.is_file() or path.stat().st_size > 50 * 1024**2:
        raise ValueError()
    return path


def extract_ppt(data):
    check_zip(data)
    deck = Presentation(io.BytesIO(data))
    if not 1 <= len(deck.slides) <= 60:
        raise ValueError()

    def scan(shapes):
        for sh in shapes:
            if sh.shape_type == 6:
                yield from scan(sh.shapes)
            else:
                yield sh

    pages = []
    for sl in deck.slides:
        text = []
        visual = set()
        lines = 0
        for sh in scan(sl.shapes):
            if sh.has_text_frame:
                text.append(sh.text)
            if sh.has_table:
                visual.add("Table")
                for row in sh.table.rows:
                    text.append(" | ".join(cell.text for cell in row.cells))
            if sh.has_chart:
                visual.add("Chart")
            if sh.shape_type == 13:
                visual.add("Image")
            if sh.shape_type == 9:
                lines += 1
            if (
                "graphicData" in sh.element.xml
                and "drawingml/2006/diagram" in sh.element.xml
            ):
                visual.add("Diagram")
        notes = sl.notes_slide.notes_text_frame if sl.has_notes_slide else None
        content = "\n".join(x for x in text if x.strip())
        if lines >= 2 or re.search(
            "architecture|data flow|system design", content, re.I
        ):
            visual.add("Possible architecture diagram")
        pages.append([content, notes.text if notes else "", sorted(visual)])
    return pages


def render(path, expected=0):
    pages = []
    with fitz.open(path, filetype="pdf") as doc:
        if (
            doc.needs_pass
            or doc.is_repaired
            or not 1 <= len(doc) <= 60
            or (expected and len(doc) != expected)
        ):
            raise ValueError()
        # No attachment contents are read. Only rendered pixels and page text leave the worker.
        attached = bool(doc.embfile_count())
        for i, page in enumerate(doc, 1):
            if min(page.rect.width, page.rect.height) < 1:
                raise ValueError()
            scale = 1500 / max(page.rect.width, page.rect.height)
            page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).save(
                f"{i}.png"
            )
            text = page.get_text(sort=True)
            visual = []
            if attached or any(
                True for _ in page.annots(types=[fitz.PDF_ANNOT_FILE_ATTACHMENT])
            ):
                visual.append("PDF attachment isolated")
            if page.get_images():
                visual.append("Image")
            if (
                re.search("architecture|system design|data flow", text, re.I)
                or len(page.get_drawings()) > 12
            ):
                visual.append("Possible diagram")
            if page.get_drawings():
                for table in page.find_tables().tables:
                    text += "\n" + "\n".join(
                        " | ".join(x or "" for x in row) for row in table.extract()
                    )
                    visual.append("Table")
            pages.append([text, "", sorted(set(visual))])
        # Rebuild from pixels so embedded actions, attachments and external links are absent.
        with fitz.open() as out:
            for i in range(1, len(pages) + 1):
                img = fitz.Pixmap(f"{i}.png")
                p = out.new_page(width=img.width, height=img.height)
                p.insert_image(p.rect, stream=img.tobytes("jpg", jpg_quality=85))
            out.save("preview.pdf")
    return pages


def static_chart_copy(data):
    """Retain chart caches while removing embedded workbook bytes from conversion."""
    check_zip(data, chart_copy=True)
    with zipfile.ZipFile(io.BytesIO(data)) as source:
        if not any("embeddings/" in n.lower() for n in source.namelist()):
            return data
        import lxml.etree as xml

        target = io.BytesIO()
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as out:
            for n in source.namelist():
                if "embeddings/" in n.lower():
                    continue
                payload = source.read(n)
                if (
                    n.endswith(".rels")
                    or n.startswith("ppt/charts/")
                    and n.endswith(".xml")
                    or n == "[Content_Types].xml"
                ):
                    doc = xml.fromstring(
                        payload,
                        parser=xml.XMLParser(resolve_entities=False, no_network=True),
                    )
                    dirty = False
                    for node in list(doc.iter()):
                        if not isinstance(node.tag, str):
                            continue
                        path = node.get("Target") or node.get("PartName") or ""
                        if "embeddings/" in path.casefold() or node.tag.endswith(
                            "}externalData"
                        ):
                            node.getparent().remove(node)
                            dirty = True
                    if dirty:
                        payload = xml.tostring(
                            doc, xml_declaration=True, encoding="UTF-8"
                        )
                out.writestr(n, payload)
        return target.getvalue()


def worker():
    b = Path("input").read_bytes()
    fallback = False
    if b.startswith(b"%PDF-"):
        kind = "pdf"
        pages = render("input", int(sys.argv[1]))
    else:
        if int(sys.argv[1]):
            raise ValueError()
        kind = "pptx"
        if b.startswith(bytes.fromhex("d0cf11e0a1b11ae1")):
            import olefile
            from oletools.olevba import VBA_Parser

            if not office():
                raise ValueError()
            with olefile.OleFileIO(io.BytesIO(b)) as ole:
                if not ole.exists("PowerPoint Document") or any(
                    "vba" in "/".join(x).lower() or "objectpool" in "/".join(x).lower()
                    for x in ole.listdir()
                ):
                    raise ValueError()
            v = VBA_Parser("input")
            if v.detect_vba_macros():
                raise ValueError()
            v.close()
            kind = "ppt"
            Path("deck.ppt").write_bytes(b)
            b = convert("deck.ppt", "pptx").read_bytes()
        stripped = static_chart_copy(b)
        pages = extract_ppt(stripped)
        if stripped != b:
            pages[0][2].append("Embedded workbook omitted. Verify chart cache.")
        b = stripped
        if office():
            try:
                Path("deck.pptx").write_bytes(b)
                render(convert("deck.pptx", "pdf"), len(pages))
            except Exception:
                fallback = True
        else:
            fallback = True
        if fallback:
            with fitz.open() as pdf:
                for n, (body, notes, visual) in enumerate(pages, 1):
                    p = pdf.new_page(width=960, height=540)
                    p.insert_text(
                        (32, 35),
                        f"EXTRACTED TEXT ONLY    /    {n}    /    Inspect original for full content",
                        fontsize=15,
                        color=(0.8, 0, 0.12),
                    )
                    import textwrap

                    lines = [
                        line
                        for part in body.splitlines()
                        for line in textwrap.wrap(part, 100)
                    ]
                    p.insert_text(
                        (32, 72),
                        "\n".join(lines[:21]) or "No machine-readable text",
                        fontname="cour",
                        fontsize=14,
                    )
                pdf.save("text.pdf")
            render("text.pdf", len(pages))
    if sum(len(a) + len(b) for a, b, _ in pages) > 500000:
        raise ValueError()
    Path("result.json").write_text(json.dumps([kind, pages, fallback]), encoding="utf8")


if __name__ == "__main__":
    if os.name == "posix":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
        resource.setrlimit(resource.RLIMIT_FSIZE, (120 * 1024**2, 120 * 1024**2))
    worker()
