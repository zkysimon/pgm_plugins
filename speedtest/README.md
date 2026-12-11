# Speedtest 测速

用 Ookla Speedtest CLI 测运行 PagerMaid 的机器，不是发命令的手机。结果包含延迟、抖动和上下行速率。

安装：`-apt install speedtest`。命令名仍是 `-st`。

如果装过旧包 `speedtest_cn`，先执行 `-apt remove speedtest_cn`，再安装新版，避免两份插件同时注册 `-st`。本仓库有与官方源同名的包；可用 `-apt show speedtest` 确认维护者为 `zkysimon`。

- `-st`：自动选择服务器并测速。
- `-st list`：列出可选服务器和 ID。
- `-st 12345`：指定服务器测速，把示例 ID 换成列表里的实际 ID。

不用回复消息。首次运行会下载 Linux CLI，需能访问 Ookla 且插件目录可写。测速会消耗运行机器的网络流量。
