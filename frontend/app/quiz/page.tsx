"use client";

import Link from "next/link";
import { FormEvent, useEffect, useState } from "react";

import { Card, EmptyState, ErrorBanner, PageHeader, ScoreBar, primaryButton, secondaryButton } from "@/components/ui";
import { api } from "@/lib/api";
import { storage } from "@/lib/storage";
import type { Quiz, QuizResult } from "@/lib/types";

const questionTypes: Record<string, string> = { recall: "回忆", understanding: "理解", application: "应用", contrast: "对比", reasoning: "推理" };

export default function QuizPage() {
  const [ready, setReady] = useState(false);
  const [quiz, setQuiz] = useState<Quiz | null>(null);
  const [result, setResult] = useState<QuizResult | null>(null);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    /* eslint-disable react-hooks/set-state-in-effect -- localStorage is an external browser store hydrated after mount. */
    setQuiz(storage.getQuiz());
    setResult(storage.getResult());
    setReady(true);
    /* eslint-enable react-hooks/set-state-in-effect */
  }, []);

  async function generate() {
    const session = storage.getSession();
    const userId = storage.getUserId();
    if (!session || !userId) return;
    setBusy(true);
    setError("");
    try {
      const created = await api.generateQuiz({ user_id: userId, session_id: session.id, question_count: 3 });
      storage.saveQuiz(created);
      setQuiz(created);
      setResult(null);
      setAnswers({});
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成自测题失败");
    } finally {
      setBusy(false);
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    const userId = storage.getUserId();
    if (!quiz || !userId) return;
    setBusy(true);
    setError("");
    try {
      const evaluated = await api.submitQuiz(quiz.id, {
        user_id: userId,
        answers: quiz.questions.map((question) => ({ question_id: question.id, answer: answers[question.id] })),
      });
      storage.saveResult(evaluated);
      setResult(evaluated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交答案失败");
    } finally {
      setBusy(false);
    }
  }

  const session = ready ? storage.getSession() : null;
  const complete = quiz?.questions.every((question) => answers[question.id]?.trim());

  return (
    <div className="space-y-8">
      <PageHeader title="自测练习" />
      {error && <ErrorBanner message={error} />}
      {!ready ? <Card className="py-16 text-center text-sm text-slate-400">正在加载自测题…</Card> : !session ? (
        <EmptyState title="暂无学习记录" description="导入资料后即可生成自测题。" action={<Link href="/learn" className={primaryButton}>导入资料</Link>} />
      ) : result ? (
        <div className="space-y-6">
          <Card className="border-blue-200 bg-blue-50/40">
            <p className="text-sm text-slate-500">自测得分</p>
            <div className="mt-2 flex items-end gap-3"><p className="text-5xl font-semibold tracking-tight">{Math.round(result.average_score * 100)}</p><span className="pb-1 text-slate-500">/ 100</span></div>
            <div className="mt-5"><ScoreBar value={result.average_score} /></div>
            <p className="mt-3 text-sm text-slate-600">掌握度已更新，本次新增或更新了 {result.review_tasks_created} 个复习任务。</p>
          </Card>
          <div className="space-y-4">
            {result.evaluations.map((item, index) => (
              <Card key={item.question_id}>
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <h2 className="font-semibold">第 {index + 1} 题反馈</h2>
                  <span className="rounded-full bg-slate-100 px-3 py-1 text-sm">掌握度 {Math.round(item.old_mastery * 100)}% → {Math.round(item.new_mastery * 100)}%</span>
                </div>
                <div className="mt-4 grid gap-3 sm:grid-cols-3">
                  {[['正确性', item.correctness], ['完整性', item.completeness], ['推理质量', item.reasoning_quality]].map(([label, score]) => (
                    <div key={String(label)} className="rounded-xl bg-slate-50 p-3"><p className="text-xs text-slate-500">{label}</p><p className="mt-1 text-lg font-semibold">{Math.round(Number(score) * 100)}%</p></div>
                  ))}
                </div>
                <div className="mt-4 rounded-xl border border-blue-100 bg-blue-50/70 p-4">
                  <p className="text-sm font-semibold text-blue-900">参考答案</p>
                  <p className="mt-2 whitespace-pre-wrap text-sm leading-6 text-slate-700">{item.reference_answer ?? "本次自测未保存参考答案。"}</p>
                </div>
                {item.explanation && <div className="mt-4"><p className="text-sm font-medium text-slate-700">解析</p><p className="mt-2 text-sm leading-6 text-slate-600">{item.explanation}</p></div>}
                {item.sources?.length > 0 && (
                  <div className="mt-4">
                    <p className="text-sm font-medium text-slate-700">材料来源</p>
                    <ul className="mt-2 space-y-2 text-sm text-slate-600">
                      {item.sources.map((source) => (
                        <li key={source.content_unit_id} className="rounded-lg bg-slate-50 p-3">
                          {source.source_url ? <a href={source.source_url} target="_blank" rel="noreferrer" className="font-medium text-blue-700 hover:underline">{source.resource_title}</a> : <span className="font-medium text-slate-800">{source.resource_title}</span>}
                          {source.page && <span> · 第 {source.page}{source.page_end && source.page_end !== source.page ? `–${source.page_end}` : ""} 页</span>}
                          {source.repo && <span> · {source.repo}</span>}
                          {source.path && <span> · {source.path}</span>}
                          {source.symbol && <span> · {source.symbol}</span>}
                          {source.line_start && <span> · L{source.line_start}{source.line_end && source.line_end !== source.line_start ? `–L${source.line_end}` : ""}</span>}
                          {source.section && <span> · {source.section}</span>}
                          <p className="mt-1 line-clamp-2 text-xs leading-5 text-slate-500">{source.snippet}</p>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {item.missing_points.length > 0 && <div className="mt-4"><p className="text-sm font-medium text-slate-700">建议补充</p><ul className="mt-2 space-y-1 text-sm text-slate-600">{item.missing_points.map((point) => <li key={point}>• {point}</li>)}</ul></div>}
              </Card>
            ))}
          </div>
          <div className="flex flex-wrap gap-3">
            <Link href="/memory" className={primaryButton}>查看学习记忆</Link>
            <Link href="/learn" className={secondaryButton}>导入资料</Link>
          </div>
        </div>
      ) : !quiz ? (
        <Card className="py-12 text-center">
          <p className="text-sm text-slate-500">自测范围</p>
          <h2 className="mt-2 text-xl font-semibold">{session.concepts.map((item) => item.name).join(" · ")}</h2>
          <button onClick={generate} disabled={busy} className={`${primaryButton} mt-6`}>{busy ? "正在出题…" : "生成 3 道自测题"}</button>
        </Card>
      ) : (
        <form onSubmit={submit} className="space-y-5">
          {quiz.questions.map((question, index) => (
            <Card key={question.id}>
              <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-blue-700"><span>第 {index + 1} 题</span><span className="text-slate-300">/</span><span>{questionTypes[question.question_type] ?? question.question_type}</span></div>
              <h2 className="mt-3 text-lg font-medium leading-7 text-slate-950">{question.prompt}</h2>
              <textarea value={answers[question.id] ?? ""} onChange={(event) => setAnswers((current) => ({ ...current, [question.id]: event.target.value }))} rows={5} required placeholder="用自己的话回答…" className="mt-5 w-full resize-y rounded-xl border border-slate-200 px-4 py-3 text-sm leading-6 outline-none transition focus:border-blue-500" />
            </Card>
          ))}
          <button type="submit" disabled={busy || !complete} className={primaryButton}>{busy ? "正在评分…" : "提交全部答案"}</button>
        </form>
      )}
    </div>
  );
}
