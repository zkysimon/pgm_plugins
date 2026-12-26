# addy.io 邮箱别名

使用自己的 addy.io 账号创建、列出或删除邮箱别名。

安装：`-apt install addy`。查看帮助：`-help addy`。

- `-addy key <密钥>`：设置 API 密钥。请在收藏夹操作；密钥保存在本地数据库。
- `-addy`：在 `anonaddy.com` 下创建随机别名。
- `-addy list`：列出别名与序号。
- `-addy del <序号>`：删除列表中对应的别名。
- `-addy del all`：立即删除当前列表中的全部别名，不可撤销。
