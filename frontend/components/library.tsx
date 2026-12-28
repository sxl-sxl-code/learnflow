"use client";
import { plainScripts } from "@/lib/scripts";
import { MathText } from "@/components/math-text";
import { useFolders } from "@/components/folders";

import Link from "next/link";
import { useState } from "react";
import { Instructions } from "./instructions";
import { AnalysisPanel } from "./analysis";
import { Upload } from "./pdf-upload";
import { Workspace } from "./research";
import { Card, PageHeader, ErrorBanner } from "./ui";
import { api } from "@/lib/api";
import { libraryEntries, research, errorText, scope, statusNames, type Entry } from "@/lib/research";

const pages = {
  reader: "论文精读",
  library: "个人知识库",
  ideas: "选题探索",
  review: "综述生成",
};
type Mode = keyof typeof pages;
export function Library({ mode }: { mode: Mode }) {
  return (
    <div className="space-y-6">
      <PageHeader title={pages[mode]} />
      <Workspace>{(rows, update, remove) => <Collection remove={remove} rows={rows} mode={mode} update={update} />}</Workspace>
    </div>
  );
}

function Collection({ rows, mode, update, remove }: { remove: (id: string) => void; rows: Entry[]; mode: Mode; update: (r: Entry) => void }) {
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [skillId, setSkillId] = useState("");
  const [importing, setImporting] = useState(false);
  const [instructions, setInstructions] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const { names, choose } = useFolders();
  const [folder, setFolder] = useState<string | null>(null);
  async function manage(row: Entry, deleting: boolean) {
    setError("");
    setBusy(true);
    try {
      if (deleting) {
        const effect = row.source_type === "pdf" ? "PDF 原件、标注及关联学习记录将一并删除。" : "单独上传的 PDF 会保留。";
        if (!window.confirm(`删除《${plainScripts(row.title)}》及其笔记？${effect}此操作无法撤销。`)) return;
        await research.remove(row.id);
        remove(row.id);
        setSelected(old => old.filter(id => id !== row.id && rows.find(r => r.id === id)?.metadata.reading?.attached_pdf !== row.id));
      } else {
        const next = await choose("移动到", row.metadata.folder);
        if (next !== undefined) update(await research.move(row.id, next));
      }
    } catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  }
  const shown = libraryEntries(rows).filter((row) => {
    const { paper, reading } = row.metadata;
    return (
      (folder === null || (row.metadata.folder || "") === folder) &&
      (!status || status === (reading?.status ?? "unread")) &&
      [
        row.title,
        reading?.attached_pdf ? rows.find(r => r.id === reading.attached_pdf)?.title : "",
        paper?.abstract,
        paper?.doi,
        paper?.authors,
        paper?.source,
        paper?.source_raw,
        reading?.tags,
        reading?.notes,
      ]
        .join(" ")
        .toLowerCase()
        .includes(q.trim().toLowerCase())
    );
  });
  async function check(row: Entry) {
    setBusy(true);
    setError("");
    try {
      update(
        row.ingestion_status === "failed"
          ? await api.retryResource(row.id, row.user_id)
          : await api.resource(row.id),
      );
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  const ids = Array.from(
    new Set(selected.map((id) => rows.find((r) => r.id === id)?.metadata.reading?.attached_pdf || id)),
  );
  return (
    <>
      <div className="flex flex-wrap items-center gap-3">
        <input
          className="field flex-1 basis-48"
          value={q}
          aria-label="筛选文献"
          onChange={(e) => setQ(e.target.value)}
          placeholder="搜索标题、作者、摘要、标签或笔记"
        />
        <select
          className="field"
          aria-label="阅读状态"
          value={status}
          onChange={(e) => setStatus(e.target.value)}
        >
          <option value="">全部状态</option>
          {Object.entries(statusNames).map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
        </select>
        <select aria-label="筛选文件夹" className="field max-w-48" value={folder ?? "全部文件夹"}
          onChange={e => setFolder(e.target.value === "全部文件夹" ? null : e.target.value)}>
          <option>全部文件夹</option><option value="">未分类</option>
          {names.map(n => <option key={n}>{n}</option>)}
        </select>
        <Upload defaultFolder={folder ?? ""} />
      </div>
      {error && <ErrorBanner message={error} />}
      <div
        className={
          mode === "reader"
            ? ""
            : "grid grid-cols-1 items-start gap-5 xl:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]"
        }
      >
        <Card>
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <span className="text-sm text-slate-500">共 {shown.length} 条</span>
            <div className="ml-auto flex items-center gap-4 whitespace-nowrap">
              {mode === "library" && <button className="research-link" onClick={async () => {
                const name = await choose("新建文件夹");
                if (name) setFolder(name);
              }}>＋ 新建文件夹</button>}
              <Link className="research-link" href="/search">
                检索文献 →
              </Link>
            </div>
          </div>
          {shown.length === 0 && (
            <p className="py-10 text-center text-sm text-slate-500">
              {rows.length ? "没有符合条件的收藏。" : "请先收藏论文或上传文本型 PDF。"}
            </p>
          )}
          {shown.map((r) => {
            const ready = r.ingestion_status === "completed";
            const reading = r.metadata.reading;
            const checked = selected.includes(r.id);
            const usable = ready && (scope(r) !== "仅题录" || reading?.attached_pdf);
            return (
              <div className="flex items-start gap-3 border-b border-slate-100 py-4 last:border-0" key={r.id}>
                {mode !== "reader" && (
                  <input
                    type="checkbox"
                    aria-label={plainScripts(r.title)} title={!usable ? "需要摘要或 PDF" : undefined}
                    className="mt-1 size-4 shrink-0 accent-blue-700"
                    checked={checked}
                    disabled={!usable || (!checked && selected.length >= 6)}
                    onChange={() =>
                      setSelected(checked ? selected.filter((id) => id !== r.id) : [...selected, r.id])
                    }
                  />
                )}
                <div className="min-w-0 space-y-2">
                  {ready ? (
                    <Link
                      className="break-words font-medium leading-6 hover:text-blue-700"
                      href={"/reader?id=" + r.id}
                    >
                      <MathText text={r.title} />
                    </Link>
                  ) : (
                    <p><MathText text={r.title} /></p>
                  )}
                  <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                    <span className="pill">
                      {r.metadata.pending_pdf && rows.some(file => file.id === r.metadata.pending_pdf && file.ingestion_status === "processing") ? "PDF 解析中" : reading?.attached_pdf ? "PDF 全文" : scope(r)}
                    </span>
                    {r.metadata.paper?.date} · {statusNames[reading?.status ?? "unread"]}
                    {reading?.tags.map((t) => (
                      <button key={t} className="break-all text-blue-700" onClick={() => setQ(t)}>
                        #{t}
                      </button>
                    ))}
                  </div>
                  {r.metadata.paper?.source && (
                    <p className="break-words text-xs text-slate-600">{r.metadata.paper.source}</p>
                  )}
                  {reading?.notes && (
                    <p className="line-clamp-2 break-words text-sm text-slate-500">{reading.notes}</p>
                  )}
                  {mode === "library" && <div className="flex flex-wrap items-center gap-4 text-sm">
                    <button disabled={busy || r.ingestion_status === "processing"} className="research-link max-w-full truncate" onClick={() => manage(r, false)}>
                      {r.metadata.folder || "未分类"} · 移动
                    </button>
                    <button disabled={busy || r.ingestion_status === "processing"} className="text-red-700" onClick={() => manage(r, true)}>删除</button>
                  </div>}
                  {!ready && (
                    <button className="research-link" disabled={busy} onClick={() => void check(r)}>
                      {r.ingestion_status === "failed" ? "重试解析" : "刷新解析状态"}
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </Card>
        {mode !== "reader" && (
          <Card className="min-w-0 space-y-4">
            <h2 className="font-semibold">
              {mode === "library" && "知识库问答 · "}已选 {ids.length} / 6 篇
            </h2>
            {selected.length > 0 ? (
              <div className="flex flex-wrap gap-2">
                {selected.map((id) => (
                  <button
                    className="pill max-w-full"
                    key={id}
                    onClick={() => setSelected(selected.filter((i) => i !== id))}
                  >
                    <span className="truncate"><MathText text={rows.find((r) => r.id === id)?.title ?? ""} /></span> ×
                  </button>
                ))}
              </div>
            ) : null}
            {(mode === "ideas" || mode === "review") && <Instructions mode={mode} text={instructions}
              change={setInstructions} skillId={skillId} select={setSkillId} importing={importing} setImporting={setImporting} />}
            <AnalysisPanel key={ids.join()} ids={ids} mode={mode}
              instructions={instructions} skillId={skillId} importing={importing} />
          </Card>
        )}
      </div>
    </>
  );
}
