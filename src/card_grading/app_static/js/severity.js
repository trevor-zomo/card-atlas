// The server replays the actual grading rules. The browser only selects a trial.
function severityPanel(root, data, inspect) {
  const { baseline, groups, scores, minimum, sensitive, sites } = data;
  const value = n => n ?? "—";
  const note = s => h("p", {}, s);
  const button = (s, onclick) => h("button", {type: "button", onclick}, s);
  const boxes = [], caps = [];
  const result = h("output", {className: "sev-value"});
  const reason = h("span");
  const buttonRow = h("div", {className: "sev-actions"});
  const trial = h("div", {className: "sev-test"}, h("div", {}, h("small", {}, "Trial ceiling"), result),
    reason, button("Reset", () => apply(0)));
  root.replaceChildren();
  function update() {
    const mask = boxes.reduce((m, input, i) => input.checked ? m | (1 << i) : m, 0);
    const cap = Math.min(...caps.map(s => Number(s.value || 10)));
    const scan = scores[mask];
    const simulated = scan == null ? null : Math.min(scan, cap);
    result.textContent = value(simulated);
    reason.textContent = scan == null ? "Too little evidence remains for a ceiling." :
      cap < scan ? "Limited by your hypothetical surface cap." :
      !mask && !caps.some(s => s.value) ? "Measured limit. Select a location to test it." :
      simulated === baseline ? "The overall limit stays the same." :
      "The measured ceiling stays at " + baseline + ".";
    boxes.forEach(input => input.closest(".sev-place").classList.toggle("sev-off", input.checked));
  }
  function apply(mask) {
    boxes.forEach((input, i) => input.checked = !!(mask & (1 << i)));
    caps.forEach(s => s.value = "");
    update();
  }
  if (baseline == null) {
    root.append(note("The scan has no overall ceiling. Individual measurements are still available."));
  } else {
    root.append(trial);
    if (minimum.length) {
      const n = groups.filter((g, i) => minimum[0] & (1 << i)).length;
      root.append(note((n === 1 ? "Rechecking one location could change this limit." :
        "At least " + n + " locations must change together to move above " + baseline + ".") +
        (minimum.length > 1 ? " Try either option below." : "")));
      for (const mask of minimum) {
        const names = groups.filter((g, i) => mask & (1 << i)).map(g => g.name);
        buttonRow.append(button("Try " + names.join(" + ") + " → " + scores[mask], () => apply(mask)));
      }
      root.append(buttonRow);
    } else {
      root.append(note(baseline === 10 ? "No measured feature rules out a 10." :
        "Ignoring the visible findings cannot establish a higher ceiling with this scan."));
    }
  }
  if (data.constraints.length) root.append(note(data.constraints.join(" ")));
  if (groups.length) {
    root.append(h("h4", {}, "Measurements"));
    if (baseline != null) root.append(note("Check a location to ignore its readings together. Each row shows the original limits."));
    for (const [index, group] of groups.entries()) {
      const input = h("input", {type: "checkbox", onchange: update});
      if (baseline != null) boxes.push(input);
      const location = h("label", {}, baseline == null ? null : input, group.name);
      const current = group.cap === baseline && baseline < 10;
      const row = h("div", {className: "sev-place"},
        h("div", {className: "sev-head"}, location, h("strong", {className: current ? "sev-bound" : ""},
          (current ? "Limiting · " : "Cap ") + group.cap)));
      for (const m of group.measures) {
        const title = m.metric === "wear" ? "setback" : m.metric === "centering" ? "worst split" : "marked";
        const text = m.metric === "wear" ? m.value.toFixed(3) + " mm" : m.value.toFixed(2) + "%";
        const back = m.side === "back" && group.key ? "Back " + m.place + " " : "";
        const cap = m.raw === m.cap ? "cap " + m.cap : m.raw + " → " + m.cap + " with allowance";
        row.append(h("small", {}, back + title + " " + text + " · " + cap));
      }
      const controls = h("div", {className: "sev-head"});
      if (baseline != null) controls.append(h("small", {}, "Ignored alone → " + value(scores[1 << index])));
      if (inspect && group.key) controls.append(button("Inspect", () => inspect(group.key)));
      row.append(controls);
      root.append(row);
    }
    if (groups.some(g => g.measures.some(m => m.metric === "wear"))) {
      const effect = data.without_allowance < baseline ?
        " Without that allowance this scan would be limited to " + data.without_allowance + "." : "";
      root.append(note("One worn corner per face may receive a one-step allowance up to the next worst tip." + effect));
    }
    if (groups.some(g => g.name === "Front centering")) root.append(note("Front centering uses a rounded percentage."));
    if (groups.some(g => g.key && g.measures.some(m => m.side === "back"))) {
      root.append(note("Paired tips share a location when geometry and shape agree. Each side keeps its own measurement."));
    }
  }
  if (sensitive.length) {
    const details = h("details", {className: "sev-pixel"}, h("summary", {}, "Sensitive to one pixel of wear"),
      note("Change one tip at a time by " + data.pixel_mm + " mm. This tests the rule, without estimating scanner error."));
    for (const tip of sensitive) details.append(note(tip.side + " " + tip.place + " · less wear " +
      value(tip.less) + " · more wear " + value(tip.more)));
    root.append(details);
  }
  if (sites.length) {
    root.append(h("h4", {}, "Surface checks"), note("These cues carry no automatic penalty. Only the lowest trial cap applies, even when several cues overlap."));
    for (const [i, site] of sites.entries()) {
      const parts = [];
      if (site.line != null) parts.push(["line", site.line, "Line " + (site.line + 1)]);
      for (const spot of site.spots) parts.push(["texture", spot, "Spot " + (spot + 1)]);
      const cues = [{both: "Both faces", print: "Print or repeat", check: "Inspect in hand", uncertain: "Unconfirmed"}[site.priority]];
      if (site.different) cues.push("differs across copies");
      if (site.flecks) cues.push("nearby flecks");
      const head = h("div", {className: "sev-head"});
      for (const [kind, index, title] of parts) head.append(inspect ?
        button(title, () => inspect(kind, index, i)) : h("strong", {}, title));
      if (!site.repeat && baseline != null) {
        const cap = h("select", {onchange: update}, h("option", {value: ""}, "No trial cap"),
          ...Array.from({length: 10}, (_, k) => h("option", {value: String(10 - k)}, "Test cap " + (10 - k))));
        cap.setAttribute("aria-label", "Hypothetical cap for " + parts.map(p => p[2]).join(" and "));
        caps.push(cap);
        head.append(cap);
      }
      root.append(h("div", {className: "sev-place"}, head, h("small", {}, cues.join(" · "))));
    }
  }
  root.append(note("This preview leaves every saved grade unchanged."));
  update();
}
