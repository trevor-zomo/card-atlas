// Coordinates always refer to the original scan. The inspector and study share the same labels.
/** @param {{pick?: (key: string) => void, photos?: Record<string, HTMLImageElement | string>, dpi?: number, offline?: boolean}} [options] */
function recoveryPanel(root, report, options = {}) {
  const {pick, photos = {}, dpi, offline = false} = options;
  root.replaceChildren();
  root.hidden = !report;
  if (!report) return;
  const titles = {first: "Rescan first", next: "Rescan next", inspect: "Check in hand", defer: "Lower priority"};
  const names = {tl: "Top left", tr: "Top right", bl: "Bottom left", br: "Bottom right"};
  const reasons = {leading_edge: "Feed edge", outside: "Outside scan", no_backing: "Backing unclear",
    no_fit: "No edge fit", unstable: "Unstable edge", no_outline: "No outline", too_small: "Too small"};
  const details = h("details", {open: offline});
  const stats = report.projected + " projected · " + report.candidates + " provisional · " + report.unknown + " unlocated";
  root.dataset.priority = report.priority;
  root.append(h("strong", {className: "er-title"}, titles[report.priority]),
    h("p", {className: "er-advice"}, report.advice), details);
  details.append(h("summary", {}, "Edge recovery", h("small", {}, stats)));
  if (report.sensitive.length) details.append(h("p", {}, "One unseen tip on the " +
    report.sensitive.join(" or ") + " with 0.26 mm of wear could lower the ceiling. This is a hypothetical check."));
  const art = h("div", {className: "er-crop", hidden: true});
  const focus = h("div", {className: "er-focus", ariaLive: "polite"});
  const buttons = [];
  function select(entry, side, key, button) {
    for (const other of buttons) other.setAttribute("aria-pressed", String(other === button));
    const {crop, point, styles, support} = entry;
    const label = (side === "front" ? "Front " : "Back ") + names[key].toLowerCase();
    const note = entry.state === "candidate" ? "Provisional setback " + entry.wear_mm.toFixed(3) + " mm" :
      "Projected position only. Wear unknown";
    const borders = [...new Set(styles.map(s => s === "colour" ? "colored" : s))].join(" and ");
    focus.replaceChildren(h("strong", {}, label), h("p", {}, note + "."),
      h("p", {}, "Original scan · " + reasons[entry.reason] + " · " + borders +
        " borders · " + support + "% support on the weaker edge."));
    art.hidden = true;
    const draw = image => {
      if (button.getAttribute("aria-pressed") !== "true") return;
      const size = crop?.width ?? Math.min(image.width, image.height, Math.round(6 * dpi / 25.4));
      const start = (value, extent) => Math.min(Math.max(0, Math.round(value - size / 2)), extent - size);
      const x = crop ? 0 : start(point[0], image.width), y = crop ? 0 : start(point[1], image.height);
      const [u, v] = crop?.point ?? [point[0] - x, point[1] - y];
      const canvas = h("canvas", {width: 480, height: 480, ariaLabel: label + " scan pixels"});
      const ctx = canvas.getContext("2d"), scale = canvas.width / size;
      ctx.imageSmoothingEnabled = false;
      const toggle = h("button", {type: "button"});
      function render(mark) {
        ctx.drawImage(image, x, y, size, size, 0, 0, 480, 480);
        toggle.textContent = mark ? "Hide marker" : "Show marker";
        toggle.onclick = () => render(!mark);
        if (mark) {
          ctx.beginPath();
          ctx.arc(u * scale, v * scale, 15, 0, 2 * Math.PI);
          ctx.strokeStyle = "#17232e";
          ctx.lineWidth = 6;
          ctx.stroke();
          ctx.strokeStyle = "#ffcf5c";
          ctx.lineWidth = 3;
          ctx.stroke();
        }
      }
      render(true);
      art.replaceChildren(canvas, toggle);
      art.hidden = false;
    };
    const photo = photos[side];
    if (crop || typeof photo === "string") {
      const im = new Image();
      im.onload = () => draw(im);
      im.src = crop ? "data:image/png;base64," + crop.image : String(photo);
    } else if (photo) draw(photo);
    if (side === "front" && pick) pick(key);
  }
  const grid = h("div", {className: "er-grid"});
  for (const [side, face] of Object.entries(report.faces)) {
    const column = h("div", {}, h("strong", {}, side === "front" ? "Front" : "Back"));
    for (const [key, entry] of Object.entries(face.corners)) {
      const {state, wear_mm} = entry;
      const isEstimate = state === "projected" || state === "candidate";
      const caption = {measured: "Measured", projected: "Position only", candidate: "Provisional",
        unknown: reasons[entry.reason] || "Unlocated"}[state];
      const cell = h(isEstimate ? "button" : "div", {className: "er-tip"}, names[key],
        h("small", {}, caption + (wear_mm == null ? "" : " · " + wear_mm.toFixed(3) + " mm")));
      if (isEstimate) {
        buttons.push(cell);
        cell.setAttribute("type", "button");
        cell.dataset.state = state;
        cell.setAttribute("aria-pressed", "false");
        cell.setAttribute("aria-label", side + " " + names[key] + " · " + caption);
        cell.onclick = () => select(entry, side, key, cell);
      }
      column.append(cell);
    }
    grid.append(column);
  }
  details.append(grid, focus, art, h("p", {}, "A projected intersection gives a location only. Provisional wear requires visible paper and backing on both edges. Neither changes a grade."));
  if (offline) (buttons.find(b => b.dataset.state === "candidate") || buttons[0])?.click();
}

function drawRecovery(ctx, face, unit) {
  ctx.save();
  ctx.strokeStyle = "#ffcf5c";
  ctx.lineWidth = 1.6 / unit;
  ctx.setLineDash([5 / unit, 4 / unit]);
  for (const edge of Object.values(face.edges)) {
    for (const path of edge.paths) {
      ctx.beginPath();
      for (const [i, pt] of path.entries()) i ? ctx.lineTo(...pt) : ctx.moveTo(...pt);
      ctx.stroke();
    }
  }
  ctx.setLineDash([]);
  for (const corner of Object.values(face.corners)) {
    if (corner.state !== "projected" && corner.state !== "candidate") continue;
    ctx.beginPath();
    ctx.arc(...corner.point, 8 / unit, 0, 2 * Math.PI);
    ctx.stroke();
  }
  ctx.restore();
}
