#!/usr/bin/env python3
"""Build Anki decks from WeChat exercise articles."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import html
import json
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path

import requests
from anki_connect_client import (
    DEFAULT_ANKI_CONNECT_URL,
    AnkiConnectClient,
    AnkiConnectError,
    AnkiModelBinding,
)
from runtime_support import bootstrap_runtime


BASE_DIR = bootstrap_runtime(Path(__file__).resolve().parent)


ANSWER_MARK = "\u3010\u53c2\u8003\u7b54\u6848\u3011"
EXPLANATION_MARK = "\u3010\u5b9e\u6218\u89e3\u6790\u3011"
EXPLANATION_KEYWORD = "\u5b9e\u6218\u89e3\u6790"
REVEAL_HINT = "\u70b9\u51fb\u4e0b\u65b9\u7a7a\u767d\u533a\u57df\u67e5\u770b\u7b54\u6848"
BLOCK_TAGS = {
    "blockquote",
    "br",
    "center",
    "div",
    "h1",
    "h2",
    "h3",
    "li",
    "ol",
    "p",
    "section",
    "table",
    "td",
    "tr",
    "ul",
}
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
)
DEFAULT_STATE_PATH = ".build_state.json"
SYNC_TAG_PREFIX = "wechat_sync"
SYNC_ACTIVE_TAG = f"{SYNC_TAG_PREFIX}_active"
SYNC_ARCHIVED_TAG = f"{SYNC_TAG_PREFIX}_archived"


@dataclass(frozen=True)
class ModuleConfig:
    key: str
    label: str
    deck_name: str
    csv_column: str
    question_numbers: tuple[int, ...]
    start_markers: tuple[str, ...]
    end_markers: tuple[str, ...]


@dataclass
class Question:
    number: int
    stem_text: str
    answer: str
    explanation: str
    image_urls: list[str]


@dataclass
class CsvRecord:
    row_date: date
    url: str
    figure_wrong: str
    analogy_wrong: str


MODULES: dict[str, ModuleConfig] = {
    "figure": ModuleConfig(
        key="figure",
        label="\u56fe\u63a8",
        deck_name="\u56fe\u63a8",
        csv_column="figure_wrong",
        question_numbers=(1, 2, 3, 4, 5),
        start_markers=(
            "\u4eca\u65e5\u4e00\u7ec3\u56fe\u63a8\u6a21\u5757",
            "\u4eca\u65e5\u4e00\u7ec3\u56fe\u5f62\u63a8\u7406\u6a21\u5757",
            "\u56fe\u63a8\u6a21\u5757",
            "\u56fe\u5f62\u63a8\u7406\u6a21\u5757",
        ),
        end_markers=(
            "\u4eca\u65e5\u4e00\u7ec3\u7c7b\u6bd4\u6a21\u5757",
            "\u4eca\u65e5\u4e00\u7ec3\u7c7b\u6bd4\u63a8\u7406\u6a21\u5757",
            "\u7c7b\u6bd4\u6a21\u5757",
            "\u7c7b\u6bd4\u63a8\u7406\u6a21\u5757",
        ),
    ),
    "analogy": ModuleConfig(
        key="analogy",
        label="\u7c7b\u6bd4",
        deck_name="\u7c7b\u6bd4",
        csv_column="analogy_wrong",
        question_numbers=(1, 2, 3, 4, 5),
        start_markers=(
            "\u4eca\u65e5\u4e00\u7ec3\u7c7b\u6bd4\u6a21\u5757",
            "\u4eca\u65e5\u4e00\u7ec3\u7c7b\u6bd4\u63a8\u7406\u6a21\u5757",
            "\u7c7b\u6bd4\u6a21\u5757",
            "\u7c7b\u6bd4\u63a8\u7406\u6a21\u5757",
        ),
        end_markers=(),
    ),
}


class JsContentParser(HTMLParser):
    """Extract plaintext and image placeholders from the js_content subtree."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.capture = False
        self.depth = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if not self.capture and attr_map.get("id") == "js_content":
            self.capture = True
            self.depth = 1
            return
        if not self.capture:
            return

        self.depth += 1
        if tag == "img":
            src = attr_map.get("data-src") or attr_map.get("src")
            if src:
                self.parts.append(f"\n[[IMG:{src}]]\n")
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if not self.capture:
            return
        if tag in BLOCK_TAGS:
            self.parts.append("\n")
        self.depth -= 1
        if self.depth <= 0:
            self.capture = False

    def handle_data(self, data: str) -> None:
        if self.capture and data:
            self.parts.append(data)

    def get_text(self) -> str:
        return "".join(self.parts)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build Anki decks from WeChat practice articles."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--url", help="WeChat article URL.")
    source.add_argument("--html-path", help="Local HTML file path.")
    source.add_argument("--csv-path", help="CSV file describing mistake records.")

    parser.add_argument(
        "--source-url",
        help="Source URL to store in the card metadata when using --html-path.",
    )
    parser.add_argument(
        "--questions",
        help="Question numbers/ranges. Example: '2 3 5' or '1-3 5'.",
    )
    parser.add_argument(
        "--deck-name",
        help="Deck name for single-article mode. Defaults to the module label.",
    )
    parser.add_argument(
        "--module",
        choices=sorted(MODULES.keys()),
        default="figure",
        help="Module to export in single-article mode. Default: figure.",
    )
    parser.add_argument(
        "--build-mode",
        choices=("full", "incremental"),
        default="full",
        help="CSV build mode. Default: full.",
    )
    parser.add_argument(
        "--output-dir",
        default="output",
        help="Output directory. Default: output.",
    )
    parser.add_argument(
        "--html-cache",
        help="Optional HTML cache path for single-article URL mode.",
    )
    parser.add_argument(
        "--state-path",
        default=DEFAULT_STATE_PATH,
        help="Incremental build state path. Default: .build_state.json.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=30,
        help="HTTP timeout in seconds. Default: 30.",
    )
    parser.add_argument(
        "--anki-connect-url",
        default=DEFAULT_ANKI_CONNECT_URL,
        help="AnkiConnect endpoint. Default: http://127.0.0.1:8765.",
    )
    parser.add_argument(
        "--anki-model-name",
        help=(
            "Preferred Anki note type to use for direct sync. "
            "Defaults to the best available 2-field model."
        ),
    )
    parser.add_argument(
        "--anki-base-deck",
        help=(
            "Existing Anki deck used as a staging deck before cards are moved "
            "into the target module deck. Defaults to 'Default' or the first deck."
        ),
    )
    return parser.parse_args()


