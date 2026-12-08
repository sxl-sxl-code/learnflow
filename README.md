# LearningAgent · LearnFlow

一个把「读资料 → 提取知识点 → 做题 → 记录薄弱点 → 安排复习」串起来的学习助手。项目目录叫 LearningAgent，网页和 Python 包使用 LearnFlow 这个名字。

你可以粘贴笔记、上传文本型 PDF、导入网页或 GitHub 仓库，再查看知识关系图和学习记录。配置模型后，还可以在 Chat 中围绕自己的资料提问，并查看回答来源。

**第一次使用建议先运行无 Key 的本地演示，再开启 AI。** 无 Key 时，默认学习流程使用固定规则提取知识点、出题和评分，便于检查流程；Chat Agent 需要真实模型。项目处于实验阶段，生成内容和评分需要自行核对。

## 界面预览

以下截图展示学习记录、问答、掌握度跟踪和知识关系图。截图中的数据用于界面展示，实际内容取决于自己的学习记录；Chat 需要配置模型，Zotero 文献检索还需额外配置 MCP。

### 学习仪表盘 · Dashboard

集中查看知识点数量、平均掌握度、近期复习记录和接下来的复习任务。

![LearnFlow 学习仪表盘：知识点掌握度与待复习任务](docs/public/images/dashboard.png)

### 学习助手 · Chat

围绕学习资料和个人学习记录提问，查看回答附带的参考来源。图中展示接入 Zotero 后的文献检索与解读。

![LearnFlow 学习助手：Zotero 文献问答与参考来源](docs/public/images/chat.png)

### 学习记录 · Learn

粘贴笔记、导入网页或 GitHub 仓库，也可以上传 PDF，将资料纳入知识点提取与后续学习流程。

![LearnFlow 学习记录：笔记输入与网页、GitHub 导入入口](docs/public/images/learn.png)

### 记忆与薄弱点 · Memory

按知识点查看掌握度、回答记录和需要改进的理解，帮助确定下一步复习内容。

![LearnFlow 记忆卡片：掌握度、答题记录与误区提示](docs/public/images/memory.png)

### 知识关系图 · Concept Map

查看知识点之间的连接，搜索概念、筛选薄弱点，并通过节点查看关联概念和原始资料证据。

![LearnFlow 知识关系图：概念连接、薄弱点筛选与详情面板](docs/public/images/concept-map.png)

## 你需要准备什么

以下命令适用于 **Linux、macOS 或 Windows 的 WSL2 Ubuntu**。Windows 用户请在 WSL 终端执行，并让 Docker Desktop 开启 WSL 集成。

| 工具 | 要求 | 它负责什么 |
| --- | --- | --- |
| Python | **3.11** | 运行后端，也就是处理数据和学习逻辑的程序 |
| Node.js / npm | 建议 **Node.js 22**，npm 随其安装 | 运行浏览器里看到的网页 |
| Docker + Compose | 支持 `docker compose` 命令 | 运行数据库和 Redis，省去手动安装服务 |
| Git | 使用 Git 下载时需要；也可下载 ZIP | 下载和管理源码 |

先安装这些工具，启动 Docker，再打开终端检查：

```bash
python3.11 --version
node --version
npm --version
docker --version
docker compose version
```

预期 Python 输出 `3.11.x`，Node 输出 `v22.x`，其余命令能显示版本。如果提示 `command not found`，先安装对应工具，再重新打开终端。

## 从下载到打开网页

### 1. 下载源码，进入项目文件夹

在 GitHub 项目页点 **Code → Download ZIP** 并解压，或使用该页面提供的 Git 地址克隆。然后在终端进入解压后的文件夹。例如下面的路径需要替换成你自己的：

```bash
cd "你的项目目录"
ls
```

能看到 `README.md`、`backend`、`frontend` 和 `pyproject.toml` 就是进入了正确位置。后文的「项目根目录」都指这个文件夹；代码块中以 `#` 开头的行是说明。

### 2. 安装后端依赖

