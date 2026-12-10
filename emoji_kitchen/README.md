# 表情厨房

把两个不同的 Emoji 融合成一张 WebP 贴纸。

安装：`-apt install emoji_kitchen`

- `-emoji_kitchen 😂 😍`：融合两个表情，也可以连着输入 `-emoji_kitchen 😂😍`。
- `-emoji_kitchen`：查看用法。

不用回复消息。插件会取前两个不同的 Emoji，并通过 Tenor 查询；并非每种组合都受支持。缺少 aiohttp、Pillow 或 emoji 时会尝试安装。
