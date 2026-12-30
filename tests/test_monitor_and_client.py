"""Exercise the shipped JavaScript with synthetic events and a local request recorder."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import spark_monitor_app as monitor  # noqa: E402


def test_rescan_reader_shipped_client(js_runtime):
    subprocess.run([js_runtime, str(ROOT / "tests/web_rescan_reader_regressions.js")],
                   cwd=ROOT, check=True, timeout=45)


def test_dashboard_auto_and_manual_selection(js_runtime):
    html = monitor.build_index_html("http://localhost")
    source = html.split("<script>", 1)[1].split("</script>", 1)[0]
    # Bare Bun and 'bun --check' do not parse JavaScript from stdin like Node.
    parse = [js_runtime, "-e", 'new (require("node:vm").Script)(require("node:fs").readFileSync(0, "utf8"))']
    subprocess.run(parse, input=source, text=True, check=True)
    assert subprocess.run(parse, input="const = 1", text=True, capture_output=True).returncode != 0
    functions = source[source.index("function primaryRunName"):source.index("let poolMode")]
    subprocess.run([js_runtime, "-"], input=functions + """
const assert = require("node:assert/strict");
let selectedRun = "";
const runs = {"spark2_dinov2_v5_multisource": {loss:[{wall: 10}]}, "v7-123/convnext": {loss:[{wall: 20}]}};
assert.equal(chosenRun({}), "");
assert.equal(chosenRun(runs), "v7-123/convnext");
assert.equal(chosenRun(runs, "v7-234/convnext"), "v7-234/convnext");
selectedRun = "v7-123/convnext";
assert.equal(chosenRun(runs, "v7-234/convnext"), selectedRun);
runs["v7-123/dino_control"] = {loss:[{wall: 25}]};
assert.equal(chosenRun(runs), selectedRun);
selectedRun = "removed";
assert.equal(chosenRun(runs), "v7-123/dino_control");
""", text=True, check=True)


def test_v7_comparison_uses_best_epoch_and_leaves_missing_scores_blank(js_runtime):
    source = monitor.build_index_html("http://localhost")
    helpers = [
        source[source.index("function esc("):source.index("function el(")],
        source[source.index("function fmtNum("):source.index("function fmtClock(")],
        source[source.index("function lastPt("):source.index("function applyTheme(")],
        source[source.index("const v7Names ="):source.index("function gpuRow(")],
    ]
    subprocess.run([js_runtime, "-"], input="\n".join(helpers) + r"""
const assert = require("node:assert/strict");
const id = "v7-20261212-2228";
const scores = (a, b) => [{step:1,val:a}, {step:2,val:b}];
const series = {"val/mae":scores(.65,.74), "val/exact_acc":scores(.44,.40), "val/within1_acc":scores(.926,.91)};
const trials = Object.fromEntries(Object.keys(v7Names).map(stage => [id + "/" + stage, {status:"Queued"}]));
trials[id + "/convnext"].status = "Training";
const snap = {runs:{[id + "/convnext"]:series}, v7:{trials}, datasets:{v7:{splits:{val:5652}}}};
const firstRow = () => v7Comparison(id).split("<tbody>")[1].split("</tr>")[0];
assert.match(firstRow(), />1<.*>0\.650<.*>44\.0%<.*>92\.6%</s);
assert.equal(v7Comparison(id).split("Queued").length - 1, 2);
series["val/exact_acc"].shift();
assert.ok(!firstRow().includes("40.0%") && firstRow().includes("—"));
series["val/mae"] = [];
assert.ok(!firstRow().includes("%"));
""", text=True, check=True)


def test_authenticated_web_requests_retry_once_after_login(js_runtime):
    source = (ROOT / "src/card_grading/app_static/js/core.js").read_text()
    session = source[source.index("let awaitingState ="):source.index("let opening =")]
    api = session + source[source.index("async function api("):source.index("function toast(")]
    subprocess.run([js_runtime, "-"], input=api + """
