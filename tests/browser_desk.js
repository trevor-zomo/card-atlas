// Run on a fresh fictional library at each viewport before the edit tests.
// This exercises the shipped bundle and reads the actual demo images.
async function checkGradingDesk(expectedLibrary) {
  function check(ok, message) {
    if (!ok) throw Error(message);
  }
  async function until(ready, message) {
    for (let i = 0; i < 100 && !ready(); i++) await new Promise(resolve => setTimeout(resolve, 50));
    check(ready(), message);
  }
  const click = (container, text) => {
    const button = [...document.querySelectorAll(container + " button")].find(b => b.textContent === text);
    check(button && !button.disabled && button.getClientRects().length, "Missing action " + text);
    button.click();
  };
  async function checkFindings() {
    $("inspect-tips").click();
    await until(() => activeEvidence?.report, "Could not load the front scan for inspection");
    const session = activeEvidence;
    check(session.side === "front" && session.category === "corners" && !$("scan-layout"),
      "Inspect tips lost the chosen side or kept a second image under the overlay");
    // The demo drawings may have no natural defects. Add two in-memory locations
    // on the decoded image, leaving the server's report and decisions untouched.
    const {width, height} = session.report;
    session.report.findings = [
      {id:"a".repeat(24), title:"Top left", category:"corners", point:[8,8], path:[], limited:true},
      {id:"b".repeat(24), title:"Right edge", category:"edges", point:[width-4,height/2], path:[],
        confidence:"high", detail:"Inspect the right edge.", impact:"Review in hand."}
    ];
    drawFindings(session);
    click("#findings-panel", "All");
    check(session.markers.length === 2, "Missing markers on the full scan");
    click("#findings-panel", "Edges");
    const pin = $("scan-marks").querySelector(".finding-pin"), row = $("findings-panel").querySelector(".finding-row");
    check(session.markers.length === 1 && pin.textContent === "2" && row.querySelector(".marker-number").textContent === "2",
      "Filtering renumbered the edge");
    row.focus();
    check(pin.classList.contains("linked"), "Focused finding did not highlight its pin");
    click("#findings-panel", "Hide marks");
    check(!$("scan-marks").getClientRects().length && row.getClientRects().length, "Could not examine uncovered pixels");
    row.click();
    check($("finding-detail").open && $("finding-context").textContent === "Front · Mark 2 · 1 of 1" &&
      $("finding-crop").getAttribute("aria-label").includes("Right edge"), "Magnifier opened the wrong mark");
    $("finding-close").click();
    click("#findings-panel", "All");
    check($("scan-marks").hidden, "Filtering uncovered hidden marks");
    click("#findings-panel", "Show marks");
    const image = session.image.getBoundingClientRect(), point = session.markers[1].getBoundingClientRect();
    check(point.width && point.right <= image.right + 1 && point.left > image.left + image.width / 2 &&
      Math.abs(point.top + point.height / 2 - image.top - image.height / 2) < 1, "Pin missed the measured edge");
    session.markers[1].click();
    check($("finding-context").textContent === "Front · Mark 2 · 2 of 2", "Pin and list disagree");
    $("finding-close").click();
    $("stage-card").click();
    check(!activeEvidence && !$("scan-marks") && $("findings-panel").hidden, "Marks leaked into the card view");
  }

  check(location.hostname === "127.0.0.1" && state.library === expectedLibrary &&
    view.length === 6 && view[0].card_id === "demo-0001", "Expected a fresh sample library");
  const versions = () => state.cards.map(c => c.edit_version).join("|");
  const before = versions();
  const openFirst = () => document.querySelector("#grid .card").click();
  const checkTools = () => {
    const actions = $("scan-tools").querySelector(".scan-options").getBoundingClientRect();
    const pane = $("inspector").getBoundingClientRect();
    const decision = $("triagebar").getBoundingClientRect();
    const scan = $("sides").getBoundingClientRect();
    check(actions.top >= scan.bottom - 1 && actions.left >= 0 && actions.right <= innerWidth + 1 &&
      decision.top >= pane.bottom - 1 && decision.bottom <= innerHeight, "Scan or decision controls overlap");
    const visible = element => {
      const box = element.getBoundingClientRect();
      if (!box.width || !box.height || box.top < 0 || box.bottom > innerHeight ||
          box.left < 0 || box.right > innerWidth) return false;
      const hit = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
      return element.contains(hit);
    };
    const faces = [...document.querySelectorAll("#sides .scan-wrap")];
    check(faces.length && faces.every(visible), "An image is covered or empty");
    check([...document.querySelectorAll(".scan-options button, #triagebar button")].every(visible),
      "Important controls are offscreen");
  };
  const decoded = async () => {
    await Promise.all([...document.querySelectorAll("#sides img, #loupe-grid img")].map(img => img.decode()));
    await document.fonts.ready;
  };
  click("#viewmode", "Backs");
  openFirst();
  await decoded();
  const body = $("detail").querySelector(".body");
  check(body.scrollWidth <= body.clientWidth + 1, "Grading desk is wider than the viewport");
  const scans = () => [...$("sides").querySelectorAll(".scan-wrap img")];
  check($("loupe-grid").children.length === 4 && !$("review-summary").hidden &&
    $("review-summary").getBoundingClientRect().top < $("triagebar").getBoundingClientRect().top &&
    $("panel-review").getAttribute("aria-pressed") === "true", "Missing review or corner controls");
  check($("stack-position").textContent === "1 of 6" && scans().length === 1 &&
    scans()[0].getAttribute("src") === imageUrl(current(),"back",900), "The selected back should fill the viewer");
  if (innerWidth >= 960) {
    const strip = $("filmstrip");
    check(strip.children.length === 5 && strip.firstChild.getAttribute("aria-current") === "true" &&
      strip.clientWidth, "Expected a bounded filmstrip");
    strip.children[2].click();
    check(selected === view[2].card_id && loupeSide === "back", "Filmstrip jumped out of scan order");
    strip.children[0].click();
  }
  $("scan-layout").click();
  await decoded();
  checkTools();
  const [front, back] = scans();
  check(front.getAttribute("src") === imageUrl(current(),"front",900) &&
    back.getAttribute("src") === imageUrl(current(),"back",900), "Paired view reversed or mixed the scans");
  front.click();
  check($("lightbox").open && $("lightboximg").getAttribute("src") === imageUrl(current(),"front") &&
    loupeSide === "back", "Zooming the front changed the selected back");
  $("lightboxclose").click();
  $("face-front").click();
  $("adjust-scan").click();
  check(!$("scan-adjustments").hidden && $("scan-adjustments").textContent.includes("Rotate front"),
    "Adjust targeted the wrong face");
  document.dispatchEvent(new KeyboardEvent("keydown", {key:"f"}));
  check($("scan-adjustments").hidden && $("face-back").getAttribute("aria-pressed") === "true" &&
    scans()[0] === front && scans()[1] === back && $("loupe-title").textContent === "Back corners",
    "Flipping replaced scans or left the wrong controls active");
  $("loupe-grid").lastElementChild.click();
  check($("lightboximg").getAttribute("src") === cornerUrl(current(),"back","br"), "Zoomed the wrong corner");
  $("lightboxclose").click();
  $("face-front").click();
  await checkFindings();
  check(scans().length === 2, "Leaving findings lost the paired layout");
  $("scan-layout").click();
  await decoded();
  checkTools();
  check(scans().length === 1 && scans()[0].getAttribute("src") === imageUrl(current(),"front",900),
    "One side did not keep the chosen front");

  // A saved limit can come from another scan or the opposite face.
  const c = current();
  const limit = {action:"inspect", explanation:{factors:[{area:"corners", side:"back", binding:true, limit:8}]}};
  // Simulate a stale limit on hold and a separate, current review. The demo
  // drawings have no guaranteed paper evidence. Never lift their saved hold.
  renderCardReview({...c, grade_review:{...c.grade_review, ...limit, ai_paused:true}});
  $("panel-inspect").click();
  check(!$("condition-overview").querySelector('[data-area="corners"] .sets-limit'),
    "A paused grade still shows a binding corner");
  $("condition-overview").querySelector('[data-area="corners"]').click();
  await until(() => activeEvidence?.report, "Did not open the active side during a grade hold");
  check(activeEvidence.side === "front" && activeEvidence.category === "corners" &&
    $("face-front").getAttribute("aria-pressed") === "true", "A stale limit redirected a held inspection");
  $("stage-card").click();
  renderCardReview({card_id:c.card_id, front_file:c.front_file, back_file:c.back_file,
    grade_review:{...limit, ai_paused:false}});
  check($("condition-overview").querySelector('[data-area="corners"] .sets-limit')?.textContent.includes("Back"),
    "A current back limit lost its face");
  $("condition-overview").querySelector('[data-area="corners"]').click();
  await until(() => activeEvidence?.report, "Did not load evidence for the limiting corner");
  check(activeEvidence.side === "back" && activeEvidence.category === "corners" &&
    $("findings-panel").innerText.includes("Back findings") && $("loupe-panel").hidden &&
    $("face-back").getAttribute("aria-pressed") === "true" && scans()[0] === activeEvidence.image,
    "Condition opened the wrong face");
  $("stage-card").click();
  check(scans().length === 1 && scans()[0].getAttribute("src") === imageUrl(current(),"back",900),
    "Inspection lost the one-side layout");
  $("stage-centering").click();
  check(loupeSide === "front" && $("center-svg") && scans().length === 1, "Centering was not on the front");
  $("face-back").click();
  check(loupeSide === "back" && !$("center-svg") && stageMode === "card", "Front centering stayed on the back");
  $("panel-review").click();
  $("outline-scan").click();
  await until(() => $("sides").querySelector(".boundary-guide"), "The outline never reached the scan");
  check($("outline-scan").getAttribute("aria-pressed") === "true" &&
    !$("review-summary").hidden && $("loupe-grid").querySelectorAll(".boundary-guide").length === 4,
    "Outline lost the grade or corner guides");
  $("panel-prices").click();
  check(!$("price-details").hidden && !$("ladder-panel").hidden && $("review-summary").hidden &&
    $("boundary-info").hidden && !$("sides").querySelector(".boundary-guide"), "Prices kept a stale overlay");
  $("owner-panel").open = true;
  const hint = $("owner-panel").querySelector(".kbd-hints");
  for (const size of ["", "40px"]) {   // the fonts of another system may leave no room beside the title
    hint.style.fontSize = size;
    check($("grades").querySelector("button").getBoundingClientRect().width >= 34, "Grade controls are cramped");
  }
  hint.style.fontSize = "";
  $("edit-card").click();
  check(!$("card-details").hidden && $("edit-details").open && document.activeElement === $("f_player") &&
    $("f_brand").scrollWidth <= $("f_brand").clientWidth + 1, "Card fields are hidden or cramped");
  $("close").click();
  click("#viewmode", "Fronts");
  $("review-stack").click();
  await decoded();
  check(scans().length === 1 && loupeSide === "front" && !showBoth && reviewPanel === "review" &&
    !$("owner-panel").open && versions() === before, "Inspection changed the next visit");
  checkTools();
  // The shortcut follows both ends of a confirmed link, never an unrelated
  // card. Simulate the link in memory without altering the sample library.
  const other = view[1], {duplicate, same_as} = other;
  try {
    check($("compare-passes").hidden, "Unlinked card offered a rescan comparison");
    Object.assign(other, {duplicate:"rescan", same_as:selected});
    fillDetail(false);
    const compare = $("compare-passes");
    check(!compare.hidden && compare.closest("#loupe-panel") && compare.clientWidth &&
      compare.getBoundingClientRect().right <= innerWidth, "Missing comparison beside the corners");
    $("next").click();
    check(selected === other.card_id && !compare.hidden, "Return pass lost the comparison");
    $("next").click();
    check(compare.hidden && !compare.onclick, "Unrelated card kept the previous comparison");
  } finally {
    Object.assign(other, {duplicate, same_as});
    $("prev").click();
    $("prev").click();
    await decoded();
  }
  return "Paired scans, corner coverage, zoom, findings and grade links passed";
}
