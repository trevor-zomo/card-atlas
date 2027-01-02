// Polling and edits can both fetch the library. An older response must never undo a newer save.
let stateRequest = 0, appliedRequest = 0;
// Only use after the server acknowledged a write. A failed read is safe to retry.
async function refreshAfterSave(message = "Saved") {
  appliedRequest = ++stateRequest;   // (what was asked for before does not show the change yet)
  try { await refresh(); }
  catch {
    refreshPending = true;
    toast(message + ". Refreshing the library…");
  }
}

function hasLibraryWork() {
  return !!(macSession || selected || selectedIds.size || cardEdits.size || preparedRescan || photos.length || protectedImport("folder") ||
    feedReview || feedPosting || feedWatch || sameFeedLibrary(feedRecovery) || protectedRetries.size ||
    document.querySelector("dialog[open]") || document.activeElement?.matches("input, textarea, select"));
}
function holdLibrary() {
  libraryChanged = refreshPending = true;
  if (macSession) {
    // Discard requests already in flight, even if the original server comes back.
    macSession = {...macSession};
    appliedRequest = ++stateRequest;
  }
  cancelFeedReview();
  renderConnection();
  gate();
}

async function refresh(retry = false) {
  if (macSession && libraryChanged && !retry) throw new Error(macSessionNotice);
  const request = ++stateRequest;
  const previousCards = cardBaseline;
  const snapshot: Omit<AtlasState, "cards"> & LibraryResponse = await api("/api/state");
  await new Promise<void>(unlessHeld);
  if (request < appliedRequest) return;
  const key = snapshot?.home?.source?.key, identity = snapshot?.identity_queue;
  const local = snapshot?.mac_reader_only === true;
  if (macSession || local || identity?.mac_reader_only === true) {
    if (!local || identity?.mac_reader_only !== true || identity.local_reader !== true ||
        identity.external_reader !== false || typeof key !== "string" || !key.trim() ||
        typeof snapshot.library !== "string" || !snapshot.library.trim() ||
        (macSession && (key !== macSession.key || snapshot.library !== macSession.library))) {
      holdLibrary();
      throw new Error(macSessionNotice);
    }
  }
  if (!validEnvelope(snapshot) || (snapshot.jobs && !validEnvelope(snapshot.jobs))) {
    cancelFeedReview(changedPass);
    interruptFeed();
    if (feedRecovery) feedRecovery.evidence = null;
    renderFeedRecovery();
    throw new Error("Could not confirm the library and scanner jobs.");
  }
  appliedRequest = request;
  const previous = state.home?.source?.key || state.library;
  const incoming = snapshot.home?.source?.key || snapshot.library;
  // Never relabel a previous library's visible assets with a different library's key.
  if (local && previous && (state.home?.source?.key !== key || state.library !== snapshot.library)) {
    holdLibrary();
    throw new Error("Reload to open a different library in Mac reader only mode.");
  }
  const interrupted = feedRecovery || feedWatch;
  // Never switch an in-progress pass to a different library. A new tab may
  // still open another library for photos and files while the feeder is held.
  if (sameFeedLibrary(interrupted) && (interrupted.library !== incoming || interrupted.root !== snapshot.library)) {
    holdLibrary();
    throw new Error("Return to the original library to check the interrupted pass.");
  }
  if (previous && previous !== incoming) {
    if (hasLibraryWork()) {
      holdLibrary();
      throw new Error("Reconnect to the original library to finish your changes.");
    }
    inspectCache = {};
    activeSet = null;
    pilotMode = feedPreference === "pilot";
  }
  if (previous !== incoming || state.library !== snapshot.library || snapshot.scanner !== true) resetScanners();
  if (local && !macSession) {
    macSession = {key, library:snapshot.library};
    if (previous) pinExistingAssets();
  }
  try {
    cardBaseline = expandCards(snapshot, previousCards);
    if (!snapshot.cards) throw new Error("Library response is missing the card list.");
  } catch (error) {
    cardBaseline = null;
    throw error;
  }
  libraryChanged = false;
  state = {...snapshot, cards:snapshot.cards};
  rememberVisit();
  pollErrors = 0;
  awaitingState = opening = false;
  renderConnection();
  const settings: Partial<AtlasState["settings"]> = state.settings || {};
  for (const [id, name] of [["fee", "fee"], ["mingain", "min_gain"], ["keepvalue", "keep_value"]] as const)
    if (document.activeElement !== $(id) && settings[name] !== undefined) $(id).value = String(settings[name]);
  for (const [id, name] of [["readerurl", "reader_url"], ["readermodel", "reader_model"], ["graderurl", "grader_url"]] as const)
    if (document.activeElement !== $(id) && settings[name] !== undefined) $(id).value = String(settings[name]);
  $("auto").checked = $("auto2").checked = !!settings.auto;
  $("notify").checked = !!settings.notify;
  // (the server shows the notification, and only a Mac can)
  $("notifyrow").hidden = !state.can_notify;
  render();
  renderGrader();
  refreshPending = false;
  // Adopting a superseding job can require its own, newer card list.
  adopt({ ...state.jobs, queue: state.queue });
  if (state.reader && state.reader.reachable === null) checkReader(false);
  if (state.grader && state.grader.reachable === null) checkGrader(false);
}
