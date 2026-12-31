# Bug das Promos — Arquitetura, Fluxo e Contexto Completo (`AGENT.md`)

> **Resumo Executivo:** O **Bug das Promos** é um sistema autônomo e *serverless* de marketing de afiliados focado exclusivamente na **Amazon Brasil**. Ele prospecta ofertas em tempo real, valida descontos reais, injeta tag de afiliado, publica automaticamente no **Telegram** (`@OBugdasPromos`) e gerencia a distribuição no **Instagram** (`@_bugdaspromos`) — hoje focado em **1 Reels diário de alta retenção + Stories automáticos**.
>
> Este documento consolida o estado atual do projeto, métricas reais e mudanças recentes para servir tanto de referência técnica quanto de contexto completo para análises e planejamento de melhorias.

---

## 1. Arquitetura e Pipeline Completo

```text
[cron-job.org (agendador externo)]
   ├── A cada 30 min (08:00–22:00 BRT) ──POST──▶ GitHub Actions: main.yml (workflow_dispatch)
   └── Diariamente às 18:30 BRT        ──POST──▶ GitHub Actions: reels.yml (workflow_dispatch)

┌─────────────────────────────────────────────────────────────────────────────────────────┐
│ PIPELINE A — main.yml (Caçada, Telegram e Stories)                                      │
│  1. hunter_promos.py     -> Scraping t.me/s/, filtro Amazon, ASIN + tag + TinyURL       │
│                             -> grava ofertas válidas no Google Sheets ("BugdasPromos")  │
│  2. bot_promos_sheets.py -> Formata moeda, corta marca d'água (15% topo se não-Amazon), │
│                             gera copy e dispara no canal @OBugdasPromos                 │
│  3. insta_manager.py     -> Checa aprovações/replies do admin no Telegram,              │
│                             aplica travas de curadoria e publica automaticamente no     │
│                             Instagram Stories (Feed de foto estática pausado: teto = 0) │
└─────────────────────────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────────────────────────┐
│ PIPELINE B — reels.yml (Motor Diário de Reels Virais)                                   │
│  reels_engine.py -> Lê planilha -> elege Top 3 ofertas de alto desejo                   │
│                  -> gera roteiro curto no Gemini (sem falar % na voz)                   │
│                  -> narração ElevenLabs Flash v2.5 (fallback edge-tts) + polimento      │
│                  -> renderiza vídeo 1080x1920 split-screen (1 fundo único/dia)          │
│                  -> gera capa dedicada 1080x1920 segura para grade 1:1                  │
│                  -> publica via Meta Graph API v22.0 (media_type=REELS + cover_url)     │
│                  -> registra histórico na aba "Reels" e notifica admin no Telegram      │
└─────────────────────────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────────────────────────┐
│ ANALYTICS LOCAL — ig_insights.py (execução manual)                                      │
│  Meta Graph API v22.0 -> lê perfil + últimos N posts (views, reach, saved, shares,      │
│                          avg_watch_time) -> gera comparativo Reels vs Feed, Top/Bottom  │
│                          e relatório em Markdown/JSON (insights_report.md/.json)        │
└─────────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. Agendamento e Orquestração (GitHub Actions + `cron-job.org`)

- **Por que saiu do `schedule:` nativo do GitHub:** o cron interno do GitHub Actions estava atrasando até ~5 horas devido à fila de runners, prejudicando o timing dos Stories e do Reels diário.
- **Como funciona hoje:**
  - Os blocos `schedule:` foram **removidos** de `.github/workflows/main.yml` e `.github/workflows/reels.yml`.
  - Ambos permanecem ativos com `workflow_dispatch:` (e `main.yml` também roda em `push` na branch `main`).
  - O serviço externo **`cron-job.org`** faz requisições `POST` autenticadas com um fine-grained GitHub PAT (`Authorization: Bearer <token>`, permissão `Actions: Read and write`, expiração atual em `2027-02-22`):
    - **Job 1 (`main.yml`):** `*/30 8-22 * * *` (`America/Sao_Paulo`) → caça, Telegram e Stories.
    - **Job 2 (`reels.yml`):** todos os dias às `18:30` (`America/Sao_Paulo`) → 1 Reels diário.
  - Endpoints:
    - `https://api.github.com/repos/Mickaell-Oliveira/botdaspromos/actions/workflows/main.yml/dispatches`
    - `https://api.github.com/repos/Mickaell-Oliveira/botdaspromos/actions/workflows/reels.yml/dispatches`
    - Body JSON: `{"ref": "main"}` | Headers: `Accept: application/vnd.github+json`, `Content-Type: application/json`, `Authorization: Bearer ...`.

