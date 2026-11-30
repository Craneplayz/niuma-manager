import {test,expect} from '@playwright/test';

const dimensionDefinitions=[
 {id:'accuracy',label:'信息准确性',description:'核对日期、课程和提交要求等关键信息。'},
 {id:'completeness',label:'任务覆盖完整性',description:'看是否漏掉重要待办、通知或限制条件。'},
 {id:'relevance',label:'结果相关性',description:'看是否混入无关内容或原文未要求的待办。'},
 {id:'readability',label:'文本可读性',description:'看标题和说明是否清晰、易读。'},
 {id:'actionability',label:'任务可执行性',description:'看完是否知道要做什么、交什么或下一步怎么做。'},
 {id:'planning',label:'任务安排合理性',description:'涉及拆解或规划时，判断步骤顺序、优先级和时间安排。'},
];

test('only a new completed text import opens the no-task popup while review ratings remain available',async ({page},info)=>{
 await page.clock.install();
 let submittedId=null, finished=false, visits=0;
 const votes=[],claims=[];
 const candidate='a'.repeat(32);
 let resolutions=0;
 const results=[1,2].map(ordinal=>({id:String(ordinal).repeat(32),module:'text',at:1795660000+ordinal,ordinal}));
 results[0].score=4;
 results[0].dimensions={accuracy:4,planning:null};
 await page.route('**/api/**',async route=>{
  const req=route.request(),url=new URL(req.url()),path=url.pathname;
  let json={};
  if(path==='/api/auth/me')json={user:{id:'experiment-synthetic',name:'合成账号',email:'example@example.test'}};
  if(path==='/api/workspace')json={tasks:{version:1,value:[]}};
  if(path==='/api/recognition/batches')json=[{
   request:{request_id:'synthetic-score',records:[{input_id:'source',platform:'manual',text:'课程报告'}]},
   result:{status:'success',errors:[]},
   items:[{id:candidate,state:'pending',version:1,candidate:{
    input_id:'source',title:'课程报告',description:'核对任务要求',content_type:'task',notice_type:'create',
    deadline:{kind:'deadline',status:'explicit',precision:'date',value:'2026-12-20'},sources:[],evidence:[],needs_review:true,
   }}],
  }];
  if(path.endsWith('/resolve'))resolutions++;
  if(path==='/api/recognition/text-jobs'){
   if(req.method()==='POST') submittedId=req.postDataJSON().request_id;
   json={contract_version:'text-import-jobs/0.1',jobs:submittedId?[{
    request_id:submittedId,attempt:1,state:finished?'no_tasks':'recognizing',
    created_at:'2026-11-30T08:00:00Z',updated_at:'2026-11-30T08:00:02Z',error:null,
   }]:[]};
  }
  if(path==='/api/usage/visit'){visits++;json={offerRating:false,modelExperiment:true};}
  if(path==='/api/usage/model-experiment'&&req.method()==='GET'){if(url.searchParams.get('candidate')===candidate)json={result:results[0],dimensionDefinitions};
   else json={results,promptDue:true,dimensionDefinitions};}
  if(path==='/api/usage/model-experiment/prompt'){
   claims.push(req.postDataJSON());
   json={result:{...results[1],preview:[]},dimensionDefinitions};
  }
  if(path==='/api/usage/model-experiment'&&req.method()==='POST'){votes.push(req.postDataJSON());json={saved:true};}
  await route.fulfill({json});
 });
 await page.goto('/');
 const prompt=page.getByRole('dialog',{name:'识别结果与评分'});
 await expect.poll(()=>visits).toBeGreaterThan(0);
 if(await page.locator('#sidebar-show').isVisible())await page.locator('#sidebar-show').click();
 await page.getByRole('button',{name:'导入内容',exact:true}).click();
 await page.clock.fastForward(33000);
 await expect(prompt).toHaveCount(0);
 expect(claims).toEqual([]);
 await page.getByLabel('通知内容',{exact:true}).fill('本轮没有待办');
 await page.getByRole('button',{name:'识别任务',exact:true}).click();
 await expect(page.getByText(/正在识别通知/)).toBeVisible();
 await expect(prompt).toHaveCount(0);
 expect(claims).toEqual([]);
 finished=true;
 await page.clock.fastForward(2500);
 await expect(prompt).toBeVisible();
 await prompt.screenshot({path:info.outputPath('experiment-prompt.png')});
 await expect(prompt.getByText(/这条来源没有识别出任务/)).toBeVisible();
 await expect(prompt.getByRole('textbox')).toHaveCount(0);
 const promptDimensions=prompt.locator('.candidate-feedback-dimensions');
 await expect(promptDimensions).not.toHaveAttribute('open','');
 await promptDimensions.locator('summary').click();
 await expect(promptDimensions.getByRole('combobox')).toHaveCount(6);
 await promptDimensions.getByRole('combobox',{name:'任务安排合理性'}).selectOption('na');
 const promptSave=promptDimensions.getByRole('button',{name:'保存分项'});
 await expect(promptSave).toBeDisabled();
 await prompt.getByRole('button',{name:'2分',exact:true}).click();
 await expect(prompt.getByText('已评价：2 分')).toBeVisible();
 await promptSave.click();
 await expect(promptDimensions.getByText('分项已保存')).toBeVisible();
 await prompt.getByRole('button',{name:'关闭识别结果'}).click();
 await page.clock.fastForward(33000);
 await expect(prompt).toHaveCount(0);
 await page.getByRole('button',{name:'核对并加入',exact:true}).click();
 const review=page.locator('form[data-import-form="review"]');
 const score=review.getByRole('group',{name:'给结果打 1 至 5 分'});
 await expect(score.getByRole('button')).toHaveCount(5);
 await review.screenshot({path:info.outputPath('candidate-inline-rating.png')});
 const reviewDimensions=review.locator('.candidate-feedback-dimensions');
 await reviewDimensions.locator('summary').click();
 await expect(reviewDimensions.getByRole('combobox',{name:'信息准确性'})).toHaveValue('4');
 await expect(reviewDimensions.getByRole('combobox',{name:'任务安排合理性'})).toHaveValue('na');
 await expect(reviewDimensions.getByRole('combobox',{name:'任务覆盖完整性'})).toHaveValue('');
 await reviewDimensions.getByRole('combobox',{name:'结果相关性'}).selectOption('3');
 await reviewDimensions.getByRole('button',{name:'保存分项'}).click();
 await expect(reviewDimensions.getByText('分项已保存')).toBeVisible();
 await score.getByRole('button',{name:'5分',exact:true}).click();
 await expect(review.getByText('已评价：5 分')).toBeVisible();
 await expect(reviewDimensions.getByRole('combobox',{name:'信息准确性'})).toHaveValue('4');
 await expect(reviewDimensions.getByRole('combobox',{name:'结果相关性'})).toHaveValue('3');
 await expect(review.getByRole('button',{name:'确认加入任务'})).toBeEnabled();
 expect(resolutions).toBe(0);
 expect(votes).toEqual([
  {id:results[1].id,score:2},
  {id:results[1].id,score:2,dimensions:{planning:null}},
  {id:results[0].id,score:4,dimensions:{relevance:3}},
  {id:results[0].id,score:5},
 ]);
 expect(claims).toEqual([{module:'text',id:submittedId,attempt:1}]);
});

