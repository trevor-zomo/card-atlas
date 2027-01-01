// Loaded by scripts/app_screens.py only for a newly made, disposable demo.
// Drive the shipped controls and HTTP server, including the conflict and Undo paths.
async function checkLibraryChanges(expectedLibrary, repeatedSample) {
  function check(ok, message) {
    if (!ok) throw Error(message);
  }
  async function until(ready, message) {
    for (let i = 0; i < 100 && !ready(); i++) await new Promise(resolve => setTimeout(resolve, 50));
    check(ready(), message);
  }
  const ids = ["demo-0001", "demo-0002"];
  const card = id => state.cards.find(c => c.card_id === id);
  check(location.hostname === "127.0.0.1" && state.library === expectedLibrary &&
    state.cards.length === 6 && ids.every(card), "Expected the temporary sample library");

  const cleanup = () => state.home.cleanup;
  const versions = () => state.cards.map(c => [c.card_id, c.edit_version]).sort().join("|");
  const original = versions();
  const click = (container, text) => {
    const button = [...document.querySelectorAll(container + " button")].find(b => b.textContent === text);
    check(button && !button.disabled && button.getClientRects().length, "Missing action " + text);
    button.click();
  };
  // Check the same physical copy through gallery selection, side changes and detail navigation.
  const order = view.map(c => c.card_id);
  const gallery = () => document.querySelectorAll("#grid .card");
  $("selecttoggle").click();
  gallery()[0].click();
  click("#viewmode", "Backs");
  check(selectedIds.size === 1 && selectedIds.has(order[0]), "Changing sides lost a selection");
  check(view.every((c,i) => c.card_id === order[i] &&
    gallery()[i].querySelector("img").getAttribute("src") === imageUrl(c,"back",380)), "Backs changed the scan order");
  $("selecttoggle").click();
  gallery()[0].click();
  check(selected === order[0] && loupeSide === "back", "Opening a back switched sides");
  check(!$("autonext").checked, "Browsing opted in to automatic review");
  const scans = () => $("sides").querySelectorAll(".scan-wrap img");
  $("scan-layout").click();
  $("next").click();
  check(selected === order[1] && loupeSide === "back" && $("stack-position").textContent === "2 of 6",
    "Next card switched sides or lost the stack position");
  // Leave the stored pair intact and simulate an incomplete card in the browser.
  const single = card(order[2]), backFile = single.back_file;
  try {
    single.back_file = "";
    $("next").click();
    check(selected === single.card_id && loupeSide === "front" && scans().length === 1 && !$("scan-layout"),
      "A missing back hid the front or offered an empty scan");
    $("next").click();
    check(selected === order[3] && loupeSide === "back" && scans().length === 2,
      "A missing back switched the rest of the stack");
    $("prev").click();
    $("prev").click();
    check(selected === order[1] && loupeSide === "back", "Previous lost the selected side");
    $("face-front").click();
    $("prev").click();
    check(selected === order[0] && loupeSide === "front", "Previous ignored the chosen front");
  } finally {
    single.back_file = backFile;
  }
  $("close").click();
  click("#viewmode", "Table");
  check($("grid").hidden && !$("tablewrap").hidden, "Could not switch to table from backs");
  click("#viewmode", "Fronts");
  check(gallery()[0].querySelector("img").getAttribute("src") === imageUrl(card(order[0]),"front",380),
    "Returning to fronts lost the first scan");

  showTab("home");
  const lead = card(state.home.inbox.items[0].card_id);
  const featured = () => document.querySelector(".inbox-overview .cover-scan");
  check(featured().getAttribute("src") === imageUrl(lead, "front", 480), "Expected the next review on Home");
  click(".cover-hand", "Show back");
  await featured().decode();
  check(featured().getAttribute("src") === imageUrl(lead, "back", 480), "Flip showed the wrong scan");
  renderHome();
  check(featured().getAttribute("src") === imageUrl(lead, "back", 480), "Refresh flipped the card");
  click(".cover-hand", "Show front");
  check(featured().getAttribute("src") === imageUrl(lead, "front", 480), "Could not restore the front");
  showTab("cards");
  check(versions() === original, "Viewing scans changed the inventory");

  // A batch is a resumable set of individual marks. Do not let a warning or pair conflict slip in.
  await openQuick(state.home.loads[0].id);
  click("#quick-dialog","Up to 25");
  await until(() => quick.ready, "Could not load both quick scans");
  check(quick.data.items.length === 1 && quick.data.items[0].card_id === "demo-0004" &&
    $("quick-body").querySelectorAll(".clue-face img").length === 2, "Wrong group or missing previews");
  quickDialog.dispatchEvent(new KeyboardEvent("keydown",{key:"m",bubbles:true}));
  await until(() => quick.page === "summary" && !quick.busy, "Keyboard shortcut did not mark the card");
  check(versions() === original, "A mark changed the inventory");
  $("quick-close").click();
  await refresh();
  await openQuick(state.home.loads[0].id);
  check(quick.page === "summary" && quickMarked().length === 1, "Quick Review did not resume");
  click("#quick-actions","Back to scans");
  await until(() => quick.ready, "Could not reopen the proposed identity");
  click("#quick-body","Clear mark");
  await until(() => !quick.busy && quick.ready && !quickMarked().length, "Could not edit the choice");
  click("#quick-actions","Mark match");
  await until(() => quick.page === "summary","Missing group review");
  click("#quick-actions","Confirm 1 choice");
  await until(() => quick.page === "receipt" && card("demo-0004").card_number === "4", "Quick confirmation failed");
  click("#quick-body","Undo this group");
  await until(() => quick.page === "start" && versions() === original, "Quick Review did not undo as one change");
  $("quick-close").click();

  // Keep an inspection with the exact physical copy. Costs stay separate from inventory.
  await openGradingCenter(ids[0]);
  check(document.querySelectorAll(".grade-ladder tbody tr").length === 5, "Missing grade scenarios");
  click("#grading-body","In-hand checks");
  check($("grading-body").querySelector(".grade-checklist").parentElement.open, "Inspection link did not open the checklist");
  click(".grade-checklist","Issue");
  const draftNote = $("grading-body").querySelector("textarea");
  draftNote.value = "Top edge in daylight";
  draftNote.dispatchEvent(new Event("input"));
  gradeWarning(new Error("Library changed"));
  click("#grading-note","Reload");
  check(!!$("grading-note").innerText.includes("Discard changes") && draftNote.isConnected &&
    draftNote.value === "Top edge in daylight", "Reload discarded an unsaved inspection");
  click("#grading-body","Save inspection");
  await until(() => !grading.busy && gradingItem(ids[0]).inspection.checks.corners === "issue", "Lost inspection");
  check(!gradingItem(ids[1]).inspection.checks.corners && gradingItem(ids[0]).inspection.note === draftNote.value,
    "Inspection moved to another copy or lost its note");
  click("#grading-note","Undo");
  await until(() => !grading.busy && !gradingItem(ids[0]).inspection.checks.corners,"Inspection undo failed");
  gradeGo("plan");
  const costs = document.querySelectorAll(".cost-inputs input");
  ["40","12","3.01"].forEach((v,i) => {costs[i].value=v; costs[i].dispatchEvent(new Event("input"));});
  click("#grading-body","Save budget");
  await until(() => !grading.busy && grading.data.plan.budget === 4000, "Budget not saved");
  gradeGo("card",ids[0]);
  click("#grading-actions","Add to draft");
  await until(() => !grading.busy && grading.data.plan.total === 4001, "Incorrect shipping or fees");
  check(grading.data.plan.remaining === -1 && !grading.data.plan.can_queue, "Over-budget draft could be queued");
  click("#grading-actions","Remove from draft");
  await until(() => !grading.busy && !grading.data.plan.ids.length, "Could not empty the draft");
  $("grading-close").click();
  check(versions() === original, "Inspection or draft changed the catalogue");
  // Lose only the read following a confirmed change. Recovery must keep its Undo
  // action and must never submit a second write.
  const loseRefresh = async (flow, endpoint, submit, recovered) => {
    const savedFetch = window.fetch, note = flow.name + "-note";
    let writes = 0;
    try {
      window.fetch = async (url, ...args) => {
        if (url === endpoint) ++writes;
        if (writes && url === "/api/state") throw new TypeError("Lost refresh");
        return savedFetch(url, ...args);
      };
      submit();
      await until(() => !flow.busy && $(note).innerText.includes("Saved."), "Lost receipt for " + endpoint);
      check(disconnected() && !centerDialog.open && !document.getElementById("location-slot"), "Saved form was still active");
    } finally { window.fetch = savedFetch; }
    click("#" + note,"Reload");
    await until(() => !disconnected() && recovered(), "Could not recover " + endpoint);
    check(writes === 1 && $(note).innerText.includes("Undo"), "Missing Undo for " + endpoint);
  };
  const step = async (title, completed) => {
    click("#cleanup-dialog", title);
    await until(() => !cleanupState.busy && completed(), "Cleanup failed at " + title);
  };
  showTab("tools");
  $("tool-cleanup").click();
  check(cleanupDialog.open && cleanup().total === 2 && !cleanup().active, "Expected preview of two checks");
  await step("Start cleanup", () => cleanup().active && cleanup().current.kind === "pair");
  const pair = cleanup().current.card_id;
  await step("Skip for now", () => cleanup().skipped === 1 && cleanup().current.kind === "identity");
  $("cleanup-close").click();
  $("tool-cleanup").click();
  check(cleanupDialog.open && cleanup().remaining === 1, "Pause lost the current card");
  const uncertain = cleanup().current.card_id;
  click("#cleanup-dialog", "Check details");
  await until(() => identityDialog.open && idReview.data?.card_id === uncertain &&
    document.querySelector("#identity-choices .primary"), "Missing checklist suggestion");
  check(idReview.choices[0].card_number === "5" && !idReview.data.check_pair, "Wrong sample to confirm");
  click("#identity-choices", "Confirm");
  await until(() => !identityDialog.open && !cleanup().current && card(uncertain).card_number === "5",
    "Identity decision did not return to cleanup results");
  click("#cleanup-note", "Undo");
  await until(() => !cleanupState.busy && cleanup().current?.card_id === uncertain && versions() === original,
    "Undo did not restore the identity, previous price and place in cleanup");
  await step("Revisit 1 skipped", () => cleanup().current.card_id === pair && !cleanup().skipped);
  await step("Skip for now", () => cleanup().remaining === 1);
  await step("Skip for now", () => !cleanup().remaining && cleanup().skipped === 2);
  await step("Finish cleanup", () => !cleanupDialog.open && !cleanup().active);
  check(versions() === original && cleanup().total === 2, "Cleanup changed skipped cards");

  // Hold decoding even with a warm cache. Neither a shortcut nor the editor may
  // approve a disputed pair until both current photos have actually decoded.
  const decode = HTMLImageElement.prototype.decode, request = window.fetch;
  const approvals = [];
  let release;
  const pendingFaces = new Promise(resolve => { release = resolve; });
  try {
    HTMLImageElement.prototype.decode = async function() {
      await decode.call(this);
      if (this.closest(".identity-photos")) await pendingFaces;
    };
    window.fetch = (url, options) => {
      if (url !== "/api/identities/decide") return request(url, options);
      approvals.push(JSON.parse(options.body));
      return Promise.resolve(new Response(JSON.stringify({error:"Test only"}), {status:409}));
    };
    await openIdentities("active", pair);
    const agreed = identityDialog.querySelector(".identity-pair input");
    const faces = [...identityDialog.querySelectorAll(".identity-face img")];
    check(idReview.data?.card_id === pair && agreed && faces.length === 2, "Missing disputed identity");
    await Promise.all(faces.map(image => decode.call(image)));
    const press = () => identityDialog.dispatchEvent(new KeyboardEvent("keydown",{key:"1",bubbles:true}));
    agreed.click();
    press();
    await identityDecision("confirm",card(pair));
    check(agreed.disabled && !agreed.checked && !approvals.length, "Approved undecoded faces");
    release();
    await until(() => !agreed.disabled, "Decoded identity never became reviewable");
    agreed.click();
    check(agreed.checked, "Physical pair check stayed unavailable");
    const replacement = faces[1].cloneNode();
    faces[1].replaceWith(replacement);
    press();
    await identityDecision("confirm",card(pair));
    check(!approvals.length && agreed.disabled && !agreed.checked, "Approved a replacement image");
    await showIdentity(pair);
    const current = identityDialog.querySelector(".identity-pair input");
    await until(() => current && !current.disabled, "Could not recheck the current pair");
    current.click();
    await identityDecision("confirm",card(pair));
    check(approvals.length === 1 && approvals[0].checked_pair === true && approvals[0].card_id === pair &&
      current.disabled && !current.checked, "Missing identity approval or stale approval after a conflict");
  } finally {
    release();
    HTMLImageElement.prototype.decode = decode;
    window.fetch = request;
    if (identityDialog.open) $("identity-close").click();
  }

  showTab("cards");
  openDetail("demo-0001", ["demo-0001"]);
  click("#review-summary", "Why?");
  check($("grade-details").open && document.querySelectorAll("#grade-review .grade-factor").length === 2 &&
    [...document.querySelectorAll("#grade-review .grade-cap")].every(el => el.textContent === "Paused"),
    "Missing grade evidence or an unverified limit on an unmeasured scan");
  $("close").click();
  openDetail(pair, [pair]);
  click("#review-summary", "Why?");
  check($("grade-details").open && $("ai-panel").hidden, "A flagged pair invited grading");
  check(current().grade_review.action === "verify" && current().grade_review.ai_paused === true &&
    current().grade_review.explanation.factors.length === 0 && !$("grade-review").querySelector(".grade-factor") &&
    !$("grade-review").querySelector(".grade-binding") && $("grade-review").innerText.includes("physical card"),
    "An unverified pair suggested a grade or omitted the physical comparison");
  click("#grade-review", "Check pair");
  await until(() => repairDialog.open && $("repair-body").innerText.includes(pair), "Wrong pair in scan repair");
  $("repair-close").click();
  const broken = h("div", {}, h("img", {src:"data:image/jpeg;base64,AA=="}));
  const approval = h("input",{type:"checkbox"});
  await checkRepairImages(broken, approval, 1);
  check(approval.disabled && broken.textContent.includes("could not be displayed"), "An unseen scan could be approved");
  $("close").click();
  check(!selected, "Card detail did not close");

  // The second half of a double-click falls on what came up under the pointer, or on what lay behind it
  const half = (element, detail) => element.dispatchEvent(
    new PointerEvent("click",{detail,pointerType:"mouse",bubbles:true,cancelable:true}));
  const tile = id => document.querySelector('#grid [data-card-id="' + id + '"]');
  half(tile(ids[0]), 1);
  half($("shade"), 2);
  check(selected === ids[0], "A double-click on a card closed it again");
  half($("close"), 1);
  half(tile(ids[1]), 2);
  check(!selected, "A double-click on Close opened the card behind it");
  // A card is held down with the mouse while the library is read again. It has to be there still when it is let go
  const pressed = tile(ids[0]), mouse = type => pressed.dispatchEvent(new PointerEvent(type,{bubbles:true}));
  mouse("pointerdown");
  const reading = refresh();
  await new Promise(resolve => setTimeout(resolve, 600));
  check(pressed.isConnected, "A card was replaced while it was being pressed");
  mouse("pointerup");
  half(pressed, 1);
  await reading;
  check(selected === ids[0] && !pressed.isConnected, "A press on a card was lost, or the page stood still after it");
  $("close").click();

  // The button that was pressed is gone after a decision. The shortcuts of the dialog have to go on working
  const press = (container, text) => {
    [...document.querySelectorAll(container + " button")].find(b => b.textContent === text)?.focus();
    click(container, text);
  };
  await openQuick(state.home.loads[0].id);
  click("#quick-dialog","Up to 25");
  await until(() => quick.ready, "Quick Review did not open again");
  const answered = window.fetch;
  window.fetch = () => new Promise((_, lost) => setTimeout(() => lost(new TypeError("No answer")), 300));
  press("#quick-actions","Mark match");
  await until(() => !quick.busy && $("quick-note").innerText.includes("Reload"), "A mark without an answer went unnoticed");
  window.fetch = answered;
  check(quickDialog.contains(document.activeElement), "Quick Review lost the keyboard when there was no answer");
  press("#quick-actions","Mark match");
  await until(() => quick.page === "summary" && !quick.busy, "Could not mark the match again");
  check(quickDialog.contains(document.activeElement), "Quick Review lost the keyboard after a decision");
  press("#quick-actions","Back to scans");
  await until(() => quick.ready, "Could not go back to the scans");
  check(quickDialog.contains(document.activeElement), "Quick Review lost the keyboard on the way back");
  click("#quick-body","Clear mark");
  await until(() => !quick.busy && quick.ready && !quickMarked().length, "Could not clear the mark again");
  $("quick-close").click();
  await openIdentities();
  await until(() => idReview.data, "Identify did not open");
  const postponed = idReview.data;
  press("#identity-review","Review later");
  await until(() => !idReview.writing && idReview.data && idReview.data !== postponed &&
    identityQueue().items.some(i => i.card_id === postponed.card_id && i.status === "later"), "Identify did not go on to the next card");
  check(identityDialog.contains(document.activeElement), "Identify lost the keyboard after a decision");
  await new Promise(closed => {
    identityDialog.addEventListener("close",closed,{once:true});
    $("identity-close").click();
  });
  await openIdentities("later",postponed.card_id);
  await until(() => idReview.data?.card_id === postponed.card_id, "The card was not kept for later");
  click("#identity-review","Return to list");
  await until(() => !idReview.writing && !identityQueue().items.some(i => i.status === "later"), "The card did not return");
  $("identity-close").click();
  check(versions() === original, "Marks and cards for later changed the inventory");

  // The strip of the running jobs is drawn anew every second
  const idle = lanes;
  const running = done => {
    const job = {state:"running",cancellable:true,done,total:0,log:[],message:""};
    lanes = {scan:{...job,lane:"scan",number:0,kind:"scan",name:"Scan",step:"scan"},
      work:{...job,lane:"work",number:1,kind:"backup",name:"Backup",step:"",log:["Copied " + done]}};
    renderActivity();
    return [...document.querySelectorAll("#activity .lane button")].filter(b => b.textContent === "Stop");
  };
  for (const lane of [0,1]) {
    const stop = running(1)[lane];
    stop.focus();
    const both = running(2);
    check(document.activeElement === stop && both.length === 2 && both[lane] === stop, "Stop lost the keyboard");
    const said = [...$("activity").children].map(row => row.innerText);
    check(said[0].includes("2 cards") && said[1].includes("Copied 2"), "The strip shows the wrong jobs: " + said.join(" | "));
  }
  lanes = idle;
  renderActivity();

  // A second client writes directly to the server. Only the normal idle poll can update this page.
  const notes = ["Kept in the top drawer", "Signed copy"];
  const edit = i => api("/api/card/" + ids[i], {note:notes[i], _version:card(ids[i]).edit_version});
  await until(() => !polling, "Initial poll did not finish");
  await edit(0);
  await tick();
  check(card(ids[0]).note === notes[0], "The idle client missed an edit");
  clearTimeout(pollTimer); // Hold the next automatic read between the two confirmation clicks.
  $("selecttoggle").click();
  for (const id of ids) document.querySelector('#grid [data-card-id="' + id + '"]').click();
  const deleteButton = () => document.querySelector("#selectbar button.danger");
  const proposed = deleteButton();
  proposed.click();
  check(proposed.textContent.includes("Confirm"), "Delete skipped confirmation");
  await edit(1);
  proposed.click();
  const bothSaved = () => state.cards.length === 6 && ids.every((id, i) => card(id)?.note === notes[i]);
  await until(bothSaved, "Stale confirmation lost a card or a newer edit");
  check($("toast").textContent.includes("changed"), "No edit conflict was shown");

  // A fresh confirmation should succeed and one Undo must recover both cards and all four scans.
  deleteButton().click();
  deleteButton().click();
  await until(() => state.cards.length === 4 && ids.every(id => !card(id)), "Group deletion failed");
  document.querySelector("#toast button").click();
  await until(bothSaved, "Undo failed to recover both cards with their latest notes");
  for (const id of ids) {
    for (const side of ["front_file", "back_file"]) {
      const response = await fetch("/image/" + card(id)[side], {cache:"no-store"});
      check(response.ok, "Missing restored scan for " + id);
      const image = await createImageBitmap(await response.blob());
      image.close();
    }
  }
  // Keep the review scoped to this intake through pause, later, confirmation and Undo.
  showTab("home");
  const home = () => state.home, load = () => home().loads[0];
  check(document.querySelectorAll(".inbox-overview button.primary").length === 1, "Expected a single primary action");
  check(home().inbox.items.length === 3 && !home().inbox.items.some(item => item.kind === "duplicate"),
    "Unverified look-alikes should appear once");
  click(".inbox-overview", "Continue reviewing");
  check($("inbox-body").innerText.includes(pair) && !$("inbox-actions").innerText.includes("Confirm "),
    "A scan conflict bypassed the pair check");
  $("inbox-close").click();
  openInbox("review", "", "identity", uncertain);
  $("inbox-close").click();
  await until(() => !inboxDialog.open && home().inbox.resume_card === uncertain, "Filtered bookmark lost");
  await refresh();
  check(featured().getAttribute("src") === imageUrl(card(uncertain), "front", 480), "Wrong bookmarked scan on Home");
  click(".inbox-overview", "Continue reviewing");
  check(reviewFlow.filter === "identity" && reviewFlow.focus === uncertain, "Resumed outside the paused group");
  $("inbox-close").click();
  await openAdded(load().card_ids);
  check($("inbox-title").textContent === "Import summary", "Wrong import receipt");
  click("#inbox-actions", "Continue reviewing");
  click("#inbox-actions", "Review later");
  await until(() => !reviewFlow.busy && $("inbox-body").innerText.includes(uncertain), "Did not advance");
  $("inbox-close").click();
  await until(() => !inboxDialog.open && home().inbox.resume === load().id, "Review did not pause");
  click(".inbox-overview", "Continue reviewing");
  check(reviewFlow.scope === load().id && $("inbox-body").innerText.includes(uncertain), "Wrong resumed scope");
  click("#inbox-actions", "Review later");
  await until(() => !reviewFlow.busy && [...$("inbox-actions").querySelectorAll("button")]
    .some(b => b.textContent === "Confirm Jules Park" && !b.disabled), "No quick action");
  click("#inbox-actions", "Confirm Jules Park");
  await until(() => !reviewFlow.busy && card("demo-0004").card_number === "4" && load().identified === 4,
    "A confirmed identity did not update this import");
  click("#inbox-note", "Undo");
  await until(() => !reviewFlow.busy && !card("demo-0004").card_code && load().identified === 3, "Undo failed");
  $("inbox-close").click();

  // Give two demo entries the same checklist identity. Undo from the following
  // screen must restore that particular comparison, including the import totals.
  const [id, neighbor] = ids;
  await until(() => !inboxDialog.open, "Review did not close");
  const setup = await api("/api/card/" + neighbor, {_version:card(neighbor).edit_version,
    player:card(id).player,card_number:card(id).card_number});
  await refresh();
  openInbox("review",load().id,"duplicate");
  const comparing = () => !reviewFlow.busy && reviewFlow.focus === neighbor && card(neighbor).same_as === id;
  check(comparing(), "Expected a duplicate in this import");
  const checkBoth = async (host, selector, action, title, conflict = false) => {
    const button = () => [...document.querySelectorAll(action + " button")].find(b => b.textContent === title);
    const loaded = async side => {
      click(host,side);
      const pictures = [...document.querySelectorAll(host + " " + selector)];
      check(pictures.length === 2, "Expected both " + side + " images");
      await Promise.all(pictures.map(image => image.decode()));
      check(pictures.every(image => image.isConnected && image.naturalWidth && image.naturalHeight),
        "Both original faces must finish loading");
    };
    check(button()?.disabled,"Confirmation appeared before checking the two faces");
    await loaded("Front");
    check(button()?.disabled,"Fronts alone enabled a physical confirmation");
    await loaded("Back");
    if (conflict) {
      await until(() => $(host.slice(1)).innerText.includes("Printed details disagree"),
        "Two different designs with the same name were treated as one copy");
      check(button()?.disabled, "A print conflict still permitted linking");
      return;
    }
    await until(() => button() && !button().disabled, "Both faces did not unlock " + title);
  };
  const inboxFaces = () => checkBoth("#inbox-body",".copy-pair img","#inbox-actions","Same card");
  const checkRepeatKey = button => {
    const key = (key,repeat) => button.dispatchEvent(new KeyboardEvent("keydown",
      {bubbles:true,cancelable:true,key,repeat}));
    check(!key("Enter",true) && !key(" ",true) && key("Enter",false) && key("Tab",true),
      "A held key could confirm a physical match, or a normal key was blocked");
  };
  const different = versions(), initialValue = load().value, initialCount = load().added;
  click("#inbox-body","Back");
  check($("inbox-body").querySelector(".change-tabs button:last-child").getAttribute("aria-pressed") === "true",
    "Unable to compare backs");
  openInbox("review",load().id,"duplicate");
  await checkBoth("#inbox-body",".copy-pair img","#inbox-actions","Same card",true);
  click("#inbox-actions","Separate copy");
  await until(() => !reviewFlow.busy && card(neighbor).duplicate === "copy" && !reviewFlow.focus &&
    load().added === initialCount, "A rejected link lost one of the distinct copies");
  click("#inbox-note","Undo");
  await until(() => comparing() && versions() === different && load().value === initialValue,
    "Undo did not restore the conflicting pair");
  inboxDialog.close();
  await api("/api/activity/undo",{id:setup.activity_id});
  await refresh();
  check(!card(neighbor).same_as && card(neighbor).card_number === "2", "Could not restore the different design");

  // Re-import both originals together. Repeated files do not decide a physical match.
  const batch = "repeat";
  const upload = await api("/api/import",{batch,folder:repeatedSample,library_key:state.home.source.key});
  trackJob(upload);
  await until(() => state.cards.length === 7 && !busy("scan"), "The sample replay did not finish");
  const repeat = state.cards.find(c=>c.batch===batch)?.card_id;
  check(repeat && !ids.includes(repeat), "Repeat upload lost its independent position");
  const entry = () => home().loads.find(item=>item.card_ids.includes(repeat));
  await openIdentities("active",repeat);
  await until(() => idReview.data?.card_id === repeat && identityDialog.open, "Repeat missing from Identify cards");
  const replayFaces = [...identityDialog.querySelectorAll(".identity-face img")];
  check(replayFaces.length === 2,"Repeat lost a face");
  await Promise.all(replayFaces.map(img => img.decode()));
  if (idReview.data.check_pair) {
    const agree = identityDialog.querySelector(".identity-pair input");
    check(agree && !agree.checked && !agree.disabled, "Missing physical pair review");
    agree.click();
  }
  await identityDecision("confirm",card(id));
  if (identityDialog.open) $("identity-close").click();
  await refresh();
  openInbox("review",entry().id,"duplicate");
  const reviewing = () => !reviewFlow.busy && reviewFlow.focus === repeat && card(repeat).same_as === id;
  check(reviewing(), "Expected a separate comparison for the repeated faces");
  const prior = versions(), value = entry().value, added = entry().added;
  for (const link of [false,true]) {
    if (link) await inboxFaces();
    click("#inbox-actions", link ? "Same card" : "Separate copy");
    if (link) {
      checkRepeatKey($("inbox-actions").querySelector(".primary"));
      click("#inbox-actions","Confirm rescan");
    }
    await until(() => !reviewFlow.busy && card(repeat).duplicate === (link ? "rescan" : "copy") &&
      !reviewFlow.focus && entry().added === added - Number(link), "Wrong copy decision or receipt");
    if (link) {
      await showPair(card(repeat), null, "back");
      const table = () => $("center-content").querySelector(".scan-readings");
      await until(() => table()?.querySelectorAll("td").length === 8 &&
        !table().innerText.includes("…"), "Missing per-scan corner checks");
      const savedPair = $("center-content").querySelector(".saved-pair").innerText;
      check($("center-tabs").hidden &&
        card(id).measurement_hold === "yes" && card(repeat).measurement_hold === "yes" &&
        savedPair.includes("Previous measurement · Measure again from saved scans") &&
        !savedPair.includes("Saved result") &&
        [...$("center-content").querySelectorAll(".match-art img")].every(img => img.alt.includes("back")) &&
        !table().innerText.includes("Retry"), "Comparison switched face, misplaced saved results or lost a reading");
      table().querySelector("button").click();
      const pair = [...$("center-content").querySelectorAll(".match-art img")];
      check(pair.length === 2 && pair[0].getAttribute("src") === cornerUrl(card(id),"back","tl") &&
        pair[1].getAttribute("src").includes("/back/"), "Corner row selected the wrong regions");
      $("center-close").click();
    }
    click("#inbox-note", "Undo");
    await until(() => reviewing() && versions() === prior && entry().value === value && entry().added === added,
      "Undo did not recover the comparison and value");
  }
  // A third possible original needs an explicit match. Keep the comparison
  // recoverable if the connection drops immediately after the link is saved.
  const third = await api("/api/card/demo-0003", {_version:card("demo-0003").edit_version,
    player:card(id).player,card_number:card(id).card_number});
  await refresh();
  await inboxFaces();
  click("#inbox-actions","Same card");
  click("#inbox-actions","Confirm rescan");
  const held = () => entry().matches === 1 && home().inbox.items.some(i => i.kind === "match" && i.card_id === repeat);
  await until(() => !reviewFlow.busy && held(), "Several originals were linked without review");
  const pending = state.activity.items[0].id;
  openInbox("review",entry().id,"match");
  click("#inbox-actions","Compare scans");
  const picker = $("center-content").querySelector('select[aria-label="Original copy"]');
  check(picker && picker.value === "" && [...picker.options].some(o => o.value === id),
    "A different physical copy was preselected");
  picker.value = id;
  await picker.onchange();
  await checkBoth("#center-content",".match-art img","#center-content","Confirm same copy");
  const accept = [...$("center-content").querySelectorAll("button")].find(b=>b.textContent === "Confirm same copy");
  half(accept,1);
  half(accept,2);
  await new Promise(resolve=>setTimeout(resolve,60));
  check(centerDialog.open && !accept.disabled && accept.textContent === "Confirm rescan", "Double click linked two copies");
  checkRepeatKey(accept);
  check($("center-content").innerText.includes(repeat + " and " + id) && held(), "Pair was not named before linking");
  await loseRefresh(reviewFlow, "/api/rescans/match", () => click("#center-content","Confirm rescan"),
    () => entry().linked === 1 && !entry().matches && card(repeat).same_as === id);
  click("#inbox-note","Undo");
  await until(() => !reviewFlow.busy && held() && reviewFlow.focus === repeat, "Lost the pending comparison");
  inboxDialog.close();
  await api("/api/activity/undo",{id:pending});
  await api("/api/activity/undo",{id:third.activity_id});
  await refresh();
  check(card(repeat).same_as === id && !card(repeat).duplicate && !awaitingMatch(card(repeat)), "The repeat remained linked");
  await confirmCards("/api/cards/delete",freezeCards([repeat]),[repeat]);
  await refresh();
  check(state.cards.length === 6 && !card(repeat) && !card(neighbor).same_as &&
    card(neighbor).card_number === "2" && card("demo-0003").card_number === "3", "Could not restore the demo");

  // Move a real selection, then walk a filtered list. The neighboring scans never change.
  openStorage("card",{cid:id});
  const body = $("storage-body");
  check(body.innerText.includes("Based on the original scan order") && body.innerText.includes("Next card") &&
    body.scrollWidth <= body.clientWidth && body.querySelector(".physical-heading").innerText.includes(id),
    "The original position or next card was lost on mobile");
  const beforeMove = ids.map(id => [card(id).batch,card(id).position,card(id).load_place,card(id).image_revision]);
  const pull = () => home().storage.pulls.find(p => p.card_id === id);
  openStorage("move",{ids});
  for (const [key,value] of Object.entries({box:"Case 2",row:"B",divider:"Rookies",slot:"9"}))
    $("location-" + key).value = value;
  $("location-slot").value = "0";
  click("#storage-actions", "Move selected cards");
  await until(() => !storageFlow.busy && $("storage-note").innerText.includes("positive"), "Missing slot validation");
  check($("location-divider").value === "Rookies" && $("location-box").value === "Case 2", "Move lost the draft");
  $("location-slot").value = "9";
  await api("/api/card/" + neighbor, {_version:card(neighbor).edit_version, note:"Changed during move"});
  click("#storage-actions", "Move selected cards");
  await until(() => !storageFlow.busy && $("storage-note").innerText.includes("changed"), "Stale move was accepted");
  click("#storage-note","Reload");
  await until(() => $("storage-note").innerText.includes("current locations"), "Move did not reopen");
  check($("location-divider").value === "Rookies" && $("location-slot").value === "9" &&
    card(neighbor).note === "Changed during move" && card(id).location.box !== "Case 2", "Stale move lost data");

  await loseRefresh(storageFlow, "/api/storage/move", () => click("#storage-actions", "Move selected cards"),
    () => card(id).location.box === "Case 2");
  check(card(neighbor).location.slot === "10" && ids.every((id,n) =>
    [card(id).batch,card(id).position,card(id).load_place,card(id).image_revision].join() === beforeMove[n].join()),
    "Move disturbed original order");
  storagePage("card",{cid:id});
  check(body.innerText.includes("Next card") && !body.innerText.includes("Based on the original scan order") &&
    body.innerText.includes("Original scan") && body.scrollWidth <= body.clientWidth, "Wrong position after move");
  click("#storage-body","Add to pull list");
  await until(() => !storageFlow.busy && pull()?.kinds.includes("personal"),"Personal pull lost");
  storagePage("pulls",{kind:"personal",container:"box:Case 2"});
  click("#storage-actions","Walk through box");
  check($("storage-body").innerText.includes("Slot 9"),"Walk lost location");
  click("#storage-actions","Pull & review");
  await until(() => !storageFlow.busy && pull()?.state === "pulled" && storageFlow.page === "hand", "Card not pulled");
  check(storageFlow.options.cid === id, "Opened the wrong physical copy");
  click("#storage-body","Compare & repair");
  await until(() => repairDialog.open && $("repair-body").innerText.includes(id),"Repair lost the pulled copy");
  $("repair-close").click();
  click("#storage-body","Inspect for grading");
  await until(() => gradingDialog.open && !grading.busy && grading.id === id,"Inspection lost the pulled copy");
  $("grading-close").click();
  click("#storage-actions","Next card");
  check(storageFlow.page === "walk" && pull().state === "pulled", "Next card lost the outstanding return");
  $("storage-close").click();
  await refresh();
  openStorage("pulls",{kind:"personal"});
  click("#storage-actions","Return cards");
  click("#storage-actions","Mark returned");
  await until(() => !storageFlow.busy && pull()?.state === "returned", "Return lost");
  click("#storage-note","Undo");
  await until(() => !storageFlow.busy && pull()?.state === "pulled", "Return undo failed");
  $("storage-close").click();

  // The current sort must survive a decision and the next visit should
  // start at the first undecided card. Work only on the temporary sample.
  showCards("", "", "", "player");
  const pendingStack = view.filter(c => !c.triage).map(c => c.card_id);
  check(pendingStack.length >= 2, "Expected two cards to review");
  click("#viewmode", "Backs");
  $("review-stack").click();
  check(selected === pendingStack[0] && detailList.join() === pendingStack.join() && detailFace === "back",
    "Stack lost the selected sort, face or triage filter");
  check($("autonext").checked && $("decision-label").textContent === pendingStack.length + " left",
    "A new review did not offer automatic progress");
  click("#triagebar","Evaluate");
  await until(() => selected === pendingStack[1], "Decision did not advance after saving");
  check(card(pendingStack[0]).triage === "evaluate" && detailFace === "back", "Saved decision or face was lost");
  $("close").click();
  $("review-stack").click();
  check(selected === pendingStack[1] && !detailList.includes(pendingStack[0]), "Restart repeated a completed decision");
  $("close").click();
  openDetail(pendingStack[0], pendingStack, "back");
  $("clear-decision").click();
  await until(() => !card(pendingStack[0]).triage && !savingTriage.size, "Could not clear the decision");
  check(selected === pendingStack[0], "Clearing a decision advanced the stack");
  $("close").click();

  // Skip the first card. The last decision must return to it, finish on
  // that card, then let us clear one decision and resume with just one left.
  const [first, last] = pendingStack;
  const decide = async (label, id, expected) => {
    const before = state;
    click("#triagebar", label);
    await until(() => state !== before && !savingTriage.size && card(id).triage === expected,
      "Failed to record " + label);
  };
  openDetail(first, [first, last], "back", true);
  $("next").click();
  check(selected === last && $("next").disabled, "Could not skip to the last card");
  await decide("Pass", last, "pass");
  await until(() => selected === first, "Auto-next stranded a skipped card");
  check($("decision-label").textContent === "1 left" && detailFace === "back", "Lost the remaining count or face");
  await decide("Evaluate", first, "evaluate");
  check(selected === first && !$("finish-review").hidden && $("advance-label").hidden,
    "A complete stack repeated a saved card");
  await decide("Evaluate", first, "");
  $("next").click();
  check(selected === last && !$("next-pending").hidden && $("finish-review").hidden, "Cleared card missing from review");
  $("next-pending").click();
  check(selected === first, "Could not return to a skipped decision manually");
  $("autonext").click();
  $("close").click();
  $("review-stack").click();
  check(!$("autonext").checked, "Review forgot the manual preference");
  $("close").click();
  openDetail(first, [first], "front", true);
  await decide("Pass", first, "pass");
  check(!$("finish-review").hidden && $("advance-label").hidden, "No finish action after the last remaining card");
  $("finish-review").click();
  check(!selected && !pendingReview, "Done left the stack open");
  click("#viewmode", "Fronts");
  showCards("", "", "", "scan");
  return "Stack resume, skipped cards, completion, auto-next, gallery sides, featured scans, Quick Review, inspection, budget, cleanup, recovery, conflicts, scoped review, quick confirmation, copy decisions, matched rescans, storage, pulls, returns and Undo passed";
}
