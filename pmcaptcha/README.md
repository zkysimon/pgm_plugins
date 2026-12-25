# 私聊验证

陌生人发起私聊时，可让对方先回答验证码题。默认启用，限时 60 秒，最多答错 3 次。

安装：`-apt install pmcaptcha`

查看帮助：`-help pmcaptcha`。

- `-pmcaptcha status`：查看开关、配置和统计。
- `-pmcaptcha on` / `-pmcaptcha off`：开关私聊验证。
- `-pmcaptcha timeout 90`：设置超时秒数，最少 10 秒。
- `-pmcaptcha tries 3`：设置允许的答错次数，最少 1 次。
- `-pmcaptcha common 2` / `-pmcaptcha history 10`：有足够共同群组或聊天记录时免验证，设为 `0` 则关闭相应规则。
- 在目标用户私聊发送 `-pmcaptcha add`：标记为已通过；`-pmcaptcha del`：重置其验证记录，不会拉黑。
- `-pmcaptcha help`：查看完整帮助。

默认情况下，超时可能拉黑对方并从本账号清除私聊记录；安装前确认需要这个行为。
