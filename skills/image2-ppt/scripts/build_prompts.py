#!/usr/bin/env python3
"""Build five-block per-slide prompts from slides_plan.md + style (preset or free-form)."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent
PRESET_DIR = SKILL_ROOT / "references" / "styles"
PRESET_IDS = {
    "academic-blue",
    "gov-report",
    "tech-dark",
    "business-clean",
}

INSTRUCTIONS = (
    "Use the input image as the exclusive slide template. "
    "Keep the top and bottom decorative bars pixel-identical. "
    "CRITICAL RULE: the title text visible on the baseboard image is ONLY a style reference "
    "(font / color / size / position / numbering format). You MUST replace it with THIS slide's own title. "
    "NEVER copy, keep, or reproduce the original title text from the baseboard image. "
    "Only redesign the central content area and the chapter number if specified. "
    "Do not invent facts; typeset the provided Chinese text faithfully."
)

# 无底板模式：不使用模板，靠风格档案保持一致气质
INSTRUCTIONS_NO_BASEBOARD = (
    "This deck has NO baseboard template: design each page freely, "
    "but keep a consistent visual style (colors / fonts / layout language) across ALL pages. "
    "Output a 16:9 landscape slide. "
    "Do not invent facts; typeset the provided Chinese text faithfully."
)

DEFAULT_VISUAL = """【强视觉设计要求, 必须体现在画面中】
这不是普通文字页, 必须做成精修版汇报页。中央内容区要有设计感:
1. 主标题用大号强调色, 左侧可加竖线或色条装饰
2. 正文不要堆成单调项目符号列表, 排成 3-4 个信息卡片/分区条/标签组
3. 每页至少 3 种视觉元素: 渐变卡片、细线分隔、编号圆点、图标标签、强调色词、结论色带、流程箭头等
4. 信息量足但高级: 字号大、行距舒适、重点醒目; 不能大片空白也不能过密
5. 风格: 正式汇报, 高级克制
6. 所有新增元素只放在中央内容区
7. 中文用清晰无衬线黑体风格, 严禁草书艺术字; 英文专有名词可保留
8. 画面比例 16:9 横版宽屏, 宽度明显大于高度"""


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def parse_frontmatter(text: str) -> Tuple[Dict[str, Any], str]:
    """Parse simple YAML-like frontmatter; supports `key: |` multiline blocks."""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    fm_raw = text[3:end].strip("\n")
    body = text[end + 4 :].lstrip("\n")
    meta: Dict[str, Any] = {}
    lines = fm_raw.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        if ":" not in line:
            i += 1
            continue
        k, v = line.split(":", 1)
        key = k.strip()
        val = v.strip()
        if val in ("|", ">", "|-"):
            block: List[str] = []
            i += 1
            while i < len(lines):
                nxt = lines[i]
                # next top-level key (non-indented and contains colon)
                if nxt.strip() and not nxt[0].isspace() and ":" in nxt:
                    break
                if nxt.startswith("  "):
                    block.append(nxt[2:])
                elif nxt.startswith("\t"):
                    block.append(nxt[1:])
                else:
                    block.append(nxt)
                i += 1
            meta[key] = "\n".join(block).strip()
            continue
        meta[key] = val.strip("\"'")
        i += 1
    return meta, body


def parse_slot_line(line: str) -> Optional[Dict[str, Any]]:
    """解析「图片槽位: hero = assets/logo.png | 右侧 | contain」行。

    位置关键词: 右侧/左侧/中央/居中/底部/右上/左上/右下/左下, 或归一化 0.6,0.15,0.35,0.5。
    fit: contain(完整保留, 默认) | cover(铺满裁剪)。
    """
    m = re.match(r"^\s*图片槽位\s*[:：]\s*(.+?)\s*$", line)
    if not m:
        return None
    parts = [p.strip() for p in m.group(1).split("|")]
    m2 = re.match(r"^(\S+)\s*=\s*(.+)$", parts[0])
    if not m2:
        return None
    sid = m2.group(1)
    src = m2.group(2).strip()
    position = parts[1] if len(parts) > 1 else "右侧"
    fit = parts[2].lower() if len(parts) > 2 else "contain"
    if fit not in ("contain", "cover"):
        fit = "contain"
    return {"id": sid, "source": src, "position": position, "fit": fit}


def build_slot_block(slots: Sequence[Dict[str, Any]]) -> str:
    """提示词附加区块：告诉模型为真实图片槽位避让。"""
    if not slots:
        return ""
    items = "\n".join(
        f"- {s['id']}: {s.get('position', '右侧')} ({s.get('fit', 'contain')})"
        for s in slots
    )
    return (
        "【真实图片槽位 — 必须避让】\n"
        f"本页有 {len(slots)} 个真实图片将在后处理阶段由程序贴入, 请为它们留出空间:\n"
        f"{items}\n"
        "- 不要在槽位区域放标题/正文/数字/图标/人物主体; 不要生成白色占位框/图片框/阴影矩形\n"
        "- 槽位区域背景保持自然连续, 不留明显空白块"
    )


def parse_slides(body: str) -> List[Dict[str, Any]]:
    """Parse ## N. [type] Title blocks."""
    slides: List[Dict[str, Any]] = []
    pattern = re.compile(
        r"^##\s*(?:(\d+)\.\s*)?(?:\[([^\]]+)\]\s*)?(.+?)\s*$",
        re.MULTILINE,
    )
    matches = list(pattern.finditer(body))
    if not matches:
        raise SystemExit("No slides found. Use headings like: ## 1. [content] 标题")

    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        chunk = body[start:end].strip()
        raw_type = (m.group(2) or "content").strip()
        # allow [content, layout=xx]
        page_type = raw_type.split(",")[0].strip() or "content"
        title = m.group(3).strip()
        num = int(m.group(1)) if m.group(1) else i + 1

        lines = [ln.rstrip() for ln in chunk.splitlines() if ln.strip()]
        takeaway = ""
        content_lines: List[str] = []
        slots: List[Dict[str, Any]] = []
        for ln in lines:
            if ln.startswith("结论强调") or ln.lower().startswith("takeaway"):
                takeaway = re.sub(r"^结论强调\s*[:：]\s*", "", ln)
                takeaway = re.sub(r"^[Tt]akeaway\s*[:：]\s*", "", takeaway).strip()
            else:
                slot = parse_slot_line(ln)
                if slot:
                    slots.append(slot)
                else:
                    content_lines.append(ln)

        slides.append(
            {
                "number": num,
                "page_type": page_type,
                "title": title,
                "content_lines": content_lines,
                "takeaway": takeaway,
                "slots": slots,
            }
        )
    return slides


