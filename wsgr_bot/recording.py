"""录下来的操作：数据、存取，以及执行时怎么换算坐标、怎么随机微调（不依赖 AppKit）。"""
from __future__ import annotations

import json
import logging
import math
import os
import random
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from .dashboard_model import fmt_wait
from .parse import PAGE_NAMES
from .sortie import DEPART, complete_pages
from .stats import atomic_write_text

log = logging.getLogger("wsgr_gui")

TITLE_BAR = 32.0  # 实测：游戏窗口标题栏的高度（点），普通屏和 Retina 屏上一样
DRAG_DISTANCE = 5.0  # 按住后移动超过这么多点才算拖动，更小的是点击时手抖
DRAG_SAMPLE_SECONDS = 0.016  # 拖动时每隔这么久记一个位置
FIRST_WAIT_SECONDS = 1.0  # 第一下之前最多等这么久：录制时那段时间是在把鼠标移过去
LAST_WAIT_SECONDS = 1.0  # 最后一下之后至少等这么久，再从头执行下一次
SHAPE_TOLERANCE = 0.02  # 画面宽高比最多差这么多，再多按钮的相对位置就变了
OFFSET_RATIO = 3 / 1051  # 真实模拟：落点最多偏这么多（占窗口宽度），窗口宽 1051 点时是 3 点
WAIT_RATIO, MAX_EXTRA_WAIT = 0.25, 2.0  # 真实模拟：每次间隔最多多等四分之一，且不超过 2 秒
TAP_SECONDS = 0.3  # 按得比这短的是普通点击，按住的时间可以变；更长的是长按，照录下的来
MIN_HOLD_SECONDS = 0.06  # 触控板轻点几乎没有按住的时间，太短游戏可能收不到
MAX_TIMES = 999
_rng = random.Random()


@dataclass(frozen=True)
class Step:
    """点一下，或者按住拖动一次。"""
    wait: float  # 上一下松开之后隔多久按下
    hold: float  # 按住多久
    path: tuple[tuple[float, float, float], ...]  # （按下后多久, x, y），从窗口左上角量起；点击只有一个位置
    page: str = ""  # 点的时候是哪个画面，认不出时为空
    button: str = ""  # 点的是哪个按钮；在出征页上是选中的地图，比如 9-5


@dataclass
class Recording:
    name: str
    steps: tuple[Step, ...]
    last_wait: float  # 最后一下之后隔多久结束录制；重复执行时等这么久再从头来
    size: tuple[float, float]  # 录制时窗口的宽和高（点）
    page: str = ""  # 录制开始时停在哪个画面，认不出时为空
    times: int = 1

    @property
    def seconds(self) -> float:
        """执行一次大约要多久。"""
        return sum(step.wait + step.hold for step in self.steps) + self.last_wait

    @property
    def sails(self) -> bool:
        """里面有出征：出海之后按画面执行，不看录下的时间。"""
        return any(step.button == DEPART for step in self.steps)

    def describe(self) -> str:
        if self.sails:
            return f"{len(self.steps)} 步 · 出征后看画面点，不看时间"
        start = f"从{PAGE_NAMES[self.page]}开始" if self.page else "不核对开始画面"
        return f"{len(self.steps)} 步 · 一次约 {fmt_wait(self.seconds)} · {start}"

    def to_dict(self) -> dict:
        return {
            "name": self.name, "times": self.times, "page": self.page, "size": list(self.size),
            "last_wait": round(self.last_wait, 3),
            "steps": [{"wait": round(step.wait, 3), "hold": round(step.hold, 3),
                       "path": [[round(at, 3), round(x, 3), round(y, 3)] for at, x, y in step.path],
                       **({"page": step.page} if step.page else {}),
                       **({"button": step.button} if step.button else {})}
                      for step in self.steps],
        }

    @classmethod
    def from_dict(cls, data: dict) -> Recording:
        """内容不对时抛出 KeyError、TypeError 或 ValueError。"""
        steps = tuple(
            Step(_seconds(step["wait"]), _seconds(step["hold"]),
                 tuple((_seconds(at), _finite(x), _finite(y)) for at, x, y in step["path"]),
                 str(step.get("page", "")), str(step.get("button", "")))
            for step in data["steps"])
        width, height = (_finite(value) for value in data["size"])
        page = str(data.get("page", ""))
        if not steps or not all(step.path for step in steps) or width <= 0 or height <= TITLE_BAR:
            raise ValueError("没有可以执行的点击")
        page = page if page in PAGE_NAMES else ""
        steps = complete_pages(steps, page, (width, height))
        return cls(str(data["name"]), steps, _seconds(data["last_wait"]), (width, height), page,
                   parse_times(data.get("times", 1)))


def _finite(value) -> float:
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("数字无效")
    return value


def _seconds(value) -> float:
    value = _finite(value)
    if value < 0:
        raise ValueError("时间不能是负数")
    return value


