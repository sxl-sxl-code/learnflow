"use client";

import Link from "next/link";
import { FormEvent, useState } from "react";

import { Card, ErrorBanner, PageHeader, primaryButton, secondaryButton } from "@/components/ui";
import { api } from "@/lib/api";
import { storage } from "@/lib/storage";
import type { LearningSession, Resource } from "@/lib/types";

const example = "# FastAPI 依赖注入\n今天学习了 Dependency Injection 和 Depends。Depends 用于声明依赖，FastAPI 会解析依赖图、执行依赖并把返回值注入路径函数。";

export default function LearnPage() {
  const [title, setTitle] = useState("今日学习记录");
  const [content, setContent] = useState("");
  const [sourceType, setSourceType] = useState<"text" | "markdown">("markdown");
  const [session, setSession] = useState<LearningSession | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [pdf, setPdf] = useState<File | null>(null);
  const [pdfStatus, setPdfStatus] = useState("");
  const [url, setUrl] = useState("");
  const [githubMode, setGithubMode] = useState<"tutorial" | "deep_dive">("tutorial");
  const [urlStatus, setUrlStatus] = useState("");
  const [failedUrlResource, setFailedUrlResource] = useState<Resource | null>(null);
  const [error, setError] = useState("");

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError("");
    try {
      const created = await api.createSession({
        user_id: storage.getUserId() ?? undefined,
        display_name: "Learner",
        title,
        content,
        source_type: sourceType,
      });
      storage.saveSession(created);
      setSession(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交学习记录失败");
    } finally {
      setSubmitting(false);
    }
  }

  async function submitPdf(event: FormEvent) {
    event.preventDefault();
    if (!pdf) return;
    setSubmitting(true);
    setError("");
    setPdfStatus("正在上传 PDF…");
    try {
      let resource = await api.uploadPdf(pdf, {
        user_id: storage.getUserId() ?? undefined,
        display_name: "Learner",
        title: title || pdf.name,
      });
      storage.saveUserId(resource.user_id);
      for (let attempt = 0; attempt < 60 && resource.ingestion_status === "processing"; attempt += 1) {
        setPdfStatus("正在解析章节、提取 Concept 并建立向量索引…");
        await new Promise((resolve) => window.setTimeout(resolve, 1000));
        resource = await api.resource(resource.id);
      }
      if (resource.ingestion_status !== "completed") {
        const detail = typeof resource.metadata.error === "string" ? resource.metadata.error : "PDF 处理超时或失败";
        throw new Error(detail);
      }
      setPdfStatus("正在创建学习 Session…");
      const created = await api.createResourceSession(resource.id, resource.user_id);
      storage.saveSession(created);
      setSession(created);
      setPdfStatus("PDF 已完成解析，可以开始 Quiz。");
    } catch (err) {
      setError(err instanceof Error ? err.message : "PDF 上传失败");
      setPdfStatus("");
    } finally {
      setSubmitting(false);
    }
  }

  async function finishUrlResource(initial: Resource) {
    let resource = initial;
    for (let attempt = 0; attempt < 90 && resource.ingestion_status === "processing"; attempt += 1) {
      setUrlStatus(`正在抓取内容、解析结构并建立向量索引…（已尝试 ${resource.ingestion_attempts} 次）`);
      await new Promise((resolve) => window.setTimeout(resolve, 1000));
      resource = await api.resource(resource.id);
    }
    if (resource.ingestion_status !== "completed") {
      setFailedUrlResource(resource);
      throw new Error(resource.last_ingestion_error ?? "网页处理超时或失败");
    }
    setUrlStatus("正在记录今日学习…");
    const created = await api.createResourceSession(resource.id, resource.user_id);
    storage.saveSession(created);
    setSession(created);
    setFailedUrlResource(null);
    setUrlStatus(`${resource.source_type === "github" ? "GitHub Repository" : "网页"}已入库，可以开始 grounded Quiz。`);
  }

  async function submitUrl(event: FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError("");
    setFailedUrlResource(null);
    setUrlStatus("正在提交 URL…");
    try {
      const resource = await api.ingestUrl({
        user_id: storage.getUserId() ?? undefined,
        display_name: "Learner",
        url,
        mode: githubMode,
      });
      storage.saveUserId(resource.user_id);
      await finishUrlResource(resource);
    } catch (err) {
      setError(err instanceof Error ? err.message : "网页 URL 入库失败");
    } finally {
      setSubmitting(false);
    }
  }

  async function retryUrl() {
    if (!failedUrlResource) return;
    setSubmitting(true);
    setError("");
    setUrlStatus("正在重试网页入库…");
    try {
      const resource = await api.retryResource(failedUrlResource.id, failedUrlResource.user_id);
      await finishUrlResource(resource);
    } catch (err) {
      setError(err instanceof Error ? err.message : "网页重试失败");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="space-y-8">
      <PageHeader eyebrow="Learn" title="记录今日学习" description="粘贴学习文章 URL，或输入笔记、上传 PDF；所有来源都会进入同一套 grounded RAG 与学习闭环。" />
      {error && <ErrorBanner message={error} />}
      <div className="grid gap-6 lg:grid-cols-[1.35fr_0.65fr]">
        <Card>
          <form onSubmit={submit} className="space-y-5">
            <label className="block">
              <span className="text-sm font-medium text-slate-700">标题</span>
              <input value={title} onChange={(event) => setTitle(event.target.value)} maxLength={300} required className="mt-2 w-full rounded-xl border border-slate-200 px-4 py-3 text-sm outline-none transition focus:border-blue-500" />
            </label>
            <label className="block">
              <span className="text-sm font-medium text-slate-700">输入格式</span>
              <select value={sourceType} onChange={(event) => setSourceType(event.target.value as "text" | "markdown")} className="mt-2 w-full rounded-xl border border-slate-200 bg-white px-4 py-3 text-sm">
                <option value="markdown">Markdown</option>
                <option value="text">Text</option>
              </select>
            </label>
            <label className="block">
              <span className="text-sm font-medium text-slate-700">学习内容</span>
              <textarea value={content} onChange={(event) => setContent(event.target.value)} required minLength={5} rows={12} placeholder="今天学习了什么？尽量补充定义、原理或例子。" className="mt-2 w-full resize-y rounded-xl border border-slate-200 px-4 py-3 text-sm leading-6 outline-none transition focus:border-blue-500" />
            </label>
            <div className="flex flex-wrap gap-3">
              <button type="submit" disabled={submitting || content.trim().length < 5} className={primaryButton}>{submitting ? "正在提取 Concept…" : "保存并提取 Concept"}</button>
              <button type="button" onClick={() => setContent(example)} className={secondaryButton}>填入示例</button>
            </div>
          </form>
        </Card>
        <Card>
          <form onSubmit={submitUrl} className="space-y-5">
            <div>
              <p className="text-sm font-semibold text-slate-900">从网页或 GitHub 学习</p>
              <p className="mt-1 text-sm leading-6 text-slate-500">自动提取网页正文，按文档标题和代码符号索引仓库。<Link href="/settings#github" className="research-link">配置 GitHub 令牌</Link></p>
            </div>
            <label className="block">
              <span className="text-sm font-medium text-slate-700">文章或 GitHub Repository URL</span>
              <input type="url" value={url} onChange={(event) => setUrl(event.target.value)} required placeholder="https://github.com/owner/repository" className="mt-2 w-full rounded-xl border border-slate-200 px-4 py-3 text-sm outline-none transition focus:border-blue-500" />
            </label>
            {url.includes("github.com/") && <label className="block">
              <span className="text-sm font-medium text-slate-700">Repository 学习模式</span>
              <select value={githubMode} onChange={(event) => setGithubMode(event.target.value as "tutorial" | "deep_dive")} className="mt-2 w-full rounded-xl border border-slate-200 bg-white px-4 py-3 text-sm">
                <option value="tutorial">Tutorial（README / docs / examples）</option>
                <option value="deep_dive">Deep Dive（额外包含 source / tests）</option>
              </select>
            </label>}
            <div className="flex flex-wrap gap-3">
              <button type="submit" disabled={submitting || !url.trim()} className={primaryButton}>{submitting ? "正在处理网页…" : "入库并记录学习"}</button>
              {failedUrlResource && <button type="button" onClick={retryUrl} disabled={submitting} className={secondaryButton}>重试失败任务</button>}
            </div>
            {urlStatus && <p className="text-sm text-blue-700">{urlStatus}</p>}
          </form>
        </Card>
        <Card>
          <form onSubmit={submitPdf} className="space-y-5">
            <div>
              <p className="text-sm font-semibold text-slate-900">从 PDF 学习</p>
              <p className="mt-1 text-sm text-slate-500">支持文本型 PDF，按标题与章节分块；扫描件 OCR 暂不支持。</p>
            </div>
            <input
              type="file"
              accept="application/pdf,.pdf"
              required
              onChange={(event) => setPdf(event.target.files?.[0] ?? null)}
              className="block w-full rounded-xl border border-slate-200 px-4 py-3 text-sm"
            />
            <button type="submit" disabled={submitting || !pdf} className={primaryButton}>
              {submitting ? "正在处理 PDF…" : "上传并提取 Concept"}
            </button>
            {pdfStatus && <p className="text-sm text-blue-700">{pdfStatus}</p>}
          </form>
        </Card>
        <div className="space-y-6">
          <Card>
            <p className="text-sm font-semibold">本阶段支持</p>
            <ul className="mt-3 space-y-2 text-sm text-slate-600">
              <li>• Web URL / Text / Markdown / PDF</li>
              <li>• 静态解析 + Browser fallback</li>
              <li>• DeepSeek Concept 提取</li>
              <li>• 初始 Memory / Mastery</li>
            </ul>
          </Card>
          {session && (
            <Card className="border-blue-200">
              <p className="text-xs font-semibold uppercase tracking-wider text-blue-700">Concepts ready</p>
              <div className="mt-4 flex flex-wrap gap-2">
                {session.concepts.map((concept) => <span key={concept.id} title={concept.description} className="rounded-full bg-blue-50 px-3 py-1.5 text-sm font-medium text-blue-800">{concept.name}</span>)}
              </div>
              <Link href="/quiz" className={`${primaryButton} mt-5 w-full`}>开始 Quiz</Link>
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
