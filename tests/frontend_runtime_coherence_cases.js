const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf8");
const moduleSource = html.split('<script type="module">')[1].split("</script>")[0];
const start = moduleSource.indexOf("// BEGIN revision-coherence");
const end = moduleSource.indexOf("function graphicsFailure(message)");
const source = moduleSource.slice(start, end);

function makeDom() {
  const nodes = {};
  function el(id) {
    if (!nodes[id]) {
      nodes[id] = {
        id,
        textContent: "",
        hidden: false,
        href: "",
        dataset: {},
        children: [],
        replaceChildren() { this.children = []; },
        append(...items) { this.children.push(...items); },
      };
    }
    return nodes[id];
  }
  return {
    nodes,
    document: {
      getElementById: el,
      createElement: () => ({textContent: "", append() {}}),
    },
  };
}

const revA = "a".repeat(40);
const revB = "b".repeat(40);
const token = "2026-12-26T14:28:34.123456+00:00";
const older = "2026-12-26T13:00:00.000000+00:00";

function jsonResponse(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: {get: () => "application/json"},
    json: async () => body,
  };
}

function observatory(extra={}) {
  return {
    schema: "wink.observatory.public-evidence/v1",
    dataset_revision: revA,
    readback_at: token,
    source_state: "PUBLIC_DATASET_READBACK",
    producer_telemetry_state: "FRESH",
    witness_records: null,
    protocol_digest: "c".repeat(64),
    heldout_digest: "d".repeat(64),
    bench_digest: "e".repeat(64),
    witness_series_status: "NOT_STARTED",
    independent_lab_verified: false,
    ...extra,
  };
}
function readiness(extra={}) {
  return {
    public_dataset: "READABLE",
    source_state: "RECENT_READBACK_CACHE",
    producer_telemetry_state: "FRESH",
    dataset_revision: revA,
    readback_at: token,
    scientific_ready: false,
    wetlab_instrument: "NOT_CONNECTED",
    ...extra,
  };
}

async function runCase(script) {
  const dom = makeDom();
  const calls = [];
  const fetch = async (path) => {
    calls.push(path);
    const step = script(path, calls.filter(item => item === path).length, calls.length);
    if (step instanceof Error) throw step;
    return step;
  };
  const runner = new Function(
    "document", "fetch", "AbortSignal", "lastApproved", "runtime",
    "const statusNode = document.getElementById('serviceStatus');\n" +
    "const readout = document.getElementById('readout');\n" +
    source +
    "\nreturn {checkRuntime, readout, statusNode};"
  );
  const api = runner(dom.document, fetch, AbortSignal, null, null);
  await api.checkRuntime();
  const rows = dom.nodes.readout.children.map(child => child);
  return {calls, status: dom.nodes.serviceStatus, readout: dom.nodes.readout};
}

function labels(readout) {
  // showReadout appends divs; our fake append stores them, but dt/dd are nested via append on item.
  return readout.children;
}

const failures = [];
function check(name, cond, detail) {
  if (!cond) failures.push(name + (detail ? ": " + detail : ""));
}

// Exercise the actual scene badge separately from the API readiness pair.
// Fix the browser clock and mock only the network, document parser and DOM.
async function checkSnapshotAge() {
  const now = Date.parse("2026-12-26T15:00:00.000Z");
  const sha = "a".repeat(40);
  const getJson = async () => ({id: "fixture", private: false, sha});
  const code = moduleSource.slice(moduleSource.indexOf("function sourceTime("),
    moduleSource.indexOf("async function getJson(")) +
    moduleSource.slice(moduleSource.indexOf("var lastApproved ="),
      moduleSource.indexOf("\napplyLive();\nreportFeed("));
  const run = new Function("Date", "getJson", "validatedPublic", "reportFeed",
    'const PUBLIC_DATASET = "fixture", CORE_FILES = [], SEED = {}; let DATA; function applyLive() {}\n' +
    code + "\nreturn refreshPublic();");
  class Clock extends Date { static now() { return now; } }
  for (const [ageMs, expected] of [
    [-1, "STALE SNAPSHOT"], [0, "PUBLIC SNAPSHOT"],
    [900000, "PUBLIC SNAPSHOT"], [900001, "STALE SNAPSHOT"]
  ]) {
    const sourceTimestamp = new Date(now - ageMs).toISOString();
    let label;
    await run(Clock, getJson, () => ({sourceSha: sha, sourceTimestamp}),
      value => { label = value; });
    check("scene badge age " + ageMs, label === expected, label);
  }
}

