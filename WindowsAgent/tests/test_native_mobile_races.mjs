// Deterministic interleavings using the production NativeApp methods.
// The fixtures contain no credentials, native models, or user conversations.
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import test from 'node:test';

const require = createRequire(import.meta.url);
const {NativeApp,ApiError} = require('../web/native.js');

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => {resolve = yes; reject = no;});
  return {promise, resolve, reject};
}

function fixture(t) {
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) elements.set(id, {
      id, value:'', hidden:false, disabled:false, textContent:'', dataset:{},
      style:{setProperty(){}}, replaceChildren(){}, setAttribute(){},
      scrollHeight:100, clientHeight:100, scrollTop:0,
    });
    return elements.get(id);
  };
  const old = {document:globalThis.document, location:globalThis.location,window:globalThis.window,
               fetch:globalThis.fetch, setTimeout:globalThis.setTimeout};
  const timers = [];
  globalThis.document = {hidden:false, documentElement:{dataset:{},style:{setProperty(){}}},
                         getElementById:element};
  globalThis.location = {search:'', origin:'http://127.0.0.1:8766'};
  globalThis.window = {innerWidth:390};
  globalThis.setTimeout = (...args) => {const timer=old.setTimeout(...args);timers.push(timer);return timer;};
  t.after(() => {
    for (const timer of timers) clearTimeout(timer);
    for (const [name,value] of Object.entries(old)) {
      if (value === undefined) delete globalThis[name]; else globalThis[name]=value;
    }
  });
  const app = new NativeApp({preview:false});
  app.host={hostId:'synthetic-host',accountScope:'synthetic-scope',status:'connected'};
  app.scope='synthetic-scope';app.token='synthetic-device-token';app.device={deviceId:'synthetic-device'};
  app.connected=true;
  // Rendering is intentionally excluded; state transitions below use production methods.
  for (const method of ['draftSave','draftRestore','renderApprovals','renderComposer','renderThreads',
                        'renderMessages','renderConnection','closePanel','banner','toast','resizeComposer']) {
    app[method]=()=>{};
  }
  return {app,element};
}

test('hydration cannot replace snapshot text with an earlier item/started event', async t => {
  const {app}=fixture(t);
  app.openStream=async (_thread,context,view)=>{
    app.onEvent({type:'item/started',threadId:'thread-a',accountScope:app.scope,
      data:{turnId:'turn-a',item:{id:'message-a',type:'agentMessage',text:''}}},context,view);
    app.onEvent({type:'item/agentMessage/delta',threadId:'thread-a',accountScope:app.scope,
      data:{turnId:'turn-a',itemId:'message-a',delta:'ABC'}},context,view);
  };
  app.api=async path=>{
    if (path.endsWith('/items')) return {data:[{turnId:'turn-a',item:{id:'message-a',type:'agentMessage',text:'ABC'}}],nextCursor:null};
    if (path.endsWith('/turns')) return {data:[{id:'turn-a',status:'inProgress'}],nextCursor:null};
    return {thread:{id:'thread-a'},pendingApprovals:[]};
  };
  await app.openThread({id:'thread-a'});
  assert.equal(app.items.find(item=>item.id==='message-a')?.text,'ABC');
  app.disconnectStream();
});

test('an older items response cannot overwrite an authoritative completed item', async t => {
  const {app}=fixture(t), snapshot=deferred();
  app.thread={id:'thread-a'};
  app.items=[{id:'message-a',type:'agentMessage',turnId:'turn-a',text:'AB',streaming:true}];
  app.api=async ()=>snapshot.promise;
  const refresh=app.refreshItems();
  app.applyEvent({type:'item/completed',threadId:'thread-a',accountScope:app.scope,
    data:{turnId:'turn-a',item:{id:'message-a',type:'agentMessage',text:'ABC'}}},app.context(),app.view);
  snapshot.resolve({data:[{turnId:'turn-a',item:{id:'message-a',type:'agentMessage',text:'AB'}}],nextCursor:null});
  await refresh;
  assert.equal(app.items.find(item=>item.id==='message-a')?.text,'ABC');
  assert.equal(app.items.find(item=>item.id==='message-a')?.streaming,false);
});

