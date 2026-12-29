"use client";
import { FieldPicker, fieldNames } from "@/components/field-picker";
import { sourceLabels, type LiteratureSource } from "@/lib/research";
import { MathText } from "@/components/math-text";
import { useFolders } from "@/components/folders";
import Link from "next/link";
import { useState, useEffect } from "react";
import { Card, ErrorBanner, PageHeader, primaryButton, secondaryButton } from "@/components/ui";
import { Examples, Period, Workspace } from "@/components/research";
import { FullText } from "@/components/full-text";
import { Publication, ScholarLink } from "@/components/publication";
import { VenuePicker } from "@/components/venue-picker";
import { errorText, research, type Entry, type Paper, type SearchResult, type Venue } from "@/lib/research";

function Abstract({ paper }: { paper: Paper }) {
  const [intro, setIntro] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const original = paper.abstract.trim();
  const chinese =
    !/[ぁ-ヿ]/.test(original) && (original.match(/[\u4e00-\u9fff]/g)?.length ?? 0) > original.length * 0.4;

  async function load() {
    if (busy || intro || chinese) return;
    setBusy(true);
    setError("");
    try {
      const result = await research.abstractZh(paper.id);
      setIntro(result.introduction);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details
      className="group/abstract text-sm leading-6 text-slate-600"
      onToggle={(event) => {
        if (event.currentTarget.open && !error) void load();
      }}
    >
      <summary className="cursor-pointer text-blue-700">
        <span className="group-open/abstract:hidden">展开摘要</span>
        <span className="hidden group-open/abstract:inline">收起摘要</span>
      </summary>
      <div className="mt-3 space-y-3 break-words rounded-xl bg-slate-50 p-4">
        {chinese ? (
          <p><MathText text={original} /></p>
        ) : (
          <>
            <div aria-live="polite">
              {busy && <p className="text-slate-500">正在根据原摘要生成中文介绍…</p>}
              {intro && <p className="leading-7 text-slate-800"><strong>AI 摘要　</strong><MathText text={intro} /></p>}
              {error && (
                <p className="text-amber-800">
                  {error}{" "}
                  <button type="button" className="research-link" onClick={() => void load()}>
                    重试
                  </button>
                </p>
              )}
            </div>
            {error ? (
              <p><MathText text={original} /></p>
            ) : (
              <details>
                <summary className="cursor-pointer text-blue-700">查看原文</summary>
                <p className="mt-2"><MathText text={original} /></p>
              </details>
            )}
          </>
        )}
      </div>
    </details>
  );
}

export default function Search() {
  return (
    <div className="space-y-6">
      <PageHeader title="文献检索" />
      <Workspace>{(rows, update) => <Results rows={rows} update={update} />}</Workspace>
    </div>
  );
}
type ResultsProps = { rows: Entry[]; update: (r: Entry) => void };
function Results(props: ResultsProps) {
  const [initial, setInitial] = useState<LiteratureSource>();
  useEffect(() => {
    let active = true;
    const params = new URLSearchParams(window.location.search);
    research.defaults().then(data => {
      const source = params.get("provider") || (["fields", "topic", "source_ids", "venue_type", "year", "days"].some(k => params.has(k))
        ? "auto" : data.provider || "auto");
      if (active) setInitial(Object.hasOwn(sourceLabels, source) ? source as LiteratureSource : "auto");
    }).catch(() => { if (active) setInitial("auto"); });
    return () => { active = false; };
  }, []);
  return initial ? <SearchForm {...props} initial={initial} /> : null;
}

function SearchForm({ rows, update, initial }: ResultsProps & { initial: LiteratureSource }) {
  const [params] = useState(() => new URLSearchParams(window.location.search));
  const [q, setQ] = useState(params.get("q") ?? "");
  const [days, setDays] = useState(params.get("days") ?? "");
  const [year, setYear] = useState(params.get("year") ?? "");
  const [kind, setKind] = useState(params.get("venue_type") ?? "");
  const [venueText, setVenueText] = useState("");
  const [venues, setVenues] = useState<Venue[]>(() => {
    const names = params.getAll("source_name");
    const types = params.getAll("source_kind");
    return (params.get("source_ids") || "")
      .split("|")
      .filter((id) => /^S\d+$/.test(id))
      .slice(0, 5)
      .map((id, i) => ({ id, name: names[i] || id, type: types[i] || kind }));
  });
  const [source, setSource] = useState(initial);
  const arxiv = source === "arxiv";
  const openalex = source === "auto" || source === "openalex";
  const published = openalex || source === "crossref";
  const [fields, setFields] = useState(() => [...new Set((params.get("fields") || "").split("|").filter(id => fieldNames.has(id)))]);
  const [bilingual, setBilingual] = useState(params.get("bilingual") !== "false");
  const [mode, setMode] = useState(params.get("mode") || "auto");
  const [order, setOrder] = useState(params.get("order") ?? (published ? "recommended" : "relevant"));
  const [topic, setTopic] = useState(params.get("topic") ?? "");
  const [last, setLast] = useState<Record<string, string>>();
  const [lastVenues, setLastVenues] = useState<Venue[]>([]);
  const [result, setResult] = useState<SearchResult>();
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState("");
  const [error, setError] = useState("");
  async function submit(options: Record<string, string>, selected: Venue[]) {
    options = {
      ...(source !== "auto" ? {provider: source} : {}),
      ...(openalex && fields.length ? {fields: fields.join("|")} : {}),
      ...(published || arxiv ? { mode, bilingual: String(bilingual) } : {}),
      ...options,
    };
    const urlParams = new URLSearchParams(options);
    for (const v of selected) {
      urlParams.append("source_name", v.name);
      urlParams.append("source_kind", v.type);
    }
    if (options.topic && params.has("name")) urlParams.set("name", params.get("name")!);
    window.history.replaceState(null, "", "/search?" + urlParams);
    setBusy(true);
    setError("");
    setResult(undefined);
    try {
      const data = await research.search(options);
      if (options.page === "1" && options.q && options.q.length <= 100) {
        await research.preference("search", options.q).catch(() => setError("检索成功，但未能保存兴趣记录。"));
      }
      setResult(data);
      if (data.provider) {
        urlParams.set("provider", data.provider);
        window.history.replaceState(null, "", "/search?" + urlParams);
      }
      setLast(data.provider ? { ...options, provider: data.provider } : options);
      setLastVenues(selected);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  function run(query = q, filter = topic, page = "1", pinned = false, sort = order) {
    if ((!query.trim() && !venues.length && !fields.length) || busy) return;
    if (!published && !arxiv) {
      if (query.trim()) void submit({ q: query.trim(), page, order: "relevant" }, []);
      return;
    }
    if (arxiv) {
      if (query.trim()) void submit({ q: query.trim(), provider: "arxiv", order: sort, page }, []);
      return;
    }
    if (venueText.trim()) {
      setError("请先在候选列表中选择刊会，或清空刊会名称。");
      return;
    }
    if (/^(?:https?:\/\/(?:dx\.)?doi\.org\/)?10\.\d{4,9}\/[^\s,|]+$/i.test(query.trim())) {
      setTopic("");
      setKind("");
      setVenues([]);
      setYear("");
      setDays("");
      void submit({ q: query.trim(), page: "1", order: sort }, []);
      return;
    }
    if (year && (!/^[12]\d{3}(-[12]\d{3})?$/.test(year) || year.slice(0, 4) > year.slice(-4))) {
      setError("请输入年份或起止年份，例如 2024 或 2022-2025。");
      return;
    }
    setQ(query);
    setTopic(filter);
    void submit(
      {
        q: query.trim(),
        ...(pinned ? {provider: "crossref"} : {}),
        order: sort,
        page,
        ...(year ? { year } : {}),
        ...(kind ? { venue_type: kind } : {}),
        ...(venues.length ? { source_ids: venues.map((v) => v.id).join("|") } : {}),
        ...(days ? { days } : {}),
        ...(filter ? { topic: filter } : {}),
      },
      venues,
    );
  }
  useEffect(() => {
    if (q || venues.length || fields.length) {
      const timer = window.setTimeout(() => run(q, topic, params.get("page") || "1", params.get("provider") === "crossref"), 0);
      return () => window.clearTimeout(timer);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const { choose } = useFolders();
  async function save(p: Paper) {
    setSaving(p.id);
    setError("");
    try {
      const folder = await choose("收藏到");
      if (folder !== undefined) update(await research.save(p.id, folder));
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSaving("");
    }
  }
  return (
    <>
      <Card className="space-y-4">
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-2 text-sm">数据源
            <select className="field max-w-48" aria-label="数据源" disabled={busy} value={source}
              onChange={e => {
                const next = e.target.value as LiteratureSource;
                setSource(next);
                setResult(undefined);
                setError("");
                setOrder(["auto", "openalex", "crossref"].includes(next) ? "recommended" : "relevant");
                setTopic(""); setVenues([]); setVenueText(""); setDays(""); setYear(""); setKind("");
                if (!["auto", "openalex"].includes(next)) setFields([]);
                window.history.replaceState(null, "", "/search?provider=" + next);
              }}>
              {Object.entries(sourceLabels).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          {openalex && <FieldPicker value={fields} disabled={busy} change={ids => { setFields(ids); setResult(undefined); }} />}
          <Link className="research-link ml-auto" href="/settings#sources">配置数据源</Link>
        </div>
        {openalex && fields.length > 0 && <div className="flex flex-wrap gap-2">
          {fields.map(id => <button key={id} className="pill" disabled={busy} onClick={() => {
            setFields(fields.filter(f => f !== id)); setResult(undefined);
          }}>{fieldNames.get(id)} ×</button>)}
        </div>}
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            run();
          }}
        >
          <div className="flex flex-wrap gap-2">
            <input
              className="field w-full flex-auto lg:w-56"
              aria-label="检索词"
              maxLength={600}
              value={q}
              placeholder={!published && !arxiv ? "输入检索词" : arxiv ? "关键词、标题、arXiv 编号或链接" : "关键词、完整论文标题或 DOI"}
              onChange={(e) => {
                setQ(e.target.value);
                setTopic("");
              }}
            />
            {(published || arxiv) && <>
            <select className="field" aria-label="检索方式" value={mode} onChange={(e) => setMode(e.target.value)}>
              <option value="auto">自动识别</option>
              <option value="title">论文标题</option>
              <option value="keywords">关键词</option>
            </select>
            <select
              className="field"
              aria-label="排序"
              value={order}
              disabled={busy}
              onChange={(e) => {
                setOrder(e.target.value);
                if (result) run(q, topic, "1", false, e.target.value);
              }}
            >
              {!arxiv && <option value="recommended">综合推荐</option>}
              <option value="relevant">相关度</option>
              <option value="recent">{arxiv ? "最新提交" : "最新发表"}</option>
              {!arxiv && <option value="cited">被引最多</option>}
            </select>
            </>}
            <button
              disabled={busy || (!q.trim() && !venues.length && !fields.length) || !!venueText.trim()}
              className={primaryButton}
            >
              检索
            </button>
          </div>
          {(published || arxiv) && <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-500">
            <label className="flex items-center gap-2 text-sm text-slate-800">
              <input type="checkbox" checked={bilingual} disabled={busy || mode === "title"}
                onChange={(e) => setBilingual(e.target.checked)} />
              中英双语检索
            </label>
          </div>}
          {published && <>
          <div className="flex flex-wrap gap-2">
            <select
              className="field"
              aria-label="刊会类型"
              value={kind}
              onChange={(e) => {
                const next = e.target.value;
                setKind(next);
                if (next) setVenues(venues.filter((v) => v.type === next));
              }}
            >
              <option value="">全部类型</option>
              <option value="journal">期刊</option>
              <option value="conference">会议</option>
            </select>
            <Period
              days={days}
              setDays={(v) => {
                setDays(v);
                setYear("");
              }}
              all
              byYear={!!year}
            />
            <input
              className="field flex-auto"
              aria-label="发表年份"
              placeholder="发表年份，如 2024 或 2022-2025"
              maxLength={9}
              value={year}
              onChange={(e) => {
                setYear(e.target.value);
                setDays("");
              }}
            />
            <button
              type="button"
              className="research-link px-2"
              onClick={() => {
                setYear("");
                setDays("");
                setKind("");
                setVenueText("");
                setVenues([]);
                setTopic("");
                setError("");
                setMode("auto");
                setBilingual(true);
                setFields([]);
                setOrder("recommended");
                setResult(undefined);
                window.history.replaceState(null, "", "/search");
              }}
            >
              清空筛选
            </button>
          </div>
          {openalex && <VenuePicker
            kind={kind}
            text={venueText}
            setText={setVenueText}
            selected={venues}
            setSelected={setVenues}
          />}
          </>}
        </form>
        {topic ? (
          <button onClick={() => run(q, "")} className="pill">
            {params.get("name") || topic} ×
          </button>
        ) : (
          <Examples choose={(v) => run(v, "")} />
        )}
        {arxiv ? (
          <p className="text-xs leading-6 text-amber-800">
            预印本可能尚未通过同行评审。请核对版本和正式发表记录。
            <a className="research-link ml-2" target="_blank" rel="noreferrer"
              href={"https://arxiv.org/search/?" + new URLSearchParams({ query: q, searchtype: mode === "title" ? "title" : "all" })}>
              去 arXiv 检索 ↗
            </a>
          </p>
        ) : null}
      </Card>
      {error && <ErrorBanner message={error} />}
      {busy && (
        <p role="status" className="text-sm text-slate-500">
          正在检索文献…
        </p>
      )}
      {result && last && (
        <>
          {result.translation && (
            <div className="rounded-xl bg-teal-50 px-4 py-3 text-sm leading-6 text-teal-900">
              {result.partial ? "译词检索暂不可用，仅显示原词结果" : "双语检索"} · {last.q} ↔ {result.translation}
              {result.query_totals && <p className="text-xs">原词 {result.query_totals[0]} 条，译词 {result.query_totals[1]} 条。每页各取最多 10 条，合并后页内去重。</p>}
            </div>
          )}
          {result.translation_failed && <p className="text-sm text-amber-800">未获得可用译词，本次仅检索原词。</p>}
          {result.provider === "crossref" && source === "auto" && (
            <p role="status" className="rounded-xl bg-amber-50 px-4 py-3 text-sm leading-6 text-amber-900">
              本次使用备用来源 Crossref。收录范围、排序和被引量与 OpenAlex 有差异，部分题录缺少摘要。翻页将继续使用 Crossref。
            </p>
          )}
          {result.ranking && (
            <details className="rounded-xl border border-blue-100 bg-blue-50/60 px-4 py-3 text-sm text-slate-700">
              <summary className="cursor-pointer text-blue-900">
                综合推荐 · {result.ranking.matched
                  ? "兼顾相关度、发表年份和刊会影响力"
                  : "本批暂无刊会指标，按相关度和发表年份排序"}
              </summary>
              <div className="mt-2 space-y-1 text-xs leading-6">
                <p>每 {result.ranking.batch_size} 篇候选论文统一排序，再按每页 10 篇展示。原始排名占 45%，发表年份占 30%，刊会影响力占 25%。</p>
                <p>本批 {result.ranking.candidates} 篇中，{result.ranking.matched} 篇匹配到 OpenAlex 刊会指标。缺失指标按中间值处理。</p>
                <p>刊会影响力参考近两年篇均被引和 H 指数。不同领域的引用习惯有差异，这些指标不代表官方分区或单篇论文质量。</p>
              </div>
            </details>
          )}
          <div className="flex flex-wrap justify-between gap-2 text-sm text-slate-600">
            <span className="break-all">
              {[
                sourceLabels[(last.provider || "openalex") as LiteratureSource],
                last.q,
                last.year,
                last.days && "近 " + last.days + " 天",
                last.venue_type === "journal" ? "期刊" : last.venue_type === "conference" ? "会议" : "",
                ...lastVenues.map((v) => v.name),
              ]
                .filter(Boolean)
                .join(" · ")}{" "}
              · {result.query_totals ? "本页 " + result.items.length : result.total} 条结果 · 第 {last.page} 页
            </span>
            {published && last.q && !last.q.includes("/") && !/[,：:，]/.test(last.q) && (
              <Link
                href={"/?" + new URLSearchParams({ q: last.q, days: last.days || "90" })}
                className="research-link"
              >
                查看研究趋势 →
              </Link>
            )}
          </div>
          {!result.items.length && <Card>未找到匹配文献，请尝试英文关键词或放宽时间条件。</Card>}
          {result.items.map((p) => {
            const saved = rows.find(
              (r) => r.metadata.paper?.id === p.id || (p.provider !== "arxiv" && p.doi && r.canonical_url === p.doi),
            );
            return (
              <Card key={p.id} className="space-y-3">
                <div className="flex flex-wrap items-center gap-2">
                  <Publication paper={p} />
                  {p.matched_query && <span className="pill">检索词 · {p.matched_query}</span>}
                  {p.source_id &&
                    p.source &&
                    (p.source_type === "conference" || p.source_type === "journal") &&
                    !last.q.includes("/") &&
                    last.source_ids !== p.source_id && (
                      <button
                        className="research-link"
                        onClick={() => {
                          const selected = [{ id: p.source_id!, name: p.source!, type: p.source_type! }];
                          setQ(last.q);
                          setYear(last.year || "");
                          setDays(last.days || "");
                          setTopic(last.topic || "");
                          setOrder(last.order);
                          setKind(selected[0].type);
                          setVenues(selected);
                          setVenueText("");
                          window.scrollTo(0, 0);
                          void submit(
                            { ...last, venue_type: selected[0].type, source_ids: selected[0].id, page: "1" },
                            selected,
                          );
                        }}
                      >
                        {p.source_type === "journal" ? "只看该期刊" : "只看该会议"}
                      </button>
                    )}
                </div>
                <div className="flex flex-wrap items-center gap-3 text-xs text-slate-500">
                  <span>{p.date}</span>
                  {p.citations != null && <span>论文被引 {p.citations}</span>}
                  {p.venue_metrics?.["2yr_mean_citedness"] != null && (
                    <span>刊会近两年篇均被引 {p.venue_metrics["2yr_mean_citedness"].toFixed(2)}</span>
                  )}
                  {p.venue_metrics?.h_index != null && <span>刊会 H 指数 {p.venue_metrics.h_index}</span>}
                  {p.topic && <span className="pill">{p.topic}</span>}
                </div>
                <h2 className="break-words text-lg font-semibold"><MathText text={p.title} /></h2>
                <p className="text-sm text-slate-500">{p.authors.join(" · ")}</p>
                {p.abstract ? (
                  <Abstract paper={p} />
                ) : (
                  <p className="text-sm text-slate-500">仅有题录，精读需补充 PDF。</p>
                )}
                <div className="flex flex-wrap items-center gap-x-6 gap-y-3 pt-1">
                  <div className="paper-actions flex flex-wrap gap-2 max-sm:w-full sm:gap-3">
                    <FullText paper={p} />
                    {saved ? (
                      <Link className={primaryButton} href={"/reader?id=" + saved.id}>
                        打开文献
                      </Link>
                    ) : (
                      <button className={secondaryButton} disabled={!!saving} onClick={() => void save(p)}>
                        {saving === p.id ? "收藏中…" : "收藏到知识库"}
                      </button>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                    <ScholarLink title={p.title} />
                    {p.provider && !["auto","arxiv","openalex","crossref"].includes(p.provider) && p.landing?.startsWith("https://") ? (
                      <a href={p.landing} rel="noreferrer" target="_blank" className="research-link">{sourceLabels[p.provider]} ↗</a>
                    ) : p.provider === "arxiv" && p.landing?.startsWith("https://arxiv.org/abs/") ? (
                      <a href={p.landing} rel="noreferrer" target="_blank" className="research-link">arXiv {p.id.slice(3)} ↗</a>
                    ) : p.provider === "crossref" && p.doi?.startsWith("https://doi.org/") ? (
                      <a href={p.doi} rel="noreferrer" target="_blank" className="research-link">DOI ↗</a>
                    ) : (p.pdf || p.landing || p.doi) && (
                      <a
                        href={"https://openalex.org/" + p.id}
                        rel="noreferrer"
                        target="_blank"
                        className="research-link"
                      >
                        OpenAlex ↗
                      </a>
                    )}
                    {(p.pdf || (p.landing && p.landing !== p.doi)) &&
                      p.doi?.startsWith("https://doi.org/") && (
                        <a className="research-link" target="_blank" rel="noreferrer" href={p.doi}>
                          DOI ↗
                        </a>
                      )}
                  </div>
                </div>
              </Card>
            );
          })}
          <div className="flex justify-center gap-3">
            {[-1, 1].map((n) => (
              <button
                key={n}
                className={secondaryButton}
                disabled={n < 0 ? +last.page <= 1 : +last.page * 10 >= result.total || +last.page >= 100}
                onClick={() => {
                  window.scrollTo(0, 0);
                  void submit({ ...last, page: String(+last.page + n) }, lastVenues);
                }}
              >
                {n < 0 ? "上一页" : "下一页"}
              </button>
            ))}
          </div>
        </>
      )}
    </>
  );
}
