// Structural unit cases only. Production visualization always reads the existing FastAPI endpoint.
const assert = require('node:assert/strict');
const { test, after } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const ts = require('typescript');
const { createRequire } = require('node:module');
const temporary = fs.mkdtempSync(path.join(os.tmpdir(), 'learnflow-graph-tests-'));
for (const file of ['adapter', 'layout', 'controller']) {
  const source = fs.readFileSync(path.join(__dirname, '../lib/concept-graph', file + '.ts'), 'utf8');
  fs.writeFileSync(path.join(temporary, file + '.js'), ts.transpileModule(source, { compilerOptions: {
    target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS,
  } }).outputText);
}
after(() => fs.rmSync(temporary, { recursive: true, force: true }));
const load = createRequire(path.join(temporary, 'tests.js'));
const { adaptGraph, collectEvidence, componentAnchors, filterGraph, indexGraph, masteryLevel, nodeSize, selectionStates, shortName, topologyKey } = load('./adapter');
const { forceLayout } = load('./layout');
const { ConceptGraphController } = load('./controller');
const source = { content_unit_id: 'unit-a', resource_id: 'resource-a', resource_title: 'Unit evidence', snippet: 'Actual payload location is preserved.' };
const node = (id, score = .2, weakness = true) => ({ id, name: id, description: '', mastery_score: score, weakness,
  confidence: .6, weakness_reasons: [], prerequisites: [], prerequisite_for: [], related_concepts: [], source_evidence: [source] });
const edge = (id, from, to, type = 'related_to') => ({ id, source_concept_id: from, target_concept_id: to, relation_type: type, confidence: .8, evidence: source });
const graphData = () => ({ nodes: [node('a'), node('b', .6, false), node('c', .9, false), node('isolated', .8, true)],
  edges: [edge('one', 'a', 'b', 'prerequisite_of'), edge('two', 'b', 'c')] });

test('mastery color boundaries retain the existing 0.4 / 0.7 rules', () => {
  assert.equal(masteryLevel(.399).label, '薄弱');
  assert.equal(masteryLevel(.4).label, '学习中');
  assert.equal(masteryLevel(.699).label, '学习中');
  assert.equal(masteryLevel(.7).label, '较熟练');
});

test('adaptation preserves IDs, dependency direction, labels and source payload without mutation', () => {
  const graph = graphData(), before = structuredClone(graph);
  const { data } = adaptGraph(graph, new Map(), 800, 620);
  assert.deepEqual(data.nodes.map((n) => n.id), graph.nodes.map((n) => n.id));
  assert.equal(data.edges[0].id, 'edge:one');
  assert.equal(data.edges[0].source, 'a'); assert.equal(data.edges[0].target, 'b');
  assert.equal(data.edges[0].style.endArrow, true); assert.equal(data.edges[1].style.endArrow, false);
  assert.equal(data.edges[0].style.labelText, '前置于');
  assert.deepEqual(graph, before);
});

test('weak filtering uses backend weakness, including a high-score node with a weak prerequisite', () => {
  const visible = filterGraph(graphData(), true);
  assert.deepEqual(visible.nodes.map((n) => n.id), ['a', 'isolated']);
  assert.equal(visible.edges.length, 0);
});

test('new directed relation types retain direction; weak evidence has distinct styling', () => {
  const graph = { nodes: [node('a'), node('b')], edges: [
    { ...edge('kind', 'a', 'b', 'is_a'), reliability_score: .7 },
    { ...edge('application', 'b', 'a', 'applies_to'), reliability_score: .25 },
  ] };
  const { data } = adaptGraph(graph, new Map(), 800, 620);
  assert.equal(data.edges[0].style.endArrow, true);
  assert.equal(data.edges[0].style.labelText, '是一种');
  assert.equal(data.edges[1].source, 'b');
  assert.equal(data.edges[1].style.labelText, '应用于');
  assert.equal(data.edges[1].style.opacity, .5);
});

