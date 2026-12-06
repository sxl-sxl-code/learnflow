import { Card, ScoreBar } from "@/components/ui";
import type { ConceptGraph, ConceptGraphNode, SourceCitation } from "@/lib/types";
import { collectEvidence, indexGraph, masteryLevel, relationLabels } from "@/lib/concept-graph/adapter";
import { GraphIcon } from "./icons";

function sourceLocation(source: SourceCitation) {
  if (source.path) return source.path + (source.line_start ? ` · L${source.line_start}${source.line_end ? `–${source.line_end}` : ""}` : "");
  if (source.page) return `第 ${source.page}${source.page_end && source.page_end !== source.page ? `–${source.page_end}` : ""} 页`;
  return source.section || "原文片段";
}

function sourceUrl(value: string | null) {
  try { const url = new URL(value ?? ""); return ["https:", "http:"].includes(url.protocol) && !url.username && !url.password ? url.href : null; }
  catch { return null; }
}

export function ConceptDetails({ node, graph, onSelect }: { node: ConceptGraphNode | null; graph: ConceptGraph; onSelect: (id: string) => void }) {
  const index = indexGraph(graph);
  if (!node) return <Card className="self-start" >
    <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-slate-400">Concept details</p>
    <div className="mb-6 mt-7"><div className="grid size-11 place-items-center rounded-xl bg-blue-50 text-blue-600"><GraphIcon name="network" className="size-5" /></div><h2 className="mt-4 text-lg font-semibold text-slate-900">从一个概念开始</h2><p className="mt-2 text-xs leading-6 text-slate-500">点击图中的节点，查看掌握度、关联概念和原始材料中的证据。</p></div>
    <div className="grid grid-cols-2 gap-3 border-t border-slate-100 pt-5"><div><p className="text-xl font-semibold text-slate-800">{graph.nodes.filter((n) => n.weakness).length}</p><p className="mt-1 text-[11px] text-slate-400">待加强的概念</p></div><div><p className="text-xl font-semibold text-slate-800">{index.components.length}</p><p className="mt-1 text-[11px] text-slate-400">知识连接分组</p></div></div>
    {graph.nodes.some((n) => n.weakness) && <div className="mt-6"><h3 className="mb-2 text-[11px] font-medium text-slate-500">从薄弱知识点探索</h3>{[...graph.nodes].filter((n) => n.weakness).sort((a, b) => a.mastery_score - b.mastery_score).slice(0, 3).map((item) => <button key={item.id} type="button" onClick={() => onSelect(item.id)} className="flex w-full items-center justify-between gap-3 rounded-lg px-2 py-2.5 text-left hover:bg-slate-50"><span className="truncate text-xs text-slate-700">{item.name}</span><span className="text-[10px] tabular-nums text-slate-400">{Math.round(item.mastery_score * 100)}%</span></button>)}</div>}
  </Card>;

  const level = masteryLevel(node.mastery_score);
  const evidence = collectEvidence(node, graph.edges);
  const relations = graph.edges.filter((e) => e.source_concept_id === node.id || e.target_concept_id === node.id);
  const neighbors = new Map(relations.map((edge) => {
    const outgoing = edge.source_concept_id === node.id;
    const id = outgoing ? edge.target_concept_id : edge.source_concept_id;
    const label = edge.relation_type === "prerequisite_of" ? outgoing ? "后续知识" : "前置知识"
      : edge.relation_type === "part_of" ? outgoing ? "所属整体" : "组成部分"
      : edge.relation_type === "is_a" ? outgoing ? "上位类别" : "下位类型"
      : edge.relation_type === "applies_to" ? outgoing ? "应用对象" : "应用方法" : relationLabels[edge.relation_type];
    const quality = edge.reliability_score;
    const method = ({ llm_extracted: "模型抽取", rule_based: "显式规则", cooccurrence: "共现候选", legacy: "历史未复核", mixed: "多种来源" } as Record<string, string>)[edge.extraction_method ?? "legacy"] ?? "来源未标注";
    return [`${id}:${edge.relation_type}`, { id, label, name: index.nodes.get(id)?.name ?? id, quality, method, count: edge.evidence_count ?? 1 }];
  }));

  return <Card className="self-start xl:sticky xl:top-6" >
    <div className="flex items-center justify-between"><p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-slate-400">Concept details</p><span className="rounded-full px-2 py-1 text-[10px] font-medium" style={{ background: level.fill, color: level.text }}>{level.label}</span></div>
    <h2 className="mt-4 break-words text-xl font-semibold leading-8 text-slate-900" data-testid="selected-concept-name">{node.name}</h2>
    {(node.aliases?.length || node.category) ? <p className="mt-2 break-words text-[11px] leading-5 text-slate-400">{[node.category, ...(node.aliases ?? []).filter((name) => name !== node.name)].filter(Boolean).join(" · ")}</p> : null}
    <p className="mt-2 break-words text-xs leading-6 text-slate-500">{node.description || "暂无概念说明。"}</p>
    <div className="mt-5 rounded-xl bg-slate-50 p-3.5"><div className="mb-2.5 flex items-center justify-between"><span className="text-xs font-medium text-slate-600">掌握度</span><strong className="text-lg font-semibold tabular-nums text-slate-800">{Math.round(node.mastery_score * 100)}<span className="ml-0.5 text-xs text-slate-400">%</span></strong></div><ScoreBar value={node.mastery_score} /><p className="mt-2.5 text-[10px] text-slate-400">掌握度评估置信度 {Math.round(node.confidence * 100)}%</p></div>
    {node.weakness_reasons.length > 0 && <div className="mt-4 rounded-xl border border-amber-100 bg-amber-50/50 px-3 py-2.5"><p className="mb-1 text-[10px] font-semibold text-amber-800">需要加强</p>{node.weakness_reasons.map((reason) => <p key={reason} className="break-words text-[11px] leading-5 text-amber-800/80">{reason}</p>)}</div>}
    <div className="mt-6 border-t border-slate-100 pt-4"><h3 className="mb-2 text-xs font-semibold text-slate-700">关联概念 <span className="ml-1 font-normal text-slate-400">{index.neighbors.get(node.id)?.size ?? 0}</span></h3>{neighbors.size ? <div className="max-h-64 space-y-1 overflow-y-auto">{[...neighbors].map(([key, item]) => <button key={key} type="button" onClick={() => onSelect(item.id)} className="flex w-full items-start gap-2 rounded-lg px-2 py-2.5 text-left hover:bg-blue-50/60"><span className="mt-0.5 shrink-0 rounded bg-slate-100 px-1.5 py-0.5 text-[9px] text-slate-500">{item.label}</span><span className="break-words text-xs leading-5 text-slate-700">{item.name}<span className="mt-1 block text-[10px] leading-4 text-slate-400">{item.method} · {item.count} 条证据{item.quality !== undefined ? ` · 可靠性 ${item.quality.toFixed(2)}` : ""}</span></span></button>)}</div> : <p className="py-2 text-xs leading-6 text-slate-400">这个概念暂未建立有证据的关系。</p>}</div>
    <p className="mt-3 text-[10px] leading-5 text-slate-400">关系可靠性为启发式评分，不是概率或掌握度；原文可追溯不等于语义已经人工验证。</p>
    <div className="mt-5 border-t border-slate-100 pt-4"><h3 className="mb-3 text-xs font-semibold text-slate-700">原始材料证据 <span className="ml-1 font-normal text-slate-400">{evidence.length}</span></h3>{evidence.length ? <div className="max-h-[440px] space-y-3 overflow-y-auto">{evidence.map((source) => {
      const url = sourceUrl(source.source_url);
      return <details key={source.content_unit_id} className="group rounded-xl border border-slate-200/80"><summary className="cursor-pointer px-3 py-3 text-xs leading-5 text-slate-700"><span className="font-medium">{source.resource_title}</span><span className="mt-1 block break-words text-[10px] text-slate-400">{sourceLocation(source)}</span></summary><div className="border-t border-slate-100 px-3 py-3"><blockquote className="whitespace-pre-wrap break-words border-l-2 border-blue-100 pl-2.5 text-[11px] leading-6 text-slate-500">{source.snippet}</blockquote>{url && <a href={url} target="_blank" rel="noopener noreferrer" className="mt-3 inline-block text-[11px] font-medium text-blue-700">打开原始来源 ↗</a>}</div></details>;
    })}</div> : <p className="text-xs leading-6 text-slate-400">暂未提供可展开的材料片段。</p>}</div>
  </Card>;
}
