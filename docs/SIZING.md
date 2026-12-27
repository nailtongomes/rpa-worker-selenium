# Dimensionamento e custo: quantos workers por máquina

Medição de **06/12/2026** com a imagem `:latest`/`:latest-arm64` e cotação de preços do mesmo dia.
Para refazer (imagem nova, scripts mais pesados, outra máquina ou preços novos), veja
[Como refazer](#como-refazer).

## Resposta curta

| Máquina | Workers (passo até 2x mais lento) | Limite aceitando o passo ~3x mais lento | O que limita |
|---|---:|---:|---|
| 4 vCPU, 16 GB | **9** (ARM: 11) | 11 | CPU (a RAM dá 11) |
| 4 vCPU, 24 GB | **9** (ARM: 12) | 12 (ARM: 15) | CPU (a RAM dá 18: sobram ~11 GB) |
| 8 vCPU, 32 GB | **18** (ARM: 24) | 24 | CPU (a RAM dá 24) |

- **~2,25 workers por vCPU no x86** (~3 no ARM) e **~1,3 GB de RAM por worker** (pico, com folga). Com esse perfil de robô, a
  proporção certa é **~3 GB de RAM por vCPU**. A máquina de 4 vCPU/24 GB paga RAM que não vai usar:
  4 vCPU/16 GB roda os mesmos 9 workers, e 8 vCPU/32 GB roda o dobro.
- **VPS sai de 10 a 20 vezes mais barata que o Fargate** para workers que ficam ocupados boa parte do dia.
  O Fargate só compensa quando cada worker fica ocupado **menos de ~33 h por mês** (cerca de 1,5 h por dia
  útil) ou para absorver picos raros acima da capacidade da VPS (veja [Custos](#custos)).

## Como foi medido

`scripts/load-test.py` sobe N containers da imagem ao mesmo tempo e repete com N cada vez maior (3, 6, 9,
12...). Cada container roda `tests/load/job_rpa.py`, um robô sintético que imita os scripts de produção:

- browser com tela no Xvfb: Chrome no modo UC (1 em cada 3) ou Firefox, além do PJeOffice ligado;
- uma página pesada (tabela de 3.000 a 5.000 linhas, ordenação e filtro no clique) e uma espera aleatória
  entre os passos, como quem aguarda o tribunal;
- memória segurada no Python, como os scripts reais que importam pandas;
- `--cpus 1 --memory 2g --shm-size 1g`, igual a [`examples/server`](../examples/server/README.md).

A carga sintética ficou parecida com a de produção (`RESOURCE_SUMMARY` de uma KVM 8 vCPU/32 GB com Kestra):

| | CPU média (núcleo) | CPU p95 (núcleo) | Memória pico (MB) |
|---|---:|---:|---:|
| Produção: `ajus_peticionar.py` (Chrome) | 0,10 | 0,46 | 878 |
| Produção: `ajus_painel_pje.py` (Firefox) | 0,30 | 1,00 | 850 |
| Produção: `36406195876.py` (Firefox, 47 min) | 0,21 | 0,97 | 1.071 |
| Sintético (mistura dos 3 perfis) | 0,18–0,24 | 0,71–0,78 | 925–1.078 (mediana), 1.270 (máx.) |

A memória do sintético ficou um pouco **acima** da de produção, então a conta da RAM é conservadora.

O nível **passa** quando não há falha nem OOM, o passo p95 (abrir a tela, montar e filtrar) fica até 2x
o tempo do primeiro nível e a máquina mantém mais de 8% de memória livre.

Medição mais recente (o teste rodou duas vezes no mesmo dia; a primeira deu os mesmos números no x86 e
reprovou o ARM com 12 containers por pouco, 2,3x, por isso o ARM aparece com faixa).

### Resultado: runner x86 (4 vCPU Xeon Platinum 8573C, 16 GB)

| Containers | Passo p95 (s): painel · peticionar · processo | Lentidão | Browser abre p95 (s) | CPU da máquina média / p95 | Memória usada pico | Passos por container | Resultado |
|---:|---|---:|---:|---|---:|---:|---|
| 3 | 0,76 · 1,23 · 0,64 | 1,0x | 5,7 | 14% / 30% | 4,1 GB | 78 | ✅ |
| 6 | 0,95 · 1,52 · 0,84 | 1,3x | 7,0 | 30% / 48% | 6,8 GB | 82 | ✅ |
| 9 | 1,27 · 2,07 · 1,21 | 1,9x | 10,3 | 46% / 75% | 9,4 GB | 78 | ✅ |
| 12 | 2,35 · 3,09 · 2,09 | 3,3x | 16,5 | 64% / 97% | 12,3 GB | 74 | ❌ lento (0 falhas) |

### Resultado: runner ARM (4 vCPU Neoverse N2, 16 GB)

| Containers | Passo p95 (s): painel · peticionar · processo | Lentidão | Browser abre p95 (s) | CPU da máquina média / p95 | Memória usada pico | Passos por container | Resultado |
|---:|---|---:|---:|---|---:|---:|---|
| 3 | 0,56 · 1,05 · 0,55 | 1,0x | 4,7 | 12% / 25% | 3,8 GB | 80 | ✅ |
| 6 | 0,62 · 1,16 · 0,55 | 1,1x | 4,3 | 25% / 43% | 6,4 GB | 85 | ✅ |
| 9 | 0,70 · 1,14 · 0,68 | 1,3x | 4,9 | 36% / 56% | 9,0 GB | 83 | ✅ |
| 12 | 0,97 · 1,42 · 0,85 | 1,7x | 6,0 | 51% / 78% | 11,9 GB | 82 | ✅ (na 1ª rodada: 2,3x ❌) |
| 15 | 1,44 · 2,55 · 1,41 | 2,6x | 11,4 | 61% / 87% | 13,7 GB | 80 | ❌ lento (0 falhas) |

O que os números dizem:

- **Nenhuma falha, nenhum OOM em nenhum nível.** O limite não é o browser quebrar: é a CPU. A partir de ~70%
  de CPU média na máquina, os picos de vários containers coincidem e cada passo espera a vez.
- **A vazão continua subindo além do limite** (passos por container quase iguais, mesmo com 15 no ARM), porque o robô passa a maior parte do
  tempo esperando. O custo é a latência: no x86, abrir o browser leva 17 s no p95 (contra 6 s), e um
  `WebDriverWait` curto (10 s) começa a estourar. Com 12, deixe os timeouts dos scripts folgados.
- **O ARM aguentou ~30% mais que o x86** na mesma quantidade de vCPU (em geral, no ARM cada vCPU é um núcleo
  físico; no x86, um hyperthread). Para VPS ARM (Ampere/Graviton), conte com 9 a 12 por 4 vCPU; a calculadora
  usa o número do x86 (2,25 por vCPU), o mais conservador.
- **Atenção:** os runners do GitHub têm vCPU dedicada e rápida. Em VPS barata a vCPU costuma ser compartilhada
  (o vizinho também usa). Conte com **até 30% menos**, até rodar o teste na sua máquina (veja abaixo).

## Custos

Preços públicos sem impostos, cotados em 06/12/2026 (`docs/sizing/precos.json`, com a fonte de cada um).
Gerado por `python3 scripts/sizing-cost.py --workers 20 --hours 730`:

**20 workers simultâneos, ocupados 24x7 (730 h/mês)**

| Opção | US$/mês (promoção 24 meses) | US$/mês (renovação) | US$ por worker/mês | Como |
|---|---:|---:|---:|---|
| Hostinger KVM 4 (4 vCPU, 16 GB) | 38,97 | 86,97 | 4,35 | 3 máquinas × 9 |
| Hostinger KVM 8 (8 vCPU, 32 GB) | 51,98 | 99,98 | 5,00 | 2 máquinas × 18 |
| Fargate Spot sa-east-1 x86 (estimado, ~70% de desconto) | 371 | 371 | 18,57 | por hora de tarefa |
| Fargate sa-east-1 x86 (0,5 vCPU, 2 GB) | 730 | 730 | 36,50 | por hora de tarefa |
| Fargate sa-east-1 ARM (1 vCPU, 2 GB) | 992 | 992 | 49,60 | por hora de tarefa |
| Fargate sa-east-1 x86 (1 vCPU, 2 GB) | 1.238 | 1.238 | 61,90 | por hora de tarefa |

**Mesmos 20 workers, mas ocupados só 44 h/mês cada (~2 h por dia útil)**: Fargate sa-east-1 x86
1 vCPU = US$ 74,62, Fargate Spot = US$ 22,39, contra US$ 51,98–99,98 das duas KVM 8. Aí o Fargate empata ou
ganha.

**Ponto de equilíbrio**: uma vaga de worker numa KVM 8 custa US$ 2,78/mês (renovação ÷ 18). Uma tarefa
Fargate de 1 vCPU/2 GB em São Paulo custa US$ 0,0848/h. **Abaixo de ~33 h/mês por worker o Fargate fica mais
barato** (~41 h no Fargate ARM, ~109 h no Spot estimado).

### VPS ou Fargate?

**VPS (recomendado para a operação contínua):**
- custo fixo e previsível, 10 a 20 vezes menor por hora de worker;
- a imagem (~2,6 GB) fica em cache: o container sobe em segundos;
- `--shm-size` funciona (Chrome e Firefox usam `/dev/shm`);
- IP fixo, que pode entrar na lista de liberação de um tribunal ou cliente;
- do seu lado: atualizar o SO, monitorar e reiniciar a máquina.

**Fargate (só para casos específicos):**
- vale para carga esporádica (< ~33 h/mês por worker), picos de fim de prazo acima da capacidade da VPS, ou
  quando ninguém pode cuidar de servidor;
- **pontos de atenção da imagem no Fargate**:
  - o Fargate não aceita `sharedMemorySize`, então o `/dev/shm` fica pequeno: o Chrome precisa de
    `--disable-dev-shm-usage` (valide o Firefox e o UC antes);
  - a imagem é baixada a cada tarefa, o que soma 1 a 2 minutos de partida (o SOCI ajuda);
  - cada tarefa sai com um IP público diferente (US$ 0,005/h por IPv4), ou passa por NAT Gateway (caro em
    sa-east-1);
  - o Spot pode ser interrompido com 2 minutos de aviso, então o script precisa ser idempotente.

**Híbrido (o mais econômico quando há picos):** a VPS dimensionada para o dia normal, e o excedente vai para
o Fargate (Spot quando o script aguenta repetir). No Kestra, isso é um limite de concorrência por worker group
na VPS e uma fila de transbordo para o Fargate. Só monte o híbrido se os picos acontecerem de verdade: comece
só com a VPS.

## Como operar na capacidade certa

- **Limite a concorrência no orquestrador**, não na sorte: 9 por máquina de 4 vCPU e 18 por máquina de 8 vCPU
  (no Kestra, `concurrency.limit` no flow ou um worker group por máquina).
- **Mantenha `--cpus 1 --memory 2g`** por container ([`examples/server`](../examples/server/README.md)): um
  script descontrolado não derruba os outros, e o OOM fica no container, não na máquina.
- **Sinais de que passou do ponto**, no `RESOURCE_SUMMARY` e na máquina:
  - `limitada_pct` subindo em todos os scripts ao mesmo tempo;
  - CPU média da máquina acima de 70%;
  - `/proc/pressure/cpu` com `some avg10` acima de 40;
  - o tempo de abrir o browser crescendo.
- **Métricas de sucesso** de uma mudança de máquina:
  - duração média de cada script (`duracao_s`) no máximo 20% maior que antes;
  - zero `oom_kills`;
  - zero `WebDriverException` novos;
  - custo por execução (custo/mês ÷ execuções/mês) menor.

## Como refazer

1. **Teste de carga no GitHub** (4 vCPU, 16 GB, x86 e ARM, ~50 min): Actions → "Teste de carga (workers por
   máquina)" → Run workflow. Você pode mudar os níveis, a duração, o `--cpus` e o PJeOffice. O resumo aparece
   na página da execução, e o `resultado.json` fica nos artefatos. Ele só roda quando
   alguém dispara (gasta até ~1 h em cada arquitetura); para testar uma mudança, dispare na branch.
2. **Na sua VPS** (o número que vale para ela; rode com a máquina sem outros workers):
   ```bash
   git clone https://github.com/nailtongomes/rpa-worker-selenium && cd rpa-worker-selenium
   docker pull ghcr.io/nailtongomes/rpa-worker-selenium:latest
   python3 scripts/load-test.py --levels 3,6,9,12,15,18 --target-ram-gb 24 --out load-results
   ```
   Ele para sozinho no primeiro nível que reprova. `--keep-going` continua mesmo assim, para achar onde
   começam as falhas de verdade.
3. **Custo** com os números novos: atualize os preços em `docs/sizing/precos.json` e rode
   ```bash
   python3 scripts/sizing-cost.py --workers 20 --hours 200 --resultado load-results/resultado.json \
     --extra "Minha VPS 4 vCPU/24 GB,4,24,35"
   ```
   `--workers` é o pico de execuções simultâneas (é o que dimensiona a VPS). `--hours` é quanto cada worker
   fica ocupado por mês (é o que o Fargate cobra). `--lento` usa o limite de ~3 workers por vCPU.
4. **Perfil diferente**: se os seus scripts mudarem muito (outro browser, mais memória, menos espera), ajuste
   `PROFILES` em `scripts/load-test.py`. Os números de lá vêm dos `RESOURCE_SUMMARY`, e
   `python /app/resource_usage.py report` junta os seus.

Fontes dos preços:
- [AWS Fargate](https://aws.amazon.com/fargate/pricing/), com os valores regionais conferidos em
  [vmprices.com](https://vmprices.com/serverless/fargate/);
- [Amazon ECS (Fargate Spot)](https://aws.amazon.com/ecs/pricing/);
- [Hostinger VPS](https://www.hostinger.com/vps-hosting). No Brasil, a KVM 4 sai por cerca de R$ 54,99 e a
  KVM 8 por cerca de R$ 109,99 por mês no contrato de 24 meses.

A Hetzner subiu os preços em 15/06/2026 e marcou as linhas CX/CAX como indisponíveis
([aviso](https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/)): confira antes de
incluir na tabela.
