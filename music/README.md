# YouTube 音乐搜索

安装：`-apt install music`

- `-music <歌名>`：搜索，并尝试发送合适的音频。
- `-music l <歌名>`：只列候选；再用 `-music <序号>` 从本聊天最近一次的列表中选择。
- `-music diag`：检查代理、yt-dlp、ffmpeg 和搜索。
- `-music set proxy <代理URL>`：设置代理，省略地址恢复默认。
- `-music cfg` / `-music clean`：查看配置 / 清理本地缓存。

例如先发 `-music l 夜曲`，确认版本后发 `-music 2`。下载和转码使用 yt-dlp 与 ffmpeg。搜索及媒体请求会发往 YouTube 和相关媒体站点；如果配置了代理，请求可能经代理传输。不要在公开聊天发送带凭据的代理地址。