def parse_times(value) -> int:
    try:
        times = int(str(value).strip())
    except ValueError:
        times = 0
    if not 1 <= times <= MAX_TIMES:
        raise ValueError(f"执行次数应是 1～{MAX_TIMES} 的整数")
    return times


# ----- 录制 -----
class Tracker:
    """把鼠标的按下、移动、松开整理成一步步操作。时间都用同一个时钟，坐标从窗口左上角量起。"""

    def __init__(self, began: float):
        self.steps: list[Step] = []
        self.released = began  # 上一下松开的时刻；还没点过时是开始录制的时刻
        self._pressed: float | None = None
        self._path: list[tuple[float, float, float]] = []

    @property
    def pressing(self) -> bool:
        return self._pressed is not None

    def press(self, now: float, x: float, y: float):
        self._pressed, self._path = now, [(0.0, x, y)]

    def move(self, now: float, x: float, y: float):
        if self.pressing and now - self._pressed - self._path[-1][0] >= DRAG_SAMPLE_SECONDS:
            self._path.append((now - self._pressed, x, y))

    def release(self, now: float, x: float, y: float):
        if not self.pressing:
            return
        hold = max(0.0, now - self._pressed)
        path = [*self._path, (hold, x, y)]
        if max(math.dist(path[0][1:], point[1:]) for point in path) <= DRAG_DISTANCE:
            path = path[:1]
        wait = max(0.0, self._pressed - self.released)
        self.steps.append(Step(wait if self.steps else min(wait, FIRST_WAIT_SECONDS), hold, tuple(path)))
        self.released, self._pressed = now, None


# ----- 执行 -----
def _scale(size: tuple[float, float], win) -> float:
    return win.width / size[0]


def to_recorded(x: float, y: float, size: tuple[float, float], win) -> tuple[float, float]:
    """屏幕坐标换成录制时窗口里的位置。标题栏的高度不随窗口缩放。"""
    scale = _scale(size, win)
    return (x - win.x) / scale, TITLE_BAR + (y - win.y - TITLE_BAR) / scale


def to_screen(x: float, y: float, size: tuple[float, float], win) -> tuple[float, float]:
    """录下的位置换成现在的屏幕坐标：窗口挪了、缩放了都跟着走。"""
    scale = _scale(size, win)
    return win.x + x * scale, win.y + TITLE_BAR + (y - TITLE_BAR) * scale


def same_shape(size: tuple[float, float], win) -> bool:
    """画面的宽高比和录制时一样，按钮的相对位置才不会变。"""
    recorded, current = (size[1] - TITLE_BAR) / size[0], (win.height - TITLE_BAR) / win.width
    return abs(current - recorded) <= SHAPE_TOLERANCE * recorded


def vary_wait(wait: float, rng: random.Random = _rng) -> float:
    """间隔只会变长，不会变短：点早了，画面可能还没反应过来。"""
    return wait + rng.uniform(0, min(MAX_EXTRA_WAIT, wait * WAIT_RATIO))


def vary_hold(step: Step, rng: random.Random = _rng) -> float:
    """只有普通点击会变。长按照录下的来；拖动时在终点多停一下，列表的惯性就变了，会停在别的地方。"""
    return step.hold * rng.uniform(0.85, 1.15) if step.hold < TAP_SECONDS and len(step.path) == 1 else step.hold


def vary_place(step: Step, size: tuple[float, float], rng: random.Random = _rng) -> Step:
    """整步一起偏一点点，不越过画面边缘。每次都从录下的位置算起，不会越偏越远。"""
    limit = OFFSET_RATIO * size[0]
    _, xs, ys = zip(*step.path)

    def offset(values, low, high):
        moved = max(-limit, min(limit, rng.gauss(0, limit / 2)))
        return min(max(moved, min(0.0, low + limit - min(values))), max(0.0, high - limit - max(values)))

    dx, dy = offset(xs, 0.0, size[0]), offset(ys, TITLE_BAR, size[1])
    return replace(step, path=tuple((at, px + dx, py + dy) for at, px, py in step.path))


# ----- 存取 -----
class RecordingStore:
    """全部录好的操作和「真实模拟点击」开关，存在一个 JSON 文件里。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.realistic = True
        self.items: list[Recording] = []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.items = [Recording.from_dict(item) for item in data["recordings"]]
            self.realistic = bool(data.get("realistic", True))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            # 不能直接覆盖：改名留着，从头记
            self.items = []
            kept = self.path.with_name(f"{self.path.name}.bad-{datetime.now():%Y%m%d-%H%M%S}")
            os.replace(self.path, kept)
            log.warning("录好的操作读不出来（%s），文件已改名为 %s 留着", exc, kept.name)

    def save(self):
        data = {"realistic": self.realistic, "recordings": [item.to_dict() for item in self.items]}
        atomic_write_text(self.path, json.dumps(data, ensure_ascii=False, indent=1) + "\n")

    def new_name(self) -> str:
        names = {item.name for item in self.items}
        return next(name for number in range(1, len(names) + 2) if (name := f"操作 {number}") not in names)
