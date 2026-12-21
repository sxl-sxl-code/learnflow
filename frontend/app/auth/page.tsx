"use client";

import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";

import { Card, ErrorBanner, PageHeader, primaryButton, secondaryButton } from "@/components/ui";
import { api } from "@/lib/api";
import { storage } from "@/lib/storage";

export default function AuthPage() {
  const router = useRouter();
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [displayName, setDisplayName] = useState("Learner");
  const [authenticated, setAuthenticated] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setAuthenticated(Boolean(storage.getAccessToken()));
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const auth = mode === "register"
        ? await api.register({ email, password, display_name: displayName })
        : await api.login({ email, password });
      storage.saveAuth(auth);
      setAuthenticated(true);
      router.push(new URLSearchParams(window.location.search).get("next") === "settings" ? "/settings" : "/");
    } catch (err) {
      setError(err instanceof Error ? err.message : "认证失败");
    } finally {
      setBusy(false);
    }
  }

  function logout() {
    storage.clearAuth();
    setAuthenticated(false);
  }

  return (
    <div className="mx-auto max-w-xl space-y-6">
      <PageHeader eyebrow="Account" title="LearnFlow 账户" description="登录后即可检索文献、追踪研究热点，保存个人论文与阅读笔记。" />
      {error && <ErrorBanner message={error} />}
      {authenticated ? (
        <Card>
          <p className="font-medium text-slate-900">当前设备已登录</p>
          <p className="mt-2 text-sm text-slate-500">退出会清除本地 token、学习 Session 和 Quiz 缓存。</p>
          <div className="mt-5 flex flex-wrap gap-3">
            <Link href="/settings" className={primaryButton}>管理 API 设置</Link>
            <button type="button" onClick={logout} className={secondaryButton}>退出登录</button>
          </div>
        </Card>
      ) : (
        <Card>
          <div className="mb-5 flex gap-2">
            <button type="button" onClick={() => setMode("login")} className={mode === "login" ? primaryButton : secondaryButton}>登录</button>
            <button type="button" onClick={() => setMode("register")} className={mode === "register" ? primaryButton : secondaryButton}>注册</button>
          </div>
          <form onSubmit={submit} className="space-y-4">
            {mode === "register" && <label className="block"><span className="text-sm font-medium">显示名称</span><input value={displayName} onChange={(event) => setDisplayName(event.target.value)} required maxLength={120} className="mt-2 w-full rounded-xl border border-slate-200 px-4 py-3" /></label>}
            <label className="block"><span className="text-sm font-medium">Email</span><input type="email" value={email} onChange={(event) => setEmail(event.target.value)} required className="mt-2 w-full rounded-xl border border-slate-200 px-4 py-3" /></label>
            <label className="block"><span className="text-sm font-medium">密码</span><input type="password" value={password} onChange={(event) => setPassword(event.target.value)} required minLength={8} className="mt-2 w-full rounded-xl border border-slate-200 px-4 py-3" /></label>
            <button type="submit" disabled={busy} className={primaryButton}>{busy ? "处理中…" : mode === "login" ? "登录" : "创建账户"}</button>
          </form>
        </Card>
      )}
    </div>
  );
}
