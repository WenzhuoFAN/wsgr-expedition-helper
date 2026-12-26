"""认出出征路上的每个画面，并按录下的操作决定在这个画面上点什么。纯逻辑：不截图，也不点。

「选择战况」、迂回和大部分提示来自公开的游戏资料，其余画面的文字和位置都核对过真实截图。
点的是认出来的按钮本身，位置只用来分辨左右上下（都按截图宽度 W 换算）。
认不出、拿不准的画面一律不点：等它过去，或者停下来提醒。
"""
from __future__ import annotations

import copy
import itertools
import re
from dataclasses import dataclass, field, replace

from .parse import PAGE_NAMES, classify, norm, without_hint

DEPART, FIGHT, CONTINUE, RETRY = "开始出征", "开始战斗", "点击继续", "重试"
ADVANCE, HOME = "前进", "回港"
CHASE, LET_GO = "追击", "放弃"
RETREAT, DETOUR, EXERCISE = "撤退", "战术迂回", "演习"
FORMATIONS = ("单纵阵", "复纵阵", "轮型阵", "梯形阵", "单横阵")
ENEMY_BUTTONS = (FIGHT, RETREAT, DETOUR, "远程打击")
CONTINUE_SPOT = (0.92, 0.735)  # 「点击继续」的位置，按宽度算；获得舰船的画面上没有这几个字，也点这里
DIALOG_BUTTONS = ("确认", "确定", "取消", "重试", "关闭", "知道了", "我知道了")
BADGE_SIDE = 0.3  # 战斗结果上，自己的舰船在左边这么宽里
BATTLE_RE = re.compile("同航|反航|优势|劣势|[纵形型横]阵")  # 战斗画面最上面：双方的阵型和航向
SHIP_RE = re.compile("[舰艇母巡驱潜]$")  # 获得舰船：名字下面的舰种，在右上角
UNDER_WAY = 3  # 迂回之后看到几次航行，才算真的绕过去了：没成时，地图也会露出来一下
DAMAGED_RE = re.compile("大[破坡酸阪级級]")  # 实测：普通屏幕上字小，「大破」会认成这些
SAME_PAGE = 5  # 点过的画面离开又回来（那一下没有送到），最多照原来的再点几轮
PLACE_RE = re.compile(r"(?<!\d)(\d{1,2}-\d{1,2})(?!\d)")

SCENE_NAMES = {
    "sortie_prepare": "出征准备页", "situation": "「选择战况」", "sailing": "航行中", "enemy": "敌舰情报",
    "formation": "阵型选择", "battle": "战斗中", "missile": "远程打击结果", "night": "夜战选择",
    "battle_result": "战斗结果", "battle_exp": "战斗经验", "spoils": "战利品", "ship": "获得舰船", "advance": "「前进 / 回港」", "flagship_return": "旗舰大破的提示",
    "retry": "网络提示", "dock_full": "船坞已满的提示", "refused": "不能出征的提示", "garrison": "「确认驻守」",
    "dialog": "没见过的对话框",
}
CHOICES = ("situation", "enemy", "formation", "night", "advance")  # 要按录下的来选的画面
PASSED = {"battle_result": CONTINUE, "battle_exp": CONTINUE, "spoils": CONTINUE, "missile": CONTINUE, "flagship_return": HOME}  # 只有一条路
ASHORE = ("sortie", "home")  # 看到它们，这一趟就结束了
HURT_AHEAD = "有舰船大破，没有点「前进」。到游戏里决定前进还是回港"
REFUSED = {
    "dock_full": "船坞满了，不能出征。先去解体或者强化几艘，再接着执行",
    "refused": "有舰船大破，没有出征。先修理，再接着执行",
    "garrison": "游戏在问要不要驻守，录制里没有这一步，先停下",
    "dialog": "游戏弹出了没见过的对话框，没有点。先到游戏里看一眼",
}


LABELLED = (*CHOICES, *ASHORE, "sortie_prepare", "expedition", "prepare", "result", "continue_dialog")  # 录制时要记下的


