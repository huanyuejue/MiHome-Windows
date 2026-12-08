# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""界面语言：代码里写中文原文，tr() 在英文模式下查表替换；
pick() 处理米家规格里「English / 中文」格式的描述，只取一边。"""

lang = "zh"  # "zh" / "en"，由窗口按设置写入

EN = {
    "米家": "Mi Home", "设备": "Devices", "自动化": "Automation", "全屋": "All",
    "排序": "Sort", "夜间": "Dark", "日间": "Light", "刷新": "Refresh",
    "全屏": "Fullscreen", "退出全屏": "Exit fullscreen", "退出": "Quit",
    "在线优先": "Online first", "设备类型": "Type", "设备状态": "State", "自定义": "Custom",
    "降序": "Descending",
    "已开": "On", "已关": "Off", "离线": "Offline", "手动场景": "Manual scene",
    "正在加载…": "Loading…", "加载中…": "Loading…", "请稍候…": "Please wait…",
    "已执行：": "Done: ", "卡片大小": "Card size", "标准": "Standard", "宽": "Wide", "大": "Large", "已切换为自定义排序": "Switched to custom order",
    "没有可控制的属性": "Nothing to control",
    "正在检查登录状态…": "Checking sign-in…", "正在获取登录二维码…": "Getting QR code…",
    "请用米家 App 扫码登录": "Scan with the Mi Home app to sign in",
    "重新获取二维码": "Get a new QR code", "登录失败": "Sign-in failed",
    # 待机屏
    "最高": "High", "最低": "Low", "室内": "Indoor", "室外": "Outdoor", "湿度": "Humidity",
    "天气不可用": "Weather unavailable", "亮度不可调": "Brightness unavailable", "已关闭室外天气": "Outdoor weather is off",
    "未找到室内传感器": "No indoor sensors found", "正在读取…": "Reading…", "正在获取天气…": "Getting weather…",
    # 设置
    "设置": "Settings", "待机屏幕": "Idle screen", "关闭": "Off", "分钟": "min", "秒": "s",
    "待机时降低屏幕亮度": "Dim the screen when idle", "降低到": "Dim to",
    "此设备不支持亮度调节": "Brightness control is not available on this device",
    "显示室外天气与空气质量": "Show outdoor weather and air quality",
    "联网获取；只发送取整到约 1 公里的位置": "Uses the internet; only a position rounded to about 1 km is sent",
    "立即预览待机屏": "Preview idle screen",
    "位置来源": "Location source", "设备位置": "Device location", "网络定位": "Network (IP)",
    "当前位置：": "Current place: ", "未获取": "not available yet", "自动": "Auto",
    '这个设备的名称是英文。名称来自米家云端，Touch 里不能直接改名。请在米家 App 里修改设备名称，再回到这里点「刷新」；也可以在原版界面里设置本地名称（两边共用）。':
        "This device name is in English. Names come from the Mi Home cloud and can't be edited in Touch. Rename the device in the Mi Home app, then tap Refresh here. A local name set in the original window also works (shared).",
    "正在查找位置…": "Looking for locations…",
    "缺少视频组件：": "Missing video component: ",
    "标清": "SD",
    "超清": "UHD",
    "声音": "Sound",
    "按住说话": "Hold to talk",
    "正在连接摄像机…": "Connecting to camera…",
    "摄像机已关闭": "Camera is off",
    "打开摄像机": "Turn camera on",
    "关闭摄像机": "Turn camera off",
    "请说话": "Speak now",
    "摄像机拒绝了对讲": "Camera refused talk",
    "重试": "Retry",
    "没有可用的扬声器": "No speaker available",
    "无法打开扬声器": "Can't open the speaker",
    "没有可用的麦克风": "No microphone available",
    "无法打开麦克风（检查 Windows 的麦克风权限）": "Can't open the microphone (check Windows microphone permission)",
    "正在接通…": "Connecting…",
}


def tr(text: str) -> str:
    return EN.get(text, text) if lang == "en" else text


def _has_cjk(s: str) -> bool:
    return any("一" <= ch <= "鿿" for ch in s)


def pick(text: str) -> str:
    """「English / 中文」按当前语言取一边；只有一种语言时原样返回。"""
    parts = [p.strip() for p in (text or "").split(" / ")]
    if len(parts) < 2:
        return text or ""
    want = [p for p in parts if _has_cjk(p) == (lang == "zh")]
    return (want or parts)[0]


def opt_label(item: dict) -> str:
    """枚举选项的显示文字：中文模式优先 desc_zh_cn，否则从 description 取当前语言一边。"""
    return ((item.get("desc_zh_cn") if lang == "zh" else None)
            or pick(item.get("description") or "") or str(item["value"]))
