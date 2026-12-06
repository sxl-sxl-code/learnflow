import type { GraphData } from "@antv/g6";
import type { ConceptGraph, ConceptGraphEdge, ConceptGraphNode, ConceptRelationType } from "@/lib/types";

export type Position = { x: number; y: number };
export type Positions = Map<string, Position>;
export const relationLabels: Record<ConceptRelationType, string> = {
  prerequisite_of: "前置于", part_of: "组成部分", is_a: "是一种", applies_to: "应用于", related_to: "相关", similar_to: "相似",
};
export const masteryLevels = [
  { label: "薄弱", fill: "#f4e3e1", stroke: "#d4aaa6", text: "#9a605b" },
  { label: "学习中", fill: "#f3ecd9", stroke: "#d6c491", text: "#90763b" },
  { label: "较熟练", fill: "#dfede5", stroke: "#9fbfaa", text: "#4d7a60" },
] as const;

export function masteryLevel(score: number) {
  return masteryLevels[score < 0.4 ? 0 : score < 0.7 ? 1 : 2];
}

export function shortName(name: string, maxWidth = 18) {
  let width = 0;
  let result = "";
  for (const letter of name) {
    width += /[^\x00-\xff]/.test(letter) ? 2 : 1;
    if (width > maxWidth) return result + "…";
    result += letter;
  }
  return result;
}

export function filterGraph(graph: ConceptGraph, weakOnly: boolean): ConceptGraph {
  const nodes = weakOnly ? graph.nodes.filter((node) => node.weakness) : graph.nodes;
  const ids = new Set(nodes.map((node) => node.id));
  return { nodes, edges: graph.edges.filter((edge) => ids.has(edge.source_concept_id) && ids.has(edge.target_concept_id)) };
}

export function indexGraph(graph: ConceptGraph) {
  const nodes = new Map(graph.nodes.map((node) => [node.id, node]));
  const neighbors = new Map(graph.nodes.map((node) => [node.id, new Set<string>()]));
  const edges = graph.edges.filter((edge) => nodes.has(edge.source_concept_id) && nodes.has(edge.target_concept_id));
  for (const edge of edges) {
    neighbors.get(edge.source_concept_id)!.add(edge.target_concept_id);
    neighbors.get(edge.target_concept_id)!.add(edge.source_concept_id);
  }
  const components: string[][] = [];
  const visited = new Set<string>();
  for (const id of [...nodes.keys()].sort()) {
    if (visited.has(id)) continue;
    const group = [id];
    visited.add(id);
    for (let cursor = 0; cursor < group.length; cursor++) {
      for (const neighbor of [...neighbors.get(group[cursor])!].sort()) {
        if (!visited.has(neighbor)) { visited.add(neighbor); group.push(neighbor); }
      }
    }
    components.push(group.sort());
  }
  components.sort((a, b) => b.length - a.length || a[0].localeCompare(b[0]));
  return { nodes, edges, neighbors, components, isolated: [...neighbors.values()].filter((n) => !n.size).length };
}

export function nodeSize(degree: number) {
  return Math.min(46, 30 + Math.sqrt(Math.max(0, degree)) * 4);
}

/** Shelf-pack component centers, including isolated nodes. These are force anchors, not final coordinates. */
export function componentAnchors(components: string[][], width: number, height: number) {
  const boxes = components.map((ids) => ({ ids, size: Math.max(112, Math.sqrt(ids.length) * 120) }));
  const shelfWidth = Math.max(240, ...boxes.map((b) => b.size), Math.sqrt(boxes.reduce((area, box) => area + (box.size + 32) ** 2, 0)) * 1.15);
  let x = 0, y = 0, rowHeight = 0, usedWidth = 0;
  const anchors = new Map<string, Position>();
  for (const box of boxes) {
    if (x && x + box.size > shelfWidth) { x = 0; y += rowHeight + 32; rowHeight = 0; }
    for (const id of box.ids) anchors.set(id, { x: x + box.size / 2, y: y + box.size / 2 });
    usedWidth = Math.max(usedWidth, x + box.size);
    rowHeight = Math.max(rowHeight, box.size);
    x += box.size + 32;
  }
  const usedHeight = y + rowHeight;
  for (const anchor of anchors.values()) { anchor.x += (width - usedWidth) / 2; anchor.y += (height - usedHeight) / 2; }
  return anchors;
}

