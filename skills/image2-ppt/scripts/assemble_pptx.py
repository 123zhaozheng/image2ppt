#!/usr/bin/env python3
"""Assemble full-bleed slide PNGs into a 16:9 PPTX (optional PDF).

真实图片槽位（留白不后贴）：
- 读取 metadata.json 中每页的 slots（generate_slides.py 产出，含按真实图比例算好的坐标）
- 有槽位的页只铺整页背景图，槽位区域保持留白；用户在 PowerPoint 中自行放置图片
- 坐标记录在 metadata.json 供用户参考
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_slides import parse_canvas_size  # noqa: E402


def find_slides(images_dir: Path) -> List[Path]:
    files = sorted(images_dir.glob("slide-*.png"))
    # exclude backups / variants
    primary: List[Tuple[int, Path]] = []
    for p in files:
        m = re.fullmatch(r"slide-(\d+)", p.stem)
        if not m:
            continue
        primary.append((int(m.group(1)), p))
    primary.sort(key=lambda x: x[0])
    return [p for _, p in primary]


def load_slot_manifest(session: Path) -> Tuple[Dict[int, List[Dict]], Tuple[int, int]]:
    """返回 ({slide_num: [slot...]}, canvas(w,h))。无 metadata 或槽位时为空。"""
    slots_by_slide: Dict[int, List[Dict]] = {}
    canvas = (1536, 1024)
    meta_path = session / "metadata.json"
    if not meta_path.is_file():
        return slots_by_slide, canvas
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        c = meta.get("canvas")
        if isinstance(c, list) and len(c) == 2:
            canvas = (int(c[0]), int(c[1]))
        for key, entry in (meta.get("slides") or {}).items():
            if not isinstance(entry, dict):
                continue
            sl = entry.get("slots")
            if isinstance(sl, list) and sl:
                slots_by_slide[int(key)] = sl
    except Exception as e:  # pragma: no cover
        print(f"[warn] 读取 slot manifest 失败: {e}")
    return slots_by_slide, canvas


def assemble_pptx(
    images: List[Path],
    out: Path,
    title: str,
    slots_by_slide: Dict[int, List[Dict]],
    canvas: Tuple[int, int],
) -> None:
    try:
        from pptx import Presentation
        from pptx.util import Emu
    except ImportError as e:
        raise SystemExit("python-pptx required: pip install python-pptx") from e

    prs = Presentation()
    # 16:9 widescreen
    prs.slide_width = Emu(int(13.333333 * 914400))
    prs.slide_height = Emu(int(7.5 * 914400))
    blank = prs.slide_layouts[6]
    cw, ch = canvas

    for img in images:
        num = int(re.fullmatch(r"slide-(\d+)", img.stem).group(1))
        slots = slots_by_slide.get(num, [])
        slide = prs.slides.add_slide(blank)
        # 第 1 层：整页背景图（含模型生成的背景与文字）
        slide.shapes.add_picture(
            str(img),
            Emu(0),
            Emu(0),
            width=prs.slide_width,
            height=prs.slide_height,
        )
        # 槽位页：只留白不后贴——用户在 PowerPoint 中自行放置图片
        if slots:
            for slot in slots:
                sid = slot.get("id", "?")
                pos = slot.get("position", "")
                print(f"[info] slide-{num:02d} 槽位 {sid} ({pos}) 已留白，请自行放置图片；坐标见 metadata.json")

    out.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out))
    print(f"[ok] PPTX ({len(images)} slides) → {out}")


def try_pdf(pptx_path: Path, pdf_path: Path) -> bool:
    """Best-effort PDF export via LibreOffice if available."""
    import shutil
    import subprocess

    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        print("[skip] PDF: LibreOffice not found (soffice/libreoffice)")
        return False
    outdir = pdf_path.parent
    cmd = [
        soffice,
        "--headless",
        "--convert-to",
        "pdf",
        "--outdir",
        str(outdir),
        str(pptx_path),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=180)
    except Exception as e:
        print(f"[skip] PDF convert failed: {e}")
        return False
    produced = outdir / (pptx_path.stem + ".pdf")
    if produced.is_file() and produced != pdf_path:
        produced.replace(pdf_path)
    if pdf_path.is_file():
        print(f"[ok] PDF → {pdf_path}")
        return True
    print("[skip] PDF file not produced")
    return False


def main() -> None:
    ap = argparse.ArgumentParser(description="PNG slides → PPTX/PDF (with real-image overlay)")
    ap.add_argument("--session", required=True, help="session dir containing images/")
    ap.add_argument("--title", default="", help="output filename stem")
    ap.add_argument("--out", default="", help="explicit pptx path")
    ap.add_argument("--pdf", action="store_true", help="also try PDF via LibreOffice")
    ap.add_argument("--images-dir", default="", help="override images directory")
    args = ap.parse_args()

    session = Path(args.session)
    images_dir = Path(args.images_dir) if args.images_dir else session / "images"
    if not images_dir.is_dir():
        raise SystemExit(f"images dir not found: {images_dir}")

    images = find_slides(images_dir)
    if not images:
        raise SystemExit(f"no slide-XX.png in {images_dir}")

    title = args.title
    if not title:
        plan = session / "slides_plan.json"
        if plan.is_file():
            try:
                title = json.loads(plan.read_text(encoding="utf-8")).get("title") or ""
            except Exception:
                title = ""
    if not title:
        title = "deck"
    # sanitize filename
    safe = re.sub(r'[<>:"/\\|?*]+', "_", title).strip() or "deck"

    slots_by_slide, canvas = load_slot_manifest(session)
    if slots_by_slide:
        print(f"[info] {len(slots_by_slide)} 页带真实图片槽位（留白不后贴，用户自行放置）")

    out = Path(args.out) if args.out else session / f"{safe}.pptx"
    assemble_pptx(images, out, title, slots_by_slide, canvas)

    # write simple contact sheet list
    listing = session / "slide_list.txt"
    listing.write_text(
        "\n".join(f"{i+1:02d}\t{p.name}" for i, p in enumerate(images)) + "\n",
        encoding="utf-8",
    )

    if args.pdf:
        try_pdf(out, out.with_suffix(".pdf"))

    print(f"[done] {len(images)} pages assembled")


if __name__ == "__main__":
    main()
