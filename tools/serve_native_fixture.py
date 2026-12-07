"""Developer-only real HTTP/SSE UI harness, with a synthetic upstream.

No OpenAI endpoint, credentials, or model is used. Open /__fixture to pair.
The actual native.html/native.js and bridge/core/store/http_server are used;
only the upstream runtime is synthetic. Keep this separate from production.
"""
from __future__ import annotations
import argparse
import asyncio
import copy
import html
import json
from pathlib import Path
import secrets
import sys
import tempfile
import time
from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'WindowsAgent'), str(ROOT/'WindowsAgent/tests')]
from native_server import make_native_app
from native_bridge.core import Bridge
from native_bridge.store import Store
from native_bridge.runtime import RpcError
from test_native_bridge_core import FakeRuntime

class SyntheticUIRuntime(FakeRuntime):
    def __init__(self):
        super().__init__()
        self.account = 'a'
        self.serial = 0
        self.histories = {}
        self.active = {}
        self.tasks = {}
        self.titles = {}
        self.fresh = set()
        self.seed()

    def seed(self):
        self.threads = {f'{self.account}-project', f'{self.account}-ideas'}
        self.titles = {f'{self.account}-project': f'测试账号 {self.account.upper()} · 项目进展',
                       f'{self.account}-ideas': f'测试账号 {self.account.upper()} · 独立会话'}
        for thread in self.threads:
            self.histories[thread] = [{'turnId':'seed-turn','item':{
                'id':'seed-'+thread,'type':'agentMessage',
                'text':'这是合成上游提供的消息。当前页面通过真实 HTTP、SQLite 和 SSE 工作，没有调用真实模型。'}}]

    async def close(self):
        for task in self.tasks.values(): task.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        await super().close()

    async def request(self, method, params=None, timeout=30, before_send=None):
        if before_send: before_send()
        params = params or {}
        self.calls.append((method, copy.deepcopy(params)))
        thread = params.get('threadId')
        if method == 'account/read': return copy.deepcopy(self.identity)
        if method == 'model/list':
            return {'data':[{'id':'synthetic-ui-model','model':'synthetic-ui-model',
                             'displayName':'合成测试模型','isDefault':True,
                             'defaultReasoningEffort':'medium',
                             'supportedReasoningEfforts':[
                                 {'reasoningEffort':'low','description':'合成轻度选项'},
                                 {'reasoningEffort':'medium','description':'合成标准选项'},
                                 {'reasoningEffort':'high','description':'合成深度选项'}]}], 'nextCursor':None}
        if method == 'thread/list':
            chosen = self.threads & set(params.get('includedThreadIds', self.threads))
            return {'data':[{'id':t,'name':self.titles.get(t,'新测试对话'), 'updatedAt':time.time()}
                            for t in sorted(chosen)], 'nextCursor':None}
        if method == 'thread/start':
            self.serial += 1
            thread = f'{self.account}-new-{self.serial}'
            self.threads.add(thread); self.fresh.add(thread)
            self.histories[thread] = []; self.titles[thread] = '新测试对话'
            return {'thread':{'id':thread,'name':self.titles[thread]}}
        if method in ('thread/read','thread/resume'):
            if thread not in self.threads: raise RpcError(-32600, 'thread unavailable')
            turn = self.active.get(thread)
            return {'thread':{'id':thread,'name':self.titles.get(thread,'新测试对话'),
                             'status':{'type':'active' if turn else 'idle'},'turns':[]}, 'readState':None}
        if method == 'thread/items/list':
            if thread in self.fresh: raise RpcError(-32600,'thread/items/list is not supported yet')
            rows = copy.deepcopy(self.histories.get(thread, []))
            if params.get('sortDirection') == 'desc': rows.reverse()
            return {'data':rows,'nextCursor':None}
        if method == 'thread/turns/list':
            if thread in self.fresh: raise RpcError(-32600,'thread is not materialized yet; thread/turns/list is unavailable before first user message')
            turn = self.active.get(thread)
            return {'data':[{'id':turn or 'seed-turn','status':'inProgress' if turn else 'completed',
                             'items':[],'itemsView':'summary'}],'nextCursor':None}
        if method in ('turn/start','turn/steer'):
            self.serial += 1
            turn = self.active.get(thread) if method == 'turn/steer' else f'turn-{self.serial}'
            if not turn: raise RpcError(-32600,'no active turn')
            self.fresh.discard(thread)
            self.active[thread] = turn
            user = {'id':f'user-{self.serial}','type':'userMessage',
                    'clientId':params.get('clientUserMessageId'), 'content':params['input']}
            self.histories.setdefault(thread,[]).append({'turnId':turn,'item':user})
            await self.emit('turn/started', {'threadId':thread,'turn':{'id':turn,'status':'inProgress'}})
            await self.emit('item/completed', {'threadId':thread,'turnId':turn,'item':user})
            if method == 'turn/start':
                self.tasks[thread] = asyncio.create_task(self.answer(thread,turn,self.serial))
                return {'turn':{'id':turn,'status':'inProgress'}}
            return {'turnId':turn}
        if method == 'turn/interrupt':
            if self.active.get(thread) != params.get('turnId'): raise RpcError(-32600,'turn mismatch')
            task = self.tasks.get(thread)
            if task: task.cancel()
            turn = self.active.pop(thread,None)
            await self.emit('turn/completed', {'threadId':thread,'turn':{'id':turn,'status':'interrupted'}})
            return {}
        return {}

    async def answer(self, thread, turn, number):
        item = {'id':f'answer-{number}','type':'agentMessage','text':''}
        self.histories[thread].append({'turnId':turn,'item':item})
        await self.emit('item/started',{'threadId':thread,'turnId':turn,'item':copy.deepcopy(item)})
        message = ('这条回复来自合成上游，用于检查真实连接协议。\n\n'
                   '手机发送、追加、停止和重连均经过实际桥接服务。'
                   '消息逐步到达，可以在生成过程中切换另一段会话，或点击停止。\n\n'
                   '本测试不证明 Windows ChatGPT 桌面共用运行时，也不测量真实模型速度。')
        for offset in range(0,len(message),3):
            await asyncio.sleep(.12)
            delta = message[offset:offset+3]; item['text'] += delta
            await self.emit('item/agentMessage/delta',{'threadId':thread,'turnId':turn,'itemId':item['id'],'delta':delta})
        await self.emit('item/completed',{'threadId':thread,'turnId':turn,'item':copy.deepcopy(item)})
        self.active.pop(thread,None)
        await self.emit('turn/completed',{'threadId':thread,'turn':{'id':turn,'status':'completed'}})

    async def respond(self, request_id, result, before_send=None):
        await super().respond(request_id,result,before_send)
        await self.emit('serverRequest/resolved',{'requestId':request_id,'threadId':self.last_approval_thread})

