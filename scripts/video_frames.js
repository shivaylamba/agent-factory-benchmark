// video_frames.js PAGE OUT FPS FIRST STRIDE: save frames FIRST, FIRST+STRIDE, ... of the page as JPEG files.
const { chromium } = require("playwright");
(async () => {
  const [page, out, fps, first, stride] = [process.argv[2], process.argv[3], ...process.argv.slice(4).map(Number)];
  const browser = await chromium.launch();
  const tab = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
  await tab.goto(`file://${page}`);
  await tab.evaluate(() => document.fonts.ready.then(() => true));
  const total = await tab.evaluate(() => window.total);
  for (let n = first; n < total * fps; n += stride) {
    await tab.evaluate((t) => render(t), n / fps);
    await tab.screenshot({ path: `${out}/${String(n).padStart(5, "0")}.jpg`, type: "jpeg", quality: 95 });
  }
  console.log(total);
  await browser.close();
})();
