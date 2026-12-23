(() => {
  "use strict";

  const PAGE_LIMIT = 50;
  const ALERT_CATEGORIES = ["text", "structure", "information"];
  const ALERT_LABELS = { text: "Texto", structure: "Estrutura", information: "Informação" };
  const state = {
    files: [],
    outputOverride: "",
    concurrency: 1,
    queue: [],
    selectedJobId: "",
    activeView: "setup",
    selectedPage: null,
    pageOffset: 0,
    pageTotal: 0,
    pageRows: [],
    lowConfidence: false,
    readyOnly: true,
    alertCategory: "",
    reviewLoading: false,
    reviewLoaded: false,
    previewSource: "",
    previewDetails: {},
    reviewLoadId: 0,
    dirty: false,
    reviewSavedText: "",
    reviewSavedReviewed: false,
    exporting: false,
    passwordCleared: true,
    unsubscribe: null,
    dirtyContinuation: null,
    dirtyAllowDiscard: true,
    logs: Object.create(null),
  };

  const refs = {};

  function getBridge() {
    return window.pdfOCR || window.pdfApp || {};
  }

  function nonEmptyString(value) {
    return typeof value === "string" && value.trim() ? value.trim() : "";
  }

  function asInteger(value, fallback = 0) {
    const number = Number(value);
    return Number.isFinite(number) ? Math.floor(number) : fallback;
  }

  function positiveInteger(value, fallback = 0) {
    const number = asInteger(value, fallback);
    return number > 0 ? number : fallback;
  }

  function display(value, fallback = "") {
    return nonEmptyString(value) || fallback;
  }

  function booleanValue(value) {
    if (typeof value === "string") return !["", "0", "false", "no", "não", "nao"].includes(value.trim().toLowerCase());
    return Boolean(value);
  }

  function alertCategoriesOf(page) {
    const source = page && typeof page === "object" ? page : {};
    const categories = ALERT_CATEGORIES.filter((category) => booleanValue(source[`${category}_alert`]));
    if (categories.length || !Array.isArray(source.alerts)) return categories;
    return [...new Set(source.alerts.map((alert) => alert && alert.category).filter((category) => ALERT_CATEGORIES.includes(category)))];
  }

  function reviewRecommendedOf(page) {
    return booleanValue(page && page.review_needed);
  }

  function alertCountsFrom(report, rows = []) {
    const source = report && typeof report === "object" ? report.alert_pages : null;
    const hasReportCategories = source && typeof source === "object" && ALERT_CATEGORIES.some((category) => Array.isArray(source[category]));
    const reportedCounts = report && report.alert_counts && typeof report.alert_counts === "object" ? report.alert_counts : null;
    const hasReportedCounts = reportedCounts && ALERT_CATEGORIES.some((category) => reportedCounts[category] != null);
    const counts = Object.fromEntries(ALERT_CATEGORIES.map((category) => [category, 0]));
    if (hasReportCategories) {
      ALERT_CATEGORIES.forEach((category) => { counts[category] = new Set((Array.isArray(source[category]) ? source[category] : []).map((page) => String(page))).size; });
    } else if (hasReportedCounts) {
      ALERT_CATEGORIES.forEach((category) => { counts[category] = positiveInteger(reportedCounts[category], 0); });
    } else {
      rows.forEach((page) => alertCategoriesOf(page).forEach((category) => { counts[category] += 1; }));
    }
    return counts;
  }

  function alertCountsText(counts) {
    return `Alertas · Texto: ${counts.text || 0} · Estrutura: ${counts.structure || 0} · Informação: ${counts.information || 0}`;
  }

  function setText(element, value) {
    if (element) element.textContent = value == null ? "" : String(value);
  }

  function setPath(element, value, emptyLabel) {
    const path = nonEmptyString(value);
    setText(element, path || emptyLabel);
    if (element) {
      element.classList.toggle("is-empty", !path);
      element.title = path;
    }
  }

  function pathParent(filePath) {
    const source = nonEmptyString(filePath);
    if (!source) return "";
    const normalized = source.replace(/[\\/]+$/, "");
    const separator = Math.max(normalized.lastIndexOf("/"), normalized.lastIndexOf("\\"));
    return separator > 0 ? normalized.slice(0, separator) : "";
  }

  function pathName(filePath) {
    const source = nonEmptyString(filePath);
    const separator = Math.max(source.lastIndexOf("/"), source.lastIndexOf("\\"));
    return separator >= 0 ? source.slice(separator + 1) : source;
  }

  function shortPath(value, max = 72) {
    const path = nonEmptyString(value);
    if (path.length <= max) return path;
    return `${path.slice(0, Math.max(8, max - 25))}…${path.slice(-22)}`;
  }

  function jobIdOf(job) {
    return nonEmptyString(job && (job.job_id || job.id));
  }

  function jobPdf(job) {
    return nonEmptyString(job && (job.pdf || job.path || job.input));
  }

  function isReadyStatus(status) {
    return ["complete", "completed", "done", "ready", "finished"].includes(String(status || "").toLowerCase());
  }

  function isRunningStatus(status) {
    return ["running", "starting", "started", "processing", "active"].includes(String(status || "").toLowerCase());
  }

  function statusLabel(status) {
    const value = String(status || "queued").toLowerCase();
    const labels = {
      queued: "Na fila",
      pending: "Na fila",
      waiting: "Aguardando",
      running: "Processando",
      started: "Processando",
      processing: "Processando",
      active: "Processando",
      complete: "Concluído",
      completed: "Concluído",
      done: "Concluído",
      ready: "Pronto para revisão",
      finished: "Concluído",
      paused: "Pausado",
      interrupted: "Interrompido · retomar",
      starting: "Verificando componentes",
      waiting_password: "Aguardando senha",
      error: "Erro",
      failed: "Erro",
      cancelled: "Cancelado",
      canceled: "Cancelado",
    };
    return labels[value] || (value ? value : "Na fila");
  }

  function statusClass(status) {
    const value = String(status || "queued").toLowerCase();
    if (isRunningStatus(value)) return "is-running";
    if (isReadyStatus(value)) return "is-ready";
    if (["error", "failed"].includes(value)) return "is-error";
    if (["cancelled", "canceled"].includes(value)) return "is-cancelled";
    return "";
  }

  function showNotice(message, kind = "info", duration = 5200) {
    if (!refs.noticeRegion) return;
    const notice = document.createElement("div");
    notice.className = `notice${kind === "error" ? " is-error" : kind === "success" ? " is-success" : ""}`;
    const icon = document.createElement("span");
    icon.className = "notice-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = kind === "error" ? "!" : kind === "success" ? "✓" : "i";
    const text = document.createElement("p");
    text.className = "notice-text";
    text.textContent = display(message, "Operação concluída.");
    notice.append(icon, text);
    refs.noticeRegion.append(notice);
    window.setTimeout(() => notice.remove(), duration);
  }

  async function bridgeCall(name, argument, ...rest) {
    const bridge = getBridge();
    const method = bridge[name];
    if (typeof method !== "function") {
      showNotice(`A ação “${name}” não está disponível nesta sessão.`, "error");
      return null;
    }
    try {
      const result = rest.length ? method(argument, ...rest) : typeof argument === "undefined" ? method() : method(argument);
      return await Promise.resolve(result);
    } catch (error) {
      showNotice(error && error.message ? error.message : "Não foi possível concluir a operação.", "error");
      return null;
    }
  }

  function setDirty(value) {
    const dirty = Boolean(value);
    if (state.dirty === dirty) return;
    state.dirty = dirty;
    const bridge = getBridge();
    if (typeof bridge.setDirty === "function") {
      try { Promise.resolve(bridge.setDirty(dirty)).catch(() => {}); } catch (_) { /* bridge may be unavailable during unload */ }
    }
    updateActionAvailability();
  }

  function setHeadingState(kind, label) {
    refs.headingStatus.dataset.state = kind;
    setText(refs.headingStatusText, label);
  }

  function setWorkflowStep(stage) {
    const order = ["setup", "queue", "review"];
    const activeIndex = order.indexOf(stage);
    refs.workflowSteps.forEach((button) => {
      const index = order.indexOf(button.dataset.step);
      button.classList.toggle("is-active", button.dataset.step === stage);
      button.classList.toggle("is-done", index >= 0 && index < activeIndex);
      button.setAttribute("aria-current", button.dataset.step === stage ? "step" : "false");
    });
  }

  function setView(view) {
    const next = ["setup", "queue", "review"].includes(view) ? view : "setup";
    state.activeView = next;
    refs.setupView.classList.toggle("is-hidden", next !== "setup");
    refs.queuePanel.classList.toggle("is-hidden", next !== "queue");
    refs.progressPanel.classList.toggle("is-hidden", next !== "queue" || !state.selectedJobId);
    refs.reviewPanel.classList.toggle("is-hidden", next !== "review");
    refs.chunksPanel.classList.toggle("is-hidden", next !== "review" || !isReviewableJob());
    setWorkflowStep(next);
    updateActionAvailability();
  }

  function selectedJob() {
    return state.queue.find((job) => jobIdOf(job) === state.selectedJobId) || null;
  }

  function selectedJobReady() {
    const job = selectedJob();
    return Boolean(job && isReadyStatus(job.status));
  }

  function isReviewableJob(job = selectedJob()) {
    if (!job) return false;
    if (isReadyStatus(job.status)) return true;
    const report = job.report && typeof job.report === "object" ? job.report : {};
    const counts = report.counts && typeof report.counts === "object" ? report.counts : {};
    return positiveInteger(counts.ready, 0) > 0 || positiveInteger(report.ocr_pages_completed, 0) > 0;
  }

  function isSelectedJobReady() {
    return selectedJobReady();
  }

  function updateActionAvailability() {
    const hasFiles = state.files.length > 0;
    const hasJob = Boolean(selectedJob());
    const ready = selectedJobReady();
    const reviewable = isReviewableJob();
    const running = Boolean(selectedJob() && isRunningStatus(selectedJob().status));
    refs.choosePdfButton.disabled = state.exporting;
    refs.choosePdfsButton.disabled = state.exporting;
    refs.chooseOutputButton.disabled = state.exporting;
    refs.passwordInput.disabled = false;
    refs.convertButton.disabled = !hasFiles || state.exporting;
    refs.cancelButton.disabled = !hasJob || !["queued", "pending", "starting", "running", "started", "processing", "active"].includes(String(selectedJob()?.status || ""));
    refs.resumeButton.disabled = !hasJob || running || ready || !["paused", "waiting_password", "error", "failed", "cancelled", "canceled", "interrupted"].includes(String(selectedJob() && selectedJob().status || "").toLowerCase());
    refs.cancelAllButton.disabled = !state.queue.some((job) => !["complete", "completed", "done", "ready", "finished", "cancelled", "canceled", "error", "failed"].includes(String(job.status || "").toLowerCase()));
    refs.openMarkdownButton.disabled = !hasJob || !nonEmptyString(selectedJob() && selectedJob().output);
    refs.openFolderButton.disabled = !hasJob || !nonEmptyString(selectedJob() && (selectedJob().outputDir || selectedJob().output));
    refs.exportButton.disabled = !ready || state.reviewLoading || state.exporting;
    refs.skipReviewExportButton.disabled = !ready || state.reviewLoading || state.exporting;
    refs.skipReviewExportButton.title = !ready ? "Disponível após concluir o OCR de todas as páginas." : "Exporta todas as páginas sem exigir revisão manual; mantém revisões salvas e alertas.";
    refs.saveReviewButton.disabled = !reviewable || !state.selectedPage || state.reviewLoading || !state.reviewLoaded || state.exporting;
    refs.reviewText.disabled = !state.reviewLoaded || state.reviewLoading || state.exporting;
    refs.reviewJobSelect.disabled = state.exporting;
    refs.generateChunksButton.disabled = !reviewable || state.exporting;
    refs.workflowSteps.forEach((button) => { button.disabled = state.exporting; });
  }

  function normalizeChosenFile(item) {
    const source = item && typeof item === "object" ? item : { path: item };
    const path = nonEmptyString(source.path || source.pdf || source.file);
    if (!path) return null;
    const defaultOutputDir = nonEmptyString(source.outputDir) || pathParent(path);
    return { path, defaultOutputDir, outputDir: state.outputOverride || defaultOutputDir };
  }

  function renderSelection() {
    refs.selectedFiles.replaceChildren();
    if (!state.files.length) {
      const empty = document.createElement("div");
      empty.className = "empty-selection";
      empty.id = "emptySelection";
      empty.textContent = "Nenhum PDF selecionado. O original será preservado.";
      refs.selectedFiles.append(empty);
    } else {
      state.files.forEach((file, index) => {
        const row = document.createElement("div");
        row.className = "file-row";
        const number = document.createElement("span");
        number.className = "file-index";
        number.textContent = String(index + 1).padStart(2, "0");
        const copy = document.createElement("div");
        copy.className = "file-copy";
        const name = document.createElement("strong");
        name.textContent = pathName(file.path);
        name.title = file.path;
        const output = document.createElement("small");
        output.textContent = `Saída: ${shortPath(file.outputDir || file.defaultOutputDir || "pasta pai")}`;
        output.title = file.outputDir || file.defaultOutputDir || "";
        copy.append(name, output);
        const remove = document.createElement("button");
        remove.className = "file-remove";
        remove.type = "button";
        remove.dataset.fileIndex = String(index);
        remove.setAttribute("aria-label", `Remover ${pathName(file.path)}`);
        remove.textContent = "×";
        row.append(number, copy, remove);
        refs.selectedFiles.append(row);
      });
    }
    const first = state.files[0];
    setText(refs.pdfPath, first ? first.path : "");
    setPath(refs.outputPath, state.outputOverride || (state.files.length === 1 ? first.outputDir : ""), "Pasta de cada PDF (padrão)");
    refs.overrideOutputCheckbox.checked = Boolean(state.outputOverride);
    updateActionAvailability();
  }

  async function choosePdf() {
    if (!(await guardDirty(true))) return;
    const result = await bridgeCall("choosePdf");
    if (!result || result.error) {
      if (result && result.error) showNotice(result.error, "error");
      return;
    }
    state.outputOverride = "";
    const file = normalizeChosenFile(result);
    if (!file) {
      showNotice("Nenhum arquivo PDF foi selecionado.", "info");
      return;
    }
    state.files = [file];
    renderSelection();
    showNotice("PDF selecionado. A fila existente foi preservada.", "success");
  }

  async function choosePdfs() {
    if (!(await guardDirty(true))) return;
    const result = await bridgeCall("choosePdfs");
    if (!result || result.error) {
      if (result && result.error) showNotice(result.error, "error");
      return;
    }
    state.outputOverride = "";
    const entries = Array.isArray(result) ? result : Array.isArray(result.files) ? result.files : [];
    const files = entries.map(normalizeChosenFile).filter(Boolean);
    if (!files.length) {
      showNotice("Nenhum PDF foi selecionado.", "info");
      return;
    }
    state.files = files;
    renderSelection();
    showNotice(`${files.length} ${files.length === 1 ? "PDF selecionado" : "PDFs selecionados"}. A fila existente foi preservada.`, "success");
  }

  async function chooseOutput() {
    if (!(await guardDirty(true))) return;
    const result = await bridgeCall("chooseOutput");
    const path = typeof result === "string" ? result : result && nonEmptyString(result.path);
    if (!path) {
      if (result && result.error) showNotice(result.error, "error");
      return;
    }
    state.outputOverride = path;
    state.files = state.files.map((file) => ({ ...file, outputDir: path }));
    refs.overrideOutputCheckbox.checked = true;
    renderSelection();
    showNotice("Pasta aplicada à seleção atual.", "success");
  }

  function toggleOutputOverride() {
    if (refs.overrideOutputCheckbox.checked) {
      if (!state.outputOverride) {
        refs.overrideOutputCheckbox.checked = false;
        showNotice("Escolha uma pasta antes de aplicá-la a todos os PDFs.", "info");
        return;
      }
      state.files = state.files.map((file) => ({ ...file, outputDir: state.outputOverride }));
    } else {
      state.outputOverride = "";
      state.files = state.files.map((file) => ({ ...file, outputDir: file.defaultOutputDir }));
    }
    renderSelection();
  }

  function optionsFromForm() {
    return {
      enhance: Boolean(refs.enhanceOption.checked),
      orientation: Boolean(refs.orientationOption.checked),
      deskew: Boolean(refs.deskewOption.checked),
      structure: Boolean(refs.structureOption.checked),
      events: Boolean(refs.eventsOption.checked),
      selective_retry: Boolean(refs.selectiveRetryOption.checked),
    };
  }

  function selectedOutput(file) {
    return state.outputOverride || file.outputDir || file.defaultOutputDir || pathParent(file.path);
  }

  async function startConversion() {
    if (!state.files.length) {
      showNotice("Selecione ao menos um PDF antes de enfileirar.", "error");
      refs.choosePdfsButton.focus();
      return;
    }
    const password = refs.passwordInput.value || "";
    const configs = state.files.map((file) => ({
      pdf: file.path,
      outputDir: selectedOutput(file),
      dpi: Number(refs.dpiSelect.value),
      lang: refs.langSelect.value,
      psm: Number(refs.psmSelect.value),
      password,
      options: optionsFromForm(),
      concurrency: state.concurrency,
    }));
    let added = 0;
    let lastAddedId = "";
    setHeadingState("running", "Enfileirando conversões");
    for (const config of configs) {
      const result = await bridgeCall("start", config);
      if (result && result.ok !== false) {
        const jobId = nonEmptyString(result.job_id || result.id);
        if (jobId) {
          lastAddedId = jobId;
          upsertJob({ job_id: jobId, pdf: config.pdf, outputDir: config.outputDir, status: "queued" });
          state.logs[jobId] = [];
        }
        added += 1;
      } else if (result && result.error) {
        showNotice(`${pathName(config.pdf)}: ${result.error}`, "error", 7000);
      }
    }
    refs.passwordInput.value = "";
    state.passwordCleared = true;
    if (added) {
      await refreshQueue(false);
      setView("queue");
      showNotice(`${added} ${added === 1 ? "item adicionado" : "itens adicionados"} à fila.`, "success");
      if (lastAddedId) selectJobInternal(lastAddedId, false);
    } else {
      setHeadingState("error", "Não foi possível enfileirar");
    }
  }

  function upsertJob(incoming) {
    const id = jobIdOf(incoming);
    if (!id) return;
    const index = state.queue.findIndex((job) => jobIdOf(job) === id);
    if (index < 0) state.queue.push({ ...incoming, job_id: id });
    else state.queue[index] = { ...state.queue[index], ...incoming, job_id: id };
  }

  function normalizeQueue(value) {
    const list = Array.isArray(value) ? value : value && Array.isArray(value.jobs) ? value.jobs : [];
    return list.filter((job) => job && jobIdOf(job)).map((job) => ({ ...job, job_id: jobIdOf(job) }));
  }

  async function refreshQueue(showError = true) {
    const result = await bridgeCall("getQueue");
    if (result == null) return;
    const list = normalizeQueue(result);
    if (list.length || !state.queue.length) state.queue = list;
    if (state.selectedJobId && !state.queue.some((job) => jobIdOf(job) === state.selectedJobId)) state.selectedJobId = "";
    renderQueue();
    renderReviewJobOptions();
    if (state.selectedJobId) syncSelectedJobView();
    if (!state.queue.length && showError) setHeadingState("idle", "Pronto para começar");
  }

  function renderQueue() {
    refs.jobList.replaceChildren();
    if (!state.queue.length) {
      const empty = document.createElement("div");
      empty.className = "queue-empty";
      empty.id = "queueEmpty";
      empty.textContent = "Nenhum item na fila ainda.";
      refs.jobList.append(empty);
    } else {
      state.queue.forEach((job) => {
        const id = jobIdOf(job);
        const row = document.createElement("div");
        row.className = `job-row${id === state.selectedJobId ? " is-selected" : ""}`;
        row.dataset.jobId = id;
        row.setAttribute("role", "listitem");
        const primary = document.createElement("div");
        primary.className = "job-primary";
        const name = document.createElement("strong");
        name.textContent = pathName(jobPdf(job)) || `Job ${id}`;
        name.title = jobPdf(job);
        const idText = document.createElement("small");
        idText.textContent = `ID ${id}`;
        primary.append(name, idText);
        const status = document.createElement("div");
        status.className = `job-status ${statusClass(job.status)}`;
        const dot = document.createElement("span");
        dot.className = "job-status-dot";
        const statusText = document.createElement("span");
        statusText.textContent = statusLabel(job.status);
        status.append(dot, statusText);
        const secondary = document.createElement("div");
        secondary.className = "job-secondary";
        const output = document.createElement("small");
        output.textContent = shortPath(job.outputDir || job.output || "Destino pendente");
        output.title = job.outputDir || job.output || "";
        secondary.append(output);
        const actions = document.createElement("div");
        actions.className = "job-actions";
        const addAction = (label, action, disabled = false) => {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "button button-secondary";
          button.dataset.action = action;
          button.dataset.jobId = id;
          button.textContent = label;
          button.disabled = disabled;
          actions.append(button);
        };
        if (isReviewableJob(job)) addAction("Revisar", "review");
        if (["paused", "waiting_password", "error", "failed", "cancelled", "canceled", "interrupted"].includes(String(job.status || "").toLowerCase())) addAction("Retomar", "resume");
        if (!isReadyStatus(job.status) && !["cancelled", "canceled", "error", "failed"].includes(String(job.status || "").toLowerCase())) addAction("Cancelar", "cancel", false);
        if (nonEmptyString(job.output)) addAction("Abrir", "open", false);
        row.append(primary, status, secondary, actions);
        refs.jobList.append(row);
      });
    }
    const running = state.queue.filter((job) => isRunningStatus(job.status)).length;
    const ready = state.queue.filter((job) => isReadyStatus(job.status)).length;
    const review = state.queue.filter((job) => isReadyStatus(job.status) && reviewCount(job) > 0).length;
    setText(refs.queueCount, `${state.queue.length} ${state.queue.length === 1 ? "item" : "itens"}`);
    setText(refs.queueRunningCount, running);
    setText(refs.queueReadyCount, ready);
    setText(refs.queueReviewCount, review);
    updateActionAvailability();
  }

  function reviewCount(job) {
    const report = job && job.report && typeof job.report === "object" ? job.report : {};
    if (Array.isArray(report.review_pages)) return report.review_pages.length;
    if (Array.isArray(report.pages)) return report.pages.filter((page) => page && (page.review_needed || page.review)).length;
    return 0;
  }

  function updateReviewSummary(job = selectedJob()) {
    if (!job) return;
    const flagged = reviewCount(job);
    const report = job.report && typeof job.report === "object" ? job.report : {};
    const counts = alertCountsFrom(report);
    const reviewText = flagged ? `${flagged} ${flagged === 1 ? "página com revisão recomendada" : "páginas com revisão recomendada"}.` : "Nenhuma página com revisão recomendada.";
    setText(refs.reviewSummary, `${reviewText} ${alertCountsText(counts)} A revisão é opcional.`);
    setText(refs.alertCounts, alertCountsText(counts));
  }

  function resetProgress() {
    refs.progressFill.style.width = "0%";
    refs.progressTrack.setAttribute("aria-valuenow", "0");
    setText(refs.progressPercent, "0%");
    setText(refs.progressPages, "Página 0 de 0");
    setText(refs.progressMessage, "Aguardando evento…");
    setText(refs.progressDetail, "Os eventos do item selecionado aparecerão aqui.");
    refs.logList.replaceChildren();
  }

  function appendLog(jobId, message) {
    const text = nonEmptyString(message);
    if (!jobId || !text) return;
    if (!state.logs[jobId]) state.logs[jobId] = [];
    state.logs[jobId].push(text);
    state.logs[jobId] = state.logs[jobId].slice(-80);
    if (jobId !== state.selectedJobId) return;
    const entry = document.createElement("div");
    entry.className = "log-entry";
    const time = document.createElement("span");
    time.className = "log-time";
    time.textContent = new Date().toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    const logMessage = document.createElement("span");
    logMessage.className = "log-message";
    logMessage.textContent = text;
    entry.append(time, logMessage);
    refs.logList.append(entry);
    refs.logList.scrollTop = refs.logList.scrollHeight;
  }

  function renderSelectedLogs() {
    refs.logList.replaceChildren();
    (state.logs[state.selectedJobId] || []).forEach((message) => {
      const entry = document.createElement("div");
      entry.className = "log-entry";
      const time = document.createElement("span");
      time.className = "log-time";
      time.textContent = "—";
      const logMessage = document.createElement("span");
      logMessage.className = "log-message";
      logMessage.textContent = message;
      entry.append(time, logMessage);
      refs.logList.append(entry);
    });
    refs.logList.scrollTop = refs.logList.scrollHeight;
  }

  function updateProgress(event, job) {
    const total = Math.max(0, positiveInteger(event.total, positiveInteger(job && job.total, 0)));
    const page = Math.max(0, asInteger(event.page, 0));
    const percentage = total ? Math.min(100, Math.max(0, Math.round((page / total) * 100))) : 0;
    refs.progressFill.style.width = `${percentage}%`;
    refs.progressTrack.setAttribute("aria-valuenow", String(percentage));
    setText(refs.progressPercent, `${percentage}%`);
    setText(refs.progressPages, `Página ${page} de ${total}`);
    setText(refs.progressMessage, display(event.message, page ? `Processando página ${page}…` : "Preparando documento…"));
    setText(refs.progressDetail, page ? "Reconhecendo caracteres e estrutura localmente." : "Aguardando o início do processamento.");
    setText(refs.progressJobLabel, job ? pathName(jobPdf(job)) : "Nenhum item selecionado");
  }

  function reportPages(report) {
    if (!report || typeof report !== "object") return 0;
    if (Array.isArray(report.pages)) return report.pages.length;
    return positiveInteger(report.pages, 0);
  }

  function eventJob(event) {
    return state.queue.find((job) => jobIdOf(job) === nonEmptyString(event && event.job_id)) || null;
  }

  function handleEvent(event) {
    if (!event || typeof event !== "object") return;
    const id = nonEmptyString(event.job_id);
    if (!id) return;
    const current = eventJob(event) || { job_id: id };
    const type = String(event.type || "").toLowerCase();
    const next = { ...current, job_id: id };
    if (event.report && typeof event.report === "object") next.report = event.report;
    if (event.output) next.output = event.output;
    if (event.outputDir) next.outputDir = event.outputDir;
    if (event.work_dir) next.work_dir = event.work_dir;
    if (["start", "started", "progress", "page_ready"].includes(type)) next.status = type === "page_ready" ? "running" : "running";
    if (type === "complete") {
      next.status = "complete";
      if (event.report) next.report = event.report;
      if (event.output) next.output = event.output;
      if (event.outputDir) next.outputDir = event.outputDir;
      if (event.work_dir) next.work_dir = event.work_dir;
    }
    if (["error", "failed"].includes(type)) { next.status = "error"; next.error = event.message || event.error; }
    if (["cancelled", "canceled"].includes(type)) next.status = "cancelled";
    upsertJob(next);
    if (id === state.selectedJobId) updateReviewSummary(next);
    if (event.message) appendLog(id, event.message);
    if (type === "error") appendLog(id, `ERRO: ${display(event.message, "Falha na conversão.")}`);
    if (id === state.selectedJobId) {
      updateProgress(event, next);
      if (type === "start" || type === "started" || type === "progress" || type === "page_ready") {
        setHeadingState("running", "Conversão em andamento");
        setText(refs.processingLabel, "Processando localmente");
        if (state.activeView !== "review" && state.activeView !== "setup") setView("queue");
      } else if (type === "complete") {
        setHeadingState("complete", "Conversão concluída");
        setText(refs.processingLabel, "Conversão concluída");
        setText(refs.progressDetail, "Resultado pronto para revisão.");
        setText(refs.progressPercent, "100%");
        refs.progressFill.style.width = "100%";
        renderReviewJobOptions();
        if (state.activeView !== "setup") setView("review");
        loadPageList();
        showNotice("Conversão concluída. Você pode revisar as páginas ou exportar sem revisão.", "success", 6500);
      } else if (type === "error") {
        setHeadingState("error", "Erro na conversão");
        setText(refs.processingLabel, "Falha na conversão");
        setText(refs.progressDetail, display(event.message, "A conversão encontrou um erro."));
        setView("queue");
        showNotice(display(event.message, "A conversão encontrou um erro."), "error", 7000);
      } else if (type === "cancelled" || type === "canceled") {
        setHeadingState("idle", "Conversão cancelada");
        setText(refs.processingLabel, "Conversão cancelada");
        setText(refs.progressDetail, "Páginas prontas preservadas para revisão, lotes parciais e retomada.");
        showNotice("A conversão foi cancelada. O PDF original permanece intacto.", "info");
      }
    }
    renderQueue();
    renderReviewJobOptions();
    if (type === "page_ready" && id === state.selectedJobId && state.activeView === "review") loadPageList();
    updateActionAvailability();
  }

  async function cancelSelected() {
    const job = selectedJob();
    if (!job || !["queued", "pending", "starting", "running", "started", "processing", "active"].includes(String(job.status || ""))) return;
    const result = await bridgeCall("cancel", jobIdOf(job));
    if (result && result.ok === false) showNotice(result.error || "Não foi possível cancelar o item.", "error");
    else appendLog(jobIdOf(job), "Solicitação de cancelamento enviada.");
  }

  async function cancelAll() {
    const result = await bridgeCall("cancelAll");
    if (result && result.ok === false) showNotice(result.error || "Não foi possível cancelar a fila.", "error");
    else showNotice("Solicitação de cancelamento enviada para a fila.", "info");
  }

  async function resumeSelected() {
    const job = selectedJob();
    if (!job) return;
    const password = refs.passwordInput.value || "";
    const result = await bridgeCall("resumeJob", jobIdOf(job), password);
    refs.passwordInput.value = "";
    if (result && result.ok === false) showNotice(result.error || "Não foi possível retomar o item.", "error");
    else showNotice("Item enviado para retomada. A senha não foi armazenada.", "success");
  }

  function renderReviewJobOptions() {
    const current = state.selectedJobId;
    refs.reviewJobSelect.replaceChildren();
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Selecione um item pronto";
    refs.reviewJobSelect.append(placeholder);
    state.queue.filter((job) => isReviewableJob(job)).forEach((job) => {
      const option = document.createElement("option");
      option.value = jobIdOf(job);
      option.textContent = `${pathName(jobPdf(job))} · ${jobIdOf(job)}`;
      refs.reviewJobSelect.append(option);
    });
    refs.reviewJobSelect.value = state.queue.some((job) => jobIdOf(job) === current && isReviewableJob(job)) ? current : "";
    const job = selectedJob();
    setText(refs.reviewJobOutput, job ? shortPath(job.output || job.outputDir || "") : "");
  }

  async function selectJob(jobId) {
    if (state.exporting) return false;
    if (!(await guardDirty(true))) return false;
    return selectJobInternal(jobId, true);
  }

  function selectJobInternal(jobId, openView = true) {
    const id = nonEmptyString(jobId);
    if (!id || !state.queue.some((job) => jobIdOf(job) === id)) return false;
    state.selectedJobId = id;
    const bridge = getBridge();
    if (typeof bridge.selectJob === "function") {
      try { Promise.resolve(bridge.selectJob(id)).catch(() => {}); } catch (_) { /* seleção local continua disponível */ }
    }
    state.selectedPage = null;
    state.pageOffset = 0;
    state.pageTotal = 0;
    state.pageRows = [];
    state.reviewLoaded = false;
    state.reviewLoading = false;
    resetProgress();
    renderSelectedLogs();
    renderQueue();
    renderReviewJobOptions();
    syncSelectedJobView();
    if (openView) setView(isReviewableJob() ? "review" : "queue");
    return true;
  }

  function syncSelectedJobView() {
    const job = selectedJob();
    if (!job) return;
    updateReviewSummary(job);
    setText(refs.progressJobLabel, pathName(jobPdf(job)) || jobIdOf(job));
    if (isRunningStatus(job.status)) setHeadingState("running", "Conversão em andamento");
    else if (isReadyStatus(job.status)) setHeadingState("complete", "Conversão concluída");
    else if (["error", "failed"].includes(String(job.status || "").toLowerCase())) setHeadingState("error", "Erro na conversão");
    else setHeadingState("idle", "Fila pronta");
    if (isReviewableJob(job)) {
      refs.reviewJobSelect.value = jobIdOf(job);
      loadPageList();
    }
  }

  async function handleJobAction(action, id) {
    if (action === "review") {
      if (await selectJob(id)) { setView("review"); }
    } else if (action === "resume") {
      if (await selectJob(id)) resumeSelected();
    } else if (action === "cancel") {
      if (await selectJob(id)) cancelSelected();
    } else if (action === "open") {
      if (await selectJob(id)) openOutput();
    }
  }

  function onlyReadyArgument() {
    return Boolean(refs.readyOnlyFilter.checked);
  }

  function selectedAlertCategory() {
    return ALERT_CATEGORIES.includes(refs.alertCategoryFilter.value) ? refs.alertCategoryFilter.value : "";
  }

  function isPageReady(page) {
    const status = String(page && page.status || "").toLowerCase();
    return !status || ["ready", "complete", "completed", "done", "reviewed"].includes(status);
  }

  async function loadPageList() {
    const job = selectedJob();
    if (!job || !isReviewableJob(job)) {
      refs.pageList.replaceChildren();
      setText(refs.pageTotal, "0");
      setText(refs.pageRange, "0–0");
      return;
    }
    state.alertCategory = selectedAlertCategory();
    const response = await bridgeCall("pages", { job_id: jobIdOf(job), offset: state.pageOffset, limit: PAGE_LIMIT, only_review: Boolean(state.lowConfidence), ready_only: onlyReadyArgument(), alert_category: state.alertCategory });
    if (!response) return;
    const sourcePages = Array.isArray(response.pages) ? response.pages : [];
    const pages = onlyReadyArgument() ? sourcePages.filter(isPageReady) : sourcePages;
    state.pageRows = pages;
    state.pageTotal = Math.max(0, positiveInteger(response.total, state.pageOffset + pages.length));
    renderPageList();
  }

  function pageNumberOf(page) {
    return positiveInteger(page && (page.page || page.number), 0);
  }

  function renderPageList() {
    refs.pageList.replaceChildren();
    setText(refs.pageTotal, state.pageTotal);
    const job = selectedJob();
    const report = job && job.report && typeof job.report === "object" ? job.report : {};
    setText(refs.alertCounts, alertCountsText(alertCountsFrom(report, state.pageRows)));
    const start = state.pageTotal ? state.pageOffset + 1 : 0;
    const end = Math.min(state.pageOffset + state.pageRows.length, state.pageTotal);
    setText(refs.pageRange, `${start}–${end}`);
    refs.previousPageButton.disabled = state.pageOffset <= 0;
    refs.nextPageButton.disabled = state.pageOffset + PAGE_LIMIT >= state.pageTotal;
    if (!state.pageRows.length) {
      const empty = document.createElement("div");
      empty.className = "page-list-empty";
      empty.textContent = state.pageTotal ? "Nenhuma página combina com este filtro." : "Nenhuma página pronta ainda.";
      refs.pageList.append(empty);
      return;
    }
    state.pageRows.forEach((page) => {
      const number = pageNumberOf(page);
      if (!number) return;
      const categories = alertCategoriesOf(page);
      const categoryText = categories.map((category) => ALERT_LABELS[category]).join(" · ");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "page-item";
      button.dataset.page = String(number);
      button.dataset.textAlert = String(categories.includes("text"));
      button.dataset.structureAlert = String(categories.includes("structure"));
      button.dataset.informationAlert = String(categories.includes("information"));
      button.setAttribute("role", "option");
      button.setAttribute("aria-selected", String(number === state.selectedPage));
      const dot = document.createElement("span");
      dot.className = `page-status-dot${booleanValue(page.reviewed) ? " is-reviewed" : reviewRecommendedOf(page) ? "" : " is-pending"}`;
      dot.setAttribute("aria-hidden", "true");
      const copy = document.createElement("span");
      copy.className = "page-item-copy";
      const title = document.createElement("strong");
      title.textContent = `Página ${number}${page.label && page.label !== String(number) ? " · " + page.label : ""}`;
      const sub = document.createElement("small");
      if (booleanValue(page.reviewed)) sub.textContent = categoryText ? `Revisada · ${categoryText}` : "Revisada";
      else if (reviewRecommendedOf(page)) sub.textContent = categoryText ? `Revisão recomendada · ${categoryText}` : "Revisão recomendada";
      else sub.textContent = categoryText || statusLabel(page.status);
      copy.append(title, sub);
      button.append(dot, copy);
      button.addEventListener("click", () => selectReviewPage(number));
      refs.pageList.append(button);
    });
  }

  function dimensionsOf(details, image) {
    const dimensions = details && details.dimensions && typeof details.dimensions === "object" ? details.dimensions : {};
    const width = positiveInteger(dimensions.width || dimensions.w, image && image.naturalWidth) || 1;
    const height = positiveInteger(dimensions.height || dimensions.h, image && image.naturalHeight) || 1;
    return { width, height };
  }

  function wordRect(word) {
    if (!word || typeof word !== "object") return null;
    const box = word.bbox || word.box || word.rect;
    if (Array.isArray(box) && box.length >= 4) {
      const [a, b, c, d] = box.map(Number);
      if ([a, b, c, d].every(Number.isFinite)) return { x: a, y: b, width: Math.max(0, c > a ? c - a : c), height: Math.max(0, d > b ? d - b : d) };
    }
    const x = Number(word.x ?? word.left ?? word.x0);
    const y = Number(word.y ?? word.top ?? word.y0);
    const right = Number(word.right ?? word.x1);
    const bottom = Number(word.bottom ?? word.y1);
    const width = Number(word.width ?? word.w);
    const height = Number(word.height ?? word.h);
    if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
    return { x, y, width: Number.isFinite(width) ? width : Number.isFinite(right) ? Math.max(0, right - x) : 0, height: Number.isFinite(height) ? height : Number.isFinite(bottom) ? Math.max(0, bottom - y) : 0 };
  }

  function wordConfidence(word) {
    const confidence = Number(word && (word.confidence ?? word.conf ?? word.score));
    const accuracy = Number(word && (word.accuracy ?? word.accurate));
    return { confidence, accuracy: NaN, low: !Number.isFinite(confidence) || confidence < 60 };
  }

  function renderPreview(imageSource, details, pageNumber) {
    refs.pagePreview.replaceChildren();
    refs.pagePreview.classList.remove("is-zoomed");
    if (!imageSource || !/^data:image\//i.test(imageSource)) {
      const empty = document.createElement("div");
      empty.className = "empty-preview";
      const icon = document.createElement("span");
      icon.className = "empty-preview-icon";
      icon.textContent = "▧";
      const label = document.createElement("span");
      label.textContent = "Imagem indisponível";
      empty.append(icon, label);
      refs.pagePreview.append(empty);
      return;
    }
    const stage = document.createElement("div");
    stage.className = "preview-stage";
    const image = document.createElement("img");
    image.src = imageSource;
    image.alt = `Pré-visualização da página ${pageNumber} do PDF original`;
    image.title = "Clique ou pressione Enter para ampliar; repita para ajustar à janela.";
    image.tabIndex = 0;
    image.setAttribute("role", "button");
    image.setAttribute("aria-label", `Ampliar imagem da página ${pageNumber}`);
    const toggleZoom = () => {
      const zoomed = refs.pagePreview.classList.toggle("is-zoomed");
      image.setAttribute("aria-pressed", String(zoomed));
    };
    image.addEventListener("click", toggleZoom);
    image.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); toggleZoom(); } });
    image.addEventListener("error", () => renderPreview("", {}, pageNumber), { once: true });
    stage.append(image);
    refs.pagePreview.append(stage);
    const dimensions = dimensionsOf(details, image);
    const words = details && Array.isArray(details.words) ? details.words : [];
    setText(refs.wordCountLabel, `${words.length.toLocaleString("pt-BR")} ${words.length === 1 ? "palavra" : "palavras"}`);
    const paint = () => {
      if (!refs.ocrIndicatorToggle.checked) return;
      words.forEach((word) => {
        const rect = wordRect(word);
        if (!rect || rect.width <= 0 || rect.height <= 0) return;
        const box = document.createElement("div");
        const confidence = wordConfidence(word);
        box.className = `overlay-box${confidence.low ? " is-low" : ""}`;
        box.style.left = `${Math.max(0, Math.min(100, (rect.x / dimensions.width) * 100))}%`;
        box.style.top = `${Math.max(0, Math.min(100, (rect.y / dimensions.height) * 100))}%`;
        box.style.width = `${Math.max(0, Math.min(100, (rect.width / dimensions.width) * 100))}%`;
        box.style.height = `${Math.max(0, Math.min(100, (rect.height / dimensions.height) * 100))}%`;
        const confidenceText = Number.isFinite(confidence.confidence) ? `confiança ${confidence.confidence}` : "confiança indisponível";
        box.title = `${display(word.text, "palavra")} · ${confidenceText}${Number.isFinite(confidence.accuracy) ? ` · acurácia ${confidence.accuracy}` : ""}`;
        stage.append(box);
      });
    };
    if (image.complete) paint();
    else image.addEventListener("load", paint, { once: true });
  }

  function listCount(value) {
    if (Array.isArray(value)) return value.length;
    if (value && typeof value === "object") return Object.keys(value).length;
    return positiveInteger(value, 0);
  }

  function evidenceValue(value) {
    if (typeof value === "string") return value.trim();
    if (value == null) return "";
    try { return JSON.stringify(value); } catch (_) { return String(value); }
  }

  function secondPassLabel(value) {
    const secondPass = value && typeof value === "object" ? value : {};
    if (!Object.keys(secondPass).length) return "Não informada";
    const parts = [booleanValue(secondPass.enabled) ? "Ativada" : "Desativada"];
    if (Object.prototype.hasOwnProperty.call(secondPass, "triggered")) parts.push(booleanValue(secondPass.triggered) ? "disparada" : "não disparada");
    if (Object.prototype.hasOwnProperty.call(secondPass, "attempted")) {
      const attempted = Array.isArray(secondPass.attempted) ? secondPass.attempted.length : secondPass.attempted;
      parts.push(typeof attempted === "boolean" ? (attempted ? "executada" : "não executada") : `tentativas ${String(attempted ?? 0)}`);
    }
    if (Object.prototype.hasOwnProperty.call(secondPass, "selected")) {
      const selected = typeof secondPass.selected === "boolean" ? (secondPass.selected ? "selecionada" : "não selecionada") : display(secondPass.selected);
      if (selected) parts.push(selected);
    }
    if (Object.prototype.hasOwnProperty.call(secondPass, "model_available")) parts.push(booleanValue(secondPass.model_available) ? "modelo disponível" : "modelo indisponível");
    const reason = evidenceValue(secondPass.reason);
    if (reason) parts.push(`motivo: ${reason}`);
    return parts.join(" · ");
  }

  function candidatesLabel(value) {
    if (!Array.isArray(value) || !value.length) return "Nenhum candidato informado";
    const summaries = value.slice(0, 3).map((candidate, index) => {
      const source = candidate && typeof candidate === "object" ? candidate : {};
      const model = display(source.model || source.name || source.id, `candidato ${index + 1}`);
      const statistics = source.statistics && typeof source.statistics === "object" ? source.statistics : {};
      const score = source.score ?? source.confidence ?? statistics.mean_confidence ?? statistics.score;
      return Number.isFinite(Number(score)) ? `${model} · score ${score}` : model;
    });
    const suffix = value.length > summaries.length ? ` · +${value.length - summaries.length}` : "";
    return `${value.length} ${value.length === 1 ? "candidato" : "candidatos"}: ${summaries.join(" · ")}${suffix}`;
  }

  function appendEvidenceGroup(container, category, values) {
    const group = document.createElement("div");
    group.className = `evidence-group evidence-group-${category}`;
    const heading = document.createElement("strong");
    heading.textContent = ALERT_LABELS[category];
    group.append(heading);
    const list = document.createElement("ul");
    values.forEach((value) => {
      const text = evidenceValue(value);
      if (!text) return;
      const item = document.createElement("li");
      item.textContent = text;
      list.append(item);
    });
    if (!list.childElementCount) {
      const item = document.createElement("li");
      item.textContent = "Nenhum detalhe adicional";
      list.append(item);
    }
    group.append(list);
    container.append(group);
  }

  function renderReviewDetails(details) {
    const source = details && typeof details === "object" ? details : {};
    const stats = source.statistics && typeof source.statistics === "object" ? source.statistics : {};
    const names = {word_count:"Palavras",mean_confidence:"Confiança média",median_confidence:"Confiança mediana",low_confidence_fraction:"Fração com confiança baixa",weighted_characters:"Caracteres ponderados",character_count:"Caracteres"};
    const statsText = Object.entries(stats).filter(([key]) => names[key]).slice(0, 4).map(([key, value]) => `${names[key]}: ${value}`).join(" · ") || "Sem estatísticas";
    setText(refs.statisticsText, statsText);
    setText(refs.tablesText, listCount(source.tables));
    setText(refs.eventsText, listCount(source.events));
    setText(refs.modelText, display(source.chosen_model, "Não informado"));
    setText(refs.psmText, source.chosen_psm == null || source.chosen_psm === "" ? "Não informado" : `PSM ${source.chosen_psm}`);
    setText(refs.secondPassText, secondPassLabel(source.second_pass));
    setText(refs.candidatesText, candidatesLabel(source.candidates));
    const groups = Object.fromEntries(ALERT_CATEGORIES.map((category) => [category, []]));
    const alerts = Array.isArray(source.alerts) ? source.alerts : [];
    alerts.forEach((alert) => {
      if (!alert || typeof alert !== "object" || !ALERT_CATEGORIES.includes(alert.category)) return;
      const code = evidenceValue(alert.code);
      const message = evidenceValue(alert.message) || "Alerta sem mensagem";
      const review = booleanValue(alert.requires_review) ? "revisão recomendada" : "informativo";
      groups[alert.category].push([code, message, review].filter(Boolean).join(" · "));
    });
    const reasons = Array.isArray(source.review_reasons) ? source.review_reasons : source.review_reasons ? [source.review_reasons] : [];
    if (!alerts.length) reasons.forEach((reason) => groups.text.push(reason));
    const evidence = Array.isArray(source.evidence) ? source.evidence : source.evidence ? [source.evidence] : [];
    evidence.forEach((item) => {
      const category = item && typeof item === "object" && ALERT_CATEGORIES.includes(item.category) ? item.category : "text";
      groups[category].push(item && typeof item === "object" && item.message ? item.message : item);
    });
    (Array.isArray(source.events) ? source.events : []).forEach((event) => groups.information.push(`${event.status === "identificado_no_documento" ? "Identificado no documento" : "Sugerido"}: ${event.evidence || event.description || ""}`));
    (Array.isArray(source.printed_labels) ? source.printed_labels : []).forEach((label) => groups.structure.push(`Folha impressa candidata: ${label && label.raw || ""}`));
    refs.reviewEvidence.replaceChildren();
    ALERT_CATEGORIES.forEach((category) => appendEvidenceGroup(refs.reviewEvidence, category, groups[category]));
  }

  async function selectReviewPage(pageNumber) {
    const page = positiveInteger(pageNumber, 0);
    if (!page || !state.selectedJobId || state.exporting) return;
    if (!(await guardDirty(true))) return;
    state.selectedPage = page;
    state.reviewLoading = true;
    state.reviewLoaded = false;
    state.reviewLoadId += 1;
    const loadId = state.reviewLoadId;
    refs.reviewText.disabled = true;
    refs.saveReviewButton.disabled = true;
    setText(refs.selectedPageLabel, `Página ${page}`);
    setText(refs.previewPageNumber, `PÁG. ${page}`);
    setText(refs.reviewNote, "Carregando texto, imagem e detalhes…");
    setText(refs.reviewStateText, "Carregando página…");
    refs.reviewState.classList.remove("is-reviewed");
    refs.reviewText.value = "";
    updateCharCount();
    renderPreview("", {}, page);
    const response = await bridgeCall("loadReview", { job_id: state.selectedJobId, page });
    if (loadId !== state.reviewLoadId) return;
    state.reviewLoading = false;
    if (!response || response.error) {
      state.reviewLoaded = false;
      refs.reviewText.disabled = false;
      setText(refs.reviewNote, "A página não pôde ser carregada.");
      showNotice(response && response.error ? response.error : "Não foi possível carregar esta página.", "error");
      updateActionAvailability();
      return;
    }
    state.reviewLoaded = true;
    refs.reviewText.value = typeof response.text === "string" ? response.text : "";
    state.reviewSavedText = refs.reviewText.value;
    state.reviewSavedReviewed = Boolean(response.reviewed);
    refs.reviewText.disabled = false;
    setText(refs.reviewNote, "Compare o texto com a imagem original e salve os ajustes.");
    const reviewed = Boolean(response.reviewed);
    refs.reviewState.classList.toggle("is-reviewed", reviewed);
    const actionable = Array.isArray(response.details?.alerts) ? response.details.alerts.some((alert) => alert.requires_review) : Boolean(response.details?.review_reasons?.length);
    setText(refs.reviewStateText, reviewed ? "Revisada" : actionable ? "Conferência recomendada" : "Sem revisão manual");
    state.previewSource = response.image;
    state.previewDetails = response.details || {};
    renderPreview(response.image, response.details || {}, page);
    renderReviewDetails(response.details || {});
    updateCharCount();
    setDirty(false);
    renderPageList();
    updateActionAvailability();
  }

  function updateCharCount() {
    const length = refs.reviewText.value.length;
    setText(refs.editorCharCount, `${length.toLocaleString("pt-BR")} ${length === 1 ? "caractere" : "caracteres"}`);
  }

  async function saveReview() {
    if (!state.selectedJobId || !state.selectedPage || !state.reviewLoaded) return;
    const result = await bridgeCall("saveReview", { job_id: state.selectedJobId, page: state.selectedPage, text: refs.reviewText.value });
    if (!result || result.ok === false) {
      showNotice(result && result.error ? result.error : "Não foi possível salvar a revisão.", "error");
      return false;
    }
    state.reviewSavedText = refs.reviewText.value;
    state.reviewSavedReviewed = true;
    const savedJob = selectedJob();
    if (savedJob && result.report && typeof result.report === "object") {
      savedJob.report = result.report;
      updateReviewSummary(savedJob);
    }
    setDirty(false);
    refs.reviewState.classList.add("is-reviewed");
    setText(refs.reviewStateText, "Revisada");
    setText(refs.reviewNote, "Revisão salva. Você pode continuar para outra página.");
    const page = state.pageRows.find((item) => pageNumberOf(item) === state.selectedPage);
    if (page) page.reviewed = true;
    renderPageList();
    showNotice(`Revisão da página ${state.selectedPage} salva.`, "success");
    updateActionAvailability();
    return true;
  }

  function openDirtyModal(allowDiscard) {
    refs.dirtyModal.classList.remove("is-hidden");
    refs.dirtyDiscardButton.classList.toggle("is-hidden", !allowDiscard);
    refs.dirtyAllowDiscard = allowDiscard;
    refs.dirtySaveButton.focus();
    return new Promise((resolve) => { state.dirtyContinuation = resolve; });
  }

  function closeDirtyModal(result) {
    refs.dirtyModal.classList.add("is-hidden");
    const resolve = state.dirtyContinuation;
    state.dirtyContinuation = null;
    if (resolve) resolve(result);
  }

  async function guardDirty(allowDiscard = true) {
    if (!state.dirty) return true;
    const decision = await openDirtyModal(allowDiscard);
    if (decision === "save") return Boolean(await saveReview());
    if (decision === "discard" && allowDiscard) {
      refs.reviewText.value = state.reviewSavedText;
      refs.reviewState.classList.toggle("is-reviewed", state.reviewSavedReviewed);
      const actionable = Array.isArray(state.previewDetails?.alerts) ? state.previewDetails.alerts.some((alert) => alert.requires_review) : Boolean(state.previewDetails?.review_reasons?.length);
      setText(refs.reviewStateText, state.reviewSavedReviewed ? "Revisada" : actionable ? "Conferência recomendada" : "Sem revisão manual");
      setText(refs.reviewNote, "Alterações não salvas descartadas. Texto salvo preservado.");
      updateCharCount();
      setDirty(false);
      return true;
    }
    return false;
  }

  async function exportReviewed(skipReview = false) {
    if (!selectedJobReady() || state.reviewLoading || state.exporting) return;
    const jobId = state.selectedJobId;
    state.exporting = true;
    updateActionAvailability();
    try {
      if (!(await guardDirty(skipReview))) return;
      const result = await bridgeCall("exportReviewed", jobId);
      if (!result || result.ok === false) {
        showNotice(result && result.error ? result.error : "Não foi possível exportar o Markdown.", "error");
        return;
      }
      const job = state.queue.find((item) => jobIdOf(item) === jobId);
      if (job && result.output) job.output = result.output;
      renderQueue();
      const message = skipReview ? "Markdown exportado sem revisão obrigatória" : "Markdown exportado";
      showNotice(result.output ? `${message} em ${result.output}.` : `${message} com sucesso.`, "success", 8000);
      setText(refs.reviewNote, skipReview ? "Todas as páginas foram exportadas. Revisões salvas e alertas foram preservados; páginas não conferidas continuam sem revisão." : "Markdown exportado com os textos salvos.");
    } finally {
      state.exporting = false;
      updateActionAvailability();
    }
  }

  async function openOutput() {
    if (!state.selectedJobId) return;
    const result = await bridgeCall("openOutput", state.selectedJobId);
    if (result && result.ok === false) showNotice(result.error || "Não foi possível abrir a saída.", "error");
  }

  async function openFolder() {
    if (!state.selectedJobId) return;
    const result = await bridgeCall("openFolder", state.selectedJobId);
    if (result && result.ok === false) showNotice(result.error || "Não foi possível abrir a pasta.", "error");
  }

  async function setConcurrency() {
    const value = Number(refs.concurrencySelect.value) === 2 ? 2 : 1;
    const result = await bridgeCall("setConcurrency", value);
    if (result && result.ok === false) {
      refs.concurrencySelect.value = String(state.concurrency);
      showNotice(result.error || "Não foi possível alterar a concorrência.", "error");
      return;
    }
    state.concurrency = value;
    showNotice(`Concorrência global definida para ${value} ${value === 1 ? "processo" : "processos"}.`, "success");
  }

  async function generateChunks() {
    if (!isReviewableJob()) return;
    if (!(await guardDirty(false))) return;
    const contextTokens = Math.max(0, asInteger(refs.chunkContext.value, 0));
    const profile = {
      max_bytes: positiveInteger(refs.chunkMaxBytes.value, 12000),
      max_pages: positiveInteger(refs.chunkMaxPages.value, 8),
      reserve_prompt: Math.max(0, asInteger(refs.chunkReservePrompt.value, 0)),
      reserve_response: Math.max(0, asInteger(refs.chunkReserveResponse.value, 0)),
      overhead: Math.max(0, asInteger(refs.chunkOverhead.value, 0)),
      safety_margin: Math.max(0, asInteger(refs.chunkSafetyMargin.value, 0)),
      overlap_bytes: Math.max(0, asInteger(refs.chunkOverlap.value, 0)),
      tokenizer: refs.chunkTokenizer.value === "bytes_only" ? "bytes_only" : "utf8_conservative",
      publish_partial: true,
    };
    if (contextTokens > 0) profile.context_tokens = contextTokens;
    const result = await bridgeCall("generateChunks", { job_id: state.selectedJobId, profile });
    if (!result || result.ok === false) {
      showNotice(result && result.error ? result.error : "Não foi possível gerar os lotes.", "error");
      return;
    }
    const output = result.output_dir || result.manifest || result.output || result.chunks;
    const count = result.chunks != null ? ` · ${result.chunks} lotes${result.coverage_complete ? " · integral" : " · parcial"}` : "";
    setText(refs.chunkResult, output ? `Lotes gerados${count}: ${output}` : `Lotes gerados${count} com sucesso.`);
    showNotice("Lotes gerados com o perfil configurado.", "success");
  }

  async function handleWorkflowNavigation(stage) {
    if (state.exporting) return;
    if (stage !== state.activeView && !(await guardDirty(true))) return;
    if (stage === "setup") { setView("setup"); return; }
    if (stage === "queue") { setView("queue"); return; }
    if (stage === "review") {
      if (isReviewableJob()) setView("review");
      else showNotice("Selecione um item com páginas prontas para abrir a revisão.", "info");
    }
  }

  function bindEvents() {
    refs.choosePdfButton.addEventListener("click", choosePdf);
    refs.choosePdfsButton.addEventListener("click", choosePdfs);
    refs.chooseOutputButton.addEventListener("click", chooseOutput);
    refs.overrideOutputCheckbox.addEventListener("change", toggleOutputOverride);
    refs.convertButton.addEventListener("click", startConversion);
    refs.cancelButton.addEventListener("click", cancelSelected);
    refs.cancelAllButton.addEventListener("click", cancelAll);
    refs.resumeButton.addEventListener("click", resumeSelected);
    refs.openMarkdownButton.addEventListener("click", openOutput);
    refs.openFolderButton.addEventListener("click", openFolder);
    refs.exportButton.addEventListener("click", () => exportReviewed(false));
    refs.skipReviewExportButton.addEventListener("click", () => exportReviewed(true));
    refs.saveReviewButton.addEventListener("click", saveReview);
    refs.generateChunksButton.addEventListener("click", generateChunks);
    refs.concurrencySelect.addEventListener("change", setConcurrency);
    refs.reviewJobSelect.addEventListener("change", async () => {
      const id = refs.reviewJobSelect.value;
      if (!id) return;
      if (await selectJob(id)) { state.pageOffset = 0; setView("review"); loadPageList(); }
    });
    refs.previousPageButton.addEventListener("click", () => { if (state.pageOffset > 0) { state.pageOffset = Math.max(0, state.pageOffset - PAGE_LIMIT); loadPageList(); } });
    refs.nextPageButton.addEventListener("click", () => { if (state.pageOffset + PAGE_LIMIT < state.pageTotal) { state.pageOffset += PAGE_LIMIT; loadPageList(); } });
    refs.lowConfidenceFilter.addEventListener("change", () => { state.lowConfidence = refs.lowConfidenceFilter.checked; state.pageOffset = 0; loadPageList(); });
    refs.readyOnlyFilter.addEventListener("change", () => { state.readyOnly = refs.readyOnlyFilter.checked; state.pageOffset = 0; loadPageList(); });
    refs.alertCategoryFilter.addEventListener("change", () => { state.alertCategory = selectedAlertCategory(); state.pageOffset = 0; loadPageList(); });
    refs.ocrIndicatorToggle.addEventListener("change", () => { if (state.reviewLoaded) renderPreview(state.previewSource, state.previewDetails, state.selectedPage); });
    refs.passwordVisibilityButton.addEventListener("click", () => {
      const visible = refs.passwordInput.type === "text";
      refs.passwordInput.type = visible ? "password" : "text";
      refs.passwordVisibilityButton.setAttribute("aria-pressed", String(!visible));
      refs.passwordVisibilityButton.setAttribute("aria-label", visible ? "Mostrar senha" : "Ocultar senha");
    });
    refs.reviewText.addEventListener("input", () => { setDirty(true); updateCharCount(); });
    refs.selectedFiles.addEventListener("click", async (event) => {
      const button = event.target.closest("button[data-file-index]");
      if (!button) return;
      if (!(await guardDirty(true))) return;
      state.files.splice(Number(button.dataset.fileIndex), 1);
      renderSelection();
    });
    refs.jobList.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-action]");
      const row = event.target.closest(".job-row");
      if (button) { handleJobAction(button.dataset.action, button.dataset.jobId); return; }
      if (row) selectJob(row.dataset.jobId);
    });
    refs.dirtySaveButton.addEventListener("click", () => closeDirtyModal("save"));
    refs.dirtyDiscardButton.addEventListener("click", () => closeDirtyModal("discard"));
    refs.dirtyCancelButton.addEventListener("click", () => closeDirtyModal("cancel"));
    refs.workflowSteps.forEach((button) => button.addEventListener("click", () => handleWorkflowNavigation(button.dataset.step)));
  }

  function cacheRefs() {
    refs.skipReviewExportButton = document.getElementById("skipReviewExportButton");
    ["headingStatus", "headingStatusText", "setupView", "queuePanel", "progressPanel", "reviewPanel", "chunksPanel", "choosePdfButton", "choosePdfsButton", "chooseOutputButton", "convertButton", "cancelButton", "cancelAllButton", "resumeButton", "openMarkdownButton", "openFolderButton", "exportButton", "saveReviewButton", "generateChunksButton", "pdfPath", "outputPath", "selectedFiles", "overrideOutputCheckbox", "passwordInput", "passwordVisibilityButton", "dpiSelect", "psmSelect", "langSelect", "enhanceOption", "orientationOption", "deskewOption", "structureOption", "eventsOption", "selectiveRetryOption", "concurrencySelect", "queueCount", "queueRunningCount", "queueReadyCount", "queueReviewCount", "jobList", "progressFill", "progressTrack", "progressPercent", "progressPages", "progressMessage", "progressDetail", "progressJobLabel", "processingLabel", "logList", "reviewSummary", "reviewJobSelect", "reviewJobOutput", "pageTotal", "reviewListHint", "alertCounts", "pageList", "pageRange", "previousPageButton", "nextPageButton", "lowConfidenceFilter", "readyOnlyFilter", "alertCategoryFilter", "selectedPageLabel", "reviewState", "reviewStateText", "previewPageNumber", "pagePreview", "ocrIndicatorToggle", "wordCountLabel", "reviewText", "editorCharCount", "statisticsText", "tablesText", "eventsText", "modelText", "psmText", "secondPassText", "candidatesText", "reviewEvidence", "reviewNote", "chunkMaxBytes", "chunkMaxPages", "chunkContext", "chunkReservePrompt", "chunkReserveResponse", "chunkOverhead", "chunkSafetyMargin", "chunkOverlap", "chunkTokenizer", "chunkResult", "noticeRegion", "dirtyModal", "dirtySaveButton", "dirtyDiscardButton", "dirtyCancelButton"].forEach((id) => { refs[id] = document.getElementById(id); });
    refs.workflowSteps = [...document.querySelectorAll(".workflow-step")];
  }

  async function init() {
    cacheRefs();
    bindEvents();
    const bridge = getBridge();
    if (typeof bridge.onEvent === "function") {
      try {
        const unsubscribe = bridge.onEvent(handleEvent);
        if (typeof unsubscribe === "function") state.unsubscribe = unsubscribe;
      } catch (error) { showNotice(error && error.message ? error.message : "Não foi possível assinar os eventos da fila.", "error"); }
    }
    refs.readyOnlyFilter.checked = true;
    refs.alertCategoryFilter.value = "";
    refs.selectiveRetryOption.checked = true;
    refs.ocrIndicatorToggle.checked = true;
    renderSelection();
    resetProgress();
    renderQueue();
    renderReviewJobOptions();
    updateCharCount();
    setHeadingState("idle", "Pronto para começar");
    setView("setup");
    await refreshQueue(false);
    if (state.queue.length) {
      const active = state.queue.find((job) => isRunningStatus(job.status)) || state.queue.find((job) => isReadyStatus(job.status));
      if (active) selectJobInternal(jobIdOf(active), false);
      setView("queue");
      setHeadingState(active && isRunningStatus(active.status) ? "running" : "idle", active && isRunningStatus(active.status) ? "Conversão em andamento" : "Fila recuperada");
    }
  }

  window.addEventListener("beforeunload", (event) => {
    if (state.dirty) {
      const bridge = getBridge();
      try { if (bridge && typeof bridge.setDirty === "function") bridge.setDirty(true); } catch (_) { /* ignore unload errors */ }
      event.preventDefault();
      event.returnValue = "";
    }
    if (typeof state.unsubscribe === "function") state.unsubscribe();
  }, { once: true });

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init, { once: true });
  else init();
})();
