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

各插件的唯一源码位于 `<插件名>/main.py`，也是 `-apt install <插件名>` 的下载路径。手动用 Telegram 附件安装时，下载该文件并重命名为 `<插件名>.py`，再回复附件 `-apt install`。

`list.json` 由下列脚本读取插件源码生成，请勿手改。首次发布版本为 1.0；上游按数字而非语义版本比较，例如 1.10 等于 1.1。改动后在脚本的清单里递增对应插件的版本，重新生成，并一起提交源文件和生成结果。

```sh
python3 tools/build_catalog.py
python3 tools/build_catalog.py --check
```

## SQLite 键值管理（pgmdb）

仅接受本人发出的命令，不允许 sudo 代用。设置了命令别名时，帮助和确认提示会显示该别名。操作的是 PagerMaid 管理的现有键值，不包含 Telegram 会话库。

- `-pgmdb list [键名前缀]`：用折叠引用块列出全部匹配键名，每行单独等宽，便于复制；不读取值。超过 Telegram 的单条消息预算时自动续发，无需翻页。在其它聊天执行时，实际名单只发到收藏夹。
- `-pgmdb show <键名>`：在收藏夹用折叠引用块查看单项 JSON；常见密钥和令牌字段会隐藏。
- `-pgmdb edit <键名> <JSON>`：只在收藏夹修改现有键。文本请加双引号，并保持原数据类型；不要用此命令传密钥。
- `-pgmdb del <键名>`：可在其它聊天执行，只删除该键，不回显旧值。

修改需在原聊天 2 分钟内确认；删除需在 1 分钟内确认，到期自动撤掉删除提示，不会自动删除键。插件不会备份旧值。

## 插件提示约定

- 帮助先写简短标题，再按「命令：作用」逐行列出。完整命令单独用等宽格式，说明文字放在等宽范围外。必填参数用 ASCII 尖括号，可选参数用方括号。
- 默认前缀是 `-`。在插件自己的用法、示例、错误提示和确认命令里，显示 PagerMaid 解析后的命令别名；HTML 消息需要转义别名及参数占位符。
- ℹ️ 表示帮助或普通状态，⏳ 表示处理中，✅ 表示完成，❌ 表示失败，⚠️ 表示需要注意或确认。错误先说明原因，再给可执行的下一步。
- 纯自动监听的插件不额外注册帮助命令。PagerMaid 本体的帮助页首行由上游框架生成，不由本仓库控制。
