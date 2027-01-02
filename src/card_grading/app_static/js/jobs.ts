interface JobOptions {
  batch?: string; card_ids?: string[]; lane?: JobLane; number?: number; request_id?: string; redo?: boolean; folder?: string;
  source?: string; year?: string; brand?: string; sport?: string; token?: string; only_missing?: boolean;
}

const busy = (lane: JobLane) => lanes[lane]?.state === "running";
// Older servers can attach handling instructions to a job. Preserve the diagnosis and any saved page counts.
function jobMessage(job: WorkerJob, text = job.message) {
  if (!["scan","calibration"].includes(job.kind)) return text;
  const original = text || "";
  const retry = /^(?:please )?(?:try (?:scanning )?again|(?:press )?scan (?:feeder )?again|retry the scan(?! from files)|reload (?:the )?feeder|re[- ]?feed (?:this card|the cards)|feed the cards again)\b/i;
  const clean = original.replace(/,? and (?:press scan feeder|try) again\.?/gi, ".")
    .replace(/Check the feeder for a jam or double feed and separate the cards\.?/gi, "Possible jam or double feed.")
    .replace(/Check the feeder and separate cards\.?/gi, "")
    .replace(/Scanned pages saved for retry\./gi, "Look for pages in Saved scans. Use those files only.");
  const parts = clean.split(/(?<=[.!?])\s+/), facts = parts.filter(part => !retry.test(part));
  const failure = (job.state === "failed" && text === job.message) || (job.problem && text === job.problem);
  if (!failure && clean === original && parts.length === facts.length) return original;
  const detail = facts.join(" ").trim();
  const stop = "Stop. Check jobs and saved pages. Look for missing or damaged cards. " +
    "Check count and order with saved originals. Do not reload. No automatic retry. Confirm every pass.";
  if (detail.endsWith(stop) || (detail.includes("No automatic retry.") && detail.includes("fresh confirmation")))
    return detail;
  return (detail + " " + stop).trim();
}
const PIPE_STEPS = [["measure", "Measure"], ["read", "Read"], ["price", "Price"], ["grade", "AI grade"]] as const;
const WORK_BUTTONS = ["process", "identify", "identifyall", "assess", "assessall", "aigrade", "aigradeall", "prices",
  "pricesall", "importcsv", "fetchapi", "backup", "remeasureall"] as const;

function waitingNote(): {text: string; tone?: string; action?: string} | null {
  const q = queue;
  if (!q || !q.cards || busy("work")) return null;
  const count = cardsOf(q.cards);
  if (q.state === "waiting") {
    const held = blockedSteps(q);
    const again = q.retry_in == null ? "" : q.retry_in > 90 ? ` Retrying in ${Math.round(q.retry_in / 60)} min.`
      : q.retry_in > 3 ? ` Retrying in ${q.retry_in} s.` : " Retrying…";
    const reason = held.length ? " for the " + held.join(" and ") : "";
    return {tone: "warned", text: `${count} waiting${reason}.${again}`, action: "Try now"};
  }
  const steps = ([["measure", "measurement"], ["read", "identification"], ["grade", "AI grading"]] as const)
    .filter(([step]) => q.waiting?.[step]);
  const detail = steps.length === 1 && steps[0] && q.waiting[steps[0][0]] === q.cards ? " for " + steps[0][1]
    : steps.length ? " · " + steps.map(([step, label]) => (q.waiting[step] || 0).toLocaleString() + " for " + label).join(", ") : "";
  const waiting = count + " waiting" + detail + ".";
  if (q.state === "paused") return {text: waiting};
  if (q.state === "queued") return {tone: "", text: waiting, action: "Run now"};
  return null;
}

