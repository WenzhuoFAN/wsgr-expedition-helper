"""把 OCR 结果解析成界面状态。纯逻辑，不依赖 macOS，可单元测试。

坐标为窗口截图像素；距离阈值按截图宽度 W 归一化（实测 W=2102，窗口 1051pt × 2x）。
实测远征页布局（W=2102）：
  标签栏 y≈120；章节列表 x<500；任务名 x≈560-830，四行 y≈476/709/942/1176（间距≈0.111W）
  右侧面板 x>1470：
    状态标签（需耗时/远征中…/已完成）在 x≈1601(0.76W), y≈nb.y+12
    倒计时（00:00:00 等）在 x≈1896(0.90W), y≈nb.y+20
    操作按钮（派遣舰队/收获奖励/远征取消）在 x≈1899(0.90W), y≈nb.y+106
实测远征完成结算页（W=2102）：
  顶部正中「远征完成」，左侧「第X舰队」，右侧「获得资源：」「远征大成功！」，右下「点击继续...」(1945,1360)
实测继续远征弹窗（W=2102）：
  正文「是否使用该编队继续远征」，左黄色「确认」(810,1011)，右红色「取消」(1298,1009)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Protocol

TIMER_RE = re.compile(r"(\d{1,2})[:：](\d{2})[:：](\d{2})")
# 允许章节前带完成红点被 OCR 误识出的符号（如 "• 第四章"、"o第四章"），但不跨汉字
CHAPTER_RE = re.compile(r"^[^\u4e00-\u9fff]*第([一二三四五六七八九十\d]+)章$")
FLEET_RE = re.compile(r"第([一二三四五六七八九十\d]+)舰队")

# 任何包含这些字的按钮都绝不点击（取消远征、返航、花钻石等）
DANGER_WORDS = ("取消", "返航", "返回港口", "购买", "钻石", "花费", "解体", "拆解", "删除", "放弃")
# 出现这些字说明有危险对话框盖在上面：整个界面都不点
DANGER_DIALOG_WORDS = ("确定返回港口", "返航", "购买", "是否花费", "钻石")
# 出现这些字说明账号被顶号、断线或网络异常弹窗盖住界面：不点，等用户重新登录
DISCONNECT_DIALOG_WORDS = ("别的设备上登录", "其他设备登录", "异地登录", "重新登录", "连接已断开", "网络异常")
# 断线后游戏自己在重连（「正在重新连接服务器」）：列表还看得见，但点什么都没反应
RECONNECT_WORDS = ("重新连接",)
# 真正可点击的收获按钮词（完整别名，不含「已完成」「远征完成」等状态文字）
DEFAULT_DONE_WORDS = ("收获奖励", "收获", "领取")
DONE_STATUS_WORDS = ("已完成", "远征完成")
CONTINUE_DIALOG_WORDS = ("是否使用该编队继续远征",)
# 弹窗遮挡信号：一旦出现但正文漏识，绝不能把背景误判为 result
CONTINUE_DIALOG_HINTS = ("继续远征",)
RESULT_SIGNALS = ("获得资源", "升级剩余经验", "远征大成功", "远征成功", "远征失败", "点击继续")

_CN_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9}


def parse_cn_int(token: str) -> int | None:
    token = token.strip()
    if not token:
        return None
    if token.isdigit():
        return int(token)
    if token == "十":
        return 10
    if "十" in token:
        left, right = token.split("十", 1)
        tens = 1 if not left else _CN_DIGITS.get(left)
        ones = 0 if not right else _CN_DIGITS.get(right)
        if tens is None or ones is None:
            return None
        return tens * 10 + ones
    if len(token) == 1 and token in _CN_DIGITS:
        return _CN_DIGITS[token]
    return None


def chapter_number(chapter: str) -> int | None:
    m = CHAPTER_RE.match(norm(chapter))
    return parse_cn_int(m.group(1)) if m else None


def parse_result_fleets(boxes) -> set[int]:
    """从结算页或续派弹窗背景里提取全部识别到的舰队号集合（用于区分缺失与冲突）。"""
    found: set[int] = set()
    for b in boxes:
        for m in FLEET_RE.finditer(norm(b.text)):
            n = parse_cn_int(m.group(1))
            if n is not None and 1 <= n <= 8:
                found.add(n)
    return found


def parse_result_fleet(boxes) -> int | None:
    """从结算页或续派弹窗背景里提取唯一舰队号（例如「第八舰队」-> 8）。"""
    found = parse_result_fleets(boxes)
    return next(iter(found)) if len(found) == 1 else None


RESOURCE_NUM_RE = re.compile(r"^\+?\d{1,6}$")
RESULT_RESOURCE_KEYS = ("fuel", "ammo", "steel", "bauxite")
RESULT_RESOURCE_SLOT_TOLERANCE = 0.012
# 单次远征单项资源绝不可能超过该上限，防止 1x 分辨率下资源图标与数字粘连（如弹药图标 "32"+"900" -> 32900）
MAX_SINGLE_RESOURCE = 3000

# 实测截图核对过的各远征基础资源（油、弹、钢、铝）；大成功为 ceil(base * 1.5)，失败为 0
EXPEDITION_REWARDS: dict[str, tuple[int, int, int, int]] = {
    # 第二章
    "护航任务": (150, 175, 20, 20),
    "远航训练": (0, 0, 0, 75),
    "编队演习": (0, 0, 50, 30),
    "大规模编队演习": (50, 100, 50, 50),
    # 第四章
    "突破封锁线": (240, 300, 0, 0),
    "火力支援": (0, 240, 200, 0),
    "封锁航线": (0, 0, 300, 400),
    "联合登陆行动": (0, 200, 0, 90),
    # 第五章
    "武装侦察": (120, 0, 120, 0),
    "主力舰出动": (0, 0, 0, 180),
    "航空援护": (60, 80, 0, 0),
    "夜间强袭作战": (0, 0, 200, 0),
    # 第八章
    "加勒比海域航空演习": (0, 150, 0, 150),
    "加勒比海域战舰演习": (300, 0, 150, 0),
    "特遣舰队巡航": (700, 600, 0, 0),
    "远洋袭击任务": (300, 0, 300, 300),
}

# 已核对过的章节里的全部远征（每章四支），供界面下拉选择和核对任务名
CHAPTER_EXPEDITIONS: dict[str, tuple[str, ...]] = {
    "第二章": ("护航任务", "远航训练", "编队演习", "大规模编队演习"),
    "第四章": ("突破封锁线", "火力支援", "封锁航线", "联合登陆行动"),
    "第五章": ("武装侦察", "主力舰出动", "航空援护", "夜间强袭作战"),
    "第八章": ("加勒比海域航空演习", "加勒比海域战舰演习", "特遣舰队巡航", "远洋袭击任务"),
}

# 从续派日志实测的总耗时（秒）；没列出的远征由运行中见到的倒计时推断
EXPEDITION_SECONDS: dict[str, int] = {
    "航空援护": 1 * 3600,
    "护航任务": 2 * 3600,
    "突破封锁线": 4 * 3600,
    "特遣舰队巡航": 8 * 3600,
}


def expected_expedition_resources(name: str, outcome: str) -> dict[str, int] | None:
    """根据已知远征名与结算结果计算精确资源收益；未知远征或未知结果返回 None。"""
    if outcome == "fail":
        return {key: 0 for key in RESULT_RESOURCE_KEYS}
    base = EXPEDITION_REWARDS.get(norm(name or ""))
    if base is None:
        return None
    if outcome == "success":
        return dict(zip(RESULT_RESOURCE_KEYS, base))
    if outcome == "great_success":
        return {key: (val * 3 + 1) // 2 for key, val in zip(RESULT_RESOURCE_KEYS, base)}
    return None


def resolve_result_summary(summary: dict | None, exp_name: str | None = None) -> dict:
    """结合已知远征基础收益表修正结算结果，避免 1x 截图图标粘连导致错算/漏算。"""
    summary = summary if isinstance(summary, dict) else {}
    outcome = summary.get("outcome", "unknown")
    if exp_name:
        expected = expected_expedition_resources(exp_name, outcome)
        if expected is not None:
            return {"outcome": outcome, "resources": expected}
    return {"outcome": outcome, "resources": summary.get("resources")}


def _parse_resource_value(text: str) -> int | None:
    cleaned = norm(text)
    if not RESOURCE_NUM_RE.match(cleaned):
        return None
    val = int(cleaned.lstrip("+"))
    if val > MAX_SINGLE_RESOURCE:
        return None
    return val


def parse_result_summary(boxes, width: float) -> dict:
    """解析远征结算页的结果与获得资源。

    返回 {"outcome": "great_success"|"success"|"fail"|"unknown",
          "resources": {"fuel","ammo","steel","bauxite"} | None}。
    实测 W=2102：「获得资源：」在 (1150,450)，四项数字纵向排列在 x≈1234, y≈530/585/640/695。
    若恰好 4 个候选框且间距足够，按 y 从上到下对应四项；若 1~3 个（个别 0 被 OCR 漏读），
    按固定槽位匹配并给漏读槽位补 0；冲突、偏移过大、超上限（如粘连图标）或候选数异常时返回 None。
    """
    texts = [norm(b.text) for b in boxes]
    if any("大成功" in t for t in texts):
        outcome = "great_success"
    elif any("远征失败" in t for t in texts):
        outcome = "fail"
    elif any("远征成功" in t for t in texts):
        outcome = "success"
    else:
        outcome = "unknown"

    resources = None
    anchors = [b for b in boxes if "获得资源" in norm(b.text)]
    if len(anchors) == 1:
        anchor = anchors[0]
        raw_nums = sorted(
            (b for b in boxes
             if anchor.x + 0.015 * width <= b.x <= anchor.x + 0.14 * width
             and anchor.y + 0.01 * width < b.y <= anchor.y + 0.16 * width
             and RESOURCE_NUM_RE.match(norm(b.text))),
            key=lambda b: b.y)
        vals = [_parse_resource_value(b.text) for b in raw_nums]
        if any(v is None for v in vals):
            return {"outcome": outcome, "resources": None}
        if len(raw_nums) == 4:
            if all(raw_nums[i + 1].y - raw_nums[i].y >= 0.01 * width for i in range(3)):
                resources = dict(zip(RESULT_RESOURCE_KEYS, vals))
        elif 1 <= len(raw_nums) <= 3:
            # 固定槽位：anchor.y + (0.0381 / 0.0643 / 0.0905 / 0.1167) * W
            slot_ys = [
                anchor.y + (0.0381 + i * 0.0262) * width
                for i in range(len(RESULT_RESOURCE_KEYS))
            ]
            tolerance = RESULT_RESOURCE_SLOT_TOLERANCE * width
            matched: dict[int, int] = {}
            conflict = False
            for b, val in zip(raw_nums, vals):
                slot = min(range(len(slot_ys)), key=lambda i: abs(b.y - slot_ys[i]))
                if abs(b.y - slot_ys[slot]) > tolerance or slot in matched:
                    conflict = True
                    break
                matched[slot] = val
            if not conflict:
                resources = {
                    key: matched.get(i, 0)
                    for i, key in enumerate(RESULT_RESOURCE_KEYS)
                }
    return {"outcome": outcome, "resources": resources}


def find_result_continue_candidates(boxes, width: float) -> list:
    """在远征完成结算页右下角找所有「点击继续」候选框。"""
    return [b for b in boxes
            if "点击继续" in norm(b.text) and not is_danger(b.text)
            and b.x > 0.70 * width and b.y > 0.50 * width]


def find_result_continue(boxes, width: float):
    """在远征完成结算页右下角找唯一的「点击继续」框。"""
    cands = find_result_continue_candidates(boxes, width)
    return cands[0] if len(cands) == 1 else None


def find_continue_confirm(boxes, width: float):
    """在「是否使用该编队继续远征」弹窗左下方找唯一的「确认」按钮。"""
    cands = [b for b in boxes
             if norm(b.text) == "确认" and not is_danger(b.text)
             and 0.25 * width < b.x < 0.55 * width
             and 0.38 * width < b.y < 0.60 * width]
    return cands[0] if len(cands) == 1 else None


def _has_dialog_overlay(boxes, width: float) -> bool:
    """检测是否存在盖在结算页上的未完整识别弹窗（标题含继续远征，或中央出现确认/确定/取消按钮）。"""
    texts = [norm(b.text) for b in boxes]
    if any(any(h in t for h in CONTINUE_DIALOG_HINTS) for t in texts):
        return True
    mid = [norm(b.text) for b in boxes
           if 0.20 * width < b.x < 0.80 * width and 0.35 * width < b.y < 0.65 * width]
    return any(t in ("确认", "确定", "取消") for t in mid)


class Box(Protocol):
    text: str
    conf: float
    x: float
    y: float
    w: float
    h: float


@dataclass
class Row:
    name: str
    name_box: Box
    state: str = "unknown"  # idle / running / done / unknown
    remaining: int | None = None  # 秒
    button: Box | None = None  # 只会是 派遣舰队 或 收获类按钮，绝不会是取消按钮或状态文字


@dataclass
class Screen:
    # expedition / prepare / result / continue_dialog / disconnected / reconnecting / home / sortie / danger / unknown
    page: str
    chapters: dict = field(default_factory=dict)


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s).replace("…", "").replace("...", "")


def is_danger(text: str) -> bool:
    t = norm(text)
    return any(w in t for w in DANGER_WORDS)


def find(boxes, word: str, *, exact: bool = False):
    w = norm(word)
    for b in boxes:
        t = norm(b.text)
        if (t == w) if exact else (w in t):
            return b
    return None


def parse_timer(text: str) -> int | None:
    m = TIMER_RE.search(text)
    if not m:
        return None
    h, mi, s = (int(g) for g in m.groups())
    if mi >= 60 or s >= 60:
        return None
    return h * 3600 + mi * 60 + s


# 日志和提示里用的画面名称
PAGE_NAMES = {
    "home": "港口", "sortie": "出征页", "expedition": "远征页", "prepare": "远征准备页", "result": "远征结算画面",
    "continue_dialog": "「继续远征」弹窗", "own_settlement": "没走完的结算", "danger": "危险对话框",
    "disconnected": "断线提示", "reconnecting": "正在重新连接", "unknown": "认不出的画面",
}


def without_hint(boxes, width: float) -> list:
    """去掉画面最下面那一行游戏提示：它会换，里面什么词都可能有，不能当成弹窗。按钮上的字没有这么长。"""
    return [b for b in boxes if b.y < 0.7 * width or len(norm(b.text)) <= 10]


def classify(boxes, width: float) -> Screen:
    texts = [norm(b.text) for b in boxes]
    # 1. 危险弹窗最优先
    if any(any(w in norm(b.text) for w in DANGER_DIALOG_WORDS) for b in without_hint(boxes, width)):
        return Screen("danger")
    # 1.5 顶号/断线弹窗（盖住背景列表，绝不继续操作）
    if any(any(w in t for w in DISCONNECT_DIALOG_WORDS) for t in texts):
        return Screen("disconnected")
    if any(any(w in t for w in RECONNECT_WORDS) for t in texts):
        return Screen("reconnecting")
    # 2. 继续远征弹窗优先于结算背景页
    if any(any(w in t for w in CONTINUE_DIALOG_WORDS) for t in texts):
        return Screen("continue_dialog")
    # 3. 远征完成结算页（若有未完整识别的弹窗遮挡，宁判 unknown 停机，绝不当作 result 点背景）
    if any(t == "远征完成" for t in texts) and any(
            any(sig in t for sig in RESULT_SIGNALS) for t in texts):
        if _has_dialog_overlay(boxes, width):
            return Screen("unknown")
        return Screen("result")
    # 4. 远征准备页
    if any(t == "远征准备" for t in texts) and any(t == "开始远征" for t in texts):
        return Screen("prepare")
    chapters = {}
    dup_chapters: set[str] = set()
    for b in boxes:
        if not (b.x < width * 0.25 and 0.18 * width < b.y < 0.70 * width):
            continue
        m = CHAPTER_RE.match(norm(b.text))
        if m:
            ch = f"第{m.group(1)}章"
            if ch in chapters or ch in dup_chapters:
                chapters.pop(ch, None)
                dup_chapters.add(ch)
            else:
                chapters[ch] = b
    top = [norm(b.text) for b in boxes if b.y < width * 0.1]
    if "远征" in top and "战役" in top and len(chapters) >= 2:
        # 远征页的右侧面板一定有倒计时、「派遣舰队」或「收获奖励」
        panel = [b for b in boxes if b.x > width * 0.7 and b.y > width * 0.15]
        if any(parse_timer(b.text) is not None
               or "派遣舰队" in norm(b.text)
               or any(w in norm(b.text) for w in DEFAULT_DONE_WORDS)
               for b in panel):
            return Screen("expedition", chapters)
    # 选中的「出征」是白字蓝底，偶尔漏读：左边有章节、上面有另外两个标签也算
    if "远征" in top and ("出征" in top or ("战役" in top and len(chapters) >= 2)):
        return Screen("sortie", chapters)
    bottom = [norm(b.text) for b in boxes if b.y > width * 0.6]
    if "出征" in bottom and ("船坞" in bottom or "任务" in bottom):
        return Screen("home")
    return Screen("unknown", chapters)


def _title_boxes(boxes, width: float):
    """任务名所在列里的文字（用于划分行），排除资源数字和底部说明。"""
    def _is_title(b) -> bool:
        if not (0.24 * width < b.x < 0.45 * width and 0.18 * width < b.y < 0.70 * width):
            return False
        t = norm(b.text)
        if len(t) < 3 or t.startswith("奖励"):
            return False
        # 任务名至少含 2 个汉字，避免把被拆开的资源数（如「¥150」「3 175」「3100」）误当下一行标题
        return len(re.findall(r"[\u4e00-\u9fff]", t)) >= 2

    return sorted((b for b in boxes if _is_title(b)), key=lambda b: b.y)


_DONE_WORD_EXPANSIONS = {
    "收获": ("收获", "收获奖励"),
    "领取": ("领取", "领取奖励"),
}


def _effective_done_words(done_words) -> tuple[str, ...]:
    out: list[str] = []
    for raw in done_words:
        w = norm(raw)
        if not w or w in DONE_STATUS_WORDS or is_danger(w):
            continue
        for alias in _DONE_WORD_EXPANSIONS.get(w, (w,)):
            if alias not in out:
                out.append(alias)
    return tuple(out) or DEFAULT_DONE_WORDS


def row_panel(name_box, width: float) -> tuple[float, float, float]:
    """一行右侧的状态、倒计时和按钮在哪一块：左、上、下三条边。"""
    return 0.68 * width, name_box.y - 0.02 * width, name_box.y + 0.1 * width


def parse_rows(boxes, names: list[str], width: float,
               done_words=DEFAULT_DONE_WORDS) -> dict[str, Row]:
    rows: dict[str, Row] = {}
    titles = _title_boxes(boxes, width)
    btn_done_words = _effective_done_words(done_words)
    for name in names:
        matches = [b for b in titles if norm(name) == norm(b.text)] or \
                  [b for b in titles if norm(name) in norm(b.text)]
        if len(matches) != 1:
            continue  # 没找到或有歧义：宁可不处理
        nb = matches[0]
        # 实测行距约 0.111W，本行按钮在 nb.y+0.050W、奖励栏在 nb.y+0.058W；
        # 要求下一行标题至少在 nb.y+0.08W 以下，防止本行奖励文字误截断按钮。
        later = [t.y for t in titles if t.y > nb.y + 0.08 * width]
        left, top, bottom = row_panel(nb, width)
        bottom = min([bottom] + [y - 0.01 * width for y in later])
        panel = [b for b in boxes if top <= b.y <= bottom and b.x > left]
        # 仅右侧下半区是真正可点击的按钮区（排除上方状态文字「已完成」和倒计时）
        btn_area = [b for b in panel if b.x > 0.80 * width and b.y > nb.y + 0.025 * width]
        row = Row(name, nb)
        texts = [norm(b.text) for b in panel]
        timers = [(b, parse_timer(b.text)) for b in panel if b.y < nb.y + 0.05 * width]
        timers = [(b, s) for b, s in timers if s is not None]
        has_cancel = any("远征取消" in t or "取消" in t for t in texts)
        has_running = any("远征中" in t for t in texts)
        has_done_status = any(any(w in t for w in DONE_STATUS_WORDS) for t in texts)
        dispatch = [b for b in btn_area if norm(b.text) == "派遣舰队"]
        done = [b for b in btn_area if norm(b.text) in btn_done_words
                and not is_danger(b.text)]
        has_need = any("需耗时" in t for t in texts)
        timer_vals = {s for _, s in timers}
        has_zero_timer = 0 in timer_vals
        conflicting_timers = len(timer_vals) > 1
        positive_timer = len(timer_vals) == 1 and not has_zero_timer

        if conflicting_timers:
            rows[name] = row
            continue
        if len(done) == 1 and not has_cancel and not has_running and not dispatch:
            row.state, row.button = "done", done[0]
        elif len(dispatch) == 1 and not has_cancel and not has_running and not done:
            row.state, row.button = "idle", dispatch[0]
        elif not has_zero_timer and (has_cancel or has_running or (positive_timer and not has_need and not has_done_status)) \
                and not dispatch and not done:
            row.state = "running"
            if positive_timer:
                row.remaining = next(iter(timer_vals))
        rows[name] = row
    return rows
