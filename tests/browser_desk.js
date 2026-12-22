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
    const modes = $("stage-bar").querySelector(".stage-pills").getBoundingClientRect();
    const actions = $("scan-tools").querySelector(".scan-options").getBoundingClientRect();
    check(actions.top >= modes.bottom || actions.left >= modes.right, "Scan controls cover the inspection modes");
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
  check($("loupe-grid").children.length === 4 && $("loupe-panel").getBoundingClientRect().bottom <= innerHeight + 1,
    "Corner controls were pushed below the viewport");
  const scans = () => [...$("sides").querySelectorAll(".scan-wrap img")];
  check($("stack-position").textContent === "1 of 6" && scans().length === (innerWidth < 640 ? 1 : 2),
    "The initial scan layout or position was wrong");
  if (scans().length === 1) $("scan-layout").click();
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
  checkTools();
  check(scans().length === 1 && scans()[0].getAttribute("src") === imageUrl(current(),"front",900),
    "One side did not keep the chosen front");

  // A saved limit can come from another scan or the opposite face.
  const c = current();
  renderCardReview({...c, grade_review:{...c.grade_review, action:"inspect",
    explanation:{factors:[{area:"corners", side:"back", binding:true, limit:8}]}}});
  $("condition-overview").querySelector('[data-area="corners"]').click();
  await until(() => activeEvidence?.report, "Did not load evidence for the limiting corner");
  check(activeEvidence.side === "back" && activeEvidence.category === "corners" &&
    $("loupe-title").textContent === "Back corners", "Condition opened the wrong face");
  $("stage-card").click();
  check(scans().length === 1 && scans()[0].getAttribute("src") === imageUrl(current(),"back",900),
    "Inspection lost the one-side layout");
  $("stage-centering").click();
  check(loupeSide === "front" && $("center-svg") && scans().length === 1, "Centering was not on the front");
  $("face-back").click();
  check(loupeSide === "back" && !$("center-svg") && stageMode === "card", "Front centering stayed on the back");
  $("edit-card").click();
  check($("f_brand").scrollWidth <= $("f_brand").clientWidth + 1 &&
    $("grades").querySelector("button").getBoundingClientRect().width >= 34, "Card fields or grade controls are cramped");
  $("close").click();
  click("#viewmode", "Fronts");
  openFirst();
  await decoded();
  check(scans().length === (innerWidth < 640 ? 1 : 2) && versions() === before, "Inspection changed the next visit");
  return "Paired scans, corner coverage, zoom, findings and grade links passed";
}
