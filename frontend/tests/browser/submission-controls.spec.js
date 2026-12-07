import { test, expect } from "@playwright/test";
import { readFile } from "node:fs/promises";

const fixture = JSON.parse(await readFile(new URL("../../../contracts/examples/submission-operations-v01-cases.json", import.meta.url), "utf8"));
const root = "/api/sources/submissions";

test("teaching submissions show every action and save against the visible snapshot", async ({ page }, info) => {
  const detail = structuredClone(fixture.cases[0].record);
  const { observation } = detail;
  observation.review_pending = true;
  const [assignment, independent] = observation.actions;
  const operations = [];
  const available = [detail.record_id, "record:older"];
  let conflict = true;
  await page.route("**/api/**", async route => {
    const req = route.request(), url = new URL(req.url()), path = decodeURIComponent(url.pathname);
    let json = {};
    if (path === "/api/auth/me") json = { user: { id: "fixture", name: "合成账号" } };
    else if (path === "/api/workspace") json = { tasks: { version: 0, value: [] } };
    else if (path === "/api/recognition/batches") json = [];
    else if (path === "/api/recognition/text-jobs") json = { jobs: [] };
    else if (path === "/api/sources/credentials") json = { configured: true, source_account_id: "source:teaching" };
    else if (path === "/api/sources/sync-runs") json = { runs: [] };
    else if (path === root) {
      expect(url.searchParams.get("source_account_id")).toBe("source:teaching");
      const more = url.searchParams.has("cursor");
      if (more) expect(url.searchParams.get("cursor")).toBe(detail.record_id);
      json = { records: [{ record_id: available[Number(more)], label: more ? "旧作业" : detail.label }], next_cursor: more ? null : detail.record_id };
    } else if (path === root + "/" + detail.record_id) {
      json = detail;
    } else if (path === root + "/" + detail.record_id + "/source") {
      expect(url.searchParams.get("expected_snapshot_id")).toBe(observation.snapshot.snapshot_id);
      expect(url.searchParams.get("expected_control_revision")).toBe(String(observation.control_revision));
      json = { records: [{ text: "阅读资料后完成第二次作业。", text_quality: "partial",
        upstream_hints: { references: [{ label: "合成附件.pdf", read_state: "unread" }] } }] };
    } else if (path === root + "/" + detail.record_id + "/operations") {
      const body = req.postDataJSON();
      expect(body.record_id).toBe(detail.record_id);
      expect(body.expected_control_revision).toBe(observation.control_revision);
      expect(body.expected_snapshot_id).toBe(observation.snapshot.snapshot_id);
      operations.push(body);
      observation.control_revision++;
      if (conflict) {
        conflict = false;
        return route.fulfill({ status: 409, json: { error: "版本已变化" } });
      }
      if (body.kind === "associate_actions") {
        expect(body.links).toEqual([{ action_id: assignment.action_id, relation: "assignment_submission" },
          { action_id: independent.action_id, relation: "other" }]);
        assignment.relation = "assignment_submission";
        assignment.decision = "completed";
        observation.scope = body.scope;
      }
      if (body.kind === "resolve_source_review") observation.review_pending = false;
      if (body.kind === "reopen_actions") {
        assignment.decision = "confirmed";
        assignment.source_completion_paused = true;
      }
      if (body.kind === "resume_source_completion") assignment.source_completion_paused = false;
      if (body.kind.endsWith("completion") || body.kind === "reopen_actions")
        expect(body.action_ids).toEqual([assignment.action_id]);
    }
    await route.fulfill({ json });
  });

  await page.goto("/?page=import&importSource=teaching");
  await page.getByRole("button", { name: "作业与提交状态" }).click();
  const dialog = page.getByRole("dialog", { name: "作业与提交状态" });
  await dialog.getByRole("button", { name: "加载更多作业" }).click();
  await expect(dialog.getByRole("button", { name: "旧作业" })).toBeVisible();
  await dialog.getByRole("button", { name: detail.label }).click();
  await dialog.getByText("查看原文与附件", { exact: true }).click();
  await expect(dialog.getByText("合成附件.pdf · 未读取")).toBeVisible();
  await expect(dialog.getByRole("option", { name: "全部任务都随作业提交" })).toHaveAttribute("disabled", "");
  const assignmentLink = dialog.getByRole("combobox", { name: "提交第二次作业的提交关系" });
  const independentLink = dialog.getByRole("combobox", { name: "准备下次讨论的提交关系" });
  await expect(independentLink).toHaveValue("other");
  await assignmentLink.selectOption("assignment_submission");
  await dialog.getByLabel("通知范围").selectOption("mixed");
  await dialog.getByRole("button", { name: "保存关联" }).click();
  await expect(dialog.getByText("来源或提交关联已更新，请核对最新内容后再次确认。")).toBeVisible();
  await expect(assignmentLink).toHaveValue("unknown");
  await assignmentLink.selectOption("assignment_submission");
  await dialog.getByLabel("通知范围").selectOption("mixed");
  await dialog.getByRole("button", { name: "确认当前状态" }).click();
  await expect(dialog.getByText("提交状态已确认。")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "确认当前状态" })).toHaveCount(0);
  await expect(assignmentLink).toHaveValue("assignment_submission");
  await expect(dialog.getByLabel("通知范围")).toHaveValue("mixed");
  expect(operations.at(-1)).not.toHaveProperty("links");
  await dialog.getByRole("button", { name: "保存关联" }).click();
  await expect(dialog.getByText("提交关联已保存。")).toBeVisible();
  await dialog.getByRole("button", { name: "重新打开并暂停自动完成" }).click();
  await expect(dialog.getByText("任务已重新打开，自动完成已暂停。")).toBeVisible();
  await dialog.getByRole("button", { name: "恢复自动完成" }).click();
  await expect(dialog.getByRole("button", { name: "恢复自动完成" })).toHaveCount(0);
  await dialog.getByRole("button", { name: "暂停自动完成", exact: true }).click();
  await expect(dialog.getByText("自动完成已暂停。", { exact: true })).toBeVisible();
  expect(operations.map(body => body.kind)).toEqual(["associate_actions", "resolve_source_review", "associate_actions", "reopen_actions", "resume_source_completion", "reopen_actions"]);
  if (process.env.NIUMA_SUBMISSION_SCREENSHOTS)
    await dialog.screenshot({ path: process.env.NIUMA_SUBMISSION_SCREENSHOTS + "/submission-" + info.project.name + ".png" });
});
