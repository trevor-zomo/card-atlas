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
  return "Cleanup with identity confirmation and Undo, grade explanation, pair check, idle refresh, edit conflict, delete, Undo and four scans passed";
}
