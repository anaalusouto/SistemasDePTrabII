# Queimadas no Pará | implementação para teste no Learner Lab

**Validação no Learner Lab (us-east-1):** 144 municípios e 18.367 focos de 2025 nos dois cenários. Uma execução de ponta a ponta levou 46,836 s com um worker e 21,145 s com dois (2,22×). No ensaio separado de interrupção, o outro worker concluiu na segunda tentativa após 60,85 s, com uma única saída de 823 focos em Pacajá. A pausa controlada do ensaio de falha não integra o benchmark.

## 1. Onde eu começo? PowerShell no Windows

1. Clone o repositório ou baixe e extraia o ZIP pelo GitHub. Abra a pasta que contém este README. Na barra de endereço do Explorador, digite `powershell` e pressione Enter.
2. Confira `py -3 --version` (Python 3.10+) e `aws --version` (AWS CLI v2). [Instalação da AWS CLI no Windows](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html).
3. No AWS Academy Learner Lab, rode **Start Lab**; espere ficar verde. Em **AWS Details**, abra a área **AWS CLI / Show**. Sem mandar valores pelo chat, adicione os três campos temporários (`aws_access_key_id`, `aws_secret_access_key`, `aws_session_token`) à seção **[learner-lab]** no arquivo `$HOME\.aws\credentials`. Se o texto copiado vier com `[default]`, mude somente esse cabeçalho para `[learner-lab]`. Não altere outros perfis. Se a pasta ainda não existir, execute `New-Item -ItemType Directory -Force (Join-Path $HOME '.aws')`, depois `notepad (Join-Path $HOME '.aws\credentials')`. Salve com nome **credentials**, sem `.txt`; nunca dentro da pasta do projeto. Ao iniciar nova sessão, atualize as três credenciais.
4. Antes de criar qualquer recurso, execute:

```powershell
py -3 -m unittest -v
py -3 scripts/deploy.py preflight
```

O segundo comando só lê. Ele verifica autenticação, região `us-east-1`, duas AZs com saída à internet e AMI. Não verifica permissão de criar recursos, orçamento ou elegibilidade do Lab para a disciplina. Se aparecer `ExpiredToken`, atualize os três campos. Se aparecer `AccessDenied`, anote **o nome da operação** e o erro (sem dados de autenticação); não abra outra conta paga por conta própria.

## 2. Deploy (é você que roda)

