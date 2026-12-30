// A directed read uses only the unread second pass and its displayed target.
// No button can create a feed, link a copy or widen a box selection.
"use strict";
const assert = require("node:assert/strict");

module.exports = async ({page, getElementById:$, run, words, settled}) => {
  await settled();
  const before = run(`({state, lanes, libraryChanged, secondClick, pollErrors, requestJSON, trackJob, openCenter,
    polling, refreshPending, stateRequest, appliedRequest, readAfter:idReview.readAfter,
    center:{...centerState}, open:centerDialog.open, identityOpen:identityDialog.open,
    review:{...idReview}, readIdentities, message:$("center-message").textContent})`);
  const token = ["1","2","3","4"].map(c => c.repeat(64)).join(".");
  const entry = {kind:"match", card_id:"B-2", target_id:"B-1", local_read_version:token};
  const scan = {card_id:"B-2", edit_version:"second", batch:"B", second_look:"yes", rescan_target:"B-1"};
  const target = {card_id:"B-1", edit_version:"original", batch:"B", card_code:"printed"};
  const posts = [], tracked = [], reads = [];
  const state = {home:{source:{key:"private"}}, identity_queue:{local_reader:true, external_reader:false, items:[]},
    cards:[target, scan], rescan_center:[entry],
    rescan_session:{current:{phase:"identify", card_id:"B-1", scan_id:"B-2"}}};
  const reply = {number:6, kind:"identities", lane:"work", state:"running", log:[], request_id:"mac:"+"1".repeat(32)};
  const action = () => run('localRescanButton(state.cards[1])');
  let result = reply;
  page._dr = {state, tracked, reads, async post(url, request) {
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
    page._dr.restore = before;
    run(`({state,lanes,libraryChanged,secondClick,pollErrors,requestJSON,trackJob,openCenter,polling,
        refreshPending,stateRequest,appliedRequest,readIdentities} = _dr.restore);
      Object.assign(centerState,_dr.restore.center);Object.assign(idReview,_dr.restore.review);
      centerDialog.open=_dr.restore.open;identityDialog.open=_dr.restore.identityOpen;
      $("center-message").textContent=_dr.restore.message`);
    delete page._dr;
  }
};