def wrap_visual(style_clause: str) -> str:
    """style_clause = free text or extracted style paragraph."""
    clause = style_clause.strip()
    if not clause:
        return DEFAULT_VISUAL
    # If already a full 强视觉 block, keep it
    if clause.startswith("【强视觉设计要求"):
        return clause
    return (
        "【强视觉设计要求, 必须体现在画面中】\n"
        "这不是普通文字页, 必须做成精修版汇报页。中央内容区要有设计感:\n"
        "1. 主标题用大号强调色, 左侧可加竖线或色条装饰\n"
        "2. 正文不要堆成单调项目符号列表, 排成信息卡片/分区条/标签组\n"
        "3. 每页至少 3 种视觉元素: 卡片、细线、编号、图标标签、结论色带等\n"
        "4. 信息量足但高级, 字号对比清晰\n"
        f"5. 风格(必须严格遵循用户/档案描述, 不得换成无关预设气质): {clause}\n"
        "6. 所有新增元素只放在中央内容区\n"
        "7. 中文清晰黑体风格, 严禁草书艺术字(用户明确要求其他字体气质时从其要求)\n"
        "8. 画面比例 16:9 横版宽屏"
    )


def extract_style_visual(style_md: str) -> str:
    # Prefer fenced or open block under 视觉要求
    m = re.search(
        r"##\s*视觉要求[^\n]*\n+(?:```(?:text)?\n(.*?)```|(.*?)(?=\n## |\Z))",
        style_md,
        re.DOTALL,
    )
    if m:
        block = (m.group(1) or m.group(2) or "").strip()
        if block:
            return wrap_visual(block)
    # 提炼 section as fallback
    m2 = re.search(r"##\s*提炼\n(.*?)(?=\n## |\Z)", style_md, re.DOTALL)
    if m2:
        return wrap_visual(m2.group(1).strip())
    # 用户原话
    m3 = re.search(r"##\s*用户原话\n(.*?)(?=\n## |\Z)", style_md, re.DOTALL)
    if m3:
        return wrap_visual(m3.group(1).strip())
    return DEFAULT_VISUAL


