import { locationLabel, type Analysis, type Passage } from "./research";

export type Citation = {
  number: number;
  label: string;
  passages: Passage[];
};

export function citations(report: Analysis) {
  const groups = new Map<string, Citation>();
  const articles = new Map<string, { title: string; citations: Citation[] }>();
  const paragraphs = report.paragraphs.map(paragraph => {
    const refs = new Set<Citation>();
    for (const n of paragraph.sources) {
      const p = report.evidence[n - 1];
      const label = p.section?.split(" > ").join(" › ") || locationLabel(p);
      const key = JSON.stringify([p.resource_id, p.section_id || label]);
      let group = groups.get(key);
      if (!group) {
        group = { number: groups.size + 1, label, passages: [] };
        groups.set(key, group);
        if (!articles.has(p.resource_id)) articles.set(p.resource_id, { title: p.title, citations: [] });
        articles.get(p.resource_id)!.citations.push(group);
      }
      if (!group.passages.includes(p)) group.passages.push(p);
      refs.add(group);
    }
    return { text: paragraph.text, refs: [...refs] };
  });
  return { paragraphs, articles: [...articles.values()] };
}
