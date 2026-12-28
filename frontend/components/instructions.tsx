"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { research, errorText, type ResearchSkill } from "@/lib/research";
import { ErrorBanner, secondaryButton } from "./ui";

export function Instructions({ mode, text, change, importing, setImporting, skillId, select }: {
  mode: "ideas" | "review";
  text: string;
  change: (text: string) => void;
  importing: boolean;
  setImporting: (value: boolean) => void;
  skillId: string;
  select: (id: string) => void;
}) {
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  const [skills, setSkills] = useState<ResearchSkill[]>([]);
  const selected = skills.find(s => s.id === skillId);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let active = true;
    research.skills().then(list => { if (active) setSkills(list); })
      .catch(e => { if (active) setError(errorText(e)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);
  async function manage(remove: boolean) {
    if (remove && !window.confirm("从选题探索和综述生成中卸载此技能？")) return;
    if (!remove && !window.confirm("将技能文档和模板发送给个人默认模型进行安装，可能产生费用。继续安装？")) return;
    setImporting(true);
    setError("");
    try {
      if (remove) {
        await research.uninstallSkill(skillId);
        setSkills(old => old.filter(s => s.id !== skillId));
        select("");
      } else {
        const result = await research.installSkill(url.trim());
        setSkills(old => [result, ...old.filter(s => s.id !== result.id)]);
        select(result.id);
        setUrl("");
      }
    } catch (e) {
      setError(errorText(e));
    } finally {
      setImporting(false);
    }
  }
  return <details className="rounded-xl border border-slate-200 text-sm">
    <summary className="cursor-pointer break-words px-4 py-3 font-medium">
      技能与提示词
      {(selected || text.trim()) && <span className="ml-2 text-teal-700">{selected?.name || "已启用"}</span>}
    </summary>
    <fieldset disabled={importing} className="min-w-0 space-y-3 px-4 pb-4">
      {skills.length > 0 && <select className="field w-full" aria-label="已安装技能" value={skillId} onChange={e => select(e.target.value)}>
        <option value="">不使用技能</option>
        {skills.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
      </select>}
      {selected && <details key={selected.id + selected.revision}>
        <summary className="cursor-pointer">查看流程 · {selected.steps.length} 步</summary>
        <ol className="my-3 max-h-48 list-decimal space-y-2 overflow-auto break-words pl-5">{selected.steps.map((step, i) => <li key={i}>{step}</li>)}</ol>
        <div className="flex justify-between">
          <a className="research-link" href={selected.source} target="_blank" rel="noreferrer">查看来源 · {selected.revision.slice(0,7)}</a>
          <button type="button" className="text-red-700" onClick={() => manage(true)}>卸载技能</button>
        </div>
      </details>}
      <form className="flex flex-wrap gap-2" onSubmit={e => { e.preventDefault(); void manage(false); }}>
        <input className="field min-w-0 flex-1 basis-44" type="url" required maxLength={1024}
          aria-label="GitHub 链接" placeholder="GitHub 仓库、目录或 SKILL.md 链接"
          value={url} onChange={e => { setUrl(e.target.value); setError(""); }} />
        <button className={secondaryButton} disabled={loading || !url.trim()}>{importing ? "处理中…" : "AI 安装"}</button>
      </form>
      {error && <><ErrorBanner message={error} /><Link className="research-link" href="/settings">API 设置</Link></>}
      <textarea className="field w-full resize-y" rows={5} maxLength={20000} aria-label="自定义指令"
        placeholder={mode === "ideas" ? "输入提示词，例如提出 3 个选题，分别说明创新点和验证方法。" : "输入提示词，例如按研究方法分组，比较主要结论和局限。"}
        value={text} onChange={e => change(e.target.value)} />
      {text && <button type="button" className="research-link" onClick={() => change("")}>清空指令</button>}
    </fieldset>
  </details>;
}
