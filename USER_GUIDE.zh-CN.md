# WeChat Anki Sync 使用说明

这份说明偏向“日常自己用”。默认把项目目录记作 `<repo-dir>`。

## 1. 它会一直运行吗

会，但前提是：

- 电脑开着
- WSL 没被手动关掉
- `tmux` 会话还在

常见情况：

- 关闭终端窗口：通常不影响
- 电脑重启：会停止，需要重新拉起
- 手动执行 `wsl --shutdown`：会停止
- 电脑睡眠：可能错过某些准点提醒，恢复后继续运行

## 2. 当前行为

- 每天最多安排 2 个任务
- 任务按 `album_links.csv` 的日期倒序推进
- 默认提醒时间是 `09:00`、`12:00`、`19:00`、`23:00`
- 微信里回复 `图推：...` / `错题：...` 后会写入 `mistakes.csv`
- 写入后会调用 Windows 侧增量同步到 Anki
- 导入完成后会额外执行一次 `AnkiConnect sync`

## 3. 首次准备

### 复制配置

```bash
cd <repo-dir>
cp ./study_reminder.config.sample.json ./study_reminder.config.json
```

### 准备错题 CSV

任选一种：

```bash
cp ./mistakes.sample.csv ./mistakes.csv
```

或者直接让脚本首次运行时自动创建。

### 配置重点

需要优先确认：

- `target_user_id`
- `windows_sync_command`
- `windows_workdir`
- `anki_executable_path`

其中：

- `account_id` 在只有一个 OpenClaw Weixin 账号时可以留空
- `openclaw_bin` 在 `openclaw` 已经在 PATH 中时可以留空
- `windows_workdir` 留空时会尝试自动换算当前 WSL 项目路径
- `anki_executable_path` 留空时会尝试从常见安装路径自动查找

## 4. 怎么找到 `target_user_id`

1. 先在目标微信私聊里给接入 OpenClaw 的那个账号发一条消息。
2. 在 WSL 里运行：

```bash
cd <repo-dir>
python3 ./wechat_study_reminder.py --config ./study_reminder.config.json listen --seconds 60
```

3. 再查看脚本记住的聊天对象：

```bash
python3 ./wechat_study_reminder.py --config ./study_reminder.config.json peers
```

把输出里 `role: peer` 的那个 `user_id` 填回 `target_user_id`。

## 5. 你怎么回复

支持这些写法：

- `1-2`
- `1 2 3 4 5`
- `0`
- `无`
- `图推：1-5`
- `图推 1-5`
- `图推1-4`
- `错题：2`
- `错题 1-5`

说明：

- `图推：1-5` 会写成 `figure_wrong=1 2 3 4 5`
- `图推：0` 或 `图推：无` 表示这次完成了，但没有图推错题
- 纯题号也可以，例如 `1-3`
- 如果消息里有 `类比：...`，会同时写入 `analogy_wrong`

## 6. 常用命令

进入项目目录：

```bash
cd <repo-dir>
```

检查配置和当前状态：

```bash
python3 ./wechat_study_reminder.py --config ./study_reminder.config.json doctor
python3 ./wechat_study_reminder.py --config ./study_reminder.config.json status
```

手动测试一次提醒：

```bash
python3 ./wechat_study_reminder.py --config ./study_reminder.config.json send-now --slot 23:00
```

直接运行守护进程：

```bash
python3 ./wechat_study_reminder.py --config ./study_reminder.config.json run
```

推荐启动脚本：

```bash
./start_study_reminder.sh
```

这个脚本是幂等的：

- 如果 `study-reminder` 已经在跑，它会直接退出
- 如果会话不存在，它会重新拉起

查看日志：

```bash
tail -f ./study_reminder.log
```

查看 `tmux` 会话：

```bash
tmux list-sessions
```

进入守护进程会话：

```bash
tmux attach -t study-reminder
```

退出 `tmux` 但不停止进程：

```text
按 Ctrl+b，再按 d
```

停止守护进程：

```bash
tmux kill-session -t study-reminder
```

## 7. Windows 侧启动

手动从 Windows 拉起一次：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start_study_reminder_windows.ps1
```

如果默认 WSL 发行版不是你要的，可以显式指定：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start_study_reminder_windows.ps1 -DistroName Ubuntu
```

也可以直接双击：

```text
start_study_reminder_windows.cmd
```

## 8. 开机自动启动

注册计划任务：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install_study_reminder_autostart.ps1
```

默认会注册：

- 任务名：`WeChatStudyReminder`
- 触发时机：Windows 登录时

## 9. 重要文件

- `study_reminder.config.json`：你的本地配置
- `wechat_study_reminder.py`：提醒脚本
- `mistakes.csv`：你的错题记录
- `study_reminder.state.json`：提醒状态
- `study_reminder.log`：运行日志

这些文件都不会提交到 Git。

## 10. 简单判断是否正常

满足下面几条，通常说明系统正常：

- `tmux list-sessions` 里能看到 `study-reminder`
- `status` 命令能看到当前待办任务
- 微信能收到提醒消息
- 回复后 `mistakes.csv` 会更新
