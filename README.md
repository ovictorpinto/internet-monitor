# internet-monitor

Monitor das duas internets de casa (Claro 900 Mb e Vivo 300 Mb) para macOS. Mostra uptime, quedas, latência, perda de pacotes, velocidade de download e upload, e qual linha a casa está usando.

Roda como serviço do usuário e só usa a biblioteca padrão do Python. O painel fica em http://127.0.0.1:8787 e só abre no próprio Mac.

## Rede de que ele depende

As duas linhas entram no roteador TP-Link ER605, e o monitor mede através dele.

| Porta do ER605 | Ligada em | Endereço do modem |
|---|---|---|
| 1 (WAN) | Claro, linha principal | 192.168.10.1 |
| 2 (WAN/LAN1) | Vivo, linha reserva | 192.168.15.1 |
| 3 | Twibi (Wi-Fi da casa) | |
| 5 | Mac, por cabo | |

O ER605 é 192.168.0.1 e o Twibi é 192.168.5.1. O Mac pode estar no cabo ou no Wi-Fi do Twibi; se tiver os dois, o monitor usa o cabo.

### Destinos usados

| Destino | Serve para | Sai por | O que garante isso |
|---|---|---|---|
| 9.9.9.9 e 208.67.222.222 | Latência e quedas da Claro, linha em uso | Linha principal | Não têm rota própria |
| 8.8.8.8 e 8.8.4.4 | Latência e quedas da Vivo | Vivo | São o DNS das WANs no ER605 |
| 216.238.98.118 (Vultr, São Paulo) | Download da Vivo | Vivo | Rota estática `testevivo` |
| 17.253.10.19 (Apple, São Paulo) | Upload da Vivo | Vivo | Rota estática `uploadvivo` |
| 17.253.10.31 (Apple, São Paulo) | Download e upload da Claro | Linha principal | Não tem rota própria |

Em cada medição, o monitor confere com `traceroute` por qual modem o destino saiu.

### Configuração do ER605

1. **DNS das WANs:** mantenha 8.8.8.8 e 8.8.4.4 nas duas. Com esse DNS, o ER605 cria rotas próprias para os dois endereços, e aqui eles saem sempre pela Vivo. Trocar esse DNS pode quebrar a medição da Vivo.
2. **Rotas estáticas**, em Transmission > Routing > Static Route:

| Name | Destination IP | Subnet Mask | Next Hop | Interface | Metric | Status |
|---|---|---|---|---|---|---|
| `testevivo` | 216.238.98.118 | 255.255.255.255 | 192.168.15.1 | WAN/LAN1 | 0 | Enable |
| `uploadvivo` | 17.253.10.19 | 255.255.255.255 | 192.168.15.1 | WAN/LAN1 | 0 | Enable |

O nome da rota não aceita hífen. Sem as rotas, o painel mostra "falta a rota no ER605" na velocidade da Vivo, e o resto continua funcionando.

## Instalar

Precisa do Python da Apple (`xcode-select --install`) e de um macOS com o comando `networkQuality` que aceite as opções `-c -I -s -d -r` (confira com `networkQuality -h`).

```bash
./instalar.sh
```

O mesmo comando atualiza uma instalação existente e mantém o histórico. Não precisa de `sudo`.

| O quê | Onde |
|---|---|
| Programa e histórico (`dados.sqlite`) | `~/Library/Application Support/monitor-internet/` |
| Erros | `erros.log`, na mesma pasta |
| Serviço | `~/Library/LaunchAgents/casa.monitor-internet.plist` |

Para parar e tirar o serviço, mantendo o histórico: `./instalar.sh remover`.

Para levar o histórico a outro Mac, pare o serviço nos dois, copie `dados.sqlite` e rode `./instalar.sh` no novo.

## Como mede

- **Latência e quedas:** a cada 30 segundos, com ping em dois destinos por linha. Uma queda entra na lista a partir de duas medições ruins seguidas.
- **Velocidade:** a cada 1 hora, uma linha por vez. A Claro usa o `networkQuality` da Apple. A Vivo baixa quatro arquivos de 100 MB da Vultr e envia dados à Apple com o `networkQuality`.
- **Linha em uso:** é o modem por onde sai 9.9.9.9. Uma troca só vale depois de duas leituras iguais.

| Situação | Significado |
|---|---|
| no ar / fora do ar | A linha responde ou não |
| sem medição | O Mac está fora da rede de casa |
| falha local | Nem o ER605 respondeu; não conta como queda |
| VPN ligada, medição pausada | A VPN bloqueou a medição; não conta como queda |
| caminho incerto | Há internet, mas nenhum modem apareceu no caminho; não conta |

O uptime só considera o tempo em que o Mac estava acordado e em casa. O painel mostra essa cobertura.

### Com uma VPN ligada

Se a VPN levar todo o tráfego do Mac, o monitor procura uma interface de casa que ainda tenha saída própria para a internet, primeiro o cabo e depois o Wi-Fi. Se achar, continua medindo latência, quedas e a linha em uso por ela. Pelo Wi-Fi, a latência fica um pouco maior. Se não achar, pausa e não registra queda.

Os testes de velocidade esperam a VPN desligar. Uma VPN que só leva alguns destinos não muda nada.

### Consumo de dados

Um teste da Vivo baixa cerca de 400 MB e enviou 830 MB na medição de 23/12/2026. Com o Mac ligado 24 horas e um teste por hora, isso dá cerca de 290 GB de download e 600 GB de upload por mês. A Claro também consome bastante, mas não foi medida com precisão. Para gastar menos, aumente `SPEED_EVERY`.

## Ajustar

As opções ficam no começo do `monitor.py`; rode `./instalar.sh` depois de mudar.

| Opção | Para quê |
|---|---|
| `INTERVAL` | Segundos entre medições de latência |
| `SPEED_EVERY` | Segundos entre testes de velocidade |
| `OUTAGE_MIN` | Medições ruins seguidas para listar uma queda |
| `GATEWAYS`, `ROUTER`, `LINKS` | Endereços da rede, dos modems e dos destinos |
| `FILE_HOST`, `FILE_IP` | Servidor do download da Vivo |
| `APPLE_CLARO`, `APPLE_VIVO`, `APPLE_VIVO_NAME` | Servidores do `networkQuality` |

Se um servidor de teste sair do ar, a velocidade mostra "o último teste falhou". Ao trocar `FILE_IP` ou `APPLE_VIVO`, mude também a rota no ER605.

As variáveis de ambiente `MONITOR_DB`, `MONITOR_PORT` e `MONITOR_ONLY_WEB=1` (só o painel, sem medir) ajudam a testar sem mexer na instalação.

## Testar

```bash
/usr/bin/python3 -m unittest discover tests
```

Os testes simulam a rede, então não consomem dados.

## Limites conhecidos

- Só funciona em macOS: usa `networkQuality`, `ipconfig` e opções do `ping` e do `traceroute` próprias dele.
- A detecção de uma queda real e de uma troca real de linha ainda não foi observada, só simulada.
- Com a VPN ligada, um modem desligado não entra como queda, porque o efeito é igual ao do bloqueio da VPN.
- Se um aparelho da casa usar o servidor 17.253.10.19 da Apple, esse tráfego sai pela Vivo.
