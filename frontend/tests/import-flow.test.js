import test from 'node:test';
import assert from 'node:assert/strict';
import 'fake-indexeddb/auto';
import {readFile} from 'node:fs/promises';
import {setMaxListeners} from 'node:events';

globalThis.window=new EventTarget();
setMaxListeners(0,globalThis.window);
globalThis.CustomEvent ||= class extends Event {constructor(type,options){super(type);this.detail=options?.detail;}};
globalThis.FormData=class {constructor(form){this.values=form.values;}*[Symbol.iterator](){yield* Object.entries(this.values);}};

const store=await import('../src/team-store.js');
const {createImportUI,buildTextImport,buildCandidateResolution,candidateDue,shanghaiNow,buildRecognitionRequest,describeImportError}=await import('../src/import-ui.js');
const {createAccountUI}=await import('../src/account-ui.js');
const {syncRun}=await import('./sync-fixtures.js');
const escapeHtml=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const deadline={kind:'deadline',status:'explicit',precision:'date',value:'2026-10-20'};
const candidate={title:'提交报告',description:'原文要求',course_or_project:'概率论',notice_type:'create',deadline,evidence:[{quote:'请在10月20日前提交报告。'}],sources:[],review_reasons:[]};
const item={id:'candidate',state:'pending',version:3,candidate};
const teachingCases=JSON.parse(await readFile(new URL('../../contracts/examples/teaching-workspace-v01.json',import.meta.url),'utf8')).cases;
const teachingCase=name=>teachingCases.find(item=>item.name===name);

test('text publication uses Shanghai wall time and an explicit offset',()=>{
 const now=new Date('2026-10-13T18:20:05Z');
 assert.equal(shanghaiNow(now),'2026-10-14T02:20:05');
 const request=buildTextImport(' 明天提交报告 ','2026-10-14T02:20:05','one','2026-10-13T18:20:05.000Z');
 assert.equal(request.contract_version,'0.2');
 assert.equal(request.records[0].text,'明天提交报告');
 assert.deepEqual(request.records[0].published_at,{value:'2026-10-14T02:20:05+08:00',precision:'datetime',basis:'upstream_unverified'});
 assert.equal(request.records[0].timezone,'Asia/Shanghai');
 assert.equal(request.records[0].collected_at,'2026-10-13T18:20:05.000Z');
 assert.throws(()=>buildTextImport(' '.repeat(2)),/粘贴/);
 assert.throws(()=>buildTextImport('a'.repeat(4001)),/4000/);
 assert.throws(()=>buildTextImport('通知','2026-02-30T12:00:00'),/有效/);
});

test('review submit confirms changes without a separate checkbox and retains date precision',()=>{
 const values={action:'create',title:'提交报告',description:'原文要求',course:'概率论',date:'2026-10-20',time:''};
 const result=buildCandidateResolution(item,values,[],7);
 assert.deepEqual(result.draft.due,{date:'2026-10-20',precision:'date'});
 assert.equal(result.version,3);assert.equal(result.tasks_version,7);
 assert.equal(result.reviewed,true);
 assert.throws(()=>buildCandidateResolution(item,{...values,date:'',time:'18:00'},[],7),/截止日期/);
 const task={id:'target',title:'原任务',notes:'已有说明',course:'原课程'};
 const cancelled={...item,candidate:{...candidate,notice_type:'cancel'}};
 assert.throws(()=>buildCandidateResolution(cancelled,{action:'cancel',target_id:'missing'},[task],7),/选择/);
 const cancel=buildCandidateResolution(cancelled,{action:'cancel',target_id:'target'},[task],7);
 assert.equal(cancel.target_id,'target');assert.equal(cancel.draft,undefined);
 const postpone=buildCandidateResolution({...item,candidate:{...candidate,notice_type:'postpone'}},{...values,action:'postpone',target_id:'target'},[task],7);
 assert.equal(postpone.draft.title,'原任务');assert.equal(postpone.draft.description,'已有说明');
 assert.deepEqual(candidateDue({...deadline,precision:'datetime',value:'2026-10-19T18:30:00Z'}),{date:'2026-10-20',time:'02:30'});
 assert.deepEqual(candidateDue({...deadline,precision:'datetime',value:'2026-10-20T12:30:45+08:00'}),{date:'2026-10-20',time:''});
});

test('candidate confirmation retains notice classification and never changes the selected target type',()=>{
 const values={action:'create',title:'地点调整',description:'上课地点更改',course:'',date:'',time:''};
 const notice={...item,candidate:{...candidate,content_type:'notice'}};
 assert.equal(buildCandidateResolution(notice,values,[],7).draft.content_type,'notice');
 assert.equal(buildCandidateResolution(item,values,[],7).draft.content_type,'task');
 const update={...item,candidate:{...candidate,notice_type:'update'}};
 const target={id:'target',title:'原通知',content_type:'notice',notes:'原说明'};
 assert.equal(buildCandidateResolution(update,{...values,action:'update',target_id:'target'},[target],7).draft.content_type,'notice');
 const incomingNotice={...notice,candidate:{...notice.candidate,notice_type:'update'}};
 assert.equal(buildCandidateResolution(incomingNotice,{...values,action:'update',target_id:'target'},[{...target,content_type:'task'}],7).draft.content_type,'task');
});

