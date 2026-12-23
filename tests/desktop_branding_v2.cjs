'use strict';
const { _electron: electron } = require('playwright-core');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const crypto = require('node:crypto');
const { spawnSync } = require('node:child_process');
const assert = require('node:assert/strict');

// Linux: DOCREADY_LEGACY_ROOT pode apontar para um payload 2.1.0 extraído.
// Sem essa opção, a fixture de fila é produzida pelo motor atual.
const root = path.resolve(__dirname, '..');
const legacyRoot = process.env.DOCREADY_LEGACY_ROOT ? path.resolve(process.env.DOCREADY_LEGACY_ROOT) : root;
const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'docready-branding-'));
const profile = path.join(folder, 'profile');
const legacyProfile = path.join(profile, 'PDF para Markdown OCR');
const workDir = path.join(legacyProfile, 'conversoes-v2', 'legacy-branding');
const pdf = path.join(folder, 'documento-sintetico.pdf');
const output = path.join(folder, 'documento-sintetico.md');
const resultPath = path.join(root, 'build/test-results/v2/desktop-branding.json');
const seedText = 'Revisão salva antes da troca de nome.\n';
const finalText = seedText + 'Revisão adicional no DocReady AI.\n';
const hash = file => crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
const checks = {};
let instance;

function backend(args) {
  const result = spawnSync('/usr/bin/python3', [path.join(legacyRoot, 'backend/bootstrap.py'), '--tesseract', '/usr/bin/tesseract', ...args], {
    cwd: legacyRoot, encoding: 'utf8', timeout: 180000, maxBuffer: 4000000,
    env: { ...process.env, PDFMD_OFFLINE: '1', OMP_THREAD_LIMIT: '1' },
  });
  assert.equal(result.status, 0, result.stderr || result.stdout || String(result.error));
  return result.stdout.trim().split(/\r?\n/).filter(Boolean).map(line => JSON.parse(line));
}
async function launch() {
  instance = await electron.launch({ executablePath: require('electron'), args: [path.join(root, 'app')],
    env: { ...process.env, XDG_CONFIG_HOME: profile, PDFMD_PYTHON: '/usr/bin/python3', PDFMD_TESSERACT: '/usr/bin/tesseract' }, timeout: 60000 });
  const page = await instance.firstWindow();
  await page.waitForLoadState('domcontentloaded');
  return page;
}
async function close() {
  if (!instance) return;
  await instance.evaluate(({ app }) => app.exit(0)).catch(() => {});
  await instance.close().catch(() => {});
  instance = null;
}

