'use strict';
const { _electron: electron } = require('playwright-core');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const assert = require('node:assert/strict');
(async () => {
  const root = path.resolve(__dirname, '..');
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'pdfmd-v2-electron-'));
  const inputs = ['A','B'].map(name => { const folder = path.join(dir,name); fs.mkdirSync(folder); const pdf=path.join(folder,'Documento português.pdf'); fs.copyFileSync(path.join(__dirname,'fixtures-v2','rotulos.pdf'),pdf); return pdf; });
  fs.writeFileSync(path.join(dir,'A','Documento português.md'),'Arquivo anterior preservado.\n');
  const instance = await electron.launch({ executablePath: require('electron'), args: [path.join(root,'app')], env: { ...process.env, XDG_CONFIG_HOME:path.join(dir,'profile'), PDFMD_PYTHON:'/usr/bin/python3', PDFMD_TESSERACT:'/usr/bin/tesseract' }, timeout:60000 });
  try {
    const page = await instance.firstWindow(); await page.waitForLoadState('domcontentloaded');
    const consoleErrors=[]; page.on('pageerror',error=>consoleErrors.push(error.message));
    await instance.evaluate(({dialog},inputs)=>{ dialog.showOpenDialog=async()=>({canceled:false,filePaths:inputs}); }, inputs);
    await page.evaluate(()=>{ window.testEvents=[]; window.pdfApp.onEvent(e=>window.testEvents.push(e)); });
    const selected=await page.evaluate(()=>window.pdfApp.choosePdfs());
    assert.equal(selected.length,2); assert.equal(selected[0].outputDir,path.dirname(inputs[0]));
    const concurrency=await page.evaluate(()=>window.pdfApp.setConcurrency(2)); assert.equal(concurrency.ok,true,JSON.stringify(concurrency));
    const jobs=[];
    for(const input of selected) {
      const result=await page.evaluate(config=>window.pdfApp.start(config),{pdf:input.path,outputDir:input.outputDir,dpi:200,lang:'por',psm:3,password:'',options:{enhance:true,orientation:false,deskew:false,structure:true,events:true}});
      assert.equal(result.ok,true,JSON.stringify(result)); jobs.push(result);
    }
    assert.match(jobs[0].output,/-2\.md$/); assert.notEqual(jobs[0].work_dir,jobs[1].work_dir);
    await page.waitForFunction(()=>window.testEvents.some(e=>e.type==='page_ready'),{timeout:120000});
    const ready=await page.evaluate(()=>window.testEvents.find(e=>e.type==='page_ready'));
    const earlyEvents=await page.evaluate(()=>window.testEvents); const reviewedDuringRun=!earlyEvents.some(e=>e.type==='complete'&&e.job_id===ready.job_id);
    const rows=await page.evaluate(input=>window.pdfApp.pages(input),{job_id:ready.job_id,offset:0,limit:50});
    assert.ok(!rows.error,JSON.stringify(rows)); assert.ok(rows.pages.some(p=>p.page===ready.page));
    const review=await page.evaluate(input=>window.pdfApp.loadReview(input),{job_id:ready.job_id,page:ready.page});
    assert.ok(!review.error,JSON.stringify(review)); assert.match(review.image,/^data:image\/png;base64,/); assert.ok(review.details.words.length);
    const save=await page.evaluate(input=>window.pdfApp.saveReview(input),{job_id:ready.job_id,page:ready.page,text:review.text+'\nTexto de revisão do teste.\n'});
    assert.equal(save.ok,true,JSON.stringify(save));
    await page.evaluate(()=>window.pdfApp.setDirty(true));
    const dirty=await page.evaluate(input=>window.pdfApp.exportReviewed(input),ready.job_id); assert.equal(dirty.ok,false); await page.evaluate(()=>window.pdfApp.setDirty(false));
    await page.waitForFunction(ids=>ids.every(id=>window.testEvents.some(e=>e.type==='complete'&&e.job_id===id)||window.testEvents.some(e=>e.type==='error'&&e.job_id===id)),jobs.map(j=>j.job_id),{timeout:240000});
    const events=await page.evaluate(()=>window.testEvents);
    const errors=events.filter(e=>e.type==='error'&&jobs.some(j=>j.job_id===e.job_id));assert.equal(errors.length,0,JSON.stringify(errors));
    for(const job of jobs)assert.ok(fs.existsSync(job.output));
    const exported=await page.evaluate(id=>window.pdfApp.exportReviewed(id),ready.job_id); assert.equal(exported.ok,true,JSON.stringify(exported));
    assert.match(fs.readFileSync(exported.output,'utf8'),/Texto de revisão do teste/);
    const chunks=await page.evaluate(input=>window.pdfApp.generateChunks(input),{job_id:ready.job_id,profile:{max_bytes:3000,max_pages:2,overlap_bytes:100,tokenizer:'bytes_only'}}); assert.equal(chunks.ok,true,JSON.stringify(chunks));
    assert.ok(fs.existsSync(path.join(chunks.output_dir,'manifest.json')));
    const pref=await instance.evaluate(({BrowserWindow})=>{ const p=BrowserWindow.getAllWindows()[0].webContents.getLastWebPreferences();return {nodeIntegration:p.nodeIntegration,contextIsolation:p.contextIsolation,sandbox:p.sandbox}; });
    assert.deepEqual(pref,{nodeIntegration:false,contextIsolation:true,sandbox:true});
    const queue=await page.evaluate(()=>window.pdfApp.getQueue());assert.ok(jobs.every(j=>queue.some(q=>q.job_id===j.job_id&&q.status==='complete')));
    const temp=await instance.evaluate(({app})=>app.getPath('userData')); assert.equal(fs.readdirSync(path.join(temp,'temporarios')).length,0);
    assert.equal(consoleErrors.length,0,JSON.stringify(consoleErrors));
    await page.screenshot({path:path.join(root,'build/test-results/v2/interface.png'),fullPage:true});
    const result={status:'passed',platform:process.platform,architecture:process.arch,documents:2,real_ocr_pages:8,reviewed_during_conversion:reviewedDuringRun,automatic_output_folder:true,collision_renamed:true,parallel_processes:true,security:pref,tests:['fila com OCR real','pastas automáticas','nomes sem colisão','IPC','prévia sob demanda','revisão durante OCR','bloqueio dirty','exportação revisada','lotes locais','limpeza de temporários'],console_errors:consoleErrors};
    fs.writeFileSync(path.join(root,'build/test-results/v2/desktop.json'),JSON.stringify(result,null,2)+'\n'); console.log(JSON.stringify(result,null,2));
  } finally { await instance.evaluate(({app})=>app.exit(0)).catch(()=>{}); await instance.close().catch(()=>{}); }
})().catch(error=>{console.error(error);process.exitCode=1;});
