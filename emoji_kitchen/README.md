# 表情厨房

把两个不同的 Emoji 融合成一张 WebP 贴纸。

安装：`-apt install emoji_kitchen`。帮助：`-help emoji_kitchen`。

- `-emoji_kitchen 😂😍`：取输入中前两个不同的 Emoji，发送组合贴纸。
- `-emoji_kitchen 😂 😍`：空格可省略；不需要回复消息。
- `-emoji_kitchen`：查看用法。已有前缀和别名继续生效。

**不需要 API Key。** 首次使用时按需准备依赖，通过 [emoji-mixer](https://github.com/MattFor/emoji-mixer)（Python 3.10+）自带的本地索引查找组合。索引来自 [Emoji Kitchen 社区项目](https://github.com/xsalazar/emoji-kitchen)，随依赖版本更新，不在每次启动或查询时刷新。有匹配才从 Google 的 `www.gstatic.com` 下载对应 PNG 并转换；无匹配与网络故障分别提示。本仓库不收录或重新分发 Google 插画，索引库许可证不代表图片授权。
