# DocReady AI — versão 2.1.1

O aplicativo converte cada página do PDF por OCR local em português. A versão 2.1.1 é uma release de renomeação para DocReady AI. Ela não altera os algoritmos OCR, o pipeline do motor 4, os runtimes ou os modelos. A versão 2 acrescenta fila de documentos, revisão incremental, preparação de imagens, estrutura de tabelas, eventos documentais e divisão em lotes. O PDF original permanece intacto.

## Instalação no Windows

Execute `DocReady-AI-2.1.1-Setup-x64.exe` em Windows 10/11 x64. O assistente exibe **DocReady AI**, instala o aplicativo na conta atual e cria atalhos para `DocReadyAI.exe`. O diretório de instalação continua sendo `%LOCALAPPDATA%\Programs\PDFMarkdownOCR`. Python, PDFium, Pillow, pypdf, Tesseract e os modelos `por`, `eng` e `osd` estão incluídos. A instalação e a conversão não exigem downloads.

Feche a versão anterior antes de instalar a 2.1.1. Instale usando a mesma conta Windows. A instalação usa a mesma pasta do aplicativo. A versão 2 mantém um cache novo, separado do cache da versão 1. Os PDFs e Markdown anteriores são preservados. Revisões antigas não são migradas automaticamente.

O instalador não possui assinatura digital comercial. Verifique o SHA-256 fornecido e solicite aprovação da equipe de TI se o Windows ou o antivírus corporativo bloquearem o programa. Não desative proteções para instalá-lo. Reserve espaço para o aplicativo, o PDF, o cache de textos e a imagem temporária de uma página por documento ativo.

## Atualização 2.1.1: renomeação e dados existentes

O nome exibido passa a ser **DocReady AI** e o executável principal passa a ser `DocReadyAI.exe`. O instalador mantém intencionalmente o diretório `%LOCALAPPDATA%\Programs\PDFMarkdownOCR` e a chave interna `APPID PDFMarkdownOCR` para preservar a compatibilidade da instalação.

O `main.js` fixa o `userData` no caminho legado `%APPDATA%\PDF para Markdown OCR` no Windows. No Linux, usa o caminho equivalente de `appData`. A fila, o cache e as revisões continuam acessíveis nesses locais. Arquivos PDF e saídas permanecem nas pastas que já ocupavam; a atualização não os move.

O nome AI não adiciona IA em nuvem, serviço remoto, telemetria ou upload. O OCR continua sendo executado localmente pelo Tesseract incluído. Runtimes, modelos, algoritmos OCR e o pipeline do motor 4 permanecem inalterados.

Os artefatos da release são `DocReady-AI-2.1.1-Setup-x64.exe` e `DocReady-AI-2.1.1-CodigoFonte.zip`. A execução no Windows não foi testada nesta entrega. O instalador não tem assinatura digital comercial.

## Histórico: atualização 2.1.0 — OCR seletivo e alertas

As instruções desta seção registram a entrega 2.1.0. Para a instalação atual, use a seção 2.1.1 acima.

Feche o aplicativo e instale a 2.1.0 sobre a instalação atual, na mesma conta Windows. Confirme **v2.1.0** na interface. A fila, os textos e as revisões anteriores são preservados. Resultados concluídos podem continuar sendo abertos, revisados e exportados.

A melhoria vale para **novas conversões**. Adicione novamente o PDF para usar os modelos novos, mesmo que ele já conste na fila. O aplicativo cria outra identidade de cache e outro nome de saída quando necessário. Não mistura resultados de motores diferentes. Trabalhos interrompidos de versões anteriores não são retomados pelo motor novo; seus arquivos continuam preservados.

A opção **Segunda passagem seletiva** vem ativada. Primeiro, todas as páginas recebem OCR sobre a imagem original com o modelo rápido. Somente resultados com ausência de texto, confiança média inferior a 75, mais de 15% de palavras com confiança abaixo de 60 ou possível omissão frente à camada textual podem acionar a comparação adicional.

