# 知识图谱数据质量与迁移指南

本次优化覆盖概念规范化、关系抽取、来源证据、可靠性、历史审计及 API 展示。保留 PostgreSQL、原有概念 ID、Mastery、Memory、Agent、Quiz 和学习计划的职责划分，没有引入新的图数据库或决策 Agent。

## 原有流程与实际问题

文本学习走 `services/learning.py`，PDF / 网页 / GitHub 走 `services/resource_pipeline.py`。解析器生成 ContentUnit，现有 Embedding 建立资料向量；概念通过 LLM 或规则抽取，分别在两个入口按 `normalized_name` 查找或创建。ResourceConcept / ContentUnitConcept 关联材料与概念，Mastery 和 Memory 继续绑定概念 ID。

原实现存在以下具体问题：

- 名称规范化会直接剥离所有尾部括号，可能丢失语义；缩写、中英文同义词没有别名索引。
- LLM 概念输出仅检查字典和名称，没有严格验证；降级正则会读到代码样例中的人物、变量或示例类。
- 关系枚举已有四种，但每条关系只保存一个片段，唯一约束包含材料 ID；同一语义关系跨材料会重复创建。
- LLM 只需提供一个合法片段 ID，无需给出可核对的原文引用；合法片段 ID 不能证明关系推断正确。
- 规则使用较宽的正则，可能跨越上下文；对前置依赖没有循环检查。来源、自评和系统评分也未区分。
- GitHub 增量删除片段时，会直接删除以该片段为证据的关系，无法保留其他材料的支持。

## 修改后的完整流程

```mermaid
flowchart TD
    A[材料解析为 ContentUnit] --> B[严格 Schema 与概念有效性筛选]
    B --> C[规范名称和已有别名精确匹配]
    C -->|未匹配| D[批量向量召回有限候选]
    D --> E[必要时一次批量 LLM 同义消歧]
    C --> F[复用或创建概念 ID]
    E --> F
    F --> G[概念与材料关联]
    G --> H[有限类型关系抽取或规则降级]
    H --> I[端点、方向、引用、权限、循环校验]
    I --> J[唯一关系与多个来源证据]
    J --> K[实时可靠性与兼容图谱 API]
```

概念与关系抽取默认各最多两次模型尝试；消歧最多一次批量模型调用。合法的空列表会被接受，不会为了凑节点或连线再强行生成结果。语义召回失败会跳过消歧，资料本身的向量化仍遵循原有失败处理，不伪装成成功。

### 实体规范化与消歧

`Concept.name` 继续作为规范显示名称，API 同时返回 `canonical_name`；新增 `aliases`、`category`、`concept_type`，并用 `concept_aliases` 建立租户内别名检索索引。全半角和空白统一，保留 C++、C#、x² 等有语义的符号。括号仅在已知同义对中剥离，不再无条件丢弃限定词。

内置小型可审查词表覆盖 BFS、DFS、GIL、RAG 的常见缩写和中英文名称。精确匹配成功时跳过语义召回。模型刚提出的别名不会直接成为合并已有实体的授权；既有别名和已知词表才参与第一阶段匹配。

未精确匹配时，复用现有 EmbeddingProvider，批量编码新概念定义和最多 128 个近期候选；达到集中配置的相似度阈值后，每个新概念最多保留 3 个候选。相似度只负责召回，只有明确消歧为严格同义才复用 ID，拒绝未知候选 ID 和重复的消歧决定。BFS / DFS、二叉树 / 二叉搜索树、BFS / 二叉树层序遍历具有额外的明确区分；语言作用域、明确的领域及代码实体类型冲突也不会合并。

名称相同但明确属于不同语言或实体类型时，使用带作用域指纹的内部标准名保留独立实体，显示名称保持原文。历史上已经分开的同义概念不会自动合并学习状态；已知同义词可稳定复用其中一个 ID，历史重复项仍交由只读审计报告。

## 关系类型与方向

保留旧类型 `prerequisite_of`，其含义与需求中的 prerequisite 一致。

| 类型 | source → target 的含义 | 方向 |
| --- | --- | --- |
| `prerequisite_of` | source 是学习 target 的前置 | 有向 |
| `is_a` | source 是 target 的一种 | 有向 |
| `part_of` | source 是 target 的组成部分 | 有向 |
| `applies_to` | source 可应用于 target | 有向 |
| `related_to` | 两个概念一般相关 | 无向，端点排序去重 |
| `similar_to` | 两个不同概念相似 | 无向，端点排序去重 |

类型通过 Enum、Pydantic 和数据库约束限定。统一校验租户归属、端点存在性、自环、重复和原文引用。前置关系执行有向环检查；直接相反的种属 / 组成关系会被拒绝。可明确识别的原文谓词还会检查模型返回的类型和方向是否相反；无法机械判断的语义仍不等同于已人工验证。

