"""PDF → 分节 Markdown（版面感知）。

旧实现用 `page.get_text("text", sort=True)` 按行取文本，三个后果：
1. 双栏论文左右栏在相同 y 上被交替输出，句子互相插入（正文读不通）；
2. 每行一个 `\\n`，Markdown 里单换行不产生段落 → 整页糊成一块；
3. 图片与公式完全不进入产物，前端只能看到正文文字。

现在改为 block 级版面解析：
- 用 `get_text("dict")` 取块，按「中间留白」检测栏分割线，栏优先排序；
- 每个文本块合成一段（处理连字符断词），段间空行 → 真正的段落；
- 图片与公式块按 bbox 渲染成 PNG 落盘，正文插入 `![](images/…)` 引用。

输出契约不变：仍以 `## 章节` + `<!-- p.N -->` 标注，引用溯源依赖这两个标记。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pymupdf

MAX_PAGES = 60

# 小于该尺寸（pt）的位图视为图标/公式碎片，不作为插图
MIN_FIGURE_PT = 48
# 矢量图区域的最小尺寸：过滤分隔线、表格边框、下划线
MIN_REGION_W, MIN_REGION_H = 70, 50
# 高度低于该值的公式块视为行内公式，文本并入相邻段落而不是出图
INLINE_MATH_MAX_PT = 28
# 公式字体特征：Computer Modern 数学字型、Symbol、MathType
_MATH_FONT_HINTS = (
    "CMMI", "CMSY", "CMEX", "MSAM", "MSBM", "Symbol", "MTMI", "MTSY",
    "MathematicalPi", "Euclid", "STIXMath", "LatinModernMath",
)

# 强信号：整行命中已知章节名（允许尾随句点/冒号）
_KW_HEADING_RE = re.compile(
    r"^\s*(abstract|summary|introduction|motivation|related works?|background|"
    r"preliminar(y|ies)|materials? and methods?|methods?|methodology|model|"
    r"experiments?|experimental setup|experimental results?|setup|"
    r"results?( and discussion)?|discussion|conclusions?|limitations?|"
    r"references|bibliography|acknowledg(e)?ments?|appendix|supplementary (material|information))\s*[.:：]?\s*$",
    re.IGNORECASE,
)
# 弱信号：编号标题（"2. Methods"、"3.1 Dataset"），限长限词数压低正文误报。
# 数字限定 1–2 位：4 位的 "2020 AND PUBYEAR < 2027" 是检索式，会被误判成标题。
_NUMBERED_RE = re.compile(r"^\s*(\d{1,2}(?:\.\d{1,2}){0,3}\.?)\s+(\S.*)$")
_REFS_START_RE = re.compile(r"^\s*(?:\d+[.]?\s+)?(references|bibliography|参考文献)\s*[.:：]?\s*$", re.IGNORECASE)
_APPENDIX_RE = re.compile(
    r"^\s*(?:appendix(?:\s+[A-Z0-9])?(?:\s*[:.：-]?\s+.{1,100})?|appendices|"
    r"supplementary (?:material|information)(?:\s*[:.：-]?\s+.{1,100})?|附录.{0,80}|"
    r"[A-Z][.]?\s+(?:additional|implementation|proofs?|supplementary|experimental)\b.{0,90})\s*$", re.I,
)


_FORMULA_CHARS = set("|=<>∈∑∏∫√±×÷≤≥≠∞∂∇()[]{}_^·~→←↔")


def _looks_like_formula(line: str) -> bool:
    """符号密度高的行是公式碎片，不能当章节标题。"""
    if not line:
        return False
    symbols = sum(1 for ch in line if ch in _FORMULA_CHARS)
    return symbols / len(line) > 0.15


def is_heading(line: str) -> bool:
    line = line.rstrip()
    if _looks_like_formula(line):
        return False
    if _KW_HEADING_RE.match(line) or _APPENDIX_RE.match(line):
        return True
    m = _NUMBERED_RE.match(line)
    if m:
        rest = m.group(2).strip()
        words = rest.split()
        # 编号标题通常 ≤6 词且不以句号结尾；正文首句 "1. We propose..." 淘汰。
        # 收紧到 6 词：双栏 PDF 里标题行常与正文首行粘连成一行（"2 Related Workoverall…"），
        # ≤10 词时这类粘连行会误判为标题，章节名被污染。
        return len(words) <= 6 and not rest.endswith((".", "。"))
    return False


def is_references_start(line: str) -> bool:
    return bool(_REFS_START_RE.match(line))


_YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")


def _looks_like_citation(text: str) -> bool:
    """判断一行是否像参考文献条目。

    只认「够长 + 含年份/DOI/链接」：真条目是「作者. 年份. 标题. 期刊」，
    而表格单元格里也常出现年份，那些通常很短，用长度把它们挡掉。
    """
    body = text.strip()
    # 上限放到 8000：整页文献常被合并成一两个大段（实测 2600+ 字符），
    # 卡太死会让判定失效；表格行靠调用处的 avg_len 门槛挡。
    if len(body) < 20 or len(body) > 8000:
        return False
    low = body.lower()
    return bool(_YEAR_RE.search(body)) or "doi" in low or "http" in low


# ---------- 版面：块取文本 ----------


def _block_lines(block: dict) -> list[str]:
    lines: list[str] = []
    for line in block.get("lines", []):
        text = "".join(span.get("text", "") for span in line.get("spans", [])).strip()
        if text:
            lines.append(text)
    return lines


def _join_lines(lines: list[str]) -> str:
    """把一个块里的多行合成一段，处理行尾连字符断词。"""
    if not lines:
        return ""
    merged = lines[0]
    for nxt in lines[1:]:
        if merged.endswith("-") and nxt[:1].islower():
            # 英文断词："informa-" + "tion" → "information"
            merged = merged[:-1] + nxt
        elif _needs_space(merged, nxt):
            merged += " " + nxt
        else:
            merged += nxt
    return re.sub(r"[ \t]+", " ", merged).strip()


def _block_text(block: dict) -> str:
    return _join_lines(_block_lines(block))


def _block_segments(block: dict) -> list[str]:
    """把一个块拆成「标题 + 正文」或单段。

    PyMuPDF 常把章节标题和正文首行并进同一个块（字体不同但同块），
    只用整块文本判标题会漏掉章节名，这里把首行单独拿出来判。

    例外：块里出现 References / Appendix 这类结构标记时必须保留行边界——
    否则「References + 正文 + Appendix B + 附录正文」会被并成一句，
    参考文献剥离后连附录内容一起丢掉。
    """
    lines = _block_lines(block)
    if any(is_references_start(line) or _APPENDIX_RE.match(line) for line in lines):
        return lines
    if len(lines) >= 2 and is_heading(lines[0]):
        return [lines[0], _join_lines(lines[1:])]
    # 标题夹在块中间（标题行与上下文同字体时会发生）也必须拆开，
    # 否则整块合并会把章节名吞进正文。
    if any(is_heading(line) for line in lines[1:]):
        return lines
    return [_join_lines(lines)]


def _needs_space(left: str, right: str) -> bool:
    """中文之间不补空格，其余情况补一个。"""
    if not left or not right:
        return False
    a, b = left[-1], right[0]
    if _is_cjk(a) and _is_cjk(b):
        return False
    if a in "，。；：、！？）】》" or b in "，。；：、！？）】》":
        return False
    return True


def _is_cjk(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff"


def _find_gutter(blocks: list[dict], page_w: float) -> float | None:
    """找双栏页面的中间留白线；单栏返回 None。

    做法：把页面横向切成 200 份，统计每个采样点被多少个文本块覆盖
    （跨栏块不参与，否则整幅宽块会填满中间）。中间区间若存在连续未被覆盖的
    采样带，且左右两侧各自都有足够多的块，判为双栏。
    """
    if len(blocks) < 4:
        return None
    cover = [0] * 200
    for b in blocks:
        x0, _, x1, _ = b["bbox"]
        if x1 - x0 > page_w * 0.7:  # 跨栏块不参与覆盖统计
            continue
        i0 = max(0, min(199, int(x0 / page_w * 200)))
        i1 = max(0, min(199, int(x1 / page_w * 200)))
        for i in range(i0, i1 + 1):
            cover[i] += 1

    lo, hi = 60, 140  # 只看页面中间 30%~70%
    seg = cover[lo:hi]
    if not seg:
        return None

    # 不要求完全零覆盖：图注、跨栏小标题会零星压过中线，
    # 用「覆盖数不超过总块数 20%，且至少 1」作为留白判据。
    limit = max(1, int(len(blocks) * 0.2))
    best_start = best_len = cur_start = cur_len = 0
    for idx, val in enumerate(seg):
        if val <= limit:
            if cur_len == 0:
                cur_start = idx
            cur_len += 1
            if cur_len > best_len:
                best_len, best_start = cur_len, cur_start
        else:
            cur_len = 0
    if best_len < 4:  # 不足 2% 页宽，多半只是字间距
        return None

    gutter = (lo + best_start + best_len / 2) / 200 * page_w
    left_n = sum(1 for b in blocks if b["bbox"][2] <= gutter + 2)
    right_n = sum(1 for b in blocks if b["bbox"][0] >= gutter - 2)
    if left_n < 3 or right_n < 3:
        return None
    return gutter


def _order_blocks(blocks: list[dict], gutter: float | None) -> list[dict]:
    """双栏：先整栏读完左边再读右边；跨栏块（页首标题、通栏图注）按 y 插回。

    早先按「跨栏块切段」排，页中部的通栏图注会把右栏上半段插到左栏下半段前面，
    章节顺序就乱了。纯栏优先 + 按 y 插回更稳。
    """
    if gutter is None:
        return sorted(blocks, key=lambda b: (round(b["bbox"][1] / 4), b["bbox"][0]))

    spans = sorted(
        (b for b in blocks if b["bbox"][0] < gutter - 2 and b["bbox"][2] > gutter + 2),
        key=lambda b: b["bbox"][1],
    )
    left = sorted((b for b in blocks if b["bbox"][2] <= gutter + 2), key=lambda b: b["bbox"][1])
    right = sorted((b for b in blocks if b["bbox"][0] >= gutter - 2), key=lambda b: b["bbox"][1])

    seq = left + right
    for span in spans:
        pos = 0
        for idx, b in enumerate(seq):
            if b["bbox"][1] < span["bbox"][1]:
                pos = idx + 1
            else:
                break
        seq.insert(pos, span)
    return seq


def _is_math_block(block: dict) -> bool:
    """数学字体字符占比过半的块判为公式。"""
    total = math_chars = 0
    for line in block.get("lines", []):
        for span in line.get("spans", []):
            text = span.get("text", "").strip()
            if not text:
                continue
            total += len(text)
            font = span.get("font", "")
            if any(h in font for h in _MATH_FONT_HINTS):
                math_chars += len(text)
    return total >= 4 and math_chars / total > 0.5


def _figure_regions(page: pymupdf.Page) -> list[pymupdf.Rect]:
    """把矢量绘图聚成「图区域」。

    期刊论文的插图常由上百条矢量路径拼成，没有整体位图，`get_images()` 什么也拿不到；
    但这些路径的位置能把图的边界圈出来。先剔除细线（分隔线、下划线、表格边框），
    再把相交或邻近的路径反复合并，最后按尺寸过滤。
    """
    rects = [
        pymupdf.Rect(d["rect"]) for d in page.get_drawings()
        if not d["rect"].is_empty
    ]
    rects = [r for r in rects if r.width > 2 or r.height > 2]
    if not rects:
        return []

    merged = True
    while merged:
        merged = False
        out: list[pymupdf.Rect] = []
        for r in rects:
            grown = r + (-3, -3, 3, 3)
            for i, kept in enumerate(out):
                if kept.intersects(grown):
                    out[i] = kept | r
                    merged = True
                    break
            else:
                out.append(r)
        rects = out

    return [r for r in rects if r.width >= MIN_REGION_W and r.height >= MIN_REGION_H]


def _region_index(block: dict, regions: list[pymupdf.Rect]) -> int | None:
    """文字块中心落在哪个图区域里；不在任何区域内返回 None。"""
    if not regions:
        return None
    x0, y0, x1, y1 = block["bbox"]
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    for idx, r in enumerate(regions):
        if r.x0 <= cx <= r.x1 and r.y0 <= cy <= r.y1:
            return idx
    return None


def _render_clip(page: pymupdf.Page, rect: pymupdf.Rect, target: Path, dpi: int = 144) -> bool:
    """把页面上的一块区域渲成 PNG（位图、矢量图、公式都适用）。"""
    try:
        pix = page.get_pixmap(clip=rect, dpi=dpi, alpha=False)
        target.parent.mkdir(parents=True, exist_ok=True)
        pix.save(str(target))
        return True
    except Exception:
        return False


# ---------- 扫描页兜底：本地 OCR 服务 ----------
#
# PDF 分两种：数字原生存的是字符（直接读，精确且毫秒级），扫描件只存像素
# （直接读是空的）。这里只处理第二种：某页文本层字符数低于阈值时，把该页交给
# 本地 OCR 服务识别，其余页仍走版面解析。
#
# 服务端采用独立 HTTP 进程，避免将重型推理框架与模型权重引入本项目依赖。
# 服务不可用时降级为空页并在 coverage 里记 ocr_error，绝不中断整篇。

_OCR_SETTINGS: dict | None = None


def _ocr_settings() -> dict:
    """读 config.yaml 的 ocr 段；读失败按关闭处理，不影响主流程。"""
    global _OCR_SETTINGS
    if _OCR_SETTINGS is None:
        try:
            from paper_agent.config import load_config

            _OCR_SETTINGS = load_config().get("ocr") or {}
        except Exception:
            _OCR_SETTINGS = {}
    return _OCR_SETTINGS


def _image_area_ratio(page: pymupdf.Page) -> float:
    """页面被位图覆盖的面积占比。扫描页通常是一张铺满全页的图（接近 1.0）。"""
    try:
        width, height = page.rect.width, page.rect.height
        if not width or not height:
            return 0.0
        covered = 0.0
        for info in page.get_image_info():
            x0, y0, x1, y1 = info["bbox"]
            covered += max(0.0, x1 - x0) * max(0.0, y1 - y0)
        return min(1.0, covered / (width * height))
    except Exception:
        return 0.0


def page_needs_ocr(page: pymupdf.Page, min_chars: int, min_image_ratio: float = 0.5) -> bool:
    """判断是否扫描页。

    只看「文本少」会把封面、摘要页、图页误判成扫描页，一旦 OCR 服务不可用就丢掉
    这些页的正文。所以要求同时满足：文本层字符数低于阈值 **且** 位图几乎铺满整页。
    """
    if len(page.get_text().strip()) >= min_chars:
        return False
    return _image_area_ratio(page) >= min_image_ratio


def _ocr_opener():
    """绕过环境变量里的 HTTP 代理：本机服务不该被代理转发（实测会回 502）。"""
    import urllib.request

    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _ocr_available(settings: dict) -> bool:
    """每个文档只探一次服务：连不上就整篇不启用 OCR，避免每页各等一次超时。"""
    base = str(settings.get("base_url") or "http://127.0.0.1:8010").rstrip("/")
    try:
        with _ocr_opener().open(base + "/health",
                                timeout=float(settings.get("probe_timeout", 2))) as resp:
            return resp.status == 200
    except Exception:
        return False


def ocr_page_markdown(pdf_path: Path | str, page_no: int, settings: dict) -> str | None:
    """调本地 OCR 服务识别一页；任何失败返回 None，由调用方降级。"""
    import urllib.error
    import urllib.request

    base = str(settings.get("base_url") or "http://127.0.0.1:8010").rstrip("/")
    payload = json.dumps({
        "pdf_path": str(pdf_path),
        "page": page_no,
        "dpi": int(settings.get("dpi", 150)),
    }).encode("utf-8")
    req = urllib.request.Request(
        base + "/ocr", data=payload, headers={"Content-Type": "application/json"}
    )
    try:
        with _ocr_opener().open(req, timeout=float(settings.get("timeout", 600))) as resp:
            return (json.loads(resp.read()).get("markdown") or "").strip() or None
    except (urllib.error.URLError, OSError, ValueError, KeyError):
        return None


# ---------- 主流程 ----------


def extract_markdown(
    pdf_path,
    *,
    strip_references: bool = True,
    asset_dir: Path | str | None = None,
) -> str:
    """PDF 转分节 Markdown。

    `asset_dir` 给定时，插图和公式渲染为 `images/p{n}-{k}.png` 并写入该目录；
    未给定时退化为纯文本占位，保证不静默丢内容。
    """
    asset_root = Path(asset_dir) if asset_dir is not None else None
    doc = pymupdf.open(pdf_path)
    try:
        out: list[str] = []
        refs_index: int | None = None   # 「References」在 out 里的位置，解析完再决定是否截断
        appendix_resumed = False
        figures = 0
        formulas = 0
        ocr_pages = 0
        ocr_error: str | None = None

        ocr_cfg = _ocr_settings()
        use_ocr = bool(ocr_cfg.get("enabled")) and _ocr_available(ocr_cfg)
        ocr_min_chars = int(ocr_cfg.get("min_chars", 100))

        for page_no, page in enumerate(doc, start=1):
            if page_no > MAX_PAGES:
                out.append(f"<!-- 第 {page_no} 页起超出解析上限，已截断 -->")
                break
            out.append(f"<!-- p.{page_no} -->")

            # 扫描页：没有文本层可读，交给 OCR；识别失败则记一次错误并跳过本页，
            # 其余页照常解析——单页失败不毁整篇。
            if use_ocr and page_needs_ocr(page, ocr_min_chars):
                markdown = ocr_page_markdown(pdf_path, page_no, ocr_cfg)
                if markdown:
                    out.append(markdown)
                    ocr_pages += 1
                    continue
                # 识别失败不丢页：继续走常规解析，至少保住页码锚点与图上标注文字
                ocr_error = ocr_error or "OCR 服务不可用或识别失败"

            raw_blocks = page.get_text("dict").get("blocks", [])
            raw_text = [
                b for b in raw_blocks
                if b.get("type") == 0 and b.get("lines") and _block_text(b)
            ]

            # 矢量图区域里的文字是图上标注（节点名、权重数字），不是正文；
            # 把它们从正文流里摘出来，只作为插图的 alt 文本保留（仍可被检索）。
            regions = _figure_regions(page)
            captured: list[list[str]] = [[] for _ in regions]
            text_blocks = []
            for b in raw_text:
                idx = _region_index(b, regions)
                if idx is None:
                    text_blocks.append(b)
                else:
                    captured[idx].append(_block_text(b))

            gutter = _find_gutter(text_blocks, page.rect.width)

            # 位图块与矢量图区域都参与同一套栏排序，不能事后按 y 重排。
            image_blocks = [
                b for b in raw_blocks
                if b.get("type") == 1
                and (b["bbox"][2] - b["bbox"][0]) >= MIN_FIGURE_PT
                and (b["bbox"][3] - b["bbox"][1]) >= MIN_FIGURE_PT
            ]
            pseudo_regions = [
                {"type": 9, "bbox": list(r), "region": r, "note": " ".join(cap)}
                for r, cap in zip(regions, captured)
            ]
            ordered = _order_blocks([*text_blocks, *image_blocks, *pseudo_regions], gutter)

            # PyMuPDF 会把一个公式拆成多个块（上下标各自成块，高 8–24pt）。
            # 直接逐块渲染会得到一堆碎片图，所以先把「同栏、纵向相邻、左边界接近」
            # 的连续数学块并成一个区域，再整体出图。
            seq: list[tuple[str, object]] = []
            run: dict | None = None

            def flush_run() -> None:
                nonlocal run
                if run:
                    kind = "inline" if run["rect"].height < INLINE_MATH_MAX_PT else "math"
                    seq.append((kind, run))
                    run = None

            for block in ordered:
                if block.get("type") == 9:
                    flush_run()
                    seq.append(("figure", block))
                    continue
                if block.get("type") == 1:
                    flush_run()
                    seq.append(("image", block))
                    continue
                if _is_math_block(block):
                    rect = pymupdf.Rect(block["bbox"])
                    if run and rect.y0 - run["rect"].y1 < 8 and abs(rect.x0 - run["rect"].x0) < 24:
                        run["rect"] |= rect
                        run["text"] = (run["text"] + " " + _block_text(block)).strip()
                    else:
                        flush_run()
                        run = {"rect": rect, "text": _block_text(block)}
                    continue
                flush_run()
                seq.append(("text", block))
            flush_run()

            fig_no = 0
            pending_inline: list[str] = []
            for kind, payload in seq:
                if kind in ("figure", "image"):
                    fig_no += 1
                    figures += 1
                    rect = pymupdf.Rect(payload["bbox"])
                    label = f"第 {page_no} 页插图"
                    name = f"p{page_no}-fig{fig_no}.png"
                    if asset_root and _render_clip(page, rect, asset_root / name):
                        out.append(f"![{label}](images/{name})")
                        out.append("")
                    else:
                        out.append(f"*[{label}，未能导出]*")
                        out.append("")
                    continue

                if kind == "math":
                    fig_no += 1
                    formulas += 1
                    name = f"p{page_no}-eq{fig_no}.png"
                    # alt 里带上提取到的符号文本：渲染时供人看，索引时仍可被检索到
                    snippet = re.sub(r"\s+", " ", payload["text"])[:120].replace("]", " ")
                    if asset_root and _render_clip(page, payload["rect"], asset_root / name):
                        out.append(f"![公式 {snippet}](images/{name})")
                        out.append("")
                    else:
                        out.append(f"*[公式：{snippet}]*")
                        out.append("")
                    continue

                if kind == "inline":
                    # 行内公式（上下标被拆成独立块）接回上一段末尾，
                    # 保住正文语流——抽出来单独成段会让句子断成两截，RAG 分块质量更差。
                    snippet = re.sub(r"\s+", " ", payload["text"]).strip()
                    if snippet:
                        if out and out[-1].strip() and not out[-1].startswith(("## ", "<!--", "![")):
                            out[-1] = out[-1].rstrip() + " " + snippet
                        else:
                            pending_inline.append(snippet)
                    continue

                for segment in _block_segments(payload):
                    stripped = segment.strip()
                    if not stripped:
                        continue
                    if pending_inline:
                        stripped = " ".join(pending_inline) + " " + stripped
                        segment = stripped
                        pending_inline.clear()
                        # 段首接了公式碎片，不再判标题——否则 "(2)" 之类会被当成章节名
                        continue_to_body = True
                    else:
                        continue_to_body = False
                    if strip_references and is_references_start(stripped):
                        # 先只记位置，解析完再判断这一段到底是不是文献列表。
                        # 综述的表格里也会出现 "References"，就地剥离会把后面几十页正文吞掉。
                        if refs_index is None:
                            refs_index = len(out)
                            out.append(f"## {stripped.strip(' ..:：')}")
                        continue
                    if is_heading(stripped) and not continue_to_body:
                        out.append("")
                        out.append(f"## {stripped}")
                        out.append("")
                    else:
                        out.append(segment)
                        out.append("")  # 段间空行 → Markdown 段落

            out.append("")

        # 参考文献截断：全局判断而不是就地剥离。
        # 真文献条目平均 110+ 字符、年份/DOI 占比高；综述的对比表格每行只有 70 来字符。
        # 中间若夹着附录标题，只剥它之前的部分，附录及之后的内容原样保留。
        if strip_references and refs_index is not None:
            tail_lines = out[refs_index + 1:]
            appendix_at = next(
                (
                    idx for idx, line in enumerate(tail_lines)
                    # 附录标题此时已经是 "## Appendix" 形式，要先剥掉 markdown 前缀再匹配
                    if _APPENDIX_RE.match(line.strip().lstrip("#").strip())
                ),
                None,
            )
            scope = tail_lines[:appendix_at] if appendix_at is not None else tail_lines
            refs_part = [
                line for line in scope
                if len(line.strip()) >= 20
                and not line.lstrip().startswith(("<!--", "## ", "!["))
            ]
            if refs_part:
                avg_len = sum(len(t) for t in refs_part) / len(refs_part)
                ratio = sum(1 for t in refs_part if _looks_like_citation(t)) / len(refs_part)
                # 段数用「或」放开：整页文献常被合并成少数几个大段，
                # 只看段数会漏判；表格行则会被 avg_len 门槛挡住。
                enough = len(refs_part) >= 8 or sum(len(t) for t in refs_part) >= 1500
                # 短文档（只有一两条文献）走单独判定：条目少但全都像文献也算数
                small_but_clear = len(refs_part) <= 3 and ratio >= 0.99
                if (enough and ratio >= 0.7 and avg_len >= 110) or small_but_clear:
                    kept = [*out[: refs_index + 1], "<!-- 参考文献已剥离 -->"]
                    if appendix_at is not None:
                        # 附录前面的分页锚点要一起带走，否则附录会被算到上一页，
                        # 引用溯源定位就错了
                        start = appendix_at
                        while start > 0 and (
                            not tail_lines[start - 1].strip()
                            or tail_lines[start - 1].lstrip().startswith("<!--")
                        ):
                            start -= 1
                        kept.extend(tail_lines[start:])
                        appendix_resumed = True
                    out = kept

        coverage = {
            "total_pages": len(doc),
            "processed_pages": min(len(doc), MAX_PAGES),
            "page_limit": MAX_PAGES,
            "truncated": len(doc) > MAX_PAGES,
            "references_stripped": strip_references,
            "appendix_resumed": appendix_resumed,
            "figures": figures,
            "formulas": formulas,
            "ocr_pages": ocr_pages,
            "ocr_error": ocr_error,
        }
        out.insert(0, "<!-- parse-coverage: " + json.dumps(coverage, ensure_ascii=False) + " -->")
        text = "\n".join(out)
        return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"
    finally:
        doc.close()
