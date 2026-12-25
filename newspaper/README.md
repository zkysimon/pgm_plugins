# 群聊日报

安装：`-apt install newspaper`。把当前聊天或话题的消息整理成一张复古报纸图片。

查看帮助：`-help newspaper`。

- `-newspaper today`（或 `-newspaper`）：当前时区今日零点至截稿；`-newspaper yesterday`：昨日。
- `-newspaper 300`：最近 300 条；`-newspaper 2h`：最近两小时。最多读取 1,000 条，范围最长 7 天。
- `-newspaper demo`：用虚构素材生成样刊，不调用模型。样刊发到当前聊天，可先在收藏夹试。
- `-newspaper schedule 23:00 today`：每天 23:00 为当前聊天或话题出刊。
- `-newspaper schedule status`：看当前计划。群里的 `-newspaper schedule list` 只列当前话题；在收藏夹可看全部。
- `-newspaper schedule pause` / `-newspaper schedule resume` / `-newspaper schedule off`：暂停、恢复或删除当前计划。
- `-newspaper model <模型名>`、`-newspaper title <报头>`、`-newspaper timezone +8`：设置全局配置，子命令后带 `reset` 可恢复默认。用 `-newspaper status` 查看。

定时出刊需要 PagerMaid 在线。重启会恢复计划，离线错过 1 小时内可补发，失败的当期不自动重试。修改时区会重算下次出刊时间。

插件复用 OpenAI 插件的密钥、接口地址和聊天模型配置。所选消息文字和媒体元数据会发给模型服务，统计和排版用 Pillow 在本地完成。缺少中文字体时可能联网下载。
