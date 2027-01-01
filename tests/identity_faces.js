// Exercise the real identity controls with pending, cached, broken and replaced images.
"use strict";
const assert = require("node:assert/strict");

module.exports = async ({page, getElementById:$, words, timers, settled, run}) => {
  await settled();
  const state = run("state"), [card, other] = state.cards, modal = $("identity-review"), body = $("identity-body");
  const all = node => node && typeof node === "object" ? [node, ...node.children.flatMap(all)] : [];
  const find = test => all(body).find(test);
  const images = () => body.querySelectorAll("img");
  const box = () => find(n => n.type === "checkbox");
  const pick = () => find(n => n.dataset.decision === "confirm");
  const button = text => find(n => n.tagName === "BUTTON" && words(n) === text);
  const press = key => modal.onkeydown({target:modal, key, preventDefault() {}});
  const change = (input = box()) => { input.checked = true; input.onchange(); };
  const decoded = {complete:true, naturalWidth:750, naturalHeight:1050};
  const load = (image, override = {}) => { Object.assign(image, decoded, override); image.onload(); };
  const flush = () => new Promise(resolve => setImmediate(resolve));
  const open = async () => { await run('openIdentities("active", state.cards[0].card_id)'); await flush(); };
  const entry = c => ({card_id:c.card_id, version:"original", status:"review", check_pair:true});
  const [first, second] = [entry(card), entry(other)];
  const candidate = {year:"1971", brand:"TOPPS", card_number:"72", player:"TEST", reasons:["Number"]};
  const create = page.document.createElement, posts = [], unexpected = [];
  let cached = false, decodeError = false, wrong = {}, release;
  state.identity_queue = {items:[first, second], confirmed:0};
  state.scan_repairs = [{card_id:card.card_id, kind:"pair"}];
  modal.showModal = () => { modal.open = true; };
  modal.close = () => { modal.open = false; modal.onclose(); };
  modal.querySelectorAll = selector => selector === '[data-decision="confirm"]' ?
    all(body).filter(n => n.dataset.decision === "confirm") : [];
  page.document.getElementById = id => find(n => n.id === id) || $(id);
  page.document.createElement = tag => tag !== "img" ? create(tag) : Object.assign(create(tag), cached ? decoded : {
    complete:false, naturalWidth:0, naturalHeight:0}, {async decode() { if (decodeError) throw Error("Broken"); }});
  page.fetch = async (url, options) => {
    if (url === "/api/identities/decide") {
      const decision = JSON.parse(options.body);
      if (decision.checked_pair) assert.equal(options.redirect, "error");
      posts.push(decision);
      return {ok:false, status:503, json:async () => ({error:"Fixture keeps the current card open"})};
    }
    if (!url.startsWith("/api/identities?")) unexpected.push(url);
    const item = url.includes(encodeURIComponent(card.card_id)) ? first : second;
    const result = {...item, warning:item.check_pair ? "Compare sides." : "", candidates:[candidate], fields:candidate,
      facts:[], front_rotation:90, back_rotation:270, ...wrong};
    if (release === true) await new Promise(resolve => { release = resolve; });
    return {ok:true, json:async () => result};
  };

  await open();
  const [front, back] = images();
  assert.deepEqual(images().map(i => i.style.rotate), ["90deg", "270deg"]);
  assert.ok(box().disabled && pick().disabled, "A pair cannot be verified before either scan loads");
  change(); press("1");
  assert.ok(!box().checked && pick().disabled);
  load(front);
  assert.ok(box().disabled);
  load(back, {naturalHeight:0});
  assert.ok(box().disabled);
  load(back);
  assert.ok(!box().disabled && pick().disabled);
  change();
  assert.ok(!pick().disabled);
  press("1");
  await flush();
  assert.equal(posts.length, 1);
  assert.deepEqual(posts.pop(), {card_id:card.card_id, version:first.version, action:"confirm", checked_pair:true,
    fields:{year:"1971", brand:"TOPPS", card_number:"72", player:"TEST"}});
  button("Edit details").onclick();
  assert.ok(!button("Save & continue").disabled);
  back.onerror();
  assert.ok(!box().checked && box().disabled && pick().disabled && button("Save & continue").disabled);
  find(n => n.tagName === "FORM").onsubmit({preventDefault() {}});
  assert.equal(posts.length, 0);

  cached = decodeError = true;
  await open();
  assert.ok(box().disabled, "A rejected decode is unsafe even with reported dimensions");
  decodeError = false;
  await open();
  const oldBox = box(), oldPick = pick(), oldImage = images()[0];
  change();
  assert.ok(!pick().disabled);
  await run("showIdentity(state.cards[1].card_id)");
  await flush();
  oldImage.onload(); change(oldBox); press("1");
  assert.ok(!box().checked && pick().disabled);
  change();
  oldImage.onerror(); await oldPick.onclick();
  assert.ok(box().checked && !pick().disabled);
  assert.equal(posts.length, 0, "A stale button must never save on another card");
  modal.close();
  await pick().onclick();
  assert.equal(posts.length, 0);

  for (const field of ["src","currentSrc","isConnected"]) {
    await open();
    change();
    images()[1][field] = field === "isConnected" ? false : "not-the-reviewed-face";
    press("1");
    assert.ok(!box().checked && pick().disabled);
    assert.equal(posts.length, 0, "The reviewed image changed " + field);
  }
  for (const invalid of [0, "false", null]) {
    wrong = {check_pair:invalid};
    await open();
    assert.ok(!box() && !pick() && button("Reload"));
  }
  wrong = {};
  for (const [target, key] of [[first,"version"], [first,"check_pair"], [card,"front_file"], [card,"image_revision"],
      [card,"protection"], [state.home.source,"key"], [state,"library"]]) {
    await open();
    change();
    const saved = target[key];
    target[key] = key === "check_pair" ? false : "changed";
    press("1");
    assert.equal(posts.length, 0, "Changed " + key);
    assert.ok(!box().checked && pick().disabled);
    target[key] = saved;
  }
  await open();
  change();
  images()[1].naturalWidth = 0;
  press("1");
  assert.ok(!box().checked && pick().disabled);
  assert.equal(posts.length, 0, "The save must check the current image dimensions again");
  wrong = {card_id:other.card_id};
  await open();
  assert.ok(!box() && !pick() && button("Reload"));
  wrong = {};
  release = true;
  const pending = open();
  await run("showIdentity(state.cards[1].card_id)");
  release(); await pending;
  assert.equal(run("idReview.data.card_id"), other.card_id);
  await open();
  change();
  wrong = {version:"newer"};
  await run('searchIdentities("name", $("identity-choices"))');
  await timers.at(-1)();
  assert.ok(!box().checked && box().disabled);
  assert.equal(posts.length, 0);

  wrong = {};
  await open();
  button("Edit details").onclick();
  const cancel = button("Cancel");
  const oldChoices = find(n => n.id === "identity-choices");
  assert.ok(oldChoices.hidden);
  first.shared_image = true;
  wrong = {warning:"These scans share a file.", shared_faces:"A front · B back", facts:["Unconfirmed reading"], can_read:true};
  run("refreshIdentities()");
  assert.ok(button("Save & continue").disabled);
  cancel.onclick();
  await flush();
  assert.ok(oldChoices.hidden && !pick());
  assert.equal(oldChoices.children.length, 0);
  assert.equal(posts.length, 0);
  await open();
  assert.equal(images().length, 2);
  assert.ok(button("Compare scans"));
  assert.match(words(body), /These scans share a file/);
  assert.match(words(body), /A front · B back/);
  // Updating shared_faces or pair_hint on an already-shared card must reload the open dialog.
  first.shared_faces = "A front · B back";
  first.pair_hint = "Linked rescan R1 shares a file.";
  wrong = {warning:first.pair_hint, shared_faces:first.shared_faces, pair_hint:first.pair_hint,
    facts:["Unconfirmed reading"], can_read:true};
  await open();
  assert.match(words(body), /Linked rescan R1 shares a file/);
  first.shared_faces = "A front · B back · C front";
  wrong = {...wrong, shared_faces:first.shared_faces};
  run("refreshIdentities()");
  await flush();
  assert.match(words(body), /C front/);
  first.pair_hint = "These scans share a file.";
  wrong = {...wrong, warning:first.pair_hint, pair_hint:first.pair_hint};
  run("refreshIdentities()");
  await flush();
  assert.match(words(body), /These scans share a file/);
  delete first.shared_faces;
  delete first.pair_hint;
  wrong = {warning:"These scans share a file.", shared_faces:"A front · B back", facts:["Unconfirmed reading"], can_read:true};
  await open();
  // Inbox, Cleanup and the repair receipt must agree even when this card
  // version has not changed since the last lookup.
  const shared = {...first, kind:"pair", shared_faces:"A front · B back", reason:wrong.warning};
  page.sharedReviewFixture = {step:{...shared, scan:{...card, ...shared}}, body:create("div"), actions:create("div")};
  run("cleanupCard({active:true,current:sharedReviewFixture.step},sharedReviewFixture.body,sharedReviewFixture.actions)");
  assert.match(words(page.sharedReviewFixture.body), /A front · B back/);
  assert.match(words(page.sharedReviewFixture.actions), /Compare and repair.*Skip for now/);
  assert.doesNotMatch(words(page.sharedReviewFixture.actions), /Verify identity|Check details|Start rescan/);
  assert.equal(run("repairIdentityButton(sharedReviewFixture.step.card_id)"), null);
  page.sharedReviewFixture.body = create("div");
  page.sharedReviewFixture.actions = create("div");
  run("reviewOne(sharedReviewFixture.body,sharedReviewFixture.actions,sharedReviewFixture.step,state.cards[0],reviewFlow.serial)");
  await flush();
  assert.match(words(page.sharedReviewFixture.body), /A front · B back/);
  assert.doesNotMatch(words(page.sharedReviewFixture.body), /before confirming/);
  assert.match(words(page.sharedReviewFixture.actions), /Compare and repair.*Review later/);
  assert.doesNotMatch(words(page.sharedReviewFixture.actions), /Verify identity|Check details|Confirm/);
  page.sharedReviewFixture.step.kind = "match";
  page.sharedReviewFixture.body = create("div");
  page.sharedReviewFixture.actions = create("div");
  run("reviewOne(sharedReviewFixture.body,sharedReviewFixture.actions,sharedReviewFixture.step,state.cards[0],reviewFlow.serial)");
  assert.match(words(page.sharedReviewFixture.body), /A front · B back/);
  assert.match(words(page.sharedReviewFixture.actions), /Compare scans.*Review later/);
  assert.doesNotMatch(words(page.sharedReviewFixture.actions), /repair|Verify identity|Confirm/);
  assert.match(run("copyIssue(state.cards[1],state.cards[0],null)"), /share a file/);
  delete page.sharedReviewFixture;
  const face = side => run('repairFace({...idReview.data,shared_retake:"back",front_file:"front.jpg",back_file:"back.jpg"},"' + side + '")');
  assert.doesNotMatch(words(face("front")), /Replace|Retake|Choose photo/);
  assert.match(words(face("back")), /Replace back|Retake back|Choose photo/);
  assert.doesNotMatch(words(body), /Unconfirmed reading|Edit details|Read this card|Checklist matches/);
  assert.doesNotMatch(words($("identity-nav")), /Review later/);
  assert.ok(!box() && !pick() && !find(n => n.id === "id-search"));
  for (const key of ["l", "e", "/", "1"]) press(key);
  await run('editIdentity(idReview.data.fields); identityDecision("confirm", idReview.data.fields)');
  await run('identityDecision("later")');
  assert.ok(!find(n => n.tagName === "FORM"));
  assert.equal(posts.length, 0);
  // The next card has independent files. Do not reuse the previous
  // shared-face warning in its server response.
  wrong = {};
  press("ArrowRight");
  await flush();
  assert.equal(run("idReview.data.card_id"), other.card_id);
  assert.ok(button("Edit details") && box());
  for (const shared_image of [false, undefined, "true", null]) {
    wrong = {shared_image};
    await open();
    assert.ok(button("Reload") && !box() && !pick());
  }
  delete first.shared_image;
  wrong = {shared_faces:"A front · B back"};
  await open();
  assert.ok(button("Reload") && !box() && !pick());
  wrong = {};
  card.protection = "sleeve";
  card.back_file = card.front_file;
  await open();
  assert.ok(box().disabled, "The same source cannot satisfy both sides");
  card.back_file = "";
  await open();
  assert.ok(box().disabled && button("Compare and repair scans"));
  change(); press("1");
  assert.equal(posts.length, 0);
  await run('identityDecision("later")');
  assert.equal(posts[0].action, "later");
  assert.ok(!("checked_pair" in posts[0]));
  first.check_pair = false;
  await open();
  assert.ok(!box() && !pick().disabled && button("Repair scans"));
  await pick().onclick();
  assert.equal(posts[1].action, "confirm");
  assert.ok(!("checked_pair" in posts[1]), "An ordinary one-sided identity is still editable");
  assert.equal(card.protection, "sleeve");
  modal.close();
  assert.deepEqual(unexpected, []);
};