function laneRow(lane: JobLane) {
  const job = lanes[lane], running = busy(lane);
  // A deliberately paused queue belongs with its controls in Tools. Keep active jobs and problems visible.
  const note = lane === "work" && queue?.state !== "paused" ? waitingNote() : null;
  // A go that ended by leaving cards unread has said no more than the line of the cards that wait says, and
  // what it said of the reader may no longer be so: that line stands for it
  const stoodFor = !!note && !!job && job.kind === "pipeline" && job.state === "done" && !!job.problem;
  const stamp = job?.request_id ? job.number + " " + job.request_id : job?.number ?? 0;
  const show = !!job && !stoodFor && (running || stamp !== dismissedJobs[lane]);
  if (!show && !note) return null;
  const failed = show && job.state === "failed", warned = show && job.state === "done" && !!job.problem;
  const stopped = show && job.state === "done" && job.step === "stopped";
  const tone = failed ? "failed" : warned || stopped || (!show && note?.tone) ? "warned" : running ? "running" : "quiet";
  const pipeline = show && job.kind === "pipeline";
  const other = feedRecovery && !isFeedReceipt(job, feedRecovery);
  const importLabel = job?.load_id ? "Saved scans" : "Folder import";
  const kicker = lane === "scan" ? (other ? "Other job · " : "") + (job?.kind === "upload" ? "Photo upload" : job?.kind === "import" ? importLabel : "Scanner")
    : !show || pipeline ? "Label & score" : job.name;
  const row = h("div", { className: "lane " + tone },
    running ? h("div", { className: "spinner" }) : h("span", { className: "dot " + (failed ? "crimson" : tone === "warned" ? "amber" : "emerald") }));
  row.dataset.job = lane + " " + (show ? job.number : "");
  // Never keep a focused Stop button from a different read with the same number.
  if (show && lane === "work" && job.request_id) row.dataset.job += " " + job.request_id;
  const body = h("div", { className: "lane-body" }, h("div", { className: "lane-kicker" }, kicker));
  const actions = h("div", { className: "lane-actions" });
  row.append(body, actions);

  if (show) {
    const lost = pollErrors >= 3 ? "Lost the connection to the server — trying again …" : "";
    const text = running ? lost || (lane === "scan" ? `${job.name}: ${stepLine(job)}` : stepLine(job))
      : failed ? "Failed: " + jobMessage(job) : (jobMessage(job) || job.name).replaceAll("; ", " · ");
    const line = h("div", { className: "lane-text" }, text);
    const {quality_review, card_ids, run_id} = job;
    if (quality_review)
      line.append(centerButton("Review scans", () => showLoadCheck(quality_review), "primary"));
    if (job.state === "done" && card_ids?.length) {
      line.append(h("button", {type: "button", className: "small primary", onclick: () => openAdded(card_ids)},
        state.home?.inbox ? "Review import" : card_ids.length === 1 ? "View card" : "View added cards"));
    }
    if (job.state === "done" && run_id)
      line.append(h("button", {type: "button", className: "small", onclick: () => openRun(run_id)}, "Review results"));
    body.append(line);
    if (running && pipeline) {
      // the steps of the go, with the one that it is at
      const at = PIPE_STEPS.findIndex(([step]) => step === job.step);
      body.append(h("div", { className: "psteps" }, ...PIPE_STEPS.map(([step, label], index) =>
        h("span", { className: "pchip" + (index < at ? " done" : index === at ? " now" : "") },
          index < at ? "✓ " : "", label))));
    }
    if (warned) body.append(h("div", { className: "lane-sub problem" }, jobMessage(job, job.problem)));
    // while the cards are worked through: what a server that does not answer keeps from being done
    if (running && pipeline && queue?.blocked?.length) {
      const held = blockedSteps(queue);
      if (held.length) body.append(h("div", {className: "lane-sub problem"}, "Waiting for the " + held.join(" and ") + "."));
    }
    if (running) {
      const progress = progressOf(job);
      body.append(h("div", { className: "lane-bar" + (progress ? "" : " unknown") },
        h("i", { style: progress ? `width:${Math.min(100, 100 * progress[0] / Math.max(1, progress[1]))}%` : "" })));
      if (job.cancellable && !job.quality_review) {
        const library = identityKey();
        const onclick = lane === "work" && job.kind === "identities"
          ? () => stopIdentityRead(job, library, false)
          : () => run("/api/cancel", {lane, number:job.number, request_id:job.request_id});
        actions.append(h("button", { className: "small", type: "button", onclick }, "Stop"));
      }
    } else {
      actions.append(h("button", { className: "small ghost close", type: "button", title: "Dismiss", ariaLabel: "Dismiss",
        onclick: () => { dismissedJobs[lane] = stamp; renderActivity(true); } }, "\u00d7"));
    }
    // (what a job did is of use when it went wrong: what it is doing, and what came of it, is said above)
    if (failed || warned) {
      if (failed && openedFailed[lane] !== stamp) { openedFailed[lane] = stamp; openLogs[lane] = true; }
      const details = h("details", { className: "more", open: openLogs[lane] },
        h("summary", {}, "What it did"), h("pre", {}, job.log.slice(-40).map(line => jobMessage(job, line)).join("\n")));
      details.addEventListener("toggle", () => { openLogs[lane] = details.open; });
      body.append(details);
    }
  }
  if (note) {
    body.append(h("div", { className: "lane-sub wait" + (note.tone ? " " + note.tone : "") },
      h("span", {}, note.text),
      h("button", { className: "small" + (note.tone ? " primary" : ""), type: "button", disabled: busy("work"),
        onclick: () => run("/api/process", {}) }, note.action)));
  }
  return row;
}

