"""ONNX Runtime inference wrappers for builtin OCR, Formula, and Embedding models (spec 1.2 #3, 4.1, 10.2)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image


def select_ort_providers(tier: str = "lite_cpu") -> list[str]:
    import onnxruntime as ort

    avail = set(ort.get_available_providers())
    if tier == "pro_local":
        preferred = [
            p
            for p in ("CUDAExecutionProvider", "DmlExecutionProvider", "CoreMLExecutionProvider")
            if p in avail
        ]
        return [*preferred, "CPUExecutionProvider"]
    return ["CPUExecutionProvider"]


class PaddleOnnxOcr:
    """Zero-PyTorch PaddleOCR ONNX detector + recognizer."""

    def __init__(self, model_dir: Path, files_map: dict[str, str], tier: str = "lite_cpu", model_id: str = "paddle_onnx"):
        import onnxruntime as ort

        self.model_id = model_id
        providers = select_ort_providers(tier)
        det_p = model_dir / files_map["det"]
        rec_p = model_dir / files_map["rec"]
        dict_p = model_dir / files_map["dict"]
        self.det_sess = ort.InferenceSession(str(det_p), providers=providers)
        self.rec_sess = ort.InferenceSession(str(rec_p), providers=providers)
        raw_chars = dict_p.read_text(encoding="utf-8").splitlines()
        # ppu-paddle-ocr dict.txt has blank/fullwidth-space at index 0; index i maps directly to raw_chars[i]
        self.charset = raw_chars

    def __call__(self, image_bytes: bytes) -> str:
        with Image.open(io.BytesIO(image_bytes)) as raw_im:
            im = raw_im.convert("RGB")
        w, h = im.size
        # Downscale huge scans to max 1600px on long side for fast deterministic CPU inference
        max_side = 1600
        if max(w, h) > max_side:
            sc = max_side / float(max(w, h))
            w, h = max(32, int(w * sc)), max(32, int(h * sc))
            im = im.resize((w, h), Image.Resampling.BILINEAR)

        nw = max(32, int(round(w / 32)) * 32)
        nh = max(32, int(round(h / 32)) * 32)
        resized = im.resize((nw, nh), Image.Resampling.BILINEAR)
        arr = np.asarray(resized, dtype=np.float32) / 255.0
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        chw = np.transpose((arr - mean) / std, (2, 0, 1))[:, :, :][None, ...]
        # BGR channel order for Paddle models
        chw = chw[:, ::-1, :, :]

        det_in = self.det_sess.get_inputs()[0].name
        prob = self.det_sess.run(None, {det_in: np.ascontiguousarray(chw)})[0][0, 0]
        boxes = self._boxes_from_bitmap(prob)
        if not boxes:
            # Try recognizing whole image if single cropped line
            if h <= 96:
                return self._rec_crop(im)
            return ""

        sy, sx = h / float(nh), w / float(nw)
        lines: list[str] = []
        for x0, y0, x1, y1 in boxes:
            crop = im.crop((max(0, int(x0 * sx)), max(0, int(y0 * sy)), min(w, int(x1 * sx)), min(h, int(y1 * sy))))
            txt = self._rec_crop(crop)
            if txt.strip():
                lines.append(txt.strip())
        return "\n".join(lines)

    @staticmethod
    def _boxes_from_bitmap(prob: np.ndarray, thresh: float = 0.3) -> list[tuple[int, int, int, int]]:
        mask = prob > thresh
        h, w = mask.shape
        row_has = np.where(mask.sum(axis=1) > 2)[0]
        if len(row_has) == 0:
            return []
        bands: list[tuple[int, int]] = []
        s = int(row_has[0])
        prev = s
        for r in row_has[1:]:
            r = int(r)
            if r - prev > 4:
                bands.append((max(0, s - 4), min(h, prev + 5)))
                s = r
            prev = r
        bands.append((max(0, s - 4), min(h, prev + 5)))

        boxes: list[tuple[int, int, int, int]] = []
        for y0, y1 in bands:
            if y1 - y0 < 6:
                continue
            cols = np.where(mask[y0:y1].sum(axis=0) > 1)[0]
            if len(cols) < 4:
                continue
            boxes.append((max(0, int(cols[0]) - 6), y0, min(w, int(cols[-1]) + 7), y1))
        return boxes

    def _rec_crop(self, crop: Image.Image) -> str:
        cw, ch = crop.size
        th = 48
        tw = max(48, int(round(cw * (th / float(max(1, ch))))))
        resized = crop.resize((tw, th), Image.Resampling.BILINEAR)
        arr = (np.asarray(resized, dtype=np.float32)[:, :, ::-1] / 255.0 - 0.5) / 0.5
        chw = np.ascontiguousarray(np.transpose(arr, (2, 0, 1))[None, ...])
        rec_in = self.rec_sess.get_inputs()[0].name
        logits = self.rec_sess.run(None, {rec_in: chw})[0][0]
        preds = np.argmax(logits, axis=-1)
        out: list[str] = []
        prev = 0
        for idx in preds:
            i = int(idx)
            if i != 0 and i != prev and i < len(self.charset):
                ch = self.charset[i]
                out.append(" " if ch == "" else ch)
            prev = i
        return "".join(out)


class Seq2SeqOnnxFormula:
    """Zero-PyTorch encoder-decoder ONNX LaTeX formula recognizer."""

    def __init__(self, model_dir: Path, files_map: dict[str, str], tier: str = "lite_cpu", model_id: str = "formula_onnx"):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.model_id = model_id
        providers = select_ort_providers(tier)
        self.enc_sess = ort.InferenceSession(str(model_dir / files_map["encoder"]), providers=providers)
        self.dec_sess = ort.InferenceSession(str(model_dir / files_map["decoder"]), providers=providers)
        self.tokenizer = Tokenizer.from_file(str(model_dir / files_map["tokenizer"]))
        cfg = json.loads((model_dir / files_map["config"]).read_text(encoding="utf-8"))
        pre = (
            json.loads((model_dir / files_map["preprocessor"]).read_text(encoding="utf-8"))
            if files_map.get("preprocessor") and (model_dir / files_map["preprocessor"]).exists()
            else {}
        )

        enc_in = self.enc_sess.get_inputs()[0]
        self.enc_in_name = enc_in.name
        ishape = enc_in.shape
        self.in_ch = int(ishape[1]) if isinstance(ishape[1], int) else 3
        self.ih = int(ishape[2]) if isinstance(ishape[2], int) else int((pre.get("size") or {}).get("height", 384))
        self.iw = int(ishape[3]) if isinstance(ishape[3], int) else int((pre.get("size") or {}).get("width", 384))
        self.mean = np.array(pre.get("image_mean") or ([0.5] * self.in_ch), dtype=np.float32).reshape(self.in_ch, 1, 1)
        self.std = np.array(pre.get("image_std") or ([0.5] * self.in_ch), dtype=np.float32).reshape(self.in_ch, 1, 1)
        dec_cfg = cfg.get("decoder") or cfg
        self.bos_id = int(
            cfg.get("decoder_start_token_id")
            if cfg.get("decoder_start_token_id") is not None
            else dec_cfg.get("bos_token_id", 1)
        )
        self.eos_id = int(
            cfg.get("eos_token_id") if cfg.get("eos_token_id") is not None else dec_cfg.get("eos_token_id", 2)
        )
        self.dec_inputs = [(i.name, i.type) for i in self.dec_sess.get_inputs()]

    def __call__(self, image_bytes: bytes, max_tokens: int = 64) -> str:
        with Image.open(io.BytesIO(image_bytes)) as raw_im:
            im = raw_im.convert("RGB")
        w0, h0 = im.size
        scale = min(self.iw / max(1, w0), self.ih / max(1, h0))
        nw, nh = max(1, int(w0 * scale)), max(1, int(h0 * scale))
        canvas = Image.new("RGB", (self.iw, self.ih), (255, 255, 255))
        canvas.paste(im.resize((nw, nh), Image.Resampling.BILINEAR), ((self.iw - nw) // 2, (self.ih - nh) // 2))
        if self.in_ch == 1:
            arr = np.asarray(canvas.convert("L"), dtype=np.float32)[None, :, :] / 255.0
        else:
            arr = np.transpose(np.asarray(canvas, dtype=np.float32) / 255.0, (2, 0, 1))
        pix = np.ascontiguousarray(((arr - self.mean) / self.std)[None, ...].astype(np.float32))

        enc_hidden = self.enc_sess.run(None, {self.enc_in_name: pix})[0]
        ids = [self.bos_id]
        for _ in range(max_tokens):
            feed: dict[str, Any] = {}
            for dname, _dtype in self.dec_inputs:
                if "input_ids" in dname:
                    feed[dname] = np.array([ids], dtype=np.int64)
                elif "encoder_hidden_states" in dname:
                    feed[dname] = enc_hidden
                elif "attention_mask" in dname:
                    feed[dname] = np.ones((1, len(ids)), dtype=np.int64)
                elif "use_cache" in dname:
                    feed[dname] = np.array([False], dtype=bool)
            logits = self.dec_sess.run(None, feed)[0]
            nxt = int(np.argmax(logits[0, -1]))
            if nxt == self.eos_id:
                break
            ids.append(nxt)
        return self.tokenizer.decode(ids[1:], skip_special_tokens=True).strip()


class OnnxEmbedder:
    """Zero-PyTorch ONNX text embedder with CLS L2-normalized pooling."""

    def __init__(
        self,
        model_dir: Path,
        files_map: dict[str, str],
        tier: str = "lite_cpu",
        model_id: str = "local_onnx",
        dim: int = 512,
    ):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.model_id = model_id
        self.dim = dim
        providers = select_ort_providers(tier)
        self.sess = ort.InferenceSession(str(model_dir / files_map["model"]), providers=providers)
        self.tokenizer = Tokenizer.from_file(str(model_dir / files_map["tokenizer"]))
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
        self.tokenizer.enable_truncation(max_length=512)
        self.in_names = {i.name for i in self.sess.get_inputs()}

    def __call__(self, texts: list[str], batch_size: int = 16) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        all_vecs: list[np.ndarray] = []
        for start in range(0, len(texts), batch_size):
            sub = [t if t.strip() else " " for t in texts[start : start + batch_size]]
            encs = self.tokenizer.encode_batch(sub)
            input_ids = np.array([e.ids for e in encs], dtype=np.int64)
            attn_mask = np.array([e.attention_mask for e in encs], dtype=np.int64)
            feed: dict[str, Any] = {"input_ids": input_ids, "attention_mask": attn_mask}
            if "token_type_ids" in self.in_names:
                feed["token_type_ids"] = np.zeros_like(input_ids)
            outs = self.sess.run(None, feed)
            hidden = outs[0]
            vecs = hidden[:, 0, :] if hidden.ndim == 3 else hidden
            vecs = np.asarray(vecs, dtype=np.float32)
            norms = np.linalg.norm(vecs, axis=1, keepdims=True)
            norms = np.where(norms > 0, norms, 1.0)
            vecs = vecs / norms
            all_vecs.append(vecs)
        res = np.vstack(all_vecs)
        self.dim = int(res.shape[1])
        return res


def instantiate_model_for_capability(cap: str, model_spec: dict[str, Any], model_dir: Path, tier: str):
    files_map = {f["role"]: f["filename"] for f in (model_spec.get("files") or [])}
    mid = model_spec.get("id") or cap
    if cap == "ocr":
        return PaddleOnnxOcr(model_dir, files_map, tier=tier, model_id=mid)
    if cap == "formula":
        return Seq2SeqOnnxFormula(model_dir, files_map, tier=tier, model_id=mid)
    if cap == "embedding":
        return OnnxEmbedder(model_dir, files_map, tier=tier, model_id=mid, dim=int(model_spec.get("dim") or 512))
    raise ValueError(f"Unknown capability: {cap}")


def run_builtin_self_test(cap: str, runner: Any) -> None:
    """Spec 10.2 #5: immediate post-download sample inference check."""
    if cap == "ocr":
        from PIL import ImageDraw

        im = Image.new("RGB", (320, 80), (255, 255, 255))
        d = ImageDraw.Draw(im)
        d.text((20, 25), "TEST 12345", fill=(0, 0, 0))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        out = runner(buf.getvalue())
        if not isinstance(out, str):
            raise RuntimeError("OCR self-test returned non-string")
    elif cap == "formula":
        im = Image.new("RGB", (240, 80), (255, 255, 255))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        out = runner(buf.getvalue(), max_tokens=8)
        if not isinstance(out, str):
            raise RuntimeError("Formula self-test returned non-string")
    elif cap == "embedding":
        vecs = runner(["知识树自检文本", "KnowledgeForge self check"])
        if not isinstance(vecs, np.ndarray) or vecs.shape[0] != 2 or vecs.shape[1] < 64 or not np.isfinite(vecs).all():
            raise RuntimeError(f"Embedding self-test invalid output shape/values: {getattr(vecs, 'shape', None)}")


