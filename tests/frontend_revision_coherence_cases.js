const source = require("fs").readFileSync(process.argv[2], "utf8");
const fn = new Function(source + "\nreturn {evaluateReadinessPair, renderEvidenceSummary, witnessCountLabel, scientificReadinessLabel};");
const h = fn();
const revA = "a".repeat(40);
const revB = "b".repeat(40);
const token = "2026-12-26T14:28:34.123456+00:00";
const newer = "2026-12-26T14:29:10.000001+00:00";
const older = "2026-12-26T13:00:00.000000+00:00";
function obs(extra={}) {
  return {
    schema: "wink.observatory.public-evidence/v1",
    dataset_revision: revA,
    readback_at: token,
    source_snapshot_at: "2026-12-26T14:20:00+00:00",
    producer_telemetry_state: "FRESH",
    source_state: "PUBLIC_DATASET_READBACK",
    operator_itemized: 7,
    witness_records: 0,
    witness_series_status: "NOT_STARTED",
    heldout_verdict: "PUBLISHED_WITH_OPEN_FINDINGS",
    independent_lab_verified: false,
    protocol_digest: "c".repeat(64),
    heldout_digest: "d".repeat(64),
    bench_digest: "e".repeat(64),
    ...extra
  };
}
function ready(extra={}, status=200) {
  return {status, body: {
    public_dataset: "READABLE",
    source_state: "RECENT_READBACK_CACHE",
    producer_telemetry_state: "FRESH",
    dataset_revision: revA,
    readback_at: token,
    scientific_ready: false,
    wetlab_instrument: "NOT_CONNECTED",
    ...extra
  }};
}
function row(rows, label) {
  const found = rows.find(item => item[0] === label);
  if (!found) throw new Error("missing row " + label);
  return found[1];
}
const failures = [];
function check(name, cond, detail) {
  if (!cond) failures.push(name + (detail ? ": " + detail : ""));
}
const paired = h.evaluateReadinessPair(obs(), ready());
check("paired", paired.paired === true && paired.reason === "PAIRED" && paired.needsReread === false, JSON.stringify(paired));
check("paired science false", paired.scientificLabel === "No", paired.scientificLabel);
check("paired not approval", paired.readinessLabel.includes("Not scientific approval"), paired.readinessLabel);
const claimed = h.evaluateReadinessPair(obs(), ready({scientific_ready: true}));
check("claimed science stays hold", claimed.scientificLabel === "HOLD", claimed.scientificLabel);
const mismatch = h.evaluateReadinessPair(obs(), ready({dataset_revision: revB}));
check("mismatch unknown", mismatch.paired === false && mismatch.readinessLabel === "UNKNOWN" && mismatch.scientificLabel === "UNKNOWN" && mismatch.needsReread === true, JSON.stringify(mismatch));
check("mismatch reason", mismatch.reason === "REVISION_MISMATCH", mismatch.reason);
const newerDigest = h.evaluateReadinessPair(obs(), ready({dataset_revision: revB, readback_at: newer}));
check("new digest unknown", newerDigest.readinessLabel === "UNKNOWN" && newerDigest.needsReread === true, JSON.stringify(newerDigest));
const expired = h.evaluateReadinessPair(obs(), ready({readback_at: older}));
check("expired token unknown", expired.reason === "READBACK_TOKEN_MISMATCH" && expired.readinessLabel === "UNKNOWN" && expired.scientificLabel === "UNKNOWN", JSON.stringify(expired));
const malformed = h.evaluateReadinessPair(obs(), {status: 200, body: null});
check("malformed unknown", malformed.readinessLabel === "UNKNOWN" && malformed.needsReread === true, JSON.stringify(malformed));
const badIdentity = h.evaluateReadinessPair(obs({dataset_revision: "not-a-revision"}), ready());
const placeholder = {dataset_revision: "0".repeat(40)};
const nullRevision = h.evaluateReadinessPair(obs(placeholder), ready(placeholder));
check("null revision refused", nullRevision.reason === "MALFORMED_IDENTITY" && !nullRevision.paired, JSON.stringify(nullRevision));
check("malformed identity", badIdentity.reason === "MALFORMED_IDENTITY" && badIdentity.readinessLabel === "UNKNOWN", JSON.stringify(badIdentity));
const timeout = h.evaluateReadinessPair(obs(), {status: 0, body: null, timedOut: true});
check("timeout unknown", timeout.reason === "READINESS_TIMEOUT" && timeout.readinessLabel === "UNKNOWN", JSON.stringify(timeout));
const degraded = h.evaluateReadinessPair(obs(), ready({public_dataset: "UNAVAILABLE", scientific_ready: false}, 503));
check("503 not success", degraded.readinessLabel.includes("Not ready") && degraded.readinessLabel.includes("503") && !degraded.readinessLabel.includes("Paired readback"), degraded.readinessLabel);
check("503 science unknown", degraded.scientificLabel === "UNKNOWN", degraded.scientificLabel);
check("503 no reread", degraded.needsReread === false, String(degraded.needsReread));
const degradedMismatch = h.evaluateReadinessPair(obs(), ready({dataset_revision: revB}, 503));
check("503 mismatch unknown", degradedMismatch.readinessLabel === "UNKNOWN" && degradedMismatch.paired === false, JSON.stringify(degradedMismatch));
check("null witness", h.witnessCountLabel(null) === "Unknown / unavailable");
check("undefined witness", h.witnessCountLabel(undefined) === "Unknown / unavailable");
check("zero witness", h.witnessCountLabel(0) === "0");
check("positive witness", h.witnessCountLabel(4) === "4");
const rowsNull = h.renderEvidenceSummary(obs({witness_records: null}), ready(), {sourceSha: revB}, paired);
check("render null witness", row(rowsNull, "Witness records") === "Unknown / unavailable", row(rowsNull, "Witness records"));
const rowsZero = h.renderEvidenceSummary(obs({witness_records: 0}), ready(), {sourceSha: revA}, paired);
check("render zero witness", row(rowsZero, "Witness records") === "0", row(rowsZero, "Witness records"));
check("scene separate", row(rowsNull, "Scene revision") === revB && row(rowsNull, "Fleet dataset revision") === revA);
check("protocol digest", row(rowsZero, "Protocol content digest") === "c".repeat(64));
check("eval digest", row(rowsZero, "Held-out eval digest") === "d".repeat(64));
check("instrument", row(rowsZero, "Wet-lab instrument") === "not connected", row(rowsZero, "Wet-lab instrument"));
const rowsMismatch = h.renderEvidenceSummary(obs(), ready({dataset_revision: revB}), {sourceSha: revA}, mismatch);
check("render mismatch readiness", row(rowsMismatch, "Readiness") === "UNKNOWN");
check("render mismatch science", row(rowsMismatch, "Scientific readiness") === "UNKNOWN");
check("render mismatch instrument", row(rowsMismatch, "Wet-lab instrument") === "UNKNOWN");
// Association describes the two API responses, independently of the scene and of readiness.
check("scene cannot change API association", row(rowsNull, "Readback association") === "API revision and token match");
check("scene cannot repair API mismatch", row(rowsMismatch, "Readback association") === "API revisions differ");
for (const [status, fields, association, readiness] of [
  [503, {}, "API revision and token match", "Not ready"],
  [200, {producer_telemetry_state:"STALE"}, "API revision and token match", "Not ready"],
  [200, {public_dataset:"UNAVAILABLE"}, "API revision and token match", "Not ready"],
  [200, {readback_at:older}, "API tokens differ", "UNKNOWN"],
  [200, {dataset_revision:revB,readback_at:older}, "API revisions and tokens differ", "UNKNOWN"],
  [200, {readback_at:null}, "UNKNOWN", "UNKNOWN"],
]) {
  const rows = h.renderEvidenceSummary(obs(), ready(fields, status), null);
  check("association: " + association, row(rows, "Readback association") === association);
  check("association does not grant readiness", row(rows, "Readiness").startsWith(readiness));
}
// A matching identity and HTTP 200 are necessary but not sufficient.
for (const [name, observed, readiness, expectedReason] of [
  ["readable missing", obs(), ready({public_dataset: undefined}), "SOURCE_NOT_READABLE"],
  ["source absent", obs(), ready({source_state: undefined}), "SOURCE_NOT_READABLE"],
  ["stale ready source", obs(), ready({source_state: "STALE_LAST_SUCCESS"}), "SOURCE_NOT_READABLE"],
  ["stale obs source", obs({source_state: "STALE_LAST_SUCCESS"}), ready(), "SOURCE_NOT_READABLE"],
  ["unavailable 200", obs(), ready({public_dataset: "UNAVAILABLE"}), "SOURCE_NOT_READABLE"],
  ["telemetry absent", obs(), ready({producer_telemetry_state: undefined}), "PRODUCER_NOT_FRESH"],
  ["stale ready telemetry", obs(), ready({producer_telemetry_state: "STALE"}), "PRODUCER_NOT_FRESH"],
  ["unknown obs telemetry", obs({producer_telemetry_state: "UNKNOWN"}), ready(), "PRODUCER_NOT_FRESH"],
]) {
  const d = h.evaluateReadinessPair(observed, readiness);
  check(name + " degraded", d.reason === expectedReason && d.paired === true &&
    d.readinessLabel.includes("Not ready") && d.scientificLabel === "UNKNOWN" &&
    d.instrumentLabel === "UNKNOWN", JSON.stringify(d));
}
for (const badToken of ["2026-02-30T14:28:00Z", "2026-12-26T24:00:00Z", "0000-01-01T00:00:00Z"]) {
  const d = h.evaluateReadinessPair(obs({readback_at: badToken}), ready({readback_at: badToken}));
  check("impossible token rejected", d.reason === "MALFORMED_IDENTITY" && !d.paired, JSON.stringify(d));
}
const instrumentClaim = h.evaluateReadinessPair(obs(), ready({wetlab_instrument:"CONNECTED", scientific_ready:true}));
check("instrument claim not accepted", instrumentClaim.instrumentLabel === "UNKNOWN" && instrumentClaim.scientificLabel === "HOLD", JSON.stringify(instrumentClaim));
const claimedLabRows = h.renderEvidenceSummary(obs({independent_lab_verified:true}), ready(), {sourceSha:revA}, paired);
check("unexpected lab claim is unknown", row(claimedLabRows, "Lab verification") === "UNKNOWN");
if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
console.log("coherence helper cases passed");