---

## 3. Estrutura do Banco de Dados (Google Sheets: `BugdasPromos`)

### Aba principal (`sheet1`, colunas A até L)
| Coluna | Índice | Nome | Função / Regra |
| :---: | :---: | :--- | :--- |
| A | 1 | `Produto` | Nome comercial higienizado |
| B | 2 | `Preco_Antigo` | Preço original/base |
| C | 3 | `Preco_Novo` | Preço promocional |
| D | 4 | `Link` | Link canônico Amazon com tag de afiliado encurtado (TinyURL) |
| E | 5 | `Imagem_URL` | URL pública da foto do produto |
| F | 6 | `Status` | Controle do Telegram (`""` = pendente, `"Postado"`, `"Descartado"`, `"Erro: ..."`) |
| G | 7 | `Cupom` | Cupom de desconto limpo (quando válido) |
| H | 8 | `Condicao` | Condição de pagamento (ex.: PIX, parcelado) |
| I | 9 | `Postar_Insta` | Elegibilidade para Instagram (`SIM` / `NAO`) |
| J | 10 | `Formato_Insta` | Formato do fluxo do `insta_manager.py` (`FOTO` / `VIDEO`) |
| K | 11 | `Status_Insta` | Estado no Instagram (`Aguardando Geracao`, `Em Aprovacao`, `Aprovado`, `Publicado em <ts>`, `Story Publicado em <ts>`, `Descartado...`, `Ignorado...`, `Regerar\|<pedido>`) |
| L | 12 | `Legenda_Insta` | Legenda gerada para o Instagram |

### Aba dedicada (`Reels`)
Criada automaticamente pelo `reels_engine.py` para evitar repetição de ofertas e registrar o histórico:
`Data` | `Timestamp` | `Linhas` | `Produtos` | `Media_ID` | `Voz`

---

## 4. Regras de Negócio por Módulo

### 4.1 `hunter_promos.py` (Agente Caçador)
- **Fontes:** consome a visualização web pública de canais do Telegram (`https://t.me/s/<canal>`) para evitar bloqueios de Cloudflare/403 em IPs de nuvem.
- **Filtro Amazon:** segue redirecionamentos HTTP e inspeciona HTML até encontrar `amazon.com.br`; descarta concorrentes.
- **Afiliado canônico:** extrai o ASIN de 10 caracteres e reconstrói `https://www.amazon.com.br/dp/{ASIN}?tag={AMAZON_TAG}` antes de encurtar via TinyURL.
- **Pré-filtragem e IA:** extração em Python primeiro + processamento em lote no Google Gemini (`gemini-3.8-flash-lite` / `gemini-3.8-flash` com fallback local).

### 4.2 `bot_promos_sheets.py` (Publicador Telegram)
- Formata moeda em `R$ X.XXX,XX`.
- Remove marca d'água/cabeçalho concorrente cortando 15% do topo da imagem quando a URL não é do CDN oficial da Amazon.
- Envia imagem em binário (`multipart/form-data`) para o canal `@OBugdasPromos` com fallback caso o parse Markdown falhe.

