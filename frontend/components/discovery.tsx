"use client";
import { MathText } from "@/components/math-text";
import { useFolders } from "@/components/folders";

import Link from "next/link";
import { useEffect, useState } from "react";
import { request, requestResponse } from "@/lib/api";
import { research, errorText, sourceLabels, type LiteratureSource, type Entry, type Paper, type Radar } from "@/lib/research";
import { Card, ErrorBanner, primaryButton } from "./ui";
import { Period } from "./research";

type Profile = {
  follows: string[];
  recent: { q: string }[];
  paused: boolean;
  hidden: string[];
  directions: { q: string; source: string }[];
};
type Feed = {
  partial?: boolean;
  query: string;
  sources: LiteratureSource[];
  unavailable: LiteratureSource[];
  start: string;
  end: string;
  previous_start: string;
  previous_end: string;
  current: number;
  previous: number | null;
  topics: { name: string; current: number; previous: number | null; growth: number | null }[];
  papers: (Paper & { matches: string[]; related: string[] })[];
};
const examples = ["diffusion models", "large language models", "graph neural networks"];

async function loadFeed(q: string, days: string, signal: AbortSignal, display: (data: Feed) => void) {
  const params = new URLSearchParams({ q, days, featured: "true", stream: "true" });
  const response = await requestResponse("/research/discovery?" + params, { signal });
  if (!response.body || !response.headers.get("content-type")?.includes("application/x-ndjson")) {
    display(await response.json());
    return;
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  const papers = new Map<string, Feed["papers"][number]>();
  let buffer = "";
  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (done) break;
      const lines = (buffer + value).split("\n");
      buffer = lines.pop() ?? "";
      for (const line of lines) {
        if (!line) continue;
        const data: Feed & { error?: string } = JSON.parse(line);
        if (data.error) throw new Error(data.error);
        data.papers = data.papers.map(update => {
          const paper = { ...papers.get(update.id), ...update };
          papers.set(update.id, paper);
          return paper;
        });
        display(data);
        if (!data.partial) return;
      }
    }
    if (!signal.aborted) throw new Error("加载中断，请重试。");
  } finally {
    reader.releaseLock();
  }
}

