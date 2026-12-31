// No network access here. Authentication, library selection and ETag handling stay on the page.
(() => {
  let search: Promise<GuideSearch> | undefined;
  const send = (message: GuideResponse) => postMessage(message);
  globalThis.onmessage = async ({data}: MessageEvent<GuideRequest>) => {
    try {
      if (data.data) search = GuideSearch.parse(data.data);
      if (!search) throw new Error("Load the guide first.");
      send({id:data.id, page:(await search).page(data)});
    } catch {
      send({id:data.id, error:"Could not read the checklists."});
    }
  };
})();
