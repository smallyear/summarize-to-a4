#!/usr/bin/env python3
"""HTML -> PDF（主链），并用 ghostscript 把文字转曲。

转曲后 PDF 不含任何字体对象，任何打印机/驱动都不会因字体替换而出问题；
同时保持矢量，放大不糊。代价是文字不可选中、不可搜索。

**这条链不是必需的**：`a4 render --pdf out.pdf` 会一步出片，装了 gs 就转曲、
没装就用内嵌字体子集；只有想单独重做转曲、或把已有 HTML 重新转一遍时才用它。
本机没有 weasyprint（缺 GTK 运行库）时，直接用 `--engine lite` 出片，别在这里硬转。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import a4env  # noqa: E402


def outline(src: Path, dst: Path) -> None:
    """ghostscript 转曲：-dNoOutputFonts 把字形全部变成路径。"""
    cmd = [
        "gs", "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER",
        "-sDEVICE=pdfwrite", "-dNoOutputFonts",
        "-dPDFSETTINGS=/prepress",
        f"-sOutputFile={dst}", str(src),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(f"ghostscript 失败: {r.stderr.strip()[:300]}")


def finalize(raw: Path, out: Path, no_outline: bool = False) -> dict:
    """把原始 PDF 落成最终件：能转曲就转曲，不能就原样交付并明确说明。"""
    warnings: list[str] = []
    outlined = False
    if no_outline:
        shutil.copyfile(raw, out)
        warnings.append("已跳过文字转曲；字体由渲染链处理（通常为内嵌子集），一般能打印，但不保证绝对不乱码")
    elif shutil.which("gs"):
        try:
            outline(raw, out)
            outlined = True
        except Exception as exc:  # noqa: BLE001
            shutil.copyfile(raw, out)
            warnings.append(
                f"ghostscript 转曲失败（{exc}），已输出未转曲版本；字体已内嵌，通常可打印"
            )
    else:
        shutil.copyfile(raw, out)
        warnings.append(
            "未找到 ghostscript（gs），已输出未转曲版本；字体为内嵌子集，"
            "打印通常正常，但少数老旧打印机会替换字体。要绝对保证 0 字体对象就装 gs 后重跑"
        )
    return {"outlined": outlined, "warnings": warnings}


def html_to_pdf(src: Path, out: Path, no_outline: bool = False) -> dict:
    """HTML -> PDF。weasyprint 不可用时抛 RuntimeError（由调用方降级）。"""
    ok, why = True, ""
    try:
        import render  # noqa: PLC0415  只为复用 weasy_available 的判断口径

        ok, why = render.weasy_available()
    except Exception as exc:  # noqa: BLE001
        ok, why = False, f"{type(exc).__name__}: {exc}"
    if not ok:
        raise RuntimeError(
            f"weasyprint 不可用（{why}）；HTML 转 PDF 走不了主链。"
            "改用 `a4 render --engine lite --pdf out.pdf`，不需要 GTK"
        )

    from weasyprint import HTML

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="a4pdf-"))
    tmp = tmp_dir / "raw.pdf"
    try:
        HTML(filename=str(src)).write_pdf(str(tmp))
        res = finalize(tmp, out, no_outline=no_outline)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description="HTML -> 可打印 PDF")
    ap.add_argument("src", help="HTML（或已生成的 PDF，此时只重做转曲）")
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--no-outline", action="store_true", help="不做文字转曲")
    args = ap.parse_args()

    a4env.prepare()
    src = Path(args.src)
    out = Path(args.out)
    if not src.is_file():
        print(json.dumps({
            "ok": False, "error": f"输入不存在：{src}",
            "hint": "a4 render --pdf 一步就能出 PDF；topdf 只用于单独重做转曲",
        }, ensure_ascii=False))
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)

    if src.suffix.lower() == ".pdf":
        # 输入已经是 PDF：只做转曲这一步（render --pdf 内部也是这么做的）
        res = finalize(src, out, no_outline=args.no_outline)
    else:
        try:
            res = html_to_pdf(src, out, no_outline=args.no_outline)
        except RuntimeError as exc:
            print(json.dumps({
                "ok": False, "error": str(exc),
                "hint": "降级链一步出片：a4 render <outline.md> -o out.html "
                        "--pdf out.pdf --engine lite",
            }, ensure_ascii=False))
            return 3

    print(json.dumps({
        "ok": True, "pdf": str(out),
        "outlined": res["outlined"],
        "bytes": out.stat().st_size,
        "warnings": res["warnings"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
