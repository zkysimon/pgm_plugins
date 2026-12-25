# 跨群封禁与禁言

安装：`-apt install aban`

查看帮助：`-help aban`；其他命令可单独查询，例如 `-help refresh`。

- `-aban`：查看帮助。
- `-kick @example_user [原因]`：踢出并删除对方消息，对方之后仍可加入。
- `-ban @example_user [原因]` / `-unban @example_user`：永久封禁并删除消息 / 解封。
- `-mute @example_user 30 示例原因` / `-unmute @example_user`：禁言 30 分钟 / 解除禁言。默认 60 分钟，最长 24 小时。
- `-sb @example_user [原因]` / `-unsb @example_user`：在有权限的受管理群中批量封禁并删除消息 / 批量解封。
- `-refresh` / `-cache`：刷新 / 查看受管理群缓存。

目标也可填数字 ID。单群操作可回复目标消息。跨群操作前核对账号和缓存范围；解封不会恢复已删除的消息。
