type PullAction = "pull" | "return" | "add" | "remove" | "reset";
type StorageRender = (body: HTMLElement, actions: HTMLElement, data: StorageSnapshot, options: StorageOptions) => void;

function showStorage(page = "boxes", options: StorageOptions = {}) {
  if (storageFlow.busy || !state.home?.storage) return;
  storageFlow.stack = [];
  storagePage(page,options);
}
function storagePage(page: string, options: StorageOptions = {}, back = false) {
  const flow = storageFlow;
  if (flow.busy) return;
  if (storageDialog.open && !back) flow.stack.push([flow.page,flow.options,$("storage-body").scrollTop]);
  Object.assign(flow,{page,options:{...options},displayed:"",receipt:null});
  if (!storageDialog.open) storageDialog.showModal();
  flowNote(flow,"");
  refreshStorage();
}
function storageBack() {
  if (storageFlow.busy) return;
  const entry = storageFlow.stack.pop();
  if (!entry) return storageDialog.close();
  storagePage(entry[0],entry[1],true);
  $("storage-body").scrollTop = entry[2];
}
function renderOpenStorage() {
  const data = state.home?.storage, flow = storageFlow;
  if (!storageDialog.open || flow.busy) return;
  if (!data) return storageDialog.close();
  recoveredReceipt(flow);
  const hand = (flow.page === "hand" || flow.page === "card") ? flow.options?.cid : "";
  const handItem = hand ? state.home?.inbox?.items?.find(i => i.card_id === hand) : undefined;
  const handIdentity = hand ? identityQueue().items.find(i => i.card_id === hand) : undefined;
  const key = JSON.stringify([state.jobs?.revision, disconnected(),
    hand && [sharedScanEntries(hand), handItem?.kind, handItem?.version,
      handIdentity?.status, handIdentity?.version,
      handItem?.target_id && [centerCards().get(handItem.target_id)?.edit_version,
        sharedScanEntries(handItem.target_id),
        identityQueue().items.some(i => i.card_id === handItem.target_id)]]]);
  if (flow.displayed && (flow.displayed === key || flow.page === "move")) {
    if (flow.page === "move") gateStorage();
    return;
  }
  const body = $("storage-body"), actions = $("storage-actions");
  const scroll = body.scrollTop;
  const search = document.activeElement?.id === "storage-search";
  const fresh = !flow.displayed;
  flow.displayed = key;
  ++flow.serial;
  body.replaceChildren();
  actions.replaceChildren();
  const titles: Record<string, string> = {boxes:"Boxes & binders",find:"Find a card",card:"Find this card",
    move:"Move cards",pulls:"Pull list",hand:"Check in hand",walk:"Walk through box"};
  $("storage-title").textContent = titles[flow.page] || titles.boxes!;
  $("storage-close").textContent = flow.page === "walk" ? "Pause" : flow.page === "move" ? "Cancel" : "Done";
  const renderers: Record<string, StorageRender> = {boxes:storageBoxes,find:storageFind,card:storageCard,move:storageMove,pulls:storagePulls,walk:storageWalk,hand:storageHand};
  (renderers[flow.page] || storageBoxes)(body,actions,data,flow.options);
  if (flow.stack.length && !["move","hand"].includes(flow.page)) actions.append(centerButton("Back", storageBack));
  gateStorage();
  actions.hidden = !actions.children.length;
  body.scrollTop = fresh || flow.page === "walk" ? 0 : scroll;
  if (search && $("storage-search")) $("storage-search").focus();
}
function storageCommand(label: string, action: ButtonAction, style = "") {
  const button = centerButton(label,action,style);
  button.dataset.storageCommand = "true";
  return button;
}
function gateStorage() {
  const offline = disconnected();
  for (const button of storageDialog.querySelectorAll<HTMLButtonElement>("[data-storage-command]")) button.disabled = offline;
  const note = $("storage-note");
  if (offline && !note.textContent) {
    flowNote(storageFlow,"Reconnect to save changes.");
    note.append(centerButton("Retry", () => tick(true)));
  } else if (!offline && note.textContent.startsWith("Reconnect to save changes.")) flowNote(storageFlow,"");
}
function storageBoxes(body: HTMLElement, actions: HTMLElement, data: StorageSnapshot) {
  body.append(h("div", {className:"continue-links"},
    centerButton("Find a card", () => storagePage("find")),centerButton("Pull list", () => storagePage("pulls"))),
    centerText("Cards start in scan order. Move them to record their current box, row, divider or binder page."));
  const cards = centerCards();
  for (const place of data.containers) {
    const group = place.card_ids.map(id => cards.get(id)).filter(card => card !== undefined);
    const count = group.filter(c => c.location.custom).length;
    body.append(h("div", {className:"storage-container"},
      homeLink("library",containerName(place),cardsOf(group.length) + (count ? " · " + count + " assigned" : " · Scan order"),
        () => storagePage("find",{container:place.id})),
      h("div", {className:"continue-links"}, centerButton("Browse", () => showCardGroup(place.card_ids,containerName(place),"storage")),
        centerButton("Walk through", () => storagePage("pulls",{container:place.id})),
        centerButton("Print label", () => printLabels([place])))));
  }
  if (data.containers.length) actions.append(centerButton("Print all labels", () => printLabels(data.containers)));
}
function storageChoice(label: string, options: [string, string][], current: string | undefined, changed: (value: string) => void) {
  const field = h("select", {ariaLabel:label}, options.map(([value,title]) => h("option", {value},title)));
  field.value = current || "";
  field.onchange = () => changed(field.value);
  return field;
}
function storageContainerField(data: StorageSnapshot, options: StorageOptions, change: () => void) {
  const places = data.containers.map<[string, string]>(c => [c.id,containerName(c)]);
  if (options.container && !places.some(([id]) => id === options.container)) places.push([options.container,"Storage has changed"]);
  return storageChoice("Storage location",[["","All locations"],...places],options.container,value => {
    options.container = value; change();
  });
}
function physicalRow(card: CardView, subtitle = "", action: ButtonAction = () => storagePage("card",{cid:card.card_id})) {
  return h("button", {className:"change-row physical-row",type:"button",onclick:action},
    card.front_file ? h("img", {loading:"lazy",alt:"",src:imageUrl(card,"front",144)}) : collectionIcon("scan"),
    h("span", {className:"change-copy"},h("strong", {}, cardTitle(card)),h("small", {},cardLocation(card)),
      subtitle && h("small", {},subtitle)), collectionIcon("next"));
}
function storageFind(body: HTMLElement, actions: HTMLElement, data: StorageSnapshot, options: StorageOptions) {
  const cards = centerCards(), list = h("div", {className:"storage-list"});
  const search = h("input", {type:"search",id:"storage-search",placeholder:"Player, #number, card ID or location",
    ariaLabel:"Find a card",value:options.query || ""});
  const matches = () => {
    const words = (options.query || "").trim().toLowerCase().split(/\s+/);
    const rows = data.containers.filter(c => !options.container || c.id === options.container)
      .flatMap(c => c.card_ids).map(id => cards.get(id)).filter((c): c is CardView => !!c && words.every(word => word.startsWith("#") ?
        numberKey(c.card_number) === numberKey(word) :
        [c.player,c.card_code,c.card_id,c.team,c.year,c.brand,c.card_number,cardLocation(c)]
          .some(value => (value || "").toLowerCase().includes(word))));
    list.replaceChildren(centerText(rows.length ? cardsOf(rows.length) + " in storage order" : "No matching cards."));
    const more = (start: number) => {
      for (const c of rows.slice(start,start+36)) list.append(physicalRow(c,[nice(c.brand),c.year,copyName(c)].filter(Boolean).join(" · ")));
      if (rows.length > start+36) list.append(centerButton("Show more", e => { e.currentTarget.remove(); more(start+36); }));
    };
    more(0);
  };
  search.oninput = () => { options.query = search.value; matches(); };
  body.append(h("div", {className:"storage-fields"}, search, storageContainerField(data,options,matches)),list);
  matches();
}
function showPhysicalCard(card: CardView) {
  if (inboxDialog.open) inboxDialog.close();
  storageDialog.close();
  openDetail(card.card_id,[card.card_id]);
}
function physicalHeading(card: CardView) {
  const title = cardTitle(card);
  const details = [card.year,nice(card.brand),copyName(card),title !== card.card_id && card.card_id].filter(Boolean);
  return h("div", {className:"physical-heading"},h("h3", {},title),
    details.length > 0 && h("p", {className:"center-note"}, details.map(text => h("span", {}, text))));
}
function storageCard(body: HTMLElement, actions: HTMLElement, data: StorageSnapshot, {cid = ""}: StorageOptions) {
  const card = centerCards().get(cid);
  const box = data.containers.find(c => c.card_ids.includes(cid));
  if (!card || !box) return body.append(centerText("This copy changed. Resolve its match or open the original."));
  const index = box.card_ids.indexOf(cid);
  const copies = data.copies.find(g => g.card_ids.includes(cid));
  const pull = data.pulls.find(p => p.card_id === cid);
  const item = state.home?.inbox?.items?.find(i => i.card_id === cid);
  const shared = (item && sharedScan(item)) || hasSharedScan(card);
  body.append(physicalHeading(card),
    h("div", {className:"shelf-label"},cardLocation(card),
      !card.location?.custom && h("small", {}, "Based on the original scan order.")),
    scanPair(card),
    h("div", {className:"continue-links"}, centerButton("Open card", () => showPhysicalCard(card)),
      state.home.grading_center && !shared && !isRescan(card) && centerButton("Inspect & compare grades", () => openGradingCenter(cid)),
      item && centerButton(reviewName(item.kind), () => {
        storageDialog.close();
        if (item.kind === "match") return showPair(card);
        openInbox("review","",item.later ? "later" : item.kind,cid);
      }),
      storageCommand(pull?.kinds.includes("personal") ? "Remove my pick" : "Add to pull list",
        () => changePull(card,pull,pull?.kinds.includes("personal") ? "remove" : "add"))));
  if (pull) body.append(centerText([pullStates[pull.state],pullReasons(pull)].join(" · ")));
  const neighbors = cardsFor([box.card_ids[index-1],box.card_ids[index+1]].filter((id): id is string => !!id));
  if (neighbors.length) body.append(h("h3", {}, "Nearby in storage"),
    ...neighbors.map(c => physicalRow(c,(c.card_id === box.card_ids[index-1] ? "Previous card" : "Next card") + " · " + c.card_id,
      () => storagePage("card",{cid:c.card_id},true))));
  if (copies) {
    const leaders = comparableLeaders(copies);
    const lead = leaders.length === 1 ? leaders[0] : "";
    const n = copies.measured;
    body.append(h("h3", {}, "Compare physical copies"),
      centerText(!leaders.length ? "More measurements are needed before comparing limits." :
        (lead ? "Highest measured limit · " + lead : "Tied for highest measured limit") + " · " + copies.limit +
        " across " + n + " measured copies. A scan limit is an upper bound."));
    const blocked = new Set(state.home.inbox.items.map(i => i.card_id));
    for (const c of cardsFor(copies.card_ids)) {
      const limit = c.grade_review?.ceiling;
      const compare = blocked.has(c.card_id) || aiGradingPaused(c) || c.grade_review?.conflict ? "Needs review before comparing" :
        limit == null ? "No measured limit" : [leaders.includes(c.card_id) && (lead ? "Highest" : "Tied"),
          c.grade_review?.limiter || "Limit " + limit].filter(Boolean).join(" · ");
      const note = [c.card_id === cid && "This copy",c.card_id,compare].filter(Boolean).join(" · ");
      body.append(physicalRow(c,note,() => storagePage("card",{cid:c.card_id},true)));
    }
    body.append(centerButton("Compare side by side", () => showPair(card,cardsFor(copies.card_ids.filter(id => id !== cid)))));
  }
  const origin = card.load_size ? "Position " + card.position + " · " + card.load_place + " of " + card.load_size +
    " in original load · " + scannedAt(card) : unverifiedStack;
  body.append(centerText("Original scan · " + card.batch + " · " + origin));
  if (pull) {
    const next = ({waiting:["Mark pulled","pull"],pulled:["Mark returned","return"],returned:["Pull again","reset"]} as const)[pull.state];
    actions.append(storageCommand(next[0], () => changePull(card,pull,next[1])));
  }
  actions.append(centerButton("Move card", () => storagePage("move",{ids:[cid]}),"primary"));
}