def scene_name(page: str) -> str:
    return SCENE_NAMES.get(page) or PAGE_NAMES.get(page, PAGE_NAMES["unknown"])


@dataclass(frozen=True)
class Scene:
    page: str = "unknown"
    buttons: dict = field(default_factory=dict)  # 文字 → 字框
    hurt: bool = False  # 有舰船大破
    place: str = ""  # 出征页上选中的地图，比如 9-5；在演习那一栏时是「演习」
    width: float = 1.0

    def hit(self, x: float, y: float) -> str:
        """这个位置点的是哪个按钮；都不沾边时返回空。坐标是截图里的像素。"""
        near = {}
        for word, box in self.buttons.items():
            across, down = abs(box.x - x) / self.width, abs(box.y - y) / self.width
            if self.page == "formation":  # 五行，点一行里的哪里都行
                if down < 0.06 and across < 0.45:
                    near[word] = down
            elif across < 0.1 and down < 0.05:
                near[word] = across + down
        return min(near, key=near.get) if near else ""


def refusal(scene: Scene) -> str:
    """停在这个画面上就不能出征，返回原因；没有问题时返回空。"""
    if scene.hurt and scene.page in ("sortie_prepare", "dialog"):
        return REFUSED["refused"]
    return REFUSED.get(scene.page, "")


def damaged(text: str) -> bool:
    """是不是舰船头像下的「大破」「撤退」。「撤」常常认错，「退」不会；「撤退」是血量见底，不会比大破轻。"""
    return "退" in text or DAMAGED_RE.search(text) is not None


def _chinese(text: str) -> str:
    """只留汉字，并改正实际认错过的按钮：「梯」是斜体，几乎认不对；「继续」压在立绘上，会认成「然续」。"""
    word = re.sub(r"[^\u4e00-\u9fff]", "", text).replace("迁回", "迂回")
    if re.fullmatch("点击(.续|继.)", word):
        return CONTINUE
    return _formation(word) or word


def _formation(word: str) -> str:
    """是哪个阵型。常常认错一个字（「単横阵」「様形阵」）；画面还在滑进来时，最后一个字会缺一半（「单纵降」「复纵」）。"""
    if not (m := re.fullmatch("(.)([纵縱横橫型形])[阵陣降阝际]?", word)):
        return ""
    first, kind = m.groups()
    if kind in "横橫":
        return "单横阵"
    if kind in "纵縱":
        return "单纵阵" if first in "单単單" else "复纵阵" if first in "复複復" else ""
    return "轮型阵" if first in "轮輪" or (kind == "型" and first not in "梯様") else "梯形阵"


def _all_rows(found: dict, width: float) -> dict:
    """五个阵型从上到下总是这个顺序，隔得一样远：有一两行没认出来的，按认出来的几行推算在哪里。"""
    rows = {FORMATIONS.index(word): box for word, box in found.items()}
    first, last = min(rows), max(rows)
    top, apart = rows[first].y, (rows[last].y - rows[first].y) / (last - first)
    if apart <= 0 or any(abs(box.y - top - (row - first) * apart) > 0.01 * width for row, box in rows.items()):
        return found  # 排得不对，不推算
    whole = {}
    for row, word in enumerate(FORMATIONS):
        whole[word] = box = found.get(word) or copy.copy(rows[first])
        if word not in found:
            box.text, box.y = word, top + (row - first) * apart
    return whole


