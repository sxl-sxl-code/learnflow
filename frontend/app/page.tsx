"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Card, ErrorBanner, primaryButton } from "@/components/ui";
import { Examples, Period, Workspace } from "@/components/research";
import { errorText, research, scope, type Entry, type Radar } from "@/lib/research";
import { storage } from "@/lib/storage";

export default function Home() {
  return (
    <div className="space-y-6">
      <header className="relative isolate overflow-hidden rounded-3xl bg-[#112856] px-6 py-8 text-white sm:p-10">
        <svg
          viewBox="0 0 400 260"
          fill="none"
          className="absolute -right-10 -top-5 -z-10 h-72 opacity-35 sm:opacity-90"
          aria-hidden="true"
        >
          <g transform="translate(215 135)" stroke="#779eee" strokeWidth="0.9">
            {[35, 65, 95, 125, 155, 185].map((r) => (
              <circle key={r} r={r} opacity={1 - r / 220} />
            ))}
            <path d="M-190 0H190M0-135V135M-110 110 110-110M-110-110 110 110" opacity=".35" />
            <path d="M0 0L-52-145A154 154 0 0 1 138-70Z" fill="#4886ff" opacity=".25" />
            <path d="M0 0L138-70" stroke="#8adfff" strokeWidth="2" />
            {[
              [60, -29],
              [-95, 0],
              [0, -95],
              [89, 88],
              [-45, -45],
              [117, -43],
            ].map(([x, y]) => (
              <g key={x}>
                <circle cx={x} cy={y} r="10" fill="#77dcf6" opacity=".25" />
                <circle cx={x} cy={y} r="4" fill="#a6f1ff" />
              </g>
            ))}
          </g>
        </svg>
        <p className="text-xs font-semibold tracking-[0.22em] text-blue-200">RESEARCH RADAR</p>
        <h1 className="mt-4 text-3xl font-semibold tracking-tight sm:text-4xl">研究热点发现</h1>
        <p className="mt-3 max-w-lg text-sm leading-6 text-blue-100">
          比较相邻时段的发文量，找到增长中的方向，再回到论文核对。
        </p>
      </header>
      <Workspace>{(rows) => <Explorer rows={rows} />}</Workspace>
    </div>
  );
}

