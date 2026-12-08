# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""日间/夜间配色。卡片色都是预先混合好的不透明色，便于缓存成不透明位图。"""

LIGHT = dict(
    bg="#9ab88e", ink="#1d2b22", dim="#6b786f", tab="#5a7852", status="#4d6a45",
    chip="#e6ede3", chip_press="#cfd9cb", panel="#f3f6f1",
    card_on="#ffffff", card_on_press="#e9efe6",
    card_off="#c9d9c3", card_off_press="#e5ede2", card_offline="#b9ceb1",
    ink_off="#1d2b22", ink_offline="#6b786f", glyph_off="#b6c5b1",
    sheet_bg="#f7f7f7", sheet_card="#ffffff", sheet_chip="#f0f1f0", sheet_track="#e3e5e3",
)

DARK = dict(
    bg="#141916", ink="#e6ece7", dim="#8a958d", tab="#6f7d73", status="#8a958d",
    chip="#2a312c", chip_press="#363f38", panel="#222924",
    card_on="#e9efe9", card_on_press="#d3dcd4",
    card_off="#232a25", card_off_press="#2f3831", card_offline="#1b211d",
    ink_off="#e6ece7", ink_offline="#6a756d", glyph_off="#343d36",
    sheet_bg="#1d221f", sheet_card="#2a312c", sheet_chip="#363e38", sheet_track="#3a433c",
)

ACCENT = "#2fc08a"          # 卡片电源键
SHEET_ACCENT = "#5b8def"    # 二级弹层里的控件（与米家一致用蓝色）
BUSY = "#f5a623"
INK_ON = "#1d2b22"      # 白色（开）卡片上的文字
DIM_ON = "#6b786f"


def stylesheet(t: dict) -> str:
    return f"""
QWidget {{ background: {t['bg']}; color: {t['ink']}; font-family: "Microsoft YaHei UI"; font-size: 15px; }}
QLabel#home {{ font-size: 28px; padding-left: 12px; }}
QLabel#status {{ color: {t['status']}; font-size: 13px; padding: 4px 16px; }}
QPushButton {{ background: transparent; border: none; padding: 0 16px; min-height: 48px; }}
QPushButton:pressed {{ background: rgba(128,128,128,50); }}
QPushButton#ptab {{ color: {t['tab']}; font-size: 20px; border-bottom: 3px solid transparent; }}
QPushButton#tab {{ color: {t['tab']}; font-size: 16px; min-height: 40px; border-bottom: 3px solid transparent; }}
QPushButton#ptab:checked, QPushButton#tab:checked {{ color: {t['ink']}; font-weight: bold; border-bottom: 3px solid {t['ink']}; }}
QWidget#overlay {{ background: rgba(0,0,0,150); }}
QFrame#panel {{ background: {t['sheet_bg']}; border-radius: 36px; }}
QFrame#panel QWidget {{ background: transparent; }}
QFrame#panel QFrame#sec {{ background: {t['sheet_card']}; border-radius: 22px; }}
QFrame#panel QPushButton#back {{ font-size: 30px; min-width: 56px; max-width: 56px; padding: 0; border-radius: 28px; }}
QFrame#panel QLabel#ptitle {{ font-size: 22px; font-weight: bold; }}
QFrame#panel QLabel#psub {{ font-size: 13px; color: {t['dim']}; }}
QFrame#panel QLabel#hero {{ font-size: 30px; font-weight: bold; }}
QFrame#panel QLabel#stat {{ font-size: 24px; font-weight: bold; }}
QFrame#panel QLabel#row {{ font-size: 17px; }}
QFrame#panel QPushButton#pill {{ background: {t['sheet_chip']}; border-radius: 22px; padding: 0 18px; min-height: 44px; margin: 3px; }}
QFrame#panel QPushButton#pill:checked {{ background: {SHEET_ACCENT}; color: white; }}
QFrame#panel QPushButton#pill:disabled {{ color: {t['dim']}; }}
QFrame#panel QPushButton#tile {{ background: {t['sheet_card']}; border-radius: 22px; padding: 0; min-height: 76px; }}
QFrame#panel QPushButton#tile:pressed {{ background: {t['sheet_chip']}; }}
QFrame#panel QPushButton#qmark {{ background: {t['sheet_chip']}; color: {t['dim']}; border-radius: 15px; min-width: 30px; max-width: 30px;
    min-height: 30px; max-height: 30px; padding: 0; font-size: 17px; font-weight: bold; }}
QFrame#panel QFrame#helpbox {{ background: {t['sheet_chip']}; border-radius: 16px; }}
QFrame#panel QLabel#help {{ font-size: 14px; color: {t['ink']}; }}
QFrame#panel QSlider {{ background: transparent; }}
QSlider::groove:horizontal {{ height: 14px; background: {t['sheet_track']}; border-radius: 7px; }}
QSlider::sub-page:horizontal {{ background: {SHEET_ACCENT}; border-radius: 7px; }}
QSlider::handle:horizontal {{ background: white; border: 1px solid #c9cfca; width: 30px; margin: -9px 0; border-radius: 16px; }}
"""
