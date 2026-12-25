# SPDX-License-Identifier: GPL-3.0-or-later
"""桌面挂件（Widgets Board）离屏回归测试。

覆盖：board.json 存取与越界钳制、挂件渲染、列数重排、透明度实时
预览与悬停恢复、一键收起/展开、折叠横条状态点、管理对话框勾选与
列数/透明度预览信号、主窗口接线（数据推送与显示开关）。

与 theme_test 同样禁写运行数据：假设备不得泄漏进 devices_cache.json
或 board.json。
"""

import os
import sys

os.environ["QT_QPA_PLATFORM"] = "offscreen"

# 配置写入临时目录：测试绝不能碰项目根下的真实配置
from tests._isolate import isolate

isolate()

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QCursor, QEnterEvent, QGuiApplication, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

app = QApplication([])

from app.core import cache as _device_cache
_device_cache.save = lambda *a, **k: None

from app.core import board_store
from app.core.board_store import BG_TRANSPARENT

# 防回归：测试必须写在临时目录。隔离一旦失效，跑测试就会清空用户的
# 真实挂件设备（曾真实发生，用户表现为"每次启动设置都丢"）
from app.core import _json_store
assert "mihome-test-" in str(_json_store.data_dir()), \
    f"测试数据目录未隔离，会污染真实配置: {_json_store.data_dir()}"
from app.core.models import DeviceInfo
from app.core.service import MijiaService
from app.core.jobs import JobExecutor
from app.ui import si_theme
from app.ui.si_theme import SiColors
from app.ui.theme_service import apply_theme
from app.ui.widgets_board import (
    WidgetsBoard, _BoardPalette, _COLLAPSE_HEIGHT, _EDGE_PEEK_W, _MIN_BOARD_WIDTH)
from app.ui.board_manager import BoardManagerDialog

# 测试全程离线：挂件建卡后会补拉开关状态，假设备没有真实云端，
# 不桩掉会真的发网络请求并让任务线程迟迟不退出
WidgetsBoard.refresh_power = lambda self, dids: None

# ---------- 1. board.json 存取与越界钳制 ----------
board_store.save_devices(["d3", "d1", "d3", "d2"])
assert board_store.load_devices() == ["d3", "d1", "d2"], "去重保序失败"
board_store.set_columns(4)
assert board_store.get_columns() == 4
board_store.set_columns(99)
assert board_store.get_columns() == 9, "列数上限未钳制"
board_store.set_columns(0)
assert board_store.get_columns() == 1, "列数下限未钳制"
board_store.set_columns(3)
board_store.set_opacity(0.5)
assert abs(board_store.get_opacity() - 0.5) < 1e-6
board_store.set_opacity(2.0)
assert board_store.get_opacity() == 1.0, "透明度上限未钳制"
board_store.set_opacity(0.01)
assert board_store.get_opacity() == 0.30, "透明度下限未钳制"
board_store.set_geometry(120, 80, 500, 300)
assert board_store.get_geometry() == (120, 80, 500, 300)
board_store.set_geometry(1, 2, 0, 0)
assert board_store.get_geometry() is None, "非法几何未拒绝"
board_store.set_enabled(True)
assert board_store.get_enabled() is True
board_store.set_enabled(False)
assert board_store.get_enabled() is False
# 旧版两个字段（autostart / visible）必须折算成 enabled，否则升级后
# 用户的挂件要么凭空消失、要么莫名弹出
import json as _json

_legacy = _json_store.data_file("board.json")
_legacy.write_text(_json.dumps(
    {"version": 1, "devices": [], "autostart": True, "visible": False}),
    encoding="utf-8")
assert board_store.get_enabled() is True, "旧 autostart=True 未折算为 enabled"
_legacy.write_text(_json.dumps(
    {"version": 1, "devices": [], "autostart": False, "visible": True}),
    encoding="utf-8")
assert board_store.get_enabled() is True, "旧 visible=True 未折算为 enabled"
_legacy.write_text(_json.dumps(
    {"version": 1, "devices": [], "autostart": False, "visible": False}),
    encoding="utf-8")
assert board_store.get_enabled() is False, "旧版两项都关时不应自动开启"
_raw = board_store._read_raw()
assert "autostart" not in _raw and "visible" not in _raw, "迁移后应清掉旧键"
print("1. board.json 存取 + 越界钳制 + 旧开关迁移 OK")

