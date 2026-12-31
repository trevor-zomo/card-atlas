interface PilotFace {page: number; image: HTMLImageElement; rotation: number}
interface PilotChoice {
  position: number; status: string; pages: PilotFace[]; front?: PilotFace; found?: boolean; matched?: boolean;
}

const currentPilot = (check: PositionCheck) => check === positionCheck && currentPositionCheck(check);
const outsideCatalogue = (count: number) => cardsOf(count) + " will stay outside the catalogue.";
// A dialog can be attached by openPilotComparison after its images have decoded.
function discardPilotDialog(check: PositionCheck) {
  check.dialog?.remove();
  check.dialog = null;
}
async function comparePilot(check: PositionCheck) {
  if (secondClick || !currentPilot(check) || check.pending || check.dialog || check.error) return;
  const statuses = comparablePositions(check);
  if (!statuses) return;
  const {report} = check, key = pilotLoadKey(check.item);
  if (pilotAdditions.get(key)?.published) return;
  check.pending = "compare";
  renderFailedScans();
  try {
    const data = await savedLoadAction("compare", {name:report.name, load_id:report.load_id});
    if (!currentPilot(check)) return;
    if (!matchesComparison(data, report, statuses)) throw new Error();
    if (data.published) {
      const note = cardsOf(data.complete_positions) + " already added (" + data.card_ids.join(", ") + "). " +
        outsideCatalogue(statuses.length - data.complete_positions) + " Keep the remaining files for review.";
      pilotAdditions.set(key, {published:true, note});
      return;
    }
    if (pilotAdditions.has(key)) {
      check.error = "No addition confirmed yet. Check jobs and Saved scans. Don’t submit this load again.";
      return;
    }
    // Decode every preview before enabling a single decision. Use these
    // same image elements for comparison in the original transport axes.
    const choices = await Promise.all(data.positions.map(async ({position, status, pages}) => ({
      position, status, pages:await Promise.all(pages.map(async ({page, preview}) => {
        const image = h("img", {alt:"Page " + page, src:preview});
        await image.decode();
        if (!image.naturalWidth || !image.naturalHeight) throw new Error();
        return {page, image, rotation:0};
      }))
    })));
    if (currentPilot(check)) openPilotComparison(check, data.source_revision, choices);
  } catch {
    discardPilotDialog(check);
    check.error = "Couldn’t verify this load and its images. Keep the cards in order. Check the library and saved files.";
  } finally {
    check.pending = false;
    if (check === positionCheck) renderFailedScans();
  }
}

function pilotDecision(choice: PilotChoice) {
  const {position, status, pages, front} = choice;
  if (!choice.found) return;
  const entry = {position, status, reconciled:true, loose_card:true, no_prior_association:true};
  if (status !== "pair") return entry;
  if (!choice.matched || !front || !pages.includes(front) || !pages.every(p => [0,90,180,270].includes(p.rotation))) return;
  const back = pages.find(p => p !== front);
  if (!back) return;
  return {...entry, identity_matches:true, front_page:front.page, front_rotation:front.rotation, back_rotation:back.rotation};
}

function openPilotComparison(check: PositionCheck, revision: string, choices: PilotChoice[]) {
  const title = h("h2", {id:"pilot-compare-title", tabIndex:-1});
  const content = h("div", {className:"collection-scroll"});
  const footer = h("footer");
  const dialog = check.dialog = h("dialog", {className:"collection-dialog pilot-comparison"},
    h("header", {}, title, centerButton("Stop", () => dialog.close())), content, footer);
  dialog.setAttribute("aria-labelledby", title.id);
  dialog.onclose = () => {
    if (choices.some(c => c.pages.some(p => p.image.src === $("lightboximg").src))) {
      if ($("lightbox").open) $("lightbox").close();
      $("lightboximg").removeAttribute("src");
    }
    dialog.remove();
    if (check === positionCheck && check.dialog === dialog) clearPositionCheck();
  };
  document.body.append(dialog);

  // Each step owns its handlers. A delayed click on a previous position
  // cannot confirm a different card or submit after Back or Stop.
  let step = 0;
  function show(index: number) {
    const serial = ++step, choice = choices[index];
    const here = () => serial === step && currentPilot(check) && check.dialog === dialog && dialog.open &&
      !$("lightbox").open && !check.pending && !secondClick;
    const previous = centerButton("Previous", () => { if (here() && index) show(index - 1); });
    previous.disabled = !index;
    footer.replaceChildren(previous);
    content.replaceChildren(centerText([check.item.batch && "Box " + check.item.batch, check.item.name].filter(Boolean).join(" · ")));
    if (choice) {
      const {position, status, pages} = choice;
      title.replaceChildren("Position " + position + " of " + choices.length);
      const next = centerButton(position < choices.length ? "Next position" : "Review choices", () => {
        if (here() && pilotDecision(choice)) show(index + 1);
      }, "primary");
      footer.append(next);
      const found = h("input", {type:"checkbox", autocomplete:"off", checked:!!choice.found});
      const matched = h("input", {type:"checkbox", autocomplete:"off", checked:!!choice.matched});
      const update = () => {
        matched.checked = !!choice.matched;
        matched.disabled = !choice.front;
        next.disabled = !pilotDecision(choice);
      };
      found.onchange = () => { if (here()) { choice.found = found.checked; update(); } };
      matched.onchange = () => { if (here() && choice.front) { choice.matched = matched.checked; update(); } };
      if (status === "pair") {
        content.append(h("p", {}, "Choose the front and turn both sides upright. Tap an image to enlarge it."),
          pilotFaces(choice, here, update));
      } else {
        content.append(h("div", {className:"change-group"},
          h("strong", {}, status === "partial" ? "Incomplete pair" : "No images saved"),
          h("div", {}, "Keep this card outside the catalogue. Leave its position in the stack unchanged.")));
      }
      content.append(h("label", {className:"verify-repair"}, found,
        "I have the flat, loose card for position " + position + ". It’s never been added to the catalogue."));
      if (status === "pair") content.append(h("label", {className:"verify-repair"}, matched,
        "Both images match this card. The front is correct and both sides are upright."));
      content.append(centerText("Keep the original order. Stop if unsure. Don’t feed these cards again."));
      update();
    } else {
      const count = check.report.verified_prefix;
      title.replaceChildren("Review addition");
      content.append(h("h3", {}, cardsOf(count) + " to add"), h("p", {}, outsideCatalogue(choices.length - count)),
        h("div", {className:"pilot-summary"}, ...choices.map((c, i) =>
          centerButton("Position " + c.position + " · " + (c.front ? "Front page " + c.front.page :
            c.status === "partial" ? "Incomplete pair" : "No images"), () => { if (here()) show(i); }))),
        centerText("Select a position to check it again. Adding the complete pairs is final. The scanner stays idle."));
      footer.append(centerButton("Add " + cardsOf(count), () => {
        if (here()) return addPilotPairs(check, revision, choices);
      }, "primary"));
    }
    content.scrollTop = 0;
    if (dialog.open) title.focus({preventScroll:true});
  }
  show(0);
  dialog.showModal();
}

