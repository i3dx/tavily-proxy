# Tavily Proxy

[![License: PolyForm-Noncommercial-1.0.0](https://img.shields.io/badge/License-PolyForm--Noncommercial--1.0.0-blue.svg)](LICENSE)

一个基于 FastAPI 的轻量级 Tavily 多 Key 轮询代理服务，用于将多个 Tavily API Key 聚合为单一入口，并在遇到限流、配额耗尽或无效 Key 时自动冷却并切换重试。

> **许可说明**：本项目采用国际标准 **PolyForm Noncommercial License 1.0.0**（`PolyForm-Noncommercial-1.0.0`）发布。源码与预构建镜像向个人学习、研究与非商业自托管使用免费开放；**未经作者书面授权，禁止任何商业用途与直接或间接盈利行为**。详情请见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。

## 功能特性

- **多 Key 轮询与去重**：从 `API_KEYS`（JSON 字符串数组）加载上游 Key，自动去除空白项并去重，启动时随机打乱一次顺序后按轮询分发请求，避免重启后总是优先消耗前部 Key。
- **全局与单 Key 并发节流保护**：借鉴 `ai-api` 的两项轻量级保护——通过 `GLOBAL_THROTTLE_INTERVAL` 控制全局最小发送间隔，通过 `KEY_THROTTLE_INTERVAL` 与单 Key 异步锁控制同一 Key 的并发排队与最小发送间隔；排队期间若 Key 被其他请求标为冷却，会自动跳过并切换下一个可用 Key。
- **自动冷却与故障转移**：命中 `401` / `402` / `403` / `429` / `432` / `433` 或上游网络异常时，自动将当前 Key 放入冷却并切换到下一个 Key 重试。
  - `403` / `429`：冷却 `COOLDOWN_SECONDS`（默认 `60s`）。
  - `401` / `402` / `432` / `433`：冷却 `COOLDOWN_SECONDS * 10`（默认 `600s`）。
  - 优先使用未冷却的 Key；当全部 Key 都在冷却中时，仍按轮询顺序兜底尝试。
- **可选客户端鉴权**：支持通过 `ALLOWED_TOKENS`（JSON 字符串数组）配置多个客户端访问 Token；留空或设为 `[]` 则不校验。同时兼容 `Authorization: Bearer <token>` 和 JSON 请求体中的 `api_key` 字段。
- **透明凭据替换**：转发至上游时自动设置 `Authorization: Bearer <upstream-key>`；若客户端 JSON 请求体包含 `api_key` 字段，会一并替换为当前选中的上游 Key。
- **通用路由透传**：支持 `GET` / `POST` / `PUT` / `DELETE` / `PATCH` 透传到上游 `BASE_URL`，保留查询参数、`Content-Type`（默认 `application/json`）和 `X-Client-Name`（默认 `tavily-proxy`）。
- **健康检查与 Key 状态**：提供 `GET /health` 查看上游地址、Key 总数、下次轮询索引、脱敏后缀及剩余冷却时间。

## 环境要求

- Python 3.10+（Docker 镜像基于 `python:3.12-slim`）
- 或 Docker / Docker Compose

## 配置说明

参考 [.env.example](.env.example)：

```env
# 客户端校验 Token 列表（可选：留空或设为 [] 表示不校验客户端 Token）
ALLOWED_TOKENS=["client-token-1","client-token-2"]

API_KEYS=["tvly-key-1","tvly-key-2","tvly-key-3"]
BASE_URL="https://api.tavily.com"

# 可选参数
GLOBAL_THROTTLE_INTERVAL=0.5
KEY_THROTTLE_INTERVAL=1.0
COOLDOWN_SECONDS=60.0
REQUEST_TIMEOUT=60.0
LOG_LEVEL=INFO
```

| 变量 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `API_KEYS` | 是 | - | 上游 Tavily API Key 列表（JSON 字符串数组，不能为空，自动去重，启动时随机打乱一次顺序） |
| `ALLOWED_TOKENS` | 否 | `[]` | 允许访问代理的客户端 Token 列表（JSON 字符串数组）；留空或 `[]` 时不校验 |
| `BASE_URL` | 否 | `https://api.tavily.com` | 上游 Tavily API 地址，自动去除首尾引号与末尾 `/` |
| `GLOBAL_THROTTLE_INTERVAL` | 否 | `0.5` | 全局最小发送间隔（秒）；`0` 表示禁用 |
| `KEY_THROTTLE_INTERVAL` | 否 | `1.0` | 单 Key 最小发送间隔（秒）；`0` 表示禁用 |
| `COOLDOWN_SECONDS` | 否 | `60.0` | 基础冷却时长（秒）；`403`/`429` 使用 `1×`，`401`/`402`/`432`/`433` 使用 `10×` |
| `REQUEST_TIMEOUT` | 否 | `60.0` | 上游请求超时时长（秒） |
| `LOG_LEVEL` | 否 | `INFO` | 日志级别（`DEBUG` / `INFO` / `WARNING` / `ERROR` / `CRITICAL`），默认输出带时间戳的业务日志与 `httpx` 上游请求日志 |

> 在 Shell 中直接设置环境变量或使用 `docker run -e` 时，请用单引号包裹 JSON 数组，例如 `-e API_KEYS='["tvly-key-1","tvly-key-2"]'`。

## 部署与启动

项目已通过 GitHub Actions 自动构建并发布公开多架构镜像（支持 `linux/amd64`、`linux/arm64`）至 GitHub Container Registry：

- `ghcr.io/i3dx/tavily-proxy:latest`（每次推送至 `main` / `master` 分支自动更新）
- `ghcr.io/i3dx/tavily-proxy:<version>`（在 GitHub Actions 手动触发并填写版本号时额外生成，例如 `v1.0.0`）

### 方式一：使用预构建镜像（推荐）

#### 1. 拉取镜像

```bash
docker pull ghcr.io/i3dx/tavily-proxy:latest
```

#### 2. 启动容器

参照上方的[配置说明](#配置说明)准备好 `.env` 文件后运行：

```bash
docker run -d \
  --name tavily-proxy \
  --restart unless-stopped \
  -p 127.0.0.1:8080:8080 \
  --env-file .env \
  ghcr.io/i3dx/tavily-proxy:latest
```

也可以不创建 `.env` 文件，直接通过 `-e` 传入：

```bash
docker run -d \
  --name tavily-proxy \
  --restart unless-stopped \
  -p 127.0.0.1:8080:8080 \
  -e API_KEYS='["tvly-key-1","tvly-key-2"]' \
  -e ALLOWED_TOKENS='["client-token-1"]' \
  ghcr.io/i3dx/tavily-proxy:latest
```

### 方式二：Docker Compose（本地构建）

1. 复制配置示例并填写 Key：

```bash
cp .env.example .env
```

2. 构建并启动：

```bash
docker compose up -d --build
```

默认仅绑定本机地址 `127.0.0.1:8080`（见 [compose.yaml](compose.yaml)）。如需对局域网或反向代理开放，请按需调整端口映射。

### 方式三：本地直接构建 Docker 镜像

```bash
docker build -t tavily-proxy .

docker run -d \
  --name tavily-proxy \
  --restart unless-stopped \
  -p 127.0.0.1:8080:8080 \
  --env-file .env \
  tavily-proxy
```

### 方式四：本地运行

服务直接读取进程环境变量（不自动加载 `.env` 文件），请先导出变量再启动：

```bash
pip install -r requirements.txt

export API_KEYS='["tvly-key-1","tvly-key-2"]'
export ALLOWED_TOKENS='["client-token-1"]'
uvicorn app:app --host 0.0.0.0 --port 8080
```

## 接口说明与验证

### 健康检查

无需客户端鉴权：

```bash
curl http://127.0.0.1:8080/health
```

返回示例：

```json
{
  "status": "ok",
  "upstream": "https://api.tavily.com",
  "total_keys": 2,
  "next_index": 0,
  "keys": [
    { "slot": 0, "suffix": "...ey-1", "cooling_remaining_s": 0.0 },
    { "slot": 1, "suffix": "...ey-2", "cooling_remaining_s": 0.0 }
  ]
}
```

### 搜索请求（透传）

使用 `Authorization: Bearer` 鉴权：

```bash
curl http://127.0.0.1:8080/search \
  -H "Authorization: Bearer client-token-1" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "FastAPI latest release"
  }'
```

或在 JSON 请求体中传入 `api_key`（转发上游时会自动替换为真实的 Tavily Key）：

```bash
curl http://127.0.0.1:8080/search \
  -H "Content-Type: application/json" \
  -d '{
    "api_key": "client-token-1",
    "query": "FastAPI latest release"
  }'
```

其他 Tavily 端点（如 `/extract`、`/crawl` 等）均可按相同方式直接请求对应路径。

## 返回与错误处理

- 客户端 Token 校验失败：返回 `401`（`{"detail": "Invalid proxy auth token"}`）。
- 单个 Key 返回 `401` / `402` / `403` / `429` / `432` / `433` 或请求异常：记录冷却并自动尝试下一个 Key。
- 全部 Key 均返回可重试状态码：返回最后一次上游响应的内容与状态码。
- 全部 Key 均发生网络异常（`httpx.HTTPError`）：返回 `502`（`{"error": "Upstream request failed: ..."}`）。
- 其他上游状态码（如 `200`、`400`、`404`、`5xx`）：直接透传上游响应内容、状态码与 `Content-Type`。

## 项目结构

- [app.py](app.py)：FastAPI 应用、配置解析、Key 轮询冷却池与代理转发逻辑
- [.env.example](.env.example)：环境变量配置示例
- [Dockerfile](Dockerfile)：容器镜像构建文件
- [.dockerignore](.dockerignore)：Docker 构建忽略规则，排除本地测试、缓存、环境配置等无关文件
- [.gitignore](.gitignore)：Git 忽略规则
- [compose.yaml](compose.yaml)：Docker Compose 部署配置
- [requirements.txt](requirements.txt)：Python 依赖清单
- `.github/workflows/docker-publish.yml`：GitHub Actions 多架构 Docker 镜像自动构建与推送工作流
- [LICENSE](LICENSE)：国际标准非商业软件许可协议（`PolyForm-Noncommercial-1.0.0` 原文）
- [NOTICE](NOTICE)：强制版权声明（`Required Notice`）与商业授权联系入口

## 安全建议

- 请勿在 `ALLOWED_TOKENS` 中复用真实的上游 Tavily API Key。
- 若需公网暴露，建议配置 `ALLOWED_TOKENS` 并置于启用 HTTPS 的反向代理之后。
- 请勿将包含真实 Key 的 `.env` 文件提交到版本控制。

## 许可证与版权声明

Copyright © 2026 [i3dx](https://github.com/i3dx/tavily-proxy)

本项目基于国际标准的 **PolyForm Noncommercial License 1.0.0**（SPDX 标识：`PolyForm-Noncommercial-1.0.0`）发布，完整协议条款请参阅 [LICENSE](LICENSE)，强制声明请参阅 [NOTICE](NOTICE)。

- **免费开放（非商业用途）**：允许任何个人、学术/教育/公益研究机构免费下载、学习、研究、修改、Fork 及进行**个人非商业自托管使用**。
- **禁止未经授权商用**：未经作者书面商业授权，禁止将本项目（含源码、衍生版与预构建 Docker 镜像）用于任何商业用途或盈利活动（包括但不限于收费 API 中转、SaaS 托管、按量计费、账号/额度转售、集成到商业/付费产品中分发，或企业生产商业运营）。
- **分发与署名要求**：任何再分发或衍生版本都必须完整保留 [LICENSE](LICENSE) 与 [NOTICE](NOTICE) 中的 `Required Notice` 版权声明。
- **商业授权联系**：如需商业使用或企业级授权，请通过 [GitHub Issues](https://github.com/i3dx/tavily-proxy/issues) 联系作者。
