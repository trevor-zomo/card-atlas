// Moments in which more than one thing happens on the page: somebody goes on typing while an answer is on its way,
// clicks twice, holds a key down, leaves in the middle of a word, or the connection breaks off.
//
//   node page_harness.js <app_static folder> <state.json> --moment <name>
//
// Each is prepared before the page's scripts are loaded, and gives back what is done once they are. That returns what
// went wrong, in words: nothing, when all is well. The list in test_page_moments.py names them all.
"use strict";

// The server of the page, for the addresses that matter here; it is otherwise as page_harness.js has it. An answer is
// what the function gives back: {refused: 409, error: ...} for a refusal, "broken" for one that is cut off on its way
function serve(page, paths) {
  const ordinary = page.fetch;
  page.fetch = async (url, options) => {
    const path = Object.keys(paths).find(start => String(url).startsWith(start));
    if (!path) return ordinary(url, options);
    const answer = await paths[path](options?.body && JSON.parse(options.body));
    if (answer === undefined) return ordinary(url, options);
    const status = answer.refused || 200;
    return {ok: status < 400, status, statusText: "", json: async () => {
      if (answer === "broken") throw new SyntaxError("Unexpected end of JSON input");
      return JSON.parse(JSON.stringify(answer));
    }};
  };
}
function hold() {
  let release;
  const door = {again() { door.until = new Promise(resolve => { release = resolve; }); }, release: () => release()};
  door.again();
  return door;
}
function wrongs() {
  const wrong = [];
  return {wrong, check: (ok, message) => { if (!ok) wrong.push(message); }};
}

// The card's drawer with two of its fields. They can be entered, typed in and left as in a browser, which says that a
// field was changed when it is left, not before
function drawer({page, getElementById: $, lists}) {
  page.document.querySelector = selector => selector === "main" ? $("main") : null;
  $("detail").querySelector = () => $("detail-body");
  const nowhere = page.document.activeElement;
  const field = name => {
    const input = $("f_" + name);
    let entered = "", changed;
    return Object.assign(input, {
      tagName: "INPUT", type: "text", dataset: {field: name}, labels: [], closest: () => input,
      addEventListener(type, action) { if (type === "change") changed = action; },
      submit() { entered = input.value; changed(); },   // (Enter: the field keeps the keyboard)
      enter(typed) {
        page.document.activeElement = input;
        entered = input.value;
        if (typed !== undefined) input.value = typed;
      },
      blur() {
        if (page.document.activeElement !== input) return;
        page.document.activeElement = nowhere;
        if (input.value !== entered) changed();
      },
    });
  };
  const fields = {value: field("value"), note: field("note")};
  lists["#detail [data-field]"] = Object.values(fields);
  return fields;
}
// The server's side of an edit: it is refused when the card has changed since
let changes = 0;
const renew = card => { card.edit_version = "change " + ++changes; };
const edit = card => body => {
  const {_version, ...values} = body;
  if (_version !== card.edit_version) return {refused: 409, error: "This card changed."};
  Object.assign(card, values);
  renew(card);
  return card;
};
const press = (page, keyHandlers, key, more = {}) => {
  for (const handler of keyHandlers) handler({key, target: page.document.activeElement, preventDefault() {}, ...more});
};