def extract_default_baseboard(style_md: str) -> str:
    for heading in (r"底板描述默认", r"底板描述", r"底板"):
        m = re.search(
            rf"##\s*{heading}[^\n]*\n+(?:```(?:text)?\n(.*?)```|(.*?)(?=\n## |\Z))",
            style_md,
            re.DOTALL,
        )
        if m:
            block = (m.group(1) or m.group(2) or "").strip()
            if block:
                return block
    return ""


# 风格/底板提炼必须由 Agent（VL）完成 —— 脚本不做关键词推断。
# 底板描述（含左上角标题样式）由 Agent 用 read_file 看图或读用户描述后手写 baseboard_desc.md。


def write_style_profile(
    out_dir: Path,
    *,
    source: str,
    brief: str,
    visual_clause: str,
    baseboard: str,
    preset_hint: str = "",
) -> Path:
    path = out_dir / "style_profile.md"
    content = f"""---
source: {source}
preset_hint: {preset_hint}
---

# 风格档案

## 用户原话
{brief.strip() or "（无单独 brief，见下方视觉要求/预设）"}

## 视觉要求
{visual_clause.strip()}

## 底板描述
{baseboard.strip()}
"""
    path.write_text(content, encoding="utf-8")
    return path


def resolve_style(
    *,
    meta: Dict[str, Any],
    style_arg: str,
    style_brief_arg: str,
    style_brief_file: str,
    style_profile_arg: str,
    out_dir: Path,
) -> Tuple[str, str, Dict[str, Any]]:
    """
    Returns (visual_block, default_baseboard_desc, style_meta).

    Priority:
      1. --style-profile file
      2. --style-brief / --style-brief-file
      3. --style as free text (if not preset id / not existing file)
      4. plan frontmatter style_brief / style (free text or preset id)
      5. --style as path or preset id
      6. default visual
    """
    info: Dict[str, Any] = {"source": "default", "label": ""}

    def from_profile_md(text: str, source: str, label: str = "") -> Tuple[str, str]:
        visual = extract_style_visual(text)
        bb = extract_default_baseboard(text)
        # also pull 用户原话 into label
        return visual, bb

    # 1) explicit style profile
    if style_profile_arg:
        p = Path(style_profile_arg)
        if p.is_file():
            text = _read(p)
            visual, bb = from_profile_md(text, "style_profile")
            info = {"source": "style_profile", "label": str(p)}
            if not bb:
                # 底板描述由 Agent（VL）手写，脚本不推断
                bb = ""
            return visual, bb, info

    # collect free-form brief candidates
    brief = (style_brief_arg or "").strip()
    if not brief and style_brief_file:
        bp = Path(style_brief_file)
        if bp.is_file():
            brief = _read(bp).strip()
    if not brief:
        brief = (meta.get("style_brief") or meta.get("style_desc") or "").strip()

    # session-local files
    for name in ("style_profile.md", "style_brief.md"):
        sp = out_dir / name
        if sp.is_file() and not brief and not style_arg:
            text = _read(sp)
            if name == "style_brief.md":
                brief = text.strip()
            else:
                visual, bb = from_profile_md(text, "session_profile")
                info = {"source": "session_profile", "label": str(sp)}
                if not bb:
                    bb = ""  # 底板描述由 Agent（VL）手写，脚本不推断
                return visual, bb, info

    # CLI --style first; plan frontmatter style only when no free brief path
    style_token = (style_arg or "").strip()
    plan_style = (meta.get("style") or "").strip()

    def try_preset_or_file(token: str) -> Optional[Tuple[str, str, Dict[str, Any]]]:
        if not token:
            return None
        # path
        path = Path(token)
        if path.is_file():
            text = _read(path)
            # if file looks like free brief (no headings), treat as brief
            if not re.search(r"^##\s", text, re.M) and "视觉要求" not in text:
                return None  # let caller use as brief
            visual, bb = from_profile_md(text, "style_file")
            return visual, bb or "", {  # bb 为空时由 Agent（VL）手写
                "source": "style_file",
                "label": str(path),
            }
        # preset id
        sid = token.lower().replace("_", "-")
        if sid in PRESET_IDS or (PRESET_DIR / f"{sid}.md").is_file():
            pp = PRESET_DIR / f"{sid}.md"
            if pp.is_file():
                text = _read(pp)
                visual, bb = from_profile_md(text, "preset")
                return visual, bb, {"source": "preset", "label": sid}
        return None

    # free text wins over preset if style_token is clearly not a preset/file
    def looks_like_free_style(token: str) -> bool:
        if not token:
            return False
        if Path(token).is_file():
            return False
        sid = token.lower().replace("_", "-")
        if sid in PRESET_IDS or (PRESET_DIR / f"{sid}.md").is_file():
            return False
        # path-like
        if token.endswith(".md") and ("/" in token or "\\" in token):
            return False
        # any other string (including Chinese, long phrases) = free style
        return True

    if brief:
        visual = wrap_visual(brief)
        bb = ""  # 底板描述由 Agent（VL）根据用户描述手写，脚本不推断
        # Only CLI --style preset can act as structural hint; plan preset must not override brief
        preset_hint = ""
        if style_token and not looks_like_free_style(style_token):
            preset_hint = style_token
            got = try_preset_or_file(style_token)
            if got and len(brief) < 24:
                _, preset_bb, _ = got
                if preset_bb:
                    bb = preset_bb
        write_style_profile(
            out_dir,
            source="user_brief",
            brief=brief,
            visual_clause=brief,
            baseboard=bb,
            preset_hint=preset_hint,
        )
        info = {"source": "user_brief", "label": brief[:80], "preset_hint": preset_hint}
        print(f"[style] source=user_brief  {brief[:60]}{'…' if len(brief) > 60 else ''}")
        return visual, bb, info

    # Resolve free text / preset from CLI then plan frontmatter
    for token, origin in ((style_token, "cli"), (plan_style, "plan")):
        if not token:
            continue
        if looks_like_free_style(token):
            visual = wrap_visual(token)
            bb = ""  # 底板描述由 Agent（VL）手写，脚本不推断
            write_style_profile(
                out_dir,
                source="user_brief",
                brief=token,
                visual_clause=token,
                baseboard=bb,
            )
            info = {"source": "user_brief", "label": token[:80], "from": origin}
            print(f"[style] source=user_brief ({origin})  {token[:60]}")
            return visual, bb, info
        got = try_preset_or_file(token)
        if got:
            visual, bb, info = got
            info["from"] = origin
            write_style_profile(
                out_dir,
                source=info.get("source", "preset"),
                brief=f"（来源: {info.get('source')} / {info.get('label')}）",
                visual_clause=visual,
                baseboard=bb,
                preset_hint=str(info.get("label", "")),
            )
            print(f"[style] source={info.get('source')}  {info.get('label')}")
            return visual, bb, info

    print("[style] source=default  (no brief/preset; using generic formal visual)")
    write_style_profile(
        out_dir,
        source="default",
        brief="",
        visual_clause="正式汇报, 高级克制",
        baseboard="",  # 底板描述由 Agent（VL）手写
    )
    return DEFAULT_VISUAL, "", info  # 无底板描述时由 main() 报错，提示 Agent 用 VL 手写


