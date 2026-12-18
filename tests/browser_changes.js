// Loaded by scripts/app_screens.py only for a newly made, disposable demo.
// Drive the shipped controls and HTTP server, including the conflict and Undo paths.
async function checkLibraryChanges(expectedLibrary) {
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

  // A pass can be paused and revisited without accepting an identity or changing any scans.
  const cleanup = () => state.home.cleanup;
  const versions = () => state.cards.map(c => [c.card_id, c.edit_version]).sort().join("|");
  const original = versions();
  const click = (container, text) => {
    const button = [...document.querySelectorAll(container + " button")].find(b => b.textContent === text);
    check(button && !button.disabled && button.getClientRects().length, "Missing action " + text);
    button.click();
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

  showTab("cards");
  openDetail(pair, [pair]);
  click("#review-summary", "Why?");
  check($("grade-details").open && $("ai-panel").hidden, "A flagged pair invited grading");
  check(document.querySelectorAll("#grade-review .grade-factor").length === 2, "Missing grade evidence");
  click("#grade-review", "Check pair");
  await until(() => repairDialog.open && $("repair-body").innerText.includes(pair), "Wrong pair in scan repair");
  $("repair-close").click();
  $("close").click();
  check(!selected, "Card detail did not close");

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

  // Move a real selection, then walk a filtered list. The neighboring scans never change.
  const [id, neighbor] = ids;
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

  // A successful write followed by a failed read must not invite a second write.
  const fetchBeforeMove = window.fetch;
  let writes = 0;
  try {
    window.fetch = async (url, ...args) => {
      if (url === "/api/storage/move") ++writes;
      if (url === "/api/state") throw new TypeError("Lost refresh");
      return fetchBeforeMove(url, ...args);
    };
    click("#storage-actions", "Move selected cards");
    await until(() => !storageFlow.busy && $("storage-note").innerText.includes("Saved."), "Write was reported lost");
    check(!document.getElementById("location-slot") && disconnected(), "Saved form was still active");
  } finally { window.fetch = fetchBeforeMove; }
  click("#storage-note","Reload");
  await until(() => !disconnected() && card(id).location.box === "Case 2", "Move failed");
  check(writes === 1 && $("storage-note").innerText.includes("Undo"), "Lost move receipt");
  check(card(neighbor).location.slot === "10" && ids.every((id,n) =>
    [card(id).batch,card(id).position,card(id).load_place,card(id).image_revision].join() === beforeMove[n].join()),
    "Move disturbed original order");
  storagePage("card",{cid:id});
  check($("storage-body").innerText.includes("Next card"), "Missing physical neighbor");
  click("#storage-body","Add to pull list");
  await until(() => !storageFlow.busy && pull()?.kinds.includes("personal"),"Personal pull lost");
  storagePage("pulls",{kind:"personal",container:"box:Case 2"});
  click("#storage-actions","Walk through box");
  check($("storage-body").innerText.includes("Slot 9"),"Walk lost location");
  click("#storage-actions","Mark pulled");
  await until(() => !storageFlow.busy && pull()?.state === "pulled", "Card not pulled");
  $("storage-close").click();
  await refresh();
  openStorage("pulls",{kind:"personal"});
  click("#storage-actions","Return cards");
  click("#storage-actions","Mark returned");
  await until(() => !storageFlow.busy && pull()?.state === "returned", "Return lost");
  click("#storage-note","Undo");
  await until(() => !storageFlow.busy && pull()?.state === "pulled", "Return undo failed");
  $("storage-close").click();
  showTab("cards");
  return "Cleanup, recovery, conflicts, scoped review, quick confirmation, storage, pulls, returns and Undo passed";
}
