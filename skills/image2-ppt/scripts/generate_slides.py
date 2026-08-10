#!/usr/bin/env python3
"""
Batch generate PPT slide images via Image API (baseboard + five-block prompts).

Protocol choice:
  - Prefer POST /v1/images/edits  (baseboard as reference)  — NOT /v1/responses
  - openai: multipart form (gpt-image-2 etc.)
  - xai:    JSON body with data-URI / URL images

融合自 gpt-image2-ppt-skills (Apache-2.0) 的健壮性与真实图片槽位能力：
  - 瞬态错误分类重试（524/502/503/504/timeout/connection aborted 等），永久错误立即失败
  - 生成后 PNG 宽高比校验，偏离目标比例（默认 ±15%）自动重生，最多 --aspect-retries 次
  - 安全下载：仅 http(s)、50MB 上限、打印 host
  - 真实图片槽位：按真实图宽高比在容器内量体裁衣算槽位 → 生成透明角标 skeleton 参考图
    （只标记"真实图最终覆盖区"，不是图片框）→ 与底板一起作为 edits 参考图；
    最终 PPTX 由 assemble_pptx.py 把真实图作为独立对象按同一坐标后贴（保真）。

全程 API Key（openai / xai），无原生无 Key 通道。
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import requests

try:
    from PIL import Image, ImageDraw  # type: ignore
except ImportError:  # pragma: no cover
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore

SKILL_ROOT = Path(__file__).resolve().parent.parent

REQUEST_TIMEOUT_SECS = 300
MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024  # 50MB

ASPECT_RATIO_VALUES = {
    "16:9": 16 / 9,
    "9:16": 9 / 16,
    "1:1": 1.0,
}

# 真实图片槽位：位置关键词 → 归一化容器 (x, y, w, h)。容器内再按真实图比例 fit。
SLOT_CONTAINERS = {
    "右侧": (0.55, 0.16, 0.40, 0.66),
    "左侧": (0.06, 0.16, 0.40, 0.66),
    "中央": (0.20, 0.18, 0.60, 0.62),
    "居中": (0.20, 0.18, 0.60, 0.62),
    "底部": (0.10, 0.64, 0.80, 0.30),
    "右上": (0.60, 0.14, 0.34, 0.40),
    "左上": (0.06, 0.14, 0.34, 0.40),
    "右下": (0.60, 0.56, 0.34, 0.38),
    "左下": (0.06, 0.56, 0.34, 0.38),
}

SLOT_INSTRUCTION = """
【真实图片槽位 — 必须避让】
本页有 {n} 个真实图片将在后处理阶段由程序贴入, 模型必须为它们留出空间:
{items}
- 参考图中橙色角标标记的区域 = 真实图片最终覆盖区, 它不是图片框、卡片、遮罩或占位块。
- 禁止在这些区域内放置标题、正文、数字、图标、人物或主体内容; 不要在区域边缘画白色/浅色矩形、边框或阴影。
- 槽位区域内的背景必须自然连续（同底色、纸张纹理或轻装饰延续过去）。
- 不要复制、描摹或保留参考图里的角标; 最终页面应看不到任何占位痕迹。
"""

TRANSIENT_MARKERS = (
    "524", "502", "503", "504",
    "timeout", "read timed out", "connection aborted", "remotedisconnected",
    "service unavailable", "temporarily unavailable", "internal_error", "server_error",
    "upstream", "gateway",
)


def load_env() -> None:
    """Load skill-scoped .env only (never walk project parents)."""
    try:
        from dotenv import load_dotenv  # type: ignore
    except ImportError:
        load_dotenv = None  # type: ignore

    if load_dotenv:
        for p in (SKILL_ROOT / ".env", Path(os.environ.get("IMAGE2_PPT_ENV", ""))):
            if p and p.is_file():
                load_dotenv(p, override=False)


def guess_mime(path: Path) -> str:
    mime, _ = mimetypes.guess_type(str(path))
    return mime or "image/png"


def file_to_data_uri(path: Path) -> str:
    raw = path.read_bytes()
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{guess_mime(path)};base64,{b64}"


def is_transient_error(msg: str) -> bool:
    """True if the message looks like a transient upstream failure worth retrying."""
    low = (msg or "").lower()
    return any(marker in low for marker in TRANSIENT_MARKERS)


def read_image_dims(path: Path) -> Tuple[int, int]:
    """读图片宽高。优先 PIL；PNG 回退读文件头；失败返回 (0, 0)。"""
    p = Path(path)
    try:
        if Image is not None:
            with Image.open(p) as im:
                return im.size  # (w, h)
    except Exception:
        pass
    try:
        import struct
        with open(p, "rb") as f:
            head = f.read(24)
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", head[16:24])
            return w, h
    except Exception:
        pass
    return 0, 0


def aspect_acceptable(w: int, h: int, target: str, tolerance: float = 0.15) -> bool:
    if not (w and h) or target not in ASPECT_RATIO_VALUES:
        return True
    expected = ASPECT_RATIO_VALUES[target]
    actual = w / h
    return abs(actual - expected) / expected <= tolerance


def parse_canvas_size(size: str) -> Tuple[int, int]:
    m = re.fullmatch(r"(\d+)\s*[xX]\s*(\d+)", (size or "").strip())
    if m:
        return int(m.group(1)), int(m.group(2))
    return 1536, 1024


def save_image_bytes(data: bytes, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    # normalize to png if jpeg returned
    if out.suffix.lower() in {".jpg", ".jpeg"}:
        try:
            from PIL import Image as _PILImage
            import io

            im = _PILImage.open(io.BytesIO(data))
            png_path = out.with_suffix(".png")
            im.save(png_path, "PNG")
            if png_path != out:
                out.unlink(missing_ok=True)
        except Exception:
            pass


def download_url(url: str) -> bytes:
    """安全下载：仅 http(s)，50MB 上限，打印 host 便于识别异常域。"""
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"拒绝下载非 http(s) 协议的 URL: {url[:80]}")
    print(f"📥 下载图片 host={parsed.netloc} path={parsed.path[:80]}")
    r = requests.get(url, stream=True, timeout=REQUEST_TIMEOUT_SECS)
    r.raise_for_status()
    written = 0
    chunks = []
    for chunk in r.iter_content(chunk_size=8192):
        written += len(chunk)
        if written > MAX_DOWNLOAD_BYTES:
            raise ValueError(f"下载超过 {MAX_DOWNLOAD_BYTES} 字节上限: {url[:80]}")
        chunks.append(chunk)
    return b"".join(chunks)


def extract_image_bytes(payload: Dict[str, Any]) -> bytes:
    data = payload.get("data") or []
    if not data:
        raise RuntimeError(f"No image data in response: {json.dumps(payload)[:500]}")
    item = data[0]
    if item.get("b64_json"):
        return base64.b64decode(item["b64_json"])
    if item.get("url"):
        return download_url(item["url"])
    raise RuntimeError(f"Unrecognized image payload: {item}")


# ---------------------------------------------------------------------------
# 真实图片槽位几何（与 assemble_pptx.py 共享同一套算法）
# ---------------------------------------------------------------------------

def parse_slot_position(text: str) -> Tuple[float, float, float, float]:
    """位置描述 → 归一化容器。支持关键词（右侧/左侧/底部/中央/右上…）或 0.6,0.15,0.35,0.5。"""
    t = (text or "").strip()
    if re.fullmatch(r"[\d.]+\s*,\s*[\d.]+\s*,\s*[\d.]+\s*,\s*[\d.]+", t):
        x, y, w, h = [float(v) for v in re.split(r"\s*,\s*", t)]
        return (x, y, w, h)
    for kw, box in SLOT_CONTAINERS.items():
        if kw in t:
            return box
    return SLOT_CONTAINERS["右侧"]


def fit_rect_contain(img_w: float, img_h: float, box_px: Tuple[float, float, float, float]) -> Tuple[float, float, float, float]:
    """图片完整放入容器并居中（保真，默认）。"""
    bx, by, bw, bh = box_px
    if not (img_w and img_h and bw and bh):
        return box_px
    scale = min(bw / img_w, bh / img_h)
    w, h = img_w * scale, img_h * scale
    return (bx + (bw - w) / 2, by + (bh - h) / 2, w, h)


def fit_rect_cover(img_w: float, img_h: float, box_px: Tuple[float, float, float, float]) -> Tuple[float, float, float, float]:
    """图片铺满容器并居中裁剪。"""
    bx, by, bw, bh = box_px
    if not (img_w and img_h and bw and bh):
        return box_px
    scale = max(bw / img_w, bh / img_h)
    w, h = img_w * scale, img_h * scale
    return (bx + (bw - w) / 2, by + (bh - h) / 2, w, h)


def fit_rect(img_w: float, img_h: float, box_px: Tuple[float, float, float, float], fit: str) -> Tuple[float, float, float, float]:
    return fit_rect_contain(img_w, img_h, box_px) if fit != "cover" else fit_rect_cover(img_w, img_h, box_px)


def build_skeleton(canvas_w: int, canvas_h: int, rects: Sequence[Tuple[float, float, float, float]], out: Path) -> None:
    """透明画布 + 每个槽位四角画短角标（不画闭合矩形、不铺底），存为 PNG。"""
    if Image is None or ImageDraw is None:
        raise RuntimeError("真实图片槽位需要 Pillow: pip install Pillow")
    img = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    L = 26  # 角标臂长
    LW = 6  # 线宽
    color = (255, 90, 0, 235)
    for (x, y, w, h) in rects:
        x, y, w, h = int(round(x)), int(round(y)), int(round(w)), int(round(h))
        draw.line([(x, y), (x + L, y)], fill=color, width=LW)
        draw.line([(x, y), (x, y + L)], fill=color, width=LW)
        draw.line([(x + w, y), (x + w - L, y)], fill=color, width=LW)
        draw.line([(x + w, y), (x + w, y + L)], fill=color, width=LW)
        draw.line([(x, y + h), (x + L, y + h)], fill=color, width=LW)
        draw.line([(x, y + h), (x, y + h - L)], fill=color, width=LW)
        draw.line([(x + w, y + h), (x + w - L, y + h)], fill=color, width=LW)
        draw.line([(x + w, y + h), (x + w, y + h - L)], fill=color, width=LW)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "PNG")


# ---------------------------------------------------------------------------
# ImageClient
# ---------------------------------------------------------------------------

class ImageClient:
    def __init__(
        self,
        provider: str,
        api_key: str,
        base_url: str,
        model: str,
        quality: str = "high",
        size: str = "1536x1024",
        aspect_ratio: str = "16:9",
        resolution: str = "2k",
        timeout: int = 300,
    ):
        self.provider = provider
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.quality = quality
        self.size = size
        self.aspect_ratio = aspect_ratio
        self.resolution = resolution
        self.timeout = timeout

    def _headers_json(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def generate(self, prompt: str, out: Path, n: int = 1) -> List[Path]:
        """Text-to-image via /v1/images/generations."""
        if self.provider == "xai":
            body: Dict[str, Any] = {
                "model": self.model,
                "prompt": prompt,
                "n": n,
                "aspect_ratio": self.aspect_ratio,
                "resolution": self.resolution,
                "response_format": "b64_json",
            }
            r = requests.post(
                f"{self.base_url}/images/generations",
                headers=self._headers_json(),
                json=body,
                timeout=self.timeout,
            )
        else:
            body = {
                "model": self.model,
                "prompt": prompt,
                "n": n,
                "size": self.size,
                "quality": self.quality,
            }
            r = requests.post(
                f"{self.base_url}/images/generations",
                headers=self._headers_json(),
                json=body,
                timeout=self.timeout,
            )
        if r.status_code >= 400:
            raise RuntimeError(f"generations {r.status_code}: {r.text[:800]}")
        payload = r.json()
        paths: List[Path] = []
        items = payload.get("data") or []
        for i, item in enumerate(items):
            if item.get("b64_json"):
                raw = base64.b64decode(item["b64_json"])
            elif item.get("url"):
                raw = download_url(item["url"])
            else:
                continue
            dest = out if n == 1 else out.with_name(f"{out.stem}_v{i+1}{out.suffix}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)
            paths.append(dest)
        if not paths:
            raise RuntimeError("generations returned no images")
        return paths

    def edit(
        self,
        prompt: str,
        images: Sequence[Path],
        out: Path,
        n: int = 1,
        input_fidelity: str = "high",
    ) -> List[Path]:
        """Image edit via /v1/images/edits — core path for baseboard slides."""
        if not images:
            raise ValueError("edit requires at least one reference image")

        if self.provider == "xai":
            return self._edit_xai(prompt, images, out, n)
        return self._edit_openai(prompt, images, out, n, input_fidelity)

    def _edit_xai(
        self, prompt: str, images: Sequence[Path], out: Path, n: int
    ) -> List[Path]:
        # xAI: JSON. single image -> "image", multi -> "images" (max 3)
        imgs = list(images)[:3]
        body: Dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            "n": n,
            "aspect_ratio": self.aspect_ratio,
            "resolution": self.resolution,
            "response_format": "b64_json",
        }
        if len(imgs) == 1:
            body["image"] = {
                "url": file_to_data_uri(imgs[0]),
                "type": "image_url",
            }
        else:
            body["images"] = [
                {"url": file_to_data_uri(p), "type": "image_url"} for p in imgs
            ]
        r = requests.post(
            f"{self.base_url}/images/edits",
            headers=self._headers_json(),
            json=body,
            timeout=self.timeout,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"xai edits {r.status_code}: {r.text[:800]}")
        return self._write_variants(r.json(), out, n)

    def _edit_openai(
        self,
        prompt: str,
        images: Sequence[Path],
        out: Path,
        n: int,
        input_fidelity: str,
    ) -> List[Path]:
        # OpenAI-compatible: multipart form-data
        url = f"{self.base_url}/images/edits"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        data = {
            "model": self.model,
            "prompt": prompt,
            "n": str(n),
            "quality": self.quality,
            "size": self.size,
            "input_fidelity": input_fidelity,
        }
        data["output_format"] = "png"

        files: List[Tuple[str, Tuple[str, Any, str]]] = []
        for p in images:
            fh = open(p, "rb")
            files.append(("image[]", (p.name, fh, guess_mime(p))))
        # Also try singular "image" for single-file gateways
        try:
            if len(images) == 1:
                files = [("image", (images[0].name, open(images[0], "rb"), guess_mime(images[0])))]
            r = requests.post(
                url, headers=headers, data=data, files=files, timeout=self.timeout
            )
        finally:
            for _, file_tuple in files:
                try:
                    file_tuple[1].close()
                except Exception:
                    pass

        if r.status_code >= 400:
            raise RuntimeError(f"openai edits {r.status_code}: {r.text[:800]}")
        return self._write_variants(r.json(), out, n)

    def _write_variants(self, payload: Dict[str, Any], out: Path, n: int) -> List[Path]:
        items = payload.get("data") or []
        paths: List[Path] = []
        out.parent.mkdir(parents=True, exist_ok=True)
        for i, item in enumerate(items):
            if item.get("b64_json"):
                raw = base64.b64decode(item["b64_json"])
            elif item.get("url"):
                raw = download_url(item["url"])
            else:
                continue
            dest = out if (n == 1 and i == 0) else out.with_name(f"{out.stem}_v{i+1}{out.suffix or '.png'}")
            if not dest.suffix:
                dest = dest.with_suffix(".png")
            dest.write_bytes(raw)
            paths.append(dest)
        if not paths:
            raise RuntimeError(f"edits returned no images: {json.dumps(payload)[:400]}")
        # if multiple variants, keep first as canonical name when n>1
        if n > 1 and paths:
            canonical = out if out.suffix else out.with_suffix(".png")
            if paths[0] != canonical:
                canonical.write_bytes(paths[0].read_bytes())
        return paths


def resolve_client(args: argparse.Namespace) -> ImageClient:
    load_env()
    provider = (args.provider or os.environ.get("IMAGE2_PPT_PROVIDER") or "openai").lower()

    if provider == "xai":
        key = os.environ.get("XAI_API_KEY") or os.environ.get("OPENAI_API_KEY")
        if not key:
            raise SystemExit("XAI_API_KEY required for provider=xai")
        base = os.environ.get("XAI_BASE_URL", "https://api.x.ai/v1")
        model = args.model or os.environ.get("IMAGE2_PPT_MODEL") or "grok-imagine-image-quality"
    elif provider == "openai":
        key = os.environ.get("OPENAI_API_KEY")
        if not key:
            raise SystemExit(
                "OPENAI_API_KEY required for provider=openai.\n"
                "请通过系统环境变量或本 skill 目录 .env 配置（见 .env.example）。"
            )
        base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
        if not base.endswith("/v1") and not base.endswith("/v1/"):
            base = base.rstrip("/") + "/v1"
        model = args.model or os.environ.get("IMAGE2_PPT_MODEL") or "gpt-image-2"
    else:
        raise SystemExit(f"Unknown provider: {provider} (use openai|xai)")

    return ImageClient(
        provider=provider,
        api_key=key,
        base_url=base,
        model=model,
        quality=args.quality or os.environ.get("IMAGE2_PPT_QUALITY", "high"),
        size=args.size or os.environ.get("IMAGE2_PPT_SIZE", "1536x1024"),
        aspect_ratio=args.aspect or os.environ.get("IMAGE2_PPT_ASPECT", "16:9"),
        resolution=args.resolution or os.environ.get("IMAGE2_PPT_RESOLUTION", "2k"),
        timeout=args.timeout,
    )


def run_baseboard(args: argparse.Namespace, client: ImageClient) -> None:
    if args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    elif args.prompt:
        prompt = args.prompt
    else:
        raise SystemExit("--mode baseboard needs --prompt or --prompt-file")
    out = Path(args.out)
    paths = client.generate(prompt, out, n=args.n)
    print(f"[ok] baseboard → {paths[0]}")
    for p in paths[1:]:
        print(f"     variant → {p}")


# --- 参考图说明：按传入顺序给每张图编号 + 角色描述，让模型能精确对应 ---
_CN_NUM = ["一", "二", "三", "四", "五", "六", "七", "八"]


def build_ref_manifest(
    refs: Sequence[Path],
    baseboard: Path,
    skel_paths: Sequence[Path],
    extra_refs: Sequence[Path],
) -> str:
    """生成「参考图说明」块，按实际传入顺序给每张图编号 + 角色描述。

    让模型知道：图片1是底板（保持不变），图片2是骨架（避让角标区），图片3是风格参考…
    即使 API 不支持按序号引用，视觉特征描述也能帮模型匹配。
    """
    if not refs:
        return ""
    lines: List[str] = ["【参考图说明 — 按传入顺序，每张图的角色如下】"]
    for i, p in enumerate(refs):
        idx = i + 1
        cn = _CN_NUM[i] if i < len(_CN_NUM) else str(idx)
        name = p.name
        if p == baseboard:
            role = "底板母版 — 保持其顶部/底部装饰完全不变，只编辑中央内容区"
        elif p in list(skel_paths):
            role = "槽位骨架 — 透明画布上的橙色角标标记了真实图片覆盖区，该区域必须留白避让"
        elif p in list(extra_refs):
            role = "风格/内容参考图 — 按提示词中指定的维度（风格/配色/布局/内容保真）参考此图"
        else:
            role = "参考图"
        lines.append(f"图片{idx}（第{cn}张, {name}）: {role}")
    lines.append("请严格按上述对应关系理解每张参考图，不要混淆。")
    return "\n".join(lines) + "\n\n"


def load_jobs(session: Path, only: Optional[List[int]]) -> List[Dict[str, Any]]:
    manifest_path = session / "prompts_manifest.json"
    if manifest_path.is_file():
        man = json.loads(manifest_path.read_text(encoding="utf-8"))
        jobs = man.get("slides") or []
    else:
        jobs = []
        for p in sorted((session / "prompts").glob("slide-*.txt")):
            num = int(p.stem.split("-")[1])
            jobs.append(
                {
                    "number": num,
                    "prompt_file": f"prompts/{p.name}",
                    "image_file": f"images/slide-{num:02d}.png",
                    "title": p.stem,
                }
            )
    if only:
        only_set = set(only)
        jobs = [j for j in jobs if int(j["number"]) in only_set]
    return jobs


def resolve_slot_source(slot: Dict[str, Any], session: Path) -> Optional[Path]:
    src = str(slot.get("source") or "").strip()
    if not src:
        return None
    p = Path(src)
    if p.is_absolute() and p.is_file():
        return p
    for cand in (session / src, Path.cwd() / src):
        if cand.is_file():
            return cand
    return p if p.is_file() else None


def prepare_slots(
    client: ImageClient,
    session: Path,
    job: Dict[str, Any],
    num: int,
) -> Tuple[List[Path], List[Dict[str, Any]], str]:
    """为带真实图片槽位的页生成 skeleton 参考图与提示词追加块。

    Returns (extra_reference_paths, slot_records, slot_prompt_block).
    """
    slots = job.get("slots") or []
    if not slots:
        return [], [], ""

    refs_dir = session / "references"
    refs_dir.mkdir(exist_ok=True)
    canvas_w, canvas_h = parse_canvas_size(client.size)
    records: List[Dict[str, Any]] = []
    rects: List[Tuple[float, float, float, float]] = []
    skeleton_paths: List[Path] = []
    items: List[str] = []

    for slot in slots:
        src = resolve_slot_source(slot, session)
        if src is None:
            raise RuntimeError(
                f"slide-{num:02d} 槽位图片不存在: {slot.get('source')}"
            )
        iw, ih = read_image_dims(src)
        if not (iw and ih):
            iw, ih = 4, 3  # 未知比例兜底
        box_norm = parse_slot_position(slot.get("position", ""))
        box_px = (
            box_norm[0] * canvas_w,
            box_norm[1] * canvas_h,
            box_norm[2] * canvas_w,
            box_norm[3] * canvas_h,
        )
        fit = (slot.get("fit") or "contain").lower()
        if fit not in ("contain", "cover"):
            fit = "contain"
        rect = fit_rect(iw, ih, box_px, fit)
        rects.append(rect)
        sid = str(slot.get("id") or f"slot{len(records) + 1}")
        records.append(
            {
                "id": sid,
                "source": str(src.resolve()),
                "position": slot.get("position", "右侧"),
                "box_norm": [round(v, 4) for v in box_norm],
                "box_px": [round(v, 1) for v in box_px],
                "rect_px": [round(v, 1) for v in rect],
                "fit": fit,
            }
        )
        skel = refs_dir / f"slide-{num:02d}-skeleton-{sid}.png"
        build_skeleton(canvas_w, canvas_h, [rect], skel)
        skeleton_paths.append(skel)
        items.append(f"- {sid}: {slot.get('position', '右侧')} ({fit})")

    block = SLOT_INSTRUCTION.format(n=len(slots), items="\n".join(items)).strip() + "\n"
    return skeleton_paths, records, block


def process_one(
    client: ImageClient,
    session: Path,
    job: Dict[str, Any],
    baseboard: Path,
    extra_refs: List[Path],
    n: int,
    force: bool,
    retries: int,
    aspect_retries: int,
    aspect_tolerance: float,
) -> Tuple[int, str, str, Optional[List[Dict[str, Any]]]]:
    num = int(job["number"])
    prompt_path = session / job["prompt_file"]
    out_path = session / job.get("image_file", f"images/slide-{num:02d}.png")
    if out_path.is_file() and not force and n == 1:
        return num, "skip", str(out_path), None
    if not prompt_path.is_file():
        return num, "error", f"missing prompt {prompt_path}", None

    prompt = prompt_path.read_text(encoding="utf-8")
    refs: List[Path] = ([baseboard] if baseboard else []) + extra_refs

    # --- 真实图片槽位：skeleton 参考图 + 避让指令 ---
    slot_records: Optional[List[Dict[str, Any]]] = None
    try:
        skel_paths, slot_records, slot_block = prepare_slots(client, session, job, num)
        if slot_block:
            prompt = prompt + "\n\n" + slot_block
            refs = ([baseboard] if baseboard else []) + skel_paths + extra_refs
    except Exception as e:
        return num, "error", f"槽位准备失败: {e}", None

    # 参考图说明：按传入顺序编号 + 角色描述，插入 prompt 最前面
    ref_manifest = build_ref_manifest(refs, baseboard, skel_paths, extra_refs)
    if ref_manifest:
        prompt = ref_manifest + prompt

    # 生成：外层比例重生，内层瞬态重试
    last_err = ""
    for ratio_attempt in range(aspect_retries + 1):
        working_prompt = prompt
        if ratio_attempt:
            working_prompt += (
                "\n\n【画面比例 -- 强制】必须是 16:9 横版宽屏 "
                "(landscape orientation, width clearly greater than height), "
                "绝对不要方图或竖图。"
            )
        for attempt in range(1, retries + 1):
            try:
                if refs:
                    paths = client.edit(working_prompt, refs, out_path, n=n)
                else:
                    # 无底板/无参考图：退化为文生图（/v1/images/generations）
                    paths = client.generate(working_prompt, out_path, n=n)
                primary = paths[0]
                w, h = read_image_dims(primary)
                if (
                    n == 1
                    and ratio_attempt < aspect_retries
                    and not aspect_acceptable(w, h, client.aspect_ratio, aspect_tolerance)
                ):
                    print(
                        f"📐 slide-{num:02d} 尺寸 {w}x{h} 比例偏离目标 "
                        f"{client.aspect_ratio}，自动重生 ({ratio_attempt + 1}/{aspect_retries})"
                    )
                    try:
                        os.remove(primary)
                    except OSError:
                        pass
                    break  # 外层重新生成
                return num, "ok", str(primary), slot_records
            except Exception as e:
                last_err = str(e)
                msg = last_err[:200]
                if attempt < retries and is_transient_error(msg):
                    print(
                        f"(!) [slide-{num:02d}] 第 {attempt} 次失败({msg})，"
                        f"{min(2 ** attempt, 20)}s 后重试"
                    )
                    time.sleep(min(2 ** attempt, 20))
                    continue
                return num, "error", last_err, None
    return num, "error", last_err or "aspect retries exhausted", None


def run_session(args: argparse.Namespace, client: ImageClient) -> None:
    session = Path(args.session)
    if not session.is_dir():
        raise SystemExit(f"session not found: {session}")

    baseboard = Path(args.baseboard) if args.baseboard else session / "baseboard.png"
    if not baseboard.is_file():
        if args.baseboard:
            raise SystemExit(f"baseboard not found: {baseboard}")
        baseboard = None
        print(
            "[info] 无底板模式：未找到 baseboard.png，不传底板参考图，仅靠 prompt 出图。"
        )

    only = None
    if args.only:
        only = []
        for part in args.only.split(","):
            part = part.strip()
            if not part:
                continue
            only.append(int(part))

    jobs = load_jobs(session, only)
    if not jobs:
        raise SystemExit("No prompt jobs. Run build_prompts.py first.")

    extra_refs = [Path(p) for p in (args.ref or [])]
    for p in extra_refs:
        if not p.is_file():
            raise SystemExit(f"ref image not found: {p}")

    (session / "images").mkdir(exist_ok=True)
    meta_path = session / "metadata.json"
    if meta_path.is_file():
        metadata = json.loads(meta_path.read_text(encoding="utf-8"))
    else:
        metadata = {
            "title": "",
            "provider": client.provider,
            "model": client.model,
            "baseboard": str(baseboard) if baseboard else "",
            "canvas": list(parse_canvas_size(client.size)),
            "slides": {},
        }
    metadata["provider"] = client.provider
    metadata["model"] = client.model
    metadata["canvas"] = list(parse_canvas_size(client.size))

    print(f"[info] provider={client.provider} model={client.model} jobs={len(jobs)}")
    results = []
    conc = max(1, args.concurrency)

    def _work(job: Dict[str, Any]):
        return process_one(
            client,
            session,
            job,
            baseboard,
            extra_refs,
            args.n,
            args.force,
            args.retries,
            args.aspect_retries,
            args.aspect_tolerance,
        )

    if conc == 1:
        for job in jobs:
            res = _work(job)
            results.append(res)
            num, status, info, _ = res
            print(f"[{status}] slide-{num:02d} {info}")
    else:
        with ThreadPoolExecutor(max_workers=conc) as ex:
            futs = {ex.submit(_work, j): j for j in jobs}
            for fut in as_completed(futs):
                res = fut.result()
                results.append(res)
                num, status, info, _ = res
                print(f"[{status}] slide-{num:02d} {info}")

    for num, status, info, slot_records in results:
        key = str(num)
        entry = metadata.setdefault("slides", {}).setdefault(key, {})
        entry.update(
            {
                "number": num,
                "status": status,
                "image": info if status in {"ok", "skip"} else entry.get("image", ""),
                "error": info if status == "error" else "",
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
        )
        if slot_records:
            entry["slots"] = slot_records
    meta_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")

    errors = [r for r in results if r[1] == "error"]
    if errors:
        print(f"[warn] {len(errors)} failed", file=sys.stderr)
        sys.exit(2)
    print("[done] all slides ready")


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate baseboard or slide images (baseboard + edits)")
    ap.add_argument("--mode", choices=["slides", "baseboard"], default="slides")
    ap.add_argument("--session", help="session directory with prompts/")
    ap.add_argument("--baseboard", help="baseboard image path")
    ap.add_argument("--ref", action="append", default=[], help="extra reference images")
    ap.add_argument("--only", help="comma-separated slide numbers, e.g. 1,3")
    ap.add_argument("--provider", choices=["openai", "xai"], default=None)
    ap.add_argument("--model", default=None)
    ap.add_argument("--quality", default=None)
    ap.add_argument("--size", default=None)
    ap.add_argument("--aspect", default=None)
    ap.add_argument("--resolution", default=None)
    ap.add_argument("--n", type=int, default=1, help="variants per page")
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--retries", type=int, default=3, help="瞬态错误重试次数")
    ap.add_argument("--aspect-retries", type=int, default=2, help="比例偏离自动重生次数")
    ap.add_argument("--aspect-tolerance", type=float, default=0.15, help="宽高比容忍度(±)")
    ap.add_argument("--timeout", type=int, default=300)
    # baseboard mode
    ap.add_argument("--prompt", default="")
    ap.add_argument("--prompt-file", default="")
    ap.add_argument("--out", default="baseboard.png")
    args = ap.parse_args()

    client = resolve_client(args)
    if args.mode == "baseboard":
        run_baseboard(args, client)
    else:
        if not args.session:
            raise SystemExit("--session required for slides mode")
        run_session(args, client)


if __name__ == "__main__":
    main()