规则降级将单纯共现记录为低可靠性的 `related_to`；只有同一句中的明确谓词才允许生成较强关系，例如 “DFS requires BFS”“递归终止条件是递归的组成部分”。否定上下文不会被规则推断成正向依赖。无有效关系时允许零连线。

## 证据与可靠性

`concept_relation_evidence` 将逻辑关系与片段证据分离。一条关系可以被多个片段、多个材料支持；`(relation_id, content_unit_id)` 唯一，重复抽取不会重复累加同一片段或提升模型自评。证据记录包括材料、片段、原文、抽取方法、版本、时间、自评和降级原因。

引用只允许原始片段中实际存在的文字，统一全半角、组合字符和空白后验证；不会把 x2 当作 x²。读取时再次核对片段当前内容、片段与材料的对应关系和用户归属。外部用户的材料或失效的引用不会出现在 API 中。

来源方法包括 `llm_extracted`、`rule_based`、`cooccurrence` 和 `legacy`。没有新增人工验证界面，因此没有伪造 `user_verified` 来源。

默认系统评分集中在 Settings：

| 来源 | 基础分 |
| --- | --- |
| LLM 抽取、引用可追溯 | 0.70 |
| 明确谓词规则 | 0.72 |
| 纯共现候选 | 0.25 |
| 未重新审核的历史关系 | 0.35 |

基础分取有效证据中的最高值；基础分至少 0.5 时，每增加一份内容哈希不同的材料加 0.04，最多加三次，最终不超过 0.90。相同内容换名称重复上传不会被视为独立支持，共现关系也不会靠反复出现变成可靠依赖。引用缺少端点上下文时标记歧义，最多 0.35；无有效证据为 0。

这是可配置的启发式分数，不是统计校准概率。LLM 原始自评单独记录在证据的 `model_confidence`，不直接参与系统评分；用户掌握度继续来自原来的 Mastery 表。

`evidence_valid` 仅表示有效来源和对应来源分级；`pending_review`、`legacy_unverified`、`no_evidence`、`conflict` 明确区分待审核、历史、无证据和冲突。可追溯原文不等于语义正确，未对每条关系执行第二次模型语义审查。

### 重复导入与材料删除

同一用户的相同文本和 PDF 复用资料；PDF 已完成时不会再次安排上传处理。网页沿用原有 canonical URL 去重，GitHub 沿用增量文件索引。相同材料再次索引复用片段和已有图谱，避免重复调用模型、重复添加节点、关系和证据。

PostgreSQL 中对同一用户的导入使用行锁串行化实体及关系写入，配合名称、别名、关系和证据唯一约束保证事务一致性。不会锁住其他用户的导入。

片段或材料被删除时，证据外键级联删除，旧的单证据兼容指针置空。仍有其他有效证据时，关系继续存在，API 从实际存活证据重新评分。失去全部证据的逻辑关系保留为可审计记录，不再默认显示为有证据的关系。GitHub 增量删除不再直接抹掉逻辑关系。概念、Mastery、Memory 和学习历史不因关系证据删除而被级联删除；已有学习记录对材料删除的外键保护也保留。

## API 与现有模块边界

`GET /api/v1/concept-graph?user_id=...` 保留原有节点、边、`confidence` 和单个 `evidence` 字段，默认继续返回有有效材料证据的关系。新增：

- 节点：`canonical_name`、`normalized_name`、`aliases`、`category`、`concept_type`。
- 关系：`reliability_score`、`verification_status`、`extraction_method`、`evidence_count`、`independent_source_count`、`evidence_items`。
- 可选 `min_reliability` 参数，默认 0，不强制隐藏低可靠性关系。

边的 `confidence` 作为兼容字段返回系统可靠性；节点的 `confidence` 仍是掌握度评估置信度。前端区分两者，支持别名搜索、新关系箭头、多来源引用、来源标签和较淡的低可靠性边。

学习计划与 Quiz 的修改限于关系来源查询的适配：从有效多来源证据读取前置关系，避免丢失单个兼容指针后误判。原排序公式、出题工作流、掌握度计算、复习优先级公式、Memory 和 Agent 决策链不作重构。

## 数据库迁移与上线步骤

新增迁移 `0010_graph_quality`：增加概念字段及别名表、独立关系证据表、关系来源和状态字段；补录可追溯的历史证据；将相同端点和类型的重复关系归一化为一条逻辑关系，并在证据中保留原 `legacy_relation_id`；关系锚点改为可空且删除时 SET NULL；增加新类型约束及关系唯一约束。

迁移不改概念 ID，不合并概念，不重算或覆盖 Mastery / Memory，也不重写学习历史。历史关系不会被伪装成新模型抽取或人工审核结果。PostgreSQL 事务 DDL 会在迁移失败时回滚。多来源证据无法安全压回旧版单来源格式，因此 downgrade 会明确拒绝；回退应使用迁移前的数据库备份。

