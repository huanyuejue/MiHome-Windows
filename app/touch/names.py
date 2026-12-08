# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""设备显示名：本地自定义名优先，其次是未改名英文设备的中文产品名，否则用云端名。

云端对未改名的设备只给英文默认名（国际版产品尤甚，如 "Mi AI Speaker Play Plus"），
米家 App 显示的是产品库里的中文商品名。逻辑与原版界面（app/ui/main_window.py 的
_apply_custom_names / _maybe_localize_names / _apply_display_names）保持一致，
并共用同一份本地自定义名存储（name_override_store），在原版里改过的名字这里也生效。
"""


def has_cjk(s: str) -> bool:
    return any("一" <= ch <= "鿿" for ch in s)


def apply_custom(devices: list, overrides: dict[str, str]) -> None:
    """用本地自定义名覆盖显示名；云端名单独存一份在 cloud_name，恢复默认时取回。"""
    for d in devices:
        if not d.cloud_name:
            d.cloud_name = d.name
        d.name = overrides.get(d.did) or d.cloud_name


def looks_default(name: str) -> bool:
    """像不像云端的英文默认名：默认名是多词的产品名（"Xiaomi Smart Door Lock 2"）。

    只有一个词、或带 @ _ 的（"FLAB"、"F_Office"、"Nathan@Mi"）基本是用户自己起的名字，不能被产品名替换。
    原版界面把所有纯英文名都当成「没改过名」，用户自己起的英文名会被换掉；这里收紧这一点。
    """
    n = name.strip()
    return " " in n and "@" not in n and "_" not in n


def candidates(devices: list, overrides: dict[str, str]) -> list:
    """需要尝试中文化的设备：云端名是像默认名的纯英文、有型号、且没有本地自定义名（自定义名优先级最高）。"""
    return [d for d in devices if d.name.isascii() and d.model and d.did not in overrides and looks_default(d.name)]


def apply_localized(devices: list, replacements: dict[str, str], overrides: dict[str, str]) -> bool:
    """把中文名写入设备对象；返回是否有变化。

    同型号多台替换后同名的，追加 did 尾号区分（如「小米小爱音箱·468」）。
    本地化后的名字就是「没有自定义名时该显示的名字」，所以 cloud_name 同步更新。
    """
    changed = False
    for d in devices:
        if d.did in overrides or not d.name.isascii() or not looks_default(d.name):
            continue   # 有自定义名、已是中文名（含已加尾号的）、或看起来是用户自己起的名字：不动
        new = replacements.get(d.did)
        if new and new != d.name:
            d.name = d.cloud_name = new
            changed = True
    if not changed:
        return False
    count: dict[str, int] = {}
    for d in devices:
        count[d.name] = count.get(d.name, 0) + 1
    for d in devices:
        if count.get(d.name, 0) > 1 and d.did in replacements:
            d.name = d.cloud_name = f"{d.name}·{d.did[-3:]}"
    return True
