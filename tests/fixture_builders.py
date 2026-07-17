"""Helpers that build small sample files per format for the extraction tests.
Not a test module itself -- imported by the per-format test files.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path


def make_txt_latin1(path: Path, text: str = "Café résumé naïve") -> Path:
    path.write_bytes(text.encode("latin-1"))
    return path


def make_md(path: Path, text: str = "# Title\n\nSome **markdown** content.\n") -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def make_rtf(path: Path, body: str = "Hello RTF world. This is plain text.") -> Path:
    path.write_text(r"{\rtf1\ansi\deff0 " + body + r"}", encoding="ascii")
    return path


def make_docx(path: Path) -> Path:
    import docx

    document = docx.Document()
    document.add_paragraph("First paragraph of the document.")
    document.add_paragraph("Second paragraph with more content.")
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "cell one"
    table.rows[0].cells[1].text = "cell two"
    section = document.sections[0]
    section.header.paragraphs[0].text = "Running Header"
    section.footer.paragraphs[0].text = "Running Footer"
    document.save(str(path))
    return path


def make_docx_ole_encrypted(path: Path) -> Path:
    """Simulates a password-protected .docx: real Office encryption wraps
    the OOXML zip in an OLE/CFB container. We only need the magic bytes for
    our detection to trigger -- the extractor never gets further than that.
    """
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)
    return path


def make_odt(path: Path, encrypted: bool = False) -> Path:
    content_xml = """<?xml version="1.0" encoding="UTF-8"?>
<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
    xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">
  <office:body>
    <office:text>
      <text:p>First ODT paragraph.</text:p>
      <text:p>Second ODT paragraph with content.</text:p>
    </office:text>
  </office:body>
</office:document-content>"""

    if encrypted:
        manifest_xml = """<?xml version="1.0" encoding="UTF-8"?>
<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">
  <manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/>
  <manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml">
    <manifest:encryption-data manifest:checksum-type="SHA1"/>
  </manifest:file-entry>
</manifest:manifest>"""
    else:
        manifest_xml = """<?xml version="1.0" encoding="UTF-8"?>
<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">
  <manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/>
  <manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>
</manifest:manifest>"""

    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        zf.writestr("META-INF/manifest.xml", manifest_xml)
        zf.writestr("content.xml", content_xml)
    return path


def make_pdf_text_layer(path: Path, pages: int = 3) -> Path:
    import fitz

    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page()
        page.insert_text((72, 72), f"Running Header - Page {i + 1} of {pages}")
        page.insert_text((72, 120), f"This is the body content of page {i + 1}. " * 6)
        page.insert_text((72, 750), "Confidential Footer Text")
    doc.save(str(path))
    doc.close()
    return path


def make_pdf_scanned(path: Path, pages: int = 2, text: str = "SCANNED PAGE CONTENT") -> Path:
    """A PDF whose only content is a rendered image -- no text layer at all,
    simulating a scanned document.
    """
    import fitz
    from PIL import Image, ImageDraw

    doc = fitz.open()
    for i in range(pages):
        img = Image.new("RGB", (800, 200), color="white")
        draw = ImageDraw.Draw(img)
        draw.text((20, 80), f"{text} {i + 1}", fill="black")
        buf = io.BytesIO()
        img.save(buf, format="PNG")

        page = doc.new_page()
        page.insert_image(fitz.Rect(0, 0, 400, 100), stream=buf.getvalue())
    doc.save(str(path))
    doc.close()
    return path


def make_pdf_encrypted(path: Path) -> Path:
    import fitz

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Secret content behind a password.")
    doc.save(str(path), encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner-secret", user_pw="user-secret")
    doc.close()
    return path


def make_corrupt(path: Path) -> Path:
    path.write_bytes(b"\x00\x01\x02not-a-real-file-just-garbage-bytes\xff\xfe" * 10)
    return path
