# 管理 PagerMaid 的 SQLite 键值

安装：`-apt install pgmdb`

查看帮助：`-help pgmdb`。

只接受本人发出的命令，不允许 sudo 代用。操作 PagerMaid 的现有键值，不包含 Telegram 会话库。

- `-pgmdb list [键名前缀]`：只列键名，折叠显示、逐行等宽，超长自动续发。在其他聊天执行时，实际清单只发到收藏夹。
- `-pgmdb show example.key`：仅限收藏夹，查看现有键的 JSON；常见密钥和令牌字段会隐藏。
- `-pgmdb edit example.key "示例值"`：仅限收藏夹，用有效 JSON 修改现有键，值须保持原类型。不要输入密钥。
- `-pgmdb del example.key`：删除指定键，可在其他聊天发起，不回显旧值。

编辑须在原聊天 2 分钟内确认，删除须在原聊天 1 分钟内确认。复制提示中的确认命令（会显示已设置的别名）。删除提示到期自动撤掉，不会到期自动删除键；插件不备份旧值。
