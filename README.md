# api2anthropic-service

这个服务现在是一个统一出口 LLM Router：

- 对外同时提供 Anthropic 兼容接口 `POST /v1/messages`
- 对外同时提供 OpenAI 兼容接口 `POST /v1/chat/completions`
- 对外同时提供 OpenAI Completion 兼容接口 `POST /v1/completions`
- 按你传入的 `model` 名称路由到不同上游
- 当前可适配的上游协议：
  - `openai` 协议
  - `anthropic` 协议
- `STUapi` 可按 `openai` 协议后端接入
- 两种协议都支持 custom provider，不要求必须走官方地址

## 核心思路

请求先进统一入口，再按模型名查路由表：

1. 客户端调用统一地址
2. 服务读取 `model`
3. 在 `router.json` 中匹配 provider 和真实上游模型
4. 根据上游协议自动做请求/响应转换
5. 把结果再转回客户端原本使用的协议

这样你可以做到：

- 用 Anthropic 客户端调用 OpenAI/STU/Anthropic 后端
- 用 OpenAI 客户端调用 OpenAI/STU/Anthropic 后端
- 用一个公网地址统一暴露多种模型

## 已提供的接口

- `GET /healthz`
- `GET /readyz`
- `GET /metrics`
- `GET /v1/models`
- `POST /v1/messages`
- `POST /v1/messages/count_tokens`
- `POST /v1/chat/completions`
- `POST /v1/completions`
- `POST /api/event_logging/batch`

## 协议对照

| 客户端协议 | 路径 | 典型字段 | 适用场景 |
|---|---|---|---|
| Anthropic Messages | `/v1/messages` | `model`, `messages`, `system`, `max_tokens` | Claude Code、Anthropic SDK、Anthropic 兼容客户端 |
| OpenAI Chat Completions | `/v1/chat/completions` | `model`, `messages`, `max_tokens` | OpenAI SDK、多轮聊天客户端 |
| OpenAI Completions | `/v1/completions` | `model`, `prompt`, `max_tokens` | 老版 OpenAI Completion 客户端、单段 prompt 补全 |

注意：

- 这三种入口都走同一个模型路由层
- 同一个 `model` 名称可以按路由配置转发到不同上游
- `gpt-5.3-codex` 当前通过 STU 的 `response` 模式接入，更适合文本问答
- `GPT-5.4` 当前通过 STU 的 `completion` 模式接入，更适合 Claude Code 这类多步工具场景

## 配置

### 1. 环境变量

复制：

```bash
cp .env.example .env
```

至少按你实际会用到的 provider 填写：

- `PROXY_API_KEY`
- `UPSTREAM_API_KEY`
- `OPENAI_API_KEY`
- `OPENAI_CUSTOM_API_KEY`
- `ANTHROPIC_API_KEY`
- `ANTHROPIC_CUSTOM_API_KEY`

其中：

- `UPSTREAM_API_KEY` 给 STUapi 用
- `OPENAI_API_KEY` 给 OpenAI 官方接口用
- `ANTHROPIC_API_KEY` 给 Anthropic 官方接口用

### 2. 路由表

复制：

```bash
cp router.example.json router.json
```

`router.json` 的结构：

```json
{
  "providers": {
    "stu": {
      "protocol": "openai",
      "endpoint": "https://your-upstream-provider.example.com/api/v1/chat",
      "api_key": "${UPSTREAM_API_KEY}"
    },
    "openai-official": {
      "protocol": "openai",
      "endpoint": "https://api.openai.com/v1/chat/completions",
      "api_key": "${OPENAI_API_KEY}"
    },
    "openai-custom": {
      "protocol": "openai",
      "endpoint": "https://your-openai-compatible-provider.example.com/v1/chat/completions",
      "api_key": "${OPENAI_CUSTOM_API_KEY}",
      "api_key_header": "Authorization",
      "api_key_prefix": "Bearer "
    },
    "anthropic-official": {
      "protocol": "anthropic",
      "endpoint": "https://api.anthropic.com/v1/messages",
      "api_key": "${ANTHROPIC_API_KEY}"
    },
    "anthropic-custom": {
      "protocol": "anthropic",
      "endpoint": "https://your-anthropic-compatible-provider.example.com/v1/messages",
      "api_key": "${ANTHROPIC_CUSTOM_API_KEY}",
      "api_key_header": "x-api-key",
      "api_key_prefix": ""
    }
  },
  "routes": {
    "stu-gpt-5.4": {
      "provider": "stu",
      "upstream_model": "GPT-5.4"
    },
    "gpt-4o": {
      "provider": "openai-official",
      "upstream_model": "gpt-4o"
    },
    "claude-sonnet-4-5": {
      "provider": "anthropic-official",
      "upstream_model": "claude-sonnet-4-5"
    }
  }
}
```