test('automatically added tasks can be rated from their details',async ({page})=>{
 await page.clock.install();
 const current='b'.repeat(32), legacy='c'.repeat(32), receipt='d'.repeat(32);
 const votes=[],claims=[];
 let score, started=false;
 const version='source-sync/0.1';
 const run={contract_version:version,run_id:'synthetic-auto',state:'succeeded',revision:1,skipped:0,
  records:[{request_id:'auto-request',label:'课程通知',state:'succeeded',added:1,
   added_items:[{candidate_id:current,task_id:'auto',label:'自动加入的任务'}]}],
  counts:{total:1,added:1,skipped:0,queued:0,running:0,succeeded:1,failed:0,incomplete:0,cancelled:0,interrupted:0}};
 await page.route('**/api/**',async route=>{
  const request=route.request(), url=new URL(request.url()), path=url.pathname;
  let json={};
  const task=(id,title,recognitionHistory=[])=>({id,title,status:'not_started',source:'教学网',recognitionHistory,plans:[],subtasks:[]});
  if(path==='/api/auth/me')json={user:{id:'experiment-synthetic',name:'合成账号'}};
  if(path==='/api/workspace')json={tasks:{version:1,value:[
   task('auto','自动加入的任务',[{storageId:current,action:'create'},{storageId:'e'.repeat(32),action:'update'}]),
   task('legacy','旧识别任务',[{storageId:legacy,action:'create'}]),
   task('manual','手工添加的任务'),
  ]}};
  if(path==='/api/recognition/batches')json=[];
  if(path==='/api/sources/credentials')json={configured:true,username:'synthetic'};
  if(path==='/api/sources/sync-schedule')json={contract_version:version,enabled:false,available:true,interval_minutes:60,revision:1};
  if(path==='/api/sources/sync-runs'){
   if(request.method()==='POST'){started=true;json=run;}
   else json={contract_version:version,runs:started?[run]:[]};
  }
  if(path==='/api/usage/visit')json={offerRating:false,modelExperiment:true};
  if(path==='/api/usage/model-experiment/prompt'){
   claims.push(request.postDataJSON());
   json={result:started?{id:receipt,preview:[{title:'自动加入的任务',description:'提交实验报告 PDF',deadline:{value:'2026-12-14'}}]}:null};
  }
  if(path==='/api/usage/model-experiment'){
   const candidate=url.searchParams.get('candidate');
   if(request.method()==='POST'){
    const vote=request.postDataJSON();votes.push(vote);score=vote.score;json={saved:true};
   }else json={result:candidate===current ? {id:receipt,score} : null,promptDue:true};
  }
  await route.fulfill({json});
 });
 await page.goto('/');
 const drawer=page.locator('#task-drawer');
 const open=id=>page.locator(`[data-task-open="${id}"]`).click();
 const close=()=>drawer.getByRole('button',{name:'关闭任务详情'}).click();
 if(await page.locator('#sidebar-show').isVisible())await page.locator('#sidebar-show').click();
 await page.getByRole('button',{name:'导入内容',exact:true}).click();
 await page.locator('[data-import-source="teaching"]').click();
 await page.getByRole('button',{name:'开始识别',exact:true}).click();
 const popup=page.getByRole('dialog',{name:'识别结果与评分'});
 await expect(popup.getByText('提交实验报告 PDF')).toBeVisible();
 await expect(popup.getByText(/2026-12-14/)).toBeVisible();
 await popup.getByRole('button',{name:'关闭识别结果',exact:true}).click();
 await page.clock.fastForward(33000);
 await expect(popup).toHaveCount(0);
 expect(claims).toEqual([{module:'teaching',id:run.run_id}]);
 if(await page.locator('#sidebar-show').isVisible())await page.locator('#sidebar-show').click();
 await page.locator('[data-scope=all]').click();
 await open('auto');
 await drawer.getByRole('button',{name:'4分',exact:true}).click();
 await expect(drawer.getByText('已评价：4 分')).toBeVisible();
 await expect(drawer.locator('.candidate-feedback-dimensions')).toHaveCount(0);
 await close();
 await open('legacy');
 await expect(drawer.getByRole('group',{name:'给结果打 1 至 5 分'})).toHaveCount(0);
 await close();
 await open('manual');
 await expect(drawer.getByRole('group',{name:'给结果打 1 至 5 分'})).toHaveCount(0);
 expect(votes).toEqual([{id:receipt,score:4}]);
});