def attach_builtin_models(engine) -> dict[str, str]:
    """Attach verified cached ONNX models from model_cache_dir() onto KBEngine."""
    from knowledge_forge.core import jsonio
    from knowledge_forge.hardware import load_recommendations, model_cache_dir

    cache_root = model_cache_dir()
    state_file = cache_root / "installed_state.json"
    installed = jsonio.read_json(state_file, {}) or {}
    hw = engine.ws.read_config("hardware_profile.json") if engine.ws.initialized else None
    tier = (hw or {}).get("tier") or "lite_cpu"
    recs = load_recommendations()
    tier_cfg = (recs.get("builtin") or {}).get(tier) or {}

    attached: dict[str, str] = {}
    for cap, attr in (("ocr", "ocr_fn"), ("formula", "formula_fn"), ("embedding", "embed_fn")):
        active_id = (installed.get(cap) or {}).get("id")
        candidates: list[dict[str, Any]] = []
        primary = tier_cfg.get(cap)
        if isinstance(primary, dict):
            candidates.append(primary)
            candidates.extend(primary.get("fallback_candidates") or [])
        chosen = next((c for c in candidates if c.get("id") == active_id), None) or (candidates[0] if candidates else None)
        if not chosen or not chosen.get("id"):
            continue
        mdir = cache_root / chosen["id"]
        files = chosen.get("files") or []
        if not files or not all((mdir / f["filename"]).exists() for f in files):
            continue
        try:
            runner = instantiate_model_for_capability(cap, chosen, mdir, tier=tier)
            setattr(engine, attr, runner)
            attached[cap] = chosen["id"]
            if cap == "embedding" and chosen.get("dedup_similarity_threshold") and engine.ws.initialized:
                if not engine.ws.p("config", "dedup.json").exists():
                    engine.ws.write_config(
                        "dedup.json",
                        {"dedup_similarity_threshold": float(chosen["dedup_similarity_threshold"])},
                    )
        except Exception:
            continue
    return attached
