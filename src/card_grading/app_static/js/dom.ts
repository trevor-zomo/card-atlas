const SCAN_FACES = ["front", "back"] as const satisfies readonly ScanFace[];
function $<K extends keyof PageControls>(id: K): PageControls[K];
function $(id: "open-workbench" | "open-defects" | "aigrade-card"): HTMLButtonElement;
function $(id: string): HTMLElement;
function $(id: string): Element {return document.getElementById(id)!;}
type Revalidated<T> = {library: string; path: string; tag: string; data: T};
type PageChild = Node | string | number | boolean | null | undefined;
function errorMessage(error: unknown): string {
  if (error && typeof error === "object" && "message" in error && typeof error.message === "string")
    return error.message;
  return String(error);
}
type ButtonAction = (event: PointerEvent & {currentTarget: HTMLButtonElement}) => void;
type ElementProps<T> = Omit<Partial<T>, "style" | "oninput" | "onchange" | "onclick"> & {
  style?: string;
  onclick?: (event: PointerEvent & {currentTarget: T}) => void;
  oninput?: (event: Event & {target: T; currentTarget: T}) => void;
  onchange?: (event: Event & {target: T; currentTarget: T}) => void;
};
function h<K extends keyof HTMLElementTagNameMap>(
  tag: K, props?: ElementProps<HTMLElementTagNameMap[K]> | null,
  ...children: (PageChild | readonly PageChild[])[]
): HTMLElementTagNameMap[K];
function h(tag: string, props: object | null = null, ...children: (PageChild | readonly PageChild[])[]): HTMLElement {
  const node = Object.assign(document.createElement(tag), props || {});
  for (const child of children.flat()) {
    if (child != null && child !== false) node.append(typeof child === "object" ? child : String(child));
  }
  return node;
}
function errorStatus(error: unknown): number | undefined {
  return error && typeof error === "object" && "status" in error && typeof error.status === "number"
    ? error.status : undefined;
}
function isFormField(element: Element | null): element is FormField {
  return !!element && /^(INPUT|TEXTAREA|SELECT)$/.test(element.tagName);
}
