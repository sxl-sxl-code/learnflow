# LearnFlow 进阶指南

首次使用请先完成根目录 [README](../../README.md) 的本地演示。以下命令除前端检查外，均在项目根目录、已激活的 Python 3.11 虚拟环境中执行。

## 向量模型

向量模型负责把资料转换成可检索的数字表示；它与生成回答的 DeepSeek 是两套配置。

| `EMBEDDING_PROFILE` | 实现 / 模型 | 维度 | 适用场景 |
| --- | --- | --- | --- |
| `hashing` | 本地词面特征 | 1536 | 无下载演示与离线测试 |
| `bge-small-zh` | `BAAI/bge-small-zh-v1.5` | 512 | 较轻量的中文语义检索 |
| `bge-base-zh` | `BAAI/bge-base-zh-v1.5` | 768 | 中文语义检索 |
| `bge-m3` | `BAAI/bge-m3` | 1024 | 多语言检索，资源需求更高 |

模型预设在 [embedding_profiles.json](../../backend/app/config/embedding_profiles.json)。模板默认是 `bge-m3`，README 的首次演示要求在本机 `.env` 改为 `hashing`。

使用 BAAI 模型前安装额外依赖：

```bash
python -m pip install -e '.[embeddings]'
```

在 `.env` 中选择预设，例如：

```dotenv
EMBEDDING_PROFILE=bge-small-zh
EMBEDDING_DEVICE=cpu
EMBEDDING_BATCH_SIZE=8
EMBEDDING_MAX_LENGTH=1024
```

首次使用会下载权重，需要网络和足够的磁盘、内存。本地 BAAI 推理不需要 embedding API Key。可用 `EMBEDDING_CACHE_DIR` 指定缓存位置，用 `EMBEDDING_REVISION` 固定模型版本。离线运行且已下载模型时可设 `EMBEDDING_LOCAL_FILES_ONLY=true`。

已有资料更换模型时，先暂停导入，保证 API、worker 和重建任务使用相同配置，然后执行：

```bash
python -m alembic upgrade head
python -m scripts.reindex_embeddings
```

完成后重启后端及 worker。重建保留资料和分块 ID，不重新抓取原文。不同向量空间不能直接混合使用；模型加载失败不会自动改用 hashing。

远程向量服务可通过 `EMBEDDING_PROVIDER=openai-compatible`、`EMBEDDING_BASE_URL`、`EMBEDDING_MODEL`、`EMBEDDING_DIMENSIONS` 和 `EMBEDDING_API_KEY` 配置。显式字段会覆盖预设，切换时应删除旧的覆盖项。

## Agent 与 Quiz 工作流

`AGENT_ENABLED=true` 启用 Chat 使用的 Agent API；`AGENT_RUNTIME_BACKEND=harness` 是默认执行方式。模型通过工具读取当前账户授权的学习记录和所选资料。

Quiz 独立使用 `LEARNING_WORKFLOW_BACKEND`，默认 `legacy`。如需节点追踪、有限重试、预算和 Checkpoint，可改为 `langgraph`。

开发环境默认 `WORKFLOW_CHECKPOINTER=memory`，进程结束后内存中的检查点会丢失。生产启用 Agent 或 LangGraph 时必须设置为 `postgres`，并初始化持久化表：

```bash
python scripts/workflow_checkpoints.py setup
```

Agent 默认每次提问最多调用 20 次工具、请求 16 次模型，累计预算为 256,000 Token，最长执行 180 秒。每次模型请求前预留用量，收到完整用量后按实际值结算。未返回完整用量的请求保留预估值。应用不设每日提问次数上限，真实模型请求可能产生费用。可在 `.env` 中覆盖 [settings.py](../../backend/app/config/settings.py) 的默认值。

主要接口均以 `/api/v1` 为前缀，登录后使用服务返回的 Bearer token。账户、导入、知识图谱、Quiz 和 Agent 参数请在运行中的 `/docs` 查看。Agent 使用 `POST /agent/runs` 创建任务、`GET /agent/runs/{run_id}` 查询；恢复请求时保持请求体和 `Idempotency-Key` 相同。

## MCP 外部工具

MCP 允许 Agent 连接额外的文献或代码工具。默认关闭，首次演示无需配置。客户端依赖安装：

```bash
python -m pip install -e '.[mcp]'
cp configs/mcp/servers.example.json configs/mcp/servers.local.json
```

已有本地配置时跳过复制。示例不包含外部 Server 程序，需要另外安装并验证对应版本。查看 [servers.example.json](../../configs/mcp/servers.example.json)、[Zotero Web 示例](../../configs/mcp/zotero-web.example.json) 和 [GitHub HTTP 示例](../../configs/mcp/github-http.example.json)。

在 `servers.local.json` 中只启用需要的 Server，填写可执行文件位置或地址、允许的只读工具和 `owner_user_id`。用户 UUID 可在登录后的 `GET /api/v1/auth/me` 获取。每个 Server 绑定自己的 LearnFlow 账户，不能用示例值代替。