# ---------- 2. 挂件渲染 + 空态 ----------
apply_theme("dark")
# 贴边自动隐藏默认开启；普通用例先关掉（贴边定时器/动画会移动窗口），
# 专门的贴边用例在第 32 节单独打开验证
board_store.set_edge_hide(False)
svc = MijiaService()
jobs = JobExecutor()
devs = [
    DeviceInfo(did=f"d{i}", name=f"设备{i}", model="a.b.c", home_name="家",
               room_name="客厅" if i % 2 == 0 else "卧室", online=(i % 3 != 0))
    for i in range(7)
]
board_store.save_devices([d.did for d in devs])
board = WidgetsBoard(svc, jobs, None)
assert board.columns() == 3
power = {d.did: (True if i % 2 == 0 else False) for i, d in enumerate(devs)}
board.set_devices(devs, power)
board.show()
app.processEvents()
assert board.isVisible()
img = board._root.grab().toImage()
panel = img.pixelColor(img.width() - 8, img.height() // 2)
assert panel.name().upper() in ("#1E1F24", "#F2F3F5"), f"挂件面板底色异常: {panel.name()}"
card = board._cards[devs[0].did]
assert card._power_btn is not None, "已知开关能力的设备应显示电源钮"
# 7 台设备 / 3 列 = 3 行；高度应容得下 3 行卡片
assert board.height() >= 3 * 56, f"挂件高度未按行数计算: {board.height()}"

# 空态：清空清单后显示引导文案而非空白面板
board_store.save_devices([])
board.set_devices(devs, power)
app.processEvents()
assert board._empty.isVisible(), "无设备时应显示空态引导"
assert not board._empty.text().strip() == "", "空态缺引导文案"
print("2. 挂件渲染 + 空态 OK")

# ---------- 3. 列数重排 ----------
board_store.save_devices([d.did for d in devs])
board.set_columns(1)
app.processEvents()
w1 = board.width()
board.set_columns(5)
app.processEvents()
w5 = board.width()
assert w5 > w1, f"列数增加后宽度应变大: {w1} -> {w5}"
assert board_store.get_columns() == 5
grid = board._grid
assert grid.count() == len(devs), f"网格条目数不符: {grid.count()}"
# 9 列越界应被钳到 9
board.set_columns(99)
assert board.columns() == 9
board.set_columns(3)
print("3. 列数重排 OK")

# ---------- 4. 透明度实时预览 + 悬停恢复 ----------
# windowOpacity 由平台按 1/255 量化，断言用 _OPACITY_TOL 而非浮点精确值
_OPACITY_TOL = 1.0 / 255.0 + 1e-6


def _wait_opacity(widget, target: float, timeout: float = 2.0) -> None:
    """等透明度动画跑到目标值：悬停恢复/移开回落是 180ms 的淡入淡出。"""
    import time as _time

    deadline = _time.time() + timeout
    while _time.time() < deadline:
        app.processEvents()
        if abs(widget.windowOpacity() - target) < _OPACITY_TOL:
            return
        _time.sleep(0.01)


board.set_opacity(0.45)
app.processEvents()
assert abs(board.windowOpacity() - 0.45) < _OPACITY_TOL, \
    f"透明度未生效: {board.windowOpacity()}"
assert abs(board_store.get_opacity() - 0.45) < 1e-6, "透明度未落盘"
board.set_opacity(5.0)
assert abs(board.opacity() - 1.0) < 1e-6, "透明度未钳制"
# 鼠标进入 → 恢复不透明
board.set_opacity(0.45)
enter = QMouseEvent(QEvent.Type.Enter, QPoint(5, 5), Qt.MouseButton.NoButton,
                   Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
app.sendEvent(board, enter)
_wait_opacity(board, 1.0)
assert abs(board.windowOpacity() - 1.0) < _OPACITY_TOL, "悬停未恢复不透明"
leave = QMouseEvent(QEvent.Type.Leave, QPoint(5, 5), Qt.MouseButton.NoButton,
                    Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
app.sendEvent(board, leave)
_wait_opacity(board, 0.45)
assert abs(board.windowOpacity() - 0.45) < _OPACITY_TOL, "移开后未恢复设定透明度"
# 预览期间（管理对话框打开）不强制不透明，否则预览值被顶回 1.0
board.setProperty("previewing", True)
app.sendEvent(board, enter)
_wait_opacity(board, 0.45)
assert abs(board.windowOpacity() - 0.45) < _OPACITY_TOL, "预览期间被悬停恢复顶回"
board.setProperty("previewing", False)
app.processEvents()
board.set_opacity(0.92)
print("4. 透明度预览 + 悬停恢复 OK")

# ---------- 5. 一键收起 / 展开 ----------
x0, y0 = board.x(), board.y()
board._collapse()
app.processEvents()
assert board.collapsed is True
assert board_store.get_collapsed() is True
assert board.height() == _COLLAPSE_HEIGHT, f"收起后高度应为 {_COLLAPSE_HEIGHT}: {board.height()}"
assert board._bar.isVisible() and not board._root.isVisible()
assert (board.x(), board.y()) == (x0, y0), "收起后位置应保持不变"
# 折叠横条每台设备一个状态点
dots = board._dot_lay.count() - 1  # 末尾有一个 stretch
assert dots == len(devs), f"状态点数不符: {dots} vs {len(devs)}"
assert board_store.get_collapsed() is True

board._expand()
app.processEvents()
assert board.collapsed is False
assert board_store.get_collapsed() is False
assert board._root.isVisible() and not board._bar.isVisible()
assert board.width() > 120, "展开后应恢复网格宽度"
# 托盘菜单入口走的 toggle：折叠↔展开
board.toggle_collapse()
assert board.collapsed is True
board.toggle_collapse()
assert board.collapsed is False
print("5. 一键收起/展开 OK")


# ---------- 5b. 折叠横条：单击展开 / 拖动移动且不展开 ----------
def _press(widget, global_pos):
    ev = QMouseEvent(QEvent.Type.MouseButtonPress, QPoint(4, 4),
                     Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier)
    ev._gpos = global_pos  # 见下方 _send 的说明
    return ev


def _send_bar_mouse(kind, global_pos, buttons=Qt.MouseButton.LeftButton):
    """把鼠标事件直接送给折叠横条的事件过滤器（走真实 eventFilter 路径）。"""
    return _send(board._bar, kind, global_pos, buttons)


def _send(target, kind, gpos, buttons=Qt.MouseButton.LeftButton):
    """构造带 globalPosition 的伪鼠标事件交给 eventFilter。

    QMouseEvent 的构造函数无法注入 globalPosition，用包装对象补齐；
    eventFilter 只用到 type/button/buttons/globalPosition 四个成员。
    """
    ev = QMouseEvent(kind, QPoint(4, 4), Qt.MouseButton.LeftButton,
                     buttons, Qt.KeyboardModifier.NoModifier)

    class _Wrapped:
        def __init__(self, inner, pos):
            self._inner = inner
            self._gpos = pos

        def type(self):
            return self._inner.type()

        def button(self):
            return self._inner.button()

        def buttons(self):
            return self._inner.buttons()

        def globalPosition(self):
            return QPointF(self._gpos)

    # 事件过滤器挂在"这块挂件"上：按事件目标反查它所属的顶层挂件，
    # 这样 `board` 与测试里新建的其它挂件实例都能直接用同一个 helper
    return target.window().eventFilter(target, _Wrapped(ev, gpos))


board._collapse()
app.processEvents()
assert board.collapsed is True
origin = QPoint(board.x(), board.y())

# 单击（无位移）→ 展开
_send_bar_mouse(QEvent.Type.MouseButtonPress, origin + QPoint(20, 12))
_send_bar_mouse(QEvent.Type.MouseButtonRelease, origin + QPoint(20, 12),
                Qt.MouseButton.NoButton)
app.processEvents()
assert board.collapsed is False, "单击折叠横条应展开"

# 拖动（越过阈值）→ 窗口移动、留在折叠态、位置落盘
board._collapse()
app.processEvents()
assert board.collapsed is True
origin = QPoint(board.x(), board.y())
_send_bar_mouse(QEvent.Type.MouseButtonPress, origin + QPoint(20, 12))
_send_bar_mouse(QEvent.Type.MouseMove, origin + QPoint(90, 52))
app.processEvents()
assert board.collapsed is True, "拖动不应展开"
assert (board.x(), board.y()) == (origin.x() + 70, origin.y() + 40), \
    f"拖动未移动窗口: {board.geometry()}"
_send_bar_mouse(QEvent.Type.MouseButtonRelease, origin + QPoint(90, 52),
                Qt.MouseButton.NoButton)
app.processEvents()
assert board.collapsed is True, "拖动后松手不应展开"
# 拖动位置要落盘，展开后回到新位置
board._expand()
app.processEvents()
assert board.x() == origin.x() + 70, f"展开后未回到拖动后的位置: {board.x()}"
print("5b. 折叠横条单击展开 / 拖动移动 OK")

# 5c. 展开态：标题栏与面板空白处都能拖；单击标题栏收起
assert board.collapsed is False
base = QPoint(board.x(), board.y())
_send(board._handle, QEvent.Type.MouseButtonPress, base + QPoint(40, 8))
_send(board._handle, QEvent.Type.MouseMove, base + QPoint(10, 38))
app.processEvents()
moved = QPoint(board.x() - base.x(), board.y() - base.y())
assert moved != QPoint(0, 0), f"标题栏拖拽失效，窗口未移动: {board.geometry()}"
assert board.collapsed is False, "拖拽标题栏不应改变折叠态"
_send(board._handle, QEvent.Type.MouseButtonRelease, base + QPoint(10, 38),
      Qt.MouseButton.NoButton)
app.processEvents()
assert board.collapsed is False, "拖动后松手不应收起"
print(f"5c. 展开态标题栏拖拽 OK（位移 {moved.x()},{moved.y()}）")

# 5d. 单击标题行 → 收起（不拖动才算点击）
assert board.collapsed is False
click_at = QPoint(board.x(), board.y()) + QPoint(50, 8)
_send(board._handle, QEvent.Type.MouseButtonPress, click_at)
_send(board._handle, QEvent.Type.MouseButtonRelease, click_at,
      Qt.MouseButton.NoButton)
app.processEvents()
assert board.collapsed is True, "单击标题行应收起为细横条"
assert board_store.get_collapsed() is True, "收起状态未落盘"

# 再单击标题行不应有副作用（此时已折叠，标题行不可见）
# 展开回来，确认可以反复收放
board._expand()
app.processEvents()
assert board.collapsed is False
click_at = QPoint(board.x(), board.y()) + QPoint(50, 8)
_send(board._handle, QEvent.Type.MouseButtonPress, click_at)
_send(board._handle, QEvent.Type.MouseButtonRelease, click_at,
      Qt.MouseButton.NoButton)
app.processEvents()
assert board.collapsed is True, "第二次单击标题行未收起"
board._expand()
app.processEvents()
print("5d. 单击标题行收起 OK")

# ---------- 6. 折叠态仍跟随开关状态 ----------
board._collapse()
board._apply_power({devs[0].did: False, devs[1].did: True})
app.processEvents()
assert board._bar.isVisible(), "折叠态应只更新状态点，不展开网格"
board._expand()
print("6. 折叠态状态同步 OK")

# ---------- 7. 管理对话框：勾选 + 列数/透明度预览信号 ----------
board_store.save_devices([devs[0].did, devs[2].did])
dlg = BoardManagerDialog(devs, None)
assert dlg.selected_dids() == [devs[0].did, devs[2].did], "初始勾选未按存储顺序"
previews = {"opacity": [], "columns": []}
dlg.opacity_preview.connect(previews["opacity"].append)
dlg.columns_preview.connect(previews["columns"].append)
# 勾选一台新设备
target = devs[4].did
dlg._checks[target].setChecked(True)
assert target in dlg.selected_dids()
# 取消勾选一台已选设备
dlg._checks[devs[0].did].setChecked(False)
assert devs[0].did not in dlg.selected_dids()
# 列数按钮：1–9 共 9 个，点 4 应落盘并发出预览信号
assert len(dlg._col_buttons) == 9, f"列数按钮数量不符: {len(dlg._col_buttons)}"
assert [b.text() for b in dlg._col_buttons] == [str(n) for n in range(1, 10)]
for btn in dlg._col_buttons:
    if btn.text() == "4":
        btn.click()
assert board_store.get_columns() == 4
assert previews["columns"] and previews["columns"][-1] == 4
# 透明度滑块：拖到 40% 应落盘并发出预览信号
dlg._opacity_slider.setValue(40)
assert abs(dlg.opacity() - 0.40) < 1e-6
assert abs(board_store.get_opacity() - 0.40) < 1e-6
assert previews["opacity"] and abs(previews["opacity"][-1] - 0.40) < 1e-6
# 关闭不崩溃（淡出动画路径）
dlg.done(0)
app.processEvents()
print("7. 管理对话框勾选 + 预览信号 OK")

# ---------- 8. 主窗口接线 ----------
sys.path.insert(0, ".")
from app.ui.main_window import MainWindow

# 测试全程离线：主窗口的开关轮询/温湿度拉取都走真实网络，假设备没有
# 云端，桩掉才不会卡住任务线程（挂件的 refresh_power 已在前面桩掉）
MainWindow._refresh_power_states = lambda self, force: None
MainWindow._refresh_metrics = lambda self: None

board_store.set_columns(3)
board_store.set_opacity(0.92)
board_store.save_devices([d.did for d in devs])
win = MainWindow()
assert win._board is not None, "挂件创建失败"
win._apply_devices(devs)
app.processEvents()
# 顶栏状态胶囊：亮灯数/温湿度/耗材按当前范围刷新
win._known_power = {devs[0].did: True, devs[1].did: False}
win._metrics = {devs[0].did: "22.1°C 69%"}
# 温湿度胶囊读原始读数：副标题文案可能被用户改成别的属性，
# 不能从文案里解析，所以这里单独喂一份 _climate
win._climate = {devs[0].did: {"temperature": 22.1, "relative-humidity": 69.0}}
win._consumables = [{"did": devs[0].did, "name": "牙刷", "description": "电池",
                     "value": 22, "threshold": 25, "low": True, "updated": 0}]
win._update_count_label()
assert not win._light_pill.isHidden() and "开启 1" in win._light_pill.text(), \
    f"开启设备数胶囊异常: {win._light_pill.text()}"
assert not win._temp_pill.isHidden() and "22.1" in win._temp_pill.text(), \
    f"温度胶囊异常: {win._temp_pill.text()}"
assert not win._humidity_pill.isHidden() and "69" in win._humidity_pill.text(), \
    f"湿度胶囊异常: {win._humidity_pill.text()}"
assert not win._consumable_pill.isHidden(), "耗材不足胶囊未显示"
# 主窗口设备推送后挂件拿到全量清单
assert len(win._board._dids) == len(devs)
# 关闭主窗口房间筛选不应影响挂件（挂件用全量列表）
before = len(win._board._cards)
win._select_room("客厅")
app.processEvents()
assert len(win._board._cards) == before, "挂件不应随主窗口房间筛选变化"

# 显示开关
win.hide_board()
app.processEvents()
assert not win._board.isVisible()
win.show_board()
app.processEvents()
assert win._board.isVisible()

# 收起开关（托盘菜单同款入口）
win.toggle_board_collapse()
assert win._board.collapsed is True
win.toggle_board_collapse()
assert win._board.collapsed is False

# 桌面挂件开关：开启 → 显示；关闭 → 隐藏（开关替代旧的 autostart/visible）
board_store.set_enabled(True)
win._apply_board_enabled()
app.processEvents()
assert win._board.isVisible(), "开启「桌面挂件」开关后应显示"
board_store.set_enabled(False)
win._apply_board_enabled()
app.processEvents()
assert not win._board.isVisible(), "关闭开关后应隐藏"
board_store.set_enabled(True)
win._apply_board_enabled()
app.processEvents()

# 温湿度读数同步到挂件副标题
win.show_board()
app.processEvents()
win._metrics[devs[1].did] = "22.5℃ 45%"
win._push_tray_metrics()
app.processEvents()
card1 = win._board._cards.get(devs[1].did)
assert card1 is not None and "22.5℃" in card1._sub.text(), "读数未同步到挂件卡片"
# 隐藏期间推送的读数，显示时应补回（否则一直显示旧值）
win.hide_board()
app.processEvents()
win._metrics[devs[1].did] = "26.0℃ 50%"
win._push_tray_metrics()
win.show_board()
app.processEvents()
assert "26.0℃" in win._board._cards[devs[1].did]._sub.text(), "隐藏期间的读数未补回"

# 主题切换：挂件整窗重建样式
from PySide6.QtGui import QIcon  # noqa: F401  (确保 QtGui 已加载)
win.apply_theme_mode("light")
app.processEvents()
img = win._board._root.grab().toImage()
light = img.pixelColor(img.width() - 8, img.height() // 2)
assert light.name().upper() == "#F2F3F5", f"切浅色后面板底色未刷新: {light.name()}"
win.apply_theme_mode("dark")
app.processEvents()
img = win._board._root.grab().toImage()
dark = img.pixelColor(img.width() - 8, img.height() // 2)
assert dark.name().upper() == "#1E1F24", f"切深色后面板底色未刷新: {dark.name()}"
print("8. 主窗口接线 OK")

# ---------- 9. 「桌面挂件」开关是显示与否的唯一来源 ----------
# 旧版用 autostart + visible 两个字段表达"要不要开"，勾了关不掉、
# 关了又自己弹。现在只有一个 enabled：开着就显示，关着就隐藏。
board_store.set_enabled(False)
win._apply_board_enabled()
app.processEvents()
assert not win._board.isVisible(), "开关关闭 → 必须隐藏"

board_store.set_enabled(True)
win._apply_board_enabled()
app.processEvents()
assert win._board.isVisible(), "开关开启 → 必须显示"

# 点 × 只是本次收起，不动开关（重启后仍会回来）
win._board.hide_by_user()
app.processEvents()
assert not win._board.isVisible()
assert board_store.get_enabled() is True, "点 × 不应改开关状态"
win._apply_board_enabled()      # 模拟下次启动
app.processEvents()
assert win._board.isVisible(), "开关仍开着，重启应恢复显示"

# 关掉开关后再启动也不该出现
board_store.set_enabled(False)
win._apply_board_enabled()
app.processEvents()
assert not win._board.isVisible()
board_store.set_enabled(True)
win._apply_board_enabled()
app.processEvents()
print("9. 桌面挂件开关决定显示（点 × 不改开关）OK")

# ---------- 10. 背景色：预设 / 自定义 / 跟随主题 ----------
# 存储层：只认 #rrggbb，非法值不写盘（写坏会把挂件刷成全黑或透明）
board_store.set_bg("#000000")
assert board_store.get_bg() == "#000000", "背景色未落盘"
board_store.set_bg("黑色")
assert board_store.get_bg() == "#000000", "非法颜色不得覆盖已有值"
board_store.set_bg("#ABCDEF")
assert board_store.get_bg() == "#abcdef", "颜色应统一小写"

win.show_board()
app.processEvents()
# 1) 纯黑应立刻生效，且卡片/文字自动反色（黑底黑字是这次要防的核心问题）
win._on_board_background_preview("#000000")
app.processEvents()
assert win._board.bg() == "#000000"
img = win._board._root.grab().toImage()
corner = img.pixelColor(img.width() - 8, img.height() // 2)
assert corner.red() < 40 and corner.green() < 40 and corner.blue() < 40, \
    f"选纯黑后挂件底色不是黑色: {corner.name()}"
name_style = win._board._cards[devs[1].did]._name.styleSheet()
assert "#f2f3f5" in name_style.lower(), f"深色底上文字未转亮色: {name_style}"
# 离线设备的文字要比在线设备更暗（rgba 透明度更低），否则看不出离线
offline_style = win._board._cards[devs[0].did]._name.styleSheet()
assert "rgba(255, 255, 255" in offline_style, \
    f"深色底上离线设备文字未转半透明白: {offline_style}"

# 2) 浅色底（米白）文字要转深色，不能沿用亮字
win._on_board_background_preview("#f5f1e8")
app.processEvents()
name_style = win._board._cards[devs[1].did]._name.styleSheet()
assert "#1a1b1f" in name_style.lower(), f"浅色底上文字未转深色: {name_style}"

# 2b) 边框/色块这类"结构性"颜色必须是不透明色：
# 半透明边框在非整数缩放（系统 125% × 界面 125% = 156%）下会画成
# 2px 渐变线，相邻卡片的对齐位置不同，看起来就是锯齿 + 角上亮斑。
# 跟随主题用的本来就是 hex，所以这个坑只在自定义底色下出现。
for _bg in ("#000000", "#f5f1e8"):          # 深、浅两条派生分支都要查
    win._on_board_background_preview(_bg)
    app.processEvents()
    _pal = win._board.palette
    for _name in ("line", "scrollbar", "scrollbar_hover",
                  "state_unknown_border", "state_off", "offline_sub"):
        _value = getattr(_pal, _name)
        assert _value.startswith("#") and len(_value) == 7, \
            f"自定义底色 {_bg} 下 {_name} 不是不透明色: {_value}"

# 3) 折叠横条跟随同一底色（收起后不能突然变回主题灰）
win._board._collapse()
app.processEvents()
assert "#f5f1e8" in win._board._bar.styleSheet().lower(), \
    f"折叠横条未跟随背景色: {win._board._bar.styleSheet()}"
win._board._expand()
app.processEvents()

# 4) 跟随主题：恢复后与主题色一致，且主题切换能继续带动
win._on_board_background_preview(None)
app.processEvents()
assert win._board.bg() is None
img = win._board._root.grab().toImage()
corner = img.pixelColor(img.width() - 8, img.height() // 2)
assert corner.name().upper() == "#1E1F24", f"恢复跟随主题后底色异常: {corner.name()}"
print("10. 背景色（黑/浅色反色 + 折叠条同步 + 跟随主题）OK")

# ---------- 11. 窗口置顶开关（默认不置顶）----------
from PySide6.QtCore import Qt as _Qt

assert board_store.get_topmost() is False, "置顶应默认关闭"
assert win._board.is_topmost() is False
assert not (win._board.windowFlags() & _Qt.WindowType.WindowStaysOnTopHint), \
    "默认不置顶时窗口标志里不应出现 WindowStaysOnTopHint"
# 非置顶的桌面挂件不允许抢焦点：点一下只响应点击，不把用户正在用的窗口顶走
assert (win._board.windowFlags() & _Qt.WindowType.WindowDoesNotAcceptFocus), \
    "非置顶时应禁止挂件接受焦点"
# 层级归位走原生 SetWindowPos；离屏环境也不该抛异常
win._board.apply_z_order()

# 预览路径只改真实窗口、不落盘（落盘由管理对话框负责，与透明度同一约定）
win._on_board_topmost_preview(True)
app.processEvents()
assert win._board.is_topmost() is True
assert win._board.windowFlags() & _Qt.WindowType.WindowStaysOnTopHint, \
    "开启置顶后窗口标志未带上 WindowStaysOnTopHint"
assert not (win._board.windowFlags() & _Qt.WindowType.WindowDoesNotAcceptFocus), \
    "置顶时不需要禁止焦点"
assert board_store.get_topmost() is False, "预览路径不应落盘"

# 带落盘的路径（挂件自身 API / 对话框）才写 board.json
win._board.set_topmost(True)
assert board_store.get_topmost() is True, "置顶状态未落盘"
win._board.set_topmost(False)
app.processEvents()
assert board_store.get_topmost() is False
assert not (win._board.windowFlags() & _Qt.WindowType.WindowStaysOnTopHint), \
    "关闭置顶后窗口标志未清除"
assert (win._board.windowFlags() & _Qt.WindowType.WindowDoesNotAcceptFocus), \
    "关闭置顶后应恢复禁止焦点"
# 改窗口标志会重建原生窗口，几何必须还原（否则挂件跳回屏幕左上角）
geo = win._board.geometry()
assert geo.width() > 0 and geo.height() > 0, "切换置顶后窗口尺寸丢失"
assert win._board.isVisible(), "切换置顶后窗口被隐藏了（需重新 show）"

# 标题栏图钉：一键切换置顶，选中态用主题色底
assert hasattr(win._board, "_pin_toggle"), "标题栏缺少置顶图钉按钮"
win._board._pin_toggle.click()
app.processEvents()
assert win._board.is_topmost() is True, "点图钉未开启置顶"
assert SiColors.THEME in win._board._pin_toggle.styleSheet(), \
    f"置顶时图钉未用主题色底: {win._board._pin_toggle.styleSheet()}"
win._board._pin_toggle.click()
app.processEvents()
assert win._board.is_topmost() is False, "再点图钉未取消置顶"
assert SiColors.THEME not in win._board._pin_toggle.styleSheet(), \
    "取消置顶后图钉仍是主题色底"
print("11. 置顶开关（默认关 / 可开可关 / 几何与显示不丢 / 图钉切换）OK")

# ---------- 12. 管理对话框：背景色与置顶的预览信号 ----------
board_store.set_bg(None)
board_store.set_topmost(False)
dlg2 = BoardManagerDialog(devs, None)
# 右上角的 × 已去掉：底部「取消」承担关闭，避免重复入口
assert not hasattr(dlg2, "_close_btn"), "挂件管理窗不应再有关闭按钮"
bg_events: list = []
top_events: list = []
dlg2.background_preview.connect(bg_events.append)
dlg2.topmost_preview.connect(top_events.append)
# 「自动」= 跟随主题，初始应选中
assert dlg2._bg_chips[0].isChecked(), "初始应选中「自动」"
# 点第一个预设色块（纯黑）
dlg2._bg_chips[1].click()
assert board_store.get_bg() == "#000000", "色块未落盘"
assert bg_events and bg_events[-1] == "#000000", f"未发出背景色预览信号: {bg_events}"
# 自定义颜色路径：直接注入 picker 结果，避免测试弹真实取色器
from PySide6.QtGui import QColor as _QColor

orig_picker = dlg2._choose_custom_bg
dlg2._choose_bg(_QColor("#123456").name())
assert board_store.get_bg() == "#123456"
assert all(not c.isChecked() for c in dlg2._bg_chips[1:]), \
    "自定义颜色不在预设里时不应选中任何预设色块"
assert dlg2._bg_hint.text() == "#123456", "提示未显示自定义色号"
# 自动 → 恢复跟随主题
dlg2._bg_chips[0].click()
assert board_store.get_bg() is None
assert bg_events[-1] is None, "恢复跟随主题应发出 None"
# 两个勾选框用自绘样式：选中时画主题色方块 + 对勾，不只是填色
from app.ui.check_box import SiCheckBox

assert isinstance(dlg2._topmost_check, SiCheckBox), "置顶勾选框未用自绘样式"
assert isinstance(dlg2._lock_check, SiCheckBox), "锁定勾选框未用自绘样式"
assert dlg2._topmost_check.sizeHint().width() > 20, "勾选框宽度异常"
# 置顶勾选框
dlg2._topmost_check.setChecked(True)
assert board_store.get_topmost() is True
assert top_events and top_events[-1] is True, f"未发出置顶预览信号: {top_events}"
dlg2.done(0)
app.processEvents()
print("12. 管理对话框背景色 + 置顶预览信号 OK")

# ---------- 13. 搜索设备 + 离线设备（灰名仍可见） ----------
extra_offline = DeviceInfo(did="d_off", name="次卧无人灯", model="a.b.c",
                           home_name="家", room_name="次卧", online=False)
search_devs = devs + [extra_offline]
board_store.save_devices([devs[0].did])
dlg3 = BoardManagerDialog(search_devs, None)
# 离线设备也要能加入挂件（常驻面板常放不常开的灯），只是名字标灰
assert "d_off" in dlg3._rows, "未勾选的离线设备也应出现在候选列表"
off_row = dlg3._rows["d_off"]
off_name = off_row.findChild(QLabel)
assert off_name is not None and SiColors.OFFLINE_TEXT in off_name.styleSheet(), \
    "离线设备名未用灰色显示"
# 已选中的设备即使离线也要保留（否则保存时会被静默丢掉）
board_store.save_devices([devs[0].did, extra_offline.did])
dlg4 = BoardManagerDialog(search_devs, None)
assert extra_offline.did in dlg4._rows, "已选中的离线设备必须保留，否则保存会丢设备"
assert dlg4._checks[extra_offline.did].isChecked()
dlg4.done(0)
app.processEvents()

# 搜索：按设备名过滤（假数据里 设备1 唯一）
dlg3._search.setText("设备1")
app.processEvents()
visible = [d for d, r in dlg3._rows.items() if not r.isHidden()]
assert visible == [devs[1].did], f"按名称搜索未过滤: {visible}"
# 按房间搜索：卧室里的设备都该出现（含离线的 d3，现在也允许加入挂件）
dlg3._search.setText("卧室")
app.processEvents()
visible = [d for d, r in dlg3._rows.items() if not r.isHidden()]
assert set(visible) == {devs[1].did, devs[3].did, devs[5].did}, \
    f"按房间搜索未过滤: {visible}"
# 清空恢复全部
dlg3._search.setText("")
app.processEvents()
assert all(not r.isHidden() for r in dlg3._rows.values()), "清空搜索后应恢复全部行"
# 搜索结果为空时不崩
dlg3._search.setText("不存在的设备")
app.processEvents()
assert all(r.isHidden() for r in dlg3._rows.values())
dlg3.done(0)
app.processEvents()
print("13. 搜索设备 + 离线设备灰名可见 OK")

# ---------- 13b. 管理窗房间筛选下拉 ----------
# 候选列表是全量设备、跨家庭混排，选项文字必须带家庭名：两个家庭各有
# 一间「卧室」时只看房间名无从分辨是哪一间
room_dlg = BoardManagerDialog(search_devs, None)
room_labels = [room_dlg._room_combo.itemText(i)
               for i in range(room_dlg._room_combo.count())]
assert room_labels[0] == "全部房间", f"下拉首项应是全部房间: {room_labels}"
assert set(room_labels[1:]) == {"家 · 客厅", "家 · 卧室", "家 · 次卧"}, \
    f"房间选项不符: {room_labels}"
assert not room_dlg._room_combo.isHidden(), "有房间归属的设备时下拉应显示"

# 选「卧室」：只剩该房间的设备行，勾选状态一概不动
checked_before = list(room_dlg.selected_dids())
room_dlg._room_combo.setCurrentIndex(room_labels.index("家 · 卧室"))
app.processEvents()
in_bedroom = {devs[1].did, devs[3].did, devs[5].did}
visible = {d for d, r in room_dlg._rows.items() if not r.isHidden()}
assert visible == in_bedroom, f"按房间筛选未生效: {sorted(visible)}"
assert list(room_dlg.selected_dids()) == checked_before, \
    "房间筛选不该改动勾选状态"

# 关键字与房间取交集：卧室 + 「设备1」只剩一台
room_dlg._search.setText("设备1")
app.processEvents()
visible = {d for d, r in room_dlg._rows.items() if not r.isHidden()}
assert visible == {devs[1].did}, f"房间与关键字未取交集: {sorted(visible)}"

# 房间退回「全部房间」时关键字仍生效
room_dlg._room_combo.setCurrentIndex(0)
app.processEvents()
visible = {d for d, r in room_dlg._rows.items() if not r.isHidden()}
assert visible == {devs[1].did}, f"清房间后应回到纯关键字结果: {sorted(visible)}"
room_dlg._search.setText("")
app.processEvents()
assert all(not r.isHidden() for r in room_dlg._rows.values()), \
    "清空关键字后应恢复全部行"

# 宽度贴当前选中项：选「全部房间」时不预留最长房间名的空白
narrow = room_dlg._room_combo.width()
room_dlg._room_combo.setCurrentIndex(room_labels.index("家 · 卧室"))
app.processEvents()
wide = room_dlg._room_combo.width()
assert wide > narrow, f"下拉宽度未跟随选中项: {narrow} -> {wide}"
room_dlg._room_combo.setCurrentIndex(0)
app.processEvents()
assert room_dlg._room_combo.width() == narrow, "退回全部房间后宽度应恢复"

# 两个家庭各有一间「卧室」：必须是两个独立选项，筛选不能串到对方
cross = [
    DeviceInfo(did="c1", name="主卧灯", model="a.b.c", home_name="家庭1",
               room_name="卧室", online=True),
    DeviceInfo(did="c2", name="侧卧灯", model="a.b.c", home_name="家庭2",
               room_name="卧室", online=True),
]
cross_dlg = BoardManagerDialog(cross, None)
cross_labels = [cross_dlg._room_combo.itemText(i)
                for i in range(cross_dlg._room_combo.count())]
assert set(cross_labels[1:]) == {"家庭1 · 卧室", "家庭2 · 卧室"}, \
    f"同名房间被合并成一项: {cross_labels}"
cross_dlg._room_combo.setCurrentIndex(cross_labels.index("家庭2 · 卧室"))
app.processEvents()
visible = {d for d, r in cross_dlg._rows.items() if not r.isHidden()}
assert visible == {"c2"}, f"同名房间筛选串到了另一个家庭: {sorted(visible)}"
cross_dlg.done(0)

# 场景没有房间归属：房间筛选不能把场景页藏空
scene_only = [{"scene_id": "rs", "name": "回家", "home_id": "h", "home_name": "家"}]
scene_dlg = BoardManagerDialog(search_devs, None, scenes=scene_only)
scene_dlg._room_combo.setCurrentIndex(1)      # 任一具体房间
scene_dlg._apply_scene_filter("")
assert not scene_dlg._rows["scene:rs"].isHidden(), "房间筛选把场景行也藏掉了"
scene_dlg.done(0)

# 全部设备都没有房间归属时没有可选项，下拉整块收起
no_room = [DeviceInfo(did="nr", name="手表", model="a.b.c",
                      home_name="未知", room_name="未知", online=True)]
nr_dlg = BoardManagerDialog(no_room, None)
assert nr_dlg._room_combo.count() == 1 and nr_dlg._room_combo.isHidden(), \
    "没有房间可筛时下拉应隐藏"
nr_dlg.done(0)
room_dlg.done(0)
app.processEvents()

# 设备清单刷新后：已选房间还在就保留，房间消失则退回「全部房间」
from app.ui import room_filter as _room_filter

combo = _room_filter.make_room_combo()
_room_filter.refresh_room_combo(combo, search_devs)
_bedroom_idx = next(i for i in range(combo.count())
                    if combo.itemData(i) == ("家", "卧室"))
combo.setCurrentIndex(_bedroom_idx)
_room_filter.refresh_room_combo(combo, search_devs)
assert combo.currentData() == ("家", "卧室"), "刷新后应保留已选房间"
_room_filter.refresh_room_combo(combo, devs[::2])   # 只剩客厅设备
assert combo.currentData() is None and combo.count() == 2, \
    "房间消失后应退回全部房间"
print("13b. 管理窗房间筛选（选项 / 交集 / 场景不受影响 / 无房间隐藏 / 刷新保留）OK")

# ---------- 14. 连点「+」只能开一个管理窗 ----------
import app.ui.main_window as _mw

created: list = []
_RealDialog = _mw.BoardManagerDialog


class _SpyDialog(_RealDialog):
    def exec(self):
        created.append(1)
        if len(created) == 1:
            # 模拟模态窗打开期间又点了一次「+」
            win.show_board_manager()
        return 0


_mw.BoardManagerDialog = _SpyDialog
board_store.save_devices([d.did for d in devs])
win.show_board_manager()
_mw.BoardManagerDialog = _RealDialog
assert len(created) == 1, f"连点 + 开了多个管理窗: {len(created)} 个"
assert win._board_manager is None, "对话框关闭后未清空引用（会影响下次打开）"
print("14. 连点 + 只开一个管理窗 OK")

# ---------- 15. 折叠横条：宽度锚定展开宽度 + 设备多时自动降级 ----------
from app.ui.widgets_board import _AggregateBar as _AggBar


def _dot_widgets(b):
    out = []
    for i in range(b._dot_lay.count()):
        w = b._dot_lay.itemAt(i).widget()
        if w is not None:
            out.append(w)
    return out


def _has_aggregate(b):
    return any(isinstance(w, _AggBar) for w in _dot_widgets(b))


many = [DeviceInfo(did=f"m{i}", name=f"设备{i}", model="a.b.c", home_name="家",
                   room_name="客厅", online=(i % 5 != 0)) for i in range(20)]
many_power = {d.did: (i % 2 == 0) for i, d in enumerate(many)}

# 1 列 + 20 台：设备再多也不能把横条撑宽
board_store.set_columns(1)
board.set_columns(1)
board_store.save_devices([d.did for d in many])
board.set_devices(many, many_power)
board._collapse()
app.processEvents()
assert board.collapsed
one_col = board._board_width()
assert one_col == _MIN_BOARD_WIDTH, \
    f"1 列宽度应按最小宽 {_MIN_BOARD_WIDTH} 渲染: {one_col}"
# 折叠横条宽度锚定展开宽度，但不得低于横条自身的最小宽（离屏字体度量
# 偏大时聚合条最小宽会高于 one_col；真机字体正常时两者一致）
assert board.width() == max(one_col, board._bar.minimumSizeHint().width()), \
    f"折叠横条宽度未锚定展开宽度: {board.width()} vs {max(one_col, board._bar.minimumSizeHint().width())}"
assert _has_aggregate(board), f"20 台设备在 {one_col}px 里应降级为聚合状态条"
assert "设备0" in board._bar.toolTip(), "聚合模式应在 tooltip 里给出逐台明细"
assert board._bar_title.isHidden(), "窄横条下标题应隐藏，把位置让给状态"

# 1 列 + 8 台：体积够，回到逐台状态点
board_store.save_devices([d.did for d in many[:8]])
board.set_devices(many[:8], {k: v for k, v in many_power.items()
                            if k in {d.did for d in many[:8]}})
app.processEvents()
assert board.width() == max(one_col, board._bar.minimumSizeHint().width())
assert not _has_aggregate(board), f"8 台在 {one_col}px 里应仍用逐台状态点"
assert len(_dot_widgets(board)) >= 8, "状态点数量不足"

# 6 列：宽度跟着列数走，点也放得下
board_store.set_columns(6)
board.set_columns(6)
board_store.save_devices([d.did for d in many])
board.set_devices(many, many_power)
app.processEvents()
six_col = board._board_width()
assert six_col > one_col, f"列数增加宽度没跟着变大: {one_col} -> {six_col}"
assert board.width() == six_col, \
    f"改列数后折叠宽度未跟随: {board.width()} vs {six_col}"
assert not _has_aggregate(board), f"{six_col}px 宽度下 20 台应能用逐台状态点"

# 展开 → 宽度回到展开态（同一套锚点）
board._expand()
app.processEvents()
assert not board.collapsed and board.width() == six_col

# 逐台点模式也必须保留标题和计数：设备多时标题曾被挤掉，横条上
# 看不出这是谁家的挂件、也看不到台数
board_store.set_columns(2)
board.set_columns(2)
board.set_devices(many[:16], {k: v for k, v in many_power.items()
                             if k in {d.did for d in many[:16]}})
board._collapse()
app.processEvents()
assert not _has_aggregate(board), "2 列 16 台应仍是逐台状态点"
assert not board._bar_title.isHidden(), "逐台点模式把标题挤掉了"
# 横条上不再显示「n/m 开」计数
assert not hasattr(board, "_bar_count"), "折叠横条仍残留计数 label"
# 恢复展开态：后续用例按「展开 → 推送设备」的顺序继续
board._expand()
app.processEvents()

# 从多列切回单列：窗口必须缩回 168，旧布局的 minimumSizeHint 会把它
# 顶在旧宽度上（用户实测：要收起再展开才恢复）；单列卡片宽度与多列一致
board.set_columns(2)
app.processEvents()
two_col_card = next(iter(board._cards.values())).width()
board.set_columns(1)
app.processEvents()
one_col_card = next(iter(board._cards.values())).width()
assert board.width() == board._board_width() == _MIN_BOARD_WIDTH, \
    f"单列窗口宽度不对: {board.width()} vs {board._board_width()}"
assert abs(one_col_card - two_col_card) <= 2, \
    f"单列卡片宽度与多列不一致: {one_col_card} vs {two_col_card}"
print("15. 折叠宽度锚定 + 智能降级（点→聚合→宽条恢复）+ 单列宽度 OK")

# ---------- 16. 启动时是收起态 → 展开必须重建卡片 ----------
# 事故：上次退出时挂件收起，构造期只建了空网格；启动后主窗口在折叠态
# 推送设备清单时只更新状态点（不建卡），于是展开后停在「还没有添加设备」，
# 而折叠条上明明有一排状态点、管理窗里也勾着一堆设备。
board_store.set_columns(3)
board_store.save_devices([d.did for d in devs])
board_store.set_collapsed(True)          # 模拟上次退出时是收起态
startup = WidgetsBoard(MijiaService(), jobs, None)
startup.show()
app.processEvents()
assert startup.collapsed, "构造期应恢复为收起态"
assert not getattr(startup, "_cards", {}), "收起态构造期不应建卡"

startup.set_devices(devs, power)         # 折叠期间推送设备清单
app.processEvents()
startup._expand()                        # 用户点展开
app.processEvents()
assert len(startup._cards) == len(devs), \
    f"展开后未按最新清单重建卡片: {len(startup._cards)} 张（应为 {len(devs)}）"
assert not startup._empty.isVisible(), "有设备时展开却显示了『还没有添加设备』空态"
startup.hide()
board_store.set_collapsed(False)
print("16. 收起态启动 → 展开重建卡片 OK")

# ---------- 17. 场景与设备混排 + 点按钮执行 ----------
import time as _time


def pump(seconds: float, until=None) -> None:
    deadline = _time.time() + seconds
    while _time.time() < deadline:
        app.processEvents()
        if until is not None and until():
            return
        _time.sleep(0.01)


scene = {"scene_id": "s_home", "name": "回家模式", "home_id": "h1", "home_name": "家"}
board_store.save_scenes([scene])
board_store.save_devices([devs[0].did, devs[1].did])
board_store.save_order([
    {"type": "scene", "id": "s_home"},
    {"type": "device", "id": devs[0].did},
    {"type": "device", "id": devs[1].did},
])
board_store.set_columns(3)
board.set_columns(3)
board.set_devices(devs, power)
app.processEvents()
items = board._content_items()
assert [k for k, _ in items] == ["scene", "device", "device"], \
    f"混排顺序未按 order 生效: {[k for k, _ in items]}"
assert "s_home" in board._scene_cards, "场景卡未创建"
assert len(board._cards) == 2, f"设备卡数量不对: {len(board._cards)}"

# 点「执行」按钮 → 走 service.run_scene（用桩记录调用）
run_calls: list = []
board._service.run_scene = lambda info: run_calls.append(info)
board._scene_cards["s_home"]._run_btn.click()
pump(3, until=lambda: bool(run_calls))
assert run_calls and run_calls[0].scene_id == "s_home", f"场景未被调用: {run_calls}"
assert run_calls[0].home_id == "h1", "执行场景需要带上 home_id"
pump(3, until=lambda: board._scene_cards["s_home"]._run_btn.isEnabled())
assert board._scene_cards["s_home"]._run_btn.isEnabled(), "执行完成后按钮应恢复可点"
print("17. 场景与设备混排 + 执行 OK")

# ---------- 18. 锁定：隐藏标题栏、禁止拖动/收起、三条解锁路径 ----------
board_store.set_locked(False)
board.set_locked(False)
app.processEvents()
h_unlocked = board.height()
assert not board._handle.isHidden(), "未锁定时标题栏应可见"

# 标题栏上的「锁定」按钮：锁定入口不再藏在右键/托盘里
assert hasattr(board, "_lock_toggle"), "标题栏缺少锁定按钮"
assert not board._lock_toggle.isHidden(), "未锁定时标题栏锁定按钮应可见"
board._lock_toggle.click()
app.processEvents()
assert board.is_locked() and board_store.get_locked(), "点标题栏锁定按钮未生效/未落盘"
assert board._handle.isHidden(), "锁定后标题栏应隐藏"
assert board.height() < h_unlocked, \
    f"锁定后应少掉标题栏高度: {board.height()} vs {h_unlocked}"

# 锁定态下点击折叠条不应展开（形态固定）
board._collapse()
app.processEvents()
assert board.collapsed
_send(board._bar, QEvent.Type.MouseButtonPress, QPointF(board.x() + 30, board.y() + 16))
_send(board._bar, QEvent.Type.MouseButtonRelease, QPointF(board.x() + 30, board.y() + 16))
app.processEvents()
assert board.collapsed, "锁定后点击折叠条不应展开"

# 解锁（浮锁/右键/托盘三条路最终都走 set_locked(False)）
board.set_locked(False)
app.processEvents()
assert not board_store.get_locked(), "解锁未落盘"
board._expand()
app.processEvents()
assert not board._handle.isHidden(), "解锁后标题栏应恢复"

# 管理窗里的锁定开关与主窗口预览接线
board_store.set_locked(False)
dlg5 = BoardManagerDialog(devs, None, scenes=[scene])
lock_events: list = []
dlg5.lock_preview.connect(lock_events.append)
dlg5._lock_check.setChecked(True)
assert board_store.get_locked() is True, "管理窗勾选锁定未落盘"
assert lock_events and lock_events[-1] is True, f"未发出锁定预览信号: {lock_events}"
dlg5.done(0)
app.processEvents()
board_store.set_locked(False)
print("18. 锁定（隐藏标题栏 / 禁止收起 / 解锁 / 管理窗接线）OK")

# ---------- 19. 面板上按住卡片拖动 = 排序 ----------
board_store.set_locked(False)
board_store.set_columns(1)          # 单列：上下拖，落点判定最直观
board.set_locked(False)
board.set_columns(1)
board_store.save_scenes([])
board_store.save_devices([d.did for d in devs[:3]])
board_store.save_order([{"type": "device", "id": d.did} for d in devs[:3]])
board.set_devices(devs, power)
board._expand()
app.processEvents()

def _card_center_global(card):
    return card.mapToGlobal(card.rect().center())

a = board._cards[devs[0].did]
b = board._cards[devs[1].did]
start = _card_center_global(a)
end = _card_center_global(b)

# 单击（无位移）不能被排序逻辑吃掉：按下与松手都必须不消费，
# 事件继续交给卡片自身（鼠标松手会打开设备详情）
assert _send(a, QEvent.Type.MouseButtonPress, start) is False, "press not swallowed"
assert _send(a, QEvent.Type.MouseButtonRelease, start,
             Qt.MouseButton.NoButton) is False, "release without move not swallowed"

# 按下 → 移动越过阈值 → 松手落在 b 上
_send(a, QEvent.Type.MouseButtonPress, start)
_send(a, QEvent.Type.MouseMove, start + QPoint(0, 12))
# 拖动中必须有可见反馈：源卡片被拿起、跟随光标的浮动标签出现、落点被高亮
assert a.graphicsEffect() is not None, "拖动时源卡片应压暗（拿起效果）"
ghost = getattr(board, "_drag_ghost", None)
assert ghost is not None and ghost.isVisible(), "拖动时应出现跟随光标的浮动标签"
_send(a, QEvent.Type.MouseMove, end)
app.processEvents()
assert board._drop_target_key == ("device", devs[1].did), \
    f"落点卡片未高亮: {getattr(board, '_drop_target_key', None)}"
_send(a, QEvent.Type.MouseButtonRelease, end, Qt.MouseButton.NoButton)
app.processEvents()
assert not ghost.isVisible(), "松手后浮动标签应消失"
assert a.graphicsEffect() is None, "松手后源卡片应恢复不透明"

order_after = [e["id"] for e in board_store.load_order()]
assert order_after[0] == devs[1].did and order_after[1] == devs[0].did, \
    f"拖拽未调整顺序: {order_after}"
assert board._content_items()[0][1].did == devs[1].did, "重建后顺序未生效"

# 锁定状态下不允许拖拽排序（锁定=冻结布局）
board.set_locked(True)
app.processEvents()
c = board._cards[devs[0].did]
_send(c, QEvent.Type.MouseButtonPress, _card_center_global(c))
_send(c, QEvent.Type.MouseMove, _card_center_global(c) + QPoint(0, 14))
_send(c, QEvent.Type.MouseButtonRelease, _card_center_global(c) + QPoint(0, 14),
      Qt.MouseButton.NoButton)
app.processEvents()
assert [e["id"] for e in board_store.load_order()][:2] == [devs[1].did, devs[0].did], \
    "锁定后不应还能拖动排序"
board.set_locked(False)
board_store.set_columns(3)
board.set_columns(3)
print("19. 面板卡片拖拽排序（锁定后禁用）OK")

# ---------- 20. 自绘悬浮提示（替代原生 tooltip）----------
from PySide6.QtGui import QHelpEvent

board.set_bg(None)          # 跟随主题，配色由调色板决定
board._rebuild()
app.processEvents()
lab = board._cards[devs[0].did]._name
assert lab.toolTip(), "设备名应带 tooltip 文案"
ev = QHelpEvent(QEvent.Type.ToolTip, QPoint(2, 2),
                lab.mapToGlobal(lab.rect().center()))
app.sendEvent(lab, ev)
app.processEvents()
hint = getattr(board, "_hint", None)
assert hint is not None and hint.isVisible(), "悬浮提示未显示（自绘提示失效）"
assert hint.text() == lab.toolTip(), f"提示文案不符: {hint.text()}"
# 用 render() 取真实绘制像素（grab() 对半透明顶层窗口不可靠，恒为 alpha=0）
from PySide6.QtGui import QImage

img = QImage(hint.size(), QImage.Format.Format_ARGB32)
img.fill(0)
hint.render(img)
bg = img.pixelColor(4, img.height() // 2)
assert bg.alpha() == 255, f"提示背景不透明（会变成黑框）: {bg.name()}/a{bg.alpha()}"
assert bg.name().upper() != "#000000", f"提示背景是纯黑: {bg.name()}"
board._hide_hint()
app.processEvents()
assert not hint.isVisible(), "提示应在收起后隐藏"
print("20. 自绘悬浮提示（不透明 + 主题配色）OK")

# ---------- 21. 「管理 / 显隐桌面挂件」入口只在开关开启时出现 ----------
board_store.set_enabled(False)
win._apply_board_enabled()
app.processEvents()
assert not win._board_manage_action.isVisible(), "开关关闭时主菜单仍显示管理入口"
assert not win._board_toggle_action.isVisible(), "开关关闭时主菜单仍显示显隐入口"
if win._tray is not None:
    assert not win._tray._board_manage_action.isVisible(), \
        "开关关闭时托盘菜单仍显示管理入口"
    assert not win._tray._board_toggle_action.isVisible(), \
        "开关关闭时托盘菜单仍显示显隐入口"
board_store.set_enabled(True)
win._apply_board_enabled()
app.processEvents()
assert win._board_manage_action.isVisible(), "开关开启后主菜单应显示管理入口"
assert win._board_toggle_action.isVisible(), "开关开启后主菜单应显示显隐入口"
assert win._board_toggle_action.text() == "隐藏桌面挂件", \
    f"挂件可见时主菜单文案应为隐藏: {win._board_toggle_action.text()}"
# 主菜单：旧的「桌面挂件」随手开关已删除（精确同名项不应存在）
more_texts = [a.text() for a in win._more_menu.actions() if a.text()]
assert "桌面挂件" not in more_texts, f"主菜单仍残留「桌面挂件」: {more_texts}"
assert "管理桌面挂件" in more_texts
assert "隐藏桌面挂件" in more_texts
# 刷新与设置独立成顶栏图标按钮，不再占用菜单项
assert "刷新" not in more_texts and "设置" not in more_texts, \
    f"刷新/设置应独立成图标按钮: {more_texts}"
assert hasattr(win, "_refresh_btn") and hasattr(win, "_settings_btn"), \
    "顶栏缺少刷新/设置图标按钮"
if win._tray is not None:
    tray_texts = [a.text() for a in win._tray._tray.contextMenu().actions()
                  if a.text()]
    assert "锁定桌面挂件" not in tray_texts, f"托盘菜单仍残留锁定项: {tray_texts}"
    assert "管理桌面挂件" in tray_texts
    toggle_text = win._board_toggle_action.text()
    assert toggle_text in tray_texts, f"托盘菜单缺少显隐项: {tray_texts}"
    assert (tray_texts.index("管理桌面挂件") < tray_texts.index(toggle_text)
            < tray_texts.index("定时任务")), \
        f"显隐入口应紧跟管理项、排在定时任务之前: {tray_texts}"

# 点托盘显隐项：挂件隐藏，两处文案同步变为「显示桌面挂件」
win._tray._toggle_board_visible()
app.processEvents()
assert not win._board.isVisible(), "点「隐藏桌面挂件」后挂件仍可见"
assert win._board_toggle_action.text() == "显示桌面挂件", \
    f"隐藏后主菜单文案未更新: {win._board_toggle_action.text()}"
win._refresh_board_menu_items()
assert win._tray._board_toggle_action.text() == "显示桌面挂件", \
    f"隐藏后托盘菜单文案未更新: {win._tray._board_toggle_action.text()}"
# 再点一次恢复显示，且不改动「桌面挂件」开关
win._tray._toggle_board_visible()
app.processEvents()
assert win._board.isVisible(), "点「显示桌面挂件」后挂件未恢复"
assert board_store.get_enabled() is True, "显隐切换不应改动挂件开关"
assert win._board_toggle_action.text() == "隐藏桌面挂件"
print("21. 挂件管理/显隐入口随开关显隐 + 文案切换 OK")

# ---------- 22. 落盘位置在屏幕外 → 拉回可见区 ----------
screen = QApplication.primaryScreen().availableGeometry()
board_store.set_geometry(screen.right() + 5000, screen.bottom() + 5000, 420, 300)
offscreen = WidgetsBoard(svc, jobs, None)
geo = offscreen.geometry()
assert screen.contains(geo.topLeft()), (
    f"屏幕外的落盘位置未拉回：{geo.getRect()} / 屏幕 {screen.getRect()}")
# 部分越界（右侧只剩几像素）也要保证可抓得住
board_store.set_geometry(screen.right() - 8, screen.top() + 20, 420, 300)
edge = WidgetsBoard(svc, jobs, None)
assert edge.geometry().x() <= screen.right() - 59, \
    f"右边缘越界未钳制: x={edge.geometry().x()} 屏右={screen.right()}"
offscreen.deleteLater()
edge.deleteLater()
app.processEvents()
print("22. 屏幕外几何拉回可见区 OK")

# ---------- 23. 轮询清单必须覆盖挂件设备（不受房间筛选影响）----------
win._all_devices = [
    DeviceInfo(did="roomA", name="客厅灯", model="a.b.c", home_name="家",
               room_name="客厅", online=True),
    DeviceInfo(did="roomB", name="卧室灯", model="a.b.c", home_name="家",
               room_name="卧室", online=True),
]
win._current_home = "家"
win._current_room = "客厅"
win._known_power = {"roomA": True, "roomB": True}
assert [d.did for d in win._visible_devices()] == ["roomA"]
board_store.save_devices(["roomB"])
if win._board is not None:
    win._board.set_devices(win._all_devices, win._known_power)
    polled = win._poll_dids()
    assert "roomB" in polled, (
        "挂件上的设备未纳入轮询：主界面切到别的房间后，"
        f"挂件状态再也不刷新（本轮轮询 {polled}）")
    assert "roomA" in polled, "可见设备仍须轮询"
win._current_room = _mw._ALL_ROOMS
print("23. 轮询覆盖挂件设备 OK")

# ---------- 24. 管理窗：设备/场景分页 + 行铺满 + 不提供排序 ----------
_scene_a = {"scene_id": "sa", "name": "回家", "home_id": "h", "home_name": "家"}
_scene_b = {"scene_id": "sb", "name": "离家", "home_id": "h", "home_name": "家"}
board_store.save_devices(["d0", "d1"])
board_store.save_scenes([_scene_a])
board_store.save_order([{"type": "device", "id": "d0"},
                        {"type": "scene", "id": "sa"},
                        {"type": "device", "id": "d1"}])
mgr = BoardManagerDialog(devs, None, scenes=[_scene_a, _scene_b])
mgr.show()
app.processEvents()
assert [b.text() for b in mgr._tab_buttons] == ["设备", "场景", "外观"], \
    f"页签不符: {[b.text() for b in mgr._tab_buttons]}"
# 设备和场景分开两页：设备页只有设备行，场景页只有场景行
assert "sa" in mgr._scene_keys and "sa" not in mgr._device_keys
assert all(not k.startswith("scene:") for k in mgr._device_keys)
# 行与滚动条之间留一小段间距（不再空一大条，也不贴死）
gap = mgr._scroll.viewport().width() - mgr._rows["d0"].width()
assert 4 <= gap <= 12, f"行与滚动条间距异常: {gap}px"
# 排序功能已下线（顺序在挂件面板上拖）
assert not hasattr(mgr, "_apply_drop") and not hasattr(mgr, "_hit_test"), \
    "管理窗仍残留拖拽排序实现"
# 但保存时必须保留面板上的混排顺序，不能按"设备在前场景在后"重写
order = mgr.ordered_items()
assert order == [{"type": "device", "id": "d0"},
                 {"type": "scene", "id": "sa"},
                 {"type": "device", "id": "d1"}], f"混排顺序被改写: {order}"
# 新勾选的设备追加在末尾，已有顺序不动
mgr._checks["d2"].setChecked(True)
order2 = mgr.ordered_items()
assert order2[:3] == order and order2[3] == {"type": "device", "id": "d2"}, \
    f"新勾选未追加到末尾: {order2}"
# 主按钮文字固定白色；勾选按钮跟着主题色走（不能再写死米家绿）
_saved_accent = si_theme.accent()
si_theme.set_accent("#39a6d8")
mgr.retheme()
_save_btn = [b for b in mgr.findChildren(QPushButton) if b.text() == "保存"][0]
assert "color: #ffffff" in _save_btn.styleSheet(), \
    f"保存按钮文字应为固定白色: {_save_btn.styleSheet()}"
_chk_qss = mgr._checks["d0"].styleSheet()
assert "#39a6d8" in _chk_qss, f"勾选按钮未跟随主题色: {_chk_qss}"
assert "#3dbba4" not in _chk_qss, "勾选按钮仍写死米家绿"
si_theme.set_accent(_saved_accent)
mgr.done(0)
app.processEvents()
print("24. 管理窗分页 + 行铺满 + 无排序 + 按钮跟随主题色 OK")

# ---------- 25. 托盘管理窗：顶部搜索框过滤 ----------
from app.ui.tray.manager_dialog import TrayManagerDialog

tm = TrayManagerDialog(devs, None, scenes=[])
# 右上角的 × 已去掉：底部「取消」承担关闭
assert not hasattr(tm, "_close_btn"), "托盘管理窗不应再有关闭按钮"
tm.show()
app.processEvents()
# 搜索提示词按页切换：设备页不出现"场景"，场景页不出现"设备"
assert "设备" in tm._search.placeholderText()
assert "场景" not in tm._search.placeholderText()
tm._switch_tab(1)
app.processEvents()
assert "场景" in tm._search.placeholderText(), tm._search.placeholderText()
assert "设备" not in tm._search.placeholderText(), tm._search.placeholderText()
tm._switch_tab(0)
app.processEvents()


def _visible_rows(dialog):
    out = []
    for i in range(dialog._list_lay.count()):
        item = dialog._list_lay.itemAt(i)
        w = item.widget() if item else None
        if w is not None and getattr(w, "_did", None) and w.isVisible():
            out.append(w._did)
    return out


assert tm._search.isVisible(), "托盘管理窗缺少搜索框"
total = len(_visible_rows(tm))
tm._search.setText("卧室")
app.processEvents()
filtered = _visible_rows(tm)
assert 0 < len(filtered) < total, f"搜索未过滤: {len(filtered)}/{total}"
row_map = {}
for _i in range(tm._list_lay.count()):
    _w = tm._list_lay.itemAt(_i).widget()
    if _w is not None and getattr(_w, "_did", None):
        row_map[_w._did] = _w
assert all("卧室" in row_map[d]._search_text for d in filtered), \
    "过滤结果里混入了不匹配的行"
tm._search.setText("不存在的设备")
app.processEvents()
assert _visible_rows(tm) == []
tm._search.setText("")
app.processEvents()
assert len(_visible_rows(tm)) == total, "清空搜索后应恢复全部行"
tm.reject()
app.processEvents()
print("25. 托盘管理搜索框 OK")

# ---------- 25b. 托盘管理窗房间筛选 ----------
tm2 = TrayManagerDialog(search_devs, None, scenes=[])
tm2.show()
app.processEvents()
tray_labels = [tm2._room_combo.itemText(i)
               for i in range(tm2._room_combo.count())]
assert tray_labels[0] == "全部房间", f"下拉首项应是全部房间: {tray_labels}"
assert set(tray_labels[1:]) == {"家 · 客厅", "家 · 卧室", "家 · 次卧"}, \
    f"托盘房间选项不符: {tray_labels}"

tm2._room_combo.setCurrentIndex(tray_labels.index("家 · 卧室"))
app.processEvents()
assert set(_visible_rows(tm2)) == {devs[1].did, devs[3].did, devs[5].did}, \
    f"托盘按房间筛选未生效: {_visible_rows(tm2)}"

# 筛选只是视图：被房间藏起来的已勾选设备不能从保存结果里消失
tm2._checks[devs[0].did].setChecked(True)
saved_dids = [it["id"] for it in tm2.selected_order() if it["type"] == "device"]
assert devs[0].did in saved_dids, "被房间筛掉的设备不该从保存结果里消失"
tm2._checks[devs[0].did].setChecked(False)

# 房间下拉只属于设备页：场景页与排序页都收起
tm2._switch_tab(1)
assert tm2._room_combo.isHidden(), "场景页应收起房间下拉"
tm2._switch_tab(0)
assert not tm2._room_combo.isHidden(), "回到设备页下拉应恢复"
tm2._switch_view("sort")
assert tm2._filter_row.isHidden(), "排序页不应显示搜索行"
tm2._switch_view("list")
tm2.reject()
app.processEvents()
print("25b. 托盘管理窗房间筛选（选项 / 筛选 / 保存不受影响 / 场景页收起）OK")

# 第 26 节起的用例各自新建挂件实例，并断言 board_store 里刚落盘的几何。
# 先把前面几节仍在运行的主挂件 / 主窗口挂件隐藏掉：hideEvent 会落盘并停掉
# 它们的几何防抖计时器，避免主挂件迟到的定时保存把新实例写下的几何盖回去
# （测试机快、节与节间隔小于 400ms 时会偶发）。
board.hide()
board.deleteLater()
win.hide_board()
if win._board is not None:
    win._board.hide()
app.processEvents()

# ---------- 26. 单排挂件：底部不留空行、不出滚动条 ----------
board_store.set_locked(True)
board_store.set_columns(3)
board_store.save_devices(["d0", "d1", "d2"])
one_row = WidgetsBoard(svc, jobs, None)
one_row.set_devices(devs[:3], {d.did: True for d in devs[:3]})
one_row.show()
app.processEvents()
bottom_gap = one_row.height() - one_row._scroll.geometry().bottom() - 1
assert bottom_gap <= 8, f"单排时底部空出一大条: {bottom_gap}px"
assert not one_row._scroll.verticalScrollBar().isVisible(), \
    "单排时不应出现垂直滚动条"
one_row.hide()
one_row.deleteLater()
board_store.set_locked(False)
app.processEvents()
print("26. 单排无底部空行 OK")

# ---------- 27. 锁定隐藏标题栏后，窗口高度必须跟着收缩 ----------
# 曾经的 bug：隐藏标题栏后内外两层布局的最小高度还没重算，resize 被夹回
# 原高度，顶部省下的 22px 全跑到卡片下方 —— 看起来就是一条空行。
board_store.set_locked(False)
board_store.set_columns(3)
board_store.save_devices(["d0", "d1", "d2"])
locker = WidgetsBoard(svc, jobs, None)
locker.set_devices(devs[:3], {d.did: True for d in devs[:3]})
locker.show()
app.processEvents()
tall = locker.height()
locker.set_locked(True)
app.processEvents()
assert locker.height() < tall, f"锁定后高度未收缩: {locker.height()} vs {tall}"
assert locker.height() == locker._board_height(), \
    f"锁定后高度不等于公式值: {locker.height()} vs {locker._board_height()}"
lock_gap = locker.height() - locker._scroll.geometry().bottom() - 1
assert lock_gap <= 8, f"锁定后底部仍空一条: {lock_gap}px"
locker.set_locked(False)
app.processEvents()
assert locker.height() == tall, f"解锁后高度未还原: {locker.height()} vs {tall}"
locker.hide()
locker.deleteLater()
app.processEvents()
print("27. 锁定后高度自适应收缩 OK")

# ---------- 28. 按住左右边缘拖动改宽度 ----------
# 需求：像普通窗口一样拖挂件左右边缘改面板宽度（此前宽度只能按 1–9 列
# 自动算，没法自由拉宽/收窄）。热区 = 面板左右各 _MARGIN(10px) 留白。
board_store.set_locked(False)
board_store.set_columns(3)
board_store.set_width(None)
board_store.set_collapsed(False)
board_store.save_devices(["d0", "d1", "d2"])
resizer = WidgetsBoard(svc, jobs, None)
resizer.set_devices(devs[:3], {d.did: True for d in devs[:3]})
resizer.show()
resizer.move(150, 100)
app.processEvents()
assert resizer._custom_width is None
auto_w = resizer.width()
assert auto_w == resizer._board_width() == 3 * 148 + 6 * 2 + 20, f"自动宽度异常: {auto_w}"

# 28a. board.json 的 width 字段：默认 None，越界/非法拒绝，None 清掉
assert board_store.get_width() is None
board_store.set_width(600)
assert board_store.get_width() == 600
board_store.set_width(10)
assert board_store.get_width() == 600, "过小宽度应被拒绝"
board_store.set_width(99999)
assert board_store.get_width() == 600, "过大宽度应被拒绝"
board_store.set_width("abc")
assert board_store.get_width() == 600, "非法宽度应被拒绝"
board_store.set_width(None)
assert board_store.get_width() is None

# 28b. 鼠标悬停在左右留白上：光标变左右双向箭头；移回面板中间恢复
rx, ry = resizer.x(), resizer.y()
_send(resizer._root, QEvent.Type.MouseMove,
      QPointF(rx + 3, ry + 60), Qt.MouseButton.NoButton)
assert resizer._root.cursor().shape() == Qt.CursorShape.SizeHorCursor, \
    "悬停左边缘未显示左右双向箭头"
_send(resizer._root, QEvent.Type.MouseMove,
      QPointF(rx + resizer.width() - 3, ry + 60), Qt.MouseButton.NoButton)
assert resizer._root.cursor().shape() == Qt.CursorShape.SizeHorCursor, \
    "悬停右边缘未显示左右双向箭头"
_send(resizer._root, QEvent.Type.MouseMove,
      QPointF(rx + 80, ry + 60), Qt.MouseButton.NoButton)
assert resizer._root.cursor().shape() != Qt.CursorShape.SizeHorCursor, \
    "离开边缘后光标未恢复"

# 28c. 在边缘单击（没位移）：不改宽度、不产生自定义宽度
_send(resizer._root, QEvent.Type.MouseButtonPress, QPointF(rx + 3, ry + 60))
_send(resizer._root, QEvent.Type.MouseButtonRelease,
      QPointF(rx + 3, ry + 60), Qt.MouseButton.NoButton)
app.processEvents()
assert resizer.width() == auto_w, "单击边缘不应改变宽度"
assert resizer._custom_width is None and board_store.get_width() is None, \
    "单击边缘不应写自定义宽度"

# 28d. 拖右边缘向右 80px：位置不动、只加宽，宽度落盘
right_pt = QPointF(rx + resizer.width() - 3, ry + 60)
_send(resizer._root, QEvent.Type.MouseButtonPress, right_pt)
_send(resizer._root, QEvent.Type.MouseMove, right_pt + QPointF(80, 0))
app.processEvents()
assert resizer.x() == rx, f"拖右边缘不应移动窗口 x: {resizer.x()} vs {rx}"
assert resizer.width() == auto_w + 80, \
    f"右边缘拖动未加宽: {resizer.width()} vs {auto_w + 80}"
_send(resizer._root, QEvent.Type.MouseButtonRelease,
      right_pt + QPointF(80, 0), Qt.MouseButton.NoButton)
app.processEvents()
assert resizer._custom_width == auto_w + 80
assert board_store.get_width() == auto_w + 80, "自定义宽度未落盘"
assert resizer.width() == auto_w + 80, "松手后宽度被改回"
assert board_store.get_geometry()[2] == auto_w + 80, "展开态几何未记住新宽度"

# 28e. 拖左边缘向左 60px：右边界固定，x 左移、宽度同量加宽
w_before, x_before = resizer.width(), resizer.x()
left_pt = QPointF(x_before + 3, ry + 60)
_send(resizer._root, QEvent.Type.MouseButtonPress, left_pt)
_send(resizer._root, QEvent.Type.MouseMove, left_pt - QPointF(60, 0))
app.processEvents()
assert resizer.x() == x_before - 60, f"拖左边缘未平移窗口: {resizer.x()}"
assert resizer.width() == w_before + 60, \
    f"拖左边缘未加宽: {resizer.width()} vs {w_before + 60}"
assert resizer.x() + resizer.width() == x_before + w_before, "左边缘拖动时右边界应固定"
_send(resizer._root, QEvent.Type.MouseButtonRelease,
      left_pt - QPointF(60, 0), Qt.MouseButton.NoButton)
app.processEvents()
assert board_store.get_width() == w_before + 60

# 28f. 最小宽度：往里拖过头也夹在「单排 1 张」的宽度
x_before = resizer.x()
right_pt = QPointF(x_before + resizer.width() - 3, ry + 60)
_send(resizer._root, QEvent.Type.MouseButtonPress, right_pt)
_send(resizer._root, QEvent.Type.MouseMove, right_pt - QPointF(4000, 0))
app.processEvents()
assert resizer.width() == _MIN_BOARD_WIDTH, \
    f"拖太窄未夹到最小宽度: {resizer.width()} vs {_MIN_BOARD_WIDTH}"
assert resizer.x() == x_before, "右边缘收窄不应移动窗口"
_send(resizer._root, QEvent.Type.MouseButtonRelease,
      right_pt - QPointF(4000, 0), Qt.MouseButton.NoButton)
app.processEvents()
assert board_store.get_width() == _MIN_BOARD_WIDTH
# 左边缘往里拖同样夹在最小宽度，且右边界仍在原位
right_edge = resizer.x() + resizer.width()
left_pt = QPointF(resizer.x() + 3, ry + 60)
_send(resizer._root, QEvent.Type.MouseButtonPress, left_pt)
_send(resizer._root, QEvent.Type.MouseMove, left_pt + QPointF(4000, 0))
app.processEvents()
assert resizer.width() == _MIN_BOARD_WIDTH, \
    f"左边缘收窄未夹到最小宽度: {resizer.width()}"
assert resizer.x() + resizer.width() == right_edge, "左边缘收窄时右边界应固定"
_send(resizer._root, QEvent.Type.MouseButtonRelease,
      left_pt + QPointF(4000, 0), Qt.MouseButton.NoButton)
app.processEvents()

# 28g. 锁定后不响应边缘拖动（形态固定）
w_locked = resizer.width()
resizer.set_locked(True)
app.processEvents()
lock_pt = QPointF(resizer.x() + resizer.width() - 3, resizer.y() + 20)
_send(resizer._root, QEvent.Type.MouseButtonPress, lock_pt)
_send(resizer._root, QEvent.Type.MouseMove, lock_pt + QPointF(70, 0))
_send(resizer._root, QEvent.Type.MouseButtonRelease,
      lock_pt + QPointF(70, 0), Qt.MouseButton.NoButton)
app.processEvents()
assert resizer._resize_state is None and resizer.width() == w_locked, \
    "锁定后不应还能拖边缘改宽度"
resizer.set_locked(False)
app.processEvents()

# 28h. 折叠态拖横条右边缘：宽度同样生效并落盘，展开后沿用
resizer._collapse()
app.processEvents()
assert resizer.collapsed and resizer.width() == _MIN_BOARD_WIDTH
cw = resizer.width()
bar_pt = QPointF(resizer.x() + resizer.width() - 3, resizer.y() + 16)
_send(resizer._bar, QEvent.Type.MouseButtonPress, bar_pt)
_send(resizer._bar, QEvent.Type.MouseMove, bar_pt + QPointF(90, 0))
app.processEvents()
assert resizer.collapsed, "拖折叠条边缘不应展开"
assert resizer.width() == cw + 90, f"折叠态拖边缘未加宽: {resizer.width()}"
_send(resizer._bar, QEvent.Type.MouseButtonRelease,
      bar_pt + QPointF(90, 0), Qt.MouseButton.NoButton)
app.processEvents()
assert resizer.collapsed and resizer.height() == _COLLAPSE_HEIGHT
assert board_store.get_width() == cw + 90
resizer._expand()
app.processEvents()
assert resizer.width() == cw + 90 == resizer._board_width(), \
    f"折叠态拖出的宽度展开后未沿用: {resizer.width()} vs {cw + 90}"

# 28i. 重新选列数 = 回到按列数自动的宽度（自定义宽度让位）
resizer.set_columns(4)
app.processEvents()
assert resizer._custom_width is None and board_store.get_width() is None, \
    "改列数后应清掉自定义宽度"
assert resizer.width() == resizer._board_width() == 4 * 148 + 6 * 3 + 20, \
    f"改列数后宽度未回到自动值: {resizer.width()}"

# 28j. 恢复默认宽度：右键菜单出现该项，reset_width 生效
drag_pt = QPointF(resizer.x() + resizer.width() - 3, resizer.y() + 60)
_send(resizer._root, QEvent.Type.MouseButtonPress, drag_pt)
_send(resizer._root, QEvent.Type.MouseMove, drag_pt + QPointF(40, 0))
_send(resizer._root, QEvent.Type.MouseButtonRelease,
      drag_pt + QPointF(40, 0), Qt.MouseButton.NoButton)
app.processEvents()
assert resizer._custom_width == 4 * 148 + 6 * 3 + 20 + 40

captured = [act.text() for act in resizer._build_context_menu().actions()]
assert "恢复默认宽度" in captured, \
    f"拖过宽度后右键菜单应出现恢复默认宽度: {captured}"

# 自定义宽度跨实例持久化：重建挂件直接沿用落盘的宽度
reborn = WidgetsBoard(svc, jobs, None)
assert reborn._custom_width == resizer._custom_width, "重启后自定义宽度丢失"
assert reborn._board_width() == resizer._custom_width, \
    f"重启后宽度未按自定义值: {reborn._board_width()} vs {resizer._custom_width}"
reborn.hide()
reborn.deleteLater()

resizer.reset_width()
app.processEvents()
assert resizer._custom_width is None and board_store.get_width() is None
assert resizer.width() == 4 * 148 + 6 * 3 + 20, "恢复默认宽度未回到按列数自动"
# 恢复默认后右键菜单不再出现该项
captured = [act.text() for act in resizer._build_context_menu().actions()]
assert "恢复默认宽度" not in captured, \
    f"没拖过宽度时右键菜单不应出现恢复默认宽度: {captured}"

# 落盘宽度小于下限时按最小宽度渲染（board_store 只做粗校验）
board_store.set_width(120)
clamped = WidgetsBoard(svc, jobs, None)
assert clamped._board_width() == _MIN_BOARD_WIDTH, \
    f"过小自定义宽度未夹到最小宽度: {clamped._board_width()}"
clamped.hide()
clamped.deleteLater()
board_store.set_width(None)

resizer.hide()
resizer.deleteLater()
board_store.set_columns(3)
app.processEvents()
print("28. 左右边缘拖动改宽度（光标 / 右边缘 / 左边缘 / 最小宽 / 锁定 / 折叠 / 改列数复位 / 恢复默认 / 持久化）OK")

# ---------- 29. 拖窄自动减列换行：卡片不得重叠、高度跟着长、底边不出屏 ----------
# 用户反馈：把面板往左拖窄后 3 列卡片挤在同一行互相重叠「糊成一团」，
# 而且面板贴着屏幕底部时变高会长出屏幕下面。这里锁死：
#   - 实际列数 = min(设定列数, 当前宽度能放下的列数)，拖窄自动换行
#   - 高度按实际行数实时重算；底边超出可用区时窗口整体上移，底边贴屏
#   - 拖宽回去自动恢复列数，卡片互不重叠、都在面板内
board_store.set_locked(False)
board_store.set_columns(3)
board_store.set_width(None)
board_store.set_collapsed(False)
board_store.save_devices([f"d{i}" for i in range(5)])
# 前面用例可能留下场景/混排顺序，这里只要 5 台设备，先清干净
board_store.save_scenes([])
board_store.save_order([])
reflow = WidgetsBoard(svc, jobs, None)
reflow.set_devices(devs[:5], {d.did: True for d in devs[:5]})
reflow.show()
reflow.move(60, 60)
app.processEvents()


def _cards_rects(widget):
    """返回所有卡片在挂件坐标系里的矩形（用于检查重叠/越界）。"""
    out = []
    for card in list(widget._cards.values()) + list(widget._scene_cards.values()):
        top_left = card.mapTo(widget, QPoint(0, 0))
        out.append((card, top_left, QRect(top_left, card.size())))
    return out


def _assert_cards_clean(widget, cols, label):
    """卡片不重叠、都落在面板内、每张不窄于卡片最小宽，且网格确实是 cols 列。"""
    assert widget._grid_cols == cols, f"{label}: 实际列数应为 {cols}，得到 {widget._grid_cols}"
    rects = _cards_rects(widget)
    assert len(rects) == 5, f"{label}: 卡片数不对 {len(rects)}"
    panel = QRect(0, 0, widget.width(), widget.height())
    for i, (card, pos, rect) in enumerate(rects):
        assert panel.contains(rect), \
            f"{label}: 卡片{i} 越出面板 {rect} -> 面板 {panel}"
        # 卡片最小宽 148，扣掉面板 1px 边框与舍入实际可到 147
        assert card.width() >= 145, f"{label}: 卡片{i} 被挤窄到 {card.width()}"
        for j in range(i + 1, len(rects)):
            assert not rect.intersects(rects[j][2]), \
                f"{label}: 卡片{i} {rect} 与卡片{j} {rects[j][2]} 重叠"
    return rects


def _drag_right_edge_to(widget, target_w):
    """按住右边缘拖到指定宽度（走真实 eventFilter 路径）。"""
    pt = QPointF(widget.x() + widget.width() - 3, widget.y() + 60)
    dx = QPointF(target_w - widget.width(), 0)
    _send(widget._root, QEvent.Type.MouseButtonPress, pt)
    _send(widget._root, QEvent.Type.MouseMove, pt + dx)
    app.processEvents()
    _send(widget._root, QEvent.Type.MouseButtonRelease, pt + dx,
          Qt.MouseButton.NoButton)
    app.processEvents()


# 29a. 初始 3 列 476 宽、5 张卡 = 2 行 163 高
assert reflow.width() == 476 and reflow._grid_cols == 3
assert reflow.height() == 163, f"5 张卡 3 列应为 2 行 163 高: {reflow.height()}"
_assert_cards_clean(reflow, 3, "29a")

# 29b. 拖窄到 362（用户截图里的状态）：自动降到 2 列、3 行、225 高，不重叠
_drag_right_edge_to(reflow, 362)
assert reflow.width() == 362 and reflow._custom_width == 362
assert reflow._grid_cols == 2, f"362 宽应排 2 列，实际 {reflow._grid_cols}"
assert reflow.height() == 42 + 3 * 56 + 2 * 6 + 3 == 225, \
    f"2 列 5 张应为 3 行 225 高: {reflow.height()}"
rects = _assert_cards_clean(reflow, 2, "29b")
# 首行两张并排、第三张换到第二行（列坐标变了而不是全挤第一行）
assert rects[0][1].y() == rects[1][1].y() < rects[2][1].y(), \
    f"换行位置不对: {[r[1] for r in rects]}"
assert board_store.get_geometry()[3] == 225, \
    f"新高度未写入展开态几何: {board_store.get_geometry()}"

# 29c. 拖到最小宽度（单列）：1 列 5 行 349 高，纵向排开
_drag_right_edge_to(reflow, _MIN_BOARD_WIDTH)
assert reflow.width() == _MIN_BOARD_WIDTH and reflow._grid_cols == 1
assert reflow.height() == 42 + 5 * 56 + 4 * 6 + 3 == 349, \
    f"1 列 5 张应为 5 行 349 高: {reflow.height()}"
_assert_cards_clean(reflow, 1, "29c")

# 29d. 再拖宽到 632：恢复到 4 列（上限仍受设定列数 3 约束 → 实际最多 3 列）
# 设定列数还是 3，所以宽到能放 4 列也只排 3 列
_drag_right_edge_to(reflow, 632)
assert reflow._grid_cols == 3, f"设定 3 列时不应超过 3 列: {reflow._grid_cols}"
assert reflow.height() == 163
_assert_cards_clean(reflow, 3, "29d")

# 29e. 列数上限放开到 5 后：宽 784 一排 5 张、1 行 101 高
reflow.set_columns(5)
app.processEvents()
assert reflow._custom_width is None, "改列数应清掉自定义宽度"
assert reflow.width() == 5 * 148 + 4 * 6 + 20 == 784
assert reflow._grid_cols == 5 and reflow.height() == 42 + 56 + 3 == 101
_assert_cards_clean(reflow, 5, "29e")

# 29f. 贴在屏幕底部时拖窄变高：底边不超出可用区，窗口整体上移
screen_geo = QGuiApplication.primaryScreen().availableGeometry()
reflow.set_columns(3)
app.processEvents()
reflow.move(0, screen_geo.bottom() + 1 - reflow.height())
app.processEvents()
y_at_bottom = reflow.y()
_drag_right_edge_to(reflow, 362)
assert reflow.height() == 225
assert reflow.y() + reflow.height() == screen_geo.bottom() + 1, \
    f"变高后底边超出屏幕: y={reflow.y()} h={reflow.height()} 屏底={screen_geo.bottom() + 1}"
assert reflow.y() < y_at_bottom, "变高应整体上移而不是长出屏幕"
_assert_cards_clean(reflow, 2, "29f")

# 29g. 用户已落盘的窄宽度（width=362 + columns=3）重启后直接按 2 列排好
board_store.set_columns(3)
board_store.set_width(362)
reborn2 = WidgetsBoard(svc, jobs, None)
reborn2.set_devices(devs[:5], {d.did: True for d in devs[:5]})
reborn2.show()
app.processEvents()
assert reborn2._grid_cols == 2 and reborn2.height() == 225, \
    f"重启后窄面板未按实际列数排: cols={reborn2._grid_cols} h={reborn2.height()}"
_assert_cards_clean(reborn2, 2, "29g")
reborn2.hide()
reborn2.deleteLater()

# 29h. 标题栏仍能向上拖动窗口（移动位置与改宽度互不影响）
reflow.move(100, 300)
app.processEvents()
before_x, before_y = reflow.x(), reflow.y()
grab = QPointF(before_x + 60, before_y + 10)
_send(reflow._handle, QEvent.Type.MouseButtonPress, grab)
_send(reflow._handle, QEvent.Type.MouseMove, grab - QPointF(0, 50))
app.processEvents()
assert reflow.y() == before_y - 50 and reflow.x() == before_x, \
    f"标题栏向上拖动失效: ({before_x},{before_y}) -> ({reflow.x()},{reflow.y()})"
_send(reflow._handle, QEvent.Type.MouseButtonRelease, grab - QPointF(0, 50),
      Qt.MouseButton.NoButton)
app.processEvents()
assert reflow.width() == 362 and reflow._grid_cols == 2, "向上移动不应改变宽度/列数"

reflow.reset_width()
app.processEvents()
assert reflow.width() == 476 and reflow._grid_cols == 3 and reflow.height() == 163, \
    f"恢复默认宽度后未回到 3 列 2 行: w={reflow.width()} h={reflow.height()}"
_assert_cards_clean(reflow, 3, "29i")

reflow.hide()
reflow.deleteLater()
board_store.set_width(None)
board_store.set_columns(3)
app.processEvents()
print("29. 拖窄自动减列换行（不重叠 / 高度自适应 / 底边贴屏 / 重启沿用 / 向上拖动）OK")

# ---------- 30. 透明背景（露出壁纸）：面板不铺底色、卡片半透明磨砂 ----------
board_store.set_bg(None)
assert board_store.get_bg() is None
board_store.set_bg(BG_TRANSPARENT)
assert board_store.get_bg() == BG_TRANSPARENT, "透明背景未正确存取"
board_store.set_bg("#12ab34")
assert board_store.get_bg() == "#12ab34"
board_store.set_bg("rgba(0,0,0,0.5)")
assert board_store.get_bg() == "#12ab34", "非法背景值不应覆盖已存值"
board_store.set_bg(BG_TRANSPARENT)
assert board_store.get_bg() == BG_TRANSPARENT

# 30a. 配色表：透明模式不铺面板底色，卡片/按钮是半透明玻璃；随主题明暗换玻璃色
apply_theme("dark")
dark_pal = _BoardPalette(BG_TRANSPARENT)
assert dark_pal.is_transparent and dark_pal.window_bg == "transparent"
assert dark_pal.card.startswith("rgba(") and dark_pal.card_hover.startswith("rgba(")
assert dark_pal.surface.startswith("rgba("), "透明模式工具按钮应有半透明玻璃底"
apply_theme("light")
light_pal = _BoardPalette(BG_TRANSPARENT)
assert light_pal.is_transparent and light_pal.window_bg == "transparent"
assert light_pal.card != dark_pal.card, "透明卡片底色应跟随主题明暗重算"
assert light_pal.text_primary != dark_pal.text_primary
# 普通模式（跟随主题 / 固定色）不受影响：仍有实色面板底
assert _BoardPalette(None).is_transparent is False
assert _BoardPalette("#223344").window_bg == "#223344"

# 30b. 挂件窗口：根面板透明无边框，卡片/折叠条/标题有磨砂玻璃底
board_store.set_locked(False)
board_store.set_columns(3)
board_store.set_width(None)
board_store.set_collapsed(False)
board_store.save_devices([f"d{i}" for i in range(3)])
board_store.save_scenes([])
board_store.save_order([])
trans = WidgetsBoard(svc, jobs, None)
trans.set_devices(devs[:3], {d.did: True for d in devs[:3]})
trans.show()
app.processEvents()
assert trans.bg() == BG_TRANSPARENT and trans.palette.is_transparent
root_qss = trans._root.styleSheet()
# 不能是 background: transparent —— Windows 逐像素透明窗口对 alpha=0 的像素
# 直接跳过命中测试，点击/拖动会穿透到桌面，边缘热区就拉不到了。
# 必须是 alpha 极低的隐形底（2/255），肉眼不可见但整块面板都能接住鼠标。
assert "rgba(0, 0, 0, 2)" in root_qss and "border: none" in root_qss, \
    f"透明模式根面板应铺隐形命中底而非全透明: {root_qss}"
assert "background: transparent" not in root_qss, \
    "根面板写 background: transparent 会让鼠标穿透，拖不到边缘"
assert "rgba(" in trans._bar.styleSheet(), "折叠横条应保留磨砂玻璃底"
card = trans._cards[devs[0].did]
assert "rgba(" in card.styleSheet(), f"卡片缺少半透明玻璃底: {card.styleSheet()}"
assert "border: 1px solid rgba(" in card.styleSheet(), "透明模式卡片应保留细描边"
title_qss = trans._title.styleSheet()
assert "rgba(" in title_qss, f"透明模式标题应有药丸底保证可读: {title_qss}"
# 工具按钮也应是半透明玻璃底，而不是不透明实色
tool_btn = trans._tool_buttons[0]
assert "rgba(" in tool_btn.styleSheet(), \
    f"透明模式工具按钮仍是不透明底色: {tool_btn.styleSheet()}"
# 真正不画可见底色：面板左侧留白处（无卡片）alpha 应为极低（1–3，肉眼不可见，
# 但非 0 才能让 Windows 命中测试把鼠标事件交给挂件，边缘才拉得到）
img = trans._root.grab().toImage()
left_px = img.pixelColor(2, trans._root.height() // 2)
assert 0 < left_px.alpha() <= 8, \
    f"透明模式面板留白处应是隐形命中底(alpha 个位数): alpha={left_px.alpha()} {left_px.name()}"
# 透明模式下左右边缘热区仍然生效：悬停变双向箭头、拖右边缘加宽
rx, ry = trans.x(), trans.y()
_send(trans._root, QEvent.Type.MouseMove,
      QPointF(rx + 3, ry + 60), Qt.MouseButton.NoButton)
assert trans._root.cursor().shape() == Qt.CursorShape.SizeHorCursor, \
    "透明模式悬停左边缘未显示左右双向箭头"
tw0 = trans.width()
rpt = QPointF(rx + tw0 - 3, ry + 60)
_send(trans._root, QEvent.Type.MouseButtonPress, rpt)
_send(trans._root, QEvent.Type.MouseMove, rpt + QPointF(70, 0))
app.processEvents()
assert trans.width() == tw0 + 70, \
    f"透明模式右边缘拖不动: {trans.width()} vs {tw0 + 70}"
_send(trans._root, QEvent.Type.MouseButtonRelease, rpt + QPointF(70, 0),
      Qt.MouseButton.NoButton)
app.processEvents()
assert board_store.get_width() == tw0 + 70, "透明模式拉出的宽度未落盘"
board_store.set_width(None)
trans._custom_width = None
trans._rebuild()
app.processEvents()
# 卡片区域仍是不透明/半透明可见的（alpha > 0）；卡片坐标转成根面板坐标
card_tl = card.mapTo(trans._root, QPoint(0, 0))
card_px = img.pixelColor(card_tl.x() + card.width() // 2, card_tl.y() + 12)
assert card_px.alpha() > 0, "透明模式卡片不该整块消失"

# 30c. 切回主题色 / 自定义色：恢复实色面板底；切回透明又生效
trans.set_bg(None)
app.processEvents()
assert not trans.palette.is_transparent
assert "rgba(0, 0, 0, 2)" not in trans._root.styleSheet()
trans.set_bg("#20242c")
app.processEvents()
assert trans.palette.window_bg == "#20242c"
assert "#20242c" in trans._root.styleSheet()
trans.set_bg(BG_TRANSPARENT)
app.processEvents()
assert "rgba(0, 0, 0, 2)" in trans._root.styleSheet()

# 30d. 透明模式下切主题（retheme）：仍保持透明，卡片玻璃色按新主题重算
apply_theme("dark")
trans.retheme()
app.processEvents()
assert trans.palette.is_transparent
assert "rgba(0, 0, 0, 2)" in trans._root.styleSheet()
dark_card_qss = trans._cards[devs[0].did].styleSheet()
assert "rgba(" in dark_card_qss
# 折叠态透明模式：横条仍是玻璃底 + 状态点正常
trans._collapse()
app.processEvents()
assert "rgba(" in trans._bar.styleSheet() and trans.collapsed
trans._expand()
apply_theme("light")
trans.retheme()
app.processEvents()
assert "rgba(" in trans._cards[devs[0].did].styleSheet()
assert trans._cards[devs[0].did].styleSheet() != dark_card_qss, \
    "透明模式切主题后卡片玻璃色未重算"

# 30e. 管理对话框：新增「透明」选项，可选中/取消，提示文案同步
dlg_bg = BoardManagerDialog(devs[:3], None)
assert dlg_bg._bg_transparent_chip.text() == "透明"
dlg_bg._choose_bg(BG_TRANSPARENT)
assert board_store.get_bg() == BG_TRANSPARENT
assert dlg_bg._bg_transparent_chip.isChecked(), "选透明后透明选项未勾选"
assert "透明" in dlg_bg._bg_hint.text()
assert not dlg_bg._bg_chips[0].isChecked(), "透明模式下不应同时勾选跟随主题"
dlg_bg._choose_bg(None)
assert not dlg_bg._bg_transparent_chip.isChecked(), "切回跟随主题后透明选项未取消"
assert dlg_bg._bg_chips[0].isChecked() and dlg_bg._bg_hint.text() == "跟随主题"
dlg_bg.close()
dlg_bg.deleteLater()

trans.hide()
trans.deleteLater()
board_store.set_bg(None)
apply_theme("dark")
app.processEvents()
print("30. 透明背景（面板全透明 / 卡片磨砂 / 随主题换玻璃色 / 对话框选项 / 存取校验）OK")

# ---------- 31. 标题行抓握：按钮也能拖窗口，窄挂件可回到 168 ----------
# 用户反馈：窄挂件里 5 个按钮占满标题行，拖动要很精细地找缝按；但为了好拖
# 把最小宽抬到 232 又太宽了。现在最小宽回到 168（单列卡片宽与多列一致），
# 标题行每个工具按钮都支持「按住拖动 = 移动窗口，原地松开 = 按钮功能」，
# 同时宽屏时标题与按钮之间仍尽量保留 48px 空白抓握区。
board_store.set_locked(False)
board_store.set_columns(3)
board_store.set_width(120)          # 低于最小宽 → 渲染时被抬到 _MIN_BOARD_WIDTH
board_store.set_collapsed(False)
board_store.save_devices([f"d{i}" for i in range(5)])
board_store.save_scenes([])
board_store.save_order([])
grip_board = WidgetsBoard(svc, jobs, None)
grip_board.set_devices(devs[:5], {d.did: True for d in devs[:5]})
grip_board.show()
app.processEvents()
assert grip_board.width() == _MIN_BOARD_WIDTH == 168, \
    f"最小宽度应回到单列自动宽 168: {grip_board.width()}"
assert grip_board._grid_cols == 1
# 31a. 最窄时标题隐藏，按钮组占满标题行——但按住任意工具按钮拖动都能移动窗口
toolbar_x = grip_board._toolbar.mapTo(grip_board._handle, QPoint(0, 0)).x()
assert grip_board._title.isHidden(), "最窄宽度下标题应隐藏"
assert toolbar_x <= 15, f"最窄宽度下标题行应由按钮组占满: toolbar_x={toolbar_x}"
grip_board.move(200, 300)
app.processEvents()
btn = grip_board._lock_toggle
btn_global = btn.mapToGlobal(QPoint(11, 11))
bx, by = grip_board.x(), grip_board.y()
_send(btn, QEvent.Type.MouseButtonPress, btn_global)
_send(btn, QEvent.Type.MouseMove, btn_global + QPoint(-30, -16))
app.processEvents()
assert (grip_board.x(), grip_board.y()) == (bx - 30, by - 16), \
    f"按住工具按钮拖动窗口无效: ({bx},{by}) -> ({grip_board.x()},{grip_board.y()})"
_send(btn, QEvent.Type.MouseButtonRelease, btn_global + QPoint(-30, -16),
      Qt.MouseButton.NoButton)
app.processEvents()
assert grip_board._btn_drag_state is None, "拖动结束后按钮拖动状态未清"
assert not grip_board.is_locked(), "拖动工具按钮不应误触发按钮功能（锁定）"
# 原地单击工具按钮仍照常生效（QTest 走真实按钮事件链）
QTest.mouseClick(grip_board._collapse_btn, Qt.MouseButton.LeftButton)
app.processEvents()
assert grip_board.collapsed, "单击工具按钮应仍触发原功能（收起）"
grip_board._expand()
app.processEvents()
assert not grip_board.is_locked(), "此前的拖动不应改变锁定状态"

# 31b. 拖宽后标题出现，且标题与按钮组之间始终保留 >= 44px 抓握空白
grip_board._custom_width = 300
grip_board._rebuild()
app.processEvents()
assert not grip_board._title.isHidden(), "300 宽应能显示标题"
toolbar_x = grip_board._toolbar.mapTo(grip_board._handle, QPoint(0, 0)).x()
title_right = grip_board._title.x() + max(grip_board._title.width(), 0)
assert toolbar_x - title_right >= 44, \
    f"标题与按钮组之间抓握空白不足: 标题右缘 {title_right}，按钮组 x={toolbar_x}"
grip_board._custom_width = 362
grip_board._rebuild()
app.processEvents()
toolbar_x = grip_board._toolbar.mapTo(grip_board._handle, QPoint(0, 0)).x()
title_right = grip_board._title.x() + grip_board._title.width()
assert toolbar_x - title_right >= 44, \
    f"362 宽下标题与按钮组之间抓握空白不足: {toolbar_x - title_right}px"

# 31c. 按钮组容器自身（按钮之间的缝）也归标题行：按住能拖窗口、单击能收起
grip_board.move(200, 200)
app.processEvents()
gap_local = QPoint(24, 11)          # 锁定与置顶按钮之间的 4px 缝
gap_global = grip_board._toolbar.mapToGlobal(gap_local)
bx, by = grip_board.x(), grip_board.y()
_send(grip_board._toolbar, QEvent.Type.MouseButtonPress, gap_global)
_send(grip_board._toolbar, QEvent.Type.MouseMove, gap_global + QPoint(-24, -18))
app.processEvents()
assert (grip_board.x(), grip_board.y()) == (bx - 24, by - 18), \
    f"按住按钮组缝隙拖动无效: ({bx},{by}) -> ({grip_board.x()},{grip_board.y()})"
_send(grip_board._toolbar, QEvent.Type.MouseButtonRelease,
      gap_global + QPoint(-24, -18), Qt.MouseButton.NoButton)
app.processEvents()
assert not grip_board.collapsed, "拖动按钮组缝隙不应触发收起"
gap_global = grip_board._toolbar.mapToGlobal(gap_local)
_send(grip_board._toolbar, QEvent.Type.MouseButtonPress, gap_global)
_send(grip_board._toolbar, QEvent.Type.MouseButtonRelease, gap_global,
      Qt.MouseButton.NoButton)
app.processEvents()
assert grip_board.collapsed, "单击按钮组缝隙应像单击标题行一样收起"
grip_board._expand()
app.processEvents()

grip_board.hide()
grip_board.deleteLater()
board_store.set_width(None)
board_store.set_columns(3)
app.processEvents()
print("31. 标题行拖动（最小宽回到 168 / 按钮可拖窗口不误触 / 标题与按钮间留 44px / 按钮缝可拖可收起）OK")

# ---------- 32. 贴边自动隐藏（类 QQ 贴边） ----------
# 需求：挂件拖到屏幕左/右边缘后自动缩到屏外，只在边缘留一条细指示条；
# 鼠标移到屏幕边缘对应高度时滑出来，移开鼠标一小会儿再缩回去。
board_store.set_locked(False)
board_store.set_columns(3)
board_store.set_width(None)
board_store.set_collapsed(False)
board_store.set_bg(BG_TRANSPARENT)
board_store.set_edge_hide(True)
board_store.save_devices([f"d{i}" for i in range(5)])
board_store.save_scenes([])
board_store.save_order([])
edge_board = WidgetsBoard(svc, jobs, None)
edge_board.set_devices(devs[:5], {d.did: True for d in devs[:5]})
edge_board.show()
edge_board.move(0, 100)             # 贴左边缘
app.processEvents()
QCursor.setPos(700, 700)            # 鼠标在面板外
edge_board._sync_edge_dock()
app.processEvents()
geo = edge_board._screen_available_geo()
assert edge_board._edge_side == "left", \
    f"贴左边缘未识别: {edge_board._edge_side}"
assert edge_board.x() == geo.left(), f"贴边未吸附到屏幕左边: x={edge_board.x()}"
assert edge_board._edge_hidden is False
assert edge_board._edge_hide_timer.isActive(), "贴边后鼠标在外应开始缩回倒计时"
assert edge_board._edge_tab.isHidden(), "未缩回时不应显示贴边指示条"

# 32a. 缩回屏外：只留一条细缝 + 指示条，落盘几何仍是完整可见的贴边位置
edge_board._edge_hide_timer.stop()
edge_board._enter_edge_hidden(animate=False)
app.processEvents()
assert edge_board._edge_hidden is True
assert edge_board.x() == geo.left() - edge_board.width() + _EDGE_PEEK_W, \
    f"隐藏位置不对: x={edge_board.x()}"
assert edge_board._edge_tab.isVisible(), "隐藏后应显示贴边指示条"
assert edge_board._edge_tab.x() == edge_board.width() - _EDGE_PEEK_W + 1, \
    f"指示条未落在屏幕边缘细缝里: tab.x={edge_board._edge_tab.x()}"
assert edge_board._edge_peek_timer.isActive(), "隐藏后应开始轮询鼠标是否贴边"
assert board_store.get_geometry()[0] == geo.left(), \
    f"隐藏后落盘位置被写成了屏外: {board_store.get_geometry()}"

# 32b. 鼠标贴到屏幕边缘对应高度才触发；不在边缘或不在面板高度内不触发
assert edge_board._edge_trigger_hit(QPoint(geo.left() + 1, edge_board.y() + 50))
assert not edge_board._edge_trigger_hit(QPoint(geo.left() + 40, edge_board.y() + 50))
assert not edge_board._edge_trigger_hit(
    QPoint(geo.left() + 1, edge_board.y() - 100))
QCursor.setPos(geo.left() + 1, edge_board.y() + 40)
edge_board._show_from_edge(animate=False)
app.processEvents()
assert edge_board._edge_hidden is False
assert edge_board.x() == geo.left(), f"滑出后未回到贴边可见位置: x={edge_board.x()}"
assert edge_board._edge_tab.isHidden() and not edge_board._edge_peek_timer.isActive()
assert board_store.get_geometry()[0] == geo.left()

# 32c. 右边缘贴边：识别 / 吸附 / 缩回留右下角细缝 / 触发 / 滑回
edge_board.move(geo.left() + geo.width() - edge_board.width(), 100)
app.processEvents()
QCursor.setPos(200, 700)
edge_board._sync_edge_dock()
app.processEvents()
assert edge_board._edge_side == "right", \
    f"贴右边缘未识别: {edge_board._edge_side}"
assert edge_board.x() + edge_board.width() == geo.left() + geo.width(), \
    "右贴边未对齐到屏幕右边"
edge_board._edge_hide_timer.stop()
edge_board._enter_edge_hidden(animate=False)
app.processEvents()
assert edge_board.x() == geo.left() + geo.width() - _EDGE_PEEK_W, \
    f"右贴边隐藏位置不对: x={edge_board.x()}"
assert edge_board._edge_tab.x() == 1, "右侧指示条应在窗口最左的可见细缝"
assert edge_board._edge_trigger_hit(
    QPoint(geo.left() + geo.width() - 1, edge_board.y() + 50))
assert not edge_board._edge_trigger_hit(
    QPoint(geo.left() + geo.width() - 20, edge_board.y() + 50))
edge_board._show_from_edge(animate=False)
app.processEvents()
assert edge_board.x() + edge_board.width() == geo.left() + geo.width()

# 32d. 鼠标离开贴边面板 → 延时缩回；回到面板内取消倒计时
QCursor.setPos(200, 700)
edge_board.leaveEvent(QEvent(QEvent.Type.Leave))
assert edge_board._edge_hide_timer.isActive(), "鼠标离开贴边面板后未开始缩回倒计时"
QCursor.setPos(geo.left() + edge_board.width() // 2,
               edge_board.y() + edge_board.height() // 2)
edge_board.enterEvent(
    QEnterEvent(QPointF(5, 5), QPointF(5, 5), QPointF(5, 5)))
assert not edge_board._edge_hide_timer.isActive(), "鼠标回到面板内应取消缩回"

# 32e. 拖离边缘：解除贴边，不再缩回
edge_board.move(200, 150)
app.processEvents()
QCursor.setPos(700, 700)
edge_board._sync_edge_dock()
app.processEvents()
assert edge_board._edge_side is None and not edge_board._edge_hide_timer.isActive()
assert edge_board._edge_tab.isHidden()

# 32f. 隐藏中关闭贴边开关：立即回到可见位置、停掉定时器、恢复普通层级
edge_board.move(0, 100)
app.processEvents()
QCursor.setPos(700, 700)
edge_board._sync_edge_dock()
edge_board._edge_hide_timer.stop()
edge_board._enter_edge_hidden(animate=False)
app.processEvents()
assert edge_board._edge_hidden and edge_board._edge_peek_timer.isActive()
edge_board.set_edge_hide(False)
app.processEvents()
assert edge_board._edge_hide_enabled is False and board_store.get_edge_hide() is False
assert edge_board._edge_hidden is False and edge_board._edge_side is None
assert edge_board.x() == geo.left(), \
    f"关闭贴边后未回到可见位置: x={edge_board.x()}"
assert not edge_board._edge_peek_timer.isActive()
assert not edge_board._edge_hide_timer.isActive()
assert edge_board._edge_tab.isHidden()

# 32g. 落盘与右键菜单：新实例读取 edge_hide；菜单项可勾选切换
board_store.set_edge_hide(True)
edge_reborn = WidgetsBoard(svc, jobs, None)
assert edge_reborn._edge_hide_enabled is True, "新实例未读取 edge_hide 设置"
acts = edge_reborn._build_context_menu().actions()
edge_acts = [a for a in acts if a.text() == "贴边自动隐藏"]
assert len(edge_acts) == 1, f"右键菜单缺少贴边自动隐藏项: {[a.text() for a in acts]}"
assert edge_acts[0].isCheckable() and edge_acts[0].isChecked()
edge_acts[0].setChecked(False)
app.processEvents()
assert board_store.get_edge_hide() is False
assert edge_reborn._edge_hide_enabled is False
edge_reborn.deleteLater()
edge_board.hide()
edge_board.deleteLater()
board_store.set_edge_hide(False)
board_store.set_bg(None)
board_store.set_width(None)
board_store.set_columns(3)
app.processEvents()
print("32. 贴边自动隐藏（左右贴边吸附 / 缩回留指示条 / 边缘触发滑出 / 离开延时缩回 / 拖离解除 / 开关落盘 / 右键菜单）OK")

# ---------- 收尾：清运行数据 ----------
win._all_devices = []
win._force_quit = True
win.close()
jobs.shutdown()
board_store.save_devices([])
board_store.set_columns(3)
board_store.set_width(None)
board_store.set_opacity(0.92)
board_store.set_collapsed(False)
board_store.set_enabled(False)
board_store.set_bg(None)
board_store.set_topmost(False)
si_theme.set_theme("dark")
print("BOARD REGRESSION ALL PASS")