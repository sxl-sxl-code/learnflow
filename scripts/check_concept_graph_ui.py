"""Read-only browser regression against a real LearnFlow account and Concept Graph API.

Run from repository root with the backend environment; credentials stay in memory.
Screenshots contain real concepts and are saved only under ignored data/graph-ui/.
No LLM, ingestion, database writes or fabricated graph responses are used.
"""
import argparse
import json
from pathlib import Path
import sys

import httpx
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from app.db.session import SessionLocal  # noqa: E402
from app.models import User  # noqa: E402
from app.security.auth import create_access_token  # noqa: E402


def circles(host):
    """Locate actual painted nodes, without exposing a test-only G6 global in production."""
    host.page.wait_for_timeout(100)  # G6 draw resolves before the canvas render frame.
    return host.evaluate("""host => {
      const pending = new Set();
      const width = host.clientWidth;
      const colors = new Set(['244,227,225', '243,236,217', '223,237,229']);
      for (const canvas of host.querySelectorAll('canvas')) {
        const ctx = canvas.getContext('2d'); if (!ctx) continue;
        const pixels = ctx.getImageData(0,0,canvas.width,canvas.height).data;
        for (let y=0; y<canvas.height; y++) for (let x=0; x<canvas.width; x++) {
          const i=(y*canvas.width+x)*4;
          if (pixels[i+3]===255 && colors.has(`${pixels[i]},${pixels[i+1]},${pixels[i+2]}`)) pending.add(y*width+x);
        }
      }
      const found=[];
      while (pending.size) {
        const start=pending.values().next().value; pending.delete(start);
        const stack=[start]; let count=0,minX=Infinity,maxX=-Infinity,minY=Infinity,maxY=-Infinity;
        while(stack.length) {
          const point=stack.pop(),x=point%width,y=Math.floor(point/width); count++;
          minX=Math.min(minX,x);maxX=Math.max(maxX,x);minY=Math.min(minY,y);maxY=Math.max(maxY,y);
          for (const next of [point-1,point+1,point-width,point+width]) if(pending.delete(next)) stack.push(next);
        }
        if(count>3) {
          // Labels can cut one painted node into two color regions at mobile scale.
          const nearby=found.find(c=>Math.hypot(c.x-(minX+maxX)/2,c.y-(minY+maxY)/2)<10);
          if(nearby) {
            nearby.minX=Math.min(nearby.minX,minX);nearby.maxX=Math.max(nearby.maxX,maxX);
            nearby.minY=Math.min(nearby.minY,minY);nearby.maxY=Math.max(nearby.maxY,maxY);
            nearby.x=(nearby.minX+nearby.maxX)/2;nearby.y=(nearby.minY+nearby.maxY)/2;
            nearby.r=Math.max(nearby.maxX-nearby.minX,nearby.maxY-nearby.minY)/2;
          } else found.push({x:(minX+maxX)/2,y:(minY+maxY)/2,r:Math.max(maxX-minX,maxY-minY)/2,minX,maxX,minY,maxY});
        }
      }
      return found.sort((a,b)=>a.y-b.y||a.x-b.x).map(({x,y,r})=>({x,y,r}));
    }""")


