"""上海同城版 What's new：预置诗意活动场景，确定性轮换，绝不阻塞推送。

2026-12-31 至 2027-01-17（含）两人同在上海时生效；窗口外行为不变。
场景为常青活动的一句诗意英文，不编造具体活动日期或票务信息，
不依赖任何外部请求，生成失败也不存在——推送稳定性优先。
"""

from __future__ import annotations

from datetime import date

SHANGHAI_MODE_START = date(2026, 12, 31)
SHANGHAI_MODE_END = date(2027, 1, 17)
# 回上海落地日记为 Same city Day 1。
SAME_CITY_START = date(2026, 12, 21)

# meet_days 模板上限，与 wechat.MEET_DAYS_MAX 一致；此处独立定义避免循环导入。
MEET_DAYS_LIMIT = 220
SCENE_MAX = 110

OUTDOOR_SCENES = (
    "Walk Wukang Road at dusk, where plane trees hold the last gold light.",
    "Follow the Suzhou Creek breeze, then warm your hands on hot soy milk.",
    "Watch the Bund lights wake as the river turns to slow silver.",
    "Drift through Yuyuan lanterns, where old roofs glow like embers.",
    "Ride the riverside path at Lujiazui, with the skyline breathing beside you.",
    "Cross the Waibaidu Bridge slowly, letting the winter wind write the morning.",
    "Wander Anfu Road bookshops and coffee steam under bare plane trees.",
    "Take the ferry at golden hour, when both banks soften into one city.",
    "Stroll Fuxing Park lawns, where old men fly kites against pale blue.",
    "Find a quiet bench on the North Bund and let ships pass like slow thoughts.",
    "Walk the French Concession lanes, where fallen leaves hush every step.",
    "Stand under the Oriental Pearl at night, inside a necklace of lights.",
    "Browse Tianzifang alleys, where lanterns and laundry share the same sky.",
    "Cycle past Century Park lakes, where winter reeds whisper at the shore.",
    "Share shengjian on a sunny corner, crisp, steaming, and happily unhurried.",
    "Watch sunset from the West Bund, where art museums face the glowing river.",
)

INDOOR_SCENES = (
    "Hide in a Fudan-side bookstore while rain stitches the windows silver.",
    "Wander Shanghai Museum halls, where bronze and jade keep quiet centuries.",
    "Warm up with hot soy milk and youtiao as the street glistens outside.",
    "Spend a slow hour in a Xujiahui library corner, rain soft on the glass.",
    "Watch an old film downtown, then step out into neon and wet pavement.",
    "Trace model ships and maps inside the maritime museum's calm light.",
    "Share a steaming bowl of noodles while thunder rolls far over the river.",
    "Get lost among Power Station of Art galleries, white walls and winter light.",
)

ALL_SCENES = OUTDOOR_SCENES + INDOOR_SCENES

_WET_MARKERS = ("rain", "snow", "thunder", "storm", "drizzle", "shower", "sleet")


def is_shanghai_mode(day: date) -> bool:
    """上海同城模式窗口（含起止）；窗口外恢复异地版原样。"""
    return SHANGHAI_MODE_START <= day <= SHANGHAI_MODE_END


def same_city_day(day: date) -> int:
    """Same city 天数：2026-12-21 为 Day 1。"""
    return (day - SAME_CITY_START).days + 1


def pick_scene(day: date, weather: str | None) -> str:
    """按日期确定性轮换场景；雨雪雷时只从室内子集选。"""
    text = (weather or "").lower()
    pool = INDOOR_SCENES if any(marker in text for marker in _WET_MARKERS) else OUTDOOR_SCENES
    return pool[day.toordinal() % len(pool)]


def compose_same_city_meet_days(day: date, weather: str | None, visible_line: str) -> str:
    """拼 meet_days：Same city Day N | What's new: 场景 / 小信。

    总长不超过模板上限；超长时先省略场景（特殊日长诗优先），
    仍超长则只留 Same city 天数。绝不截断任何句子。
    """
    prefix = f"Same city Day {same_city_day(day)}"
    mirror_text = " / ".join(visible_line.strip().split("\n"))
    if not mirror_text:
        return prefix
    with_scene = f"{prefix} | What's new: {pick_scene(day, weather)} / {mirror_text}"
    if len(with_scene) <= MEET_DAYS_LIMIT:
        return with_scene
    without_scene = f"{prefix} | {mirror_text}"
    if len(without_scene) <= MEET_DAYS_LIMIT:
        return without_scene
    return prefix