说明：

- `providers` 定义真实后端
- `endpoint` 可以是官方地址，也可以是任意 custom provider 地址
- `routes` 定义“对外模型名 -> 后端模型”
- `default_route` 可作为兜底
- 字符串 `${ENV_NAME}` 会在启动时自动替换为环境变量
- `api_key_header` 和 `api_key_prefix` 可以适配自定义鉴权方式

## 安装与启动

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
cp router.example.json router.json
./run.sh
```

默认监听：

```text
http://0.0.0.0:8000
```

## 调用示例

### Anthropic 协议入口

```bash
curl http://127.0.0.1:8000/v1/messages \
  -H 'content-type: application/json' \
  -H 'anthropic-version: 2023-06-01' \
  -H 'authorization: Bearer local-test-key' \
  -d '{
    "model": "claude-sonnet-4-5",
    "max_tokens": 256,
    "messages": [
      {"role": "user", "content": "你好，简短回复 ok"}
    ]
  }'
```

也可以把 `model` 换成：

- `stu-gpt-5.4`
- `GPT-5.4`
- `gpt-5.3-codex`
- `gpt-4o`

### OpenAI 协议入口

```bash
curl http://127.0.0.1:8000/v1/chat/completions \
  -H 'content-type: application/json' \
  -H 'authorization: Bearer local-test-key' \
  -d '{
    "model": "gpt-4o",
    "messages": [
      {"role": "user", "content": "你好，简短回复 ok"}
    ]
  }'
```

也可以把 `model` 换成：

- `GPT-5.4`
- `gpt-5.3-codex`

### OpenAI Completion 协议入口

```bash
curl http://127.0.0.1:8000/v1/completions \
  -H 'content-type: application/json' \
  -H 'authorization: Bearer local-test-key' \
  -d '{
    "model": "gpt-4o",
    "prompt": "你好，简短回复 ok",
    "max_tokens": 32
  }'
```

也可以把 `model` 换成：

- `GPT-5.4`
- `gpt-5.3-codex`

### 查看当前可用模型

```bash
curl http://127.0.0.1:8000/v1/models
```

## 客户端配置

### Anthropic / Claude Code

```json
{
  "env": {
    "ANTHROPIC_AUTH_TOKEN": "YOUR_PROXY_API_KEY",
    "ANTHROPIC_BASE_URL": "http://127.0.0.1:8000",
    "ANTHROPIC_MODEL": "GPT-5.4",
    "ANTHROPIC_REASONING_MODEL": "GPT-5.4",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "GPT-5.4",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "GPT-5.4",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "GPT-5.4"
  }
}
```

如果想默认测试 codex，可把上面模型名统一改成 `gpt-5.3-codex`。

已落盘示例：

- [claude-settings-gpt54.json](examples/claude-settings-gpt54.json)
- [claude-settings-codex.json](examples/claude-settings-codex.json)

### OpenAI SDK

```bash
export OPENAI_BASE_URL="http://127.0.0.1:8000/v1"
export OPENAI_API_KEY="YOUR_PROXY_API_KEY"
```

Chat Completions 调用：

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8000/v1",
    api_key="YOUR_PROXY_API_KEY",
)

resp = client.chat.completions.create(
    model="GPT-5.4",
    messages=[{"role": "user", "content": "Reply with exactly OK."}],
)
print(resp.choices[0].message.content)
```

