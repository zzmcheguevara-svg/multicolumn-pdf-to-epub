"""
Direct Surya MPS Local OCR Worker & Bridge (`news.local_ocr_worker`).

Executes Surya 0.17.1 (`LayoutPredictor`, `DetectionPredictor`, `RecognitionPredictor`)
inside a configured external OCR Python virtual environment (`OCR_VENV_PYTHON`)
with Apple Silicon MPS enabled, bypassing the broken `d1-3b` assertion in `ocr/scripts/uach_adapter.py`.
Can be run either as a CLI worker inside `venv-ocr` or imported from `.venv` to dispatch batch jobs.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

_OCR_ENV = os.environ.get("OCR_VENV_PYTHON", "").strip()
OCR_VENV_PYTHON = Path(_OCR_ENV) if _OCR_ENV else Path("/nonexistent_ocr_venv")
MODEL_CACHE_ROOT = os.environ.get("SURYA_MODEL_CACHE", str(Path.home() / ".cache/surya"))


def is_surya_available() -> bool:
    """Return True if venv-ocr Python and Surya model cache directory are available."""
    return OCR_VENV_PYTHON.is_file() and Path(MODEL_CACHE_ROOT).exists()


def _surya_env() -> Dict[str, str]:
    env = os.environ.copy()
    env.update({
        "MODEL_CACHE_DIR": MODEL_CACHE_ROOT,
        "HF_HOME": MODEL_CACHE_ROOT,
        "TORCH_HOME": MODEL_CACHE_ROOT,
        "TORCH_DEVICE": "mps",
        "PYTORCH_ENABLE_MPS_FALLBACK": "0",
    })
    return env


def run_surya_tasks(
    tasks: List[Dict[str, Any]],
    cache_dir: Optional[Path] = None,
    timeout_sec: int = 3600,
) -> Dict[str, Dict[str, Any]]:
    """
    Dispatch a list of Surya OCR page tasks to `venv-ocr` in a single persistent worker process.

    Each task dict must have:
      - `pdf_path`: str
      - `page_1`: int (1-based PDF page index)
      - `mode`: "header_strip" | "full"
      - `dpi`: int (optional, default 150 for header_strip, 200 for full)
    Returns mapping `"<pdf_path>#<page_1>#<mode>" -> result_dict`.
    """
    if not tasks:
        return {}
    if not is_surya_available():
        raise RuntimeError(f"Surya venv-ocr not available at {OCR_VENV_PYTHON}")

    results: Dict[str, Dict[str, Any]] = {}
    pending: List[Dict[str, Any]] = []

    cache_root = Path(cache_dir) if cache_dir else None
    if cache_root:
        cache_root.mkdir(parents=True, exist_ok=True)

    for task in tasks:
        pdf_p = str(Path(task["pdf_path"]).resolve())
        page_1 = int(task["page_1"])
        mode = task.get("mode", "full")
        dpi = int(task.get("dpi", 150 if mode == "header_strip" else 200))
        key = f"{pdf_p}#{page_1}#{mode}"

        cache_file = None
        if cache_root:
            pdf_sig = hashlib.sha1(f"{pdf_p}:{Path(pdf_p).stat().st_size}".encode()).hexdigest()[:12]
            cache_file = cache_root / f"surya_{pdf_sig}_p{page_1}_{mode}_{dpi}.json"
            if cache_file.is_file() and cache_file.stat().st_size > 10:
                try:
                    results[key] = json.loads(cache_file.read_text(encoding="utf-8"))
                    continue
                except Exception:
                    pass

        pending.append({
            "key": key,
            "pdf_path": pdf_p,
            "page_1": page_1,
            "mode": mode,
            "dpi": dpi,
            "cache_file": str(cache_file) if cache_file else None,
        })

    if not pending:
        return results

    with tempfile.TemporaryDirectory(prefix="surya_batch_") as tmpdir:
        in_json = Path(tmpdir) / "tasks.json"
        out_json = Path(tmpdir) / "results.json"
        in_json.write_text(json.dumps({"tasks": pending}, ensure_ascii=False), encoding="utf-8")

        cmd = [
            str(OCR_VENV_PYTHON),
            "-B",
            str(Path(__file__).resolve()),
            "--input",
            str(in_json),
            "--output",
            str(out_json),
        ]
        proc = subprocess.run(
            cmd,
            env=_surya_env(),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
        if proc.returncode != 0 or not out_json.is_file():
            raise RuntimeError(
                f"Surya worker failed (rc={proc.returncode}): {proc.stderr[-1000:] or proc.stdout[-1000:]}"
            )

        worker_out = json.loads(out_json.read_text(encoding="utf-8"))
        for k, val in worker_out.items():
            results[k] = val

    return results


# ---------------------------------------------------------------------------
# Worker entrypoint (runs inside venv-ocr with surya + torch MPS)
# ---------------------------------------------------------------------------

def _execute_worker(input_path: Path, output_path: Path) -> None:
    import pypdfium2 as pdfium
    import torch
    from surya.detection import DetectionPredictor
    from surya.foundation import FoundationPredictor
    from surya.recognition import RecognitionPredictor
    from surya.settings import settings

    payload = json.loads(input_path.read_text(encoding="utf-8"))
    tasks: List[Dict[str, Any]] = payload.get("tasks", [])
    if not tasks:
        output_path.write_text("{}", encoding="utf-8")
        return

    assert torch.backends.mps.is_available(), "Apple Silicon MPS backend is required"

    det = DetectionPredictor()
    rec_foundation = FoundationPredictor()
    rec = RecognitionPredictor(rec_foundation)

    needs_full = any(t.get("mode", "full") == "full" for t in tasks)
    layout_pred = None
    if needs_full:
        from surya.layout import LayoutPredictor
        layout_foundation = FoundationPredictor(checkpoint=settings.LAYOUT_MODEL_CHECKPOINT)
        layout_pred = LayoutPredictor(layout_foundation)

    docs: Dict[str, Any] = {}
    out_results: Dict[str, Any] = {}

    def _get_doc(pdf_path: str):
        if pdf_path not in docs:
            docs[pdf_path] = pdfium.PdfDocument(pdf_path)
        return docs[pdf_path]

    def _render_page(page, dpi: int, max_dim: int = 3400):
        pdf_w, pdf_h = page.get_size()
        scale = dpi / 72.0
        longest = max(pdf_w, pdf_h) * scale
        if longest > max_dim and longest > 0:
            scale = max_dim / max(pdf_w, pdf_h)
        bmp = page.render(scale=scale)
        pil_img = bmp.to_pil().convert("RGB")
        try:
            bmp.close()
        except Exception:
            pass
        return pil_img, (float(pdf_w), float(pdf_h))

    # Process header_strip tasks in small batches for high throughput
    import re as _re
    _tag_re = _re.compile(r"<[^>]+>")
    strip_tasks = [t for t in tasks if t.get("mode") == "header_strip"]
    for i in range(0, len(strip_tasks), 8):
        chunk = strip_tasks[i : i + 8]
        imgs = []
        meta = []
        for t in chunk:
            doc = _get_doc(t["pdf_path"])
            p_idx = int(t["page_1"]) - 1
            if p_idx < 0 or p_idx >= len(doc):
                continue
            img, pdf_sz = _render_page(doc[p_idx], int(t.get("dpi", 115)), max_dim=1450)
            crop_h = max(36, int(img.height * 0.14))
            strip = img.crop((0, 0, img.width, crop_h))
            img.close()
            imgs.append(strip)
            meta.append((t, pdf_sz))

        if imgs:
            preds = rec(
                imgs,
                det_predictor=det,
                recognition_batch_size=16,
                detection_batch_size=1,
                sort_lines=True,
                math_mode=False,
            )
            for (t, _pdf_sz), pred in zip(meta, preds):
                lines = [
                    _tag_re.sub(" ", getattr(ln, "text", "")).strip()
                    for ln in getattr(pred, "text_lines", [])
                    if getattr(ln, "text", "").strip()
                ]
                lines = [_re.sub(r"\s+", " ", x).strip() for x in lines if x]
                res_obj = {
                    "page_1": int(t["page_1"]),
                    "mode": "header_strip",
                    "engine": "surya_mps",
                    "lines": lines,
                    "header_text": "\n".join(lines),
                }
                out_results[t["key"]] = res_obj
                if t.get("cache_file"):
                    Path(t["cache_file"]).write_text(json.dumps(res_obj, ensure_ascii=False), encoding="utf-8")
            for simg in imgs:
                simg.close()
        gc.collect()

    # Process full-page layout + OCR tasks:
    # Run LayoutPredictor + DetectionPredictor once per page, filter out Figure/Table/speck
    # boxes and cap each Text block to its top 18 lines (estimating full word_count via line ratio),
    # then pass pre-filtered `bboxes` to RecognitionPredictor with recognition_batch_size=64.
    full_tasks = [t for t in tasks if t.get("mode", "full") == "full"]
    for idx_ft, t in enumerate(full_tasks, 1):
        doc = _get_doc(t["pdf_path"])
        p_idx = int(t["page_1"]) - 1
        if p_idx < 0 or p_idx >= len(doc):
            continue
        img, (pdf_w, pdf_h) = _render_page(doc[p_idx], int(t.get("dpi", 200)), max_dim=1900)
        img_w, img_h = img.size

        layout_res = layout_pred([img], batch_size=1)[0]
        det_res = det([img], batch_size=1)[0]

        blocks: List[Dict[str, Any]] = []
        for box in sorted(layout_res.bboxes, key=lambda b: b.position):
            b = box.bbox
            bx0 = max(0, min(img_w, int(b[0])))
            by0 = max(0, min(img_h, int(b[1])))
            bx1 = max(0, min(img_w, math.ceil(b[2])))
            by1 = max(0, min(img_h, math.ceil(b[3])))
            if bx1 <= bx0 or by1 <= by0:
                continue
            nx = bx0 / float(img_w)
            ny = by0 / float(img_h)
            nw = (bx1 - bx0) / float(img_w)
            nh = (by1 - by0) / float(img_h)
            pdf_top_y = round(pdf_h * (1.0 - ny), 2)
            pdf_min_x = round(pdf_w * nx, 2)

            blocks.append({
                "bbox": [bx0, by0, bx1, by1],
                "x": round(nx, 4),
                "topY": round(ny, 4),
                "w": round(nw, 4),
                "h": round(nh, 4),
                "pdf_top_y": pdf_top_y,
                "pdf_min_x": pdf_min_x,
                "position": int(box.position),
                "label": str(box.label),
                "layout_confidence": round(float(getattr(box, "confidence", 0.0) or 0.0), 4),
                "det_line_count": 0,
                "text": "",
                "lines": [],
            })

        # Assign detected line boxes to layout blocks, keeping all headline/header boxes + top 18 lines per Text block
        block_det_boxes: Dict[int, List[Tuple[float, List[int]]]] = {}
        for db in getattr(det_res, "bboxes", []):
            lb = getattr(db, "bbox", None)
            if not lb or len(lb) < 4:
                continue
            x0, y0, x1, y1 = int(lb[0]), int(lb[1]), int(math.ceil(lb[2])), int(math.ceil(lb[3]))
            if (x1 - x0) < 12 or (y1 - y0) < 6:
                continue
            cx = (x0 + x1) * 0.5
            cy = (y0 + y1) * 0.5
            hit_idx = None
            for b_i, blk in enumerate(blocks):
                bx0, by0, bx1, by1 = blk["bbox"]
                if (bx0 - 6) <= cx <= (bx1 + 6) and (by0 - 6) <= cy <= (by1 + 6):
                    hit_idx = b_i
                    break
            if hit_idx is None:
                continue
            blk_lbl = blocks[hit_idx]["label"]
            if blk_lbl in {"Picture", "Figure", "Table"}:
                continue
            blocks[hit_idx]["det_line_count"] += 1
            block_det_boxes.setdefault(hit_idx, []).append((cy, [x0, y0, x1, y1]))

        kept_bboxes: List[List[int]] = []
        kept_owner: List[int] = []
        # Priority pass: headlines & section headers first (preserve short words), then wide prose lines (skip tiny map labels < 60px)
        for b_i, blk in enumerate(blocks):
            if blk["label"] not in {"Title", "SectionHeader", "Section-header", "PageHeader"}:
                continue
            for _, lbox in sorted(block_det_boxes.get(b_i, []), key=lambda z: (z[0], z[1][0])):
                kept_bboxes.append(lbox)
                kept_owner.append(b_i)
        for b_i, blk in enumerate(blocks):
            if blk["label"] in {"Title", "SectionHeader", "Section-header", "PageHeader", "Caption"}:
                continue
            wide_lines = [z for z in block_det_boxes.get(b_i, []) if (z[1][2] - z[1][0]) >= 60]
            for _, lbox in sorted(wide_lines, key=lambda z: (z[0], z[1][0]))[:12]:
                if len(kept_bboxes) >= 110:
                    break
                kept_bboxes.append(lbox)
                kept_owner.append(b_i)
            if len(kept_bboxes) >= 110:
                break

        if kept_bboxes:
            rec_pred = rec(
                [img],
                bboxes=[kept_bboxes],
                recognition_batch_size=64,
                sort_lines=False,
                math_mode=False,
            )[0]
            for b_i, ln in zip(kept_owner, getattr(rec_pred, "text_lines", [])):
                raw_txt = (getattr(ln, "text", "") or "").strip()
                txt = _re.sub(r"\s+", " ", _tag_re.sub(" ", raw_txt)).strip()
                if not txt:
                    continue
                lb = getattr(ln, "bbox", None) or kept_bboxes[0]
                blocks[b_i]["lines"].append({
                    "text": txt,
                    "confidence": round(float(getattr(ln, "confidence", 0.0) or 0.0), 4),
                    "_y": (float(lb[1]) + float(lb[3])) * 0.5,
                    "_x": float(lb[0]),
                })

        for blk in blocks:
            if blk["lines"]:
                blk["lines"].sort(key=lambda item: (round(item["_y"], 1), item["_x"]))
                for item in blk["lines"]:
                    item.pop("_y", None)
                    item.pop("_x", None)
                blk["text"] = "\n".join(x["text"] for x in blk["lines"])

        img.close()
        res_obj = {
            "page_1": int(t["page_1"]),
            "mode": "full",
            "engine": "surya_mps",
            "image_size": [img_w, img_h],
            "pdf_size": [pdf_w, pdf_h],
            "blocks": blocks,
        }
        out_results[t["key"]] = res_obj
        if t.get("cache_file"):
            Path(t["cache_file"]).write_text(json.dumps(res_obj, ensure_ascii=False), encoding="utf-8")
        if idx_ft % 5 == 0 or idx_ft == len(full_tasks):
            print(f"[surya_worker] full {idx_ft}/{len(full_tasks)} cached", flush=True)
        if idx_ft % 10 == 0:
            gc.collect()
            if torch.backends.mps.is_available():
                try:
                    torch.mps.empty_cache()
                except Exception:
                    pass

    for d in docs.values():
        try:
            d.close()
        except Exception:
            pass

    if torch.backends.mps.is_available():
        try:
            torch.mps.empty_cache()
        except Exception:
            pass

    output_path.write_text(json.dumps(out_results, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Surya MPS batch OCR worker")
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    _execute_worker(Path(args.input), Path(args.output))
