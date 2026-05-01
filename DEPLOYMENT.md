# 部署与 frpc 暴露说明

## 1. 本地服务先跑通

先确认本机服务正常：

```bash
curl http://127.0.0.1:8000/healthz
curl http://127.0.0.1:8000/v1/models
```

如果这里不通，不要先做 frpc。

## 2. frpc 是否适合

可以，前提是你已经有一台可用的 `frps` 服务端。

`frpc` 的作用只是：

- 把你本地 `127.0.0.1:8000` 或 `0.0.0.0:8000`
- 映射到公网可访问的域名或端口

它不负责协议转换；协议转换仍由本项目完成。

## 3. 推荐暴露方式

更推荐：

- `frps` 侧挂一个域名
- `frpc` 走 `type = http` 或 `type = https`
- 上游用 HTTPS

如果只是快速测试，也可以 TCP 直出。

## 4. 示例：HTTP 暴露

假设：

- 本地服务监听 `127.0.0.1:8000`
- 你的 `frps` 在公网 `your-frps.example.com:7000`
- 想暴露成 `https://llm-router.example.com`

本地 `frpc.toml` 可以类似这样：

```toml
serverAddr = "your-frps.example.com"
serverPort = 7000
auth.token = "replace-with-your-frp-token"

[[proxies]]
name = "llm-router-http"
type = "http"
localIP = "127.0.0.1"
localPort = 8000
customDomains = ["llm-router.example.com"]
```

如果你用旧版 ini 配置，也可写成：

```ini
[common]
server_addr = your-frps.example.com
server_port = 7000
token = replace-with-your-frp-token

[llm-router-http]
type = http
local_ip = 127.0.0.1
local_port = 8000
custom_domains = llm-router.example.com
```

## 5. 示例：TCP 暴露

如果没有域名和 HTTP vhost，可以先直接暴露 TCP：

```toml
serverAddr = "your-frps.example.com"
serverPort = 7000
auth.token = "replace-with-your-frp-token"

[[proxies]]
name = "llm-router-tcp"
type = "tcp"
localIP = "127.0.0.1"
localPort = 8000
remotePort = 18000
```

公网调用地址会变成：

```text
http://your-frps.example.com:18000
```

## 6. 对外调用时要注意

- 统一出口 API Key 还是你这里的 `PROXY_API_KEY`
- 不要把上游的 `OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`UPSTREAM_API_KEY` 暴露给客户端
- 最好在 `frps` 侧启用 HTTPS
- 最好限制来源 IP，或者再加一层 Nginx / Caddy 认证

## 7. Claude / OpenAI 客户端对接公网地址

Anthropic 风格客户端：

```text
ANTHROPIC_BASE_URL=https://llm-router.example.com
ANTHROPIC_AUTH_TOKEN=你的 PROXY_API_KEY
```

OpenAI 风格客户端：

```text
OPENAI_BASE_URL=https://llm-router.example.com/v1
OPENAI_API_KEY=你的 PROXY_API_KEY
```

OpenAI Completion 老接口同样使用：

```text
POST https://llm-router.example.com/v1/completions
```

调用时按 OpenAI Completion 风格传：

- `model`
- `prompt`
- `max_tokens`

## 8. 端口隐藏方案

如果要隐藏端口，实现方式可以是：

1. `127.0.0.1:8000` 通过 `frp` 暴露到公网服务器
2. 在公网服务器上用 Nginx/Caddy 做 HTTPS 反代
3. Nginx 把这些路径反代到 frp 暴露的本地端口

推荐接入的路径：

- `/healthz`
- `/v1/*`
- `/api/event_logging/batch`

因此外部客户端不再需要显式写端口。

Nginx 配置示例：

```nginx
location = /healthz {
    proxy_pass http://127.0.0.1:18001/healthz;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto https;
}

location /v1/ {
    proxy_pass http://127.0.0.1:18001;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto https;
    proxy_buffering off;
    proxy_read_timeout 3600s;
    proxy_send_timeout 3600s;
}

location = /api/event_logging/batch {
    proxy_pass http://127.0.0.1:18001/api/event_logging/batch;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto https;
}
```

## 9. 推荐最终公网形态

如果只是先用：

- 保持 `http://your-domain.example.com:18001`

如果要长期对外提供：

- 增加子域名 `api.your-domain.example.com`
- 在公网服务器的 443 上做 HTTPS 反代
- 外部统一用：
  - `https://api.your-domain.example.com`

这样就能隐藏端口，并且更像标准 API 网关。

## 10. 风险与结论

结论是可以通过 `frpc` 暴露到公网，但建议按这个顺序推进：

1. 先本地验证 `v1/messages` 和 `v1/chat/completions`
2. 再用局域网地址验证
3. 最后再挂 `frpc`

如果你需要长期稳定对外提供服务，`frpc` 更适合过渡或个人使用；正式场景更建议：

- 公网云主机
- Nginx/Caddy 反代
- HTTPS 证书
- 进程守护
- 请求限流