function fakeForm(kind,values,extra={}){
 const error={textContent:'',hidden:true},retry={hidden:true},submit={textContent:'确认',disabled:false,dataset:{}};
 const fields=[submit,{disabled:false,dataset:{}}];
 return {dataset:{importForm:kind,...extra},values,error,retry,submit,querySelector(selector){if(selector.includes('refresh-review'))return retry;if(selector==='[data-import-error-details]')return null;if(selector.includes('error'))return error;if(selector==='[type="submit"]')return submit;return null;},querySelectorAll(){return fields;}};
}
function heldRequest() {
 let enter,release;
 const entered=new Promise(resolve=>enter=resolve),waiting=new Promise(resolve=>release=resolve);
 return {entered,release,async wait(){enter();await waiting;}};
}
function fixture(scenario={}){
 let account='A',state,dialog='',calls=[],messages=[],batches={A:[],B:[]},taskVersion=7,deferred=null,workspaces={A:[],B:[]},teachingFailed=false,runs={A:[],B:[]},textJobs={A:[],B:[]},operations={A:new Map(),B:new Map()};
 const respond=value=>({ok:true,json:async()=>structuredClone(value)});
 const reject=error=>({ok:false,status:error.status||503,json:async()=>({error:error.message})});
 const syncCases=scenario.syncCases||[teachingCase('date-only'),teachingCase('no-deadline')];
 const batch=(who='A',id='request-'+who)=>({request:buildTextImport(who+' 私有通知','2026-10-14T12:00:00',id),result:{status:'success'},items:[{...structuredClone(item),id:'candidate-'+who,candidate:{...structuredClone(candidate),title:who+' 私有任务'}}]});
 batches.A=[batch('A')];batches.B=[batch('B')];
 globalThis.fetch=async(path,options={})=>{
  const method=options.method||'GET',body=options.body?JSON.parse(options.body):undefined;
  calls.push({path,method,body,account,signal:options.signal});
  if(scenario.intercept){
   const value=await scenario.intercept(path,body,method);
   if(value!==undefined)return respond(value);
  }
  if(path==='/api/auth/login'||path==='/api/auth/register'){account=body.email.split('@')[0];return respond({});}
  if(path==='/api/auth/me')return respond({user:{id:account,name:account,email:account+'@test.local'}});
  if(path==='/api/auth/logout')return respond({});
  if(path==='/api/recognition/text-jobs'){
   if(method==='POST'){
    if(scenario.recognitionError)return reject(scenario.recognitionError);
    const now='2026-10-22T02:00:00Z';
    if(!textJobs[account].some(job=>job.request_id===body.request_id)){
     textJobs[account].push({request_id:body.request_id,state:'success',attempt:1,created_at:now,updated_at:now,error:null});
     batches[account].push({request:body,result:{status:'success'},items:[]});
    }
   }
   return respond({contract_version:'text-import-jobs/0.1',jobs:textJobs[account]});
  }
  if(path==='/api/workspace')return respond({tasks:{version:taskVersion,value:workspaces[account]}});
  if (path === '/api/sources/sync-schedule') return respond({contract_version:'source-sync/0.1', enabled:false, available:true, interval_minutes:180, revision:0});
  if(path==='/api/sources/credentials'){if(method==='POST'&&scenario.credentialError)return reject(scenario.credentialError);return respond({configured:true,username:account+'-campus'});}
  if(path==='/api/recognition/batches'&&method==='GET'){
   if(deferred){const value=structuredClone(batches[account]);const pending=deferred;deferred=null;pending.ready();await pending.wait;return respond(value);}
   return respond(batches[account]);
  }
  if((path==='/api/recognition/batches'||path==='/api/recognition/retry')&&method==='POST'){
   if(scenario.recognitionError)return reject(scenario.recognitionError);
   let next;
   if(body.contract_version==='teaching-run/0.1'){
    const fixture=syncCases.find(item=>item.run.request_id===body.request_id);
    assert.ok(fixture,'the identifier must originate from a captured server fixture');
    assert.deepEqual(body,fixture.run,'teaching recognition accepts only the server-issued run identity');
    const existing=batches[account].find(batch=>batch.request.request_id===body.request_id);
    if(existing&&['success','no_tasks'].includes(existing.result.status))return respond(batches[account]);
    const failed=scenario.teachingFailOnce&&!teachingFailed;
    if(failed)teachingFailed=true;
    const result=failed?{...fixture.result,status:'failed',tasks:[],errors:[{code:'agent_timeout',message:'agent_timeout',retryable:true}]}:fixture.result;
    next={request:fixture.request,result,items:result.tasks.map((candidate,index)=>({id:body.request_id+':storage:'+index,state:'pending',version:1,candidate}))};
   }else next={request:body,result:{status:'success'},items:[]};
   batches[account]=batches[account].filter(batch=>batch.request.request_id!==next.request.request_id);batches[account].push(next);return respond(batches[account]);
  }
  if(path==='/api/tasks/reconcile')return respond({applied:body.operations.filter(operation=>operations[account].has(operation.id)).map(operation=>operation.id),tasks:{value:workspaces[account],version:taskVersion},candidates:batches[account].flatMap(batch=>batch.items).map(({id,state,version})=>({id,state,version})),generation:0});
  if(path.includes('/resolve')){
   const operation=body.operation;
   if(operation&&operations[account].has(operation.id))return respond({...operations[account].get(operation.id),replayed:true});
   const found=batches[account].flatMap(b=>b.items).find(item=>decodeURIComponent(path).includes(item.id));
   if(found){
    if(found.state==='pending'&&body.action==='create'){
     const due=candidateDue(found.candidate.deadline),draft=body.draft||{title:found.candidate.title,description:found.candidate.description,course:found.candidate.course_or_project,due:due.date?{date:due.date,precision:due.time?'datetime':'date',...(due.time?{time:due.time}:{})}:null};
     workspaces[account].push({id:operation?.intent.newTaskId||'task-'+found.id,...draft,source:'教学网',status:body.complete?'completed':'not_started',plans:[],subtasks:[],recognitionHistory:[{storageId:found.id,requestId:batches[account].find(batch=>batch.items.includes(found)).request.request_id,action:'create'}]});taskVersion++;
    }else if(['update','postpone','cancel'].includes(body.action)){
     const target=workspaces[account].find(task=>task.id===body.target_id);assert.ok(target,'review changes apply to an existing target');
     if(body.action==='cancel')target.status='cancelled';
     else if(body.action==='postpone')target.due=structuredClone(body.draft.due);
     else Object.assign(target,structuredClone(body.draft));
     target.recognitionHistory=[...(target.recognitionHistory||[]),{storageId:found.id,action:body.action}];taskVersion++;
    }
    found.state=body.action==='ignore'?'ignored':body.action==='reopen'?'pending':'applied';found.version++;
   }
   const result={batches:batches[account],...(operation?{operationId:operation.id,tasks:{value:workspaces[account],version:taskVersion},candidates:batches[account].flatMap(batch=>batch.items).map(({id,state,version})=>({id,state,version})),generation:0}:{})};
   if(operation)operations[account].set(operation.id,structuredClone(result));
   return respond(result);
  }
  if(path==='/api/sources/sync-runs'){
   if(method==='GET')return respond({contract_version:'source-sync/0.1',runs:runs[account]});
   if(scenario.syncError)return reject(scenario.syncError);
   assert.equal(body.contract_version,'source-sync/0.1');assert.deepEqual(body.sources,['teaching_web']);assert.equal(body.consent,true);assert.ok(body.operation_id);
   const records=[];
   for(const source of syncCases){
    const failed=scenario.teachingFailOnce&&!teachingFailed;
    if(failed)teachingFailed=true;
    const result=failed?{...source.result,status:'failed',tasks:[],errors:[{code:'agent_timeout',message:'agent_timeout',retryable:true}]}:source.result;
    const next={request:structuredClone(source.request),result:structuredClone(result),items:result.tasks.map((candidate,index)=>({id:source.run.request_id+':storage:'+index,state:'applied',version:2,candidate:structuredClone(candidate)}))};
    const existing=batches[account].find(batch=>batch.request.request_id===source.request.request_id);
    if(!existing){
     batches[account].push(next);
     for(const found of next.items){
      const due=candidateDue(found.candidate.deadline);
      workspaces[account].push({id:'task-'+found.id,title:found.candidate.title,description:found.candidate.description,course:found.candidate.course_or_project,source:'教学网',due:due.date?{date:due.date,precision:due.time?'datetime':'date',...(due.time?{time:due.time}:{})}:null,status:'not_started',plans:[],subtasks:[]});taskVersion++;
     }
    }
    records.push({request_id:source.request.request_id,label:source.request.records[0].label||'教学网通知',course:source.request.records[0].course_or_project||'',state:failed?'failed':'succeeded',added:existing?0:next.items.length,seconds:1,error:failed?{code:'agent_timeout',message:'识别服务连接失败或超时',retryable:true}:null});
   }
   const counts=Object.fromEntries(['queued','running','succeeded','failed','incomplete','cancelled','interrupted'].map(name=>[name,records.filter(record=>record.state===name).length]));
   const run={contract_version:'source-sync/0.1',run_id:'sync-run-'+runs[account].length,operation_id:body.operation_id,sources:['teaching_web'],trigger:'manual',parent_run_id:null,state:counts.failed?'partial_success':'succeeded',revision:2,created_at:'2026-10-14T12:00:00Z',updated_at:'2026-10-14T12:00:01Z',skipped:0,records,counts:{...counts,total:records.length,skipped:0,added:records.reduce((sum,record)=>sum+record.added,0)},error:null};
   runs[account].unshift(run);return respond(run);
  }
  if(path==='/api/auth/profile')return respond({user:{id:account,name:body.name,email:account+'@test.local'}});
  if(path==='/api/auth/password')return respond({});
  throw new Error('unexpected request '+path);
 };
 const host={escapeHtml,icon:()=>'',toast:message=>messages.push(message),render(){},openDialog(html){dialog=html;},closeDialog(){dialog='';},getState:()=>state,setState:value=>state=value,onReviewStore:()=>state=store.readProjectedStore(),refresh:async()=>state=await store.refreshStore(),isDemo:()=>false};
 return {host,batch,batches,calls,messages,get dialog(){return dialog;},get state(){return state;},async login(who='A'){state=await store.authenticate('login',{email:who+'@test.local',password:'test-password'});},seedTask(task,who='A'){workspaces[who].push(structuredClone(task));},setVersion(value){taskVersion=value;},defer(){let resolve,ready;const wait=new Promise(r=>resolve=r),entered=new Promise(r=>ready=r);deferred={wait,ready};return {entered,release:resolve};}};
}

