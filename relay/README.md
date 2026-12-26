# Firefox Relay 邮箱别名

使用自己的 Firefox Relay 账号创建、列出或删除邮箱别名。

安装：`-apt install relay`。查看帮助：`-help relay`。

- `-relay key <密钥>`：设置 API 密钥。请在收藏夹操作；密钥保存在本地数据库。
- `-relay`：创建随机别名。
- `-relay list`：列出别名与序号。
- `-relay del <序号>`：删除列表中对应的别名。
- `-relay del all`：立即删除当前列表中的全部别名，不可撤销。
