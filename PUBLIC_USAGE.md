# 公网域名 API 调用说明

本文档用于通过公网域名访问本服务。

## 1. 当前正式公网入口

正式推荐入口：

- `https://your-public-domain.example.com`

健康检查：

```text
https://your-public-domain.example.com/healthz
```

模型列表：

```text
https://your-public-domain.example.com/v1/models
```

## 2. 三种接口入口

Anthropic Messages：

```text
https://your-public-domain.example.com/v1/messages
```

OpenAI Chat Completions：

```text
https://your-public-domain.example.com/v1/chat/completions
```

OpenAI Completions：

```text
https://your-public-domain.example.com/v1/completions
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
    "ANTHROPIC_BASE_URL": "https://your-public-domain.example.com",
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
export OPENAI_BASE_URL="https://your-public-domain.example.com/v1"
export OPENAI_API_KEY="YOUR_PROXY_API_KEY"
export OPENAI_MODEL="GPT-5.4"
```

Python Chat Completions：

```python
from openai import OpenAI

client = OpenAI(
    base_url="https://your-public-domain.example.com/v1",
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
    base_url="https://your-public-domain.example.com/v1",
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
curl https://your-public-domain.example.com/v1/messages \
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
curl https://your-public-domain.example.com/v1/chat/completions \
  -H 'content-type: application/json' \
  -H 'authorization: Bearer YOUR_PROXY_API_KEY' \
  -d '{
    "model": "GPT-5.4",
    "messages": [{"role": "user", "content": "Reply with exactly OK."}]
  }'
```

OpenAI Completion：

```bash
curl https://your-public-domain.example.com/v1/completions \
  -H 'content-type: application/json' \
  -H 'authorization: Bearer YOUR_PROXY_API_KEY' \
  -d '{
    "model": "GPT-5.4",
    "prompt": "Reply with exactly OK.",
    "max_tokens": 16
  }'
```

## 7. 调试入口

如果怀疑是 Nginx 或 HTTPS 层问题，可以临时改用底层直连地址排查：

```text
http://your-server-ip:port
```

例如：

```text
http://your-server-ip:port/healthz
http://your-server-ip:port/v1/models
```

如果底层通、域名 HTTPS 不通，问题通常在：

- Nginx 反代
- 证书
- 域名解析

## 8. 常见问题

`Failed to parse URL from /chat/completions`

正确写法：

```text
OPENAI_BASE_URL=https://your-public-domain.example.com/v1
```

不要写成：

```text
/chat/completions
```

也不要把 `OPENAI_BASE_URL` 直接写成单个接口路径。

`SSL` 或证书报错

先确认：

- `curl -ks https://your-public-domain.example.com/healthz`
- `curl -ks https://your-public-domain.example.com/v1/models`

如果这里正常，而某个 SDK 失败，再检查该 SDK 是否被公司代理或自定义证书策略影响。