async def run(args):
    with tempfile.TemporaryDirectory(prefix='remote-ui-fixture-') as folder:
        runtime=SyntheticUIRuntime(); store=Store(Path(folder)/'fixture.sqlite')
        bridge=Bridge(runtime,store,host_id='合成HTTP测试电脑',reconnect=False)
        await bridge.start()
        app=make_native_app(bridge,secrets.token_urlsafe(40))
        async def dashboard(request):
            ticket=bridge.issue_ticket(True)['ticket']
            return web.Response(text='''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>合成 HTTP 联调</title><style>body{font:16px system-ui;max-width:700px;margin:40px auto;padding:20px}button,a{display:inline-block;padding:14px;margin:8px;color:#222;border:1px solid #aaa;border-radius:12px}pre{white-space:pre-wrap}</style><h1>真实网页与 HTTP/SSE 联调</h1><p>只使用合成账号与上游，不连接 OpenAI 或任何桌面。</p><a href="/?pair='''+html.escape(ticket)+'''">打开实际客户端并配对</a><button data-action="switch">切换合成账号</button><button data-action="approval">为最近会话创建测试审批</button><button data-action="events">断开当前事件流</button><pre id="status">就绪</pre><script>document.querySelectorAll('button').forEach(b=>b.onclick=async()=>{let r=await fetch('/__fixture/control',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:b.dataset.action})});document.getElementById('status').textContent=JSON.stringify(await r.json(),null,2)});</script></html>''',content_type='text/html')
        async def control(request):
            action=(await request.json()).get('action')
            if action=='switch':
                await runtime.close(); runtime.connected=True
                runtime.account='b' if runtime.account=='a' else 'a'
                runtime.identity={'account':{'userId':'synthetic-user-'+runtime.account},
                                  'workspaceRouting':{'chatgptAccountId':'synthetic-account-'+runtime.account}}
                runtime.active.clear();runtime.seed()
                await runtime.emit('account/updated',{'reason':'synthetic-test-switch'})
            elif action=='approval':
                attached={thread for sub in bridge.subscriptions if not sub.closed
                          for thread in sub.threads if thread in runtime.threads}
                thread=next(iter(sorted(attached)),None)
                if thread is None:
                    thread=next(iter(sorted(runtime.threads)))
                runtime.last_approval_thread=thread
                await runtime.emit('item/commandExecution/requestApproval',{'threadId':thread,
                    'turnId':runtime.active.get(thread,'synthetic-approval-turn'),'reason':'合成审批：只记录选择，不执行命令',
                    'command':'synthetic-test-no-execution'},ident='synthetic-approval-'+secrets.token_hex(4))
            elif action=='events':
                for sub in list(bridge.subscriptions): bridge._finish_subscription(sub,'resync_required')
            else: raise web.HTTPBadRequest()
            return web.json_response({'syntheticOnly':True,'account':runtime.account,'action':action})
        async def report(request):
            return web.json_response({'syntheticOnly':True,'modelCalls':0,'account':runtime.account,
                'calls':[{'method':m,'threadId':p.get('threadId') if isinstance(p,dict) else None} for m,p in runtime.calls],
                'approvalResponses':len(runtime.responses)})
        app.router.add_get('/__fixture',dashboard)
        app.router.add_post('/__fixture/control',control)
        app.router.add_get('/__fixture/report',report)
        runner=web.AppRunner(app,access_log=None);await runner.setup()
        await web.TCPSite(runner,args.bind,args.port).start()
        print(f'Synthetic HTTP UI fixture: http://127.0.0.1:{args.port}/__fixture',flush=True)
        try: await asyncio.Event().wait()
        finally: await runner.cleanup();await bridge.close();store.close()

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bind','--host',dest='bind',default='127.0.0.1',choices=('127.0.0.1','0.0.0.0'))
    parser.add_argument('--port',type=int,default=4174)
    parser.add_argument('--strictPort',action='store_true',help='Compatibility flag; this server never chooses another port')
    try: asyncio.run(run(parser.parse_args()))
    except KeyboardInterrupt: pass
