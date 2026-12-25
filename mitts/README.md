# 小米 MiMo 文本转语音

安装：`-apt install mitts`。需要 MiMo API 密钥。

查看帮助：`-help mitts`。

- `-mitts (开心)今天放晴了！`：朗读文字，可在开头临时指定风格。回复文字后只发 `-mitts`，则朗读被回复的内容。
- `-mitts setkey <密钥>`：设置密钥，请在收藏夹操作。
- `-mitts setbase <URL>`：设置接口地址，默认使用小米官方接口。
- `-mitts list` / `-mitts setvoice <音色>`：列出或选择音色。
- `-mitts setstyle <风格指令>` / `-mitts clrstyle`：设置或清除默认风格。
- `-mitts setfmt mp3` / `-mitts setfmt wav`：选择音频格式。
- `-mitts status` / `-mitts reset`：查看配置或恢复默认。

待朗读文字、风格指令和音色会发给配置的语音接口。