// The strip is only drawn anew when what it shows has changed: an open log stays open, a selection stays
function renderActivity(force?: boolean) {
  const shown = JSON.stringify([lanes, queue, dismissedJobs, pollErrors >= 3, feedRecovery?.request_id]);
  if (!force && shown === activityShown) return;
  // (a running job moves on every second, also while its Stop is being pressed)
  if (!force && held) return unlessHeld(renderActivity);
  activityShown = shown;
  const strip = $("activity"), rows = (["scan", "work"] as const).map(laneRow).filter(row => !!row);
  const kept = strip.matches(":focus-within") === true && document.activeElement?.closest(".lane");
  const row = kept && rows.find(other => other.dataset.job === kept.dataset.job);
  // A button that has the keyboard, as Stop may, keeps it: the rest of the strip is renewed around it
  const body = row && row.querySelector(".lane-body");
  if (kept && row && body && row.children[0] && kept.children[0] && kept.children[1] &&
      kept.lastChild?.contains(document.activeElement) && kept.lastChild.textContent === row.lastChild?.textContent) {
    kept.className = row.className;
    kept.replaceChild(row.children[0], kept.children[0]);
    kept.replaceChild(body, kept.children[1]);
    for (const other of [...strip.children]) if (other !== kept) other.remove();
    strip.prepend(...rows.slice(0, rows.indexOf(row)));
    strip.append(...rows.slice(rows.indexOf(row) + 1));
  } else strip.replaceChildren(...rows);
}

// which buttons can be pressed: the scanner's while no stack is coming in, the tools' while no tool is at work
function gate() {
  const workBusy = busy("work") || disconnected();
  gateCalibration();
  gateIntake();
  for (const id of WORK_BUTTONS) $(id).disabled = workBusy;
  for (const id of ["auto", "auto2", "notify"] as const) $(id).disabled = disconnected();
  renderPipeline();
}

// Take in what the server says of its jobs and of the cards that wait. Returns whether the cards have to
// be fetched anew: a job has ended or begun, or another number of cards waits
let workLibrary: string | null = null;
function adopt(jobs: JobReport) {
  if (!validEnvelope(jobs)) {
    cancelFeedReview(changedPass);
    interruptFeed();
    if (feedRecovery) feedRecovery.evidence = null;
    renderFeedRecovery();
    throw new Error("Could not confirm the scanner job.");
  }
  const mark = () => JSON.stringify([scanStamp(lanes.scan),
    lanes.work && [lanes.work.number, lanes.work.request_id, lanes.work.state], queue && queue.waiting]);
  const before = mark(), library = identityKey();
  const prior = workLibrary === library ? lanes.work : null;
  lanes = { scan: jobs.scan || null, work: jobs.work || null };
  workLibrary = lanes.work ? library : null;
  // A read can appear after an idle refresh or be started in another tab.
  // Require updated cards on its terminal poll or replacement without claiming the receipt.
  const work = lanes.work, shown = state.jobs?.work;
  const terminalRead = work?.kind === "identities" && work.state !== "running" &&
    (!sameWorkJob(work, prior) || prior?.state !== work.state) &&
    (!sameWorkJob(work, shown) || shown?.state !== work.state);
  const replacedRead =
    (prior?.kind === "identities" && prior.state === "running" && !sameWorkJob(work, prior)) ||
    (shown?.kind === "identities" && shown.state === "running" && !sameWorkJob(work, shown));
  if (terminalRead || replacedRead) waitForLocalCards();
  // Never cover Stop with a stale approval if another client started a pass.
  if (feedReview && (JSON.stringify(scanStamp(lanes.scan)) !== JSON.stringify(feedReview.pass.last) ||
      jobs.revision !== feedReview.pass.revision || jobs.feeder_revision !== feedReview.pass.feederRevision))
    cancelFeedReview(changedPass);
  queue = jobs.queue || queue;
  observeFeed(lanes.scan);
  if (feedRecovery?.evidence && (jobs.revision !== state.jobs?.revision ||
      jobs.feeder_revision !== state.jobs?.feeder_revision)) feedRecovery.evidence = null;
  finishPhotos(lanes.scan);
  finishPreparedScan(lanes.scan);
  reviewProgress(lanes.work);
  const readNotice = observeUnknownMacRead(lanes.work);
  workspaceProgress();
  readNotice?.();
  watchLoadCheck(lanes.scan);
  renderActivity();
  gate();
  // Compare against the snapshot that was actually displayed. A failed read must
  // never acknowledge another device's edit just because a poll saw its revision.
  const changed = jobs.revision && (jobs.revision !== state.jobs?.revision ||
    jobs.feeder_revision !== state.jobs?.feeder_revision);
  return mark() !== before || (changed && !busy("scan") && !busy("work"));
}
function renderConnection() {
  if (disconnected() && feedWatch && !feedPosting) interruptFeed();
  if (disconnected() && (scannersLoaded || $("refreshscanners").disabled)) {
    cancelFeedReview();
    resetScanners();
    updateScanMode();
  }
  $("connection-notice").hidden = !disconnected() && !opening;
  $("connection-notice").classList.toggle("initial", awaitingState);
  $("connection-notice").classList.toggle("opening", opening);
  $("open-new-library").hidden = !libraryChanged;
  $("reconnect").hidden = opening;
  $("connection-status").textContent = signInPaused ? "Sign in to open your library."
    : opening ? "Opening your library…"
    : macSession && libraryChanged ? macSessionNotice
    : libraryChanged ? "This address now serves a different library. Reconnect to the original library to finish your changes."
    : awaitingState ? "Can’t reach your library. Check that CardAtlas is running. We’ll keep trying."
    : "Connection lost. You’re seeing the last saved library. We’ll keep trying.";
  $("reconnect").textContent = signInPaused ? "Sign in" : "Retry";
  gateIntake();
  refreshCleanup();
  refreshInbox();
  refreshStorage();
  if (disconnected()) workspaceProgress();
}

