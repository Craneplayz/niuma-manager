import { syncRun } from "./sync-fixtures.js";

export function importTargetRoutes() {
  const stamp = "2026-12-11T08:20:00Z";
  const run = syncRun({ id: "teach:chosen", state: "partial_success", states: ["succeeded", "failed"], added: 3 });
  run.records[1].error = { code: "agent_timeout", failure: { reason: "model_timeout" }, retryable: true };
  const account = { account_id: "ma_one", address: "one@example.test", state: "active",
    counts: { added_tasks: 20, added_notices: 0 }, trial: { decided: true, state: "ready" }, last_checked_at: stamp,
    last_import: { run: "check", import_id: "mc_chosen", imported_at: stamp, listed: true, added: 1, failed: 0 } };
  const batch = (id, title, accountId = "ma_one") => ({
    importId: id, importKind: "mail", importedAt: stamp,
    importMail: { accountId, address: accountId === "ma_one" ? account.address : "two@example.test", run: "check" },
    request: { request_id: "req-" + id, records: [] }, result: { status: "success" },
    items: [{ id: "item-" + id, state: "applied", version: 1, candidate: { title } }],
  });
  return {
    "/api/sources/credentials": { configured: true, username: "synthetic" },
    "/api/sources/sync-runs": { contract_version: "source-sync/0.1", runs: [run],
      last_check: { run_id: run.run_id, state: run.state, updated_at: stamp, trigger: "manual", changed: true } },
    "/api/mail/accounts": { accounts: [account], limit: 5 },
    "/api/mail/providers": { providers: [] },
    "/api/mail/types": { types: [] },
    "/api/mail/profile": { types: {}, identity: {} },
    "/api/mail/ignored-senders": { senders: [] },
    "/api/sources/public/imports": { imports: [] },
    "/api/recognition/batches": [batch("mc_other", "另一封邮件", "ma_two"), batch("mc_chosen", "交实验报告")],
  };
}
