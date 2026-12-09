#!/usr/bin/env python3
"""交付前自检：页数、纸张、字体/转曲状态、末页填充度，并生成缩略图。

**这条自检不依赖 weasyprint**：读 PDF 用 pypdf；渲染缩略图依次尝试
pypdfium2 → ghostscript → pdftoppm。三者都没有时如实写进 notes，
而不是让整条 verify 失败（自检跑不起来，等于把核对负担丢给调用方）。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

A4 = (595.28, 841.89)
TOL = 2.0


def fill_ratio(image) -> float:
    """末页内容占页面高度的比例（粗估，用于发现'只溢出几行'）。"""
    gray = image.convert("L")
    w, h = gray.size
    px = gray.load()
    step = max(1, w // 400)
    top, bottom = None, None
    for y in range(h):
        row_has_ink = False
        for x in range(0, w, step):
            if px[x, y] < 245:
                row_has_ink = True
                break
        if row_has_ink:
            if top is None:
                top = y
            bottom = y
    if top is None:
        return 0.0
    return round((bottom - top) / h, 3)


def render_pages(pdf: Path, out_dir: Path, npages: int, only_last: bool = False) -> tuple[list[Path], str]:
    """把页面渲成 PNG，返回 (文件列表, 用的什么渲染器)。

    三级兜底，任何一级成功就够：自检的意义是**永远能跑**。
    only_last=True 时只渲末页（算填充度不需要全渲），与旧行为一致。
    """
    first = npages if only_last else 1
    try:
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(str(pdf))
        out = []
        for i in range(first - 1, npages):
            p = out_dir / f"p{i + 1}.png"
            doc[i].render(scale=100 / 72).to_pil().save(p)
            out.append(p)
        return out, "pypdfium2"
    except Exception:  # noqa: BLE001
        pass
    if shutil.which("gs"):
        r = subprocess.run(
            ["gs", "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-sDEVICE=png16m",
             "-r100", f"-dFirstPage={first}", f"-dLastPage={npages}",
             f"-sOutputFile={out_dir}/p%d.png", str(pdf)],
            capture_output=True, text=True, timeout=180,
        )
        pages = sorted(out_dir.glob("p*.png"), key=lambda p: int(p.stem.lstrip("p") or 0))
        if r.returncode == 0 and pages:
            return pages, "gs"
    if shutil.which("pdftoppm"):
        r = subprocess.run(
            ["pdftoppm", "-r", "100", "-png", "-f", str(first), "-l", str(npages),
             str(pdf), str(out_dir / "p")],
            capture_output=True, text=True, timeout=180,
        )
        pages = sorted(out_dir.glob("p*.png"))
        if r.returncode == 0 and pages:
            return pages, "pdftoppm"
    return [], ""


def main() -> int:
    ap = argparse.ArgumentParser(description="打印版 PDF 自检")
    ap.add_argument("pdf")
    ap.add_argument("--target-pages", type=int, default=None)
    ap.add_argument("--thumb", default=None, help="缩略图输出路径（PNG）")
    ap.add_argument("--require-outlined", action="store_true",
                    help="要求 0 字体对象（转曲版）；默认只要字体已内嵌就放行")
    args = ap.parse_args()

    path = Path(args.pdf)
    if not path.exists():
        print(json.dumps({"ok": False, "issues": [f"文件不存在：{path}"],
                          "notes": [], "verified": False}, ensure_ascii=False))
        return 2

    issues: list[str] = []
    notes: list[str] = []

    try:
        from pypdf import PdfReader
    except Exception as exc:  # noqa: BLE001
        # 连页数都数不了时**不能装作验过了**
        print(json.dumps({
            "ok": False, "verified": False,
            "issues": [f"缺 pypdf，无法自检（{type(exc).__name__}）；"
                       "请用 `a4 env` 最后一行打印的解释器 pip install pypdf"],
            "notes": [],
        }, ensure_ascii=False))
        return 3

    reader = PdfReader(str(path))
    n = len(reader.pages)
    # --target-pages 是「上限」不是「配额」：少于目标页数是正常的（内容本来就少），
    # 只有超出上限才是问题。把 n != target 当错误会诱导去砍不该砍的内容或注水凑页。
    if args.target_pages and n > args.target_pages:
        issues.append(f"页数 {n} > 目标上限 {args.target_pages}")
    elif args.target_pages and n < args.target_pages:
        notes.append(f"页数 {n} 少于目标上限 {args.target_pages}（内容本身放得下，属正常）")

    fonts = set()
    sizes = []
    for pg in reader.pages:
        mb = pg.mediabox
        sizes.append((round(float(mb.width), 2), round(float(mb.height), 2)))
        f = pg.get("/Resources", {}).get("/Font")
        if f:
            fonts.update(str(k) for k in f.keys())

    for w, h in sizes:
        if abs(w - A4[0]) > TOL or abs(h - A4[1]) > TOL:
            issues.append(f"页面尺寸 {w}×{h}pt 不是 A4")
            break

    # 字体残留分两种，处置完全不同：
    # - 转曲失败但字体是内嵌子集 → 能打印，只是不保证绝对不乱码：note；
    # - 显式要求转曲（--require-outlined）→ 才算 issue。
    if fonts and args.require_outlined:
        issues.append(f"PDF 仍含 {len(fonts)} 个字体对象（未转曲）")
    elif fonts:
        notes.append(
            f"未转曲：含 {len(fonts)} 个内嵌字体对象。字体已内嵌子集，打印通常正常；"
            "装 ghostscript 后重跑可得 0 字体对象版"
        )
    else:
        notes.append("已转曲：页内 0 个字体对象")

    last_fill = None
    thumb_engine = ""
    thumb_out = None
    with tempfile.TemporaryDirectory(prefix="a4verify-") as td:
        pages, thumb_engine = render_pages(path, Path(td), n, only_last=not args.thumb)
        if not pages:
            notes.append(
                "没有可用的页面渲染器（pypdfium2 / gs / pdftoppm 都缺），"
                "已跳过末页填充度与缩略图；页数与字体检查不受影响"
            )
        else:
            try:
                from PIL import Image

                last = Image.open(pages[-1])
                last_fill = fill_ratio(last)
                if n > 1 and last_fill < 0.25:
                    # 这是「还能再少一页」的优化提示，不是缺陷：
                    # --target-pages 是上限，字号取「塞得下的最大档」，末页因此可能本就稀疏。
                    notes.append(
                        f"末页仅填充 {int(last_fill * 100)}%，"
                        f"可传 --target-pages {n - 1} 再试一版"
                    )
                if args.thumb:
                    images = [Image.open(p) for p in pages]
                    gap, bg, max_cols = 12, "white", 3
                    w, h = images[0].size
                    cols = min(max_cols, len(images))
                    rows = (len(images) + cols - 1) // cols
                    canvas = Image.new(
                        "RGB", (w * cols + gap * (cols + 1), h * rows + gap * (rows + 1)), bg
                    )
                    for i, im in enumerate(images):
                        r, c = divmod(i, cols)
                        canvas.paste(im, (gap + c * (w + gap), gap + r * (h + gap)))
                    canvas.save(args.thumb)
                    thumb_out = args.thumb
            except Exception as exc:  # noqa: BLE001
                notes.append(f"缩略图/填充度计算失败（{type(exc).__name__}: {exc}）")

    print(json.dumps({
        "ok": not issues,
        "verified": True,
        "pages": n,
        "page_size_pt": sizes[0],
        "pages_mm": [round(sizes[0][0] * 25.4 / 72, 1), round(sizes[0][1] * 25.4 / 72, 1)],
        "outlined": not fonts,
        "fonts_remaining": len(fonts),
        "last_page_fill": last_fill,
        "thumb_engine": thumb_engine,
        "issues": issues,
        "notes": notes,
        "thumb": thumb_out,
    }, ensure_ascii=False))
    return 0 if not issues else 1


if __name__ == "__main__":
    sys.exit(main())
