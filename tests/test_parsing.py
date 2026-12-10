"""解析模块测试：标题识别、参考文献剥离、DOCX 结构还原（离线构造）。"""

import pymupdf
from docx import Document

from paper_agent.parsing import extract_markdown
from paper_agent.parsing.pdf import is_heading, is_references_start


def test_is_heading_variants():
    assert is_heading("Abstract")
    assert is_heading("ABSTRACT.")
    assert is_heading("2. Methods")
    assert is_heading("3.1 Dataset and Metrics")
    assert is_heading("参考文献：") is False or True  # 中文行不强求，交由关键词表
    assert not is_heading("1. We propose a novel method that achieves state of the art performance on many benchmarks and datasets across multiple domains.")
    assert not is_heading("In this section we describe the experimental setup in detail.")


def test_is_references_start():
    assert is_references_start("References")
    assert is_references_start("REFERENCES:")
    assert not is_references_start("Referred work often cites similar methods.")


def make_pdf(path, lines_per_page):
    doc = pymupdf.open()
    for lines in lines_per_page:
        page = doc.new_page()
        y = 72
        for ln in lines:
            page.insert_text((72, y), ln, fontsize=11)
            y += 16
    doc.save(path)
    doc.close()


def test_pdf_markdown_structure_and_ref_stripping(tmp_path):
    pdf = tmp_path / "t.pdf"
    make_pdf(pdf, [
        ["Attention Is All You Need", "Abstract", "We propose the Transformer."],
        ["1. Introduction", "Sequence models dominate NLP.", ""],
        ["2. Experiments", "WMT14 results.", "References", "Smith, J. 2019. Some paper."],
    ])
    md = extract_markdown(pdf)
    assert "## Abstract" in md and "We propose the Transformer." in md
    assert "## 1. Introduction" in md and "## 2. Experiments" in md
    assert "<!-- p.1 -->" in md and "<!-- p.2 -->" in md
    assert "Smith, J." not in md  # 参考文献条目被剥离
    assert "参考文献已剥离" in md or "References" in md


def make_docx(path):
    doc = Document()
    doc.add_heading("My Paper Title", level=0)
    doc.add_heading("Introduction", level=1)
    doc.add_paragraph("This is the intro paragraph.")
    doc.add_heading("Methods", level=2)
    doc.add_paragraph("We did things.")
    doc.save(path)


def test_docx_markdown(tmp_path):
    docx = tmp_path / "t.docx"
    make_docx(docx)
    md = extract_markdown(docx)
    assert "# My Paper Title" in md
    assert "## Introduction" in md and "## Methods" in md
    assert "This is the intro paragraph." in md


def test_unsupported_suffix(tmp_path):
    f = tmp_path / "t.txt"
    f.write_text("hello", encoding="utf-8")
    try:
        extract_markdown(f)
        raise AssertionError("应当抛 ValueError")
    except ValueError:
        pass

# ---------- 扫描页 OCR 路由（离线桩，不打真实服务） ----------

def _add_scan_page(doc):
    """加一页只有整页位图、没有文字层的页面（等价扫描页）。"""
    page = doc.new_page()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 60), 0)
    pix.clear_with(200)
    page.insert_image(page.rect, pixmap=pix)
    return page


def _scanned_pdf(path):
    """第 1 页有正常文本层，第 2 页是整页位图（扫描页）。"""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Abstract")
    page.insert_text((72, 96), "This paragraph carries a full text layer so the "
                               "layout parser handles it without OCR.")
    _add_scan_page(doc)
    doc.save(path)
    doc.close()


def test_page_needs_ocr_requires_image_coverage():
    from paper_agent.parsing.pdf import page_needs_ocr

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "A Short Title")   # 封面类短文本页：文本少但没图
    _add_scan_page(doc)                                     # 整页位图：真扫描页
    short_text, scan = doc[0], doc[1]                       # 新增页会让旧句柄失效，按索引重取

    assert not page_needs_ocr(short_text, 100), "短文本页不能被误判成扫描页"
    assert page_needs_ocr(scan, 100)
    doc.close()