// A successful jobs poll alone cannot recover the library if the previous state request failed.
const passRunning = (job: WorkerJob | null) => job?.state === "running" && ["scan", "calibration"].includes(job.kind);
let refreshPending = false, polling: object | null = null;
function deferPassRefresh() {
  // A pending snapshot from another action may still show the previous job.
  if (stateRequest > appliedRequest) appliedRequest = ++stateRequest;
  refreshPending = true;
}
async function tick(retry = false) {
  if (polling || signInPaused || (macSession && libraryChanged && !retry)) return;
  const poll = polling = {};
  clearTimeout(pollTimer);
  try {
    const first = awaitingState;
    // A mismatched server will reject this lightweight check. Until the original is back,
    // avoid repeatedly downloading the entire replacement library over a phone connection.
    if (!retry && libraryChanged && hasLibraryWork()) await api("/api/jobs");
    if (polling !== poll) return;
    let read = retry || disconnected() || (refreshPending && !passRunning(lanes.scan));
    if (!read) {
      const session = macSession;
      const jobs: JobReport = await api("/api/jobs");
      await new Promise<void>(unlessHeld);   // (it moves on what is said in the dialogs, next to their buttons)
      if (polling !== poll || session !== macSession) return;
      const wasRunning = passRunning(lanes.scan);
      const changed = adopt(jobs);
      // Progress, Stop and the load decision all come from jobs. Save the full
      // catalogue read for the first terminal poll, even if a work queue changed.
      if (wasRunning || passRunning(lanes.scan)) deferPassRefresh();
      if (!passRunning(lanes.scan))
        read = refreshPending || changed || ((busy("scan") || busy("work")) && ++ticks % 5 === 0);
    }
    if (read) {
      refreshPending = true;
      await refresh(retry);
      if (polling !== poll) return;
      if (first) {
        settle();
        showTab(namedTab() || (photos.length ? "scan" : homeTab()));
      }
    }
    pollErrors = 0;
  } catch {
    if (polling !== poll) return;
    pollErrors++;
    if (disconnected()) { renderConnection(); renderActivity(); gate(); }
  } finally {
    if (polling === poll) {
      polling = null;
      clearTimeout(pollTimer);
      if (!signInPaused) pollTimer = setTimeout(tick, busy("scan") || busy("work") ? 1000 : 5000);
    }
  }
}
$("open-new-library").onclick = () => window.open(location.href, "_blank", "noopener");
$("reconnect").onclick = async () => {
  signInPaused = false;
  $("reconnect").disabled = true;
  try { await tick(true); } finally { $("reconnect").disabled = false; }
};
function trackJob(job: WorkerJob) {
  if (job?.lane === "scan" && passRunning(job)) {
    // A receipt supersedes any idle poll or library response already in flight.
    // Let the next jobs poll start even if the old read has not returned.
    polling = null;
    deferPassRefresh();
  }
  if (job && job.lane) {
    let replaced = false;
    if (job.lane === "work") {
      const library = identityKey();
      const prior = workLibrary === library ? lanes.work : null;
      replaced = prior?.kind === "identities" && prior.state === "running" && !sameWorkJob(job, prior);
      workLibrary = library;
    }
    lanes[job.lane] = job;
    if (replaced) {
      waitForLocalCards();
      workspaceProgress();
    }
  }
  renderActivity();
  gate();
  clearTimeout(pollTimer);
  // A small import can finish before the POST returns, leaving no state change for tick to observe.
  if (job?.state === "done") refresh().catch(() => { refreshPending = true; });
  pollTimer = setTimeout(tick, 500);
}
async function run(path: string, options: JobOptions) {
  try {
    const stopping = path === "/api/cancel" && options?.lane === "work";
    const shown = lanes.work;
    if (stopping && (!busy("work") || !shown || shown.number !== options.number || shown.request_id !== options.request_id))
      return false;
    const receipt: WorkerJob = await api(path, options);
    if (stopping) {
      // A poll can publish newer progress, finish this run or replace it while
      // Stop is pending. Acknowledging Stop must never undo that update.
      if (lanes.work !== shown || !busy("work")) return true;
      if (!sameWorkJob(shown, receipt)) throw new Error("Couldn’t confirm Stop. Check Jobs.");
    }
    trackJob(receipt);
    return true;
  } catch (error) {
    toast(errorMessage(error));
    return false;
  }
}
// A second click must confirm the same box in the same library, even after a background refresh.
function confirmed(button: HTMLButtonElement, action: (batch: string) => void) {
  const label = button.textContent;
  let pending: string | undefined, timer: number | undefined;
  const reset = () => {
    clearTimeout(timer);
    pending = undefined;
    button.textContent = label;
  };
  $("tbatch").addEventListener("change", reset);
  button.onclick = () => {
    const batch = $("tbatch").value;
    const scope = JSON.stringify([state.home?.source?.key || state.library, batch]);
    if (pending !== scope) {
      reset();
      pending = scope;
      button.textContent = "Confirm for " + (batch || "all boxes");
      timer = setTimeout(reset, 5000);
      return;
    }
    reset();
    return action(batch);
  };
}