A segunda passagem usa os modelos locais oficiais `tessdata_best`, em diretório separado de `tessdata_fast`, e compara segmentações. O limite é de quatro tentativas de OCR por página, compartilhado com preparação e tabela auxiliar. A detecção de orientação OSD é uma chamada separada. O modelo maior pode ser mais lento e não melhora todos os documentos. Desative a opção para não testar os modelos maiores.

A escolha não concatena transcrições de tentativas diferentes. Preserva a primeira passagem, registra modelo, PSM e métricas dos candidatos e aplica guardas contra perda de texto e de números de alta confiança. Divergências numéricas relevantes continuam sinalizadas para conferência na imagem. Não há corretor de texto jurídico nem preenchimento por IA.

Os alertas agora se dividem em **Texto**, **Estrutura** e **Informação**. Texto inclui baixa confiança, ausência e possível omissão. Estrutura aponta associação de células e tabelas ambíguas. Informação mantém diagnósticos preventivos, como indisponibilidade do OSD, sem apresentar esse diagnóstico como erro textual comprovado. Informações ficam visíveis e não marcam páginas como revisadas.

Na aba Revisar, use **Revisão recomendada** para listar riscos de texto ou estrutura ainda não conferidos. O seletor de categoria também permite consultar informações. As contagens de categorias podem se sobrepor: uma página pode ter mais de um tipo. Depois de salvar uma revisão, suas evidências continuam disponíveis. Caches antigos mantêm sinalização conservadora legada; não são reclassificados automaticamente.

## Histórico: correção 2.0.1 e falha antes da primeira página

A versão 2.0.1 corrige o carregamento dos módulos do motor no Python embutido isolado. Feche o aplicativo e instale a correção sobre a versão 2.0.0, na mesma conta Windows. Na atualização histórica 2.0.1, a interface indicava **v2.0.1**, selecione o trabalho com erro e clique em **Retomar item**. Não é necessário apagar o cache ou desinstalar a versão 2.

Em nova falha, a interface apresenta a causa disponível e o caminho de `diagnostico-motor.txt`, salvo no cache local do trabalho. Senhas conhecidas são removidas do diagnóstico. O registro pode conter caminhos e mensagens das bibliotecas; revise antes de compartilhar. Não há envio automático.

## Seleção do PDF e pasta automática

Ao selecionar um PDF, **sua própria pasta passa a ser a pasta de saída automaticamente**. Não é necessário escolher a pasta uma segunda vez. O botão de pasta permite alterar esse destino antes de adicionar a conversão à fila.

Ao selecionar vários PDFs, cada documento usa sua pasta de origem por padrão. Uma pasta escolhida explicitamente pode ser aplicada à seleção. Se o Markdown de destino já existir, ou outro documento da fila reservar o mesmo nome, o programa usa um sufixo, como `Documento-2.md`. Não há substituição silenciosa de uma conversão existente.

## Configurar o OCR

Use 300 DPI como ponto de partida. Resolucões de 400/600 DPI podem ajudar letras pequenas, com maior consumo de memória. A renderização tem limite de pixels por página; reduza o DPI se uma folha muito grande ultrapassar esse limite. Aumentar DPI não recupera informação apagada ou ausente na imagem.

O idioma padrão é Português. Português + Inglês atende documentos bilíngues. Os modos automático, bloco e esparso controlam a segmentação do Tesseract. Informe a senha de abertura se necessária; ela não é salva na fila. Após reiniciar o programa, uma retomada de PDF protegido exige informar a senha novamente.

As opções de qualidade executam operações determinísticas sobre cópias da imagem. O programa mantém uma tentativa OCR de referência, avalia orientação cardinal, pequenos desvios de inclinação e variantes de contraste/binarização. Registra a tentativa escolhida e as transformações. O reconhecimento pode continuar precisando de revisão, especialmente em manuscritos, imagens desfocadas e caracteres cortados.

Ative **Estruturas e tabelas** para detectar grades visíveis e construir células com coordenadas. Esse modo local não inclui Docling ou modelos neurais. Tabelas sem grade, mesclagens e documentos multicoluna podem ficar incompletos. O texto OCR linear permanece disponível para conferência. Não use os valores extraídos como cálculo contábil validado.

