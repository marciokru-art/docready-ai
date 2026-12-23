'use strict';

const { _electron: electron } = require('playwright-core');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const assert = require('node:assert/strict');

// Este teste usa apenas dados controlados e não executa OCR/backend real.
// Execute-o somente quando a janela Electron estiver liberada para este agente.
const root = path.resolve(__dirname, '..');
const fixture = path.join(__dirname, 'fixtures-v2', 'sintetico.pdf');
const resultPath = path.join(root, 'build', 'test-results', 'v2', 'desktop-selective.json');

const initialPages = [
  { page: 1, status: 'ready', reviewed: false, review_needed: true, text_alert: true, structure_alert: false, information_alert: false },
  { page: 2, status: 'ready', reviewed: false, review_needed: false, text_alert: false, structure_alert: false, information_alert: true },
  { page: 3, status: 'ready', reviewed: false, review_needed: true, text_alert: false, structure_alert: true, information_alert: false },
  { page: 4, status: 'ready', reviewed: true, review_needed: false, text_alert: false, structure_alert: false, information_alert: true },
];

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

function alertReport(textPages = [1], structurePages = [3], informationPages = [2, 4]) {
  return {
    pages: 4,
    alert_pages: { text: textPages, structure: structurePages, information: informationPages },
    review_pages: [1, 3],
  };
}

function createFakePython(folder) {
  const capturePath = path.join(folder, 'captured-config.json');
  const callsPath = path.join(folder, 'pages-calls.jsonl');
  const fakePython = path.join(folder, 'fake-python');
  const pagesJson = JSON.stringify(initialPages);
  const reportJson = JSON.stringify(alertReport());
  const source = `#!/usr/bin/env python3
import json
import sys

CAPTURE = ${JSON.stringify(capturePath)}
CALLS = ${JSON.stringify(callsPath)}
PAGES = json.loads(${JSON.stringify(pagesJson)})
REPORT = json.loads(${JSON.stringify(reportJson)})
ARGS = sys.argv


def after(name, default=None):
    try:
        return ARGS[ARGS.index(name) + 1]
    except (ValueError, IndexError):
        return default


def emit(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


if 'convert' in ARGS:
    config_path = after('--config')
    config = json.load(open(config_path, encoding='utf-8'))
    with open(CAPTURE, 'w', encoding='utf-8') as handle:
        json.dump(config, handle, ensure_ascii=False)
    job_id = config.get('job_id')
    emit({'type': 'started', 'job_id': job_id, 'total': 4, 'report': REPORT})
    for page in range(1, 5):
        emit({'type': 'page_ready', 'job_id': job_id, 'page': page, 'total': 4, 'report': REPORT, 'message': 'Página controlada'})
    emit({'type': 'complete', 'job_id': job_id, 'total': 4, 'report': REPORT, 'output': config.get('output')})
elif 'pages' in ARGS:
    rows = list(PAGES)
    if '--only-review' in ARGS:
        rows = [row for row in rows if row.get('review_needed')]
    category = after('--alert-category', '')
    if category:
        rows = [row for row in rows if row.get(category + '_alert')]
    offset = int(after('--offset', '0'))
    limit = int(after('--limit', '50'))
    with open(CALLS, 'a', encoding='utf-8') as handle:
        handle.write(json.dumps({'only_review': '--only-review' in ARGS, 'alert_category': category, 'ready_only': '--ready-only' in ARGS}) + '\\n')
    emit({'pages': rows[offset:offset + limit], 'total': len(rows), 'alert_counts': {'text': 1, 'structure': 1, 'information': 2}})
else:
    emit({'ok': True})
`;
  fs.writeFileSync(fakePython, source, { encoding: 'utf8', mode: 0o700 });
  return { fakePython, capturePath, callsPath };
}

function readJsonLines(file) {
  if (!fs.existsSync(file)) return [];
  return fs.readFileSync(file, 'utf8').split(/\r?\n/).filter(Boolean).map((line) => JSON.parse(line));
}