const assert = require("node:assert/strict");
const state = {home:{source:{key:"the-original-library"}}};
let signedIn = false, attempts = 0;
async function signIn() { assert.equal(signedIn, false); signedIn = true; }
async function fetch(path, opts) {
  attempts++;
  assert.equal(path, "/api/settings");
  assert.equal(opts.method, "POST");
  assert.equal(opts.headers["X-Card-Library"], "the-original-library");
  assert.equal(opts.body, '{"auto":false}');
  return {ok:signedIn, status:signedIn ? 200 : 401, json:async () => {
    if (attempts === 3) state.home.source.key = "replacement";
    return {ok:signedIn};
  }};
}
api("/api/settings", {auto:false}).then(async value => {
  assert.equal(attempts, 2);
  assert.equal(value.ok, true);
  await assert.rejects(api("/api/settings", {auto:false}), /library changed/);
  assert.equal(attempts, 3);
}).catch(err => { console.error(err); process.exitCode = 1; });
""", text=True, check=True)


def test_pricing_display_without_exact_prices(js_runtime):
    core = (ROOT / "src/card_grading/app_static/js/core.js").read_text()
    quotes = core[core.index("const awaitingMatch ="):core.index("function supportedGain(")]
    source = (ROOT / "src/card_grading/app_static/js/detail.js").read_text()
    panel = source[source.index("function renderAiPanel("):source.index("function renderLadder(")]
    inspection = (ROOT / "src/card_grading/app_static/js/inspection.ts").read_text()
    rim = inspection[inspection.index("function hasRimChecks("):inspection.index("// Saved labels use")]
    gate = rim.replace("row?: RimChecks): boolean", "row)") + inspection[
        inspection.index("function disputedReturn("):inspection.index("// Row counts mark")]
    gate = gate.replace("card: InspectionCard): boolean", "card)")
    identities = (ROOT / "src/card_grading/app_static/js/identities.js").read_text()
    copies = (ROOT / "src/card_grading/app_static/js/copy-review.js").read_text()
    shared = (identities[identities.index("const sharedScan ="):identities.index("function currentIdentity(")]
              + copies[copies.index("function linkedCardIds("):copies.index("function sharedScanNotice(")])
    subprocess.run([js_runtime, "-"], input=gate + shared + quotes + panel + """
const assert = require("node:assert/strict");
const centerCards = () => new Map(), identityQueue = () => ({items:[]});
const aiGradingCard = false, aiGradeCurrentCard = () => {}, money = String, moneyShort = String;
const backingCoverage = () => null;
let result;
function h(tag, attrs, ...parts) { return parts.join(" "); }
const aiPanel = {replaceChildren(...parts) { result = parts.join(" "); }};
function $(id) { assert.equal(id, "ai-panel"); return aiPanel; }
const state = {settings:{fee:20}};
const card = {card_id:"priced", price_product:"entered by hand", ai_grade:9,
  ai_prob_map:Object.fromEntries(Array.from({length:10}, (_, i) => [i+1,i === 8 ? 1 : 0]))};
assert.equal(aiGradingPaused({...card, corner_tip_review: "front"}), true);
assert.equal(aiGradingPaused({...card, edge_review: "back"}), true);
assert.equal(aiGradingPaused(card), false);
renderAiPanel(card);
assert.ok(result.includes("Add raw and graded prices"));
card.ai_ev = {expected_net:70, expected_value:100, raw_value:10, fee:20, p_profitable:1, p_covered:0, p_8_plus:1};
renderAiPanel(card);
assert.ok(!result.includes("Expected gain") && !result.includes("profit chance"));
card.price_ungraded = "0.00";
renderAiPanel(card);
assert.ok(!result.includes("Expected gain") && !result.includes("profit chance"));
card.price_ungraded = "10.00";
renderAiPanel(card);
assert.ok(result.includes("Exact price coverage 0%") && !result.includes("profit chance"));
card.ai_ev.p_covered = .7;
renderAiPanel(card);
assert.ok(!result.includes("Expected graded value"));
card.ai_ev.p_covered = 1;
renderAiPanel(card);
assert.ok(!result.includes("Expected graded value") && !result.includes("Exact price coverage 100%"));
card.price_psa9 = "100";
card.ai_ev.fully_quoted = false;
renderAiPanel(card);
assert.ok(!result.includes("Expected graded value"));
card.ai_ev.fully_quoted = true;
renderAiPanel(card);
assert.ok(result.includes("100% / 100%"));
assert.ok(result.includes("Hypothetical gain") && !result.includes("Expected gain"));
card.submission_eligible = true;
renderAiPanel(card);
assert.ok(result.includes("Hypothetical gain") && !result.includes("Expected gain"));
card.front_file = "front.jpg";
card.back_file = "back.jpg";
renderAiPanel(card);
assert.ok(result.includes("Expected gain vs. raw"));
for (const dispute of [{shared_image:true}, {page_dispute:true},
                       {grading_status:"conflict"}, {grading_conflict:"Check original"},
                       {grading_status:"returned", specimen_id:"copy1"}]) {
  renderAiPanel({...card, ...dispute});
  assert.equal(aiPanel.hidden, true);
  assert.equal(result, "");
  renderAiPanel(card);
  assert.equal(aiPanel.hidden, false);
  assert.ok(result.includes("Expected gain vs. raw"));
}
// A tiny unquoted tail cannot round up to full coverage, even with a stale true flag.
card.ai_prob_map[9] = .99999;
card.ai_prob_map[10] = .00001;
renderAiPanel(card);
assert.ok(!result.includes("Expected gain") && !result.includes("Exact price coverage 100%"));
card.price_psa10 = "600";
renderAiPanel(card);
assert.ok(result.includes("Expected graded value 100.01") && result.includes("+70.01"));
card.price_unconfirmed = true;
renderAiPanel(card);
assert.ok(!result.includes("Expected gain") && !result.includes("profit chance"));
card.price_unconfirmed = false;
card.ai_ev.above_limit = true;
renderAiPanel(card);
assert.ok(result.includes("hypothetical") && !result.includes("100% / 100%"));
""", text=True, check=True)
