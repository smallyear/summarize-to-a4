#!/usr/bin/env python3
"""降级渲染链：Markdown -> A4 PDF，只用 reportlab（纯 Python，无 GTK / gs 依赖）。

什么时候用它：宿主机器没装 pango/cairo/GTK 运行库，`import weasyprint` 直接
起不来（这类环境并不少见：干净的容器、受限沙箱、只装了 pip 包的最小镜像）。
主链全废时，本模块仍然能出一份 A4 PDF —— 排版质量略逊于 weasyprint（没有
CSS 分页的精细控制），但内容、字号档位、栏数判据与主链完全一致。

三条设计约束：
1. **语法解析只有一份**：块解析复用 render.md_blocks，不在本文件里另写一遍。
2. **字号与栏数的选择规则只有一份**：复用 render.pick_tier / choose_columns。
3. **字体必须内嵌**：优先注册系统里的 TrueType 轮廓中文字体（reportlab 只能
   内嵌 glyf 轮廓，PingFang / Noto CJK 的 OTF 是 CFF，注册会失败并被跳过）；
   找不到任何 TrueType 中文字体时退回内置 CID 字体并明确警告。
"""
from __future__ import annotations

import io
import os
import re
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

sys.path.insert(0, str(Path(__file__).resolve().parent))
import render as R  # noqa: E402  共用语法解析、字号档位、栏宽与选档规则

MM = 72 / 25.4  # 1mm = 2.8346pt

# 候选字体：先 macOS，再 Linux 常见路径，最后 Windows。
# 只列 TrueType 轮廓的文件：reportlab 的 TTFont 不支持 CFF（PingFang、
# NotoSansCJK*.otf 都会抛 "postscript outlines are not supported"）。
_REGULAR = [
    ("/System/Library/Fonts/STHeiti Light.ttc", 0),
    ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
    ("/System/Library/Fonts/Supplemental/Songti.ttc", 0),
    ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", 0),
    ("/usr/share/fonts/truetype/arphic/uming.ttc", 0),
    ("/usr/share/fonts/truetype/arphic/ukai.ttc", 0),
    # Noto Sans CJK 的 ttc 里 index 2 是简体（0=JP,1=KR,2=SC,3=TC,4=HK）
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", 2),
    ("C:/Windows/Fonts/msyh.ttc", 0),
    ("C:/Windows/Fonts/simsun.ttc", 0),
    ("C:/Windows/Fonts/simhei.ttf", 0),
]
_BOLD = [
    ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 2),
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc", 2),
    ("C:/Windows/Fonts/msyhbd.ttc", 0),
]

NAVY = "#1a3a6b"
INK = "#1a2330"
CHIP = {  # 与 render.CSS 里的四色枚举标签保持一致
    "C": ("#cfe8d4", "#1d5c2e"),
    "ND": ("#f6d8d8", "#8a2f2f"),
    "E": ("#fde9c8", "#8a5a12"),
    "NA": ("#e2e5ea", "#4a5563"),
}
ROW_BG = {
    "row-c": "#cfe8d4",
    "row-nd": "#f6d8d8",
    "row-e": "#fde9c8",
    "row-na": "#e2e5ea",
}

_FONT: dict | None = None


def available() -> bool:
    """reportlab 能不能用（装了就有，纯 Python，不需要任何系统库）。"""
    try:
        __import__("reportlab")
    except Exception:  # noqa: BLE001
        return False
    return True


def _register(name: str, path: str, idx: int) -> bool:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    try:
        pdfmetrics.registerFont(TTFont(name, path, subfontIndex=idx))
        return True
    except Exception:  # noqa: BLE001  CFF/损坏/权限问题都当「这个候选没用」
        return False


def _fc_zh_fonts() -> list[str]:
    """fontconfig 里能显示中文的字体文件（补候选表没覆盖到的发行版）。"""
    try:
        r = subprocess.run(
            ["fc-list", ":lang=zh", "file"], capture_output=True, text=True, timeout=15
        )
    except (OSError, subprocess.SubprocessError):
        return []
    files = []
    for line in r.stdout.splitlines():
        p = line.split(":", 1)[0].strip()
        if p and p not in files:
            files.append(p)
    return files


