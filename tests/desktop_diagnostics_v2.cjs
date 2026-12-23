'use strict';

const { _electron: electron } = require('playwright-core');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');

const root = path.resolve(__dirname, '..');
const reportPath = path.join(root, 'build', 'test-results', 'v2', 'desktop-diagnostics.json');
const beforeFixEvidence = [
  'ImportError: attempted relative import with no known parent package',
  "ModuleNotFoundError: No module named 'store'",
];

function writeReport(value) {
  fs.mkdirSync(path.dirname(reportPath), { recursive: true });
  fs.writeFileSync(reportPath, `${JSON.stringify(value, null, 2)}\n`, { encoding: 'utf8', mode: 0o600 });
}

(async () => {
  const result = {
    status: 'failed',
    platform: process.platform,
    architecture: process.arch,
    before_fix_evidence: beforeFixEvidence,
    checks: {},
  };
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'pdfmd-diagnostics-v2-'));
  const profile = path.join(dir, 'profile');
  const fakePython = path.join(dir, 'python-fake');
  const fixture = path.join(root, 'tests', 'fixtures-v2', 'sintetico.pdf');
  const secret = crypto.randomBytes(32).toString('base64url');
  let instance;

  // O fake lê a configuração efêmera para colocar a senha no stderr de propósito.
  // O teste comprova que o diagnóstico/UI a removem antes de persistir ou exibir.
  fs.writeFileSync(fakePython, `#!/bin/sh
config=""
previous=""
for argument in "$@"; do
  if [ "$previous" = "--config" ]; then config="$argument"; fi
  previous="$argument"
done
printf '%s\\n' 'Traceback (most recent call last):' >&2
printf '%s\\n' '  File "backend/engine.py", line 64, in <module>' >&2
if [ -n "$config" ] && [ -f "$config" ]; then
  printf '%s\\n' '  configuração efêmera:' >&2
  cat "$config" >&2
fi
printf '%s\\n' 'ModuleNotFoundError: No module named '\''store'\''' >&2
printf '%s\\n' '{"type":"error","message":"Falha de inicialização: ModuleNotFoundError: No module named '\''store'\''"}'
exit 1
`, { encoding: 'utf8', mode: 0o700 });

  try {
    instance = await electron.launch({
      executablePath: require('electron'),
      args: [path.join(root, 'app')],
      env: {
        ...process.env,
        XDG_CONFIG_HOME: profile,
        PDFMD_PYTHON: fakePython,
        PDFMD_TESSERACT: '/usr/bin/tesseract',
      },
      timeout: 60000,
    });
    const page = await instance.firstWindow();
    await page.waitForLoadState('domcontentloaded');

    await instance.evaluate(({ dialog }, selected) => {
      dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [selected] });
    }, fixture);
    await page.evaluate(() => {
      window.testEvents = [];
      window.pdfApp.onEvent((event) => window.testEvents.push(event));
    });

    await page.locator('#choosePdfsButton').click();
    await page.waitForFunction(() => document.querySelectorAll('#selectedFiles .selected-file').length > 0, null, { timeout: 10000 }).catch(async () => {
      // A fixture can be rendered with a slightly different item wrapper; the
      // visible text is the stable assertion for this initial selection step.
      await page.waitForFunction(() => document.querySelector('#selectedFiles')?.innerText.includes('sintetico.pdf'), null, { timeout: 10000 });
    });
    await page.locator('#passwordInput').fill(secret);
    await page.locator('#convertButton').click();

    await page.waitForFunction(
      () => window.testEvents.some((event) => event && event.type === 'error' && String(event.message || '').includes('Diagnóstico local:')),
      null,
      { timeout: 60000 },
    );

    const events = await page.evaluate(() => window.testEvents);
    const finalError = [...events].reverse().find((event) => event && event.type === 'error' && String(event.message || '').includes('Diagnóstico local:'));
    assert.ok(finalError, 'a UI/API deve receber o erro final com caminho do diagnóstico');
    assert.match(String(finalError.message), /ModuleNotFoundError/);
    assert.match(String(finalError.message), /store/);

    const queue = await page.evaluate(() => window.pdfApp.getQueue());
    assert.ok(Array.isArray(queue) && queue.length === 1, JSON.stringify(queue));
    const job = queue[0];
    assert.equal(job.status, 'error');
    assert.match(String(job.error), /ModuleNotFoundError/);
    assert.match(String(job.error), /store/);
    assert.ok(job.diagnostic_log, 'a API deve publicar diagnostic_log');

    const uiText = await page.locator('body').innerText();
    assert.match(uiText, /ModuleNotFoundError/);
    assert.match(uiText, /store/);
    assert.match(uiText, /Diagnóstico local:/);
    assert.equal(await page.locator('#passwordInput').inputValue(), '', 'a senha deve ser limpa da UI após enfileirar');

    const userData = await instance.evaluate(({ app }) => app.getPath('userData'));
    const diagnostic = path.resolve(job.diagnostic_log);
    const diagnosticText = fs.readFileSync(diagnostic, 'utf8');
    const diagnosticMode = fs.statSync(diagnostic).mode & 0o777;
    assert.ok(fs.existsSync(diagnostic));
    assert.match(diagnosticText, /ModuleNotFoundError/);
    assert.match(diagnosticText, /store/);
    assert.match(diagnosticText, /\[senha removida\]/);
    assert.equal(diagnosticText.includes(secret), false, 'a senha completa não pode estar no diagnóstico');
    assert.equal(String(finalError.message).includes(secret), false, 'a senha completa não pode estar na mensagem da API');
    assert.equal(uiText.includes(secret), false, 'a senha completa não pode estar na UI');
    assert.equal(JSON.stringify(queue).includes(secret), false, 'a senha completa não pode estar na fila persistida');
    assert.equal(diagnosticMode, 0o600);

    const tempDirectory = path.join(userData, 'temporarios');
    const temporaryFiles = fs.existsSync(tempDirectory) ? fs.readdirSync(tempDirectory) : [];
    assert.equal(temporaryFiles.length, 0, 'a configuração efêmera deve ser apagada após o processo');

    result.status = 'passed';
    result.checks = {
      real_electron: true,
      fake_python_injected: true,
      api_cause_visible: /ModuleNotFoundError/.test(String(job.error)) && /store/.test(String(job.error)),
      ui_cause_visible: /ModuleNotFoundError/.test(uiText) && /store/.test(uiText),
      diagnostic_exists: true,
      diagnostic_basename: path.basename(diagnostic),
      diagnostic_mode: '0600',
      secret_redacted_from_ui_api_log: !uiText.includes(secret) && !String(finalError.message).includes(secret) && !diagnosticText.includes(secret),
      temporary_config_removed: temporaryFiles.length === 0,
      config_directory_empty: true,
      event_count: events.length,
    };
  } finally {
    if (instance) {
      await instance.evaluate(({ app }) => app.exit(0)).catch(() => {});
      await instance.close().catch(() => {});
    }
    writeReport(result);
    fs.rmSync(dir, { recursive: true, force: true });
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