// ---- Tools: the steps that every card goes through, and how each stands ----
function renderPipeline() {
  const scope = $("tbatch").value;
  const local = state.mac_reader_only === true;
  for (const id of ["process", "auto-option-tools", "identify", "identifyall", "pstep-grade", "servers", "online-prices"])
    $(id).hidden = local;
  $("price-source").textContent = local ? "CSV file path on this Mac" : "CSV file path on the server, or download URL";
  $("review-on-mac").hidden = !local;
  $("review-on-mac").disabled = disconnected() || state.identity_queue?.local_reader !== true;
  const empty = !state.cards?.length;
  $("pipeline-actions").hidden = $("pipeline-steps").hidden = empty;
  $("tool-add").hidden = !empty;
  if (empty) {
    $("stalenote").hidden = true;
    $("pipeline-status").textContent = local
      ? "Mac reader only. Add cards, then use Identify cards to read eligible pairs and look up local prices."
      : "Add a photo or scan to measure corners and centering. Then come back here to identify, price and grade cards.";
    return;
  }
  const paused = !scope && queue?.state === "paused" && waitingNote();
  $("pipeline-status").textContent = local
    ? "Mac reader only. Review the selected box in Identify cards before starting a read. External models and price downloads are off."
    : paused ? paused.text : "Run pending steps in the background or choose one below.";
  const stale = scope ? state.stale_by_batch?.[scope] : state.stale_measurements;
  $("stalenote").hidden = !stale;
  $("staletext").textContent = stale ? cardsOf(stale) + (stale === 1 ? " has" : " have") + " older measurements." : "";
  const cards = (state.cards || []).filter(card => !scope || card.batch === scope);
  const kept = cards.filter(card => !isRescan(card));
  const count = (number: number) => number.toLocaleString();
  const fronts = cards.filter(card => card.front_file && !card.protection);
  const eligible = kept.filter(canBatchAIGrade);
  const waits = {
    measure: fronts.filter(card => !card.corners_seen).length,
    read: cards.filter(isUnread).length,
    grade: eligible.filter(card => !card.ai_grade).length
  };
  const busyNow = busy("work") || disconnected();
  $("aigrade").disabled = busyNow || !eligible.some(needsAIGrade);
  $("aigradeall").disabled = busyNow || !eligible.length;
  const known = kept.filter(card => card.year && card.brand && card.card_number).length;
  const priced = kept.filter(hasPrices).length;
  const done = {
    measure: `${count(fronts.length - waits.measure)} measured`,
    read: `${count(cards.length - waits.read)} read`,
    price: known ? `${count(priced)} of ${count(known)} identified cards have prices` : "No identified cards yet",
    grade: `${count(kept.filter(hasAIGrade).length)} graded`
  };
  const reader = state.reader || {}, graderNow = state.grader || {};
  const servers: Partial<Record<typeof PIPE_STEPS[number][0], [string, string] | null>> = {
    read: local || reader.reachable == null ? null : reader.reachable ? ["emerald", "card reader ready"] : ["crimson", "card reader offline"],
    grade: graderNow.reachable == null ? null : graderNow.reachable ? ["emerald", "AI grader ready"] : ["crimson", "AI grader offline"]
  };
  const job = busy("work") ? lanes.work : null;
  for (const [step] of PIPE_STEPS) {
    const now = !!job && job.step === step;
    $("pstep-" + step).className = "pstep" + (now ? " now" : "");
    const parts = [h("span", { className: "pdone" }, done[step])];
    if (step !== "price") parts.push(waits[step]
      ? h("span", { className: "pill warn" }, h("b", {}, count(waits[step])), " waiting")
      : h("span", { className: "pill good" }, "none waiting"));
    if (servers[step]) parts.push(h("span", { className: "pserver" }, h("span", { className: "dot " + servers[step][0] }), servers[step][1]));
    const stat = [h("div", { className: "pline" }, ...parts)];
    if (now) {
      const progress = progressOf(job);
      stat.push(h("div", { className: "pnow" }, h("div", { className: "spinner" }), stepLine(job)),
        h("div", { className: "lane-bar" + (progress ? "" : " unknown") },
          h("i", { style: progress ? `width:${Math.min(100, 100 * progress[0] / Math.max(1, progress[1]))}%` : "" })));
    }
    $("pstat-" + step).replaceChildren(...stat);
  }
}

