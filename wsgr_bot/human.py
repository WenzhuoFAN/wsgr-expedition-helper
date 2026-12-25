"""模拟人手操作：随机落点、弧线移动、随机停顿、随机延迟收取。

point_in_box / return_delay / bezier_points 是纯函数（可传入 rng），便于测试。
"""
from __future__ import annotations

import math
import random
import time

_rng = random.Random()


def point_in_box(cx: float, cy: float, w: float, h: float, rng: random.Random = _rng):
    """在 (cx,cy) 为中心、w×h 的按钮文字框里取一个随机点。

    正态分布（越靠中间越常见），截断在框的内侧 35% 以内，保证仍落在按钮上。
    """
    w, h = max(w, 8.0), max(h, 8.0)
    dx = max(-0.35 * w, min(0.35 * w, rng.gauss(0, 0.17 * w)))
    dy = max(-0.35 * h, min(0.35 * h, rng.gauss(0, 0.17 * h)))
    return cx + dx, cy + dy


def bezier_points(start, end, rng: random.Random = _rng, steps: int | None = None):
    """从 start 到 end 的一条随机二次贝塞尔曲线（不含起点，含终点）。"""
    (x0, y0), (x1, y1) = start, end
    dist = math.hypot(x1 - x0, y1 - y0)
    if steps is None:
        steps = max(6, min(28, int(dist / 25)))
    # 控制点：在连线中点附近、垂直方向随机偏移
    mx, my = (x0 + x1) / 2, (y0 + y1) / 2
    nx, ny = (-(y1 - y0), x1 - x0)
    norm = math.hypot(nx, ny) or 1.0
    off = rng.uniform(-0.25, 0.25) * dist
    cx, cy = mx + nx / norm * off, my + ny / norm * off
    pts = []
    for i in range(1, steps + 1):
        t = i / steps
        t = t * t * (3 - 2 * t)  # 先加速后减速
        x = (1 - t) ** 2 * x0 + 2 * (1 - t) * t * cx + t ** 2 * x1
        y = (1 - t) ** 2 * y0 + 2 * (1 - t) * t * cy + t ** 2 * y1
        pts.append((x, y))
    pts[-1] = (x1, y1)
    return pts


def return_delay(min_s: float, max_s: float, rng: random.Random = _rng) -> float:
    """远征回港后延迟多久再去收：偏向较短，但偶尔会更久（三角分布，众数靠近下限）。"""
    if max_s <= min_s:
        return float(min_s)
    return rng.triangular(min_s, max_s, min_s + (max_s - min_s) * 0.25)


def think(rng: random.Random = _rng):
    """点击前停顿：大多 0.35～1.2 秒，偶尔（8%）停 2～4 秒。"""
    if rng.random() < 0.08:
        time.sleep(rng.uniform(2.0, 4.0))
    else:
        time.sleep(rng.lognormvariate(-0.6, 0.35))


def glide(start, end, rng: random.Random = _rng):
    """沿弧线把鼠标移到 end 附近（最后一步由 inputs.click 精确移动并核验）。"""
    import Quartz
    from . import permissions
    permissions.require(permissions.input_status())
    for x, y in bezier_points(start, end, rng)[:-1]:
        ev = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, (x, y),
                                            Quartz.kCGMouseButtonLeft)
        if ev is None:
            return
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
        time.sleep(rng.uniform(0.006, 0.018))
