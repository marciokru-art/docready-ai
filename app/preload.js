'use strict';

const { contextBridge, ipcRenderer } = require('electron');

const api = {
  choosePdf: () => ipcRenderer.invoke('pdf:choose'),
  choosePdfs: () => ipcRenderer.invoke('pdf:choose-many'),
  chooseOutput: () => ipcRenderer.invoke('pdf:output-folder'),
  start: config => ipcRenderer.invoke('pdf:start', config),
  getQueue: () => ipcRenderer.invoke('pdf:get-queue'),
  selectJob: jobId => ipcRenderer.invoke('pdf:select-job', jobId),
  resumeJob: (input, password) => ipcRenderer.invoke('pdf:resume-job', input, password || ''),
  cancel: jobId => typeof jobId === 'undefined' ? ipcRenderer.invoke('pdf:cancel') : ipcRenderer.invoke('pdf:cancel', jobId),
  cancelAll: () => ipcRenderer.invoke('pdf:cancel-all'),
  setConcurrency: concurrency => ipcRenderer.invoke('pdf:set-concurrency', concurrency),
  setDirty: dirty => ipcRenderer.invoke('pdf:set-dirty', Boolean(dirty)),
  pages: input => ipcRenderer.invoke('pdf:pages', input),
  loadReview: input => ipcRenderer.invoke('pdf:load-review', input),
  saveReview: input => ipcRenderer.invoke('pdf:save-review', input),
  exportReviewed: jobId => ipcRenderer.invoke('pdf:export-reviewed', jobId),
  generateChunks: input => ipcRenderer.invoke('pdf:generate-chunks', input),
  openOutput: jobId => ipcRenderer.invoke('pdf:open-output', jobId),
  openFolder: jobId => ipcRenderer.invoke('pdf:open-folder', jobId),
  onEvent: callback => {
    if (typeof callback !== 'function') throw new Error('Callback inválido.');
    const handler = (_event, value) => callback(value);
    ipcRenderer.on('pdf:event', handler);
    return () => ipcRenderer.removeListener('pdf:event', handler);
  },
};

contextBridge.exposeInMainWorld('pdfOCR', api);
// Compatibilidade temporária com integrações da v1; a UI v2 usa pdfOCR.
contextBridge.exposeInMainWorld('pdfApp', api);
