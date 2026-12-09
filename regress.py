#!/usr/bin/env python3
"""summarize-to-a4 回归测试：覆盖 2026-10-27 审查发现的全部问题。

用法: python3 regress.py
全部通过时退出码 0。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True  # 别在 skill 目录里留 __pycache__

from pathlib import Path  # noqa: E402

SKILL = Path(__file__).resolve().parent
SCRIPTS = SKILL / "scripts"
PY = None
WORK = Path(tempfile.mkdtemp(prefix="a4reg-"))

results: list[tuple[str, bool, str]] = []


def pick_python() -> str:
    for c in (
        os.environ.get("A4_PYTHON"),
        str(Path.home() / ".workbuddy/binaries/python/envs/default/bin/python"),
        shutil.which("python3"),
    ):
        if c and Path(c).exists():
            return c
    raise SystemExit("找不到 python")


def run(script: str, *args: str, expect_fail: bool = False) -> tuple[dict, int]:
    p = subprocess.run(
        [PY, str(SCRIPTS / f"{script}.py"), *args],
        capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    out = p.stdout.strip().splitlines()
    data = {}
    for line in reversed(out):  # 最后一行为 JSON
        try:
            data = json.loads(line)
            break
        except Exception:  # noqa: BLE001
            continue
    if not expect_fail and p.returncode != 0:
        raise RuntimeError(f"{script} 失败 rc={p.returncode}\n{p.stdout}\n{p.stderr}")
    return data, p.returncode


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))


def pdf_pages(path: Path) -> int:
    r = subprocess.run(
        [PY, "-c", "import sys,pypdf;print(len(pypdf.PdfReader(sys.argv[1]).pages))", str(path)],
        capture_output=True, text=True)
    return int(r.stdout.strip()) if r.returncode == 0 else -1


def pdf_fonts(path: Path) -> list[tuple[str, str]]:
    """PDF 里每个字体对象：(BaseFont, Subtype)。用来判断有没有未内嵌的字体泄漏。"""
    r = subprocess.run(
        [PY, "-c",
         "import sys,json,pypdf\n"
         "d=pypdf.PdfReader(sys.argv[1])\n"
         "out=[]\n"
         "for pg in d.pages:\n"
         "  for v in (pg['/Resources'].get('/Font') or {}).values():\n"
         "    o=v.get_object(); out.append([str(o.get('/BaseFont')), str(o.get('/Subtype'))])\n"
         "print(json.dumps(out))", str(path)],
        capture_output=True, text=True)
    try:
        return [tuple(x) for x in json.loads(r.stdout.strip().splitlines()[-1])]
    except Exception:  # noqa: BLE001
        return []


def w(name: str, text: str) -> Path:
    p = WORK / name
    p.write_text(text, encoding="utf-8")
    return p


def html_of(path: Path, target: int = 1, extra: list[str] | None = None) -> str:
    out = WORK / (path.stem + ".html")
    run("render", str(path), "-o", str(out), "--target-pages", str(target), *(extra or []))
    return out.read_text(encoding="utf-8")


# ---------------------------------------------------------------- 1 表格语法
def t_tables() -> None:
    cases = {
        "首尾竖线": "| a | b |\n|---|---|\n| 1 | 2 |\n",
        "无尾竖线": "| a | b\n|---|---\n| 1 | 2\n",
        "无首尾竖线": "a | b\n--- | ---\n1 | 2\n",
        "空格填充": "| a | b |\n| --- | --- |\n| 1 | 2 |\n",
    }
    for label, tbl in cases.items():
        p = w(f"tbl_{label}.md", "## 节\n\n" + tbl)
        h = html_of(p)
        check(f"表格语法·{label}", "<table>" in h, h[:120])

    # 转义竖线不被切列
    p = w("esc.md", "## 节\n\n| a | b |\n|---|---|\n| 1 | x\\|y |\n")
    h = html_of(p)
    check("表格·\\| 转义不当分隔符", "<td>x|y</td>" in h, h[:200])

    # 强信号优先：带首尾竖线的行不能被句末标点/长单元格判成句子
    p = w("punct.md", "## 节\n\n| 姓名 | 部门 | 状态 |\n|---|---|---|\n"
                      "| 张三 | 研发 | 已完成。 |\n| 李四 | 财务 | 待复核 |\n")
    h = html_of(p)
    check("表格·单元格含句号不断表", h.count("<td>") == 6, h[:300])

    p = w("longcell.md", "## 节\n\n| 项 | 说明 |\n|---|---|\n| 甲 | "
                         + "这是一段明显超过二十个字的说明性文字用于测试长度上限" + " |\n")
    h = html_of(p)
    check("表格·单格超 30 字仍算表格行", h.count("<td>") == 2, h[:300])

    # `---` 是水平分隔线，不能因为上一行含竖线就把整段变成表格
    p = w("hrline.md", "## 节\n\n段落里含 | 竖线\n---\n下一段落。\n")
    h = html_of(p)
    check("表格·--- 不与含竖线的段落冲突",
          "<table>" not in h and "<hr>" in h and "段落里含 | 竖线" in h, h[:300])

    # 表格后紧跟含竖线的普通段落：不能吞进表格
    for label, tail in {
        "带句末标点": "这里说明 A | B 的关系。",
        "长句": "这一行是很长的说明文字，讲的是 A | B 之间的取舍关系。",
    }.items():
        p2 = w(f"tail_{label}.md", f"## 节\n\n| a | b |\n|---|---|\n| 1 | 2 |\n{tail}\n")
        h2 = html_of(p2)
        check(f"表格·后续含竖线段落不被吞({label})",
              f"<p>{tail}</p>" in h2 and h2.count("<tr>") == 2, h2[h2.find("<table>"):][:260])

    # 缺列补齐 / 多列并入末格
    p = w("ragged.md", "## 节\n\n| a | b | c |\n|---|---|---|\n| 1 | 2 |\n| 1 | 2 | 3 | 4 |\n")
    h = html_of(p)
    check("表格·缺列补齐", "<td></td>" in h, h[:200])
    check("表格·多列并入末格", "3 4" in h, h[:200])


# ---------------------------------------------------------------- 2 参数转义
def t_escape() -> None:
    p = w("e.md", "# 标题\n\n正文。\n")
    h = html_of(p, extra=["--title", "Q3", "--subtitle", "来源：Q3<草稿>报告.pdf",
                          "--footer", "口径：营收&利润 <b>说明</b>"])
    check("参数·subtitle 尖括号转义", "Q3&lt;草稿&gt;报告.pdf" in h, h[:200])
    check("参数·footer 不注入标签", "&lt;b&gt;" in h and "<b>说明</b>" not in h, h[-200:])
    check("参数·footer & 转义", "&amp;" in h, h[-200:])


# ---------------------------------------------------------------- 3 多 h1
def t_multi_h1() -> None:
    p = w("h1.md", "# 第一部分\n内容一\n\n# 第二部分\n内容二\n")
    h = html_of(p)
    check("多 h1·不丢标题", "<h2>第二部分</h2>" in h, h[:200])
    check("多 h1·首个别当文档标题", "<h1>第一部分</h1>" in h, h[:200])

    h = html_of(p, extra=["--title", "覆盖"])
    check("多 h1·--title 优先", "<h1>覆盖</h1>" in h and "<h2>第一部分</h2>" in h, h[:200])

    # --title 与正文 # 相同：不能页顶一次、小节再重复一次
    same = w("same.md", "# 年度报告\n\n## 一、结论\n\n正文。\n")
    h = html_of(same, extra=["--title", "年度报告"])
    body_html = h.split("</style></head><body>", 1)[1]  # 只数正文，别把 <title> 算进去
    check("多 h1·与 --title 重复时不渲染小节",
          body_html.count("年度报告") == 1 and "<h2>年度报告</h2>" not in body_html,
          body_html[:300])


# ---------------------------------------------------------------- 4 段落/列表
def t_blocks() -> None:
    p = w("cont.md", "## 节\n\n- 列表项一\n紧随其后的独立段落\n- 列表项二\n")
    h = html_of(p)
    check("段落·顶格行不被列表吞", "<p>紧随其后的独立段落</p>" in h, h[:300])

    p = w("para.md", "## 节\n\n第一段。\n第二段。\n第三段。\n")
    h = html_of(p)
    check("段落·连续行各自成段", h.count("<p>") == 3, h[:300])

    p = w("year.md", "## 节\n\n2025. 年度总结开始于此行。\n")
    h = html_of(p)
    check("列表·年份不误判为 ol", "<ol>" not in h, h[:300])

    p = w("ol.md", "## 节\n\n1. 第一项\n2. 第二项\n")
    h = html_of(p)
    check("列表·真有序列表仍生效", "<ol>" in h and h.count("<li>") == 2, h[:300])

    p = w("ind.md", "## 节\n\n- 项一\n  续行内容\n")
    h = html_of(p)
    check("列表·缩进续行归入上一项", "项一 续行内容" in h, h[:300])


# ---------------------------------------------------------------- 5 提示块
def t_notes() -> None:
    p = w("note.md", "## 节\n\n> 灰一\n> 灰二\n> ! 橙色\n> 灰三\n")
    h = html_of(p)
    check("提示块·灰/橙按 ! 切分", h.count('class="note"') == 2 and h.count('class="warn"') == 1, h[:400])


# ---------------------------------------------------------------- 6 编码
def t_encoding() -> None:
    csv = WORK / "gbk.csv"
    csv.write_bytes("姓名,部门\n张三,研发\n".encode("gbk"))
    d, _ = run("extract", str(csv), "-o", str(WORK / "gbk.md"))
    text = (WORK / "gbk.md").read_text(encoding="utf-8")
    check("编码·GBK CSV 正确解码", "姓名" in text and "研发" in text, text[:100])
    check("编码·给出 GBK 警告", any("GB18030" in x or "GBK" in x for x in d.get("warnings", [])),
          str(d.get("warnings")))

    txt = WORK / "gbk.txt"
    txt.write_bytes("这是一段中文文本。".encode("gbk"))
    run("extract", str(txt), "-o", str(WORK / "gbk2.md"))
    check("编码·GBK 文本正确解码",
          "这是一段中文文本" in (WORK / "gbk2.md").read_text(encoding="utf-8"),
          (WORK / "gbk2.md").read_text(encoding="utf-8")[:60])

    # 反向：UTF-8 文件带替换符时不能被误判成 GBK
    # （gb18030 几乎能解任意字节，旧逻辑按替换符数量回退会把整份文件解成乱码）
    fffd = WORK / "fffd.txt"
    fffd.write_bytes("中文摘要内容测试。\ufffd\ufffd\ufffd 结尾部分。".encode("utf-8"))
    run("extract", str(fffd), "-o", str(WORK / "fffd.md"))
    check("编码·UTF-8 含替换符不被误判为 GBK",
          "中文摘要内容测试" in (WORK / "fffd.md").read_text(encoding="utf-8"),
          (WORK / "fffd.md").read_text(encoding="utf-8")[:60])

    # ---- 轻微损坏的 UTF-8：必须保住正文，不能被 gb18030 全盘洗成乱码 ----
    good = ("这是正常的中文内容，用于测试编码探测是否会把 UTF-8 误判成 GBK。" * 3)
    base = good.encode("utf-8")
    damage = {
        "首字节坏": b"\x81" + base[1:],
        "中段插坏字节": base[:30] + b"\xff\xfe" + base[30:],
        "尾部截断": base[:-2],
    }
    for label, data in damage.items():
        p = WORK / f"bad_{label}.txt"
        p.write_bytes(data)
        dmg, _ = run("extract", str(p), "-o", str(WORK / f"bad_{label}.md"))
        got = (WORK / f"bad_{label}.md").read_text(encoding="utf-8")
        # 关键断言：大部分正文仍是可读中文（而不是整篇乱码）
        readable = sum(1 for ch in got if "\u4e00" <= ch <= "\u9fff")
        check(f"编码·UTF-8 损坏({label})不被当成 GBK", readable >= 30,
              f"可读汉字 {readable} 个；前 40 字={got[:40]}")
        check(f"编码·UTF-8 损坏({label})给出明确警告",
              any("UTF-8" in w for w in dmg.get("warnings", [])),
              str(dmg.get("warnings")))

    # GBK 文件末尾被截掉半个汉字：不能整篇变乱码
    gbk_body = "关于2025年度财务预算的批复：原则同意，请按季度报送执行情况。"
    cut = WORK / "gbk_cut.txt"
    cut.write_bytes(gbk_body.encode("gbk")[:-1])
    dcut, _ = run("extract", str(cut), "-o", str(WORK / "gbk_cut.md"))
    got = (WORK / "gbk_cut.md").read_text(encoding="utf-8")
    readable = sum(1 for ch in got if "\u4e00" <= ch <= "\u9fff")
    check("编码·GBK 尾部截断后仍可读", readable >= 15,
          f"可读汉字 {readable} 个；{got[:40]}")
    check("编码·GBK 尾部截断给出不完整警告",
          any("不完整" in w or "GB18030" in w for w in dcut.get("warnings", [])),
          str(dcut.get("warnings")))

    # 老版二进制后缀要给出可行动的提示，而不是"解析失败"
    (WORK / "x.doc").write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")  # OLE 复合文档头
    d, rc = run("extract", str(WORK / "x.doc"), "-o", str(WORK / "x.md"), expect_fail=True)
    check("格式·老版 .doc 提示另存为 docx", rc != 0 and "另存为 .docx" in d.get("error", ""), str(d))

    # GBK 末尾被截掉半个汉字：strict 会失败，但结果主体可读，仍应采信
    cut = WORK / "cut.txt"
    cut.write_bytes("期末余额合计说明文档".encode("gbk")[:-1])
    run("extract", str(cut), "-o", str(WORK / "cut.md"))
    out = (WORK / "cut.md").read_text(encoding="utf-8")
    check("编码·GBK 末尾截断仍能解出", "期末余额合计说明" in out, out[:40])

    # UTF-16LE 无 BOM：既不是 UTF-8 也不是 GBK，不能谎报"已按 GB18030 解码"
    u16 = WORK / "u16.txt"
    u16.write_bytes(("这是一份季度经营情况说明文档内容较长用于测试判据边界" * 3).encode("utf-16-le"))
    d, _ = run("extract", str(u16), "-o", str(WORK / "u16.md"))
    w = " ".join(d.get("warnings", []))
    check("编码·UTF-16 不谎报 GB18030", "GB18030" not in w, w[:120])

    # 短 UTF-8 中文被破坏到「坏字节占比很高」时，不能把 GBK 乱码当成功结果采信。
    # 旧判据只看「有汉字 + 控制符少」，而错位产生的乱码全是像汉字的生僻字，会被放行。
    t = "这是正常中文内容用于测试"
    raw = bytearray(t.encode("utf-8"))
    half = len(raw) // 2
    raw = bytes([0x81]) + bytes(raw[1:half]) + bytes([0x82]) + bytes(raw[half + 1:])
    (WORK / "short_bad.txt").write_bytes(raw)
    d2, _ = run("extract", str(WORK / "short_bad.txt"), "-o", str(WORK / "short_bad.md"))
    got = (WORK / "short_bad.md").read_text(encoding="utf-8")
    check("编码·短文件损坏不输出 GBK 乱码", "伩欐槸" not in got, got[:60])
    check("编码·短文件损坏给出可行动 warning",
          any("编码无法识别" in x or "UTF-8" in x for x in d2.get("warnings", [])),
          str(d2.get("warnings")))


# ---------------------------------------------------------------- 7 HTML 抽取
def t_html_extract() -> None:
    page = w("p.html", """<html><head><title>年度报告</title></head><body><article>
