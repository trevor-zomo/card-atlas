// Bun supplies immutable same-origin URLs derived from the final bytes of each entry.
type Feature = "calibration" | "repair" | "inspection" | "organize" | "comparison";
declare const featureFiles: Readonly<Record<Feature | "guide-worker", string>>;
const loadedFeatures = new Set<Feature>();
const featureRequests = new Map<Feature, Promise<void>>();
const featureIntents = new Map<Feature, number>();

function featureLoaded(name: Feature): void {
  loadedFeatures.add(name);
}

function ensureFeature(name: Feature): Promise<void> {
  if (loadedFeatures.has(name)) return Promise.resolve();
  const pending = featureRequests.get(name);
  if (pending) return pending;
  const request = new Promise<void>((resolve, reject) => {
    const script = document.createElement("script");
    script.src = featureFiles[name];
    script.async = true;
    const finish = () => {
      script.remove();
      if (loadedFeatures.has(name)) resolve();
      else reject(new Error("Couldn’t open this tool. Check the connection, then try again or reload CardAtlas."));
    };
    script.onload = finish;
    script.onerror = finish;
    document.head.append(script);
  }).finally(() => featureRequests.delete(name));
  featureRequests.set(name, request);
  return request;
}

// Delay only opening a view. Never queue a save, a scan or a confirmation for replay.
function enterFeature<T>(name: Feature, open: () => T) {
  if (loadedFeatures.has(name)) return open();
  const intent = (featureIntents.get(name) ?? 0) + 1;
  featureIntents.set(name, intent);
  const key = state.home?.source?.key, view = location.hash;
  const current = () => featureIntents.get(name) === intent && !libraryChanged && location.hash === view &&
    (state.home?.source?.key === key || (!key && name === "calibration" && location.search === "?calibration=1"));
  return ensureFeature(name).then(async () => {
    if (current()) return await open();
  }, (error: Error) => {
    if (current()) toast(error.message);
    return undefined;
  });
}
