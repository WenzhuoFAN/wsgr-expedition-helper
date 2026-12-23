"""用 macOS 自带的 Vision 框架做中文 OCR。"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
import Quartz
import Vision


@dataclass
class TextBox:
    text: str
    conf: float
    x: float  # 中心点，图像像素坐标
    y: float
    w: float
    h: float


def _to_cgimage(img: np.ndarray):
    ok, buf = cv2.imencode(".png", img)
    data = Quartz.CFDataCreate(None, buf.tobytes(), len(buf))
    provider = Quartz.CGDataProviderCreateWithCFData(data)
    return Quartz.CGImageCreateWithPNGDataProvider(provider, None, False,
                                                   Quartz.kCGRenderingIntentDefault)


def recognize(img: np.ndarray) -> list[TextBox]:
    h, w = img.shape[:2]
    cg = _to_cgimage(img)
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLanguages_(["zh-Hans", "en-US"])
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setUsesLanguageCorrection_(False)
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(cg, None)
    handler.performRequests_error_([req], None)
    out = []
    for o in req.results() or []:
        c = o.topCandidates_(1)[0]
        b = o.boundingBox()
        bw, bh = b.size.width * w, b.size.height * h
        cx = (b.origin.x + b.size.width / 2) * w
        cy = (1 - (b.origin.y + b.size.height / 2)) * h
        out.append(TextBox(str(c.string()), float(c.confidence()), cx, cy, bw, bh))
    return out