// ---- event wiring ----
// Closer look uses both sides at 600 dpi and leaves the usual settings alone.
$("closerscan").onclick = () => {
  if (preparedRescan || !closerAllowed()) return;
  if (!validateBox()) { $("batch").focus(); return; }
  return reviewFeed(() => scannerPass("closer", null));
};
$("refreshscanners").onclick = () => loadScanners(true);
for (const id of ["device", "resolution", "fullarea", "flip", "second", "single"])
  $(id).addEventListener("change", updateScanMode);
$("tool-add").onclick = () => showTab("scan");
$("process").onclick = () => run("/api/process", { batch: $("tbatch").value });
$("review-on-mac").onclick = () => {
  if (state.mac_reader_only === true && state.identity_queue?.local_reader === true && !disconnected())
    return openIdentities("active", "", $("tbatch").value);
};
$("identify").onclick = () => run("/api/identify", { batch: $("tbatch").value });
confirmed($("identifyall"), batch => run("/api/identify", { redo: true, batch }));
$("tbatch").addEventListener("change", renderPipeline);
$("reader-check").onclick = () => checkReader(true);
// the reader's address and model are the library's: saved as they are changed, and the reader is asked at once
for (const [id, name] of [["readerurl", "reader_url"], ["readermodel", "reader_model"]] as const)
  $(id).addEventListener("change", async () => { if (await setting(name, $(id).value.trim())) checkReader(true); });
$("grader-check").onclick = () => checkGrader(true);
$("graderurl").addEventListener("change", async () => { if (await setting("grader_url", $("graderurl").value.trim())) checkGrader(true); });
$("assess").onclick = () => previewMeasurements("waiting", {batch: $("tbatch").value});
$("assessall").onclick = () => previewMeasurements("all", {batch: $("tbatch").value});
function needsAIGrade(card: CardView) {
  return !card.ai_grade || !Object.keys(card.ai_prob_map || {}).length;
}
function gradeBatch(batch: string, redo = false) {
  if (!state.cards.some(card => (!batch || card.batch === batch) && canBatchAIGrade(card) && (redo || needsAIGrade(card)))) return;
  return run("/api/ai_grade", redo ? { batch, redo } : { batch });
}
$("aigrade").onclick = () => gradeBatch($("tbatch").value);
confirmed($("aigradeall"), batch => gradeBatch(batch, true));
$("remeasureall").onclick = () => previewMeasurements("stale", {batch: $("tbatch").value || undefined});
function lookUpPrices(batch: string, redo: boolean) {
  return run(batch ? "/api/prices/box" : "/api/prices", { batch, redo });
}
$("prices").onclick = () => lookUpPrices($("tbatch").value, false);
confirmed($("pricesall"), batch => lookUpPrices(batch, true));
$("importcsv").onclick = () => run("/api/prices/import", { source: $("pricecsv").value, year: $("priceyear").value, brand: $("pricebrand").value, sport: $("pricesport").value });
$("fetchapi").onclick = () => run("/api/prices/api", { token: $("pctoken").value, only_missing: $("pconlymissing").checked, redo: false, batch: $("tbatch").value });
$("backup").onclick = () => { store("backupto", $("backupto").value.trim()); run("/api/backup", { folder: $("backupto").value }); };
for (const [id, name] of [["fee", "fee"], ["mingain", "min_gain"], ["keepvalue", "keep_value"]] as const)
  $(id).addEventListener("change", () => setting(name, Number($(id).value) || 0));