module.exports = {
  // Yes, delete: the next card is there at once, and none comes up when the library has been read again a while later
  delete({page, state, getElementById: $, lists, settled, run}) {
    drawer({page, getElementById: $, lists});
    state.cards = state.cards.slice(0, 3);
    return async () => {
      const {wrong, check} = wrongs(), library = hold();
      const [first, second, last] = state.cards.map(card => card.card_id);
      serve(page, {
        "/api/cards/delete": ({card_ids}) => {
          state.cards = state.cards.filter(card => !card_ids.includes(card.card_id));
          return {deleted: 1, activity_id: "1"};
        },
        "/api/state": async () => { await library.until; },
      });
      const remove = () => { run("confirmDelete()"); $("deletebox").children[1].onclick(); return settled(); };
      run(`openDetail("${first}", state.cards.map(card => card.card_id))`);
      await remove();
      check(run("selected") === second, "the next card did not open at once: " + run("selected"));
      run("closeDetail()");
      library.release();
      await settled();
      check(run("selected") === null, "a card came up after the drawer had been closed");
      run(`openDetail("${last}", state.cards.map(card => card.card_id))`);
      await remove();
      check(run("selected") === second, "the card before the last one did not open: " + run("selected"));
      await remove();
      check(run("selected") === null, "a card stayed open when none was left: " + run("selected"));
      return wrong;
    };
  },

  // A decision with Auto-next on, and the note of the same card begun before the answer is there
  typing({page, state, getElementById: $, lists, keyHandlers, settled, run}) {
    const {note} = drawer({page, getElementById: $, lists});
    return async () => {
      const {wrong, check} = wrongs(), library = hold(), card = state.cards[0];
      serve(page, {
        "/api/triage": ({triage}) => { card.triage = triage; renew(card); return {changed: 1}; },
        "/api/state": async () => { await library.until; },
        "/api/card/": edit(card),
      });
      run(`autoNext = true; openDetail("${card.card_id}", state.cards.map(card => card.card_id))`);
      press(page, keyHandlers, "s");
      await settled();
      note.enter("soft corner");
      library.release();
      await settled();
      check(run("selected") === card.card_id, "Auto-next took the card away while its note was written");
      check(note.value === "soft corner", "the note was wiped: " + note.value);
      note.blur();
      await settled();
      check(card.note === "soft corner" && $("unsaved").hidden, "the note was not saved: " + $("edit-error").textContent);
      // a grade and a note right after a decision, which has changed the card before the page knows of it
      run("autoNext = false");
      library.again();
      press(page, keyHandlers, "p");
      await settled();
      press(page, keyHandlers, "9");
      note.enter("two soft corners");
      note.blur();
      await settled();
      library.release();
      await settled();
      check(card.triage === "pass" && card.own_grade === "9" && card.note === "two soft corners" && $("unsaved").hidden,
        "an edit right after a decision was refused: " + [card.triage, card.own_grade, card.note, $("edit-error").textContent]);
      // but not the grade of a scan that is another one by now
      card.image_revision = "scanned again";
      renew(card);
      press(page, keyHandlers, "4");
      await settled();
      check(card.own_grade === "9" && !$("unsaved").hidden, "a grade was given to a scan that nobody had seen");
      $("discard-edits").onclick();
      // but a field whose own value was changed elsewhere is not written over
      note.enter("soft corner, crease");
      card.note = "written on the phone";
      renew(card);
      await run("refresh()");
      note.blur();
      await settled();
      check(card.note === "written on the phone" && !$("unsaved").hidden, "a note from elsewhere was written over");
      note.enter("soft corner, crease, stain");
      note.blur();
      await settled();
      check(card.note === "written on the phone" && !$("unsaved").hidden, "and it was when the typing went on");
      $("retry-edits").onclick();
      await settled();
      check(card.note === "soft corner, crease, stain" && $("unsaved").hidden, "Apply my edits did not save the note");
      // Enter saves what is in the field, and the typing goes on there. A decision comes in between
      note.enter("soft corner, crease");
      note.submit();
      await settled();
      card.triage = "submit";
      renew(card);
      note.value = "soft corner";
      note.submit();
      await settled();
      check(card.note === "soft corner" && $("unsaved").hidden, "the second of two edits in a row was refused: " + card.note);
      return wrong;
    };
  },

  // Undo in the message at the bottom of the page, with the keyboard still in a field of the card
  undo({page, state, getElementById: $, lists, run}) {
    const {value} = drawer({page, getElementById: $, lists});
    return async () => {
      const {wrong, check} = wrongs(), card = state.cards[0];
      serve(page, {"/api/activity/undo": () => { card.value = "10.00"; renew(card); return {changed: 1}; }});
      run(`openDetail("${card.card_id}")`);
      value.enter();
      await run('reverseChange("1")');
      check(value.value === "10.00", "the field still shows the value that was undone: " + value.value);
      value.value = "99";
      card.value = "20.00";
      await run('reverseChange("2")');
      check(value.value === "99", "Undo wiped what was being typed: " + value.value);
      return wrong;
    };
  },

  // Back, or the page closed or loaded anew, in the middle of a field
  leaving({page, state, getElementById: $, lists, settled, run}) {
    const {note} = drawer({page, getElementById: $, lists}), leave = [];
    page.addEventListener = (type, action) => { if (type === "beforeunload") leave.push(action); };
    return async () => {
      const {wrong, check} = wrongs(), card = state.cards[0];
      serve(page, {"/api/card/": edit(card)});
      run(`openDetail("${card.card_id}")`);
      note.enter("from grandpa");
      run("closeDetail()");
      await settled();
      check(card.note === "from grandpa", "closing the card dropped its note");
      run(`openDetail("${card.card_id}")`);
      note.enter("from grandma");
      const event = {preventDefault() { event.asked = true; }};
      leave.forEach(action => action(event));
      check(event.asked, "the page did not ask before it was left with an unsaved note");
      await settled();
      check(card.note === "from grandma", "leaving the page dropped the note");
      return wrong;
    };
  },

  // A card of the row that is being gone through is deleted on another device
  gone({page, state, getElementById: $, lists, run}) {
    drawer({page, getElementById: $, lists});
    return async () => {
      const {wrong, check} = wrongs();
      const [first, second, third] = state.cards.map(card => card.card_id);
      run(`openDetail("${first}", state.cards.map(card => card.card_id))`);
      state.cards = state.cards.filter(card => card.card_id !== second);
      await run("refresh()");
      run("step(1)");
      check(run("selected") === third, "Next did not go to the next card that is there: " + run("selected"));
      return wrong;
    };
  },

  // The keys that decide: held down for longer than was meant, and with a box that was ticked just before
  keys({page, state, getElementById: $, lists, keyHandlers, settled, run}) {
    drawer({page, getElementById: $, lists});
    return async () => {
      const {wrong, check} = wrongs();
      serve(page, {"/api/triage": ({card_ids, triage}) => {
        state.cards.find(card => card.card_id === card_ids[0]).triage = triage;
        return {changed: 1};
      }});
      run("autoNext = true; openDetail(state.cards[0].card_id, state.cards.map(card => card.card_id))");
      press(page, keyHandlers, "s");
      await settled();
      press(page, keyHandlers, "s", {repeat: true});
      await settled();
      check(state.cards[0].triage === "submit" && !state.cards[1].triage, "a key that was held down decided on the next card too");
      page.document.activeElement = {tagName: "INPUT", type: "checkbox", closest: () => null, blur() {}};
      press(page, keyHandlers, "p");
      await settled();
      check(state.cards[1].triage === "pass", "P did nothing after a box had been ticked: " + state.cards[1].triage);
      return wrong;
    };
  },

  // Two clicks in a row: when are they one?
  twice({page, state, timers, settled, run}) {
    const heard = [], ordinary = page.document.addEventListener;
    page.document.addEventListener = (type, action) => type === "click" ? heard.push(action) : ordinary(type, action);
    return async () => {
      const {wrong, check} = wrongs();
      // (what the click is on: its name, and the places of the page that it lies in)
      const click = (name, at, {detail = 1, x = 100, within = {}, pointerType = "mouse"} = {}) => {
        let arrives = true;
        const target = {textContent: name, ariaLabel: "", closest: places => within[Object.keys(within).find(place =>
          places.split(", ").includes(place))] || null};
        for (const action of heard) action({target, detail, pointerType, timeStamp: at, clientX: x, clientY: 100,
          stopPropagation() { arrives = false; }, preventDefault() {}});
        return arrives;
      };
      check(click("Nolan Ryan", 1000), "a click was dropped");
      check(!click("Pull list", 1150, {detail: 2}), "a double-click on a card went on to what lay under it");
      check(!click("Pull list", 1300, {detail: 3}), "and so did a third click");
      const tap = {pointerType: "touch"};
      check(click("Delete card", 3000, tap) && !click("Yes, delete", 3300, {...tap, x: 110}), "two hasty taps answered the question too");
      check(click("Yes, delete", 3800, tap), "the answer was not taken a moment later");
      check(click("Delete card", 5000, tap) && click("Cancel", 5200, {...tap, x: 180}), "a quick tap somewhere else was dropped");
      check(click("Feeder", 6000) && click("Scan", 6300), "a click that the browser does not count as a second one was dropped");
      check(click("Next", 7000) && click("Next", 7100, {detail: 2}) && click("Next", 7200, {detail: 3}), "quick clicks on Next were dropped");
      check(click("Open", 9000) && click("Yes", 9050, {detail: 0}), "a click by a script or by the keyboard was dropped");
      const box = {textContent: "", ariaLabel: "", id: "box"}, label = {within: {label: {control: box}}};
      check(click("Auto-next", 11000, label) && click("", 11000, label), "a click on a label did not reach its box");
      let at = 13000;
      for (const place of ["#triagebar", ".tbl-triage", "#grades", ".photo-tools", "#storage-actions"]) {
        const there = {within: {[place]: {}}};
        check(click("Pass", at += 1000, there) && !click("Pass", at + 150, {...there, detail: 2}), "a double-click counted twice in " + place);
      }
      // a switch, as Hide guides, is another word and the same button at every click
      const control = more => ({within: {button: {textContent: "Hide guides", ...more}}});
      const quick = more => {
        const place = control(more), button = place.within.button;
        const first = click("", at += 1000, place);
        button.textContent = "Show guides";
        return first && click("", at + 300, {...place, detail: 2});
      };
      check(quick({hasAttribute: name => name === "aria-pressed"}), "the second of two quick clicks on a switch was dropped");
      check(!quick({hasAttribute: () => false}), "a second click answered the question that the first one had asked");
      // the same button for one card after the other, as in the list of cards that are to be set aside
      const [first, second] = state.cards;
      const edits = [];
      serve(page, {"/api/card/": body => { edits.push(body); return first; }});
      run('state.cards.slice(0, 2).forEach((card, i) => Object.assign(card, {set_aside: "10", kept_apart: "", load_place: i + 1, load_size: 2}))');
      run('$("aside").open = true; renderAside()');
      const done = () => run(`$("asidelist").children.filter(row => row.className === "asiderow")[0].children.at(-1).onclick()`);
      first.kept_apart = "yes";
      click("Done", 20000); done(); await settled();
      click("Done", 20150, {detail: 2}); done(); await settled();
      check(edits.length === 1, "a double-click on Done took two cards off the list: " + edits.length);
      timers.at(-1)();
      done(); await settled();
      check(edits.length === 2, "Done did nothing afterwards");
      return wrong;
    };
  },

  // In a dialog, the second half of a double-click falls on the same step of the next card, which nobody has looked at
  stepping({page, timers, getElementById: $, settled, run}) {
    const heard = [], ordinary = page.document.addEventListener;
    page.document.addEventListener = (type, action) => type === "click" ? heard.push(action) : ordinary(type, action);
    const button = (inside, text) => inside.children?.includes(text) ? inside :
      (inside.children || []).reduce((found, child) => found || button(child, text), null);
    return async () => {
      const {wrong, check} = wrongs(), sent = [];
      serve(page, {"/api/": body => body && (sent.push(body), {refused: 409, error: "This card changed."})});
      for (const name of ["cleanup", "grading", "identity", "inbox", "quick", "center"]) $(name + "-dialog").open = true;
      const steps = {
        "Skip for now": () => run('changeCleanup({version: "1"}, "skip")'),
        "a change of the grading plan": () => run('gradingRequest("plan")'),
        "Review later": () => run('idReview.data = {card_id: "demo-0005", version: "1"}; identityDecision("later")'),
        "a step of the inbox": () => run('saveFlow(reviewFlow, () => api("/api/review", {}), () => "")'),
        "Mark match": () => run(`Object.assign(quick, {page: "card", ready: true, index: 0,
          data: {items: [{card_id: "demo-0004"}]}}); quickChoose("confirm")`),
        "Apply": () => button($("center-content"), "Apply").onclick(),
      };
      run(`drawRun({id: "1", label: "Review", created: "2026-12-01T10:00:00", pending: 1,
        changes: [{card_id: "demo-0001", state: "pending", player: "NOLAN RYAN", old: 7, new: 8}]})`);
      for (const [name, step] of Object.entries(steps)) {
        sent.length = 0;
        for (const action of heard) action({target: $("nothing"), detail: 2, pointerType: "mouse", timeStamp: 0,
          clientX: 0, clientY: 0, stopPropagation() {}, preventDefault() {}});
        const over = timers.at(-1);
        await step();
        check(!sent.length, "the second half of a double-click was taken for " + name);
        over();
        await step();
        check(sent.length === 1, name + " did nothing after a double-click");
      }
      return wrong;
    };
  },

  // The set lists come in after the library: what they say of the card that is up in Cleanup is shown with it
  learning({getElementById: $, run}) {
    return async () => {
      const {wrong, check} = wrongs();
      const text = node => typeof node === "string" ? node : [node?.textContent, ...(node?.children || []).map(text)].join(" ");
      const say = (reason, clue) => run(`{ const card_id = state.cards[0].card_id;
        state.home.cleanup = {active: true, total: 1, remaining: 1, skipped: 0, added: 0, version: "1",
          counts: {pair: 1, identity: 0, rescan: 0}, current: {card_id, kind: "pair", scan: {card_id},
            reason: ${JSON.stringify(reason)}, clue: ${JSON.stringify(clue)}}}; }`);
      say("The reader found different names.");
      $("cleanup-dialog").open = true;
      run("refreshCleanup()");
      check(text($("cleanup-body")).includes("different names"), "the card is not up: " + text($("cleanup-body")));
      say("Front name matches #29.", {year: "1971", brand: "TOPPS", card_number: "343", player: "ED ACOSTA"});
      run("refreshCleanup()");
      check(text($("cleanup-body")).includes("matches #29") && text($("cleanup-body")).includes("Ed Acosta"),
        "the dialog keeps what was said before the lists came in: " + text($("cleanup-body")));
      return wrong;
    };
  },

  // A button is held down while the library is read again, an edit is answered and a job goes on
  pressing({page, state, getElementById: $, lists, timers, settled, run}) {
    const {value} = drawer({page, getElementById: $, lists}), heard = {}, ordinary = page.document.addEventListener;
    page.document.addEventListener = (type, action) => { (heard[type] ||= []).push(action); ordinary(type, action); };
    const pointer = (type, more) => { for (const action of heard[type] || []) action({button: 0, detail: 0, ...more}); };
    // (the page sets a timer when a button is let go, and at the click: the last one draws what has waited)
    const later = async () => { timers.at(-1)(); await settled(); };
    return async () => {
      const {wrong, check} = wrongs(), card = state.cards[0], decision = hold();
      serve(page, {"/api/card/": edit(card), "/api/triage": async ({triage}) => {
        await decision.until;
        card.triage = triage;
        renew(card);
        return {changed: 1};
      }});
      const tiles = () => $("grid").children[0];
      const tile = tiles();
      pointer("pointerdown");
      await Promise.race([run("refresh()"), settled()]);
      check(tiles() === tile, "a card was replaced while it was being pressed");
      pointer("pointerup");
      pointer("click");
      await later();
      check(tiles() !== tile, "the page was not drawn anew after the press");
      // leaving a field with the press of a button: the edit is answered before the button is let go
      run(`openDetail("${card.card_id}")`);
      const queue = () => $("triagebar").children.find(button => button.className.includes("t-submit"));
      const button = queue();
      value.enter("31");
      pointer("pointerdown");
      value.blur();
      await settled();
      check(card.value === "31" && queue() === button, "the button was replaced while it was being pressed");
      const older = hold(), before = JSON.parse(JSON.stringify(state));
      serve(page, {"/api/state": async () => { await older.until; return before; }});
      run("refresh()");
      pointer("pointerup");
      pointer("click");
      button.onclick();
      await later();
      check(queue()["aria-pressed"] === "true", "the decision does not show");
      older.release();
      await settled();
      check(queue()["aria-pressed"] === "true", "a library that was asked for before the decision took it back");
      // Stop, with a job that moves on
      const strip = () => $("activity").children[0];
      const job = done => run(`lanes.scan = {lane: "scan", number: 1, state: "running", step: "scan", name: "Scan", cancellable: true,
        done: ${done}, total: 0, log: []}; renderActivity()`);
      job(1);
      const row = strip();
      pointer("pointerdown", {button: 2});
      job(2);
      check(strip() !== row, "the menu of the other mouse button held the page back");
      const next = strip();
      pointer("pointerdown");
      job(3);
      check(strip() === next, "Stop was replaced while it was being pressed");
      // (let go outside of the window, of which the page hears nothing: the timer runs out)
      await later();
      check(strip() !== next, "the strip stands still after a press that did not end");
      return wrong;
    };
  },

  // An answer that is cut off on its way is no library, and no change that was made
  broken({page, state, getElementById: $, lists, settled, run}) {
    const {note} = drawer({page, getElementById: $, lists});
    return async () => {
      const {wrong, check} = wrongs(), cards = state.cards.length;
      serve(page, {"/api/state": () => "broken", "/api/card/": () => "broken"});
      const refused = await run("refresh()").then(() => false, () => true);
      check(refused, "half an answer was taken for the library");
      check(run("(state.cards || []).length") === cards, "the cards on the page were lost");
      run("openDetail(state.cards[0].card_id)");
      note.enter("soft corner");
      note.blur();
      await settled();
      check(!$("unsaved").hidden && note.value === "soft corner", "a note was called saved without an answer: " + $("saved").textContent);
      return wrong;
    };
  },

  // The server reads a large library first: the page says what it waits for, and photos may be chosen by then
  opening({page, state, getElementById: $, settled, run}) {
    const library = hold(), waits = [], sent = [], later = page.setTimeout, list = $("resolution"), chosen = [];
    list.addEventListener = (type, action) => { if (type === "change") chosen.push(action); };
    page.setTimeout = (action, delay) => { waits.push([delay, action]); return later(action); };
    page.localStorage.setItem("cards.folder", "/scans/box02");
    page.localStorage.setItem("cards.backupto", "/Volumes/Backup");
    serve(page, {"/api/state": async () => { await library.until; },
      "/api/capture/check": () => ({items: []}), "/api/upload": body => { sent.push(body); return {number: 1}; }});
    Object.assign(page, {crypto: require("crypto").webcrypto, URL: {createObjectURL: () => "blob:1", revokeObjectURL() {}},
      FileReader: class { readAsDataURL() { this.result = "data:image/jpeg;base64,AAAA"; this.onload(); } }});
    return async () => {
      const {wrong, check} = wrongs();
      const notice = () => $("connection-notice").hidden ? "" : $("connection-status").textContent;
      for (const [delay, action] of waits) if (delay === 400) action();
      check(notice() === "Opening your library…" && $("reconnect").hidden, "the page did not say what it waits for: " + notice());
      check($("folder").value === "/scans/box02" && $("backupto").value === "/Volumes/Backup", "the folders of last time are not there");
      $("folder").value = $("backupto").value = "/scans/box03";
      run('setPhotos([{front: {name: "card.jpg", size: 9, type: "image/jpeg"}}])');
      list.value = "600";
      for (const action of chosen) action();
      library.release();
      await settled();
      check(notice() === "", "the notice stayed: " + notice());
      check(list.value === "600", "the resolution that was chosen meanwhile was set back to " + list.value);
      check($("folder").value === "/scans/box03" && $("backupto").value === "/scans/box03", "a folder that was typed meanwhile was set back");
      const refused = await run('uploadPhotos("box02")').then(() => "", error => error.message);
      check(sent.length === 1 && sent[0].library_key === state.home.source.key, "the photos were not added: " + refused);
      return wrong;
    };
  },

  // The same, and in the end the library cannot be read
  refused({page, getElementById: $, settled}) {
    const library = hold(), waits = [], later = page.setTimeout;
    page.setTimeout = (action, delay) => { waits.push([delay, action]); return later(action); };
    serve(page, {"/api/state": async () => { await library.until; return {refused: 503, error: "The library is locked."}; }});
    return async () => {
      const {wrong, check} = wrongs();
      for (const [delay, action] of waits) if (delay === 400) action();
      library.release();
      await settled();
      const said = $("connection-notice").hidden ? "" : $("connection-status").textContent;
      check(said.startsWith("Can’t reach your library") && !$("reconnect").hidden, "the page went on waiting: " + said);
      return wrong;
    };
  },

  // What is said of cards that were marked together while some are at PSA, and of a grader that has been tested
  telling({page, state, getElementById: $, run}) {
    return async () => {
      const {wrong, check} = wrongs();
      serve(page, {"/api/triage": () => ({changed: 1, at_psa: 2})});
      await run('bulkTriage(["demo-0001", "demo-0002", "demo-0003"], "submit")');
      check($("toast").textContent.startsWith("1 card updated") && $("toast").textContent.endsWith("2 already at PSA"),
        "two cards were left out without a word: " + $("toast").textContent);
      state.grader = {reachable: true, best_val_mae: 0.274};
      await run("refresh()");
      run('renderModelStatus("grader", "AI grader")');
      check($("grader-info-text").textContent.startsWith("off by 0.27 of a grade"), "the grader: " + $("grader-info-text").textContent);
      return wrong;
    };
  },

  // The list of missing cards lies over the page, and over the messages of the page
  copying({page, getElementById: $, run}) {
    return async () => {
      const {wrong, check} = wrongs(), note = () => $("missing-note").textContent;
      page.getSelection = () => null;
      const copy = async (navigator, command) => {
        page.navigator = navigator;
        page.document.execCommand = command;
        await $("missingcopy").onclick();
      };
      run('showMissing({year: "1981", brand: "FLEER", have: 1, cards: 2, doubles: {}, unknown: [], missing: [{card_number: "57", player: "NOLAN RYAN"}]})');
      let copied = "";
      await copy({clipboard: {writeText: async text => { copied = text; }}});
      check(copied.includes("Nolan Ryan") && note() === "Copied", "Copy list did not answer in its dialog: " + note());
      $("missing-search").oninput();
      check(note() === "", "the answer stayed for another list");
      await copy({}, () => true);
      check(note() === "Copied", "without a clipboard: " + note());
      await copy({}, () => false);
      check(note().startsWith("List selected"), "without any way to copy: " + note());
      return wrong;
    };
  },
};
