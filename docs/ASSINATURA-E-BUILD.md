# Preparação da assinatura — DocReady AI

O projeto está em preparação para candidatura à SignPath Foundation. Não há aprovação, certificado do projeto ou assinatura da Fundação nesta versão. O aplicativo 2.1.1 e os algoritmos OCR não foram modificados nesta preparação.

## Etapas antes da primeira assinatura

A candidatura exige um repositório público, documentação de funcionalidade e evidências verificáveis de reputação. Um projeto recente deve informar seu estágio real, sem apresentar testes próprios como adoção pública. A decisão é da Fundação.

Os mantenedores precisam configurar MFA, funções de autor/revisor/aprovador e aprovação manual. A integração requer o projeto e a política de assinatura do serviço, verificação de origem GitHub e um artefato produzido pelo workflow. Nenhuma credencial de assinatura deve ser incluída no código.

## Revisão de dependências

O bundle Tesseract contém DLLs com licenças diferentes, inclusive copyleft. É necessário fechar a correspondência de cada binário com sua versão, licença, avisos e fonte correspondente ou mecanismo aplicável. As fontes coletadas no repositório não atestam que essa revisão esteja completa.

O runtime Python upstream inclui redistribuíveis Microsoft VC runtime. A política da Fundação admite bibliotecas de sistema. Os termos de redistribuição e o enquadramento concreto desses arquivos devem ser confirmados antes de liberar o pacote. Não retire esses arquivos sem verificar o efeito sobre a execução.

Os avisos de Pillow foram corrigidos para MIT-CMU conforme o wheel usado. A documentação CC-BY-4.0 do pypdfium2 foi separada da classificação do código/runtime Apache/BSD, preservando os textos originais. A matriz por arquivo ainda deve ser finalizada para a distribuição.

## Compilação candidata

As entradas de `build/upstream-pins.json` foram extraídas dos registros da versão 2.1.1. Seus tamanhos e SHA-256 são obrigatórios; conteúdo divergente interrompe o procedimento. Algumas URLs de modelos ainda referem uma branch: não há fallback para o conteúdo novo e uma URL imutável deverá ser adotada se o conteúdo mudar.

`build/fetch-runtimes-pinned.py` elimina a dependência do instalador-base no novo procedimento candidato. O script histórico de reconstrução permanece disponível, agora com validação do hash do instalador-base. Não use o script histórico de downloads dinâmicos para preparar uma solicitação à Fundação.

O workflow `windows-review.yml` é exclusivamente manual, utiliza runners hospedados pelo GitHub e exige confirmação da revisão de licenças. Não houve execução desse workflow nesta preparação. Não há publicação automática de releases ou solicitação de assinatura.

## Arquivos próprios e arquivos upstream

O instalador NSIS é o artefato próprio candidato. `DocReadyAI.exe` é Electron renomeado, e Python/Tesseract/PDFium são upstream. A política de assinatura precisa preservar essa distinção. Uma assinatura do instalador não substitui a verificação de compatibilidade do Smart App Control com todos os componentes internos.

## Fontes oficiais

- [Condições da Fundação](https://signpath.org/terms.html)
- [Formulário de candidatura](https://signpath.org/apply)
- [Integração com GitHub](https://docs.signpath.io/trusted-build-systems/github)
- [Privacidade do serviço SignPath](https://about.signpath.io/privacy-policy)