test('real feedback is a separate admin tab and updates aggregate statistics live',async ({page})=>{
 await page.clock.install();
 const row=(arm,generated,feedback,counts,dimensionStats={})=>({experiment:'live-test',arm,module:'text',model:`model-${arm}`,
  generated,feedback,accounts:1,attempts:generated,usable:generated,calls:generated,measuredCalls:0,missingCalls:generated,
  score1:counts[0],score2:counts[1],score3:counts[2],score4:counts[3],score5:counts[4],dimensionStats});
 let rows=[row('A',3,2,[0,0,0,0,2],{accuracy:{count:2,mean:4.5}}),row('B',2,1,[0,1,0,0,0])];
 await page.route('**/api/admin/**',async route=>{
  const path=new URL(route.request().url()).pathname;
  const json=path.endsWith('/usage') ? {start:'2026-11-01',end:'2026-11-30',environment:'production',
   activeUsers:0,metrics:[],daily:[],feedback:[],rating:{samples:0,average:null}} :
   path.endsWith('/model-experiment') ? {rows,dimensionDefinitions} : {runs:[]};
  await route.fulfill({json});
 });
 await page.goto('/admin.html');
 const feedback=page.locator('#feedback-panel');
 await page.getByRole('link',{name:'查看模型结果评分'}).click();
 await expect(page).toHaveURL(/#feedback$/);
 await expect(page.getByRole('button',{name:'真实反馈',exact:true})).toHaveAttribute('aria-pressed','true');
 await expect(page.locator('#evaluations-panel')).toBeHidden();
 const card=label=>feedback.locator('.feedback-cards article').filter({hasText:label}).locator('strong');
 await expect(card('已评分')).toHaveText('3');
 await expect(card('评分覆盖率')).toHaveText('60.0%');
 await expect(card('平均分')).toHaveText('4');
 const dimensions=feedback.locator('[data-feedback-dimensions]');
 await expect(dimensions.getByRole('heading',{name:'六维度评分'})).toBeVisible();
 await expect(dimensions.getByRole('columnheader',{name:'信息准确性'})).toBeVisible();
 const accuracy=arm=>dimensions.getByRole('row').filter({hasText:'model-'+arm}).getByRole('cell').nth(4);
 await expect(accuracy('A').locator('strong')).toHaveText('4.5 / 5');
 await expect(accuracy('A').locator('small')).toHaveText('2 条有效评分');
 await expect(accuracy('B').locator('strong')).toHaveText('暂无评分');
 await expect(accuracy('B').locator('small')).toHaveText('0 条有效评分');
 rows=[rows[0],row('B',2,2,[0,1,0,1,0],{accuracy:{count:1,mean:3}})];
 await page.clock.fastForward(10000);
 await expect(card('已评分')).toHaveText('4');
 await expect(card('评分覆盖率')).toHaveText('80.0%');
 await expect(accuracy('B').locator('strong')).toHaveText('3 / 5');
 await expect(accuracy('B').locator('small')).toHaveText('1 条有效评分');
 const groupB=feedback.getByRole('region',{name:'B 组评分分布'});
 await expect(groupB.getByText('2 / 2 已评分')).toBeVisible();
 await expect(groupB.getByRole('listitem').filter({hasText:'4 分'}).locator('b')).toHaveText('1');
 await page.getByRole('button',{name:'模型评测',exact:true}).click();
 await expect(page.locator('#evaluations-panel')).toBeVisible();
 await expect(feedback).toBeHidden();
});
