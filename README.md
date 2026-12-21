# LearningAgent · LearnFlow Research

面向跨学科研究生的个人科研助手。登录后，从一个研究问题出发，比较近期发文趋势，检索论文，保存到个人知识库，再回到论文原文核对证据。

## 科研工作台

| 入口 | 可以完成的工作 |
|---|---|
| 热点分析 `/` | 输入关键词或选择示例，按发文量、增幅查看主题。点击「看论文」沿用相同的时间和主题筛选 |
| 文献检索 `/search` | 按题名、摘要关键词或 DOI 搜索 OpenAlex，展开摘要查看中文介绍、对照原文，查看开放 PDF 链接并收藏 |
| 论文精读 `/reader` | 上传文本型 PDF 或给题录关联已有 PDF，阅读分段文本、选择段落提问、查看原文页码、保存笔记 |
| 个人知识库 `/library` | 筛选阅读状态、作者、标签和笔记。勾选最多六篇，通过关键词和向量检索组合查找证据 |
| 选题探索 `/ideas` | 对所选文献提出候选问题、检索词和验证步骤 |
| 综述生成 `/review` | 根据所选文献生成有来源编号的草稿，可复制正文与出处 |
| 科研对话 `/chat` | 结合选中的资料持续追问，可查询已连接的 Zotero 个人文献库 |

## 界面预览

### 热点分析

输入研究关键词，选择时间范围。首页也会列出关注的方向和最近读过的论文。

![研究热点发现首页，展示近 90 天的分析选项、关注的关键词和继续阅读入口](docs/public/images/research-home.png)

### 文献检索

以 `federated learning` 为例，在 OpenAlex 检索论文，按年份和刊会筛选结果，再收藏到知识库。

![联邦学习文献检索结果，展示期刊、作者、被引次数和查找 PDF 的入口](docs/public/images/literature-search.png)

### 论文精读

关联 PDF 后，选中左侧的原文段落，就能在右侧限定提问范围、记录疑问，或按页码回到原文核对。

![论文精读页，左侧选中 PDF 第 2 页的段落，右侧显示阅读助手和笔记区](docs/public/images/paper-reader.png)

### 个人知识库

按题名、作者、标签或笔记查找收藏，勾选最多六篇文献，围绕同一个问题比较各篇的证据。

![个人科研知识库，展示已关联 PDF 的题录、阅读状态和跨文献提问区](docs/public/images/research-library.png)

### 科研对话

选择论文或学习资料，从「读懂一篇论文」或「比较多篇论文」开始提问。连接 Zotero 后，还能查询个人收藏。

![科研助手的新对话页面，展示最近对话、提问示例和资料选择入口](docs/public/images/research-chat.png)

## 数据来源与使用说明

**数据范围。** 热点与检索使用 OpenAlex，后端需能通过 HTTPS 访问 `api.openalex.org`。可在根目录的 `.env` 设置 `OPENALEX_API_KEY` 后重启后端，基础查询可以先不填。检索词会发给 OpenAlex。趋势按 UTC 昨日往前两个等长窗口统计，支持 30、90、365 天。关键词匹配标题和摘要，统计未撤稿的文章和会议论文（`article` 和 `conference-paper`），比较本期前 100 个主主题，展示排序前 12 项。任一期不足 5 篇或上期统计不完整时不报告增幅。收录延迟和关键词选择都会影响结果。后端进程缓存查询 6 小时，本机关注列表按账户存于浏览器。

**按刊会和年份检索。** 输入期刊或会议名称，从 OpenAlex 返回的候选项中选择最多 5 个来源，可同时限定关键词、类型和年份（如 `2024` 或 `2021-2024`）。选定来源后可以留空关键词。后端在分页前按主来源 ID 筛选，多个来源取并集。没有匹配到主来源的论文可能遗漏。也可以从结果卡片点击「只看该期刊」或「只看该会议」。完整 DOI 直接查找，不套用上述过滤。检索结果与精读页的「谷歌学术」链接仅在点击时打开按论文标题查询的外部页面。

**中文摘要介绍。** 点击「展开摘要」时，中文摘要直接展示。其他语言的摘要按需调用已配置的模型生成中文介绍，可能产生模型费用。可点「查看原文」核对。模型未启用或生成失败时显示原摘要。服务进程最多缓存 512 条成功结果，重启后清空。

**获取 PDF。** 文献检索结果和精读页提供「打开原文 PDF」按钮。在新页面下载后，回到精读页上传或关联本地 PDF。没有开放直链时，按钮会引导至论文页或 OpenAlex 查找全文，能否下载取决于来源和访问权限。

**阅读与生成。** 仅有题名时需补充 PDF，只有摘要时仅依据摘要。精读和草稿最多从所选文献均匀抽取 24 个片段，问答最多选取 8 个片段。引用可定位分段文本或原文，旧 PDF 可能只有章节页码范围。模型返回的来源编号会检查是否存在，结论仍需要对照原文确认。选题探索和综述生成不会自动进行全领域查新。

