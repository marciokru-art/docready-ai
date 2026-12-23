# Avisos de componentes de terceiros

O código novo da interface, integração e motor de conversão é distribuído sob a licença MIT indicada em `LICENSE.txt`. Os executáveis, bibliotecas e modelos abaixo são componentes independentes, mantidos por seus respectivos autores e distribuídos sem modificação de seu código binário. A licença MIT do aplicativo não substitui as licenças desses componentes.

## Interface e runtime JavaScript

Electron 45.3.0 provém do release oficial de `electron/electron`. Sua licença MIT e os avisos de Chromium/Node.js/V8 e demais componentes são preservados em `LICENSE`, `LICENSES.chromium.html` e `third-party-licenses`. O executável oficial `electron.exe` foi renomeado para `DocReadyAI.exe` na versão 2.1.1 (antes, `PDFMarkdownOCR.exe`); os arquivos novos da aplicação estão em `resources/app`. Fonte: https://github.com/electron/electron/releases/tag/v45.3.0

## Python e renderização de PDF

Python 3.12.10 embeddable AMD64 mantém sua licença PSF e demais avisos do arquivo oficial. Fonte: https://www.python.org/downloads/release/python-31210/

pypdfium2 5.15.2/PDFium: CC-BY-4.0 aplica ao README e aos metadados do projeto; o código pypdfium2/PDFium permanece sob Apache-2.0/BSD conforme os metadados correspondentes. Os textos de licença dos componentes compilados do PDFium estão preservados em `third-party-licenses/python-site-packages/pypdfium2-5.15.2.dist-info/licenses`, incluindo os avisos Apache-2.0, BSD-3-Clause e CC-BY-4.0. Fonte: https://pypi.org/project/pypdfium2/5.15.2/

Pillow 13.0.0 mantém a licença MIT-CMU indicada no arquivo de licença do wheel local, junto com os avisos das bibliotecas incorporadas. O texto preservado está em `third-party-licenses/python-site-packages/pillow-13.0.0.dist-info/licenses/LICENSE`. Fonte: https://pypi.org/project/Pillow/13.0.0/

pypdf 7.3.1 é utilizado para ler rótulos PageLabels, sob licença BSD-3-Clause. Seu wheel puro e sua licença acompanham o código-fonte e o runtime instalado. A versão 2 utiliza SQLite da biblioteca padrão de Python e processamento determinístico Pillow; não inclui Docling, PP-Structure ou modelos neurais adicionais.

## Reconhecimento óptico de caracteres

Tesseract 5.4.0 para Windows x64 provém do instalador oficial UB Mannheim `v5.4.0.20240606`, preservando `doc/LICENSE`, `doc/AUTHORS` e `doc/README.md`. Os modelos `por`, `eng` e `osd` provêm de `tesseract-ocr/tessdata_fast`, cuja licença é preservada separadamente. Fontes: https://github.com/UB-Mannheim/tesseract/releases/tag/v5.4.0.20240606 e https://github.com/tesseract-ocr/tessdata_fast

### Modelos `tessdata_best` da versão 2.1.0

Os modelos oficiais `por.traineddata` e `eng.traineddata` da árvore separada `tessdata_best` provêm do repositório https://github.com/tesseract-ocr/tessdata_best no commit fixado `e12c65a915945e4c28e237a9b52bc4a8f39a0cec`. As URLs raw com esse commit, os hashes SHA-256, o arquivo `LICENSE` e os configs `txt`/`tsv` estão registrados em `models/tessdata_best/model-manifest.json`. A licença dos modelos é Apache-2.0. Os configs `txt`/`tsv` foram copiados do diretório `runtime/tesseract/tessdata/configs` já distribuído para o fast e são mantidos separadamente em `tessdata_best/configs` para uso com `--tessdata-dir`.

Tesseract e Leptonica carregam bibliotecas auxiliares de imagem, compressão e runtime. Nem todas têm a mesma licença do Tesseract; há bibliotecas sob termos BSD/MIT/zlib, LGPL e GPL com exceções de runtime quando aplicáveis. Foram preservados os avisos do pacote e acrescentados textos de licença e fontes upstream em `third-party-licenses/tesseract-dependencies` e `third-party-sources`. O manifesto desses arquivos registra URLs e hashes, além de limitações quando uma versão binária exata não pôde ser estabelecida.

JBIG-KIT 2.1 e GNU libiconv são componentes sujeitos aos seus respectivos termos copyleft. Os arquivos de fonte obtidos dos projetos originais acompanham a distribuição para inspeção, e seus termos não devem ser substituídos pela licença do código novo. Para modificar, redistribuir externamente ou publicar comercialmente o pacote completo, verificar os termos de cada componente e a correspondência das fontes com as versões binárias utilizadas, incluindo eventuais patches MSYS2. Não tratar a presença deste aviso como certificação jurídica de conformidade de todos os componentes.

## Ferramentas de desenvolvimento

REA 6.8.0, de https://github.com/morluto/rea, foi usado no desenvolvimento como analisador estático da aplicação Electron. Não acompanha o runtime exigido pelo usuário final. A descrição arquitetural de seu uso está em `docs/REA-E-ARQUITETURA.md`.

NSIS 3.09-4 gerou o instalador Windows. Fonte e licenças do projeto: https://nsis.sourceforge.io/License

## Integridade e manutenção

As versões e hashes dos arquivos originais estão em `runtime-manifest.json`. O manifesto `payload-sha256.json` registra os arquivos efetivamente montados para a entrega. Arquivos intermediários, downloads e documentos privados usados em testes não fazem parte do aplicativo nem do pacote de código-fonte.
