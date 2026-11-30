import { userErrorMarkup } from "./user-errors.js";
import {api,session,accountVersion} from './team-store.js';
let offeredFor=null;
let experimentEnabled=false, experimentBusy=false, experimentTimer;
const experimentPath='/api/usage/model-experiment';
const currentAccount=()=>[accountVersion(),session.user?.id];
const sameAccount=([epoch,uid])=>accountVersion()===epoch&&session.user?.id===uid&&!session.changing;

const scoreOptions = [1, 2, 3, 4, 5];

function dimensionEditor(form, definitions, saved) {
  if (!Array.isArray(definitions) || !definitions.length) return null;
  const details = document.createElement('details');
  details.className = 'candidate-feedback-dimensions';
  details.innerHTML = '<summary>分项评分（可选）</summary><p class="status-note">先给总体分。分项可留空，无法判断时可选“不适用”。</p><div class="candidate-feedback-dimension-fields"></div><button class="btn quiet" type="button">保存分项</button><p class="status-note" role="status"></p>';
  const fields = details.querySelector('.candidate-feedback-dimension-fields');
  const controls = new Map();
  for (const { id, label, description } of definitions) {
    const field = document.createElement('label');
    field.className = 'candidate-feedback-dimension-field';
    const heading = document.createElement('span');
    heading.textContent = label;
    const input = document.createElement('select');
    input.setAttribute('aria-label', label);
    input.add(new Option('未评价', ''));
    for (const score of scoreOptions) input.add(new Option(score + ' 分', score));
    input.add(new Option('不适用', 'na'));
    if (Object.hasOwn(saved, id)) {
      input.value = saved[id] === null ? 'na' : String(saved[id]);
      input.options[0].disabled = true;
    }
    const hint = document.createElement('small');
    hint.textContent = description;
    field.append(heading, input, hint);
    fields.append(field);
    controls.set(id, input);
  }
  form.append(details);
  return { details, controls, save: details.querySelector('button'), status: details.querySelector('[role="status"]') };
}

function evaluationForm(result, account, definitions) {
  const form = document.createElement('div');
  form.innerHTML = '<p>给这次识别结果打分（可选）</p><div class="usage-rating-options" role="group" aria-label="给结果打 1 至 5 分">'+scoreOptions.map(score=>`<button class="btn" type="button" value="${score}" aria-label="${score}分" aria-pressed="${score===result.score}">${score}</button>`).join('')+'</div><span role="status"></span>';
  const ratings = form.querySelector('.usage-rating-options');
  const status = form.querySelector('[role="status"]');
  const buttons = [...ratings.querySelectorAll('button')];
  const saved = { ...result.dimensions };
  const editor = dimensionEditor(form, definitions, saved);
  let selectedScore = result.score ?? null;
  let saving = false;
  if (selectedScore) status.textContent = `已评价：${selectedScore} 分`;

  function changes() {
    const entries = [];
    for (const [id, input] of editor.controls) {
      if (!input.value) continue;
      const value = input.value === 'na' ? null : Number(input.value);
      if (saved[id] !== value) entries.push([id, value]);
    }
    return Object.fromEntries(entries);
  }

  function updateControls() {
    for (const button of buttons) button.disabled = saving;
    if (!editor) return;
    for (const input of editor.controls.values()) input.disabled = saving;
    editor.save.disabled = saving || !selectedScore || Object.keys(changes()).length === 0;
  }

  async function saveFeedback(payload, resultStatus) {
    if (saving || !sameAccount(account)) return;
    saving = true;
    updateControls();
    try {
      await api(experimentPath, payload);
      if (!sameAccount(account) || !form.isConnected) return;
      status.textContent = `已评价：${payload.score} 分`;
      for (const button of buttons) button.setAttribute('aria-pressed', String(Number(button.value) === payload.score));
      if (payload.dimensions) {
        Object.assign(saved, payload.dimensions);
        for (const id of Object.keys(payload.dimensions)) editor.controls.get(id).options[0].disabled = true;
        editor.status.textContent = '分项已保存';
      }
    } catch (error) {
      if (sameAccount(account)) resultStatus.innerHTML = userErrorMarkup(error, 'feedback');
    } finally {
      saving = false;
      updateControls();
    }
  }

  ratings.addEventListener('click', event => {
    const choice = event.target.closest('button');
    if (!choice || choice.disabled || !sameAccount(account)) return;
    event.stopPropagation();
    selectedScore = Number(choice.value);
    void saveFeedback({ id: result.id, score: selectedScore }, status);
  });
  if (editor) {
    editor.details.addEventListener('change', () => {
      editor.status.textContent = '';
      updateControls();
    });
    editor.save.addEventListener('click', event => {
      event.stopPropagation();
      void saveFeedback({ id: result.id, score: selectedScore, dimensions: changes() }, editor.status);
    });
  }
  updateControls();
  return form;
}

const candidateResult = id => api(experimentPath+'?candidate='+encodeURIComponent(id));

