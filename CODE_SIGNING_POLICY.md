# Code signing policy — DocReady AI

**Status: preparação de candidatura.** O projeto não foi aprovado pela SignPath Foundation e nenhum certificado da Fundação foi utilizado. A versão 2.1.1 entregue anteriormente permanece não assinada pelo projeto.

## Fronteira da assinatura

O candidato à assinatura é o instalador NSIS construído a partir do código e dos scripts deste repositório. `DocReadyAI.exe` é o executável upstream do Electron renomeado, não um binário desenvolvido pelos mantenedores. Python, Tesseract, PDFium e DLLs upstream não devem ser re-assinados usando um certificado do projeto da Fundação.

Binários upstream podem integrar o pacote conforme a política aplicável e suas licenças. A cobertura da assinatura e o comportamento do Smart App Control devem ser verificados para os componentes internos, além do instalador. Nenhuma assinatura será apresentada como certificação de ausência de malware.

## Compilação e aprovação

Downloads precisam corresponder aos tamanhos e hashes de `build/upstream-pins.json`. Não há fallback automático para versões mais recentes. A compilação candidata deve usar runners hospedados pelo GitHub, com a origem e o artefato preservados pelo GitHub Actions. O arquivo precisa ser carregado como artefato do workflow antes de eventual solicitação à SignPath.

A assinatura de produção exige aprovação manual de um mantenedor autorizado. A integração com a SignPath só será ativada depois da aceitação do projeto, da configuração do serviço e da revisão de licenças. Os workflows atuais não solicitam assinatura nem publicam releases automaticamente.

## Funções e autenticação

O proprietário do repositório, [@marciokru-art](https://github.com/marciokru-art), é o mantenedor inicial. As funções de autor, revisor e aprovador serão configuradas antes da primeira solicitação. Essas funções podem referenciar perfis e grupos do GitHub, sem inserir nome civil na política pública.

MFA deve estar habilitado para todos os membros com acesso ao repositório e à SignPath. Esta política registra a exigência; não atesta que a configuração das contas já foi verificada. Pull requests externos precisam de revisão. Mudanças no build e nas configurações de assinatura devem receber atenção específica.

## Crédito após aceitação

Se o projeto for aceito e a assinatura estiver ativa, a página inicial e a página de downloads serão atualizadas para incluir o crédito exigido:

> Free code signing provided by SignPath.io, certificate by SignPath Foundation.

A frase acima descreve o crédito futuro exigido; não anuncia prestação atual do serviço. O certificado, quando utilizado nesse programa, será emitido à SignPath Foundation.

## Privacidade

A política aplicável ao aplicativo está em [PRIVACY.md](PRIVACY.md). Não são enviados documentos de usuários ao processo de compilação ou assinatura.

## Fontes

- [Condições da SignPath Foundation](https://signpath.org/terms.html)
- [Integração oficial com GitHub](https://docs.signpath.io/trusted-build-systems/github)