export function Discovery({ update, legacy }: { update: (item: Entry) => void; legacy: string[] }) {
  const { choose: chooseFolder } = useFolders();
  const [profile, setProfile] = useState<Profile>();
  const [input, setInput] = useState("");
  const [params] = useState(() => new URLSearchParams(window.location.search));
  const [selected, setSelected] = useState(params.get("q")?.trim().slice(0, 200) || "");
  const period = params.get("days") || "";
  const [days, setDays] = useState(["30", "90", "365"].includes(period) ? period : "30");
  const [feed, setFeed] = useState<Feed>();
  const [filter, setFilter] = useState("");
  const [limit, setLimit] = useState(5);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [version, setVersion] = useState(0);
  const initial = profile?.directions[0];
  const q = selected || initial?.q || legacy[0] || examples[0];
  const followed = profile?.follows.find((v) => v.toLowerCase() === q.toLowerCase());
  const directions = [...new Set([...(profile?.directions.map((d) => d.q) || []), ...legacy])];
  const visible = feed?.papers.filter((p) => !filter || p.matches.includes(filter)) || [];

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    request<Profile>("/research/profile", { signal })
      .then((p) => { if (!signal.aborted) setProfile(p); })
      .catch((e) => { if (!signal.aborted) setError(errorText(e)); });
    return () => controller.abort();
  }, [version]);

  useEffect(() => {
    if (!profile) return;
    const controller = new AbortController();
    const { signal } = controller;
    loadFeed(q, days, signal, data => { if (!signal.aborted) setFeed(data); })
      .catch((e) => { if (!signal.aborted) setError(errorText(e)); });
    return () => controller.abort();
  }, [q, days, profile]);

  function reset() {
    setFilter("");
    setLimit(5);
    setFeed(undefined);
    setError("");
  }
  function refresh() {
    reset();
    setProfile(undefined);
    setVersion((n) => n + 1);
  }
  async function act(action: string, value = "") {
    setError("");
    setPending(true);
    try {
      if (action === "save") {
        const folder = await chooseFolder("收藏到");
        if (folder === undefined) return;
        update(await research.save(value, folder));
      }
      else await research.preference(action, value);
      if (action === "clear" || action === "pause") {
        setSelected("");
        window.history.replaceState(null, "", "/");
      }
      if (action === "search") {
        window.history.replaceState(null, "", "/?" + new URLSearchParams({ q: value, days }));
        setSelected(value);
        setInput("");
      }
      refresh();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setPending(false);
    }
  }
  function choose(topic: string) {
    if (!topic.trim() || pending) return;
    void act("search", topic.trim());
  }
  function focus(name: string) {
    setFilter(name === filter ? "" : name);
    setLimit(5);
    const list = document.getElementById("recommendations");
    list?.parentElement?.scrollTo(0, 0);
    if (window.innerWidth < 1024) list?.scrollIntoView({ block: "nearest" });
  }

  return <div className="discovery-board">
    <Card className="discovery-form">
      <h1 className="flex items-center gap-2 text-xl font-semibold"><span className="size-3 rounded-full bg-aqua" />科研发现</h1>
      <form className="flex flex-wrap items-center gap-3" onSubmit={(e) => { e.preventDefault(); choose(input); }}>
        <input className="field min-w-0 flex-auto rounded-full sm:w-56" aria-label="研究方向" maxLength={100}
          placeholder="输入中文或英文研究方向" value={input} onChange={(e) => setInput(e.target.value)} required />
        <Period days={days} setDays={(d) => { reset(); setDays(d); if (selected) window.history.replaceState(null, "", "/?" + new URLSearchParams({ q, days: d })); }} />
        <button className={primaryButton} disabled={pending || !input.trim()}>查找论文</button>
      </form>
      {profile && <>
        <div className="discovery-interests flex items-center gap-2 text-sm">
          <span className="text-slate-500">{directions.length ? "我的方向" : "示例方向"}</span>
          {(directions.length ? directions : examples).map((name) =>
            <button key={name} disabled={pending} className="pill max-w-full break-all hover:bg-mint aria-pressed:bg-mint"
              aria-pressed={q === name} onClick={() => choose(name)}>{name}</button>)}
        </div>
        <details className="discovery-settings text-sm text-slate-600">
          <summary className="cursor-pointer">兴趣管理{profile.paused && " · 已暂停个性化"}</summary>
          <div className="discovery-options">
          <p className="leading-6">保留近 30 天内最近 12 个检索方向。默认用最近搜索、关注方向或已收藏公开论文的题名短语查询 arXiv、OpenAlex 和已配置密钥的文献库。阅读状态、笔记和划线会影响本地排序，笔记与上传内容不会发给文献库。暂停后仅使用主动选择、关注或示例方向。</p>
          <div className="mt-3 flex flex-wrap gap-4">
            <button className="research-link" disabled={pending} onClick={() => act(profile.paused ? "resume" : "pause")}>{profile.paused ? "恢复个性化" : "暂停个性化"}</button>
            {!!profile.recent.length && <button className="research-link" disabled={pending} onClick={() => act("clear")}>清空搜索记录</button>}
            {!!profile.hidden.length && <button className="research-link" disabled={pending} onClick={() => act("restore")}>恢复隐藏论文（{profile.hidden.length}）</button>}
            {profile.follows.map((name) => <button key={name} className="research-link break-all" disabled={pending} onClick={() => act("unfollow", name)}>取消关注 · {name}</button>)}
          </div>
          </div>
        </details>
      </>}
    </Card>
    {error && <div className="space-y-2"><ErrorBanner message={error} /><button className="research-link" onClick={refresh}>重新加载</button></div>}
    {profile && <div className="flex flex-wrap items-center gap-3">
      <h2 className="max-w-full truncate text-lg font-semibold" title={q}>{q}</h2>
      <span className="text-xs text-slate-500">{selected ? "当前方向" : initial?.source || (legacy.length ? "本机关注" : "示例方向")}</span>
      <button className="research-link" disabled={pending} onClick={() => act(followed ? "unfollow" : "follow", q)}>{followed ? "取消关注" : "＋ 关注方向"}</button>
      <Link className="research-link ml-auto" href={"/search?" + new URLSearchParams({ q, provider: "arxiv", mode: "keywords" })}>检索更多 →</Link>
    </div>}
    <div className="discovery-grid">
      <aside className="discovery-rankings">
        <Card className="ranking">
          <div className="ranking-heading">
            <h3><span className="bg-sun" />研究热搜榜</h3>
            <span className="truncate text-xs text-slate-500" title={feed?.sources?.map(key => sourceLabels[key]).join(" · ")}>{feed?.sources?.length ? feed.sources.map(key => sourceLabels[key]).join(" · ") : ""}</span>
          </div>
          {feed && (!feed.partial || feed.current > 0) ? <>
        {/[一-鿿]/.test(feed.query) && <p className="text-xs text-amber-800">未获得英文译词，已使用原词。可手动输入英文方向。</p>}
        {feed.topics.length > 0 ? <table className="w-full text-right text-sm tabular-nums">
          <thead className="text-xs text-slate-500"><tr><th className="py-2 text-left">题名关键词</th><th>本期</th><th>上期</th><th>占比增幅</th></tr></thead>
          <tbody>{feed.topics.map((t, i) => <tr key={t.name} className={filter === t.name ? "bg-teal-50" : "border-t border-slate-100"}>
            <td className="w-[48%] py-2 pr-2 text-left"><button aria-pressed={filter === t.name} onClick={() => focus(t.name)} className="research-link flex gap-2 text-left [overflow-wrap:anywhere]">
              <span className="text-xs text-slate-400">{i+1}</span>{t.name}</button></td>
            <td>{t.current}</td><td>{t.previous ?? "—"}</td>
            <td className={(t.growth ?? 0) > 0 ? "text-emerald-700" : "text-slate-500"}>{t.growth === null ? "—" : (t.growth > 0 ? "+" : "") + t.growth + "%"}</td>
          </tr>)}</tbody>
        </table> : <p className="py-5 text-sm">{feed.partial ? "正在统计…" : "暂无重复关键词"}</p>}
          <details className="ranking-info">
            <summary>本期 {feed.current} 篇 · 上期 {feed.previous ?? "—"} 篇 · 统计说明</summary>
            {feed.start} 至 {feed.end}，对比 {feed.previous_start} 至 {feed.previous_end}。
            每库每期最多取 100 篇，去重后按题名命中篇数排名。两期均命中至少 5 篇时显示占比增幅。
            <div>{feed.query} · {feed.sources?.map(key => sourceLabels[key]).join("、") || "暂无样本"}</div>
            {!!feed.unavailable?.length && <div>暂不可用：{feed.unavailable.map(key => sourceLabels[key]).join("、")}</div>}
          </details>
          </> : <p role="status">{error ? "热点暂不可用" : "正在统计…"}</p>}
        </Card>
        {profile && <PublicationRanking key={q + ":" + days} q={q} days={days} />}
      </aside>
      <Card className="discovery-papers">
        <div id="recommendations" className="flex flex-wrap items-center gap-3">
          <h3 className="flex items-center gap-2 font-semibold"><span className="size-3 rounded-full bg-mint" />{profile?.paused ? "方向推荐" : "为你推荐"}</h3>
          {filter && <button className="pill" onClick={() => focus(filter)}>{filter} ×</button>}
          <span className="ml-auto text-xs text-slate-500">{visible.length} 篇未收藏</span>
        </div>
        {(!feed || (feed.partial && !feed.papers.length)) && <p role="status" className="pt-6 text-sm text-slate-500">{error ? "推荐暂不可用" : "正在加载论文…"}</p>}
        {feed && <>
        {!visible.length && (!feed.partial || feed.papers.length > 0) && <p className="pt-6 text-sm leading-6 text-slate-600">{feed.current ? "符合条件的论文已收藏或已隐藏，可取消筛选或调整方向。" : "本期没有匹配论文，试试更短的英文关键词或扩大时间范围。"}</p>}
        {visible.slice(0, limit).map((p) => <article key={p.id} className="space-y-2 border-b border-slate-100 py-4 last:border-0">
          <p className="text-xs text-slate-500">{p.date}　·　{p.source || sourceLabels[p.provider || "openalex"]}</p>
          <h4 className="font-semibold leading-6 [overflow-wrap:anywhere]"><a className="hover:text-blue-700" href={p.landing || p.doi || undefined} target="_blank" rel="noreferrer"><MathText text={p.title} /> ↗</a></h4>
          <p className="truncate text-xs text-slate-500">{p.authors.join(", ")}</p>
          <div className="flex flex-wrap items-center gap-2 text-xs text-teal-800">
            {p.matches.map((name) => <button className="rounded-lg bg-teal-50 px-2 py-1" onClick={() => focus(name)} key={name}>热点 · {name}</button>)}
            {p.related.length ? <span>兴趣匹配 · {p.related.join(" / ")}</span> : !p.matches.length && <span>方向匹配 · {feed.query}</span>}
          </div>
          {p.abstract && <details className="discovery-settings text-sm text-slate-600"><summary className="cursor-pointer">查看摘要</summary><p className="mt-2 leading-6 [overflow-wrap:anywhere]"><MathText text={p.abstract} /></p></details>}
          <div className="flex items-center gap-4 text-sm">
            <button className="research-link" disabled={pending} onClick={() => act("save", p.id)}>收藏到知识库</button>
            {p.pdf && <a className="research-link" target="_blank" rel="noreferrer" href={p.pdf}>PDF ↗</a>}
            <button className="ml-auto text-slate-500" disabled={pending} onClick={() => act("hide", p.id)}>不感兴趣</button>
          </div>
        </article>)}
        {visible.length > limit && <button className="research-link mt-4" onClick={() => setLimit(limit + 5)}>加载更多 ↓</button>}
        </>}
      </Card>
    </div>
  </div>;
}

