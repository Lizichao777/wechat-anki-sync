# WeChat Anki Sync

把微信公众号练习文章同步到 Anki，并提供一个基于 OpenClaw Weixin 的提醒式学习流程。

推荐的 GitHub 仓库名也是：

```text
wechat-anki-sync
```

## Overview

这个仓库包含三类能力：

- `wechat_to_anki.py`
  解析固定排版的微信公众号练习文章，并通过 AnkiConnect 直接同步到 Anki。
- `wechat_study_reminder.py`
  维护一个按天推进的微信学习提醒流程，回写错题 CSV，并触发 Windows 侧增量导入。
- `wechat_album_to_csv.py`
  从微信公众号专辑链接导出 `date,url` CSV。

## What Is Included

- 保留完整 `album_links.csv`
- 保留示例配置和示例错题数据
- 不提交真实配置、日志、运行状态、个人错题记录和本地依赖目录

## Quick Start

### 1. Install

最直接的方式：

```bash
python -m pip install -r requirements.txt
```

如果你希望把这个仓库当作标准 Python 项目安装：

```bash
python -m pip install -e .
```

开发环境：

```bash
python -m pip install -e .[dev]
```

### 2. Prepare Local Files

```bash
cp ./study_reminder.config.sample.json ./study_reminder.config.json
cp ./mistakes.sample.csv ./mistakes.csv
```

`mistakes.csv` 不是必须预先存在；提醒脚本首次运行时会自动创建空文件。

### 3. Configure Your Environment

`study_reminder.config.json` 中最常需要填写的是：

- `target_user_id`
- `windows_sync_command`
- `windows_workdir`
- `anki_executable_path`

这些字段在示例配置中默认留空或给出安全示例，不再带本机私有值。

## CLI Entry Points

如果你使用 `pip install -e .` 或 `pip install .`，会得到三个命令：

- `wechat-anki-sync`
- `wechat-anki-reminder`
- `wechat-anki-album-export`

它们分别对应：

- `wechat_to_anki.py`
- `wechat_study_reminder.py`
- `wechat_album_to_csv.py`

直接执行 Python 脚本的方式也仍然保留。

## Typical Usage

### Sync From CSV

```bash
python ./wechat_to_anki.py --csv-path ./mistakes.csv --build-mode incremental
```

或：

```bash
wechat-anki-sync --csv-path ./mistakes.csv --build-mode incremental
```

### Export an Album

```bash
python ./wechat_album_to_csv.py --album-url "https://mp.weixin.qq.com/mp/appmsgalbum?__biz=...&album_id=..." --output-csv ./album_links.csv
```

或：

```bash
wechat-anki-album-export --album-url "https://mp.weixin.qq.com/mp/appmsgalbum?__biz=...&album_id=..." --output-csv ./album_links.csv
```

### Run the Reminder Daemon

```bash
python ./wechat_study_reminder.py --config ./study_reminder.config.json run
```

或：

```bash
wechat-anki-reminder --config ./study_reminder.config.json run
```

辅助命令：

```bash
python ./wechat_study_reminder.py --config ./study_reminder.config.json doctor
python ./wechat_study_reminder.py --config ./study_reminder.config.json status
python ./wechat_study_reminder.py --config ./study_reminder.config.json peers
python ./wechat_study_reminder.py --config ./study_reminder.config.json listen --seconds 60
```

## Reply Format

微信回复支持这些形式：

- `图推：1-5`
- `图推 1 2 3`
- `错题：2`
- `1-3`
- `0`
- `无`

如果消息里还包含 `类比：...`，脚本会同时写入 `analogy_wrong`。

## Repository Layout

- `album_links.csv`
  公开保留的专辑日期/文章链接数据
- `mistakes.sample.csv`
  错题 CSV 示例
- `study_reminder.config.sample.json`
  提醒脚本示例配置
- `samples/`
  解析回归测试使用的 HTML 样本
- `tests/`
  不依赖外部服务的轻量测试
- `runtime_support.py`
  多个 CLI 脚本共用的运行时初始化逻辑

## Development

基础检查：

```bash
make check
make test
```

如果没有 `make`：

```bash
python3 -m py_compile anki_connect_client.py runtime_support.py wechat_album_to_csv.py wechat_study_reminder.py wechat_to_anki.py
python3 -m unittest discover -s tests -p 'test_*.py'
```

更多协作约定见 `CONTRIBUTING.md`。

## Data and Privacy

下面这些文件默认不会进入 Git：

- `study_reminder.config.json`
- `study_reminder.state.json`
- `mistakes.csv`
- `.build_state.json`
- `study_reminder.log`
- `.study_reminder_cache/`
- `vendor_py/`

## Platform Notes

当前工作流默认面向：

- WSL 中运行 Python 脚本
- Windows 中运行 Anki
- OpenClaw Weixin 已经可用

`start_study_reminder_windows.ps1` 已改成优先按脚本所在目录自动推导对应的 WSL 路径，而不是依赖写死的本机路径。

## Documentation

- `USER_GUIDE.zh-CN.md`：偏个人日常使用的中文说明
- `CONTRIBUTING.md`：开发和提交流程

## License

MIT. See `LICENSE`.
