# AGENTS.md

本目录是 [PagerMaid-Modify](https://github.com/TeamPGM/PagerMaid-Modify) 的插件集合。

PagerMaid-Modify 是一个基于 Telethon 的 Telegram UserBot（人形自走 bot），通过响应账号自身在其它客户端发出的命令来自动执行任务。本目录中的每个 `.py` 文件都是一个可直接放入 PagerMaid 插件目录（`pagermaid/plugins/`）运行的独立插件。

## 目录定位

- 本目录**不是** PagerMaid-Modify 主仓库，而是面向它的**第三方插件仓库**。
- 目录中没有 `pyproject.toml`、`requirements.txt`、测试套件或 lint 配置；插件以"单文件即用"方式存在，依赖在文件内通过 `pip_install` 按需安装。
- 网络受限时，访问 GitHub / Telegram / PyPI 资源请使用本地代理 `http://127.0.0.1:10808`（HTTP）。

## 技术栈与关键约定

- **语言**：Python 3，代码默认 UTF-8，文件首行习惯写 `# -*- coding: utf-8 -*-`。
- **框架**：Telethon（异步 Telegram MTProto 客户端）。
- **入口**：每个插件用 `@listener(...)` 装饰器注册命令或 hook，函数签名统一为 `async def fn(message: Message)`。
- **核心导入**（来自 pagermaid，不要自行替换）：
  - `from pagermaid.listener import listener` — 注册命令/hook
  - `from pagermaid.enums import Message` — 消息类型注解
  - `from pagermaid.services import sqlite` / `bot` — 持久化（键值存储）、bot client
  - `from pagermaid.utils import logs, alias_command, pip_install, safe_remove`
  - `from pagermaid.common.reload import reload_all` — 热重载插件
- **`@listener` 常用参数**：
  - `command="xxx"` — 命令名（用户输入 `,<command>` 或 `-<command>` 触发）
  - `description="..."` / `parameters="..."` — 帮助文本
  - `is_plugin=True` — 显式标记为插件命令
  - `outgoing=True` / `incoming=True` / `ignore_edited=True` — 触发方向
  - `groups_only=True` — 仅群组生效
  - `need_admin=True` — 需调用者为管理员
- **依赖管理**：第三方库在文件顶部用以下模式按需安装，不要依赖外部环境预装：
  ```python
  try:
      import httpx
  except ModuleNotFoundError:
      pip_install("httpx")
      import httpx
  ```
- **持久化**：用 `sqlite`（键值）存配置/状态，键名约定以插件名为前缀，如 `fy.to_lang`、`note.data`、`custom.openai.api_key`。不要引入额外的数据库文件。
- **消息交互**：编辑消息用 `await message.edit(text, parse_mode="html")`，HTML 转义用标准库 `html.escape`。长文本或自动删除常见自定义 `smart_edit` 之类的工具函数包装。
- **错误处理**：对 Telethon 抛出的 `ChatAdminRequiredError`、`MessageTooLongError`、`MessageNotModifiedError` 等做显式 `except`；批量/并发操作用 `asyncio` + `contextlib.suppress` 控制噪声。
- **异步**：全部 I/O（网络、Telethon、sqlite 调用）走 `async`/`await`，并发用 `asyncio.gather` 或 `asyncio.create_task`，注意限制并发度（参考 `PARALLEL_LIMIT`、`BATCH_SIZE` 等模块常量）。

## 插件清单（编写时请参考同类型插件的写法）

| 文件 | 命令 | 功能 |
|------|------|------|
| `aban.py` | `aban`,`sb`,`unsb`,`kick`,`ban`,`unban`,`mute`,`unmute`,`refresh`,`cache` | 跨群封禁/禁言管理，带群组缓存 |
| `atadmin.py` | `atadmin` | 一键 AT 群内管理员 |
| `autocaption.py` | (hook) | 自动给转发媒体加 caption |
| `dd.py` | `dd` | 回复目标消息后，按区间删除自己发送的消息 |
| `digest.py` | `digest` | 手动总结当前聊天消息/时间范围，附原消息引用 |
| `dme.py` | `dme` | 批量删除自己的消息 |
| `fy.py` | `fy` | 自动翻译（deep-translator） |
| `grptime.py` | `grptime` | 群组时间查询 |
| `lottery.py` | (hook) | 群内抽奖 |
| `msginfo.py` | `msginfo` | 查看消息/用户/群组信息 |
| `mtts.py` | `mtts` | 微软 Edge TTS 文本转语音 |
| `newspaper.py` | `newspaper` | 群聊复古报纸图片，含头条、金句、统计及每日定时出刊 |
| `note.py` | `note` | 笔记保存/读取 |
| `pgm_openai.py` | `openai` | OpenAI 兼容对话/绘图，带上下文 |
| `pmcaptcha.py` | `pmcaptcha` | 私聊入群验证 |
| `quote.py` | `q` | 本地绘制 Telegram 对话 Quote 贴纸（Pillow） |
| `sticker.py` | `s`,`pts`,`stp`,`getstickers` | 贴纸包管理 |
| `upload.py` | `upload` | 文件上传 |
| `yum.py` | `yum` | 插件包安装/管理 |

## 开发与验证

1. **环境**：本目录无可独立运行入口，需在一个可正常运行的 PagerMaid-Modify 实例中加载这些文件。可在本地搭一个 PagerMaid 测试号，把插件放入 `pagermaid/plugins/` 后用 `,-<command> help` 或直接调用验证。
2. **无 lint / typecheck / test 命令**：本目录未提供。改动后请手动起 PagerMaid 实例并触发对应命令，确认无 `traceback` 被写入日志。
3. **日志**：`from pagermaid.utils import logs`，用 `logs.error(...)` / `logs.info(...)` 输出，便于在 PagerMaid 日志中定位。
4. **网络**：如需联网获取资料或下载依赖，优先设置 `HTTP_PROXY=http://127.0.0.1:10808` / `HTTPS_PROXY=http://127.0.0.1:10808`。

## 提交与协作约定

- 新增插件：单文件即可，文件名即插件名；遵循上方导入与 `@listener` 约定。
- 修改已有插件：保持原有风格（中文 docstring、HTML 消息、`html.escape` 转义、`sqlite` 前缀键名）。
- 不要在本目录引入 `pyproject.toml`、`requirements.txt`、`__init__.py` 或测试框架，除非明确需要统一管理依赖。
- 不要提交 `pagermaid.session`、`*.session`、API 凭据或任何个人配置。
- 中文 commit message，简洁描述改动，例如 `feat(fy): 支持自定义目标语言` / `fix(aban): 修复跨群解析空指针`。
