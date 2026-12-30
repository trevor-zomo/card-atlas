// A directed read uses only the unread second pass and its displayed target.
// No button can create a feed, link a copy or widen a box selection.
"use strict";
const assert = require("node:assert/strict");

module.exports = async ({page, getElementById:$, run, words, settled}) => {
  await settled();
  const before = run(`({state, lanes, workLibrary:typeof workLibrary === "undefined" ? undefined : workLibrary,
    libraryChanged, secondClick, pollErrors, requestJSON, trackJob, openCenter,
    refresh, polling, refreshPending, stateRequest, appliedRequest, readAfter:idReview.readAfter, guidedJob,
    turns:{...turns}, center:{...centerState}, open:centerDialog.open, identityOpen:identityDialog.open,
    review:{...idReview}, readIdentities, message:$("center-message").textContent})`);
  const centerContent = $("center-content"), savedQsa = centerContent.querySelectorAll;
  const allNodes = node => node && typeof node === "object" ? [node, ...(node.children || []).flatMap(allNodes)] : [];
  centerContent.querySelectorAll = selector => allNodes(centerContent).filter(node =>
    selector === "img" ? node.tagName === "IMG" :
    selector === "[data-session-action]" ? !!(node.dataset && "sessionAction" in node.dataset) :
    selector === '[data-read="rescan"]' ? node.dataset?.read === "rescan" : false);
  const token = ["1","2","3","4"].map(c => c.repeat(64)).join(".");
  const entry = {kind:"match", card_id:"B-2", target_id:"B-1", local_read_version:token};
  const scan = {card_id:"B-2", edit_version:"second", batch:"B", second_look:"yes", rescan_target:"B-1"};
  const target = {card_id:"B-1", edit_version:"original", batch:"B", card_code:"printed"};
  const posts = [], tracked = [], reads = [];
  const state = {home:{source:{key:"private"}}, identity_queue:{local_reader:true, external_reader:false, items:[]},
    cards:[target, scan], rescan_center:[entry],
    rescan_session:{total:1, done:0, retries:0, accepted:0, skipped:0, aside:0, outcomes:[],
      current:{phase:"identify", card_id:"B-1", scan_id:"B-2", reason:"", message:""}}};
  const reply = {number:6, kind:"identities", lane:"work", state:"running", log:[], request_id:"mac:"+"1".repeat(32)};
  const action = () => run('localRescanButton(state.cards[1])');
  let result = reply;
  page._dr = {state, tracked, reads, restore:before, async post(url, request) {
    posts.push({url, body:JSON.parse(request.body)});
    return result;
  }};
  try {
    run(`state = _dr.state; lanes = {scan:null,work:null}; libraryChanged=false; pollErrors=0; secondClick=false;
      centerDialog.open=true; centerState.busy=false; centerState.page="matches";
      requestJSON=_dr.post; trackJob=job=>_dr.tracked.push(job); openCenter=()=>{};
      readIdentities=scope=>_dr.reads.push(scope)`);
    assert.match(words(action()), /Read rescan on Mac/);
    assert.ok(run('localRescanButton(state.cards[1], true)'));
    state.rescan_session.current.card_id = "B-3";
    assert.equal(run('localRescanButton(state.cards[1], true)'), null);
    state.rescan_session.current.card_id = "B-1";
    for (const [object, name, value] of [
      [state.identity_queue,"local_reader",false],[state.home.source,"key","other"],
      [target,"edit_version","changed"],[scan,"edit_version","changed"],[scan,"second_look",""],
      [scan,"rescan_target","B-3"],[scan,"card_code","already read"],[scan,"protection","manual"],
      [entry,"target_id","B-3"],[entry,"local_read_version",token.replace("1","2")],
      [target,"protection","detected"],[target,"shared_image",true],[scan,"page_dispute",true],
    ]) {
      const previous = object[name], button = action();
      object[name] = value;
      await button.onclick();
      assert.equal(posts.length, 0, name);
      if (previous === undefined) delete object[name];
      else object[name] = previous;
    }
    const stale = action();
    run("++centerState.version");
    await stale.onclick();
    assert.equal(posts.length, 0);
    const valid = action();
    await valid.onclick();
    await valid.onclick();
    assert.deepEqual(posts, [{url:"/api/rescans/local/v1", body:{batch:"B", targets:[{card_id:"B-2",version:token}]}}]);
    assert.deepEqual(tracked, [reply]);
    result = {...reply, request_id:"wrong"};
    const invalid = action();
    await invalid.onclick();
    await invalid.onclick();
    assert.equal(posts.length, 2);
    assert.deepEqual(tracked, [reply]);
    assert.match($("center-message").textContent, /Check Jobs/);
    assert.equal(scan.second_look, "yes");
    assert.equal(scan.duplicate, undefined);

    // Post-failure waitForLocalCards() fence blocks recreated Matches and Guided buttons
    // and prevents workspaceProgress() from re-enabling a spent button before refresh.
    assert.equal(run("idReview.readAfter >= appliedRequest"), true);
    const fencedMatches = action(), fencedGuided = run('localRescanButton(state.cards[1], true)');
    assert.equal(fencedMatches.disabled, true);
    assert.equal(fencedGuided.disabled, true);
    await fencedMatches.onclick();
    await fencedGuided.onclick();
    assert.equal(posts.length, 2);
    run('centerState.page="session"');
    centerContent.replaceChildren(fencedGuided);
    run("workspaceProgress()");
    assert.equal(fencedGuided.disabled, true);

    // Matches list refreshes on renderCenterEntry(), updates its read completion banner,
    // and bumps turns[scanID]; Guided manual and fast-done receipts preserve notices & rotation.
    run(`appliedRequest = ++stateRequest; openCenter = _dr.restore.openCenter; trackJob = _dr.restore.trackJob;
      refresh = async () => {}; lanes = {scan:null,work:null}; guidedJob = null; centerState.readJob = null;`);
    result = {...reply, number:7, request_id:"mac:"+"2".repeat(32)};
    run('openCenter("matches")');
    assert.equal(run("centerState.matchesList"), true);
    const readMatch = action();
    await readMatch.onclick();
    assert.equal(posts.length, 3);
    assert.match($("center-message").textContent, /Reading the rescan/);
    const doneMatch = {...result, state:"done", card_ids:["B-2"],
      message:"Rescan identified. Compare both faces in Matches and confirm the physical copy."};
    Object.assign(scan, {edit_version:"second-post", second_look:"review", card_code:"printed", player:"TEST PLAYER"});
    Object.assign(entry, {candidates:["B-1"], reason:"Compare both faces and wear.", local_read_version:""});
    run(`state.jobs = {scan:null, work:${JSON.stringify(doneMatch)}, revision:"r2", feeder_revision:""};
      renderCenterEntry(); adopt({scan:null, work:${JSON.stringify(doneMatch)}, revision:"r2", feeder_revision:""});`);
    assert.match(words(centerContent), /Compare both faces and wear/);
    assert.equal($("center-message").textContent, doneMatch.message);
    assert.equal(run('turns["B-2"]'), 1);

    // Reset scan to unread for Guided fast-done and async manual completion checks.
    Object.assign(scan, {edit_version:"second", second_look:"yes", card_code:"", player:""});
    Object.assign(entry, {candidates:[], reason:"Identify this new scan.", local_read_version:token});
    run('appliedRequest = ++stateRequest; lanes = {scan:null,work:null}; openCenter("session");');
    const fastDone = {number:8, kind:"identities", lane:"work", state:"done", card_ids:[], log:[],
      request_id:"mac:"+"3".repeat(32), message:"No match saved. Check the rescan manually in Matches."};
    result = fastDone;
    const guidedFast = allNodes(centerContent).find(n => n.tagName === "BUTTON" && words(n).includes("Read rescan on Mac"));
    await guidedFast.onclick();
    assert.equal(posts.length, 4);
    assert.equal(run('turns["B-2"]'), 2);
    assert.equal($("center-message").textContent, fastDone.message);
    assert.equal(run("idReview.readAfter >= appliedRequest"), true);
    run("drawSession()");
    assert.equal($("center-message").textContent, fastDone.message);
    run('appliedRequest = ++stateRequest; lanes = {scan:null,work:null};');

    // An unowned running identities job superseded by an unrelated tool job must fence stale reads
    // without claiming ownership, and must not leak across a library switch.
    const unownedRun = {number:9, kind:"identities", lane:"work", state:"running", log:[], request_id:"mac:"+"4".repeat(32)};
    const unrelatedTool = {number:10, kind:"tool", lane:"work", state:"done", log:[], message:"Other tool"};
    run(`guidedJob = null; centerState.readJob = null; state.jobs = {scan:null, work:null, revision:"r3", feeder_revision:""};
      adopt({scan:null, work:${JSON.stringify(unownedRun)}, revision:"r3", feeder_revision:""});
      state.jobs.work = ${JSON.stringify(unownedRun)};`);
    assert.equal(run("idReview.readAfter < appliedRequest"), true);
    run(`adopt({scan:null, work:${JSON.stringify(unrelatedTool)}, revision:"r4", feeder_revision:""});`);
    assert.equal(run("idReview.readAfter >= appliedRequest"), true);
    assert.equal(run("refreshPending"), true);
    assert.equal(run("guidedJob"), null);
    assert.equal(run("centerState.readJob"), null);
    assert.equal(action().disabled, true);
    assert.equal(run('localRescanButton(state.cards[1], true)').disabled, true);
    run(`appliedRequest = ++stateRequest; refreshPending = false;
      state.jobs = {scan:null, work:${JSON.stringify(unownedRun)}, revision:"r5", feeder_revision:""};
      adopt({scan:null, work:${JSON.stringify(unownedRun)}, revision:"r5", feeder_revision:""});
      state.home.source.key = "other-private";
      state.jobs = {scan:null, work:${JSON.stringify(unrelatedTool)}, revision:"r6", feeder_revision:""};
      adopt({scan:null, work:${JSON.stringify(unrelatedTool)}, revision:"r6", feeder_revision:""});`);
    assert.equal(run("idReview.readAfter < appliedRequest"), true);
    assert.equal(run("refreshPending"), false);
    state.home.source.key = "private";
    run('appliedRequest = ++stateRequest; lanes = {scan:null,work:null}; if (typeof workLibrary !== "undefined") workLibrary = null;');

    // Changing the checklist query leaves the selected box and the selected card intact.
    const identity = {card_id:"B-2", version:"v", status:"waiting", can_read:true, candidates:[]};
    state.identity_queue = {items:[identity], external_reader:true};
    page._dr.data = identity;
    run(`identityDialog.open=true; Object.assign(idReview,{card:"B-2", box:"B", data:_dr.data, only:"",
        source:identitySource(state.cards[1]), filter:"active", actions:null});
      _dr.batch=modelReadAction({batch:"B"});
      _dr.single=modelReadAction({card_id:"B-2"},_dr.data)`);
    await run('searchIdentities("name",$("identity-body"))');
    await run('searchIdentities("",$("identity-body"))');
    await page._dr.batch();
    await page._dr.single();
    assert.equal(JSON.stringify(reads), JSON.stringify([{batch:"B"},{card_id:"B-2"}]));
    run('++idReview.serial');
    await page._dr.batch();
    await page._dr.single();
    assert.equal(reads.length, 2);
    state.cards = [{card_id:"D-1", batch:"D"}];
    state.identity_queue.items = [{...identity, card_id:"D-1"}];
    run("identityFilters()");
    assert.equal(run("idReview.box"), "B");
    assert.equal(run("identityItems(true).length"), 0);
  } finally {
    centerContent.querySelectorAll = savedQsa;
    page._dr.restore = before;
    run(`({state,lanes,libraryChanged,secondClick,pollErrors,requestJSON,trackJob,openCenter,refresh,polling,
        refreshPending,stateRequest,appliedRequest,guidedJob,readIdentities} = _dr.restore);
      if (typeof workLibrary !== "undefined") workLibrary = _dr.restore.workLibrary;
      turns = {..._dr.restore.turns};
      Object.assign(centerState,_dr.restore.center);Object.assign(idReview,_dr.restore.review);
      centerDialog.open=_dr.restore.open;identityDialog.open=_dr.restore.identityOpen;
      $("center-message").textContent=_dr.restore.message`);
    delete page._dr;
  }
};
