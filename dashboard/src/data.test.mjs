import test from "node:test";
import assert from "node:assert/strict";
import { number, totalUsage, alignObserved } from "./data.mjs";
test("missing measurements do not become zero", () => {
  assert.equal(number(null), "—");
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
