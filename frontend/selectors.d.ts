// Dynamic controls in CardAtlas. Literal selectors follow the same convention as lib.dom.
interface Window { webkitAudioContext?: typeof AudioContext }
type FormField = HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement;
type FormControl = FormField | HTMLButtonElement;
interface AtlasSelectors {
  "a, button, input, select, summary, textarea": HTMLElement;
  ".view": HTMLElement;
  ".lane": HTMLElement;
  "#detail [data-field]": FormField;
  "#tabs button": HTMLButtonElement;
  "#viewmode button": HTMLButtonElement;
  ".view:not([hidden]) button.card": HTMLButtonElement;
  "button:not(:disabled)": HTMLButtonElement;
  "button:enabled,input:enabled,select:enabled,textarea:enabled": FormControl;
  "button, input, select": FormControl;
  "button,input": FormControl;
  "#failedlist button, #failedlist input": FormControl;
  "#from-photos button:not(#upload)": HTMLButtonElement;
  "[data-storage-command]": HTMLButtonElement;
  "[data-session-action]": FormControl;
  "[data-read]": HTMLButtonElement;
  '[data-read="rescan"]': HTMLButtonElement;
  '[data-decision="confirm"]': HTMLButtonElement;
  '[data-layer="recovery"]': HTMLButtonElement;
  '[aria-pressed="true"]': HTMLButtonElement;
  ".current-side .scan-wrap": HTMLButtonElement;
  ".texture-prev": HTMLButtonElement;
  ".texture-next": HTMLButtonElement;
  ".line-prev": HTMLButtonElement;
  ".line-next": HTMLButtonElement;
  ".wb-prior": HTMLButtonElement;
  ".wb-after": HTMLButtonElement;
}
interface ParentNode {
  querySelector<K extends keyof AtlasSelectors>(selector: K): AtlasSelectors[K] | null;
  querySelectorAll<K extends keyof AtlasSelectors>(selector: K): NodeListOf<AtlasSelectors[K]>;
}
interface Element {
  closest<K extends keyof AtlasSelectors>(selector: K): AtlasSelectors[K] | null;
}
