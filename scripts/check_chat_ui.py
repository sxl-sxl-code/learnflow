"""Browser checks for Chat using synthetic API responses; never calls a real model."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect

BASE = os.environ.get('LEARNFLOW_CHAT_PREVIEW', 'http://127.0.0.1:3001')
OUT = Path('reports/chat-ui')
OWNER = '11111111-1111-4111-8111-111111111111'
RESOURCE = '22222222-2222-4222-8222-222222222222'
AUTH = {'access_token':'browser-fixture-token','token_type':'bearer','expires_in':3600,
        'user_id':OWNER,'email':'fixture@example.test','display_name':'Browser fixture'}
EVIDENCE = 'mcp:zotero:fixture-source'


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    checks, requests, browser_errors = [], [], []
    attempts = {}
    def route_api(route):
        request = route.request
        headers = {'Access-Control-Allow-Origin': BASE, 'Access-Control-Allow-Headers':'*',
                   'Access-Control-Allow-Methods':'GET,POST,OPTIONS'}
        if request.method == 'OPTIONS':
            route.fulfill(status=204,headers=headers);return
        path = urlsplit(request.url).path
        if path.endswith('/auth/login'):
            route.fulfill(json=AUTH,headers=headers);return
        if path.endswith('/resources'):
            route.fulfill(json=[{'id':RESOURCE,'user_id':OWNER,'title':'多模态联邦学习笔记',
                'source_type':'markdown','ingestion_status':'completed','metadata':{},'source_url':None,'canonical_url':None,
                'ingestion_attempts':0,'last_ingestion_error':None}],headers=headers);return
        if path.endswith('/agent/runs'):
            body = request.post_data_json
            key = request.headers['idempotency-key']
            requests.append({'body':body,'key':key,'authorization':request.headers.get('authorization')})
            attempts[key] = attempts.get(key,0)+1
            if '模拟断连' in body['task'] and attempts[key] == 1:
                route.abort('failed');return
            if '模拟过期' in body['task'] and attempts[key] == 1:
                route.fulfill(status=401,json={'detail':'expired token'},headers=headers);return
            if '模拟停机' in body['task']:
                route.fulfill(status=503,json={'detail':'agent_disabled'},headers=headers);return
            if '模拟预算' in body['task']:
                route.fulfill(json={'run_id':'run-budget','trace_id':'trace','status':'stopped','final':None,
                    'termination_reason':'budget_exceeded','evidence':[],'tool_results':[],'telemetry':{'tool_calls':0}},headers=headers);return
            if '模拟空结果' in body['task']:
                answer={'answer':'没有找到匹配的文献，当前证据不足。','citations':[],'insufficient_evidence':True}
            else:
                answer={'answer':'## 论文概览\n\n这篇论文研究**多模态联邦学习**。\n\n- 自适应平衡不同模态\n- 缓解单一模态主导\n\n依据来自实际工具返回的摘要。\n\n```python\nweights = balance(modalities)\n```',
                        'citations':[EVIDENCE],'insufficient_evidence':False}
            if '模拟不可信文本' in body['task']:
                answer={'answer':'<img src=x onerror="window.chatInjected=true">\n\n[危险链接](javascript:alert(1))','citations':[],'insufficient_evidence':True}
            depth = 5 if '模拟轮次上限' in body['task'] else (1 if body.get('parent_run_id') else 0)
            result={'run_id':f'run-{len(requests)}','trace_id':'fixture-trace','status':'completed','final':answer,
                'termination_reason':'completed' if not answer['insufficient_evidence'] else 'insufficient_evidence',
                'evidence':[EVIDENCE] if answer['citations'] else [],
                'tool_results':[{'call_id':'call-1','tool':'zotero__zotero_get_item_metadata','status':'success','error_type':None,
                    'results':[{'evidence_id':EVIDENCE,'source_type':'zotero','title':'FedAMB · 浏览器测试资料',
                                'content':'Authored fixture abstract: adaptive modality balancing.'}]}] if answer['citations'] else [],
                'telemetry':{'execution_seconds':3.2,'tool_calls':1,'turn_depth':depth,'total_tokens':None,'usage_missing':True}}
            if body.get('parent_run_id'):
                result['tool_results']=[]  # A follow-up can cite evidence already observed in its parent.
            route.fulfill(json=result,headers=headers);return
        route.fulfill(status=404,json={'detail':'fixture endpoint unavailable'},headers=headers)

    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        context=browser.new_context(viewport={'width':1440,'height':1050},device_scale_factor=1)
        page=context.new_page()
        page.on('pageerror',lambda error:browser_errors.append(str(error)))
        context.route('**/api/v1/**',route_api)
        page.goto(BASE+'/chat')
        expect(page.get_by_text('登录后开始对话')).to_be_visible()
        checks.append('unauthenticated chat requires login')
        page.evaluate('(auth) => localStorage.setItem("learnflow.auth",JSON.stringify(auth))',AUTH)
        page.reload()
        expect(page.get_by_text('今天，想弄懂什么？')).to_be_visible()
        page.screenshot(path=str(OUT/'welcome-desktop.png'),full_page=True)
        checks.append('authenticated welcome and starter prompts render')
        page.get_by_role('button',name='学习资料 · 未选择').click()
        page.get_by_role('checkbox',name='多模态联邦学习笔记').check()
        page.get_by_role('button',name='关闭资料选择').click()
        page.get_by_label('向学习助手提问').fill('请解释 FedAMB 论文的方法')
        page.get_by_role('button',name='发送消息').click()
        expect(page.get_by_role('heading',name='论文概览')).to_be_visible()
        assert requests[0]['body']=={'task':'请解释 FedAMB 论文的方法','resource_ids':[RESOURCE]}
        assert requests[0]['authorization']=='Bearer browser-fixture-token'
        assert requests[0]['key']
        checks.append('send uses bearer auth, explicit owned resource scope and idempotency key')
        page.get_by_text('FedAMB · 浏览器测试资料').click()
        expect(page.get_by_text('Authored fixture abstract: adaptive modality balancing.')).to_be_visible()
        page.screenshot(path=str(OUT/'conversation-desktop.png'),full_page=True)
        checks.append('formatted answer, source preview and tool trace render')
        page.get_by_role('button',name='学习资料 · 1 份').click()
        expect(page.get_by_role('checkbox',name='多模态联邦学习笔记')).to_be_disabled()
        page.get_by_role('button',name='关闭资料选择').click()
        page.get_by_label('向学习助手提问').fill('继续解释局限性')
        page.get_by_label('向学习助手提问').press('Enter')
        expect(page.get_by_test_id('chat-turn')).to_have_count(2)
        expect(page.get_by_role('heading',name='论文概览')).to_have_count(2)
        assert requests[1]['body']['parent_run_id']=='run-1'
        assert requests[1]['body']['resource_ids']==[RESOURCE]
        checks.append('follow-up preserves parent run and locked resource scope')
        page.reload()
        expect(page.get_by_test_id('chat-turn')).to_have_count(2)
        checks.append('same-account history survives reload within tab')
        page.get_by_role('button',name='新对话',exact=True).first.click()
        page.get_by_label('向学习助手提问').fill('模拟断连')
        page.get_by_role('button',name='发送消息').click()
        expect(page.get_by_role('button',name='恢复这次请求')).to_be_visible()
        first_failed=requests[-1]
        expect(page.get_by_label('向学习助手提问')).to_be_disabled()
        page.get_by_role('button',name='恢复这次请求').click()
        expect(page.get_by_role('heading',name='论文概览')).to_be_visible()
        assert requests[-1]['key']==first_failed['key'] and requests[-1]['body']==first_failed['body']
        checks.append('network recovery reuses exact payload and idempotency key')
        page.get_by_role('button',name='新对话',exact=True).first.click()
        page.get_by_label('向学习助手提问').fill('模拟过期')
        page.get_by_role('button',name='发送消息').click()
        expect(page.get_by_text('前往登录')).to_be_visible()
        expired=requests[-1]
        page.get_by_text('前往登录').click()
        expect(page.get_by_label('Email',exact=True)).to_be_visible()
        page.get_by_label('Email',exact=True).fill('fixture@example.test')
        page.get_by_label('密码',exact=True).fill('fixture-password')
        page.get_by_role('button',name='登录',exact=True).last.click()
        page.wait_for_url(BASE+'/learn')
        page.goto(BASE+'/chat')
        expect(page.get_by_role('button',name='恢复这次请求')).to_be_visible()
        page.get_by_role('button',name='恢复这次请求').click()
        expect(page.get_by_role('heading',name='论文概览')).to_be_visible()
        assert requests[-1]['key']==expired['key'] and requests[-1]['body']==expired['body']
        checks.append('expired login can reauthenticate and recover the original request without losing chat')
        page.get_by_role('button',name='新对话',exact=True).first.click()
        page.get_by_label('向学习助手提问').fill('模拟不可信文本')
        page.get_by_role('button',name='发送消息').click()
        expect(page.get_by_text('<img src=x onerror="window.chatInjected=true">',exact=False)).to_be_visible()
        assert page.evaluate('window.chatInjected') is None
        assert page.locator('a[href^="javascript:"]').count()==0
        checks.append('untrusted HTML and javascript links stay inert')
        page.get_by_role('button',name='新对话',exact=True).first.click()
        page.get_by_label('向学习助手提问').fill('模拟空结果')
        page.get_by_role('button',name='发送消息').click()
        expect(page.get_by_text('当前证据有限。',exact=False)).to_be_visible()
        assert page.get_by_text('参考来源 ·',exact=False).count()==0
        checks.append('empty evidence displays limitations without invented source cards')
        page.get_by_role('button',name='新对话',exact=True).first.click()
        page.get_by_label('向学习助手提问').fill('模拟预算')
        page.get_by_role('button',name='发送消息').click()
        expect(page.get_by_role('alert').filter(has_text='执行上限')).to_be_visible()
        checks.append('controlled budget stop displays actionable feedback')
        page.get_by_role('button',name='新对话',exact=True).first.click()
        page.get_by_label('向学习助手提问').fill('模拟轮次上限')
        page.get_by_role('button',name='发送消息').click()
        expect(page.get_by_text('本段对话已达上下文上限，开始新对话继续探索。')).to_be_visible()
        expect(page.get_by_label('向学习助手提问')).to_be_disabled()
        checks.append('backend conversation-depth limit has an explicit new-chat path')
        page.get_by_role('button',name='新对话',exact=True).first.click()
        page.set_viewport_size({'width':390,'height':844})
        expect(page.get_by_text('今天，想弄懂什么？')).to_be_visible()
        expect(page.get_by_text('今天，想弄懂什么？')).to_be_in_viewport()
        expect(page.get_by_role('button',name='发送消息')).to_be_in_viewport()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.screenshot(path=str(OUT/'welcome-mobile.png'),full_page=True)
        page.get_by_label('向学习助手提问').fill('移动端查询')
        page.get_by_role('button',name='发送消息').click()
        expect(page.get_by_role('heading',name='论文概览')).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.screenshot(path=str(OUT/'conversation-mobile.png'),full_page=True)
        checks.append('390px mobile welcome/conversation has no horizontal page overflow')
        page.goto(BASE+'/auth')
        page.get_by_role('button',name='退出登录').click()
        assert page.evaluate('(id) => sessionStorage.getItem("learnflow.chat."+id)',OWNER) is None
        page.goto(BASE+'/chat')
        expect(page.get_by_text('登录后开始对话')).to_be_visible()
        checks.append('logout clears account-scoped chat cache and hides private conversation')
        assert not browser_errors,browser_errors
        browser.close()
    result={'status':'PASS','mode':'real browser, mocked API/model','checks':checks,'model_calls':0,
            'browser_errors':browser_errors,'request_count':len(requests)}
    (OUT/'results.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':main()
