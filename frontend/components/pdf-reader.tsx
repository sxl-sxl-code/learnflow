"use client";

import { useEffect, useRef, useState } from "react";
import type { PDFDocumentProxy, RenderTask, TextLayer } from "pdfjs-dist";
import { research, errorText, locationLabel, type Entry, type Highlight, type Passage, type PdfAction } from "@/lib/research";
import { ErrorBanner } from "./ui";
import "./pdf-reader.css";

const colors = { yellow: "#facc15", green: "#4ade80", blue: "#60a5fa", pink: "#fb7185" };
const names = { yellow: "黄色", green: "绿色", blue: "蓝色", pink: "粉色" };
type Picked = { text: string; rects: Highlight["rects"]; x: number; y: number };
type Destination = { page: number; position?: [number, number]; heading?: string };

function reveal(box: HTMLDivElement, sheet: HTMLDivElement, target: Destination) {
  if (target.position) {
    const [x, y] = target.position;
    box.scrollTo(x * sheet.offsetWidth - 36, y * sheet.offsetHeight - 48);
    return;
  }
  box.scrollTo(0, 0);
  const heading = target.heading?.split(" > ").pop();
  if (!heading) return;
  const normalize = (s: string) => s.toLowerCase().replace(/\s+/g, "");
  const needle = normalize(heading);
  const spans = Array.from(sheet.querySelectorAll<HTMLElement>(".pdf-text span"));
  const match = spans.find((span, i) => normalize(spans.slice(i, i + 6).map((s) => s.textContent).join("")).includes(needle)
    && needle.startsWith(normalize(span.textContent || "")));
  if (match) {
    const rect = match.getBoundingClientRect(), bounds = box.getBoundingClientRect();
    box.scrollBy(rect.left - bounds.left - 20, rect.top - bounds.top - 30);
  }
}

type Props = {
  item: Entry;
  source: string;
  page: number;
  units: Passage[];
  setPage: (page: number) => void;
  update: (row: Entry) => void;
  ask: (q: PdfAction) => void;
  append: (text: string) => void;
};

