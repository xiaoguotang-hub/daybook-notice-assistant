"""Local CPU recognition of cropped text lines. No downloads or text logs."""
from functools import lru_cache
from pathlib import Path
import logging

@lru_cache(maxsize=1)
def _engine():
    model = Path(__file__).with_name("rec.onnx")
    if not model.is_file():
        return None
    try:
        import onnxruntime as ort
        opt = ort.SessionOptions()
        opt.intra_op_num_threads = 2
        opt.inter_op_num_threads = 1
        session = ort.InferenceSession(str(model), opt, providers=["CPUExecutionProvider"])
        chars = [""] + session.get_modelmeta().custom_metadata_map["character"].split("\n") + [" "]
        if session.get_outputs()[0].shape[-1] != len(chars):
            raise ValueError("Unexpected OCR vocabulary")
        return session, chars
    except Exception as exc:
        logging.getLogger(__name__).warning("Local OCR unavailable: %s", type(exc).__name__)
        return None


def recognize(image, box):
    model = _engine()
    if model is None:
        return "", 0.
    import numpy as np
    session, chars = model
    im = image.crop(box)
    width = int(48 * im.width / max(1, im.height))
    if not 8 <= width <= 1800:
        return "", 0.
    arr = np.zeros((1, 3, 48, max(320, width)), np.float32)
    arr[0, :, :, :width] = np.asarray(im.convert("RGB").resize((width, 48)), np.float32)[:, :, ::-1].transpose(2, 0, 1) / 127.5 - 1.
    try:
        out = session.run(None, {session.get_inputs()[0].name: arr})[0][0]
    except Exception as exc:
        logging.getLogger(__name__).warning("Line OCR unavailable: %s", type(exc).__name__)
        return "", 0.
    ids = out.argmax(1)
    keep = (ids != 0) & (ids != np.roll(ids, 1))
    keep[0] = ids[0] != 0
    if not keep.any():
        return "", 0.
    return "".join(chars[j] for j in ids[keep]), float(out.max(1)[keep].mean())

