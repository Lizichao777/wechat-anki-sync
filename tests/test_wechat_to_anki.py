from __future__ import annotations

import unittest
from pathlib import Path

import wechat_to_anki as sync


BASE_DIR = Path(__file__).resolve().parents[1]
SAMPLES_DIR = BASE_DIR / "samples"

EXPECTED_SAMPLE_RESULTS = {
    "sample1.html": {
        "date": "2026-04-09",
        "author": "花生十三",
        "figure_answers": ["B", "B", "B", "C", "A"],
        "analogy_answers": ["D", "A", "C", "A", "B"],
    },
    "sample2.html": {
        "date": "2026-04-08",
        "author": "花生十三",
        "figure_answers": ["C", "B", "D", "C", "D"],
        "analogy_answers": ["A", "B", "C", "D", "B"],
    },
    "sample3.html": {
        "date": "2026-04-07",
        "author": "花生十三",
        "figure_answers": ["C", "C", "A", "B", "B"],
        "analogy_answers": ["B", "B", "D", "B", "C"],
    },
}


class ParseArticleModulesTests(unittest.TestCase):
    def test_sample_articles_parse_expected_questions(self) -> None:
        for sample_name, expected in EXPECTED_SAMPLE_RESULTS.items():
            with self.subTest(sample=sample_name):
                html_text = (SAMPLES_DIR / sample_name).read_text(
                    encoding="utf-8",
                    errors="replace",
                )
                title, author = sync.extract_meta(html_text)
                publish_date = sync.extract_publish_date(html_text)
                modules = sync.parse_article_modules(html_text)

                self.assertIn("每日练习", title)
                self.assertEqual(author, expected["author"])
                self.assertEqual(publish_date.isoformat(), expected["date"])
                self.assertEqual(
                    [question.number for question in modules["figure"]],
                    [1, 2, 3, 4, 5],
                )
                self.assertEqual(
                    [question.answer for question in modules["figure"]],
                    expected["figure_answers"],
                )
                self.assertEqual(
                    [question.number for question in modules["analogy"]],
                    [1, 2, 3, 4, 5],
                )
                self.assertEqual(
                    [question.answer for question in modules["analogy"]],
                    expected["analogy_answers"],
                )


if __name__ == "__main__":
    unittest.main()