test('confirming a candidate without a checkbox sends reviewed plus both versions without fabricated time',async()=>{
 const f=fixture();await f.login();const ui=createImportUI(f.host);await ui.load();
 await ui.click({dataset:{importReview:'candidate-A'}});
 assert.doesNotMatch(f.dialog,/name="reviewed"|我已核对原文/);
 const form=fakeForm('review',{action:'create',title:'提交报告',description:'原文要求',course:'概率论',date:'2026-10-20',time:''},{candidate:'candidate-A'});
 await ui.submit(form);
 const call=f.calls.find(call=>call.path.endsWith('/resolve'));
 assert.deepEqual(call.body.draft.due,{date:'2026-10-20',precision:'date'});
 assert.equal(call.body.version,3);assert.equal(call.body.tasks_version,7);assert.equal(call.body.reviewed,true);
 assert.equal(f.calls.some(call=>call.path.includes('/planning/')),false);
 assert.equal(f.dialog,'');assert.ok(f.messages.includes('已加入任务'));
 assert.equal(call.body.operation.intent.kind,'review');assert.equal(call.body.operation.intent.candidateId,'candidate-A');
 assert.equal(f.calls.filter(call=>call.path==='/api/workspace').length,1,'manual review needs no follow-up workspace read');
});

test('a confirmed history candidate keeps its receipt count and opens the task with a live status',async t=>{
 const f=fixture();await f.login();const opened=[];f.host.openTask=id=>opened.push(id);
 const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 await ui.click({dataset:{importHistoryCategory:'review',importHistoryBatch:'request-A'}});
 assert.match(ui.render(),/sync-item-status-review">待核对/);
 assert.match(ui.render(),/class="sync-category sync-category-review"[^>]*data-import-history-category="review"/);
 await ui.click({dataset:{importHistoryItem:'0',importHistoryBatch:'request-A'}});
 await ui.submit(fakeForm('review',{action:'create',title:'提交报告',description:'原文要求',course:'概率论',date:'2026-10-20',time:''},{candidate:'candidate-A'}));
 assert.match(ui.render(),/待核对 1 项/);assert.doesNotMatch(ui.render(),/新增 1 项/);
 assert.match(ui.render(),/class="sync-category sync-category-success"[^>]*data-import-history-category="review"/);
 assert.match(ui.render(),/sync-item-status-muted">未完成/);
 const confirmedId=f.state.tasks[0].id;
 f.state.tasks[0].status='done';
 f.state.tasks[0].content_type='notice';
 assert.match(ui.render(),/sync-item-status-success">✓ 已完成/);
 assert.match(ui.render(),/<span class="notice-label">通知<\/span><span class="sync-result-title">/);
 await ui.click({dataset:{importHistoryItem:'0',importHistoryBatch:'request-A'}});
 assert.deepEqual(opened,[confirmedId]);
 f.state.trash=[f.state.tasks.pop()];
 assert.match(ui.render(),/>回收站<\/small>/);assert.doesNotMatch(ui.render(),/已移至|">未完成<|进行中/);
 f.state.trash=[];
 assert.match(ui.render(),/sync-item-status-muted">已移除/);assert.doesNotMatch(ui.render(),/已核对/);
 await ui.click({dataset:{importHistoryItem:'0',importHistoryBatch:'request-A'}});
 assert.equal(f.messages.at(-1),'这条任务或通知已移除，无法打开详情');
});

test('an unrelated workspace version change does not block a candidate creation',async()=>{
 const f=fixture();await f.login();const ui=createImportUI(f.host);await ui.load();await ui.click({dataset:{importReview:'candidate-A'}});
 f.setVersion(8);await f.host.refresh();
 const form=fakeForm('review',{action:'create',title:'报告',date:'2026-10-20',time:''},{candidate:'candidate-A'});
 await ui.submit(form);
 assert.equal(f.calls.filter(call=>call.path.endsWith('/resolve')).length,1);
 assert.equal(f.state.tasks[0].title,'报告');assert.equal(form.error.hidden,true);
});

test('independent history moves a reviewed category behind additions after confirmation',async t=>{
 const f=fixture();
 f.batches.A[0].items.push({...structuredClone(item),id:'auto-A',state:'applied',autoApplied:true});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 const order=()=>[...ui.render().matchAll(/data-import-history-category="([^"]+)"/g)].map(match=>match[1]);
 assert.deepEqual(order(),['review','added']);
 await ui.click({dataset:{importHistoryCategory:'review',importHistoryBatch:'request-A'}});
 await ui.click({dataset:{importHistoryItem:'0',importHistoryBatch:'request-A'}});
 await ui.submit(fakeForm('review',{action:'create',title:'提交报告',description:'原文要求',course:'概率论',date:'2026-10-20',time:''},{candidate:'candidate-A'}));
 assert.deepEqual(order(),['added','review']);
 assert.match(ui.render(),/class="sync-category sync-category-success"[^>]*data-import-history-category="review"/);
 assert.match(ui.render(),/data-import-history-category="review"[^>]*aria-expanded="true"/);
 assert.match(ui.render(),/新增 1 项/);assert.match(ui.render(),/待核对 1 项/);
});

test('a late review reread cannot replace another candidate draft',async()=>{
 const f=fixture();await f.login();
 const other=f.batch('A','another-request');other.items[0].id='another-candidate';other.items[0].candidate.title='另一项待核对任务';f.batches.A.push(other);
 const ui=createImportUI(f.host);await ui.load();await ui.click({dataset:{importReview:'candidate-A'}});
 let enter,release;const entered=new Promise(resolve=>enter=resolve),waiting=new Promise(resolve=>release=resolve);
 f.host.refresh=async()=>{enter();await waiting;};
 const oldForm=fakeForm('review',{});oldForm.isConnected=true;
 const rereading=ui.click({dataset:{importAction:'refresh-review'},closest:()=>oldForm});
 await entered;await ui.click({dataset:{importAction:'close'}});oldForm.isConnected=false;
 await ui.click({dataset:{importReview:'another-candidate'}});
 const draft=fakeForm('review',{action:'create',title:'保留这份新草稿',description:'仍在编辑',course:'概率论',date:'2026-10-20',time:''});
 ui.input({target:{dataset:{importField:'title'},closest:()=>draft}});
 const expected=f.dialog;assert.match(expected,/保留这份新草稿/);
 release();await rereading;
 assert.equal(f.dialog,expected);
});

test('review rereading locks its form and cannot reopen a dialog dismissed with Escape',async()=>{
 const f=fixture();await f.login();const ui=createImportUI(f.host);await ui.load();await ui.click({dataset:{importReview:'candidate-A'}});
 let enter,release;const entered=new Promise(resolve=>enter=resolve),waiting=new Promise(resolve=>release=resolve);
 f.host.refresh=async()=>{enter();await waiting;};
 const dialog={open:true},form=fakeForm('review',{});form.isConnected=true;form.closest=()=>dialog;
 const rereading=ui.click({dataset:{importAction:'refresh-review'},closest:()=>form});
 await entered;const locked=form.submit.disabled;
 dialog.open=false;f.host.closeDialog();release();await rereading;
 assert.equal(f.dialog,'');
 assert.equal(locked,true);
 assert.equal(form.submit.disabled,false);
});

test('a completed candidate save cannot close a different dialog opened while it was pending',async()=>{
 let enter,release;const entered=new Promise(resolve=>enter=resolve),waiting=new Promise(resolve=>release=resolve);
 const f=fixture({async intercept(path){if(path.endsWith('/resolve')){enter();await waiting;}}});await f.login();
 const ui=createImportUI(f.host);await ui.load();await ui.click({dataset:{importReview:'candidate-A'}});
 const form=fakeForm('review',{action:'create',title:'提交报告',description:'原文要求',course:'概率论',date:'2026-10-20',time:''},{candidate:'candidate-A'});form.isConnected=true;
 const saving=ui.submit(form);await entered;form.isConnected=false;f.host.openDialog('<form>另一个窗口的草稿</form>');
 release();await saving;
 assert.equal(f.dialog,'<form>另一个窗口的草稿</form>');
 assert.equal(f.state.tasks.length,1);
 assert.ok(f.messages.includes('已加入任务'));
});

test('ignored candidates can be restored using the newest candidate version',async()=>{
 const f=fixture();await f.login();const ui=createImportUI(f.host);await ui.load();
 await ui.click({dataset:{importIgnore:'candidate-A'}});
 assert.match(ui.render(),/已忽略/);
 await ui.click({dataset:{importReopen:'candidate-A'}});
 const calls=f.calls.filter(call=>call.path.endsWith('/resolve'));
 assert.deepEqual(calls.map(call=>({action:call.body.action,version:call.body.version})),[{action:'ignore',version:3},{action:'reopen',version:4}]);
 assert.ok(calls.every(call=>call.body.operation.intent.kind==='review'));
 assert.match(ui.render(),/data-import-review="candidate-A"/);
});

test('teaching collection starts a background run and reads its server-created tasks without planning',async()=>{
 const f=fixture();await f.login();const ui=createImportUI(f.host);await ui.load();
 await ui.click({dataset:{importSource:'teaching'}});await new Promise(r=>setImmediate(r));await ui.click({dataset:{importAction:'sync'}});
 const sync=f.calls.find(call=>call.path==='/api/sources/sync-runs'&&call.method==='POST');assert.deepEqual(sync.body.sources,['teaching_web']);assert.equal(sync.body.consent,true);
 assert.equal(f.calls.filter(call=>call.path==='/api/recognition/batches'&&call.method==='POST').length,0);
 assert.equal(f.calls.filter(call=>call.path.endsWith('/resolve')).length,0);
 assert.equal(f.host.getState().tasks.length,2);
 assert.equal(f.calls.some(call=>call.path.includes('/planning/')),false);
 assert.match(ui.render(),/导入完成/);
});

test('an old account response cannot restore another account’s candidates or connection',async()=>{
 const f=fixture();await f.login();const ui=createImportUI(f.host),pending=f.defer(),loading=ui.load();await pending.entered;
 const old=f.calls.findLast(call=>call.path==='/api/recognition/batches');
 await f.login('B');assert.equal(old.signal.aborted,true);pending.release();await loading;await ui.load();
 const html=ui.render();assert.doesNotMatch(html,/A 私有任务|A-campus/);assert.match(html,/B 私有任务/);
 await ui.click({dataset:{importSource:'teaching'}});assert.match(ui.render(),/B-campus/);
});

test('task-list readiness resets with the account and ignores an old pending read',async()=>{
 const f=fixture();await f.login();const ui=createImportUI(f.host);
 assert.equal(ui.taskReviewsReady(),false);
 const pending=f.defer(),reading=ui.loadTaskReviews();await pending.entered;
 assert.equal(ui.taskReviewsReady(),false);
 await f.login('B');pending.release();await reading;
 assert.equal(ui.taskReviewsReady(),false);
 assert.deepEqual(ui.getReviewItems(),[]);
 await ui.loadTaskReviews();
 assert.equal(ui.taskReviewsReady(),true);
 assert.equal(ui.getReviewItems()[0].candidate.title,'B 私有任务');
 ui.reset();assert.equal(ui.taskReviewsReady(),false);
});

test('demo text submit stays local',async()=>{
 const f=fixture();await f.login();const ui=createImportUI({...f.host,isDemo:()=>true});const before=f.calls.length;
 await ui.submit(fakeForm('text',{text:'示例通知',published:'2026-10-14T12:00:00'}));
 assert.equal(f.calls.length,before);assert.match(f.messages.at(-1),/示例预览暂不发送/);
});

test('account login survives its own reset and replaces the root account state',async()=>{
 const f=fixture();await f.login();const ui=createAccountUI(f.host),form=fakeForm('',{email:'B@test.local',password:'test-password'});
 form.dataset={accountForm:'login'};await ui.submit(form);
 assert.equal(store.session.user.id,'B');assert.ok(f.messages.includes('已登录'));assert.equal(form.submit.disabled,false);
 await ui.click({dataset:{accountAction:'profile'}});
 assert.match(f.dialog,/data-account-form="profile"/);
 const profile=fakeForm('',{name:'新昵称'});profile.dataset={accountForm:'profile'};await ui.submit(profile);
 assert.equal(store.session.user.name,'新昵称');assert.ok(f.messages.includes('昵称已更新'));
});

test('password mismatch is visible and does not send a request',async()=>{
 const f=fixture();await f.login();const ui=createAccountUI(f.host),form=fakeForm('',{currentPassword:'old',newPassword:'new-password',confirmPassword:'different'});
 form.dataset={accountForm:'password'};const before=f.calls.length;await ui.submit(form);
 assert.equal(f.calls.length,before);assert.match(form.error.textContent,/不一致/);assert.equal(form.error.hidden,false);
});

test('account saves retain their result without closing a replacement dialog',async()=>{
 for(const kind of ['profile','password']){
  let enter,release;const entered=new Promise(resolve=>enter=resolve),waiting=new Promise(resolve=>release=resolve);
  const f=fixture({async intercept(path){if(path==='/api/auth/'+kind){enter();await waiting;}}});await f.login();
  const ui=createAccountUI(f.host);await ui.click({dataset:{accountAction:kind}});
  const values=kind==='profile'?{name:'保存的新昵称'}:{currentPassword:'old-password',newPassword:'new-password',confirmPassword:'new-password'};
  const form=fakeForm('',values);form.dataset={accountForm:kind};form.isConnected=true;
  const saving=ui.submit(form);await entered;form.isConnected=false;f.host.openDialog('<form>保留其他窗口的草稿</form>');
  release();await saving;
  assert.equal(f.dialog,'<form>保留其他窗口的草稿</form>');
  assert.ok(f.messages.includes(kind==='profile'?'昵称已更新':'密码已更新'));
  if(kind==='profile')assert.equal(store.session.user.name,'保存的新昵称');
 }
});

test('real teaching workspace views become identity-only server run requests',()=>{
 for(const fixture of teachingCases){
  assert.deepEqual(buildRecognitionRequest(fixture.request),fixture.run,fixture.name);
  const edited={...fixture.request,records:[{text:'客户端修改的正文',password:'not-to-be-sent'}],unexpected:'drop-this'};
  assert.deepEqual(buildRecognitionRequest(edited),fixture.run);
 }
 const manual=buildTextImport('文本通知','2026-10-14T12:00:00','manual');
 assert.deepEqual(buildRecognitionRequest(manual),manual);
 assert.throws(()=>buildRecognitionRequest({contract_version:'teaching-workspace/0.1',records:[]}),/重新采集/);
});

test('real teaching candidates retain date-only, absent, and unknown-year deadlines',()=>{
 const values={action:'create',title:'核对后的任务',description:'',course:''};
 const dateOnly=teachingCase('date-only').result.tasks[0];
 assert.deepEqual(candidateDue(dateOnly.deadline),{date:'2026-10-23',time:''});
 assert.deepEqual(buildCandidateResolution({version:1,candidate:dateOnly},{...values,...candidateDue(dateOnly.deadline)},[],2).draft.due,{date:'2026-10-23',precision:'date'});
 for(const name of ['no-deadline','unknown-year']){
  const candidate=teachingCase(name).result.tasks[0];
  assert.deepEqual(candidateDue(candidate.deadline),{date:'',time:''},name);
  assert.equal(buildCandidateResolution({version:1,candidate},{...values,...candidateDue(candidate.deadline)},[],2).draft.due,null);
 }
 assert.equal(teachingCase('unknown-year').result.tasks[0].needs_review,true);
 assert.equal(teachingCase('unknown-year').result.tasks[0].deadline.value,null);
});

test('a teaching run with two server-created tasks refreshes both as normal tasks',async()=>{
 const source=teachingCase('two-tasks'),f=fixture({syncCases:[source]});await f.login();
 const ui=createImportUI(f.host);await ui.load();await ui.click({dataset:{importSource:'teaching'}});await new Promise(r=>setImmediate(r));await ui.click({dataset:{importAction:'sync'}});
 const html=ui.render();
 assert.doesNotMatch(html.split('class="import-results"')[1],/已处理 ·|:storage:/);
 assert.equal(f.calls.filter(call=>call.path.endsWith('/resolve')).length,0);
 assert.equal(f.host.getState().tasks.length,2);
 assert.ok(f.host.getState().tasks.every(task=>task.status==='todo'));
 assert.doesNotMatch(html,/data-import-review="[^"]+:storage:/);
});

test('retrying a saved teaching failure outside background runs sends its identity and applies clear results through the backend',async()=>{
 const source=teachingCase('date-only'),f=fixture({syncCases:[source]});
 f.batches.A.push({request:structuredClone(source.request),result:{...structuredClone(source.result),status:'failed',tasks:[],errors:[{code:'agent_timeout',message:'agent_timeout',retryable:true}]},items:[]});
 await f.login();const ui=createImportUI(f.host);await ui.load();await ui.click({dataset:{importSource:'teaching'}});
 const html=ui.render();
 assert.match(html,/历史导入 · 1/);assert.doesNotMatch(html,/历史导入 · 识别未完成/);
 assert.ok(html.includes(`data-import-history-retry="${source.run.request_id}"`));
 await ui.click({dataset:{importHistoryCategory:'error',importHistoryBatch:source.run.request_id}});
 await ui.click({dataset:{importHistoryItem:'0',importHistoryBatch:source.run.request_id}});
 assert.match(ui.render(),/任务识别未完成/);
 assert.doesNotMatch(html.split('class="import-results"')[1],/import-failure|data-import-retry/);
 await new Promise(r=>setImmediate(r));
 await ui.click({dataset:{importHistoryRetry:source.run.request_id}});
 const calls=f.calls.filter(call=>['/api/recognition/batches','/api/recognition/retry'].includes(call.path)&&call.method==='POST');
 assert.deepEqual(calls.map(call=>({path:call.path,body:call.body})),[{path:'/api/recognition/retry',body:source.run}]);
 const automatic=f.calls.filter(call=>call.path.endsWith('/resolve'));
 assert.equal(automatic.length,1);assert.deepEqual(automatic[0].body,{action:'create',auto_apply:true,version:1});
 assert.equal(f.host.getState().tasks.length,1);assert.equal(f.calls.some(call=>call.path.includes('/planning/')),false);
 await ui.click({dataset:{importHistoryRetry:source.run.request_id}});
 assert.equal(f.calls.filter(call=>call.path.endsWith('/resolve')).length,1);assert.equal(f.host.getState().tasks.length,1);
});

test('hidden sync failures cannot reappear or retry through legacy history while independent failures remain usable',async t=>{
 const managed=teachingCase('date-only'),legacy=teachingCase('no-deadline');
 const f=fixture({syncCases:[managed,legacy]});
 for(const [source,sourceSyncManaged] of [[managed,true],[legacy,false]])f.batches.A.push({
  request:structuredClone(source.request),result:{...structuredClone(source.result),status:'failed',tasks:[],errors:[{code:'agent_timeout',message:'agent_timeout',retryable:true}]},items:[],sourceSyncManaged,
 });
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 await ui.click({dataset:{importSource:'teaching'}});await new Promise(r=>setImmediate(r));
 const html=ui.render();
 assert.match(html,/历史导入 · 1/);assert.doesNotMatch(html,/历史导入 · 识别未完成/);
 assert.doesNotMatch(html,new RegExp(`data-import-retry="${managed.run.request_id}"`));
 assert.ok(html.includes(`data-import-history-retry="${legacy.run.request_id}"`));
 assert.match(html,/data-import-review="candidate-A"/);
 await ui.click({dataset:{importRetry:managed.run.request_id}});
 assert.equal(f.calls.filter(call=>call.path==='/api/recognition/retry'&&call.method==='POST').length,0);
 await ui.click({dataset:{importHistoryRetry:legacy.run.request_id}});
 const retries=f.calls.filter(call=>call.path==='/api/recognition/retry'&&call.method==='POST');
 assert.equal(retries.length,1);assert.equal(retries[0].body.request_id,legacy.run.request_id);
});

test('sync runs and independent recognition batches share one history with in-batch errors',async t=>{
 const legacy=teachingCase('date-only'),run=syncRun({id:'sync:visible',added:1});
 const f=fixture({intercept(path,body,method){if(path==='/api/sources/sync-runs'&&method==='GET')return {contract_version:'source-sync/0.1',runs:[run]};}});
 f.batches.A.push({request:structuredClone(legacy.request),result:{...structuredClone(legacy.result),status:'failed',tasks:[],errors:[{code:'agent_timeout',message:'agent_timeout',retryable:true}]},items:[]});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 await ui.click({dataset:{importSource:'teaching'}});await ui.loadSourceSync();await new Promise(r=>setImmediate(r));
 const html=ui.render();
 assert.equal((html.match(/<summary>历史导入/g)||[]).length,1);assert.match(html,/历史导入 · 2/);
 assert.match(html,/新增 1 项/);assert.match(html,/错误 1 条/);assert.doesNotMatch(html,/识别未完成|data-task-status|history-status/);
 await ui.toggle({target:{dataset:{sourceSyncHistory:''},open:true,isConnected:true}});
 await ui.click({dataset:{importHistoryCategory:'error',importHistoryBatch:legacy.run.request_id}});
 await ui.click({dataset:{importHistoryItem:'0',importHistoryBatch:legacy.run.request_id}});
 assert.match(ui.render(),/sync-problem/);assert.match(ui.render(),/data-error-feedback=/);
 await ui.load();assert.match(ui.render(),/data-source-sync-history open/);
 await ui.click({dataset:{importSource:'text'}});
 assert.doesNotMatch(ui.render(),/sync-category-sync:visible|data-import-history-batch-entry="synthetic:date-only"/);
});

test('records from one independent import remain one batch with candidates and errors',async t=>{
 const pending=teachingCase('date-only'),failed=teachingCase('no-deadline');
 const f=fixture({syncCases:[pending,failed]});
 f.batches.A=[
  {importId:'batch:shared',request:structuredClone(pending.request),result:structuredClone(pending.result),items:[{...structuredClone(item),id:'candidate-shared'}]},
  {importId:'batch:shared',request:structuredClone(failed.request),result:{...structuredClone(failed.result),status:'failed',tasks:[],errors:[{code:'agent_timeout',message:'agent_timeout',retryable:true}]},items:[]},
 ];
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 await ui.click({dataset:{importSource:'teaching'}});await new Promise(r=>setImmediate(r));
 assert.equal((ui.render().match(/data-import-history-batch-entry=/g)||[]).length,1);
 assert.match(ui.render(),/历史导入 · 1/);assert.match(ui.render(),/待核对 1 项/);assert.match(ui.render(),/错误 1 条/);
 await ui.click({dataset:{importHistoryCategory:'review',importHistoryBatch:'batch:shared'}});
 await ui.click({dataset:{importHistoryItem:'0',importHistoryBatch:'batch:shared'}});
 assert.match(f.dialog,/data-import-form="review"/);
 await ui.click({dataset:{importHistoryRetry:'batch:shared'}});
 const retries=f.calls.filter(call=>call.path==='/api/recognition/retry'&&call.method==='POST');
 assert.equal(retries.length,1);assert.equal(retries[0].body.request_id,failed.run.request_id);
});

test('configuration, credentials, and connection failures give different next steps',()=>{
 const cases=[
  ['教学网采集依赖未安装；请先在 crawler/ 执行 pnpm install','crawler_dependency',/暂时无法从教学网获取通知/],
  ['凭据加密依赖未安装；请安装 server/requirements.txt','credential_dependency',/无法保存教学网连接/],
  ['无法解密教学网凭据；请重新保存账号和密码','credential_storage',/重新保存账号和密码/],
  ['文本识别配置不可用，请检查当前环境的模型配置文件或环境变量中的模型配置与密钥','model_configuration',/需要维护人员处理/],
  ['教学网识别配置不可用，请检查当前环境的七牛云模型配置并重启后端','teaching_model_configuration',/需要维护人员处理/],
  ['教学网采集失败；请检查账号、密码、浏览器及校园网连接','teaching_connection',/核对账号和密码后重试/],
  ['无法连接服务，请检查后端','service_connection',/检查网络后重试/],
  ['模型请求排队已满或等待超时，请稍后重试；未开始模型调用','model_busy',/稍后重试/],
 ];
 for(const [message,kind,expected] of cases){const report=describeImportError({message,status:503});assert.equal(report.kind,kind);assert.match(report.message,expected);}
 assert.match(describeImportError({status:401,message:'请先登录'}).message,/重新登录/);
 const raw='调用失败 API_KEY=private-model-key Authorization: Bearer private-token password=campus-password';
 assert.doesNotMatch(JSON.stringify(describeImportError({status:502,message:raw})),/private-model-key|private-token|campus-password/);
});

test('a missing crawler component offers user guidance and an error report without installation commands',async()=>{
 const f=fixture({syncError:{status:503,message:'教学网采集依赖未安装；请先在 crawler/ 执行 pnpm install'}});await f.login();
 const ui=createImportUI(f.host);await ui.load();await ui.click({dataset:{importSource:'teaching'}});await new Promise(r=>setImmediate(r));await ui.click({dataset:{importAction:'sync'}});
 const html=ui.render(),main=html.match(/<p class="user-error-message">([^<]+)<\/p>/)?.[1];
 assert.match(main,/暂时无法从教学网获取通知.*维护人员处理/);
 assert.doesNotMatch(main,/crawler|pnpm|Node/);
 assert.match(html,/data-error-feedback=/);
 assert.doesNotMatch(html,/<details class="import-error-details"[^>]*\bopen\b/);
 assert.doesNotMatch(html,/pnpm install|server\/requirements/);
 assert.doesNotMatch(html,/采集服务尚未就绪/);
});

test('model configuration failures are actionable and never echo model credentials',async()=>{
 const f=fixture({recognitionError:{status:503,message:'文本识别配置不可用，请检查模型密钥 API_KEY=private-test-key'}});await f.login();
 const ui=createImportUI(f.host);await ui.load();await ui.submit(fakeForm('text',{text:'提交作业',published:'2026-10-14T12:00:00'}));
 const html=ui.render();assert.match(html,/任务识别暂时不可用.*维护人员处理/);
 assert.match(html,/反馈此问题/);assert.doesNotMatch(html,/private-test-key/);
});

test('account management opens the existing teaching connection form before visiting import',async t=>{
 const f=fixture();await f.login();
 const ui=createImportUI(f.host),account=createAccountUI(f.host);t.after(()=>ui.reset());
 await account.click({dataset:{accountAction:'open'}});
 assert.match(f.dialog,/aria-label="教学网账号管理"/);
 assert.match(f.dialog,/data-import-action="credentials"/);
 await ui.click({dataset:{importAction:'credentials'},textContent:'管理连接'});
 assert.match(f.dialog,/data-import-form="credentials"/);
 assert.match(f.dialog,/value="A-campus"/);
 assert.match(f.dialog,/data-import-action="remove-credentials"/);
 assert.equal(f.calls.filter(call=>call.path==='/api/sources/credentials').length,1);
 assert.equal(f.calls.some(call=>call.path==='/api/recognition/batches'),false);
});

test('closing account management during a credential read does not reopen its dialog',async t=>{
 let enter,release;const entered=new Promise(resolve=>enter=resolve),waiting=new Promise(resolve=>release=resolve);
 const f=fixture({async intercept(path){if(path==='/api/sources/credentials'){enter();await waiting;}}});await f.login();
 const ui=createImportUI(f.host);t.after(()=>ui.reset());
 const dialog={open:true},button={dataset:{importAction:'credentials'},textContent:'管理连接',isConnected:true,closest:()=>dialog};
 const reading=ui.click(button);await entered;
 assert.equal(button.disabled,true);
 dialog.open=false;f.host.closeDialog();release();await reading;
 assert.equal(f.dialog,'');assert.equal(button.disabled,false);
});

test('text and file entry do not request teaching credentials',async t=>{
 const f=fixture({intercept(path){
  if(path==='/api/materials/limits')return {limits:{asset_bytes:20971520,account_bytes:209715200}};
  if(path==='/api/materials/imports')return {jobs:[]};
 }});await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 assert.equal(f.calls.some(call=>call.path==='/api/sources/credentials'),false);
 await ui.click({dataset:{importSource:'files'}});await new Promise(resolve=>setImmediate(resolve));
 assert.equal(f.calls.some(call=>call.path==='/api/sources/credentials'),false);
 assert.doesNotMatch(ui.render(),/id="material-files"[^>]*disabled/);
});

test('a slow teaching credential read cannot lock text drafting or file selection',async t=>{
 const gate=heldRequest();t.after(gate.release);
 const f=fixture({async intercept(path){
  if(path==='/api/sources/credentials'){await gate.wait();return {configured:true,username:'A-campus'};}
  if(path==='/api/materials/limits')return {limits:{asset_bytes:20971520,account_bytes:209715200}};
  if(path==='/api/materials/imports')return {jobs:[]};
 }});await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 const reading=ui.click({dataset:{importSource:'teaching'}});await gate.entered;
 await ui.click({dataset:{importSource:'text'}});
 ui.input({target:{id:'import-text',value:'下一段草稿'}});
 assert.match(ui.render(),/>下一段草稿<\/textarea>/);
 assert.doesNotMatch(ui.render(),/id="import-(?:text|published)"[^>]*disabled/);
 await ui.click({dataset:{importSource:'files'}});
 assert.doesNotMatch(ui.render(),/id="material-files"[^>]*disabled/);
 gate.release();await reading;
});

test('teaching read errors remain scoped and may retry without clearing a text draft',async t=>{
 let failed=false;
 const f=fixture({intercept(path){if(path==='/api/sources/credentials'&&!failed){failed=true;throw new Error('合成连接读取失败');}}});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 ui.input({target:{id:'import-text',value:'保留的文本草稿'}});
 await ui.click({dataset:{importSource:'teaching'}});
 assert.match(ui.render(),/data-import-action="refresh-credentials"/);
 await ui.click({dataset:{importSource:'text'}});
 assert.match(ui.render(),/>保留的文本草稿<\/textarea>/);
 assert.doesNotMatch(ui.render(),/合成连接读取失败|data-import-action="refresh-credentials"/);
 await ui.click({dataset:{importSource:'teaching'}});
 assert.match(ui.render(),/A-campus/);
});

test('a late credential response cannot replace the next account connection state',async t=>{
 const gate=heldRequest();t.after(gate.release);let readingA=true;
 const f=fixture({async intercept(path){if(path==='/api/sources/credentials'&&readingA){readingA=false;await gate.wait();return {configured:true,username:'A-old-campus'};}}});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 const reading=ui.click({dataset:{importSource:'teaching'}});await gate.entered;
 await f.login('B');await ui.load();await ui.click({dataset:{importSource:'teaching'}});
 assert.match(ui.render(),/B-campus/);
 gate.release();await reading;
 assert.match(ui.render(),/B-campus/);assert.doesNotMatch(ui.render(),/A-old-campus/);
});

test('failed candidate reads leave text drafting and independent teaching reads available',async t=>{
 const f=fixture({intercept(path){if(path==='/api/recognition/batches')throw new Error('合成候选读取失败');}});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 assert.equal(ui.taskReviewsReady(),true);assert.match(ui.taskReviewsStatus(),/重试读取待核对/);
 ui.input({target:{id:'import-text',value:'候选失败后仍可编辑'}});
 assert.match(ui.render(),/>候选失败后仍可编辑<\/textarea>/);
 assert.doesNotMatch(ui.render(),/id="import-(?:text|published)"[^>]*disabled/);
 await ui.click({dataset:{importSource:'teaching'}});assert.match(ui.render(),/A-campus/);
});

test('pending text submission captures its payload and preserves a newer editable draft',async t=>{
 const gate=heldRequest();t.after(gate.release);
 const f=fixture({async intercept(path,body,method){if(path==='/api/recognition/text-jobs'&&method==='POST'){
  await gate.wait();return {contract_version:'text-import-jobs/0.1',jobs:[{request_id:body.request_id,state:'recognizing',attempt:1,created_at:'2026-10-23T01:00:00Z',updated_at:'2026-10-23T01:00:00Z',error:null}]};
 }}});await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 const submitting=ui.submit(fakeForm('text',{text:'第一段已提交通知',published:'2026-10-23T09:00:00'}));await gate.entered;
 ui.input({target:{id:'import-text',value:'第二段未提交草稿'}});
 ui.input({target:{id:'import-published',value:'2026-10-24T10:30:00'}});
 assert.doesNotMatch(ui.render(),/id="import-(?:text|published)"[^>]*disabled/);
 assert.match(ui.render(),/<button class="btn primary" type="submit" disabled/);
 gate.release();await submitting;
 assert.match(ui.render(),/>第二段未提交草稿<\/textarea>/);
 assert.match(ui.render(),/value="2026-10-24T10:30:00"/);
 assert.match(ui.render(),/<button class="btn primary" type="submit" disabled/);
 const post=f.calls.find(call=>call.path==='/api/recognition/text-jobs'&&call.method==='POST');
 assert.equal(post.body.records[0].text,'第一段已提交通知');
 assert.equal(post.body.records[0].published_at.value,'2026-10-23T09:00:00+08:00');
});

test('a rejected text submission leaves the newer draft untouched',async t=>{
 const gate=heldRequest();t.after(gate.release);
 const f=fixture({async intercept(path,body,method){if(path==='/api/recognition/text-jobs'&&method==='POST'){await gate.wait();throw new Error('合成提交失败');}}});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 const submitting=ui.submit(fakeForm('text',{text:'失败的旧提交',published:'2026-10-23T09:00:00'}));await gate.entered;
 ui.input({target:{id:'import-text',value:'新的待提交通知'}});gate.release();await submitting;
 assert.match(ui.render(),/>新的待提交通知<\/textarea>/);
 assert.doesNotMatch(ui.render(),/id="import-text"[^>]*disabled/);
});

test('credential storage errors remain visible in the connection dialog',async()=>{
 const f=fixture({credentialError:{status:503,message:'凭据加密依赖未安装；请安装 server/requirements.txt'}});await f.login();
 const ui=createImportUI(f.host);await ui.load();await ui.click({dataset:{importAction:'credentials'}});
 const form=fakeForm('credentials',{username:'campus-user',password:'campus-password'});
 await ui.submit(form);assert.match(form.error.textContent,/无法保存教学网连接/);assert.equal(form.error.hidden,false);
 assert.doesNotMatch(form.error.textContent,/campus-user|campus-password/);
});

test('refreshing candidates prevents a concurrent ignore from being overwritten by an old read',async()=>{
 const f=fixture();await f.login();const ui=createImportUI(f.host);await ui.load();
 const gate=f.defer(),reading=ui.load();await gate.entered;
 const disabled=/data-import-ignore="candidate-A" disabled/.test(ui.render());
 await ui.click({dataset:{importIgnore:'candidate-A'}});
 const premature=f.calls.filter(call=>call.path.endsWith('/resolve')).length;
 gate.release();await reading;
 await ui.click({dataset:{importIgnore:'candidate-A'}});
 assert.equal(disabled,true);
 assert.equal(premature,0);
 assert.doesNotMatch(ui.render(),/data-import-review="candidate-A"/);
 assert.match(ui.render(),/data-import-reopen="candidate-A"/);
});

test('a delayed ordinary refresh cannot replace newer background recognition results',async()=>{
 const {syncRun}=await import('./sync-fixtures.js');
 const f=fixture({intercept(path,body,method){
  if(path==='/api/sources/sync-runs'&&method==='GET')return {contract_version:'source-sync/0.1',runs:[syncRun()]};
 }});
 await f.login();const ui=createImportUI(f.host);await ui.load();
 const gate=f.defer(),reading=ui.load();await gate.entered;
 Object.assign(f.batches.A[0].items[0],{state:'ignored',version:4});
 await ui.loadSourceSync();
 gate.release();await reading;
 assert.doesNotMatch(ui.render(),/data-import-review="candidate-A"/);
 assert.match(ui.render(),/data-import-reopen="candidate-A"/);
});

test('active teaching sync permits navigation, text recognition and candidate review but not another sync',async(t)=>{
 const {syncRun}=await import('./sync-fixtures.js');
 const f=fixture({intercept(path,body,method){
  if(path==='/api/sources/sync-runs'&&method==='GET')return {contract_version:'source-sync/0.1',runs:[syncRun({state:'recognizing',states:['running']})]};
  if(path.endsWith('/stop'))return syncRun({state:'stopped',states:['interrupted']});
 }});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();await ui.loadSourceSync();
 await ui.click({dataset:{importSource:'teaching'}});await new Promise(r=>setImmediate(r));
 let html=ui.render();
 assert.match(html,/data-import-action="sync" >.*停止导入/);
 assert.match(html,/data-import-action="credentials" disabled/);
 assert.doesNotMatch(html,/data-import-(?:review|ignore)="candidate-A" disabled/);
 for(const name of ['text','files','teaching']) {
  await ui.click({dataset:{importSource:name}});
  if(name==='text')assert.match(ui.render(),/data-import-form="text"/);
  if(name==='files')assert.match(ui.render(),/id="material-files"/);
 }
 await ui.click({dataset:{importReview:'candidate-A'}});assert.match(f.dialog,/核对任务/);
 const form=fakeForm('review',{action:'create',title:'提交报告',description:'明确要求',course:'概率论',date:'2026-10-20',time:''},{candidate:'candidate-A'});
 await ui.submit(form);assert.equal(f.state.tasks.length,1);assert.equal(f.dialog,'');
 await ui.submit(fakeForm('text',{text:'独立文本识别',published:'2026-10-14T12:00:00'}));
 await ui.click({dataset:{importAction:'sync'}});
 assert.equal(f.calls.filter(c=>c.path==='/api/recognition/text-jobs'&&c.method==='POST').length,1);
 assert.equal(f.calls.filter(c=>c.path==='/api/sources/sync-runs'&&c.method==='POST').length,0);
 assert.equal(f.calls.filter(c=>c.path.endsWith('/stop')).length,1);
});

test('a delayed background read cannot resurrect a candidate resolved during sync',async(t)=>{
 const {syncRun}=await import('./sync-fixtures.js');
 const f=fixture({intercept(path,body,method){
  if(path==='/api/sources/sync-runs'&&method==='GET')return {contract_version:'source-sync/0.1',runs:[syncRun({state:'recognizing',states:['running']})]};
 }});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 const gate=f.defer(),reading=ui.loadSourceSync();t.after(gate.release);await gate.entered;
 await ui.click({dataset:{importIgnore:'candidate-A'}});
 gate.release();await reading;
 assert.doesNotMatch(ui.render(),/data-import-review="candidate-A"/);
 assert.match(ui.render(),/data-import-reopen="candidate-A"/);
 assert.doesNotMatch(ui.render(),/导入结果已保存，刷新失败/);
});

test('a delayed file-job refresh cannot resurrect an ignored candidate',async t=>{
 const f=fixture({intercept(path){
  if(path==='/api/materials/limits')return {limits:{asset_bytes:20971520,account_bytes:209715200}};
  if(path==='/api/materials/imports')return {jobs:[{job_id:'file-one',status:'succeeded',items:[]}]};
 }});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 const gate=f.defer();t.after(gate.release);
 await ui.click({dataset:{importSource:'files'}});await gate.entered;
 await ui.click({dataset:{importIgnore:'candidate-A'}});
 gate.release();await new Promise(resolve=>setImmediate(resolve));
 assert.doesNotMatch(ui.render(),/data-import-review="candidate-A"/);
 assert.match(ui.render(),/data-import-reopen="candidate-A"/);
});

test('submission directory is available without background reads before it opens',async t=>{
 const f=fixture();await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 await ui.click({dataset:{importSource:'teaching'}});await new Promise(resolve=>setImmediate(resolve));
 assert.match(ui.render(),/data-import-action="submissions">作业与提交状态/);
 assert.equal(f.calls.filter(call=>call.path.startsWith('/api/sources/submissions')).length,0);
});

test('candidate confirmation stages different items continuously and rejects duplicate clicks',async t=>{
 const gate=heldRequest();let held=false;
 const f=fixture({async intercept(path){if(path.endsWith('/resolve')&&!held){held=true;await gate.wait();}}});
 const other=f.batch('A','second-request');other.items[0].id='candidate-second';f.batches.A.push(other);
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());t.after(gate.release);await ui.load();
 const draft={title:'立即显示的任务',notes:'合成内容',course:'合成课程',due:'2026-10-25',dueTime:'',reviewVersion:3};
 const first=ui.confirmTask('candidate-A',draft,true);
 const staged=await first.staged;await gate.entered;
 assert.equal(staged.id,first.taskId);assert.equal(staged.status,'done');
 assert.equal(f.state.tasks[0].id,first.taskId);assert.equal(ui.isReviewBusy('candidate-A'),false);assert.equal(ui.isReviewBusy(),false);
 await assert.rejects(ui.confirmTask('candidate-A',draft),/候选已变化/);
 const second=ui.confirmTask('candidate-second',{...draft,title:'连续确认的另一项'},false);
 const next=await second.staged;
 assert.equal(next.id,second.taskId);assert.notEqual(next.id,staged.id);
 assert.equal(f.state.tasks.length,2);assert.equal(ui.getReviewItems().length,0);
 assert.equal(f.calls.filter(call=>call.path.endsWith('/resolve')).length,1,'the second operation stages while the first network request waits');
 gate.release();const saved=await Promise.all([first,second]);
 assert.deepEqual(saved.map(task=>task.id),[first.taskId,second.taskId]);
 assert.equal(f.state.tasks.length,2);assert.equal(ui.isReviewBusy('candidate-A'),false);
});

test('a review form closes after durable staging and another candidate remains usable',async t=>{
 const gate=heldRequest();let held=false;
 const f=fixture({async intercept(path){if(path.endsWith('/resolve')&&!held){held=true;await gate.wait();}}});
 const other=f.batch('A','second-request');other.items[0].id='candidate-second';f.batches.A.push(other);
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());t.after(gate.release);await ui.load();
 await ui.click({dataset:{importReview:'candidate-A'}});
 const form=fakeForm('review',{action:'create',title:'第一项',description:'',course:'',date:'',time:''},{candidate:'candidate-A'});
 const first=ui.submit(form);await gate.entered;await new Promise(resolve=>setImmediate(resolve));
 assert.equal(f.dialog,'');assert.equal(f.state.tasks[0].title,'第一项');
 await ui.click({dataset:{importReview:'candidate-second'}});
 assert.match(f.dialog,/data-candidate="candidate-second"/);
 const second=ui.submit(fakeForm('review',{action:'create',title:'第二项',description:'',course:'',date:'',time:''},{candidate:'candidate-second'}));
 await new Promise(resolve=>setImmediate(resolve));
 assert.equal(ui.isReviewBusy(),false);
 gate.release();await Promise.all([first,second]);
 assert.deepEqual(f.state.tasks.map(task=>task.title),['第一项','第二项']);
});

test('candidate state overlays a stale reread after acknowledgement',async t=>{
 const gate=heldRequest();
 const f=fixture({async intercept(path){if(path.endsWith('/resolve'))await gate.wait();}});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());t.after(gate.release);await ui.load();
 const saving=ui.confirmTask('candidate-A',{title:'保留已经核对的任务',reviewVersion:3});await saving.staged;await gate.entered;
 const stale=f.defer(),reading=ui.loadTaskReviews();t.after(stale.release);await stale.entered;
 gate.release();await saving;stale.release();await reading;
 assert.equal(ui.getReviewItems().length,0);assert.equal(f.state.tasks.length,1);
 assert.doesNotMatch(ui.render(),/data-import-review="candidate-A"/);
});

test('failed review acknowledgement retains the staged task and retries its same operation identity',async t=>{
 let failed=false;
 const f=fixture({intercept(path){if(path.endsWith('/resolve')&&!failed){failed=true;throw new TypeError('synthetic network failure');}}});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 const saving=ui.confirmTask('candidate-A',{title:'网络恢复后保存',reviewVersion:3});
 const staged=await saving.staged;await assert.rejects(saving,/无法连接服务/);
 assert.equal(f.state.tasks[0].id,staged.id);assert.equal(ui.getReviewItems().length,0);assert.equal(ui.isReviewBusy('candidate-A'),true);
 assert.equal(store.session.sync,'error');
 await store.retrySave();
 const calls=f.calls.filter(call=>call.path.endsWith('/resolve'));
 assert.equal(calls.length,2);assert.equal(calls[0].body.operation.id,calls[1].body.operation.id);
 assert.equal(calls[1].body.operation.intent.newTaskId,staged.id);
 assert.equal(f.state.tasks.length,1);assert.equal(store.session.sync,'saved');assert.equal(ui.isReviewBusy('candidate-A'),false);
});

test('a local staging failure leaves the candidate available and sends no resolve request',async t=>{
 const f=fixture();await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 const available=globalThis.indexedDB;globalThis.indexedDB=undefined;
 try {
  const saving=ui.confirmTask('candidate-A',{title:'不可丢失的操作',reviewVersion:3});
  await assert.rejects(saving.staged,/无法保存本地/);await assert.rejects(saving,/无法保存本地/);
 } finally {globalThis.indexedDB=available;}
 assert.equal(f.calls.some(call=>call.path.endsWith('/resolve')),false);
 assert.equal(f.state.tasks.length,0);assert.equal(ui.getReviewItems().length,1);assert.equal(ui.isReviewBusy('candidate-A'),false);
});


test('editing a target before review submission retains the draft and offers rereading',async t=>{
 const f=fixture();f.seedTask({id:'target',title:'原目标',description:'原说明',course:'合成课程',due:null,status:'not_started',plans:[],subtasks:[]});
 Object.assign(f.batches.A[0].items[0].candidate,{notice_type:'update',target_reference:'target'});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();await ui.click({dataset:{importReview:'candidate-A'}});
 f.state.tasks.find(task=>task.id==='target').notes='另一个编辑刚修改的说明';
 const form=fakeForm('review',{action:'update',target_id:'target',title:'拟更新名称',description:'拟更新说明',course:'合成课程',date:'',time:''},{candidate:'candidate-A'});
 await ui.submit(form);
 assert.equal(f.calls.some(call=>call.path.endsWith('/resolve')),false);
 assert.equal(form.error.hidden,false);assert.equal(form.retry.hidden,false);assert.match(f.dialog,/核对任务/);
});

test('manual update postpone and cancel all use the durable review queue',async t=>{
 for(const action of ['update','postpone','cancel']){
  const f=fixture();f.seedTask({id:'target',title:'原目标',description:'原说明',course:'合成课程',due:{date:'2026-10-24',precision:'date'},status:'not_started',plans:[],subtasks:[]});
  Object.assign(f.batches.A[0].items[0].candidate,{notice_type:action,target_reference:'target'});
  await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();await ui.click({dataset:{importReview:'candidate-A'}});
  await ui.submit(fakeForm('review',{action,target_id:'target',title:'已核对名称',description:'已核对说明',course:'合成课程',date:'2026-10-26',time:''},{candidate:'candidate-A'}));
  const call=f.calls.find(call=>call.path.endsWith('/resolve'));
  assert.equal(call.body.operation.intent.kind,'review');assert.equal(call.body.operation.intent.action,action);
  assert.equal(call.body.operation.intent.targetId,'target');assert.equal(call.body.operation.intent.expectedTarget.title,'原目标');
  if(action==='cancel')assert.equal(f.state.tasks.length,0);
  else {
   assert.equal(f.state.tasks[0].due,'2026-10-26');
   assert.equal(f.state.tasks[0].title,action==='update'?'已核对名称':'原目标');
  }
  assert.equal(ui.getReviewItems().length,0);assert.equal(f.calls.filter(call=>call.path==='/api/workspace').length,1);
 }
});