test('all relation sources are available and raw quotes replace generic snippets', () => {
  const graph = graphData();
  graph.edges[0].evidence_items = [
    { ...source, evidence_text: 'Literal first source quote.' },
    { ...source, content_unit_id: 'unit-b', resource_id: 'resource-b', evidence_text: 'Independent second source quote.' },
  ];
  const evidence = collectEvidence(graph.nodes[0], graph.edges);
  assert.equal(evidence.length, 2);
  assert.equal(evidence.find((s) => s.content_unit_id === 'unit-b').snippet, 'Independent second source quote.');
  assert.equal(evidence.find((s) => s.content_unit_id === 'unit-a').snippet, 'Literal first source quote.');
});

test('dangling relations never enter G6 data and are not fabricated into neighbors', () => {
  const graph = graphData(); graph.edges.push(edge('missing', 'a', 'not-returned'));
  const result = adaptGraph(graph, new Map(), 800, 620);
  assert.equal(result.data.edges.length, 2);
  assert.deepEqual([...result.index.neighbors.get('a')], ['b']);
});

test('connected components and isolated nodes get finite, deterministic anchors', () => {
  const graph = graphData(), before = indexGraph(graph);
  assert.equal(before.components.length, 2); assert.equal(before.isolated, 1);
  const anchors = componentAnchors(before.components, 800, 620);
  assert.notDeepEqual(anchors.get('a'), anchors.get('isolated'));
  const first = adaptGraph(graph, new Map(), 800, 620).data;
  graph.nodes.reverse(); graph.edges.reverse();
  const second = adaptGraph(graph, new Map(), 800, 620).data;
  for (const n of first.nodes) {
    const other = second.nodes.find((candidate) => candidate.id === n.id);
    assert.equal(n.style.x, other.style.x); assert.equal(n.style.y, other.style.y);
    assert.ok(Number.isFinite(n.style.x) && Number.isFinite(n.style.y));
  }
});

test('empty and singleton graphs work; cached positions survive adaptation exactly', () => {
  assert.deepEqual(adaptGraph({ nodes: [], edges: [] }, new Map(), 400, 400).data, { nodes: [], edges: [] });
  const cached = new Map([['a', { x: 123, y: 456 }]]);
  const singleton = adaptGraph({ nodes: [node('a')], edges: [] }, cached, 400, 400).data.nodes[0];
  assert.equal(singleton.style.x, 123); assert.equal(singleton.style.y, 456);
});

test('node diameters stay bounded and concept labels use a short Unicode-aware display name', () => {
  assert.equal(nodeSize(0), 30); assert.equal(nodeSize(10000), 46);
  assert.ok(nodeSize(3) > nodeSize(1));
  assert.equal(shortName('CPU'), 'CPU');
  assert.ok(shortName('递归函数的定义与子问题分解').endsWith('…'));
  assert.ok([...shortName('abcdefghijklmnopqrst')].length <= 19);
});

test('selection highlights exactly first-degree neighbors and incident edges; clearing resets all', () => {
  const graph = graphData(), states = selectionStates(graph, 'a');
  assert.deepEqual(states.a, ['selected']); assert.deepEqual(states.b, []);
  assert.deepEqual(states.c, ['dimmed']); assert.deepEqual(states.isolated, ['dimmed']);
  assert.deepEqual(states['edge:one'], ['active']); assert.deepEqual(states['edge:two'], ['dimmed']);
  assert.ok(Object.values(selectionStates(graph, null)).every((state) => !state.length));
  assert.deepEqual(selectionStates(graph, null, 'edge:two')['edge:two'], ['active']);
});

test('material evidence is deduplicated by real ContentUnit IDs', () => {
  const graph = graphData();
  assert.equal(collectEvidence(graph.nodes[0], graph.edges).length, 1);
  assert.equal(collectEvidence(graph.nodes[0], graph.edges)[0].content_unit_id, 'unit-a');
});

test('topology fingerprints ignore input order and mastery-only changes', () => {
  const a = graphData(), b = structuredClone(a);
  b.nodes.reverse(); b.edges.reverse(); b.nodes[0].mastery_score = .71;
  assert.equal(topologyKey(a), topologyKey(b));
  b.edges.push(edge('new', 'a', 'c')); assert.notEqual(topologyKey(a), topologyKey(b));
});