本次还修复了迁移链的两个兼容问题：0002 在空库上不能给维度未固定的向量列直接建 HNSW；0007 / 0008 的表存在性判断应限定当前 Schema，不能误用 public 中的同名表。旧库升级测试同时修正了扩展类型的 search_path 和过时的版本断言。

部署时：

1. 暂停资料导入及 worker，对 PostgreSQL 做完整备份，保存当前部署版本和环境配置。
2. 在目标环境激活 Python 环境，从项目根目录运行 `python -m alembic upgrade head`。
3. 将 API 和 worker 一起更新到同一版本，重建并启动前端，避免新旧关系写入方式混跑。
4. 用一个测试账户验证导入、图谱、Quiz 和复习记录，再恢复导入。
5. 如需查看历史质量问题，先执行下面的只读审计，不自动清洗数据。

代码验证使用独立、可丢弃的 PostgreSQL 数据库；没有迁移或清洗实际业务库。

## 历史治理：默认只读

```bash
python scripts/audit_concept_graph.py --user-id YOUR_USER_UUID
```

输出默认在被忽略的 `data/graph-audit/`，可能含私人 ID，不能直接公开。脚本使用只读 PostgreSQL 事务，报告重复 / 已知同义候选、示例实体、无证据或失效引用、非法类型、自环、明确的方向冲突、可能的循环和未审核关系。不会自动在启动时执行，也没有会合并 Mastery 或删除关系的 `--apply` 快捷选项。

歧义实体的历史合并需要后续逐项确认、记录迁移映射并保留恢复方案。当前保持全部原始学习记录，避免擅自平均不同概念的掌握度。

## 修改文件清单

| 范围 | 文件 |
| --- | --- |
| 数据模型 | `backend/app/models/entities.py`、`backend/app/models/__init__.py` |
| 迁移 | `alembic/versions/0010_graph_quality.py`、`0002_pdf_rag.py`、`0007_quiz_workflow.py`、`0008_agent_runs.py` |
| 质量规则与实体匹配 | `backend/app/services/graph_quality.py`、`concept_normalization.py`、`concepts.py` |
| 关系和读取 | `backend/app/services/relations.py`、`concept_graph.py`、`graph_audit.py` |
| 导入和兼容查询 | `backend/app/services/learning.py`、`resource_pipeline.py`、`pdf_ingestion.py`、`github_ingestion.py`、`planning.py`、`quiz.py` |
| Prompt | `backend/app/agents/prompts/concept_extraction.txt`、`relation_extraction.txt` |
| API / 配置 | `backend/app/schemas/api.py`、`backend/app/api/router.py`、`backend/app/config/settings.py`、两个 `.env.*example` 模板 |
| 前端 | `frontend/lib/types.ts`、`frontend/lib/concept-graph/adapter.ts`、`frontend/components/concept-graph/details.tsx`、`frontend/app/concept-map/page.tsx` |
| 审计入口 | `scripts/audit_concept_graph.py` |
| 测试与 CI | `backend/tests/test_graph_quality.py`、`test_graph_postgres.py`、`test_postgres_workflow.py`、`frontend/tests/concept-graph.test.cjs`、`.github/workflows/agent-evaluation.yml` |
| 文档 | `README.md`、本文 |

## 实际验证及限制

实际验证结果：

- 在不含本机 `.env`、私人资料或运行产物的公开源码副本中执行全量回归，**292 passed，0 failed，0 skipped**；包含真实 PostgreSQL 专项测试。
- 新增图谱质量测试 24 项，另有 2 项真实 PostgreSQL 的旧 Schema 迁移 / 并发 / API 验证。
- 独立空数据库从 0001 完整迁移到 0010 成功；旧版关系的两份来源在升级后保留，概念 ID、Mastery 和 Memory 不变。
- 前端 `npm run lint`、`npm run typecheck`、`npm run test:graph` 和隔离构建目录下的 `npm run build` 均通过；新增新类型箭头及多来源原文适配测试。
- 两个环境模板可以通过 Settings 解析；公开文件扫描未发现 API token、私钥、JWT 或个人主目录路径。日志、原始需求笔记和测试产物仍被忽略。

测试覆盖同义词复用、易混概念不误合并、短概念与代码示例筛选、类型与方向、重复导入、多来源证据、模型伪造引用、依赖循环、删除证据、租户隔离、掌握度保留及 API 兼容，并在真实 PostgreSQL 中验证旧 Schema 迁移和并发约束。

这些是确定性固定样例和协议回归，不是对真实模型质量的人工标注实验。未报告有效概念比例、语义关系准确率或学习收益提升；也未使用私人资料进行付费模型评测。语义召回只覆盖配置上限内的近期候选，语言和符号消歧仍有限，后续可用审核数据校准词表、阈值及评分规则；当前不提供 GraphRAG、多跳推理或自动历史实体合并。
