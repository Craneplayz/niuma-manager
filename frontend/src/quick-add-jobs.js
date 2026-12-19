// The server commits the resulting tasks even if the page closes. Keep only job
// identifiers here so this tab can resume displaying progress after a refresh.
import { api, session } from "./team-store.js";
import { importErrorMessage } from "./user-errors.js";
import { canRetryMaterial } from "./quick-import-data.js";
import { newId } from "./id.js";

export function createQuickAddJobs({ render, refreshTasks, updateProgress, escapeHtml, toast, openHistory, onRecognitionResults }) {
  let owner, jobs = [], timer, checking = false, generation = 0;
  let delay = 400;
  // A second pending job can wake the poller before a retry is acknowledged.
  const retrying = new Set();
  const needsRead = job => !job.message && !retrying.has(job);
  const progressLabel = job => job.queued ? "已收到，正在排队等待识别…" : "正在识别，完成后将自动加入清单…";
  function persist() {
    try { sessionStorage.setItem("quick-add:" + owner, JSON.stringify(jobs)); } catch {}
  }
  function schedule(wait = delay) {
    clearTimeout(timer);
    if (!checking && jobs.some(needsRead)) timer = setTimeout(check, wait);
  }
  function syncAccount() {
    const next = session.user?.id;
    if (next === owner) return;
    clearTimeout(timer);
    generation++;
    owner = next; jobs = []; checking = false;
    if (!owner) return;
    try {
      const saved = JSON.parse(sessionStorage.getItem("quick-add:" + owner) || "[]");
      // A reload can abort an in-flight poll. Only a terminal receipt may
      // require a manual retry. Resume reads without re-submitting the import.
      jobs = saved.filter(job => job?.id).map(job => {
        if (!job.failed) delete job.message;
        return job;
      });
    } catch {}
    schedule(0);
  }
  function canRetryFile(requestId) {
    syncAccount();
    return jobs.some(job => job.kind === "files" && job.requestId === requestId &&
      job.failed && job.message && !job.retryBlocked);
  }
  function track(job) {
    syncAccount();
    if (!jobs.some(j => j.id === job.id)) jobs.push(job);
    delay = 400;
    persist(); schedule(0);
  }
  async function check() {
    const epoch = generation, account = owner, batch = jobs.filter(needsRead);
    const current = job => account === session.user?.id && jobs.includes(job);
    checking = true;
    let textJobs, changed = false, progressChanged = false;
    const finished = [];
    async function readJob(job) {
      if (!current(job)) return;
      try {
        const isFile = job.kind === "files";
        let receipt;
        if (isFile) receipt = await api("/api/materials/imports/" + encodeURIComponent(job.id));
        else {
          const response = await (textJobs ??= api("/api/recognition/text-jobs"));
          receipt = response.jobs.find(item => item.request_id === job.id);
          if (!receipt && current(job)) {
            const detail = await api("/api/recognition/text-jobs/" + encodeURIComponent(job.id));
            receipt = detail.jobs[0];
          }
        }
        if (!current(job)) return;
        const status = isFile ? receipt.status : receipt.state;
        if (["running", "queued", "recognizing"].includes(status)) {
          if (isFile && job.retryBlocked) delete job.retryBlocked;
          const queued = !isFile && status === "queued";
          if (Boolean(job.queued) !== queued) {
            job.queued = queued;
            progressChanged = true;
            updateProgress(job.id, progressLabel(job));
          }
        } else return { job, receipt, status };
      } catch (error) {
        if (current(job)) { job.message = importErrorMessage(error); changed = true; }
      }
    }
    for (let i = 0; i < batch.length; i += 4) {
      const results = await Promise.all(batch.slice(i, i + 4).map(readJob));
      finished.push(...results.filter(item => item && current(item.job)));
    }
    if (finished.length && current(finished[0].job)) {
      try {
        const counts = await refreshTasks(finished.map(item => item.job.requestId));
        for (const { job, receipt, status } of finished) {
          if (!current(job)) continue;
          const count = counts.get(job.requestId) || 0;
          if (["success","succeeded","no_tasks"].includes(status)) {
            jobs = jobs.filter(j => j !== job);
            toast(count ? "已加入 " + count + " 条" : "未识别出可加入的任务", undefined,
              openHistory ? { label: "导入记录", linkMessage: true, run: () => openHistory(job.requestId) } : undefined);
            if (job.kind !== "files") void onRecognitionResults?.();
          } else {
            job.attempt = receipt.attempt;
            job.failed = true;
            if (job.kind === "files") {
              job.retryBlocked = job.retryBlocked || job.retries >= 3 || !canRetryMaterial(receipt.result);
            }
            const errors = receipt.result?.errors || [];
            const cause = receipt.error || errors[0] || { code: status };
            const failed = receipt.progress?.failed_records ?? errors.length;
            let message;
            if (!job.retryBlocked) message = importErrorMessage(cause);
            else if (job.retries >= 3) message = "已达到重试次数上限，请检查未完成的文件后重新上传。";
            else message = "文件无法继续处理，请检查未完成的文件后重新上传。";
            job.message = (count ? "已加入 " + count + " 条 · " : "") +
              (failed ? failed + " 条失败，" : "") + message;
          }
        }
      } catch (error) {
        for (const { job } of finished) if (current(job)) job.message = importErrorMessage(error);
      }
      changed = true;
    }
    if (epoch === generation) {
      checking = false;
      if (changed || progressChanged) persist();
      if (changed) render();
      schedule();
      delay = Math.min(1200, delay * 2);
    }
  }
  async function action(button) {
    const job = jobs.find(j => j.id === button.dataset.quickJob);
    if (!job || !job.message) return;
    if (button.dataset.jobAction === "history") return openHistory?.(job.requestId);
    if (button.dataset.jobAction === "dismiss") jobs = jobs.filter(j => j !== job);
    else {
      if (job.retryBlocked && job.failed) return;
      const account = owner;
      retrying.add(job);
      const failed = job.failed;
      delete job.message;
      render();
      try {
        if (failed) {
          if (job.kind === "files") {
            job.retryId ||= newId();
            persist();
            await api("/api/materials/imports/" + encodeURIComponent(job.id) + "/retry", { retry_id: job.retryId });
            job.retries = (job.retries || 0) + 1;
            delete job.retryId;
          } else await api("/api/recognition/text-jobs/" + encodeURIComponent(job.id) + "/retry", { attempt: job.attempt });
        }
        delete job.failed;
      } catch (e) {
        if (job.kind === "files" && e.code === "invalid_job_state") {
          // Another tab may have finished it. Reconcile by reading, never by resubmitting.
          delete job.failed;
          delete job.retryId;
          job.retryBlocked = true;
        } else job.message = importErrorMessage(e);
      } finally {
        retrying.delete(job);
      }
      if (account !== owner) return;
    }
    delay = 400;
    persist(); render(); schedule(0);
  }
  function markup() {
    syncAccount();
    return jobs.map(job => {
      const id = escapeHtml(job.id);
      return '<p class="status-note" role="status" data-quick-status="' + id + '">' + (job.message ? (job.failed && openHistory
        ? '<button class="import-status-link" data-quick-job="' + id + '" data-job-action="history" type="button">' + escapeHtml(job.message) + '</button>'
        : escapeHtml(job.message)) +
        (job.retryBlocked && job.failed ? "" : ' <button class="btn quiet" data-quick-job="' + id + '" data-job-action="retry">重试</button>') +
        ' <button class="btn quiet" data-quick-job="' + id + '" data-job-action="dismiss">关闭</button>'
        : progressLabel(job)) + '</p>';
    }).join("");
  }
  return { track, markup, action, syncAccount, canRetryFile };
}
