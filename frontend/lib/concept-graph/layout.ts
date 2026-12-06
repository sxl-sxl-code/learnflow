import type { LayoutOptions } from "@antv/g6";
import type { ConceptGraph } from "@/lib/types";
import { componentAnchors, indexGraph, nodeSize } from "./adapter";

export type LayoutContext = { graph: ConceptGraph; width: number; height: number };
/** New clustering/Dagre presets can implement this contract without touching API data or the canvas lifecycle. */
export type ConceptLayoutFactory = (context: LayoutContext) => LayoutOptions;

export const forceLayout: ConceptLayoutFactory = ({ graph, width, height }) => {
  const index = indexGraph(graph);
  const anchors = componentAnchors(index.components, width, height);
  return {
    type: "d3-force", animation: false, iterations: 260,
    centerX: width / 2, centerY: height / 2, centerStrength: 0.15,
    preventOverlap: true,
    nodeSize: (node: { id: string | number }) => nodeSize(index.neighbors.get(String(node.id))?.size ?? 0),
    nodeSpacing: 48,
    manyBody: { strength: -160, distanceMin: 24, distanceMax: 460 },
    link: { distance: 150, strength: 0.22, iterations: 2 },
    // Account for labels as well as circular key shapes, not just the painted node diameter.
    collide: { radius: 55, strength: 1, iterations: 4 },
    x: { x: (node: { id: string | number }) => anchors.get(String(node.id))?.x ?? width / 2, strength: 0.055 },
    y: { y: (node: { id: string | number }) => anchors.get(String(node.id))?.y ?? height / 2, strength: 0.055 },
    alphaDecay: 0.04, velocityDecay: 0.45,
  };
};
