#!/usr/bin/env python3
"""Daily Weixin study reminder daemon backed by OpenClaw Weixin state."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import random
import re
import shutil
import subprocess
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import date, datetime, time as dt_time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests
from runtime_support import bootstrap_runtime


BASE_DIR = bootstrap_runtime(Path(__file__).resolve().parent)


DEFAULT_CONFIG_PATH = BASE_DIR / "study_reminder.config.json"
DEFAULT_SAMPLE_CONFIG_PATH = BASE_DIR / "study_reminder.config.sample.json"
DEFAULT_STATE_PATH = BASE_DIR / "study_reminder.state.json"
DEFAULT_OPENCLAW_STATE_DIR = Path.home() / ".openclaw"
DEFAULT_REMINDER_TIMES = ["09:00", "12:00", "19:00", "23:00"]
DEFAULT_DAY_ROLLOVER_TIME = "02:00"
DEFAULT_WINDOWS_SYNC_COMMAND = (
    r"py -3 .\wechat_to_anki.py --csv-path .\mistakes.csv --build-mode incremental"
)
DEFAULT_ANKI_CONNECT_URL = "http://127.0.0.1:8765"
TASK_HEADER = ["date", "url"]
MISTAKES_HEADER = ["date", "url", "figure_wrong", "analogy_wrong"]
PROCESSED_MESSAGE_LIMIT = 500
STATE_HISTORY_DAY_LIMIT = 30
VALID_QUESTION_NUMBERS = {1, 2, 3, 4, 5}
FIGURE_REPLY_PREFIX_PATTERN = re.compile(r"^(?:图推|错题)(?:\s*[：:])?\s*(.*)$", flags=re.I)
ANALOGY_MODULE_PATTERN = re.compile(r"类比(?:\s*[：:])?\s*([^\n\r]*)", flags=re.I)
ZERO_ANSWER_WORDS = {"0", "无", "none", "no", "没有", "全对"}
RANGE_DASH_TRANSLATION = str.maketrans({
    "—": "-",
    "–": "-",
    "－": "-",
    "〜": "-",
    "～": "-",
})


class ReminderError(RuntimeError):
    """Base exception for reminder failures."""


def log(message: str) -> None:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{timestamp}] {message}")


def stable_json_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)


def parse_hhmm(value: str) -> dt_time:
    try:
        return datetime.strptime(value.strip(), "%H:%M").time()
    except ValueError as exc:
        raise ReminderError(f"Invalid time value '{value}'. Expected HH:MM.") from exc


def format_iso(dt: datetime | None) -> str | None:
    return None if dt is None else dt.isoformat()


def parse_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value)


def decode_windows_output(raw: bytes) -> str:
    for encoding in ("utf-8", "gbk", "cp936"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def redact_identifier(value: str | None, *, head: int = 4, tail: int = 4) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if "@" in text:
        local_part, domain = text.split("@", 1)
        return f"{redact_identifier(local_part, head=head, tail=tail)}@{domain}"
    if len(text) <= head + tail:
        return "*" * len(text)
    return f"{text[:head]}...{text[-tail:]}"


def translate_wsl_path_to_windows(path: Path) -> str | None:
    wslpath_bin = shutil.which("wslpath")
    if not wslpath_bin:
        return None
    completed = subprocess.run(
        [wslpath_bin, "-w", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        return None
    translated = completed.stdout.strip()
    return translated or None


def resolve_windows_workdir(configured_value: str | None) -> str:
    if configured_value and configured_value.strip():
        return configured_value.strip()
    translated = translate_wsl_path_to_windows(BASE_DIR)
    if translated:
        return translated
    raise ReminderError(
        "Could not determine the Windows project path automatically. "
        "Set 'windows_workdir' in study_reminder.config.json."
    )


def powershell_single_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def normalize_text_preview(value: str, *, limit: int = 120) -> str:
    collapsed = re.sub(r"\s+", " ", value).strip()
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1] + "…"


def simplify_wechat_article_url(raw_url: str) -> str:
    text = (raw_url or "").strip()
    if not text:
        return text

    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return text

    if parsed.netloc.lower() != "mp.weixin.qq.com" or parsed.path != "/s":
        return text

    wanted_keys = {"__biz", "mid", "idx", "sn"}
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    kept = [(key, value) for key, value in pairs if key in wanted_keys]
    if len(kept) < 4:
        return text

    query = "&".join(f"{key}={value}" for key, value in kept)
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, ""))


def build_client_version(version: str) -> int:
    parts = [int(piece) if piece.isdigit() else 0 for piece in version.split(".")]
    major = parts[0] if len(parts) > 0 else 0
    minor = parts[1] if len(parts) > 1 else 0
    patch = parts[2] if len(parts) > 2 else 0
    return ((major & 0xFF) << 16) | ((minor & 0xFF) << 8) | (patch & 0xFF)


def random_wechat_uin() -> str:
    value = random.getrandbits(32)
    return base64.b64encode(str(value).encode("utf-8")).decode("ascii")


def fingerprint_message(message: dict[str, Any]) -> str:
    pieces = [
        str(message.get("message_id", "")),
        str(message.get("seq", "")),
        str(message.get("create_time_ms", "")),
        str(message.get("from_user_id", "")),
        extract_message_text(message),
    ]
    payload = "|".join(pieces)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def parse_csv_date(value: str) -> date:
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError as exc:
        raise ReminderError(f"Invalid date '{value}'. Expected YYYY-MM-DD.") from exc


def parse_question_payload(raw: str) -> tuple[list[int], str]:
    text = raw.replace("\u3000", " ").translate(RANGE_DASH_TRANSLATION).strip()
    if not text:
        return [], ""

    normalized = text.lower().strip()
    if normalized in ZERO_ANSWER_WORDS:
        return [], ""

    result: set[int] = set()
    chunks = re.split(r"[,\s;，；、]+", text)
    for chunk in chunks:
        part = chunk.strip().rstrip(".。!！?？")
        if not part:
            continue
        if "-" in part:
            start_raw, end_raw = part.split("-", 1)
            if not start_raw.strip().isdigit() or not end_raw.strip().isdigit():
                raise ReminderError(f"Invalid question range '{part}'.")
            start = int(start_raw.strip())
            end = int(end_raw.strip())
            if end < start:
                start, end = end, start
            result.update(range(start, end + 1))
            continue
        if not part.isdigit():
            raise ReminderError(f"Invalid question token '{part}'.")
        result.add(int(part))

    invalid = sorted(number for number in result if number not in VALID_QUESTION_NUMBERS)
    if invalid:
        raise ReminderError(
            f"Question numbers out of range: {invalid}. Supported values: 1-5."
        )

    numbers = sorted(result)
    return numbers, " ".join(str(number) for number in numbers)


def parse_module_reply(text: str, pattern: re.Pattern[str]) -> tuple[list[int], str] | None:
    match = pattern.search(text)
    if not match:
        return None
    return parse_question_payload(match.group(1))


def looks_like_question_payload(raw: str) -> bool:
    text = raw.replace("\u3000", " ").translate(RANGE_DASH_TRANSLATION).strip()
    if not text:
        return False
    if text.lower() in ZERO_ANSWER_WORDS:
        return True
    return bool(re.fullmatch(r"[\d\s,;，；、\-]+", text))


def parse_figure_reply(text: str) -> tuple[list[int], str] | None:
    raw = (text or "").strip()
    if not raw:
        return None

    prefix_match = FIGURE_REPLY_PREFIX_PATTERN.fullmatch(raw)
    if prefix_match:
        payload = prefix_match.group(1).strip()
        if not payload:
            return None
        return parse_question_payload(payload)

    if looks_like_question_payload(raw):
        return parse_question_payload(raw)

    return None


def extract_message_text(message: dict[str, Any]) -> str:
    for item in message.get("item_list") or []:
        if item.get("type") == 1:
            text = ((item.get("text_item") or {}).get("text") or "").strip()
            if text:
                return text
        if item.get("type") == 3:
            text = ((item.get("voice_item") or {}).get("text") or "").strip()
            if text:
                return text
    return ""


@dataclass(frozen=True)
class AlbumTask:
    index: int
    row_date: date
    url: str

    @property
    def key(self) -> tuple[str, str]:
        return (self.row_date.isoformat(), self.url)


@dataclass
class MistakeRow:
    row_date: date
    url: str
    figure_wrong: str
    analogy_wrong: str

    @property
    def key(self) -> tuple[str, str]:
        return (self.row_date.isoformat(), self.url)


@dataclass
class ReminderConfig:
    account_id: str | None
    target_user_id: str | None
    openclaw_bin: str | None
    timezone: str
    reminder_times: list[str]
    day_rollover_time: str
    slot_grace_minutes: int
    album_csv_path: Path
    mistakes_csv_path: Path
    state_path: Path
    openclaw_state_dir: Path
    windows_workdir: str
    windows_sync_command: str
    anki_executable_path: str
    anki_connect_url: str
    anki_start_timeout_seconds: int
    close_anki_after_sync: bool
    poll_interval_seconds: int
    weixin_timeout_seconds: int
    windows_sync_retry_seconds: int
    bootstrap_sync_cursor_from_openclaw: bool = True


@dataclass
class ReminderState:
    version: int = 1
    active_study_day: str = ""
    active_task_indices: list[int] = field(default_factory=list)
    reply_queue: list[int] = field(default_factory=list)
    sent_slots: dict[str, dict[str, list[int]]] = field(default_factory=dict)
    closed_slots: dict[str, list[str]] = field(default_factory=dict)
    processed_message_ids: list[str] = field(default_factory=list)
    known_peers: dict[str, dict[str, str]] = field(default_factory=dict)
    context_tokens: dict[str, str] = field(default_factory=dict)
    weixin_sync_buf: str = ""
    pending_windows_sync: bool = False
    last_windows_sync_at: str | None = None
    last_windows_sync_attempt_at: str | None = None
    last_windows_sync_error: str | None = None

    @classmethod
    def load(cls, state_path: Path) -> "ReminderState":
        if not state_path.exists():
            return cls()
        try:
            payload = json.loads(state_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ReminderError(f"State file is not valid JSON: {state_path}") from exc

        state = cls()
        for key in (
            "version",
            "active_study_day",
            "active_task_indices",
            "reply_queue",
            "sent_slots",
            "closed_slots",
            "processed_message_ids",
            "known_peers",
            "context_tokens",
            "weixin_sync_buf",
            "pending_windows_sync",
            "last_windows_sync_at",
            "last_windows_sync_attempt_at",
            "last_windows_sync_error",
        ):
            if key in payload:
                setattr(state, key, payload[key])
        state._normalize()
        return state

    def save(self, state_path: Path) -> None:
        self._normalize()
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(stable_json_dumps(self.__dict__), encoding="utf-8")

    def remember_processed_message(self, message_id: str) -> None:
        self.processed_message_ids.append(message_id)
        if len(self.processed_message_ids) > PROCESSED_MESSAGE_LIMIT:
            self.processed_message_ids = self.processed_message_ids[-PROCESSED_MESSAGE_LIMIT:]

    def update_known_peer(
        self,
        user_id: str,
        *,
        text: str,
        create_time_ms: int | None,
        context_token: str | None,
    ) -> None:
        payload = {
            "last_seen_at": (
                datetime.fromtimestamp(create_time_ms / 1000).isoformat()
                if create_time_ms
                else datetime.now().isoformat()
            ),
            "last_text": normalize_text_preview(text or ""),
            "context_token_present": "yes" if context_token else "no",
        }
        self.known_peers[user_id] = payload
        if context_token:
            self.context_tokens[user_id] = context_token

    def cleanup_history(self, study_day: date) -> None:
        keep_days = {
            (study_day - timedelta(days=offset)).isoformat()
            for offset in range(STATE_HISTORY_DAY_LIMIT)
        }
        self.sent_slots = {
            day_key: slots
            for day_key, slots in self.sent_slots.items()
            if day_key in keep_days
        }
        self.closed_slots = {
            day_key: slots
            for day_key, slots in self.closed_slots.items()
            if day_key in keep_days
        }

    def _normalize(self) -> None:
        self.active_task_indices = [int(value) for value in self.active_task_indices]
        self.reply_queue = [int(value) for value in self.reply_queue]
        self.sent_slots = {
            str(day_key): {
                str(slot): [int(value) for value in values]
                for slot, values in (slot_map or {}).items()
            }
            for day_key, slot_map in (self.sent_slots or {}).items()
        }
        self.closed_slots = {
            str(day_key): [str(slot) for slot in values]
            for day_key, values in (self.closed_slots or {}).items()
        }
        self.processed_message_ids = [str(value) for value in self.processed_message_ids]
        self.known_peers = {
            str(user_id): {
                "last_seen_at": str((payload or {}).get("last_seen_at") or ""),
                "last_text": str((payload or {}).get("last_text") or ""),
                "context_token_present": str(
                    (payload or {}).get("context_token_present") or "no"
                ),
            }
            for user_id, payload in (self.known_peers or {}).items()
        }
        self.context_tokens = {
            str(user_id): str(token)
            for user_id, token in (self.context_tokens or {}).items()
            if token
        }


def load_album_tasks(csv_path: Path) -> list[AlbumTask]:
    if not csv_path.exists():
        raise ReminderError(f"album_links.csv not found: {csv_path}")

    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or TASK_HEADER != reader.fieldnames[:2]:
            raise ReminderError("album_links.csv must contain headers: date,url")

        loaded_tasks: list[tuple[date, str, int]] = []
        seen_keys: set[tuple[str, str]] = set()
        for index, row in enumerate(reader):
            if not any((value or "").strip() for value in row.values()):
                continue
            row_date = parse_csv_date(row["date"])
            url = (row["url"] or "").strip()
            if not url:
                raise ReminderError(f"Empty url in album_links.csv at row {index + 2}.")
            key = (row_date.isoformat(), url)
            if key in seen_keys:
                raise ReminderError(
                    f"Duplicate task in album_links.csv: date={key[0]} url={key[1]}"
                )
            seen_keys.add(key)
            loaded_tasks.append((row_date, url, index))

    # Reminder progression is latest-first: newer article dates are scheduled before older ones.
    loaded_tasks.sort(key=lambda item: (item[0], item[2]), reverse=True)
    return [
        AlbumTask(index=index, row_date=row_date, url=url)
        for index, (row_date, url, _original_order) in enumerate(loaded_tasks)
    ]


def ensure_mistakes_file(csv_path: Path) -> None:
    if csv_path.exists():
        return
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=MISTAKES_HEADER)
        writer.writeheader()


def load_mistakes_rows(csv_path: Path) -> list[MistakeRow]:
    ensure_mistakes_file(csv_path)
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        required = set(MISTAKES_HEADER)
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise ReminderError(
                "mistakes.csv must contain headers: date,url,figure_wrong,analogy_wrong"
            )

        rows: list[MistakeRow] = []
        for row in reader:
            if not any((value or "").strip() for value in row.values()):
                continue
            rows.append(
                MistakeRow(
                    row_date=parse_csv_date(row["date"]),
                    url=(row.get("url") or "").strip(),
                    figure_wrong=(row.get("figure_wrong") or "").strip(),
                    analogy_wrong=(row.get("analogy_wrong") or "").strip(),
                )
            )
        return rows


def write_mistakes_rows(csv_path: Path, rows: list[MistakeRow]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    sorted_rows = sorted(rows, key=lambda item: (item.row_date, item.url))
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=MISTAKES_HEADER)
        writer.writeheader()
        for row in sorted_rows:
            writer.writerow(
                {
                    "date": row.row_date.isoformat(),
                    "url": row.url,
                    "figure_wrong": row.figure_wrong,
                    "analogy_wrong": row.analogy_wrong,
                }
            )


def upsert_mistake_row(
    rows: list[MistakeRow],
    task: AlbumTask,
    *,
    figure_wrong: str | None,
    analogy_wrong: str | None = None,
) -> list[MistakeRow]:
    next_rows = list(rows)
    key = (task.row_date.isoformat(), task.url)

    for index, row in enumerate(next_rows):
        if row.key != key:
            continue
        next_rows[index] = MistakeRow(
            row_date=row.row_date,
            url=row.url,
            figure_wrong=row.figure_wrong if figure_wrong is None else figure_wrong,
            analogy_wrong=row.analogy_wrong if analogy_wrong is None else analogy_wrong,
        )
        return next_rows

    next_rows.append(
        MistakeRow(
            row_date=task.row_date,
            url=task.url,
            figure_wrong=figure_wrong or "",
            analogy_wrong=analogy_wrong or "",
        )
    )
    return next_rows


def build_completed_task_keys(rows: list[MistakeRow]) -> set[tuple[str, str]]:
    return {row.key for row in rows}


def resolve_state_path(candidate: str | None, *, config_path: Path) -> Path:
    if not candidate:
        return DEFAULT_STATE_PATH
    path = Path(candidate).expanduser()
    if path.is_absolute():
        return path
    return (config_path.parent / path).resolve()


def resolve_path_from_config(candidate: str, *, config_path: Path) -> Path:
    path = Path(candidate).expanduser()
    if path.is_absolute():
        return path
    return (config_path.parent / path).resolve()


def load_single_account_id(openclaw_state_dir: Path) -> str | None:
    account_index_path = openclaw_state_dir / "openclaw-weixin" / "accounts.json"
    if not account_index_path.exists():
        return None
    try:
        payload = json.loads(account_index_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    if isinstance(payload, list) and len(payload) == 1 and isinstance(payload[0], str):
        return payload[0]
    return None


def load_config(config_path: Path) -> ReminderConfig:
    if not config_path.exists():
        raise ReminderError(
            f"Config file not found: {config_path}. "
            f"Copy {DEFAULT_SAMPLE_CONFIG_PATH.name} to {config_path.name} first."
        )

    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ReminderError(f"Config file is not valid JSON: {config_path}") from exc

    openclaw_state_dir = resolve_path_from_config(
        payload.get("openclaw_state_dir", str(DEFAULT_OPENCLAW_STATE_DIR)),
        config_path=config_path,
    )
    account_id = (payload.get("account_id") or "").strip() or None
    if account_id is None:
        account_id = load_single_account_id(openclaw_state_dir)

    reminder_times = payload.get("reminder_times") or list(DEFAULT_REMINDER_TIMES)
    if not isinstance(reminder_times, list) or not reminder_times:
        raise ReminderError("Config field 'reminder_times' must be a non-empty array.")

    config = ReminderConfig(
        account_id=account_id,
        target_user_id=(payload.get("target_user_id") or "").strip() or None,
        openclaw_bin=(payload.get("openclaw_bin") or "").strip() or None,
        timezone=(payload.get("timezone") or "Asia/Shanghai").strip(),
        reminder_times=[str(item).strip() for item in reminder_times],
        day_rollover_time=(
            payload.get("day_rollover_time") or DEFAULT_DAY_ROLLOVER_TIME
        ).strip(),
        slot_grace_minutes=int(payload.get("slot_grace_minutes", 30)),
        album_csv_path=resolve_path_from_config(
            payload.get("album_csv_path", "./album_links.csv"),
            config_path=config_path,
        ),
        mistakes_csv_path=resolve_path_from_config(
            payload.get("mistakes_csv_path", "./mistakes.csv"),
            config_path=config_path,
        ),
        state_path=resolve_state_path(
            payload.get("state_path", "./study_reminder.state.json"),
            config_path=config_path,
        ),
        openclaw_state_dir=openclaw_state_dir,
        windows_workdir=str(payload.get("windows_workdir") or "").strip(),
        windows_sync_command=str(
            payload.get("windows_sync_command") or DEFAULT_WINDOWS_SYNC_COMMAND
        ).strip(),
        anki_executable_path=str(payload.get("anki_executable_path") or "").strip(),
        anki_connect_url=str(
            payload.get("anki_connect_url") or DEFAULT_ANKI_CONNECT_URL
        ).strip(),
        anki_start_timeout_seconds=int(
            payload.get("anki_start_timeout_seconds", 30)
        ),
        close_anki_after_sync=bool(payload.get("close_anki_after_sync", True)),
        poll_interval_seconds=int(payload.get("poll_interval_seconds", 10)),
        weixin_timeout_seconds=int(payload.get("weixin_timeout_seconds", 10)),
        windows_sync_retry_seconds=int(payload.get("windows_sync_retry_seconds", 300)),
        bootstrap_sync_cursor_from_openclaw=bool(
            payload.get("bootstrap_sync_cursor_from_openclaw", True)
        ),
    )

    parse_hhmm(config.day_rollover_time)
    for item in config.reminder_times:
        parse_hhmm(item)
    ZoneInfo(config.timezone)
    return config


def read_json_file(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ReminderError(f"Required file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ReminderError(f"JSON file is invalid: {path}") from exc


@dataclass(frozen=True)
class WeixinAccount:
    account_id: str
    base_url: str
    token: str
    user_id: str | None
    sync_cursor_path: Path
    context_token_path: Path
    plugin_package_path: Path


def load_weixin_account(config: ReminderConfig) -> WeixinAccount:
    if not config.account_id:
        raise ReminderError(
            "No account_id configured, and no single account could be auto-detected."
        )

    account_dir = config.openclaw_state_dir / "openclaw-weixin" / "accounts"
    account_path = account_dir / f"{config.account_id}.json"
    payload = read_json_file(account_path)

    token = str(payload.get("token") or "").strip()
    if not token:
        raise ReminderError(f"Weixin account token is missing: {account_path}")

    base_url = str(payload.get("baseUrl") or "https://ilinkai.weixin.qq.com").strip()
    user_id = str(payload.get("userId") or "").strip() or None
    plugin_package_path = (
        config.openclaw_state_dir
        / "extensions"
        / "openclaw-weixin"
        / "package.json"
    )
    return WeixinAccount(
        account_id=config.account_id,
        base_url=base_url,
        token=token,
        user_id=user_id,
        sync_cursor_path=account_dir / f"{config.account_id}.sync.json",
        context_token_path=account_dir / f"{config.account_id}.context-tokens.json",
        plugin_package_path=plugin_package_path,
    )


def load_context_tokens_from_disk(account: WeixinAccount) -> dict[str, str]:
    if not account.context_token_path.exists():
        return {}
    payload = read_json_file(account.context_token_path)
    return {
        str(user_id): str(token)
        for user_id, token in payload.items()
        if isinstance(user_id, str) and isinstance(token, str) and token
    }


class WeixinApiClient:
    def __init__(self, account: WeixinAccount):
        self.account = account
        self.session = requests.Session()
        self.app_id = "bot"
        self.channel_version = "0.0.0"
        if account.plugin_package_path.exists():
            try:
                payload = read_json_file(account.plugin_package_path)
            except ReminderError:
                payload = {}
            self.app_id = str(payload.get("ilink_appid") or "bot")
            self.channel_version = str(payload.get("version") or "0.0.0")
        self.client_version = build_client_version(self.channel_version)

    def _headers(self, body: str) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "AuthorizationType": "ilink_bot_token",
            "Content-Length": str(len(body.encode("utf-8"))),
            "X-WECHAT-UIN": random_wechat_uin(),
            "iLink-App-Id": self.app_id,
            "iLink-App-ClientVersion": str(self.client_version),
        }
        if self.account.token:
            headers["Authorization"] = f"Bearer {self.account.token}"
        return headers

    def _post(
        self,
        endpoint: str,
        payload: dict[str, Any],
        *,
        timeout_seconds: int,
    ) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False)
        response = self.session.post(
            self.account.base_url.rstrip("/") + "/" + endpoint.lstrip("/"),
            data=body.encode("utf-8"),
            headers=self._headers(body),
            timeout=timeout_seconds,
        )
        response.raise_for_status()
        return response.json()

    def get_updates(self, sync_buf: str, *, timeout_seconds: int) -> dict[str, Any]:
        payload = {
            "get_updates_buf": sync_buf,
            "base_info": {"channel_version": self.channel_version},
        }
        try:
            return self._post(
                "ilink/bot/getupdates",
                payload,
                timeout_seconds=max(1, timeout_seconds),
            )
        except requests.ReadTimeout:
            return {
                "ret": 0,
                "msgs": [],
                "get_updates_buf": sync_buf,
            }

    def send_text(
        self,
        *,
        to_user_id: str,
        text: str,
        context_token: str | None,
        timeout_seconds: int = 15,
    ) -> str:
        client_id = (
            "study-reminder-"
            + datetime.now().strftime("%Y%m%d%H%M%S")
            + "-"
            + f"{random.randrange(0, 1_000_000):06d}"
        )
        payload = {
            "msg": {
                "from_user_id": "",
                "to_user_id": to_user_id,
                "client_id": client_id,
                "message_type": 2,
                "message_state": 2,
                "item_list": [{"type": 1, "text_item": {"text": text}}],
            },
            "base_info": {"channel_version": self.channel_version},
        }
        if context_token:
            payload["msg"]["context_token"] = context_token
        self._post("ilink/bot/sendmessage", payload, timeout_seconds=timeout_seconds)
        return client_id


class ReminderApp:
    def __init__(self, config: ReminderConfig):
        self.config = config
        self.changed = False
        self.account = load_weixin_account(config)
        self.client = WeixinApiClient(self.account)
        self.tz = ZoneInfo(config.timezone)
        self.rollover_time = parse_hhmm(config.day_rollover_time)
        self.reminder_slot_times = [parse_hhmm(item) for item in config.reminder_times]
        self.reminder_slot_map = {
            config.reminder_times[index]: self.reminder_slot_times[index]
            for index in range(len(config.reminder_times))
        }
        self.tasks = load_album_tasks(config.album_csv_path)
        self.state = ReminderState.load(config.state_path)
        self.mistakes_rows = load_mistakes_rows(config.mistakes_csv_path)
        self.completed_keys = build_completed_task_keys(self.mistakes_rows)
        self.qr_dir = BASE_DIR / ".study_reminder_cache" / "qr"
        if not self.state.weixin_sync_buf and config.bootstrap_sync_cursor_from_openclaw:
            self.state.weixin_sync_buf = self._load_openclaw_sync_cursor()
            if self.state.weixin_sync_buf:
                self.changed = True
        disk_context_tokens = load_context_tokens_from_disk(self.account)
        if any(
            self.state.context_tokens.get(user_id) != token
            for user_id, token in disk_context_tokens.items()
        ):
            self.state.context_tokens.update(disk_context_tokens)
            self.changed = True

    def mark_changed(self) -> None:
        self.changed = True

    def save_if_needed(self) -> None:
        if not self.changed:
            return
        self.state.save(self.config.state_path)
        self.changed = False

    def reload_mistakes(self) -> None:
        self.mistakes_rows = load_mistakes_rows(self.config.mistakes_csv_path)
        self.completed_keys = build_completed_task_keys(self.mistakes_rows)

    def _load_openclaw_sync_cursor(self) -> str:
        if not self.account.sync_cursor_path.exists():
            return ""
        payload = read_json_file(self.account.sync_cursor_path)
        return str(payload.get("get_updates_buf") or "")

    def now(self) -> datetime:
        return datetime.now(self.tz)

    def study_day_for(self, when: datetime | None = None) -> date:
        current = when or self.now()
        rollover_anchor = datetime.combine(current.date(), self.rollover_time, self.tz)
        if current < rollover_anchor:
            return current.date() - timedelta(days=1)
        return current.date()

    def slot_datetime(self, study_day: date, slot_name: str) -> datetime:
        slot_time = self.reminder_slot_map[slot_name]
        return datetime.combine(study_day, slot_time, self.tz)

    def ensure_schedule(self, *, now: datetime | None = None) -> None:
        current = now or self.now()
        study_day = self.study_day_for(current)
        day_key = study_day.isoformat()

        pending = [
            index
            for index in self.state.active_task_indices
            if self.task_key(index) not in self.completed_keys
        ]
        if self.state.active_study_day != day_key:
            pending = self._fill_pending_tasks(pending)
            self.state.active_study_day = day_key
            self.state.active_task_indices = pending
            self.state.reply_queue = [
                index
                for index in self.state.reply_queue
                if index in pending and self.task_key(index) not in self.completed_keys
            ]
            self.mark_changed()
        else:
            filtered_queue = [
                index
                for index in self.state.reply_queue
                if index in pending and self.task_key(index) not in self.completed_keys
            ]
            if filtered_queue != self.state.reply_queue:
                self.state.reply_queue = filtered_queue
                self.mark_changed()
            if pending != self.state.active_task_indices:
                self.state.active_task_indices = pending
                self.mark_changed()

        self.state.cleanup_history(study_day)

    def _fill_pending_tasks(self, pending: list[int]) -> list[int]:
        result = list(pending)
        for task in self.tasks:
            if len(result) >= 2:
                break
            if task.index in result:
                continue
            if self.task_key(task.index) in self.completed_keys:
                continue
            result.append(task.index)
        return result[:2]

    def task_key(self, task_index: int) -> tuple[str, str]:
        task = self.tasks[task_index]
        return (task.row_date.isoformat(), task.url)

    def current_active_tasks(self) -> list[AlbumTask]:
        return [self.tasks[index] for index in self.state.active_task_indices]

    def incomplete_active_indices(self) -> list[int]:
        return [
            index
            for index in self.state.active_task_indices
            if self.task_key(index) not in self.completed_keys
        ]

    def reminder_targets_for_slot(self, slot_name: str) -> list[int]:
        incomplete = self.incomplete_active_indices()
        if slot_name == self.config.reminder_times[-1]:
            return incomplete
        return incomplete[:1]

    def send_due_reminders(self, *, now: datetime | None = None) -> None:
        if not self.config.target_user_id:
            return

        current = now or self.now()
        study_day = self.study_day_for(current)
        day_key = study_day.isoformat()
        grace = timedelta(minutes=self.config.slot_grace_minutes)
        sent_for_day = self.state.sent_slots.setdefault(day_key, {})
        closed_for_day = set(self.state.closed_slots.setdefault(day_key, []))

        for slot_name in self.config.reminder_times:
            if slot_name in closed_for_day:
                continue
            due_at = self.slot_datetime(study_day, slot_name)
            if current < due_at:
                continue

            required = self.reminder_targets_for_slot(slot_name)
            already_sent = sent_for_day.setdefault(slot_name, [])
            missing = [index for index in required if index not in already_sent]

            if current > due_at + grace:
                closed_for_day.add(slot_name)
                self.mark_changed()
                continue

            if not required:
                closed_for_day.add(slot_name)
                self.mark_changed()
                continue

            if not missing:
                closed_for_day.add(slot_name)
                self.mark_changed()
                continue

            total = len(required)
            for position, task_index in enumerate(required, start=1):
                if task_index not in missing:
                    continue
                self.send_task_reminder(
                    task_index,
                    slot_name=slot_name,
                    position=position,
                    total=total,
                )
                already_sent.append(task_index)
                self.queue_task_for_reply(task_index)
                self.mark_changed()

            if all(index in already_sent for index in required):
                closed_for_day.add(slot_name)
                self.mark_changed()

        self.state.closed_slots[day_key] = sorted(closed_for_day)

    def queue_task_for_reply(self, task_index: int) -> None:
        if task_index in self.state.reply_queue:
            self.state.reply_queue = [
                value for value in self.state.reply_queue if value != task_index
            ]
        self.state.reply_queue.append(task_index)

    def task_message_intro(self, task_index: int, *, position: int, total: int) -> str:
        task = self.tasks[task_index]
        if total > 1:
            title = f"学习提醒（{position}/{total}）"
        else:
            title = "学习提醒"
        return "\n".join(
            [
                title,
                f"时间：{task.row_date.isoformat()}",
                "二维码下一条发送，可直接扫码打开",
            ]
        )

    def resolve_openclaw_executable(self) -> Path:
        candidates: list[Path] = []
        if self.config.openclaw_bin:
            candidates.append(Path(self.config.openclaw_bin).expanduser())

        which_path = shutil.which("openclaw")
        if which_path:
            candidates.append(Path(which_path))

        home = Path.home()
        candidates.append(home / ".local" / "bin" / "openclaw")
        candidates.extend(
            sorted(
                (home / ".nvm" / "versions" / "node").glob("*/bin/openclaw"),
                reverse=True,
            )
        )

        seen: set[str] = set()
        for candidate in candidates:
            key = str(candidate)
            if key in seen:
                continue
            seen.add(key)
            if candidate.exists():
                return candidate

        raise ReminderError(
            "Could not find the openclaw executable. "
            "Set 'openclaw_bin' in study_reminder.config.json."
        )

    def generate_qr_image(self, task_index: int) -> Path:
        import segno

        task = self.tasks[task_index]
        qr_payload = task.url
        digest = hashlib.sha1(qr_payload.encode("utf-8")).hexdigest()[:12]
        filename = f"{task.row_date.isoformat()}-{task_index + 1:03d}-{digest}.png"
        output_path = self.qr_dir / filename
        if output_path.exists():
            return output_path

        self.qr_dir.mkdir(parents=True, exist_ok=True)
        qr = segno.make(qr_payload, error="m")
        qr.save(output_path, kind="png", scale=10, border=3, dark="black", light="white")
        return output_path

    def send_qr_image(self, task_index: int) -> str:
        qr_path = self.generate_qr_image(task_index).resolve()
        openclaw_bin = self.resolve_openclaw_executable()
        node_bin = (openclaw_bin.parent / "node").resolve()
        if not node_bin.exists():
            raise ReminderError(
                f"Could not find node next to openclaw: {node_bin}"
            )

        completed = subprocess.run(
            [
                str(node_bin),
                str(openclaw_bin),
                "message",
                "send",
                "--channel",
                "openclaw-weixin",
                "--account",
                self.account.account_id,
                "-t",
                self.config.target_user_id or "",
                "--media",
                str(qr_path),
                "-m",
                "扫码打开原文",
                "--json",
            ],
            capture_output=True,
            check=False,
        )
        stdout = decode_windows_output(completed.stdout or b"").strip()
        stderr = decode_windows_output(completed.stderr or b"").strip()
        if completed.returncode != 0:
            details = stderr or stdout or f"exit code {completed.returncode}"
            raise ReminderError(f"Failed to send QR image via OpenClaw: {details}")

        try:
            payload = json.loads(stdout) if stdout else {}
        except json.JSONDecodeError:
            payload = {}
        message_id = str(payload.get("messageId") or payload.get("message_id") or "")
        return message_id or qr_path.name

    def send_task_reminder(
        self,
        task_index: int,
        *,
        slot_name: str,
        position: int,
        total: int,
    ) -> None:
        context_token = self.state.context_tokens.get(self.config.target_user_id or "")
        intro_body = self.task_message_intro(task_index, position=position, total=total)
        intro_message_id = self.client.send_text(
            to_user_id=self.config.target_user_id or "",
            text=intro_body,
            context_token=context_token,
        )
        qr_message_id = self.send_qr_image(task_index)
        log(
            f"Reminder sent slot={slot_name} task={task_index + 1} "
            f"message_ids=[{intro_message_id},{qr_message_id}] "
            f"date={self.tasks[task_index].row_date.isoformat()}"
        )

    def send_result_text(self, text: str) -> None:
        if not self.config.target_user_id:
            return
        context_token = self.state.context_tokens.get(self.config.target_user_id or "")
        try:
            self.client.send_text(
                to_user_id=self.config.target_user_id,
                text=text,
                context_token=context_token,
            )
        except Exception as exc:
            log(
                f"Failed to send result message to target user: {exc}. "
                f"text='{normalize_text_preview(text)}'"
            )

    def choose_task_for_completion(self) -> int | None:
        incomplete = set(self.incomplete_active_indices())
        for task_index in self.state.reply_queue:
            if task_index in incomplete:
                return task_index
        for task_index in self.state.active_task_indices:
            if task_index in incomplete:
                return task_index
        return None

    def handle_completion_reply(
        self,
        *,
        task_index: int,
        figure_wrong: str,
        analogy_wrong: str | None,
        message_text: str,
    ) -> None:
        task = self.tasks[task_index]
        self.mistakes_rows = upsert_mistake_row(
            self.mistakes_rows,
            task,
            figure_wrong=figure_wrong,
            analogy_wrong=analogy_wrong,
        )
        write_mistakes_rows(self.config.mistakes_csv_path, self.mistakes_rows)
        self.reload_mistakes()
        self.state.reply_queue = [
            index for index in self.state.reply_queue if index != task_index
        ]
        self.state.pending_windows_sync = True
        self.state.last_windows_sync_error = None
        self.mark_changed()
        log(
            f"Completion recorded task={task_index + 1} date={task.row_date.isoformat()} "
            f"figure_wrong='{figure_wrong}' text='{normalize_text_preview(message_text)}'"
        )
        self.send_result_text("anki:成功写入错题")

    def poll_updates(self, *, timeout_seconds: int, print_messages: bool = False) -> int:
        response = self.client.get_updates(
            self.state.weixin_sync_buf,
            timeout_seconds=max(1, timeout_seconds),
        )
        ret = int(response.get("ret", 0) or 0)
        errcode = int(response.get("errcode", 0) or 0)
        if ret != 0 or errcode != 0:
            errmsg = response.get("errmsg") or "unknown error"
            raise ReminderError(f"Weixin getupdates failed: ret={ret} errcode={errcode} {errmsg}")

        next_buf = str(response.get("get_updates_buf") or "")
        if next_buf and next_buf != self.state.weixin_sync_buf:
            self.state.weixin_sync_buf = next_buf
            self.mark_changed()

        handled = 0
        for message in response.get("msgs") or []:
            handled += 1
            self.process_inbound_message(message, print_messages=print_messages)
        return handled

    def process_inbound_message(
        self,
        message: dict[str, Any],
        *,
        print_messages: bool = False,
    ) -> None:
        message_id = str(message.get("message_id") or fingerprint_message(message))
        if message_id in self.state.processed_message_ids:
            return
        self.state.remember_processed_message(message_id)
        self.mark_changed()

        from_user_id = str(message.get("from_user_id") or "")
        text = extract_message_text(message)
        context_token = str(message.get("context_token") or "") or None
        create_time_ms = message.get("create_time_ms")
        self.state.update_known_peer(
            from_user_id,
            text=text,
            create_time_ms=create_time_ms,
            context_token=context_token,
        )
        self.mark_changed()

        if print_messages:
            timestamp = (
                datetime.fromtimestamp(create_time_ms / 1000, self.tz).isoformat()
                if create_time_ms
                else self.now().isoformat()
            )
            log(
                f"[INBOUND] from={redact_identifier(from_user_id) or '?'} at={timestamp} "
                f"text='{normalize_text_preview(text)}'"
            )

        if not self.config.target_user_id or from_user_id != self.config.target_user_id:
            return
        if int(message.get("message_type", 1) or 1) != 1:
            return
        if not text.strip():
            return

        try:
            figure_parsed = parse_figure_reply(text)
            analogy_parsed = parse_module_reply(text, ANALOGY_MODULE_PATTERN)
        except ReminderError as exc:
            log(
                f"Ignored invalid completion reply from target user: {exc}. "
                f"text='{normalize_text_preview(text)}'"
            )
            return
        if figure_parsed is None:
            if self.state.reply_queue or self.incomplete_active_indices():
                log(
                    "Ignored non-completion reply from target user. "
                    f"text='{normalize_text_preview(text)}'"
                )
            return

        task_index = self.choose_task_for_completion()
        if task_index is None:
            log(
                "Received a figure reply, but there is no pending active task to mark complete."
            )
            return

        figure_numbers, normalized_figure = figure_parsed
        _ = figure_numbers
        normalized_analogy = None
        if analogy_parsed is not None:
            _, normalized_analogy = analogy_parsed

        self.handle_completion_reply(
            task_index=task_index,
            figure_wrong=normalized_figure,
            analogy_wrong=normalized_analogy,
            message_text=text,
        )

    def should_retry_windows_sync(self, *, now: datetime | None = None) -> bool:
        if not self.state.pending_windows_sync:
            return False
        current = now or self.now()
        last_attempt = parse_iso_datetime(self.state.last_windows_sync_attempt_at)
        if last_attempt is None:
            return True
        if last_attempt.tzinfo is None:
            last_attempt = last_attempt.replace(tzinfo=self.tz)
        return (current - last_attempt) >= timedelta(
            seconds=self.config.windows_sync_retry_seconds
        )

    def run_windows_sync(self) -> None:
        self.state.last_windows_sync_attempt_at = format_iso(self.now())
        self.mark_changed()
        windows_workdir = resolve_windows_workdir(self.config.windows_workdir)

        command = "\n".join(
            [
                "$ErrorActionPreference = 'Stop'",
                "$ProgressPreference = 'SilentlyContinue'",
                "$preferredAnkiPath = "
                + powershell_single_quote(self.config.anki_executable_path),
                "$ankiConnectUrl = "
                + powershell_single_quote(self.config.anki_connect_url),
                "$ankiStartTimeoutSeconds = "
                + str(max(1, self.config.anki_start_timeout_seconds)),
                "$closeAnkiAfterSync = "
                + ("$true" if self.config.close_anki_after_sync else "$false"),
                "function Resolve-AnkiExecutablePath {",
                "  param([string]$PreferredPath)",
                "  $candidates = @()",
                "  if (-not [string]::IsNullOrWhiteSpace($PreferredPath)) {",
                "    $candidates += $PreferredPath",
                "  }",
                "  $localAppData = [Environment]::GetFolderPath('LocalApplicationData')",
                "  $programFiles = [Environment]::GetFolderPath('ProgramFiles')",
                "  $programFilesX86 = [Environment]::GetEnvironmentVariable('ProgramFiles(x86)')",
                "  foreach ($candidate in @(",
                "    (Join-Path $localAppData 'Programs\\Anki\\anki.exe'),",
                "    (Join-Path $localAppData 'AnkiProgramFiles\\anki.exe'),",
                "    (Join-Path $programFiles 'Anki\\anki.exe'),",
                "    (Join-Path $programFilesX86 'Anki\\anki.exe')",
                "  )) {",
                "    if (-not [string]::IsNullOrWhiteSpace($candidate)) {",
                "      $candidates += $candidate",
                "    }",
                "  }",
                "  foreach ($candidate in ($candidates | Select-Object -Unique)) {",
                "    if (Test-Path $candidate) {",
                "      return $candidate",
                "    }",
                "  }",
                "  throw 'Anki executable not found. Set anki_executable_path in study_reminder.config.json.'",
                "}",
                "$ankiPath = Resolve-AnkiExecutablePath -PreferredPath $preferredAnkiPath",
                "$ankiExecutableDir = Split-Path -Parent $ankiPath",
                "$ankiRelatedRoots = @(",
                "  $ankiExecutableDir,",
                "  (Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'AnkiProgramFiles')",
                ") | Where-Object { $_ -and (Test-Path $_) }",
                "function Test-AnkiConnectReady {",
                "  param([string]$Url)",
                "  try {",
                "    $response = Invoke-AnkiConnectAction -Url $Url -Action 'version'",
                "    return ($null -eq $response.error)",
                "  } catch {",
                "    return $false",
                "  }",
                "}",
                "function Invoke-AnkiConnectAction {",
                "  param(",
                "    [string]$Url,",
                "    [string]$Action",
                "  )",
                "  $body = @{ action = $Action; version = 5 } | ConvertTo-Json -Compress",
                "  $response = Invoke-RestMethod -Uri $Url -Method Post -Body $body -ContentType 'application/json' -TimeoutSec 30",
                "  if ($null -ne $response.error) {",
                "    throw \"AnkiConnect action '$Action' failed: $($response.error)\"",
                "  }",
                "  return $response",
                "}",
                "function Get-AnkiProcesses {",
                "  return @(Get-CimInstance Win32_Process | Where-Object {",
                "    $exePath = $_.ExecutablePath",
                "    if ([string]::IsNullOrWhiteSpace($exePath)) {",
                "      return $false",
                "    }",
                "    foreach ($root in $ankiRelatedRoots) {",
                "      if ($exePath.StartsWith($root, [System.StringComparison]::OrdinalIgnoreCase)) {",
                "        return $true",
                "      }",
                "    }",
                "    return $false",
                "  })",
                "}",
                "function Get-AnkiGuiProcesses {",
                "  $result = @()",
                "  foreach ($proc in (Get-AnkiProcesses)) {",
                "    try {",
                "      $guiProc = Get-Process -Id $proc.ProcessId -ErrorAction SilentlyContinue",
                "      if ($guiProc -and $guiProc.MainWindowHandle -ne 0) {",
                "        $result += $guiProc",
                "      }",
                "    } catch {",
                "    }",
                "  }",
                "  return @($result)",
                "}",
                "$ankiProcesses = Get-AnkiProcesses",
                "if ($ankiProcesses.Count -eq 0) {",
                "  Start-Process -FilePath $ankiPath | Out-Null",
                "}",
                "$deadline = (Get-Date).AddSeconds($ankiStartTimeoutSeconds)",
                "while ((Get-Date) -lt $deadline) {",
                "  if (Test-AnkiConnectReady -Url $ankiConnectUrl) {",
                "    break",
                "  }",
                "  Start-Sleep -Seconds 1",
                "}",
                "if (-not (Test-AnkiConnectReady -Url $ankiConnectUrl)) {",
                "  throw \"AnkiConnect did not become ready in time: $ankiConnectUrl\"",
                "}",
                "  Set-Location "
                + powershell_single_quote(windows_workdir),
                "  $global:LASTEXITCODE = 0",
                "  " + self.config.windows_sync_command,
                "  if ($LASTEXITCODE -ne 0) {",
                "    throw \"Windows sync command failed with exit code $LASTEXITCODE.\"",
                "  }",
                "$null = Invoke-AnkiConnectAction -Url $ankiConnectUrl -Action 'sync'",
                "if ($closeAnkiAfterSync) {",
                "  $guiProcesses = Get-AnkiGuiProcesses",
                "  if ($guiProcesses.Count -gt 0) {",
                "    foreach ($proc in $guiProcesses) {",
                "      try {",
                "        if (-not $proc.HasExited) {",
                "          $null = $proc.CloseMainWindow()",
                "        }",
                "      } catch {",
                "      }",
                "    }",
                "    $closeDeadline = (Get-Date).AddSeconds(30)",
                "    while ((Get-Date) -lt $closeDeadline) {",
                "      $remaining = Get-AnkiProcesses",
                "      if ($remaining.Count -eq 0) {",
                "        break",
                "      }",
                "      if (-not (Test-AnkiConnectReady -Url $ankiConnectUrl)) {",
                "        break",
                "      }",
                "      Start-Sleep -Seconds 1",
                "    }",
                "  }",
                "  $remaining = Get-AnkiProcesses",
                "  if ($remaining.Count -gt 0) {",
                "    foreach ($proc in $remaining) {",
                "      try {",
                "        taskkill.exe /PID $proc.ProcessId /T /F | Out-Null",
                "      } catch {",
                "      }",
                "    }",
                "  }",
                "}",
            ]
        )
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", command],
            capture_output=True,
            check=False,
        )
        stdout = decode_windows_output(completed.stdout or b"").strip()
        stderr = decode_windows_output(completed.stderr or b"").strip()

        if completed.returncode != 0:
            details = stderr or stdout or f"exit code {completed.returncode}"
            self.state.last_windows_sync_error = details
            self.state.pending_windows_sync = True
            self.mark_changed()
            raise ReminderError(f"Windows sync failed: {details}")

        self.state.pending_windows_sync = False
        self.state.last_windows_sync_at = format_iso(self.now())
        self.state.last_windows_sync_error = None
        self.mark_changed()
        log("Windows import + explicit AnkiConnect sync finished successfully.")
        self.send_result_text("anki:成功同步到anki")

    def maybe_retry_windows_sync(self) -> None:
        if not self.should_retry_windows_sync():
            return
        try:
            self.run_windows_sync()
        except ReminderError as exc:
            log(str(exc))

    def next_future_slot(self, *, now: datetime | None = None) -> datetime | None:
        current = now or self.now()
        study_day = self.study_day_for(current)
        candidates: list[datetime] = []
        for offset in (0, 1):
            candidate_day = study_day + timedelta(days=offset)
            for slot_name in self.config.reminder_times:
                due_at = self.slot_datetime(candidate_day, slot_name)
                if due_at > current:
                    candidates.append(due_at)
        return min(candidates) if candidates else None

    def has_due_open_slot(self, *, now: datetime | None = None) -> bool:
        current = now or self.now()
        study_day = self.study_day_for(current)
        day_key = study_day.isoformat()
        grace = timedelta(minutes=self.config.slot_grace_minutes)
        closed = set(self.state.closed_slots.get(day_key, []))
        for slot_name in self.config.reminder_times:
            if slot_name in closed:
                continue
            due_at = self.slot_datetime(study_day, slot_name)
            if due_at <= current <= due_at + grace:
                return True
        return False

    def status_lines(self) -> list[str]:
        self.reload_mistakes()
        self.ensure_schedule()

        study_day = self.study_day_for()
        lines = [
            f"study_day={study_day.isoformat()}",
            f"account_id={redact_identifier(self.account.account_id)}",
            f"account_user_id={redact_identifier(self.account.user_id)}",
            f"target_user_id={redact_identifier(self.config.target_user_id)}",
            f"pending_windows_sync={'yes' if self.state.pending_windows_sync else 'no'}",
            f"known_peer_count={len(self.state.known_peers)}",
        ]
        active = self.current_active_tasks()
        if not active:
            lines.append("active_tasks=none")
        else:
            for order, task in enumerate(active, start=1):
                completed = "done" if task.key in self.completed_keys else "pending"
                lines.append(
                    f"active_task_{order}={completed} {task.row_date.isoformat()} {task.url}"
                )
        for slot_name in self.config.reminder_times:
            due_at = self.slot_datetime(study_day, slot_name).isoformat()
            sent = self.state.sent_slots.get(study_day.isoformat(), {}).get(slot_name, [])
            lines.append(f"slot_{slot_name}={due_at} sent={sent}")
        if self.state.last_windows_sync_error:
            lines.append(f"last_windows_sync_error={self.state.last_windows_sync_error}")
        return lines

    def print_known_peers(self) -> None:
        merged = dict(self.state.known_peers)
        for user_id, token in load_context_tokens_from_disk(self.account).items():
            merged.setdefault(
                user_id,
                {
                    "last_seen_at": "",
                    "last_text": "",
                    "context_token_present": "yes" if token else "no",
                },
            )

        if not merged:
            print("No known peers yet.")
            return

        for user_id in sorted(merged):
            payload = merged[user_id]
            role = "account_self" if user_id == (self.account.user_id or "") else "peer"
            print(
                "\n".join(
                    [
                        f"user_id: {user_id}",
                        f"role: {role}",
                        f"last_seen_at: {payload.get('last_seen_at', '')}",
                        f"last_text: {payload.get('last_text', '')}",
                        f"context_token_present: {payload.get('context_token_present', 'no')}",
                        "",
                    ]
                ).rstrip()
            )


def run_doctor(app: ReminderApp) -> int:
    app.ensure_schedule()
    try:
        effective_windows_workdir = resolve_windows_workdir(app.config.windows_workdir)
    except ReminderError as exc:
        effective_windows_workdir = f"<unresolved: {exc}>"
    lines = [
        f"album_csv_path: {app.config.album_csv_path}",
        f"mistakes_csv_path: {app.config.mistakes_csv_path}",
        f"state_path: {app.config.state_path}",
        f"openclaw_state_dir: {app.config.openclaw_state_dir}",
        f"account_id: {redact_identifier(app.account.account_id)}",
        f"account_user_id: {redact_identifier(app.account.user_id)}",
        f"base_url: {app.account.base_url}",
        f"target_user_id: {redact_identifier(app.config.target_user_id)}",
        f"target_context_token_present: {'yes' if app.state.context_tokens.get(app.config.target_user_id or '') else 'no'}",
        f"task_count: {len(app.tasks)}",
        f"mistake_row_count: {len(app.mistakes_rows)}",
        f"active_task_count: {len(app.current_active_tasks())}",
        f"windows_workdir: {effective_windows_workdir}",
        f"windows_sync_command: {app.config.windows_sync_command}",
        f"anki_executable_path: {app.config.anki_executable_path or '<auto-detect>'}",
        f"anki_connect_url: {app.config.anki_connect_url}",
        f"anki_start_timeout_seconds: {app.config.anki_start_timeout_seconds}",
        f"close_anki_after_sync: {'yes' if app.config.close_anki_after_sync else 'no'}",
        f"next_future_slot: {(app.next_future_slot() or '').isoformat() if app.next_future_slot() else ''}",
    ]
    print("\n".join(lines))
    app.save_if_needed()
    return 0


def run_status(app: ReminderApp) -> int:
    print("\n".join(app.status_lines()))
    app.save_if_needed()
    return 0


def run_peers(app: ReminderApp) -> int:
    app.print_known_peers()
    app.save_if_needed()
    return 0


def run_listen(app: ReminderApp, *, seconds: int) -> int:
    deadline = time.time() + seconds
    log(f"Listening for inbound Weixin messages for {seconds} seconds...")
    while time.time() < deadline:
        timeout = min(app.config.weixin_timeout_seconds, max(1, int(deadline - time.time())))
        try:
            handled = app.poll_updates(timeout_seconds=timeout, print_messages=True)
            if handled == 0:
                continue
            app.save_if_needed()
        except KeyboardInterrupt:
            break
        except Exception as exc:
            log(f"Listen loop error: {exc}")
            time.sleep(2)
    app.save_if_needed()
    return 0


def run_send_now(app: ReminderApp, *, slot_name: str | None) -> int:
    app.reload_mistakes()
    app.ensure_schedule()
    if not app.config.target_user_id:
        raise ReminderError("send-now requires target_user_id in the config.")

    selected_slot = slot_name or app.config.reminder_times[-1]
    if selected_slot not in app.config.reminder_times:
        raise ReminderError(f"Unknown slot '{selected_slot}'.")

    required = app.reminder_targets_for_slot(selected_slot)
    if not required:
        print("No pending tasks for the selected slot.")
        return 0

    total = len(required)
    for position, task_index in enumerate(required, start=1):
        app.send_task_reminder(
            task_index,
            slot_name=selected_slot,
            position=position,
            total=total,
        )
    app.save_if_needed()
    return 0


def run_daemon(app: ReminderApp) -> int:
    log(
        f"Reminder daemon started. account_id={redact_identifier(app.account.account_id)} "
        f"target_user_id={redact_identifier(app.config.target_user_id)}"
    )
    while True:
        try:
            app.reload_mistakes()
            app.ensure_schedule()
            app.maybe_retry_windows_sync()

            next_slot = app.next_future_slot()
            now = app.now()
            max_timeout = app.config.weixin_timeout_seconds
            if app.has_due_open_slot(now=now):
                max_timeout = 1
            if next_slot is not None:
                delta_seconds = max(1, int((next_slot - now).total_seconds()))
                max_timeout = min(max_timeout, delta_seconds)

            app.poll_updates(timeout_seconds=max_timeout)
            app.reload_mistakes()
            app.ensure_schedule()
            app.send_due_reminders()
            app.maybe_retry_windows_sync()
            app.save_if_needed()
        except KeyboardInterrupt:
            log("Reminder daemon stopped.")
            app.save_if_needed()
            return 0
        except Exception as exc:
            log(f"Daemon loop error: {exc}")
            app.save_if_needed()
            time.sleep(max(2, app.config.poll_interval_seconds))


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the daily Weixin study reminder flow for album_links.csv."
    )
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
        help="Config JSON path. Default: study_reminder.config.json",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("doctor", help="Validate config, account files, and current schedule.")
    subparsers.add_parser("status", help="Print the current study-day state.")
    subparsers.add_parser("peers", help="Print known Weixin peer IDs seen by the script.")

    listen_parser = subparsers.add_parser(
        "listen",
        help="Long-poll inbound Weixin messages and print sender IDs for setup/debugging.",
    )
    listen_parser.add_argument(
        "--seconds",
        type=int,
        default=60,
        help="How long to listen. Default: 60 seconds.",
    )

    send_now_parser = subparsers.add_parser(
        "send-now",
        help="Send the currently pending reminder immediately for testing.",
    )
    send_now_parser.add_argument(
        "--slot",
        help="Slot name to emulate, e.g. 09:00 or 23:00. Default: last configured slot.",
    )

    subparsers.add_parser("run", help="Start the long-running reminder daemon.")
    return parser


def main() -> int:
    parser = build_arg_parser()
    args = parser.parse_args()
    config_path = Path(args.config).expanduser().resolve()
    config = load_config(config_path)
    app = ReminderApp(config)

    if args.command == "doctor":
        return run_doctor(app)
    if args.command == "status":
        return run_status(app)
    if args.command == "peers":
        return run_peers(app)
    if args.command == "listen":
        return run_listen(app, seconds=args.seconds)
    if args.command == "send-now":
        return run_send_now(app, slot_name=args.slot)
    if args.command == "run":
        return run_daemon(app)
    raise AssertionError(f"Unknown command: {args.command}")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ReminderError as exc:
        log(str(exc))
        raise SystemExit(1)
