/** Hour 24 and impossible calendar days are not lease deadlines.
 * Date.parse rolls them forward, which would let complete treat the lease as
 * active and retire it. The canonical clock rejects the token instead. */
import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {mkdtemp, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {executeCoordinationTodoTerminalLifecycle as execute,
  type CoordinationTodoTerminalLifecycleInput} from "../../loopx/control_plane/coordination/todo_terminal_lifecycle.ts";
import {authorityProjectionFixture} from "./authority_projection_fixture.ts";

const BODY = "Keep the original lease deadline.";

function digest(text: string): string {
  return createHash("sha256").update(text, "utf8").digest("hex");
}

function request(now: Date, operationId: string): CoordinationTodoTerminalLifecycleInput {
  return {
    goal_id: "lease-deadline",
    todo_id: "todo_deadline",
    expected_role: "agent",
    command: "complete",
    actor_agent_id: "agent-a",
    registered_agents: ["agent-a"],
    lifecycle_grants: [],
    authority_reason: null,
    decision_outcome: null,
    operation_identity: {kind: "explicit", operation_id: operationId},
    expected_todo_text_sha256: digest(BODY),
    lease_idempotency_key: "deadline-lease",
    lease_expected_version: 1,
    allow_user_gate_auto_acquire: false,
    requested_no_followup: false,
    requested_completion_turn_key: "turn-lease-deadline",
    requested_completion_identity_source: "turn_settlement",
    linked_successor_todo_ids: [],
    successor_intents: [],
    note: "Verified artifact",
    evidence: "Independent artifact check passed",
    reason: null,
    clear_claim: false,
    validation_declaration: null,
    validation_receipt: null,
    completion_policy_request: null,
    dry_run: false,
    now,
  };
}

async function seeded(expiresAt: string): Promise<{store: FileAuthorityStore; directory: string}> {
  const directory = await mkdtemp(join(tmpdir(), "loopx-lease-deadline-"));
  const store = new FileAuthorityStore(directory, "lease-deadline");
  const todo: JsonObject = {
    todo_id: "todo_deadline",
    role: "agent",
    status: "open",
    done: false,
    archive_state: "active",
    text: BODY,
    task_class: "advancement_task",
    claimed_by: "agent-a",
  };
  const lease: JsonObject = {
    schema_version: "task_lease_v0",
    goal_id: "lease-deadline",
    todo_id: "todo_deadline",
    owner: "agent-a",
    idempotency_key: "deadline-lease",
    write_scopes: ["loopx/control_plane/**"],
    version: 1,
    lease_epoch: 1,
    acquired_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    expires_at: expiresAt,
    status: "active",
  };
  await store.commitAuthority({
    operation_id: "seed",
    expected_provider_revision: null,
    next_projection: authorityProjectionFixture("lease-deadline", [todo], [lease], "native", {
      handoff_mode: "hard_lease",
    }),
    events: [],
    receipts: [],
  });
  return {store, directory};
}

async function loadedHead(store: FileAuthorityStore): Promise<JsonObject> {
  const head = await store.loadAuthority();
  assert.equal(head.status, "loaded");
  if (head.status !== "loaded") throw new Error("fixture head missing");
  return head.head;
}

test("complete does not keep a rolled lease deadline active", async () => {
  const cases = [
    {expiresAt: "2026-01-01T24:00:00Z", now: new Date("2026-01-01T23:30:00Z")},
    {expiresAt: "2026-02-30T10:00:00Z", now: new Date("2026-02-28T12:00:00Z")},
  ];
  for (const [index, item] of cases.entries()) {
    const {store, directory} = await seeded(item.expiresAt);
    try {
      const before = await loadedHead(store);
      const result = await execute(store, request(item.now, `complete-rolled-${index}`));
      assert.equal(result.status, "failed", JSON.stringify(result));
      assert.equal(result.changed, false);
      assert.equal(result.reason_code, "invalid_coordination_todo_terminal_lifecycle");
      assert.match(String(result.reason), /expires_at must be a valid timestamp/);
      assert.deepEqual(await loadedHead(store), before);
      const lease = (before.leases as JsonObject[]).find(row => row.todo_id === "todo_deadline");
      assert.equal(lease?.status, "active");
      assert.equal(lease?.expires_at, item.expiresAt);
    } finally {
      await rm(directory, {recursive: true, force: true});
    }
  }
});

test("complete still retires a valid active lease deadline", async () => {
  const {store, directory} = await seeded("2026-01-02T00:00:00Z");
  try {
    const result = await execute(store, request(new Date("2026-01-01T23:30:00Z"), "complete-valid"));
    assert.equal(result.status, "applied", JSON.stringify(result));
    const head = await loadedHead(store);
    const todo = (head.todos as JsonObject[]).find(row => row.todo_id === "todo_deadline");
    const lease = (head.leases as JsonObject[]).find(row => row.todo_id === "todo_deadline");
    assert.equal(todo?.status, "done");
    assert.equal(lease?.status, "released");
    assert.equal(lease?.expires_at, "2026-01-02T00:00:00Z");
  } finally {
    await rm(directory, {recursive: true, force: true});
  }
});