在项目根目录依次执行：

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[test]'
cp .env.example .env
```

`.venv` 是这个项目独立使用的 Python 环境。以后新开终端运行 Python 命令时，都先进入项目根目录，再执行 `source .venv/bin/activate`。

`.env` 是只保存在你电脑上的配置文件。**如果已经有 `.env`，跳过复制这一步，避免覆盖自己的配置。** 在编辑器中打开它，把下面四项设成：

```dotenv
DEEPSEEK_API_KEY=
EMBEDDING_PROFILE=hashing
AGENT_ENABLED=false
MCP_ENABLED=false
```

其他配置先保留模板原值。`hashing` 不下载向量模型，适合先跑通流程；它主要按词面特征检索，不能代表 AI 语义检索的效果。不要把 Key 填进源码或前端配置。

### 3. 启动数据库

继续在同一个终端、项目根目录执行：

```bash
docker compose up -d postgres redis
docker compose ps
```

第一次会下载镜像，可能需要几分钟。等 `postgres` 和 `redis` 显示 `healthy` 后执行：

```bash
python -m alembic upgrade head
```

这一步会建立数据库里的表。看到迁移完成且没有报错即可。开发数据库使用本机 **5433** 端口，Redis 使用 **6379**；这里的演示密码只适合本机开发。

### 4. 启动后端，保留这个终端

```bash
python -m uvicorn app.main:app --app-dir backend --reload --host 127.0.0.1 --port 8010
```

看到 `Uvicorn running on http://127.0.0.1:8010` 和 `Application startup complete` 后，打开：

- <http://127.0.0.1:8010/docs>：API 调试页面，能打开说明后端在运行。
- <http://127.0.0.1:8010/api/v1/health/ready>：查看服务是否准备好。

这个终端不要关闭；按 `Ctrl+C` 会停止后端。

### 5. 新开第二个终端，启动网页

在新终端进入同一个项目根目录，再执行：

```bash
cd frontend
npm ci
cp .env.local.example .env.local
npm run dev -- --hostname 127.0.0.1 --port 3000
```

已有 `frontend/.env.local` 时跳过复制。前端默认连接 `http://127.0.0.1:8010/api/v1`，与上一步对应。首次安装依赖和编译页面需要等待。

看到服务就绪后，打开 **<http://127.0.0.1:3000>**。以后使用都保持这个地址，避免在 `localhost` 和 `127.0.0.1` 之间切换导致浏览器登录状态不一致。

### 当前电脑的常驻运行（Windows + WSL）

这台电脑已单独安装本机常驻配置，日常直接打开 <http://127.0.0.1:3000> 或双击桌面 **LearningAgent**。不需要重复执行前面的开发启动命令，也不需要一直开着终端。前后端由 WSL 用户 systemd 管理，Windows 的 **LearningAgent Local** 任务负责保持 WSL 会话。