for (const id of ["auto", "notify"] as const) $(id).addEventListener("change", () => setting(id, $(id).checked));
$("auto2").addEventListener("change", () => setting("auto", $("auto2").checked));
$("aside").ontoggle = renderAside;
$("closer").ontoggle = renderCloser;
for (const [button, icon] of Object.entries({
  inbox:"inbox", quick:"quick", grading:"grade", loads:"folder", storage:"library", pulls:"pulls", cleanup:"cleanup",
  identities:"search", center:"scan", repairs:"compare", activity:"history", history:"measure"
})) $("tool-" + button).prepend(collectionIcon(icon));
const tabButtons = Array.from(document.querySelectorAll("#tabs button"));
tabButtons.forEach((button, index) => {
  const name = button.dataset.tab;
  if (!name) return;
  button.id = "tab-" + name;
  button.setAttribute("aria-controls", "view-" + name);
  $("view-" + name).setAttribute("role", "tabpanel");
  $("view-" + name).setAttribute("aria-labelledby", button.id);
  button.onclick = () => showTab(name);
  button.onkeydown = event => {
    const end = tabButtons.length;
    const keys: Record<string, number> = {ArrowLeft: (index + end - 1) % end, ArrowRight: (index + 1) % end, Home: 0, End: end - 1};
    const next = keys[event.key];
    if (next === undefined || event.metaKey || event.ctrlKey || event.altKey) return;
    event.preventDefault();
    tabButtons[next]?.click();
    tabButtons[next]?.focus();
  };
});
$("lightboxclose").onclick = () => $("lightbox").close();
$("lightbox").addEventListener("click", event => { if (event.target === $("lightbox")) $("lightbox").close(); });
$("lb-in").onclick = () => setLightboxZoom(lbZoom + 0.5);
$("lb-out").onclick = () => setLightboxZoom(lbZoom - 0.5);
$("lb-fit").onclick = () => setLightboxZoom(1);
$("lb-guides").onclick = () => setLightboxGuides($("lb-guides").getAttribute("aria-pressed") !== "true");
$("lightboxstage").addEventListener("wheel", event => {
  event.preventDefault();
  setLightboxZoom(lbZoom + (event.deltaY < 0 ? 0.35 : -0.35));
}, { passive: false });
$("lightboxstage").addEventListener("pointerdown", event => {
  if (event.button !== 0) return;
  lbMoved = false;
  if (lbZoom <= 1) return;
  lbDragging = true;
  lbStartX = event.clientX - lbX;
  lbStartY = event.clientY - lbY;
  $("lightboxstage").classList.add("dragging");
  $("lightboxstage").setPointerCapture(event.pointerId);
});
$("lightboxstage").addEventListener("pointermove", event => {
  if (!lbDragging) return;
  lbMoved = true;
  lbX = event.clientX - lbStartX;
  lbY = event.clientY - lbStartY;
  applyLightboxTransform();
});
$("lightboxstage").addEventListener("pointerup", event => {
  if (lbDragging) {
    lbDragging = false;
    $("lightboxstage").classList.remove("dragging");
    try { $("lightboxstage").releasePointerCapture(event.pointerId); } catch {}
  }
  if (!lbMoved) setLightboxZoom(lbZoom > 1 ? 1 : 2.5);
});
$("remeasure").onclick = remeasureCard;

for (const btn of document.querySelectorAll("#viewmode button"))
  btn.onclick = () => { if (btn.dataset.mode) setDisplayMode(btn.dataset.mode); };
$("selecttoggle").onclick = () => toggleSelectMode();
$("filter-toggle").onclick = () => {
  const open = $("filter-toggle").getAttribute("aria-expanded") !== "true";
  $("filter-toggle").setAttribute("aria-expanded", String(open));
};
$("autonext").addEventListener("change", () => {
  autoNext = $("autonext").checked;
  store("autonext", autoNext ? "1" : "0");
});