def font() -> dict:
    """解析并注册中文字体，返回 {base, bold, embedded, path, warnings}。

    只在第一次调用时做探测：注册字体是全局副作用，重复注册会拖慢每次试排。
    """
    global _FONT
    if _FONT is not None:
        return _FONT

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    warnings: list[str] = []
    base_name = "A4CJK"
    bold_name = "A4CJK-Bold"
    path = None

    env = os.environ.get("A4_CJK_FONT", "").strip()
    candidates = list(_REGULAR)
    if env:
        p, _, idx = env.partition(":")
        candidates.insert(0, (p, int(idx) if idx.strip().isdigit() else 0))

    for p, idx in candidates:
        if Path(p).exists() and _register(base_name, p, idx):
            path = p
            break
    if path is None:
        for p in _fc_zh_fonts():
            for idx in (0, 2, 1, 3):
                if _register(base_name, p, idx):
                    path = p
                    break
            if path:
                break

    if path is None:
        # 内置 CID 字体：不嵌入，靠阅读器/打印机自带的宋体。能用，但正是
        # 「打印可能乱码」的来源，必须让调用方看见。
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        base_name = bold_name = "STSong-Light"
        warnings.append(
            "降级链没找到可内嵌的 TrueType 中文字体，已退回未嵌入的 CID 字体 "
            "STSong-Light：打印时依赖阅读器字体，可能乱码。"
            "装一个 TrueType 中文字体（Linux: fonts-wqy-zenhei）或用 "
            "A4_CJK_FONT=/path/font.ttc:0 指定"
        )
        embedded = False
    else:
        embedded = True
        bold_ok = False
        for p, idx in _BOLD:
            if Path(p).exists() and _register(bold_name, p, idx):
                bold_ok = True
                break
        if not bold_ok:
            bold_name = base_name
            warnings.append("降级链没有独立粗体字面，正文里的 **加粗** 不显示为粗体")

    from reportlab.lib.fonts import addMapping

    addMapping(base_name, 0, 0, base_name)
    addMapping(base_name, 1, 0, bold_name)
    addMapping(base_name, 0, 1, base_name)
    addMapping(base_name, 1, 1, bold_name)
    pdfmetrics.registerFontFamily(
        base_name, normal=base_name, bold=bold_name, italic=base_name, boldItalic=bold_name
    )

    _FONT = {
        "base": base_name,
        "bold": bold_name,
        "embedded": embedded,
        "path": path,
        "warnings": warnings,
    }
    return _FONT


# ---------------------------------------------------------------- 行内标记
def rt(text: str, font_name: str, code_bg: str = "#f1f4f8") -> str:
    """受限 Markdown 的行内标记 -> reportlab Paragraph 的迷你 XML。

    与 render.inline 保持同一套语法子集：`**粗体**`、`` `code` ``、四个枚举标签。
    HTML 实体保留不还原 —— reportlab 的段落解析器认 `&lt;` 这类实体，
    还原成 `<` 反而会被当成标签吃掉后面的文字。
    """
    from xml.sax.saxutils import escape

    t = escape(text)
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    t = re.sub(
        r"`([^`]+?)`",
        lambda m: f'<font backColor="{code_bg}">\u2009{m.group(1)}\u2009</font>',
        t,
    )

    def chip(m: re.Match) -> str:
        bg, fg = CHIP[m.group(1)]
        return f'<font backColor="{bg}" color="{fg}"><b>\u2009{m.group(1)}\u2009</b></font>'

    return re.sub(r"\[\[(C|ND|E|NA)\]\]", chip, t)


# ---------------------------------------------------------------- 版式
def _margins(columns: int) -> list[float]:
    """上/右/下/左 边距（pt），与主链共用同一组数值。"""
    s = R.COLUMN_MARGIN if columns > 1 else R.SINGLE_MARGIN
    return [float(x) * MM for x in re.findall(r"([\d.]+)mm", s)]