def split_baseboard_desc(desc: str) -> Tuple[str, str, str, str]:
    """Best-effort split into top / bottom / mutable / title_style.

    baseboard_desc.md 标准四段（由 Agent 用 VL 提炼手写）：
        顶部: ...
        底部: ...
        中央: ...
        标题样式: 左上角, 字体/字号/位置/编号格式（每页标题按此排版, 文字来自本页）
    """
    top, bottom, mutable, title_style = (
        "",
        "",
        "左上角标题文字（样式固定, 内容随本页）+ 顶部数字方块/章节号的数字",
        "",
    )
    # Prefer labeled lines
    top_m = re.search(r"顶部\s*[:：]\s*(.+?)(?=\n\s*底部|\n\s*中央|\n\s*标题样式|\Z)", desc, re.DOTALL)
    bot_m = re.search(r"底部\s*[:：]\s*(.+?)(?=\n\s*中央|\n\s*顶部|\n\s*标题样式|\Z)", desc, re.DOTALL)
    title_m = re.search(r"^标题样式\s*[:：]\s*(.+)$", desc, re.MULTILINE)
    if top_m:
        top = top_m.group(1).strip()
    if bot_m:
        bottom = bot_m.group(1).strip()
    if title_m:
        title_style = title_m.group(1).strip()
    if not top and not bottom:
        top = desc.strip()
        bottom = "窄版底部装饰条, 保持原样"
    return top, bottom, mutable, title_style