function reloadMove() {
  const draft: Record<string, string | undefined> = {mode:$("storage-body").querySelector("select")?.value};
  for (const field of $("storage-body").querySelectorAll("input")) draft[field.id] = field.value;
  storageFlow.displayed = "";
  refreshStorage();
  const mode = $("storage-body").querySelector("select");
  if (!mode) return;
  mode.value = draft.mode || "";
  mode.onchange?.(new Event("change"));
  for (const field of $("storage-body").querySelectorAll("input")) field.value = draft[field.id] || "";
  flowNote(storageFlow,"Check the current locations, then save your move again.");
}
function storageMove(body: HTMLElement, actions: HTMLElement, data: StorageSnapshot, {ids = []}: StorageOptions) {
  const cards = cardsFor(ids), selection = freezeCards(ids);
  if (!ids.length || cards.length !== ids.length || cards.some(isRescan))
    return body.append(centerText("This selection changed. Choose the physical cards again."));
  const single = cards.length === 1;
  const current = single ? cards[0]?.location : undefined;
  const values: Partial<StoredLocation> = current || {};
  $("storage-title").textContent = single ? "Move card" : "Move " + cardsOf(cards.length);
  const fields: Record<string, HTMLInputElement> = {};
  const field = (key: "box" | "row" | "divider" | "binder" | "page" | "slot", label: string, number = false) => {
    const input = h("input", {type:"text", value:values[key] || "", maxLength:number ? 7 : 60,
      inputMode:number ? "numeric" : "text", autocomplete:"off", id:"location-" + key});
    fields[key] = input;
    const options = data.containers.filter(box => box.kind === key);
    if (options.length) input.setAttribute("list","existing-" + key);
    return h("label", {},label,input,!!options.length && h("datalist",{id:"existing-" + key},
      options.map(box => h("option",{value:box.name}))));
  };
  const box = h("div", {className:"storage-fields"},field("box","Box"),field("row","Row"),field("divider","Divider"));
  const binder = h("div", {className:"storage-fields"},field("binder","Binder"),field("page","Page",true));
  const choose = (value: string) => {box.hidden = value !== "box"; binder.hidden = value !== "binder";};
  const mode = storageChoice("Storage type",[["box","Box"],["binder","Binder"]],current?.binder ? "binder" : "box",choose);
  choose(mode.value);
  body.append(h("h3", {}, single ? centerCardLabel(cards[0]!) : cardsOf(cards.length) + " selected"),
    centerText(single ? "Currently in " + cardLocation(cards[0]) : "Moves in selection order. Enter a starting slot to number the cards consecutively."),
    h("div", {className:"location-form"},h("label", {}, "Store in",mode),box,binder,
      field("slot",single ? "Slot (optional)" : "First slot (optional)",true)),
    centerText("Only the physical location changes. The import, position and saved scans stay the same."));
  if (!single) {
    const preview = h("details", {}, h("summary", {}, "Check selected cards"));
    for (const c of cards) preview.append(centerText(centerCardLabel(c) + " · " + cardLocation(c)));
    body.append(preview);
  }
  function move(reset: boolean) {
    const keys = mode.value === "binder" ? ["binder","page","slot"] : ["box","row","divider","slot"];
    const location = Object.fromEntries(keys.map(key => [key,fields[key]!.value.trim()]));
    if (!reset && !location[mode.value]) return flowNote(storageFlow,"Enter a " + mode.value + " name.");
    return saveFlow<ReviewReply>(storageFlow, () => confirmCards("/api/storage/move",selection,ids,reset ? {reset:true} : {location}),
      result => {
        const previous = storageFlow.stack.pop();
        storageFlow.page = previous?.[0] || "boxes";
        storageFlow.options = previous?.[1] || {};
        if (!single) toggleSelectMode(false);
        return result.changed ? (reset ? "Original storage restored." : cardsOf(result.changed) + " moved.") : "Location unchanged.";
      });
  }
  if (cards.some(c => c.location?.custom)) actions.append(storageCommand("Use scan order", () => move(true)));
  actions.append(storageCommand(single ? "Save location" : "Move selected cards", () => move(false),"primary"));
}

