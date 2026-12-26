# 定时发送消息

按 Cron 计划向指定聊天发送消息。沿用宿主的管理员权限检查。

安装：`-apt install send_cron`。查看帮助：`-help send_cron` 或 `-send_cron h`。

- `-send_cron <Cron> | <消息>`：在当前聊天添加任务。六个字段依次是秒、分、时、日、月、周；按调度器所在时区执行。
- `-send_cron list`：查看当前聊天的任务；`-send_cron list all` 查看所有聊天的任务。
- `-send_cron pause <ID>`：暂停任务。
- `-send_cron resume <ID>`：恢复任务。
- `-send_cron rm <ID>`：删除任务。

示例：`-send_cron 0 0 9 * * * | 早上好` 每天 09:00 发送指定文字。任务按聊天保存，不按话题区分。
