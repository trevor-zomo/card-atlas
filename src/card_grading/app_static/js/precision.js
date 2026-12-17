// Shared by the scan inspector and the offline repeatability study.
function cornerPrecision(root, data, inspect, offline = false) {
  root.replaceChildren();
  root.hidden = !data;
  if (!data) return;
  const {baseline, low, high, tested, measured, status, corners} = data;
  const stable = status === "stable", borderline = status === "borderline";
  const title = {stable: "Stable on measured tips", borderline: "Borderline ceiling",
    limited: "Limited edge evidence", unavailable: "No scan ceiling"}[status];
  const action = {
    none: "The measured limit held across the tested corner fits.",
    inspect: "Inspect these corners in hand. The scan already has fine resolution.",
    higher_dpi: "Rescan at 600 dpi with backing visible around the card. The corner fits cross a grade threshold.",
    check_edges: "Check the missing or weak edge evidence before relying on this limit.",
    coverage: "The scan lacks enough evidence for a ceiling. Check the front frame and corner coverage."
  }[data.action];
  const readout = stable ? String(baseline) : borderline ? low + "–" + high : "—";
  const tipChange = r => r.less !== undefined && (r.less !== baseline || r.more !== baseline);
  const impact = corners.filter(tipChange);
  const description = h("div", {className: "cp-summary"},
    h("div", {}, h("strong", {}, title),
      h("small", {}, tested + " of " + measured + " measured tips tested · " + (8 - measured) + " unseen")),
    h("strong", {className: "cp-grade"}, readout));
  const advice = h("p", {className: "cp-action"}, action);
  root.dataset.state = status;
  root.append(description, advice);
  if (borderline && !impact.length) root.append(h("p", {}, "Several tips must move together for the limit to change."));
  const details = h("details", {open: offline}, h("summary", {}, "Corner wear by location"));
  const labels = {feed_ambiguity: "Feed edge unclear", weak_fit: "Weak edge fit", unstable: "Insufficient support",
    range_limit: "Search limit reached", leading_edge: "Feed edge skipped", outside: "Outside scan",
    no_fit: "Edge fit missing", no_backing: "No visible backing", no_outline: "No outline", too_small: "Too small"};
  const mm = n => n.toFixed(3);
  const max = Math.max(.25, ...corners.map(r => r.high ?? r.wear ?? 0));
  const pct = n => (100 * n / max) + "%";
  details.append(h("p", {}, "Setback in millimetres. The dot marks the original reading. The line spans the tested fits."));
  for (const side of ["front","back"]) {
    const head = h("div", {className: "cp-row cp-head"}, h("b", {}, side === "front" ? "Front" : "Back"),
      h("span", {}, "Original"), h("span", {}, "Range · mm"));
    details.append(head);
    for (const r of corners.filter(c => c.side === side)) {
      const title = r.place[0].toUpperCase() + r.place.slice(1);
      const location = r.wear != null && (offline || side === "front") ?
        h("button", {type: "button", onclick: () => inspect(r), ariaLabel: "Inspect " + side + " " + r.place}, title) :
        h("span", {}, title);
      const row = h("div", {className: "cp-row" + (tipChange(r) ? " cp-changes" : "")}, location,
        h("span", {}, r.wear == null ? "—" : mm(r.wear)),
        h("span", {}, r.fits ? mm(r.low) + "–" + mm(r.high) : labels[r.reason] || "Unavailable"));
      if (r.fits) {
        const line = h("i"), point = h("b");
        line.style.left = pct(r.low);
        line.style.width = pct(r.high - r.low);
        point.style.left = pct(r.wear);
        row.append(h("div", {className: "cp-track", title: r.fits + " fits · median " + mm(r.median) + " mm"}, line, point));
      }
      if (tipChange(r)) {
        row.append(h("small", {}, "This tip alone · less wear " + (r.less ?? "—") + " · more wear " + (r.more ?? "—")));
      }
      details.append(row);
    }
  }
  details.append(h("p", {}, "Each edge is fitted on different sections near the tip. Up to 64 intersections per corner are tested. Centering, marks and coverage stay fixed. A dash means the evidence is insufficient."));
  root.append(details);
  root.append(h("p", {}, "This range tests scan limits. It does not predict a physical grade or change any saved values."));
}
