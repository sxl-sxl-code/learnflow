"use client";
import { plainScripts } from "@/lib/scripts";
import { MathText } from "@/components/math-text";
import { useFolders } from "@/components/folders";

import Link from "next/link";
import { Suspense, useState } from "react";
import { useSearchParams } from "next/navigation";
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
      <Workspace>{(rows, update, remove) => {
        const props = { rows, mode, update, remove };
        return mode === "library" ? (
          <Suspense><FolderBrowser {...props} /></Suspense>
        ) : <Collection {...props} />;
      }}</Workspace>
    </div>
  );
}

type CollectionProps = {
  remove: (id: string) => void;
  rows: Entry[];
  mode: Mode;
  update: (r: Entry) => void;
};

function FolderBrowser(props: CollectionProps) {
  const folder = useSearchParams().get("folder");
  return <Collection key={folder === null ? "root" : "folder:" + folder} {...props} initialFolder={folder} />;
}

function folderUrl(name: string) {
  return "/library?" + new URLSearchParams({ folder: name });
}

function FolderGrid({ names, entries }: { names: string[]; entries: Entry[] }) {
  const counts = new Map<string, number>();
  for (const row of entries) {
    const name = row.metadata.folder || "";
    counts.set(name, (counts.get(name) ?? 0) + 1);
  }
  const folders = [...new Set([...names, ...counts.keys()])].filter(Boolean).concat("");
  return (
    <ul aria-label="文件夹" className="grid grid-cols-[repeat(auto-fill,minmax(min(8.5rem,100%),1fr))] gap-2 pt-3">
      {folders.map(name => (
        <li key={name}>
          <Link href={folderUrl(name)} className="group flex h-full flex-col items-center gap-1 rounded-2xl px-2 py-4 text-center transition hover:bg-teal-50 focus-visible:outline-teal-700">
            <svg viewBox="0 0 100 78" aria-hidden="true" className="mb-2 w-20 drop-shadow-sm transition group-hover:-translate-y-1">
              <path fill={name ? "#30988c" : "#8598a6"} d="M4 13Q4 5 12 5H36Q40 5 43 8L50 15H88Q96 15 96 23V63Q96 72 88 72H12Q4 72 4 63Z" />
              <rect x="10" y="21" width="80" height="39" rx="4" fill="#dcecec" />
              <rect x="8" y="25" width="84" height="39" rx="4" fill="white" />
              <path fill={name ? "#77d4c4" : "#becdd6"} d="M2 36Q1 29 9 29H91Q99 29 98 36L95 66Q94 73 87 73H13Q6 73 5 66Z" />
            </svg>
            <span className="w-full break-all font-medium">{name || "未分类"}</span>
            <span className="text-sm tabular-nums text-slate-600">{counts.get(name) ?? 0} 篇</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

function Collection({ rows, mode, update, remove, initialFolder = null }: CollectionProps & { initialFolder?: string | null }) {
  const library = mode === "library";
  const analyzing = mode === "ideas" || mode === "review";
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [skillId, setSkillId] = useState("");
  const [importing, setImporting] = useState(false);
  const [instructions, setInstructions] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const { names, choose } = useFolders();
  const [folder, setFolder] = useState<string | null>(initialFolder);
  const root = library && folder === null;
  const browsing = root && !q.trim() && !status;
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
  const entries = libraryEntries(rows);
  const shown = browsing ? [] : entries.filter((row) => {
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
  if (root && !browsing) {
    const byName = new Intl.Collator("zh");
    shown.sort((a, b) => byName.compare(a.metadata.folder || "", b.metadata.folder || ""));
  }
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
          placeholder={library ? root ? "搜索知识库" : "搜索当前文件夹" : "搜索标题、作者、摘要、标签或笔记"}
          type="search"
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
        {!library && <select aria-label="筛选文件夹" className="field max-w-48" value={folder ?? "全部文件夹"}
          onChange={e => setFolder(e.target.value === "全部文件夹" ? null : e.target.value)}>
          <option>全部文件夹</option><option value="">未分类</option>
          {names.map(n => <option key={n}>{n}</option>)}
        </select>}
        <Upload defaultFolder={folder ?? ""} />
      </div>
      {error && <ErrorBanner message={error} />}
      <div
        className={
          !analyzing
            ? ""
            : "grid grid-cols-1 items-start gap-5 xl:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]"
        }
      >
        <Card>
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            {library ? (
              <nav aria-label="文件夹路径" className="flex min-w-0 flex-wrap items-center gap-2 font-medium">
                {browsing ? <span>全部文件夹</span> : <>
                  <Link className="research-link" href="/library" onClick={() => { setQ(""); setStatus(""); }}>全部文件夹</Link>
                  <span aria-hidden="true">/</span>
                  <span className="break-all">{root ? "筛选结果" : folder || "未分类"}</span>
                </>}
                <span className="text-sm font-normal">{browsing ? entries.length : shown.length} 篇</span>
              </nav>
            ) : <span className="text-sm text-slate-500">共 {shown.length} 条</span>}
            <div className="ml-auto flex items-center gap-4 whitespace-nowrap">
              {root && <button className="research-link" onClick={async () => {
                if (await choose("新建文件夹")) { setQ(""); setStatus(""); }
              }}>＋ 新建文件夹</button>}
              <Link className="research-link" href="/search">
                检索文献 →
              </Link>
            </div>
          </div>
          {browsing && <FolderGrid names={names} entries={entries} />}
          {!browsing && shown.length === 0 && (
            <p className="py-10 text-center text-sm text-slate-500">
              {library ? (q.trim() || status ? "未找到文献" : "文件夹为空") : rows.length ? "没有符合条件的收藏。" : "请先收藏论文或上传文本型 PDF。"}
            </p>
          )}
          {shown.map((r, index) => {
            const name = r.metadata.folder || "";
            const ready = r.ingestion_status === "completed";
            const reading = r.metadata.reading;
            const checked = selected.includes(r.id);
            const usable = ready && (scope(r) !== "仅题录" || reading?.attached_pdf);
            return (
              <div key={r.id} className="border-b border-slate-100 last:border-0">
                {root && (!index || name !== (shown[index - 1].metadata.folder || "")) && (
                  <Link className="research-link mt-4 inline-block break-all font-semibold" href={folderUrl(name)}>{name || "未分类"} →</Link>
                )}
                <div className={library ? "flex flex-wrap items-start gap-3 py-4" : "flex items-start gap-3 py-4"}>
                  {analyzing && (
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
                  <div className="min-w-0 flex-1 basis-60 space-y-2">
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
                    {!ready && (
                      <button className="research-link" disabled={busy} onClick={() => void check(r)}>
                        {r.ingestion_status === "failed" ? "重试解析" : "刷新解析状态"}
                      </button>
                    )}
                  </div>
                  {library && <div className="ml-auto flex items-center gap-4 text-sm">
                    <button disabled={busy || r.ingestion_status === "processing"} className="research-link max-w-full truncate" onClick={() => manage(r, false)}>
                      移动
                    </button>
                    <button disabled={busy || r.ingestion_status === "processing"} className="text-red-700" onClick={() => manage(r, true)}>删除</button>
                  </div>}
                </div>
              </div>
            );
          })}
        </Card>
        {analyzing && (
          <Card className="min-w-0 space-y-4">
            <h2 className="font-semibold">
              已选 {ids.length} / 6 篇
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
            <Instructions mode={mode} text={instructions}
              change={setInstructions} skillId={skillId} select={setSkillId} importing={importing} setImporting={setImporting} />
            <AnalysisPanel key={ids.join()} ids={ids} mode={mode}
              instructions={instructions} skillId={skillId} importing={importing} />
          </Card>
        )}
      </div>
    </>
  );
}
