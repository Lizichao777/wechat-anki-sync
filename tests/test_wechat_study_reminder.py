from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import wechat_study_reminder as reminder


class SimplifyWechatArticleUrlTests(unittest.TestCase):
    def test_simplify_wechat_article_url_keeps_only_stable_keys(self) -> None:
        original = (
            "https://mp.weixin.qq.com/s?__biz=abc&mid=1&idx=2&sn=xyz"
            "&chksm=dropme#rd"
        )
        self.assertEqual(
            reminder.simplify_wechat_article_url(original),
            "https://mp.weixin.qq.com/s?__biz=abc&mid=1&idx=2&sn=xyz",
        )


class ParseQuestionPayloadTests(unittest.TestCase):
    def test_parse_question_payload_normalizes_ranges(self) -> None:
        numbers, normalized = reminder.parse_question_payload("1-3 5")
        self.assertEqual(numbers, [1, 2, 3, 5])
        self.assertEqual(normalized, "1 2 3 5")

    def test_parse_question_payload_handles_zero_answers(self) -> None:
        self.assertEqual(reminder.parse_question_payload("0"), ([], ""))
        self.assertEqual(reminder.parse_question_payload("无"), ([], ""))


class LoadAlbumTasksTests(unittest.TestCase):
    def test_load_album_tasks_orders_latest_first(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            csv_path = Path(temp_dir) / "album_links.csv"
            csv_path.write_text(
                "date,url\n"
                "2026-04-07,https://example.com/a\n"
                "2026-04-09,https://example.com/c\n"
                "2026-04-08,https://example.com/b\n",
                encoding="utf-8",
            )
            tasks = reminder.load_album_tasks(csv_path)

        self.assertEqual(
            [(task.row_date.isoformat(), task.url) for task in tasks],
            [
                ("2026-04-09", "https://example.com/c"),
                ("2026-04-08", "https://example.com/b"),
                ("2026-04-07", "https://example.com/a"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
