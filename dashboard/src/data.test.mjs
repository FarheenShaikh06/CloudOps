import test from "node:test";
import assert from "node:assert/strict";
import {
  alignObserved,
  benchmarkEvents,
  faultProgress,
  number,
  totalUsage,
  trafficDuration,
} from "./data.mjs";
test("missing measurements do not become zero", () => {
  assert.equal(number(null), "—");
  assert.equal(number(""), "—");
  assert.equal(number(false), "—");
  assert.equal(number(0), "0");
  assert.equal(
    totalUsage([{ usage: { available: false, cpu_cores: null } }], "cpu_cores"),
    null,
  );
});
test("replica comparison never backfills before observation or holds stale state", () => {
  assert.deepEqual(
    alignObserved(
      [
        [5, 1],
        [10, 2],
        [25, 3],
        [40, 4],
      ],
      [[10, 2]],
      20,
    ),
    [
      [5, 10, 25, 40],
      [1, 2, 3, 4],
      [null, 2, 2, null],
    ],
  );
});

test("an explicit replica gap invalidates a recent sample until the next observation", () => {
  const primary = [[5, 1], [10, null], [15, 2], [20, 0], [25, 2]];
  const readiness = [[20, 0], [5, 3], [10, null]];
  assert.deepEqual(alignObserved(primary, readiness), [
    [5, 10, 15, 20, 25],
    [1, null, 2, 0, 2],
    [3, null, null, 0, 0],
  ]);
});

test("replacement traffic requires an integer duration within the API bounds", () => {
  for (const input of ["", " ", "0", "4", "5.5", "181", "NaN", "Infinity", null]) {
    assert.equal(trafficDuration(input), null);
  }
  for (const input of ["5", 30, "180"]) {
    assert.equal(trafficDuration(input), Number(input));
  }
});

test("only an applied fault shows an acknowledgement", () => {
  assert.match(faultProgress({ status: "applied" }), /^Fault acknowledged/);
  assert.equal(faultProgress({ status: "requested" }), "Awaiting acknowledgement");
  assert.equal(faultProgress({ status: "failed", reason: "Rejected" }), "Rejected");
  assert.equal(faultProgress({ status: "failed" }), "No acknowledgement recorded");
});

test("saved incidents use their nested detection time in the cross-table timeline", () => {
  const detection = "2026-12-01T10:00:00Z";
  const rows = benchmarkEvents({
    actions: [{ id: 6, created_at: "2026-12-01T10:00:03Z" }],
    decisions: [{ id: 8 }, { id: 7, created_at: "2026-12-01T09:59:50Z" }],
    incidents: [{ id: 2, data: { detected_at: detection } }],
  });
  assert.deepEqual(rows.map((row) => row.event.id), [7, 2, 6, 8]);
  assert.equal(rows[1].timestamp, detection);
  assert.equal(rows[3].timestamp, null);
  assert.deepEqual(benchmarkEvents(null), []);
});