def read_scene(boxes, width: float) -> Scene:
    """先认对话框，再认画面：对话框后面的画面只是变暗，文字照样认得出来。"""
    named: dict[str, list] = {}
    boxes = without_hint(boxes, width)
    for box in boxes:
        named.setdefault(_chinese(box.text), []).append(box)
    texts = [norm(box.text) for box in boxes]

    def said(*words) -> bool:
        return any(word in text for text in texts for word in words)

    def button(word, left=0.0, right=1.0, top=0.0, bottom=1.0):
        found = [box for box in named.get(word, ())
                 if left <= box.x / width <= right and top <= box.y / width <= bottom]
        return found[0] if len(found) == 1 else None

    def scene(page, *words, **more) -> Scene:
        return Scene(page, {word: box for word in words if (box := button(word))}, width=width, **more)

    def pair(first, second) -> bool:
        """并排的两个按钮，一左一右。"""
        a, b = button(first), button(second)
        return a is not None and b is not None and 0.1 * width < b.x - a.x < 0.5 * width \
            and abs(a.y - b.y) < 0.03 * width

    warned = any(DAMAGED_RE.search(text) for text in texts)
    if said("网络", "连接", "超时", "服务器") and button(RETRY, 0.2, 0.8, 0.3, 0.65):
        return scene("retry", RETRY)
    if said("船坞已满"):
        return scene("dock_full")
    if said("无法出征", "大破状态"):
        return scene("refused", hurt=True)
    if said("确认驻守"):
        return scene("garrison")
    if pair(ADVANCE, HOME):
        return scene("advance", ADVANCE, HOME, hurt=warned)
    if pair(CHASE, LET_GO):
        return scene("night", CHASE, LET_GO)
    if button(HOME, 0.4, 0.6) and not said(ADVANCE):
        return scene("flagship_return", HOME, hurt=True)
    if any(button(word, 0.2, 0.8, 0.3, 0.65) for word in DIALOG_BUTTONS):
        return scene("dialog", hurt=warned)
    if said("远征完成"):
        return Scene(classify(boxes, width).page, width=width)
    go_on = {CONTINUE: box} if (box := button(CONTINUE, 0.7, 1.0, 0.5, 1.0)) else {}
    hurt = any(box.x < BADGE_SIDE * width and damaged(box.text) for box in boxes)
    titled = button("战斗结果", bottom=0.15) is not None
    if said("剩余经验") and (titled or go_on):  # 立绘是白色的时候，「点击继续」认不出来
        return Scene("battle_exp", go_on, hurt, width=width)
    if titled:
        return Scene("battle_result", go_on, hurt, width=width)
    if said("远程打击结果"):
        return Scene("missile", go_on, width=width)
    if sum(button(word) is not None for word in FORMATIONS) >= 3:  # 敌舰情报和战斗画面上也有阵型，但最多两个
        return Scene("formation", _all_rows(scene("", *FORMATIONS).buttons, width), width=width)
    if button(FIGHT, 0.6, 1.0, 0.5, 1.0):
        return scene("enemy", *ENEMY_BUTTONS)
    if said("选择战况"):
        return scene("situation")
    if button(DEPART, 0.6, 1.0, 0.5, 1.0) and (said("出征准备") or said("快速补给", "快速修理")):
        return scene("sortie_prepare", DEPART, hurt=warned)
    if go_on:  # 也可能是没认出标题的战斗结果
        return Scene("spoils", go_on, hurt, width=width)
    # 下面三种画面上有舰船说的话，里面什么词都可能有，所以要在找弹窗之前认
    kinds = [box for box in boxes if 0.7 < box.x / width < 0.95 and 0.1 < box.y / width < 0.22]
    if any(SHIP_RE.search(_chinese(box.text)) for box in kinds) \
            and any(box.y > 0.6 * width and len(norm(box.text)) >= 6 for box in boxes):
        return Scene("ship", width=width)
    top = [box for box in boxes if 0.03 * width < box.y < 0.15 * width]
    if any(BATTLE_RE.search(norm(box.text)) for box in top):
        return Scene("battle", width=width)
    if any(0.35 < box.x / width < 0.7 and PLACE_RE.match(norm(box.text)) for box in top):  # 「9-5|南大洋群岛」
        # 这几个画面后面也是地图；它们的按钮没认全，不能当成航行
        return Scene("unknown" if said("敌方", "阵型", "舰队补给") else "sailing", width=width)
    page = classify(boxes, width).page
    if page == "sortie":
        places = {m[1] for box in boxes if box.x > 0.5 * width and (m := PLACE_RE.search(norm(box.text)))}
        place = places.pop() if len(places) == 1 else EXERCISE if "挑战" in texts and not places else ""
        return Scene(page, place=place, width=width)
    return Scene(page, width=width)