2026-12-08 已修复启动任务退出后不能恢复的问题：保留登录触发，增加解锁延迟 10 秒、睡眠唤醒延迟 15 秒的恢复触发；Windows 保活进程遇到 WSL 异常退出会每 15 秒重试。WSL 用户管理 socket 缺失时，桌面入口会等待初始化，必要时只重启当前用户的服务管理器。systemd 服务本身不会让 WSL 实例一直存活，保活需要 Windows 侧的运行进程，见 [微软说明](https://learn.microsoft.com/en-us/windows/wsl/systemd)。

已验证后端异常退出后由 systemd 自动恢复，保活子进程异常退出后由 Windows 入口自动重建；前端及后端就绪检查均返回 200。验证没有实际重启 Windows 或让电脑进入休眠，登录、解锁和唤醒触发已检查为启用。

本机脚本和验证结果位于 Git 忽略的 `.tools/local_runtime/`，不随仓库分发；旧任务及 Windows 入口脚本已备份到 `%LOCALAPPDATA%\LearningAgent\backup-*`。在这台机器上，可从项目根目录检查：

```bash
.venv/bin/python .tools/local_runtime/control.py status
```

桌面 **LearningAgent Stop** 会停止当前服务及保活任务，之后登录、解锁或唤醒会重新恢复。若需要持续停用，请在 Windows 任务计划程序中禁用 **LearningAgent Local**。电脑关机或休眠期间本机服务不可用；恢复后仍需等待 WSL、Docker 和数据库就绪。

## 第一次怎么用

1. 打开 **Account**，点「注册」，填写邮箱、至少 8 位密码和显示名称。这里创建的是本地 LearnFlow 账户，不是 GitHub 或模型服务账户。
2. 登录后进入 **Learn**。先填一个标题，点击「填入示例」，再点「保存并提取 Concept」。Concept 就是知识点。也可以直接粘贴你自己的学习笔记。
3. 保存完成后到 **Quiz** 点「生成 Quiz」，用自己的话回答，再点「提交全部答案」。Quiz 就是小测验；先有学习记录，才能围绕它出题。
4. 到 **Dashboard** 看学习概况，到 **Memory** 看错误和薄弱点，到 **Concept Map** 看知识点之间的关系。图中可以缩放、拖拽、搜索节点和查看原文片段。
5. 跑通后，再尝试 Learn 页的「上传并提取 Concept」或网页 URL 导入。PDF 需要有可复制的文字，当前不支持扫描件 OCR；默认最大 20 MB。GitHub 可选 Tutorial（偏文档）或 Deep Dive（包含源码和测试）。

无 Key 演示中的回答和分数由固定规则产生。它用于体验页面与数据流，不能据此判断真实模型能力或自己的实际掌握程度。

网页导入遇到需要浏览器渲染的站点时，还需要在后端的虚拟环境安装 Chromium：

```bash
python -m playwright install chromium
```

Linux 如提示缺少系统库，可按 Playwright 报错提示安装系统依赖；普通笔记演示不需要浏览器组件。

## 开启 AI 和 Chat（可选）

先从模型服务方取得自己的 DeepSeek API Key，并确认账户可用。在根目录的 `.env` 中填写：

```dotenv
DEEPSEEK_API_KEY=在这里填写你自己的Key
AGENT_ENABLED=true
```

保留模板中的 `LLM_PROVIDER=deepseek`；`DEEPSEEK_BASE_URL` 和 `DEEPSEEK_MODEL` 应与自己的服务账户匹配。上面的中文是占位提示，不能原样保留。真实请求可能产生费用。

在后端终端按 `Ctrl+C`，重新执行第 4 步的启动命令，让新配置生效。然后进入 **Chat**：

- 询问「根据我的掌握度和复习记录，今天应该复习什么？」
- 询问资料内容时，先在输入框上方选择已经导入完成的资料，再提问。每次最多选择 10 份。
- 可继续追问，并展开回答来源。需要更换资料或达到当前六轮上下文限制时，开始新对话。

默认 `MCP_ENABLED=false`，可以先只用自己的本地学习资料。Zotero 和 GitHub MCP 是额外接入，配置方法见[进阶指南](docs/public/advanced.md#mcp-外部工具)。

当前 Chat 会在一次任务完成后返回回答，尚无逐字输出。对话按账户临时保存在当前浏览器标签页，退出登录会清除本标签页缓存。没有相关资料时，Agent 可能明确提示证据不足。

如需更好的中文语义检索，参见[向量模型配置](docs/public/advanced.md#向量模型)。首次使用建议从 `bge-small-zh` 开始；切换已有数据使用的模型后，需要重建索引。

## 以后怎么启动、停止

依赖只需首次安装或版本变化后重新安装。以后每次使用：

1. 启动 Docker，在项目根目录执行 `docker compose up -d postgres redis`。
2. 后端终端进入项目根目录，执行 `source .venv/bin/activate`，再执行第 4 步的启动命令。
3. 前端终端进入 `frontend`，执行第 5 步的 `npm run dev` 命令。

停止时，分别在前后端终端按 `Ctrl+C`，再从项目根目录执行：

```bash
docker compose stop
```

停止服务会保留数据库和学习记录。不要执行 `docker compose down -v`，除非你明确要删除数据库卷和其中的数据。

## 常见问题

| 现象 | 检查和处理 |
| --- | --- |
| `python3.11` 找不到 | 安装 Python 3.11，重新打开终端；仅有 Python 3.12 或 3.13 不满足当前依赖要求 |
| Docker 无法连接 | 先启动 Docker Desktop 或 Docker 服务；WSL 用户检查 Docker 的 WSL 集成 |
| `5433` 或 `6379` 被占用 | 先停止占用端口的服务；若改 Compose 的主机端口，根目录 `.env` 中的数据库或 Redis 地址也要同步改 |
| `8010` / `3000` 被占用 | 关闭之前启动的开发进程后重试；前后端端口需要与 API 地址、CORS 配置一致 |
| 数据库连接失败或没有表 | 检查 `docker compose ps`，等待数据库 healthy；从根目录激活虚拟环境后重新执行迁移命令 |
| 提示 `No module named app` | 确认已激活 `.venv` 并执行过 `pip install -e '.[test]'`；后端启动命令保留 `--app-dir backend` |
| 页面显示 Failed to fetch | 检查后端终端和 `/docs`；检查 `frontend/.env.local` 的 API 地址，修改后重启前端 |
| Chat 提示 Agent 未开启 | 在根目录 `.env` 设 `AGENT_ENABLED=true`，填写真实 Key 并重启后端 |
| 模型报认证、余额或模型错误 | 检查自己的 Key、账户余额及 `DEEPSEEK_MODEL`；不要把带 Key 的配置或截图贴到公开 Issue |
| 一直下载模型、内存不足 | 初次演示改为 `EMBEDDING_PROFILE=hashing`；语义检索可选较小模型，旧数据需重建索引 |
| 没有 Quiz、图谱或学习记录 | 先登录并在 Learn 保存内容；不同账户的数据互相隔离 |

## 项目文件怎么分

```text
backend/app/           后端：账户、导入、检索、学习流程、Agent 和 MCP
backend/tests/         自动化测试与固定样例
frontend/              网页源码及 npm 依赖锁定文件
alembic/               数据库结构迁移
configs/               通用配置、提示词和不含凭证的 MCP 示例
datasets/agent/        手写的离线 Agent 测试集
datasets/evaluation/   合成的离线评测资料
scripts/               启动辅助、索引重建和评测脚本
docs/public/           可公开的进阶与仓库说明
docs/public/images/    README 使用的界面截图
.env.example           本地开发配置模板
.env.production.example 部署配置模板
```

`.env`、私人资料、数据库文件、模型权重、日志、运行报告、生成的评测集和私人笔记均留在本地，由 `.gitignore` 排除。本地调试截图放在被忽略的 `logs/` 或 `reports/` 中；用于 README 展示的界面截图统一存放在 `docs/public/images/`，随仓库发布。Docker 构建会排除这些本地数据和文档图片。公开仓库提供源码、通用模板、固定离线样例和界面预览，不包含学习账户凭证、上传资料文件或 API Key。

更多说明：[进阶配置、MCP、评测与部署](docs/public/advanced.md) · [文件公开范围与 Git 历史注意事项](docs/public/repository.md)

知识图谱的实体去重、多来源证据、可靠性和历史审计见[图谱数据质量指南](docs/public/graph-quality.md)。更新此版本前，已有 PostgreSQL 数据库需备份并执行 `python -m alembic upgrade head`；不会自动合并或删除历史概念。

## 开发者验证

在项目根目录激活虚拟环境后：

```bash
python -m pytest -q
python scripts/eval_grounded_quiz.py --all --offline --runs 1
python scripts/eval_adaptive_planning.py --all --offline --runs 1
python scripts/bench_incremental_index.py --all --offline --runs 1
python scripts/eval_workflow_reliability.py --all --offline --runs 1
```

离线评测使用合成资料和隔离数据库，不调用付费模型。PostgreSQL 专项测试需配置独立测试数据库，未配置时跳过。输出写入被忽略的 `reports/`。

前端检查在 `frontend` 中执行：

```bash
npm run lint
npm run typecheck
npm run test:graph
npm run build
```

后端 API 的详细参数可在本地 `/docs` 查询。开发者进阶选项请按需启用，不影响首次无 Key 演示。