test('default layout really enables collision, repulsion, link length and component anchoring', () => {
  const options = forceLayout({ graph: graphData(), width: 800, height: 620 });
  assert.equal(options.type, 'd3-force'); assert.equal(options.preventOverlap, true);
  assert.ok(options.manyBody.strength < 0 && options.link.distance >= 100 && options.collide.radius >= 50);
  assert.notEqual(options.x.x({ id: 'a' }), options.x.x({ id: 'isolated' }));
});

class GraphPort {
  destroyed = false; renders = 0; draws = 0; calls = []; data = { nodes: [], edges: [] };
  getSize() { return [800, 620]; }
  getNodeData() { return this.data.nodes; }
  getZoom() { return 1; }
  setData(data) { assert.equal(this.destroyed, false); this.data = structuredClone(data); this.calls.push('setData'); }
  setLayout() { this.calls.push('layout'); }
  async render() { this.renders++; if (this.renderGate) await this.renderGate; }
  async draw() { this.draws++; this.calls.push('draw'); }
  async setElementState(states) { this.states = states; this.calls.push('states'); }
  async fitView() { this.calls.push('fit'); }
  async fitCenter() { this.calls.push('center'); }
  async focusElement(id) { this.calls.push('focus:' + id); }
  async zoomTo(value) { this.calls.push('zoom:' + value); }
  resize() { this.calls.push('resize'); }
  stopLayout() { this.calls.push('stop'); }
  destroy() { this.destroyed = true; this.calls.push('destroy'); }
}

test('refresh, weak filter and empty filter restore preserve dragged positions without restarting force', async () => {
  const port = new GraphPort(), controller = new ConceptGraphController(port, (e) => { throw e; });
  const graph = graphData(); await controller.update(graph);
  port.data.nodes[0].style.x = 432;
  const changed = structuredClone(graph); changed.nodes[0].mastery_score = .6;
  await controller.update(changed);
  assert.equal(port.renders, 1); assert.equal(port.data.nodes[0].style.x, 432);
  await controller.update(filterGraph(changed, true));
  await controller.update({ nodes: [], edges: [] });
  await controller.update(changed);
  assert.equal(port.renders, 1); assert.equal(port.data.nodes[0].style.x, 432);
  controller.dispose();
});

test('new relationships reflow from cached positions while reset restores the baseline', async () => {
  const port = new GraphPort(), controller = new ConceptGraphController(port, (e) => { throw e; });
  const graph = graphData(); await controller.update(graph);
  const original = port.data.nodes[0].style.x;
  port.data.nodes[0].style.x = 999;
  await controller.reset(); assert.equal(port.data.nodes[0].style.x, original);
  graph.edges.push(edge('added', 'a', 'c'));
  await controller.update(graph); assert.equal(port.renders, 2);
  await controller.focus('a'); await controller.fit(); await controller.resize(900, 620);
  assert.ok(port.calls.includes('focus:a') && port.calls.includes('resize'));
  controller.dispose();
});

test('destroy during in-flight rendering cancels pending work and releases the graph exactly once', async () => {
  const port = new GraphPort(), errors = [];
  let release;
  port.renderGate = new Promise((resolve) => { release = resolve; });
  const controller = new ConceptGraphController(port, (e) => errors.push(e));
  const rendering = controller.update(graphData());
  await new Promise((resolve) => setImmediate(resolve));
  const pendingResize = controller.resize(500, 400);
  controller.dispose(); controller.dispose(); release();
  await rendering; await pendingResize;
  assert.equal(port.calls.filter((c) => c === 'destroy').length, 1);
  assert.equal(port.calls.includes('resize'), false);
  assert.equal(port.calls.includes('fit'), false);
  assert.equal(errors.length, 0);
});

test('immediate unmount before G6 runtime preparation destroys safely without calling stopLayout', async () => {
  const port = new GraphPort(), errors = [];
  port.stopLayout = () => { throw new Error('Runtime not prepared'); };
  const controller = new ConceptGraphController(port, (e) => errors.push(e));
  const queued = controller.update(graphData());
  controller.dispose();
  await queued;
  assert.equal(port.renders, 0);
  assert.deepEqual(port.calls, ['destroy']);
  assert.deepEqual(errors, []);
});
