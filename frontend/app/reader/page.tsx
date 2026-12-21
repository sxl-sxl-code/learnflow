"use client";
import Link from "next/link";
import { Suspense, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { Library } from "@/components/library";
import { Workspace } from "@/components/research";
import { Upload } from "@/components/pdf-upload";
import { FullText } from "@/components/full-text";
import { Publication, ScholarLink } from "@/components/publication";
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
  const [page, setPage] = useState<number>();
  const target = rows.find((r) => r.id === pdf) ?? item;
  function jump(p: Passage) {
    setActive(p.id);
    setPage(p.page ?? undefined);
    document.getElementById("reading-source")?.scrollIntoView({ block: "nearest" });
  }
  function choose(id: string) {
    setPdf(id);
    setPage(undefined);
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
      <Link href="/library" className="research-link">
        ← 个人知识库
      </Link>
      <header className="space-y-2">
        <div className="flex flex-wrap items-center gap-3 text-xs text-slate-500">
          <span className="pill">论文精读 · {scope(target)}</span>
          {paper?.date}
          {paper && <Publication paper={paper} />}
          <ScholarLink title={item.title} />
          {paper && (paper.pdf || paper.doi || paper.landing || target.source_type === "pdf") && (
            <a
              className="research-link"
              href={"https://openalex.org/" + paper.id}
              target="_blank"
              rel="noreferrer"
            >
              查看题录 ↗
            </a>
          )}
          {paper && target.source_type === "pdf" && <FullText paper={paper} />}
        </div>
        <h1 className="break-words text-2xl font-semibold leading-snug">{item.title}</h1>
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
            <option value="">仅查看题录或摘要，可在此关联已上传的 PDF</option>
            {rows
              .filter((r) => r.source_type === "pdf" && r.ingestion_status === "completed")
              .map((r) => (
                <option key={r.id} value={r.id}>
                  {r.title}
                </option>
              ))}
          </select>
          <button className={secondaryButton} disabled={busy} onClick={() => void save()}>
            保存关联
          </button>
          <Upload
            onReady={(r) => {
              update(r);
              choose(r.id);
              void save(r.id);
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
      <div className="grid grid-cols-1 items-start gap-5 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
        <section id="reading-source" className="min-w-0 lg:sticky lg:top-4">
          <Document
            key={target.id}
            item={target}
            active={active}
            page={page}
            setPage={setPage}
            focus={focus}
            select={(p) => {
              setFocus(p);
              setActive(p || null);
            }}
          />
        </section>
        <div className="min-w-0 space-y-4">
          <Card className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="font-semibold">阅读助手</h2>
              {focus && (
                <button className="pill" onClick={() => setFocus(undefined)}>
                  限定所选段落 ×
                </button>
              )}
            </div>
            {scope(target) === "仅题录" ? (
              <p className="text-sm text-slate-500">本条记录缺少摘要，请上传或关联 PDF 后精读。</p>
            ) : (
              <AnalysisPanel
                key={target.id + (focus ?? "")}
                ids={[target.id]}
                mode="reader"
                focus={focus}
                jump={jump}
                append={(text) => {
                  setNotes((old) => [old, text].filter(Boolean).join("\n\n"));
                  setSavedText("");
                  document.getElementById("notes")?.focus();
                }}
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
              placeholder="记录关键证据、你的疑问与下一步想法…"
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
  select,
}: {
  item: Entry;
  active: string | null;
  page?: number;
  setPage: (p?: number) => void;
  focus?: string;
  select: (id?: string) => void;
}) {
  const [units, setUnits] = useState<Passage[]>([]);
  const [source, setSource] = useState("");
  const [error, setError] = useState("");
  const [pdfError, setPdfError] = useState("");
  const [find, setFind] = useState("");
  const filtered = units.filter((p) => p.text.toLowerCase().includes(find.trim().toLowerCase()));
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
    if (active && (!page || !source))
      document.getElementById("unit-" + active)?.scrollIntoView({ block: "nearest" });
  }, [active, page, units, source]);
  return (
    <Card className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold">
          {page && source ? "PDF 原文 · 第 " + page + " 页" : pdf ? "分段文本" : scope(item)}
        </h2>
        {source && (
          <button className="research-link" onClick={() => setPage(page ? undefined : 1)}>
            {page ? "查看文本" : "查看 PDF 原文"}
          </button>
        )}
      </div>
      {error && <ErrorBanner message={error} />}
      {pdfError && <p className="text-sm text-amber-700">{pdfError}</p>}
      {page && source ? (
        <>
          <iframe
            title="论文原文"
            key={page}
            className="h-[68vh] w-full"
            src={source + "#page=" + page + "&view=FitH"}
          />
          <a target="_blank" rel="noreferrer" className="research-link" href={source + "#page=" + page}>
            新窗口查看 PDF ↗
          </a>
        </>
      ) : (
        <>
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
          <div className="max-h-[65vh] space-y-4 overflow-y-auto pr-1">
            {find && filtered.length === 0 && <p className="text-sm text-slate-500">未找到该关键词。</p>}
            {filtered.map((p) => (
              <article
                id={"unit-" + p.id}
                key={p.id}
                className={`space-y-2 rounded-xl p-3 ${active === p.id ? "bg-amber-50" : "bg-slate-50"}`}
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
                    {p.section}
                    <button className="pill" onClick={() => select(focus === p.id ? undefined : p.id)}>
                      {focus === p.id ? "取消选择" : "选段提问"}
                    </button>
                  </div>
                )}
                <p className="whitespace-pre-wrap break-words text-sm leading-7 text-slate-800">{p.text}</p>
              </article>
            ))}
          </div>
        </>
      )}
    </Card>
  );
}
