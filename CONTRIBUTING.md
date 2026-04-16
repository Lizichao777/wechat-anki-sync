# Contributing

## Scope

This project is intentionally narrow:

- Parse fixed-layout WeChat exercise articles
- Sync selected questions into Anki via AnkiConnect
- Run a Weixin reminder loop for personal study workflows

Changes that expand scope should be justified in the issue or pull request.

## Local Setup

```bash
python -m pip install -r requirements.txt
```

Optional dev extras:

```bash
python -m pip install -e .[dev]
```

## Checks

Run the lightweight checks before opening a PR:

```bash
make check
make test
```

If `make` is not available:

```bash
python3 -m py_compile anki_connect_client.py runtime_support.py wechat_album_to_csv.py wechat_study_reminder.py wechat_to_anki.py
python3 -m unittest discover -s tests -p 'test_*.py'
```

## Style

- Keep behavior changes explicit and documented.
- Prefer small functions over ad-hoc inline branching.
- Preserve compatibility with direct script execution from the repo root.
- Avoid committing personal config, state, logs, or local datasets other than `album_links.csv`.

## Pull Requests

Include:

- What changed
- Why it changed
- How you verified it
- Any compatibility risks
