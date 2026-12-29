"use client";

import { MathText } from "@/components/math-text";
import { Discovery } from "@/components/discovery";
import Link from "next/link";
import { useState } from "react";
import { Card, primaryButton } from "@/components/ui";
import { Workspace } from "@/components/research";
import { libraryEntries, scope, type Entry } from "@/lib/research";
import { storage } from "@/lib/storage";

export default function Home() {
  return (
    <Workspace progressive guest={<Welcome />}>{(rows, update, _, loading) => <Explorer rows={rows} update={update} loading={loading} />}</Workspace>
  );
}

function Welcome() {
  return (
    <div className="space-y-5">
      <header className="surface relative isolate overflow-hidden px-6 py-7 sm:px-9 sm:py-8">
        <svg viewBox="0 0 600 240" aria-hidden="true" preserveAspectRatio="xMaxYMax meet"
          className="absolute bottom-0 right-0 -z-10 w-[54%] opacity-40 lg:opacity-100">
          <defs>
            <pattern id="hatch" width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(38)">
              <path d="M0 0V7" stroke="#325253" strokeWidth="1.2" opacity=".32" />
            </pattern>
          </defs>
          <path d="M85 240Q205 -102 420 104T655 50V240Z" fill="url(#hatch)" />
          <path d="M55 240C182 240 215 28 336 68S490 228 625 53V240Z" fill="var(--color-sun)" />
          <path d="M103 240C246 236 255 106 384 132S480 25 610 26V240Z" fill="var(--color-mint)" />
          <path d="M155 240C300 180 321 222 420 188S520 70 615 98V240Z" fill="var(--color-aqua)" />
          <path d="M95 237Q258 116 336 68T529 74" stroke="#303636" fill="none" strokeDasharray="4 6" />
          {[[336,68],[529,74],[420,188]].map(([x,y]) => (
            <circle key={x} cx={x} cy={y} r="6" fill="#292a2f" stroke="white" strokeWidth="3"/>
          ))}
        </svg>
        <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">科研发现</h1>
        <p className="mt-3 max-w-lg text-sm leading-6 text-slate-600">
          追踪研究热点和最新论文。
        </p>
      </header>
      <Card className="flex flex-wrap items-center justify-between gap-5 sm:p-8">
        <p className="text-sm text-slate-600">登录后查看推荐，继续阅读上次的论文。</p>
        <Link href="/auth" className={primaryButton}>登录或注册 <span className="ml-4" aria-hidden="true">↗</span></Link>
      </Card>
      <div className="grid gap-4 sm:grid-cols-3">
        {[
          ["/search", "文献检索", "按标题、关键词或 DOI 搜索", "bg-sun", "M16 16l5 5 M18 10a8 8 0 1 1-16 0 8 8 0 1 1 16 0"],
          ["/reader", "论文精读", "划词提问、高亮和摘录", "bg-mint", "M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14"],
          ["/chat", "科研对话", "根据资料提问，查看出处", "bg-aqua", "M3 4h18v13H9l-6 4zM7 9h10M7 13h6"],
        ].map(([href, title, text, color, path]) => (
          <Link key={href} href={href} className="surface p-6 transition hover:bg-white/85">
            <div className="flex items-center justify-between">
              <span className={`grid size-11 place-items-center rounded-full ${color}`}>
                <svg aria-hidden="true" width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" strokeLinecap="round"><path d={path}/></svg>
              </span>
              <span aria-hidden="true" className="text-xl">↗</span>
            </div>
            <h2 className="mt-5 font-semibold">{title}</h2>
            <p className="mt-2 text-sm leading-6 text-slate-500">{text}</p>
          </Link>
        ))}
      </div>
    </div>
  );
}

function Explorer({ rows, update, loading }: { loading: boolean; rows: Entry[]; update: (item: Entry) => void }) {
  const key = "learnflow.interests." + storage.getUserId();
  const [interests] = useState<string[]>(() => {
    try {
      const data: unknown = JSON.parse(localStorage.getItem(key) || "[]");
      return Array.isArray(data) ? data.filter((q) => typeof q === "string") : [];
    } catch {
      return [];
    }
  });
  return (
    <>
      <Discovery update={update} legacy={interests} />
      <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card>
          <div className="flex items-center justify-between">
            <h2 className="flex items-center gap-3 font-semibold"><span className="size-3 rounded-full bg-mint" />继续阅读</h2>
            <Link href="/library" className="research-link">
              个人知识库 →
            </Link>
          </div>
          {libraryEntries(rows)
            .filter((r) => r.ingestion_status === "completed")
            .slice(0, 3)
            .map((r) => (
              <Link
                key={r.id}
                href={"/reader?id=" + r.id}
                className="mt-4 flex items-center gap-3 text-sm hover:text-blue-700"
              >
                <span className="pill shrink-0">{r.metadata.reading?.attached_pdf ? "PDF" : scope(r)}</span>
                <span className="truncate"><MathText text={r.title} /></span>
              </Link>
            ))}
          {!loading && !rows.length && (
            <p className="mt-4 text-sm text-slate-500">
              从检索结果收藏第一篇，或{" "}
              <Link className="research-link" href="/reader">
                上传 PDF
              </Link>
              。
            </p>
          )}
        </Card>
        <Card>
          <h2 className="flex items-center gap-3 font-semibold"><span className="size-3 rounded-full bg-sun" />文献分析</h2>
          <div className="mt-4 flex gap-6">
            <Link className="research-link" href="/ideas">
              探索选题 →
            </Link>
            <Link className="research-link" href="/review">
              生成综述 →
            </Link>
          </div>
        </Card>
      </div>
    </>
  );
}
