// A Blob is immutable and structured-cloneable. Retain it for ETag hits and a
// local retry if a browser cannot start a worker or the worker exits unexpectedly.
class GuideClient {
  private worker: Worker | null = null;
  private local?: Promise<GuideSearch>;
  private next = 0;
  private closed = false;
  private pending = new Map<number, {
    query: GuideQuery; resolve: (page: GuidePage) => void; reject: (error: Error) => void;
  }>();

  constructor(readonly data: Blob) {
    if (typeof Worker === "undefined") return;
    try {
      const worker = this.worker = new Worker(featureFiles["guide-worker"], {name:"CardAtlas checklists"});
      worker.onmessage = ({data}: MessageEvent<GuideResponse>) => {
        const request = this.pending.get(data.id);
        if (!request) return;
        this.pending.delete(data.id);
        if ("error" in data) request.reject(new Error(data.error));
        else request.resolve(data.page);
      };
      worker.onerror = event => { event.preventDefault(); this.retryLocally(); };
      worker.onmessageerror = () => this.retryLocally();
    } catch {
      this.retryLocally();
    }
  }

  private async localPage(query: GuideQuery) {
    this.local ??= GuideSearch.parse(this.data);
    return (await this.local).page(query);
  }

  private retryLocally() {
    this.worker?.terminate();
    this.worker = null;
    for (const {query, resolve, reject} of this.pending.values()) this.localPage(query).then(resolve, reject);
    this.pending.clear();
  }

  page(query: GuideQuery): Promise<GuidePage> {
    if (this.closed) return Promise.reject(new Error("Open the guide again."));
    if (!this.worker) return this.localPage(query);
    const id = ++this.next;
    return new Promise((resolve, reject) => {
      this.pending.set(id, {query, resolve, reject});
      const request: GuideRequest = {...query, id};
      if (id === 1) request.data = this.data;
      try { this.worker!.postMessage(request); }
      catch { this.retryLocally(); }
    });
  }

  close() {
    this.closed = true;
    this.worker?.terminate();
    this.worker = null;
    for (const {reject} of this.pending.values()) reject(new Error("Guide closed."));
    this.pending.clear();
  }
}