### 4.3 `insta_manager.py` (Stories, Curadoria e Admin Telegram)
- **Estratégia atual de distribuição:**
  - `MAX_POSTS_FEED_DIA = 0`: **posts estáticos de foto no Feed foram pausados** para parar de diluir o alcance da conta e focar a grade no Reels diário.
  - **Stories continuam automáticos** respeitando `INTERVALO_MINIMO_STORY_MINUTOS = 25`.
  - Fluxo *Human-in-the-Loop* via Telegram (`getUpdates`, botões inline `aprovar_`/`rejeitar_` e edição por *Reply* interpretada pelo Gemini) continua ativo.
- **Curadoria e validação de oferta:**
  - `DESCONTO_MINIMO_PCT = 20.0` (ou cupom válido).
  - **Bloqueio de desconto irreal:** rejeita ofertas com desconto `>= 88%` (elimina erros de parcela capturados como preço cheio, ex.: cozinha completa de `R$ 7.932` por `R$ 401`).
  - `PRECO_MINIMO_INSTA = 80.0`.
  - `TERMOS_BLOQUEADOS_INSTA`: bloqueia consumíveis, itens de higiene/mercado e também itens frios de casa/escritório (`cortina`, `capa de cadeira`, `cozinha completa`, `guarda-roupa`, `armario`, `escrivaninha`, `mesa de escritorio`, `estante`, `prateleira`, `tapete`, `jogo de cama`, `lencol`, `travesseiro`, `toalha`).
  - `PISOS_CATEGORIA_PRECO`: impede acessórios/parcelas passarem como produto principal.
- **Design de cards (`desenhar_arte`):**
  - Alterna automaticamente no `FOTO` entre o **novo card editorial clean** (`desenhar_arte_clean`, branco/azul marinho + pill amarela, 2 de cada 3) e o **template clássico `FotoIG.jpg` corrigido** (1 de cada 3, com margem segura longe da etiqueta `%` do mascote e auto-escala do preço para não cortar valores de 4 dígitos à direita).
  - Para Stories (`formato="STORY"`), gera em 9:16 (`1080×1920`).
- **Prompt de copy (`criar_textos_insta`):** gancho específico nos primeiros 115 caracteres (antes do `... mais`), máx. 3 emojis, CTA pedindo salvar/enviar + grupo do Telegram na bio (nunca Direct nem "comente palavra-chave"), 4–5 hashtags.

### 4.4 `reels_engine.py` (Motor Diário de Reels)
- **Seleção de ofertas (Top 3 de alto desejo):**
  - Analisa até `150` linhas recentes não usadas nos últimos `7 dias`.
  - Scoring combinado (heurística Python + nota 0–10 de "fator uau" do Gemini) com duas passadas: tenta 3 categorias distintas com nota `>= 7` e, se faltar vaga, completa com nota `>= 6` (mantendo bloqueio de `TERMOS_BAIXO_APELO`).
- **Roteiro e fala (`gerar_roteiro` + `falas_finais`):**
  - Alvo de vídeo curto (~15–19s): gancho (≤ 7 palavras), 3 itens (≤ 11 palavras cada), CTA (≤ 9 palavras).
  - **Regra estrita de áudio:** o narrador **nunca fala porcentagem de desconto** (`%`, "por cento", "off"). Fala a queda de preço (`de X pra Y`) usando `preco_para_fala_rapida` (`"479 reais"`, `"179 e 90"`). O selo **`-XX% OFF`** aparece grande visualmente na tela.
  - Sanitização por regex impede vazamento de `%` na locução mesmo se o Gemini desobedecer.
  - Legenda com gancho `< 120` caracteres na primeira linha, CTA de salvar/compartilhar + Telegram na bio e 4–5 hashtags.
