"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Card, EmptyState, ErrorBanner, PageHeader, primaryButton, secondaryButton } from "@/components/ui";
import { ConceptDetails } from "@/components/concept-graph/details";
import { GraphIcon } from "@/components/concept-graph/icons";
import type { GraphCanvasHandle } from "@/components/concept-graph/canvas";
import { api } from "@/lib/api";
import { storage } from "@/lib/storage";
import { filterGraph, indexGraph, masteryLevel, masteryLevels } from "@/lib/concept-graph/adapter";
import type { ConceptGraph } from "@/lib/types";

// G6's browser renderer is never evaluated by the server or loaded by unrelated routes.
const GraphCanvas = dynamic(() => import("@/components/concept-graph/canvas"), {
  ssr: false,
  loading: () => <div className="grid h-[460px] place-items-center bg-slate-50 text-sm text-slate-400 sm:h-[620px]" role="status">正在加载图谱画布…</div>,
});

export default function ConceptMapPage() {
  const [graph, setGraph] = useState<ConceptGraph>({ nodes: [], edges: [] });
  const [status, setStatus] = useState<"loading" | "ready" | "unauthenticated" | "error">("loading");
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [weakOnly, setWeakOnly] = useState(false);
  const [query, setQuery] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchIndex, setSearchIndex] = useState(0);
  const [focusRequest, setFocusRequest] = useState<{ id: string; sequence: number } | null>(null);
  const canvasRef = useRef<GraphCanvasHandle>(null);
  const requestRef = useRef<AbortController | null>(null);

  const load = useCallback(async () => {
    requestRef.current?.abort();
    const userId = storage.getUserId();
    if (!userId) {
      setGraph({ nodes: [], edges: [] }); setStatus("unauthenticated"); setSelectedId(null); setRefreshing(false);
      return;
    }
    const request = new AbortController();
    requestRef.current = request;
    setRefreshing(true); setError("");
    try {
      const data = await api.conceptGraph(userId, request.signal);
      if (request.signal.aborted) return;
      setGraph(data);
      setSelectedId((current) => data.nodes.some((node) => node.id === current) ? current : null);
      setStatus("ready");
    } catch (err) {
      if (request.signal.aborted) return;
      setError(err instanceof Error ? err.message : "加载知识关系图失败，请重试。");
      setStatus((current) => current === "ready" ? current : "error");
    } finally {
      if (!request.signal.aborted) setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    // The account comes from browser storage after hydration, then the real API is fetched.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
    const onAccountChange = (event: StorageEvent) => {
      if (event.key === "learnflow.auth") {
        setGraph({ nodes: [], edges: [] }); setSelectedId(null); setStatus("loading"); void load();
      }
    };
    window.addEventListener("storage", onAccountChange);
    return () => { requestRef.current?.abort(); window.removeEventListener("storage", onAccountChange); };
  }, [load]);

  const index = useMemo(() => indexGraph(graph), [graph]);
  const visible = useMemo(() => filterGraph(graph, weakOnly), [graph, weakOnly]);
  const activeId = visible.nodes.some((node) => node.id === selectedId) ? selectedId : null;
  const selected = activeId ? index.nodes.get(activeId) ?? null : null;
  const weakCount = graph.nodes.filter((node) => node.weakness).length;
  const searchResults = useMemo(() => {
    const term = query.trim().normalize("NFKC").toLocaleLowerCase();
    return term ? visible.nodes.filter((node) => [node.name, ...(node.aliases ?? [])].some((name) => name.normalize("NFKC").toLocaleLowerCase().includes(term))) : [];
  }, [query, visible.nodes]);
  const selectNode = useCallback((id: string | null) => { setSelectedId(id); }, []);

  function findNode(id: string) {
    if (weakOnly && !index.nodes.get(id)?.weakness) setWeakOnly(false);
    setSelectedId(id); setSearchOpen(false);
    setFocusRequest((current) => ({ id, sequence: (current?.sequence ?? 0) + 1 }));
  }
  function reset() {
    setSelectedId(null); setWeakOnly(false); setQuery(""); setSearchOpen(false); setFocusRequest(null);
    canvasRef.current?.reset();
  }

  return <div className="space-y-6">
    <PageHeader eyebrow="Knowledge graph" title="Concept Map" description="把零散的知识连起来，发现前置关系与需要加强的地方。" action={<button type="button" onClick={() => void load()} disabled={refreshing} className={`${secondaryButton} gap-2`}><GraphIcon name="refresh" className={`size-3.5 ${refreshing ? "animate-spin" : ""}`} />{refreshing ? "正在刷新" : "刷新图谱"}</button>} />
    {error && <ErrorBanner message={status === "ready" ? `刷新失败，保留当前图谱：${error}` : error} />}
    {status === "loading" ? <Card className="grid min-h-[500px] place-items-center"><div role="status" className="text-center"><div className="mx-auto mb-4 grid size-12 animate-pulse place-items-center rounded-2xl bg-blue-50 text-blue-600"><GraphIcon name="network" className="size-5" /></div><p className="text-sm text-slate-500">正在读取你的知识关系…</p></div></Card>
      : status === "unauthenticated" ? <EmptyState title="登录后探索你的知识图谱" description="概念、掌握度和原始证据都来自你自己的学习资料。" action={<Link href="/auth" className={primaryButton}>登录或注册</Link>} />
        : status === "error" ? <EmptyState title="暂时无法加载图谱" description="请检查网络或登录状态，再重新读取学习资料。" action={<button type="button" onClick={() => void load()} className={primaryButton}>重新加载</button>} />
          : graph.nodes.length === 0 ? <EmptyState title="你的知识地图，从一份资料开始" description="导入资料或记录学习后，系统会提取概念，并保留概念之间关系的原文依据。" action={<Link href="/learn" className={primaryButton}>添加学习资料</Link>} />
            : <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1fr)_300px]">
              <Card className="min-w-0 overflow-visible p-0">
                <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-100 px-5 py-4"><div><h2 className="text-sm font-semibold text-slate-900">知识关系</h2><p className="mt-1 text-[11px] text-slate-400"><span data-testid="concept-count">{graph.nodes.length}</span> 个概念 · <span data-testid="relation-count">{index.edges.length}</span> 条有证据的关系</p></div><div className="flex items-center gap-3">{masteryLevels.map((level) => <span key={level.label} className="flex items-center gap-1.5 text-[10px] text-slate-500"><i className="size-2 rounded-full" style={{ background: level.stroke }} />{level.label}</span>)}</div></div>
                <div className="flex flex-wrap items-center gap-2 border-b border-slate-100 px-4 py-3">
                  <div className="relative min-w-[160px] flex-1" onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setSearchOpen(false); }}>
                    <GraphIcon name="search" className="pointer-events-none absolute left-3 top-2.5 size-3.5 text-slate-400" />
                    <input type="search" aria-label="搜索概念" role="combobox" aria-expanded={searchOpen && !!query.trim()} aria-controls={searchOpen && query.trim() ? "concept-search-results" : undefined} aria-autocomplete="list" value={query} onFocus={() => setSearchOpen(true)} onChange={(event) => { setQuery(event.target.value); setSearchOpen(true); setSearchIndex(0); }} onKeyDown={(event) => {
                      const count = Math.min(searchResults.length, 12);
                      if (event.key === "Escape") setSearchOpen(false);
                      if (event.key === "ArrowDown" || event.key === "ArrowUp") { event.preventDefault(); setSearchOpen(true); if (count) setSearchIndex((n) => (n + (event.key === "ArrowDown" ? 1 : -1) + count) % count); }
                      if (event.key === "Enter" && count) { event.preventDefault(); findNode(searchResults[Math.min(searchIndex, count - 1)].id); }
                    }} placeholder="搜索概念名称…" className="h-9 w-full rounded-lg border border-slate-200 bg-slate-50/70 pl-9 pr-3 text-xs text-slate-700 outline-none transition focus:border-blue-300 focus:bg-white" />
                    {searchOpen && query.trim() && <div id="concept-search-results" role="listbox" aria-label="概念搜索结果" className="absolute inset-x-0 top-11 z-30 max-h-72 overflow-auto rounded-xl border border-slate-200 bg-white p-1.5 shadow-lg shadow-slate-200/50">{searchResults.length ? <>{searchResults.slice(0, 12).map((node, i) => <button type="button" role="option" aria-selected={i === searchIndex} key={node.id} onClick={() => findNode(node.id)} className={`flex w-full items-center gap-2.5 rounded-lg px-3 py-2.5 text-left text-xs ${i === searchIndex ? "bg-blue-50" : "hover:bg-slate-50"}`}><i className="size-2 shrink-0 rounded-full" style={{ background: masteryLevel(node.mastery_score).stroke }} /><span className="min-w-0 flex-1 break-words text-slate-700">{node.name}</span><span className="shrink-0 text-[10px] tabular-nums text-slate-400">{Math.round(node.mastery_score * 100)}%</span></button>)}{searchResults.length > 12 && <p className="px-3 py-2 text-[10px] text-slate-400">显示前 12 项，输入更多文字缩小范围。</p>}</> : <p className="px-3 py-4 text-xs text-slate-400">{weakOnly ? "薄弱概念中没有匹配项，可关闭筛选后再试。" : "没有找到匹配的概念。"}</p>}</div>}
                  </div>
                  <button type="button" aria-pressed={weakOnly} onClick={() => { setWeakOnly((current) => !current); setSelectedId(null); }} className={`h-9 rounded-lg border px-3 text-[11px] font-medium transition ${weakOnly ? "border-amber-200 bg-amber-50 text-amber-800" : "border-slate-200 bg-white text-slate-500 hover:bg-slate-50"}`}>仅看薄弱 <span className="ml-1 opacity-60">{weakCount}</span></button>
                  <button type="button" aria-label="自动适应画布" title="自动适应画布" onClick={() => canvasRef.current?.fit()} className="grid size-9 place-items-center rounded-lg border border-slate-200 text-slate-500 hover:bg-slate-50"><GraphIcon name="fit" /></button>
                  <button type="button" onClick={reset} title="恢复节点初始位置并清除筛选" className="flex h-9 items-center gap-1.5 rounded-lg border border-slate-200 px-3 text-[11px] font-medium text-slate-500 hover:bg-slate-50"><GraphIcon name="reset" className="size-3.5" />复位</button>
                </div>
                <div className="relative overflow-hidden"><GraphCanvas ref={canvasRef} data={visible} selectedId={activeId} onSelect={selectNode} focusRequest={focusRequest} />{!visible.nodes.length && <div className="absolute inset-0 grid place-items-center bg-slate-50/95 p-8 text-center"><div><GraphIcon name="network" className="mx-auto mb-4 size-8 text-emerald-300" /><h3 className="text-base font-semibold text-slate-800">没有需要加强的概念</h3><p className="mt-2 text-xs text-slate-500">当前筛选范围为空，可以返回完整知识图谱。</p><button type="button" onClick={() => setWeakOnly(false)} className="mt-5 text-xs font-semibold text-blue-700">查看全部概念 →</button></div></div>}</div>
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-b-2xl border-t border-slate-100 bg-white px-5 py-3 text-[10px] text-slate-400"><div className="flex gap-4"><span className="flex items-center gap-1.5"><span className="text-[#8596b2]">→</span> 有向语义关系</span><span className="flex items-center gap-1.5"><span className="tracking-widest text-slate-300">┄</span> 相关 / 相似</span></div><span>{weakOnly ? `显示 ${visible.nodes.length} 个薄弱概念` : "点击节点探索 · 点击空白取消"}</span></div>
              </Card>
              <ConceptDetails node={selected} graph={graph} onSelect={findNode} />
            </div>}
  </div>;
}