test('a failed native SSE attach rejects readiness instead of enabling a disconnected view', async t => {
  const {app}=fixture(t);
  app.thread={id:'thread-a'};
  globalThis.fetch=async ()=>({ok:false,status:503,json:async()=>({ok:false,code:'upstream_unavailable'})});
  await assert.rejects(app.openStream('thread-a',app.context(),app.view));
  assert.equal(app.streamReady,false);
  app.disconnectStream();
});

test('overlapping snapshot reads cannot apply an older response after a newer one', async t => {
  const {app}=fixture(t), older=deferred(), newer=deferred();
  app.thread={id:'thread-a'};
  app.items=[{id:'message-a',type:'agentMessage',turnId:'turn-a',text:'A',streaming:true}];
  app.snapshotItems.add('message-a');
  let calls=0;
  app.api=async ()=>++calls===1?older.promise:newer.promise;
  const first=app.refreshItems(), second=app.refreshItems();
  newer.resolve({data:[{turnId:'turn-a',item:{id:'message-a',type:'agentMessage',text:'ABC'}}],nextCursor:null});
  // A single-flight implementation may defer the second read until the first finishes.
  if(calls===1){
    older.resolve({data:[{turnId:'turn-a',item:{id:'message-a',type:'agentMessage',text:'AB'}}],nextCursor:null});
    await first;await second;
    assert.notEqual(app.items.find(item=>item.id==='message-a')?.text,'A');
  }else{
    await second;
    older.resolve({data:[{turnId:'turn-a',item:{id:'message-a',type:'agentMessage',text:'AB'}}],nextCursor:null});
    await first;
    assert.equal(app.items.find(item=>item.id==='message-a')?.text,'ABC');
  }
});

test('fresh creation attaches and sends before any not-yet-materialized history request', async t => {
  const {app,element}=fixture(t), operations=[];
  element('nativeMessage').value='synthetic first message';
  let materialized=false, earlyHistoryReads=0;
  app.openStream=async ()=>{app.streamReady=true;};
  app.command=async (operation,payload,threadId,_context,commandId)=>{
    operations.push({operation,payload,threadId});
    if(operation==='thread.create')return {state:'acknowledged',commandId,result:{thread:{id:'fresh-thread'}}};
    if(operation==='turn.start'){
      materialized=true;
      return {state:'acknowledged',commandId,result:{turn:{id:'first-turn'},clientUserMessageId:'first-client-id'}};
    }
    throw new Error('Unexpected mutation');
  };
  app.api=async path=>{
    if(path.endsWith('/items')||path.endsWith('/turns')){
      if(!materialized){earlyHistoryReads++;throw new ApiError('upstream_rpc_error',502);}
      return {data:[{turnId:'first-turn',item:{id:'first-user-item',type:'userMessage',clientId:'first-client-id',
                                            content:[{type:'text',text:'synthetic first message'}]}}],nextCursor:null};
    }
    return {thread:{id:'fresh-thread'},firstTurnPending:true,pendingApprovals:[]};
  };
  await app.send();
  await Promise.resolve();
  assert.deepEqual(operations.map(call=>call.operation),['thread.create','turn.start']);
  assert.equal(operations[1].threadId,'fresh-thread');
  assert.equal(operations[1].payload.input[0].text,'synthetic first message');
  assert.equal(earlyHistoryReads,0);
  app.disconnectStream();
});

test('failed fresh attach retains the draft and never dispatches the first turn', async t => {
  const {app,element}=fixture(t), operations=[];
  element('nativeMessage').value='draft must survive';
  app.openStream=async ()=>{throw new ApiError('upstream_unavailable',503);};
  app.command=async operation=>{
    operations.push(operation);
    return {state:'acknowledged',result:{thread:{id:'fresh-thread'}}};
  };
  app.api=async ()=>({thread:{id:'fresh-thread'},firstTurnPending:true,pendingApprovals:[]});
  await app.send();
  assert.deepEqual(operations,['thread.create']);
  assert.equal(element('nativeMessage').value,'draft must survive');
  assert.equal(app.creating,false);
});

test('an explicitly rejected creation retains recoverable text instead of becoming unknown', async t => {
  const {app,element}=fixture(t), operations=[];
  element('nativeMessage').value='recoverable rejected draft';
  app.command=async (operation,_payload,_thread,_context,commandId)=>{
    operations.push(operation);
    return {state:'rejected',commandId,result:{code:'synthetic-create-rejected'}};
  };
  await app.send();
  assert.deepEqual(operations,['thread.create']);
  assert.equal(app.pending.get('new')?.state,'rejected');
  assert.equal(app.pending.get('new')?.text,'recoverable rejected draft');
  assert.equal(app.creating,false);
  assert.equal(app.thread,null);
});

