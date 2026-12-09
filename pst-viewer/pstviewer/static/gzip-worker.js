/* Outlook File Viewer: compresses one upload piece away from the page, so scrolling and typing stay smooth.
   Big Outlook files shrink to about a third, so on a normal office connection the upload takes about a third of the time.
   Message in: { id, blob }. Message out: { id, blob } (gzip) or { id, error }. */
"use strict";
self.onmessage = async (e) => {
  const { id, blob } = e.data;
  try {
    const out = await new Response(blob.stream().pipeThrough(new CompressionStream("gzip"))).blob();
    self.postMessage({ id, blob: out });
  } catch (err) {
    self.postMessage({ id, error: String((err && err.message) || err) });
  }
};