export function adaptGraph(graph: ConceptGraph, positions: Positions, width: number, height: number) {
  const index = indexGraph(graph);
  const anchors = componentAnchors(index.components, width, height);
  const componentIds = new Map<string, string>();
  const seeds = new Map<string, Position>();
  for (const group of index.components) {
    group.forEach((id, i) => {
      const anchor = anchors.get(id)!;
      const angle = i * 2.399963229728653;
      const radius = group.length === 1 ? 0 : Math.sqrt(i + 1) * 42;
      componentIds.set(id, group[0]);
      seeds.set(id, positions.get(id) ?? { x: anchor.x + Math.cos(angle) * radius, y: anchor.y + Math.sin(angle) * radius });
    });
  }
  const data: GraphData = {
    nodes: graph.nodes.map((node) => {
      const level = masteryLevel(node.mastery_score);
      return {
        id: node.id,
        data: { conceptId: node.id, name: node.name, mastery: node.mastery_score, weakness: node.weakness,
          degree: index.neighbors.get(node.id)!.size, componentId: componentIds.get(node.id) },
        style: { ...seeds.get(node.id)!, size: nodeSize(index.neighbors.get(node.id)!.size),
          fill: level.fill, stroke: level.stroke, labelText: shortName(node.name) },
      };
    }),
    edges: index.edges.map((edge) => ({
      id: `edge:${edge.id}`, source: edge.source_concept_id, target: edge.target_concept_id,
      data: { relationId: edge.id, relationType: edge.relation_type, confidence: edge.confidence },
      style: { stroke: edge.relation_type === "prerequisite_of" ? "#8596b2" : edge.relation_type === "part_of" ? "#a8b5c4" : "#c6ced8",
        lineWidth: edge.relation_type === "prerequisite_of" ? 1.35 : 1,
        lineDash: edge.relation_type === "related_to" || edge.relation_type === "similar_to" ? [4, 5] : undefined,
        opacity: edge.reliability_score !== undefined && edge.reliability_score < 0.5 ? 0.5 : 1,
        endArrow: !["related_to", "similar_to"].includes(edge.relation_type),
        endArrowSize: 5, labelText: relationLabels[edge.relation_type] },
    })),
  };
  return { data, index, anchors };
}

export function topologyKey(graph: ConceptGraph) {
  return JSON.stringify([graph.nodes.map((n) => n.id).sort(), graph.edges.map((e) => [e.id, e.source_concept_id, e.target_concept_id]).sort()]);
}

export function selectionStates(graph: ConceptGraph, selectedId: string | null, hoveredEdge: string | null = null) {
  const { nodes, edges, neighbors } = indexGraph(graph);
  const selected = selectedId && nodes.has(selectedId) ? selectedId : null;
  const active = selected ? new Set([selected, ...neighbors.get(selected)!]) : null;
  const states: Record<string, string[]> = {};
  for (const node of nodes.values()) states[node.id] = node.id === selected ? ["selected"] : active && !active.has(node.id) ? ["dimmed"] : [];
  for (const edge of edges) {
    const id = `edge:${edge.id}`;
    const incident = selected && (edge.source_concept_id === selected || edge.target_concept_id === selected);
    states[id] = incident ? ["active"] : active ? ["dimmed"] : [];
    if (id === hoveredEdge) states[id] = ["active"];
  }
  return states;
}

export function collectEvidence(node: ConceptGraphNode, edges: ConceptGraphEdge[]) {
  const unique = new Map(node.source_evidence.map((source) => [source.content_unit_id, source]));
  for (const edge of edges) {
    if (edge.source_concept_id === node.id || edge.target_concept_id === node.id) {
      for (const source of edge.evidence_items?.length ? edge.evidence_items : [edge.evidence]) {
        unique.set(source.content_unit_id, { ...source, snippet: "evidence_text" in source ? String(source.evidence_text) : source.snippet });
      }
    }
  }
  return [...unique.values()];
}