def _frame_width(columns: int) -> float:
    top, right, bottom, left = _margins(columns)
    total = R.A4_W_PT - left - right
    if columns <= 1:
        return total
    gap = R.COLUMN_GAP_MM * MM
    return (total - gap * (columns - 1)) / columns


frame_width = _frame_width   # 公共别名：render 需要按栏宽做告警


def _styles(tier, columns: int, pre_fs: float | None = None) -> dict:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.styles import ParagraphStyle

    fs, lh, pad = tier
    f = font()

    def st(name: str, size: float, leading: float, **kw) -> ParagraphStyle:
        base = dict(
            fontName=f["base"], fontSize=size, leading=leading,
            textColor=colors.HexColor(INK), alignment=TA_LEFT, wordWrap="CJK",
        )
        base.update(kw)
        return ParagraphStyle(name, **base)

    body = st("body", fs, fs * lh, spaceAfter=fs * 0.30)
    body_small = st("body-small", round(fs * 0.90, 1), fs * lh * 0.90, spaceAfter=fs * 0.18)
    return {
        "fs": fs,
        "pad": pad,
        "h1": st("h1", round(fs * 1.66, 1), round(fs * 1.66 * 1.20, 1),
                 textColor=colors.HexColor("#14293f"), spaceAfter=2),
        "sub": st("sub", round(fs * 0.90, 1), round(fs * 0.90 * 1.45, 1),
                  textColor=colors.HexColor("#6b7885"), spaceAfter=fs * 0.7),
        "h2": st("h2", round(fs * 1.13, 1), round(fs * 1.13 * 1.35, 1),
                 textColor=colors.white, spaceBefore=fs * 0.45, spaceAfter=fs * 0.26),
        "h3": st("h3", round(fs * 1.04, 1), round(fs * 1.04 * 1.35, 1),
                 textColor=colors.HexColor(NAVY), spaceBefore=fs * 0.30,
                 spaceAfter=fs * 0.16),
        "body": body,
        "cell": st("cell", round(fs * 0.90, 1), round(fs * 0.90 * 1.35, 1)),
        "cell_head": st("cell-head", round(fs * 0.90, 1), round(fs * 0.90 * 1.35, 1),
                        fontName=f["bold"], textColor=colors.HexColor("#14293f")),
        "note": st("note", round(fs * 0.90, 1), round(fs * 0.90 * 1.45, 1),
                   textColor=colors.HexColor("#33414f")),
        "warn": st("warn", round(fs * 0.90, 1), round(fs * 0.90 * 1.45, 1),
                   textColor=colors.HexColor("#8a3d14")),
        "foot": st("foot", round(fs * 0.84, 1), round(fs * 0.84 * 1.40, 1),
                   textColor=colors.HexColor("#808c99")),
        "pre": st("pre", pre_fs if pre_fs else round(fs * 0.90, 1),
                  (pre_fs if pre_fs else round(fs * 0.90, 1)) * 1.15),
        "small": body_small,
        "pad_pt": pad,
    }


def _bar(text: str, style, width: float, bg: str, left_line: bool = False,
         keep_with_next: bool = False, pad: float = 3.0):
    """带底色的单行块（二级标题 / 提示块）——Platypus 的段落没有背景。"""
    from reportlab.lib import colors
    from reportlab.platypus import Paragraph, Table

    t = Table([[Paragraph(text, style)]], colWidths=[width])
    cmds = [
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(bg)),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), pad),
        ("BOTTOMPADDING", (0, 0), (-1, -1), pad),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]
    if left_line:
        cmds.append(("LINEBEFORE", (0, 0), (0, -1), 2.4, colors.HexColor(NAVY)))
    t.setStyle(_tstyle(cmds))
    t.keepWithNext = 1 if keep_with_next else 0
    t.spaceBefore = style.spaceBefore
    t.spaceAfter = style.spaceAfter
    return t


