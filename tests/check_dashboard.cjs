// Run with Playwright available on NODE_PATH against disposable Grafana on :13000.
const { chromium } = require('playwright');
(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1600, height: 1100 } });
  const errors = [];
  let traceRows = 0;
  page.on('response', async response => {
    if (!response.url().includes('/api/ds/query')) return;
    try {
      const body = await response.json();
      const isTrace = response.request().postDataJSON()?.queries?.some(q => q.query?.includes('FROM "OvernightTrace"'));
      for (const result of Object.values(body.results || {})) {
        if (result.error) errors.push(result.error);
        if (isTrace) for (const frame of result.frames || []) traceRows += frame.data.values[0]?.length || 0;
      }
    } catch (error) { errors.push(String(error)); }
  });
  const base = 'http://localhost:13000/d/_cl7FMC4z/local-health?orgId=1&var-TimeZone=Europe%2FMadrid&var-Device=';
  try {
    await page.goto(base + 'Demo_Tracker', { waitUntil: 'domcontentloaded' });
    await page.getByText('Night ending', { exact: false }).waitFor();
    await page.getByText('Breathing · sleep stage summaries', { exact: true }).scrollIntoViewIfNeeded();
    await page.getByText('Whole sleep', { exact: true }).waitFor();
    await page.screenshot({ path: '/tmp/health-overnight-demo.png' });
    await page.getByText('Next morning · workout patterns', { exact: true }).scrollIntoViewIfNeeded();
    await page.getByText('Workout days', { exact: true }).waitFor();
    await page.getByText('D+1', { exact: true }).first().waitFor();
    await page.getByText('-5.0 ms', { exact: true }).first().waitFor();
    await page.screenshot({ path: '/tmp/health-workouts-demo.png' });
    if (!traceRows) throw new Error('Overnight plot received no sample rows');
    await page.getByText('Workout follow-up · D+2, D+3 and methods', { exact: true }).click();
    await page.getByText('Workout follow-up · D+1 to D+3', { exact: true }).scrollIntoViewIfNeeded();
    await page.getByText('D+3', { exact: true }).first().waitFor();
    await page.getByText('Workout follow-up · D+2, D+3 and methods', { exact: true }).click();
    // Collapsed detail must remain accessible and issue valid queries on expansion.
    await page.getByText('Sleep detail · stages, schedule and measurement quality', { exact: true }).click();
    await page.getByText('Your sleep breakdown', { exact: true }).scrollIntoViewIfNeeded();
    await page.getByText('Sleep ending', { exact: false }).waitFor();
    await page.getByText('Sleep detail · stages, schedule and measurement quality', { exact: true }).click();
    await page.goto(base + 'Thin_Tracker', { waitUntil: 'domcontentloaded' });
    await page.getByText('No timestamped HRV samples', { exact: false }).waitFor();
    await page.getByText('Your workout patterns', { exact: true }).scrollIntoViewIfNeeded();
    await page.getByText('No logged workouts imported yet.', { exact: false }).waitFor();
    if (await page.getByText('Err', { exact: true }).count()) throw new Error('Panel rendering failed');
    if (errors.length) throw new Error(JSON.stringify(errors));
    console.log('PASS: overnight samples, stage summaries, workout comparisons, collapsed details, and empty history.');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
