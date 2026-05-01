# 配置模板索引

## Claude / Anthropic

公网：

- `claude-settings-public-gpt54.json`
- `claude-settings-public-codex.json`
- `claude-settings-public-mixed.json`

内网：

- `claude-settings-lan-gpt54.json`
- `claude-settings-lan-codex.json`
- `claude-settings-lan-mixed.json`

兼容旧命名：

- `claude-settings-gpt54.json`
- `claude-settings-codex.json`

## OpenAI Completion

公网：

- `openai-completions-public.env.example`
- `openai-completions-public.py`

内网：

- `openai-completions-lan.env.example`
- `openai-completions-lan.py`

兼容旧命名：

- `openai-completions.env.example`
- `openai-completions-python.py`

## 选择建议

- 多轮和工具调用优先用 `GPT-5.4`
- 轻量问答或单轮测试可用 `gpt-5.3-codex`
- 如果希望默认走 codex、复杂推理走 `GPT-5.4`，选 `mixed` 版本
