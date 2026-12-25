# YouTube 音乐搜索

安装：`-apt install music`

查看帮助：`-help music`。

- `-music <歌名>`：搜索，并尝试发送合适的音频。
- `-music l <歌名>`：只列候选；再用 `-music <序号>` 从本聊天最近一次的列表中选择。
- `-music diag`：检查代理、yt-dlp、ffmpeg 和搜索。
- `-music set proxy <代理URL>`：设置代理，省略地址恢复默认。
- `-music cfg` / `-music clean`：查看配置 / 清理本地缓存。

例如先发 `-music l 夜曲`，确认版本后发 `-music 2`。下载和转码使用 yt-dlp 与 ffmpeg。搜索及媒体请求会发往 YouTube 和相关媒体站点；如果配置了代理，请求可能经代理传输。不要在公开聊天发送带凭据的代理地址。

## FFmpeg

优先使用服务环境变量 `PGM_MUSIC_FFMPEG` 指定的可执行文件绝对路径，其次使用服务 `PATH` 中的 FFmpeg。如果都没有，首次需要下载歌曲时，插件会从 PyPI 下载固定版本的 ImageIO FFmpeg 轮子，验证 SHA-256 后取出 FFmpeg，保存在 `data/music-tools/ffmpeg/`。列歌、查看配置、清理歌曲缓存和自检不会下载安装包，清理歌曲缓存也不会删除 FFmpeg。

自动安装支持 Linux x64/ARM64（glibc 2.28+）、Windows x64/ARM64、macOS 10.13+ Intel / 12+ Apple Silicon，需要能访问 `files.pythonhosted.org` 并且实例目录可写。Alpine 等其他平台请在运行 bot 的环境中通过系统包安装 FFmpeg。自动安装包不含 `ffprobe`；没有系统 `ffprobe` 时，插件使用搜索结果中的时长。
