# Speedtest 测速

用 Ookla Speedtest CLI 测运行 PagerMaid 的机器，不是发命令的手机。结果包含延迟、抖动和上下行速率。

安装：`-apt install speedtest`。命令名仍是 `-st`。

查看帮助：`-help st`。

如果装过旧包 `speedtest_cn`，先执行 `-apt remove speedtest_cn`，再安装新版，避免两份插件同时注册 `-st`。本仓库有与官方源同名的包；可用 `-apt show speedtest` 确认维护者为 `zkysimon`。

- `-st`：自动选择服务器并测速。
- `-st list`：列出可选服务器和 ID。
- `-st 12345`：指定服务器测速，把示例 ID 换成列表里的实际 ID。

不用回复消息。测速会消耗运行机器的网络流量。

插件优先使用 PATH 中能报告 “Speedtest by Ookla” 的官方命令，不会误用 Python 的同名 `speedtest-cli`。未安装时按运行机器的平台，从 [Ookla 官方](https://www.speedtest.net/apps/cli) 下载固定 1.2.0 包，校验 SHA-256 后缓存到 `data/speedtest-cli`；已校验的旧版插件目录缓存也可复用。首次下载需能访问 Ookla，且 data 目录可写。

| 运行平台 | 未安装时 |
| --- | --- |
| Windows x64 | 自动下载官方 x64 ZIP |
| Windows 11 ARM64 | 使用同一个 x64 ZIP，依赖[系统的 x64 模拟](https://learn.microsoft.com/windows/arm/apps-on-arm-x86-emulation)，不是原生 ARM64 版 |
| Linux x86-64、ARM64、ARMv6/7/8 32 位硬浮点 | 自动下载对应 Linux 包 |
| 其他（含 Windows 10 ARM64、macOS） | 不猜架构；请自行安装适用的官方 Ookla CLI 并加入 PATH |

Windows ZIP 的固定校验值也可在[微软 WinGet 清单](https://github.com/microsoft/winget-pkgs/blob/master/manifests/o/Ookla/Speedtest/CLI/1.2.0/Ookla.Speedtest.CLI.installer.yaml)核对。