# ----- 录下的每一步是在哪个画面点的 -----
def label_step(step, scene: Scene, x: float, y: float):
    """记下这一步点的是哪个画面的哪个按钮；x、y 是截图里的像素。认不出的、自己会过去的画面不记。"""
    if scene.page not in LABELLED:
        return step
    if scene.page == "sortie":
        return replace(step, page="sortie", button=scene.place)
    word = scene.hit(x, y) if len(step.path) == 1 else ""
    if scene.page in CHOICES and scene.page != "situation" and not word:
        return step  # 点在空白处，没有选什么
    return replace(step, page=scene.page, button=word)


CORNER = (0.8, 0.97, 0.7, 0.78)  # 「开始出征」「开始战斗」都在右下角
BATTLE_SECONDS = 10.0  # 选完阵型要看着打完，隔这么久才会有下一次点击
QUICK_SECONDS = 1.0  # 隔不到这么久的两下是连着点的：点第二下时，画面多半已经在变了
TOP_ROW, ROW = 0.274, 0.0945  # 选阵型的五行：第一行的中间在哪里，每行隔多远


def _in_corner(step, size) -> bool:
    _, x, y = step.path[0]
    left, right, top, bottom = CORNER
    return len(step.path) == 1 and left <= x / size[0] <= right and top <= y / size[0] <= bottom


def _row(step, size) -> int | None:
    """这一下的位置在选阵型的第几行上；不在那几行上时返回 None。"""
    _, x, y = step.path[0]
    row = round((y / size[0] - TOP_ROW) / ROW)
    return row if len(step.path) == 1 and x / size[0] > 0.48 and 0 <= row < len(FORMATIONS) else None


def _fights(steps: tuple) -> list[tuple[int, int]]:
    """出征之后的每一仗，是从哪一步到哪一步：从「开始出征」或者「前进」之后，到下一次「前进 / 回港」或者回来。"""
    fights, begin = [], None
    for i, step in enumerate(steps):
        if step.button == DEPART or step.page in ("advance", *ASHORE):
            if begin is not None and i > begin:
                fights.append((begin, i))
            sailing = step.button == DEPART or (begin is not None and step.page == "advance" and step.button != HOME)
            begin = i + 1 if sailing else None
    return fights if begin is None else [*fights, (begin, len(steps))]


def _unread_formation(steps: tuple, begin: int, stop: int, size) -> int | None:
    """这一仗点过阵型，却没认出来：返回是哪一步；拿不准时返回 None。

    选完阵型要看着打完，所以打之前最后点的就是阵型。前面可能还有等得不耐烦多点的几下：都点在同一行上才算数。
    猜错了会选错阵型，所以有别的可能就不猜。
    """
    if any(step.page == "formation" for step in steps[begin:stop]):
        return None
    waits = [i for i in range(begin, min(stop, len(steps) - 1)) if steps[i + 1].wait >= BATTLE_SECONDS
             and not (steps[i].page or _in_corner(steps[i], size)) and steps[i + 1].page not in ("enemy", "sortie_prepare")]
    if not waits or (len(waits) > 1 and _in_corner(steps[waits[0] + 1], size)):
        return None  # 隔了很久才点右下角，后面又隔了很久：分不清点的是「开始战斗」还是「点击继续」
    if any(_row(steps[i], size) is not None for i in waits[1:]):
        return None  # 后面那一下也像是选阵型：前面点的可能只是等得不耐烦，也可能中间漏了一次「前进」
    last = waits[0]
    start = max((i + 1 for i in range(begin, last + 1) if steps[i].page or _in_corner(steps[i], size)), default=begin)
    if begin < start <= last and steps[start].wait >= BATTLE_SECONDS:
        return None  # 这么久可能已经打完了：选阵型的那一下没有录到，这是在点掉战斗结果
    rows = {_row(step, size) for step in steps[start:last + 1]}
    return last if len(rows) == 1 and None not in rows else None


