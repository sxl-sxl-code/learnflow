"use client";
import Link from "next/link";
import { useState, useEffect } from "react";
import { Card, ErrorBanner, PageHeader, primaryButton, secondaryButton } from "@/components/ui";
import { Examples, Period, Workspace } from "@/components/research";
import { FullText } from "@/components/full-text";
import { Publication, ScholarLink } from "@/components/publication";
import { VenuePicker } from "@/components/venue-picker";
import { errorText, research, type Entry, type Paper, type Venue } from "@/lib/research";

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
        {!chinese && <span className="ml-2 text-xs text-slate-500">AI 中文介绍 · 可对照原文</span>}
      </summary>
      <div className="mt-3 space-y-3 break-words rounded-xl bg-slate-50 p-4">
        {chinese ? (
          <p>{original}</p>
        ) : (
          <>
            <div aria-live="polite">
              {busy && <p className="text-slate-500">正在根据原摘要生成中文介绍…</p>}
              {intro && <p className="leading-7 text-slate-800">{intro}</p>}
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
              <p>{original}</p>
            ) : (
              <details>
                <summary className="cursor-pointer text-blue-700">查看原文</summary>
                <p className="mt-2">{original}</p>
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
      <PageHeader
        eyebrow="OpenAlex"
        title="文献检索"
        description="按关键词、DOI 或刊会检索。选择具体刊会后，也可以留空关键词，按年份浏览论文。"
      />
      <Workspace>{(rows, update) => <Results rows={rows} update={update} />}</Workspace>
    </div>
  );
}
function Results({ rows, update }: { rows: Entry[]; update: (r: Entry) => void }) {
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
  const [order, setOrder] = useState(params.get("order") ?? "relevant");
  const [topic, setTopic] = useState(params.get("topic") ?? "");
  const [last, setLast] = useState<Record<string, string>>();
  const [lastVenues, setLastVenues] = useState<Venue[]>([]);
  const [result, setResult] = useState<{ total: number; items: Paper[] }>();
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState("");
  const [error, setError] = useState("");
  async function submit(options: Record<string, string>, selected: Venue[]) {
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
      setResult(await research.search(options));
      setLast(options);
      setLastVenues(selected);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  function run(query = q, filter = topic, page = "1") {
    if ((!query.trim() && !venues.length) || busy) return;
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
      void submit({ q: query.trim(), page: "1", order }, []);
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
        order,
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
    if (q || venues.length) {
      const timer = window.setTimeout(() => run(q, topic, params.get("page") || "1"), 0);
      return () => window.clearTimeout(timer);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  async function save(p: Paper) {
    setSaving(p.id);
    setError("");
    try {
      update(await research.save(p.id));
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSaving("");
    }
  }
  return (
    <>
      <Card className="space-y-4">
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
              maxLength={200}
              value={q}
              placeholder="关键词或 DOI"
              onChange={(e) => {
                setQ(e.target.value);
                setTopic("");
              }}
            />
            <select
              className="field"
              aria-label="排序"
              value={order}
              onChange={(e) => setOrder(e.target.value)}
            >
              <option value="relevant">相关度</option>
              <option value="recent">最新发表</option>
              <option value="cited">被引最多</option>
            </select>
            <button
              disabled={busy || (!q.trim() && !venues.length) || !!venueText.trim()}
              className={primaryButton}
            >
              检索
            </button>
          </div>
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
                setOrder("relevant");
                setResult(undefined);
                window.history.replaceState(null, "", "/search");
              }}
            >
              清空筛选
            </button>
          </div>
          <VenuePicker
            kind={kind}
            text={venueText}
            setText={setVenueText}
            selected={venues}
            setSelected={setVenues}
          />
        </form>
        {topic ? (
          <button onClick={() => run(q, "")} className="pill">
            {params.get("name") || topic} ×
          </button>
        ) : (
          <Examples choose={(v) => run(v, "")} />
        )}
        <p className="text-xs text-slate-500">
          多个刊会取并集，年份与近期时段二选一。完整 DOI 直接定位论文，忽略其他筛选。
        </p>
      </Card>
      {error && <ErrorBanner message={error} />}
      {busy && (
        <p role="status" className="text-sm text-slate-500">
          正在检索 OpenAlex…
        </p>
      )}
      {result && last && (
        <>
          <div className="flex flex-wrap justify-between gap-2 text-sm text-slate-600">
            <span className="break-all">
              {[
                last.q,
                last.year,
                last.days && "近 " + last.days + " 天",
                last.venue_type === "journal" ? "期刊" : last.venue_type === "conference" ? "会议" : "",
                ...lastVenues.map((v) => v.name),
              ]
                .filter(Boolean)
                .join(" · ")}{" "}
              · {result.total} 条结果 · 第 {last.page} 页
            </span>
            {last.q && !last.q.includes("/") && (
              <Link
                href={"/?" + new URLSearchParams({ q: last.q, days: last.days || "90" })}
                className="research-link"
              >
                查看关键词整体趋势 →
              </Link>
            )}
          </div>
          {!result.items.length && <Card>未找到匹配文献，请尝试英文关键词或放宽时间条件。</Card>}
          {result.items.map((p) => {
            const saved = rows.find(
              (r) => r.metadata.paper?.id === p.id || (p.doi && r.canonical_url === p.doi),
            );
            return (
              <Card key={p.id} className="space-y-3">
                <div className="flex flex-wrap items-center gap-2">
                  <Publication paper={p} />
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
                  <span>被引 {p.citations}</span>
                  {p.topic && <span className="pill">{p.topic}</span>}
                </div>
                <h2 className="break-words text-lg font-semibold">{p.title}</h2>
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
                        打开已收藏文献
                      </Link>
                    ) : (
                      <button className={secondaryButton} disabled={!!saving} onClick={() => void save(p)}>
                        {saving === p.id ? "收藏中…" : "＋ 收藏到知识库"}
                      </button>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-2 whitespace-nowrap">
                    <ScholarLink title={p.title} />
                    {(p.pdf || p.landing || p.doi) && (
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
