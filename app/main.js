'use strict';
const { app, BrowserWindow, ipcMain, dialog, shell, session } = require('electron');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const fsp = fs.promises;
const path = require('node:path');
const crypto = require('node:crypto');
const readline = require('node:readline');
const os = require('node:os');
const isWindows = process.platform === 'win32';
const packagedRoot = path.resolve(__dirname, '..', '..');
const root = process.env.PDFMD_RUNTIME ? path.resolve(process.env.PDFMD_RUNTIME) : (fs.existsSync(path.join(packagedRoot, 'runtime')) ? packagedRoot : path.resolve(__dirname, '..'));
const python = isWindows ? path.join(root, 'runtime', 'python', 'python.exe') : (process.env.PDFMD_PYTHON || '/usr/bin/python3');
const tesseract = isWindows ? path.join(root, 'runtime', 'tesseract', 'tesseract.exe') : (process.env.PDFMD_TESSERACT || '/usr/bin/tesseract');
const engine = path.join(root, 'backend', 'bootstrap.py');
let win, queue = [], selected = new Map(), selectedOutput = null, currentId = null, concurrency = 1, quitting = false, dirty = false;
let queueSave = Promise.resolve(), runtimeCheck = null;
const active = new Map(), secrets = new Map();
app.setName('DocReady AI');
// A marca muda, mas o perfil permanece no mesmo local da versão anterior.
const legacyDataDir = path.join(app.getPath('appData'), 'PDF para Markdown OCR');
fs.mkdirSync(legacyDataDir, { recursive: true });
app.setPath('userData', legacyDataDir);
const dataDir = () => app.getPath('userData');
const queuePath = () => path.join(dataDir(), 'fila-v2.json');
const tempDir = () => path.join(dataDir(), 'temporarios');
const publicJob = job => ({ ...job });
function send(event) { if (win && !win.isDestroyed()) win.webContents.send('pdf:event', event); }
function persist() {
  const content = JSON.stringify({ version: 2, concurrency, jobs: queue.map(publicJob) }, null, 2);
  queueSave = queueSave.catch(() => {}).then(async () => {
    await fsp.mkdir(dataDir(), { recursive: true });
    const tmp = queuePath() + '.tmp'; await fsp.writeFile(tmp, content, { mode: 0o600 }); await fsp.rename(tmp, queuePath());
  });
  return queueSave;
}
function options() {
  // Apenas variáveis necessárias; não herdar proxies, PYTHONPATH, credenciais ou PATH externo.
  const env = { PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8', OMP_THREAD_LIMIT: '1', PDFMD_OFFLINE: '1', PDFMD_MEMORY_MIB: '1536' };
  for (const key of ['SystemRoot', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'HOME', 'USERPROFILE', 'LOCALAPPDATA', 'LANG']) if (process.env[key]) env[key] = process.env[key];
  env.PATH = isWindows ? [path.dirname(tesseract), path.join(process.env.SystemRoot || 'C:\\Windows', 'System32')].join(path.delimiter) : '/usr/bin:/bin';
  if (isWindows) env.TESSDATA_PREFIX = path.join(root, 'runtime', 'tesseract', 'tessdata');
  return { cwd: root, env, windowsHide: true, shell: false };
}
function cleanDiagnostic(value) {
  let text = String(value || '').replace(/\u0000/g, '');
  for (const password of secrets.values()) if (typeof password === 'string' && password) text = text.split(password).join('[senha removida]');
  return text.slice(-16000);
}
function motorFailure(stderr, code) {
  const detail = cleanDiagnostic(stderr).trim().split(/\r?\n/).filter(Boolean).at(-1);
  return detail ? `Falha do motor local (código ${code}): ${detail.slice(-1600)}` : `O motor encerrou sem concluir (código ${code}).`;
}
async function saveMotorDiagnostic(job, code, stderr) {
  const file = path.join(job.work_dir, 'diagnostico-motor.txt');
  const content = ['DocReady AI — diagnóstico local', `Data: ${new Date().toISOString()}`, `Trabalho: ${job.job_id}`, `Código de saída: ${code}`, cleanDiagnostic(job.error), '', 'stderr:', cleanDiagnostic(stderr) || 'Nenhuma mensagem em stderr.', ''].join('\n');
  try { await fsp.writeFile(file, content, { mode: 0o600 }); job.diagnostic_log = file; } catch { /* A falha principal continua visível mesmo sem permissão para o log. */ }
}
async function verifyRuntime() {
  if (!isWindows) return;
  if (!runtimeCheck) runtimeCheck = (async () => {
    const manifest = JSON.parse(await fsp.readFile(path.join(root, 'payload-sha256.json'), 'utf8'));
    for (const record of manifest.files) {
      const target = path.resolve(root, ...record.path.split('/'));
      if (!target.startsWith(root + path.sep)) throw new Error('Manifesto inválido.');
      const digest = crypto.createHash('sha256');
      for await (const buffer of fs.createReadStream(target)) digest.update(buffer);
      if (digest.digest('hex') !== record.sha256) throw new Error(`Componente alterado ou danificado: ${record.path}. Reinstale o aplicativo.`);
    }
    for (const item of [python, tesseract, engine]) if (!fs.existsSync(item)) throw new Error('Componente local ausente. Reinstale o aplicativo.');
  })();
  await runtimeCheck;
}
function backend(args) { return spawn(python, [engine, '--tesseract', tesseract, ...args], options()); }
function killTree(child) {
  return new Promise(resolve => {
    if (!child || child.exitCode !== null) return resolve();
    if (isWindows && child.pid) {
      const exe = path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'taskkill.exe');
      const killer = spawn(exe, ['/pid', String(child.pid), '/T', '/F'], { windowsHide: true, shell: false });
      killer.once('error', () => { child.kill(); resolve(); }); killer.once('close', resolve);
    } else { child.kill('SIGTERM'); resolve(); }
  });
}
function callBackend(args, timeout = 120000) {
  return new Promise((resolve, reject) => {
    const child = backend(args); let stdout = '', stderr = '', done = false;
    child.stdout.setEncoding('utf8'); child.stderr.setEncoding('utf8');
    const finish = (error, value) => { if (done) return; done = true; clearTimeout(timer); error ? reject(error) : resolve(value); };
    const timer = setTimeout(async () => { await killTree(child); finish(new Error('A operação excedeu o tempo permitido.')); }, timeout);
    child.stdout.on('data', b => { stdout = (stdout + b.toString('utf8')).slice(-4000000); });
    child.stderr.on('data', b => { stderr = (stderr + b.toString('utf8')).slice(-2000); });
    child.once('error', () => finish(new Error('Não foi possível iniciar o componente local.')));
    child.once('close', code => {
      try {
        const value = JSON.parse(stdout.trim().split(/\r?\n/).filter(Boolean).at(-1) || '{}');
        if (code !== 0 || value.type === 'error' || value.error || value.erro) finish(new Error(cleanDiagnostic(value.message || value.error || value.erro || motorFailure(stderr, code))));
        else finish(null, value);
      } catch { finish(new Error(stderr.trim() ? motorFailure(stderr, code) : 'Resposta inválida do motor local.')); }
    });
  });
}
async function secretFile(value, extension = 'json') {
  await fsp.mkdir(tempDir(), { recursive: true }); const file = path.join(tempDir(), `${crypto.randomUUID()}.${extension}`);
  await fsp.writeFile(file, extension === 'json' ? JSON.stringify(value) : value, { mode: 0o600 }); return file;
}
function jobFor(input) {
  const id = typeof input === 'string' ? input : input?.job_id;
  const job = queue.find(j => j.job_id === (id || currentId));
  if (!job) throw new Error('Selecione um documento da fila.'); return job;
}
async function readReport(job) {
  const report = JSON.parse(await fsp.readFile(path.join(job.work_dir, 'report.json'), 'utf8'));
  job.report = report; return report;
}
function register(channel, handler) {
  ipcMain.handle(channel, async (event, ...args) => {
    if (!win || event.sender !== win.webContents || !event.senderFrame || event.senderFrame.url !== win.webContents.getURL()) throw new Error('Origem IPC não autorizada.');
    try { return await handler(...args); } catch (error) { return { ok: false, error: error.message }; }
  });
}
async function selectPdfs(multi) {
  const chosen = await dialog.showOpenDialog(win, { title: multi ? 'Adicionar PDFs à fila' : 'Selecionar PDF', properties: multi ? ['openFile', 'multiSelections'] : ['openFile'], filters: [{ name: 'Documento PDF', extensions: ['pdf'] }] });
  if (chosen.canceled) return null;
  const values = chosen.filePaths.map(file => { const absolute = path.resolve(file); const folder = path.dirname(absolute); selected.set(absolute, folder); return { path: absolute, outputDir: folder }; });
  selectedOutput = values[0]?.outputDir; return multi ? values : values[0];
}
register('pdf:choose', () => selectPdfs(false));
register('pdf:choose-many', () => selectPdfs(true));
register('pdf:output-folder', async () => {
  const chosen = await dialog.showOpenDialog(win, { title: 'Escolher pasta de saída', defaultPath: selectedOutput || undefined, properties: ['openDirectory', 'createDirectory'] });
  if (chosen.canceled) return null; selectedOutput = path.resolve(chosen.filePaths[0]); return selectedOutput;
});
register('pdf:get-queue', () => queue.map(publicJob));
register('pdf:select-job', input => { const job = jobFor(input); currentId = job.job_id; return publicJob(job); });
register('pdf:set-dirty', value => { dirty = value === true; return { ok: true }; });
register('pdf:set-concurrency', async value => {
  const maximum = os.totalmem() >= 6 * 1024 ** 3 && os.cpus().length >= 4 ? 2 : 1;
  if (![1, 2].includes(Number(value)) || Number(value) > maximum) throw new Error('Este computador deve usar um documento por vez (mínimo de 6 GiB de RAM e 4 CPUs para dois).');
  concurrency = Number(value); await persist(); pump(); return { ok: true, concurrency, maximum };
});
register('pdf:start', async config => {
  if (!config || !selected.has(config.pdf) || ![selected.get(config.pdf), selectedOutput].includes(config.outputDir)) throw new Error('Selecione o PDF e a pasta pelos botões do aplicativo.');
  if (![200, 300, 400, 600].includes(Number(config.dpi)) || !['por', 'por+eng'].includes(config.lang) || ![3, 6, 11].includes(Number(config.psm))) throw new Error('Configuração OCR inválida.');
  const input = await fsp.stat(config.pdf); const destination = await fsp.stat(config.outputDir);
  if (!input.isFile() || path.extname(config.pdf).toLowerCase() !== '.pdf' || !destination.isDirectory()) throw new Error('PDF ou pasta de saída inválidos.');
  const flags = {};
  for (const key of ['enhance', 'orientation', 'deskew', 'structure', 'events', 'selective_retry']) if (config.options?.[key] !== undefined && typeof config.options[key] !== 'boolean') throw new Error(`Opção ${key} deve ser booleana.`);
  for (const key of ['enhance', 'orientation', 'deskew', 'structure', 'events', 'selective_retry']) flags[key] = typeof config.options?.[key] === 'boolean' ? config.options[key] : key !== 'structure';
  const identity = crypto.createHash('sha256').update(JSON.stringify(["2.1.0-selective-v1", config.pdf, input.size, input.mtimeMs, Number(config.dpi), config.lang, Number(config.psm), flags])).digest('hex').slice(0, 32);
  if (queue.some(j => j.identity === identity && ['queued', 'running', 'starting'].includes(j.status))) throw new Error('Este documento já está aguardando ou em processamento com a mesma configuração.');
  const base = path.basename(config.pdf, path.extname(config.pdf));
  let output = path.join(config.outputDir, base + '.md'), suffix = 2;
  while (fs.existsSync(output) || fs.existsSync(output + '.part') || queue.some(j => j.output.toLowerCase() === output.toLowerCase())) output = path.join(config.outputDir, `${base}-${suffix++}.md`);
  const job = { job_id: crypto.randomUUID(), engine_version: 4, pipeline_version: "2.1.0-selective-v1", identity, pdf: config.pdf, output, outputDir: config.outputDir, work_dir: path.join(dataDir(), 'conversoes-v2', identity), dpi: Number(config.dpi), lang: config.lang, psm: Number(config.psm), options: flags, status: 'queued', report: { pages: 0, review_pages: [] }, created_at: new Date().toISOString() };
  queue.push(job); secrets.set(job.job_id, typeof config.password === 'string' ? config.password : ''); currentId = job.job_id;
  await persist(); send({ type: 'queued', ...publicJob(job) }); setImmediate(pump); return { ok: true, job_id: job.job_id, output, work_dir: job.work_dir };
});
function pump() {
  while (active.size < concurrency) {
    const job = queue.find(j => j.status === 'queued'); if (!job) break;
    job.status = 'starting'; const task = { child: null, cancelled: false, complete: false, errored: false }; active.set(job.job_id, task);
    runJob(job, task).catch(async error => { job.status = task.cancelled ? 'cancelled' : 'error'; job.error = error.message; active.delete(job.job_id); await persist(); send({ type: job.status, job_id: job.job_id, message: error.message }); pump(); });
  }
}
async function runJob(job, task) {
  send({ type: 'starting', ...publicJob(job) }); await verifyRuntime();
  if (task.cancelled) throw new Error('Documento cancelado antes de iniciar.');
  await fsp.mkdir(job.work_dir, { recursive: true });
  const configPath = await secretFile({ pdf: job.pdf, output: job.output, work_dir: job.work_dir, dpi: job.dpi, lang: job.lang, psm: job.psm, jobs: 1, password: secrets.get(job.job_id) || '', options: job.options, job_id: job.job_id });
  if (task.cancelled) { await fsp.unlink(configPath).catch(() => {}); throw new Error('Documento cancelado antes de iniciar.'); }
  const child = backend(['convert', '--config', configPath]); task.child = child; task.configPath = configPath; job.status = 'running'; persist();
  let stderr = '';
  child.stderr.setEncoding('utf8');
  child.stderr.on('data', value => { stderr = (stderr + value).slice(-64000); });
  const lines = readline.createInterface({ input: child.stdout });
  lines.on('line', line => {
    try {
      const value = JSON.parse(line);
      if (task.cancelled) return;
      if (value.report) job.report = value.report;
      if (value.total) job.report = { ...job.report, pages: value.total };
      if (value.type === 'complete') { task.complete = true; job.status = 'complete'; job.output = value.output || job.output; }
      if (value.type === 'error') { task.errored = true; job.error = cleanDiagnostic(value.message); value.message = job.error; }
      send({ ...value, job_id: job.job_id, pdf: job.pdf, output: job.output, work_dir: job.work_dir, report: job.report });
      if (['page_ready', 'started', 'complete'].includes(value.type)) persist();
    } catch { /* Nenhum texto arbitrário do subprocesso é encaminhado. */ }
  });
  child.once('error', () => { task.errored = true; job.error = 'Não foi possível iniciar o componente local.'; });
  child.once('close', async code => {
    await fsp.unlink(configPath).catch(() => {}); active.delete(job.job_id);
    job.status = task.cancelled ? 'cancelled' : task.complete ? 'complete' : 'error';
    if (!task.complete && !task.cancelled) {
      if (!job.error) job.error = motorFailure(stderr, code);
      await saveMotorDiagnostic(job, code, stderr);
    }
    await persist();
    if (!task.complete || task.cancelled) send({ type: job.status, job_id: job.job_id, message: task.cancelled ? 'Cancelado. As páginas prontas podem ser retomadas.' : job.error + (job.diagnostic_log ? `\nDiagnóstico local: ${job.diagnostic_log}` : ''), report: job.report });
    pump();
  });
}
async function cancelJob(job) {
  const task = active.get(job.job_id); job.status = 'cancelled';
  if (task) { task.cancelled = true; await killTree(task.child); if (task.configPath) await fsp.unlink(task.configPath).catch(() => {}); }
  else send({ type: 'cancelled', job_id: job.job_id, message: 'Documento retirado da fila.' });
  secrets.delete(job.job_id); await persist(); return { ok: true };
}
register('pdf:cancel', input => cancelJob(jobFor(input)));
register('pdf:cancel-all', async () => { const jobs = queue.filter(j => ['queued', 'starting', 'running'].includes(j.status)); for (const job of jobs) { job.status = 'cancelled'; const task = active.get(job.job_id); if (task) task.cancelled = true; } for (const job of jobs) await cancelJob(job); return { ok: true }; });
register('pdf:resume-job', async (input, password) => {
  const job = jobFor(input); if (active.has(job.job_id) || job.status === 'queued') throw new Error('Documento já está ativo.');
  if (['complete'].includes(job.status)) throw new Error('Documento concluído; use exportar ou adicione uma nova conversão.');
  if (job.engine_version !== 4) throw new Error('Este trabalho usa um motor anterior. Seus resultados e revisões foram preservados. Para usar a melhoria de OCR, adicione o PDF como uma nova conversão.');
  secrets.set(job.job_id, typeof password === 'string' ? password : typeof input?.password === 'string' ? input.password : '');
  job.status = 'queued'; delete job.error; await persist(); pump(); return { ok: true, job_id: job.job_id };
});
register('pdf:pages', async input => {
  const job = jobFor(input); const offset = Number(input?.offset || 0), limit = Number(input?.limit || 50);
  if (!Number.isInteger(offset) || offset < 0 || !Number.isInteger(limit) || limit < 1 || limit > 100) throw new Error('Paginação inválida.');
  const args = ['pages', '--work-dir', job.work_dir, '--offset', String(offset), '--limit', String(limit)]; if (input?.only_review) args.push('--only-review'); if (input?.ready_only) args.push('--ready-only');
  if (input?.alert_category) { if (!['text', 'structure', 'information'].includes(input.alert_category)) throw new Error('Categoria de alerta inválida.'); args.push('--alert-category', input.alert_category); }
  return callBackend(args);
});
register('pdf:load-review', async input => {
  const job = jobFor(input); const page = Number(typeof input === 'number' ? input : input?.page);
  if (!Number.isInteger(page) || page < 1 || page > Number(job.report.pages || 0)) throw new Error('Página inválida ou ainda indisponível.');
  const folder = path.join(job.work_dir, `page_${String(page).padStart(4, '0')}`);
  const details = JSON.parse(await fsp.readFile(path.join(folder, 'result.json'), 'utf8'));
  if (!details.ocr_executed) throw new Error('Página ainda não está pronta.');
  const text = await fsp.readFile(path.join(folder, 'recognized.txt'), 'utf8');
  const preview = path.join(folder, 'preview.png');
  if (!fs.existsSync(preview)) {
    const file = await secretFile({ pdf: job.pdf, output: preview, work_dir: job.work_dir, page, password: secrets.get(job.job_id) || '' });
    try { await callBackend(['preview', '--config', file]); } finally { await fsp.unlink(file).catch(() => {}); }
    // Cache de prévias limitado por documento; nunca milhares de PNGs.
    const previews = (await fsp.readdir(job.work_dir)).filter(n => /^page_\d+$/.test(n)).map(n => path.join(job.work_dir, n, 'preview.png')).filter(n => n !== preview && fs.existsSync(n));
    for (const old of previews.slice(0, Math.max(0, previews.length - 11))) await fsp.unlink(old).catch(() => {});
  }
  const bytes = await fsp.readFile(preview); if (bytes.length > 20000000) throw new Error('Prévia excede o limite de exibição.');
  return { text, image: `data:image/png;base64,${bytes.toString('base64')}`, reviewed: Boolean(details.reviewed), details };
});
register('pdf:save-review', async input => {
  const job = jobFor(input); if (!Number.isInteger(input?.page) || input.page < 1 || typeof input.text !== 'string' || input.text.length > 2000000) throw new Error('Revisão inválida.');
  const file = await secretFile(input.text, 'txt');
  try { await callBackend(['review', '--work-dir', job.work_dir, '--page', String(input.page), '--text-file', file]); } finally { await fsp.unlink(file).catch(() => {}); }
  dirty = false; await readReport(job); await persist(); send({ type: 'review_saved', job_id: job.job_id, page: input.page, report: job.report }); return { ok: true, report: job.report };
});
register('pdf:export-reviewed', async input => {
  if (dirty) throw new Error('Salve ou descarte o texto alterado antes de exportar.'); const job = jobFor(input);
  // complete is emitted only after atomic publication and full coverage.
  // The worker can still be closing its pipes when the user clicks export.
  if (active.has(job.job_id) && !active.get(job.job_id).complete) throw new Error('A exportação integral exige o término da conversão.');
  await callBackend(['export', '--work-dir', job.work_dir, '--output', job.output], 600000); await readReport(job); return { ok: true, output: job.output };
});
register('pdf:generate-chunks', async input => {
  if (dirty) throw new Error('Salve ou descarte a revisão antes de gerar lotes.'); const job = jobFor(input);
  if (!input?.profile || typeof input.profile !== 'object') throw new Error('Configure os limites dos lotes.');
  const destination = path.join(job.outputDir, path.basename(job.output, '.md') + '-lotes');
  const file = await secretFile({ ...input.profile, publish_partial: true });
  try { const value = await callBackend(['chunks', '--work-dir', job.work_dir, '--output-dir', destination, '--profile-file', file], 600000); return { ok: true, ...value, output_dir: destination }; } finally { await fsp.unlink(file).catch(() => {}); }
});
register('pdf:open-output', async input => { const job = jobFor(input); if (!fs.existsSync(job.output)) throw new Error('Markdown integral ainda não está disponível.'); const error = await shell.openPath(job.output); if (error) throw new Error(error); return { ok: true }; });
register('pdf:open-folder', async input => { const job = input || currentId ? jobFor(input) : null; const folder = job?.outputDir || selectedOutput; if (!folder) throw new Error('Escolha uma pasta.'); const error = await shell.openPath(folder); if (error) throw new Error(error); return { ok: true }; });
async function createWindow() {
  win = new BrowserWindow({ width: 1280, height: 920, minWidth: 1000, minHeight: 720, title: 'DocReady AI 2.1.1', backgroundColor: '#f4f7fb', autoHideMenuBar: true, show: false, webPreferences: { preload: path.join(__dirname, 'preload.js'), nodeIntegration: false, contextIsolation: true, sandbox: true, webSecurity: true, spellcheck: false } });
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' })); win.webContents.on('will-navigate', event => event.preventDefault());
  win.on('close', event => {
    if (!quitting && (active.size || dirty || queue.some(j => j.status === 'queued'))) {
      event.preventDefault(); dialog.showMessageBox(win, { type: 'question', title: 'Fechar aplicativo?', buttons: ['Continuar', 'Cancelar tarefas e sair'], defaultId: 0, cancelId: 0, message: dirty ? 'Há uma revisão não salva.' : 'Há documentos em processamento ou na fila.', detail: 'As páginas salvas permanecem no cache. Revisões não salvas serão perdidas.' }).then(async answer => { if (answer.response === 1) { quitting = true; for (const job of queue.filter(j => ['queued', 'starting', 'running'].includes(j.status))) await cancelJob(job); await persist(); win.destroy(); app.quit(); } });
    }
  });
  win.once('ready-to-show', () => win.show()); await win.loadFile(path.join(__dirname, 'index.html'));
}
const single = app.requestSingleInstanceLock();
if (!single) app.quit();
else {
  app.on('second-instance', () => { if (win) { if (win.isMinimized()) win.restore(); win.focus(); } });
  app.whenReady().then(async () => {
    session.defaultSession.setPermissionRequestHandler((_webContents, _permission, callback) => callback(false));
    session.defaultSession.webRequest.onBeforeRequest((details, callback) => callback({ cancel: /^(https?|wss?|ftp):/i.test(details.url) }));
    await fsp.mkdir(tempDir(), { recursive: true }); for (const file of await fsp.readdir(tempDir())) if (/^[\da-f-]+\.(json|txt)$/i.test(file)) await fsp.unlink(path.join(tempDir(), file)).catch(() => {});
    try {
      const saved = JSON.parse(await fsp.readFile(queuePath(), 'utf8'));
      queue = (Array.isArray(saved.jobs) ? saved.jobs : []).filter(j => typeof j.job_id === 'string' && typeof j.pdf === 'string' && typeof j.output === 'string' && typeof j.work_dir === 'string');
      for (const job of queue) { if (['running', 'starting', 'queued'].includes(job.status)) job.status = 'interrupted'; delete job.password; }
    } catch { queue = []; }
    await persist(); await createWindow();
  }).catch(error => { dialog.showErrorBox('Erro ao abrir o aplicativo', error.message); app.quit(); });
  app.on('window-all-closed', () => app.quit());
}
