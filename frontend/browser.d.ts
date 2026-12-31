// Browser contracts provided by the classic scripts during the TypeScript migration.
interface AtlasState {
  sets?: CollectionSet[];
  cards: WireCard[];
  home?: {source?: {key?: string}};
}
declare let state: AtlasState;
declare function money(value: string | number | undefined): string;
declare function showCards(filter: string, search?: string, batch?: string, sort?: string,
                           set?: GuideLabel & {name: string} & SetSubset): void;
declare function libraryPrompt(title: string, description: string, label?: string, action?: () => void): HTMLElement;
declare function requestJSON<T>(path: string, init: RequestInit, cache: {entry: Revalidated<T> | null},
                                decode: (response: Response) => Promise<T>): Promise<T>;
declare let libraryChanged: boolean;
declare function toast(message: string): void;
