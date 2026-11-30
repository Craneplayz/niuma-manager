import {test,expect} from '@playwright/test';

test('every second result opens feedback; both results can be rated independently',async ({page},info)=>{
 await page.clock.install();
 let ready=1, claimed=0, reads=0;
 const votes=[];
 const candidate='a'.repeat(32);
 let resolutions=0;
 const results=[1,2].map(ordinal=>({id:String(ordinal).repeat(32),module:'text',at:1795660000+ordinal,ordinal}));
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
  if(path==='/api/usage/visit')json={offerRating:false,modelExperiment:true};
  if(path==='/api/usage/model-experiment'&&req.method()==='GET'){if(url.searchParams.get('candidate')===candidate)json={result:results[0]};
   else{reads++;json={results:results.slice(0,ready).reverse(),promptDue:ready===2&&!claimed};}}
  if(path==='/api/usage/model-experiment/prompt'){claimed++;json={result:results[1]};}
  if(path==='/api/usage/model-experiment'&&req.method()==='POST'){votes.push(req.postDataJSON());json={saved:true};}
  await route.fulfill({json});
 });
 await page.goto('/');
 await expect.poll(()=>reads).toBeGreaterThan(0);
 await expect(page.locator('#model-experiment-prompt')).toHaveCount(0);
 ready=2;
 await page.clock.fastForward(12000);
 const prompt=page.getByRole('dialog',{name:'评价模型结果'});
 await expect(prompt).toBeVisible();
 await prompt.screenshot({path:info.outputPath('experiment-prompt.png')});
 await expect(prompt.getByText(/第 2 条/)).toBeVisible();
 await expect(prompt.getByRole('textbox')).toHaveCount(0);
 await prompt.getByRole('button',{name:'2分',exact:true}).click();
 await expect(prompt).toHaveCount(0);
 if(await page.locator('#sidebar-show').isVisible())await page.locator('#sidebar-show').click();
 await page.getByRole('button',{name:'导入内容',exact:true}).click();
 await page.getByRole('button',{name:'核对并加入',exact:true}).click();
 const review=page.locator('form[data-import-form="review"]');
 const score=review.getByRole('group',{name:'给结果打 1 至 5 分'});
 await expect(score.getByRole('button')).toHaveCount(5);
 await review.screenshot({path:info.outputPath('candidate-inline-rating.png')});
 await score.getByRole('button',{name:'5分',exact:true}).click();
 await expect(review.getByText('已评价：5 分')).toBeVisible();
 await expect(review.getByRole('button',{name:'确认加入任务'})).toBeEnabled();
 expect(resolutions).toBe(0);
 expect(votes).toEqual([{id:results[1].id,score:2},{id:results[0].id,score:5}]);
 expect(claimed).toBe(1);
});
