const busy = lane => !!lanes[lane] && lanes[lane].state === "running";
const cardsOf = count => `${Number(count).toLocaleString()} ${count === 1 ? "card" : "cards"}`;
const STEP_DOING = { measure: "Measuring", read: "Reading", price: "Looking the prices up", grade: "AI grading",
  crop: "Cropping" };
const PIPE_STEPS = [["measure", "Measure"], ["read", "Read"], ["price", "Price"], ["grade", "AI grade"]];
const WORK_BUTTONS = ["process", "identify", "identifyall", "assess", "assessall", "aigrade", "aigradeall", "prices",
  "pricesall", "importcsv", "fetchapi", "backup", "remeasureall", "remeasureall2"];

// how far a job is: counted by the server, else read off its last line ("12 of 40")
function progressOf(job) {
  if (job.total > 0) return [job.done, job.total];
  const found = (job.log[job.log.length - 1] || "").match(/(\d+) of (\d+)/);
  return found ? [Number(found[1]), Number(found[2])] : null;
}
function stepLine(job) {
  // (how many cards are in the feeder is not known: only how many have come out of it)
  if (job.step === "scan") return job.done ? `${cardsOf(job.done)} through the feeder so far` : "Starting the feeder \u2026";
  if (STEP_DOING[job.step]) return STEP_DOING[job.step] + (job.total > 0 ? ` ${job.done.toLocaleString()} of ${job.total.toLocaleString()}` : " …");
  return (job.log[job.log.length - 1] || "Starting …").split("\n")[0];
}
// what waits, in words: "149 to read, 1,234 to AI grade"
const waitingWords = waiting => [[waiting.measure, "to measure"], [waiting.read, "to read"], [waiting.grade, "to AI grade"]]
  .filter(([count]) => count).map(([count, what]) => `${count.toLocaleString()} ${what}`).join(", ");
// The cards that a model server keeps waiting: "172 cards wait for the card reader and 1,251 for the AI grader;
// neither answers."
function heldUp(q) {
  const server = { read: "the card reader", grade: "the AI grader" };
  const held = q.blocked.filter(entry => q.waiting[entry.step]).map((entry, index) =>
    `${index ? q.waiting[entry.step].toLocaleString() : cardsOf(q.waiting[entry.step]) + (q.waiting[entry.step] === 1 ? " waits" : " wait")} for ${server[entry.step] || entry.step}`);
  return held;
}
// the cards that wait while nothing works on them: why, and the button that starts on them
function waitingNote() {
  const q = queue;
  if (!q || !q.cards || busy("work")) return null;
  if (q.state === "waiting") {
    const held = heldUp(q);
    const again = q.retry_in == null ? "" : q.retry_in > 90 ? ` Asked again in ${Math.round(q.retry_in / 60)} min.`
      : q.retry_in > 3 ? ` Asked again in ${q.retry_in} s.` : " Asking again \u2026";
    return { tone: "warned", text: held.join(" and ") + (held.length > 1 ? "; neither answers." : ", which does not answer.") + again, action: "Try now" };
  }
  const what = `${cardsOf(q.cards)} ${q.cards === 1 ? "waits" : "wait"}: ${waitingWords(q.waiting)}.`;
  if (q.state === "paused") return { tone: "warned", text: `${what} Labelling and scoring automatically is switched off.`, action: "Run now" };
  if (q.state === "queued") return { tone: "", text: what, action: "Run now" };
  return null;
}