def assert_layout(actual, expected, allow_viewport=False):
    assert len(actual)==len(expected), (len(actual),len(expected))
    a = [(item['x'],item['y']) for item in actual]
    b = [(item['x'],item['y']) for item in expected]
    scale, tx, ty = 1, 0, 0
    if allow_viewport:
        ax,ay = (sum(point[i] for point in a)/len(a) for i in (0,1))
        bx,by = (sum(point[i] for point in b)/len(b) for i in (0,1))
        scale = sum((x-bx)*(u-ax)+(y-by)*(v-ay) for (u,v),(x,y) in zip(a,b))/sum((x-bx)**2+(y-by)**2 for x,y in b)
        tx,ty = ax-scale*bx,ay-scale*by
    assert all(abs(u-(scale*x+tx))<=1.5 and abs(v-(scale*y+ty))<=1.5 for (u,v),(x,y) in zip(a,b)), {'actual':actual,'expected':expected}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--user-id', required=True)
    parser.add_argument('--base', default='http://127.0.0.1:3001')
    parser.add_argument('--api', default='http://127.0.0.1:8011/api/v1')
    args = parser.parse_args()
    with SessionLocal() as db:
        user = db.get(User, args.user_id)
        if user is None or not user.is_active:
            raise SystemExit('An existing active test account is required')
        token, expiry = create_access_token(user)
        auth = dict(access_token=token, token_type='bearer', expires_in=expiry,
                    user_id=user.id, email=user.email, display_name=user.display_name)
    response = httpx.get(args.api+'/concept-graph', params={'user_id':args.user_id},
                         headers={'Authorization':'Bearer '+token})
    response.raise_for_status()
    data = response.json()
    assert data['nodes'], 'Use an account with real concepts for interaction checks'
    nodes = {node['id']:node for node in data['nodes']}
    checks, errors = [], []
    out = Path('data/graph-ui'); out.mkdir(parents=True, exist_ok=True)
    report = Path('reports/concept-graph'); report.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width':1440,'height':1100}, device_scale_factor=1)
        context.add_init_script('''
          window.graphObservers = 0;
          const Original = window.ResizeObserver;
          window.ResizeObserver = class extends Original {
            observe(el, options) { if (el.dataset.testid === 'g6-host') { this.graphHost = true; window.graphObservers++; } super.observe(el, options); }
            disconnect() { if (this.graphHost) { window.graphObservers--; this.graphHost = false; } super.disconnect(); }
          };
          const originalFetch = window.fetch;
          window.fetch = async (...args) => { if (String(args[0]).includes('/concept-graph')) await new Promise(resolve=>setTimeout(resolve, 700)); return originalFetch(...args); };
        ''')
        page = context.new_page()
        page.on('pageerror', lambda error: errors.append(str(error)+'\n'+error.stack))
        page.goto(args.base+'/concept-map')
        expect(page.get_by_text('登录后探索你的知识图谱')).to_be_visible()
        checks.append('SSR and unauthenticated account state')
        page.evaluate('(auth)=>localStorage.setItem("learnflow.auth",JSON.stringify(auth))', auth)
        page.reload()
        expect(page.get_by_text('正在读取你的知识关系…')).to_be_visible()
        ready = '[data-testid="concept-canvas"][data-ready="true"]'
        page.wait_for_selector(ready, timeout=45000)
        host, canvas = page.get_by_test_id('g6-host'), page.get_by_test_id('concept-canvas')
        expect(canvas).to_have_attribute('data-node-count', str(len(nodes)))
        expect(canvas).to_have_attribute('data-edge-count', str(len(data['edges'])))
        initial = circles(host)
        assert len(initial) == len(nodes), (len(initial), len(nodes))
        bounds = host.bounding_box()
        assert all(c['r']+12 < c['x'] < bounds['width']-c['r']-12 and c['r']+12 < c['y'] < bounds['height']-c['r']-12 for c in initial)
        assert all(((a['x']-b['x'])**2+(a['y']-b['y'])**2)**.5 > a['r']+b['r']+4 for i,a in enumerate(initial) for b in initial[i+1:])
        checks.append('real API data, all painted nodes distinct and inside desktop viewport')
        page.screenshot(path=str(out/'desktop.png'), full_page=True)
        first = initial[0]
        host.hover(position={'x':first['x'],'y':first['y']})
        expect(page.get_by_role('tooltip')).to_be_visible()
        assert '掌握度' in page.get_by_role('tooltip').inner_text()
        host.click(position={'x':first['x'],'y':first['y']})
        selected = canvas.get_attribute('data-selected-id')
        assert selected in nodes
        expect(page.get_by_test_id('selected-concept-name')).to_have_text(nodes[selected]['name'])
        neighbor_ids = {edge['target_concept_id'] if edge['source_concept_id']==selected else edge['source_concept_id'] for edge in data['edges'] if selected in (edge['source_concept_id'],edge['target_concept_id'])}
        assert len(circles(host)) == len(neighbor_ids-{selected})+1
        if nodes[selected]['source_evidence']:
            page.locator('details summary').first.click()
            expect(page.locator('blockquote').first).to_be_visible()
        page.screenshot(path=str(out/'selected.png'), full_page=True)
        checks.append('node tooltip, real detail/evidence and first-degree-only highlighting')
        host.click(position={'x':15,'y':15})
        expect(canvas).to_have_attribute('data-selected-id','')
        page.get_by_role('button',name='刷新图谱',exact=True).click()
        expect(page.get_by_role('button',name='刷新图谱',exact=True)).to_be_enabled()
        assert_layout(circles(host), initial, allow_viewport=True)
        checks.append('blank deselect; real refresh preserves coordinates')
        target = max(data['nodes'], key=lambda node:len(node['name']))
        search = page.get_by_role('combobox',name='搜索概念')
        search.fill(target['name']); search.press('Enter')
        expect(canvas).to_have_attribute('data-selected-id',target['id'])
        expect(page.get_by_test_id('selected-concept-name')).to_have_text(target['name'])
        page.get_by_role('button',name='复位',exact=True).click()
        expect(canvas).to_have_attribute('data-selected-id','')
        assert_layout(circles(host), initial, allow_viewport=True)
        initial = circles(host)
        checks.append('full-name search focuses actual node; reset restores initial positions')
        weak = page.get_by_role('button',name='仅看薄弱',exact=False)
        weak.click(); expect(weak).to_have_attribute('aria-pressed','true')
        expect(canvas).to_have_attribute('data-node-count',str(sum(bool(node['weakness']) for node in data['nodes'])))
        weak.click(); expect(weak).to_have_attribute('aria-pressed','false')
        assert_layout(circles(host), initial, allow_viewport=True)
        checks.append('weak filter uses backend weakness and restores cached coordinates')
        # Drag a real circle slightly; a refresh must preserve the user position.
        first = initial[0]; box = host.bounding_box()
        page.mouse.move(box['x']+first['x'], box['y']+first['y'])
        page.mouse.down(); page.mouse.move(box['x']+first['x']+28,box['y']+first['y']+16,steps=10); page.mouse.up()
        host.click(position={'x':15,'y':15})
        dragged = circles(host)
        assert dragged != initial
        page.get_by_role('button',name='刷新图谱',exact=True).click()
        expect(page.get_by_role('button',name='刷新图谱',exact=True)).to_be_enabled()
        assert_layout(circles(host), dragged)
        page.get_by_role('button',name='复位',exact=True).click()
        assert_layout(circles(host), initial, allow_viewport=True)
        initial = circles(host)
        checks.append('node drag persists through API refresh; reset restores baseline')
        zoom_before = page.get_by_label('缩放比例').inner_text()
        host.hover(position={'x':bounds['width']/2,'y':bounds['height']/2})
        page.mouse.wheel(0,-150)
        expect(page.get_by_label('缩放比例')).not_to_have_text(zoom_before)
        page.get_by_role('button',name='自动适应画布',exact=True).click()
        assert_layout(circles(host), initial, allow_viewport=True)
        box=host.bounding_box()
        page.mouse.move(box['x']+18,box['y']+18);page.mouse.down();page.mouse.move(box['x']+48,box['y']+43,steps=8);page.mouse.up()
        assert circles(host) != initial
        page.get_by_role('button',name='自动适应画布',exact=True).click()
        assert_layout(circles(host), initial, allow_viewport=True)
        checks.append('wheel zoom, canvas pan and fit-to-view')
        def fail(route): route.abort('failed')
        page.route('**/api/v1/concept-graph?*',fail)
        page.get_by_role('button',name='刷新图谱',exact=True).click()
        expect(page.get_by_role('alert').filter(has_text='刷新失败')).to_be_visible()
        assert_layout(circles(host), initial, allow_viewport=True)
        page.unroute('**/api/v1/concept-graph?*',fail)
        page.get_by_role('button',name='刷新图谱',exact=True).click()
        expect(page.get_by_role('button',name='刷新图谱',exact=True)).to_be_enabled()
        expect(page.get_by_role('alert').filter(has_text='刷新失败')).to_have_count(0)
        checks.append('network error retains current graph; retry fetches real backend')
        page.route('**/api/v1/concept-graph?*',fail)
        page.reload()
        expect(page.get_by_text('暂时无法加载图谱')).to_be_visible()
        page.unroute('**/api/v1/concept-graph?*',fail)
        page.get_by_role('button',name='重新加载',exact=True).click()
        page.wait_for_selector(ready,timeout=45000)
        checks.append('initial network error screen recovers through real API retry')
        page.set_viewport_size({'width':390,'height':844})
        page.wait_for_timeout(300)
        expect(page.get_by_test_id('g6-host')).to_be_visible()
        page.screenshot(path=str(out/'mobile.png'),full_page=True)
        mobile = circles(host); assert len(mobile)==len(nodes), {'painted':len(mobile),'expected':len(nodes)}
        mobile_box = host.bounding_box()
        assert all(c['r'] < c['x'] < mobile_box['width']-c['r'] and c['r'] < c['y'] < mobile_box['height']-c['r'] for c in mobile)
        assert abs((min(c['y'] for c in mobile)+max(c['y'] for c in mobile))/2-mobile_box['height']/2)<mobile_box['height']*.12
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        page.screenshot(path=str(out/'mobile.png'),full_page=True)
        checks.append('ResizeObserver fits mobile viewport without page overflow')
        page.set_viewport_size({'width':1440,'height':1100})
        page.wait_for_timeout(150)
        for _ in range(3):
            page.get_by_role('link',name='Chat',exact=False).first.click()
            expect(host).to_have_count(0)
            assert page.evaluate('window.graphObservers') == 0
            page.get_by_role('link',name='Concept Map',exact=False).first.click()
            page.wait_for_selector(ready,timeout=45000)
            expect(host).to_have_count(1)
            assert page.evaluate('window.graphObservers') == 1
        checks.append('three client route cycles release graph container and resize observer')
        assert not errors, errors
        checks.append('no JavaScript exceptions during initialization/interactions/route cleanup')
        browser.close()
    result={'data_source':'live FastAPI /concept-graph with existing PostgreSQL account',
            'nodes':len(nodes),'edges':len(data['edges']),'frontend':args.base,'api':args.api,'checks':checks,'browser_errors':errors,
            'screenshots':'ignored data/graph-ui (contains private concept names)'}
    (report/'browser.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__': main()