(async () => {
  fs.mkdirSync(path.dirname(resultPath), { recursive: true });
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'pdfmd-selective-v2-'));
  const input = path.join(folder, 'controlled.pdf');
  fs.copyFileSync(fixture, input);
  const fake = createFakePython(folder);
  const profile = path.join(folder, 'profile');
  const checks = Object.create(null);
  let status = 'failed';
  let failure = '';
  let instance;

  try {
    instance = await electron.launch({
      executablePath: require('electron'),
      args: [path.join(root, 'app')],
      env: {
        ...process.env,
        XDG_CONFIG_HOME: profile,
        PDFMD_PYTHON: fake.fakePython,
        PDFMD_TESSERACT: '/usr/bin/tesseract',
      },
      timeout: 60000,
    });
    const page = await instance.firstWindow();
    await page.waitForLoadState('domcontentloaded');
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    await page.evaluate(() => {
      window.selectiveEvents = [];
      window.pdfApp.onEvent((event) => window.selectiveEvents.push(event));
    });

    await instance.evaluate(({ dialog }, selected) => {
      dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [selected] });
    }, input);
    await page.click('#choosePdfButton');
    await page.waitForFunction((name) => document.querySelector('#selectedFiles')?.textContent.includes(name), path.basename(input));

    assert.equal(await page.isChecked('#selectiveRetryOption'), true);
    checks.selective_retry_default_checked = true;
    await page.click('#convertButton');
    await page.waitForFunction(() => window.selectiveEvents.some((event) => event.type === 'queued'), { timeout: 30000 });
    const queued = await page.evaluate(() => window.selectiveEvents.find((event) => event.type === 'queued'));
    await page.waitForFunction((jobId) => window.selectiveEvents.some((event) => ['complete', 'error'].includes(event.type) && event.job_id === jobId), queued.job_id, { timeout: 30000 });
    const conversionError = await page.evaluate((jobId) => window.selectiveEvents.find((event) => event.type === 'error' && event.job_id === jobId), queued.job_id);
    assert.ok(!conversionError, JSON.stringify(conversionError));
    const capturedConfig = JSON.parse(fs.readFileSync(fake.capturePath, 'utf8'));
    assert.equal(capturedConfig.options.selective_retry, true, JSON.stringify(capturedConfig));
    checks.options_send_selective_retry = true;

    const controlledPage = path.join(queued.work_dir, 'page_0002');
    fs.mkdirSync(controlledPage, { recursive: true });
    fs.writeFileSync(path.join(controlledPage, 'recognized.txt'), 'Texto controlado sem edição.\n');
    fs.writeFileSync(path.join(controlledPage, 'preview.png'), Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aNCkAAAAASUVORK5CYII=', 'base64'));
    fs.writeFileSync(path.join(controlledPage, 'result.json'), JSON.stringify({ page: 2, ocr_executed: true, reviewed: false, chosen_model: 'tessdata_best', chosen_psm: 11, second_pass: { enabled: true, triggered: true, attempted: true, selected: true, model_available: true }, candidates: [{ model: 'tessdata_best', statistics: { mean_confidence: 96 } }], statistics: { mean_confidence: 96 }, alerts: [{ category: 'information', code: 'osd', message: 'OSD indisponível <img src=x onerror=alert(1)>', requires_review: false }] }));

    await page.waitForSelector('#reviewPanel:not(.is-hidden)');
    await page.waitForSelector('#pageList [data-page="1"]');
    assert.match(await page.locator('#alertCounts').innerText(), /Texto: 1/);
    assert.match(await page.locator('#alertCounts').innerText(), /Estrutura: 1/);
    assert.match(await page.locator('#alertCounts').innerText(), /Informação: 2/);
    checks.category_counts_are_distinct = true;

    await page.selectOption('#alertCategoryFilter', 'information');
    await page.waitForFunction(() => document.querySelectorAll('#pageList .page-item').length === 2);
    assert.deepEqual(await page.locator('#pageList .page-item').evaluateAll((nodes) => nodes.map((node) => Number(node.dataset.page))), [2, 4]);
    let pageCalls = readJsonLines(fake.callsPath);
    assert.equal(pageCalls.at(-1).alert_category, 'information');
    assert.equal(pageCalls.at(-1).only_review, false);
    checks.information_pages_remain_visible = true;

    await page.click('#pageList [data-page="2"]');
    await page.waitForFunction(() => document.querySelector('#modelText')?.textContent === 'tessdata_best');
    assert.equal(await page.locator('#psmText').innerText(), 'PSM 11');
    assert.match(await page.locator('#secondPassText').innerText(), /executada/);
    assert.doesNotMatch(await page.locator('#secondPassText').innerText(), /tentativas 0/);
    assert.match(await page.locator('#reviewEvidence .evidence-group-information').innerText(), /OSD indisponível/);
    assert.equal(await page.locator('#reviewEvidence img').count(), 0);
    assert.equal(await page.locator('#reviewStateText').innerText(), 'Sem revisão manual');
    checks.details_model_and_safe_categories = true;
    for (const width of [1280, 1024]) {
      await page.setViewportSize({ width, height: 920 });
      const fits = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
      assert.equal(fits, true, `Cabeçalho excede a janela de ${width}px`);
    }
    checks.category_header_fits_1280_and_1024 = true;
    await page.setViewportSize({ width: 1280, height: 920 });
    await page.evaluate(() => document.querySelectorAll('#noticeRegion .notice').forEach((node) => node.remove()));
    await page.screenshot({ path: path.join(path.dirname(resultPath), 'selective-review.png'), fullPage: false });

    await page.check('#lowConfidenceFilter');
    await page.waitForFunction(() => document.querySelectorAll('#pageList .page-item').length === 0);
    pageCalls = readJsonLines(fake.callsPath);
    assert.equal(pageCalls.at(-1).only_review, true);
    assert.equal(pageCalls.at(-1).alert_category, 'information');
    checks.only_review_combines_with_information_category = true;

    await page.selectOption('#alertCategoryFilter', 'text');
    await page.waitForSelector('#pageList [data-page="1"]');
    pageCalls = readJsonLines(fake.callsPath);
    assert.equal(pageCalls.at(-1).only_review, true);
    assert.equal(pageCalls.at(-1).alert_category, 'text');
    checks.only_review_combines_with_text_category = true;

    await page.uncheck('#lowConfidenceFilter');
    await page.selectOption('#alertCategoryFilter', '');
    await page.waitForFunction(() => document.querySelectorAll('#pageList .page-item').length === 4);
    assert.match(await page.locator('#pageList [data-page="2"] small').innerText(), /Informação/);
    assert.doesNotMatch(await page.locator('#pageList [data-page="2"] small').innerText(), /Revisão recomendada/);
    checks.information_is_not_review_recommendation = true;

    await instance.evaluate(({ BrowserWindow }, event) => {
      BrowserWindow.getAllWindows()[0].webContents.send('pdf:event', event);
    }, { type: 'page_ready', job_id: queued.job_id, report: alertReport([1, 2], [3], [2, 4]) });
    await page.waitForFunction(() => document.querySelector('#alertCounts')?.textContent.includes('Texto: 2'));
    assert.match(await page.locator('#reviewSummary').innerText(), /Informação: 2/);
    checks.summary_updates_on_page_ready = true;

    await instance.evaluate(({ BrowserWindow }, event) => {
      BrowserWindow.getAllWindows()[0].webContents.send('pdf:event', event);
    }, { type: 'review_saved', job_id: queued.job_id, report: alertReport([1], [1, 3], [2, 4]) });
    await page.waitForFunction(() => document.querySelector('#alertCounts')?.textContent.includes('Estrutura: 2'));
    assert.match(await page.locator('#reviewSummary').innerText(), /Texto: 1/);
    checks.summary_updates_on_review_saved = true;

    assert.equal(errors.length, 0, JSON.stringify(errors));
    status = 'passed';
  } catch (error) {
    failure = error && error.stack ? error.stack : String(error);
    console.error(error);
  } finally {
    if (instance) {
      await instance.evaluate(({ app }) => app.exit(0)).catch(() => {});
      await instance.close().catch(() => {});
    }
    const result = { status, checks, electron_execution_tested: true, backend_mock: true, windows_execution_tested: false };
    if (failure) result.failure = failure;
    fs.writeFileSync(resultPath, `${JSON.stringify(result, null, 2)}\n`);
    console.log(JSON.stringify(result, null, 2));
    fs.rmSync(folder, { recursive: true, force: true });
  }

  if (status !== 'passed') process.exitCode = 1;
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