凭证写入本机 `.env` 或进程环境，配置文件通过 `env_from` / `headers_from` 引用变量名：

| 本地环境变量 | 用途 |
| --- | --- |
| `LEARNFLOW_GITHUB_MCP_TOKEN` | stdio GitHub Server 的访问凭证 |
| `LEARNFLOW_GITHUB_MCP_AUTHORIZATION` | HTTP GitHub Server 的完整 `Bearer …` 请求头 |
| `LEARNFLOW_ZOTERO_LIBRARY_ID` | Zotero 在线文献库 ID |
| `LEARNFLOW_ZOTERO_API_KEY` | Zotero 在线文献库访问 Key |

本地 Zotero 模式要求 Desktop API 可从 Server 进程访问；Windows、WSL 和 Docker 内的 `localhost` 可能对应不同环境。Zotero Server 的独立依赖锁定在 [zotero-server.lock](../../configs/mcp/zotero-server.lock)，不要直接混装进应用环境。

先检查工具能否被发现，把 `YOUR_UUID` 换成自己的用户 ID：

```bash
PYTHONPATH=backend python -m scripts.mcp_tools \
  --config configs/mcp/servers.local.json --user YOUR_UUID
```

再在 `.env` 设置并重启后端：

```dotenv
AGENT_ENABLED=true
MCP_ENABLED=true
MCP_CONFIG_PATH=configs/mcp/servers.local.json
```

工具发现成功只说明连接和协议可用，不能保证能读到目标文献或代码。被选中的工具内容可能发给模型服务方；本地配置、个人文献和运行结果均属于私人数据。将 `MCP_ENABLED=false` 并重启即可关闭外部工具。

## 测试与评测

README 列出的测试和离线评测使用固定样例。还可运行不依赖数据库和付费模型的 Harness 演示：

```bash
PYTHONPATH=backend python -m scripts.research_assistant
```

如需真实 Agent / RAG 的模型评测，另安装：

```bash
python -m pip install -e '.[eval]'
python -m scripts.eval_agent_deepeval --help
python -m scripts.eval_rag --help
python -m scripts.eval_batch --help
```

配置在 [configs/evaluation](../../configs/evaluation/)。流程是：生成 pending → 准备审核材料 → 人工核对 → 写入 approved → 正式运行。生成、自动标注、回答和 Judge 可能调用付费模型；先检查命令参数和预算。

生成的 pending、approved、人审记录、资料分块和结果均不随源码提供。首次生成会创建相应文件；空的正式集不能用来报告效果。RAG 评测需使用自己账户真实导入的资料和有效引用 ID。个人数据应留在被忽略的 `datasets/rag/`、`datasets/agent_deepeval/`、`datasets/mcp/` 或 `data/`，不要放入公开的固定离线样例目录。

PostgreSQL 专项测试需要显式配置 `LEARNFLOW_TEST_POSTGRES_URL`，指向单独的测试数据库。不要使用存有学习记录的开发库或生产库。CI 配置见 [agent-evaluation.yml](../../.github/workflows/agent-evaluation.yml)。

## Docker Compose 部署

本地开发的 `docker-compose.yml` 只负责数据库和 Redis。完整部署使用 `docker-compose.production.yml`，包含数据库、Redis、MinIO 对象存储、迁移、API、worker 和前端。

```bash
cp .env.production.example .env.production
```

运行前编辑 `.env.production`：替换所有 `CHANGE_ME`；保证数据库、Redis、MinIO 与对象存储各项凭证一致；填写自己的域名、CORS、可信主机和前端 API 地址。认证签名密钥至少 32 字符，可用下面的命令生成：

```bash
python -c 'import secrets; print(secrets.token_urlsafe(48))'
```

生产配置中的域名和密码是占位示例。公开服务还需要配置域名解析、HTTPS、反向代理和备份，不能直接照搬本地开发密码。确认配置后：

```bash
docker compose --env-file .env.production -f docker-compose.production.yml up -d --build
docker compose --env-file .env.production -f docker-compose.production.yml ps
```

前端 `NEXT_PUBLIC_API_BASE_URL` 在构建时写入浏览器代码，必须是访问者浏览器可达的 API 地址；这个变量不能放密钥。修改它后重新构建前端。默认后端镜像包含 CPU 向量依赖，构建和首次模型加载可能较慢；MCP 客户端需单独启用 `INSTALL_MCP=true` 构建参数，外部 Server 环境另行准备。

## 日志和私人数据

默认用量日志在 `logs/agent.jsonl`，通过 `AGENT_LOG_PATH` 修改，留空可关闭文件输出。生产使用独立的 `agent_logs` 卷。日志记录 token、请求次数和耗时；缺失 usage 不代表零消耗。

数据库、Checkpoint、工具返回、导入原文和浏览器截图可能含私人内容。日志和结果应保存在 ignore 目录；分享问题时只提供脱敏后的必要片段。文件公开范围见[仓库说明](repository.md)。
