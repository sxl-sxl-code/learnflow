"use client";

import { useRef, useState } from "react";
import { primaryButton, secondaryButton } from "./ui";

const groups: [string, [string, string, string][]][] = [
  ["生命科学", [
    ["11", "农业与生物科学", "Agricultural and Biological Sciences"],
    ["13", "生物化学、遗传学与分子生物学", "Biochemistry Genetics and Molecular Biology"],
    ["24", "免疫学与微生物学", "Immunology and Microbiology"],
    ["28", "神经科学", "Neuroscience"],
    ["30", "药理学、毒理学与药剂学", "Pharmacology Toxicology and Pharmaceutics"],
  ]],
  ["社会科学", [
    ["12", "艺术与人文", "Arts and Humanities"], ["14", "商业、管理与会计", "Business Management and Accounting"],
    ["18", "决策科学", "Decision Sciences"], ["20", "经济学、计量经济学与金融", "Economics Econometrics and Finance"],
    ["32", "心理学", "Psychology"], ["33", "社会科学", "Social Sciences"],
  ]],
  ["自然科学与工程", [
    ["15", "化学工程", "Chemical Engineering"], ["16", "化学", "Chemistry"],
    ["17", "计算机科学", "Computer Science 人工智能 AI 机器学习"], ["19", "地球与行星科学", "Earth and Planetary Sciences"],
    ["21", "能源", "Energy"], ["22", "工程学", "Engineering"], ["23", "环境科学", "Environmental Science"],
    ["25", "材料科学", "Materials Science"], ["26", "数学", "Mathematics"], ["31", "物理与天文学", "Physics and Astronomy"],
  ]],
  ["健康科学", [
    ["27", "医学", "Medicine"], ["29", "护理学", "Nursing"], ["34", "兽医学", "Veterinary"],
    ["35", "牙医学", "Dentistry"], ["36", "健康专业", "Health Professions"],
  ]],
];

export const fieldNames = new Map(groups.flatMap(([, fields]) => fields.map(([id, name]) => [id, name] as const)));

export function FieldPicker({ value, change, disabled }: {
  value: string[]; change: (ids: string[]) => void; disabled: boolean;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [draft, setDraft] = useState<string[]>([]);
  const [query, setQuery] = useState("");
  const filtered = groups.map(([group, fields]) => ({
    group, fields: fields.filter(([, name, aliases]) =>
      [group, name, aliases].some(s => s.toLowerCase().includes(query.trim().toLowerCase()))),
  })).filter(row => row.fields.length);
  return <>
    <button type="button" disabled={disabled} className={value.length ? primaryButton : secondaryButton}
      onClick={() => { setDraft(value); setQuery(""); dialog.current?.showModal(); }}>
      研究领域{value.length ? " · " + value.length : ""}
    </button>
    <dialog ref={dialog} aria-labelledby="field-heading"
      className="m-auto w-[32rem] max-w-[94vw] rounded-2xl bg-white shadow-xl backdrop:bg-black/40">
      <div className="flex h-[min(40rem,85dvh)] flex-col gap-4 p-5 sm:p-6">
        <header className="flex items-center justify-between">
          <h2 id="field-heading" className="text-xl font-semibold">选择研究领域</h2>
          <button type="button" className="size-8 text-2xl" aria-label="关闭" onClick={() => dialog.current?.close()}>×</button>
        </header>
        <input type="search" className="field w-full" aria-label="搜索领域" placeholder="搜索领域" value={query}
          onChange={e => setQuery(e.target.value)} />
        <div className="min-h-0 flex-1 space-y-5 overflow-y-auto overscroll-contain" key={query}>
          {filtered.map(({group, fields}) => <fieldset key={group}>
            <legend className="mb-1 text-sm font-medium text-slate-600">{group}</legend>
            {fields.map(([id, name]) => <label key={id} className="flex cursor-pointer items-center gap-3 rounded-lg px-1 py-2 hover:bg-slate-50">
              <input type="checkbox" className="size-4 shrink-0 accent-slate-950" checked={draft.includes(id)}
                onChange={e => setDraft(e.target.checked ? [...draft, id] : draft.filter(x => x !== id))} />
              {name}
            </label>)}
          </fieldset>)}
          {!filtered.length && <p>未找到匹配领域</p>}
        </div>
        <footer className="flex items-center justify-between">
          <button type="button" className="research-link" onClick={() => { setDraft([]); setQuery(""); }}>清空</button>
          <button type="button" className={primaryButton} onClick={() => { change(draft); dialog.current?.close(); }}>
            完成{draft.length ? " (" + draft.length + ")" : ""}
          </button>
        </footer>
      </div>
    </dialog>
  </>;
}
