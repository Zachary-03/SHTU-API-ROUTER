# API Manager 上线手册（暂不上线版）

本文档用于把 `api2anthropic-service` 的 API Manager 能力上线到：

- 本机管理端口：`127.0.0.1:10110`
- 公网域名：`https://apimanager.your-domain.example.com`

你当前"不需要该服务"，所以本文档只落盘步骤，不执行启动动作。

---

## 1. 当前改造范围（已在代码中）

已完成以下能力：

- 用户 API Key 数据库鉴权
- 上游 Key 增量管理与轮转
- usage -> token/美元统计入库
- 用户与 IP 的周/月统计
- IP 封禁
- 独立管理后台（Basic Auth）

关键文件：

- `app.py`
- `db.py`
- `admin_app.py`
- `manage.py`
- `run_admin.sh`
- `deploy/api2anthropic-admin.service`
- `deploy/frpc-apimanager-10110.toml`
- `deploy/apimanager.example.com.conf`

---

## 2. 上线前准备（仅配置，不启动）

在项目 `.env` 中补充或确认以下变量：

```bash
API_MANAGER_DB_PATH=/path/to/your/project/data/apimanager.sqlite3
ADMIN_HOST=127.0.0.1
ADMIN_PORT=10110
ADMIN_BASIC_USERNAME=admin
ADMIN_BASIC_PASSWORD=请改成强密码
```

注意：

- 旧 `PROXY_API_KEY` 不再作为主要鉴权方案，后续通过 `manage.py` 创建用户 key。
- 管理后台密码不要使用默认值。

---

## 3. 首次初始化命令（上线当天执行）

### 3.1 创建首个用户与调用 Key

```bash
cd /path/to/your/project
python3 manage.py create-user --name admin-user
python3 manage.py create-key --user admin-user --label "primary-client"
```

说明：

- 第二条命令会输出一次明文 key，请妥善保存。

### 3.2 设置模型价格（美元/1M tokens）

示例（按你实际价格替换）：

```bash
python3 manage.py set-price --model GPT-5.4 --input-usd-per-1m 0 --output-usd-per-1m 0
python3 manage.py set-price --model gpt-5.3-codex --input-usd-per-1m 0 --output-usd-per-1m 0
```

说明：

- 不配置价格也会记 token，但美元会为 `0`。

### 3.3 （可选）预置上游 Key 到数据库

如果需要手工添加：

```bash
python3 manage.py add-upstream-key --provider stu --key "<UPSTREAM_KEY>" --label "stu-main"
python3 manage.py add-upstream-key --provider stu-gpt53-codex --key "<UPSTREAM_KEY>" --label "stu-response"
```

---

## 4. 本机服务启动（上线当天执行）

### 4.1 启动主 API 服务（现有）

你已有 `api2anthropic.service`，上线时重启即可：

```bash
systemctl --user restart api2anthropic.service
systemctl --user status api2anthropic.service --no-pager
```

### 4.2 启动管理后台服务（新增）

先安装用户级 service：

```bash
mkdir -p ~/.config/systemd/user
cp /path/to/your/project/deploy/api2anthropic-admin.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable api2anthropic-admin.service
systemctl --user start api2anthropic-admin.service
systemctl --user status api2anthropic-admin.service --no-pager
```

本机验证：

```bash
curl -i http://127.0.0.1:10110/healthz
```

---

## 5. frpc 隔道配置（上线当天执行）

将模板复制为真实配置并替换 token：

```bash
cp /path/to/your/project/deploy/frpc-apimanager-10110.toml ~/.config/frp/frpc-apimanager-10110.toml
```

编辑 `~/.config/frp/frpc-apimanager-10110.toml`：

- `auth.token` 改为真实值
- 保持 `localPort = 10110`
- 保持 `remotePort = 18010`

创建 systemd 用户服务（建议）：

```ini
# ~/.config/systemd/user/frpc-apimanager-10110.service
[Unit]
Description=FRP tunnel for apimanager 10110
After=network.target

[Service]
Type=simple
ExecStart=/path/to/frpc -c ~/.config/frp/frpc-apimanager-10110.toml
Restart=always
RestartSec=2

[Install]
WantedBy=default.target
```

启动：

```bash
systemctl --user daemon-reload
systemctl --user enable frpc-apimanager-10110.service
systemctl --user start frpc-apimanager-10110.service
systemctl --user status frpc-apimanager-10110.service --no-pager
```

---

## 6. VPS Nginx 与域名（上线当天执行）

在 VPS 上添加站点配置：

```bash
# 在 VPS 执行
sudo cp /path/to/apimanager.example.com.conf /etc/nginx/sites-available/apimanager.example.com.conf
sudo ln -s /etc/nginx/sites-available/apimanager.example.com.conf /etc/nginx/sites-enabled/
sudo nginx -t
sudo systemctl reload nginx
```

配置来源：

- 项目目录下的 `deploy/apimanager.example.com.conf`

DNS：

- `apimanager.your-domain.example.com` 指向你的公网服务器节点。

---

## 7. 上线后验收清单

### 7.1 代理面

```bash
curl -s http://127.0.0.1:8000/healthz
curl -s http://127.0.0.1:8000/v1/models
```

### 7.2 管理面

```bash
curl -u "admin:你的密码" -s http://127.0.0.1:10110/admin | head
```

公网验证：

```bash
curl -u "admin:你的密码" -k -s https://apimanager.your-domain.example.com/admin | head
```

### 7.3 统计与封禁

1. 用新建用户 key 发起一次 `/v1/chat/completions` 请求。
2. 进入 `/admin/users` 查看周/月次数与 token 是否增长。
3. 进入 `/admin/ip-usage` 查看 IP 统计是否增长。
4. 封禁该 IP 后再次请求，应返回 `403`。

---

## 8. 暂不上线时的建议状态

你目前不需要该服务时，保持以下状态即可：

- `api2anthropic-admin.service` 不 `enable/start`
- `frpc-apimanager-10110.service` 不 `enable/start`
- VPS 不加载 `apimanager.your-domain.example.com` 站点配置

这样代码和配置已准备好，后续按本手册执行即可上线。