def unread_formations(steps: tuple) -> bool:
    """有没有哪一仗没认出选的是哪个阵型：第一仗的，执行到那里会停；后面的，会照前一仗的选。"""
    for begin, stop in _fights(steps):
        if any(step.page == "formation" or step.button == RETREAT for step in steps[begin:stop]):
            continue
        known = any(step.page == "formation" for step in steps[:begin])
        fought = any(step.wait >= BATTLE_SECONDS and step.page != "sortie_prepare" for step in steps[begin + 1:stop + 1])
        if fought or not (known or stop < len(steps)):  # 没隔多久就又在选地图、又点「开始出征」：这一趟没有打
            return True
    return False


def not_departed(steps: tuple) -> list[tuple[int, int, int]]:
    """录下了海上的画面，却没有录到「开始出征」的那几趟：（出发前从哪一步起，海上的第一步，到哪一步为止）。"""
    trips = []
    ashore = [0, *(i for i, step in enumerate(steps) if i and step.page in ASHORE), len(steps)]
    for begin, stop in itertools.pairwise(ashore):
        first = next((i for i in range(begin, stop) if steps[i].page in CHOICES), stop)
        if first < stop and not any(step.button == DEPART for step in steps[begin:first]):
            trips.append((begin, first, stop))
    return trips


def cannot_play(steps: tuple) -> str:
    """录漏了要紧的一步，照着打会打错：返回原因；没有问题时返回空。"""
    if any(step.button == ADVANCE for _, first, stop in not_departed(steps) for step in steps[first:stop]):
        return f"录制里少了「{DEPART}」这一步。从出征页开始重新录一次就好"
    if not any(step.button == DEPART for step in steps):  # 战役也要选阵型，打完不问前进还是回港
        return ""
    fought = {}  # 上一次「开始战斗」、上一次选阵型是第几步，之后还没有选前进还是回港
    for i, step in enumerate(steps):
        if step.page == "formation" or step.button == FIGHT:
            if step.page in fought and sum(later.wait for later in steps[fought[step.page] + 1:i + 1]) >= BATTLE_SECONDS:
                return f"录制里少了一次「{ADVANCE}」。从出征页开始重新录一次就好"
            fought[step.page] = i
        elif step.page in ("advance", *ASHORE) or step.button == DEPART:
            fought = {}
    return ""


def _same_spot(step, before, size) -> bool:
    """在同一个画面的同一个地方又点了一次。"""
    if (step.page, step.button) != (before.page, before.button) or len(step.path) + len(before.path) != 2:
        return False
    if step.page in CHOICES and step.button:
        return True  # 按钮有大有小，点在上面哪里都一样
    (_, x, y), (_, old_x, old_y) = step.path[0], before.path[0]
    return max(abs(x - old_x), abs(y - old_y)) < 0.05 * size[0]


def _tapped_again(step, following) -> bool:
    """画面反应慢，才又点了一次：只算一下。following 是后面那一步。"""
    if step.wait >= BATTLE_SECONDS:
        return False
    if step.page == "sortie":  # 翻地图、选演习的对手，本来就要连着点
        return step.button != EXERCISE and following is not None and following.page == "sortie_prepare"
    return bool(step.button) or (step.page in ASHORE and following is not None and following.page not in ("", step.page))