function Explorer({ rows }: { rows: Entry[] }) {
  const [query, setQuery] = useState("");
  const [days, setDays] = useState(() => new URLSearchParams(window.location.search).get("days") || "90");
  const [result, setResult] = useState<{ q: string; days: string; data: Radar }>();
  const [sort, setSort] = useState("volume");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const key = "learnflow.interests." + storage.getUserId();
  const [interests, setInterests] = useState<string[]>(() => {
    try {
      const data: unknown = JSON.parse(localStorage.getItem(key) || "[]");
      return Array.isArray(data) ? data.filter((q) => typeof q === "string") : [];
    } catch {
      return [];
    }
  });
  function follow(q: string) {
    const next = interests.includes(q) ? interests.filter((i) => i !== q) : [q, ...interests].slice(0, 12);
    setInterests(next);
    try {
      localStorage.setItem(key, JSON.stringify(next));
    } catch {
      setError("此浏览器不允许持久保存关注方向。");
    }
  }
  async function run(q: string, period = days) {
    q = q.trim();
    if (!q || busy) return;
    window.history.replaceState(null, "", "/?" + new URLSearchParams({ q, days: period }));
    setQuery(q);
    setBusy(true);
    setError("");
    setResult(undefined);
    try {
      setResult({ q, days: period, data: await research.trends(q, period) });
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const q = params.get("q");
    // A link from the paper search explicitly requests a new comparison.
    if (q) {
      const timer = window.setTimeout(() => void run(q), 0);
      return () => window.clearTimeout(timer);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <>
      <Card className="space-y-4">
        <form
          className="flex flex-wrap gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            void run(query);
          }}
        >
          <input
            className="field w-full flex-auto sm:w-56"
            maxLength={200}
            required
            aria-label="研究方向"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="研究关键词，英文检索通常覆盖更广"
          />
          <Period days={days} setDays={setDays} />
          <button className={primaryButton} disabled={busy || !query.trim()}>
            {busy ? "正在比较…" : "分析趋势"}
          </button>
        </form>
        <Examples choose={(q) => void run(q)} />
        {interests.length > 0 && (
          <p className="flex flex-wrap items-center gap-3 border-t border-slate-100 pt-3 text-xs text-slate-500">
            本机关注
            {interests.map((q) => (
              <button className="research-link break-all" key={q} onClick={() => void run(q)}>
                {q}
              </button>
            ))}
          </p>
        )}
      </Card>
      {error && <ErrorBanner message={error} />}
      {busy && (
        <Card className="animate-pulse py-12 text-center text-slate-500">
          正在查询两个时间段的 OpenAlex 记录…
        </Card>
      )}
      {result && (
        <Card>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="break-all text-xl font-semibold">{result.q}</h2>
            <div className="flex items-center gap-4">
              <button className="research-link" onClick={() => follow(result.q)}>
                {interests.includes(result.q) ? "取消关注" : "＋ 关注方向"}
              </button>
              <select
                aria-label="主题排序"
                className="field"
                value={sort}
                onChange={(e) => setSort(e.target.value)}
              >
                <option value="volume">按发文量</option>
                <option value="growth">按增幅</option>
              </select>
            </div>
          </div>
          <div className="my-5 flex flex-wrap gap-x-8 gap-y-3 rounded-xl bg-slate-50 p-4 text-xs text-slate-600">
            <p>
              <span className="mr-2 inline-block size-2 rounded-full bg-blue-600" />
              本期 {result.data.start} 至 {result.data.end}
              <b className="ml-3 text-base text-slate-900">{result.data.current} 篇</b>
            </p>
            <p>
              <span className="mr-2 inline-block size-2 rounded-full bg-slate-300" />
              上期 {result.data.previous_start} 至 {result.data.previous_end}
              <b className="ml-3 text-base">{result.data.previous} 篇</b>
            </p>
          </div>
          {!result.data.topics.length && (
            <p className="py-6 text-sm text-slate-600">
              未找到可分组的论文。请尝试英文同义词或扩大时间范围。
            </p>
          )}
          {[...result.data.topics]
            .sort((a, b) =>
              sort === "growth" ? (b.growth ?? -Infinity) - (a.growth ?? -Infinity) : b.current - a.current,
            )
            .slice(0, 12)
            .map((t) => {
              const max = Math.max(...result.data.topics.flatMap((i) => [i.current, i.previous ?? 0]), 1);
              return (
                <Link
                  key={t.id}
                  className="grid grid-cols-1 items-center gap-3 border-b border-slate-100 py-4 text-sm hover:bg-blue-50/50 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_80px_70px]"
                  href={
                    "/search?" +
                    new URLSearchParams({ q: result.q, days: result.days, topic: t.id, name: t.name })
                  }
                >
                  <strong className="break-words font-medium">{t.name}</strong>
                  <div className="space-y-1 tabular-nums">
                    {[t.current, t.previous].map((n, i) => (
                      <div key={i} className="flex items-center gap-2 text-xs">
                        <div className="flex-1">
                          <div
                            style={{ width: ((n ?? 0) / max) * 100 + "%" }}
                            className={`h-2 rounded-r ${i ? "bg-slate-300" : "bg-blue-600"}`}
                          />
                        </div>
                        <span className="w-12 text-right">{n ?? "—"}</span>
                      </div>
                    ))}
                  </div>
                  <span className={t.growth && t.growth > 0 ? "text-emerald-700" : "text-slate-500"}>
                    {t.growth === null ? "—" : (t.growth > 0 ? "+" : "") + t.growth + "%"}
                  </span>
                  <span className="research-link">看论文 →</span>
                </Link>
              );
            })}
          <p className="mt-4 text-xs leading-5 text-slate-500">
            OpenAlex · 题名与摘要检索，统计未撤稿的文章和会议论文，按主主题分组。截至昨日 UTC，缓存 6
            小时。取本期发文量前 100 个主题参与排序，展示前 12 个。任一期少于 5
            篇或上期数据缺失时不显示增幅。收录存在延迟，发文量不代表研究质量。
          </p>
        </Card>
      )}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        <Card>
          <div className="flex items-center justify-between">
            <h2 className="font-semibold">继续阅读</h2>
            <Link href="/library" className="research-link">
              个人知识库 →
            </Link>
          </div>
          {rows
            .filter((r) => r.ingestion_status === "completed")
            .slice(0, 3)
            .map((r) => (
              <Link
                key={r.id}
                href={"/reader?id=" + r.id}
                className="mt-4 flex items-center gap-3 text-sm hover:text-blue-700"
              >
                <span className="pill shrink-0">{scope(r)}</span>
                <span className="truncate">{r.title}</span>
              </Link>
            ))}
          {!rows.length && (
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
          <h2 className="font-semibold">从文献到研究问题</h2>
          <p className="my-3 text-sm leading-6 text-slate-500">
            选取知识库中的文献，比较证据、梳理分歧，记录下一步要验证的问题。
          </p>
          <div className="flex gap-6">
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
