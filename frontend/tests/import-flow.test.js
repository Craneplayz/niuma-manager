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
const {renderSettingsPage}=await import('../src/settings-page.js');
const {createImportUI,buildRecognitionRequest,describeImportError}=await import('../src/import-ui.js');
const {buildTextImport,shanghaiNow}=await import('../src/quick-import-data.js');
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
 let account='A',state,dialog='',calls=[],messages=[],batches={A:[],B:[]},taskVersion=7,deferred=null,workspaces={A:[],B:[]},teachingFailed=false,runs={A:[],B:[]},operations={A:new Map(),B:new Map()};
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
  if(path==='/api/workspace')return respond({tasks:{version:taskVersion,value:workspaces[account]}});
  if (path === '/api/sources/sync-schedule') return respond({contract_version:'source-sync/0.1', enabled:false, available:true, interval_minutes:180, revision:0});
  if(path==='/api/sources/credentials'){if(method==='POST'&&scenario.credentialError)return reject(scenario.credentialError);return respond({configured:true,username:account+'-campus'});}
  if(path==='/api/recognition/text-jobs'&&method==='GET')return respond({jobs:[]});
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
    for (const result of next.items) {
    result.state='applied';
    workspaces[account].push({id:result.id,title:result.candidate.title,status:'not_started',recognitionHistory:[{storageId:result.id,action:'create'}]});
   }
  }else next={request:body,result:{status:'success'},items:[]};
   batches[account]=batches[account].filter(batch=>batch.request.request_id!==next.request.request_id);batches[account].push(next);return respond(batches[account]);
  }
  if(path==='/api/tasks/reconcile')return respond({applied:body.operations.filter(operation=>operations[account].has(operation.id)).map(operation=>operation.id),tasks:{value:workspaces[account],version:taskVersion},candidates:batches[account].flatMap(batch=>batch.items).map(({id,state,version})=>({id,state,version})),generation:0});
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
      const due={date:found.candidate.deadline.precision==='date' ? found.candidate.deadline.value : null};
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
 const host={escapeHtml,icon:()=>'',toast:message=>messages.push(message),render(){},openDialog(html){dialog=html;},closeDialog(){dialog='';},getState:()=>state,setState:value=>state=value,onReviewStore:()=>state=store.readProjectedStore(),refresh:async()=>state=await store.refreshStore(),isDemo:()=>false,importSource:'teaching',getImportSource(){return this.importSource;},confirm:async()=>scenario.confirm?.()??true};
 return {host,batch,batches,calls,messages,get dialog(){return dialog;},get state(){return state;},async login(who='A'){state=await store.authenticate('login',{email:who+'@test.local',password:'test-password'});},seedTask(task,who='A'){workspaces[who].push(structuredClone(task));},setVersion(value){taskVersion=value;},defer(){let resolve,ready;const wait=new Promise(r=>resolve=r),entered=new Promise(r=>ready=r);deferred={wait,ready};return {entered,release:resolve};}};
}

test('teaching collection starts and reads its server-created tasks while an older history read is pending',async t=>{
 const f=fixture();await f.login();const ui=createImportUI(f.host);await ui.load();
 f.host.importSource='history';
 const pending=f.defer(),reading=ui.load();
 t.after(async()=>{pending.release();await reading;ui.reset();});
 await pending.entered;
 f.host.importSource='teaching';await ui.load();await ui.ensureCredentials();
 await ui.click({dataset:{importAction:'sync'}});
 const sync=f.calls.find(call=>call.path==='/api/sources/sync-runs'&&call.method==='POST');assert.deepEqual(sync.body.sources,['teaching_web']);assert.equal(sync.body.consent,true);
 assert.equal(f.calls.filter(call=>call.path==='/api/recognition/batches'&&call.method==='POST').length,0);
 assert.equal(f.calls.filter(call=>call.path.endsWith('/resolve')).length,0);
 assert.equal(f.host.getState().tasks.length,2);
 assert.equal(f.calls.some(call=>call.path.includes('/planning/')),false);
 assert.match(ui.render(),/导入完成/);
});

