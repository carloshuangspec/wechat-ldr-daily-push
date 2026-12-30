"""上海同城版 What's new：窗口、天数、场景轮换与 meet_days 拼法。"""

from __future__ import annotations

import os
import sys
import unittest
from contextlib import redirect_stderr
from datetime import date
from io import StringIO
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import main  # noqa: E402
from deepseek_line import build_love_line_prompt  # noqa: E402
from shanghai_whats_new import (  # noqa: E402
    ALL_SCENES,
    INDOOR_SCENES,
    MEET_DAYS_LIMIT,
    OUTDOOR_SCENES,
    SCENE_MAX,
    compose_same_city_meet_days,
    is_shanghai_mode,
    pick_scene,
    same_city_day,
)

BASE_ENV = {
    "PUSH_SLOT": "cn",
    "LOVE_START_DATE": "2026-07-08",
    "NEXT_MEET_DATE": "2026-12-20",
}


def build_fields(day: date, line: str = "Same city, same winter light today.",
                 weather: str = "Clear 8\u00b0C"):
    with (
        patch.dict(os.environ, BASE_ENV, clear=True),
        patch.object(main, "local_today", return_value=day),
        patch.object(main, "local_now_str", return_value="09:00"),
        patch.object(main, "brief_weather", return_value=weather),
        patch.object(main, "generate_love_line", return_value=line) as generate,
        redirect_stderr(StringIO()),
    ):
        fields = main.build_payload_fields()
    return fields, generate


class ShanghaiWhatsNewTests(unittest.TestCase):
    def test_window_boundaries(self) -> None:
        self.assertFalse(is_shanghai_mode(date(2026, 12, 30)))
        self.assertTrue(is_shanghai_mode(date(2026, 12, 31)))
        self.assertTrue(is_shanghai_mode(date(2027, 1, 17)))
        self.assertFalse(is_shanghai_mode(date(2027, 1, 18)))

    def test_same_city_day_count(self) -> None:
        self.assertEqual(same_city_day(date(2026, 12, 21)), 1)
        self.assertEqual(same_city_day(date(2026, 12, 31)), 11)
        self.assertEqual(same_city_day(date(2027, 1, 17)), 28)

    def test_scene_pool_shape(self) -> None:
        self.assertGreaterEqual(len(ALL_SCENES), 24)
        for scene in ALL_SCENES:
            self.assertLessEqual(len(scene), SCENE_MAX, scene)
            self.assertTrue(scene.isascii(), scene)
            self.assertTrue(scene.endswith("."), scene)
            self.assertNotIn("...", scene)

    def test_scene_rotation_deterministic(self) -> None:
        day = date(2026, 12, 31)
        self.assertEqual(pick_scene(day, "Clear 8C"), pick_scene(day, "Clear 8C"))
        self.assertIn(pick_scene(day, "Clear 8C"), OUTDOOR_SCENES)
        scenes = {pick_scene(date(2026, 12, 31).fromordinal(
            date(2026, 12, 31).toordinal() + i), "Clear 8C") for i in range(18)}
        self.assertGreater(len(scenes), 10)

    def test_wet_weather_picks_indoor(self) -> None:
        for weather in ("Rain 6C", "Light snow 1C", "Thunderstorm 9C", "Drizzle 7C"):
            self.assertIn(pick_scene(date(2027, 1, 3), weather), INDOOR_SCENES)

    def test_compose_within_limit_and_no_truncation(self) -> None:
        line = "Same city, same winter light today."
        meet = compose_same_city_meet_days(date(2026, 12, 31), "Clear 8C", line)
        self.assertTrue(meet.startswith("Same city Day 11 | What's new: "))
        self.assertTrue(meet.endswith(" / " + line))
        self.assertLessEqual(len(meet), MEET_DAYS_LIMIT)

    def test_long_line_drops_scene_not_truncated(self) -> None:
        poem = "\n".join(["A" * 50, "B" * 50, "C" * 50, "D" * 47])
        meet = compose_same_city_meet_days(date(2027, 1, 1), "Clear 8C", poem)
        self.assertNotIn("What's new", meet)
        self.assertLessEqual(len(meet), MEET_DAYS_LIMIT)
        # 长诗要么全文镜像，要么只留天数，绝不出现截断的半句。
        folded = " / ".join(poem.split("\n"))
        self.assertIn(meet, (f"Same city Day 12 | {folded}", "Same city Day 12"))

    def test_dec31_same_city_fields(self) -> None:
        fields, generate = build_fields(date(2026, 12, 31))
        self.assertEqual(fields["city_a"], "Shanghai")
        self.assertEqual(fields["city_b"], "Shanghai")
        self.assertEqual(fields["time_a"], fields["time_b"])
        self.assertEqual(fields["weather_a"], fields["weather_b"])
        self.assertTrue(fields["meet_days"].startswith(
            "Same city Day 11 | What's new: "))
        self.assertLessEqual(len(fields["meet_days"]), MEET_DAYS_LIMIT)
        self.assertTrue(generate.call_args.kwargs["same_city"])

    def test_dec30_and_jan18_stay_long_distance(self) -> None:
        for day in (date(2026, 12, 30), date(2027, 1, 18)):
            fields, generate = build_fields(day)
            self.assertEqual(fields["city_a"], "Ann Arbor")
            self.assertNotIn("What's new", fields["meet_days"])
            self.assertFalse(generate.call_args.kwargs["same_city"])

    def test_jan17_last_same_city_day(self) -> None:
        fields, _ = build_fields(date(2027, 1, 17))
        self.assertTrue(fields["meet_days"].startswith("Same city Day 28 | "))

    def test_jan1_special_day_poem_priority(self) -> None:
        poem = "A new year opens softly.\nSame streets, same us, brighter."
        fields, generate = build_fields(date(2027, 1, 1), line=poem)
        self.assertTrue(generate.call_args.kwargs["special_fact"])
        self.assertFalse(generate.call_args.kwargs["same_city"])
        self.assertIn("Same city Day 12", fields["meet_days"])
        self.assertIn("A new year opens softly.", fields["meet_days"])
        self.assertLessEqual(len(fields["meet_days"]), MEET_DAYS_LIMIT)

    def test_same_city_prompt_style(self) -> None:
        prompt = build_love_line_prompt(same_city=True)
        self.assertIn("same-city tenderness", prompt)
        self.assertNotIn("melancholy", prompt)
        default = build_love_line_prompt()
        self.assertIn("melancholy", default)


if __name__ == "__main__":
    unittest.main()