function PublicationRanking({ q, days }: { q: string; days: string }) {
  const [data, setData] = useState<Radar>();
  const [sort, setSort] = useState("volume");
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const ctrl = new AbortController();
    research.trends(q, days, ctrl.signal).then((result) => {
      if (!ctrl.signal.aborted) setData(result);
    }).catch((e) => { if (!ctrl.signal.aborted) setError(errorText(e)); });
    return () => ctrl.abort();
  }, [q, days, attempt]);
  const rows = [...(data?.topics || [])].sort((a, b) =>
    sort === "growth" ? (b.growth ?? -Infinity) - (a.growth ?? -Infinity) : b.current - a.current,
  ).slice(0, 12);
  const fallback = data?.provider === "crossref";
  return <Card className="ranking">
    <div className="ranking-heading">
      <h3><span className="bg-aqua" />刊会发文趋势</h3>
      {!!rows.length && <select className="rounded-lg bg-white/80 px-2 py-1 text-xs" aria-label="主题排序"
        value={sort} onChange={(e) => setSort(e.target.value)}>
        <option value="volume">按发文量</option>
        <option value="growth">按增幅</option>
      </select>}
    </div>
    {error ? <p>{error} <button className="research-link" onClick={() => { setError(""); setAttempt(attempt + 1); }}>重试</button></p>
    : !data ? <p role="status">正在比较两个时段的发文量…</p> : <>
      {!!rows.length && <table className="w-full text-right text-sm tabular-nums">
        <thead><tr><th className="text-left">OpenAlex 主主题</th><th>本期</th><th>上期</th><th>篇数增幅</th></tr></thead>
        <tbody>{rows.map((t, i) => <tr key={t.id}>
          <td className="w-[48%] pr-2 text-left">
            <Link title={t.name} className="research-link flex items-baseline gap-2"
              href={"/search?" + new URLSearchParams({ q, days, topic: t.id, name: t.name })}>
              <span className="text-xs text-slate-400">{i+1}</span><span className="line-clamp-2 [overflow-wrap:anywhere]">{t.name}</span>
            </Link>
          </td>
          <td>{t.current}</td><td>{t.previous ?? "—"}</td>
          <td className={(t.growth ?? 0) > 0 ? "text-emerald-700" : "text-slate-500"}>
            {t.growth === null ? "—" : (t.growth > 0 ? "+" : "") + t.growth + "%"}
          </td>
        </tr>)}</tbody>
      </table>}
      {!rows.length && <p>{fallback ? "OpenAlex 暂不可用，Crossref 仅提供两期总量。" : "暂无可分组的论文，请扩大时间范围或切换方向。"}</p>}
      <div className="ranking-info">
        <Link className="research-link" href={"/search?" + new URLSearchParams({ q, days, ...(fallback ? {provider:"crossref"} : {}) })}>
          {fallback ? "Crossref" : "全部主题"} · 本期 {data.current} 篇 · 上期 {data.previous} 篇 ↗
        </Link>
        <p>{data.start} 至 {data.end}，对比 {data.previous_start} 至 {data.previous_end}。</p>
        {!fallback && <p>按原词检索题名和摘要，从本期发文量前 100 个主题中展示前 12 个。任一期不足 5 篇或数据缺失时隐藏增幅。</p>}
      </div>
    </>}
  </Card>;
}