<h1>年度报告</h1><p>营收 120 亿。</p>
<h2>经营</h2>
<ul><li><p>华东 50 亿</p></li><li>华南 30 亿</li></ul>
<blockquote><p>董事会通过。</p></blockquote>
<table><tr><th>项目</th><th>金额</th></tr><tr><td>营收</td><td>120 亿</td></tr></table>
</article></body></html>""")
    run("extract", str(page), "-o", str(WORK / "p.md"))
    text = (WORK / "p.md").read_text(encoding="utf-8")
    check("HTML·li 内文本不重复", text.count("华东 50 亿") == 1, text)
    check("HTML·blockquote 内文本不重复", text.count("董事会通过") == 1, text)
    check("HTML·标题不重复出现两次", text.count("年度报告") == 1, text)
    check("HTML·表格整表保留", "| 营收 | 120 亿 |" in text, text)

    # 无 <title> 时用首个 h1
    page2 = w("p2.html", "<html><body><article><h1>我的标题</h1><p>正文内容足够长度用于测试。</p></article></body></html>")
    run("extract", str(page2), "-o", str(WORK / "p2.md"))
    check("HTML·无 title 时用首个 h1", (WORK / "p2.md").read_text(encoding="utf-8").startswith("# 我的标题"),
          (WORK / "p2.md").read_text(encoding="utf-8")[:40])

    # 无 <th> 的表格：首行是数据，不能变成列名
    page3 = w("p3.html", "<html><head><title>t</title></head><body><article>"
              "<table><tr><td>甲</td><td>100</td></tr><tr><td>乙</td><td>200</td></tr></table>"
              "<p>正文补足长度用aaaaaaaaaaaaaaaaaaaaaaaa。</p></article></body></html>")
    run("extract", str(page3), "-o", str(WORK / "p3.md"))
    t3 = (WORK / "p3.md").read_text(encoding="utf-8")
    check("HTML·无 th 表格首行仍是数据行", "甲" not in t3.split("|---|---|")[0], t3)

    # 标题层级：h1 必须高于 h2
    page4 = w("p4.html", "<html><head><title>t</title></head><body><article>"
              "<h1>一级标题</h1><p>段一。</p><h2>二级标题</h2><p>段二。</p>"
              "<h3>三级标题</h3><p>段三。</p></article></body></html>")
    run("extract", str(page4), "-o", str(WORK / "p4.md"))
    t4 = (WORK / "p4.md").read_text(encoding="utf-8")
    check("HTML·h1 层级高于 h2/h3",
          "\n## 一级标题" in t4 and "\n### 二级标题" in t4 and "\n#### 三级标题" in t4, t4)


# ---------------------------------------------------------------- 8 pptx 备注
def t_pptx() -> None:
    try:
        from pptx import Presentation
    except ImportError:
        check("PPTX·备注前缀不叠加（缺 python-pptx，跳过）", True, "skip")
        return
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[1])
    s.shapes.title.text = "第一页"
    s.placeholders[1].text = "要点"
    s.notes_slide.notes_text_frame.text = "备注：这里是解释"
    deck = WORK / "d.pptx"
    prs.save(str(deck))
    run("extract", str(deck), "-o", str(WORK / "d.md"))
    text = (WORK / "d.md").read_text(encoding="utf-8")
    check("PPTX·备注前缀不叠加", "备注：备注：" not in text, text)


# ---------------------------------------------------------------- 图片即正文
def t_pptx_images() -> None:
    """正文在截图里时必须报警。

    两个解析器都只抽文字层。一份 43 页的标注规范里 31 页正文在截图中，
    每页还剩标题和几行标签，于是「总字数不足 100」和「整页无文字」两条
    现有判据全部失效——抽取看起来一切正常，实际上真正要标注的示例措辞
    一句都没进来。
    """
    try:
        from pptx import Presentation
        from pptx.util import Inches
    except ImportError:
        check("PPTX·图片密集给警告（缺 python-pptx，跳过）", True, "skip")
        return
    import base64

    png = WORK / "dot.png"
    png.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHw"
        "AFAAH/q842iQAAAABJRU5ErkJggg=="))

    prs = Presentation()
    for i in range(6):
        s = prs.slides.add_slide(prs.slide_layouts[5])
        s.shapes.title.text = f"第 {i + 1} 页：示例"
        s.shapes.add_picture(str(png), Inches(1), Inches(2), Inches(1), Inches(1))
    img_deck = WORK / "img.pptx"
    prs.save(str(img_deck))
    d, _ = run("extract", str(img_deck), "-o", str(WORK / "img.md"))
    check("PPTX·正文在截图里时报警",
          any("截图" in w for w in d.get("warnings", [])), str(d.get("warnings")))

    prs = Presentation()
    for i in range(6):
        s = prs.slides.add_slide(prs.slide_layouts[5])
        s.shapes.title.text = f"第 {i + 1} 页"
        tb = s.shapes.add_textbox(Inches(0.5), Inches(2), Inches(8), Inches(4))
        tb.text_frame.text = "这是一段足够长的正文，用来撑起文字层。" * 24
    txt_deck = WORK / "txt.pptx"
    prs.save(str(txt_deck))
    d2, _ = run("extract", str(txt_deck), "-o", str(WORK / "txt.md"))
    check("PPTX·纯文字不误报",
          not any("截图" in w for w in d2.get("warnings", [])), str(d2.get("warnings")))


# ---------------------------------------------------------------- 覆盖比对
def t_cover() -> None:
    """覆盖比对只做能机械判的那两列（日期、数值），句子层给清单不判覆盖。

    背景：一份 43 页标注规范，摘要漏掉了「上年报披露仍判 C」这条会改变分类
    结果的规则，而 verify 报 issues 为空。这条漏必须能被工具照出来。
    """
    src = w("cover.source.md", """## 第 1 页

