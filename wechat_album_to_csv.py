#!/usr/bin/env python3
"""Export a WeChat album into a simple date/url CSV."""

from __future__ import annotations

import argparse
import csv
import html
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests
from runtime_support import bootstrap_runtime


BASE_DIR = bootstrap_runtime(Path(__file__).resolve().parent, include_vendor_path=False)


CHINA_TZ = timezone(timedelta(hours=8))
API_URL = "https://mp.weixin.qq.com/mp/appmsgalbum"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class AlbumTarget:
    biz: str
    album_id: str


@dataclass(frozen=True)
class AlbumItem:
    date: str
    url: str
    msgid: str
    itemidx: str
    create_time: int


class AlbumExportError(RuntimeError):
    """Raised when the album cannot be exported cleanly."""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Export a WeChat album into a two-column CSV (date,url)."
    )
    parser.add_argument(
        "--album-url",
        required=True,
        help="Album URL from mp.weixin.qq.com/mp/appmsgalbum.",
    )
    parser.add_argument(
        "--output-csv",
        default="album_links.csv",
        help="Output CSV path. Default: album_links.csv.",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=10,
        help="Album page size for each API request. Default: 10.",
    )
    parser.add_argument(
        "--sort",
        choices=("asc", "desc"),
        default="asc",
        help="Date sort order in the output CSV. Default: asc.",
    )
    parser.add_argument(
        "--on-duplicate-date",
        choices=("first", "last", "keep", "error"),
        default="first",
        help=(
            "How to handle multiple album entries on the same date. "
            "Default: first."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=30,
        help="HTTP timeout in seconds. Default: 30.",
    )
    return parser.parse_args()


def parse_album_target(album_url: str) -> AlbumTarget:
    parsed = urlparse(album_url)
    query = parse_qs(parsed.query)
    biz = (query.get("__biz") or [""])[0].strip()
    album_id = (query.get("album_id") or [""])[0].strip()
    if not biz or not album_id:
        raise AlbumExportError(
            "Album URL must contain both __biz and album_id query parameters."
        )
    return AlbumTarget(biz=biz, album_id=album_id)


def session_headers() -> dict[str, str]:
    return {
        "User-Agent": USER_AGENT,
        "Referer": "https://mp.weixin.qq.com/",
        "X-Requested-With": "XMLHttpRequest",
    }


def normalize_article_url(url: str) -> str:
    clean = html.unescape(url.strip())
    if clean.startswith("http://"):
        clean = "https://" + clean[len("http://") :]
    return clean


def timestamp_to_date(value: int | str) -> str:
    return datetime.fromtimestamp(int(value), tz=CHINA_TZ).date().isoformat()


def fetch_batch(
    session: requests.Session,
    target: AlbumTarget,
    *,
    count: int,
    timeout: int,
    begin_msgid: str | None = None,
    begin_itemidx: str | None = None,
) -> dict:
    params = {
        "action": "getalbum",
        "__biz": target.biz,
        "album_id": target.album_id,
        "count": str(count),
        "fasttmplajax": "1",
        "f": "json",
    }
    if begin_msgid and begin_itemidx:
        params["begin_msgid"] = begin_msgid
        params["begin_itemidx"] = begin_itemidx

    response = session.get(API_URL, params=params, timeout=timeout)
    response.raise_for_status()
    payload = response.json()
    base_resp = payload.get("base_resp") or {}
    if int(base_resp.get("ret", -1)) != 0:
        raise AlbumExportError(
            f"WeChat album API returned ret={base_resp.get('ret')}."
        )
    return payload.get("getalbum_resp") or {}


def collect_items(
    session: requests.Session,
    target: AlbumTarget,
    *,
    count: int,
    timeout: int,
) -> list[AlbumItem]:
    items: list[AlbumItem] = []
    seen_article_keys: set[tuple[str, str]] = set()
    cursor: tuple[str, str] | None = None

    while True:
        batch_payload = fetch_batch(
            session,
            target,
            count=count,
            timeout=timeout,
            begin_msgid=cursor[0] if cursor else None,
            begin_itemidx=cursor[1] if cursor else None,
        )
        article_list = batch_payload.get("article_list") or []
        if not article_list:
            break

        for raw in article_list:
            item_key = (str(raw.get("msgid") or ""), str(raw.get("itemidx") or ""))
            if item_key in seen_article_keys:
                raise AlbumExportError(
                    f"Pagination repeated article msgid={item_key[0]} itemidx={item_key[1]}."
                )
            seen_article_keys.add(item_key)
            items.append(
                AlbumItem(
                    date=timestamp_to_date(raw["create_time"]),
                    url=normalize_article_url(str(raw["url"])),
                    msgid=item_key[0],
                    itemidx=item_key[1],
                    create_time=int(raw["create_time"]),
                )
            )

        continue_flag = int(batch_payload.get("continue_flag", 0))
        if continue_flag != 1:
            break

        last = items[-1]
        next_cursor = (last.msgid, last.itemidx)
        if next_cursor == cursor:
            raise AlbumExportError("Pagination cursor stopped advancing.")
        cursor = next_cursor

    return items


def collapse_by_date(
    items: list[AlbumItem],
    policy: str,
) -> tuple[list[AlbumItem], dict[str, list[AlbumItem]]]:
    by_date: dict[str, list[AlbumItem]] = {}
    ordered_dates: list[str] = []

    for item in items:
        if item.date not in by_date:
            by_date[item.date] = []
            ordered_dates.append(item.date)
        by_date[item.date].append(item)

    duplicates = {date: group for date, group in by_date.items() if len(group) > 1}
    if duplicates and policy == "error":
        summary = ", ".join(
            f"{date} ({len(group)} entries)" for date, group in sorted(duplicates.items())
        )
        raise AlbumExportError(f"Duplicate dates encountered: {summary}")

    if policy == "keep":
        return list(items), duplicates

    collapsed: list[AlbumItem] = []
    for date in ordered_dates:
        group = by_date[date]
        if policy == "last":
            collapsed.append(group[-1])
        else:
            collapsed.append(group[0])
    return collapsed, duplicates


def sort_items(items: list[AlbumItem], order: str) -> list[AlbumItem]:
    reverse = order == "desc"
    return sorted(
        items,
        key=lambda item: (item.date, item.create_time, int(item.itemidx or "0")),
        reverse=reverse,
    )


def write_csv(output_path: Path, items: list[AlbumItem]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["date", "url"])
        for item in items:
            writer.writerow([item.date, item.url])


def main() -> None:
    args = parse_args()
    target = parse_album_target(args.album_url)
    output_path = Path(args.output_csv).expanduser()
    if not output_path.is_absolute():
        output_path = (BASE_DIR / output_path).resolve()

    session = requests.Session()
    session.headers.update(session_headers())

    items = collect_items(
        session,
        target,
        count=args.count,
        timeout=args.timeout,
    )
    if not items:
        raise SystemExit("No album items were returned.")

    final_items, duplicates = collapse_by_date(items, args.on_duplicate_date)
    final_items = sort_items(final_items, args.sort)
    write_csv(output_path, final_items)

    print(f"Album URL: {args.album_url}")
    print(f"Fetched Items: {len(items)}")
    print(f"CSV Rows: {len(final_items)}")
    if final_items:
        print(f"Date Range: {final_items[0].date} -> {final_items[-1].date}")
    print(f"CSV: {output_path}")
    if duplicates:
        print(
            "Duplicate Dates: "
            + ", ".join(f"{date} ({len(group)})" for date, group in sorted(duplicates.items())),
            file=sys.stderr,
        )


if __name__ == "__main__":
    main()