**模型配置。** 不配置模型也能检索、收藏、读原文、保存笔记和查找相关段落。开启下文的 AI 配置后可以生成解读、选题和综述。启用外部模型时，PDF 导入的知识提取、问答和生成可能会向模型服务发送文献内容并产生费用。请确保有权处理对应资料。收藏、标签和笔记使用现有账户与资料表，已有数据库在迁移版本 0010 时无需额外迁移。

## 原有学习工具

展开侧栏的「学习工具」，可进入学习仪表盘（`/dashboard`）查看掌握度与复习任务，也可以导入笔记、网页、GitHub 仓库或 PDF，进行自测，回顾薄弱点，并在知识图谱中追溯概念的原始证据。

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

其他配置先保留模板原值。`hashing` 不下载向量模型，适合先跑通流程；它主要按词面特征检索，不能代表 AI 语义检索的效果。请在登录后的「API 设置」中填写个人密钥，不要把密钥写进源码或前端环境变量。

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

1. 打开 **我的账户**，点「注册」，填写邮箱、至少 8 位密码和显示名称。这里创建的是本地 LearnFlow 账户，不是 GitHub 或模型服务账户。
2. 登录后进入热点分析。点击「城市热岛」再点「看论文」，即可收藏并精读。若要体验原学习流程，展开「学习工具」进入「资料导入」。先填一个标题，点击「填入示例」，再点「保存并提取 Concept」。Concept 就是知识点。也可以直接粘贴你自己的学习笔记。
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

登录后打开侧栏的 [API 设置](http://127.0.0.1:3000/settings)，也可以从「我的账户」进入。每个服务都可以单独测试、保存、替换或移除。个人密钥优先于服务器默认值，保存后对新请求生效。测试连接只检查访问权限，不会自动保存。

| 服务 | 填写内容 | 用途 |
| --- | --- | --- |
| DeepSeek | [API Key](https://platform.deepseek.com/api_keys) | 科研对话、论文阅读、资料解析和自测。个人密钥只发往 DeepSeek 官方接口，模型由 `DEEPSEEK_MODEL` 指定。测试读取模型列表，实际调用可能产生费用。 |
| GitHub | [个人访问令牌](https://github.com/settings/personal-access-tokens) | 在「资料导入」提交仓库链接。建议只授权目标仓库的 Contents 读取权限。测试验证身份，具体仓库仍需单独授权。 |
| Zotero | [数字用户 ID 和 API Key](https://www.zotero.org/settings/keys) | 允许读取个人在线文献库。在科研对话中按标题、作者或年份查询题录和摘要。每次工具调用最多返回 5 条，不读取附件全文。 |

AI 阅读与对话需要管理员在后端启用 `AGENT_ENABLED=true`，个人 Zotero 查询还需 `AGENT_RUNTIME_BACKEND=harness`。修改服务器环境变量后重启后端。已有的服务器 `DEEPSEEK_API_KEY` 和 `GITHUB_TOKEN` 仍可作为默认值。使用 AI 时，相关资料片段或检索结果会提供给模型服务。移除密钥不会删除已导入的资料和对话，也不会在服务商处撤销密钥。

**部署提示**　已有数据库请先备份，更新依赖后在项目根目录执行 `PYTHONPATH=backend python -m alembic upgrade head`。个人密钥按账户加密存储，接口不返回明文。开发环境首次使用时自动生成 `data/integrations.key`。生产环境请通过 `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` 生成一次，并将同一份 `INTEGRATION_ENCRYPTION_KEY` 安全提供给 API 与所有 Worker。单独备份加密密钥，丢失后需重新填写个人凭据。远程部署请使用 HTTPS。

进入「科研对话」后，可以试试以下问题。

- 询问「在我的 Zotero 收藏里搜索标题包含 Transformer 的论文，并根据摘要总结。」
- 询问「根据我的掌握度和复习记录，今天应该复习什么？」
- 询问资料内容时，先在输入框上方选择已经导入完成的资料，再提问。每次最多选择 10 份。
- 可在同一对话中连续追问。助手最多参考最近 5 轮历史，资料较长时会减少带入的内容。追问更早的细节时，请补充论文名或关键词。更换资料时请开始新对话。

应用不设每日提问次数上限，每次提问单独计算执行预算。默认每次最多调用 20 次工具、请求 16 次模型，累计预算为 256,000 Token，最长执行 180 秒。模型服务商的余额与限流仍然适用。

默认 `MCP_ENABLED=false`，可以先只用自己的本地学习资料。页面配置的 Zotero 在线检索和 GitHub 仓库导入均无需 MCP。个人 Zotero 配置生效时会替代同名 MCP 工具，切换文献库后请新建对话。更丰富的 MCP 工具可另行接入，配置方法见[进阶指南](docs/public/advanced.md#mcp-外部工具)。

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
| Chat 提示 Agent 未开启 | 在根目录 `.env` 设 `AGENT_ENABLED=true`，重启后端后在「API 设置」中添加个人密钥 |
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