def _tstyle(cmds: list):
    """TableStyle 的统一入口：先把默认字体换掉。

    reportlab 的 Table 默认字体是 Helvetica，即使所有单元格都是 Paragraph，
    它也会在内容流里留一个 `/F2 10 Tf` —— 于是 PDF 里凭空多出一个**未内嵌**
    的 Type1 字体对象，「字体全部内嵌」这个结论就被自己破坏了。
    """
    from reportlab.platypus import TableStyle

    return TableStyle([("FONTNAME", (0, 0), (-1, -1), font()["base"])] + cmds)


def _col_widths(header: list[str], rows: list[list[str]], width: float, fs: float) -> list[float]:
    """按内容比例分列宽，但保证每列都放得下至少两个字。

    只按比例分会踩一个硬坑：某列内容极长（比如 6000 字的说明格）时，别的列会被
    压到 1pt 以下，reportlab 直接抛 `negative availWidth` —— 整份 PDF 出不来。
    所以先给每列一个下限，再把剩下的宽度按内容比例分配。
    """
    from reportlab.pdfbase.pdfmetrics import stringWidth

    n = max(1, len(header))
    pad = 8.0                                   # 左右各 4pt
    content_total = max(width - pad * n, n * fs) # 每列至少一个字宽
    weights = []
    for c in range(n):
        cells = [header[c]] + [r[c] if c < len(r) else "" for r in rows]
        w = max((stringWidth(str(x), font()["base"], fs * 0.90) for x in cells), default=fs)
        weights.append(w)
    min_w = min(content_total / n * 0.6, fs * 2.2)
    floor_cols = {i for i, w in enumerate(weights) if w <= min_w}
    fixed = {i: min_w for i in floor_cols}
    free = [i for i in range(n) if i not in floor_cols]
    remaining = content_total - min_w * len(fixed)
    if not free or remaining <= 0:
        return [content_total / n + pad] * n
    wsum = sum(weights[i] for i in free) or 1.0
    for i in free:
        fixed[i] = max(min_w, remaining * weights[i] / wsum)
    # 兜底再归一到可用宽度：避免浮点误差把某一列顶出纸外
    total = sum(fixed[i] for i in range(n))
    return [fixed[i] * content_total / total + pad for i in range(n)]


def _table(block: dict, st: dict, width: float):
    from reportlab.lib import colors
    from reportlab.platypus import LongTable, Paragraph

    header, rows = block["header"], block["rows"]
    fs = st["fs"]
    data = [[Paragraph(rt(h, font()["base"]), st["cell_head"]) for h in header]]
    for cells, _cls in rows:
        data.append([Paragraph(rt(c, font()["base"]), st["cell"]) for c in cells])
    t = LongTable(
        data,
        colWidths=_col_widths(header, [r for r, _ in rows], width, fs),
        repeatRows=1,
        # 单个单元格内容比一页还高时，允许把这一行拆到下一页，而不是抛 LayoutError
        splitInRow=1,
    )
    cmd = [
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#d4dbe4")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e9eef5")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), max(1.5, st["pad_pt"] * 0.35)),
        ("BOTTOMPADDING", (0, 0), (-1, -1), max(1.5, st["pad_pt"] * 0.35)),
    ]
    for r, (_cells, cls) in enumerate(rows, start=1):
        if cls in ROW_BG:
            cmd.append(("BACKGROUND", (0, r), (-1, r), colors.HexColor(ROW_BG[cls])))
    t.setStyle(_tstyle(cmd))
    # 表格与上一块的间距只能由表格自己的 spaceBefore 提供（platypus 不看前一块的
    # spaceAfter），否则二级标题的色条会跟表头贴在一起。
    t.spaceBefore = fs * 0.18
    t.spaceAfter = fs * 0.24
    return t


