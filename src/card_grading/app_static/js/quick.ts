type QuickChoice = "" | "confirm" | "later";
interface QuickItem extends Printing {
  card_id: string; version: string; choice: QuickChoice; front_name: string; printed_number: string; ungraded: string;
}
interface QuickResult {
  version: string; items: QuickItem[]; load_id: string; activity_id?: string;
  confirmed?: string[]; priced?: number; later?: number; remaining?: number;
}
interface PrintedBox {x: number; y: number; width: number; height: number}
type PrintedScans = Record<ScanFace, {jpeg: string; box?: PrintedBox | null}>;
type QuickFace = {image: HTMLImageElement; box?: PrintedBox | null};
type QuickFaces = Record<ScanFace, QuickFace>;
interface QuickState {
  data: QuickResult | null; page: string; scope: string; library: string; index: number;
  busy: boolean; ready: boolean; serial: number; cache: Map<string, Promise<QuickFaces>>;
}

// A group belongs to the library. Only the review screen can apply the staged choices.
const quickDialog = $("quick-dialog");
const quick: QuickState = {data:null, scope:"", library:"", page:"", index:0, busy:false, ready:false, serial:0, cache:new Map()};
const quickMarked = () => (quick.data?.items || []).filter(i => i.choice);
const quickLabel = (item: QuickItem) => [item.year, nice(item.brand), "#" + item.card_number].join(" · ");
function quickPage(page: string, ...content: (HTMLElement | false | "")[]) {
  quick.page = page;
  quick.ready = false;
  quick.serial++;
  $("quick-close").textContent = quick.data?.items.length ? "Pause" : "Done";
  $("quick-actions").replaceChildren();
  $("quick-actions").hidden = true;
  $("quick-body").replaceChildren(...content.filter((node): node is HTMLElement => !!node));
  $("quick-body").scrollTop = 0;
  collectionNote("quick-note");
  holdFocus(quickDialog);
}
function quickFooter(...items: (HTMLElement | false)[]) {
  $("quick-actions").replaceChildren(...items.filter((node): node is HTMLElement => !!node));
  $("quick-actions").hidden = false;
}
function quickIssue(error: unknown) {
  if (!quickDialog.open) return;
  collectionNote("quick-note", errorMessage(error));
  $("quick-note").append(centerButton("Reload", () => openQuick(quick.scope)));
}
async function quickRequest(action: string, args: object = {}) {
  if (quick.busy) return;
  quick.busy = true;
  $("quick-close").disabled = true;
  const active = [...quickDialog.querySelectorAll<HTMLButtonElement>("button:not(:disabled)")];
  active.forEach(b => b.disabled = true);
  try {
    const result: QuickResult = await api("/api/quick-review", {library_key:quick.library, version:quick.data?.version || "", action, ...args});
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
async function showQuick(scope = "") {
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
function quickImages(item: QuickItem): Promise<QuickFaces> {
  const cache = quick.cache;
  const cached = cache.get(item.version);
  if (cached) return cached;
  const request: Promise<PrintedScans> = api("/api/quick-review/scans", {library_key:quick.library,card_id:item.card_id,version:item.version});
  const work = request.then(async result => {
    const [front, back] = await Promise.all(SCAN_FACES.map(async side => {
      const image = h("img", {src:"data:image/jpeg;base64," + result[side].jpeg, alt:nice(side) + " of " + nice(item.player)});
      await image.decode();
      return {image, box:result[side].box};
    }));
    if (!front || !back) throw new Error("Both sides are required.");
    return {front, back};
  });
  cache.set(item.version, work);
  work.catch(() => { if (cache.get(item.version) === work) cache.delete(item.version); });
  if (cache.size > 6) cache.delete(cache.keys().next().value!);
  return work;
}
function quickFace(side: ScanFace, faces: QuickFaces, item: QuickItem) {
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
    crop.getContext("2d")?.drawImage(image,x,y,width,height,0,0,width,height);
  }
  return h("button", {type:"button",className:"clue-face",ariaLabel:"Enlarge " + name + " · " + clue,
    onclick:() => openLightbox(image.src, name + " · " + clue)}, h("span", {className:"scan-tray"},mount),
    h("span", {className:"clue-label"}, crop, h("small", {}, name), h("strong", {}, clue)));
}
async function quickCard(index: number) {
  if (quick.busy || !quick.data) return;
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
  let point: Touch | undefined | null;
  tray.ontouchstart = e => { point = e.touches.length === 1 ? e.touches[0] : null; };
  tray.ontouchmove = e => { if (e.touches.length > 1) point = null; };
  tray.ontouchend = e => {
    if (!point || !e.changedTouches[0] || !quick.ready || quick.serial !== serial) return;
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
    if (quick.serial === serial) tray.replaceChildren(centerText("Couldn’t load both scans. " + errorMessage(error)),
      centerButton("Retry scans", () => quickCard(index)));
  }
}
async function quickChoose(choice: QuickChoice) {
  if (quick.busy || secondClick || quick.page !== "card" || (choice === "confirm" && !quick.ready)) return;
  const index = quick.index, item = quick.data?.items[index];
  if (!item) return;
  const result = await quickRequest("mark", {card_id:item.card_id,choice});
  if (!result) return;
  if (!choice) return quickCard(index);
  const items = result.items;
  let next = items.findIndex((i,n) => n > index && !i.choice);
  if (next < 0) next = items.findIndex(i => !i.choice);
  return next < 0 ? quickSummary() : quickCard(next);
}
function quickSummary() {
  if (quick.busy || !quick.data) return;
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
  if (!result?.activity_id || !result.confirmed) return quickIssue(new Error("No saved choices returned. Reload the review."));
  quickPage("receipt",h("h3", {}, cardsOf(result.confirmed.length) + " confirmed"),
    centerText(result.priced + " priced · " + result.later + " saved for later · " + result.remaining + " left in this group"),
    centerText("These choices were saved together. You can undo the group in Activity."),
    centerButton("Undo this group",async () => {
      if (quick.busy) return;
      quick.busy = true;
      try {
        await api("/api/activity/undo", {id:result.activity_id});
        quick.data = {version:"",items:[],load_id:""};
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
      (e.target instanceof Element && e.target.matches?.("input,select,textarea,[contenteditable=true]"))) return;
  const key = e.key.toLowerCase();
  const actions: Record<string, () => void> = {m:() => quickChoose("confirm"), l:() => quickChoose("later"),
    arrowleft:() => quickCard(quick.index-1), arrowright:() => quickCard(quick.index+1)};
  if (Object.hasOwn(actions,key)) { e.preventDefault(); actions[key]?.(); }
};
quickDialog.oncancel = event => { if (quick.busy) event.preventDefault(); };
quickDialog.onclose = () => {
  quick.serial++;
  quick.cache.clear();
  if (quick.data && quick.library === state.home?.source?.key) refresh().catch(() => { refreshPending = true; });
};
$("quick-close").onclick = () => { if (!quick.busy) quickDialog.close(); };
