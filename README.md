# PagerMaid-Modify 插件源

适用于基于 Telethon 的 [PagerMaid-Modify](https://github.com/TeamPGM/PagerMaid-Modify)，不是 PagerMaid-Pyro 的插件包。

**源地址：** `https://raw.githubusercontent.com/zkysimon/pgm_plugins/main/`

## 添加或替换插件源

只追加本仓库（默认源仍优先）：

```text
-apt_source add https://raw.githubusercontent.com/zkysimon/pgm_plugins/main/
```

如果希望同名插件优先使用本仓库，在实例的 `data/config.yml` 设置下面的值，再重启。如果设置过 `PGM_GIT_SOURCE` 环境变量，要在那里改；它会覆盖 YAML。要保留原来的默认源，可在切换前记下原地址，重启后用 `-apt_source add` 将它加为备用源。

```yaml
git_source: "https://raw.githubusercontent.com/zkysimon/pgm_plugins/main/"
```

先用 `-apt search note` 确认能读取目录。切换源不会立即替换已经安装的插件。批量更新前请备份本地插件和 `plugins/version.json`，并先测试一项；同名插件的更新可能覆盖本地修改。

## 维护

根目录的 `<插件名>.py` 仍是原始源码和手动下载入口。`list.json` 与 `<插件名>/main.py` 由下列脚本生成，请勿手改。首次发布版本为 1.0；上游按数字而非语义版本比较，例如 1.10 等于 1.1。改动后在脚本的清单里递增对应插件的版本，重新生成，并一起提交源文件和生成结果。

```sh
python3 tools/build_catalog.py
python3 tools/build_catalog.py --check
```

## SQLite 键值管理（pgmdb）

仅接受本人发出的命令，不允许 sudo 代用。操作的是 PagerMaid 管理的现有键值，不包含 Telegram 会话库。

- `-pgmdb list [键名前缀]`：用折叠引用块列出全部匹配键名，每行单独等宽，便于复制；不读取值。超过 Telegram 的单条消息预算时自动续发，无需翻页。在其它聊天执行时，实际名单只发到收藏夹。
- `-pgmdb show <键名>`：在收藏夹用折叠引用块查看单项 JSON；常见密钥和令牌字段会隐藏。
- `-pgmdb edit <键名> <JSON>`：只在收藏夹修改现有键。文本请加双引号，并保持原数据类型；不要用此命令传密钥。
- `-pgmdb del <键名>`：可在其它聊天执行，只删除该键，不回显旧值。

修改和删除都要在原聊天两分钟内发出提示里的确认命令。写入前会在本机 `data/pgmdb/last-change.pickle` 留存最近一次变更的旧值；文件可能含敏感数据，不要分享。
