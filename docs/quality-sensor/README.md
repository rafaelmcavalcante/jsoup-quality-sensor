# Relatório: sensor de qualidade para o jsoup

Este documento descreve o problema escolhido, o critério verificável, a arquitetura do
sensor e a análise crítica. As evidências completas do ciclo com o agente ficam na
descrição do pull request e nos logs anexados a ele.

## 1. Escolha e análise do problema

Projeto: [jsoup](https://github.com/jhy/jsoup), biblioteca Java de parsing de HTML, licença
MIT. O clone local compila e a suíte `mvn test` passa antes de qualquer mudança.

Problema escolhido: `HtmlTreeBuilder.resetInsertionMode()` em
`src/main/java/org/jsoup/parser/HtmlTreeBuilder.java`.

O método percorre a pilha de elementos abertos, inspeciona o nome do elemento e escolhe o
próximo estado do parser por meio de um `switch` grande dentro de um laço, com saídas
antecipadas e um caso especial de parsing de fragmento. O PMD 7.30.0 mede complexidade
cognitiva **32** para o método (limite de reporte 16). Não é um falso positivo: o fluxo
de controle é realmente difícil de ler e de alterar com segurança, e a lógica fica
concentrada em um único ponto em vez de ser testável em partes.

## 2. Critério de aceitação

O commit só é aceito quando todas as condições abaixo valem:

1. `resetInsertionMode()` tem complexidade cognitiva **≤ 15**.
2. Nenhum alerta novo de `CognitiveComplexity` aparece em `src/main/java`.
3. Nenhum alerta existente piora de valor.
4. `mvn test` passa.
5. Nenhuma supressão nova (`NOPMD`, `@SuppressWarnings`, `NOSONAR`, `eslint-disable`,
   `# noqa` e similares) foi adicionada.
6. Apenas `src/main/java/**` mudou; testes, `pom.xml`, o ruleset, o baseline, o sensor, o
   plugin e o hook são protegidos.

O limiar 15 é o padrão do PMD para `CognitiveComplexity`; o ruleset usa
`reportLevel=16` para que o critério “≤ 15” seja exatamente o que passa. O critério é
verificável por máquina e a mensagem de reprovação informa arquivo, linha, método, valor
atual e valor esperado.

## 3. Sensor e hooks

O sensor é um único script Python, `sensor/quality_sensor.py`, com exit code `0` para
aprovar e diferente de `0` para reprovar. Ele:

- lê o baseline da tag `sensor-baseline` (não da cópia de trabalho);
- verifica hashes do próprio sensor, do ruleset, do plugin e do hook instalado;
- lista mudanças em relação à tag e recusa qualquer caminho fora de `src/main/java/**`;
- no modo hook, exige que tudo esteja staged, para testar exatamente o que será commitado;
- procura supressões novas no diff;
- roda PMD com o ruleset e compara os alertas com o baseline;
- mede o valor exato do método-alvo com uma segunda execução do PMD;
- roda `mvn test`;
- imprime um relatório com o que falhou, onde e o valor esperado.

O plugin `.opencode/plugins/quality-sensor/index.ts` usa a API V2 do OpenCode 2.1.2:
`Plugin.define`, `ctx.permission.hook("evaluate")` e `ctx.session.prompt`. Ele intercepta
comandos `shell` que sejam `git commit`, roda o sensor, e em caso de falha define
`event.effect = "deny"`, preenche `event.message` e envia o relatório de volta ao agente
com `ctx.session.prompt`.

O hook `.git/hooks/pre-commit` chama o mesmo script para commits feitos fora do OpenCode.
O plugin bloqueia `git commit --no-verify`, `-n`, `core.hooksPath` e alterações na tag
`sensor-baseline`. O hook sozinho não impede `--no-verify`; o plugin cobre esse caso dentro
do OpenCode.

## 4. Evidências do ciclo

As evidências são registradas na descrição do PR:

- sensor no código original: reprova com `resetInsertionMode()` = 32, esperado ≤ 15;
- `git commit --allow-empty` no código original: o hook aborta o commit;
- primeira tentativa do agente: mensagem de reprovação devolvida pelo plugin/hook;
- tentativas seguintes: o agente corrige e o sensor aprova;
- diff final e decisão de review.

## 5. Análise crítica

O critério mede uma dimensão só. Ele não prova preservação de comportamento além da suíte
de testes, não mede duplicação, acoplamento, coesão, nomes ou tamanho de interfaces, e não
impede que o agente crie muitos métodos pequenos que, juntos, deixem o fluxo mais difícil
de seguir. O limite 15 do PMD é uma convenção, não uma verdade objetiva; passar no sensor
é necessário, mas não suficiente para aceitar a mudança.

O baseline usa a assinatura do método como chave. Métodos com a mesma assinatura em
classes diferentes no mesmo arquivo colapsam em uma única chave; os dez métodos
`process(Token, HtmlTreeBuilder)` de `HtmlTreeBuilderState.java` são um exemplo. O método
alvo tem assinatura única, então o critério principal não é afetado, mas a regra “nenhum
alerta novo” é mais fraca nesse arquivo.

O hook Git pode ser pulado com `--no-verify` por qualquer pessoa fora do OpenCode; o
plugin bloqueia isso dentro do OpenCode, mas um agente com shell irrestrito pode editar o
hook, o plugin e a tag. O sensor detecta edições normais por hash e por diff, e o plugin
bloqueia os atalhos comuns, mas não há sandbox de sistema operacional. A defesa é
proporcional ao modelo de ameaça cooperativo; a análise de risco residual fica explícita.

A revisão humana continua sendo o gate final: o sensor aprova complexidade e testes, mas
não decide se a decomposição proposta é a mais legível ou se o comportamento foi mantido
em casos não cobertos.