function pilotFaces(choice: PilotChoice, here: () => boolean, update: () => void) {
  const render: (() => void)[] = [];
  function changed() {
    choice.matched = false;
    for (const paint of render) paint();
    update();
  }
  const figures = choice.pages.map(side => {
    const {image, page} = side, name = "Page " + page;
    const enlarge = h("button", {type:"button", className:"repair-face", ariaLabel:"Enlarge page " + page,
      onclick:() => { if (here()) openLightbox(image.src, name, "", "", side.rotation); }}, image);
    const caption = h("figcaption");
    const rotate = centerButton("↻ Rotate 90°", () => {
      if (!here()) return;
      side.rotation = (side.rotation + 90) % 360;
      changed();
    });
    rotate.ariaLabel = "Rotate page " + page + " clockwise 90 degrees";
    const front = centerButton("Use as front", () => {
      if (!here() || choice.front === side) return;
      choice.front = side;
      changed();
    });
    front.ariaLabel = "Use page " + page + " as front";
    const paint = () => {
      const selected = choice.front === side;
      image.className = side.rotation % 180 ? "sideways" : "";
      image.style.rotate = side.rotation + "deg";
      caption.replaceChildren(name + " · " + side.rotation + "°");
      front.setAttribute("aria-pressed", String(selected));
      front.replaceChildren(selected ? "Front ✓" : choice.front ? "Back · Swap" : "Use as front");
    };
    render.push(paint);
    paint();
    return h("figure", {}, enlarge, caption, front, rotate);
  });
  return h("div", {className:"repair-pair"}, ...figures);
}

async function addPilotPairs(check: PositionCheck, revision: string, choices: PilotChoice[]) {
  if (!currentPilot(check) || !check.dialog?.open || check.pending) return;
  const key = pilotLoadKey(check.item);
  if (pilotAdditions.has(key)) return;
  const {name, load_id, expected_positions} = check.report;
  const statuses = comparablePositions(check), positions = choices.map(pilotDecision);
  if (!statuses || !pilotRevision(revision) || positions.length !== expected_positions ||
      !positions.every((entry,i) => entry?.position === i + 1 && entry.status === statuses[i])) return;
  const decision = {version:1, load_id, source_revision:revision, expected_positions, reconciled:true, positions};
  const addition = {note:"Sending your choices. Check jobs and Saved scans before moving the stack."};
  pilotAdditions.set(key, addition);
  check.pending = "recover";
  submitting = true;
  const dialog = check.dialog;
  check.dialog = null;
  dialog.close();
  renderFailedScans();
  gate();
  try {
    const job = await savedLoadAction("recover", {name, load_id, decision, add_pairs:true});
    if (!currentPilot(check) || !validScanJob(job) || job.kind !== "import" || job.number <= (lanes.scan?.number || 0) ||
        job.upload_id !== undefined || job.request_id !== undefined || ![undefined,false].includes(job.automatic) ||
        typeof job.name !== "string" || !job.log.every(line => typeof line === "string") ||
        job.load_id !== load_id ||
        (job.library_key !== undefined && job.library_key !== state.home.source.key)) throw new Error();
    addition.note = "Addition submitted. Check jobs and Saved scans. " + outsideCatalogue(expected_positions - check.report.verified_prefix);
    trackJob(job);
    $("activity").scrollIntoView({block:"nearest"});
  } catch {
    addition.note = "Couldn’t confirm this addition. Check jobs and Saved scans. Don’t submit this load again.";
    if (check === positionCheck) toast(addition.note);
  } finally {
    submitting = false;
    if (check === positionCheck) clearPositionCheck(false);
    renderFailedScans();
    gate();
  }
}
