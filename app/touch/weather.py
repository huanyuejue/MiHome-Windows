# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""室外天气与空气质量（Open-Meteo，免费、无需密钥）、地名（OpenStreetMap Nominatim）。

隐私：发给外部服务的只有坐标，且**先取整到小数点后 2 位（约 1 公里）**，请求里不带账号、设备名等任何信息，
User-Agent 是通用的应用名。坐标来自米家云端设备自带的位置（优先小爱音箱），见 MijiaService.device_locations。

空气质量统一按中国标准（HJ 633）由 PM2.5 换算 AQI，室内外口径一致。
"""

from dataclasses import dataclass

_UA = "MiHome-Touch"
_TIMEOUT = 8

# WMO 天气代码 -> (图标类别, 中文, 英文)
_WMO = {
    0: ("clear", "晴", "Clear"), 1: ("clear", "大部晴朗", "Mostly clear"),
    2: ("partly", "局部多云", "Partly cloudy"), 3: ("cloud", "阴", "Overcast"),
    45: ("fog", "雾", "Fog"), 48: ("fog", "冻雾", "Rime fog"),
    51: ("rain", "小毛毛雨", "Light drizzle"), 53: ("rain", "毛毛雨", "Drizzle"), 55: ("rain", "大毛毛雨", "Heavy drizzle"),
    56: ("rain", "冻毛毛雨", "Freezing drizzle"), 57: ("rain", "冻毛毛雨", "Freezing drizzle"),
    61: ("rain", "小雨", "Light rain"), 63: ("rain", "中雨", "Rain"), 65: ("rain", "大雨", "Heavy rain"),
    66: ("rain", "冻雨", "Freezing rain"), 67: ("rain", "冻雨", "Freezing rain"),
    71: ("snow", "小雪", "Light snow"), 73: ("snow", "中雪", "Snow"), 75: ("snow", "大雪", "Heavy snow"),
    77: ("snow", "雪粒", "Snow grains"),
    80: ("rain", "小阵雨", "Light showers"), 81: ("rain", "阵雨", "Showers"), 82: ("rain", "大阵雨", "Heavy showers"),
    85: ("snow", "阵雪", "Snow showers"), 86: ("snow", "大阵雪", "Heavy snow showers"),
    95: ("thunder", "雷暴", "Thunderstorm"), 96: ("thunder", "雷暴伴冰雹", "Thunderstorm, hail"),
    99: ("thunder", "强雷暴伴冰雹", "Severe thunderstorm, hail"),
}


def wmo(code, lang: str = "zh") -> tuple[str, str]:
    """天气代码 -> (图标类别, 文字)。未知代码按「阴」处理，不抛错。"""
    kind, zh, en = _WMO.get(code, _WMO[3])
    return kind, (zh if lang == "zh" else en)


# 中国 PM2.5（24 小时平均）分段 -> IAQI
_PM25_BREAKS = ((0, 35, 0, 50), (35, 75, 50, 100), (75, 115, 100, 150), (115, 150, 150, 200),
                (150, 250, 200, 300), (250, 350, 300, 400), (350, 500, 400, 500))
_LEVELS = (  # AQI 上限 -> (中文, 英文)
    (50, "优", "Excellent"), (100, "良", "Good"), (150, "轻度污染", "Light"),
    (200, "中度污染", "Moderate"), (300, "重度污染", "Heavy"), (10_000, "严重污染", "Severe"),
)


def cn_aqi(pm25: float) -> int:
    """PM2.5（µg/m³）-> 中国 AQI（线性分段插值，超过 500 封顶）。"""
    pm25 = max(0.0, float(pm25))
    for lo, hi, ilo, ihi in _PM25_BREAKS:
        if pm25 <= hi:
            return round((ihi - ilo) / (hi - lo) * (pm25 - lo) + ilo)
    return 500


def aqi_level(aqi: int, lang: str = "zh") -> str:
    for top, zh, en in _LEVELS:
        if aqi <= top:
            return zh if lang == "zh" else en
    return ""


def aqi_color(aqi: int) -> str:
    """分级颜色（深色背景上可读）。"""
    for top, color in ((50, "#30d158"), (100, "#ffd60a"), (150, "#ff9f0a"), (200, "#ff453a"), (300, "#bf5af2")):
        if aqi <= top:
            return color
    return "#a52a2a"


@dataclass
class Weather:
    temp: float | None = None
    code: int | None = None
    is_day: bool = True
    high: float | None = None
    low: float | None = None
    pm25: float | None = None
    place: str = ""


def round_coord(v: float) -> float:
    """取整到小数点后 2 位（约 1 公里）：对天气足够，且不把精确位置发给第三方。"""
    return round(float(v), 2)


def _get_json(url: str, params: dict) -> dict:
    import requests
    r = requests.get(url, params=params, headers={"User-Agent": _UA}, timeout=_TIMEOUT)
    r.raise_for_status()
    return r.json()


def parse_weather(forecast: dict, air: dict | None) -> Weather:
    cur = forecast.get("current") or {}
    daily = forecast.get("daily") or {}

    def first(key):
        v = daily.get(key) or []
        return v[0] if v else None

    pm = ((air or {}).get("current") or {}).get("pm2_5")
    return Weather(temp=cur.get("temperature_2m"), code=cur.get("weather_code"),
                   is_day=bool(cur.get("is_day", 1)), high=first("temperature_2m_max"),
                   low=first("temperature_2m_min"), pm25=pm)


def fetch_weather(lat: float, lon: float, get_json=_get_json) -> Weather:
    """当前天气 + 今日最高/最低 + PM2.5。空气质量请求失败不影响天气（PM2.5 为 None）。"""
    lat, lon = round_coord(lat), round_coord(lon)
    forecast = get_json("https://api.open-meteo.com/v1/forecast", {
        "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 1,
        "current": "temperature_2m,weather_code,is_day",
        "daily": "temperature_2m_max,temperature_2m_min"})
    try:
        air = get_json("https://air-quality-api.open-meteo.com/v1/air-quality", {
            "latitude": lat, "longitude": lon, "timezone": "auto", "current": "pm2_5"})
    except Exception:
        air = None
    return parse_weather(forecast, air)


def parse_place(data: dict) -> str:
    """Nominatim 返回 -> 区县级地名（如「雁塔区」）。

    中国的地址里，「区」放在 city 字段、「街道」放在 suburb 字段（上海这类直辖市的 city 是「上海市」），
    所以 city 要排在 suburb 前面；都没有时退到更大的行政区。
    """
    addr = data.get("address") or {}
    for key in ("city_district", "district", "borough", "county", "city", "suburb", "town", "state"):
        if addr.get(key):
            return addr[key]
    return ""


# BigDataCloud 对中国地名有时返回繁体（「東城區」「雁塔區」），有时返回简体；这里只转换地名里常见的字
_TRAD = ("區区 縣县 東东 華华 門门 黃黄 龍龙 鳳凤 興兴 樂乐 寶宝 廣广 漢汉 蘇苏 濟济 鄭郑 齊齐 衛卫 陝陕 寧宁 濱滨 鎮镇 鄉乡 "
         "閩闽 溫温 瀋沈 盤盘 鐵铁 錦锦 營营 連连 蕭萧 灣湾 臺台 島岛 閘闸 橋桥 貴贵 遠远 雲云 慶庆 圍围 陽阳 崗岗 澤泽 順顺 "
         "馬马 魚鱼 鳥鸟 麗丽 開开 關关 陰阴 隴陇 靈灵 護护 義义 長长 豐丰 嘉嘉 灘滩 莊庄 場场 墳坟 壩坝 壇坛 鹽盐 鄰邻 滬沪 "
         "遼辽 瀘泸 閆闫 嶺岭 縣县 鋼钢 鎖锁 欒栾 邊边 營营 滄沧 懷怀 淶涞 薊蓟 淮淮 兗兖 煙烟 賓宾 鄲郸 邯邯 衡衡 衢衢")
_TRAD_MAP = {pair[0]: pair[1] for pair in _TRAD.split()}


def to_simplified(s: str) -> str:
    return "".join(_TRAD_MAP.get(ch, ch) for ch in s)


def parse_place_bdc(data: dict, lang: str = "zh") -> str:
    """BigDataCloud 返回 -> 区县级地名（locality），缺失时退到市、省。中文模式转成简体。"""
    name = data.get("locality") or data.get("city") or data.get("principalSubdivision") or ""
    return to_simplified(name) if lang == "zh" else name


def fetch_place(lat: float, lon: float, lang: str = "zh", get_json=_get_json) -> str:
    """反查地名：先试 BigDataCloud（国内网络下可达），失败再试 Nominatim；都失败抛出最后一个异常。"""
    lat, lon = round_coord(lat), round_coord(lon)
    try:
        return parse_place_bdc(get_json("https://api.bigdatacloud.net/data/reverse-geocode-client", {
            "latitude": lat, "longitude": lon, "localityLanguage": "zh" if lang == "zh" else "en"}), lang)
    except Exception:
        return parse_place(get_json("https://nominatim.openstreetmap.org/reverse", {
            "format": "jsonv2", "lat": lat, "lon": lon, "zoom": 12, "accept-language": "zh-CN" if lang == "zh" else "en"}))


def fetch_ip_location(get_json=_get_json) -> tuple[float, float]:
    """网络定位（按出口 IP，精度到城市级）：设备没有坐标、或用户选择「网络定位」时使用。"""
    loc = str(get_json("https://ipinfo.io/json", {}).get("loc", ""))
    lat, lon = (float(x) for x in loc.split(","))
    return lat, lon