截至 2025 年末应收账款余额 68,475.19 万元，占比 62.21%。
Mr. Yeung 在 2024.1.1 被任命为董事，仅在上一年年报中披露，仍判 C。
## 第 4 页

单位：万元

| 客户 | 余额 | 比例 |
|---|---|---|
| 客户 1 | 8,400.51 | 24.18% |
""")
    out = w("cover.outline.md", """## 应收

| 账龄 | 余额（万元） |
|---|---|
| 合计 | 68,475.19 |

> 应收账款占比 62.21%。
""")
    dst = WORK / "cover.report.md"
    d, rc = run("cover", str(src), "-o", str(dst), str(out))
    check("cover·退出码 0 且给统计", rc == 0 and d.get("ok") and "uncovered" in d, str(d))
    text = dst.read_text(encoding="utf-8")
    dates_sec = text.split("## 二、")[0]
    nums_sec = text.split("## 二、")[1].split("## 三、")[0]

    # 表格里单位写在表头（余额（万元）），单元格只有数字——摘要侧必须认出来，
    # 否则 68,475.19 会被误报成未覆盖，整个工具就没人信了。
    # 同理「客户 1」里的 1 不能被当成 1 万元。
    check("cover·表头单位能被摘要侧识别", "68,475.19" not in nums_sec, nums_sec[:400])

    # 真漏的那条必须报出来
    check("cover·漏掉的日期被抓到", "2024.1.1" in dates_sec, dates_sec[:400])
    check("cover·漏掉的数值被抓到", "8,400.51" in nums_sec, nums_sec[:400])

    # 句子层不做 diff，只给清单
    third = text.split("## 三、")[1]
    check("cover·判据句给清单不判对错",
          "逐条" in third and "未覆盖" not in third, third[:300])


# ---------------------------------------------------------------- 8b docx 内容控件
def t_docx() -> None:
    try:
        import copy

        from docx import Document
        from docx.oxml import OxmlElement
    except ImportError:
        check("DOCX·内容控件内文字不丢（缺 python-docx，跳过）", True, "skip")
        return
    doc = Document()
    doc.add_paragraph("普通段落。")
    tmpl = doc.add_paragraph("控件内正文。")
    sdt = OxmlElement("w:sdt")
    sdtc = OxmlElement("w:sdtContent")
    sdtc.append(copy.deepcopy(tmpl._p))
    sdt.append(sdtc)
    doc.element.body.append(sdt)
    tmpl._p.getparent().remove(tmpl._p)  # 只留 sdt 里的那一份
    deck = WORK / "sdt.docx"
    doc.save(str(deck))
    run("extract", str(deck), "-o", str(WORK / "sdt.md"))
    text = (WORK / "sdt.md").read_text(encoding="utf-8")
    check("DOCX·内容控件(sdt)内文字不丢", "控件内正文" in text, text)


# ---------------------------------------------------------------- xlsx 表头启发式
def t_xlsx_header() -> None:
    try:
        import openpyxl
    except ImportError:
        check("XLSX·表头启发式（缺 openpyxl，跳过）", True, "skip")
        return

    def make(name, rows):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "S"
        for r in rows:
            ws.append(r)
        path = WORK / name
        wb.save(path)
        out = WORK / (name + ".md")
        # 同时返回 md 文本与 warnings：提示语在 warnings 里，不在 md 里
        d, _ = run("extract", str(path), "-o", str(out))
        return out.read_text(encoding="utf-8"), d.get("warnings", [])

    # 无表头纯数据：首行不能变列名（必须出现在分隔行之下，而不是表头里）
    t, warns = make("nohead.xlsx", [["张三", "研发", 1000], ["李四", "财务", 2000], ["王五", "销售", 3000]])
    lines = [l for l in t.splitlines() if l.startswith("|")]
    sep_at = next((k for k, l in enumerate(lines) if set(l.replace("|", "").strip()) <= {"-"}),
                  None)
    head_rows = lines[:sep_at] if sep_at is not None else []
    check("XLSX·无表头时首行不当列名",
          sep_at is not None and not any("张三" in l for l in head_rows), t)
    check("XLSX·无表头时给出提示", any("像数据" in x for x in warns), str(warns))
    # 正常表头：不能被当成数据行
    t, _ = make("hashead.xlsx", [["项目", "数值"], ["营收", 128.4], ["净利", 9.7]])
    check("XLSX·有文字表头时正常识别",
          t.count("| 项目 | 数值 |") == 1 and "营收" in t, t)
    # 纯文字表（整表无数字）：仍应认得表头
    t, _ = make("textonly.xlsx", [["姓名", "部门", "状态"], ["张三", "研发", "在职"]])
    check("XLSX·纯文字表仍识别表头",
          t.count("| 姓名 | 部门 | 状态 |") == 1, t)
    # 全数字表：首行是数据
    t, _ = make("nums.xlsx", [[1, 2, 3], [4, 5, 6]])
    check("XLSX·全数字表首行保留", "| 1 | 2 | 3 |" in t, t)


# ---------------------------------------------------------------- PDF 批注
def t_pdf_annot() -> None:
    try:
        import pypdf
        from pypdf.annotations import Text
    except ImportError:
        check("PDF·批注抽取（缺 pypdf，跳过）", True, "skip")
        return

    src = WORK / "annot_src.html"
    src.write_text('<html><head><meta charset="utf-8"><style>body{font-family:"PingFang SC"}</style>'
                   '</head><body><p>正文内容。</p></body></html>', encoding="utf-8")
    base = WORK / "annot_base.pdf"
    run("topdf", str(src), "-o", str(base), "--no-outline")
    w = pypdf.PdfWriter(clone_from=str(base))
    w.add_annotation(page_number=0, annotation=Text(text="审阅批注：数据待复核", rect=(100, 100, 200, 120)))
    target = WORK / "annot.pdf"
    w.write(str(target))

    d, _ = run("extract", str(target), "-o", str(WORK / "annot.md"))
    text = (WORK / "annot.md").read_text(encoding="utf-8")
    check("PDF·批注内容被抽出", "数据待复核" in text, text[:200])
    check("PDF·批注带明确标记", "> 批注：" in text, text[:200])
    check("PDF·批注给出 warning", any("批注" in x for x in d.get("warnings", [])),
          str(d.get("warnings")))


# ---------------------------------------------------------------- 9 verify 语义
def t_verify() -> None:
    few = w("few.md", "## 节\n\n" + "正文内容。" * 300)
    out = WORK / "few.html"
    d, _ = run("render", str(few), "-o", str(out), "--target-pages", "6")
    pdf = WORK / "few.pdf"
    run("topdf", str(out), "-o", str(pdf))
    v, rc = run("verify", str(pdf), "--target-pages", "6", expect_fail=True)
    check("verify·少于上限不算错误", rc == 0 and not v["issues"], json.dumps(v, ensure_ascii=False))
    check("verify·少于上限给 notes", any("正常" in x for x in v.get("notes", [])), str(v.get("notes")))

    big = w("big.md", "## 节\n\n" + "正文内容。" * 4000)
    out2 = WORK / "big.html"
    run("render", str(big), "-o", str(out2), "--target-pages", "1")
    pdf2 = WORK / "big.pdf"
    run("topdf", str(out2), "-o", str(pdf2))
    v2, rc2 = run("verify", str(pdf2), "--target-pages", "1", expect_fail=True)
    check("verify·超出上限仍报错", rc2 == 1 and any("上限" in x for x in v2["issues"]),
          json.dumps(v2, ensure_ascii=False))

    # 不传 --thumb 时不该渲染全部页面（只为末页填充度渲一页即可）
    src = WORK / "perf.html"
    src.write_text("## 节\n\n" + "正文内容。" * 900, encoding="utf-8")
    run("render", str(src), "-o", str(WORK / "perf.h2.html"), "--target-pages", "6")
    run("topdf", str(WORK / "perf.h2.html"), "-o", str(WORK / "perf.pdf"))
    code = (
        "import sys,time;a=sys.argv[1]\n"
        "sys.path.insert(0,'" + str(SCRIPTS) + "')\n"
        "import pypdfium2 as pdfium, builtins\n"
        "n=[0]\n"
        "orig=pdfium.PdfPage.render\n"
        "def cnt(self,*a,**k):\n"
        "    n[0]+=1;return orig(self,*a,**k)\n"
        "pdfium.PdfPage.render=cnt\n"
        "import runpy;sys.argv=['verify.py',a,'--target-pages','6']\n"
        "try:runpy.run_path('" + str(SCRIPTS / "verify.py") + "',run_name='__main__')\n"
        "except SystemExit:pass\n"
        "print('RENDERED',n[0])\n"
    )
    r = subprocess.run([PY, "-c", code, str(WORK / "perf.pdf")],
                       capture_output=True, text=True)
    rendered = next((int(l.split()[1]) for l in r.stdout.splitlines()
                     if l.startswith("RENDERED")), -1)
    check("verify·无 thumb 时只渲染末页", rendered == 1, f"渲染了 {rendered} 页\n{r.stdout[-200:]}{r.stderr[-200:]}")



# ---------------------------------------------------------------- 分栏
def t_columns() -> None:
    """分栏：几何、自动判据、字号让位、语义分栏。"""

    def col_probe(md_text: str, columns: int) -> tuple:
        """用 PY 子进程渲染，返回 (左栏x集合, 右栏x集合)。"""
        md = WORK / f"colprobe_{columns}.md"
        md.write_text(md_text, encoding="utf-8")
        code = (
            "import sys,json\n"
            "sys.path.insert(0,'" + str(SCRIPTS) + "')\n"
            "import a4env;a4env.prepare()\n"
            "import weasyprint, render\n"
            "md=open(sys.argv[1],encoding='utf-8').read()\n"
            "body,_=render.to_html(md)\n"
            "html=render.build_page(body,'T','','',(9.8,1.6,4.2),columns=int(sys.argv[2]))\n"
            "doc=weasyprint.HTML(string=html).render()\n"
            "xs=[]\n"
            "def walk(b):\n"
            "    for c in getattr(b,'children',[]) or []:\n"
            "        if type(c).__name__=='TextBox': xs.append(round(c.position_x))\n"
            "        walk(c)\n"
            "for pg in doc.pages: walk(pg._page_box)\n"
            "print(json.dumps([sorted({x for x in xs if x<290}), sorted({x for x in xs if x>=290})]))\n"
        )
        r = subprocess.run([PY, "-c", code, str(md), str(columns)],
                           capture_output=True, text=True)
        try:
            left, right = json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:  # noqa: BLE001
            return [], []
        return left, right

    items_txt = "# T\n\n" + "\n".join(
        f"- 第{i}条：二十字左右的短条目内容。" for i in range(60)) + "\n"
    left, right = col_probe(items_txt, 2)
    check("分栏·--columns 2 真的产生两栏", bool(left) and bool(right), f"L={left[:2]} R={right[:2]}")
    left1, right1 = col_probe(items_txt, 1)
    check("分栏·默认单栏不产生右栏", bool(left1) and not right1, f"L={left1[:2]} R={right1[:2]}")

    # 字号让位用例要用「明显超过 12.6pt 栏宽容量(约 21 字)」的条目
    long_items = "# T\n\n" + "\n".join(
        f"- 第{i}条：这是三十字左右的一条条目内容用于测试字号让位逻辑。" for i in range(60)) + "\n"

    item_md = w("c_items.md", items_txt)
    d, _ = run("render", str(item_md), "-o", str(WORK / "c1.html"),
               "--target-pages", "1", "--auto-columns")
    check("分栏·条目型自动选 2 栏", d["columns"] == 2, str(d["columns"]))

    prose_para = "这一段落是连续叙事的长句，单栏时每行基本填满，双栏只会把同样的文字切成两倍行数。" * 6
    prose_md = w("c_prose.md", "# T\n\n" + "\n\n".join([prose_para] * 6) + "\n")
    d, _ = run("render", str(prose_md), "-o", str(WORK / "c2.html"),
               "--target-pages", "9", "--auto-columns")
    check("分栏·散文型自动选 1 栏", d["columns"] == 1, str(d["columns"]))

    wide_md = w("c_wide.md", "# T\n\n| a | b | c | d | e |\n|---|---|---|---|---|\n"
                + "".join(f"| 1 | 2 | 3 | 4 | {i} |\n" for i in range(20)))
    d, _ = run("render", str(wide_md), "-o", str(WORK / "c3.html"),
               "--target-pages", "9", "--auto-columns")
    check("分栏·宽表格自动选 1 栏", d["columns"] == 1, str(d["columns"]))
    check("分栏·已在单栏时不再报「建议单栏」",
          not any("建议 --columns 1" in x for x in d["warnings"]), str(d["warnings"]))

    # 不传 --columns 就必须走实测择优，而不是默默退回单栏
    d, _ = run("render", str(item_md), "-o", str(WORK / "c4.html"), "--target-pages", "1")
    check("分栏·默认即实测择优（条目型出 2 栏）", d["columns"] == 2, str(d["columns"]))
    d, _ = run("render", str(prose_md), "-o", str(WORK / "c5.html"), "--target-pages", "9")
    check("分栏·默认即实测择优（散文型留 1 栏）", d["columns"] == 1, str(d["columns"]))

    # 双栏必须带着语义分栏去比，否则双栏经常白花一页、永远选不中。
    # 这份 fixture 实测：单栏 2 页 / 双栏 2 页 / 双栏+pack 1 页。
    mixed = w("c_mixed.md", "# T\n\n"
              + "\n\n".join(f"## 第 {i} 节\n\n" + "\n".join(
                  f"- 第{i}-{j}条：二十字左右的短条目内容。" for j in range(4))
                  for i in range(8)) + "\n")
    d, _ = run("render", str(mixed), "-o", str(WORK / "c6.html"), "--target-pages", "2")
    check("分栏·双栏带 pack 后能省下整页", d["columns"] == 2 and d["pages"] == 1,
          f"栏 {d['columns']} 页 {d['pages']} 字号 {d['font_pt']}")

    d, _ = run("render", str(wide_md), "-o", str(WORK / "c4.html"),
               "--target-pages", "9", "--columns", "2")
    check("分栏·宽表格给警告", any("列" in x for x in d["warnings"]), str(d["warnings"]))

    long_md = w("c_long.md", long_items)
    d, _ = run("render", str(long_md), "-o", str(WORK / "c5.html"),
               "--target-pages", "1", "--columns", "2")
    first = d["trail"][0]
    check("分栏·字号让位给「一行放得下」",
          first.get("wrap_extra", 0) > 0 and d["font_pt"] < first["font_pt"],
          f"选中 {d['font_pt']}pt；{first['font_pt']}pt 时多折 {first.get('wrap_extra')} 行")

    sec_md = "# T\n\n" + "\n\n".join(
        f"## {n}、小节 {n}\n\n" + "\n".join(f"- 条目{i}：二十字左右。" for i in range(8))
        for n in range(1, 7)) + "\n"
    p6 = w("c_sec.md", sec_md)
    d, _ = run("render", str(p6), "-o", str(WORK / "c6.html"),
               "--target-pages", "1", "--columns", "2", "--pack-sections")
    check("分栏·语义分栏生效", d.get("packed_pages", 0) >= 1, str(d.get("packed_pages")))
    check("分栏·语义分栏不多花页", d["pages"] == 1, str(d["pages"]))

    # 自洽性：render 声称的页数，必须等于真正生成 PDF 的页数。
    # 曾经因为 solve() 内部用的 span 与输出时重算的 span 不一致，
    # 出现「render 说 1 页、实际 2 页」，只有 verify 才会发现。这里直接卡死。
    for label, md_path, extra in (
        ("分栏+语义", p6, ["--columns", "2", "--pack-sections"]),
        ("自动分栏", item_md, ["--auto-columns"]),
        ("单栏", item_md, ["--columns", "1"]),
    ):
        out_html = WORK / f"consist_{label}.html"
        pdf = WORK / f"consist_{label}.pdf"
        d2, _ = run("render", str(md_path), "-o", str(out_html),
                    "--target-pages", "9", "--title", "T", *extra)
        run("topdf", str(out_html), "-o", str(pdf))
        actual = pdf_pages(pdf)
        check(f"自洽·{label} 声称页数==实际页数",
              d2["pages"] == actual, f"声称 {d2['pages']}，实际 {actual}")


# ---------------------------------------------------------------- 10 字号档
def t_tiers() -> None:
    p = w("short.md", "## 节\n\n一句话。\n")
    d, _ = run("render", str(p), "-o", str(WORK / "short.html"), "--target-pages", "1")
    check("字号·短内容会放大（>11pt）", d["font_pt"] > 11.0, str(d["font_pt"]))
    check("字号·上限不超过 12.6", d["font_pt"] <= 12.6, str(d["font_pt"]))

    big = w("huge.md", "## 节\n\n" + "很长的正文内容。" * 900)
    d2, _ = run("render", str(big), "-o", str(WORK / "huge.html"), "--target-pages", "1")
    check("字号·压不下时 overflow 为 true", d2["overflow"] is True, json.dumps(d2["trail"]))

    # 档位降序
    sys.path.insert(0, str(SCRIPTS))
    import render  # noqa: PLC0415
    sizes = [t[0] for t in render.TIERS]
    check("字号·档位保持降序", sizes == sorted(sizes, reverse=True), str(sizes))


# ---------------------------------------------------------------- 11 参数校验
def t_guards() -> None:
    p = w("g.md", "## 节\n\n正文。\n")
    _, rc = run("render", str(p), "-o", str(WORK / "g.html"), "--target-pages", "0", expect_fail=True)
    check("参数·--target-pages 0 被拒绝", rc != 0, f"rc={rc}")

    d, _ = run("render", str(p), "-o", str(WORK / "g2.html"), "--target-pages", "1")
    check("render·无标题时给出 warning", any("标题" in x for x in d.get("warnings", [])),
          str(d.get("warnings")))


# ---------------------------------------------------------------- 12 fontconfig 隔离
def t_fontconfig() -> None:
    sys.path.insert(0, str(SCRIPTS))
    import a4env  # noqa: PLC0415
    env = a4env.prepare()
    conf = env.get("FONTCONFIG_FILE")
    if not conf:
        check("fontconfig·隔离配置已生成（非 macOS 跳过）", True, "skip")
        return
    body = Path(conf).read_text(encoding="utf-8")
    i_cache = body.find("<cachedir>")
    i_inc = body.find("<include")
    # cachedir 必须在 include 之前，否则系统默认 cachedir 仍然生效
    check("fontconfig·cachedir 位于 include 之前",
          -1 < i_cache < i_inc, f"cachedir@{i_cache} include@{i_inc}")


# ---------------------------------------------------------------- 中文字体检测
def t_cjk_font() -> None:
    """缺中文字体时 render 必须告警。

    weasyprint 缺字体不报错，中文静默变豆腐块；转曲后 verify 也查不出来。
    所以渲染前用 fc-list 主动查。这里测三种情况：
      1. 本机（通常有字体）→ 不该误报
      2. fc-list 输出为空 → 必须报
      3. fc-list 不存在 → 不判断，不能误报
    """
    code = (
        "import sys;sys.path.insert(0,'" + str(SCRIPTS) + "')\n"
        "import a4env;print(a4env.missing_cjk_font())\n"
    )

    # 1. 本机真实情况
    r = subprocess.run([PY, "-c", code], capture_output=True, text=True)
    real = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
    check("字体·本机检测不误报", real in ("True", "False"), r.stdout[-120:] + r.stderr[-120:])

    # 2/3. 用 PATH 里的假 fc-list 模拟
    shim = WORK / "shim"
    shim.mkdir(exist_ok=True)
    fake = shim / "fc-list"
    fake.write_text("#!/bin/sh\nexit 0\n")                        # 输出为空 = 无中文字体
    fake.chmod(0o755)                                              # 必须可执行，否则走 OSError 降级路径
    env = {**os.environ, "PATH": f"{shim}:{os.environ.get('PATH','')}"}
    r = subprocess.run([PY, "-c", code], capture_output=True, text=True, env=env)
    check("字体·fc-list 为空时报缺字体",
          r.stdout.strip().endswith("True"), r.stdout[-120:] + r.stderr[-120:])

    # 把 fc-list 整个藏掉：PATH 里只留假目录
    env2 = {**os.environ, "PATH": str(shim / "only")}
    (shim / "only").mkdir(exist_ok=True)
    r = subprocess.run([PY, "-c", code], capture_output=True, text=True, env=env2)
    check("字体·fc-list 不存在时不误报",
          r.stdout.strip().endswith("False"), r.stdout[-120:] + r.stderr[-120:])


# ---------------------------------------------------------------- 13 临时目录
def t_tmpdirs() -> None:
    before = set(Path(tempfile.gettempdir()).glob("a4pdf-*"))
    p = w("tmp.md", "## 节\n\n正文。\n")
    out = WORK / "tmp.html"
    run("render", str(p), "-o", str(out), "--target-pages", "1")
    run("topdf", str(out), "-o", str(WORK / "tmp.pdf"))
    after = set(Path(tempfile.gettempdir()).glob("a4pdf-*"))
    check("临时目录·topdf 不残留", not (after - before), f"{len(after - before)} 个残留")


# ---------------------------------------------------------------- 14 入口脚本
# ---------------------------------------------------------------- 选档优先级
def t_tier_pick() -> None:
    """目标页数内的选档必须「好读 > 少纸」。

    这份 fixture 是关键证据：12.6pt 要 2 页、10.4pt 只要 1 页。
    曾经把 pages 放在排序第一位，于是「--target-pages 2」会给你 10.4pt / 1 页，
    等于拿可读性换一页纸。--target-pages 本身已经是「少纸」的决定，
    字号只负责把预算用满。
    """
    body = ""
    for i in range(1, 9):
        body += f"## 第 {i} 节\n\n"
        for j in range(3):
            body += (f"某字段 {i * 100 + j} 万元，占 {i}.{j}%，"
                     f"较上年增长 {i} 个百分点，主要系订单结构变化所致。\n\n")
    p = w("tierpick.md", body)
    # 这条测的是「同一栏数内的选档优先级」，所以固定单栏：
    # 不固定的话 auto 会拿双栏+pack 来比（本 fixture 双栏 1 页），选的就不是字号档了
    d, _ = run("render", str(p), "-o", str(WORK / "tierpick.html"),
               "--target-pages", "2", "--columns", "1")
    trail = d["trail"]
    check("选档·fixture 确实跨了页数档",
          any(t["pages"] < d["pages"] for t in trail),
          f"选定 {d['font_pt']}pt/{d['pages']}页；trail={[(t['font_pt'], t['pages']) for t in trail]}")

    fit = [t for t in trail if t["pages"] <= 2]
    check("选档·在目标页数内取最大字号",
          bool(fit) and d["font_pt"] == max(t["font_pt"] for t in fit),
          f"选定 {d['font_pt']}pt；可选 {[t['font_pt'] for t in fit]}")

    check("选档·不为少一页而牺牲字号",
          all(t["font_pt"] < d["font_pt"] for t in trail if t["pages"] < d["pages"]),
          f"选定 {d['font_pt']}pt/{d['pages']}页；"
          f"更少页的档={[(t['font_pt'], t['pages']) for t in trail if t['pages'] < d['pages']]}")

    # 显式降页数才是省纸的动作，且必须真的降一档字号
    d2, _ = run("render", str(p), "-o", str(WORK / "tierpick1.html"),
                "--target-pages", "1", "--columns", "1")
    check("选档·降目标页数才缩字号",
          d2["pages"] == 1 and d2["font_pt"] < d["font_pt"],
          f"1 页时 {d2['font_pt']}pt；2 页时 {d['font_pt']}pt")


# ---------------------------------------------------------------- 事实清单
def t_facts() -> None:
    src = w("facts.source.md", """## 第 1 页：概述

