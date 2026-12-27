"use client";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { AnswerContent } from "./answer-content";
import { ErrorBanner, primaryButton, secondaryButton } from "./ui";
import { research, errorText, locationLabel, type Passage, type Analysis, type PdfAction } from "@/lib/research";

const actions = {
  skim: "速读",
  read: "精读",
  critique: "批判性阅读",
  ideas: "生成候选选题",
  review: "生成综述草稿",
  question: "提问",
};

export function AnalysisPanel({
  ids,
  mode,
  focus,
  quote,
  jump,
  append,
}: {
  ids: string[];
  mode: "ideas" | "review" | "reader" | "library";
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
    if (!ids.length || busy) return;
    setBusy(actions[task]);
    setError("");
    setReport(undefined);
    setCopied(false);
    setOpened(undefined);
    try {
      setReport(await research.analyze(ids, task, question, focus, quote && { page: quote.page, text: quote.text }));
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy("");
    }
  }
  const draft = mode === "ideas" || mode === "review";
  const selected = opened && report ? report.evidence[opened - 1] : undefined;
  const used = [...new Set(report?.paragraphs.flatMap((p) => p.sources))];
  function format() {
    if (!report) return "";
    const body = report.paragraphs
      .map((p) => p.text + " " + p.sources.map((s) => "[" + s + "]").join(""))
      .join("\n\n");
    return (
      body +
      "\n\n" +
      used
        .map((n) => {
          const e = report.evidence[n - 1];
          return "[" + n + "] " + e.title + " · " + locationLabel(e);
        })
        .join("\n")
    );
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
          placeholder={draft ? "可选填研究问题、范围与限制条件" : "向所选材料提问，或输入要查找的术语…"}
        />
        <button className={primaryButton} disabled={!ids.length || !!busy || (!draft && !question.trim())}>
          {busy ? busy + "中…" : draft ? actions[mode] : mode === "reader" ? "引用原文回答" : "跨文献提问"}
        </button>
      </form>
      <p className="text-xs leading-5 text-slate-500">
        分析范围为所选摘要或 PDF 节选。启用 AI 后会将问题与节选发送给已配置的模型。未启用时仅提取原文。
      </p>
      {error && <ErrorBanner message={error} />}
      {report && (
        <div className="space-y-4" aria-live="polite">
          {report.notice && <p className="text-sm text-amber-800">{report.notice}</p>}
          {report.paragraphs.map((p, i) => (
            <div key={i}>
              <AnswerContent text={p.text} />
              {p.sources.map((n) => (
                <button
                  className="pill mr-1 mt-2"
                  key={n}
                  onClick={() => {
                    setOpened(n);
                    jump?.(report.evidence[n - 1]);
                  }}
                >
                  [{n}] {locationLabel(report.evidence[n - 1])}
                </button>
              ))}
            </div>
          ))}
          {selected && <Source passage={selected} jump={jump} />}
          {!report.paragraphs.length &&
            report.evidence.map((p, index) => <Source key={p.id + "-" + index} passage={p} jump={jump} />)}
          {report.paragraphs.length > 0 && (
            <>
              <div className="space-y-2 border-t border-slate-100 pt-3">
                {used.map((n) => (
                  <button
                    className="block text-left text-xs leading-5 text-blue-700"
                    key={n}
                    onClick={() => {
                      setOpened(n);
                      jump?.(report.evidence[n - 1]);
                    }}
                  >
                    [{n}] {report.evidence[n - 1].title} · {locationLabel(report.evidence[n - 1])}
                  </button>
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
      )}
    </div>
  );
}

function Source({ passage: p, jump }: { passage: Passage; jump?: (p: Passage) => void }) {
  const label = p.title + " · " + locationLabel(p);
  return (
    <div className="rounded-xl bg-slate-50 p-4 text-sm leading-6">
      {jump ? (
        <button className="research-link text-left" onClick={() => jump(p)}>
          {label}
        </button>
      ) : (
        <Link className="research-link" href={"/reader?id=" + p.resource_id + "&unit=" + p.id}>
          {label} ↗
        </Link>
      )}
      <p className="mt-2 max-h-60 overflow-y-auto whitespace-pre-line break-words text-slate-700">{p.text}</p>
    </div>
  );
}
