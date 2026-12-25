# 保存和读取笔记

安装：`-apt install note`

查看帮助：`-help note`。

- `-note add 示例 修理门把手`：保存笔记，同名会覆盖。
- 回复文字发送 `-note add 示例`：保存回复内容并保留格式。
- `-note list`：列出笔记名。
- `-note 示例`：在当前聊天显示该笔记，敏感笔记请在收藏夹查看。
- `-note del 示例`：删除指定笔记；`-note del all` 只删除名为 `all` 的笔记。
- `-note delall`：发起清空，然后按提示发送 `-note delall confirm <确认码>`。

清空必须由本人在原聊天 1 分钟内确认。若期间笔记有变动，需重新发起。删除不生成备份。