test('send entry point also blocks keyboard submission before hydration and attachment complete', async t => {
  const {app,element}=fixture(t);
  element('nativeMessage').value='should not dispatch';app.thread={id:'thread-a'};
  let sends=0;app.command=async ()=>{sends++;};
  app.hydrating=true;app.streamReady=true;
  await app.send();
  app.hydrating=false;app.streamReady=false;
  await app.send();
  assert.equal(sends,0);
});

test('approval replay does not downgrade an already submitted authoritative snapshot', async t => {
  const {app}=fixture(t);
  const approval={requestId:'approval-a',method:'item/commandExecution/requestApproval',
                  request:{threadId:'thread-a',command:'synthetic command'},decisions:['accept','decline']};
  app.openStream=async (_thread,context,view)=>{
    app.streamReady=true;
    app.onEvent({seq:7,cursor:app.scope+':7',type:'approval_requested',threadId:'thread-a',
                  accountScope:app.scope,data:approval},context,view);
  };
  app.api=async path=>path.endsWith('/items')||path.endsWith('/turns')?{data:[],nextCursor:null}:
    {thread:{id:'thread-a'},pendingApprovals:[{...approval,state:'response_written'}]};
  await app.openThread({id:'thread-a'});
  assert.equal(app.approvals.get('approval-a')?.state,'response_written');
  app.disconnectStream();
});

test('a delayed command receipt keeps an approval that the runtime already resolved', async t => {
  const {app}=fixture(t), response=deferred();
  app.thread={id:'thread-a'};
  const approval={requestId:'approval-a',state:'waiting',decisions:['cancel']};
  app.approvals.set(approval.requestId,approval);
  app.command=()=>response.promise;
  const sending=app.respond(approval,'cancel');
  app.applyEvent({type:'approval_resolved',data:{requestId:approval.requestId}},app.context(),app.view);
  response.resolve({state:'response_written'});
  await sending;
  assert.equal(approval.state,'resolved');
});

test('a new approval follows the bottom only for a reader already at the latest message', t => {
  const {app,element}=fixture(t), follows=[];
  app.thread={id:'thread-a'};
  app.renderMessages=forceBottom=>follows.push(forceBottom);
  const chat=element('nativeChat');
  chat.scrollHeight=600;
  chat.scrollTop=500;
  app.renderApprovals=()=>{chat.scrollHeight+=300;};

  const approval=requestId=>({type:'approval_requested',data:{requestId,decisions:['accept','decline']}});
  app.applyEvent(approval('first'),app.context(),app.view);
  chat.scrollTop=chat.scrollHeight-chat.clientHeight;
  app.applyEvent(approval('first'),app.context(),app.view);
  chat.scrollTop=0;
  app.applyEvent(approval('second'),app.context(),app.view);

  assert.deepEqual(follows,[true,false,false]);
});

test('rendering keeps existing articles attached when older items are prepended', t => {
  const {app,element}=fixture(t);
  const container=element('nativeMessages'), children=[], inserted=[];
  app.nearBottom=()=>false;
  Object.defineProperty(container,'firstElementChild',{get:()=>children[0]||null});
  container.querySelectorAll=()=>[];
  container.append=()=>assert.fail('An existing article was appended again');
  container.insertBefore=(article,reference)=>{
    assert.ok(!children.includes(article),'An unchanged article was moved');
    inserted.push(article.id);
    children.splice(reference ? children.indexOf(reference) : children.length,0,article);
  };

  function message(id) {
    const article={id};
    Object.defineProperty(article,'nextElementSibling',{
      get:()=>children[children.indexOf(article)+1]||null,
    });
    app.itemNodes.set(id,{
      element:article,
      signature:JSON.stringify(['userMessage',id,null,null,null,null,null]),
    });
    return {id,type:'userMessage',text:id};
  }

  app.items=[message('visible-1'),message('visible-2')];
  app.items.forEach(({id})=>children.push(app.itemNodes.get(id).element));
  NativeApp.prototype.renderMessages.call(app);
  app.items.unshift(message('older'));
  NativeApp.prototype.renderMessages.call(app);

  assert.deepEqual(inserted,['older']);
  assert.deepEqual(children.map(article=>article.id),['older','visible-1','visible-2']);
});
