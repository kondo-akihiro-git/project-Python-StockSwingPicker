import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import app  # noqa: E402


def bars(n=200, up=0.3):
    """上昇していく架空の日足(日付, 始値, 高値, 安値, 終値, 出来高)。"""
    out = []
    for i in range(n):
        c = 100 + i * up + (2 if i % 2 else -2)
        out.append(["2026-01-01", c, c + 1.5, c - 1.5, c, 1000 + i])
    return out


class FactorTests(unittest.TestCase):
    def test_weights_sum_to_90(self):
        self.assertEqual(app.W_AI, 90)

    def test_factor_keys_are_unique(self):
        keys = [k for k, _, _ in app.FACTORS]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(keys), 20)


class IndicatorTests(unittest.TestCase):
    def test_sma(self):
        self.assertEqual(app.sma([1, 2, 3, 4], 2), [None, 1.5, 2.5, 3.5])

    def test_rsi_in_range(self):
        X = app.indicators(bars())
        self.assertTrue(0 <= X["rsi"][-1] <= 100)

    def test_tech_text_mentions_all_parts(self):
        t = app.tech_text(app.indicators(bars()))
        for w in ("MACD", "ボリンジャーバンド", "ストキャスティクス", "移動平均", "積極売買"):
            self.assertIn(w, t)


class TimeTests(unittest.TestCase):
    def test_us_open_is_2330_jst_in_winter(self):
        self.assertEqual(app.jst_text("US", dt.date(2026, 12, 14), "open"), "12/14(月) 23:30")

    def test_jp_open_and_close(self):
        self.assertEqual(app.jst_text("JP", dt.date(2026, 12, 15), "open"), "12/15(火) 9:00")
        self.assertEqual(app.jst_text("JP", dt.date(2026, 12, 15), "close"), "12/15(火) 15:00")

    def test_next_biz_skips_weekend_and_holiday(self):
        self.assertEqual(app.next_biz(dt.date(2026, 12, 18), "JP"), dt.date(2026, 12, 21))
        self.assertEqual(app.next_biz(dt.date(2026, 12, 30), "JP"), dt.date(2027, 1, 4))


class PromptTests(unittest.TestCase):
    def test_prompt_has_every_factor_and_no_carry_over(self):
        c = dict(code="1234", name="テスト", mkt="JP", vol=3.0, mom=0.1, rsi=50, mult=[0.1] * 20,
                 chart=dict(closes=[1, 2], d20=1, d50=1, hi=-5, lo=20, vr=1.0))
        p = app.build_prompt("JP", [c], {"1234": "  詳細"}, "2026年12月14日")
        for k, _, _ in app.FACTORS:
            self.assertIn(f"- {k}(配点", p)
        self.assertNotIn("前回の判断", p)


class GoalTests(unittest.TestCase):
    def test_goal_is_none_without_config(self):
        old = app.ROOT
        try:
            app.ROOT = Path(tempfile.mkdtemp())
            self.assertIsNone(app.goal(1000, []))
        finally:
            app.ROOT = old


if __name__ == "__main__":
    unittest.main()