function changePull(card: CardView, pull: StoragePull | undefined, action: PullAction, advance = false) {
  return saveFlow<ReviewReply>(storageFlow, () => savePull(card,pull,action), () => {
    if (advance) storageFlow.options.offset = 0;
    return ({pull:"Pulled",return:"Returned",add:"Added to my picks",remove:"Removed from my picks",reset:"Reopened"})[action] +
      " · " + cardTitle(card);
  });
}
function pullRows(data: StorageSnapshot, options: StorageOptions) {
  let set: Set<string> | undefined;
  if (options.container) set = new Set(data.containers.find(c => c.id === options.container)?.card_ids || []);
  if (options.scope) {
    const load = state.home.loads.find(l => l.id === options.scope);
    set = new Set((load?.card_ids || []).filter(id => !set || set.has(id)));
  }
  return data.pulls.filter(p => (!set || set.has(p.card_id)) && (!options.kind || p.kinds.some(kind => kind === options.kind)));
}
function pullSummary(list: StoragePull[]) {
  return Object.entries(pullStates).map(([key,label]) => list.filter(p => p.state === key).length + " " + label.toLowerCase()).join(" · ");
}
function storagePulls(body: HTMLElement, actions: HTMLElement, data: StorageSnapshot, options: StorageOptions) {
  const redraw = () => { storageFlow.displayed = ""; refreshStorage(); };
  const filter = (key: "kind" | "status", label: string, all: string, choices: Record<string, string>) => storageChoice(label,[["",all],...Object.entries(choices)],options[key],
    value => { options[key] = value; redraw(); });
  const load = state.home.loads.find(l => l.id === options.scope);
  if (options.scope) body.append(homeLink("history",load ? loadName(load) : "Import unavailable","Show all imports",() => {
    options.scope = ""; redraw();
  }));
  body.append(h("div",{className:"pull-filters"},storageContainerField(data,options,redraw),
    filter("kind","Reason","All reasons",pullKinds),filter("status","Progress","All stages",pullStates)));
  const rows = pullRows(data,options);
  const shown = rows.filter(r => !options.status || r.state === options.status);
  body.append(centerText(pullSummary(rows)), h("h3", {}, shown.length ? cardsOf(shown.length) + " in storage order" : "No pulls here"));
  const cards = centerCards();
  const list = h("div", {className:"storage-list"});
  const more = (start: number) => {
    for (const p of shown.slice(start,start+36)) {
      const card = cards.get(p.card_id);
      if (card) list.append(physicalRow(card,pullStates[p.state] + " · " + pullReasons(p)));
    }
    if (shown.length > start+36) list.append(centerButton("Show more",e => {e.currentTarget.remove();more(start+36);}));
  };
  more(0);
  body.append(list);
  if (!shown.length) body.append(centerText("Use Find this card to add a personal pick. Cards that need attention also appear automatically."));
  const walk = (mode: string) => storagePage("walk",{...options,status:mode,offset:0});
  if (shown.some(p => p.state === "waiting")) actions.append(centerButton("Walk through box", () => walk("waiting"),"primary"));
  if (shown.some(p => p.state === "pulled")) actions.append(centerButton("Return cards", () => walk("pulled")));
  if (shown.length) actions.append(centerButton("Print pull sheet", () => printPulls(shown)));
}
function storageWalk(body: HTMLElement, actions: HTMLElement, data: StorageSnapshot, options: StorageOptions) {
  const rows = pullRows(data,options), pending = rows.filter(p => p.state === options.status);
  const returning = options.status === "pulled";
  $("storage-title").textContent = returning ? "Return cards" : "Walk through box";
  body.append(h("div", {className:"walk-progress"},h("strong", {role:"status"}, pending.length + " left to " + (returning ? "return" : "pull")),
    h("progress", {max:rows.length || 1,value:rows.length - pending.length,ariaLabel:"Walk progress"})));
  if (!pending.length) {
    body.append(h("div",{className:"collection-empty"}, collectionIcon("check"),
      h("h3", {}, returning ? "Cards returned" : "Pulls complete"), centerText(pullSummary(rows))));
    if (!returning && rows.some(p => p.state === "pulled"))
      actions.append(centerButton("Return cards", () => storagePage("walk",{...options,status:"pulled",offset:0},true),"primary"));
    return;
  }
  const index = (options.offset || 0) % pending.length, pull = pending[index]!, card = centerCards().get(pull.card_id);
  if (!card) return body.append(centerText("The list changed. Reload to continue."));
  const reason = state.home.inbox.items.find(i => i.card_id === pull.card_id);
  body.append(h("div", {className:"shelf-label"},cardLocation(card)),
    physicalHeading(card),scanPair(card),
    centerText([reason && reviewName(reason.kind),card.set_aside && card.kept_apart !== "yes" && setAsideReason(card),
      pull.kinds.includes("rescan") && "Rescan",pull.kinds.includes("submit") && "PSA queue",
      pull.kinds.includes("personal") && "My pick"].filter(Boolean).join(" · ") || "Return to storage"),
    centerButton("Nearby cards & location", () => storagePage("card",{cid:card.card_id})));
  actions.append(storageCommand(returning ? "Check in hand" : "Pull & review", async () => {
    if (!returning) await changePull(card,pull,"pull",true);
    if (storageDialog.open && data.pulls && state.home?.storage?.pulls.some(p => p.card_id === card.card_id && p.state === "pulled"))
      storagePage("hand",{cid:card.card_id,returning});
  },"primary"));
  actions.append(storageCommand(returning ? "Mark returned" : "Mark pulled",
    () => changePull(card,pull,returning ? "return" : "pull",true)));
  if (pending.length > 1) actions.append(centerButton("Skip for now", () => {
    options.offset = index+1; flowNote(storageFlow,""); storageFlow.displayed = ""; refreshStorage();
  }));
}
function storageHand(body: HTMLElement, actions: HTMLElement, data: StorageSnapshot, {cid = "", returning}: StorageOptions) {
  const card = centerCards().get(cid), held = data.pulls.find(p => p.card_id === cid && p.state === "pulled");
  const item = state.home?.inbox?.items?.find(i => i.card_id === cid);
  const next = centerButton(returning ? "Back to returns" : "Next card", storageBack, "primary");
  if (!card || !held) {
    body.append(centerText("This copy is no longer marked as pulled. Continue with the next card."));
    actions.append(next); return;
  }
  const identity = identityQueue().items.find(i => i.card_id === cid);
  body.append(h("div",{className:"shelf-label"},cardLocation(card)),physicalHeading(card));
  if (item?.kind === "duplicate") {
    const compare = h("div",{className:"repair-controls"});
    compareDuplicate(body,compare,card,centerCards().get(item.target_id),storageFlow);
    body.append(compare);
  } else {
    body.append(scanPair(card),centerText(item?.reason || "Compare the scans with the card you’re holding."));
  }
  const controls = h("div",{className:"hand-tools"});
  const shared = (item && sharedScan(item)) || (identity && sharedScan(identity)) || hasSharedScan(card);
  if (item?.kind === "match" || isRescan(card)) {
    controls.append(centerButton("Compare scans", () => showPair(card)));
  } else {
    controls.append(centerButton("Compare & repair",() => openRepairs(cid,shared ? "pair" : item?.kind)));
    if (!shared) {
      controls.append(centerButton("Prepare rescan", () => showRescanSetup(card)));
      if (identity) controls.append(centerButton("Verify identity",() =>
        openIdentities(identity.status === "later" ? "later" : "active",cid)));
      if (state.home.grading_center && card.card_code)
        controls.append(centerButton("Inspect for grading",() => openGradingCenter(cid)));
    }
  }
  if (item && !item.later) controls.append(storageCommand("Review later",async () => {
    let saved = false;
    await saveFlow<ReviewReply>(storageFlow,() => api("/api/inbox",{library_key:state.home.source.key,card_id:cid,
      action:"later",version:item.version}),() => {saved = true; return "Saved for later.";});
    if (saved && storageDialog.open) storageBack();
  }));
  body.append(controls,centerText("This card stays on the return list until you put it back."));
  actions.append(storageCommand("Return & continue",async () => {
    await changePull(card,held,"return");
    if (storageDialog.open && !state.home.storage.pulls.some(p => p.card_id === cid && p.state === "pulled")) storageBack();
  }),next);
}
function printStorage(text: string, nodes: HTMLElement[], classes: string) {
  const paper = $("storage-paper");
  paper.className = classes;
  paper.replaceChildren(h("h1", {},text),...nodes);
  document.body.classList.add("printing-storage");
  window.addEventListener("afterprint", () => {
    document.body.classList.remove("printing-storage");
    paper.replaceChildren();
  }, {once:true});
  window.print();
}
function printLabels(containers: StorageContainer[]) {
  const cards = centerCards();
  printStorage("Storage labels",containers.map(box => {
    const contents = box.card_ids.map(id => cards.get(id)).filter(card => card !== undefined);
    const details = [...new Set(contents.map(c => c.location.divider || (c.card_code && c.year && c.brand && c.year + " " + nice(c.brand))).filter(Boolean))];
    return h("section", {},h("h2", {},containerName(box)),h("strong", {},cardsOf(contents.length)),
      h("p", {},details.slice(0,4).join(" · ") + (details.length > 4 ? " and more" : "")), h("small", {},state.home.source.name));
  }),"box-labels");
}
function printPulls(pulls: StoragePull[]) {
  const cards = centerCards();
  const rows = pulls.map(p => {
    const card = cards.get(p.card_id);
    if (!card) return h("tr", {}, h("td", {colSpan:3}, p.card_id + " · Card unavailable"));
    const check = (label: string, on: boolean) => h("span", {}, h("i", {}, on ? "✓" : ""),label);
    return h("tr", {},
      h("td", {},h("b", {},cardLocation(card)),h("small", {},card.card_id)),
      h("td", {},h("b", {},[nice(card.player) || "Unidentified",card.card_number && "#" + card.card_number].filter(Boolean).join(" ")),
        h("small", {},card.card_code ? [card.year,nice(card.brand),copyName(card)].filter(Boolean).join(" · ") : "Check identity")),
      h("td", {},pullReasons(p)),
      h("td", {},check("Pull",p.state !== "waiting"),check("Return",p.state === "returned")));
  });
  const header = h("thead", {},h("tr", {},["Location","Card","Reason","Status"].map(text => h("th", {},text))));
  printStorage("Pull list · " + state.home.source.name + " · " + cardsOf(pulls.length),
    [h("table", {},header,h("tbody", {},rows))],"printed-pulls");
}

$("storage-close").onclick = () => {
  if (storageFlow.page === "move") storageBack();
  else storageDialog.close();
};
storageDialog.oncancel = event => { if (storageFlow.busy) event.preventDefault(); };
storageDialog.onclose = () => { if (!storageDialog.open) { storageFlow.stack = []; ++storageFlow.serial; } };