- **Voz e áudio:**
  - Modelo primário: **ElevenLabs `eleven_flash_v2_5`** (`language_code="pt"`, `speed=1.16` configurável via `ELEVENLABS_SPEED`, endpoint `/with-timestamps` para sincronia exata por palavra).
  - Cadeia de vozes: `REELS_VOICE_ID` → `36rVQA1AOIPwpA3Hg1tC` (*Matheus*, jovem/energética PT-BR) → `ELEVENLABS_VOICE_ID`. Se a cota falhar ou o ID não estiver na conta, cai automaticamente para `edge-tts` (`pt-BR-AntonioNeural`, `--rate=+20%`).
  - Pós-processamento FFmpeg por trecho: `highpass=85Hz`, presença vocal `2.8kHz`, compressor, **remoção apenas do silêncio final** (`areverse,silenceremove,areverse` — preserva `t=0` dos timestamps!), `apad=0.06s` e `loudnorm` (`I=-14`).
  - Efeitos sonoros sintéticos suaves gerados em FFmpeg (`impact`, `whoosh`, `pop`) — suporta substituição por arquivos reais em `assets/sfx/` e trilha de fundo em `assets/music/` (atualmente vazias).
- **Visual (`1080×1920`, 30fps):**
  - **Split-screen:** topo estúdio escuro (`1080×1120`) + fundo dinâmico abaixo (`1080×800`).
  - **Fontes:** `assets/fonts/Anton-Regular.ttf` (impacto/preços/legendas) e `assets/fonts/Montserrat-ExtraBold.ttf` (títulos/tags/UI).
  - Barra segmentada de progresso no topo, cartões flutuando com zoom contínuo, corte animado do preço antigo, pill dourada com brilho diagonal, selo `-XX% OFF` com pulso suave (sem glitch cromático em cima do produto).
  - Legendas em **pill escura semitransparente** com a **palavra ativa destacada em pill amarela** (legível sobre qualquer fundo).
  - Cena CTA final com ícone pulsante do Telegram, seta animada, botão `TOQUE NO LINK DA BIO` e o novo **`assets/mascote.png` transparente** (`2048×2048 RGBA`, sem fundo pixelado).
- **Fundo de vídeo (1 vídeo único por Reel):**
  - `SPEED_BG = 1.00` (velocidade natural).
  - Seleciona **1 único vídeo por dia** em `assets/bg/` (`dia % len(videos)`).
  - Se o clipe for menor que a duração total do Reel, aplica **boomerang suave (vai e volta)** em vez de cortar seco para o frame 0.
- **Capa dedicada e publicação:**
  - Gera `capa_reels.jpg` (`1080×1920`) com todos os elementos centralizados na zona segura `1080×1080` da grade do perfil (cabeçalho + manchete + 3 cards com preço e `%` + CTA).
  - Publica via **Meta Graph API `v22.0`** enviando `cover_url` (com fallback para `thumb_offset=1000`).
  - Suporta flags `REELS_DRY_RUN=1` e `REELS_FORCE=1` (e inputs manuais no `reels.yml`).

### 4.5 `ig_insights.py` (Analytics Local Standalone)
- Não importa `insta_manager.py` (não precisa de Google Sheets/Gemini).
- Lê `.env` local (sem nunca imprimir valores de segredos).
- Usa **Meta Graph API `v22.0`** (`views`, `reach`, `saved`, `shares`, `likes`, `comments`, `ig_reels_avg_watch_time`, `ig_reels_video_view_total_time`), com fallback em cascata se alguma métrica não for suportada.
- Gera relatório no terminal e opcionalmente em JSON/Markdown (`--limit`, `--out`, `--markdown`, `--demo`).
- Comando padrão: `python ig_insights.py --limit 50 --markdown insights_report.md`.

---

## 5. Assets Disponíveis (`assets/`)

- **`assets/bg/` (11 vídeos otimizados, `1080×800`, 30fps, sem áudio):**
  - 7 clipes de gameplay Minecraft Parkour sem copyright (`parkour_01.mp4` a `parkour_07.mp4`, 22s cada, ~5,3–8,2 MB — cobrem o Reel inteiro em passada única sem loop).
  - 1 vídeo satisfatório de chantili no copo (`chantili_copo.mp4`, 66,7s otimizado para 5,28 MB).
  - 3 vídeos satisfatórios gerados no Veo (`Blade_cutting_pastel_soap_bar...`, `Hydraulic_press_crushing_clay_block...`, `Metal_cutter_slicing_kinetic_sand...`, ~10–15s cada).