$("search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { shown = PAGE; renderGrid(); }, 140);
});
for (const id of ["fbatch", "filter", "sort"]) $(id).addEventListener("input", () => { shown = PAGE; renderGrid(); });
$("more").onclick = () => { shown += PAGE; renderGrid(); };
$("close").onclick = $("shade").onclick = closeDetail;
$("prev").onclick = () => step(-1);
$("next").onclick = () => step(1);
for (const input of document.querySelectorAll("#detail [data-field]"))
  input.addEventListener("change", () => saveInput(input));

document.addEventListener("keydown", event => {
  if ($("boundary-workbench").open || $("sign-in").open || document.querySelector(".review-dialog[open], .collection-dialog[open]")) return;
  if ($("lightbox").open) {
    if (event.key === "+" || event.key === "=") { event.preventDefault(); setLightboxZoom(lbZoom + 0.5); }
    else if (event.key === "-") { event.preventDefault(); setLightboxZoom(lbZoom - 0.5); }
    else if (event.key === "0") { event.preventDefault(); setLightboxZoom(1); }
    return;
  }
  if ($("missing").open) return;
  if (!selected || event.isComposing || event.metaKey || event.ctrlKey || event.altKey) return;
  const active = document.activeElement;
  const typing = isFormField(active);
  if (event.key === "Escape") typing ? active.blur() : closeDetail();
  // (a box that was ticked with the mouse keeps the keyboard, but nothing is typed in it)
  else if (typing && active.type !== "checkbox") return;
  else if (event.key === "ArrowLeft" || event.key === "k") step(-1);
  else if (event.key === "ArrowRight" || event.key === "j") step(1);
  // Navigation may repeat. A held key must not record a decision on the
  // next card when Auto-next moves focus after a successful save.
  else if (event.repeat) return;
  else if (/^[0-9]$/.test(event.key)) {
    const card = current();
    if (!card) return;
    if (card.grade_review?.action === "verify") return toast("Check the scan pair before setting a grade.");
    save({ own_grade: event.key === "0" ? "10" : event.key });
  } else if (event.key === "s" || event.key === "e" || event.key === "p") {
    const map = { s: "submit", e: "evaluate", p: "pass" };
    const card = current();
    // A key that is held down must not decide on the cards that Auto-next brings up
    if (!card || event.repeat) return;
    const nextVal = card.triage === map[event.key] ? "" : map[event.key];
    setTriage(card.card_id, nextVal, true);
  } else if (event.key === "c") {
    setStageMode(stageMode === "centering" ? "card" : "centering");
  } else if (event.key === "b") {
    setStageMode(stageMode === "boundary" ? "card" : "boundary");
  } else if (event.key === "f") {
    const card = current();
    if (card && card.front_file && card.back_file) setLoupeSide(loupeSide === "front" ? "back" : "front");
  }
});

// The page as it was left: what was typed on it
$("backupto").value = remember("backupto", "");
$("folder").value = remember("folder", "");
let resolution = "";   // (as it was chosen while the library was still being opened)
$("resolution").addEventListener("change", () => { resolution = $("resolution").value; });
function settle() {
  $("resolution").value = resolution || remember("resolution", String(state.defaults.resolution || 300));
  updateScanMode();
}
// (a tab can be named in the address: /#tools), else the tab of last time
const namedTab = () => TABS.includes(location.hash.slice(1)) ? location.hash.slice(1) : remember("tab", "");
// where a page starts that names no tab: Home once there are cards
const homeTab = () => (state.cards || []).length ? "home" : "scan";

setTimeout(() => {
  if (appliedRequest || awaitingState) return;
  opening = true;
  renderConnection();
}, 400);
refresh().then(() => {
  settle();
  showTab(namedTab() || homeTab());
  pollTimer = setTimeout(tick, 1000);
}).catch(() => {
  opening = false;
  awaitingState = true;
  renderConnection();
  settle();
  gate();
  showTab(namedTab() || "scan", false);
  if (!signInPaused) pollTimer = setTimeout(tick, 5000);
});
window.addEventListener("hashchange", () => {
  if (selected) closeDetail();
  if (TABS.includes(location.hash.slice(1))) showTab(location.hash.slice(1));
});
window.addEventListener("beforeunload", event => {
  activeField()?.blur();
  if (photos.length || cardEdits.size || protectedRetries.size) {
    event.preventDefault();
    event.returnValue = true;
  }
});