A identificação de eventos usa regras locais sobre trechos do OCR. Registros explícitos ficam em `identificado_no_documento`; títulos e indícios ficam em `sugerido`. Cada registro contém página e evidência literal. Não há consulta a tribunais nem autenticação do histórico processual.

Uma grade sem texto pode receber OCR auxiliar de seu recorte. Em grades simples, a preparação remove somente as bordas detectadas da cópia usada nessa tentativa. O resultado estruturado mantém sua origem e não substitui o OCR linear. Confira as associações de células na imagem.

## Fila, processamento e retomada

Adicione os documentos à fila. O padrão é um documento ativo por vez. A opção de dois documentos executa processos Python separados; cada um possui seu próprio PDFium e Tesseract. Ela só é liberada em computadores com pelo menos 6 GiB de RAM e quatro CPUs lógicas. Isso não garante desempenho adequado em todo computador; use um documento por vez quando houver pressão de memória.

O cancelamento individual preserva páginas prontas. Cancelar toda a fila interrompe trabalhos pendentes e ativos. Após uma interrupção ou reinício, os documentos ficam disponíveis na fila para retomada, sem iniciar automaticamente. A retomada usa o mesmo PDF e configuração; alterações no PDF exigem uma nova conversão.

Uma página pronta é publicada imediatamente no cache com texto, metadados e um Markdown individual. O índice SQLite registra estado e versão. O documento integral é escrito incrementalmente em `.md.part` e só vira `.md` após todas as páginas terem sido processadas sem falha. Um arquivo provisório não é uma conversão completa.

## Revisão durante a conversão

Selecione um documento da fila e uma página já concluída. A lista é paginada, evitando criar milhares de botões. O filtro de revisão recomendada mostra riscos de texto ou estrutura; o seletor separa cada categoria de alerta.

A imagem é gerada sob demanda. As caixas de palavras permitem localizar regiões suspeitas. A legenda e os valores são indicadores do Tesseract, não percentuais de caracteres corretos. Uma página sem alerta também pode conter erros.

Compare nomes, datas, valores e números com a imagem. Altere somente o que estiver legível e use `[ilegível]` quando necessário. Salve a página antes de mudar de documento ou exportar. Alterações não salvas são protegidas por confirmação; a exportação é bloqueada enquanto houver texto alterado não salvo.

Salvar uma revisão preserva a evidência do OCR original, marca a versão revisada e invalida lotes gerados a partir da versão anterior. Ao terminar, use **Exportar Markdown** para atualizar o arquivo integral. A revisão não altera o PDF nem recalcula uma taxa de precisão.

## Ignorar a revisão de todas as páginas e exportar

Após o OCR terminar, abra a aba **Revisar** e clique em **Ignorar revisão de todas as páginas e exportar**. O botão fica na faixa **Revisão opcional**, acima da lista de páginas. Ele gera o Markdown integral no destino configurado sem exigir que você abra, revise ou salve cada página.

O arquivo usa todos os textos salvos: OCR das páginas não editadas e revisões já salvas das demais. Ignorar a revisão não apaga correções anteriores, não marca páginas automaticamente como revisadas e não remove alertas de baixa confiança. Você poderá revisar e exportar novamente depois.

Se houver texto alterado e ainda não salvo, escolha **Salvar e continuar**, **Descartar** ou **Cancelar**. Salvar preserva somente a edição da página atual antes de exportar o documento inteiro. Descartar restaura o texto salvo e exporta sem a edição pendente. Cancelar mantém a edição aberta e não inicia a exportação.

O botão só fica disponível depois da conversão completa. Durante a exportação, os botões de exportação ficam desabilitados para evitar operações duplicadas. **Exportar Markdown** também pode ser usado sem abrir uma página; a nova ação torna explícita a opção de não realizar a conferência manual.

