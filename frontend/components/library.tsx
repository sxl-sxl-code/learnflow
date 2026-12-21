"use client";

import Link from "next/link";
import { useState } from "react";
import { AnalysisPanel } from "./analysis";
import { Upload } from "./pdf-upload";
import { Workspace } from "./research";
import { Card, PageHeader, ErrorBanner } from "./ui";
import { api } from "@/lib/api";
import { errorText, scope, statusNames, type Entry } from "@/lib/research";

const pages = {
  reader: [
    "Paper reader",
    "论文精读",
    "上传文本型 PDF，或从知识库打开一篇论文。可切换原文与分段文本，按页核对证据。",
  ],
  library: [
    "My library",
    "个人科研知识库",
    "搜索题名、摘要、作者、标签和笔记。选取最多六篇材料，结合原文跨文献提问。",
  ],
  ideas: [
    "Research questions",
    "选题探索",
    "选择相关论文，结合实际约束提出候选问题。研究空白仍需另行检索验证。",
  ],
  review: [
    "Literature review",
    "综述生成",
    "选择文献，按主题整理观点和分歧。草稿仅覆盖所选材料，正式使用前请核对原文。",
  ],
};
type Mode = keyof typeof pages;
export function Library({ mode }: { mode: Mode }) {
  const [eyebrow, title, description] = pages[mode];
  return (
    <div className="space-y-6">
      <PageHeader eyebrow={eyebrow} title={title} description={description} />
      <Workspace>{(rows, update) => <Collection rows={rows} mode={mode} update={update} />}</Workspace>
    </div>
  );
}

function Collection({ rows, mode, update }: { rows: Entry[]; mode: Mode; update: (r: Entry) => void }) {
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const shown = rows.filter((row) => {
    const { paper, reading } = row.metadata;
    return (
      (!status || status === (reading?.status ?? "unread")) &&
      [
        row.title,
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
          placeholder="搜索收藏、标签与笔记"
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
        <Upload />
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
          <div className="mb-2 flex items-center justify-between">
            <span className="text-sm text-slate-500">共 {shown.length} 条</span>
            <Link className="research-link" href="/search">
              检索文献 →
            </Link>
          </div>
          {shown.length === 0 && (
            <p className="py-10 text-center text-sm text-slate-500">
              {rows.length ? "没有符合条件的收藏。" : "从检索页收藏论文，或上传你的第一篇 PDF。"}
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
                    aria-label={r.title}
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
                      {r.title}
                    </Link>
                  ) : (
                    <p>{r.title}</p>
                  )}
                  <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                    <span className="pill">
                      {scope(r)}
                      {reading?.attached_pdf ? " · 已关联 PDF" : ""}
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
                  {!ready && (
                    <button className="research-link" disabled={busy} onClick={() => void check(r)}>
                      {r.ingestion_status === "failed" ? "解析失败，重试" : "正在解析，刷新状态"}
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
              {mode === "library" ? "知识库问答" : pages[mode][1]} · 已选 {ids.length} 篇
            </h2>
            {selected.length > 0 ? (
              <div className="flex flex-wrap gap-2">
                {selected.map((id) => (
                  <button
                    className="pill max-w-full"
                    key={id}
                    onClick={() => setSelected(selected.filter((i) => i !== id))}
                  >
                    <span className="truncate">{rows.find((r) => r.id === id)?.title}</span> ×
                  </button>
                ))}
              </div>
            ) : (
              <p className="text-sm leading-6 text-slate-500">
                勾选有摘要或 PDF 的文献开始分析。已关联的 PDF 优先作为依据。
              </p>
            )}
            <AnalysisPanel key={ids.join()} ids={ids} mode={mode} />
          </Card>
        )}
      </div>
    </>
  );
}
