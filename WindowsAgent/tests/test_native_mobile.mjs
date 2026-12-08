import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {readFileSync} from 'node:fs';

const require=createRequire(import.meta.url);
const {NativeApp,SSEDecoder,renderMarkdown,safeLink,itemText,threadTitle,effortLabel,PreviewAPI}=require('../web/native.js');

test('SSE decoder retains fragmented data and separate message identities',()=>{
  const parser=new SSEDecoder();
  assert.deepEqual(parser.push('id: scope:7\r\ndata: {"type":"item/agentMessage/delta","data":{"delta":"你'),[]);
  const first=parser.push('好"}}\r\n\r\nid: scope:8\ndata: {"type":"turn/completed"}\n\n');
  assert.equal(first.length,2);assert.equal(first[0].id,'scope:7');assert.equal(first[0].event.data.delta,'你好');
  assert.equal(first[1].id,'scope:8');assert.equal(first[1].event.type,'turn/completed');
});

test('SSE heartbeat does not become a chat item and multiline JSON is supported',()=>{
  const parser=new SSEDecoder();assert.deepEqual(parser.push(': keepalive\n\n'),[]);
  const events=parser.push('data: {"type":"ready",\ndata: "data":{"cursor":"scope:3"}}\n\n');
  assert.equal(events[0].event.data.cursor,'scope:3');
  assert.throws(()=>parser.push('data: not-json\n\n'),/invalid_event_stream/);
});

test('Markdown links cannot execute scripts or fabricate local file destinations',()=>{
  for(const url of ['javascript:alert(1)','data:text/html,hello','file:///etc/passwd','/local/project','vbscript:msgbox(1)'])assert.equal(safeLink(url),null);
  assert.equal(safeLink('https://openai.com/'),'https://openai.com/');
  assert.equal(safeLink('mailto:hello@example.com'),'mailto:hello@example.com');
});

function documentStub(){
  class Element{
    constructor(tag){this.tagName=tag.toUpperCase();this.children=[];this.className='';this.events={};this.attributes={};this._text='';}
    append(...nodes){this.children.push(...nodes);}
    replaceChildren(...nodes){this.children=nodes;this._text='';}
    addEventListener(name,handler){this.events[name]=handler;}
    setAttribute(name,value){this.attributes[name]=value;}
    set textContent(value){this._text=String(value);this.children=[];}
    get textContent(){return this._text+this.children.map(n=>n.textContent).join('');}
  }
  return {createElement:tag=>new Element(tag),createTextNode:content=>({tagName:'#TEXT',textContent:content})};
}

test('Markdown escapes model HTML and code copy preserves exact code text',()=>{
  const saved=globalThis.document;globalThis.document=documentStub();
  try{const root=document.createElement('div'),copies=[];
    renderMarkdown(root,'<img src=x onerror=alert(1)>\n\n```js\nconst x = "你好";\n  run(x);\n```',value=>copies.push(value));
    assert.equal(root.children[0].tagName,'P');assert.match(root.children[0].textContent,/<img src=x/);
    const code=root.children[1];assert.equal(code.className,'m-chat-card m-code');
    const copy=code.children[2].children[0];
    assert.equal(copy.attributes['aria-label'],'复制代码');
    copy.events.click();assert.equal(copies[0],'const x = "你好";\n  run(x);');
    assert.equal(code.children[1].children[0].textContent,copies[0]);
    renderMarkdown(root,'```js\nnpm test\n```',value=>copies.push(value));
    const singleLine=root.children[0];
    assert.equal(singleLine.className,code.className);
    assert.equal(singleLine.children[0].textContent,'js');
    singleLine.children[2].children[0].events.click();assert.equal(copies[1],'npm test');
  }finally{globalThis.document=saved;}
});

test('User messages and thread titles use native fields with safe fallbacks',()=>{
  assert.equal(itemText({type:'userMessage',content:[{type:'text',text:'第一行'},{type:'text',text:'第二行'}]}),'第一行\n第二行');
  assert.equal(threadTitle({name:' 项目\n 进展 '}),'项目 进展');assert.equal(threadTitle({}),'新对话');
});