export async function mountCandidateFeedback(slot) {
 if(!slot||!session.user||session.changing)return;
 const account=currentAccount();
 try{
  const {result,dimensionDefinitions}=await candidateResult(slot.dataset.candidateFeedback);
  if(!result||!slot.isConnected||!sameAccount(account))return;
  slot.replaceChildren(evaluationForm(result,account,dimensionDefinitions));
  slot.hidden=false;
 }catch{} // Feedback availability must never block task confirmation.
}

export async function experimentPrompt(){
 if(!experimentEnabled||experimentBusy||!session.user||session.changing||document.visibilityState!=='visible'||document.querySelector('dialog[open]'))return;
 const account=currentAccount();
 experimentBusy=true;
 try{
  const {promptDue,dimensionDefinitions:historyDefinitions}=await api(experimentPath);
  if(!promptDue||!sameAccount(account)||document.querySelector('dialog[open]'))return;
  const {result,dimensionDefinitions=historyDefinitions}=await api(experimentPath+'/prompt',{});
  if(!result||!Array.isArray(result.preview)||!sameAccount(account))return;
  const dialog=document.createElement('dialog');
  dialog.id='model-experiment-prompt';dialog.setAttribute('aria-label','识别结果与评分');
  dialog.innerHTML='<header class="dialog-header"><h2>识别结果</h2><button type="button" class="btn quiet" aria-label="关闭识别结果">关闭</button></header><p class="status-note"></p><div class="rating-result-list"></div><section class="rating-result-score candidate-feedback"></section>';
  const auto=result.preview.length>0;
  dialog.querySelector('.status-note').textContent=auto ? `已自动加入 ${result.preview.length} 项。核对下面的识别结果后，可以打分。` : '本次没有识别出任务或可加入的通知。如果原文有需要处理的事项，可以给低分。';
  const list=dialog.querySelector('.rating-result-list');
  for(const card of result.preview){
   const item=document.createElement('article');
   const title=document.createElement('h3');title.textContent=card.title;
   const meta=document.createElement('p');meta.className='status-note';
   const date=card.deadline?.value;
   meta.textContent=[card.content_type==='notice'?'通知':'任务',card.course_or_project,date ? '时间 '+date : '未注明时间'].filter(Boolean).join(' · ');
   item.append(title,meta);
   if(card.description){const detail=document.createElement('p');detail.textContent=card.description;item.append(detail);}
   list.append(item);
  }
  dialog.querySelector('.rating-result-score').append(evaluationForm(result,account,dimensionDefinitions));
  dialog.querySelector('button').onclick=()=>dialog.close();
  dialog.addEventListener('close',()=>dialog.remove(),{once:true});
  document.body.append(dialog);dialog.showModal();
 }catch{}finally{experimentBusy=false;}
}

const ratingPrompts = [
 '抱歉没能让您满意，请问有哪些地方需要改进？',
 '感谢您的反馈，哪些体验还不够好？',
 '感谢您的评价，我们还可以做些什么，让您用得更顺手？',
 '很高兴您用得不错！还有哪些细节可以做得更好？',
 '感谢您的认可！最喜欢哪些功能，或有什么新的期待？',
];