def complete_pages(steps: tuple, page: str, size: tuple[float, float]) -> tuple:
    """补上没记下的画面，去掉多点的几下（执行时没点到会自己再点）。

    「开始出征」、选阵型没认出来，但看得出是哪一步：补上它。
    一步都没记的，是还不会记画面的旧版录的。从出征页开始、只打一仗的认得出来：右下角的「开始出征」，
    右下角的「开始战斗」，选阵型，看着打完，点掉战斗结果，最后选回港还是前进。别的样子不猜，原样返回。
    """
    labels = {}
    for begin, first, stop in not_departed(steps):
        start = next((i for i in range(begin, first) if not steps[i].page and _in_corner(steps[i], size)), None)
        sortie = steps[begin].button not in ("", EXERCISE) or any(step.page in ("enemy", "advance") for step in steps[first:stop])
        if start is not None and sortie:  # 演习也要选阵型，但不选地图，也不问前进还是回港
            labels[start] = ("sortie_prepare", DEPART)
    if not any(step.page for step in steps):
        start = next((i for i, step in enumerate(steps) if _in_corner(step, size)), 0)
        fights = [i for i in range(start + 2, len(steps) - 1) if steps[i + 1].wait >= BATTLE_SECONDS]
        last = len(steps) - 1
        if start == 0 or page != "sortie" or len(fights) != 1 \
                or not _in_corner(steps[fights[0] - 1], size) or last == fights[0] + 1:
            return steps
        labels = {0: ("sortie", ""), start: ("sortie_prepare", DEPART), fights[0] - 1: ("enemy", FIGHT),
                  fights[0]: ("formation", ""), last: ("advance", "")}
    steps = tuple(replace(step, page=labels[i][0], button=labels[i][1]) if i in labels else step
                  for i, step in enumerate(steps))
    for fight in _fights(steps):
        if (i := _unread_formation(steps, *fight, size)) is not None:
            steps = (*steps[:i], replace(steps[i], page="formation"), *steps[i + 1:])
    if page == "sortie" and not steps[0].page and steps[1].button == DEPART \
            and not _in_corner(steps[0], size):
        steps = (replace(steps[0], page=page), *steps[1:])  # 没点中时可以再点一次
    kept = []
    for i, step in reversed(list(enumerate(steps))):
        following = kept[-1] if kept else None
        if i and _same_spot(step, steps[i - 1], size):
            if _tapped_again(step, following):
                continue
            if step.wait < QUICK_SECONDS and (following is None or not following.page):
                step = replace(step, page="", button="")  # 前一下可能已经离开了这个画面，不能等它再出来：照时间点
        kept.append(step)
    return tuple(reversed(kept))


# ----- 海上：看到什么画面做什么 -----
@dataclass(frozen=True)
class Act:
    kind: str  # "press" 点 button；"step" 点录下的位置；"tap" 点一下「点击继续」的位置；"wait"；"stop"；"home"
    note: str = ""  # stop：为什么停，直接给用户看
    button: str = ""
    step: object = None

    @property
    def wait(self) -> float:
        return self.step.wait if self.step is not None else 1.0


