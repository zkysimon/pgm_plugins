# OpenAI 兼容助手

安装：`-apt install pgm_openai`。默认命令是 `-openai`，不是 `-pgm_openai`。设置了别名就用实际别名。

查看帮助：`-help openai`。

- `-openai <问题>`：问聊天模型。可以附图，或回复一条消息再提问，携带可读取的回复链。
- `-openai image <描述>`：生成图片；有符合条件的参考图时会调用图片编辑接口，需要服务端支持。
- `-openai set_api_key <密钥>` / `-openai set_base_url <URL>`：设置密钥和接口；地址留空恢复默认，密钥请在收藏夹设置。
- `-openai settings`：查看配置。`-openai model set chat <名称>` / `-openai model set image <名称>`：设置模型；`-openai model list`：查看服务端模型列表。
- `-openai max_tokens <数字>`：调整输出上限，最高 1024。`-openai rich_msg on` / `-openai rich_msg off`：切换富文本。
- `-openai context on` / `-openai context off`、`-openai context show` / `-openai context clear`：管理当前聊天的独立上下文。
- `-openai prompt list`、`-openai prompt add <名称> <内容>`、`-openai prompt set <名称>`、`-openai prompt del <名称>`：管理提示词。回复 `.md` 或 `.txt` 附件发 `-openai prompt add <名称>` 可导入。
- `-openai mcp add <名称> <URL>`、`-openai mcp del <名称>`、`-openai mcp on <名称>` / `-openai mcp off <名称>`、`-openai mcp tools <名称>`、`-openai mcp list`、`-openai mcp refresh`：管理 MCP 服务与工具。

例如回复一段文字，再发 `-openai 总结成三点`。输入、回复链里的内容和启用的历史或提示词可能发给模型服务。模型调用 MCP 时，工具参数会发给对应服务。不要添加不信任的 MCP 地址。
