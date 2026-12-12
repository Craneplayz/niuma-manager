import { userErrorMarkup } from './user-errors.js';
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export function sourceLink(url,label='打开教学网原页面'){
 try{const u=new URL(url);if(!['http:','https:'].includes(u.protocol)||u.username||u.password)return '';return `<a class="story-link" href="${esc(u.href)}" target="_blank" rel="noopener noreferrer">${esc(label)} ↗</a>`;}catch{return '';}
}
function evidenceQuote(evidence,entry){
 const source=(entry.sources||[]).find(source=>source.input_id===evidence.input_id);
 const labels=[source?.label||entry.sourceLabel];
 if(evidence.asset_id)labels.push('附件 '+evidence.asset_id);
 const locator=evidence.locator;
 if(locator?.page!=null)labels.push('第 '+locator.page+' 页');
 if(locator?.paragraph!=null)labels.push('第 '+locator.paragraph+' 段');
 if(locator?.bbox)labels.push('区域 ['+locator.bbox.join(', ')+']');
 if(evidence.verification==='model_reported')labels.push('模型报告（model_reported），未经逐字核验');
 else if(evidence.verification)labels.push(evidence.verification);
 return `<blockquote>${labels.filter(Boolean).length?`<small>${labels.filter(Boolean).map(esc).join(' · ')}</small>`:''}${esc(evidence.quote)}</blockquote>`;
}
const READ_STATES={complete:'已读取',partial:'部分读取',unread:'未读取',failed:'读取失败',unsupported:'格式不支持'};
const KIND_LABELS={attachment:'附件',content_image:'正文图片'};
export function supportMarkup(entry){
 const support=entry.sourceEvidence;if(!support)return '';
 const docs=new Map((support.course_context?.documents||[]).map(doc=>[doc.ref_id,doc]));
 const refs=support.references||[];
 const context=refs.filter(ref=>ref.kind==='course_context'&&ref.text);
 const files=refs.filter(ref=>ref.kind!=='course_context');
 const omitted=support.course_context?.omitted_documents||0;
 const contextHtml=context.length?`<section class="task-evidence-context"><h4>课程资料旁证</h4><p class="evidence-hint">识别时参考了同一课程的其他资料，用来补充日期或要求。</p>${context.map(ref=>{const doc=docs.get(ref.ref_id);const label=ref.label||doc?.source_label||'课程资料';return `<blockquote><small>${esc(label)}${doc?.source_url?' '+sourceLink(doc.source_url,'打开资料'):''}</small>${esc(ref.text)}</blockquote>`;}).join('')}${omitted?`<p class="evidence-hint">另有 ${Number(omitted)||0} 份课程资料因篇幅未纳入。</p>`:''}</section>`:omitted?`<p class="evidence-hint">有 ${Number(omitted)||0} 份课程资料因篇幅未纳入识别。</p>`:'';
 const fileHtml=files.length?`<section class="task-evidence-files"><h4>附件读取情况</h4><ul>${files.map(ref=>{const tags=[ref.read_state&&READ_STATES[ref.read_state],ref.excluded&&'未纳入本次识别'].filter(Boolean);return `<li><span class="evidence-file-kind">${esc(KIND_LABELS[ref.kind]||'材料')}</span><span class="evidence-file-name">${esc(ref.label||ref.ref_id)}</span>${tags.map(tag=>`<span class="evidence-file-state${tag==='已读取'?'':' is-warn'}">${esc(tag)}</span>`).join('')}</li>`;}).join('')}</ul>${files.some(ref=>ref.excluded||['partial','unread','failed','unsupported'].includes(ref.read_state))?'<p class="evidence-hint">没读到的内容可能包含要求或日期，必要时请打开原页面核对。</p>':''}</section>`:'';
 return contextHtml+fileHtml;
}
export function evidenceMarkup(entries){
 if(!entries.length)return '<p class="evidence-empty">这项任务没有保存识别证据。</p>';
 return entries.map(entry=>{
 const original=entry.original||'';
 const seen=new Set();
 const quotes=(entry.quotes||[]).filter(evidence=>{
  if(!evidence.quote)return false;
  const independent=evidence.asset_id||evidence.locator||evidence.verification;
  if(!independent&&original.includes(evidence.quote))return false;
  const key=JSON.stringify([evidence.input_id,evidence.field,evidence.asset_id,evidence.quote,evidence.locator,evidence.verification]);
  if(seen.has(key))return false;seen.add(key);return true;
 });
 const sources=[...(entry.sources||[])];if(entry.sourceUrl&&!sources.some(s=>s.url===entry.sourceUrl))sources.unshift({url:entry.sourceUrl,label:entry.sourceLabel,platform:entry.platform});
 return `<article class="task-evidence-entry"><div class="task-evidence-links">${sources.map(s=>`${esc(s.label||entry.sourceLabel||'通知来源')} ${sourceLink(s.url,(s.platform||entry.platform)==='teaching_web'?'打开教学网原页面':'打开来源页面')}`).join('<br>')}</div>${original?`<details><summary>查看完整通知原文</summary><pre>${esc(original)}</pre></details>`:''}${quotes.length?`<section class="task-evidence-quotes"><h4>来源证据摘录</h4>${quotes.map(evidence=>evidenceQuote(evidence,entry)).join('')}</section>`:''}${supportMarkup(entry)}</article>`;
 }).join('');
}
export async function loadTaskEvidence(taskId,container,request){
 // Returns how many entries were found, or null when reading failed or the drawer moved on.
 container.dataset.evidenceTask=taskId;
 const current=()=>container.isConnected&&container.dataset.evidenceTask===taskId;
 try{const result=await request('/api/recognition/task-evidence',{task_id:taskId});if(!current())return null;const evidence=Array.isArray(result.evidence)?result.evidence:[];const section=container.closest('.drawer-evidence');if(!evidence.length&&section){section.hidden=true;return 0;}container.innerHTML=evidenceMarkup(evidence);return evidence.length;}
 catch(error){if(current())container.innerHTML=`${userErrorMarkup(error,'task_evidence')}<button type="button" class="btn" data-task-evidence="${esc(taskId)}">重试查看原文</button>`;return null;}
}
