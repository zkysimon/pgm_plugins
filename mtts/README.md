# Microsoft Edge 文本转语音

安装：`-apt install mtts`。不需要单独配置 API 密钥。

查看帮助：`-help mtts`。

- `-mtts <文字>`：朗读输入。回复一条文字消息后只发 `-mtts`，则朗读被回复的内容。
- `-mtts list zh-CN`：筛选音色；`-mtts setname <ShortName>`：设为列表里的音色短名。
- `-mtts setrate +20%` / `-mtts setvolume -10%`：调整语速或音量。
- `-mtts reset`：恢复默认。不回复消息时直接发 `-mtts` 可看帮助。

待朗读文字会发给微软语音服务，单次取前 3,000 字符。插件按需加载或安装 `edge-tts`，可用 `ffmpeg` 转为 Telegram 语音消息；不能转换时可回退为音频。