function laneRow(lane) {
  const job = lanes[lane], running = busy(lane);
  const note = lane === "work" ? waitingNote() : null;
  // A go that ended by leaving cards unread has said no more than the line of the cards that wait says, and
  // what it said of the reader may no longer be so: that line stands for it
  const stoodFor = !!note && !!job && job.kind === "pipeline" && job.state === "done" && !!job.problem;
  const show = !!job && !stoodFor && (running || job.number !== dismissedJobs[lane]);
  if (!show && !note) return null;
  const failed = show && job.state === "failed", warned = show && job.state === "done" && !!job.problem;
  const tone = failed ? "failed" : warned || (!show && note.tone) ? "warned" : running ? "running" : "quiet";
  const pipeline = show && job.kind === "pipeline";
  const kicker = lane === "scan" ? "Scanner" : !show || pipeline ? "Label & score" : job.name;
  const row = h("div", { className: "lane " + tone },
    running ? h("div", { className: "spinner" }) : h("span", { className: "dot " + (failed ? "crimson" : tone === "warned" ? "amber" : "emerald") }));
  const body = h("div", { className: "lane-body" }, h("div", { className: "lane-kicker" }, kicker));
  const actions = h("div", { className: "lane-actions" });
  row.append(body, actions);

  if (show) {
    const lost = pollErrors >= 3 ? "Lost the connection to the server — trying again …" : "";
    const text = running ? lost || (lane === "scan" ? `${job.name}: ${stepLine(job)}` : stepLine(job))
      : (failed ? "Failed: " : "") + job.message;
    body.append(h("div", { className: "lane-text" }, text));
    if (running && pipeline) {
      // the steps of the go, with the one that it is at
      const at = PIPE_STEPS.findIndex(([step]) => step === job.step);
      body.append(h("div", { className: "psteps" }, ...PIPE_STEPS.map(([step, label], index) =>
        h("span", { className: "pchip" + (index < at ? " done" : index === at ? " now" : "") },
          index < at ? "✓ " : "", label))));
    }
    if (warned) body.append(h("div", { className: "lane-sub problem" }, job.problem));
    // while the cards are worked through: what a server that does not answer keeps from being done
    if (running && pipeline && queue && queue.blocked.length) {
      const held = heldUp(queue);
      if (held.length) body.append(h("div", { className: "lane-sub problem" },
        held.join(" and ") + (held.length > 1 ? "; neither answers." : ", which does not answer.")));
    }
    if (running) {
      const progress = progressOf(job);
      body.append(h("div", { className: "lane-bar" + (progress ? "" : " unknown") },
        h("i", { style: progress ? `width:${Math.min(100, 100 * progress[0] / Math.max(1, progress[1]))}%` : "" })));
      if (job.cancellable) actions.append(h("button", { className: "small", type: "button",
        onclick: () => run("/api/cancel", { lane }) }, "Stop"));
    } else {
      actions.append(h("button", { className: "small ghost close", type: "button", title: "Dismiss", ariaLabel: "Dismiss",
        onclick: () => { dismissedJobs[lane] = job.number; renderActivity(true); } }, "\u00d7"));
    }
    // (what a job did is of use when it went wrong: what it is doing, and what came of it, is said above)
    if (failed || warned) {
      if (failed && openedFailed[lane] !== job.number) { openedFailed[lane] = job.number; openLogs[lane] = true; }
      const details = h("details", { className: "more", open: openLogs[lane] },
        h("summary", {}, "What it did"), h("pre", {}, job.log.slice(-40).join("\n")));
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
function renderActivity(force) {
  const shown = JSON.stringify([lanes, queue, dismissedJobs, pollErrors >= 3]);
  if (!force && shown === activityShown) return;
  activityShown = shown;
  $("activity").replaceChildren(...["scan", "work"].map(laneRow).filter(Boolean));
}

// which buttons can be pressed: the scanner's while no stack is coming in, the tools' while no tool is at work
function gate() {
  const scanBusy = busy("scan"), workBusy = busy("work");
  gateCalibration();
  $("scan").disabled = $("closerscan").disabled = scanBusy || !state.scanner;
  $("import").disabled = scanBusy;
  for (const button of document.querySelectorAll("#failedlist button.primary")) button.disabled = scanBusy;
  for (const id of WORK_BUTTONS) $(id).disabled = workBusy;
  $("scanhint").textContent = scanBusy && lanes.scan.kind === "inspection" ? "Reading scanner settings. Leave the feeder empty."
    : scanBusy && lanes.scan.kind === "calibration" ? "Calibration is using the feeder. Test scans stay outside the catalogue."
    : scanBusy ? "This stack is labelled and scored behind the scenes once it is in: no need to wait for that."
    : workBusy && lanes.work.kind === "pipeline" ? "The last stack is still being labelled and scored. Load the next one and scan: it does not have to wait."
    : "Cards are labelled and scored behind the scenes, so stacks can go through one after the other.";
  renderStale();
  renderPipeline();
}

// Take in what the server says of its jobs and of the cards that wait. Returns whether the cards have to
// be fetched anew: a job has ended or begun, or another number of cards waits
function adopt(jobs) {
  const mark = () => JSON.stringify([lanes.scan && [lanes.scan.number, lanes.scan.state],
    lanes.work && [lanes.work.number, lanes.work.state], queue && queue.waiting]);
  const before = mark();
  lanes = { scan: jobs.scan || null, work: jobs.work || null };
  queue = jobs.queue || queue;
  renderActivity();
  gate();
  return mark() !== before;
}
// Asked every second while something runs, and every few seconds otherwise: the app also starts on the
// cards by itself, and another device may be scanning
async function tick() {
  clearTimeout(pollTimer);
  try {
    const changed = adopt(await api("/api/jobs"));
    pollErrors = 0;
    if (awaitingState || changed || ((busy("scan") || busy("work")) && ++ticks % 5 === 0)) await refresh();
    if (awaitingState) {
      // the first answer, late: what the page could not know when it opened, unless it was chosen meanwhile
      awaitingState = false;
      if (!remember("resolution", "")) { $("resolution").value = String(state.defaults.resolution || 300); updateScanMode(); }
      if (!tabChosen && !remember("tab", "")) showTab(homeTab());
    }
  } catch {
    pollErrors++;
    renderActivity();
  }
  pollTimer = setTimeout(tick, busy("scan") || busy("work") ? 1000 : 5000);
}
async function run(path, options) {
  try {
    const job = await api(path, options);
    if (job && job.lane) lanes[job.lane] = job;
    renderActivity();
    gate();
    clearTimeout(pollTimer);
    pollTimer = setTimeout(tick, 500);
    return true;
  } catch (error) {
    toast(error.message);
    return false;
  }
}
// a button that does a lot (every card of the library again) asks once more before it does
function confirmed(button, action) {
  const label = button.textContent;
  button.onclick = () => {
    if (button.dataset.confirm !== "1") {
      button.dataset.confirm = "1";
      button.textContent = "Press again to confirm";
      setTimeout(() => { button.dataset.confirm = ""; button.textContent = label; }, 4000);
      return;
    }
    button.dataset.confirm = "";
    button.textContent = label;
    action();
  };
}

// ---- Tools: the steps that every card goes through, and how each stands ----
function renderPipeline() {
  const scope = $("tbatch").value;
  const cards = (state.cards || []).filter(card => !scope || card.batch === scope);
  const kept = cards.filter(card => !isRescan(card));
  const count = number => number.toLocaleString();
  const fronts = cards.filter(card => card.front_file);
  const waits = {
    measure: fronts.filter(card => !card.corners_seen).length,
    read: cards.filter(isUnread).length,
    grade: kept.filter(card => card.front_file && !card.ai_grade).length
  };
  const known = kept.filter(card => card.year && card.brand && card.card_number).length;
  const priced = kept.filter(hasPrices).length;
  const done = {
    measure: `${count(fronts.length - waits.measure)} measured`,
    read: `${count(cards.length - waits.read)} read`,
    price: known ? `${count(priced)} of ${count(known)} identified cards have prices` : "No identified cards yet",
    grade: `${count(kept.filter(card => card.ai_grade).length)} graded`
  };
  const reader = state.reader || {}, graderNow = state.grader || {};
  const servers = {
    read: reader.reachable == null ? null : reader.reachable ? ["emerald", "card reader answers"] : ["crimson", "card reader does not answer"],
    grade: graderNow.reachable == null ? null : graderNow.reachable ? ["emerald", "AI grader answers"] : ["crimson", "AI grader does not answer"]
  };
  const job = busy("work") ? lanes.work : null;
  for (const [step] of PIPE_STEPS) {
    const now = !!job && job.step === step;
    $("pstep-" + step).className = "pstep" + (now ? " now" : "");
    const parts = [h("span", { className: "pdone" }, done[step])];
    if (step in waits) parts.push(waits[step]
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
$("scan").onclick = async () => {
  store("batch", $("batch").value.trim());
  store("resolution", $("resolution").value);
  store("device", $("device").value);
  const wasSecond = $("second").checked;
  const started = await run("/api/scan", {
    batch: $("batch").value,
    resolution: Number($("resolution").value),
    device: $("device").value || undefined,
    full_area: $("fullarea").checked,
    flip: $("flip").checked,
    single_sided: $("single").checked,
    second_look: wasSecond
  });
  if (started && wasSecond) { $("second").checked = false; updateScanMode(); }
};
// The cards of the closer-look list, through the feeder once more: at 600 dpi and as a second look, whatever
// the options above say. The resolution that is remembered for scanning stacks is not touched
$("closerscan").onclick = () => run("/api/scan", {
  batch: $("batch").value,
  resolution: 600,
  device: $("device").value || undefined,
  full_area: $("fullarea").checked,
  second_look: true
});
$("import").onclick = async () => {
  store("batch", $("batch").value.trim());
  store("folder", $("folder").value.trim());
  const wasSecond = $("second").checked;
  const started = await run("/api/import", {
    batch: $("batch").value,
    folder: $("folder").value,
    single_sided: $("single").checked,
    second_look: wasSecond
  });
  if (started && wasSecond) { $("second").checked = false; updateScanMode(); }
};
$("refreshscanners").onclick = () => loadScanners(true);
for (const id of ["device", "resolution", "fullarea", "flip", "second", "single"])
  $(id).addEventListener("change", () => { if (id === "device") store("device", $("device").value); updateScanMode(); });
$("process").onclick = () => run("/api/process", { batch: $("tbatch").value });
$("identify").onclick = () => run("/api/identify", { batch: $("tbatch").value });
confirmed($("identifyall"), () => run("/api/identify", { redo: true, batch: $("tbatch").value }));
$("tbatch").addEventListener("change", renderPipeline);
$("readercheck").onclick = $("readercheck2").onclick = () => checkReader(true);
// the reader's address and model are the library's: saved as they are changed, and the reader is asked at once
for (const [id, name] of [["readerurl", "reader_url"], ["readermodel", "reader_model"]])
  $(id).addEventListener("change", async () => { if (await setting(name, $(id).value.trim())) checkReader(true); });
$("gradercheck").onclick = () => checkGrader(true);
$("graderurl").addEventListener("change", async () => { if (await setting("grader_url", $("graderurl").value.trim())) checkGrader(true); });
$("assess").onclick = () => run("/api/assess", { batch: $("tbatch").value });
$("assessall").onclick = () => run("/api/assess", { batch: $("tbatch").value, redo: true });
$("aigrade").onclick = () => run("/api/ai_grade", { batch: $("tbatch").value });
confirmed($("aigradeall"), () => run("/api/ai_grade", { batch: $("tbatch").value, redo: true }));
// every card, of every box: that is what brings the count of the notice to nothing
$("remeasureall").onclick = $("remeasureall2").onclick = () => run("/api/assess", { redo: true });
$("prices").onclick = () => run("/api/prices", {});
confirmed($("pricesall"), () => run("/api/prices", { redo: true }));
$("importcsv").onclick = () => run("/api/prices/import", { source: $("pricecsv").value, year: $("priceyear").value, brand: $("pricebrand").value, sport: $("pricesport").value });
$("fetchapi").onclick = () => run("/api/prices/api", { token: $("pctoken").value, only_missing: $("pconlymissing").checked, redo: false, batch: $("tbatch").value });
$("backup").onclick = () => { store("backupto", $("backupto").value.trim()); run("/api/backup", { folder: $("backupto").value }); };
for (const [id, name] of [["fee", "fee"], ["mingain", "min_gain"], ["keepvalue", "keep_value"]])
  $(id).addEventListener("change", () => setting(name, Number($(id).value) || 0));
for (const id of ["auto", "notify"]) $(id).addEventListener("change", () => setting(id, $(id).checked));
$("auto2").addEventListener("change", () => setting("auto", $("auto2").checked));
$("asidedone").onclick = () => keptApart(state.cards.filter(toSetAside), "yes");
for (const button of document.querySelectorAll("#tabs button")) button.onclick = () => showTab(button.dataset.tab);
$("missingclose").onclick = () => $("missing").close();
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
  btn.onclick = () => setDisplayMode(btn.dataset.mode);
$("selecttoggle").onclick = () => toggleSelectMode();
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
  input.addEventListener("change", () => { const card = current(); if (card && (card[input.dataset.field] || "") !== input.value.trim()) save({ [input.dataset.field]: input.value }); });

document.addEventListener("keydown", event => {
  if ($("boundary-workbench").open) return;
  if ($("lightbox").open) {
    if (event.key === "+" || event.key === "=") { event.preventDefault(); setLightboxZoom(lbZoom + 0.5); }
    else if (event.key === "-") { event.preventDefault(); setLightboxZoom(lbZoom - 0.5); }
    else if (event.key === "0") { event.preventDefault(); setLightboxZoom(1); }
    return;
  }
  if ($("missing").open) return;
  if (!selected || event.metaKey || event.ctrlKey || event.altKey) return;
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
  if (event.key === "Escape") typing ? document.activeElement.blur() : closeDetail();
  else if (typing) return;
  else if (event.key === "ArrowLeft" || event.key === "k") step(-1);
  else if (event.key === "ArrowRight" || event.key === "j") step(1);
  else if (/^[0-9]$/.test(event.key)) save({ own_grade: event.key === "0" ? "10" : event.key });
  else if (event.key === "s" || event.key === "e" || event.key === "p") {
    const map = { s: "submit", e: "evaluate", p: "pass" };
    const card = current();
    if (!card) return;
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
function settle() {
  $("backupto").value = remember("backupto", "");
  $("folder").value = remember("folder", "");
  $("resolution").value = remember("resolution", String(state.defaults.resolution || 300));
  updateScanMode();
}
// (a tab can be named in the address: /#tools), else the tab of last time
const namedTab = () => TABS.includes(location.hash.slice(1)) ? location.hash.slice(1) : remember("tab", "");
// where a page starts that names no tab: Home once there are cards
const homeTab = () => (state.cards || []).length ? "home" : "scan";

refresh().then(() => {
  settle();
  showTab(namedTab() || homeTab());
  pollTimer = setTimeout(tick, 1000);
}).catch(error => {
  // The server did not answer. A tab is shown all the same (every one starts hidden): the page fills in
  // and settles when the server answers again
  toast(error.message);
  awaitingState = true;
  const tab = namedTab();
  tabChosen = !!tab;
  settle();
  showTab(tab || "scan", false);
  pollTimer = setTimeout(tick, 5000);
});
window.addEventListener("hashchange", () => { if (TABS.includes(location.hash.slice(1))) showTab(location.hash.slice(1)); });