(async () => {
  await checkSnapshotAge();
  // mismatch then paired re-read
  let obsCalls = 0;
  const recovered = await runCase((path, n) => {
    if (path === "/api/v1/observatory") return jsonResponse(200, observatory());
    if (n === 1) return jsonResponse(200, readiness({dataset_revision: revB}));
    return jsonResponse(200, readiness());
  });
  check("mismatch reread once", recovered.calls.length === 4, recovered.calls.join(","));
  check("mismatch recovered paired", recovered.status.dataset.coherence === "PAIRED", recovered.status.dataset.coherence);
  check("mismatch recovered rereads", recovered.status.dataset.rereads === "1", recovered.status.dataset.rereads);

  const stuck = await runCase((path, n) => {
    if (path === "/api/v1/observatory") return jsonResponse(200, observatory());
    return jsonResponse(200, readiness({readback_at: older}));
  });
  check("stuck mismatch bounded", stuck.calls.length === 4, String(stuck.calls.length));
  check("stuck mismatch unknown", stuck.status.dataset.coherence === "READBACK_TOKEN_MISMATCH", stuck.status.dataset.coherence);
  check("stuck status says UNKNOWN", stuck.status.textContent.includes("UNKNOWN"), stuck.status.textContent);

  const degraded = await runCase((path) => {
    if (path === "/api/v1/observatory") return jsonResponse(200, observatory({witness_records: 0}));
    return jsonResponse(503, readiness({public_dataset: "UNAVAILABLE"}));
  });
  check("503 no extra reread", degraded.calls.length === 2, String(degraded.calls.length));
  check("503 degraded", degraded.status.dataset.coherence === "HTTP_503_NOT_READY", degraded.status.dataset.coherence);
  check("503 text", degraded.status.textContent.includes("not ready / degraded (HTTP 503)"), degraded.status.textContent);
  check("503 not success text", !degraded.status.textContent.includes("HTTP 200"), degraded.status.textContent);

  const timeout = new Error("timed out");
  timeout.name = "TimeoutError";
  const timed = await runCase((path) => {
    if (path === "/readyz") return timeout;
    return jsonResponse(200, observatory());
  });
  check("timeout bounded", timed.calls.length === 4, String(timed.calls.length));
  check("timeout unknown", timed.status.textContent.includes("UNKNOWN"), timed.status.textContent);

  const malformed = await runCase((path) => {
    if (path === "/api/v1/observatory") return jsonResponse(200, observatory());
    return {
      ok: true, status: 200,
      headers: {get: () => "application/json"},
      json: async () => { throw new SyntaxError("bad json"); },
    };
  });
  check("malformed bounded", malformed.calls.length === 4, String(malformed.calls.length));
  check("malformed unknown", malformed.status.textContent.includes("UNKNOWN"), malformed.status.textContent);

  for (const [name, extra, expectedReason] of [
    ["unreadable 200", {public_dataset: "UNAVAILABLE"}, "SOURCE_NOT_READABLE"],
    ["missing readable field", {public_dataset: undefined}, "SOURCE_NOT_READABLE"],
    ["stale producer 200", {producer_telemetry_state: "STALE"}, "PRODUCER_NOT_FRESH"],
    ["missing producer 200", {producer_telemetry_state: undefined}, "PRODUCER_NOT_FRESH"],
  ]) {
    const contradiction = await runCase(path =>
      path === "/api/v1/observatory" ? jsonResponse(200, observatory()) :
      jsonResponse(200, readiness(extra)));
    check(name + " bounded", contradiction.calls.length === 2, contradiction.calls.join(","));
    check(name + " degraded reason", contradiction.status.dataset.coherence === expectedReason, contradiction.status.dataset.coherence);
    check(name + " top banner not positive", contradiction.status.textContent.includes("not ready / degraded") &&
      !contradiction.status.textContent.includes("Readiness paired to"), contradiction.status.textContent);
  }
  for (const [status, type] of [[206, "application/json"], [202, "application/json"], [200, "application/jsonp"]]) {
    const partial = await runCase(path => path === "/api/v1/observatory"
      ? {...jsonResponse(status, observatory()), headers: {get: () => type}}
      : jsonResponse(200, readiness()));
    check("non-final or wrong MIME type refused", partial.status.dataset.coherence === "UNAVAILABLE" &&
      partial.calls.length === 4, partial.status.textContent);
  }
  const charset = await runCase(path => ({
    ...jsonResponse(200, path === "/api/v1/observatory" ? observatory() : readiness()),
    headers: {get: () => "Application/JSON; charset=utf-8"}
  }));
  check("JSON with charset accepted", charset.status.dataset.coherence === "PAIRED", charset.status.textContent);
  if (failures.length) {
    console.error(failures.join("\n"));
    process.exit(1);
  }
  console.log("runtime coherence cases passed");
})().catch(err => { console.error(err); process.exit(1); });