class Voyage:
    """一趟出征。每一仗打多久、走几个点、有没有夜战，每次都可能不一样，所以只看画面，不数步数，也不看时间。"""

    def __init__(self, steps: tuple, index: int, spot):
        """index：「开始出征」之后的第一步。spot(step)：录下的位置在截图里是哪个像素。"""
        self.steps, self.index, self.spot = steps, index, spot
        # 下一趟从这里出发。中间没有别的画面，就是录制时「开始出征」点了两下
        self.end = next((i for i in range(index, len(steps)) if steps[i].button == DEPART
                         and any(step.page in (*CHOICES, *ASHORE) for step in steps[index:i])), len(steps))
        self.hurt = False  # 有舰船大破
        self.judged = False  # 这一仗的战斗结果看清楚了，知道有没有大破
        self.settling = False  # 刚看过战斗结果：后面可能是没有固定文字的画面，比如获得了装备
        self.sailed = False  # 真的出发了
        self.let_go = 0  # 录制里没有夜战，替你放弃了几次
        self._last = "sortie_prepare", Act("press", button=DEPART)  # 上一个认得出来的画面，在那里选了什么
        self._again = 0  # 又回到那个画面几次
        self._dodging = 0  # 点了「战术迂回」，还不知道成没成：再看到这么多次航行，就是成了

    def notice(self, scene: Scene):
        """每看一眼都要告诉它：烟雾会挡住大破的标记，要多看几眼。"""
        page = scene.page
        self.hurt = self.hurt or scene.hurt
        self._dodging -= self._dodging and page == "sailing"
        if page not in ("unknown", "sailing", self._last[0]):  # 航行的画面就在「前进 / 回港」后面
            self._last, self._again = ("", None), 0
        if page in ("battle_result", "battle_exp", "spoils"):
            self.settling = self.sailed = True
            self.judged = self.judged or (page == "battle_result" and bool(scene.buttons))  # 动画放完，标记才齐
        elif page in CHOICES or page in ("battle", "sailing"):
            self.settling, self.sailed = False, True
            if page in ("formation", "enemy", "battle"):
                self.judged = False
        elif page == "flagship_return":
            self.settling = False

    def decide(self, scene: Scene) -> Act:
        """到了一个新画面该做什么。同一个画面只问一次；离开又回来的，是那一下没有送到，照原来的再点。"""
        page = scene.page
        if page == self._last[0]:
            self._again += 1
            return self._last[1] if self._again <= SAME_PAGE else Act("stop", f"在{scene_name(page)}点了几次都没有反应")
        if page in REFUSED:
            return Act("stop", refusal(scene))
        if page in PASSED:
            return Act("press", button=PASSED[page])
        if page in CHOICES:
            act = self._choose(scene)
            if page == "enemy":
                self._dodging = UNDER_WAY if act.button == DETOUR else 0
            if act.kind != "stop" and act.button != DETOUR:  # 迂回之后又看到敌舰情报，多半已经是下一个点
                self._last = page, act
            return act
        if page in ASHORE:
            if not self.sailed:
                return Act("stop", f"点了「{DEPART}」，但没有出发")
            return Act("home")
        if page == "ship" or (page == "unknown" and self.settling):
            return Act("tap")
        if page in ("unknown", "battle", "sailing"):
            return Act("wait")
        return Act("stop", f"正在出征，却到了{scene_name(page)}，先停下")

    def next_ashore(self, page: str) -> int:
        """回来之后接着做哪一步；没有了就返回总步数。"""
        return next((i for i in range(self.index, len(self.steps)) if self.steps[i].page == page), len(self.steps))

    def _choose(self, scene: Scene) -> Act:
        page = scene.page
        # 只在这一仗里找，不能把后面的点选的「追击」「撤退」拿到这里用
        node = next((i for i in range(self.index, self.end) if self.steps[i].page == "advance"), self.end)
        found = next((i for i in range(self.index, min(node + 1, self.end)) if self.steps[i].page == page), None)
        if self._dodging and page != "enemy":  # 迂回没成，要在这里打：阵型照后面的选，后面的留到下一个点；之后去哪没录过
            found = None if page == "advance" else found
        elif found is not None:
            self.index = found + 1
        if found is None and page not in ("advance", "enemy"):  # 这次比录制时多走了点，照上一次的选；这两样不能猜
            found = next((i for i in reversed(range(self.index)) if self.steps[i].page == page), None)
        if found is None:
            if page == "enemy":  # 录制时没有侦察到敌人，直接选了阵型
                return Act("press", button=FIGHT)
            if page == "night":
                self.let_go += 1
                return Act("press", button=LET_GO)
            if page == "formation":  # 出征都要选阵型，录制时一定点过
                return Act("stop", "录制时没认出你选的是哪个阵型，先停下。重新录一次就好")
            what = {"advance": "该前进还是回港", "situation": "选哪个战况"}[page]
            return Act("stop", f"录制里没有这一步，不知道{what}，先停下")
        step = self.steps[found]
        if page == "situation":
            return Act("step", step=step)
        word = step.button or scene.hit(*self.spot(step))
        if not word and page != "advance":  # 旧版录的只有位置：等那个位置上的按钮认出来
            return Act("press", step=step)
        if not word:
            return Act("stop", f"录下的位置对不上{scene_name(page)}上的按钮，没有点。重新录一次就好")
        if word == ADVANCE:
            if self.hurt:
                return Act("stop", HURT_AHEAD)
            if not self.judged:
                return Act("stop", "没看清战斗结果，不确定有没有舰船大破，所以没有点「前进」。到游戏里看一眼")
        return Act("press", button=word, step=step)
