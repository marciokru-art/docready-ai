# REA e arquitetura do DocReady AI 2.1.1

O REA foi usado para analisar estaticamente a aplicação Electron atualizada. O CLI `rea-agents` 6.8.0 registra módulos JavaScript, ponte IPC, janela e chamadas locais. O projeto de referência é [morluto/rea](https://github.com/morluto/rea), sob MIT.

A aplicação foi construída a partir dos requisitos e do código autorizado da skill. Não houve descompilação de um produto desconhecido. REA registra módulos JavaScript, ponte IPC, janela e chamadas locais. Ele não reconhece textos de PDFs e não é necessário no computador do usuário.

## Interface e coordenação

`app/main.js` mantém uma fila persistente por documento. A seleção nativa calcula automaticamente a pasta de saída a partir do PDF. Nomes existentes recebem sufixo. O coordenador inicia um processo Python por trabalho e permite um ou dois documentos ativos, conforme recursos mínimos.

Na versão 2.1.1, o nome público passa a DocReady AI. O perfil `userData` é fixado no diretório legado `PDF para Markdown OCR`, antes da trava de instância única. Assim, a mudança de marca não cria uma fila vazia nem abandona cache e revisões anteriores. A identidade de cache continua com a versão OCR 2.1.0; a versão pública passa a 2.1.1. O motor interno permanece 4.

`preload.js` expõe somente as operações autorizadas. O renderer não recebe Node.js diretamente. A janela usa isolamento de contexto, sandbox, CSP e bloqueio de navegação, novas janelas e permissões. A origem das chamadas IPC é validada.

`renderer.js` separa seleção, fila e revisão. Páginas prontas podem ser revisadas antes do término do documento. A lista é paginada. A imagem é gerada sob demanda, com caixas de palavras e indicadores do OCR. Alterações não salvas exigem decisão antes de operações que troquem o texto ou o exportem.

Na versão 2.0.2, o botão `skipReviewExportButton` reutiliza a exportação integral existente. Sua disponibilidade depende do término do OCR, não da seleção de uma página. A ação não percorre páginas para salvá-las e não altera os indicadores `reviewed` ou `review_needed`. Uma edição pendente passa pelo modal de salvar, descartar ou cancelar. O estado de exportação impede cliques duplicados e troca de documento durante a operação.

## Motor e estado por página

`backend/engine.py` abre PDFium sequencialmente dentro de cada documento. Renderiza cada página e executa Tesseract local, inclusive quando o PDF já contém camada OCR. Essa camada serve à triagem de possíveis omissões, sem substituir a leitura da imagem.

Na correção 2.0.1, o Electron inicia `backend/bootstrap.py`. O inicializador resolve o diretório absoluto dos módulos locais, compatível com o Python embutido em modo isolado. Falhas de importação são devolvidas pelo protocolo JSON e em stderr. O coordenador captura stderr com limite e salva diagnóstico local em falhas, removendo senhas conhecidas do registro.

`store.py` usa SQLite WAL para estados, revisão, versões e rótulos. O texto canônico está em `page_XXXX/recognized.txt`; o resultado intermediário está em `result.json`. Não há uma coleção global de textos do PDF para a exportação. O motor escreve `.md.part` durante o trabalho e publica o `.md` integral após a cobertura completa.

`quality.py` mantém OCR sobre a imagem original como referência. Pode testar orientação cardinal, deskew e preparação determinística da imagem. Persiste palavras, linhas, blocos, dimensões e transformações da tentativa escolhida. O modo estrutural opcional detecta grades e produz células com coordenadas; casos ambíguos ficam para revisão. Não inclui Docling, PP-Structure ou restauração generativa.

Os rótulos PageLabels são lidos com pypdf. Folhas impressas e eventos são evidências separadas do índice físico. Eventos identificados e sugeridos conservam página e trecho. Não há consulta a sistemas judiciais.

## Seleção e categorias na versão 2.1.0

O motor interno 4 injeta o diretório confiável dos modelos `tessdata_best` e a contagem auxiliar de caracteres da camada nativa. O cache inclui versão do pipeline, opções efetivas e SHA-256 dos arquivos de modelo. O identificador do trabalho desktop inclui a versão do pipeline. Uma conversão nova não reutiliza resultados de uma configuração anterior.

`quality.py` executa primeiro a referência rápida sobre a imagem original. Candidatos adicionais têm modelo e PSM registrados. A segunda passagem é acionada por critérios textuais alinhados aos alertas. O limite compartilhado é de quatro OCR por página, além do OSD. A escolha mantém uma transcrição inteira, com guardas de cobertura e de tokens numéricos; não faz fusão de palavras.

`alerts.py` produz objetos com categoria, código, mensagem e indicação de revisão. `review_reasons` preserva a compatibilidade com consumidores de mensagens acionáveis. Diagnósticos informativos não integram a fila de revisão textual. O índice SQLite recebe três colunas por migração aditiva. Filtros e relatórios consultam esses indicadores sem carregar todos os textos em memória.

A migração não sobrescreve texto nem revisões. Resultados legados mantêm seus indicadores de revisão de modo conservador. A interface mantém leitura, revisão e exportação desses resultados; a retomada OCR com motor anterior orienta criar nova conversão.

## Lotes locais e consistência

`chunking.py` concatena textos canônicos de páginas prontas com um separador explícito. Gera lotes por limites configuráveis, sobreposição e manifesto com hashes, versões e intervalos. A reconstrução verifica o conteúdo byte a byte. Um lote parcial declara sua cobertura; uma revisão invalida lotes anteriores.

Os perfis utilizam bytes UTF-8, inclusive como unidades conservadoras quando há limite de contexto. Não implementam o tokenizador oficial de todos os provedores. A geração de lotes não envia arquivos nem chama serviços de IA.

## Execução local e Windows

Python, PDFium, Pillow, pypdf, Tesseract e os modelos de idioma acompanham o instalador. O processo recebe ambiente reduzido, caminhos absolutos e modelos pré-instalados. O manifesto SHA-256 verifica integridade dos arquivos do pacote antes do primeiro trabalho Windows.

`offline.py` bloqueia APIs Python de rede. `winlimits.py` implementa Job Objects com limite de memória e encerramento de descendentes. O bloqueio Python não substitui um firewall do sistema para código nativo. A execução dos controles Windows está pendente de homologação; os testes executados usam Linux ARM64.