- **`assets/fonts/`:** `Anton-Regular.ttf`, `Montserrat-ExtraBold.ttf`.
- **`assets/mascote.png`:** mascote oficial em `RGBA` com fundo transparente real.
- **`assets/music/` e `assets/sfx/`:** criadas e prontas para receber trilhas `.mp3` e efeitos reais (`whoosh`, `pop`, `impact`) — ainda vazias.

---

## 6. Variáveis de Ambiente e Segurança

Repositório é **público (portfólio)**. Nenhuma chave ou credencial real é versionada (`.env` e `credentials.json` estão no `.gitignore`; apenas `.env.example` vazio é versionado).

Variáveis usadas (configuradas nos **GitHub Actions Secrets** e/ou `.env` local):
- `IG_ACCESS_TOKEN`, `IG_USER_ID`
- `GEMINI_API_KEY`
- `TELEGRAM_TOKEN`, `ADMIN_CHAT_ID`, `TELEGRAM_CHAT_ID`
- `GOOGLE_CREDENTIALS`, `NOME_DA_PLANILHA`
- `AMAZON_TAG`
- `ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID`, `REELS_VOICE_ID`, `ELEVENLABS_SPEED`, `EDGE_TTS_VOICE`

---

## 7. Métricas Reais Atuais e Diagnóstico (29/12/2026)

Relatório coletado via `python ig_insights.py --limit 50 --markdown insights_report.md` (**todos os 50 posts medidos ainda rodaram com o código antigo**, antes das atualizações de `29/12/2026`):

| Métrica | 22/11/2026 | 29/12/2026 |
| :--- | :---: | :---: |
| **Seguidores** | 12 | 12 *(estagnado)* |
| **Total de posts** | 48 | 125 *(+77 posts em ~37 dias)* |
| **Reels (últimos 19)** | — | Média **1,8 views** (máx. 7) / **0,5 reach** / 0 likes / 0 saves / 0 shares |
| **Feed (últimos 31)** | — | Média **0,2 views** / **0,2 reach** / 0 likes / 0 saves / 0 shares |
| **Tempo médio assistido (Reels)** | — | **8,49s** *(sinal positivo!)* |

### Estado do Perfil (verificado em 29/12/2026)
- **Status da Conta no app:** **100% verde** (Recursos, Remoções, Qualificação de recomendação, Menores de 18 e Monetização sem nenhuma restrição — sem *shadowban*).
- **Bio:** atualizada para **2 linhas curtas**, aparecendo inteira sem cortar no `... mais`.
- **Pendências manuais no app:** campo **Nome** ainda é `bug das promos 🤖` (sugerido: `Bug das Promos | Ofertas Amazon`); ainda sem Destaques criados e sem posts fixados.

### Leitura dos Dados
1. Postar ~2–3 vezes por dia com cards promocionais frios e **0 engajamento** diluiu a entrega (Feed caiu para 0,2 view de média).
2. Reels performam muito acima do Feed estático (`1,8` vs `0,2` views).
3. Quando alguém para para ver o Reel, o tempo médio assistido de **`8,49s`** é saudável — o gargalo atual é **distribuição inicial + taxa de parada (0–2s) + conversão de visita em seguidor/salvamento**.

---

## 8. Mudanças Recentes Publicadas (`2026-12-29`)

1. **`2c8abed`** — `feat(reels,feed): upgrade visual engine, studio voice, clean feed cards and add ig insights cli`
   - Adicionados `ig_insights.py`, `.env.example`, fontes `Anton` e `Montserrat-ExtraBold`, novo `mascote.png` transparente, capa dedicada `cover_url`, `eleven_flash_v2_5` sem `%` na fala, card clean no Feed e filtros mais rígidos contra itens frios/descontos `>= 88%`.