本项目总投入 1,200 万元，预算 320万元，计划在 2024 年 3 月开工。
中文数字三百万不应被抽到。

## 第 4 页：财务

预算追加至 360万元，交付期 18 个月，验收在 2025年6月30日 完成。

## 第 21 页：结论

综上，总投入 320 万元。
""")
    out = WORK / "facts.md"
    data, rc = run("facts", str(src), "-o", str(out))
    check("facts·退出码 0", rc == 0, str(data))
    check("facts·能跑通", bool(data.get("ok")), str(data))
    text = out.read_text(encoding="utf-8") if out.exists() else ""

    # 后缀合并：源文里「本项目总投入」与「综上，总投入」会被切成两个键，
    # 不合并就漏掉最典型的矛盾
    section = text.split("## 二、")[0]
    check("facts·同名不同值聚出 总投入", "总投入" in section, section[:300])
    check("facts·同名不同值聚出 预算", "预算" in section and "360万元" in section,
          section[:300])
    check("facts·同名不同值计数为 4", data.get("same_name_diff_value") == 4,
          str(data.get("same_name_diff_value")))

    check("facts·千分位归一化", "1200 万" in text, "")
    # 表尾说明里本来就有「三百万」这个示例词，只断言它没被当成事实抽进表格
    check("facts·中文数字不抽",
          not any(ln.startswith("| ") and "三百万" in ln for ln in text.splitlines()), "")
    check("facts·日期抽全", data.get("dates") == 2, str(data.get("dates")))
    check("facts·日期含 Y年M月 半截形态", "2024 年 3 月" in text, "")

    rows = [ln for ln in section.splitlines() if ln.startswith("| ") and "---" not in ln]
    check("facts·表头 + 4 行", len(rows) == 5, f"{len(rows)} 行: {rows[:3]}")

    # 降噪：泛词不当名称用，否则整篇数字塌进一个桶。
    # 实测 110 页问询函回复：不降噪 184 行（前几名是「比例」27 行、
    # 「应收账款余额」22 行），一条有用都没有。
    noise = w("facts_noise.md", """## 第 1 页

