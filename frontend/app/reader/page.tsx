"use client";
import { api } from "@/lib/api";
import { MathText } from "@/components/math-text";
import Link from "next/link";
import { Suspense, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { Library } from "@/components/library";
import { Workspace } from "@/components/research";
import { Upload } from "@/components/pdf-upload";
import { FullText } from "@/components/full-text";
import { Publication, ScholarLink } from "@/components/publication";
import { PdfReader } from "@/components/pdf-reader";
import { AnalysisPanel } from "@/components/analysis";
import { Card, ErrorBanner, primaryButton, secondaryButton } from "@/components/ui";
import {
  research,
  errorText,
  scope,
  statusNames,
  locationLabel,
  type Entry,
  type Notes,
  type PdfAction,
  type Passage,
} from "@/lib/research";

export default function Reader() {
  return (
    <Suspense fallback={<p>打开论文…</p>}>
      <Route />
    </Suspense>
  );
}
function Route() {
  const params = useSearchParams();
  const id = params.get("id");
  if (!id) return <Library mode="reader" />;
  return (
    <Workspace>
      {(rows, update) => {
        const item = rows.find((r) => r.id === id);
        if (!item)
          return (
            <Link className="research-link" href="/library">
              没有找到该论文，返回知识库 →
            </Link>
          );
        return <Desk key={id} item={item} rows={rows} update={update} initial={params.get("unit")} />;
      }}
    </Workspace>
  );
}

function Desk({
  item,
  rows,
  update,
  initial,
}: {
  item: Entry;
  rows: Entry[];
  update: (r: Entry) => void;
  initial: string | null;
}) {
  const paper = item.metadata.paper;
  const saved = item.metadata.reading;
  const [notes, setNotes] = useState(saved?.notes ?? "");
  const [status, setStatus] = useState<Notes["status"]>(saved?.status ?? "unread");
  const [tags, setTags] = useState(saved?.tags.join(", ") ?? "");
  const [pdf, setPdf] = useState(saved?.attached_pdf ?? "");
  const [savedText, setSavedText] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [focus, setFocus] = useState<string>();
  const [active, setActive] = useState(initial);
  const [quote, setQuote] = useState<PdfAction>();
  const [wide, setWide] = useState(false);
  const [page, setPage] = useState<number | undefined>(initial ? undefined : 1);
  useEffect(() => {
    if (!wide) return;
    function escape(e: KeyboardEvent) { if (e.key === "Escape") setWide(false); }
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    window.addEventListener("keydown", escape);
    return () => { document.body.style.overflow = overflow; window.removeEventListener("keydown", escape); };
  }, [wide]);
  function append(text: string) {
    const next = [notes, text].filter(Boolean).join("\n\n");
    if (next.length > 30000) {
      setError("加入摘录后会超过 30000 字，请先整理笔记。");
      return;
    }
    setError("");
    setNotes(next);
    setSavedText("摘录已添加，请保存笔记。");
    document.getElementById("notes")?.focus();
  }
  const target = rows.find((r) => r.id === pdf) ?? item;
  function jump(p: Passage) {
    const section = p.section_id || (p.id.startsWith("section:") ? p.id : undefined);
    setActive(section ?? p.id);
    setPage(section ? undefined : p.page ?? undefined);
    document.getElementById("reading-source")?.scrollIntoView({ block: "nearest" });
  }
  function choose(id: string) {
    setPdf(id);
    setPage(1);
    setQuote(undefined);
    setActive(null);
    setFocus(undefined);
    setSavedText("");
  }
  async function save(attached = pdf) {
    setError("");
    setSavedText("");
    setBusy(true);
    try {
      update(
        await research.notes(item.id, {
          notes,
          tags: tags.split(/[,，]/),
          status,
          attached_pdf: attached || null,
        }),
      );
      setSavedText("已保存到知识库");
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="space-y-5">
      <Link href={"/library?" + new URLSearchParams({ folder: item.metadata.folder || "" })} className="research-link break-all">
        ← {item.metadata.folder || "未分类"}
      </Link>
      <header className="space-y-2">
        <div className="flex flex-wrap items-center gap-3 text-xs text-slate-500">
          <span className="pill">{scope(target)}</span>
          {paper?.date}
          {paper && <Publication paper={paper} />}
          <ScholarLink title={item.title} />
          {paper && (paper.pdf || paper.doi || paper.landing || target.source_type === "pdf") && (
            <a
              className="research-link"
              href={paper.provider && !["auto","openalex","crossref"].includes(paper.provider) && paper.landing?.startsWith("https://") ? paper.landing : paper.provider === "crossref" && paper.doi?.startsWith("https://doi.org/") ? paper.doi : "https://openalex.org/" + paper.id}
              target="_blank"
              rel="noreferrer"
            >
              查看题录 ↗
            </a>
          )}
          {paper && target.source_type === "pdf" && <FullText paper={paper} />}
        </div>
        <h1 className="break-words text-2xl font-semibold leading-snug"><MathText text={item.title} /></h1>
        {paper && <p className="text-sm text-slate-500">{paper.authors.join(" · ")}</p>}
      </header>
      {paper && target.source_type !== "pdf" && <FullText paper={paper} prominent />}
      {paper && (
        <div className="flex flex-wrap items-center gap-3">
          <select
            aria-label="关联全文"
            className="field w-full max-w-full flex-auto sm:w-64"
            value={pdf}
            onChange={(e) => choose(e.target.value)}
          >
            <option value="">选择已上传的 PDF</option>
            {rows
              .filter((r) => r.source_type === "pdf" && r.ingestion_status === "completed")
              .map((r) => (
                <option key={r.id} value={r.id}>
                  {r.title}
                </option>
              ))}
          </select>
          <button className={secondaryButton} disabled={busy} onClick={() => void save()}>
            {!pdf && saved?.attached_pdf ? "解除关联" : "关联 PDF"}
          </button>
          <Upload paperId={item.id}
            onReady={async (r) => {
              const refreshed: Entry = await api.resource(item.id);
              update(r);
              update(refreshed);
              if (refreshed.metadata.reading?.attached_pdf !== r.id) throw new Error("请重新关联 PDF。");
              choose(r.id);
              setSavedText("已关联 PDF");
            }}
          />
        </div>
      )}
      {error && <ErrorBanner message={error} />}
      {savedText && (
        <p className="text-sm text-emerald-700" role="status">
          {savedText}
        </p>
      )}
      <div className={`${target.source_type === "pdf" ? "pdf-desk" : ""} grid grid-cols-1 items-start gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(310px,33%)] ${wide ? "fixed inset-0 z-50 overflow-y-auto reader-wide p-3" : ""}`}>
        <section id="reading-source" className={target.source_type === "pdf" ? "min-w-0" : "min-w-0 lg:sticky lg:top-4"}>
          <Document
            key={target.id}
            item={target}
            update={update}
            wide={wide}
            expand={() => setWide(!wide)}
            ask={(value) => { setFocus(undefined); setQuote(value); }}
            append={append}
            active={active}
            page={page}
            setPage={setPage}
            focus={focus}
            select={(p) => {
              setQuote(undefined);
              setFocus(p);
              setActive(p || null);
            }}
          />
        </section>
        <div className="reading-tools min-w-0 space-y-4">
          <Card className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="flex items-center gap-2 font-semibold"><span aria-hidden="true" className="grid size-8 place-items-center rounded-full bg-aqua">✦</span>阅读助手</h2>
              {quote && <button className="pill" onClick={() => setQuote(undefined)}>取消选文 ×</button>}
              {focus && (
                <button className="pill" onClick={() => setFocus(undefined)}>
                  限定所选内容 ×
                </button>
              )}
            </div>
            {scope(target) === "仅题录" ? (
              <p className="text-sm text-slate-500">本条记录缺少摘要，请上传或关联 PDF 后精读。</p>
            ) : (
              <AnalysisPanel
                key={target.id + (focus ?? "") + (quote?.key ?? "")}
                quote={quote}
                ids={[target.id]}
                mode="reader"
                focus={focus}
                jump={jump}
                append={append}
              />
            )}
          </Card>
          <Card className="space-y-3">
            <div className="flex items-center justify-between">
              <h2 className="font-semibold">阅读笔记</h2>
              <select
                aria-label="阅读状态"
                className="field"
                value={status}
                onChange={(e) => {
                  setStatus(e.target.value as Notes["status"]);
                  setSavedText("");
                }}
              >
                {Object.entries(statusNames).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
              </select>
            </div>
            <input
              className="field w-full"
              aria-label="标签"
              placeholder="标签，用逗号分隔"
              value={tags}
              onChange={(e) => {
                setTags(e.target.value);
                setSavedText("");
              }}
            />
            <textarea
              className="field w-full"
              aria-label="阅读笔记"
              id="notes"
              rows={7}
              maxLength={30000}
              placeholder="写下笔记…"
              value={notes}
              onChange={(e) => {
                setNotes(e.target.value);
                setSavedText("");
              }}
            />
            <button className={primaryButton} disabled={busy} onClick={() => void save()}>
              保存笔记
            </button>
            <p className="text-xs text-emerald-700">{savedText}</p>
            {error && <ErrorBanner message={error} />}
          </Card>
        </div>
      </div>
    </div>
  );
}

function Document({
  item,
  active,
  page,
  setPage,
  focus,
  select, update, wide, expand, ask, append,
}: {
  update: (row: Entry) => void;
  wide: boolean;
  expand: () => void;
  ask: (quote: PdfAction) => void;
  append: (text: string) => void;
  item: Entry;
  active: string | null;
  page?: number;
  setPage: (p?: number) => void;
  focus?: string;
  select: (id?: string) => void;
}) {
  const [units, setUnits] = useState<Passage[]>([]);
  const [lastPage, setLastPage] = useState(1);
  const [source, setSource] = useState("");
  const [error, setError] = useState("");
  const [pdfError, setPdfError] = useState("");
  const [find, setFind] = useState("");
  const activeId = units.find((p) => active && p.anchors?.includes(active))?.id ?? active;
  const filtered = units.filter((p) => [p.section, p.text].join(" ").toLowerCase().includes(find.trim().toLowerCase()));
  const pdf = item.source_type === "pdf";
  useEffect(() => {
    let current = true;
    let url = "";
    research
      .units(item.id)
      .then((u) => {
        if (current) setUnits(u);
      })
      .catch((e) => {
        if (current) setError(errorText(e));
      });
    if (pdf)
      void research
        .pdf(item.id)
        .then((blob) => {
          if (current) {
            url = URL.createObjectURL(blob);
            setSource(url);
          }
        })
        .catch((e) => {
          if (current) setPdfError(errorText(e));
        });
    return () => {
      current = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [item.id, pdf]);
  useEffect(() => {
    if (activeId && (!page || !source))
      document.getElementById("unit-" + activeId)?.scrollIntoView({ block: "nearest" });
  }, [activeId, page, units, source]);
  return (
    <Card className="space-y-3 !p-3">
      <div className="flex flex-wrap items-center justify-between gap-2 px-1">
        <h2 className="font-semibold">
          {page && source ? "PDF 原文 · 第 " + page + " 页" : pdf ? "按小节阅读" : scope(item)}
        </h2>
        {source && (
          <div className="flex gap-3">
          <button className="research-link" onClick={() => { if (page) setLastPage(page); setPage(page ? undefined : lastPage); }}>
            {page ? "小节阅读" : "查看 PDF 原文"}
          </button>
          <button className="research-link" onClick={expand}>{wide ? "退出全屏" : "全屏阅读"}</button>
          </div>
        )}
      </div>
      {error && <ErrorBanner message={error} />}
      {pdfError && <p className="text-sm text-amber-700">{pdfError}</p>}
      {page && source ? (
        <PdfReader item={item} source={source} units={units} page={page} setPage={setPage}
          ask={ask} append={append} update={update} />
      ) : (
        <>
          {pdf && units.some((p) => p.headings?.length) && (
            <select className="field w-full" aria-label="跳转到小节" value="" onChange={(e) => {
              const id = e.target.value;
              setFind("");
              requestAnimationFrame(() => document.getElementById("unit-" + id)?.scrollIntoView({block: "start"}));
            }}>
              <option disabled value="">跳转到小节…</option>
              {units.flatMap(p => p.headings?.map((heading, index) => (
                <option key={p.id + ":" + index} value={p.id}>
                  {"　".repeat(Math.min(5, heading.level - 1))}{heading.title}
                </option>
              )) ?? [])}
            </select>
          )}
          {pdf && (
            <input
              type="search"
              className="field w-full"
              aria-label="查找段落"
              placeholder="在文中查找…"
              value={find}
              onChange={(e) => setFind(e.target.value)}
            />
          )}
          <div className="reading-sections max-h-[65vh] space-y-4 overflow-y-auto pr-1">
            {find && filtered.length === 0 && <p className="text-sm text-slate-500">未找到该关键词。</p>}
            {filtered.map((p) => (
              <article
                id={"unit-" + p.id}
                key={p.id}
                className={`space-y-2 rounded-xl p-3 ${activeId === p.id ? "bg-amber-50" : "bg-slate-50"}`}
              >
                {pdf && (
                  <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                    {source ? (
                      <button className="research-link" onClick={() => setPage(p.page ?? 1)}>
                        {locationLabel(p)} ↗
                      </button>
                    ) : (
                      locationLabel(p)
                    )}
                    <button className="pill" onClick={() => select(focus === p.id ? undefined : p.id)}>
                      {focus === p.id ? "取消选择" : p.section ? "选节提问" : "选段提问"}
                    </button>
                  </div>
                )}
                {pdf && p.section && <h3 className="font-semibold leading-6">{p.section}</h3>}
                <p className="whitespace-pre-wrap break-words text-sm leading-7 text-slate-800"><MathText text={p.text} /></p>
              </article>
            ))}
          </div>
        </>
      )}
    </Card>
  );
}