(async () => {
  fs.mkdirSync(path.dirname(resultPath), { recursive: true });
  fs.mkdirSync(workDir, { recursive: true });
  fs.copyFileSync(path.join(root, 'tests/fixtures-v2/sintetico.pdf'), pdf);
  const sourceHash = hash(pdf);
  const config = path.join(folder, 'config.json');
  fs.writeFileSync(config, JSON.stringify({ pdf, output, work_dir: workDir, dpi: 200, lang: 'por', psm: 3, jobs: 1, password: '',
    options: { enhance: false, orientation: false, deskew: false, structure: false, events: true, selective_retry: true } }));
  const events = backend(['convert', '--config', config]);
  const completed = events.find(event => event.type === 'complete');
  assert.ok(completed, JSON.stringify(events));
  checks.real_ocr_pages_seeded = Number(completed.report.pages);
  assert.equal(checks.real_ocr_pages_seeded, 4);
  const firstResult = JSON.parse(fs.readFileSync(path.join(workDir, 'page_0001/result.json'), 'utf8'));
  checks.seed_product_version = firstResult.product_version;
  const oldReview = path.join(folder, 'old-review.txt');
  fs.writeFileSync(oldReview, seedText);
  backend(['review', '--work-dir', workDir, '--page', '1', '--text-file', oldReview]);
  backend(['export', '--work-dir', workDir, '--output', output]);
  const report = JSON.parse(fs.readFileSync(path.join(workDir, 'report.json'), 'utf8'));
  const job = { job_id: 'legacy-docready-branding', engine_version: 4, pipeline_version: '2.1.0-selective-v1', identity: 'legacy-branding',
    pdf, output, outputDir: folder, work_dir: workDir, dpi: 200, lang: 'por', psm: 3,
    options: { enhance: false, orientation: false, deskew: false, structure: false, events: true, selective_retry: true }, status: 'complete', report, created_at: '2026-12-21T18:00:00Z' };
  fs.writeFileSync(path.join(legacyProfile, 'fila-v2.json'), JSON.stringify({ version: 2, concurrency: 1, jobs: [job] }));

  const page = await launch();
  const consoleErrors = [];
  page.on('pageerror', error => consoleErrors.push(error.message));
  const identity = await instance.evaluate(({ app }) => ({ name: app.getName(), version: app.getVersion(), userData: app.getPath('userData') }));
  assert.equal(identity.name, 'DocReady AI');
  assert.equal(identity.version, '2.1.1');
  assert.equal(identity.userData, legacyProfile);
  checks.public_name_and_version = true;
  checks.legacy_profile_preserved = true;
  assert.match(await page.title(), /^DocReady AI/);
  assert.equal((await page.locator('.brand-name').innerText()).trim(), 'DocReady AI');
  assert.match(await page.locator('.app-footer').innerText(), /DocReady AI/);
  assert.doesNotMatch(await page.locator('body').innerText(), /PDF para Markdown OCR/);
  checks.visible_branding = true;
  for (const width of [1280, 1024]) {
    await page.setViewportSize({ width, height: 920 });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  }
  checks.layout_1280_and_1024 = true;
  await page.setViewportSize({ width: 1280, height: 920 });
  const restored = await page.evaluate(() => window.pdfApp.getQueue());
  assert.equal(restored.length, 1);
  assert.equal(restored[0].job_id, job.job_id);
  assert.equal(restored[0].work_dir, workDir);
  checks.legacy_queue_restored = true;
  const review = await page.evaluate(input => window.pdfApp.loadReview(input), { job_id: job.job_id, page: 1 });
  assert.ok(!review.error, JSON.stringify(review));
  assert.equal(review.text.trim(), seedText.trim());
  assert.equal(review.reviewed, true);
  assert.equal(review.details.chosen_model, firstResult.chosen_model);
  assert.equal(review.details.attempts, firstResult.attempts);
  checks.legacy_review_and_ocr_provenance_preserved = true;
  const saved = await page.evaluate(input => window.pdfApp.saveReview(input), { job_id: job.job_id, page: 1, text: finalText });
  assert.equal(saved.ok, true, JSON.stringify(saved));
  const exported = await page.evaluate(id => window.pdfApp.exportReviewed(id), job.job_id);
  assert.equal(exported.ok, true, JSON.stringify(exported));
  assert.match(fs.readFileSync(output, 'utf8'), /Revisão adicional no DocReady AI/);
  checks.review_and_export_from_legacy_cache = true;
  await page.screenshot({ path: path.join(root, 'build/test-results/v2/docready-ai-interface.png'), fullPage: true });
  assert.equal(consoleErrors.length, 0, JSON.stringify(consoleErrors));
  await close();
  const reopened = await launch();
  assert.match(await reopened.title(), /^DocReady AI/);
  const reloaded = await reopened.evaluate(input => window.pdfApp.loadReview(input), { job_id: job.job_id, page: 1 });
  assert.equal(reloaded.text.trim(), finalText.trim());
  assert.equal(reloaded.reviewed, true);
  checks.restart_keeps_saved_review = true;
  assert.equal(hash(pdf), sourceHash);
  checks.source_pdf_unchanged = true;
  const result = { status: 'passed', product: 'DocReady AI', version: '2.1.1', platform: process.platform, architecture: process.arch,
    checks, console_errors: consoleErrors, windows_execution_tested: false };
  fs.writeFileSync(resultPath, JSON.stringify(result, null, 2) + '\n');
  console.log(JSON.stringify(result, null, 2));
})().catch(error => { console.error(error); process.exitCode = 1; }).finally(close);
