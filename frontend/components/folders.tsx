"use client";

import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { research, errorText } from "@/lib/research";
import { primaryButton, secondaryButton, ErrorBanner } from "./ui";

type Choice = { title: string; current: string; resolve: (name?: string) => void };
const Folders = createContext<{
  names: string[];
  choose: (title: string, current?: string) => Promise<string | undefined>;
} | null>(null);

export function useFolders() {
  const value = useContext(Folders);
  if (!value) throw new Error("缺少知识库");
  return value;
}

export function FolderProvider({ children }: { children: ReactNode }) {
  const [names, setNames] = useState<string[]>([]);
  const [choice, setChoice] = useState<Choice>();
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    let active = true;
    research.folders().then(list => { if (active) setNames(list); })
      .catch(e => { if (active) setError(errorText(e)); });
    return () => { active = false; };
  }, []);
  function choose(title: string, current = "") {
    setCreating(title === "新建文件夹");
    dialog.current?.showModal();
    return new Promise<string | undefined>(resolve => setChoice({ title, current, resolve }));
  }
  function close(name?: string) {
    choice?.resolve(name);
    setChoice(undefined);
    setError("");
    dialog.current?.close();
  }
  return <Folders.Provider value={{names, choose}}>
    {children}
    <dialog ref={dialog} aria-labelledby="folder-heading" className="m-auto w-80 max-w-[92vw] rounded-2xl p-5 shadow-xl backdrop:bg-slate-900/30"
      onCancel={e => { e.preventDefault(); if (!busy) close(); }}>
      {choice && <form className="space-y-4" onSubmit={async e => {
        e.preventDefault();
        const name = String(new FormData(e.currentTarget).get("folder")).trim();
        if (!creating) return close(name);
        setBusy(true);
        try { setNames(await research.createFolder(name)); close(name); }
        catch (e) { setError(errorText(e)); }
        finally { setBusy(false); }
      }}>
        <h2 id="folder-heading" className="font-semibold">{choice.title}</h2>
        {creating ? <input name="folder" className="field w-full" aria-label="文件夹名称" placeholder="文件夹名称" required maxLength={60} /> :
          <select name="folder" className="field w-full" aria-label="目标文件夹" defaultValue={choice.current}>
            <option value="">未分类</option>
            {names.map(n => <option key={n}>{n}</option>)}
          </select>}
        {choice.title !== "新建文件夹" && <button type="button" disabled={busy} className="research-link" onClick={() => setCreating(!creating)}>{creating ? "选择已有文件夹" : "＋ 新建文件夹"}</button>}
        {error && <ErrorBanner message={error} />}
        <div className="flex justify-end gap-2">
          <button type="button" disabled={busy} className={secondaryButton} onClick={() => close()}>取消</button>
          <button disabled={busy} className={primaryButton}>{choice.title === "新建文件夹" ? "创建" : choice.title.replace(/到$/, "")}</button>
        </div>
      </form>}
    </dialog>
  </Folders.Provider>;
}