O fluxo de exportação sem revisão foi introduzido na 2.0.2 e permanece na 2.1.0. Ele não exige repetir OCR de resultados já concluídos.

## Numeração e estrutura

`Página 1..N` sempre significa posição física no PDF. Rótulos `PageLabels`, como romanos e prefixos, são campos separados. Candidatos de folha impressa, como `Fls. 101`, também ficam separados e levam sua evidência. O programa nunca renumera páginas físicas por inferência.

O Markdown inclui o texto reconhecido e os avisos de conferência. Tabelas estruturadas e eventos têm dados auxiliares por página no cache, com coordenadas e origem. Mesclagens ou estrutura ambígua exigem conferência no JSON/HTML e no OCR linear.

## Lotes para ferramentas de IA

Configure tamanho máximo em bytes, páginas, contexto, reservas de prompt/resposta e sobreposição. Os lotes são gerados localmente na pasta `<nome>-lotes`, sem conta ou envio automático. O manifesto identifica perfil, páginas, versões, intervalos, hashes e cobertura parcial ou completa.

O perfil `bytes_only` controla bytes UTF-8. O perfil `utf8_conservative` usa bytes como unidades conservadoras para tokenizadores baseados em bytes. Ele não é o tokenizador oficial de um fornecedor e não garante compatibilidade com todos os modelos. Ajuste os limites conforme o produto e a conta que receberão o arquivo.

Cabeçalhos e sobreposição entram no orçamento. Blocos maiores que o limite são divididos com registro explícito, nunca truncados silenciosamente. A ferramenta de reconstrução usa offsets do manifesto para remover somente cabeçalhos e sobreposição declarados, verificando os hashes do conteúdo canônico.

É possível gerar lotes de páginas prontas antes do fim do PDF. Eles declaram cobertura parcial. Depois de revisar páginas, regenere os lotes; não reutilize um manifesto marcado como inválido.

Os lotes desta versão dividem os textos canônicos `recognized.txt`. Eles não são cópia do Markdown integral com seus avisos e tabelas auxiliares. Para levar também estruturas auxiliares a uma IA, utilize o Markdown integral ou incorpore os trechos desejados na revisão antes de gerar os lotes.

## Privacidade, dados locais e limpeza

A janela bloqueia requisições de rede. O motor Python nega APIs de sockets/DNS e recebe ambiente sanitizado. Os executáveis e modelos locais são verificados por SHA-256 antes do primeiro trabalho no Windows. Não há cliente de IA, telemetria, atualizador ou upload implementado no fluxo de conversão. O nome DocReady AI não muda esse comportamento.

Essas defesas não são uma política de firewall do sistema operacional para todos os processos nativos. Para documentos sensíveis, a TI pode negar rede aos executáveis do aplicativo ou usar uma máquina desconectada. O aplicativo não altera automaticamente regras corporativas ou privilégios do Windows.

Na 2.1.1, o `main.js` mantém o `userData` no caminho legado. A fila `fila-v2.json`, o cache `conversoes-v2`, os textos, caixas e relatórios ficam no perfil local do aplicativo, normalmente sob `%APPDATA%\PDF para Markdown OCR` no Windows e no caminho equivalente de `appData` no Linux. Esses dados contêm o conteúdo do documento e não são criptografados pelo aplicativo. A senha fica em memória e em arquivo temporário consumido pelo motor; não integra relatórios ou a fila.

Para remover o cache, feche o aplicativo e apague somente os trabalhos que não precisa mais retomar ou revisar. Não apague arquivos durante processamento. A desinstalação remove arquivos conhecidos do programa e preserva PDFs, saídas e cache.

## Escopo dos testes e REA

O instalador é gerado por compilação cruzada em Linux ARM64. Sua execução, a desinstalação e os controles nativos no Windows precisam de validação no computador de destino; resultados de validação devem ser registrados separadamente dos materiais de uso.

REA é a ferramenta de análise estática usada no desenvolvimento. Não é o motor OCR e não precisa ser instalado pelo usuário. O código novo está sob MIT; bibliotecas e modelos preservam suas licenças próprias.
