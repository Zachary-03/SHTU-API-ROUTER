# 内网 IP 调用说明

本文档用于局域网或校园网环境下，通过内网 IP 直接访问本服务。

## 1. 当前内网服务地址

假设正式服务运行在：

- `http://YOUR_SERVER_IP:8000`

健康检查：

```text
http://YOUR_SERVER_IP:8000/healthz
```

模型列表：

```text
http://YOUR_SERVER_IP:8000/v1/models
```

## 2. 三种接口入口

Anthropic Messages：

```text
http://YOUR_SERVER_IP:8000/v1/messages
```

OpenAI Chat Completions：

```text
http://YOUR_SERVER_IP:8000/v1/chat/completions
```

OpenAI Completions：

```text
http://YOUR_SERVER_IP:8000/v1/completions
```

## 3. 鉴权说明

客户端使用的是本代理服务自己的 `PROXY_API_KEY`，不是上游真实 API Key。

请求头统一使用：

```text
Authorization: Bearer YOUR_PROXY_API_KEY
```

## 4. Claude Code / Anthropic 客户端配置

`~/.claude/settings.json` 示例：

```json
{
  "env": {
    "ANTHROPIC_AUTH_TOKEN": "YOUR_PROXY_API_KEY",
    "ANTHROPIC_BASE_URL": "http://YOUR_SERVER_IP:8000",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "GPT-5.4",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "GPT-5.4",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "GPT-5.4",
    "ANTHROPIC_MODEL": "GPT-5.4",
    "ANTHROPIC_REASONING_MODEL": "GPT-5.4",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"
  },
  "theme": "dark"
}
```

如果要默认测试 `gpt-5.3-codex`，把上面几个模型名统一改成：

```text
gpt-5.3-codex
```

## 5. OpenAI SDK 配置

环境变量：

```bash
export OPENAI_BASE_URL="http://YOUR_SERVER_IP:8000/v1"
export OPENAI_API_KEY="YOUR_PROXY_API_KEY"
export OPENAI_MODEL="GPT-5.4"
```

Python Chat Completions：

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://YOUR_SERVER_IP:8000/v1",
    api_key="YOUR_PROXY_API_KEY",
)

resp = client.chat.completions.create(
    model="GPT-5.4",
    messages=[{"role": "user", "content": "Reply with exactly OK."}],
)
print(resp.choices[0].message.content)
```

Python Completions：

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://YOUR_SERVER_IP:8000/v1",
    api_key="YOUR_PROXY_API_KEY",
)

resp = client.completions.create(
    model="GPT-5.4",
    prompt="Reply with exactly OK.",
    max_tokens=16,
)
print(resp.choices[0].text)
```

## 6. curl 示例

Anthropic：

```bash
curl http://YOUR_SERVER_IP:8000/v1/messages \
  -H 'content-type: application/json' \
  -H 'authorization: Bearer YOUR_PROXY_API_KEY' \
  -H 'anthropic-version: 2023-06-01' \
  -d '{
    "model": "GPT-5.4",
    "max_tokens": 64,
    "messages": [{"role": "user", "content": "Reply with exactly OK."}]
  }'
```

OpenAI Chat：

```bash
curl http://YOUR_SERVER_IP:8000/v1/chat/completions \
  -H 'content-type: application/json' \
  -H 'authorization: Bearer YOUR_PROXY_API_KEY' \
  -d '{
    "model": "GPT-5.4",
    "messages": [{"role": "user", "content": "Reply with exactly OK."}]
  }'
```

OpenAI Completion：

```bash
curl http://YOUR_SERVER_IP:8000/v1/completions \
  -H 'content-type: application/json' \
  -H 'authorization: Bearer YOUR_PROXY_API_KEY' \
  -d '{
    "model": "GPT-5.4",
    "prompt": "Reply with exactly OK.",
    "max_tokens": 16
  }'
```

## 7. 模型选择建议

- `GPT-5.4`：更适合多轮对话和 Claude Code 这类多步工具场景
- `gpt-5.3-codex`：当前更适合单轮或轻量上下文场景

## 8. 常见问题

`Failed to parse URL from /chat/completions`

原因：

- `OPENAI_BASE_URL` 配成了相对路径
- 或只填了 `/chat/completions`

正确写法：

```text
OPENAI_BASE_URL=http://YOUR_SERVER_IP:8000/v1
```

`403 Request not allowed`

原因通常是：

- 模型名落到了你不想走的 provider
- 或客户端不是在用代理自己的 `PROXY_API_KEY`

排查时先确认：

- `GET http://YOUR_SERVER_IP:8000/v1/models`
- 当前客户端配置的模型名
- 当前客户端使用的 Bearer Token