test('an old account response cannot restore another account’s candidates or connection',async()=>{
 const f=fixture();await f.login();f.host.importSource='history';
 const ui=createImportUI(f.host),pending=f.defer(),loading=ui.load();await pending.entered;
 const old=f.calls.findLast(call=>call.path==='/api/recognition/batches');
 await f.login('B');assert.equal(old.signal.aborted,true);pending.release();await loading;
 f.host.importSource='teaching';await ui.load();await ui.ensureCredentials();
 const html=ui.render();assert.doesNotMatch(html,/A 私有任务|A-campus/);
 assert.match(ui.render(),/B-campus/);
});

test('account login survives its own reset and replaces the root account state',async()=>{
 const f=fixture();await f.login();const ui=createAccountUI(f.host),form=fakeForm('',{email:'B@test.local',password:'test-password'});
 form.dataset={accountForm:'login'};await ui.submit(form);
 assert.equal(store.session.user.id,'B');assert.ok(f.messages.includes('已登录'));assert.equal(form.submit.disabled,false);
 await ui.click({dataset:{accountAction:'profile'}});
 assert.match(f.dialog,/data-account-form="profile"/);
 let settingsAfterSave;
 f.host.render = () => { settingsAfterSave = ui.profile(); };
 const profile=fakeForm('',{name:'新昵称'});profile.dataset={accountForm:'profile'};await ui.submit(profile);
 assert.doesNotMatch(settingsAfterSave, / disabled/);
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

test('a teaching run with two server-created tasks refreshes both as normal tasks',async()=>{
 const source=teachingCase('two-tasks'),f=fixture({syncCases:[source]});await f.login();
 const ui=createImportUI(f.host);await ui.load();await new Promise(r=>setImmediate(r));await ui.click({dataset:{importAction:'sync'}});
 const html=ui.render();
 assert.doesNotMatch(html,/已处理 ·|:storage:/);
 assert.equal(f.calls.filter(call=>call.path.endsWith('/resolve')).length,0);
 assert.equal(f.host.getState().tasks.length,2);
 assert.ok(f.host.getState().tasks.every(task=>task.status==='todo'));
 assert.doesNotMatch(html,/data-import-review="[^"]+:storage:/);
});

test('retrying a saved teaching failure outside background runs sends its identity and applies clear results through the backend',async()=>{
 const source=teachingCase('date-only'),f=fixture({syncCases:[source]});f.host.importSource='history';
 f.batches.A.push({request:structuredClone(source.request),result:{...structuredClone(source.result),status:'failed',tasks:[],errors:[{code:'agent_timeout',message:'agent_timeout',retryable:true}]},items:[]});
 await f.login();const ui=createImportUI(f.host);await ui.load();
 const html=ui.render();
 assert.match(html,/data-history-group="teaching" open/);assert.match(html,/共 1 次/);
 assert.ok(html.includes(`data-import-history-retry="${source.run.request_id}"`));
 await ui.click({dataset:{importHistoryCategory:'error',importHistoryBatch:source.run.request_id}});
 await ui.click({dataset:{importHistoryItem:'0',importHistoryBatch:source.run.request_id}});
 assert.match(ui.render(),/任务识别未完成/);
 assert.doesNotMatch(html,/import-failure|data-import-retry/);
 await new Promise(r=>setImmediate(r));
 await ui.click({dataset:{importHistoryRetry:source.run.request_id}});
 const calls=f.calls.filter(call=>['/api/recognition/batches','/api/recognition/retry'].includes(call.path)&&call.method==='POST');
 assert.deepEqual(calls.map(call=>({path:call.path,body:call.body})),[{path:'/api/recognition/retry',body:source.run}]);
 const automatic=f.calls.filter(call=>call.path.endsWith('/resolve'));
 assert.equal(automatic.length,0);
 assert.equal(f.host.getState().tasks.length,1);assert.equal(f.calls.some(call=>call.path.includes('/planning/')),false);
 await ui.click({dataset:{importHistoryRetry:source.run.request_id}});
 assert.equal(f.calls.filter(call=>call.path.endsWith('/resolve')).length,0);assert.equal(f.host.getState().tasks.length,1);
});

test('hidden sync failures cannot reappear or retry through legacy history while independent failures remain usable',async t=>{
 const managed=teachingCase('date-only'),legacy=teachingCase('no-deadline');
 const f=fixture({syncCases:[managed,legacy]});f.host.importSource='history';
 for(const [source,sourceSyncManaged] of [[managed,true],[legacy,false]])f.batches.A.push({
  request:structuredClone(source.request),result:{...structuredClone(source.result),status:'failed',tasks:[],errors:[{code:'agent_timeout',message:'agent_timeout',retryable:true}]},items:[],sourceSyncManaged,
 });
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 await new Promise(r=>setImmediate(r));
 const html=ui.render();
 assert.match(html,/data-history-group="teaching" open/);assert.match(html,/共 1 次/);
 assert.doesNotMatch(html,new RegExp(`data-import-retry="${managed.run.request_id}"`));
 assert.ok(html.includes(`data-import-history-retry="${legacy.run.request_id}"`));
 assert.doesNotMatch(html,/data-import-review="candidate-A"/);
 await ui.click({dataset:{importHistoryRetry:managed.run.request_id}});
 assert.equal(f.calls.filter(call=>call.path==='/api/recognition/retry'&&call.method==='POST').length,0);
 await ui.click({dataset:{importHistoryRetry:legacy.run.request_id}});
 const retries=f.calls.filter(call=>call.path==='/api/recognition/retry'&&call.method==='POST');
 assert.equal(retries.length,1);assert.equal(retries[0].body.request_id,legacy.run.request_id);
});

test('sync runs and independent recognition batches share one history with in-batch errors',async t=>{
 const legacy=teachingCase('date-only'),run=syncRun({id:'sync:visible',added:1});
 const f=fixture({intercept(path,body,method){if(path==='/api/sources/sync-runs'&&method==='GET')return {contract_version:'source-sync/0.1',runs:[run]};}});f.host.importSource='history';
 const request = structuredClone(legacy.request);
 request.records[0].source_label = '通知 <报告>';
 f.batches.A.push({request,result:{...structuredClone(legacy.result),status:'failed',tasks:[],errors:[{code:'agent_timeout',message:'agent_timeout',retryable:true}]},items:[]});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 await ui.loadSourceSync();await new Promise(r=>setImmediate(r));
 const html=ui.render();
 assert.equal((html.match(/data-history-group="teaching"/g)||[]).length,1);assert.match(html,/教学网<\/span><span class="history-meta">最近 [^<]+ · 共 2 次/);
 assert.match(html,/新增 1 项/);assert.match(html,/错误 1 条/);assert.doesNotMatch(html,/识别未完成|data-task-status|history-status/);
 await ui.toggle({target:{dataset:{historyGroup:'teaching'},open:false,isConnected:true}});
 assert.match(ui.render(),/data-history-group="teaching" >/);
 await ui.toggle({target:{dataset:{historyGroup:'teaching'},open:true,isConnected:true}});
 await ui.click({dataset:{importHistoryCategory:'error',importHistoryBatch:legacy.run.request_id}});
 await ui.click({dataset:{importHistoryItem:'0',importHistoryBatch:legacy.run.request_id}});
 assert.match(ui.render(),/sync-problem/);assert.match(ui.render(),/data-error-feedback=/);
 assert.match(ui.render(), /通知 &lt;报告&gt;/);assert.doesNotMatch(ui.render(), /通知 <报告>/);
 await ui.load();assert.match(ui.render(),/data-history-group="teaching" open/);

});

test('records from one independent import remain one batch with candidates and errors',async t=>{
 const pending=teachingCase('date-only'),failed=teachingCase('no-deadline');
 const f=fixture({syncCases:[pending,failed]});f.host.importSource='history';
 f.batches.A=[
  {importId:'batch:shared',request:structuredClone(pending.request),result:structuredClone(pending.result),items:[{...structuredClone(item),id:'candidate-shared',state:'applied'}]},
  {importId:'batch:shared',request:structuredClone(failed.request),result:{...structuredClone(failed.result),status:'failed',tasks:[],errors:[{code:'agent_timeout',message:'agent_timeout',retryable:true}]},items:[]},
 ];
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 await new Promise(r=>setImmediate(r));
 assert.equal((ui.render().match(/data-import-history-batch-entry=/g)||[]).length,1);
 assert.match(ui.render(),/共 1 次/);assert.match(ui.render(),/新增 1 项/);assert.match(ui.render(),/错误 1 条/);
 await ui.click({dataset:{importHistoryCategory:'added',importHistoryBatch:'batch:shared'}});
 await ui.click({dataset:{importHistoryItem:'0',importHistoryBatch:'batch:shared'}});
 assert.equal(f.dialog,'');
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
 const ui=createImportUI(f.host);await ui.load();await new Promise(r=>setImmediate(r));await ui.click({dataset:{importAction:'sync'}});
 const html=ui.render(),main=html.match(/<p class="user-error-message">([^<]+)<\/p>/)?.[1];
 assert.match(main,/暂时无法从教学网获取通知.*维护人员处理/);
 assert.doesNotMatch(main,/crawler|pnpm|Node/);
 assert.match(html,/data-error-feedback=/);
 assert.doesNotMatch(html,/<details class="import-error-details"[^>]*\bopen\b/);
 assert.doesNotMatch(html,/pnpm install|server\/requirements/);
 assert.doesNotMatch(html,/采集服务尚未就绪/);
});

test('the settings page links to the teaching source, which opens the existing connection form',async t=>{
 const f=fixture();await f.login();
 const ui=createImportUI(f.host),account=createAccountUI(f.host);t.after(()=>ui.reset());
 const page=renderSettingsPage({heading:({title})=>`<h1>${title}</h1>`,escapeHtml:value=>String(value??''),icon:()=>'',mascot:'',demo:false,
  user:store.session.user,profile:()=>account.profile(),tools:()=>'',feedback:()=>'',signingOut:false});
 assert.match(page,/数据来源/);
 assert.match(page,/data-nav="teaching"/);
 assert.match(page,/data-nav="history"/);
 assert.doesNotMatch(page,/专注计时/);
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

test('teaching connection failures can be retried in place',async t=>{
 let failed=false;
 const f=fixture({intercept(path){if(path==='/api/sources/credentials'&&!failed){failed=true;throw new Error('合成连接读取失败');}}});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 await new Promise(setImmediate);
 assert.match(ui.render(),/data-import-action="refresh-credentials"/);
 await ui.click({dataset:{importAction:'refresh-credentials'}});
 assert.match(ui.render(),/A-campus/);
});

test('a late credential response cannot replace the next account connection state',async t=>{
 const gate=heldRequest();t.after(gate.release);let readingA=true;
 const f=fixture({async intercept(path){if(path==='/api/sources/credentials'&&readingA){readingA=false;await gate.wait();return {configured:true,username:'A-old-campus'};}}});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 await gate.entered;
 await f.login('B');await ui.load();
 assert.match(ui.render(),/B-campus/);
 gate.release();await new Promise(setImmediate);
 assert.match(ui.render(),/B-campus/);assert.doesNotMatch(ui.render(),/A-old-campus/);
});

test('failed candidate reads leave independent teaching reads available',async t=>{
 const f=fixture({intercept(path){if(path==='/api/recognition/batches')throw new Error('合成候选读取失败');}});
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 assert.equal(f.calls.filter(call => call.path === '/api/recognition/batches').length, 0);
 f.host.importSource='history';await ui.load();assert.match(ui.render(),/重试读取导入历史/);
 f.host.importSource='teaching';assert.match(ui.render(),/A-campus/);
});

test('credential storage errors remain visible in the connection dialog',async()=>{
 const f=fixture({credentialError:{status:503,message:'凭据加密依赖未安装；请安装 server/requirements.txt'}});await f.login();
 const ui=createImportUI(f.host);await ui.load();await new Promise(setImmediate);await ui.click({dataset:{importAction:'credentials'}});
 const form=fakeForm('credentials',{username:'campus-user',password:'campus-password'});
 await ui.submit(form);assert.match(form.error.textContent,/无法保存教学网连接/);assert.equal(form.error.hidden,false);
 assert.doesNotMatch(form.error.textContent,/campus-user|campus-password/);
});

test('submission directory is available without background reads before it opens',async t=>{
 const f=fixture();await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 await ui.ensureCredentials();
 assert.match(ui.render(),/data-import-action="submissions">作业与提交状态/);
 assert.equal(f.calls.filter(call=>call.path.startsWith('/api/sources/submissions')).length,0);
});


test('terminal text history without a batch archives durably while active input stays protected',async t=>{
 let jobs=[{request_id:'active-input',state:'queued'},{request_id:'stopped-input',state:'stopped'}];
 let archives=0,confirmArchive=false;
 const f=fixture({confirm:()=>confirmArchive,intercept(path,body,method){
  if(path==='/api/recognition/text-jobs'&&method==='GET')return {jobs};
  if(path==='/api/recognition/imports/archive'){
   assert.deepEqual(body,{request_ids:['stopped-input']});archives++;
   jobs=jobs.filter(job=>job.request_id!=='stopped-input');return [];
  }
 }});f.host.importSource='history';
 f.batches.A=[];await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 ui.focusHistory('text');
 const html=ui.render();assert.doesNotMatch(html,/id="import-text"|id="material-files"/);
 assert.match(html,/data-import-history-archive="stopped-input"/);
 assert.doesNotMatch(html,/data-import-history-archive="active-input"/);
 await ui.click({dataset:{importHistoryArchive:'active-input'}});assert.equal(archives,0);
 await ui.click({dataset:{importHistoryArchive:'stopped-input'}});assert.equal(archives,0);
 confirmArchive=true;await ui.click({dataset:{importHistoryArchive:'stopped-input'}});assert.equal(archives,1);
 assert.doesNotMatch(ui.render(),/data-import-history-batch-entry="stopped-input"/);
 const reopened=createImportUI(f.host);t.after(()=>reopened.reset());await reopened.load();reopened.focusHistory("text");
 assert.doesNotMatch(reopened.render(),/data-import-history-batch-entry="stopped-input"/);
 assert.match(reopened.render(),/data-import-history-batch-entry="active-input"/);
});

test('a late failed history read cannot replace a newer bulk receipt', async t => {
 const gate = heldRequest();
 t.after(gate.release);
 let failNext = false;
 const f = fixture({async intercept(path) {
   if (failNext && path === '/api/recognition/batches') {
     failNext = false;
     await gate.wait();
     throw new Error('旧导入历史请求失败');
   }
 }});
 f.host.importSource = 'history';
 await f.login();
 const events = new EventTarget();
 t.mock.method(window, 'addEventListener', events.addEventListener.bind(events));
 const ui = createImportUI(f.host);
 t.after(() => ui.reset());
 await ui.load();
 failNext = true;
 events.dispatchEvent(new CustomEvent('niuma:bulk-saved', { detail: { historyChanged: true } }));
 await gate.entered;
 events.dispatchEvent(new CustomEvent('niuma:bulk-saved', { detail: { batches: [] } }));
 gate.release();
 await new Promise(setImmediate);
 assert.match(ui.render(), /data-history-group="mail"/);
 assert.doesNotMatch(ui.render(), /重试读取导入历史/);
});

test('history groups mail checks by mailbox, lists public imports and links each source page to its records',async t=>{
 const one=teachingCase('date-only'),two=teachingCase('no-deadline');
 const f=fixture({syncCases:[one,two],intercept(path,body,method){
  if(path==='/api/sources/public/imports'&&method==='GET')return {contract_version:'import-history/0.1',imports:[{import_id:'pi_1',imported_at:'2026-12-09T02:00:00Z',source_label:'讲座',added:[{task_id:'gone',title:'已删的讲座'}]}]};
 }});f.host.importSource='history';
 const mail={accountId:'ma_1',address:'me@qq.com',run:'check'};
 f.batches.A=[
  {importId:'check:1',importKind:'mail',importMail:mail,importedAt:'2026-12-10T02:00:00Z',request:structuredClone(one.request),result:structuredClone(one.result),items:[{...structuredClone(item),id:'c1',state:'applied'}]},
  {importId:'check:1',importKind:'mail',importMail:mail,importedAt:'2026-12-10T02:00:00Z',request:structuredClone(two.request),result:{...structuredClone(two.result),status:'failed',tasks:[],errors:[{code:'agent_timeout',message:'agent_timeout',retryable:true}]},items:[]},
 ];
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 await new Promise(r=>setImmediate(r));
 ui.focusHistory('mail:ma_1');ui.focusHistory('public');
 const html=ui.render();
 assert.equal((html.match(/data-import-history-batch-entry=/g)||[]).length,1,'one check is one record');
 assert.doesNotMatch(html,/data-import-history-retry="check:1"/,'mail failures are retried by the mailbox worker');
 assert.match(html,/data-history-group="mail" open/);assert.match(html,/data-history-group="mail:ma_1" open/);
 assert.match(html,/me@qq\.com/);assert.match(html,/history-entry-label">定时检查/);
 assert.match(html,/history-entry-label">讲座<\/span><\/p><div class="history-entry-body"><article class="sync-run"><div class="sync-run-heading"><div class="sync-run-status"><strong role="status">加入 1 项活动/);
 assert.match(html,/已删的讲座<\/span><small class="sync-item-changes">已删除/);
 await ui.click({dataset:{importHistoryPublic:'gone'}});
 assert.equal(f.messages.at(-1),'这项活动已经删除');
 for(const view of ['teaching','public','mail']){
  f.host.importSource=view;
  assert.match(ui.render(),new RegExp(`data-nav="history:${view}">查看导入记录`));
 }
});

test('file imports appear under text and files',async t=>{
 const one=teachingCase('date-only');
 const f=fixture({syncCases:[one]});f.host.importSource='history';
 const request={...structuredClone(one.request),contract_version:'0.3.1',request_id:'material:1'};
 request.records=request.records.map(record=>({...record,platform:'wechat'}));
 f.batches.A=[{request,result:structuredClone(one.result),items:[{...structuredClone(item),id:'m1',state:'applied'}]}];
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 await new Promise(r=>setImmediate(r));
 ui.focusHistory("text");
 const html=ui.render();
 assert.match(html,/文本与文件<\/span><span class="history-meta">最近 [^<]+ · 共 1 次/);
 assert.match(html,/data-import-history-batch-entry="material:1"/);
});

test('partial file imports direct users to task-page retry without sending a text retry', async t => {
 const f=fixture();f.host.importSource='history';
 const request={contract_version:'0.3.1',request_id:'quick-add:file',records:[{input_id:'file',platform:'wechat'}]};
 const result={status:'partial_success',record_results:[{input_id:'file',status:'failed'}],
   errors:[{input_id:'file',stage:'recognize',code:'agent_timeout',retryable:true}]};
 f.batches.A=[{request,result,items:[],importKind:'text'}];
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 const html=ui.render();
 assert.match(html,/data-import-history-batch-entry="quick-add:file"/);
 assert.doesNotMatch(html,/data-import-history-retry/);
 assert.match(html,/data-nav="all">全部任务/);
 await ui.click({dataset:{importHistoryRetry:request.request_id}});
 assert.ok(!f.calls.some(call=>call.path==='/api/recognition/retry'));
});

test('non-quick and permanent material failures keep error details without a misleading retry link', async t => {
 const f=fixture(); f.host.importSource='history';
 f.batches.A=['material:old','quick-add:permanent'].map((id,index)=>({
  request:{contract_version:'0.3.1',request_id:id,records:[{input_id:'file',platform:'wechat'}]},
  result:{status:'failed',errors:[{input_id:'file',code:index?'file_ref_unavailable':'agent_timeout',retryable:!index}]},
  items:[],importKind:'text',
 }));
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 const html=ui.render();
 assert.equal((html.match(/data-import-history-category="error"/g)||[]).length,2);
 assert.equal((html.match(/data-import-history-archive=/g)||[]).length,2);
 assert.doesNotMatch(html,/data-import-history-retry|data-nav="all">全部任务/);
});

test('history lists a bound mailbox and a connected teaching account before they have records', async t => {
 const f=fixture({intercept(path,body,method){
  if(path==='/api/mail/accounts'&&method==='GET')return {accounts:[{account_id:'ma_9',address:'me@qq.com',state:'active',trial:{state:'ready',decided:false},counts:{}}],limit:5};
  if(path==='/api/sources/credentials'&&method==='GET')return {configured:true,username:'2500000000'};
 }});f.host.importSource='history';
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 ui.render();for(let i=0;i<5;i++)await new Promise(r=>setImmediate(r));
 const html=ui.render();
 assert.match(html,/邮箱<\/span><span class="history-meta">已绑定 1 个邮箱 · 暂无记录/);
 assert.match(html,/data-history-group="mail:ma_9"/);assert.match(html,/me@qq\.com/);
 assert.match(html,/还没有导入记录。确认试跑结果/);
 assert.doesNotMatch(html,/去绑定邮箱/);
 assert.match(html,/已连接教学网，还没有同步记录。 <button type="button" class="mail-link" data-nav="teaching">去同步/);
});

test('an ignored mail item in history can be added later without new recognition',async t=>{
 const one=teachingCase('date-only');let resolved=null,asked=null;
 const f=fixture({syncCases:[one],confirm:()=>true,intercept(path,body,method){
  if(path==='/api/recognition/candidates/c9/resolve'&&method==='POST'){resolved=body;f.batches.A[0].items[0].state='applied';f.batches.A[0].items[0].version=3;return {batches:structuredClone(f.batches.A)};}
 }});f.host.importSource='history';
 f.host.confirm=async options=>{asked=options;return true;};
 const mail={accountId:'ma_1',address:'me@qq.com',run:'trial'};
 f.batches.A=[{importId:'trial:1',importKind:'mail',importMail:mail,importedAt:'2026-12-10T02:00:00Z',request:structuredClone(one.request),result:structuredClone(one.result),items:[{...structuredClone(item),id:'c9',state:'ignored',version:2}]}];
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 await new Promise(r=>setImmediate(r));
 ui.focusHistory('mail:ma_1');
 await ui.click({dataset:{importHistoryCategory:'review',importHistoryBatch:'trial:1'}});
 assert.match(ui.render(),/已忽略 · 点击加入/);
 await ui.click({dataset:{importHistoryItem:'0',importHistoryBatch:'trial:1'}});
 assert.equal(asked?.confirmLabel,'加入');
 assert.deepEqual(resolved,{action:'reopen',version:2});
 assert.equal(f.messages.at(-1),'已加入任务');
});

test('an exact teaching receipt opens its first unresolved error even outside the list', async t => {
 const run=syncRun({id:'older:login',state:'failed',states:[]});
 run.error={code:'collection_failed',message:'PRIVATE',collection_failure:{stage:'login',code:'operation_failed'}};
 const f=fixture({intercept(path){
  if(path==='/api/sources/sync-runs')return {contract_version:'source-sync/0.1',runs:[],last_check:{...run,changed:false}};
  if(path==='/api/sources/sync-runs/older%3Alogin')return run;
 }});
 const revealed=[];f.host.revealImportResult=id=>revealed.push(id);
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.loadSourceSync();
 assert.match(ui.render(),/data-history-focus="teaching" data-history-target="older:login"/);
 f.host.importSource='history';
 assert.equal(await ui.locateHistory('teaching',run.run_id),true);
 const html=ui.render();
 assert.match(html,/data-history-entry="older:login" id="history-target" data-history-highlight/);
 assert.match(html,/data-source-sync-category="error" aria-expanded="true"/);
 assert.match(html,/教学网登录没有成功/);assert.doesNotMatch(html,/PRIVATE/);
 assert.deepEqual(revealed,['history-target']);
});

test('locating a mail run checks its mailbox, pins beyond ten rows and never picks the newest on failure', async t=>{
 const f=fixture();f.host.importSource='history';
 f.batches.A=Array.from({length:12},(_,i)=>({...f.batch('A','m'+i),importId:'check:'+i,importKind:'mail',
  importMail:{accountId:'ma_1',address:'a@example.test',run:'check'},importedAt:new Date(1730000000000+i*1000).toISOString(),
  items:[{...structuredClone(item),id:'c'+i,state:'applied'}]}));
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());
 assert.equal(await ui.locateHistory('mail:ma_1','check:0'),true);
 assert.match(ui.render(),/data-history-group="mail:ma_1" open/);
 assert.match(ui.render(),/data-history-entry="check:0" id="history-target" data-history-highlight/);
 assert.match(ui.render(),/data-import-history-batch="check:0" aria-expanded="true"/);
 assert.equal(await ui.locateHistory('mail:ma_2','check:0'),false);
 assert.doesNotMatch(ui.render(),/data-history-highlight/);assert.match(f.messages.at(-1),/无法查看/);
});

test('a pasted request opens the enclosing batch, while leaving the page cancels an older jump',async t=>{
 const f=fixture();f.host.importSource='history';
 f.batches.A=[{...f.batch('A','paste:1'),importId:'group:1',items:[{...structuredClone(item),state:'applied'}]}];
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());
 assert.equal(await ui.locateHistory('text','paste:1'),true);
 assert.match(ui.render(),/data-history-entry="group:1" id="history-target"/);
 assert.match(ui.render(),/data-import-history-batch="group:1" aria-expanded="true"/);
 const hold=f.defer(), next=ui.locateHistory('text','paste:1');
 await hold.entered;f.host.importSource='mail';ui.setVisible(false);hold.release();
 assert.equal(await next,false);f.host.importSource='history';
 assert.doesNotMatch(ui.render(),/data-history-highlight/);
});

test("jumping to a new paste while a previous history read is in flight obtains its receipt",async t=>{
 const f=fixture();f.host.importSource="history";
 f.batches.A=[];
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());
 const hold=f.defer(), first=ui.load();
 await hold.entered;
 f.batches.A=[{...f.batch("A","paste:late"),importId:"latest",items:[{...structuredClone(item),state:"applied"}]}];
 const jump=ui.locateHistory("text","paste:late");
 hold.release(); await first;
 assert.equal(await jump,true);
 assert.match(ui.render(),/data-history-entry="latest" id="history-target"/);
 assert.equal(f.calls.filter(c=>c.path==="/api/recognition/batches").length,2);
});

test("leaving history while locating an older teaching run cannot pin a stale result",async t=>{
 const hold=heldRequest(), run=syncRun({id:"outside:stale",state:"succeeded",states:[]});
 const f=fixture({async intercept(path){
  if(path.endsWith("outside%3Astale")) { await hold.wait(); return run; }
 }});
 f.host.importSource="history";
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());
 const jump=ui.locateHistory("teaching",run.run_id);
 await hold.entered;
 f.host.importSource="mail";ui.setVisible(false);
 hold.release();assert.equal(await jump,false);
 f.host.importSource="history";ui.focusHistory("teaching");
 assert.doesNotMatch(ui.render(),/outside:stale/);
});

test("a confirmed empty trial is visible and a public history outage does not hide it", async t => {
 const f=fixture({intercept(path) {
  if (path === "/api/sources/public/imports") throw new TypeError("offline");
 }});
 f.host.importSource="history";
 f.batches.A=[{ importId:"empty", importKind:"mail", importMail:{accountId:"a", run:"trial"},
   importedAt:"2026-12-01T10:00:00Z", request:{request_id:"empty",records:[]}, result:{status:"no_tasks"}, items:[] }];
 await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 ui.focusHistory("mail:a");
 const html=ui.render();
 assert.match(html,/data-import-history-batch-entry="empty"/);
 assert.match(html,/试跑.*未识别出任务/);
 assert.match(html,/公开活动记录暂时无法读取/);
 assert.doesNotMatch(html,/还没有导入过公开活动/);
});

test("an ignored list or confirmation from a previous account cannot publish after reset", async t => {
 const pending=heldRequest();
 const f=fixture({intercept(path) {
  if(path==="/api/mail/ignored-items")return {items:[{...item, state:"ignored"}]};
 }});
 f.host.importSource="history";f.host.confirm=async()=>{await pending.wait();return true;};
 f.batches.A=[];await f.login();const ui=createImportUI(f.host);t.after(()=>ui.reset());await ui.load();
 ui.focusHistory("mail");
 await ui.click({dataset:{mailRecovery:"toggle"}});
 assert.match(ui.render(),/提交报告/);
 const adding=ui.click({dataset:{mailRecovery:"add",candidateId:"candidate"}});
 await pending.entered;
 ui.reset();pending.release();await adding;
 assert.equal(f.calls.filter(c=>c.path.endsWith("/resolve")).length,0);
 await ui.load();ui.focusHistory("mail");
 assert.doesNotMatch(ui.render(),/提交报告/);
});
