/**
 * Free remaining must drop immediately after a successful scan result.
 * Run: node --input-type=module mobile/src/lib/plans.usage.test.js
 */
import { applySuccessfulScanUsage, scanAllowance } from "./plans.js";

function assert(cond, msg) {
  if (!cond) throw new Error(msg || "assertion failed");
}

const next = applySuccessfulScanUsage({ tier: "free", limit: 3, used: 0, remaining: 3 });
assert(next.used === 1, `used=${next.used}`);
assert(next.remaining === 2, `remaining=${next.remaining}`);
assert(scanAllowance(next, "free").remaining === 2, "scanAllowance remaining");

const capped = applySuccessfulScanUsage({ tier: "free", limit: 3, used: 3, remaining: 0 });
assert(capped.used === 3 && capped.remaining === 0, "capped at limit");

console.log("plans.usage.test.js OK");
