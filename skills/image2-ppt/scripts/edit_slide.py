#!/usr/bin/env python3
"""Edit a single slide image via /v1/images/edits.

支持两种修改方式（可组合）：
  --instruction "自然语言改法…"                自由描述
  --element-updates '{"title": {"content": "新标题"}}'   元素级（title/takeaway/bullets）

元素级更新会自动读 slides_plan.json 里的本页 slide_spec，拼出精确修改指令：
  将标题「旧」改为「新」；其余不变
每次编辑前自动备份原图，并写入 metadata.json 的 edits 版本历史；支持回滚：
  --rollback N --to-version K   恢复该页第 K 次编辑前的版本（1 = 原始图）
  --list-versions N             查看该页编辑历史
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

# allow `python edit_slide.py` from any cwd
sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_slides import ImageClient, resolve_client  # noqa: E402


EDIT_WRAPPER = """【精确修改指令】
在保持整体版式、配色、字体层级与底板顶底装饰完全不变的前提下, 仅执行以下修改:
{instruction}

【硬约束】
- 不要重画整页, 除非修改明确要求
- 不要改动顶部与底部母版装饰
- 不要新增页码/日期/Logo
- 未点名的文字与卡片一律保持原样
- 画面仍为 16:9 横版汇报页
"""


def load_plan_spec(session: Path, num: int) -> Dict[str, Any]:
    """从 slides_plan.json 取该页 slide_spec（title / bullets / takeaway）。"""
    plan = session / "slides_plan.json"
    if not plan.is_file():
        return {}
    try:
        data = json.loads(plan.read_text(encoding="utf-8"))
        for s in data.get("slides", []):
            if int(s.get("number", -1)) == num:
                return {
                    "title": s.get("title", ""),
                    "bullets": s.get("content_lines", []),
                    "takeaway": s.get("takeaway", ""),
                }
    except Exception:
        pass
    return {}


def build_instruction_from_updates(updates: Dict[str, Any], spec: Dict[str, Any]) -> str:
    """把元素级更新翻译成修改指令；spec 用于引用旧内容。"""
    parts: List[str] = []
    for key, val in updates.items():
        content = val.get("content") if isinstance(val, dict) else val
        if key == "title":
            old = spec.get("title", "")
            parts.append(f"将本页主标题从「{old}」改为「{content}」" if old else f"将本页主标题改为「{content}」")
        elif key == "takeaway":
            old = spec.get("takeaway", "")
            parts.append(f"将结论强调改为「{content}」" if not old else f"将结论强调从「{old}」改为「{content}」")
        elif key == "bullets":
            new_lines = content if isinstance(content, list) else [str(content)]
            parts.append("将正文要点改为: " + "；".join(str(x) for x in new_lines))
        else:
            parts.append(f"将「{key}」改为「{content}」")
    return "；".join(parts) + "；其余文字、卡片、布局、配色与底板装饰完全保持原样。"


def load_meta(session: Path) -> Dict[str, Any]:
    meta_path = session / "metadata.json"
    if meta_path.is_file():
        try:
            return json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"slides": {}}


def save_meta(session: Path, meta: Dict[str, Any]) -> None:
    (session / "metadata.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def do_rollback(session: Path, num: int, to_version: int) -> None:
    images_dir = session / "images"
    meta = load_meta(session)
    slide_meta = meta.get("slides", {}).get(str(num), {})
    history = slide_meta.get("edits", [])
    if not history:
        raise SystemExit(f"slide-{num:02d} 没有编辑历史，无法回滚")
    if to_version < 1 or to_version > len(history):
        raise SystemExit(
            f"--to-version 需在 1..{len(history)} 之间 (1 = 第 1 次编辑前, 即原始图)"
        )
    backup_name = history[to_version - 1].get("backup", "")
    backup = images_dir / backup_name
    if not backup.is_file():
        raise SystemExit(f"备份不存在: {backup}")
    target = images_dir / f"slide-{num:02d}.png"
    shutil.copy2(backup, target)
    print(f"[ok] slide-{num:02d} 已回滚到第 {to_version} 次编辑前的版本")
    print(f"     restored from {backup.name}")


def list_versions(session: Path, num: int) -> None:
    meta = load_meta(session)
    history = meta.get("slides", {}).get(str(num), {}).get("edits", [])
    if not history:
        print(f"slide-{num:02d} 暂无编辑历史")
        return
    print(f"slide-{num:02d} 编辑历史 ({len(history)} 次):")
    for i, e in enumerate(history, start=1):
        print(
            f"  v{i}\t{e.get('at', '')}\t{e.get('instruction', '')[:60]}"
            f"\t备份: {e.get('backup', '')}"
        )


def main() -> None:
    ap = argparse.ArgumentParser(description="Edit one slide via image edits API")
    ap.add_argument("--session", required=True)
    ap.add_argument("--slide", type=int, required=True)
    ap.add_argument("--instruction", default="", help="natural-language edit instruction")
    ap.add_argument(
        "--element-updates",
        default="",
        help='element-level updates JSON, e.g. \'{"title": {"content": "新标题"}}\' '
        "(keys: title / bullets / takeaway)",
    )
    ap.add_argument("--rollback", action="store_true", help="rollback this slide")
    ap.add_argument("--to-version", type=int, default=0, help="version to restore (1 = original)")
    ap.add_argument("--list-versions", action="store_true", help="print edit history")
    ap.add_argument("--provider", choices=["openai", "xai"], default=None)
    ap.add_argument("--model", default=None)
    ap.add_argument("--quality", default=None)
    ap.add_argument("--size", default=None)
    ap.add_argument("--aspect", default=None)
    ap.add_argument("--resolution", default=None)
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--source", default="", help="override source image path")
    args = ap.parse_args()

    session = Path(args.session)
    num = args.slide

    # --- 回滚 / 查看历史：不需要 API ---
    if args.list_versions:
        list_versions(session, num)
        return
    if args.rollback:
        if args.to_version < 1:
            raise SystemExit("--rollback 需要 --to-version K (K>=1)")
        do_rollback(session, num, args.to_version)
        return

    # --- 编辑：需要 API key ---
    instruction = args.instruction.strip()
    if args.element_updates:
        try:
            updates = json.loads(args.element_updates)
        except json.JSONDecodeError as e:
            raise SystemExit(f"--element-updates 不是合法 JSON: {e}") from e
        if not isinstance(updates, dict):
            raise SystemExit("--element-updates 需为 JSON 对象")
        spec = load_plan_spec(session, num)
        auto = build_instruction_from_updates(updates, spec)
        instruction = (instruction + "；" + auto) if instruction else auto
    if not instruction:
        raise SystemExit("需要 --instruction 或 --element-updates")

    # argparse namespace compatibility with resolve_client
    args.n = 1  # type: ignore
    client: ImageClient = resolve_client(args)

    src = Path(args.source) if args.source else session / "images" / f"slide-{num:02d}.png"
    if not src.is_file():
        raise SystemExit(f"source slide not found: {src}")

    # version backup
    images_dir = session / "images"
    images_dir.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    backup = images_dir / f"slide-{num:02d}_bak_{stamp}{src.suffix}"
    shutil.copy2(src, backup)

    prompt = EDIT_WRAPPER.format(instruction=instruction)
    out = images_dir / f"slide-{num:02d}.png"
    paths = client.edit(prompt, [src], out, n=1)
    print(f"[ok] edited slide-{num:02d} → {paths[0]}")
    print(f"     backup → {backup.name}")

    meta = load_meta(session)
    slide_meta = meta.setdefault("slides", {}).setdefault(str(num), {})
    history = slide_meta.setdefault("edits", [])
    history.append(
        {
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "instruction": instruction,
            "backup": str(backup.name),
            "image": str(out),
        }
    )
    slide_meta["image"] = str(out)
    slide_meta["status"] = "edited"
    save_meta(session, meta)
    print(f"[info] 当前为该页第 {len(history)} 个版本 (v{len(history)} 对应第 {len(history)} 次编辑前)")


if __name__ == "__main__":
    main()