def stable_int(seed: str) -> int:
    return int(hashlib.sha1(seed.encode("utf-8")).hexdigest()[:8], 16)


def stable_hash(payload: str) -> str:
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def slugify_filename(value: str, fallback: str = "item") -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-._")
    return slug or fallback


def resolve_path(value: str | None) -> Path | None:
    if not value:
        return None
    candidate = Path(value)
    if candidate.is_absolute():
        return candidate
    return (BASE_DIR / candidate).resolve()


def clean_inline_text(value: str) -> str:
    cleaned = html.unescape(value)
    cleaned = cleaned.replace("\xa0", " ")
    cleaned = cleaned.replace(REVEAL_HINT, "")
    cleaned = re.sub(r"\[\[IMG:.*?\]\]", " ", cleaned, flags=re.S)
    cleaned = re.sub(r"\ufffd\?/span>", " ", cleaned)
    cleaned = re.sub(r"\??/span>", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"</?span>", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def clean_multiline_text(value: str) -> str:
    cleaned = html.unescape(value)
    cleaned = cleaned.replace("\xa0", " ")
    cleaned = cleaned.replace(REVEAL_HINT, "")
    cleaned = re.sub(r"\[\[IMG:.*?\]\]", " ", cleaned, flags=re.S)
    cleaned = re.sub(r"\ufffd\?/span>", " ", cleaned)
    cleaned = re.sub(r"\??/span>", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"</?span>", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    lines = [re.sub(r"\s+", " ", line).strip() for line in cleaned.splitlines()]
    lines = [
        line
        for line in lines
        if line and not re.fullmatch(r"[▼▽▾▿﹀︾]+", line)
    ]
    return "\n".join(lines).strip()


def html_text(text: str) -> str:
    return html.escape(text).replace("\n", "<br>")


def month_day_label(value: date) -> str:
    return f"{value.month}-{value.day}"


def parse_selection(
    selection: str | None,
    available: list[int],
    *,
    default_all: bool,
) -> list[int]:
    available_set = set(available)
    if not selection or not selection.strip():
        return sorted(available_set) if default_all else []

    result: set[int] = set()
    chunks = re.split(r"[,\s;，；]+", selection.strip())
    for chunk in chunks:
        part = chunk.strip()
        if not part:
            continue
        if "-" in part:
            start_raw, end_raw = part.split("-", 1)
            start = int(start_raw.strip())
            end = int(end_raw.strip())
            if end < start:
                start, end = end, start
            result.update(range(start, end + 1))
        else:
            result.add(int(part))

    selected = sorted(num for num in result if num in available_set)
    missing = sorted(result - available_set)
    if missing:
        raise SystemExit(f"Requested questions were not found: {missing}")
    return selected


def fetch_html(url: str, timeout: int) -> str:
    response = requests.get(
        url,
        timeout=timeout,
        headers={"User-Agent": USER_AGENT, "Referer": "https://mp.weixin.qq.com/"},
    )
    response.raise_for_status()
    response.encoding = response.apparent_encoding or response.encoding or "utf-8"
    return response.text


def load_single_html(args: argparse.Namespace, output_dir: Path) -> tuple[str, str | None]:
    if args.html_path:
        html_path = resolve_path(args.html_path)
        html_text_value = html_path.read_text(encoding="utf-8", errors="replace")
        return html_text_value, args.source_url

    html_text_value = fetch_html(args.url, args.timeout)
    cache_path = resolve_path(args.html_cache) if args.html_cache else None
    if cache_path:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(html_text_value, encoding="utf-8")
    return html_text_value, args.url


def extract_meta(html_text_value: str) -> tuple[str, str]:
    title_patterns = [
        r'<span\s+class="js_title_inner">([^<]+)',
        r'<meta\s+property="og:title"\s+content="([^"]+)"',
    ]
    title = ""
    for pattern in title_patterns:
        match = re.search(pattern, html_text_value, flags=re.I)
        if match:
            title = clean_inline_text(match.group(1))
            if title:
                break
    if not title:
        title = "WeChat Questions"

    nickname_patterns = [
        r'var\s+nickname\s*=\s*htmlDecode\("([^"]*)"\);',
        r'id="js_name">\s*([^<]+)\s*</a>',
    ]
    author = ""
    for pattern in nickname_patterns:
        match = re.search(pattern, html_text_value, flags=re.I)
        if match:
            author = clean_inline_text(match.group(1))
            if author:
                break
    return title or "WeChat Questions", author or "WeChat"


def extract_publish_date(html_text_value: str) -> date:
    date_patterns = [
        r"create_time:\s*JsDecode\('(\d{4}-\d{2}-\d{2})\s+\d{2}:\d{2}'\)",
        r'var\s+create_time\s*=\s*"(\d+)"\s*\*\s*1;',
        r'var\s+ct\s*=\s*"(\d+)"',
    ]

    for index, pattern in enumerate(date_patterns):
        match = re.search(pattern, html_text_value, flags=re.I)
        if not match:
            continue
        value = match.group(1)
        if index == 0:
            return datetime.strptime(value, "%Y-%m-%d").date()
        return datetime.fromtimestamp(int(value)).date()

    raise SystemExit("Could not determine the article publish date.")


def extract_js_content_text(html_text_value: str) -> str:
    parser = JsContentParser()
    parser.feed(html_text_value)
    text = parser.get_text()
    text = html.unescape(text)
    text = text.replace("\xa0", " ")
    text = re.sub(r"\n+", "\n", text)
    text = re.sub(r"[ \t]+", " ", text)
    return text


def _find_first_marker(content: str, markers: tuple[str, ...], start: int = 0) -> tuple[int, str] | None:
    hits = [(content.find(marker, start), marker) for marker in markers]
    hits = [(idx, marker) for idx, marker in hits if idx >= 0]
    if not hits:
        return None
    return min(hits, key=lambda item: item[0])


def extract_module_text(content: str, module_key: str) -> str:
    config = MODULES[module_key]
    start_hit = _find_first_marker(content, config.start_markers)
    if not start_hit:
        return ""

    start_idx, _ = start_hit
    if not config.end_markers:
        return content[start_idx:].strip()

    end_hit = _find_first_marker(content, config.end_markers, start_idx + 1)
    end_idx = end_hit[0] if end_hit else len(content)
    return content[start_idx:end_idx].strip()


def build_question_from_parts(
    *,
    number: int,
    stem_part: str,
    answer_part: str,
    images: list[str],
) -> Question | None:
    answer_match = re.search(r"\s*([A-D])", answer_part)
    if not answer_match:
        return None

    explanation = ""
    explanation_index = answer_part.find(EXPLANATION_MARK)
    if explanation_index >= 0:
        explanation_part = answer_part[explanation_index + len(EXPLANATION_MARK) :]
        explanation = clean_multiline_text(explanation_part)
    else:
        keyword_index = answer_part.find(EXPLANATION_KEYWORD)
        if keyword_index >= 0:
            explanation_part = answer_part[keyword_index + len(EXPLANATION_KEYWORD) :]
            explanation_part = re.sub(r"^[\s\ufffd\u3011:/>]+", "", explanation_part)
            explanation = clean_multiline_text(explanation_part)

    return Question(
        number=number,
        stem_text=clean_multiline_text(stem_part),
        answer=answer_match.group(1),
        explanation=explanation,
        image_urls=images,
    )


def parse_numbered_questions(module_text: str) -> list[Question]:
    question_blocks = re.finditer(
        r"(?ms)^\s*(\d{1,2})[.\s\u3001]*(.*?)(?=^\s*\d{1,2}[.\s\u3001]|\Z)",
        module_text,
    )

    questions: list[Question] = []
    for block in question_blocks:
        number = int(block.group(1))
        body = block.group(2).strip()
        if ANSWER_MARK not in body:
            continue

        images = [html.unescape(url).strip() for url in re.findall(r"\[\[IMG:(.*?)\]\]", body)]
        stem_part, answer_part = body.split(ANSWER_MARK, 1)
        question = build_question_from_parts(
            number=number,
            stem_part=stem_part,
            answer_part=answer_part,
            images=images,
        )
        if question:
            questions.append(question)

    return questions


def parse_image_block_questions(module_text: str) -> list[Question]:
    image_matches = list(re.finditer(r"\[\[IMG:(.*?)\]\]", module_text))
    questions: list[Question] = []

    for index, match in enumerate(image_matches, start=1):
        block_start = match.start()
        block_end = image_matches[index].start() if index < len(image_matches) else len(module_text)
        block = module_text[block_start:block_end].strip()
        if ANSWER_MARK not in block:
            continue

        images = [html.unescape(url).strip() for url in re.findall(r"\[\[IMG:(.*?)\]\]", block)]
        body = re.sub(r"^\[\[IMG:.*?\]\]\s*", "", block, count=1, flags=re.S)
        stem_part, answer_part = body.split(ANSWER_MARK, 1)
        question = build_question_from_parts(
            number=len(questions) + 1,
            stem_part=stem_part,
            answer_part=answer_part,
            images=images,
        )
        if question:
            questions.append(question)

    return questions


def parse_questions_from_module_text(module_text: str, module_key: str) -> list[Question]:
    if not module_text:
        return []

    if module_key == "analogy":
        return parse_image_block_questions(module_text)

    return parse_numbered_questions(module_text)


def parse_article_modules(html_text_value: str) -> dict[str, list[Question]]:
    content = extract_js_content_text(html_text_value)
    return {
        module_key: parse_questions_from_module_text(
            extract_module_text(content, module_key),
            module_key,
        )
        for module_key in MODULES
    }


def normalize_media_url(url: str) -> str:
    return html.unescape(url).replace("&amp;", "&").strip().strip('"').strip("'")


def guess_extension(url: str) -> str:
    normalized = normalize_media_url(url)
    match = re.search(r"wx_fmt=([a-zA-Z0-9]+)", normalized)
    if match:
        return match.group(1).lower()
    suffix = Path(normalized.split("?", 1)[0]).suffix.lower().lstrip(".")
    return suffix or "png"


def download_media(url: str, target: Path, timeout: int) -> None:
    response = requests.get(
        normalize_media_url(url),
        timeout=timeout,
        headers={"User-Agent": USER_AGENT, "Referer": "https://mp.weixin.qq.com/"},
    )
    response.raise_for_status()
    target.write_bytes(response.content)


def download_media_bytes(url: str, timeout: int) -> bytes:
    response = requests.get(
        normalize_media_url(url),
        timeout=timeout,
        headers={"User-Agent": USER_AGENT, "Referer": "https://mp.weixin.qq.com/"},
    )
    response.raise_for_status()
    return response.content


def tagify(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_]+", "_", value).strip("_").lower()
    return slug or "item"


def build_record_tag(module_key: str, row_date: date) -> str:
    return f"{SYNC_TAG_PREFIX}_record_{module_key}_{row_date.isoformat().replace('-', '_')}"


def build_question_tag(module_key: str, row_date: date, question_number: int) -> str:
    return (
        f"{SYNC_TAG_PREFIX}_note_{module_key}_"
        f"{row_date.isoformat().replace('-', '_')}_q{question_number}"
    )


def build_note_tags(
    module_key: str,
    row_date: date,
    question_number: int,
) -> list[str]:
    return [
        "wechat",
        SYNC_TAG_PREFIX,
        SYNC_ACTIVE_TAG,
        f"{SYNC_TAG_PREFIX}_module_{module_key}",
        f"{SYNC_TAG_PREFIX}_date_{row_date.isoformat().replace('-', '_')}",
        build_record_tag(module_key, row_date),
        build_question_tag(module_key, row_date, question_number),
        f"{SYNC_TAG_PREFIX}_question_{question_number}",
    ]


def join_tags(tags: list[str]) -> str:
    return " ".join(sorted(set(tags)))


def render_image_html(image_name: str, alt: str) -> str:
    return (
        '<div style="margin:0 auto 12px;">'
        f'<img src="{html.escape(image_name)}" alt="{html.escape(alt)}" '
        'style="max-width:100%;height:auto;border-radius:8px;"></div>'
    )


def make_front_field_html(question: Question, front_image_name: str | None) -> str:
    parts = [
        '<div style="font-family:Arial,sans-serif;font-size:16px;line-height:1.5;'
        'text-align:center;color:#111;background:#fff;">'
    ]
    if question.stem_text:
        parts.append(
            f'<div style="margin-bottom:12px;font-size:15px;color:#333;">'
            f"{html_text(question.stem_text)}</div>"
        )
    if front_image_name:
        parts.append(render_image_html(front_image_name, f"question-{question.number}"))
    parts.append("</div>")
    return "".join(parts)


def make_back_field_html(
    question: Question,
    option_image_name: str | None,
    extra_image_names: list[str],
    source_title: str,
    source_url: str | None,
) -> str:
    parts = [
        '<div style="font-family:Arial,sans-serif;font-size:16px;line-height:1.5;'
        'text-align:center;color:#111;background:#fff;">'
    ]
    if option_image_name:
        parts.append(render_image_html(option_image_name, f"options-{question.number}"))
    for index, image_name in enumerate(extra_image_names, start=1):
        parts.append(render_image_html(image_name, f"extra-{question.number}-{index}"))
    if not option_image_name and not extra_image_names:
        parts.append("<div>未发现独立选项图，已仅保留答案与解析。</div>")
    parts.append(
        f'<div style="margin-top:14px;font-weight:700;">答案：{html.escape(question.answer)}</div>'
    )
    if question.explanation:
        parts.append(
            '<div style="margin-top:10px;text-align:left;white-space:normal;">'
            f"{html_text(question.explanation)}</div>"
        )
    if source_url:
        parts.append(
            '<div style="margin-top:14px;font-size:12px;color:#666;">'
            f'第{question.number}题 · <a href="{html.escape(source_url)}">'
            f"{html.escape(source_title)}</a></div>"
        )
    parts.append("</div>")
    return "".join(parts)


def build_media_name(
    module_key: str,
    source_url: str | None,
    question_number: int,
    image_index: int,
    image_url: str,
) -> str:
    extension = guess_extension(image_url)
    fingerprint = stable_hash(
        "|".join(
            [
                module_key,
                source_url or "",
                str(question_number),
                str(image_index),
                normalize_media_url(image_url),
            ]
        )
    )[:16]
    return f"wechat-{module_key}-q{question_number:02d}-{image_index:02d}-{fingerprint}.{extension}"


def note_ids_to_card_ids(client: AnkiConnectClient, note_ids: list[int]) -> list[int]:
    card_ids: list[int] = []
    for info in client.notes_info(note_ids):
        if not isinstance(info, dict):
            continue
        for card_id in info.get("cards", []):
            if isinstance(card_id, int):
                card_ids.append(card_id)
    return sorted(set(card_ids))


def archive_notes(client: AnkiConnectClient, note_ids: list[int]) -> None:
    normalized = sorted({int(note_id) for note_id in note_ids})
    if not normalized:
        return
    card_ids = note_ids_to_card_ids(client, normalized)
    client.remove_tags(normalized, SYNC_ACTIVE_TAG)
    client.add_tags(normalized, SYNC_ARCHIVED_TAG)
    client.suspend(card_ids)


def activate_note(client: AnkiConnectClient, note_id: int, deck_name: str) -> None:
    card_ids = note_ids_to_card_ids(client, [note_id])
    client.remove_tags([note_id], SYNC_ARCHIVED_TAG)
    client.add_tags([note_id], SYNC_ACTIVE_TAG)
    client.unsuspend(card_ids)
    client.change_deck(card_ids, deck_name)


def build_note_fields(
    binding: AnkiModelBinding,
    question: Question,
    image_names: list[str],
    source_title: str,
    source_url: str | None,
) -> dict[str, str]:
    front_image_name = image_names[0] if image_names else None
    option_image_name = image_names[1] if len(image_names) > 1 else None
    extra_image_names = image_names[2:] if len(image_names) > 2 else []
    return {
        binding.front_field: make_front_field_html(question, front_image_name),
        binding.back_field: make_back_field_html(
            question,
            option_image_name,
            extra_image_names,
            source_title,
            source_url,
        ),
    }


def sync_questions_to_anki(
    client: AnkiConnectClient,
    *,
    binding: AnkiModelBinding,
    base_deck_name: str,
    target_deck_name: str,
    module_key: str,
    row_date: date,
    questions: list[Question],
    source_title: str,
    source_url: str | None,
    timeout: int,
) -> list[int]:
    note_ids: list[int] = []
    record_tag = build_record_tag(module_key, row_date)

    for question in questions:
        image_names: list[str] = []
        for image_index, image_url in enumerate(question.image_urls, start=1):
            media_name = build_media_name(
                module_key,
                source_url,
                question.number,
                image_index,
                image_url,
            )
            media_b64 = base64.b64encode(download_media_bytes(image_url, timeout)).decode(
                "ascii"
            )
            client.store_media_file(media_name, media_b64)
            image_names.append(media_name)

        note_fields = build_note_fields(
            binding,
            question,
            image_names,
            source_title,
            source_url,
        )
        note_tags = build_note_tags(module_key, row_date, question.number)
        question_tag = build_question_tag(module_key, row_date, question.number)
        existing_note_ids = client.find_notes(f"tag:{question_tag}")

        if existing_note_ids:
            note_id = int(existing_note_ids[0])
            client.update_note_fields(note_id, note_fields)
            client.add_tags([note_id], join_tags(note_tags))
            activate_note(client, note_id, target_deck_name)
            if len(existing_note_ids) > 1:
                archive_notes(client, [int(value) for value in existing_note_ids[1:]])
        else:
            note_payload = {
                "deckName": base_deck_name,
                "modelName": binding.model_name,
                "fields": note_fields,
                "tags": note_tags,
            }
            can_add = client.can_add_notes([note_payload])
            if not can_add or not can_add[0]:
                raise SystemExit(
                    "Anki refused to create a note. This usually means the note "
                    "would be treated as a duplicate or the note type fields do not match."
                )
            note_id = client.add_note(note_payload)
            if note_id is None:
                raise SystemExit("AnkiConnect returned null while creating a note.")
            note_id = int(note_id)
            activate_note(client, note_id, target_deck_name)

        note_ids.append(note_id)

    existing_record_note_ids = [int(value) for value in client.find_notes(f"tag:{record_tag}")]
    stale_note_ids = sorted(set(existing_record_note_ids) - set(note_ids))
    archive_notes(client, stale_note_ids)
    return sorted(set(note_ids))


def archive_state_records(
    client: AnkiConnectClient,
    old_records: dict,
    new_records: dict,
) -> None:
    for state_key, state_record in old_records.items():
        if state_key in new_records:
            continue
        note_ids = [int(value) for value in state_record.get("note_ids", [])]
        archive_notes(client, note_ids)


def parse_csv_date(value: str) -> date:
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError as exc:
        raise SystemExit(f"Invalid date '{value}'. Expected YYYY-MM-DD.") from exc


def read_csv_records(csv_path: Path) -> list[CsvRecord]:
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        required = {"date", "url", "figure_wrong", "analogy_wrong"}
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise SystemExit(
                "CSV must contain headers: date,url,figure_wrong,analogy_wrong"
            )

        records: list[CsvRecord] = []
        for row in reader:
            if not any((value or "").strip() for value in row.values()):
                continue
            row_date = parse_csv_date(row["date"])
            url = (row["url"] or "").strip()
            if not url:
                raise SystemExit(f"Empty url for date {row['date']}.")
            records.append(
                CsvRecord(
                    row_date=row_date,
                    url=url,
                    figure_wrong=(row.get("figure_wrong") or "").strip(),
                    analogy_wrong=(row.get("analogy_wrong") or "").strip(),
                )
            )

    records.sort(key=lambda item: item.row_date)
    seen_dates: set[date] = set()
    seen_labels: set[str] = set()
    for record in records:
        if record.row_date in seen_dates:
            raise SystemExit(f"Duplicate date in CSV: {record.row_date.isoformat()}")
        seen_dates.add(record.row_date)
        label = month_day_label(record.row_date)
        if label in seen_labels:
            raise SystemExit(
                f"Duplicate month-day label '{label}' in CSV. Use unique dates."
            )
        seen_labels.add(label)
    return records


def load_state(state_path: Path) -> dict:
    if not state_path.exists():
        return {"records": {}}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"State file is not valid JSON: {state_path}") from exc


def save_state(state_path: Path, state: dict) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def build_state_record(record: CsvRecord, module_key: str, selected_numbers: list[int]) -> dict:
    payload = {
        "date": record.row_date.isoformat(),
        "url": record.url,
        "module": module_key,
        "selected": selected_numbers,
    }
    return {
        "hash": stable_hash(json.dumps(payload, ensure_ascii=False, sort_keys=True)),
        "selected": selected_numbers,
        "record_tag": build_record_tag(module_key, record.row_date),
    }


def build_single_article(args: argparse.Namespace) -> None:
    html_text_value, source_url = load_single_html(args, BASE_DIR)
    title, author = extract_meta(html_text_value)
    publish_date = extract_publish_date(html_text_value)
    article_modules = parse_article_modules(html_text_value)
    questions = article_modules[args.module]
    if not questions:
        raise SystemExit(f"No questions found for module '{args.module}'.")

    selected_numbers = parse_selection(
        args.questions,
        [question.number for question in questions],
        default_all=True,
    )
    selected_questions = [question for question in questions if question.number in selected_numbers]
    deck_name = args.deck_name or MODULES[args.module].deck_name
    source_title = f"{author} - {title}" if author else title

    try:
        client = AnkiConnectClient(args.anki_connect_url, timeout=args.timeout)
        client.ensure_ready()
        binding = client.resolve_model_binding(args.anki_model_name)
        base_deck_name = client.resolve_base_deck(args.anki_base_deck)
        note_ids = sync_questions_to_anki(
            client,
            binding=binding,
            base_deck_name=base_deck_name,
            target_deck_name=deck_name,
            module_key=args.module,
            row_date=publish_date,
            questions=selected_questions,
            source_title=source_title,
            source_url=source_url,
            timeout=args.timeout,
        )
    except AnkiConnectError as exc:
        raise SystemExit(str(exc)) from exc

    print(f"Title: {title}")
    print(f"Author: {author}")
    print(f"Module: {MODULES[args.module].label}")
    print(f"Publish Date: {publish_date.isoformat()}")
    print(f"Questions: {[question.number for question in selected_questions]}")
    print(f"Anki Model: {binding.model_name} ({binding.front_field}/{binding.back_field})")
    print(f"Deck: {deck_name}")
    print(f"Imported Notes: {note_ids}")


def build_from_csv(args: argparse.Namespace) -> None:
    csv_path = resolve_path(args.csv_path)
    state_path = resolve_path(args.state_path)
    records = read_csv_records(csv_path)
    old_state = load_state(state_path)
    old_records = old_state.get("records", {})
    new_state = {"records": {}}

    try:
        client = AnkiConnectClient(args.anki_connect_url, timeout=args.timeout)
        client.ensure_ready()
        binding = client.resolve_model_binding(args.anki_model_name)
        base_deck_name = client.resolve_base_deck(args.anki_base_deck)
    except AnkiConnectError as exc:
        raise SystemExit(str(exc)) from exc

    for record in records:
        pending_builds: list[tuple[str, ModuleConfig, list[int], str]] = []

        for module_key, config in MODULES.items():
            selected_numbers = parse_selection(
                getattr(record, config.csv_column),
                list(config.question_numbers),
                default_all=False,
            )
            state_key = f"{module_key}|{record.row_date.isoformat()}"

            state_record = build_state_record(record, module_key, selected_numbers)
            old_state_record = old_records.get(state_key, {})

            if not selected_numbers:
                continue

            should_build = args.build_mode == "full" or (
                old_state_record.get("hash") != state_record["hash"]
                or not old_state_record.get("note_ids")
            )
            if should_build:
                new_state["records"][state_key] = state_record
                pending_builds.append((module_key, config, selected_numbers, state_key))
                continue

            state_record["note_ids"] = old_state_record.get("note_ids", [])
            new_state["records"][state_key] = state_record

        if not pending_builds:
            continue

        html_text_value = fetch_html(record.url, args.timeout)
        title, author = extract_meta(html_text_value)
        publish_date = extract_publish_date(html_text_value)
        if publish_date != record.row_date:
            print(
                f"Warning: CSV date {record.row_date.isoformat()} does not match "
                f"article publish date {publish_date.isoformat()} for {record.url}",
                file=sys.stderr,
            )

        article_modules = parse_article_modules(html_text_value)
        source_title = f"{author} - {title}" if author else title

        for module_key, config, selected_numbers, state_key in pending_builds:
            questions = article_modules[module_key]
            if not questions:
                raise SystemExit(
                    f"Failed to parse {config.label} questions from article: {record.url}"
                )

            available_numbers = {question.number for question in questions}
            missing = sorted(set(selected_numbers) - available_numbers)
            if missing:
                raise SystemExit(
                    f"{config.label} questions were not found for {record.url}: {missing}"
                )

            selected_questions = [
                question for question in questions if question.number in selected_numbers
            ]
            try:
                note_ids = sync_questions_to_anki(
                    client,
                    binding=binding,
                    base_deck_name=base_deck_name,
                    target_deck_name=config.deck_name,
                    module_key=module_key,
                    row_date=record.row_date,
                    questions=selected_questions,
                    source_title=source_title,
                    source_url=record.url,
                    timeout=args.timeout,
                )
            except AnkiConnectError as exc:
                raise SystemExit(str(exc)) from exc
            new_state["records"][state_key]["note_ids"] = note_ids
            print(
                f"Synced {config.label}: deck={config.deck_name} "
                f"(date={record.row_date.isoformat()}, questions={selected_numbers}, notes={note_ids})"
            )

    archive_state_records(client, old_records, new_state["records"])
    save_state(state_path, new_state)
    print(f"CSV: {csv_path}")
    print(f"Mode: {args.build_mode}")
    print(f"AnkiConnect: {args.anki_connect_url}")
    print(f"Anki Model: {binding.model_name} ({binding.front_field}/{binding.back_field})")
    print("Target Decks: " + ", ".join(config.deck_name for config in MODULES.values()))


def main() -> None:
    args = parse_args()
    if args.csv_path:
        build_from_csv(args)
    else:
        build_single_article(args)


if __name__ == "__main__":
    main()