def _flows(block: dict, st: dict, width: float) -> list:
    """一个块 -> 若干 Platypus flowable。"""
    from reportlab.lib import colors
    from reportlab.platypus import (
        HRFlowable, Paragraph, Spacer, Table, XPreformatted,
    )

    t = block["t"]
    f = font()
    if t == "hr":
        return [HRFlowable(width="100%", thickness=0.5,
                           color=colors.HexColor("#dde3ea"), spaceBefore=2, spaceAfter=4)]
    if t == "h2":
        # 色条后面必须显式塞一个 Spacer：Table 的 spaceAfter 在 Frame 里不一定被
        # 结算，靠它留白会出现「标题色条贴着表格/正文」的糊在一起感。
        return [_bar(rt(block["text"], f["base"]), st["h2"], width, NAVY,
                     keep_with_next=True, pad=max(2.0, st["pad_pt"] * 0.6)),
                Spacer(1, st["fs"] * 0.30)]
    if t == "h3":
        return [_bar(rt(block["text"], f["base"]), st["h3"], width, "#eef2f8",
                     left_line=True, keep_with_next=True,
                     pad=max(1.5, st["pad_pt"] * 0.4)),
                Spacer(1, st["fs"] * 0.18)]
    if t == "p":
        return [Paragraph(rt(block["text"], f["base"]), st["body"])]
    if t in ("note", "warn"):
        bg = "#fff7f2" if t == "warn" else "#f5f7fb"
        line = "#e0a071" if t == "warn" else "#b9c4d6"
        p = Paragraph(rt(block["text"], f["base"]), st[t])
        box = Table([[p]], colWidths=[width])
        box.setStyle(_tstyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(bg)),
            ("LINEBEFORE", (0, 0), (0, -1), 2.0, colors.HexColor(line)),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        return [box, Spacer(1, st["fs"] * 0.22)]
    if t == "pre":
        # 代码块要原样保留缩进与制表符，只转义实体，不解析行内标记
        pre = XPreformatted(xml_escape(block["text"]), st["pre"])
        pre.spaceBefore = st["fs"] * 0.18
        pre.spaceAfter = st["fs"] * 0.22
        return [pre]
    if t in ("ul", "ol"):
        out = []
        for i, item in enumerate(block["items"], start=1):
            bullet = f"{i}." if t == "ol" else "\u2022"
            body = st["body"].clone(f"{st['body'].name}-li{i}",
                                    leftIndent=st["fs"] * 1.15,
                                    bulletIndent=st["fs"] * 0.2,
                                    spaceAfter=st["fs"] * 0.10,
                                    bulletFontName=f["base"],
                                    bulletFontSize=st["fs"])
            out.append(Paragraph(rt(item, f["base"]), body, bulletText=bullet))
        return out
    if t == "table":
        return [_table(block, st, width)]
    raise ValueError(f"未知块类型: {t}")


def _sections(blocks: list[dict]) -> list[list[dict]]:
    """按二级标题切块，用于「小节不跨栏」。"""
    out: list[list[dict]] = []
    for b in blocks:
        if b["t"] == "h2" or not out:
            out.append([b])
        else:
            out[-1].append(b)
    return out


def _doc(out, title: str, columns: int):
    """BaseDocTemplate + 每页 N 个 Frame（reportlab 原生多栏，不需要 CSS）。"""
    from reportlab.platypus import BaseDocTemplate, Frame, PageTemplate

    top, right, bottom, left = _margins(columns)

    # 默认字体必须改成中文字体：canvas 的 preamble 默认写 /Helvetica，
    # 那是一个**未内嵌**的 Type1 字体对象，白白污染「字体已内嵌」这个结论。
    doc = BaseDocTemplate(
        out,
        pagesize=(R.A4_W_PT, R.A4_H_PT),
        leftMargin=left,
        rightMargin=right,
        topMargin=top,
        bottomMargin=bottom,
        title=title,
        author="summarize-to-a4",
        subject="A4 速览（reportlab 降级链）",
        initialFontName=font()["base"],
        initialFontSize=9,
    )
    width = _frame_width(columns)
    gap = R.COLUMN_GAP_MM * MM
    frames = [
        Frame(
            left + i * (width + gap), bottom, width, R.A4_H_PT - top - bottom,
            id=f"c{i}", leftPadding=0, rightPadding=0,
            topPadding=0, bottomPadding=0, showBoundary=0,
        )
        for i in range(columns)
    ]
    doc.addPageTemplates([PageTemplate(id="a4", frames=frames)])
    return doc