2. **`485bdf7`** — `feat(reels): use single background video per reel, focus feed on reels and add 8 new bg clips`
   - `reels_engine.py`: 1 vídeo único por Reel (`SPEED_BG = 1.00` + boomerang suave se necessário).
   - `insta_manager.py`: `MAX_POSTS_FEED_DIA = 0` (Feed só Reels; Stories seguem automáticos).
   - `ig_insights.py`: corrigido multiplicador de alcance Reels vs Feed quando `avg_reach < 1.0`.
   - `assets/bg/`: adicionados `parkour_01.mp4`..`parkour_07.mp4` e `chantili_copo.mp4`.
3. **`a03ce68`** — `ci: remove native github schedule triggers in favor of external cron-job dispatch`
   - Removido `schedule:` de `main.yml` e `reels.yml`; agendamento agora exclusivo do `cron-job.org`.

---

## 9. Pontos Abertos para Pesquisar e Evoluir (Próximos Passos)

Tópicos recomendados para pesquisar antes das próximas mudanças no código:
1. **Aquecimento e destravamento de conta 0→1.000 seguidores:** quanto o uso 100% via API (sem interação humana no app) afeta a entrega de contas novas no Instagram? Qual rotina diária de engajamento ajuda?
2. **Rótulo "Perfil gerado por IA" / "Feito com IA":** impactos atuais na entrega de Reels orgânicos em páginas de ofertas.
3. **Formato de Reel para maior viralização:** comparar *Top 3 achados com gameplay/satisfatório* vs *1 produto muito desejado com unboxing/comparativo* vs *storytelling/humor de preço*.
4. **Áudio real:** adicionar trilha de fundo sutil em `assets/music/` e SFX reais em `assets/sfx/` (`whoosh`, `pop`, `impact`) para tirar o aspecto sintético do som.
5. **Conversão para o Telegram e CTA de engajamento:** quais CTAs geram mais **salvamentos, compartilhamentos e comentários** em 2026 sem violar políticas da Meta (e como equilibrar isso com levar tráfego para o Telegram).
6. **Frequência ideal:** validar nos próximos 14 dias se **1 Reel/dia + Stories** (sem foto no Feed) melhora alcance médio e seguidores — ou se vale testar **carrossel semanal** (ex.: "Top 5 achados da semana").
7. **Reavaliação da voz ElevenLabs:** conferir se a voz `Matheus` (`36rVQA1AOIPwpA3Hg1tC`) foi adicionada em *My Voices* ou se vale testar outra voz PT-BR / configurar `REELS_VOICE_ID` nos Secrets.

---

## 10. Estrutura de Arquivos do Repositório

```text
botdaspromos/
├── .github/workflows/
│   ├── main.yml                 # Caça + Telegram + Stories (workflow_dispatch + push)
│   ├── reels.yml                # Reels diário (workflow_dispatch + dry_run/force)
│   └── publicar_teste.yml       # Workflow auxiliar de teste de publicação
├── assets/
│   ├── bg/                      # 11 vídeos de fundo 1080x800 @ 30fps (sem áudio)
│   ├── fonts/                   # Anton-Regular.ttf e Montserrat-ExtraBold.ttf
│   ├── music/                   # Trilhas de fundo opcionais (.mp3)
│   ├── sfx/                     # Efeitos sonoros opcionais (whoosh/pop/impact)
│   └── mascote.png              # Mascote oficial RGBA com fundo transparente
├── .env.example                 # Template vazio de variáveis de ambiente
├── .gitignore                   # Bloqueia .env, credentials.json, mídia temp e reports
├── hunter_promos.py             # Agente 1: scraping, filtro Amazon e curadoria
├── bot_promos_sheets.py         # Agente 2: disparo no canal @OBugdasPromos
├── insta_manager.py             # Agente 3: Stories, cards clean/clássico e admin TG
├── reels_engine.py              # Motor autônomo de Reels diários + capa dedicada
├── ig_insights.py               # CLI local de métricas via Meta Graph API v22.0
├── publicar_teste_insta.py      # Script auxiliar de teste de publicação Meta
├── FotoIG.jpg                   # Template clássico do Instagram
├── README.md                    # Documentação pública de portfólio
└── AGENT.md                     # Este documento de contexto e regras
```