test('Mutations include the chosen thread and captured account instead of UI focus',async()=>{
  const app=Object.create(NativeApp.prototype),calls=[];
  app.context=()=>({hostId:'other-host',scope:'other-scope',epoch:9});
  app.api=async(path,options)=>{calls.push({path,options});return {state:'acknowledged'};};
  const original={hostId:'chosen-host',scope:'scope-a',epoch:1};
  await app.command('turn.start',{input:[{type:'text',text:'hello'}]},'thread-a',original,'client-1');
  assert.deepEqual(calls[0].options.body,{commandId:'client-1',hostId:'chosen-host',accountScope:'scope-a',threadId:'thread-a',operation:'turn.start',payload:{input:[{type:'text',text:'hello'}]}});
  await app.command('thread.create',{},null,original,'client-2');assert.equal('threadId' in calls[1].options.body,false);
});

test('Unknown create, send and steer reconciliation only read their original command',async()=>{
  const app=Object.create(NativeApp.prototype),calls=[];
  app.same=()=>true;app.thread={id:'thread-a'};app.renderMessages=()=>{};app.toast=()=>{};app.handleError=()=>assert.fail('Unexpected error');
  app.api=async(path,options)=>{calls.push({path,options});return {state:'unknown',commandId:'client-1'};};
  app.applyReceipt=(pending,receipt)=>{pending.state=receipt.state;};
  for(const operation of ['thread.create','turn.start','turn.steer']){const pending={commandId:'client-1',threadId:'thread-a',operation,state:'unknown',context:{scope:'a'}};
    await app.reconcile(pending);assert.equal(pending.state,'unknown');assert.equal(pending.checking,false);}
  assert.equal(calls.length,3);for(const call of calls){assert.equal(call.path,'/v1/commands/client-1');assert.equal(call.options.method,undefined);}
});

test('Steer ACK accepts turnId but an older message in that turn cannot clear the pending send',async()=>{
  const app=Object.create(NativeApp.prototype),pending={threadId:'thread-a',operation:'turn.steer',state:'unknown',context:{}};
  Object.assign(app,{thread:{id:'thread-a'},pending:new Map([['thread-a',pending]]),items:[{id:'older-item',type:'userMessage',turnId:'shared-turn',clientId:'older-client-id'}]});
  for(const method of ['banner','savePending','renderComposer','renderMessages'])app[method]=()=>{};
  app.same=()=>true;app.refreshItems=async()=>{};
  const receipt={state:'acknowledged',result:{turnId:'shared-turn',clientUserMessageId:'this-client-id'}};
  app.applyReceipt(pending,receipt);await Promise.resolve();assert.equal(pending.turnId,'shared-turn');assert.equal(pending.clientMessageId,'this-client-id');assert.equal(app.pending.get('thread-a'),pending);
  app.applyReceipt(pending,{state:'unknown'});assert.equal(pending.state,'acknowledged');
  app.items.push({id:'this-item',type:'userMessage',turnId:'shared-turn',clientId:'this-client-id'});
  app.applyReceipt(pending,receipt);await Promise.resolve();assert.equal(app.pending.has('thread-a'),false);
});

test('Reasoning effort labels match the Chinese desktop model picker',()=>{
  const levels=['low','medium','high','xhigh','max','ultra'];
  assert.deepEqual(levels.map(effortLabel),['轻度','中','高','极高','Max','Ultra']);
  assert.equal(effortLabel('minimal'),'极低');
  assert.equal(effortLabel('none'),'无');
  assert.equal(effortLabel('future-effort'),'future-effort');
});