function showRating(uid) {
 const epoch = accountVersion();
 // Non-modal: never replaces a task editor or blocks ongoing work.
 const panel = document.createElement('section');
 panel.id = 'usage-rating';
 panel.className = 'usage-rating';
 panel.setAttribute('aria-label', '使用评分');
 panel.innerHTML = `<button type="button" data-rating-dismiss aria-label="关闭评分">×</button>
  <strong>用起来感觉怎么样？</strong>
  <div class="usage-rating-options" role="group" aria-label="1至5分">${[1,2,3,4,5].map(n => `<button type="button" data-rating="${n}" aria-label="${n}分" aria-pressed="false">${n}</button>`).join('')}</div>
  <form data-rating-feedback hidden>
   <p class="usage-rating-receipt" data-rating-receipt></p>
   <p class="usage-rating-prompt" data-rating-prompt tabindex="-1"></p>
   <div class="field"><textarea name="message" aria-label="使用反馈（选填）" maxlength="2000" rows="3" placeholder="欢迎告诉我们遇到的问题或建议……"></textarea></div>
   <div class="usage-rating-actions"><button class="btn primary" type="submit">提交反馈</button><button class="btn quiet" type="button" data-rating-skip>暂时跳过</button></div>
  </form>
  <div role="status" data-rating-status></div>`;
 const choices = [...panel.querySelectorAll('[data-rating]')];
 const form = panel.querySelector('[data-rating-feedback]');
 const status = panel.querySelector('[data-rating-status]');
 const submit = form.querySelector('[type="submit"]');
 const skip = form.querySelector('[data-rating-skip]');
 const input = form.querySelector('textarea');
 const prompt = panel.querySelector('[data-rating-prompt]');
 const receipt = panel.querySelector('[data-rating-receipt]');
 let saving = false, submitting = false, completed = false, closing = false;
 let selectedScore = 0, savedScore = 0, selection = 0, closeTimer;
 let ratingQueue = Promise.resolve();
 const sameAccount = () => accountVersion() === epoch && session.user?.id === uid && !session.changing;
 const current = () => panel.isConnected && sameAccount() && !closing;
 const close = () => {
  if (closing) return;
  closing = true;
  clearTimeout(closeTimer);
  panel.inert = true;
  panel.classList.add('is-closing');
  // Keep removal reliable when animations are reduced or interrupted.
  const duration = matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 220;
  setTimeout(() => panel.remove(), duration);
 };
 panel.addEventListener('animationend', event => {
  if (event.target === panel && event.animationName === 'usage-rating-out') panel.remove();
 });

 panel.addEventListener('click', event => {
  if (event.target.closest('[data-rating-dismiss]')) return close();
  if (event.target.closest('[data-rating-skip]')) return void finish(false);
  const choice = event.target.closest('[data-rating]');
  if (!choice || submitting || completed || !current()) return;
  const score = Number(choice.dataset.rating);
  if (score === selectedScore && (saving || score === savedScore)) return;
  selectedScore = score;
  const revision = ++selection;
  saving = true;
  submit.disabled = true;
  receipt.textContent = '';
  status.textContent = '正在保存评分…';
  choices.forEach(button => {
   button.setAttribute('aria-pressed', String(button === choice));
  });
  prompt.textContent = ratingPrompts[score - 1];
  form.hidden = false;
  // Serialize writes so a slower earlier request cannot overwrite the final choice.
  // Finishing a queued choice after dismissal still preserves the last selected score.
  ratingQueue = ratingQueue.then(async () => {
   if (!sameAccount()) return;
   try {
    await api('/api/usage/feedback', { kind: 'rating', score });
    savedScore = score;
    if (!current() || revision !== selection) return;
    receipt.textContent = `已记录您的 ${score} 分评分。`;
    status.textContent = '';
    submit.disabled = submitting;
   } catch (error) {
    if (!current() || revision !== selection) return;
    status.innerHTML = userErrorMarkup(error, 'feedback');
   } finally {
    if (revision === selection) saving = false;
   }
  });
 });

 const finish = async includeMessage => {
  if (submitting || completed || !selectedScore || !current()) return;
  const message = includeMessage ? new FormData(form).get('message').trim() : '';
  submitting = true;
  submit.disabled = true;
  skip.disabled = true;
  input.disabled = true;
  choices.forEach(button => { button.disabled = true; });
  try {
   // Skipping also waits for the final score to save before acknowledging it.
   await ratingQueue;
   if (!current() || savedScore !== selectedScore) return;
   status.textContent = message ? '正在提交反馈…' : '';
   if (message) await api('/api/usage/feedback', { kind: 'feedback', message });
   if (!current()) return;
   completed = true;
   form.hidden = true;
   status.textContent = '谢谢您的反馈，我们会继续努力！';
   panel.querySelector('[data-rating-dismiss]').focus({ preventScroll: true });
   // Include the exit animation in the 1.5-second acknowledgement window.
   closeTimer = setTimeout(close, 1280);
  } catch (error) {
   if (current()) status.innerHTML = userErrorMarkup(error, 'feedback');
  } finally {
   submitting = false;
   submit.disabled = completed || savedScore !== selectedScore;
   skip.disabled = completed;
   input.disabled = completed;
   choices.forEach(button => { button.disabled = completed; });
  }
 };
 form.addEventListener('submit', event => {
  event.preventDefault();
  event.stopPropagation();
  void finish(true);
 });
 document.body.append(panel);
}

export async function usageVisit(){
 if(document.visibilityState==='hidden')return;
 const uid=session.user?.id;
 const day=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
 const key=(uid||'guest')+':'+day;if(offeredFor===key)return;
 offeredFor=key;
 try{
  if(!uid){
   const response=await fetch('/api/usage/guest-visit',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:'{}'});
   if(!response.ok||(await response.json()).saved!==true)throw new Error('visit unavailable');
   return;
  }
  const result=await api('/api/usage/visit',{});
  if(session.user?.id!==uid)return;
  if(result.modelExperiment&&!experimentEnabled){
   experimentEnabled=true;
   experimentTimer=setInterval(()=>void experimentPrompt(),12000);
   void experimentPrompt();
  }
  if(!result.offerRating)return;
  showRating(uid);
 }catch{if(offeredFor===key)offeredFor=null;} // Analytics failure must not block ordinary use.
}
window.addEventListener('niuma:account-reset',()=>{offeredFor=null;experimentEnabled=false;clearInterval(experimentTimer);document.querySelector('#model-experiment-prompt')?.remove();document.querySelector('#usage-rating')?.remove();});
for(const event of ['click','keydown'])document.addEventListener(event,()=>{if(session.user)void usageVisit();});
window.addEventListener('niuma:session-ready',()=>{void usageVisit();});
document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible')void usageVisit();});
window.addEventListener('pageshow',()=>{void usageVisit();});
window.addEventListener('focus',()=>{void usageVisit();});
document.addEventListener('keydown',()=>{void usageVisit();});