def format_content_block(slide: Dict[str, Any]) -> str:
    lines = slide["content_lines"]
    if not lines:
        body = "（本页以标题与结论为主, 中央做强视觉封面/章节构图）"
    else:
        body = "\n".join(lines)
    takeaway = slide.get("takeaway") or ""
    block = f"【需要排入中央内容区的完整文字 — 禁止改写为更短空话】\n{body}"
    if takeaway:
        block += f"\n\n结论强调: {takeaway}"
    return block


def build_prompt(
    slide: Dict[str, Any],
    top: str,
    bottom: str,
    mutable: str,
    visual: str,
    language: str,
    title_style: str = "",
    baseboard_mode: bool = True,
) -> str:
    no = f"{int(slide['number']):02d}"
    if baseboard_mode:
        block1 = f"""【统一底板约束, 每页必须严格遵守】
使用用户提供的参考图作为唯一 16:9 母版底板。
上下区域保持完全不变:
- 顶部: {top}
- 底部: {bottom}
- 底部条必须保持窄版高度, 禁止变厚、上移或占用中央内容区。
- 禁止重画、移动、放大、缩小、替换这些底板元素。

唯一允许变化的底板元素: {mutable}
左上角标题区【硬性规定 — 违反即废稿】: 只参考底图标题的样式（字体/字号/配色/位置/编号格式）, 标题文字必须替换为本页主标题, 绝不保留/复制底图上的原标题文字。
不要添加页码、日期、Logo、额外页脚文字（除非本页内容明确要求）。
中央内容区是唯一可编辑区域。
图像模型只负责排版与视觉设计, 不得自行改写、删减或泛化用户给出的正文信息。"""

        block3 = f"""【本页固定设置】
顶部数字方块/章节号显示: {no}
本页类型: {slide['page_type']}
本页主标题: {slide['title']}
标题排版要求: 严格按底板左上角标题样式排版（{title_style or '字体/字号/位置/编号格式与底图标题完全一致'}）。
【硬性规定】画面上显示的标题文字必须是「{slide['title']}」, 绝不保留底图上的原标题文字。"""

        block5 = """【本页禁止项】
不要页码水印; 不要日期栏; 不要额外 Logo; 不要改动底板上下元素;
不要卡通贴纸; 不要低对比浅灰字; 不要把正文挤到顶栏/底栏上;
不要保留底图上的原标题文字——标题文字必须来自本页, 这条违反即废稿。"""
        instructions = INSTRUCTIONS
    else:
        block1 = """【整体风格统一约束, 每页必须遵守】
本套 PPT 不使用底板模板: 各页自由排版, 但必须保持统一的视觉气质（配色/字体/版式语言严格按风格档案, 不得每页风格漂移）。
画面 16:9 横版, 上下留白均衡, 中央内容区信息清晰、层级分明。
不要添加页码、日期、Logo、额外页脚文字（除非本页内容明确要求）。
图像模型只负责排版与视觉设计, 不得自行改写、删减或泛化用户给出的正文信息。"""

        block3 = f"""【本页固定设置】
本页类型: {slide['page_type']}
本页主标题: {slide['title']}"""

        block5 = """【本页禁止项】
不要页码水印; 不要日期栏; 不要额外 Logo; 不要卡通贴纸; 不要低对比浅灰字;
不要把正文挤到画面边缘或溢出; 每页风格必须与全套统一, 不得漂移。"""
        instructions = INSTRUCTIONS_NO_BASEBOARD

    block4 = format_content_block(slide)

    lang = ""
    if language.lower().startswith("zh"):
        lang = "\n【语言】画面全部可见文字使用简体中文（专有名词除外）。"

    blocks: List[str] = [instructions, block1, visual, block3, block4, block5 + lang]
    slot_block = build_slot_block(slide.get("slots") or [])
    if slot_block:
        blocks.append(slot_block)

    return "\n\n".join(blocks).strip() + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Build per-slide five-block prompts (preset OR free-form user style)"
    )
    ap.add_argument("--plan", required=True, help="slides_plan.md path")
    ap.add_argument("--baseboard-desc", default="", help="baseboard_desc.md path")
    ap.add_argument(
        "--style",
        default="",
        help="preset id (academic-blue), style .md path, OR free-form style text",
    )
    ap.add_argument(
        "--style-brief",
        default="",
        help="free-form style description from user (highest priority text)",
    )
    ap.add_argument(
        "--style-brief-file",
        default="",
        help="file containing free-form style description",
    )
    ap.add_argument(
        "--style-profile",
        default="",
        help="path to style_profile.md (user/agent authored archive)",
    )
    ap.add_argument("--out-dir", required=True, help="session output directory")
    args = ap.parse_args()

    plan_path = Path(args.plan)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    prompts_dir = out_dir / "prompts"
    prompts_dir.mkdir(exist_ok=True)

    meta, body = parse_frontmatter(_read(plan_path))
    slides = parse_slides(body)

    visual, default_bb, style_info = resolve_style(
        meta=meta,
        style_arg=args.style,
        style_brief_arg=args.style_brief,
        style_brief_file=args.style_brief_file,
        style_profile_arg=args.style_profile,
        out_dir=out_dir,
    )

    if args.baseboard_desc and Path(args.baseboard_desc).is_file():
        bb_desc = _read(Path(args.baseboard_desc)).strip()
    else:
        existing = out_dir / "baseboard_desc.md"
        if existing.is_file() and not args.baseboard_desc:
            bb_desc = _read(existing).strip()
        elif default_bb and default_bb.strip():
            # 仅预设/风格文件里人工写好的底板描述可作为兜底，且必须由 Agent 用 VL 确认标题样式
            bb_desc = default_bb
            print(
                "[warn] 使用预设/风格文件内置的底板描述; "
                "请 Agent 用 VL（看图或用户描述）确认并补充「标题样式」，否则标题排版可能不准"
            )
        else:
            bb_desc = ""
            print(
                "[info] 无底板模式：未提供 baseboard_desc.md，不再报错。"
                "每页仅靠视觉设计 + 风格档案出图；页间一致性靠风格文字约束（弱于底板模板）。"
            )
    if bb_desc.strip():
        (out_dir / "baseboard_desc.md").write_text(bb_desc + "\n", encoding="utf-8")

    top, bottom, mutable, title_style = split_baseboard_desc(bb_desc)
    baseboard_mode = bool(bb_desc.strip())
    language = meta.get("language", "zh-CN")

    # human-readable style label for plan json
    style_label = (
        args.style_brief
        or meta.get("style_brief")
        or args.style
        or meta.get("style")
        or style_info.get("label")
        or ""
    )

    plan_json = {
        "title": meta.get("title", "presentation"),
        "style": style_label,
        "style_meta": style_info,
        "language": language,
        "slides": slides,
    }
    (out_dir / "slides_plan.json").write_text(
        json.dumps(plan_json, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # keep a copy of plan md if not already inside out_dir
    dest_plan = out_dir / "slides_plan.md"
    if plan_path.resolve() != dest_plan.resolve():
        dest_plan.write_text(_read(plan_path), encoding="utf-8")

    manifest = {
        "instructions": INSTRUCTIONS if baseboard_mode else INSTRUCTIONS_NO_BASEBOARD,
        "baseboard_mode": baseboard_mode,
        "title": plan_json["title"],
        "style_meta": style_info,
        "slides": [],
    }

    for slide in slides:
        no = int(slide["number"])
        prompt = build_prompt(
            slide, top, bottom, mutable, visual, language, title_style, baseboard_mode
        )
        fname = f"slide-{no:02d}.txt"
        (prompts_dir / fname).write_text(prompt, encoding="utf-8")
        manifest["slides"].append(
            {
                "number": no,
                "page_type": slide["page_type"],
                "title": slide["title"],
                "prompt_file": f"prompts/{fname}",
                "image_file": f"images/slide-{no:02d}.png",
                "slots": slide.get("slots", []),
            }
        )
        print(f"[ok] {fname}  {slide['title']}")

    (out_dir / "prompts_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"[done] {len(slides)} prompts → {prompts_dir}")
    print(f"       plan json → {out_dir / 'slides_plan.json'}")
    if (out_dir / "style_profile.md").is_file():
        print(f"       style profile → {out_dir / 'style_profile.md'}")


if __name__ == "__main__":
    main()
