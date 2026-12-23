'use strict';

const { _electron: electron } = require('playwright-core');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const crypto = require('node:crypto');
const assert = require('node:assert/strict');

const root = path.resolve(__dirname, '..');
const fixture = path.join(__dirname, 'fixtures-v2', 'rotulos.pdf');
const resultDir = path.join(root, 'build', 'test-results', 'v2');
const resultPath = path.join(resultDir, 'skip-review.json');
const screenshotPath = path.join(resultDir, 'skip-review.png');
const REAL_PAGES = 4;

function sha256File(file) {
  return crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
}

function countOccurrences(text, value) {
  let count = 0;
  let offset = 0;
  while (true) {
    const found = text.indexOf(value, offset);
    if (found < 0) return count;
    count += 1;
    offset = found + value.length;
  }
}

function cleanFailure(value, folder) {
  return String(value || '')
    .replaceAll(folder, '[temporary-folder]')
    .replaceAll(root, '[project-root]')
    .replaceAll(/(?:\/home\/[^\s"']+|[A-Za-z]:\\[^\s"']+)/g, '[path]')
    .slice(0, 4000);
}

async function clearNotices(page) {
  await page.evaluate(() => document.querySelectorAll('#noticeRegion .notice').forEach((node) => node.remove()));
}

async function waitForExportNotice(page, timeout = 30000) {
  await page.waitForFunction(
    () => document.querySelector('#noticeRegion')?.textContent.includes('Markdown exportado'),
    { timeout },
  );
}

async function pagesFor(page, jobId) {
  const response = await page.evaluate((id) => window.pdfApp.pages({ job_id: id, offset: 0, limit: 50 }), jobId);
  assert.ok(response && !response.error, JSON.stringify(response));
  assert.equal(response.pages.length, REAL_PAGES, JSON.stringify(response));
  return response.pages;
}

function pageFlags(rows) {
  return rows.map((row) => ({
    page: Number(row.page),
    reviewed: Boolean(row.reviewed),
    review_needed: Boolean(row.review_needed),
  }));
}

async function assertButtonInsideViewport(page, selector, width, height) {
  await page.setViewportSize({ width, height });
  const info = await page.locator(selector).evaluate((element) => {
    const rect = element.getBoundingClientRect();
    return {
      disabled: Boolean(element.disabled),
      display: getComputedStyle(element).display,
      visibility: getComputedStyle(element).visibility,
      left: rect.left,
      top: rect.top,
      right: rect.right,
      bottom: rect.bottom,
      width: rect.width,
      height: rect.height,
      viewportWidth: window.innerWidth,
      viewportHeight: window.innerHeight,
      text: element.textContent,
    };
  });
  assert.equal(info.display === 'none' || info.visibility === 'hidden', false, JSON.stringify(info));
  assert.ok(info.width > 0 && info.height > 0, JSON.stringify(info));
  assert.ok(info.left >= 0 && info.top >= 0, JSON.stringify(info));
  assert.ok(info.right <= info.viewportWidth + 1 && info.bottom <= info.viewportHeight + 1, JSON.stringify(info));
  return info;
}

(async () => {
  fs.mkdirSync(resultDir, { recursive: true });
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'pdfmd-skip-review-v2-'));
  const input = path.join(folder, 'rotulos-v2.pdf');
  fs.copyFileSync(fixture, input);

  const checks = Object.create(null);
  let status = 'failed';
  let failure = '';
  let instance;
  let screenshotTaken = false;
  const consoleErrors = [];

  try {
    instance = await electron.launch({
      executablePath: require('electron'),
      args: [path.join(root, 'app')],
      env: {
        ...process.env,
        XDG_CONFIG_HOME: path.join(folder, 'profile'),
        PDFMD_PYTHON: '/usr/bin/python3',
        PDFMD_TESSERACT: '/usr/bin/tesseract',
      },
      timeout: 60000,
    });

    const page = await instance.firstWindow();
    await page.waitForLoadState('domcontentloaded');
    page.on('pageerror', (error) => consoleErrors.push(error.message));

    await instance.evaluate(({ dialog }, selected) => {
      dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [selected] });
    }, input);
    await page.evaluate(() => {
      window.skipReviewEvents = [];
      window.pdfApp.onEvent((event) => window.skipReviewEvents.push(event));
    });

    await page.click('[data-step="setup"]');
    await page.click('#choosePdfButton');
    await page.waitForFunction((selectedName) => document.querySelector('#selectedFiles')?.textContent.includes(selectedName), path.basename(input));
    await page.selectOption('#dpiSelect', '200');
    if (await page.isChecked('#orientationOption')) await page.uncheck('#orientationOption');
    if (await page.isChecked('#deskewOption')) await page.uncheck('#deskewOption');
    if (!(await page.isChecked('#structureOption'))) await page.check('#structureOption');

    await page.click('#convertButton');
    await page.waitForFunction(() => window.skipReviewEvents.some((event) => event.type === 'queued'), { timeout: 30000 });
    const queued = await page.evaluate(() => window.skipReviewEvents.find((event) => event.type === 'queued'));
    assert.ok(queued && queued.job_id, JSON.stringify(queued));
    checks.queued_event = true;

    await page.waitForFunction(() => document.querySelector('#skipReviewExportButton')?.disabled === true, { timeout: 30000 });
    checks.skip_button_disabled_during_ocr = true;

    await page.waitForFunction(
      (jobId) => window.skipReviewEvents.some((event) => event.job_id === jobId && (event.type === 'complete' || event.type === 'error')),
      queued.job_id,
      { timeout: 240000 },
    );
    const events = await page.evaluate(() => window.skipReviewEvents);
    const conversionError = events.find((event) => event.job_id === queued.job_id && event.type === 'error');
    assert.ok(!conversionError, JSON.stringify(conversionError));
    const complete = events.find((event) => event.job_id === queued.job_id && event.type === 'complete');
    assert.ok(complete && complete.output, JSON.stringify(complete));
    assert.equal(Number(complete.report?.pages), REAL_PAGES, JSON.stringify(complete));
    assert.ok(fs.existsSync(complete.output), complete.output);
    checks.real_ocr_pages = Number(complete.report.pages);

    await page.waitForFunction(() => document.querySelector('#reviewPanel')?.classList.contains('is-hidden') === false, { timeout: 30000 });
    await page.waitForFunction(() => document.querySelectorAll('#pageList .page-item').length === 4, { timeout: 30000 });
    await page.waitForFunction(() => document.querySelector('#skipReviewExportButton')?.disabled === false, { timeout: 30000 });
    assert.equal(await page.locator('#skipReviewExportButton').innerText(), 'Ignorar revisão de todas as páginas e exportar');
    assert.match(await page.locator('.review-skip-bar').innerText(), /alertas/i);
    checks.complete_review_panel = true;

    const output = complete.output;
    const initialHash = sha256File(output);
    const initialMarkdown = fs.readFileSync(output, 'utf8');
    assert.deepEqual(
      [...initialMarkdown.matchAll(/^## Página (\d+)$/gm)].map((match) => Number(match[1])),
      [1, 2, 3, 4],
    );
    const beforeSkipRows = await pagesFor(page, queued.job_id);
    const beforeSkipFlags = pageFlags(beforeSkipRows);
    assert.equal(beforeSkipFlags.filter((row) => row.reviewed).length, 0, JSON.stringify(beforeSkipFlags));
    assert.equal(beforeSkipFlags.length, REAL_PAGES);
    checks.initial_review_flags = beforeSkipFlags;

    assert.equal(await page.locator('#selectedPageLabel').innerText(), 'Selecione uma página');
    assert.equal(await page.locator('#page-item-selected-not-used').count(), 0);
    assert.equal(await page.locator('#pageList .page-item[aria-selected="true"]').count(), 0);
    checks.no_page_selected = true;

    const desktopInfo = await assertButtonInsideViewport(page, '#skipReviewExportButton', 1280, 920);
    const compactInfo = await assertButtonInsideViewport(page, '#skipReviewExportButton', 1024, 768);
    assert.ok(desktopInfo.text.includes('Ignorar revisão'));
    assert.ok(compactInfo.text.includes('Ignorar revisão'));
    checks.button_visible_1280x920 = true;
    checks.button_visible_1024x768 = true;

    await page.screenshot({ path: screenshotPath, fullPage: false });
    screenshotTaken = true;

    await clearNotices(page);
    await page.locator('#skipReviewExportButton').click();
    assert.equal(await page.isDisabled('#skipReviewExportButton'), true);
    await waitForExportNotice(page);
    assert.ok(fs.existsSync(output));
    assert.equal(sha256File(output), initialHash);
    const skippedMarkdown = fs.readFileSync(output, 'utf8');
    assert.deepEqual(
      [...skippedMarkdown.matchAll(/^## Página (\d+)$/gm)].map((match) => Number(match[1])),
      [1, 2, 3, 4],
    );
    const afterSkipFlags = pageFlags(await pagesFor(page, queued.job_id));
    assert.deepEqual(afterSkipFlags, beforeSkipFlags);
    assert.equal(afterSkipFlags.filter((row) => row.reviewed).length, 0);
    assert.match(await page.locator('#noticeRegion').innerText(), /Markdown exportado sem revisão obrigatória/);
    checks.skip_export_without_page = true;
    checks.skip_export_hash_preserved = true;
    checks.skip_export_all_pages = true;
    checks.skip_export_flags_preserved = true;

    await clearNotices(page);
    assert.equal(await page.locator('#selectedPageLabel').innerText(), 'Selecione uma página');
    assert.equal(await page.isDisabled('#exportButton'), false);
    await page.locator('#exportButton').click();
    assert.equal(await page.isDisabled('#exportButton'), true);
    await waitForExportNotice(page);
    assert.equal(sha256File(output), initialHash);
    checks.normal_export_without_page = true;

    await page.click('#pageList [data-page="1"]');
    await page.waitForFunction(() => document.querySelector('#selectedPageLabel')?.textContent === 'Página 1');
    await page.waitForFunction(() => {
      const editor = document.querySelector('#reviewText');
      return editor && !editor.disabled && editor.value.length > 0;
    }, { timeout: 30000 });
    const savedText = await page.inputValue('#reviewText');
    assert.ok(savedText.length > 0);
    const cancelMarker = 'TESTE DIRTY CANCEL V2';
    const cancelText = `${savedText}\n${cancelMarker}\n`;
    const hashBeforeCancel = sha256File(output);
    await page.fill('#reviewText', cancelText);
    await clearNotices(page);
    await page.locator('#skipReviewExportButton').click();
    await page.waitForSelector('#dirtyModal:not(.is-hidden)');
    assert.equal(await page.isVisible('#dirtyCancelButton'), true);
    await page.click('#dirtyCancelButton');
    await page.waitForFunction(() => document.querySelector('#dirtyModal')?.classList.contains('is-hidden'));
    assert.equal(await page.inputValue('#reviewText'), cancelText);
    assert.equal(sha256File(output), hashBeforeCancel);
    assert.deepEqual(pageFlags(await pagesFor(page, queued.job_id)), beforeSkipFlags);
    assert.equal(await page.locator('#noticeRegion').innerText(), '');
    checks.dirty_cancel_preserves_text_and_file = true;

    const discardMarker = 'TESTE DIRTY DISCARD V2';
    const discardText = `${savedText}\n${discardMarker}\n`;
    await page.fill('#reviewText', discardText);
    await clearNotices(page);
    await page.locator('#skipReviewExportButton').click();
    await page.waitForSelector('#dirtyModal:not(.is-hidden)');
    await page.click('#dirtyDiscardButton');
    await waitForExportNotice(page);
    await page.waitForFunction(() => document.querySelector('#dirtyModal')?.classList.contains('is-hidden'));
    assert.equal(await page.inputValue('#reviewText'), savedText);
    const discardedMarkdown = fs.readFileSync(output, 'utf8');
    assert.equal(discardedMarkdown.includes(discardMarker), false);
    assert.equal(sha256File(output), initialHash);
    assert.deepEqual(pageFlags(await pagesFor(page, queued.job_id)), beforeSkipFlags);
    checks.dirty_discard_restores_saved_text = true;
    checks.dirty_discard_excludes_text = true;
    checks.dirty_discard_flags_unchanged = true;

    const saveMarker = 'TESTE DIRTY SAVE CONTINUE V2';
    const saveText = `${savedText}\n${saveMarker}\n`;
    await page.fill('#reviewText', saveText);
    await clearNotices(page);
    await page.locator('#skipReviewExportButton').click();
    await page.waitForSelector('#dirtyModal:not(.is-hidden)');
    await page.click('#dirtySaveButton');
    await waitForExportNotice(page);
    await page.waitForFunction(() => document.querySelector('#dirtyModal')?.classList.contains('is-hidden'));
    assert.equal(await page.inputValue('#reviewText'), saveText);
    assert.equal(await page.locator('#reviewStateText').innerText(), 'Revisada');
    const savedMarkdown = fs.readFileSync(output, 'utf8');
    assert.equal(countOccurrences(savedMarkdown, saveMarker), 1);
    assert.deepEqual(
      [...savedMarkdown.matchAll(/^## Página (\d+)$/gm)].map((match) => Number(match[1])),
      [1, 2, 3, 4],
    );
    const afterSaveFlags = pageFlags(await pagesFor(page, queued.job_id));
    assert.equal(afterSaveFlags.filter((row) => row.reviewed).length, 1, JSON.stringify(afterSaveFlags));
    assert.equal(afterSaveFlags.find((row) => row.page === 1).reviewed, true, JSON.stringify(afterSaveFlags));
    assert.equal(afterSaveFlags.find((row) => row.page === 1).review_needed, false, JSON.stringify(afterSaveFlags));
    for (const row of afterSaveFlags.filter((item) => item.page !== 1)) {
      const before = beforeSkipFlags.find((item) => item.page === row.page);
      assert.deepEqual(row, before);
    }
    checks.dirty_save_continuation = true;
    checks.saved_text_once = true;
    checks.only_current_page_reviewed = true;
    checks.other_pages_flags_unchanged = true;

    status = 'passed';
  } catch (error) {
    failure = cleanFailure(error && error.stack ? error.stack : error, folder);
    console.error(error);
  } finally {
    if (instance) {
      await instance.evaluate(({ app }) => app.exit(0)).catch(() => {});
      await instance.close().catch(() => {});
    }
    const report = {
      status,
      checks,
      windows_execution_tested: false,
      pages: REAL_PAGES,
      real_ocr_pages: checks.real_ocr_pages || REAL_PAGES,
      screenshot: screenshotTaken ? 'build/test-results/v2/skip-review.png' : null,
      console_errors: consoleErrors,
    };
    if (failure) report.failure = failure;
    fs.writeFileSync(resultPath, `${JSON.stringify(report, null, 2)}\n`);
    console.log(JSON.stringify(report, null, 2));
  }

  if (status !== 'passed') process.exitCode = 1;
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
