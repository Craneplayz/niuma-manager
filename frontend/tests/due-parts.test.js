import test from "node:test";
import assert from "node:assert/strict";
import { dueParts } from "../src/task-model.js";

test("old string deadlines are read without loss", () => {
  assert.deepEqual(dueParts("2030-12-09"), { date: "2030-12-09", time: "" });
  assert.deepEqual(dueParts("2030-12-09T15:30:00Z"), { date: "2030-12-09", time: "23:30" });
  assert.deepEqual(dueParts({ date: "2030-12-09", time: "09:00" }), { date: "2030-12-09", time: "09:00" });
  assert.deepEqual(dueParts("not a date"), { date: "", time: "" });
  assert.deepEqual(dueParts(null), { date: "", time: "" });
});
