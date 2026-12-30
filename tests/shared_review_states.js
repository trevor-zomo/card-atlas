// Verify shared-image invalidation, rescan Card Detail guards, in-hand grading holds,
// and duplicate verification controls without suppressing legitimate separate-file or guided retakes.
"use strict";
const assert = require("node:assert/strict");

module.exports = async ({page, getElementById:$, words, settled, run}) => {
  await settled();
  const state = run("state");
  // Keep the server and library consistent if a prior harness scene
  // opened this tab against the Mac-only reader.
  const pinnedKey = state.mac_reader_only ? state.home.source.key : null;
  const all = node => node && typeof node === "object" ? [node, ...(node.children || []).flatMap(all)] : [];
  const buttons = root => all(root).filter(n => n.tagName === "BUTTON");
  const buttonLabels = root => buttons(root).map(words);
  const findButton = (root, label) => buttons(root).find(b => words(b) === label);
  const flush = () => new Promise(resolve => setImmediate(resolve));

  const saved = {
    state: JSON.parse(JSON.stringify(state)),
    fetch: page.fetch,
    getElementById: page.document.getElementById,
    querySelector: page.document.querySelector,
    createElement: page.document.createElement,
    libraryChanged: run("libraryChanged"),
    selected: run("selected"),
    openRepairs: run("openRepairs"),
    openIdentities: run("openIdentities"),
    openGradingCenter: run("openGradingCenter"),
    showPair: run("showPair"),
    showPositions: run("showPositions"),
  };

  const template = JSON.parse(JSON.stringify(state.cards[0]));
  const makeCard = (id, overrides = {}) => ({
    ...template,
    card_id: id,
    batch: "box01",
    position: "1",
    scanned_at: "2026-12-29T10:00:00Z",
    edit_version: "ver-" + id,
    image_revision: "img-" + id,
    device_review_version: "dev-" + id,
    front_file: "images/" + id + "_front.jpg",
    back_file: "images/" + id + "_back.jpg",
    front_original: "originals/" + id + "_front.jpg",
    back_original: "originals/" + id + "_back.jpg",
    card_code: "1981-TOPPS-10-DOE",
    player: "JANE DOE",
    year: "1981",
    brand: "TOPPS",
    card_number: "10",
    duplicate: "",
    same_as: "",
    same_files_as: "",
    second_look: "",
    protection: "",
    miscut: "",
    grading_status: "",
    rescan_blocked: "",
    position_conflict: false,
    position_review: null,
    grade_review: {action: "inspect", level: "high", advice: "Inspect in hand.", front_corners: 4, back_corners: 4},
    location: {box: "box01", row: "", divider: "", binder: "", page: "", slot: "1", custom: false, container: "box:box01", title: "box01 · Position 1"},
    ...overrides,
  });

  const baseCreate = page.document.createElement;
  const imgProps = {currentSrc: "", complete: true, naturalWidth: 750, naturalHeight: 1050, async decode() {}};
  const createEl = tag => tag !== "img" ? baseCreate(tag) : Object.assign(baseCreate(tag), imgProps);
  const setupDialog = id => {
    const dlg = $(id);
    dlg.showModal = () => { dlg.open = true; };
    dlg.close = () => { dlg.open = false; if (typeof dlg.onclose === "function") dlg.onclose(); };
    return dlg;
  };
  const makePairHost = () => {
    const host = createEl("div");
    const a = createEl("img"), b = createEl("img");
    a.src = "http://local/1.jpg";
    b.src = "http://local/2.jpg";
    host.append(a, b);
    return host;
  };

  try {
    // The workspace, identity and standalone routes all exercise the
    // real detail dialog. Do not depend on an earlier route stubbing main.
    page.document.querySelector = selector =>
      selector === "main" ? $("main") : saved.querySelector.call(page.document, selector);
    page.document.createElement = createEl;
    const centerDlg = setupDialog("scan-center");
    const inboxDlg = setupDialog("inbox-dialog");
    const storageDlg = setupDialog("storage-dialog");
    const rescanDlg = setupDialog("rescan-dialog");

    let onPing = null;
    const posts = [];
    page.fetch = async (url, options = {}) => {
      const p = String(url).split("?")[0];
      if (options.method === "POST") posts.push({url: p, body: options.body ? JSON.parse(options.body) : null});
      if (p === "/api/ping") {
        if (onPing) onPing();
        return {ok: true, status: 200, statusText: "OK", json: async () => ({
          ok: true, app: "card-grading", version: 1, rescan_positions_v1: true,
          mac_reader_only: !!pinnedKey,
          library_key: run("state.home?.source?.key"), library: run("state.library"), reviewed_rescans: true,
        })};
      }
      if (p === "/api/rescans/alignment") {
        return {ok: true, status: 200, statusText: "OK", json: async () => ({half_turn: []})};
      }
      if (p === "/api/identities") {
        return {ok: true, status: 200, statusText: "OK", json: async () => ({
          card_id: "x", version: "v", status: "review", check_pair: true, shared_image: true,
          shared_faces: "R1 back · X front", warning: "These scans share a file.", candidates: [], facts: [],
        })};
      }
      return {ok: true, status: 200, statusText: "OK", json: async () => ({})};
    };

    const resetFixture = (cards, extra = {}) => {
      const live = run("state");
      live.cards = cards;
      live.rescan_center = extra.rescan_center || [];
      live.scan_repairs = extra.scan_repairs || [];
      live.identity_queue = extra.identity_queue || {items: [], confirmed: 0};
      live.home = {
        ...live.home,
        source: {key: pinnedKey || "lib-shared-test", name: "Test library"},
        grading_center: extra.grading_center !== undefined ? extra.grading_center : {count: 0},
        cleanup: extra.cleanup || null,
        loads: extra.loads || [],
        inbox: {items: extra.inbox || [], identified: 0, opportunities: [], resume: "", resume_version: ""},
        storage: extra.storage || {
          containers: [{id: "box:box01", name: "box01", kind: "box", card_ids: cards.filter(c => !c.duplicate && !c.second_look).map(c => c.card_id)}],
          pulls: [],
          copies: [],
        },
      };
      run("libraryChanged = false; cardEdits.clear();");
    };

    // -----------------------------------------------------------------------
    // 1. F60 #3: open reviewCopy invalidation across both positions,
    //    malformed flags, cleanup source, in-flight ping, and linked owners.
    // -----------------------------------------------------------------------
    const openReadyReview = async (cards, extra, pending = true) => {
      resetFixture(cards, extra);
      const [earlier, scan] = cards;
      const host = makePairHost();
      const updates = [];
      page._sr = {scan, earlier, host, updates};
      run(`globalThis._rev = reviewCopy(_sr.scan, _sr.earlier, () => true, ${pending})`);
      run("_rev.observe(_sr.host, 'front', (ok, warn, data) => _sr.updates.push({ok, warn, data}))");
      run("_rev.observe(_sr.host, 'back', (ok, warn, data) => _sr.updates.push({ok, warn, data}))");
      await flush();
      assert.equal(run("_rev.issue"), "");
      assert.equal(run("_rev.current()"), true);
      assert.equal(run("_rev.ready()"), true);
      return {earlier, scan, host, updates};
    };

    // 1a. Both positions (scan and earlier) flagged via inbox.items or identity_queue.items or cleanup
    for (const [label, mutate] of [
      ["scan in inbox.items", (st, earlier, scan) => st.home.inbox.items.push({
        card_id: scan.card_id, kind: "match", version: "v1", later: false, shared_image: true, shared_faces: `${scan.card_id} back · Z front`,
      })],
      ["earlier in inbox.items", (st, earlier) => st.home.inbox.items.push({
        card_id: earlier.card_id, kind: "pair", version: "v1", later: false, shared_image: true, shared_faces: `${earlier.card_id} front · Z back`,
      })],
      ["earlier in identity_queue (shared_faces only)", (st, earlier) => st.identity_queue.items.push({
        card_id: earlier.card_id, version: "id1", status: "review", shared_image: false, shared_faces: `${earlier.card_id} front · Z back`,
      })],
      ["scan in identity_queue (malformed null)", (st, _earlier, scan) => st.identity_queue.items.push({
        card_id: scan.card_id, version: "id2", status: "review", shared_image: null,
      })],
      ["earlier in identity_queue (malformed string false)", (st, earlier) => st.identity_queue.items.push({
        card_id: earlier.card_id, version: "id3", status: "review", shared_image: "false",
      })],
      ["earlier in cleanup.current.scan", (st, earlier) => {
        st.home.cleanup = {active: true, current: {card_id: earlier.card_id, kind: "pair", scan: {card_id: earlier.card_id, shared_image: true, shared_faces: `${earlier.card_id} front · Z back`}}};
      }],
    ]) {
      const earlier = makeCard("C-ORIG");
      const scan = makeCard("C-SCAN", {second_look: "review"});
      const {updates} = await openReadyReview([earlier, scan], {
        rescan_center: [{card_id: scan.card_id, kind: "match", target_id: earlier.card_id, candidates: [earlier.card_id]}],
      });
      mutate(run("state"), earlier, scan);
      assert.match(run("copyIssue(_sr.scan, _sr.earlier, [_sr.earlier.card_id])"), /share a file/, label);
      assert.equal(run("_rev.current()"), false, "current() must invalidate for " + label);
      assert.equal(run("_rev.ready()"), false, "ready() must invalidate for " + label);
      assert.equal(run("_rev.intact()"), false, "intact() must invalidate for " + label);
      await assert.rejects(() => run("_rev.approve(() => true)"), /scans changed/, "approve() must reject for " + label);
      run("_rev.observe(_sr.host, 'front', (ok, warn, data) => _sr.updates.push({ok, warn, data}))");
      await flush();
      assert.equal(updates.at(-1).ok, false, "observe must disable action for " + label);
      assert.match(updates.at(-1).warn, /scans changed/, "observe must report copyChanged for " + label);
    }

    // 1b. In-flight refresh during approve() (while /api/ping is awaiting)
    {
      const earlier = makeCard("C-ORIG");
      const scan = makeCard("C-SCAN", {second_look: "review"});
      await openReadyReview([earlier, scan], {
        rescan_center: [{card_id: scan.card_id, kind: "match", target_id: earlier.card_id, candidates: [earlier.card_id]}],
      });
      onPing = () => {
        run("state").home.inbox.items.push({
          card_id: earlier.card_id, kind: "pair", version: "v-flight", later: false, shared_image: true,
        });
      };
      await assert.rejects(() => run("_rev.approve(() => true)"), /scans changed/);
      onPing = null;
    }

    // 1c. Linked owner vs unlinked separate copy / pending peer
    {
      const earlier = makeCard("C-ORIG");
      const scan = makeCard("C-SCAN", {second_look: "review"});
      const linked = makeCard("C-LINKED", {duplicate: "rescan", same_as: earlier.card_id});
      const separate = makeCard("C-SEP", {duplicate: "copy", same_as: earlier.card_id});
      const otherPending = makeCard("C-PEND", {second_look: "review", same_as: earlier.card_id});
      await openReadyReview([earlier, scan, linked, separate, otherPending], {
        rescan_center: [{card_id: scan.card_id, kind: "match", target_id: earlier.card_id, candidates: [earlier.card_id]}],
      });
      // Unlinked separate copy or another pending match becoming shared must NOT invalidate clean separate-file review.
      run("state").home.inbox.items.push(
        {card_id: separate.card_id, kind: "pair", version: "v-sep", later: false, shared_image: true},
        {card_id: otherPending.card_id, kind: "match", version: "v-pend", later: false, shared_image: true},
      );
      assert.equal(run("copyIssue(_sr.scan, _sr.earlier, [_sr.earlier.card_id])"), "");
      assert.equal(run("_rev.current()"), true);
      assert.equal(run("_rev.ready()"), true);
      const okProof = await run("_rev.approve(() => true)");
      assert.ok(okProof.library_key && okProof._versions);

      // Now open a fresh review and flag the CONFIRMED linked rescan of earlier as shared_image.
      await openReadyReview([earlier, scan, linked, separate], {
        rescan_center: [{card_id: scan.card_id, kind: "match", target_id: earlier.card_id, candidates: [earlier.card_id]}],
      });
      run("state").home.inbox.items.push({
        card_id: linked.card_id, kind: "pair", version: "v-link", later: false, shared_image: true, shared_faces: "C-LINKED back · Z front",
      });
      assert.match(run("copyIssue(_sr.scan, _sr.earlier, [_sr.earlier.card_id])"), /share a file/);
      assert.equal(run("_rev.current()"), false);
      assert.equal(run("_rev.ready()"), false);
      await assert.rejects(() => run("_rev.approve(() => true)"), /scans changed/);
    }

    // 1d. Open showPair modal in rescans.js: retires on refresh when either card becomes shared,
    //     retires pre-selection (review === null) when scan becomes shared, and stays open when already shared.
    {
      const origA = makeCard("P-ORIG-A");
      const origB = makeCard("P-ORIG-B");
      const scan = makeCard("P-SCAN", {second_look: "review"});
      resetFixture([origA, scan], {
        rescan_center: [{card_id: scan.card_id, kind: "match", target_id: origA.card_id, candidates: [origA.card_id]}],
      });
      await run("showPair(state.cards[1])");
      await flush();
      assert.ok(centerDlg.open);
      assert.notEqual($("center-title").textContent, "Comparison changed");
      // Background refresh flags earlier original as shared_image
      run("state").home.inbox.items.push({
        card_id: origA.card_id, kind: "pair", version: "v-p1", later: false, shared_image: true,
      });
      run("renderCenterEntry()");
      assert.equal($("center-title").textContent, "Comparison changed");
      assert.match($("center-message").textContent, /scans changed/);

      // Multi-candidate pre-selection (review === null): scan becomes shared -> retires
      resetFixture([origA, origB, scan], {
        rescan_center: [{card_id: scan.card_id, kind: "match", target_id: "", candidates: [origA.card_id, origB.card_id]}],
      });
      await run("showPair(state.cards[2])");
      await flush();
      assert.equal($("center-title").textContent, "Check match");
      run("state").home.inbox.items.push({
        card_id: scan.card_id, kind: "match", version: "v-p2", later: false, shared_image: true,
      });
      run("renderCenterEntry()");
      assert.equal($("center-title").textContent, "Comparison changed");

      // Already-shared comparison stays open across an unchanged poll so Keep separate remains reachable.
      resetFixture([origA, scan], {
        rescan_center: [{card_id: scan.card_id, kind: "match", target_id: origA.card_id, candidates: [origA.card_id]}],
        inbox: [{card_id: scan.card_id, kind: "match", version: "v-p3", later: false, shared_image: true}],
      });
      await run("showPair(state.cards[1])");
      await flush();
      assert.equal($("center-title").textContent, "Check match");
      assert.equal(findButton($("center-content"), "Confirm same copy").disabled, true);
      assert.equal(findButton($("center-content"), "Keep separate").disabled, false);
      run("renderCenterEntry()");
      assert.equal($("center-title").textContent, "Check match");
      centerDlg.close();
    }

    // -----------------------------------------------------------------------
    // 2. F60 #4: review.js gradeActionButton & renderCardReview on rescans,
    //    protected cards, position conflicts, shared originals & guided retakes.
    // -----------------------------------------------------------------------
    {
      const calls = [];
      page._srPush = (fn, id, kind, filter) => calls.push({fn, id, kind, filter});
      run("openRepairs = (id, kind) => _srPush('repairs', id, kind)");
      run("openIdentities = (filter, id) => _srPush('identities', id, undefined, filter)");
      run("showPair = card => _srPush('pair', card.card_id)");
      run("showPositions = card => _srPush('positions', card.card_id)");

      const orig = makeCard("D-ORIG", {grade_review: {action: "verify", level: "low", ai_paused: true, advice: "Check both faces."}});
      const pendingShared = makeCard("D-MATCH", {second_look: "review", grade_review: {action: "verify", level: "low", ai_paused: true, advice: "Check both faces."}});
      const pendingProtected = makeCard("D-MATCH-PROT", {second_look: "yes", protection: "sleeve", miscut: "marked", grade_review: {action: "verify", level: "low", ai_paused: true, advice: "Check both faces."}});
      const linkedRescan = makeCard("D-LINKED", {duplicate: "rescan", same_as: orig.card_id, grade_review: {action: "verify", level: "low", ai_paused: true, advice: "Check both faces."}});
      const posConflict = makeCard("D-POS", {position_conflict: true, rescan_blocked: "Check positions.", grade_review: {action: "verify", level: "low", ai_paused: true, advice: "Check both faces."}});
      const protClean = makeCard("D-PROT-CLEAN", {protection: "sleeve", grade_review: {action: "inspect", level: "unrated", ai_paused: true, advice: "Protected."}});
      const protSharedStale = makeCard("D-PROT-SHARED", {protection: "sleeve", grade_review: {action: "inspect", level: "unrated", ai_paused: true, advice: "Protected."}});
      const sharedStaleMeasure = makeCard("D-STALE-MEAS", {grade_review: {action: "measure", level: "unrated", advice: "Measure scans."}});
      const separateClean = makeCard("D-CLEAN-RESCAN", {grade_review: {action: "rescan", level: "moderate", advice: "Rescan."}});

      resetFixture([orig, pendingShared, pendingProtected, linkedRescan, posConflict, protClean, protSharedStale, sharedStaleMeasure, separateClean], {
        scan_repairs: [{card_id: orig.card_id, kind: "pair"}],
        inbox: [
          {card_id: orig.card_id, kind: "pair", version: "v1", later: false, shared_image: true, shared_faces: "D-ORIG front · X back"},
          {card_id: pendingShared.card_id, kind: "match", version: "v2", later: false, shared_image: true, shared_faces: "D-MATCH back · X front"},
          {card_id: protSharedStale.card_id, kind: "pair", version: "v3", later: false, shared_image: true},
          {card_id: sharedStaleMeasure.card_id, kind: "pair", version: "v4", later: false, shared_image: true},
        ],
        identity_queue: {
          confirmed: 0,
          items: [
            {card_id: protClean.card_id, version: "id-pc", status: "review"},
            {card_id: protSharedStale.card_id, version: "id-ps", status: "review"},
            {card_id: pendingProtected.card_id, version: "id-mp", status: "review"},
          ],
        },
      });

      // Pending rescan matches (shared, unshared, protected) and confirmed linked rescan NEVER get Check pair -> openRepairs
      for (const idx of [1, 2, 3, 4]) {
        assert.equal(run(`gradeActionButton(state.cards[${idx}])`), null, "gradeActionButton must be null for card " + idx);
        assert.equal(run(`gradeActionButton(state.cards[${idx}], true)`), null);
      }

      // The archived page dispute can involve two distinct files. Its
      // owner and confirmed peer must both stay out of grade actions.
      const history = run("state.identity_queue.items");
      history.push({card_id: linkedRescan.card_id, version: "pg1", status: "review",
        shared_image: true, check_pair: true, page_dispute: true});
      const notice = run("sharedScanNotice(state.cards[0])");
      assert.match(notice, /original image.*more than one pair/);
      assert.doesNotMatch(notice, /share a file/);
      const countBefore = posts.length;
      run("openDetail(state.cards[0].card_id)");
      assert.equal($("main").inert, true);
      assert.equal($("card-grading").hidden, true);
      assert.equal($("remeasure").hidden, true);
      assert.equal($("ai-panel").hidden, true);
      await run("remeasureCard()");
      await run("aiGradeCurrentCard()");
      assert.equal(posts.length, countBefore);
      run("closeDetail()");
      history.pop();

      // Render Card Detail for shared pending match: no Check pair, keeps Check match, hides repair-card
      run("renderCardReview(state.cards[1])");
      assert.ok(!buttonLabels($("review-summary")).includes("Check pair"));
      assert.ok(!buttonLabels($("condition-overview")).includes("Check pair"));
      assert.ok(buttonLabels($("copy-links")).includes("Check match"));
      assert.equal($("repair-card").hidden, true);
      assert.equal($("rescan-card").disabled, true);

      // Render Card Detail for protected + miscut pending match: must NOT fall through to Review identity or Clear flag
      run("renderCardReview(state.cards[2])");
      const mpLabels = buttonLabels($("review-summary"));
      assert.ok(!mpLabels.includes("Check pair"));
      assert.ok(!mpLabels.includes("Review identity"));
      assert.ok(!mpLabels.includes("Clear flag"));
      assert.ok(buttonLabels($("copy-links")).includes("Check match"));

      // Shared ORIGINAL card STILL gets Check pair -> openRepairs (preserves Scan repair & guided retakes)
      const origBtn = run("gradeActionButton(state.cards[0])");
      assert.equal(words(origBtn), "Check pair");
      origBtn.onclick();
      assert.deepEqual(calls.at(-1), {fn: "repairs", id: orig.card_id, kind: undefined, filter: undefined});
      run("renderCardReview(state.cards[0])");
      assert.ok(buttonLabels($("review-summary")).includes("Check pair"));
      assert.equal($("rescan-card").disabled, true);

      // Protected clean separate-file original STILL gets Review identity; shared protected original does NOT
      run("renderCardReview(state.cards[5])");
      assert.ok(buttonLabels($("review-summary")).includes("Review identity"));
      run("renderCardReview(state.cards[6])");
      assert.ok(!buttonLabels($("review-summary")).includes("Review identity"));

      // Shared original with stale non-verify grade_review never offers Measure scans or Prepare rescan
      assert.equal(run("gradeActionButton(state.cards[7])"), null);
      run("showRescanSetup(state.cards[7])");
      assert.equal($("rescan-photos").disabled, true);
      assert.equal($("rescan-folder").disabled, true);
      assert.match($("rescan-blocked").textContent, /share a file/);
      rescanDlg.close();

      // Clean separate-file original STILL offers Prepare rescan and enables rescan-card
      assert.equal(words(run("gradeActionButton(state.cards[8])")), "Prepare rescan");
      run("renderCardReview(state.cards[8])");
      assert.equal($("rescan-card").disabled, false);
    }

    // -----------------------------------------------------------------------
    // 3. F60 #5a: storage.js storageHand & storageCard & refreshStorage
    // -----------------------------------------------------------------------
    {
      const calls = [];
      page._srPush = (fn, id, kind, filter) => calls.push({fn, id, kind, filter});
      run("openRepairs = (id, kind) => _srPush('repairs', id, kind)");
      run("openIdentities = (filter, id) => _srPush('identities', id, undefined, filter)");
      run("openGradingCenter = id => _srPush('grading', id)");
      run("showPair = card => _srPush('pair', card.card_id)");

      const sharedPair = makeCard("S-PAIR");
      const sharedMatch = makeCard("S-MATCH", {second_look: "review"});
      const unsharedMatchNoInbox = makeCard("S-MATCH-RAW", {second_look: "review"});
      const ownerWithSharedRescan = makeCard("S-OWNER");
      const sharedLinkedRescan = makeCard("S-OWNER-R", {duplicate: "rescan", same_as: ownerWithSharedRescan.card_id});
      const cleanOrig = makeCard("S-CLEAN");
      const sharedSeparateCopy = makeCard("S-CLEAN-COPY", {duplicate: "copy", same_as: cleanOrig.card_id});

      const allCards = [sharedPair, sharedMatch, unsharedMatchNoInbox, ownerWithSharedRescan,
        sharedLinkedRescan, cleanOrig, sharedSeparateCopy];
      const pulls = allCards.map(c => ({card_id: c.card_id, state: "pulled", kinds: ["review"], version: "p-" + c.card_id}));
      resetFixture(allCards, {
        inbox: [
          {card_id: sharedPair.card_id, kind: "pair", reason: "These scans share a file.", version: "v1", later: false, shared_image: true, shared_faces: "S-PAIR front · Z back"},
          {card_id: sharedMatch.card_id, kind: "match", reason: "Compare this rescan.", version: "v2", later: false, shared_image: true, shared_faces: "S-MATCH back · Z front"},
          {card_id: sharedLinkedRescan.card_id, kind: "pair", reason: "Shared.", version: "v3", later: false, shared_image: true},
          {card_id: sharedSeparateCopy.card_id, kind: "pair", reason: "Shared copy.", version: "v4", later: false, shared_image: true},
        ],
        identity_queue: {
          confirmed: 0,
          items: [
            {card_id: cleanOrig.card_id, version: "id-clean", status: "review"},
            {card_id: ownerWithSharedRescan.card_id, version: "id-owner", status: "review"},
          ],
        },
        storage: {
          containers: [{id: "box:box01", name: "box01", kind: "box", card_ids: allCards.map(c => c.card_id)}],
          pulls,
          copies: [],
        },
      });

      const handButtons = cid => {
        const body = createEl("div"), actions = createEl("div");
        page._hand = {body, actions, data: {pulls}, cid};
        run("storageHand(_hand.body, _hand.actions, _hand.data, {cid: _hand.cid, returning: false})");
        return buttonLabels(body);
      };

      // Shared pair: hides Inspect for grading, Prepare rescan, Verify identity; keeps Compare & repair
      const pairBtns = handButtons(sharedPair.card_id);
      assert.ok(pairBtns.includes("Compare & repair"));
      assert.ok(!pairBtns.includes("Inspect for grading"));
      assert.ok(!pairBtns.includes("Prepare rescan"));
      assert.ok(!pairBtns.includes("Verify identity"));

      // Shared match & unshared match (even without inbox item): hides Inspect for grading & Compare & repair; keeps Compare scans
      for (const cid of [sharedMatch.card_id, unsharedMatchNoInbox.card_id]) {
        const matchBtns = handButtons(cid);
        assert.ok(matchBtns.includes("Compare scans"), cid);
        assert.ok(!matchBtns.includes("Inspect for grading"), cid);
        assert.ok(!matchBtns.includes("Compare & repair"), cid);
        assert.ok(!matchBtns.includes("Prepare rescan"), cid);
        assert.ok(!matchBtns.includes("Verify identity"), cid);
      }

      // Linked owner whose confirmed linked rescan is shared: hides Inspect for grading, Prepare rescan, Verify identity; keeps Compare & repair
      const ownerBtns = handButtons(ownerWithSharedRescan.card_id);
      assert.ok(ownerBtns.includes("Compare & repair"));
      assert.ok(!ownerBtns.includes("Inspect for grading"));
      assert.ok(!ownerBtns.includes("Prepare rescan"));
      assert.ok(!ownerBtns.includes("Verify identity"));

      // Clean separate-file original (despite an UNLINKED separate copy being shared!): keeps all legitimate actions
      const cleanBtns = handButtons(cleanOrig.card_id);
      assert.ok(cleanBtns.includes("Compare & repair"));
      assert.ok(cleanBtns.includes("Prepare rescan"));
      assert.ok(cleanBtns.includes("Verify identity"));
      assert.ok(cleanBtns.includes("Inspect for grading"));

      // storageCard also withholds Inspect & compare grades for shared original and keeps it for clean original
      const cardButtons = cid => {
        const body = createEl("div"), actions = createEl("div");
        page._sc = {body, actions, data: run("state.home.storage"), cid};
        run("storageCard(_sc.body, _sc.actions, _sc.data, {cid: _sc.cid})");
        return buttonLabels(body);
      };
      assert.ok(!cardButtons(sharedPair.card_id).includes("Inspect & compare grades"));
      assert.ok(!cardButtons(ownerWithSharedRescan.card_id).includes("Inspect & compare grades"));
      assert.ok(cardButtons(cleanOrig.card_id).includes("Inspect & compare grades"));

      // Live refreshStorage invalidates open storageHand when card becomes shared without jobs.revision change
      run(`openStorage("hand", {cid: "${cleanOrig.card_id}", returning: false})`);
      assert.ok(buttonLabels($("storage-body")).includes("Inspect for grading"));
      const serialBefore = run("storageFlow.serial");
      run("state").home.inbox.items.push({
        card_id: cleanOrig.card_id, kind: "pair", reason: "Shared now.", version: "v-now", later: false, shared_image: true,
      });
      run("refreshStorage()");
      assert.ok(run("storageFlow.serial") > serialBefore);
      assert.ok(!buttonLabels($("storage-body")).includes("Inspect for grading"));
      assert.ok(buttonLabels($("storage-body")).includes("Compare & repair"));
      storageDlg.close();
    }

    // -----------------------------------------------------------------------
    // 4. F60 #5b: inbox.js compareDuplicate, refreshInbox (scoped-out counterpart),
    //    unresolved counterpart, linked owner, and reviewOne.
    // -----------------------------------------------------------------------
    {
      const calls = [];
      page._srPush = (fn, id, kind, filter) => calls.push({fn, id, kind, filter});
      run("openIdentities = (filter, id) => _srPush('identities', id, undefined, filter)");
      run("openRepairs = (id, kind) => _srPush('repairs', id, kind)");

      const earlier = makeCard("I-EARLIER", {card_code: ""});
      const dup = makeCard("I-DUP", {same_as: earlier.card_id, card_code: "1981-TOPPS-10-DOE"});
      const linked = makeCard("I-LINKED", {duplicate: "rescan", same_as: earlier.card_id});

      const runCompare = (cardArg, otherArg) => {
        const body = createEl("div"), actions = createEl("div");
        page._cmp = {body, actions, card: cardArg, other: otherArg};
        run("compareDuplicate(_cmp.body, _cmp.actions, _cmp.card, _cmp.other)");
        return {body, actions, labels: buttonLabels(actions)};
      };

      // 4a. Earlier card shared in inbox.items ONLY (identity_queue entry lacks shared_image) -> hides Verify earlier card
      resetFixture([earlier, dup], {
        inbox: [{card_id: earlier.card_id, kind: "pair", version: "v1", later: false, shared_image: true, shared_faces: "I-EARLIER front · X back"}],
        identity_queue: {confirmed: 0, items: [{card_id: earlier.card_id, version: "id1", status: "review"}]},
      });
      let res = runCompare(dup, earlier);
      assert.ok(res.labels.includes("Separate copy"));
      assert.ok(!res.labels.includes("Verify earlier card"));

      // 4b. Earlier card shared via confirmed linked rescan -> hides Verify earlier card
      resetFixture([earlier, dup, linked], {
        inbox: [{card_id: linked.card_id, kind: "pair", version: "v2", later: false, shared_image: true}],
        identity_queue: {confirmed: 0, items: [{card_id: earlier.card_id, version: "id2", status: "review"}]},
      });
      res = runCompare(dup, earlier);
      assert.ok(!res.labels.includes("Verify earlier card"));

      // 4c. Earlier card shared via malformed shared_image (null / 0 / "false") or shared_faces only -> hides Verify earlier card
      for (const bad of [{shared_image: null}, {shared_image: 0}, {shared_image: "false"}, {shared_image: false, shared_faces: "I-EARLIER front · X back"}]) {
        resetFixture([earlier, dup], {
          inbox: [{card_id: earlier.card_id, kind: "pair", version: "vb", later: false, ...bad}],
          identity_queue: {confirmed: 0, items: [{card_id: earlier.card_id, version: "idb", status: "review"}]},
        });
        assert.ok(!runCompare(dup, earlier).labels.includes("Verify earlier card"));
      }

      // 4d. Unresolved counterpart (other === undefined) -> safe notice, no Verify earlier card or Same card
      resetFixture([dup], {
        identity_queue: {confirmed: 0, items: [{card_id: earlier.card_id, version: "id-missing", status: "review"}]},
      });
      res = runCompare(dup, undefined);
      assert.equal(res.labels.length, 0);
      assert.match(words(res.body), /no longer available/);

      // 4e. Legitimate separate-file earlier card in identity_queue STILL offers Verify earlier card
      //     (both when dup is unshared and when only dup is shared with an unrelated card)
      for (const dupShared of [false, true]) {
        resetFixture([earlier, dup], {
          inbox: dupShared ? [{card_id: dup.card_id, kind: "pair", version: "vd", later: false, shared_image: true}] : [],
          identity_queue: {confirmed: 0, items: [{card_id: earlier.card_id, version: "id-ok", status: "review"}]},
        });
        res = runCompare(dup, earlier);
        assert.ok(res.labels.includes("Verify earlier card"), "dupShared=" + dupShared);
        findButton(res.actions, "Verify earlier card").onclick();
        assert.deepEqual(calls.at(-1), {fn: "identities", id: earlier.card_id, kind: undefined, filter: "active"});
      }

      // 4f. Scoped Inbox review (load contains only dup; earlier is scoped out of load.card_ids):
      //     background refresh flags earlier as shared_image without bumping dup.version or earlier.edit_version.
      const earlierReady = makeCard("I-SCOPED-ORIG");
      const dupReady = makeCard("I-SCOPED-DUP", {same_as: earlierReady.card_id});
      resetFixture([earlierReady, dupReady], {
        loads: [{id: "load-2", batch: "box01", card_ids: [dupReady.card_id], added: 1, identified: 1, priced: 0, waiting: {}}],
        inbox: [{card_id: dupReady.card_id, kind: "duplicate", target_id: earlierReady.card_id, reason: "Compare copies.", version: "v-dup", later: false}],
        identity_queue: {confirmed: 0, items: [{card_id: earlierReady.card_id, version: "id-s", status: "review"}]},
      });
      run('openInbox("review", "load-2", "duplicate", "I-SCOPED-DUP")');
      await flush();
      assert.ok(inboxDlg.open);
      const staleSameBtn = findButton($("inbox-actions"), "Same card");
      assert.ok(staleSameBtn);

      // Mutate scoped-out earlier to shared_image BEFORE refreshInbox() and test stale button click guard
      const postsBefore = posts.length;
      run("state").home.inbox.items.push({
        card_id: earlierReady.card_id, kind: "pair", version: "v-earlier-shared", later: false, shared_image: true, shared_faces: "I-SCOPED-ORIG front · Z back",
      });
      staleSameBtn.onclick();
      assert.equal(staleSameBtn.disabled, true);
      assert.equal(posts.length, postsBefore);

      // Now run refreshInbox(): must detect scoped-out counterpart shared change and re-render cleanly
      run("refreshInbox()");
      const refreshedLabels = buttonLabels($("inbox-actions"));
      assert.ok(!refreshedLabels.includes("Same card"));
      assert.ok(!refreshedLabels.includes("Verify earlier card"));
      assert.ok(refreshedLabels.includes("Separate copy"));
      inboxDlg.close();

      // 4g. reviewOne on linked owner whose confirmed linked rescan is shared: hides Verify identity, keeps Compare and repair
      const owner = makeCard("I-OWN");
      const ownerRescan = makeCard("I-OWN-R", {duplicate: "rescan", same_as: owner.card_id});
      resetFixture([owner, ownerRescan], {
        inbox: [{card_id: ownerRescan.card_id, kind: "pair", version: "v-r", later: false, shared_image: true, shared_faces: "I-OWN-R back · Z front"}],
        identity_queue: {confirmed: 0, items: [{card_id: owner.card_id, version: "id-o", status: "review"}]},
      });
      const rBody = createEl("div"), rActions = createEl("div");
      page._ro = {body: rBody, actions: rActions, item: {card_id: owner.card_id, kind: "pair", reason: "Check pair.", version: "v-o", later: false}, card: owner};
      run("reviewOne(_ro.body, _ro.actions, _ro.item, _ro.card, reviewFlow.serial)");
      const roLabels = buttonLabels(rActions);
      assert.ok(roLabels.includes("Compare and repair"));
      assert.ok(!roLabels.includes("Verify identity"));
      assert.match(words(rBody), /I-OWN-R back · Z front/);
    }
  } finally {
    delete page._sr;
    delete page._srPush;
    delete page._hand;
    delete page._sc;
    delete page._cmp;
    delete page._ro;
    page._restore = saved;
    run("state = _restore.state; libraryChanged = _restore.libraryChanged; selected = _restore.selected;");
    run("openRepairs = _restore.openRepairs; openIdentities = _restore.openIdentities; openGradingCenter = _restore.openGradingCenter;");
    run("showPair = _restore.showPair; showPositions = _restore.showPositions;");
    delete page._restore;
    page.fetch = saved.fetch;
    page.document.getElementById = saved.getElementById;
    page.document.querySelector = saved.querySelector;
    page.document.createElement = saved.createElement;
  }
};