def build(blocks: list[dict], out, title: str, subtitle: str, footer: str,
          tier, columns: int = 1, pack: bool = True) -> int:
    """把块排成 PDF，返回实际页数。out 可以是路径或 BytesIO。"""
    from reportlab.platypus import KeepTogether, Paragraph, Spacer

    width = _frame_width(columns)
    pre_fs, _ = pre_font_size(blocks, width, round(tier[0] * 0.90, 1))
    st = _styles(tier, columns, pre_fs=pre_fs)
    f = font()
    frame_h = R.A4_H_PT - _margins(columns)[0] - _margins(columns)[2]

    head = [Paragraph(rt(title, f["base"]), st["h1"])]
    head.append(Paragraph(rt(subtitle, f["base"]), st["sub"]) if subtitle
                else Spacer(1, st["fs"] * 0.5))
    tail = []
    if footer:
        tail = [Spacer(1, st["fs"] * 0.4),
                Paragraph(rt(footer, f["base"]), st["foot"])]

    def compose(keep: bool) -> list:
        body: list = []
        secs = _sections(blocks)
        for sec in secs:
            flows: list = []
            for b in sec:
                flows += _flows(b, st, width)
            if keep and columns > 1 and len(sec) > 1 and len(secs) > 1:
                # 只对「装得进一栏」的小节做整体保持：超高的小节硬保会直接溢版
                try:
                    _, h = KeepTogether(flows).wrap(width, frame_h)
                except Exception:  # noqa: BLE001
                    h = frame_h + 1
                body.append(KeepTogether(flows) if h <= frame_h else flows)
            else:
                body.append(flows)
        flat: list = []
        for x in body:
            flat += x if isinstance(x, list) else [x]
        return head + flat + tail

    try:
        doc = _doc(out, title, columns)
        doc.build(compose(keep=pack))
        return doc.page
    except Exception:
        # KeepTogether 在极端情况下会撑爆页面：退回「不保持小节」的排法再试一次
        if not (pack and columns > 1):
            raise
        doc = _doc(out, title, columns)
        doc.build(compose(keep=False))
        return doc.page


PRE_MIN_PT = 5.5


def pre_font_size(blocks: list[dict], width_pt: float, base_pt: float) -> tuple[float, int]:
    """等宽块放得下最宽一行所需的字号，返回 (字号, 最宽行字符数)。

    降级链里 Platypus 不会把超宽行折行，它只会**画到框外**（压到页边或邻栏），
    所以必须自己把字号缩到放得下——宁可小，也不能让内容跑到纸外面。
    """
    from reportlab.pdfbase.pdfmetrics import stringWidth

    name = font()["base"]
    widest, widest_line = 0.0, ""
    for b in blocks:
        if b["t"] != "pre":
            continue
        for line in b["text"].splitlines():
            w = stringWidth(line, name, base_pt)
            if w > widest:
                widest, widest_line = w, line
    if not widest or widest <= width_pt - 8:
        return base_pt, len(widest_line)
    need = max(PRE_MIN_PT, base_pt * (width_pt - 8) / widest)
    return round(need, 2), len(widest_line)