Confira o saldo e o tempo restantes no Lab. A implantação cria **3 EC2 t3.micro**, **3 discos gp3 de 8 GiB**, **3 IPv4 públicos**, uma fila SQS Standard, fila de erros e um bucket S3 privado. Sem NAT Gateway ou banco reservado. A [estimativa salva no AWS Pricing Calculator](https://calculator.aws/#/estimate?id=de25c71e475eceb3a6daa7d69db0baaa79cd3c29) é de US$ 35,93/mês para 730 horas por instância, com premissas de uso de S3 e SQS. É uma projeção, não o consumo de créditos do Lab.

Passe seu **IPv4 público atual** com máscara `/32`, não o IP local `192.168.x.x`. A API HTTP de demonstração fica acessível só por esse endereço. Não use `0.0.0.0/0`. Não há SSH, credenciais na aplicação ou bucket público.

```powershell
# Troque SEU_IPV4 pelo endereço correto antes de executar.
py -3 scripts/deploy.py deploy --cidr SEU_IPV4/32 --apply
py -3 scripts/deploy.py status
py -3 scripts/testar.py amostra
```

Se uma cópia anterior do script imprimir `Expecting value` após “Criando/atualizando stack”, rode apenas `py -3 scripts/deploy.py status` para verificar a implantação antes de repetir o deploy. Esse erro ocorreu ao interpretar a saída em texto da AWS CLI.

Abra no navegador a **ApiUrl** impressa pelo script (inclui `:8080`). O console pode marcar as instâncias como prontas antes de o bootstrap baixar dependências. Aguarde e teste novamente. O teste amostral espera **Pacajá: 823 focos em 2025**. Se não abrir, confira o IP público e a região, depois veja a saída de bootstrap em EC2, **Actions > Monitor and troubleshoot > Get system log**. Use sempre a URL atual se a API for reiniciada.

## 3. Demonstração, medição e evidências

- **Um x dois workers:** use os IDs de `status`. Sem jobs ativos, pare **apenas WorkerB** e aguarde o estado *stopped*. Execute `py -3 scripts/testar.py benchmark`; confirme que só WorkerA aparece no resultado. Religue WorkerB e aguarde estar saudável; execute a mesma medição de novo. Confirme **dois nomes distintos** no relatório. Cada execução usa uma chave nova, percorre todo o Pará, sem pausa artificial, desde o envio até observar o último resultado. O polling de 2 s limita a resolução do cronômetro. Se possível faça três ensaios por cenário, com as instâncias aquecidas, e reporte medianas; calcule **tempo de um / tempo de dois** mesmo se não houver ganho. Captura de saída deve mostrar 144 municípios e 18.367 registros nos dois casos.
- **Falha:** só depois de comprovar que ambos atendem normalmente. Confira se o professor aceita o atraso controlado: `py -3 scripts/testar.py falha --parar-worker` cria um pedido de Pacajá com pausa de 45 s **só na primeira tentativa**, aguarda prova de que um worker recebeu a tarefa e solicita parada dessa EC2. Após a visibilidade expirar (60 s), a outra instância pode pegar a entrega novamente. O ensaio confirma se outra instância publicou uma única saída e imprime o tempo da solicitação de parada até observar a conclusão. O atraso é exclusivo do ensaio de falha, não é carga real. Não alegue sucesso se o script não comprovar a troca. Religue o worker parado depois; se o script falhar após a parada, confira os estados no console antes de repetir.
- **Idempotência HTTP:** repetir o mesmo JSON com a mesma `chave` retorna o mesmo job. Para uma prova, grave o POST e o reenvio antes ou depois da conclusão, e a consulta ao mesmo resultado. O botão “Reenviar mesmo pedido” mantém a chave em caso de erro na interface.
- **Vídeo:** grave deploy/outputs → duas AZs → pedido e reenvio → consulta e mapa → falha e reentrega → estimativa no Pricing Calculator. O aviso do Classroom pediu entrega por vídeo. Não mostre a tela de credenciais.
- **Encerramento de recursos:** depois de salvar as evidências e confirmar que ninguém mais precisa do ambiente, `py -3 scripts/deploy.py excluir-stack --apply` remove as duas filas, as EC2, seus discos e grupos da stack. O S3 dedicado permanece para preservar as evidências e pode gerar custos: baixe o que precisam e exclua o bucket via console somente quando a equipe concordar. **End Lab** encerra a sessão; não substitui a verificação de recursos.

## Como explicar e revisar a arquitetura

- API valida o período e registra um pedido no S3. Coloca **uma mensagem por município** na fila SQS. Worker pega uma mensagem por vez, recorta os registros, chama **um processo filho dedicado ao município**, armazena resultado e só então confirma a mensagem. Worker A e B ficam em AZs distintas, competindo pelas mesmas tarefas.
- SQS Standard pode repetir entregas. O resultado tem chave única por pedido/município; `If-None-Match: *` impede a segunda gravação mesmo se dois workers calcularem ao mesmo tempo. Se o worker falhar após gravar mas antes de confirmar, a reentrega encontra o resultado e confirma sem regravá-lo. Após 5 recebimentos sem confirmação, a mensagem vai à fila de erros. Se o lote falhar ao ser enviado pela API, reenvie os mesmos parâmetros e chave; tarefas concluídas são puladas e duplicatas pendentes são toleradas.
- O bucket S3 Standard é privado e armazenado em múltiplas AZs. A API registra o pedido e consulta objetos completos; workers leem pedidos e gravam resultados. GET e LIST do S3 têm consistência forte após escrita bem-sucedida. O progresso parcial ainda é esperado enquanto as tarefas estão na fila. A API é ponto único de entrada neste protótipo: o ensaio avalia disponibilidade dos **workers**, não continuidade da API.
- Dados: [INPE/BDQueimadas, satélite de referência, Brasil 2025](https://dataserver-coids.inpe.br/queimadas/queimadas/focos/csv/anual/Brasil_sat_ref/focos_br_ref_2025.zip), filtrados a Pará, com [municípios do IBGE](https://servicodados.ibge.gov.br/api/v1/localidades/estados/15/municipios). Foram mantidos 144 municípios: 141 com registros e 3 sem ocorrências na fonte usada. Focos são detecções, não eventos de incêndio únicos. A grade exibe pontos; a resposta `/jobs/{job}/mapas/{codigo}` inclui GeoJSON.
- Referências: [Visibilidade e reentrega SQS](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-visibility-timeout.html), [gravação condicional S3](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html), [consistência S3](https://aws.amazon.com/s3/consistency/).
- Antes de subir ao Git, revise os arquivos com o grupo, mantenha credenciais fora e informe o uso de IA na seção pedida: apoio ao código, scripts e testes locais. Arquitetura escolhida, justificativas, alternativas e texto do PDF são responsabilidade da equipe.
