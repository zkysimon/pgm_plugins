# RustMaid 插件源

[手动挑选插件](#插件目录)，或在 [RustMaid](https://github.com/zkysimon/RustMaid) 中按包名安装。本仓库的 Python 插件使用 PagerMaid-Modify（Telethon）接口，通过 RustMaid 的兼容层运行；也可用于原版 PagerMaid-Modify。

## 安装与更新

在 Telegram 收藏夹发送以下命令，添加本仓库为备用源：

```text
-apt_source add https://raw.githubusercontent.com/zkysimon/rustmaid-plugins/main/
```

以笔记插件为例：

| 操作 | 命令 |
| --- | --- |
| 查看版本和来源 | `-apt show note` |
| 安装 | `-apt install note` |
| 查看帮助 | `-help note` |
| 更新 | `-apt update note` |

如需让**新安装**的同名插件优先使用本仓库，将 `data/config.yml` 中的 `git_source` 设为上方的源地址，重启后生效。若以前从 `pgm_plugins` 安装过插件，请保留旧源：RustMaid 按原安装来源更新，添加新地址不会迁移已安装插件。

## 插件目录

安装用包名，帮助用命令名。例如，安装 `pgm_openai` 后用 `-help openai`；如果命令别名是 `ai`，就用 `-help ai`。`antisticker`、`autocaption` 和 `auto_del_cmd_execute` 自动监听消息，没有独立命令。

- 群管理：[aban](aban/README.md)、[atadmin](atadmin/README.md)、[getdel](getdel/README.md)、[grptime](grptime/README.md)、[pmcaptcha](pmcaptcha/README.md)
- 聊天工具：[antisticker](antisticker/README.md)、[auto_del_cmd_execute](auto_del_cmd_execute/README.md)、[dd](dd/README.md)、[dme](dme/README.md)、[fy](fy/README.md)、[lottery](lottery/README.md)、[send_cron](send_cron/README.md)
- 媒体工具：[autocaption](autocaption/README.md)、[emoji_kitchen](emoji_kitchen/README.md)、[mitts](mitts/README.md)、[mtts](mtts/README.md)、[music](music/README.md)、[newspaper](newspaper/README.md)、[quote](quote/README.md)、[sticker](sticker/README.md)
- 实用工具：[addy](addy/README.md)、[bin](bin/README.md)、[dc](dc/README.md)、[ddg](ddg/README.md)、[info](info/README.md)、[msginfo](msginfo/README.md)、[note](note/README.md)、[pgm_openai](pgm_openai/README.md)、[pgmdb](pgmdb/README.md)、[qr](qr/README.md)、[rate](rate/README.md)、[relay](relay/README.md)、[speedtest](speedtest/README.md)

## 维护

插件入口是 `<包名>/main.py`；用法写在同目录的 README 中。[插件索引](list.json) 由 `python3 tools/build_catalog.py` 生成，可用 `python3 tools/build_catalog.py --check` 校验。开发约定见 [AGENTS.md](AGENTS.md)。
