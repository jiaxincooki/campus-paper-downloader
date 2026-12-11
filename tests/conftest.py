"""Shared pytest fixtures generating genuine multi-page PDFs & ZIP archives."""

from __future__ import annotations

import io
import zipfile
from typing import Sequence

import pymupdf
import pytest


def make_pdf_bytes(
    page1_text: str,
    extra_pages: int = 4,
    body_text: str = "Operations research and flexible job-shop scheduling experimental evaluation.",
    scanned_empty: bool = False,
    min_size_bytes: int = 18_000,
) -> bytes:
    """Create a genuine PDF with >=18KB size so PDFVerifier accepts it as non-stub."""
    doc = pymupdf.open()
    total_pages = max(1, 1 + extra_pages)
    for page_idx in range(total_pages):
        page = doc.new_page(width=595, height=842)
        if not scanned_empty:
            text = page1_text if page_idx == 0 else f"Page {page_idx + 1}\n{body_text}"
            has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in text)
            if has_cjk:
                page.insert_htmlbox(
                    pymupdf.Rect(50, 50, 545, 780),
                    f"<div style='font-size:12pt;font-family:sans-serif'>{text.replace(chr(10), '<br/>')}</div>",
                )
            else:
                page.insert_textbox(pymupdf.Rect(50, 50, 545, 780), text, fontsize=11)
        else:
            # Draw vector shapes with zero text layer (simulates scanned 2010 PDF)
            page.draw_rect(pymupdf.Rect(60, 60, 530, 120), color=(0.1, 0.1, 0.1), width=1.5)
            page.draw_line((60, 150), (530, 150), color=(0.2, 0.2, 0.2), width=1.0)
    raw = doc.tobytes()
    doc.close()
    if len(raw) < min_size_bytes:
        # Pad with a harmless PDF comment right before %%EOF so pypdf & PyMuPDF both parse cleanly
        pad_len = min_size_bytes - len(raw) + 256
        marker = b"%%EOF"
        pos = raw.rfind(marker)
        if pos != -1:
            padding = b"%" + (b"0" * pad_len) + b"\n"
            raw = raw[:pos] + padding + raw[pos:]
    return raw


def make_zip_bytes(entries: Sequence[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.fixture
def pdf_factory():
    return make_pdf_bytes


@pytest.fixture
def zip_factory():
    return make_zip_bytes
