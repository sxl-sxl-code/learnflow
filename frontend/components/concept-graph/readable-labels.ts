import { BaseBehavior, ExtensionCategory, GraphEvent, register } from "@antv/g6";
import type { BaseBehaviorOptions, RuntimeContext } from "@antv/g6";

/** Keep labels readable using absolute zoom, including relative fit/resize transforms. */
class ReadableLabels extends BaseBehavior {
  constructor(context: RuntimeContext, options: BaseBehaviorOptions) {
    super(context, options);
    context.graph.on(GraphEvent.AFTER_DRAW, this.updateLabels);
    context.graph.on(GraphEvent.AFTER_TRANSFORM, this.updateLabels);
  }

  private updateLabels = () => {
    if (this.destroyed) return;
    const { graph, element } = this.context;
    if (graph.destroyed || !element) return;
    const zoom = graph.getZoom();
    if (!Number.isFinite(zoom) || zoom <= 0) return;
    for (const datum of [...graph.getNodeData(), ...graph.getEdgeData()]) {
      if (datum.id) element.getElement(datum.id)?.getShape("label")?.setLocalScale(1 / zoom);
    }
  };

  destroy() {
    this.context.graph.off(GraphEvent.AFTER_DRAW, this.updateLabels);
    this.context.graph.off(GraphEvent.AFTER_TRANSFORM, this.updateLabels);
    super.destroy();
  }
}

register(ExtensionCategory.BEHAVIOR, "learnflow-readable-labels", ReadableLabels);
