import type { Graph } from "@antv/g6";
import type { ConceptGraph } from "@/lib/types";
import { adaptGraph, selectionStates, topologyKey } from "./adapter";
import type { Positions } from "./adapter";
import { forceLayout } from "./layout";
import type { ConceptLayoutFactory } from "./layout";

/** Serialize async G6 mutations; invalidation prevents work continuing after React unmount. */
export class ConceptGraphController {
  private queue = Promise.resolve();
  private disposed = false;
  private rendered = false;
  private source: ConceptGraph = { nodes: [], edges: [] };
  private topology = "";
  private knownEdges = new Set<string>();
  private positions: Positions = new Map();
  private baseline: Positions = new Map();
  private selectedId: string | null = null;
  private hoveredEdge: string | null = null;
  private layoutFactory: ConceptLayoutFactory;

  constructor(readonly graph: Graph, private reportError: (error: unknown) => void, layoutFactory = forceLayout) {
    this.layoutFactory = layoutFactory;
  }

  private alive() { return !this.disposed && !this.graph.destroyed; }

  private enqueue(task: () => Promise<void>) {
    this.queue = this.queue.then(async () => { if (this.alive()) await task(); }).catch((error) => {
      if (this.alive()) this.reportError(error);
    });
    return this.queue;
  }

  private remember() {
    if (!this.rendered || !this.alive()) return;
    for (const node of this.graph.getNodeData()) {
      const x = node.style?.x, y = node.style?.y;
      if (typeof x === "number" && typeof y === "number" && Number.isFinite(x) && Number.isFinite(y)) this.positions.set(node.id, { x, y });
    }
  }

  private async highlight() {
    if (this.alive() && this.rendered) await this.graph.setElementState(selectionStates(this.source, this.selectedId, this.hoveredEdge), false);
  }

  private async fitViewport() {
    await this.graph.fitView({ when: "always" }, false);
    // Center after scaling as well: relative fit transforms can drift when the container shrinks.
    if (this.alive()) await this.graph.fitCenter(false);
  }

  update(source: ConceptGraph) {
    return this.enqueue(async () => {
      this.remember();
      const key = topologyKey(source);
      const changed = key !== this.topology;
      const hasNewNodes = source.nodes.some((node) => !this.positions.has(node.id));
      const first = !this.rendered;
      const hasNewEdges = source.edges.some((edge) => !this.knownEdges.has(edge.id));
      const needsLayout = first || (changed && (hasNewNodes || hasNewEdges));
      this.source = source;
      const [width, height] = this.graph.getSize();
      const { data } = adaptGraph(source, this.positions, width, height);
      this.graph.setData(data);
      if (needsLayout) {
        this.graph.setLayout(this.layoutFactory({ graph: source, width, height }));
        await this.graph.render();
      } else {
        // Mastery refreshes and filtering reuse coordinates instead of reheating the entire layout.
        await this.graph.draw();
      }
      if (!this.alive()) return;
      this.rendered = true;
      this.topology = key;
      for (const edge of source.edges) this.knownEdges.add(edge.id);
      this.remember();
      if (needsLayout) this.baseline = new Map([...this.positions].map(([id, position]) => [id, { ...position }]));
      await this.highlight();
      if (this.alive() && source.nodes.length && (first || changed)) await this.fitViewport();
    });
  }

  select(id: string | null) {
    this.selectedId = id;
    return this.enqueue(() => this.highlight());
  }

  hoverEdge(id: string | null) {
    this.hoveredEdge = id;
    return this.enqueue(() => this.highlight());
  }

  fit() {
    return this.enqueue(async () => { if (this.rendered && this.source.nodes.length) await this.fitViewport(); });
  }

  focus(id: string) {
    return this.enqueue(async () => {
      if (this.rendered && this.source.nodes.some((node) => node.id === id)) await this.graph.focusElement(id, false);
    });
  }

  zoom(factor: number) {
    return this.enqueue(async () => { if (this.rendered) await this.graph.zoomTo(Math.max(0.15, Math.min(3, this.graph.getZoom() * factor)), false); });
  }

  resize(width: number, height: number) {
    return this.enqueue(async () => {
      this.graph.resize(width, height);
      if (this.rendered && this.source.nodes.length) await this.fitViewport();
    });
  }

  reset() {
    return this.enqueue(async () => {
      if (!this.rendered) return;
      this.selectedId = null;
      this.hoveredEdge = null;
      this.positions = new Map([...this.baseline].map(([id, position]) => [id, { ...position }]));
      const [width, height] = this.graph.getSize();
      this.graph.setData(adaptGraph(this.source, this.positions, width, height).data);
      await this.graph.draw();
      if (!this.alive()) return;
      await this.highlight();
      if (this.alive() && this.source.nodes.length) await this.fitViewport();
    });
  }

  dispose() {
    this.disposed = true;
    this.positions.clear();
    this.baseline.clear();
    this.knownEdges.clear();
    if (!this.graph.destroyed) {
      // G6.destroy also stops its layout and is safe before the async runtime is prepared.
      this.graph.destroy();
    }
  }
}
