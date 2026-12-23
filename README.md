# DocReady AI

Aplicativo Windows x64 para converter todas as páginas de PDFs em Markdown com OCR local em português. Inclui configuração de conversão, fila de documentos, revisão por página e exportação. O PDF original é preservado.

**Versão do aplicativo: 2.1.1.** Este repositório está em preparação para uma candidatura à SignPath Foundation. O projeto ainda não foi aprovado e não possui assinatura da Fundação. Não desative proteções do Windows para testar um pacote de origem desconhecida.

## Funcionalidades

O OCR processa todas as páginas, inclusive as de PDFs com camada textual. O programa pode corrigir inclinação e orientação, aplicar uma segunda passagem seletiva com modelos `tessdata_best`, destacar baixa confiabilidade e reconhecer algumas tabelas com grade.

A fila suporta vários documentos e limita a concorrência. O processamento e a exportação são incrementais para documentos extensos. A numeração original e rótulos de página são preservados quando disponíveis. Há identificação heurística de movimentos e eventos e divisão local do Markdown em lotes. Esses recursos não autenticam atos processuais nem substituem revisão humana.

A pasta do PDF é sugerida como destino. Na revisão, o usuário pode usar **Ignorar revisão de todas as páginas e exportar**. Resultados de OCR, estruturas e eventos podem conter erros.

O nome AI não acrescenta uma API em nuvem. O aplicativo usa Electron, Python, PDFium e Tesseract locais. Consulte a [política de privacidade](PRIVACY.md) e o [guia de uso](docs/GUIA-DE-USO.md).

## Desenvolvimento

As fontes de interface estão em `app/` e o backend em `backend/`. As dependências JavaScript são ferramentas de desenvolvimento, não `node_modules` distribuídos no instalador. Para testes locais, prepare Python 3.12, Node.js e Tesseract com modelos `por`, `eng` e `osd`:

```bash
python3 -m pip install -r backend/requirements.txt
npm ci
npm start
python3 -m unittest discover -s tests -p 'test_*v2.py' -v
```

Os testes e PDFs de fixture são sintéticos. Não coloque PDFs de usuários, caches, logs ou capturas reais neste repositório. A análise REA pode ser executada com `npm run analyze:rea`; a evidência deve ser sanitizada antes de compartilhada.

## Compilação candidata

`build/fetch-runtimes-pinned.py` obtém arquivos upstream com tamanho e SHA-256 fixados em `build/upstream-pins.json`. O script histórico `fetch-runtimes.py` usa resolução dinâmica e não é o procedimento da candidatura.

```bash
python3 build/fetch-runtimes-pinned.py --download-only
python3 build/fetch-runtimes-pinned.py --prepare-only
```

A primeira chamada apenas verifica ou baixa as dependências fixadas. A segunda prepara um payload privado para inspeção. Para compilar, use um checkout limpo, Python, 7-Zip e NSIS e conclua a revisão das licenças/fontes correspondentes antes de confirmar a opção `--license-review-confirmed`.

O procedimento não chama uma API de assinatura. O workflow de build está limitado a acionamento manual e exige confirmação da revisão de licenças. Sua execução ainda precisa ser validada no GitHub/Windows; não se afirma reprodutibilidade byte a byte nem homologação Windows.

## Code signing policy

Veja [CODE_SIGNING_POLICY.md](CODE_SIGNING_POLICY.md). O instalador próprio é o candidato à assinatura. `DocReadyAI.exe` é Electron upstream renomeado; não será re-assinado como código próprio usando o programa da Fundação. Os demais componentes upstream também têm uma fronteira separada.

## Licenças e distribuição

O código próprio está sob [MIT](LICENSE). Bibliotecas, modelos e ferramentas mantêm suas licenças. [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) e os diretórios `third-party-licenses/` e `third-party-sources/` preservam avisos e fontes coletadas.

Há pendências de correspondência de fontes de algumas DLLs do bundle Tesseract e de enquadramento/licença dos redistribuíveis VC runtime. As regras da Fundação admitem bibliotecas de sistema; sua aplicabilidade a esses arquivos deve ser confirmada. A revisão não foi encerrada e este repositório não anuncia uma release pública aprovada para assinatura.

Não há estatísticas de adoção pública ou reputação externa demonstradas para o projeto nesta preparação. A candidatura deve informar isso sem criar estrelas, downloads, depoimentos ou histórico fictício.