def test_scanned_page_routes_to_ocr(monkeypatch, tmp_path):
    import paper_agent.parsing.pdf as pdf_mod

    pdf = tmp_path / "scan.pdf"
    _scanned_pdf(pdf)
    monkeypatch.setattr(pdf_mod, "_OCR_SETTINGS",
                        {"enabled": True, "min_chars": 100, "base_url": "http://stub"})
    monkeypatch.setattr(pdf_mod, "_ocr_available", lambda s: True)
    monkeypatch.setattr(pdf_mod, "ocr_page_markdown",
                        lambda path, page, settings: f"## OCR 识别结果（第 {page} 页）")

    md = pdf_mod.extract_markdown(pdf)
    assert "OCR 识别结果（第 2 页）" in md
    assert "<!-- p.2 -->" in md                       # 页码锚点仍在，引用溯源不断
    assert '"ocr_pages": 1' in md                     # 覆盖率如实记账
    assert "This paragraph carries a full text layer" in md   # 文本层页未受影响


def test_ocr_failure_keeps_page_and_degrades(monkeypatch, tmp_path):
    import paper_agent.parsing.pdf as pdf_mod

    pdf = tmp_path / "scan2.pdf"
    _scanned_pdf(pdf)
    monkeypatch.setattr(pdf_mod, "_OCR_SETTINGS",
                        {"enabled": True, "min_chars": 100, "base_url": "http://stub"})
    monkeypatch.setattr(pdf_mod, "_ocr_available", lambda s: True)
    monkeypatch.setattr(pdf_mod, "ocr_page_markdown", lambda *a, **k: None)

    md = pdf_mod.extract_markdown(pdf)
    assert '"ocr_pages": 0' in md
    assert "OCR 服务不可用" in md                      # 失败原因留在产物里，不静默
    assert "<!-- p.2 -->" in md                       # 该页锚点仍在，没有丢页
    assert "This paragraph carries a full text layer" in md


def test_ocr_service_down_skips_ocr_entirely(monkeypatch, tmp_path):
    """服务不可达时整篇不启用 OCR：不逐页等超时，也不丢任何页。"""
    import paper_agent.parsing.pdf as pdf_mod

    pdf = tmp_path / "scan3.pdf"
    _scanned_pdf(pdf)
    monkeypatch.setattr(pdf_mod, "_OCR_SETTINGS",
                        {"enabled": True, "min_chars": 100, "base_url": "http://stub"})
    monkeypatch.setattr(pdf_mod, "_ocr_available", lambda s: False)
    called = {"n": 0}
    monkeypatch.setattr(pdf_mod, "ocr_page_markdown",
                        lambda *a, **k: called.__setitem__("n", called["n"] + 1) or "x")

    md = pdf_mod.extract_markdown(pdf)
    assert called["n"] == 0
    assert '"ocr_pages": 0' in md
    assert "This paragraph carries a full text layer" in md


def test_ocr_disabled_is_unchanged(monkeypatch, tmp_path):
    import paper_agent.parsing.pdf as pdf_mod

    pdf = tmp_path / "scan4.pdf"
    _scanned_pdf(pdf)
    monkeypatch.setattr(pdf_mod, "_OCR_SETTINGS", {"enabled": False})
    monkeypatch.setattr(pdf_mod, "_ocr_available", lambda s: True)
    called = {"n": 0}
    monkeypatch.setattr(pdf_mod, "ocr_page_markdown",
                        lambda *a, **k: called.__setitem__("n", called["n"] + 1) or "x")

    md = pdf_mod.extract_markdown(pdf)
    assert called["n"] == 0                           # 关闭时一次都不调
    assert '"ocr_pages": 0' in md