test('Only a catalog-advertised effort is sent, and only on a new turn',async()=>{
  const saved=globalThis.document,input={value:'hello'},calls=[],app=Object.create(NativeApp.prototype);
  globalThis.document={getElementById:()=>input};
  try{Object.assign(app,{connected:true,streamReady:true,thread:{id:'thread-a'},view:1,selectedModel:'native-model',selectedEffort:'max',models:[{model:'native-model',supportedReasoningEfforts:[{reasoningEffort:'max',description:'Native option'}]}],pending:new Map()});
    app.context=()=>({hostId:'host-a',scope:'scope-a',epoch:1});app.same=()=>true;
    for(const method of ['savePending','draftSave','resizeComposer','renderMessages'])app[method]=()=>{};
    app.command=async(operation,payload)=>{calls.push({operation,payload});return {state:'acknowledged'};};
    app.applyReceipt=pending=>{pending.state='acknowledged';app.pending.delete(pending.threadId);};
    await app.send();assert.equal(calls[0].payload.effort,'max');
    input.value='follow-up';app.activeTurn='turn-a';await app.send();assert.equal(calls[1].operation,'turn.steer');assert.equal('effort' in calls[1].payload,false);
    input.value='another turn';app.activeTurn=null;app.selectedEffort='unsupported';await app.send();assert.equal('effort' in calls[2].payload,false);
  }finally{globalThis.document=saved;}
});

test('Late receipt from a previous account cannot update the current UI',()=>{
  const app=Object.create(NativeApp.prototype);app.same=()=>false;app.renderComposer=()=>assert.fail('Stale receipt rendered');
  const pending={state:'unknown',context:{scope:'old'}};app.applyReceipt(pending,{state:'acknowledged'});assert.equal(pending.state,'unknown');
});

test('Pending commands survive reload as unknown and are isolated by device/account',()=>{
  const saved=globalThis.localStorage,data=new Map();globalThis.localStorage={getItem:k=>data.get(k)||null,setItem:(k,v)=>data.set(k,v)};
  try{const app=Object.create(NativeApp.prototype);Object.assign(app,{preview:false,scope:'scope-a',host:{hostId:'host-a'},device:{deviceId:'phone-a'},epoch:2,pending:new Map()});
    app.pending.set('thread-a',{commandId:'c-1',threadId:'thread-a',text:'尚未确认',state:'dispatching',operation:'turn.start'});app.savePending();
    app.pending.clear();app.restorePending();assert.equal(app.pending.get('thread-a').state,'unknown');
    app.pending.clear();app.scope='scope-b';app.restorePending();assert.equal(app.pending.size,0);
    app.scope='scope-a';app.device={deviceId:'phone-b'};app.restorePending();assert.equal(app.pending.size,0);
  }finally{globalThis.localStorage=saved;}
});

test('Preview fixtures are local and identify sample devices and models',async()=>{
  const saved=globalThis.fetch;globalThis.fetch=()=>assert.fail('Preview made a network request');
  try{const fixture=new PreviewAPI({thread:{id:'preview-design'}});const hosts=await fixture.request('/v1/hosts');
    assert.equal(hosts.hosts[0].displayName,'示例电脑');const models=await fixture.request('/v1/models');assert.match(models.data[0].description,/不会调用真实模型/);
  }finally{globalThis.fetch=saved;}
});

test('Native HTML has unique IDs, accessible controls and explicit preview disclosure',()=>{
  const html=readFileSync(new URL('../web/native.html',import.meta.url),'utf8'),ids=[...html.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]);
  assert.equal(new Set(ids).size,ids.length);assert.match(html,/id="nativePreview"[^>]*hidden>预览 · 示例数据</);
  assert.match(html,/id="nativeAddAttachment"[^>]*aria-label="添加附件"/);
  assert.match(html,/id="nativeModelButton"[^>]*aria-labelledby="nativeModelCaption nativeModelLabel"/);
  assert.match(html,/id="nativePermissionButton"[^>]*aria-labelledby="nativePermissionCaption nativePermissionLabel"/);
  assert.match(html,/id="nativeArchived"[^>]*>已归档</);
  assert.doesNotMatch(html,/id="nativeModelShortcut"/);
  assert.match(html,/aria-label="停止当前任务"/);assert.match(html,/aria-modal="true"/);assert.match(html,/type="submit"/);
  assert.doesNotMatch(html,/cdn\.|fonts\.google|fake-connected/);
});
