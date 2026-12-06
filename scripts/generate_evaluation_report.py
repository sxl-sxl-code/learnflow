"""Build the report and interview material strictly from saved experiment artifacts."""
import argparse
import json
from pathlib import Path
import statistics
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]


def number(value, digits=2):
    return "N/A" if value is None else f"{value:.{digits}f}"


def percent(value):
    return "N/A" if value is None else f"{value * 100:.2f}%"


def table(headers, rows):
    return "| " + " | ".join(headers) + " |\n|" + "|".join("---" for _ in headers) + "|\n" + "\n".join(
        "| " + " | ".join(map(str, row)) + " |" for row in rows) + "\n"


def read_run(base, name):
    directory = base / name
    result = json.loads((directory / "results.json").read_text())
    if result["metadata"]["mode"] != "offline_mock":
        raise ValueError("This report separates offline results; do not mix live runs into these directories")
    cases = [json.loads(line) for line in (directory / "cases.jsonl").read_text().splitlines()]
    if len(cases) != result["metadata"]["sample_count"]:
        raise ValueError("case count does not match run metadata")
    return result, cases, {r["config"]: r for r in result["metrics"]}


def test_summary(path):
    if not path.exists(): return "N/A（未提供测试产物）"
    suites = list(ET.parse(path).getroot().iter("testsuite"))
    total = sum(int(s.get("tests", 0)) for s in suites)
    failed = sum(int(s.get("failures", 0)) + int(s.get("errors", 0)) for s in suites)
    skipped = sum(int(s.get("skipped", 0)) for s in suites)
    return f"{total - failed - skipped} passed，{skipped} skipped，{failed} failed"


def mean(rows, key):
    values = [r[key] for r in rows if r.get(key) is not None]
    return statistics.mean(values) if values else None