Completions 调用：

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8000/v1",
    api_key="YOUR_PROXY_API_KEY",
)

resp = client.completions.create(
    model="gpt-5.3-codex",
    prompt="Reply with exactly OK.",
    max_tokens=16,
)
print(resp.choices[0].text)
```

已落盘示例：

- [openai-completions.env.example](examples/openai-completions.env.example)
- [openai-completions-python.py](examples/openai-completions-python.py)

## 其他机器怎么配

### 1. 如果对方机器跑 Claude Code

把对方机器的 `~/.claude/settings.json` 改成：

- 走 `GPT-5.4`：参考 [claude-settings-gpt54.json](examples/claude-settings-gpt54.json)
- 走 `gpt-5.3-codex`：参考 [claude-settings-codex.json](examples/claude-settings-codex.json)

只需要改这两项就能迁移到另一台机器：

- `ANTHROPIC_AUTH_TOKEN`
- `ANTHROPIC_BASE_URL`

如果不是局域网而是公网访问，把：

```json
"ANTHROPIC_BASE_URL": "http://YOUR_SERVER_IP:8000"
```

改成：

```json
"ANTHROPIC_BASE_URL": "https://your-public-domain"
```

### 2. 如果对方机器跑 OpenAI Completion 协议客户端

最简单是给对方机器写环境变量：

```bash
export OPENAI_BASE_URL="http://YOUR_SERVER_IP:8000/v1"
export OPENAI_API_KEY="YOUR_PROXY_API_KEY"
export OPENAI_MODEL="GPT-5.4"
```

或者直接使用：

- [openai-completions.env.example](examples/openai-completions.env.example)
- [openai-completions-python.py](examples/openai-completions-python.py)

### 3. Completion 协议的实际请求地址

如果客户端使用经典 OpenAI Completion 协议，请求地址是：

```text
http://YOUR_SERVER_IP:8000/v1/completions
```

如果客户端库只接受 `base_url`，则填：

```text
http://YOUR_SERVER_IP:8000/v1
```

再由 SDK 自动请求 `/completions`。

## 关于 STUapi 接入

当前 STUapi 看起来兼容 OpenAI Chat Completions 风格的请求/响应，因此接入方式是：

- `protocol` 设为 `openai`
- `endpoint` 指向 STUapi 的实际聊天接口
- `api_key` 使用对应密钥
- 在 `routes` 中把一个公开模型名映射到 STU 的真实模型名

如果后续 STUapi 有额外字段约束，再单独在 `build_openai_payload_from_openai` 或 `build_openai_payload_from_anthropic` 里补 provider 特化逻辑即可。

## Custom Provider 说明

不管是 OpenAI 协议还是 Anthropic 协议，上游都可以不是官方：

- 只要你的上游兼容 `POST /v1/chat/completions`，就把 provider `protocol` 设为 `openai`
- 只要你的上游兼容 `POST /v1/messages`，就把 provider `protocol` 设为 `anthropic`
- `endpoint` 直接填该 provider 的完整 URL
- 如果鉴权头不一样，用 `api_key_header` 和 `api_key_prefix` 覆盖默认值

默认鉴权规则：

- `openai` provider 默认发 `Authorization: Bearer <api_key>`
- `anthropic` provider 默认发 `x-api-key: <api_key>` 和 `anthropic-version`

## 流式支持

现在 `stream=true` 仍然可用，但实现方式是：

- 先请求上游非流式结果
- 再在本服务本地合成为 SSE

这能保证跨协议转换简单稳定，但不是上游真流式透传。

## 公网暴露

可以通过本地 `frpc` 把服务暴露出去，见 [DEPLOYMENT.md](DEPLOYMENT.md)。

API Manager（管理后台、用户/Key/用量/IP封禁）上线步骤见 [DEPLOY_APIMANAGER.md](DEPLOY_APIMANAGER.md)。
