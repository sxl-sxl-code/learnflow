"use client";
import { MathText } from "@/components/math-text";
import { citations, type Citation } from "@/lib/citations";
import { downloadReport } from "@/lib/export-report";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { AnswerContent } from "./answer-content";
import { ErrorBanner, primaryButton, secondaryButton } from "./ui";
import { research, errorText, locationLabel, type Passage, type Analysis, type PdfAction } from "@/lib/research";

const actions = {
  skim: "速读",
  read: "精读",
  critique: "批判性阅读",
  ideas: "生成选题",
  review: "生成综述草稿",
  question: "提问",
};

export function AnalysisPanel({
  ids,
  mode,
  instructions,
  skillId,
  importing,
  focus,
  quote,
  jump,
  append,
}: {
  ids: string[];
  mode: "ideas" | "review" | "reader" | "library";
  instructions?: string;
  skillId?: string;
  importing?: boolean;
  focus?: string;
  quote?: PdfAction;
  jump?: (p: Passage) => void;
  append?: (value: string) => void;
}) {
  const form = useRef<HTMLFormElement>(null);
  const [question, setQuestion] = useState(quote?.action === "translate" ? "请逐句翻译选中的原文为中文，保留术语、公式和数字。" :
    quote?.action === "explain" ? "请用通俗的中文解释选中内容的含义和关键术语。" : "");
  useEffect(() => {
    if (!quote) return;
    const timer = window.setTimeout(() => {
      if (quote.action === "ask") form.current?.querySelector("textarea")?.focus();
      else form.current?.requestSubmit();
      if (window.innerWidth < 1024) form.current?.parentElement?.scrollIntoView({ block: "start" });
    }, 0);
    return () => window.clearTimeout(timer);
  }, [quote]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [report, setReport] = useState<Analysis>();
  const [copied, setCopied] = useState(false);
  const [opened, setOpened] = useState<number>();
  async function run(task: keyof typeof actions) {
    if (!ids.length || busy || importing) return;
    setBusy(actions[task]);
    setError("");
    setReport(undefined);
    setCopied(false);
    setOpened(undefined);
    try {
      setReport(await research.analyze(ids, task, question, focus, quote && { page: quote.page, text: quote.text }, instructions?.trim() || undefined, skillId || undefined));
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy("");
    }
  }
  const draft = mode === "ideas" || mode === "review";
  const { paragraphs, articles } = report ? citations(report) : { paragraphs: [], articles: [] };
  function open(ref: Citation) {
    setOpened(opened === ref.number ? undefined : ref.number);
    if (opened !== ref.number) jump?.(ref.passages[0]);
  }
  function format() {
    const body = paragraphs.map(p => p.text + " " + p.refs.map(r => "[" + r.number + "]").join("")).join("\n\n");
    const sources = articles.map(article => [
      article.title,
      ...article.citations.map(ref => "[" + ref.number + "] " + ref.label),
    ].join("\n")).join("\n\n");
    return body + "\n\n" + sources;
  }
  return (
    <div className="min-w-0 space-y-4">
      {quote && <blockquote className="rounded-r-lg border-l-4 border-blue-500 bg-blue-50 p-3 text-sm">
        <div className="mb-1 text-xs font-semibold text-blue-700">PDF 选文 · 第 {quote.page} 页</div>
        <p className="max-h-32 overflow-y-auto whitespace-pre-wrap break-words">{quote.text}</p>
      </blockquote>}
      {mode === "reader" && !quote && (
        <div className="flex flex-wrap gap-2">
          {(["skim", "read", "critique"] as const).map((k) => (
            <button key={k} disabled={!!busy} className={secondaryButton} onClick={() => void run(k)}>
              {actions[k]}
            </button>
          ))}
        </div>
      )}
      <form ref={form}
        onSubmit={(e) => {
          e.preventDefault();
          void run(draft ? mode : "question");
        }}
        className="space-y-3"
      >
        <textarea
          className="field w-full resize-y"
          rows={3}
          maxLength={1000}
          aria-label="科研问题"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder={draft ? "研究问题、范围或限制（选填）" : "输入问题或术语…"}
        />
        <button className={primaryButton} disabled={!ids.length || !!busy || importing || (!draft && !question.trim())}>
          {busy ? busy + "中…" : draft ? actions[mode] : mode === "reader" ? "引用原文回答" : "跨文献提问"}
        </button>
      </form>
      <details className="text-sm">
        <summary className="cursor-pointer">分析范围与隐私</summary>
        {mode === "ideas" && "研究空白需另行检索验证。"}
        {mode === "review" && "草稿仅涵盖所选文献，请核对原文。"}
        启用 AI 后，问题、{draft && "自定义指令、所选技能文件、"}摘要或 PDF 节选会发送给模型。关闭时仅提取原文。
      </details>
      {error && <ErrorBanner message={error} />}
      {report && (
        <div className="space-y-4" aria-live="polite">
          {draft && report.paragraphs.length > 0 && <div className="flex gap-3">
            {["Word", "MD"].map(kind => <button key={kind} className={secondaryButton}
              onClick={() => downloadReport(mode === "ideas" ? "选题探索" : "文献综述", format(), kind === "Word")
                .catch(() => setError("导出失败，请重试。"))}>导出 {kind}</button>)}
          </div>}
          <div className={draft ? "max-h-[60vh] space-y-4 overflow-y-auto break-words pr-3" : "space-y-4"}
            tabIndex={draft ? 0 : undefined}>
          {report.notice && <p className="text-sm text-amber-800">{report.notice}</p>}
          {paragraphs.map((p, i) => (
            <div key={i}>
              <AnswerContent text={p.text} />
              <div className="mt-1 flex flex-wrap gap-x-2 text-xs text-blue-700">
                {p.refs.map(ref => (
                  <button key={ref.number} className="py-1 hover:underline aria-expanded:font-bold"
                    title={ref.passages[0].title + " · " + ref.label}
                    aria-label={`引用 ${ref.number}，${ref.label}`} aria-expanded={opened === ref.number}
                    onClick={() => open(ref)}>[{ref.number}]</button>
                ))}
              </div>
            </div>
          ))}
          {!paragraphs.length &&
            report.evidence.map((p, index) => <Source key={p.id + "-" + index} passage={p} jump={jump} />)}
          {paragraphs.length > 0 && (
            <>
              <div className="space-y-3 border-t border-slate-100 pt-3">
                {articles.map(article => (
                  <section key={article.citations[0].number} className="space-y-1">
                    <h4 className="break-words text-sm font-medium"><MathText text={article.title} /></h4>
                    {article.citations.map(ref => (
                      <div key={ref.number}>
                        <button className="flex w-full items-baseline gap-2 py-1 text-left text-xs leading-5 text-blue-700 hover:underline"
                          aria-expanded={opened === ref.number} onClick={() => open(ref)}>
                          <span>[{ref.number}]</span><span className="break-words"><MathText text={ref.label} /></span>
                          <span aria-hidden="true" className="ml-auto">{opened === ref.number ? "−" : "+"}</span>
                        </button>
                        {opened === ref.number && <div className="max-h-60 space-y-2 overflow-y-auto">
                          {ref.passages.map((p, index) => <Source key={index} passage={p} jump={jump} compact />)}
                        </div>}
                      </div>
                    ))}
                  </section>
                ))}
              </div>
              <div className="flex flex-wrap gap-4">
                {append && (
                  <button className="research-link" onClick={() => append(format())}>
                    追加到笔记
                  </button>
                )}
                <button
                  className="research-link"
                  onClick={async () => {
                    try {
                      await navigator.clipboard.writeText(format());
                      setCopied(true);
                    } catch {
                      setError("浏览器未允许复制，请手动选择正文。");
                    }
                  }}
                >
                  {copied ? "已复制" : "复制正文与来源"}
                </button>
              </div>
            </>
          )}
          </div>
        </div>
      )}
    </div>
  );
}

function Source({ passage: p, jump, compact }: { compact?: boolean; passage: Passage; jump?: (p: Passage) => void }) {
  const label = compact ? "查看原文" : p.title + " · " + (p.section || locationLabel(p));
  return (
    <div className="rounded-xl bg-slate-50 p-4 text-sm leading-6">
      {jump ? (
        <button className="research-link text-left" onClick={() => jump(p)}>
          <MathText text={label} />
        </button>
      ) : (
        <Link className="research-link" href={"/reader?id=" + p.resource_id + "&unit=" + encodeURIComponent(p.section_id || p.id)}>
          <MathText text={label} /> ↗
        </Link>
      )}
      <p className="mt-2 max-h-60 overflow-y-auto whitespace-pre-line break-words text-slate-700"><MathText text={p.text} /></p>
    </div>
  );
}
