# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""农历（阴阳合历）换算，覆盖 1900-01-31 至 2100-12-31，纯查表、无第三方依赖。

年表每年一个整数（通行的农历年码编码）：
- 低 4 位：闰月所在月份（0 表示该年无闰月）；
- bit 16：闰月是大月（30 天）还是小月（29 天）；
- bit 15 … bit 4：依次为正月 … 十二月，1 为大月（30 天），0 为小月（29 天）。
换算从 1900-01-31（农历 1900 年正月初一）起逐年逐月累减天数；
已用两个独立的开源实现对 1900–2100 的每一天做过逐日比对（见 tests/touch_test.py 的说明）。
"""

from datetime import date

_FIRST_YEAR = 1900
_BASE = date(1900, 1, 31)
_LAST = date(2100, 12, 31)

_YEAR_CODES = (
    0x04bd8, 0x04ae0, 0x0a570, 0x054d5, 0x0d260, 0x0d950, 0x16554, 0x056a0,
    0x09ad0, 0x055d2, 0x04ae0, 0x0a5b6, 0x0a4d0, 0x0d250, 0x1d255, 0x0b540,
    0x0d6a0, 0x0ada2, 0x095b0, 0x14977, 0x04970, 0x0a4b0, 0x0b4b5, 0x06a50,
    0x06d40, 0x1ab54, 0x02b60, 0x09570, 0x052f2, 0x04970, 0x06566, 0x0d4a0,
    0x0ea50, 0x16a95, 0x05ad0, 0x02b60, 0x186e3, 0x092e0, 0x1c8d7, 0x0c950,
    0x0d4a0, 0x1d8a6, 0x0b550, 0x056a0, 0x1a5b4, 0x025d0, 0x092d0, 0x0d2b2,
    0x0a950, 0x0b557, 0x06ca0, 0x0b550, 0x15355, 0x04da0, 0x0a5b0, 0x14573,
    0x052b0, 0x0a9a8, 0x0e950, 0x06aa0, 0x0aea6, 0x0ab50, 0x04b60, 0x0aae4,
    0x0a570, 0x05260, 0x0f263, 0x0d950, 0x05b57, 0x056a0, 0x096d0, 0x04dd5,
    0x04ad0, 0x0a4d0, 0x0d4d4, 0x0d250, 0x0d558, 0x0b540, 0x0b6a0, 0x195a6,
    0x095b0, 0x049b0, 0x0a974, 0x0a4b0, 0x0b27a, 0x06a50, 0x06d40, 0x0af46,
    0x0ab60, 0x09570, 0x04af5, 0x04970, 0x064b0, 0x074a3, 0x0ea50, 0x06b58,
    0x05ac0, 0x0ab60, 0x096d5, 0x092e0, 0x0c960, 0x0d954, 0x0d4a0, 0x0da50,
    0x07552, 0x056a0, 0x0abb7, 0x025d0, 0x092d0, 0x0cab5, 0x0a950, 0x0b4a0,
    0x0baa4, 0x0ad50, 0x055d9, 0x04ba0, 0x0a5b0, 0x15176, 0x052b0, 0x0a930,
    0x07954, 0x06aa0, 0x0ad50, 0x05b52, 0x04b60, 0x0a6e6, 0x0a4e0, 0x0d260,
    0x0ea65, 0x0d530, 0x05aa0, 0x076a3, 0x096d0, 0x04afb, 0x04ad0, 0x0a4d0,
    0x1d0b6, 0x0d250, 0x0d520, 0x0dd45, 0x0b5a0, 0x056d0, 0x055b2, 0x049b0,
    0x0a577, 0x0a4b0, 0x0aa50, 0x1b255, 0x06d20, 0x0ada0, 0x14b63, 0x09370,
    0x049f8, 0x04970, 0x064b0, 0x168a6, 0x0ea50, 0x06aa0, 0x1a6c4, 0x0aae0,
    0x092e0, 0x0d2e3, 0x0c960, 0x0d557, 0x0d4a0, 0x0da50, 0x05d55, 0x056a0,
    0x0a6d0, 0x055d4, 0x052d0, 0x0a9b8, 0x0a950, 0x0b4a0, 0x0b6a6, 0x0ad50,
    0x055a0, 0x0aba4, 0x0a5b0, 0x052b0, 0x0b273, 0x06930, 0x07337, 0x06aa0,
    0x0ad50, 0x14b55, 0x04b60, 0x0a570, 0x054e4, 0x0d160, 0x0e968, 0x0d520,
    0x0daa0, 0x16aa6, 0x056d0, 0x04ae0, 0x0a9d4, 0x0a2d0, 0x0d150, 0x0f252,
    0x0d520,
)

_MONTH_NAMES = ("正", "二", "三", "四", "五", "六", "七", "八", "九", "十", "冬", "腊")
_DAY_TENS = ("初", "十", "廿", "三")
_DAY_ONES = "十一二三四五六七八九"


def _code(year: int) -> int:
    return _YEAR_CODES[year - _FIRST_YEAR]


def _leap_month(year: int) -> int:
    return _code(year) & 0xF


def _leap_days(year: int) -> int:
    if not _leap_month(year):
        return 0
    return 30 if _code(year) & 0x10000 else 29


def _month_days(year: int, month: int) -> int:
    return 30 if _code(year) & (0x10000 >> month) else 29


def _year_days(year: int) -> int:
    return sum(_month_days(year, m) for m in range(1, 13)) + _leap_days(year)


def solar_to_lunar(d: date) -> tuple[int, int, int, bool]:
    """公历日期 -> (农历年, 月, 日, 是否闰月)。超出 1900-01-31…2100-12-31 抛 ValueError。"""
    if not _BASE <= d <= _LAST:
        raise ValueError("日期超出农历表范围（1900-01-31 至 2100-12-31）")
    offset = (d - _BASE).days
    year = _FIRST_YEAR
    while offset >= _year_days(year):
        offset -= _year_days(year)
        year += 1
    leap = _leap_month(year)
    # 逐月累减；闰月紧跟在同名正常月之后
    for month in range(1, 13):
        days = _month_days(year, month)
        if offset < days:
            return year, month, offset + 1, False
        offset -= days
        if month == leap:
            days = _leap_days(year)
            if offset < days:
                return year, month, offset + 1, True
            offset -= days
    raise AssertionError("农历换算失败")  # 年表自洽时不会到这里


def month_name(month: int, leap: bool = False) -> str:
    return ("闰" if leap else "") + _MONTH_NAMES[month - 1] + "月"


def day_name(day: int) -> str:
    """初一…初十、十一…十九、二十、廿一…廿九、三十。"""
    if day == 10:
        return "初十"
    if day == 20:
        return "二十"
    if day == 30:
        return "三十"
    return _DAY_TENS[day // 10] + _DAY_ONES[day % 10]


def lunar_text(d: date) -> str:
    """如「十月廿三」；初一显示月名（「十月初一」统一按日名写，保持固定格式）。"""
    _y, m, dd, leap = solar_to_lunar(d)
    return month_name(m, leap) + day_name(dd)
