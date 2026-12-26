// A group belongs to the library. Only the review screen can apply the staged choices.
const quickDialog = $("quick-dialog");
const quick = {data:null, page:"", index:0, busy:false, ready:false, serial:0, cache:new Map()};
const quickMarked = () => quick.data.items.filter(i => i.choice);
const quickLabel = item => [item.year, nice(item.brand), "#" + item.card_number].join(" · ");
function quickLink(load, items) {
  const session = state.home?.quick_review;
  if (!session || (load && session.count && session.load_id !== load.id)) return null;
  if (!session.count && !items.some(i => i.kind === "suggested" && !i.later)) return null;
  const detail = session.count ? session.reviewed + " of " + session.count + " marked" : "Check clear matches in groups of 10, 25 or 50";
  return homeLink("check", session.count ? "Resume Quick Review" : "Quick Review", detail, () => openQuick(load?.id));
}
function quickPage(page, ...content) {
  quick.page = page;
  quick.ready = false;
  quick.serial++;
  $("quick-close").textContent = quick.data?.items.length ? "Pause" : "Done";
  $("quick-actions").replaceChildren();
  $("quick-actions").hidden = true;
  $("quick-body").replaceChildren(...content.filter(Boolean));
  $("quick-body").scrollTop = 0;
  collectionNote("quick-note");
  holdFocus(quickDialog);
}
function quickFooter(...items) {
  $("quick-actions").replaceChildren(...items.filter(Boolean));
  $("quick-actions").hidden = false;
}
function quickIssue(error) {
  if (!quickDialog.open) return;
  collectionNote("quick-note", error.message);
  $("quick-note").append(centerButton("Reload", () => openQuick(quick.scope)));
}
async function quickRequest(action, args = {}) {
  if (quick.busy) return;
  quick.busy = true;
  $("quick-close").disabled = true;
  const active = [...quickDialog.querySelectorAll("button:not(:disabled)")];
  active.forEach(b => b.disabled = true);
  try {
    const result = await api("/api/quick-review", {library_key:quick.library, version:quick.data?.version || "", action, ...args});
    quick.data = result;
    return result;
  } catch (error) {
    // A dropped reply could mean the change was saved. Recover from the server's session.
    active.forEach(b => b.disabled = false);
    quickIssue(error);
    if (action === "finish") $("quick-actions").replaceChildren(centerButton("Check saved choices", () => openQuick(quick.scope)));
  } finally {
    quick.busy = false;
    $("quick-close").disabled = false;
    holdFocus(quickDialog);
  }
}
async function openQuick(scope = "") {
  if (quick.busy) return;
  if (!quickDialog.open) quickDialog.showModal();
  quick.cache.clear();
  Object.assign(quick, {scope, index:0, library:state.home.source.key, data:null});
  quickPage("loading", centerText("Checking current suggestions…"));
  const data = await quickRequest("open");
  if (!data) return;
  if (data.items.length) {
    quick.scope = data.load_id;
    const index = data.items.findIndex(i => !i.choice);
    return index < 0 ? quickSummary() : quickCard(index);
  }
  if (data.activity_id && data.load_id === scope) return quickReceipt();
  quickStart();
}
function quickStart() {
  const load = state.home.loads?.find(l => l.id === quick.scope);
  const items = itemsInLoad(load), count = items.filter(i => i.kind === "suggested" && !i.later).length;
  const sizes = [10,25,50].map(size => centerButton("Up to " + size, async () => {
    if (await quickRequest("start", {size,load_id:quick.scope})) quickCard(0);
  }, size === 25 ? "primary" : ""));
  quickPage("start", h("h3", {}, "Choose a group size"),
    centerText(load ? loadName(load) : "All imports · " + count + " suggested"),
    centerText("Check the printed name and number against both scans. Only matching checklist entries with two clear scans can appear here."),
    h("div", {className:"quick-sizes"}, sizes),
    centerText("Mark the ones you recognize. Nothing is added to your catalog until you confirm the group."),
    homeLink("search", "Review inbox", "Check uncertain identities and scan conflicts separately", () => {
      quickDialog.close(); openInbox("groups",quick.scope);
    }));
}
function quickImages(item) {
  const cache = quick.cache;
  if (cache.has(item.version)) return cache.get(item.version);
  const work = api("/api/quick-review/scans", {library_key:quick.library,card_id:item.card_id,version:item.version})
    .then(async result => {
      const faces = {};
      await Promise.all(["front","back"].map(async side => {
        const image = h("img", {src:"data:image/jpeg;base64," + result[side].jpeg, alt:nice(side) + " of " + nice(item.player)});
        await image.decode();
        faces[side] = {image, box:result[side].box};
      }));
      return faces;
    });
  cache.set(item.version, work);
  work.catch(() => cache.delete(item.version));
  if (cache.size > 6) cache.delete(cache.keys().next().value);
  return work;
}
function quickFace(side, faces, item) {
  const {image, box} = faces[side], name = nice(side);
  const clue = side === "front" ? nice(item.front_name) : "#" + item.printed_number.replace(/^#/,"");
  const highlight = box && h("span", {className:"printed-box",style:"left:" + box.x*100 + "%;top:" + box.y*100 +
    "%;width:" + box.width*100 + "%;height:" + box.height*100 + "%"});
  const mount = h("span", {className:"printed-scan",style:"--ratio:" + image.naturalWidth/image.naturalHeight}, image, highlight);
  let crop;
  if (box) {
    // Show actual pixels from the reference next to the transcription, preserving the scan's aspect ratio.
    const w = image.naturalWidth, h0 = image.naturalHeight;
    const pad = Math.max(3, Math.round(h0 * box.height * .2));
    const x = Math.max(0,Math.floor(w * box.x) - pad), y = Math.max(0,Math.floor(h0 * box.y) - pad);
    const width = Math.min(w,Math.ceil(w * (box.x + box.width)) + pad) - x;
    const height = Math.min(h0,Math.ceil(h0 * (box.y + box.height)) + pad) - y;
    crop = h("canvas",{width,height,ariaLabel:"Enlarged " + (side === "front" ? "name" : "number")});
    crop.getContext("2d").drawImage(image,x,y,width,height,0,0,width,height);
  }
  return h("button", {type:"button",className:"clue-face",ariaLabel:"Enlarge " + name + " · " + clue,
    onclick:() => openLightbox(image.src, name + " · " + clue)}, h("span", {className:"scan-tray"},mount),
    h("span", {className:"clue-label"}, crop, h("small", {}, name), h("strong", {}, clue)));
}
async function quickCard(index) {
  if (quick.busy) return;
  const items = quick.data.items, item = items[index];
  if (!item) return;
  quick.index = index;
  const n = quickMarked().length;
  const previous = centerButton("Previous", () => quickCard(index-1));
  const next = centerButton("Next", () => quickCard(index+1));
  previous.disabled = index === 0;
  next.disabled = index + 1 >= items.length;
  const mark = centerButton("Mark match", () => quickChoose("confirm"), "primary");
  const tray = h("div", {className:"clue-pair"},centerText("Loading both sides…"));
  const status = item.choice === "confirm" ? "Marked as a match" : item.choice === "later" ? "Marked for later" : "";
  quickPage("card",
    h("div",{className:"walk-progress"},h("strong",{role:"status"},n + " of " + items.length + " marked"),
      h("progress",{value:n,max:items.length,ariaLabel:"Group progress"})),
    h("div", {className:"decision-title"}, h("div", {}, h("h3", {}, nice(item.player)), centerText(quickLabel(item))),
      h("strong",{},item.ungraded ? money(item.ungraded) + " raw" : "No price")),
    tray,
    h("div",{className:"flow-bar quick-browse"},previous,h("span", {}, (index+1) + " / " + items.length + " · " + item.card_id),next),
    status && h("div", {className:"flow-bar"},h("strong",{},status),centerButton("Clear mark", () => quickChoose(""))),
    h("small",{className:"decision-help"},h("span",{className:"key-hint"},"M marks a match · L saves for later · ← → browse"),
      h("span",{className:"swipe-hint"},"Swipe right to mark, left for later. Tap a scan to enlarge.")));
  quickFooter(centerButton("Review (" + n + ")", quickSummary), centerButton("Later", () => quickChoose("later")), mark);
  mark.disabled = true;
  const serial = quick.serial;
  let point;
  tray.ontouchstart = e => { point = e.touches.length === 1 ? e.touches[0] : null; };
  tray.ontouchmove = e => { if (e.touches.length > 1) point = null; };
  tray.ontouchend = e => {
    if (!point || !quick.ready || quick.serial !== serial) return;
    const dx = e.changedTouches[0].clientX - point.clientX, dy = e.changedTouches[0].clientY - point.clientY;
    if (Math.abs(dx) > 76 && Math.abs(dx) > 1.7 * Math.abs(dy)) quickChoose(dx > 0 ? "confirm" : "later");
  };
  try {
    const faces = await quickImages(item);
    if (quick.serial !== serial || !quickDialog.open) return;
    tray.replaceChildren(quickFace("front",faces,item), quickFace("back",faces,item));
    mark.disabled = false;
    quick.ready = true;
    for (const peek of items.slice(index+1,index+4)) quickImages(peek);
  } catch (error) {
    if (quick.serial === serial) tray.replaceChildren(centerText("Couldn’t load both scans. " + error.message),
      centerButton("Retry scans", () => quickCard(index)));
  }
}
async function quickChoose(choice) {
  if (quick.busy || secondClick || quick.page !== "card" || (choice === "confirm" && !quick.ready)) return;
  const index = quick.index, item = quick.data.items[index];
  const result = await quickRequest("mark", {card_id:item.card_id,choice});
  if (!result) return;
  if (!choice) return quickCard(index);
  const items = result.items;
  let next = items.findIndex((i,n) => n > index && !i.choice);
  if (next < 0) next = items.findIndex(i => !i.choice);
  return next < 0 ? quickSummary() : quickCard(next);
}
function quickSummary() {
  if (quick.busy) return;
  const items = quick.data.items, chosen = quickMarked();
  const yes = chosen.filter(i => i.choice === "confirm").length;
  const untouched = items.length - chosen.length;
  const list = h("div", {className:"decision-list"});
  for (const [i,item] of items.entries()) list.append(homeLink(item.choice ? "check" : "search", nice(item.player) + " · #" + item.card_number,
    item.card_id + " · " + (item.choice === "confirm" ? "Match" : item.choice ? "Later" : "Unmarked"), () => quickCard(i)));
  quickPage("summary", h("h3", {}, yes + (yes === 1 ? " match · " : " matches · ") + (chosen.length - yes) + " for later"),
    centerText("Select any card to review its scans or change its mark. " + (untouched ? untouched + " unmarked will stay in the inbox." :
      "One confirmation will save these choices.")), list, centerButton("Discard group…", quickDiscard));
  quickFooter(centerButton("Back to scans", () => quickCard(untouched ? items.findIndex(i => !i.choice) : quick.index)),
    !!chosen.length && centerButton("Confirm " + chosen.length + (chosen.length === 1 ? " choice" : " choices"), async () => {
      const choices = Object.fromEntries(chosen.map(i => [i.card_id,i.choice]));
      if (await quickRequest("finish", {choices})) {
        quick.cache.clear();
        quickReceipt();
        await refreshAfterSave("Choices saved");
      }
    },"primary"));
}
function quickDiscard() {
  quickPage("discard",h("h3",{},"Discard this group?"),centerText("The marks will be cleared on every device. All suggestions will remain in your inbox."));
  quickFooter(centerButton("Keep group", quickSummary),centerButton("Discard marks",async () => {
    if (await quickRequest("discard")) { quick.cache.clear(); quickStart(); }
  },"danger"));
}
function quickReceipt() {
  const result = quick.data;
  quickPage("receipt",h("h3", {}, cardsOf(result.confirmed.length) + " confirmed"),
    centerText(result.priced + " priced · " + result.later + " saved for later · " + result.remaining + " left in this group"),
    centerText("These choices were saved together. You can undo the group in Activity."),
    centerButton("Undo this group",async () => {
      if (quick.busy) return;
      quick.busy = true;
      try {
        await api("/api/activity/undo", {id:result.activity_id});
        quick.data = {version:"",items:[]};
        await refreshAfterSave("Group undone");
        quickStart();
        collectionNote("quick-note","Group undone. The previous suggestions are back.");
      } catch (error) { quickIssue(error); }
      finally { quick.busy = false; }
    }));
  quickFooter(centerButton("Review inbox", () => {quickDialog.close(); openInbox("groups",quick.scope);}),
    centerButton("Next group", quickStart, "primary"));
}
quickDialog.onkeydown = e => {
  if (quick.page !== "card" || e.altKey || e.ctrlKey || e.metaKey || e.repeat || $("lightbox").open ||
      e.target.matches?.("input,select,textarea,[contenteditable=true]")) return;
  const key = e.key.toLowerCase();
  const actions = {m:() => quickChoose("confirm"), l:() => quickChoose("later"),
    arrowleft:() => quickCard(quick.index-1), arrowright:() => quickCard(quick.index+1)};
  if (Object.hasOwn(actions,key)) { e.preventDefault(); actions[key](); }
};
quickDialog.oncancel = event => { if (quick.busy) event.preventDefault(); };
quickDialog.onclose = () => {
  quick.serial++;
  quick.cache.clear();
  if (quick.data && quick.library === state.home?.source?.key) refresh().catch(() => { refreshPending = true; });
};
$("quick-close").onclick = () => { if (!quick.busy) quickDialog.close(); };
$("tool-quick").onclick = () => openQuick();