def missing_glyphs(blocks: list[dict], extra: tuple[str, ...] = ()) -> list[str]:
    """字体里没有的字形（emoji、生僻字）：reportlab 不做字体回退，会静默画空白。

    weasyprint 链有 fontconfig 兜底，这条只对降级链成立，所以由 render 在
    lite 分支里报警——宁可说「这几个字不会显示」，也不能交一份缺字的打印稿。
    """
    f = font()
    if not f["embedded"]:
        return []
    from reportlab.pdfbase import pdfmetrics

    try:
        cmap = pdfmetrics.getFont(f["base"]).face.charToGlyph
    except Exception:  # noqa: BLE001
        return []
    chars: set[str] = set()

    def feed(t: str) -> None:
        chars.update(t)

    for b in blocks:
        feed(b.get("text", ""))
        for it in b.get("items", []):
            feed(it)
        for h in b.get("header", []):
            feed(str(h))
        for cells, _cls in b.get("rows", []):
            for c in cells:
                feed(str(c))
    for t in extra:
        feed(t)
    return sorted({c for c in chars if c.strip() and ord(c) not in cmap})


def layout_warnings(blocks: list[dict], width_pt: float, tier, texts: tuple[str, ...]) -> list[str]:
    """降级链独有的版面风险：等宽块被缩排、字体缺字形。"""
    fs, _lh, _pad = tier
    base = round(fs * 0.90, 1)
    need_size, widest = pre_font_size(blocks, width_pt, base)
    warn = []
    if widest and need_size < base - 0.05:
        if need_size <= PRE_MIN_PT + 0.05:
            warn.append(
                f"等宽块有 {widest} 字符宽的一行，缩到 {PRE_MIN_PT}pt 仍放不下，"
                "会压到页边或邻栏；请手工折行到 30 字符内"
            )
        else:
            warn.append(
                f"等宽块有 {widest} 字符宽的一行，代码块字号已缩到 {need_size}pt "
                "才放得下；想要正常字号就手工折行到 30 字符内"
            )
    glyphs = missing_glyphs(blocks, texts)
    if glyphs:
        sample = "".join(glyphs[:6])
        warn.append(
            f"降级链字体缺 {len(glyphs)} 个字形（{sample}…），这些字符会显示为空白："
            "换含这些字形的 TrueType 字体（A4_CJK_FONT=/path/font.ttc:0），"
            "或改用主链 weasyprint"
        )
    return warn


# ---------------------------------------------------------------- 选档 / 出片
def _item_lens(blocks: list[dict]) -> list[int]:
    """条目字符数，用于「双栏折行浪费」的比较（与主链 block_stats 同口径）。"""
    items = [it for b in blocks if b["t"] in ("ul", "ol") for it in b["items"]]
    if not items:
        items = [b["text"] for b in blocks if b["t"] == "p"]
    return [len(re.sub(r"[`*\[\]]", "", x)) for x in items]


def measure(blocks: list[dict], title: str, subtitle: str, footer: str,
            tier, columns: int, pack: bool = True) -> int:
    """试排一版，只数页数（写到内存，不留文件）。"""
    return build(blocks, io.BytesIO(), title, subtitle, footer, tier,
                 columns=columns, pack=pack)


def plan(blocks: list[dict], title: str, subtitle: str, footer: str,
         target_pages: int, columns: int, pack: bool = True) -> dict:
    """给定栏数跑完 10 个字号档，返回 {columns, font_pt, pages, trail, overflow}。"""
    width = R.body_width_pt(columns)
    usable = width - 12          # 列表缩进，与主链一致
    lens = _item_lens(blocks)
    trail = []
    for tier in R.TIERS:
        n = measure(blocks, title, subtitle, footer, tier, columns, pack)
        cpl = R.chars_per_line(usable, tier[0])
        waste = (sum(max(0, -(-x // int(cpl)) - 1) for x in lens)
                 if columns > 1 and cpl >= 1 else 0)
        trail.append({"font_pt": tier[0], "pages": n, "wrap_extra": waste,
                      "chars_per_line": round(cpl, 1)})
    font_pt, pages = R.pick_tier(trail, target_pages)
    return {"columns": columns, "font_pt": font_pt, "pages": pages,
            "trail": trail, "overflow": pages > target_pages}


def tier_of(font_pt: float):
    return next(t for t in R.TIERS if t[0] == font_pt)


