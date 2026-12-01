"""On-demand offline OCR for indexed images. No image leaves the workstation here."""
from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path
import sys
from threading import Lock

from workspace_vision import image_identity


MODEL_BASE_URL = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.9.2/onnx/PP-OCRv5/"
MODEL_ASSETS = {
    "Det": ("det/ch_PP-OCRv5_det_mobile.onnx", "4d97c44a20d30a81aad087d6a396b08f786c4635742afc391f6621f5c6ae78ae"),
    "Cls": ("cls/ch_PP-LCNet_x0_25_textline_ori_cls_mobile.onnx", "54379ae5174d026780215fc748a7f31910dee36818e63d49e17dc598ecc82df7"),
    "Rec": ("rec/ch_PP-OCRv5_rec_mobile.onnx", "5825fc7ebf84ae7a412be049820b4d86d77620f204a041697b0494669b1742c5"),
}
_LOCK = Lock()
_CACHE_SCOPE = "local-ocr"


def model_paths(root):
    return {module: root / Path(name).name for module, (name, _) in MODEL_ASSETS.items()}


def model_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "resources" / "ocr"
    if local_override := os.environ.get("WXP_OCR_MODEL_DIR"):
        return Path(local_override)
    return Path(__file__).resolve().parent / "resources" / "ocr"


@lru_cache(maxsize=1)
def _engine():
    paths = model_paths(model_dir())
    if not all(path.is_file() for path in paths.values()):
        return None
    try:
        from rapidocr import EngineType, LangDet, LangRec, ModelType, OCRVersion, RapidOCR

        params = {
            "Global.log_level": "error",
            "Global.text_score": 0.42,
            "Global.max_side_len": 1536,
            "Det.lang_type": LangDet.CH,
            "Det.limit_side_len": 960,
            "Det.limit_type": "max",
            "Rec.lang_type": LangRec.CH,
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
        for module, path in paths.items():
            params.update({
                f"{module}.engine_type": EngineType.ONNXRUNTIME,
                f"{module}.model_type": ModelType.MOBILE,
                f"{module}.ocr_version": OCRVersion.PPOCRV5,
                f"{module}.model_path": str(path),
            })
        return RapidOCR(params=params)
    except Exception:
        return None


def _recognize(engine, data):
    from PIL import Image, ImageOps
    import numpy as np

    with Image.open(BytesIO(data)) as raw:
        picture = ImageOps.exif_transpose(raw)
        picture.thumbnail((1536, 1536), Image.Resampling.LANCZOS)
        if 'A' in picture.getbands() or 'transparency' in picture.info:
            rgba = picture.convert('RGBA')
            picture = Image.new('RGB', rgba.size, 'white')
            picture.paste(rgba, mask=rgba.getchannel('A'))
        else:
            picture = picture.convert('RGB')
        # RapidOCR's ndarray input follows OpenCV's BGR convention.
        image = np.ascontiguousarray(np.asarray(picture)[:, :, ::-1])

    result = engine(image, use_det=True, use_cls=True, use_rec=True)
    lines = []
    width, height = picture.size
    if getattr(result, "txts", None) is not None:
        for text, score, box in zip(result.txts, result.scores, result.boxes):
            if not text.strip():
                continue
            x_min, y_min = box.min(axis=0)
            x_max, y_max = box.max(axis=0)
            bounds = [round(max(0.0, min(1.0, float(coord))), 4)
                      for coord in (x_min / width, y_min / height, x_max / width, y_max / height)]
            lines.append({"text": text.strip()[:350], "confidence": round(float(score), 3), "bounds": bounds})
            if len(lines) == 120:
                break
    return {"status": "read", "text": "\n".join(line["text"] for line in lines)[:12000],
            "low_confidence": bool(lines) and any(line["confidence"] < 0.74 for line in lines),
            "regions": lines}


class LocalOCR:
    def __init__(self, calendar, account, image_source):
        self.calendar = calendar
        self.account = account
        self.image_source = image_source

    @staticmethod
    def _digest(row):
        key = row.get("image_group") or image_identity(row)
        return f"ocr:v1:{key or row['id'] + ':' + str(row['version'])}"

    def cached(self, row):
        if row.get("kind") != "image":
            return None
        return self.calendar.image_note(self.account, _CACHE_SCOPE, self._digest(row), False)

    def read(self, row):
        if row.get("kind") != "image":
            return None
        if saved := self.cached(row):
            return saved
        if self.image_source is None:
            return None
        with _LOCK:
            if saved := self.cached(row):
                return saved
            engine = _engine()
            if engine is None:
                return None
            try:
                result = _recognize(engine, self.image_source.load(row))
            except Exception:
                return None
            self.calendar.save_image_note(self.account, _CACHE_SCOPE, self._digest(row), False, result)
            return result
