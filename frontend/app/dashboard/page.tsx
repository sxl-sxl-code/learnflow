"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { Card, EmptyState, ErrorBanner, PageHeader, ScoreBar, primaryButton } from "@/components/ui";
import { api } from "@/lib/api";
import { storage } from "@/lib/storage";
import type { Mastery, Memory, Review } from "@/lib/types";

export default function DashboardPage() {
  const [mastery, setMastery] = useState<Mastery[]>([]);
  const [memory, setMemory] = useState<Memory[]>([]);
  const [review, setReview] = useState<Review[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [hasUser, setHasUser] = useState(false);

  const load = useCallback(async () => {
    const userId = storage.getUserId();
    setHasUser(Boolean(userId));
    if (!userId) {
      setLoading(false);
      return;
    }
    setLoading(true);
    setError("");
    try {
      const [masteryRows, memoryRows, reviewRows] = await Promise.all([
        api.mastery(userId), api.memory(userId), api.review(userId),
      ]);
      setMastery(masteryRows);
      setMemory(memoryRows);
      setReview(reviewRows);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载学习状态失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    // Hydrate browser-local learner identity after the client mounts.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  const average = mastery.length
    ? mastery.reduce((sum, item) => sum + item.mastery_score, 0) / mastery.length
    : 0;
  const recent = [...mastery]
    .sort((a, b) => (b.last_reviewed_at ?? "").localeCompare(a.last_reviewed_at ?? ""))
    .slice(0, 5);

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="Overview"
        title="学习仪表盘"
        description="查看当前知识掌握度、长期记忆和即将到期的复习任务。"
        action={<Link href="/learn" className={primaryButton}>记录今日学习</Link>}
      />
      {error && <ErrorBanner message={`无法连接 FastAPI：${error}`} />}
      {loading ? (
        <Card className="animate-pulse py-16 text-center text-sm text-slate-400">正在加载学习状态…</Card>
      ) : !hasUser ? (
        <EmptyState
          title="从第一条学习记录开始"
          description="目前没有本地学习者信息。提交一段今日学习内容后，这里会显示 Mastery 和 Review。"
          action={<Link href="/auth" className={primaryButton}>登录或注册</Link>}
        />
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-3">
            <Card><p className="text-sm text-slate-500">Concepts</p><p className="mt-3 text-3xl font-semibold">{mastery.length}</p></Card>
            <Card><p className="text-sm text-slate-500">平均掌握度</p><p className="mt-3 text-3xl font-semibold">{Math.round(average * 100)}%</p></Card>
            <Card><p className="text-sm text-slate-500">近期 Review</p><p className="mt-3 text-3xl font-semibold">{review.length}</p></Card>
          </div>
          <div className="grid gap-6 lg:grid-cols-[1.4fr_1fr]">
            <Card>
              <div className="flex items-center justify-between">
                <h2 className="font-semibold">Concept Mastery</h2>
                <Link href="/memory" className="text-sm font-medium text-blue-700 hover:underline">查看全部</Link>
              </div>
              <div className="mt-5 space-y-5">
                {recent.length ? recent.map((item) => (
                  <div key={item.concept_id}>
                    <div className="mb-2 flex items-center justify-between text-sm">
                      <span className="font-medium text-slate-800">{item.concept_name}</span>
                      <span className="tabular-nums text-slate-500">{Math.round(item.mastery_score * 100)}%</span>
                    </div>
                    <ScoreBar value={item.mastery_score} />
                  </div>
                )) : <p className="text-sm text-slate-500">完成一次 Quiz 后将显示掌握度。</p>}
              </div>
            </Card>
            <Card>
              <h2 className="font-semibold">接下来复习</h2>
              <div className="mt-4 space-y-3">
                {review.length ? review.slice(0, 4).map((item) => (
                  <div key={item.id} className="rounded-xl bg-slate-50 p-3">
                    <div className="flex items-center justify-between gap-3">
                      <p className="text-sm font-medium">{item.concept_name}</p>
                      <span className="rounded-full bg-amber-100 px-2 py-1 text-xs text-amber-800">{new Date(item.due_at).toLocaleDateString("zh-CN")}</span>
                    </div>
                    <p className="mt-2 text-xs leading-5 text-slate-500">{item.reason}</p>
                  </div>
                )) : <p className="text-sm text-slate-500">暂无即将到期的复习任务。</p>}
              </div>
            </Card>
          </div>
          <Card>
            <div className="flex items-center justify-between">
              <h2 className="font-semibold">Memory 状态</h2>
              <span className="text-sm text-slate-500">{memory.length} 条</span>
            </div>
            <p className="mt-3 text-sm leading-6 text-slate-600">{memory[0]?.summary ?? "记录学习并完成 Quiz 后，系统会在这里沉淀长期学习状态。"}</p>
          </Card>
        </>
      )}
    </div>
  );
}