export function PdfReader({ item, source, page, units, setPage, update, ask, append }: Props) {
  const [pdf, setPdf] = useState<PDFDocumentProxy>();
  const [zoom, setZoom] = useState(100);
  const [width, setWidth] = useState(0);
  const [drawer, setDrawer] = useState<"contents" | "marks" | null>(null);
  const [picked, setPicked] = useState<Picked>();
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [saving, setSaving] = useState(false);
  const destination = useRef<Destination | undefined>(undefined);
  const paintedPage = useRef(0);
  const box = useRef<HTMLDivElement>(null);
  const sheet = useRef<HTMLDivElement>(null);
  const surface = useRef<HTMLDivElement>(null);
  const marks = item.metadata.pdf_highlights ?? [];
  const count = pdf?.numPages ?? 0;

  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)));
    observer.observe(box.current!);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    let disposed = false;
    let task: ReturnType<typeof import("pdfjs-dist").getDocument> | undefined;
    async function load() {
      const lib = await import("pdfjs-dist");
      if (disposed) return;
      lib.GlobalWorkerOptions.workerSrc = "/pdfjs/build/pdf.worker.min.mjs?v=" + lib.version;
      const base = location.origin + "/pdfjs/";
      task = lib.getDocument({ url: source, cMapUrl: base + "cmaps/", cMapPacked: true,
        standardFontDataUrl: base + "standard_fonts/", wasmUrl: base + "wasm/" });
      const doc = await task.promise;
      if (!disposed) setPdf(doc);
    }
    void load().catch(() => { if (!disposed) setError("无法打开 PDF，请切换小节阅读或在新窗口查看原件。"); });
    return () => { disposed = true; void task?.destroy(); };
  }, [source]);

  useEffect(() => {
    if (!pdf || width < 1) return;
    const host = surface.current!;
    const paper = sheet.current!;
    let disposed = false;
    let paint: RenderTask | undefined;
    let layer: TextLayer | undefined;
    async function draw(doc: PDFDocumentProxy) {
      const [pdfPage, lib] = await Promise.all([doc.getPage(page), import("pdfjs-dist")]);
      if (disposed) return;
      setError("");
      setPicked(undefined);
      setMessage("");
      const container = box.current!;
      const keep = paintedPage.current === page;
      const previousY = keep ? container.scrollTop / (paper.offsetHeight || 1) : 0;
      const previousX = keep ? container.scrollLeft / (paper.offsetWidth || 1) : 0;
      const scale = (Math.max(100, width - 24) / pdfPage.getViewport({scale: 1}).width) * zoom / 100;
      const viewport = pdfPage.getViewport({scale});
      const ratio = Math.min(devicePixelRatio || 1, 2, Math.sqrt(12000000 / (viewport.width * viewport.height)));
      const canvas = document.createElement("canvas");
      canvas.width = Math.floor(viewport.width * ratio);
      canvas.height = Math.floor(viewport.height * ratio);
      canvas.style.width = viewport.width + "px";
      canvas.style.height = viewport.height + "px";
      const text = document.createElement("div");
      text.className = "pdf-text";
      text.style.setProperty("--total-scale-factor", String(scale * pdfPage.userUnit));
      host.replaceChildren(canvas, text);
      paper.style.width = viewport.width + "px";
      paper.style.height = viewport.height + "px";
      container.scrollTo(previousX * viewport.width, previousY * viewport.height);
      paint = pdfPage.render({ canvas, viewport, transform: [ratio, 0, 0, ratio, 0, 0] });
      layer = new lib.TextLayer({container: text, viewport, textContentSource: pdfPage.streamTextContent()});
      await Promise.all([paint.promise, layer.render()]);
      if (disposed) return;
      paintedPage.current = page;
      if (destination.current?.page === page) {
        reveal(container, paper, destination.current);
        destination.current = undefined;
      }
      if (!text.textContent?.trim()) setMessage("本页没有可选择的文字。");
    }
    void draw(pdf).catch(() => { if (!disposed) setError("此页加载失败，可尝试翻页或查看原件。"); });
    return () => { disposed = true; paint?.cancel(); layer?.cancel(); host.replaceChildren(); };
  }, [pdf, width, zoom, page]);

  useEffect(() => {
    const paper = sheet.current!;
    const viewport = box.current!;
    function capture() {
      const selection = window.getSelection();
      if (!selection?.rangeCount || selection.isCollapsed || !surface.current?.contains(selection.anchorNode)
          || !surface.current.contains(selection.focusNode)) {
        setPicked(undefined);
        return;
      }
      const text = selection.toString().trim();
      const bounds = paper.getBoundingClientRect();
      const outer = viewport.getBoundingClientRect();
      const range = selection.getRangeAt(0);
      const rects: Highlight["rects"] = [];
      for (const r of range.getClientRects()) {
        const left = Math.max(r.left, bounds.left), top = Math.max(r.top, bounds.top);
        const w = Math.min(bounds.right, r.right) - left, h = Math.min(bounds.bottom, r.bottom) - top;
        if (w > 1 && h > 1) rects.push([(left - bounds.left) / bounds.width, (top - bounds.top) / bounds.height,
          w / bounds.width, h / bounds.height]);
      }
      if (!text || !rects.length || text.length > 4000 || rects.length > 160) {
        setPicked(undefined);
        if (text) setMessage("请缩小选区，单次最多选择 4000 个字符、160 行。");
        return;
      }
      const r = range.getBoundingClientRect();
      const x = Math.max(4, Math.min(outer.width - 266, r.left - outer.left));
      const y = Math.max(4, Math.min(outer.height - 86, r.top - outer.top > 90 ? r.top - outer.top - 85 : r.bottom - outer.top + 6));
      setMessage("");
      setPicked({text, rects, x, y});
    }
    document.addEventListener("selectionchange", capture);
    return () => document.removeEventListener("selectionchange", capture);
  }, []);

  function clear() {
    window.getSelection()?.removeAllRanges();
    setPicked(undefined);
  }
  function go(n: number, target?: Destination) {
    if (!count || n < 1 || n > count || !Number.isInteger(n)) return;
    clear();
    setDrawer(null);
    destination.current = target;
    if (target && n === page && paintedPage.current === n && box.current && sheet.current) {
      reveal(box.current, sheet.current, target);
      destination.current = undefined;
    }
    setPage(n);
  }
  async function changeMark(color?: Highlight["color"], remove?: string) {
    if (saving || (!remove && !picked)) return;
    setSaving(true);
    setError("");
    try {
      const row = remove ? await research.removeHighlight(item.id, remove) :
        await research.highlight(item.id, {page, color: color!, text: picked!.text, rects: picked!.rects});
      update(row);
      clear();
      setMessage(remove ? "已移除高亮" : "已保存高亮");
    } catch (err) { setError(errorText(err)); }
    finally { setSaving(false); }
  }
  return (
    <div className="pdf-reader">
      <div className="pdf-controls">
        <button aria-pressed={drawer === "contents"} onClick={() => setDrawer(drawer === "contents" ? null : "contents")}>目录</button>
        <button aria-pressed={drawer === "marks"} onClick={() => setDrawer(drawer === "marks" ? null : "marks")}>标注 {marks.length}</button>
        <div className="pdf-pager flex items-center">
          <button aria-label="上一页" disabled={page <= 1} onClick={() => go(page - 1)}><span aria-hidden="true">←</span> 上一页</button>
          <input key={page} aria-label="页码" defaultValue={page} inputMode="numeric" className="w-10 rounded border border-slate-200 py-1 text-center"
            onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }}
            onBlur={(e) => { go(Number(e.target.value)); e.target.value = String(page); }} />
          <span className="ml-1 text-slate-500">/ {count || "…"}</span>
          <button aria-label="下一页" disabled={page >= count} onClick={() => go(page + 1)}>下一页 <span aria-hidden="true">→</span></button>
        </div>
        <div className="flex items-center">
          <button aria-label="缩小" disabled={zoom <= 75} onClick={() => setZoom(zoom - 25)}>−</button>
          <button title="适应宽度" onClick={() => setZoom(100)}>{zoom}%</button>
          <button aria-label="放大" disabled={zoom >= 300} onClick={() => setZoom(zoom + 25)}>＋</button>
        </div>
      </div>
      {error && <ErrorBanner message={error} />}
      <div className="pdf-viewport relative">
        <div ref={box} className="pdf-scroll" tabIndex={0} role="region" aria-label="PDF 阅读区"
          onKeyDown={(e) => {
            if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
              e.preventDefault();
              go(page + (e.key === "ArrowRight" ? 1 : -1));
            }
          }} onScroll={() => { if (picked) clear(); }}>
          {!count && !error && <p className="p-6 text-center text-sm text-slate-600">正在打开 PDF…</p>}
          <div ref={sheet} className="pdf-sheet">
            <div ref={surface} />
            {marks.filter((m) => m.page === page).flatMap((m) => m.rects.map(([x,y,w,h],i) =>
              <span key={m.id+i} data-highlight={m.id} className="pointer-events-none absolute mix-blend-multiply"
                style={{left:x*100+"%",top:y*100+"%",width:w*100+"%",height:h*100+"%",background:colors[m.color],opacity:0.48}} />
            ))}
          </div>
        </div>
        {picked && <div role="toolbar" aria-label="选文操作" className="pdf-actions" style={{left:picked.x, top:picked.y}}
          onMouseDown={(e) => e.preventDefault()}>
          <div className="flex justify-around">
            {(["translate","explain","ask"] as const).map((action) => <button key={action}
              onClick={() => { ask({page,text:picked.text,action,key:Date.now()}); clear(); }}>
              {{translate:"翻译",explain:"解释",ask:"提问"}[action]}</button>)}
            <button onClick={() => { append("第 " + page + " 页｜" + picked.text); clear(); }}>摘录</button>
            <button onClick={() => { if (!navigator.clipboard) return setMessage("请使用系统复制快捷键"); void navigator.clipboard.writeText(picked.text).then(() => { clear(); setMessage("已复制"); }).catch(() => setMessage("请使用系统复制快捷键")); }}>复制</button>
          </div>
          <div className="flex items-center justify-around border-t border-slate-600 px-2 pt-1">
            <span className="text-xs text-slate-300">高亮</span>
            {(Object.keys(colors) as Highlight["color"][]).map((c) => <button key={c} aria-label={names[c]+"高亮"} disabled={saving}
              onClick={() => void changeMark(c)}><span className="block size-4 rounded-full" style={{background:colors[c]}} /></button>)}
            <button aria-label="取消划词" onClick={clear}>×</button>
          </div>
        </div>}
        {drawer && <aside className="absolute inset-y-0 left-0 z-10 w-72 max-w-full overflow-y-auto border-r border-slate-200 bg-white p-3 text-sm shadow-lg">
          <div className="mb-3 flex justify-between font-semibold">{drawer === "contents" ? "论文目录" : "我的标注"}
            <button onClick={() => setDrawer(null)} aria-label="关闭侧栏">×</button></div>
          {drawer === "contents" ? units.map((unit) => (
            <button key={unit.id} className="block w-full rounded-lg p-2 text-left hover:bg-blue-50" onClick={() => go(unit.page || 1, {page: unit.page || 1, heading: unit.section || undefined})}>
              {unit.section || unit.scope} <span className="text-xs text-slate-500">{locationLabel(unit)}</span>
            </button>
          )) : marks.map((mark) => (
            <div key={mark.id} className="mb-3 border-l-4 pl-2" style={{borderColor:colors[mark.color]}}>
              <button className="line-clamp-3 w-full text-left" onClick={() => {
                go(mark.page, {page:mark.page, position:[mark.rects[0][0], mark.rects[0][1]]});
              }}>{mark.text}</button>
              <div className="mt-1 flex justify-between text-xs text-slate-500">第 {mark.page} 页
                <button onClick={() => { ask({page:mark.page,text:mark.text,action:"ask",key:Date.now()}); setDrawer(null); }}>提问</button>
                <button onClick={() => void changeMark(undefined,mark.id)} disabled={saving}>删除高亮</button></div>
            </div>
          ))}
          {drawer === "marks" && !marks.length && <p>在原文中选中文字，点击颜色即可高亮。</p>}
          {drawer === "contents" && !units.length && <p>暂无章节信息，可用页码跳转。</p>}
        </aside>}
      </div>
      <div className="flex flex-wrap justify-between gap-2 px-3 py-2 text-xs text-slate-500">
        <span role="status">{message || "划选文字可翻译、提问或高亮"}</span>
        <a className="text-blue-700" target="_blank" rel="noreferrer" href={source + "#page=" + page}>查看原件 ↗</a>
      </div>
    </div>
  );
}
