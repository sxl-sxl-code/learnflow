"use client";

import { CanvasEvent, EdgeEvent, Graph, GraphEvent, NodeEvent } from "@antv/g6";
import type { IElementEvent } from "@antv/g6";
import { useEffect, useImperativeHandle, useRef, useState } from "react";
import type { Ref } from "react";
import type { ConceptGraph } from "@/lib/types";
import { indexGraph, masteryLevel } from "@/lib/concept-graph/adapter";
import { ConceptGraphController } from "@/lib/concept-graph/controller";
import type { ConceptLayoutFactory } from "@/lib/concept-graph/layout";
import { GraphIcon } from "./icons";
import "./readable-labels";

export type GraphCanvasHandle = { fit: () => void; reset: () => void };
type Props = {
  data: ConceptGraph;
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  focusRequest: { id: string; sequence: number } | null;
  layoutFactory?: ConceptLayoutFactory;
  ref?: Ref<GraphCanvasHandle>;
};

export default function GraphCanvas({ data, selectedId, onSelect, focusRequest, layoutFactory, ref }: Props) {
  const hostRef = useRef<HTMLDivElement>(null);
  const controllerRef = useRef<ConceptGraphController | null>(null);
  const latestRef = useRef({ data, selectedId, onSelect });
  const [ready, setReady] = useState(false);
  const [error, setError] = useState("");
  const [generation, setGeneration] = useState(0);
  const [zoom, setZoom] = useState(100);

  useEffect(() => { latestRef.current = { data, selectedId, onSelect }; }, [data, selectedId, onSelect]);

  useImperativeHandle(ref, () => ({
    fit: () => { void controllerRef.current?.fit(); },
    reset: () => { void controllerRef.current?.reset(); },
  }), []);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    let disposed = false;
    let initialized = false;
    let resizeFrame = 0;
    let size = { width: Math.max(1, host.clientWidth), height: Math.max(1, host.clientHeight) };
    const graph = new Graph({
      container: host, width: size.width, height: size.height,
      autoResize: false, animation: false, padding: [40, 28, 56, 28], zoomRange: [0.15, 3],
      node: {
        type: "circle",
        style: {
          opacity: 1, halo: false, lineWidth: 1, cursor: "grab", labelPlacement: "bottom", labelOffsetY: 7,
          labelFontFamily: "Arial, sans-serif", labelFontSize: 11, labelFill: "#66758a",
          labelFontWeight: 400, labelWordWrap: false, labelMaxWidth: 108, labelTextOverflow: "ellipsis",
        },
        state: {
          selected: { lineWidth: 2, stroke: "#536eaf", halo: true, haloStroke: "#c8d5ed", haloLineWidth: 5,
            labelFill: "#304b7c", labelFontWeight: 600, opacity: 1 },
          dimmed: { opacity: 0.18 },
        },
      },
      edge: {
        type: "line",
        style: { opacity: 0.8, labelOpacity: 0, labelFontSize: 10, labelFill: "#526784",
          labelBackground: true, labelBackgroundFill: "#ffffff", labelPadding: [2, 5], labelOffsetY: -7,
          pointerEvents: "stroke", increasedLineWidthForHitTesting: 10 },
        state: {
          active: { opacity: 1, stroke: "#7088af", lineWidth: 1.6, labelOpacity: 1 },
          dimmed: { opacity: 0.1, labelOpacity: 0 },
        },
      },
      behaviors: [
        { type: "drag-canvas", key: "pan", enable: (event: IElementEvent) => event.targetType === "canvas" },
        { type: "zoom-canvas", key: "zoom", sensitivity: 0.7, animation: false },
        { type: "drag-element", key: "move-node", animation: false, dropEffect: "none", hideEdge: "none",
          cursor: { default: "grab", grab: "grab", grabbing: "grabbing" } },
        { type: "learnflow-readable-labels", key: "readable-labels" },
        { type: "auto-adapt-label", key: "label-spacing", padding: 4, throttle: 32 },
      ],
      plugins: [{
        type: "tooltip", key: "concept-tooltip", trigger: "hover", enterable: false, position: "bottom-right",
        enable: (event: IElementEvent) => !disposed && event.targetType === "node",
        getContent: async (_event: IElementEvent, items: { id?: string }[]) => {
          const index = indexGraph(latestRef.current.data);
          const node = items[0]?.id ? index.nodes.get(items[0].id) : undefined;
          const box = document.createElement("div");
          box.setAttribute("role", "tooltip");
          Object.assign(box.style, { maxWidth: "260px", padding: "10px 12px", color: "#34445b", fontFamily: "Arial, sans-serif", fontSize: "12px", lineHeight: "1.7", whiteSpace: "normal" });
          const title = document.createElement("strong");
          title.textContent = node?.name ?? "概念";
          title.style.overflowWrap = "anywhere";
          const detail = document.createElement("div");
          detail.style.color = "#7b8799";
          detail.textContent = node ? `掌握度 ${Math.round(node.mastery_score * 100)}% · ${masteryLevel(node.mastery_score).label} · ${index.neighbors.get(node.id)?.size ?? 0} 个关联概念` : "";
          box.append(title, detail);
          return box;
        },
      }],
    });
    const controller = new ConceptGraphController(graph, () => {
      if (!disposed) setError("图谱渲染失败，请重试。已加载的材料数据不会被修改。");
    }, layoutFactory);
    controllerRef.current = controller;

    const selectNode = (event: IElementEvent) => latestRef.current.onSelect(event.target.id);
    const clearSelection = () => latestRef.current.onSelect(null);
    const hoverEdge = (event: IElementEvent) => { void controller.hoverEdge(event.target.id); };
    const leaveEdge = () => { void controller.hoverEdge(null); };
    // G6 emits a transform while constructing its viewport, before getZoom is available.
    const updateZoom = () => { if (initialized && !disposed && !graph.destroyed) setZoom(Math.round(graph.getZoom() * 100)); };
    const events = [
      [NodeEvent.CLICK, selectNode], [CanvasEvent.CLICK, clearSelection],
      [EdgeEvent.POINTER_ENTER, hoverEdge], [EdgeEvent.POINTER_LEAVE, leaveEdge],
    ] as const;
    for (const [name, handler] of events) graph.on(name, handler);
    graph.on(GraphEvent.AFTER_TRANSFORM, updateZoom);

    const resize = new ResizeObserver(([entry]) => {
      if (disposed || !entry) return;
      const width = Math.round(entry.contentRect.width), height = Math.round(entry.contentRect.height);
      if (width < 1 || height < 1 || (width === size.width && height === size.height)) return;
      size = { width, height };
      cancelAnimationFrame(resizeFrame);
      resizeFrame = requestAnimationFrame(() => { if (!disposed) void controller.resize(size.width, size.height); });
    });
    resize.observe(host);
    void controller.update(latestRef.current.data).then(() => {
      if (disposed || graph.destroyed) return;
      initialized = true;
      void controller.select(latestRef.current.selectedId);
      setReady(true);
      updateZoom();
    });

    return () => {
      disposed = true;
      resize.disconnect();
      cancelAnimationFrame(resizeFrame);
      for (const [name, handler] of events) graph.off(name, handler);
      graph.off(GraphEvent.AFTER_TRANSFORM, updateZoom);
      if (controllerRef.current === controller) controllerRef.current = null;
      controller.dispose();
    };
  }, [generation, layoutFactory]);

  useEffect(() => { void controllerRef.current?.update(data); }, [data]);
  useEffect(() => { void controllerRef.current?.select(selectedId); }, [selectedId]);
  useEffect(() => { if (focusRequest) void controllerRef.current?.focus(focusRequest.id); }, [focusRequest]);

  return <div className="relative h-[460px] overflow-hidden bg-[#f9fbfd] sm:h-[620px]" data-testid="concept-canvas" data-ready={ready && !error} data-selected-id={selectedId ?? ""} data-node-count={data.nodes.length} data-edge-count={data.edges.length}>
    <div className="pointer-events-none absolute inset-0 opacity-60" style={{ backgroundImage: "radial-gradient(#d3dce7 0.65px, transparent 0.65px)", backgroundSize: "22px 22px" }} />
    <div ref={hostRef} className="absolute inset-0" role="img" aria-label={`知识关系图，${data.nodes.length} 个概念，${data.edges.length} 条关系。可拖拽、缩放，也可通过概念搜索选择节点。`} data-testid="g6-host" />
    {!ready && !error && <div className="absolute inset-0 grid place-items-center bg-slate-50/80 text-sm text-slate-500" role="status">正在排列知识关系…</div>}
    {error && <div className="absolute inset-0 grid place-items-center bg-slate-50/90 p-6"><div className="max-w-sm text-center"><p role="alert" className="text-sm leading-6 text-slate-600">{error}</p><button type="button" onClick={() => { setError(""); setReady(false); setGeneration((n) => n + 1); }} className="mt-4 text-sm font-semibold text-blue-700">重新加载图谱</button></div></div>}
    {ready && !error && data.nodes.length > 0 && <>
      <p className="pointer-events-none absolute bottom-4 left-4 rounded-lg border border-white/80 bg-white/80 px-2.5 py-1.5 text-[10px] text-slate-400">拖动节点或画布 · 滚轮缩放</p>
      <div className="absolute bottom-4 right-4 flex items-center gap-1 rounded-xl border border-slate-200 bg-white p-1 shadow-sm">
        <button type="button" onClick={() => void controllerRef.current?.zoom(0.8)} aria-label="缩小图谱" className="grid size-8 place-items-center rounded-lg text-lg text-slate-600 hover:bg-slate-50">−</button>
        <span className="min-w-10 text-center text-[10px] tabular-nums text-slate-400" aria-label="缩放比例">{zoom}%</span>
        <button type="button" onClick={() => void controllerRef.current?.zoom(1.25)} aria-label="放大图谱" className="grid size-8 place-items-center rounded-lg text-lg text-slate-600 hover:bg-slate-50">+</button>
        <span className="mx-1 h-4 border-l border-slate-100" />
        <button type="button" onClick={() => void controllerRef.current?.fit()} aria-label="适应画布" title="适应画布" className="grid size-8 place-items-center rounded-lg text-slate-500 hover:bg-slate-50"><GraphIcon name="fit" /></button>
      </div>
    </>}
  </div>;
}
