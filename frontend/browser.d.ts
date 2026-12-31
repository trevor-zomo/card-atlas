// Browser contracts provided by the classic scripts during the TypeScript migration.
interface AtlasState {
  sets?: CollectionSet[];
  cards: WireCard[];
  home?: {source?: {key?: string}};
}
declare let state: AtlasState;
interface PageControls {
  "guide": HTMLDialogElement;
  "guide-search": HTMLInputElement;
  "guide-grade": HTMLSelectElement;
  "set-search": HTMLInputElement;
  "set-order": HTMLSelectElement;
  "missing": HTMLDialogElement;
  "missing-search": HTMLInputElement;
  "missingcopy": HTMLButtonElement;
  "missingsave": HTMLButtonElement;
}
declare function $<K extends keyof PageControls>(id: K): PageControls[K];
declare function $(id: string): HTMLElement;
type PageChild = Node | string | number | boolean | null | undefined;
type ElementProps<T> = Omit<Partial<T>, "style"> & {style?: string};
declare function h<K extends keyof HTMLElementTagNameMap>(
  tag: K, props: ElementProps<HTMLElementTagNameMap[K]> | null,
  ...children: (PageChild | readonly PageChild[])[]
): HTMLElementTagNameMap[K];
declare function money(value: string | number | undefined): string;
declare function showCards(filter: string, search?: string, batch?: string, sort?: string,
                           set?: GuideLabel & {name: string} & SetSubset): void;
declare function libraryPrompt(title: string, description: string, label?: string, action?: () => void): HTMLElement;
type Revalidated<T> = {library: string; path: string; tag: string; data: T};
declare function requestJSON<T>(path: string, init: RequestInit, cache: {entry: Revalidated<T> | null},
                                decode: (response: Response) => Promise<T>): Promise<T>;
declare let libraryChanged: boolean;
declare function toast(message: string): void;
