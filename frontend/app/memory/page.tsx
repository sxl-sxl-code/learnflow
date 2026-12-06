"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { Card, EmptyState, ErrorBanner, PageHeader, ScoreBar, primaryButton } from "@/components/ui";
import { api } from "@/lib/api";
import { storage } from "@/lib/storage";
import type { Mastery, Memory } from "@/lib/types";

export default function MemoryPage() {
  const [mastery, setMastery] = useState<Mastery[]>([]);
  const [memories, setMemories] = useState<Memory[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    const userId = storage.getUserId();
    if (!userId) { setLoading(false); return; }
    setLoading(true);
    setError("");
    try {
      const [masteryRows, memoryRows] = await Promise.all([api.mastery(userId), api.memory(userId)]);
      setMastery(masteryRows);
      setMemories(memoryRows);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载 Memory 失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    // Hydrate browser-local learner identity after the client mounts.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  return (
    <div className="space-y-8">
      <PageHeader eyebrow="Memory" title="掌握度与长期记忆" description="Knowledge 是内容本身，Memory 记录你对每个 Concept 的掌握状态和最近反馈。" />
      {error && <ErrorBanner message={error} />}
      {loading ? <Card className="py-16 text-center text-sm text-slate-400">正在读取 Memory…</Card> : !storage.getUserId() ? (
        <EmptyState title="尚未建立 Memory" description="完成一次学习记录和 Quiz 后，这里会展示你的个性化知识状态。" action={<Link href="/learn" className={primaryButton}>开始学习</Link>} />
      ) : (
        <div className="grid gap-5 lg:grid-cols-2">
          {mastery.map((item) => {
            const memory = memories.find((row) => row.concept_id === item.concept_id);
            return (
              <Card key={item.concept_id}>
                <div className="flex items-start justify-between gap-4">
                  <div><h2 className="text-lg font-semibold">{item.concept_name}</h2><p className="mt-1 text-xs text-slate-500">Level {item.level} · Confidence {Math.round(item.confidence * 100)}%</p></div>
                  <span className="rounded-full bg-blue-50 px-3 py-1 text-sm font-semibold text-blue-700">{Math.round(item.mastery_score * 100)}%</span>
                </div>
                <div className="mt-4"><ScoreBar value={item.mastery_score} /></div>
                <p className="mt-4 text-sm leading-6 text-slate-600">{memory?.summary ?? "已接触该 Concept，等待 Quiz 验证。"}</p>
                <div className="mt-4 flex gap-4 border-t border-slate-100 pt-4 text-xs text-slate-500"><span>正确 {item.correct_count}</span><span>待改进 {item.incorrect_count}</span></div>
                {item.misconceptions.length > 0 && <div className="mt-4 rounded-xl bg-amber-50 p-3"><p className="text-xs font-semibold text-amber-800">Misconception</p><p className="mt-1 text-sm text-amber-900">{item.misconceptions[0]}</p></div>}
              </Card>
            );
          })}
          {mastery.length === 0 && <div className="lg:col-span-2"><EmptyState title="还没有 Concept" description="先提交一条今日学习记录。" action={<Link href="/learn" className={primaryButton}>前往 Learn</Link>} /></div>}
        </div>
      )}
    </div>
  );
}
