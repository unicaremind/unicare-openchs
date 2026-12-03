import assert from "node:assert/strict";
import { test } from "node:test";
import { codes, groupRequest, submissionSchema } from "../lib/contracts";
import { GatewayError, readLimited } from "../lib/backend";
import { POST } from "../app/api/group/route";

const pkg = {
  system: "DIP", version: "3.0", package_revision: "audit.1", artifact_hash: "0".repeat(64),
  dictionary_systems: { diagnosis: "synthetic", procedure: "synthetic" },
  dictionary_versions: { diagnosis: "test", procedure: "test" },
  production_ready: false, production_admitted: false,
};
const caseInput = {
  principal_diagnosis: "A09.0", secondary_diagnoses: null, diagnoses_complete: false,
  principal_procedure: null, secondary_procedures: null, procedures_complete: false,
  age: null, age_days: null, birth_weight: null, sex: "unknown",
  diagnosis_code_system: "synthetic", diagnosis_code_system_version: "test",
  procedure_code_system: "synthetic", procedure_code_system_version: "test",
};

test("incomplete empty lists stay unknown; confirmed empty lists and duplicates survive", () => {
  assert.equal(codes("", false), null);
  assert.deepEqual(codes("", true), []);
  assert.deepEqual(codes("A09.0\nA09.0", false), ["A09.0", "A09.0"]);
  assert.deepEqual(codes("A09.0, B00", false), ["A09.0", " B00"]);
});

test("submission pins research execution and rejects incomplete or malformed case declarations", () => {
  const input = submissionSchema.parse({ package: pkg, case: caseInput });
  assert.equal(groupRequest(input).mode, "research");
  assert.equal(groupRequest(input).artifact_hash, pkg.artifact_hash);
  assert.equal(groupRequest(input).case.age, null);
  for (const override of [
    { diagnoses_complete: true }, { procedures_complete: true },
    { age: -1 }, { principal_diagnosis: "A09.0 " },
    { secondary_diagnoses: ["A09.0\n"] }, { all_diagnoses: [] },
  ]) assert.equal(submissionSchema.safeParse({ package: pkg, case: { ...caseInput, ...override } }).success, false);
});

test("bounded reader rejects oversized bodies including without Content-Length", async () => {
  await assert.rejects(() => readLimited(new Request("http://localhost", { method: "POST", body: '"12345"' }), 4),
    (error: unknown) => error instanceof GatewayError && error.status === 413);
});

test("gateway blocks foreign origins and production payloads before contacting engine", async () => {
  const foreign = await POST(new Request("http://localhost/api/group", {
    method: "POST", headers: { origin: "http://other", "content-type": "application/json" }, body: "{}",
  }));
  assert.equal(foreign.status, 403);
  const production = await POST(new Request("http://localhost/api/group", {
    method: "POST", headers: { origin: "http://localhost", "content-type": "application/json" },
    body: JSON.stringify({ package: pkg, case: caseInput, mode: "production" }),
  }));
  assert.equal(production.status, 422);
});

test("gateway preserves business failures and rejects stale package responses and outages", async () => {
  const originalFetch = globalThis.fetch;
  const result = {
    ok: true, backend: "openchs", system: "DIP", status: "insufficient_data", group: null,
    candidates: [], reason_codes: ["MISSING_FACT"], missing_paths: ["/case/age"], trace: [], trace_truncated: false,
    execution_mode: "research", package_revision: pkg.package_revision, artifact_hash: pkg.artifact_hash,
  };
  const request = () => new Request("http://localhost/api/group", {
    method: "POST", headers: { origin: "http://localhost", "content-type": "application/json" },
    body: JSON.stringify({ package: pkg, case: caseInput }),
  });
  try {
    globalThis.fetch = async (_url, init) => {
      assert.equal(JSON.parse(String(init?.body)).mode, "research");
      return Response.json(result);
    };
    const valid = await POST(request());
    assert.equal(valid.status, 200);
    assert.equal((await valid.json()).status, "insufficient_data");
    const aliased = await POST(new Request("http://internal-listener:13000/api/group", {
      method: "POST", headers: {
        origin: "http://127.0.0.1:13000", host: "127.0.0.1:13000", "content-type": "application/json",
      }, body: JSON.stringify({ package: pkg, case: caseInput }),
    }));
    assert.equal(aliased.status, 200);
    const forgedForwardedHost = await POST(new Request("http://localhost/api/group", {
      method: "POST", headers: {
        origin: "http://foreign", host: "localhost", "x-forwarded-host": "foreign", "content-type": "application/json",
      }, body: JSON.stringify({ package: pkg, case: caseInput }),
    }));
    assert.equal(forgedForwardedHost.status, 403);
    globalThis.fetch = async () => Response.json({ ...result, artifact_hash: "1".repeat(64) });
    assert.equal((await POST(request())).status, 502);
    globalThis.fetch = async () => { throw new Error("private infrastructure details"); };
    const unavailable = await POST(request());
    assert.equal(unavailable.status, 503);
    assert.doesNotMatch(await unavailable.text(), /private infrastructure/);
  } finally { globalThis.fetch = originalFetch; }
});
