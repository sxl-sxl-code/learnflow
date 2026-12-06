"""把问题、实际回答和实际上下文交给 DeepEval；与按 ID 计算的 Recall/MRR 分开。"""
from deepeval.test_case import LLMTestCase


def build_rag_metrics(config, judge):
    """根据配置开关创建原生指标，judge 复用项目现有 DeepSeek 配置。"""
    from deepeval.metrics import (FaithfulnessMetric, AnswerRelevancyMetric, ContextualRelevancyMetric,
                                 ContextualPrecisionMetric, ContextualRecallMetric)
    adapters = {'faithfulness': FaithfulnessMetric, 'answer_relevancy': AnswerRelevancyMetric,
                'contextual_relevancy': ContextualRelevancyMetric, 'contextual_precision': ContextualPrecisionMetric,
                'contextual_recall': ContextualRecallMetric}
    return {name: adapters[name](model=judge, threshold=spec.threshold, include_reason=True)
            for name, spec in config.metrics.items() if spec.enabled}


async def measure_rag(case, answer, contexts, config, judge):
    """返回各指标的分数、是否过阈值及原因；失败项不伪造分数。"""
    # expected_output 只给评测裁判使用，不会传给生成回答的模型。
    test = LLMTestCase(input=case.query, actual_output=answer, retrieval_context=contexts,
                       expected_output=case.reference_answer)
    result = {}
    for name, metric in build_rag_metrics(config, judge).items():
        if name in {'faithfulness', 'contextual_relevancy', 'contextual_precision', 'contextual_recall'} and not contexts:
            # 没有检索上下文时，这些依赖证据的指标无从判断，记 N/A。
            result[name] = {'score': None, 'status': 'N/A', 'reason': 'empty_retrieval_context'}
            continue
        try:
            # 一个指标内部可能多次调用 Judge，因此模型请求次数不等于题数/指标数。
            await metric.a_measure(test, _show_indicator=False)
            result[name] = {'score': metric.score, 'passed': metric.is_successful(), 'reason': metric.reason, 'status': 'RUN'}
        except Exception as exc:
            # ERROR 与质量低分不同；汇总时同时报告实际测量数和错误数。
            result[name] = {'score': None, 'status': 'ERROR', 'error': type(exc).__name__}
    return result
