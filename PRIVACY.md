# Política de privacidade — DocReady AI

O DocReady AI foi projetado para converter PDFs em Markdown no computador do usuário. A conversão usa Tesseract, Python e PDFium locais. O nome AI não indica uso de uma API de inteligência artificial em nuvem.

## Documentos e resultados

O aplicativo não implementa upload de PDFs, páginas, imagens ou textos reconhecidos para um servidor. Ele não inclui contas de usuário, publicidade, analytics ou telemetria de uso implementados pelo projeto. Os modelos OCR são distribuídos no pacote, sem download durante a conversão.

A fila, o cache, as revisões e os diagnósticos são armazenados localmente. A pasta de saída inicialmente acompanha a pasta do PDF e pode ser alterada. O PDF original não é sobrescrito.

O cache e a fila não são criptografados pelo aplicativo. Um diagnóstico local pode conter caminhos de arquivos e detalhes de erros. Senhas conhecidas são removidas dos diagnósticos pelo código do projeto; não envie logs sem revisá-los. A desinstalação preserva documentos, resultados e dados do perfil.

## Limites da proteção de rede

O código do projeto restringe requisições no Electron e APIs de rede no backend Python. Isso não substitui isolamento de rede no sistema operacional nem uma auditoria de bibliotecas nativas. Os componentes Windows da versão 2.1.1 ainda não foram homologados em uma máquina Windows nesta preparação.

Para uma exigência operacional de ausência de tráfego de qualquer componente, use uma máquina desconectada ou uma política de firewall administrada. Essa medida não é necessária para enviar documentos a um serviço: o programa foi concebido para não enviá-los.

## GitHub, suporte e assinatura

O GitHub hospeda o código e, quando publicados, os arquivos de distribuição. Ao visitar o repositório ou enviar uma mensagem, aplicam-se os termos e a política de privacidade do GitHub. Não anexe documentos reais, capturas de processos judiciais, senhas ou logs sem sanitização em issues ou pull requests.

A candidatura à SignPath Foundation é um procedimento dos mantenedores, separado da conversão. Ela envolve dados de contato do mantenedor e os artefatos de compilação. Não envolve PDFs de usuários. O projeto ainda não recebeu aprovação nem assinatura da Fundação.

As políticas dos serviços estão disponíveis em [GitHub](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement) e [SignPath](https://about.signpath.io/privacy-policy). A política do serviço de assinatura contempla dados de registro, uso e prestadores de serviços; não se promete anonimato perante esse serviço.

## Alterações

Mudanças que acrescentem coleta ou transmissão de dados devem atualizar esta política e ser informadas ao usuário antes da adoção. Versão desta política: 23/12/2026.