def generate(base):
    grounded, gcases, g = read_run(base, "grounded_quiz")
    planning, pcases, p = read_run(base, "adaptive_planning")
    indexing, icases, i = read_run(base, "incremental_index")
    reliability, rcases, r = read_run(base, "workflow_reliability")
    # C/D are the orchestration-only comparison: enforce prompt equivalence in artifacts.
    paired = {}
    for row in gcases:
        if row["config"] in {"C Validation", "D LangGraph"}:
            paired.setdefault((row["case_id"], row["run"]), {})[row["config"]] = row["prompt_hashes"]
    prompt_equal = all(v.get("C Validation") == v.get("D LangGraph") for v in paired.values())
    if not prompt_equal: raise ValueError("C/D prompts differ; cannot present an orchestration-only comparison")
    full = [c for c in icases if c["config"] == "Full"]
    inc = [c for c in icases if c["config"] == "Incremental"]
    full_vectors, inc_vectors = sum(c["embedding_calls"] for c in full), sum(c["embedding_calls"] for c in inc)
    full_units, inc_units = sum(c["rebuilt_units"] for c in full), sum(c["rebuilt_units"] for c in inc)
    vector_reduction = 1 - inc_vectors/full_vectors if full_vectors else None
    unit_reduction = 1 - inc_units/full_units if full_units else None
    ordinary_preservation = mean([c for c in inc if c["scenario"] != "mode_switch"], "id_preservation")
    recover_c = [c for c in rcases if c["config"] == "validated" and c["fault"] in {"db_commit", "process_interruption"}]
    recover_d = [c for c in rcases if c["config"] == "langgraph" and c["fault"] in {"db_commit", "process_interruption"}]
    repeat = grounded["metadata"]["runs"]
    unique_cases = len({c["case_id"] for c in gcases})
    profile_count = len({c["profile_id"] for c in pcases})
    verification = json.loads((base / "verification.json").read_text()) if (base / "verification.json").exists() else {}
    report = f"""# LearnFlow 消融与工程评估报告

本报告由 `scripts/generate_evaluation_report.py` 从保存的 JSON/JSONL 自动生成。数据时间来自各实验 metadata，所有数值为实际运行结果。当前仅有 **离线 Mock / Synthetic** 结果；未运行付费 DeepSeek 质量实验，未完成生成答案的独立人工支持性标注。

原始基线：已有 16 项测试通过；原来的两个检索 Query 仅作回归。此次 Grounded 数据集有 {unique_cases} 个独立编写的人工材料案例（Markdown/PDF/Web/GitHub 各三个），每配置重复 {repeat} 次。重复次数不增加独立材料数量。规划使用 {profile_count} 个合成画像；增量索引含八个固定场景；可靠性含十一个固定故障/对照场景。

## Table 1：Grounded Quiz（离线）

"""
    report += table(["Config", "Evidence Support", "Valid Citation", "Quiz Success", "Mean Latency (ms)", "Tokens（合成）"], [
        [key, percent(g[key]["evidence_support"]), percent(g[key]["citation_validity"]), percent(g[key]["success"]), number(g[key]["latency_ms"]), number(g[key]["tokens"])]
        for key in ("A Direct", "B Grounded", "C Validation", "D LangGraph")])
    report += "\nEvidence Support 与实际题目知识点覆盖率为 N/A：人工标签分母为零。合法引用率只检查授权 Resource/ContentUnit 与位置 metadata，不证明答案无幻觉。题目格式有效率、schema failure、fallback、retry、题数与各项分母见 grounded_quiz/results.json。成功率包含 fallback；离线 token 是测试 fixture 的合成计数，真实 token、API 费用和模型延迟均未实测。\n\n"
    report += f"C/D 的 {len(paired)} 对 Prompt hash 全部一致。C 与 D 使用相同节点与政策；本地均值 {number(g['C Validation']['latency_ms'])} / {number(g['D LangGraph']['latency_ms'])} ms 表示编排和 Checkpoint 的开销，不能从中推断在线模型性能。A/B 保留旧 Prompt，不能将 C/D 对 B 的差异全归因于框架。\n\n"
    report += "## Table 2：Adaptive Planning（Synthetic，多轮宏平均）\n\n"
    report += table(["Config", "Weak Hit@K", "Prerequisite Coverage", "Diversity", "Dependency Plan Completion", "Latency (ms)"], [
        [name, percent(p[name]["weak_hit_at_k"]), percent(p[name]["prerequisite_coverage"]), percent(p[name]["diversity"]), percent(p[name]["dependency_plan_completion"]), number(p[name]["latency_ms"], 6)]
        for name in ("fixed", "random", "mastery", "graph")])
    report += "\nWeak 定义 mastery < 0.5；重要概念 importance ≥ 0.8。Weak Hit 与策略目标存在定义关联；Dependency Plan Completion 使用预先定义目标的直接前置条件，仍只是选题计划是否满足条件。多轮每次选中后的 +0.15 mastery 是合成规则。Graph 与 Mastery 在本数据上的命中与覆盖相同，**未证明前置 bonus 有独立优势**。没有真实用户纵向学习成绩或记忆保持结论。\n\n"
    report += "## Table 3：Incremental Indexing（每场景均值）\n\n"
    report += table(["Config", "Rebuilt Units", "Embedding Vectors", "Indexing Time (ms)", "ID Preservation"], [
        [name, number(i[name]["rebuilt_units"]), number(i[name]["embedding_calls"]), number(i[name]["latency_ms"]), percent(i[name]["id_preservation"])] for name in ("Full", "Incremental")])
    report += f"\n{len(full)} 个配对目标更新中，总 embedding 向量 {full_vectors} → {inc_vectors}，减少 **{percent(vector_reduction)}**；重建单元 {full_units} → {inc_units}，减少 **{percent(unit_reduction)}**。这是总量比值；逐场景比例的宏平均另外保存在 JSON，二者不能混称。包括模式切换的平均 ID 保留率为 {percent(i['Incremental']['id_preservation'])}，排除强制重建的模式切换后为 {percent(ordinary_preservation)}。\n\n"
    report += "计数包括内容单元和概念 embedding，batch 次数单独记录。使用真实 Hashing 计算和实际服务调用的 Mock 抽取；这些结果只能证明计算量与本地开销减少，不能证明神经模型推理同幅加速。下载耗时 N/A；Adapter 仍加载/解析整个本地 Snapshot。解析、embedding、抽取耗时和 Python 峰值内存见逐案记录。\n\n"
    report += "## Table 4：Workflow Reliability（离线故障矩阵）\n\n"
    report += table(["Config", "Completion Rate", "Controlled Stop", "Recovery Success", "Duplicate Writes", "Mean Latency (ms)"], [
        [name, percent(r[name]["completion_rate"]), percent(r[name]["controlled_failure_rate"]), percent(r[name]["recovery_success"]), number(r[name]["duplicate_writes"], 0), number(r[name]["latency_ms"])] for name in ("legacy", "validated", "langgraph")])
    report += f"\n恢复成功率的分母只包含明确进行恢复的 commit/持久化中断场景；不是所有请求。空检索时 C/D 主动停止，Legacy 全文退路仍完成，因此不能仅按 Completion 排名质量。相同重试政策下 C/D 都能完成模型首调用故障；改善来自验证/重试，不来自 LangGraph 本身。DB 提交失败与持久化前中断两类场景中，C 每次恢复额外模型调用均值 {number(mean(recover_c,'recovery_llm_calls'))}，D 为 {number(mean(recover_d,'recovery_llm_calls'))}。提交后中断三组都依靠业务 key 去重，无须把这一收益归于 Checkpoint。\n\n"
    report += table(["Config", "LLM Requests", "Input Tokens（合成）", "Output Tokens（合成）", "Retry Tokens（合成）", "Retry Overhead (ms)"], [
        [name, number(r[name]["llm_calls"]), number(r[name].get("input_tokens")), number(r[name].get("output_tokens")), number(r[name].get("retry_tokens")), number(r[name].get("retry_overhead_ms"))]
        for name in ("legacy", "validated", "langgraph")])
    report += "\n上表为每个故障运行的均值；retry overhead 仅统计额外尝试的节点，显式恢复另记 recovery latency。合成 token 只用于验证计量路径，不代表真实 API 消耗或费用。Legacy 没有新节点重试机制；它的显式恢复调用单列在原始结果。\n\n"
    report += "故障注入覆盖 timeout、429、5xx、非法 JSON、schema、空检索、非法引用、DB commit failure、持久化前及提交后中断。异常模拟不是进程重启；后者另有 PostgreSQL 子进程 os._exit 测试，确认已完成昂贵节点未重跑、恢复后只保留一份 Quiz、过期清理和跨用户隔离。图级恢复没有修复 Redis BLPOP 的交付丢失问题。\n\n"
    report += "## 技术取舍与失败案例\n\n"
    report += table(["技术", "问题 / Baseline", "实测收益", "代价 / 局限", "保留判断"], [
        ["Grounded + validation", "旧服务仅检查少数字段并附加引用", "结构/权限/位置检查与可控失败可回归", "语义支持标签未完成；没有在线质量收益结论", "保留结构校验与独立支持评估入口"],
        ["Adaptive planning", "Fixed / seeded random", "合成画像中弱点及前置计划覆盖更高", "与指标定义相关；Graph bonus 无额外收益", "保留现有政策，不扩大成果口径"],
        ["Incremental indexing", "每次强制重建同一目标 snapshot", f"向量总量减少 {percent(vector_reduction)}", "模式切换必须重建；下载/解析仍有成本，知识图语义等价未测", "保留 manifest/ID 复用"],
        ["LangGraph", "相同验证政策的 Python C", "已完成节点可复用；运行 trace、条件边与持久恢复可验证", "额外 Checkpoint IO/延迟、连接与生命周期管理；不提高模型准确率", "作为可选 backend 保留，默认仍 legacy"],
        ["Harness", "未验证、无新预算的旧 Quiz 服务", "bounded retry、预算预留、受控停止和费用/usage 缺失标记", "预留保守；同步 DB 阻塞不可被 asyncio 即时抢占", "验证版/图版启用；真实费用需当前价格与 provider usage"],
    ])
    report += "\n主要失败/边界案例：空证据不会被新版 fallback 掩盖；不合法结构/引用耗尽重试后用授权原文摘录；模式切换的 ID 保留率为零；合成画像未区分 Graph Bonus 的价值；真实语义支持标签为空；节点内部在付费调用后、Checkpoint 前退出仍可能重做该调用，预算预留只能限制重复成本。\n\n"
    report += "## 验证与未完成项\n\n"
    report += table(["检查", "证据 / 状态"], [
        ["原始基线", "16 tests passed（baseline/results.json）"],
        ["最终离线回归", test_summary(base / "offline-tests.xml")],
        ["独立 PostgreSQL/pgvector", test_summary(base / "postgres-tests.xml")],
        ["前端生产构建", verification.get("frontend_build", "N/A")],
        ["Compose 配置", verification.get("compose_config", "N/A")],
        ["Docker 完整镜像/服务启动", verification.get("docker_smoke", "N/A（未提供完成证据）")],
        ["真实 DeepSeek / 人工支持性评分", "N/A：未执行付费调用，未完成独立答案标注"],
    ])
    report += "\n复现方法、指标分母与人工标注流程见 docs/evaluation/EXPERIMENTS.md；架构/事务/恢复边界见 ARCHITECTURE_AND_MIGRATION.md。实验结果可追溯到四组 results.json、cases.jsonl 和 metrics.csv。工作目录无可访问 Git 历史，因此 commit 为 null，使用源码 SHA256 补充追溯。各组计时发生于本机测试环境，包含 Mock/trace/Checkpoint 成本，不能当线上 SLA。\n"
    (base / "learnflow_ablation_report.md").write_text(report)
    story_dir = ROOT / "docs/interview"
    story_dir.mkdir(parents=True, exist_ok=True)
    stories = f"""# LearnFlow 工程面试材料

由保存的实际实验自动生成。所有数字限定为离线 Mock / Synthetic；未进行真实用户学习实验或付费模型质量评估。完整证据：`reports/evaluation/learnflow_ablation_report.md`。表达顺序均为 Situation → Problem → Root Cause → Action → Baseline → Measurement → Result → Trade-off。

## 1. Grounded Quiz：事实依据与引用验证

**30 秒**：Situation：系统按材料出题。Problem：附加引用不能证明答案正确。Root Cause：旧代码只检查少数字段。Action：拆分 schema、授权引用与独立支持评估。Baseline：原生成服务。Measurement：{unique_cases} 个材料案例、每组 {repeat} 轮。Result：完成离线结构回归，真实支持率仍 N/A。Trade-off：验证有开销，语义结论等待人工标签。

**90 秒**：Situation：资料摄取到出题闭环已实现。Problem：模型返回 JSON 就可能被接受，引用由服务附加。Root Cause：结构合法、引用合法与内容受支持被混为一谈。Action：用 Pydantic 验字段/题数/范围，重建 canonical citation 验权限与位置；支持检查是独立可选模块，默认标记待人工评估，失败最多额外重试一次后用授权原文摘录。Baseline：Direct、旧 RAG；C/D 用相同政策。Measurement：{unique_cases} 个单独编写的材料，四组各 {repeat} 轮。Result：离线合法引用率 {percent(g['D LangGraph']['citation_validity'])}，不能将其包装成无幻觉率。Trade-off：没有人工答案标注，不能声称 RAG 提高了真实准确率。

**深入追问**：Situation：需要可复核 gold。Problem：用生成器答案自评会循环论证。Root Cause：没有独立证据标准。Action：材料 facts 预先固定，生成器只看 Prompt；导出逐答案 hash 的人工标注模板，对保存答案评分。Baseline：旧两个检索 query 不用于新质量结论。Measurement：schema、引用、选择覆盖与实际题目覆盖分开计算。Result：人工标签分母为零时输出 N/A，C/D 的 {len(paired)} 对 Prompt hash 一致。Trade-off：字面摘录 guard 也不能验证全部推理，仍需人工复核。

## 2. Adaptive Planning：知识状态决策

**30 秒**：Situation：不同用户掌握度不同。Problem：固定选题不看弱点。Root Cause：没有用知识状态排序。Action：复用 importance×(1−mastery) 和已有前置 bonus。Baseline：固定与有种子随机。Measurement：{profile_count} 个合成画像。Result：Weak Hit@K 从固定 {percent(p['fixed']['weak_hit_at_k'])} 到完整策略 {percent(p['graph']['weak_hit_at_k'])}。Trade-off：这是离线选题指标，不能说学习成绩提高。

**90 秒**：Situation：原系统已有自适应策略但缺对照。Problem：策略看起来合理，不等于有实证优势。Root Cause：没有固定画像与明确分母。Action：保留原权重/阈值，比较 Fixed、Random、Mastery、Mastery+Graph，增加预设依赖目标完成条件。Baseline：同一知识图、K、状态与 seed。Measurement：{profile_count} 个画像、四轮合成状态更新、重复运行。Result：完整策略前置覆盖 {percent(p['graph']['prerequisite_coverage'])}，固定 {percent(p['fixed']['prerequisite_coverage'])}；Graph 与 Mastery 在本数据相同。Trade-off：当前数据不能证明 bonus 的额外价值，指标也与策略定义有关。

**深入追问**：Situation：要避免“按 mastery 排序再用 mastery 指标证明”的自证。Problem：指标偏向自适应。Root Cause：目标和策略同源。Action：另报告预先定义的 dependency plan completion 和重复率/多样性，并完整保留随机对照。Baseline：相同概念、importance、前置图、选题数。Measurement：每轮记录 mastery_before 和 selected。Result：完整策略计划完成率 {percent(p['graph']['dependency_plan_completion'])}，固定 {percent(p['fixed']['dependency_plan_completion'])}。Trade-off：+0.15 只是合成状态演化；没有真实学习、保持率或效率提升百分比。

## 3. GitHub 增量索引：减少重复计算

**30 秒**：Situation：仓库小改动也可能全量重建。Problem：重复生成单元和向量。Root Cause：未在对照中量化 manifest 复用。Action：固定 snapshot 对比 Full 与 Incremental。Baseline：每次强制全量。Measurement：八场景配对。Result：总向量 {full_vectors}→{inc_vectors}，减少 {percent(vector_reduction)}。Trade-off：Hashing/Mock 数据不能证明神经模型同幅提速。

**90 秒**：Situation：已有 commit/blob SHA 与文件 manifest。Problem：缺少可复现实测收益。Root Cause：外部仓库变化和缓存污染会破坏公平对比。Action：每组独立重建相同初始索引，再应用不变、改 Python/README、删/加、多文件、大量修改和模式切换。Baseline：强制 Full。Measurement：{len(full)} 对目标更新，记录内容/概念向量、抽取调用、分阶段耗时与未变化 ID。Result：向量减少 {percent(vector_reduction)}，重建单元减少 {percent(unit_reduction)}。Trade-off：Adapter 仍解析全 Snapshot，模式切换有意全量重建。

**深入追问**：Situation：需要区分“少做计算”与“真实在线加速”。Problem：Mock 延迟很容易误导。Root Cause：网络、解析、embedding 和 LLM 成本混在一起。Action：计数真实服务操作，分别记录 parse/embed/extract，下载标 N/A，峰值明确为 Python tracemalloc。Baseline：同一目标文件集合与独立初始状态。Measurement：包含模式切换的平均 ID 保留率 {percent(i['Incremental']['id_preservation'])}，其他场景 {percent(ordinary_preservation)}。Result：身份复用与计算减少有证据。Trade-off：增量抽取后知识图语义等价尚未验证，不能只凭速度宣称全面更优。

## 4. LangGraph：状态控制、失败恢复与 Trace

**30 秒**：Situation：旧 Quiz 由 Python 手动串联。Problem：失败重跑昂贵步骤。Root Cause：没有节点级持久状态。Action：共享节点，接入 StateGraph、官方 PostgreSQL saver 和请求唯一键。Baseline：同样验证政策的 Python C。Measurement：故障矩阵与真实子进程退出。Result：两类持久化前故障恢复的额外模型调用从 {number(mean(recover_c,'recovery_llm_calls'))} 到 {number(mean(recover_d,'recovery_llm_calls'))}。Trade-off：增加 IO 和运行维护，框架不提升模型准确率。

**90 秒**：Situation：需保留 FastAPI、数据库和学习业务事务。Problem：图恢复可能重复写 Quiz，或重复更新 mastery。Root Cause：把 Checkpoint 与业务事务当成一体。Action：只迁移生成流程；State 只存可序列化数据，用户绑定 thread；lease 控制并发，Quiz/request unique 控制副作用，提交答案保持原事务。Baseline：C/D 使用相同 Prompt、预算、重试。Measurement：故障注入含提交前/后中断；PostgreSQL 用 os._exit 后新进程恢复。Result：提交前完成的生成节点可复用，重复 Quiz 为零；这不代表所有模型调用 exactly-once。Trade-off：调用完成而节点未保存时仍可能重做，预留预算限制损失。

**深入追问**：Situation：需要可审计生产恢复。Problem：内存 saver 重启消失，多租户状态不能泄漏。Root Cause：缺少 owned run 和生命周期。Action：官方独立 Checkpoint 表、显式 setup、过期清理、配置指纹校验、白名单 trace 与费用缺失标记。Baseline：Legacy 也获得请求去重，所以不能把零重复写全归因于 LangGraph。Measurement：独立 PostgreSQL 测试和 API 跨用户 404；C/D 额外开销见报告。Result：恢复、隔离、幂等均有针对性证据。Trade-off：不解决 Redis BLPOP 丢任务，不等同于可靠消息队列。

## 两条简历描述

- 为 LearnFlow 实现可切换 LangGraph Quiz 工作流，复用原业务服务，加入结构/引用校验、有限重试、预算、节点 Trace 与 PostgreSQL Checkpoint；通过独立进程恢复验证，离线两类持久化前故障恢复无需重复模型调用，并用请求唯一键防止重复 Quiz。
- 建立四组可复现消融 CLI 与固定数据集；在八种 GitHub Snapshot 场景的 {len(full)} 对离线更新中，将 embedding 向量计算总量从 {full_vectors} 降至 {inc_vectors}（减少 {percent(vector_reduction)}），明确区分 Mock 工程指标、人工支持性评估与真实模型质量。

禁止将这些描述改写成“幻觉下降”“学习效率提升”或“LangGraph 提高准确率”；当前没有对应实验数据。
"""
    (story_dir / "LEARNFLOW_ENGINEERING_STORIES.md").write_text(stories)
    print(base / "learnflow_ablation_report.md")
    print(story_dir / "LEARNFLOW_ENGINEERING_STORIES.md")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--results-dir", type=Path, default=ROOT / "reports/evaluation")
    generate(parser.parse_args().results_dir)
