# PagerMaid-Modify 插件源

适用于 [PagerMaid-Modify](https://github.com/TeamPGM/PagerMaid-Modify)，不适用于 PagerMaid-Pyro。

## 安装

添加为备用源（默认源仍优先）：

```text
-apt_source add https://raw.githubusercontent.com/zkysimon/pgm_plugins/main/
```

要让本仓库的同名插件优先，在 `data/config.yml` 设置以下值后重启。若设置了 `PGM_GIT_SOURCE`，请改环境变量，它会覆盖 YAML。

```yaml
git_source: "https://raw.githubusercontent.com/zkysimon/pgm_plugins/main/"
```

安装示例：`-apt install note`。切换源不会自动替换已安装的插件。

## 插件文档

安装用包名，帮助用命令名。例如，安装 `pgm_openai` 后发 `-help openai`；如果命令别名是 `ai`，就发 `-help ai`。另外三个包的入口是 `-help q`（quote）、`-help st`（speedtest）和 `-help s`（sticker）。

`antisticker`、`autocaption`、`auto_del_cmd_execute` 通过消息事件自动工作，没有可供 `-help` 查询的命令。

- 群管理：[aban](aban/README.md)、[atadmin](atadmin/README.md)、[getdel](getdel/README.md)、[grptime](grptime/README.md)、[pmcaptcha](pmcaptcha/README.md)
- 聊天工具：[antisticker](antisticker/README.md)、[auto_del_cmd_execute](auto_del_cmd_execute/README.md)、[dd](dd/README.md)、[dme](dme/README.md)、[fy](fy/README.md)、[lottery](lottery/README.md)、[send_cron](send_cron/README.md)
- 媒体工具：[autocaption](autocaption/README.md)、[emoji_kitchen](emoji_kitchen/README.md)、[mitts](mitts/README.md)、[mtts](mtts/README.md)、[music](music/README.md)、[newspaper](newspaper/README.md)、[quote](quote/README.md)、[sticker](sticker/README.md)
- 实用工具：[addy](addy/README.md)、[bin](bin/README.md)、[dc](dc/README.md)、[ddg](ddg/README.md)、[info](info/README.md)、[msginfo](msginfo/README.md)、[note](note/README.md)、[pgm_openai](pgm_openai/README.md)、[pgmdb](pgmdb/README.md)、[qr](qr/README.md)、[rate](rate/README.md)、[relay](relay/README.md)、[speedtest](speedtest/README.md)

## 维护

每个插件的源码位于 `<插件名>/main.py`。`list.json` 由脚本生成；修改插件代码时，只递增对应插件的版本。手动用 Telegram 附件安装时，把下载的 `main.py` 重命名为 `<插件名>.py`，再回复附件发送 `-apt install`。

```sh
python3 tools/build_catalog.py
python3 tools/build_catalog.py --check
```

开发约定见 [AGENTS.md](AGENTS.md)。