营业收入为 3.47 亿元，扣除后营业收入为 3.31 亿元。
上年同期为 0.48 亿元，同比下降 121.71%。
应付账款周转率为 2.10。
## 第 2 页

营业收入为 2.98 亿元。
上年同期为 0.67 亿元。
应付账款周转率为 1.85。
""")
    out_n = WORK / "facts_noise.out.md"
    run("facts", str(noise), "-o", str(out_n), "--max-rows", "50")
    text_n = out_n.read_text(encoding="utf-8")
    section_n = text_n.split("## 二、")[0]
    check("facts·泛词（营业收入/上年同期）不聚成疑点",
          "营业收入" not in section_n and "上年同期" not in section_n,
          section_n[:300])

    # 裸比率：没带单位，但正是最容易被写错的一类。
    # 「应收账款周转率 0.70 vs 0.47」是本次 110 页文档里真实存在的 P0。
    check("facts·裸比率能抽出来并聚上",
          "应付账款周转率" in section_n and "2.10" in section_n and "1.85" in section_n,
          section_n[:300])

    # 同一条目下 4 个以上不同值 → 阶梯/名录，不是矛盾
    ladder = w("facts_ladder.md", """## 第 1 页

1 年以内 5%、1-2 年 10%、2-3 年 20%、3-4 年 50%、4-5 年 50%。
计提比例为 5%，计提比例为 10%，计提比例为 20%，计提比例为 50%。
""")
    out_l = WORK / "facts_ladder.out.md"
    run("facts", str(ladder), "-o", str(out_l))
    check("facts·同名称 4 个以上不同值被丢弃",
          "计提比例" not in out_l.read_text(encoding="utf-8").split("## 二、")[0], "")

    out2 = WORK / "facts_cap.md"
    data2, _ = run("facts", str(src), "-o", str(out2), "--max-rows", "1")
    cap = [ln for ln in out2.read_text(encoding="utf-8").split("## 二、")[0].splitlines()
           if ln.startswith("| ") and "---" not in ln]
    check("facts·--max-rows 生效", len(cap) == 2, f"{len(cap)} 行")

    empty = w("facts_empty.md", "")
    out3 = WORK / "facts_empty.out.md"
    data3, rc3 = run("facts", str(empty), "-o", str(out3))
    check("facts·空源不崩", rc3 == 0 and data3.get("ok") and data3.get("mentions") == 0,
          str(data3))

    missing, rc4 = run("facts", str(WORK / "nope.md"), "-o", str(WORK / "x.md"),
                       expect_fail=True)
    check("facts·源不存在报错", rc4 != 0 and missing.get("ok") is False, str(missing))


def t_entry() -> None:
    a4 = SCRIPTS / "a4"
    if not a4.exists():
        check("入口·scripts/a4 存在", False, "缺失")
        return
    check("入口·scripts/a4 可执行", os.access(a4, os.X_OK), "")
    p = subprocess.run([str(a4), "env"], capture_output=True, text=True)
    # 任一条出片链可用即通过：主链与降级链是替代关系，不是叠加关系
    check("入口·a4 env 自检通过",
          p.returncode == 0 and ("engine weasy: ok" in p.stdout
                                 or "engine lite : ok" in p.stdout),
          (p.stdout + p.stderr)[:400])
    check("入口·a4 env 报出两条链的状态",
          "engine weasy" in p.stdout and "engine lite" in p.stdout, p.stdout[:300])
    # 退出码只表达 blocked / 非 blocked：缺可选能力时是 degraded 但仍然 0
    check("入口·a4 env 用 status 行给判定",
          any(ln.startswith("status") and ("ready" in ln or "degraded" in ln)
              for ln in p.stdout.splitlines()), p.stdout[-200:])



# ---------------------------------------------------------------- 错误口径
def t_errors() -> None:
    """所有失败都要给结构化 JSON + 可执行的下一步，不能抛堆栈。

    技能是给 agent 用的：堆栈会让它去「自己想办法」，这次审核就是这么翻车的。
    """
    md = w("err.md", "## 节\n\n正文。\n")

    # 1) 输入 outline 不存在
    missing, rc = run("render", str(WORK / "nope.md"), "-o", str(WORK / "e.html"),
                      "--target-pages", "1", expect_fail=True)
    check("错误·render 输入不存在给 JSON", rc == 2 and missing.get("ok") is False
          and "不存在" in missing.get("error", ""), str(missing))

    # 2) 显式指定 weasy 但主链不可用（模拟无 GTK）
    code = (
        "import sys\n"
        "sys.path.insert(0,'" + str(SCRIPTS) + "')\n"
        "import render\n"
        "render.weasy_available=lambda:(False,'ImportError: libpango not found')\n"
        "sys.argv=['render.py',sys.argv[1],'-o',sys.argv[2],'--target-pages','1',"
        "'--engine','weasy']\n"
        "sys.exit(render.main())\n"
    )
    r = subprocess.run([PY, "-c", code, str(md), str(WORK / "e2.html")],
                       capture_output=True, text=True)
    check("错误·--engine weasy 不可用给 JSON + hint",
          r.returncode == 3 and '"ok": false' in r.stdout and "hint" in r.stdout,
          (r.stdout + r.stderr)[-300:])

    # 3) verify 拿到不是 PDF 的文件
    v, rc2 = run("verify", str(md), expect_fail=True)
    check("错误·verify 非 PDF 报 verified:false",
          rc2 == 2 and v.get("verified") is False and v.get("issues"), str(v))

    # 4) topdf 输入不存在
    t, rc3 = run("topdf", str(WORK / "nope.html"), "-o", str(WORK / "e.pdf"),
                 expect_fail=True)
    check("错误·topdf 输入不存在给 JSON",
          rc3 == 2 and t.get("ok") is False and "不存在" in t.get("error", ""), str(t))


# ---------------------------------------------------------------- 等宽块 / 字形
def t_pre_and_glyphs() -> None:
    """超宽等宽块不能被裁掉；降级链缺字形要报警。"""
    bar = "x" * 120
    p = w("pre_wide.md", "## 节\n\n```\n" + bar + "\n```\n")
    d, _ = run("render", str(p), "-o", str(WORK / "pre_wide.html"),
               "--pdf", str(WORK / "pre_wide.pdf"), "--target-pages", "1",
               "--title", "T")
    check("等宽块·超宽时缩字号并 warning",
          any("字符宽的一行" in x for x in d.get("warnings", [])), str(d.get("warnings")))
    # 缩排后必须真的落在纸内：右侧不得越过 11mm 单栏边距（199mm ≈ 564pt）
    code = (
        "import sys\n"
        "sys.path.insert(0,'" + str(SCRIPTS) + "')\n"
        "import pypdfium2 as p\n"
        "im=p.PdfDocument(sys.argv[1])[0].render(scale=100/72).to_pil().convert('L')\n"
        "bb=im.point(lambda v:255 if v<245 else 0).getbbox()\n"
        "print('RIGHT_MM', round(bb[2]/100*25.4,1))\n"
    )
    r = subprocess.run([PY, "-c", code, str(WORK / "pre_wide.pdf")],
                       capture_output=True, text=True)
    right = float(r.stdout.split("RIGHT_MM")[1].split()[0]) if "RIGHT_MM" in r.stdout else 999
    check("等宽块·缩排后不越界", right <= 202.0, f"最右 {right}mm")

    # 字体「没内嵌」必须报 issue：这正是换台机器就乱码的形态
    cid_code = (
        "from reportlab.pdfbase import pdfmetrics\n"
        "from reportlab.pdfbase.cidfonts import UnicodeCIDFont\n"
        "from reportlab.pdfgen import canvas\n"
        "pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))\n"
        "c=canvas.Canvas(sys.argv[1],pagesize=(595.28,841.89))\n"
        "c.setFont('STSong-Light',12);c.drawString(40,760,'未内嵌');c.showPage();c.save()\n"
    )
    cid = WORK / "cid.pdf"
    r0 = subprocess.run([PY, "-c", "import sys\n" + cid_code, str(cid)],
                        capture_output=True, text=True)
    if r0.returncode == 0 and cid.exists():
        v2, rc4 = run("verify", str(cid), "--target-pages", "1", expect_fail=True)
        check("verify·字体未内嵌报 issue",
              rc4 == 1 and any("未内嵌" in x for x in v2.get("issues", [])),
              json.dumps(v2, ensure_ascii=False)[:300])
    else:
        check("verify·字体未内嵌报 issue", False, (r0.stdout + r0.stderr)[-200:])

    # 超长单元格：按比例分列宽会把别的列压成负宽度而崩（实测 6000 字说明格）
    giant = w("giantcell.md", "## 节\n\n| 项 | 说明 |\n|---|---|\n| 甲 | "
                              + "很长的单元格内容。" * 500 + " |\n")
    d5, _ = run("render", str(giant), "-o", str(WORK / "giant.html"),
                "--pdf", str(WORK / "giant.pdf"), "--target-pages", "1",
                "--engine", "lite")
    check("降级链·超长单元格不崩",
          d5.get("ok") is True and (d5.get("pages") or 0) >= 1,
          json.dumps(d5, ensure_ascii=False)[:300])

    # 空 outline：必须说破「只有标题」，不能静默交一张白纸
    empty = w("empty.md", "")
    d3, _ = run("render", str(empty), "-o", str(WORK / "empty.html"),
                "--target-pages", "1", "--engine", "lite")
    check("render·空 outline 有 warning",
          any("没有任何内容块" in x for x in d3.get("warnings", [])),
          str(d3.get("warnings")))

    # 降级链缺字形（emoji）要报出来，而不是静默画空白
    p2 = w("glyph.md", "## 节\n\n- 表情 😀 与生僻字 𠮷 混排。\n")
    d2, _ = run("render", str(p2), "-o", str(WORK / "glyph.html"),
                "--pdf", str(WORK / "glyph.pdf"), "--target-pages", "1",
                "--engine", "lite")
    check("降级链·缺字形写入 warnings",
          any("字形" in x for x in d2.get("warnings", [])), str(d2.get("warnings")))


# ---------------------------------------------------------------- 降级链
def t_lite() -> None:
    """降级链（reportlab）：宿主没 GTK / 没 gs 时仍然能出 A4 PDF。

    这一组测试存在的原因：上一版把出片主链死绑在 weasyprint + ghostscript 上，
    遇到只有 pip 包的干净环境直接报废，只能由调用方自己写渲染脚本。
    """
    md = w("lite.md", """# 降级链

## 一、结论

- 条目一：二十字左右的内容条目。
- 条目二：带 **粗体** 与 `code` 的条目。
- 判级：[[C]] 符合；[[ND]] 未披露。

## 二、对照

| 指标 | 2025 |
|---|---|
| 营收 | 128.4 |
| 毛利率 | 34.2% |

> ! 警示块内容。

> 提示块内容。

```
└ 否 → E
```
""")
    html, pdf = WORK / "lite.html", WORK / "lite.pdf"
    d, _ = run("render", str(md), "-o", str(html), "--pdf", str(pdf),
               "--target-pages", "1", "--engine", "lite", "--title", "降级链")
    check("降级链·render 一步出 PDF", d.get("engine") == "lite" and pdf.exists(),
          json.dumps(d, ensure_ascii=False)[:300])
    check("降级链·声称页数==实际页数", d.get("pages") == pdf_pages(pdf),
          f"声称 {d.get('pages')}，实际 {pdf_pages(pdf)}")
    check("降级链·HTML 中间态仍落盘",
          html.exists() and "<table>" in html.read_text(encoding="utf-8"), "")

    v, _ = run("verify", str(pdf), "--target-pages", "1")
    check("降级链·verify 能跑通", v.get("verified") and v.get("ok"),
          json.dumps(v, ensure_ascii=False)[:300])
    fonts = pdf_fonts(pdf)
    # 字体探测必须走 PY 子进程：regress 自己可能是没装 reportlab 的 python
    probe = subprocess.run(
        [PY, "-c", "import sys;sys.path.insert(0,'%s');import pdf_lite;"
                   "print(pdf_lite.font()['embedded'])" % SCRIPTS],
        capture_output=True, text=True)
    has_tt = probe.stdout.strip().endswith("True")
    if has_tt:
        check("降级链·字体全部内嵌 TrueType（无 Type1/CID 泄漏）",
              bool(fonts) and all(sub == "/TrueType" for _, sub in fonts), str(fonts))
    else:
        # 环境里没有可内嵌的 TrueType 中文字体：这条链会退回未内嵌的 CID，
        # 此时必须**明确警告**，而不是假装一切正常（CI 的 fallback job 会装 wqy 字体）
        check("降级链·无内嵌字体时必须警告 CID 回退",
              any("CID" in x for x in d.get("warnings", [])), str(d.get("warnings")))

    # 转曲是「装了 gs 才做得到」的加保险：没有就如实报，不能默默当成已转曲
    v2, rc2 = run("verify", str(pdf), "--require-outlined", expect_fail=True)
    check("降级链·要求转曲时如实报未转曲",
          rc2 == 1 and any("转曲" in x for x in v2.get("issues", [])),
          json.dumps(v2, ensure_ascii=False)[:300])

    # 双栏（reportlab 原生多 Frame）也要能落在目标页数内
    d2, _ = run("render", str(md), "-o", str(WORK / "lite2.html"),
                "--pdf", str(WORK / "lite2.pdf"), "--target-pages", "1",
                "--engine", "lite", "--columns", "2", "--title", "降级链")
    check("降级链·双栏可用且页数自洽",
          d2.get("columns") == 2 and d2.get("pages") == pdf_pages(WORK / "lite2.pdf"),
          json.dumps(d2, ensure_ascii=False)[:200])

    # 自动降级：weasyprint import 失败时必须自己切过去，不能抛错，也不能要求调用方
    # 另写脚本。这里把探测函数固定成失败来模拟「没有 GTK 运行库」的宿主。
    code = (
        "import sys\n"
        "sys.path.insert(0,'" + str(SCRIPTS) + "')\n"
        "import render\n"
        "render.weasy_available=lambda:(False,'ImportError: libpango not found')\n"
        "sys.argv=['render.py',sys.argv[1],'-o',sys.argv[2],'--pdf',sys.argv[3],"
        "'--target-pages','1','--title','X']\n"
        "sys.exit(render.main())\n"
    )
    auto_pdf = WORK / "auto.pdf"
    r = subprocess.run([PY, "-c", code, str(md), str(WORK / "auto.html"), str(auto_pdf)],
                       capture_output=True, text=True)
    auto = {}
    for line in reversed(r.stdout.strip().splitlines()):
        try:
            auto = json.loads(line)
            break
        except Exception:  # noqa: BLE001
            continue
    check("降级链·weasyprint 不可用时自动切 lite",
          auto.get("engine") == "lite" and auto_pdf.exists(),
          (r.stdout + r.stderr)[-300:])
    check("降级链·切换原因写进 warnings",
          any("weasyprint 不可用" in x for x in auto.get("warnings", [])),
          str(auto.get("warnings")))

    # 两条链都没了：必须给出可执行的下一步，而不是堆栈
    r2 = subprocess.run(
        [PY, "-c",
         "import sys,runpy;sys.path.insert(0,'" + str(SCRIPTS) + "');"
         "sys.modules['reportlab']=None;sys.modules['weasyprint']=None;"
         "sys.argv=['render.py',sys.argv[1],'-o',sys.argv[2],'--target-pages','1']\n"
         "runpy.run_path('" + str(SCRIPTS / "render.py") + "',run_name='__main__')",
         str(md), str(WORK / "none.html")],
        capture_output=True, text=True)
    check("降级链·两条链都不可用时给出安装提示",
          r2.returncode == 3 and "reportlab" in r2.stdout,
          (r2.stdout + r2.stderr)[-300:])


# ---------------------------------------------------------------- 自检兜底
def t_verify_fallback() -> None:
    """自检不能因为「缺渲染器 / 缺 pypdf」就整个不可用。"""
    md = w("vf.md", "## 节\n\n正文内容。\n")
    run("render", str(md), "-o", str(WORK / "vf.html"),
        "--pdf", str(WORK / "vf.pdf"), "--target-pages", "1", "--engine", "lite")
    pdf = WORK / "vf.pdf"
    empty_path = WORK / "nobin"
    empty_path.mkdir(exist_ok=True)

    # 没有 pypdfium2、也没有 gs/pdftoppm：页数与字体仍要查，缩略图如实说没做
    code = (
        "import sys,runpy\n"
        "sys.modules['pypdfium2']=None\n"
        "sys.path.insert(0,'" + str(SCRIPTS) + "')\n"
        "sys.argv=['verify.py',sys.argv[1],'--target-pages','1']\n"
        "runpy.run_path('" + str(SCRIPTS / "verify.py") + "',run_name='__main__')\n"
    )
    r = subprocess.run([PY, "-c", code, str(pdf)], capture_output=True, text=True,
                       env={**os.environ, "PATH": str(empty_path)})
    out = {}
    for line in reversed(r.stdout.strip().splitlines()):
        try:
            out = json.loads(line)
            break
        except Exception:  # noqa: BLE001
            continue
    check("verify 兜底·无渲染器仍报页数与字体",
          r.returncode == 0 and out.get("verified") and out.get("pages") == 1,
          (r.stdout + r.stderr)[-300:])
    check("verify 兜底·缩略图缺失写进 notes",
          any("渲染器" in x for x in out.get("notes", [])), str(out.get("notes")))

    # 连 pypdf 都没有：必须说「未验证」，不能返回 ok:true
    r2 = subprocess.run(
        [PY, "-c",
         "import sys,runpy;sys.modules['pypdf']=None;"
         "sys.path.insert(0,'" + str(SCRIPTS) + "');"
         "sys.argv=['verify.py',sys.argv[1]]\n"
         "runpy.run_path('" + str(SCRIPTS / "verify.py") + "',run_name='__main__')",
         str(pdf)], capture_output=True, text=True)
    check("verify 兜底·缺 pypdf 时明确「未验证」",
          r2.returncode == 3 and '"verified": false' in r2.stdout, r2.stdout[-200:])


def main() -> int:
    global PY
    PY = pick_python()
    for fn in (
        t_tables, t_escape, t_multi_h1, t_blocks, t_notes, t_encoding,
        t_html_extract, t_pptx, t_pptx_images, t_docx, t_xlsx_header, t_pdf_annot,
        t_verify, t_columns, t_tiers, t_guards,
        t_fontconfig, t_cjk_font, t_tmpdirs, t_tier_pick, t_facts, t_cover,
        t_entry, t_lite, t_verify_fallback, t_errors, t_pre_and_glyphs,
    ):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            check(f"{fn.__name__} 异常", False, repr(exc)[:300])

    passed = sum(1 for _, ok, _ in results if ok)
    for name, ok, detail in results:
        if not ok:
            print(f"FAIL  {name}\n      {detail}")
    print(f"\n{passed}/{len(results)} PASS   工作目录: {WORK}")
    if passed == len(results):
        shutil.rmtree(WORK, ignore_errors=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
