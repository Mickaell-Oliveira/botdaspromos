"""
Reels Engine
============
Generates and publishes one vertical Reels per day (1080x1920) featuring the
most desirable deals of the day, using a high-retention format:

- Split screen: animated product scenes on top, looping background video below.
- Word-by-word captions synced with the narration (ElevenLabs timestamps,
  edge-tts fallback with estimated timings).
- Price count-down animation, "glitch" transitions and synthetic sound effects.

Environment flags:
    REELS_FORCE=1    Publish even if a Reels was already published today.
    REELS_DRY_RUN=1  Render the video locally without publishing.
"""
import os
import re
import json
import math
import time
import glob
import base64
import random
import shutil
import datetime
import subprocess
from io import BytesIO

import requests
import gspread
from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageChops

import insta_manager as im

# ==========================================
# 1. CONFIGURATION
# ==========================================
W, H = 1080, 1920
FPS = 30
SPLIT = 1080                 # Top panel height (animated scenes)
LAYER_H = 1420               # Rendered overlay height (top panel + caption zone)
CAPTION_Y = 1235             # Caption vertical center
TAIL_SECONDS = 0.45          # Extra hold time on the final scene

DIR_ASSETS = "assets"
DIR_TMP = "reels_tmp"
ARQUIVO_SAIDA = "reels_diario.mp4"

VOZ_EDGE = (os.getenv("EDGE_TTS_VOICE") or "pt-BR-AntonioNeural").strip()
ELEVEN_MODEL = "eleven_multilingual_v2"

MAX_CARACTERES_ROTEIRO = 360
JANELA_RECENTE_HORAS = 30
LINHAS_ANALISADAS = 150
DIAS_SEM_REPETIR = 7
NOTA_MINIMA_APELO = 7
MAX_ITENS = 3

T_INICIO_CONTAGEM = 0.45     # Product scene: price count-down start (s)
T_REVELACAO = 1.25           # Product scene: final price reveal (s)

FORCAR = os.getenv("REELS_FORCE", "0").strip() == "1"
DRY_RUN = os.getenv("REELS_DRY_RUN", "0").strip() == "1"

AMARELO = (255, 205, 0, 255)
BRANCO = (255, 255, 255, 255)
PRETO = (0, 0, 0, 255)
VERMELHO = (230, 30, 50, 255)
AZUL_ESCURO = (10, 24, 80)
AZUL_MARCA = (30, 70, 190)

TERMOS_ALTO_DESEJO = [
    "iphone", "apple", "airpods", "ipad", "macbook", "galaxy", "samsung", "xiaomi", "redmi", "poco",
    "jbl", "sony", "playstation", "ps5", "dualsense", "xbox", "nintendo", "switch", "echo", "alexa",
    "kindle", "fire tv", "smartwatch", "smart watch", "fone", "headset", "earbuds", "caixa de som",
    "soundbar", "smart tv", "monitor gamer", "notebook", "air fryer", "fritadeira", "robo aspirador",
    "robô aspirador", "aspirador robô", "nespresso", "dolce gusto", "cafeteira", "perfume", "lego",
    "nike", "adidas", "garmin", "gopro", "camera", "câmera", "drone", "projetor", "teclado mecânico",
    "teclado mecanico", "mouse gamer", "dyson", "secador", "chapinha", "barbeador", "mi band",
    "amazfit", "stanley", "tablet", "console", "gamer", "logitech", "philips walita", "wap", "electrolux"
]
TERMOS_BAIXO_APELO = [
    "mesa", "escrivaninha", "cadeira de escritorio", "cadeira de escritório", "estante", "prateleira",
    "gaveteiro", "organizador", "suporte", "armario", "armário", "rack", "tapete", "cortina",
    "furadeira", "parafusadeira", "chave de", "alicate", "ferramenta", "balde", "vassoura", "rodo",
    "lixeira", "varal", "cabide", "travesseiro", "lencol", "lençol", "toalha", "pote", "refil",
    "cartucho", "toner", "impressora", "colchao", "colchão", "fechadura", "mangueira", "jogo de cama"
]

# ==========================================
# 2. GENERAL HELPERS
# ==========================================
_cache_fontes = {}


def fonte(tamanho):
    """Display font (Anton when available, bold sans fallback)."""
    if tamanho in _cache_fontes:
        return _cache_fontes[tamanho]
    candidatos = [
        os.path.join(DIR_ASSETS, "fonts", "Anton-Regular.ttf"),
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "C:/Windows/Fonts/impact.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ]
    f = None
    for caminho in candidatos:
        if os.path.exists(caminho):
            f = ImageFont.truetype(caminho, tamanho)
            break
    if f is None:
        f = im.carregar_fonte(tamanho, True)
    _cache_fontes[tamanho] = f
    return f


def agora_brt():
    return datetime.datetime.utcnow() - datetime.timedelta(hours=3)


def executar(cmd):
    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if res.returncode != 0:
        erro = res.stderr.decode("utf-8", errors="replace")[-800:]
        raise RuntimeError(f"Command failed: {' '.join(cmd[:4])}...\n{erro}")


def duracao_midia(caminho):
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", caminho],
        capture_output=True, text=True
    )
    try:
        return float(res.stdout.strip())
    except ValueError:
        return 0.0


def ease_out(x):
    x = max(0.0, min(1.0, x))
    return 1 - (1 - x) ** 3


def ease_back(x):
    x = max(0.0, min(1.0, x))
    c1 = 1.70158
    c3 = c1 + 1
    return 1 + c3 * (x - 1) ** 3 + c1 * (x - 1) ** 2


def fmt_brl(valor):
    inteiro = int(valor)
    centavos = int(round((valor - inteiro) * 100))
    if centavos == 100:
        inteiro += 1
        centavos = 0
    return f"R$ {inteiro:,}".replace(",", ".") + f",{centavos:02d}"


def notificar_admin(texto):
    if im.TELEGRAM_TOKEN and im.ADMIN_CHAT_ID:
        try:
            requests.post(
                f"https://api.telegram.org/bot{im.TELEGRAM_TOKEN}/sendMessage",
                data={"chat_id": im.ADMIN_CHAT_ID, "text": texto[:4000]},
                timeout=10
            )
        except Exception:
            pass


def gemini_json(prompt):
    for modelo in im.MODELOS_GEMINI:
        if modelo in im.MODELOS_INDISPONIVEIS:
            continue
        for _ in range(2):
            try:
                resp = im.cliente_gemini.models.generate_content(
                    model=modelo,
                    contents=prompt,
                    config={"response_mime_type": "application/json"}
                )
                txt = resp.text.strip().replace("```json", "").replace("```", "").strip()
                return json.loads(txt)
            except Exception as e:
                print(f"   [WARN] Gemini ({modelo}): {str(e)[:150]}")
                time.sleep(3)
    return None


# ==========================================
# 3. IMAGE HELPERS
# ==========================================
_draw_dummy = ImageDraw.Draw(Image.new("RGBA", (1, 1)))


def compor(dst, src, x, y):
    """Alpha-composites src onto dst at (x, y), clipping anything out of bounds."""
    x, y = int(round(x)), int(round(y))
    sx0, sy0 = max(0, -x), max(0, -y)
    dx0, dy0 = max(0, x), max(0, y)
    larg = min(src.width - sx0, dst.width - dx0)
    alt = min(src.height - sy0, dst.height - dy0)
    if larg <= 0 or alt <= 0:
        return
    dst.alpha_composite(src.crop((sx0, sy0, sx0 + larg, sy0 + alt)), (dx0, dy0))


def compor_centro(dst, src, cx, cy, escala=1.0):
    if escala <= 0.01:
        return
    if abs(escala - 1.0) > 0.005:
        src = src.resize((max(1, int(src.width * escala)), max(1, int(src.height * escala))), Image.BILINEAR)
    compor(dst, src, cx - src.width / 2, cy - src.height / 2)


def render_texto(linhas, f, cor=BRANCO, stroke=8, espaco=8, max_w=None, cores=None):
    linhas = [l for l in linhas if l]
    if not linhas:
        return Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    caixas = [_draw_dummy.textbbox((0, 0), l, font=f, stroke_width=stroke) for l in linhas]
    larg = max(b[2] - b[0] for b in caixas)
    alt = sum(b[3] - b[1] for b in caixas) + espaco * (len(linhas) - 1)
    img = Image.new("RGBA", (larg + 4, alt + 4), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    y = 2
    for i, (linha, b) in enumerate(zip(linhas, caixas)):
        x = (larg - (b[2] - b[0])) / 2 + 2
        d.text((x - b[0], y - b[1]), linha, font=f, fill=cores[i] if cores else cor,
               stroke_width=stroke, stroke_fill=PRETO)
        y += (b[3] - b[1]) + espaco
    if max_w and img.width > max_w:
        r = max_w / img.width
        img = img.resize((max_w, max(1, int(img.height * r))), Image.LANCZOS)
    return img


def quebrar_linhas(texto, f, largura_max, max_linhas=2):
    palavras = texto.split()
    linhas, atual = [], ""
    for p in palavras:
        teste = f"{atual} {p}".strip()
        if _draw_dummy.textlength(teste, font=f) <= largura_max or not atual:
            atual = teste
        else:
            linhas.append(atual)
            atual = p
    if atual:
        linhas.append(atual)
    return linhas[:max_linhas]


def gradiente(larg, alt, cor_topo, cor_base):
    mascara = Image.linear_gradient("L").resize((larg, alt))
    topo = Image.new("RGBA", (larg, alt), cor_topo + (255,))
    base = Image.new("RGBA", (larg, alt), cor_base + (255,))
    return Image.composite(base, topo, mascara)


def padrao_grade(larg, alt, passo=80):
    img = Image.new("RGBA", (larg, alt), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for x in range(0, larg, passo):
        d.line([(x, 0), (x, alt)], fill=(255, 255, 255, 20), width=2)
    for y in range(0, alt, passo):
        d.line([(0, y), (larg, y)], fill=(255, 255, 255, 20), width=2)
    return img


def aplicar_glitch(img, semente, intensidade=18):
    rnd = random.Random(semente)
    r, g, b, a = img.split()
    dx = rnd.randint(intensidade // 2, intensidade)
    r = ImageChops.offset(r, dx, 0)
    b = ImageChops.offset(b, -dx, 0)
    saida = Image.merge("RGBA", (r, g, b, a))
    for _ in range(4):
        y0 = rnd.randint(0, img.height - 60)
        alt_faixa = rnd.randint(14, 60)
        faixa = saida.crop((0, y0, img.width, y0 + alt_faixa))
        saida.paste(faixa, (rnd.randint(-60, 60), y0))
    return saida


def baixar_imagem_produto(url):
    try:
        resp = requests.get(url, headers=im.HEADERS, timeout=12)
        if resp.status_code != 200:
            return None
        img = Image.open(BytesIO(resp.content)).convert("RGBA")
        if img.width < 150 or img.height < 150:
            return None
        if "media-amazon.com" not in url and "images-amazon.com" not in url:
            img = img.crop((0, int(img.height * 0.15), img.width, img.height))
        fundo = Image.new("RGBA", img.size, (255, 255, 255, 255))
        fundo.alpha_composite(img)
        return fundo.convert("RGB")
    except Exception as e:
        print(f"   [WARN] Failed to download product image: {e}")
        return None


def cartao_produto(img_prod, larg=720, alt=560, raio=36):
    margem = 40
    canvas = Image.new("RGBA", (larg + margem * 2, alt + margem * 2), (0, 0, 0, 0))
    sombra = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(sombra).rounded_rectangle(
        [(margem, margem + 14), (margem + larg, margem + alt + 14)], radius=raio, fill=(0, 0, 0, 150))
    canvas.alpha_composite(sombra.filter(ImageFilter.GaussianBlur(16)))
    ImageDraw.Draw(canvas).rounded_rectangle(
        [(margem, margem), (margem + larg, margem + alt)], radius=raio, fill=BRANCO)
    foto = img_prod.copy()
    foto.thumbnail((larg - 60, alt - 60), Image.LANCZOS)
    canvas.paste(foto, (margem + (larg - foto.width) // 2, margem + (alt - foto.height) // 2))
    return canvas


def miniatura(img_prod, lado=250):
    canvas = Image.new("RGBA", (lado, lado), (0, 0, 0, 0))
    ImageDraw.Draw(canvas).rounded_rectangle([(0, 0), (lado - 1, lado - 1)], radius=28, fill=BRANCO,
                                             outline=AMARELO, width=6)
    foto = img_prod.copy()
    foto.thumbnail((lado - 40, lado - 40), Image.LANCZOS)
    canvas.paste(foto, ((lado - foto.width) // 2, (lado - foto.height) // 2))
    return canvas


def selo_texto(texto, f, cor_fundo, cor_texto, pad_x=34, pad_y=16, raio=26):
    b = _draw_dummy.textbbox((0, 0), texto, font=f)
    larg, alt = b[2] - b[0] + pad_x * 2, b[3] - b[1] + pad_y * 2
    img = Image.new("RGBA", (larg, alt), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([(0, 0), (larg - 1, alt - 1)], radius=raio, fill=cor_fundo)
    d.text((pad_x - b[0], pad_y - b[1]), texto, font=f, fill=cor_texto)
    return img


def circulo_numero(numero, f, lado=150):
    img = Image.new("RGBA", (lado, lado), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([(0, 0), (lado - 1, lado - 1)], fill=AMARELO, outline=PRETO, width=6)
    texto = f"#{numero}"
    b = d.textbbox((0, 0), texto, font=f)
    d.text(((lado - (b[2] - b[0])) / 2 - b[0], (lado - (b[3] - b[1])) / 2 - b[1]), texto, font=f, fill=(15, 25, 70))
    return img


def icone_telegram(lado=230):
    img = Image.new("RGBA", (lado, lado), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([(0, 0), (lado - 1, lado - 1)], fill=(42, 171, 238, 255), outline=BRANCO, width=8)
    s = lado / 230.0
    aviao = [(52, 118), (176, 66), (150, 172), (118, 146), (98, 168), (100, 136), (152, 92), (90, 128)]
    d.polygon([(x * s, y * s) for x, y in aviao], fill=BRANCO)
    return img


def seta_cima(larg=130, alt=150):
    img = Image.new("RGBA", (larg, alt), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pontos = [(larg / 2, 4), (larg - 4, alt * 0.5), (larg * 0.68, alt * 0.5), (larg * 0.68, alt - 4),
              (larg * 0.32, alt - 4), (larg * 0.32, alt * 0.5), (4, alt * 0.5)]
    d.polygon(pontos, fill=AMARELO, outline=PRETO)
    d.line(pontos + [pontos[0]], fill=PRETO, width=6)
    return img


# ==========================================
# 4. REELS HISTORY (dedicated worksheet)
# ==========================================
def aba_reels():
    ss = im.planilha.spreadsheet
    try:
        return ss.worksheet("Reels")
    except gspread.exceptions.WorksheetNotFound:
        ws = ss.add_worksheet(title="Reels", rows=1000, cols=6)
        ws.append_row(["Data", "Timestamp", "Linhas", "Produtos", "Media_ID", "Voz"])
        return ws


def ler_historico(ws):
    hoje = agora_brt().strftime("%Y-%m-%d")
    limite = time.time() - DIAS_SEM_REPETIR * 86400
    postou_hoje = False
    linhas_usadas = set()
    for row in ws.get_all_values()[1:]:
        if not row:
            continue
        if row[0] == hoje:
            postou_hoje = True
        ts = int(row[1]) if len(row) > 1 and row[1].isdigit() else 0
        if ts >= limite and len(row) > 2:
            for n in row[2].split(","):
                if n.strip().isdigit():
                    linhas_usadas.add(int(n.strip()))
    return postou_hoje, linhas_usadas


# ==========================================
# 5. DEAL SELECTION (desirability first, discount second)
# ==========================================
def nota_heuristica(produto, preco):
    t = produto.lower()
    nota = 5
    if any(k in t for k in TERMOS_ALTO_DESEJO):
        nota += 3
    if any(k in t for k in TERMOS_BAIXO_APELO):
        nota -= 4
    if preco >= 300:
        nota += 1
    return max(0, min(10, nota))


def coletar_candidatos(linhas_usadas):
    registros = im.planilha.get_all_records(numericise_ignore=["all"])
    total = len(registros)
    agora = time.time()
    candidatos, vistos = [], set()

    for idx in range(total + 1, max(1, total + 1 - LINHAS_ANALISADAS), -1):
        linha = registros[idx - 2]
        if idx in linhas_usadas:
            continue
        produto = str(linha.get("Produto", "")).strip()
        url_img = str(linha.get("Imagem_URL", "")).strip()
        if not produto or not url_img.startswith("http") or "placehold.co" in url_img:
            continue
        chave = produto.lower()[:60]
        if chave in vistos:
            continue

        st_tg = str(linha.get("Status", "")).strip().lower()
        st_ig = str(linha.get("Status_Insta", "")).strip().lower()
        if st_tg.startswith("erro") or st_tg == "descartado" or st_ig.startswith("descartado"):
            continue

        valida, _, desconto, cupom = im.validar_oferta_para_publicacao(
            linha.get("Preco_Antigo", ""), linha.get("Preco_Novo", ""), linha.get("Cupom", "")
        )
        if not valida:
            continue
        preco_novo_f = im.preco_para_float(linha.get("Preco_Novo", ""))
        elegivel, _ = im.produto_elegivel_vitrine_insta(produto, preco_novo_f)
        if not elegivel:
            continue

        tss = [int(x) for x in re.findall(r"(\d{10})", st_ig)]
        ts = max(tss) if tss else 0
        vistos.add(chave)
        candidatos.append({
            "linha": idx,
            "produto": produto,
            "preco_antigo": im.formatar_preco(str(linha.get("Preco_Antigo", ""))),
            "preco_novo": im.formatar_preco(str(linha.get("Preco_Novo", ""))),
            "preco_novo_f": preco_novo_f,
            "desconto": desconto,
            "cupom": cupom,
            "url_img": url_img,
            "recente": bool(ts and (agora - ts) <= JANELA_RECENTE_HORAS * 3600),
            "ordem_recencia": len(candidatos),
            "nota": nota_heuristica(produto, preco_novo_f),
            "categoria": "",
            "nome_curto": " ".join(produto.split()[:4]),
        })
    return candidatos


def avaliar_apelo(candidatos):
    """Asks Gemini for a 0-10 'scroll-stopping' score; heuristic score stays as fallback."""
    if not candidatos:
        return
    lista = "\n".join(
        f"{i} | {c['produto']} | {c['preco_novo']} | {c['desconto']:.0f}% OFF" for i, c in enumerate(candidatos)
    )
    prompt = (
        "Você é curador de uma página de achados da Amazon no Instagram cujo objetivo é viralizar Reels.\n"
        "Dê uma nota de 0 a 10 para o 'fator uau' de cada produto: o quanto uma pessoa comum pararia de rolar "
        "o feed para ver esse produto em um Reels.\n"
        "Notas altas (8-10): eletrônicos e gadgets desejados (fones, smartwatches, celulares, consoles, caixas de som, "
        "Kindle, Echo, smart TVs), marcas fortes (Apple, Samsung, JBL, Sony, Xiaomi, Nintendo, LEGO, Nike, Stanley), "
        "eletroportáteis que todo mundo quer (air fryer, cafeteira de cápsula, robô aspirador), perfumes importados "
        "e itens curiosos ou virais.\n"
        "Notas baixas (0-4): móveis e itens de escritório comuns (mesa, cadeira, estante), utilidades domésticas "
        "genéricas, ferramentas, peças, organizadores e produtos sem marca ou sem apelo visual.\n"
        "Desconto alto NÃO compensa produto sem apelo.\n"
        "Para cada item, retorne também 'categoria' (uma palavra, ex: fone, console, cozinha, perfume) e "
        "'nome_curto' (2 a 4 palavras com marca e tipo, ex: 'Fone JBL Tune 520', sem códigos longos de modelo).\n\n"
        f"Itens (id | produto | preço | desconto):\n{lista}\n\n"
        'Retorne APENAS JSON no formato: {"itens": [{"id": 0, "nota": 8, "categoria": "fone", "nome_curto": "Fone JBL Tune 520"}]}'
    )
    dados = gemini_json(prompt)
    if not dados:
        print("   [WARN] Gemini unavailable: using heuristic desirability scores.")
        return
    for item in dados.get("itens", []):
        try:
            c = candidatos[int(item.get("id"))]
        except (TypeError, ValueError, IndexError):
            continue
        try:
            c["nota"] = float(item.get("nota", c["nota"]))
        except (TypeError, ValueError):
            pass
        c["categoria"] = str(item.get("categoria", "")).strip().lower()
        nome = str(item.get("nome_curto", "")).strip()
        if 3 <= len(nome) <= 40:
            c["nome_curto"] = nome


def escolher_itens(candidatos):
    total = max(1, len(candidatos))
    for c in candidatos:
        bonus_recencia = 10.0 if c["recente"] else 7.0 * (1 - c["ordem_recencia"] / total)
        c["score"] = (
            c["nota"] * 10
            + min(c["desconto"], 70) * 0.6
            + min(math.log10(max(c["preco_novo_f"], 1)), 3.5) * 4
            + bonus_recencia
        )

    escolhidos, categorias = [], set()
    for c in sorted(candidatos, key=lambda x: x["score"], reverse=True):
        if c["nota"] < NOTA_MINIMA_APELO:
            continue
        cat = c["categoria"] or c["nome_curto"].split()[0].lower()
        if cat in categorias:
            continue
        img = baixar_imagem_produto(c["url_img"])
        if img is None:
            continue
        c["img"] = img
        escolhidos.append(c)
        categorias.add(cat)
        print(f"   [INFO] Selected: {c['nome_curto']} | {c['preco_novo']} | nota {c['nota']:.0f} | score {c['score']:.0f}")
        if len(escolhidos) >= MAX_ITENS:
            break
    return escolhidos


# ==========================================
# 6. SCRIPT (Gemini)
# ==========================================
def roteiro_padrao(itens):
    falas = []
    for it in itens:
        fala = f"{it['nome_curto']} saindo por {{PRECO}}."
        if it["desconto"] >= 20:
            fala += f" Caiu {it['desconto']:.0f}%!"
        falas.append(fala)
    return {
        "texto_gancho": random.choice(["A AMAZON BUGOU", "PARA DE PAGAR CARO", "ERRO DE PREÇO?"]),
        "fala_gancho": random.choice([
            "A Amazon bugou de novo e ninguém percebeu.",
            "Para de pagar preço cheio, olha isso.",
            "Achei uns preços que parecem erro do sistema.",
        ]),
        "falas_itens": falas,
        "fala_cta": "Os links estão no nosso grupo do Telegram. Corre no link da bio!",
        "legenda_abertura": "A Amazon bugou hoje e a gente achou primeiro.",
        "hashtags": ["#achadinhos", "#amazonbrasil", "#promocao", "#ofertas", "#achadosdaamazon", "#descontos"],
    }


def gerar_roteiro(itens):
    n = len(itens)
    linhas_itens = []
    for k, it in enumerate(itens, 1):
        info = f"{k}. {it['nome_curto']} | de {it['preco_antigo'] or '-'} por {it['preco_novo']} | {it['desconto']:.0f}% OFF"
        if it["cupom"]:
            info += f" | cupom {it['cupom']}"
        linhas_itens.append(info)

    prompt = (
        "Você é a voz do 'Bug das Promos', um robô hacker do bem que caça bugs de preço na Amazon. "
        "Tom: rápido, debochado, clima de fofoca e urgência, linguagem falada brasileira.\n"
        f"Escreva o roteiro de um Reels viral de cerca de 20 segundos com {n} achados de hoje:\n"
        + "\n".join(linhas_itens) + "\n\n"
        "Regras:\n"
        "- fala_gancho: até 9 palavras, quebra de expectativa que faz a pessoa parar de rolar "
        "(ex: 'A Amazon bugou e ninguém percebeu', 'Para tudo e olha esses preços').\n"
        "- texto_gancho: versão do gancho para a tela, até 4 palavras.\n"
        f"- falas_itens: lista com exatamente {n} frases, uma por item e na mesma ordem, cada uma com até 14 palavras, "
        "citando o nome curto e contendo o marcador {PRECO} exatamente uma vez no lugar do preço "
        "(não escreva valores em reais). Pode citar a porcentagem de desconto.\n"
        "- fala_cta: até 12 palavras mandando entrar no grupo do Telegram pelo link da bio, com urgência.\n"
        "- Proibido: emojis nas falas, 'comenta EU QUERO', 'link no direct', prometer que o preço vai durar.\n"
        "- legenda_abertura: 1 ou 2 linhas chamativas para a legenda do Instagram (pode ter até 2 emojis).\n"
        "- hashtags: lista com 6 hashtags em português relevantes para achados e promoções.\n"
        "Retorne APENAS JSON com as chaves: texto_gancho, fala_gancho, falas_itens, fala_cta, legenda_abertura, hashtags."
    )
    dados = gemini_json(prompt)
    base = roteiro_padrao(itens)
    if not isinstance(dados, dict):
        return base

    roteiro = dict(base)
    for chave in ("texto_gancho", "fala_gancho", "fala_cta", "legenda_abertura"):
        valor = str(dados.get(chave, "") or "").strip()
        if valor:
            roteiro[chave] = valor
    falas = dados.get("falas_itens")
    if isinstance(falas, list) and len(falas) == n:
        roteiro["falas_itens"] = [str(f).strip() or base["falas_itens"][i] for i, f in enumerate(falas)]
    if isinstance(dados.get("hashtags"), list) and dados["hashtags"]:
        roteiro["hashtags"] = dados["hashtags"]

    tamanho = len(roteiro["fala_gancho"]) + len(roteiro["fala_cta"]) + sum(len(f) for f in roteiro["falas_itens"])
    if tamanho > MAX_CARACTERES_ROTEIRO:
        print(f"   [WARN] Script too long ({tamanho} chars): using template item lines.")
        roteiro["falas_itens"] = base["falas_itens"]
    return roteiro


def falas_finais(roteiro, itens):
    """Replaces the {PRECO} marker with the spoken price (e.g. '219 reais e 90 centavos')."""
    falas = [roteiro["fala_gancho"]]
    for fala, it in zip(roteiro["falas_itens"], itens):
        preco_falado = im.preco_para_fala(it["preco_novo"])
        if "{PRECO}" in fala:
            fala = fala.replace("{PRECO}", preco_falado, 1).replace("{PRECO}", "")
        else:
            fala = f"{fala.rstrip('.!')} por {preco_falado}!"
        falas.append(re.sub(r"\s+", " ", fala).strip())
    falas.append(roteiro["fala_cta"])
    return [re.sub(r"[\"*_#]", "", f) for f in falas]


def montar_legenda(roteiro, itens, voz):
    linhas = [roteiro["legenda_abertura"], ""]
    for k, it in enumerate(itens, 1):
        if it["preco_antigo"]:
            linha = f"{k}. {it['nome_curto']}: de {it['preco_antigo']} por {it['preco_novo']}"
        else:
            linha = f"{k}. {it['nome_curto']}: {it['preco_novo']}"
        if it["desconto"] >= 1:
            linha += f" ({it['desconto']:.0f}% OFF)"
        if it["cupom"]:
            linha += f" | cupom {it['cupom']}"
        linhas.append(linha)
    hashtags = []
    for tag in roteiro.get("hashtags", [])[:8]:
        tag = re.sub(r"[^\wÀ-ÿ]", "", str(tag))
        if tag:
            hashtags.append(f"#{tag}")
    linhas += [
        "",
        "Os links de todos os achados estão no nosso grupo do Telegram. Toque no link da bio e entre!",
        "Preços e estoque podem mudar a qualquer momento.",
        "",
        " ".join(hashtags),
    ]
    if voz == "elevenlabs":
        linhas += ["", "Voz gerada com ElevenLabs."]
    return "\n".join(linhas)[:2150]


# ==========================================
# 7. VOICE (ElevenLabs with timestamps, edge-tts fallback)
# ==========================================
def palavras_por_alinhamento(caracteres, inicios, fins):
    palavras, atual, t0, t1 = [], "", None, None
    for ch, a, b in zip(caracteres, inicios, fins):
        if ch.isspace():
            if atual:
                palavras.append((t0, t1, atual))
            atual, t0 = "", None
        else:
            if t0 is None:
                t0 = a
            atual += ch
            t1 = b
    if atual:
        palavras.append((t0, t1, atual))
    return palavras


def tts_elevenlabs(texto, destino_mp3):
    if not im.ELEVENLABS_API_KEY:
        return None
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{im.ELEVENLABS_VOICE_ID}/with-timestamps"
    payload = {
        "text": texto,
        "model_id": ELEVEN_MODEL,
        "voice_settings": {"stability": 0.45, "similarity_boost": 0.85, "style": 0.45,
                           "use_speaker_boost": True, "speed": 1.08},
    }
    headers = {"xi-api-key": im.ELEVENLABS_API_KEY, "Content-Type": "application/json"}
    resp = requests.post(url, json=payload, headers=headers, timeout=60)
    if resp.status_code != 200:
        print(f"   [WARN] ElevenLabs ({resp.status_code}): {resp.text[:160]}")
        return None
    dados = resp.json()
    with open(destino_mp3, "wb") as f:
        f.write(base64.b64decode(dados["audio_base64"]))
    alinhamento = dados.get("alignment") or dados.get("normalized_alignment") or {}
    return palavras_por_alinhamento(
        alinhamento.get("characters", []),
        alinhamento.get("character_start_times_seconds", []),
        alinhamento.get("character_end_times_seconds", []),
    )


def tts_edge(texto, destino_mp3):
    subprocess.run(
        ["edge-tts", "--voice", VOZ_EDGE, "--rate=+10%", "--text", texto, "--write-media", destino_mp3],
        check=True, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )


def estimar_palavras(texto, duracao):
    palavras = texto.split()
    if not palavras:
        return []
    pesos = [len(p) + 2 for p in palavras]
    total = float(sum(pesos))
    util = max(0.3, duracao - 0.1)
    t = 0.05
    saida = []
    for p, w in zip(palavras, pesos):
        d = util * w / total
        saida.append((t, t + d, p))
        t += d
    return saida


def gerar_vozes(falas):
    """Returns ([(wav_path, duration, words)], voice_name). Keeps a single voice across all segments."""
    for motor in ("elevenlabs", "edge"):
        if motor == "elevenlabs" and not im.ELEVENLABS_API_KEY:
            continue
        try:
            segmentos = []
            for i, fala in enumerate(falas):
                mp3 = os.path.join(DIR_TMP, f"voz_{i}.mp3")
                wav = os.path.join(DIR_TMP, f"voz_{i}.wav")
                if motor == "elevenlabs":
                    palavras = tts_elevenlabs(fala, mp3)
                    if palavras is None:
                        raise RuntimeError("ElevenLabs unavailable")
                else:
                    tts_edge(fala, mp3)
                    palavras = None
                executar(["ffmpeg", "-y", "-i", mp3, "-af", "apad=pad_dur=0.18", "-ar", "44100", "-ac", "2", wav])
                duracao = duracao_midia(wav)
                if duracao <= 0.2:
                    raise RuntimeError(f"Empty audio for segment {i}")
                if not palavras:
                    palavras = estimar_palavras(fala, duracao - 0.18)
                segmentos.append((wav, duracao, palavras))
            print(f"   [INFO] Narration generated with {motor} ({len(falas)} segments).")
            return segmentos, motor
        except Exception as e:
            print(f"   [WARN] TTS engine {motor} failed: {e}")
    raise RuntimeError("No TTS engine available")


def concatenar_vozes(segmentos, destino):
    lista = os.path.join(DIR_TMP, "vozes.txt")
    with open(lista, "w", encoding="utf-8") as f:
        for wav, _, _ in segmentos:
            f.write(f"file '{os.path.abspath(wav).replace(os.sep, '/')}'\n")
    executar(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lista, "-c:a", "pcm_s16le", destino])


# ==========================================
# 8. AUDIO MIX (voice + optional music + sound effects)
# ==========================================
def garantir_efeitos():
    efeitos = {}
    receitas = {
        "whoosh": ("anoisesrc=d=0.45:c=pink:a=0.6",
                   "highpass=f=500,lowpass=f=6000,afade=t=in:d=0.2,afade=t=out:st=0.22:d=0.22"),
        "ding": ("sine=f=1568:d=0.4", "volume=0.6,afade=t=out:st=0.05:d=0.35"),
        "glitch": ("anoisesrc=d=0.2:c=white:a=0.35", "tremolo=f=35:d=1,afade=t=out:st=0.12:d=0.08"),
    }
    for nome, (fonte_lavfi, filtro) in receitas.items():
        personalizados = glob.glob(os.path.join(DIR_ASSETS, "sfx", f"{nome}.*"))
        if personalizados:
            efeitos[nome] = personalizados[0]
            continue
        destino = os.path.join(DIR_TMP, f"sfx_{nome}.wav")
        executar(["ffmpeg", "-y", "-f", "lavfi", "-i", fonte_lavfi, "-af", filtro, "-ar", "44100", "-ac", "2", destino])
        efeitos[nome] = destino
    return efeitos


def mixar_audio(voz_wav, eventos, duracao_total, destino):
    efeitos = garantir_efeitos()
    entradas = ["-i", voz_wav]
    filtros = [f"[0:a]apad=whole_dur={duracao_total:.3f}[voz]"]
    rotulos = ["[voz]"]
    proximo = 1

    musicas = sorted(glob.glob(os.path.join(DIR_ASSETS, "music", "*.mp3")))
    if musicas:
        musica = musicas[agora_brt().toordinal() % len(musicas)]
        entradas += ["-stream_loop", "-1", "-i", musica]
        filtros.append(f"[{proximo}:a]volume=0.10,atrim=0:{duracao_total:.3f},afade=t=out:st={max(0, duracao_total - 1):.3f}:d=1[mus]")
        rotulos.append("[mus]")
        proximo += 1

    volumes = {"whoosh": 0.45, "ding": 0.35, "glitch": 0.30}
    for n, (instante, tipo) in enumerate(eventos):
        ms = max(0, int(instante * 1000))
        entradas += ["-i", efeitos[tipo]]
        filtros.append(f"[{proximo}:a]adelay={ms}|{ms},volume={volumes[tipo]}[e{n}]")
        rotulos.append(f"[e{n}]")
        proximo += 1

    filtros.append(f"{''.join(rotulos)}amix=inputs={len(rotulos)}:duration=first:normalize=0,alimiter=limit=0.95[a]")
    executar(["ffmpeg", "-y"] + entradas + [
        "-filter_complex", ";".join(filtros), "-map", "[a]",
        "-t", f"{duracao_total:.3f}", "-c:a", "aac", "-b:a", "192k", destino
    ])


# ==========================================
# 9. FRAME RENDERER
# ==========================================
class Renderizador:
    def __init__(self, itens, linha_tempo, texto_gancho, duracao_total):
        self.itens = itens
        self.segs = linha_tempo
        self.total = duracao_total
        self.n = len(itens)

        self.f_gancho = fonte(150)
        self.f_sub = fonte(64)
        self.f_nome = fonte(72)
        self.f_antigo = fonte(62)
        self.f_novo = fonte(150)
        self.f_badge = fonte(70)
        self.f_rank = fonte(62)
        self.f_pequena = fonte(44)
        self.f_legenda = fonte(96)
        self.f_cta1 = fonte(86)
        self.f_cta2 = fonte(110)

        self.fundo_topo = gradiente(W, SPLIT, AZUL_ESCURO, AZUL_MARCA)
        self.grade = padrao_grade(W, SPLIT + 80)

        linhas_gancho = quebrar_linhas(texto_gancho.upper(), self.f_gancho, 960, 3)
        self.img_gancho = render_texto(linhas_gancho, self.f_gancho, BRANCO, stroke=10, max_w=1000)
        self.img_sub_gancho = render_texto([f"{self.n} ACHADOS DE HOJE"], self.f_sub, AMARELO, stroke=7)
        self.img_marca = selo_texto("BUG DAS PROMOS", self.f_pequena, BRANCO, AZUL_MARCA + (255,))

        self.cartoes = [cartao_produto(it["img"]) for it in itens]
        self.miniaturas = [miniatura(it["img"]) for it in itens]
        self.ranks = [circulo_numero(k + 1, self.f_rank) for k in range(self.n)]
        self.contadores = [render_texto([f"ACHADO {k + 1} DE {self.n}"], self.f_pequena, BRANCO, stroke=5)
                           for k in range(self.n)]
        self.nomes = [render_texto(quebrar_linhas(it["nome_curto"].upper(), self.f_nome, 960, 2),
                                   self.f_nome, BRANCO, stroke=7, max_w=1000) for it in itens]
        self.antigos = [render_texto([f"DE {it['preco_antigo']}"], self.f_antigo, (215, 220, 240, 255), stroke=6)
                        if it["preco_antigo"] else None for it in itens]
        self.badges = []
        for it in itens:
            texto = f"-{it['desconto']:.0f}%" if it["desconto"] >= 1 else "CUPOM"
            self.badges.append(selo_texto(texto, self.f_badge, VERMELHO, BRANCO).rotate(-10, expand=True, resample=Image.BICUBIC))
        self.valores = [(im.preco_para_float(it["preco_antigo"]), it["preco_novo_f"]) for it in itens]

        self.img_cta1 = render_texto(["OS LINKS ESTÃO NO"], self.f_cta1, BRANCO, stroke=8, max_w=1000)
        self.img_cta2 = render_texto(["GRUPO DO TELEGRAM"], self.f_cta2, AMARELO, stroke=9, max_w=1000)
        self.img_cta3 = render_texto(["TOQUE NO LINK DA BIO"], self.f_sub, BRANCO, stroke=7, max_w=1000)
        self.img_telegram = icone_telegram()
        self.img_seta = seta_cima()

        self.mascote = None
        caminho_mascote = os.path.join(DIR_ASSETS, "mascote.png")
        if os.path.exists(caminho_mascote):
            m = Image.open(caminho_mascote).convert("RGBA")
            m.thumbnail((300, 300), Image.LANCZOS)
            self.mascote = m

        self.blocos_legenda = self._montar_blocos_legenda()
        self._cache_legenda = {}

    # ---------- captions ----------
    def _montar_blocos_legenda(self):
        blocos = []
        for seg in self.segs:
            atual = []
            for (t0, t1, palavra) in seg["palavras"]:
                exibicao = re.sub(r"[^\w$%À-ÿ\-]", "", palavra).upper()
                if not exibicao:
                    continue
                atual.append((seg["inicio"] + t0, exibicao))
                caracteres = sum(len(p) for _, p in atual)
                if len(atual) >= 3 or caracteres >= 14 or re.search(r"[.,!?;:]$", palavra):
                    blocos.append(atual)
                    atual = []
            if atual:
                blocos.append(atual)
        saida = []
        for i, bloco in enumerate(blocos):
            fim = blocos[i + 1][0][0] if i + 1 < len(blocos) else self.total + 1
            saida.append({"inicio": bloco[0][0], "fim": fim, "palavras": bloco})
        return saida

    def _imagem_legenda(self, indice_bloco, indice_palavra):
        chave = (indice_bloco, indice_palavra)
        if chave in self._cache_legenda:
            return self._cache_legenda[chave]
        palavras = [p for _, p in self.blocos_legenda[indice_bloco]["palavras"]]
        f, stroke = self.f_legenda, 11
        caixas = [_draw_dummy.textbbox((0, 0), p, font=f, stroke_width=stroke) for p in palavras]
        espaco = int(f.size * 0.28)
        larg = sum(b[2] - b[0] for b in caixas) + espaco * (len(palavras) - 1)
        topo = min(b[1] for b in caixas)
        base = max(b[3] for b in caixas)
        img = Image.new("RGBA", (larg + 6, base - topo + 6), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        x = 3
        for i, (p, b) in enumerate(zip(palavras, caixas)):
            d.text((x - b[0], 3 - topo), p, font=f, fill=AMARELO if i == indice_palavra else BRANCO,
                   stroke_width=stroke, stroke_fill=PRETO)
            x += (b[2] - b[0]) + espaco
        if img.width > 1000:
            r = 1000 / img.width
            img = img.resize((1000, max(1, int(img.height * r))), Image.LANCZOS)
        self._cache_legenda[chave] = img
        return img

    def _desenhar_legenda(self, camada, t):
        for i, bloco in enumerate(self.blocos_legenda):
            if bloco["inicio"] <= t < bloco["fim"]:
                atual = 0
                for j, (t0, _) in enumerate(bloco["palavras"]):
                    if t0 <= t:
                        atual = j
                img = self._imagem_legenda(i, atual)
                escala = 1.18 - 0.18 * ease_out((t - bloco["inicio"]) / 0.1)
                compor_centro(camada, img, W / 2, CAPTION_Y, escala)
                return

    # ---------- scenes ----------
    def _cena_gancho(self, topo, u, t):
        compor_centro(topo, self.img_marca, W / 2, 95)
        escala = 1.6 - 0.6 * ease_out(u / 0.22)
        dx = dy = 0
        if u < 0.35:
            rnd = random.Random(int(t * FPS))
            dx, dy = rnd.randint(-14, 14), rnd.randint(-14, 14)
        compor_centro(topo, self.img_gancho, W / 2 + dx, 400 + dy, escala)
        if u > 0.3:
            compor_centro(topo, self.img_sub_gancho, W / 2, 640, ease_back((u - 0.3) / 0.25))
        centros = [200, 540, 880] if self.n == 3 else [340, 740]
        for k, mini in enumerate(self.miniaturas[:len(centros)]):
            inicio = 0.45 + 0.14 * k
            if u > inicio:
                compor_centro(topo, mini, centros[k], 870, ease_back((u - inicio) / 0.25))
        return u < 0.18

    def _cena_produto(self, topo, u, dur, k):
        direcao = 1 if k % 2 == 0 else -1
        deslocamento = (1 - ease_out(u / 0.3)) * W * direcao
        zoom = 1.0 + 0.05 * min(1.0, u / max(dur, 0.1))
        compor_centro(topo, self.cartoes[k], W / 2 + deslocamento, 370, zoom)

        compor_centro(topo, self.ranks[k], 105, 105, ease_back(u / 0.25))
        compor(topo, self.contadores[k], 195, 80)

        subida = (1 - ease_out(u / 0.35)) * 60
        compor_centro(topo, self.nomes[k], W / 2, 735 + subida)

        antigo_f, novo_f = self.valores[k]
        if self.antigos[k] is not None and u > 0.25:
            img_ant = self.antigos[k]
            cx, cy = W / 2, 838
            compor_centro(topo, img_ant, cx, cy)
            progresso = ease_out((u - 0.35) / 0.25)
            if progresso > 0:
                x0 = cx - img_ant.width / 2 - 8
                x1 = x0 + (img_ant.width + 16) * progresso
                ImageDraw.Draw(topo).line([(x0, cy + 2), (x1, cy + 2)], fill=VERMELHO, width=8)

        if u >= T_INICIO_CONTAGEM:
            if antigo_f > novo_f > 0:
                p = ease_out((u - T_INICIO_CONTAGEM) / (T_REVELACAO - T_INICIO_CONTAGEM))
                valor = antigo_f - (antigo_f - novo_f) * p
            else:
                valor = novo_f
            img_novo = render_texto([fmt_brl(valor)], self.f_novo, AMARELO, stroke=10, max_w=1000)
            escala = 1.0
            if u >= T_REVELACAO:
                escala = 1.0 + 0.16 * (1 - ease_out((u - T_REVELACAO) / 0.3))
            compor_centro(topo, img_novo, W / 2, 965, escala)

        if u >= T_REVELACAO:
            compor_centro(topo, self.badges[k], 875, 150, ease_back((u - T_REVELACAO) / 0.25))

        return T_REVELACAO <= u < T_REVELACAO + 0.15

    def _cena_cta(self, topo, u, t):
        compor_centro(topo, self.img_cta1, W / 2, 190, ease_back(u / 0.25))
        if u > 0.15:
            compor_centro(topo, self.img_cta2, W / 2, 320, ease_back((u - 0.15) / 0.25))
        pulso = 1.0 + 0.06 * math.sin(u * 7)
        compor_centro(topo, self.img_telegram, W / 2, 560, pulso if u > 0.3 else ease_back(u / 0.3))
        salto = 18 * math.sin(u * 9)
        compor_centro(topo, self.img_seta, W / 2, 780 + salto)
        compor_centro(topo, self.img_cta3, W / 2, 900)
        if self.mascote is not None:
            entrada = (1 - ease_out(u / 0.4)) * 400
            compor(topo, self.mascote, W - self.mascote.width - 10 + entrada, SPLIT - self.mascote.height - 20)
        return u < 0.12

    # ---------- frame ----------
    def _segmento(self, t):
        for i, seg in enumerate(self.segs):
            if t < seg["fim"]:
                return i, seg
        return len(self.segs) - 1, self.segs[-1]

    def quadro(self, t):
        camada = Image.new("RGBA", (W, LAYER_H), (0, 0, 0, 0))
        topo = self.fundo_topo.copy()
        deslocamento = int(t * 45) % 80
        compor(topo, self.grade.crop((0, 80 - deslocamento, W, 80 - deslocamento + SPLIT)), 0, 0)

        i, seg = self._segmento(t)
        u = t - seg["inicio"]
        dur = seg["fim"] - seg["inicio"]
        if seg["tipo"] == "gancho":
            glitch = self._cena_gancho(topo, u, t)
        elif seg["tipo"] == "produto":
            glitch = self._cena_produto(topo, u, dur, seg["indice"])
        else:
            glitch = self._cena_cta(topo, u, t)

        if glitch:
            topo = aplicar_glitch(topo, int(t * FPS))
        if i > 0 and u < 0.12:
            flash = Image.new("RGBA", topo.size, (255, 255, 255, int(170 * (1 - u / 0.12))))
            topo.alpha_composite(flash)

        camada.paste(topo, (0, 0))
        d = ImageDraw.Draw(camada)
        d.rectangle([(0, SPLIT - 8), (W, SPLIT)], fill=AMARELO)
        d.rectangle([(0, 0), (int(W * min(1.0, t / self.total)), 10)], fill=AMARELO)
        self._desenhar_legenda(camada, t)
        return camada


# ==========================================
# 10. VIDEO ASSEMBLY
# ==========================================
def escolher_fundo(duracao):
    videos = sorted(glob.glob(os.path.join(DIR_ASSETS, "bg", "*.mp4")))
    if not videos:
        return None, 0.0, False
    video = videos[agora_brt().toordinal() % len(videos)]
    dur_bg = duracao_midia(video)
    if dur_bg > duracao + 1:
        return video, random.uniform(0, dur_bg - duracao - 0.5), False
    return video, 0.0, True


def renderizar_video(renderizador, audio, duracao, saida):
    total_quadros = int(math.ceil(duracao * FPS))
    dur_video = total_quadros / FPS
    alt_fundo = H - SPLIT

    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W}x{LAYER_H}", "-r", str(FPS), "-i", "-"]
    video_fundo, inicio, repetir = escolher_fundo(duracao)
    if video_fundo:
        if repetir:
            cmd += ["-stream_loop", "-1"]
        cmd += ["-ss", f"{inicio:.2f}", "-i", video_fundo]
        print(f"   [INFO] Background video: {video_fundo} (start {inicio:.1f}s)")
    else:
        cmd += ["-f", "lavfi", "-i", f"color=c=0x10235f:s={W}x{alt_fundo}:r={FPS}"]
        print("   [WARN] No background video in assets/bg: using solid background.")
    cmd += ["-i", audio]

    filtro = (
        f"color=c=black:s={W}x{H}:r={FPS}[base];"
        f"[1:v]scale={W}:{alt_fundo}:force_original_aspect_ratio=increase,crop={W}:{alt_fundo},setsar=1,fps={FPS}[bg];"
        f"[base][bg]overlay=0:{SPLIT}[b1];"
        f"[b1][0:v]overlay=0:0:format=auto,format=yuv420p[v]"
    )
    cmd += ["-filter_complex", filtro, "-map", "[v]", "-map", "2:a",
            "-t", f"{dur_video:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-profile:v", "high", "-r", str(FPS), "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart", saida]

    log_path = os.path.join(DIR_TMP, "ffmpeg_video.log")
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=log)
        inicio_render = time.time()
        try:
            for q in range(total_quadros):
                proc.stdin.write(renderizador.quadro(q / FPS).tobytes())
        except BrokenPipeError:
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass
        proc.wait()
    if proc.returncode != 0:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            raise RuntimeError(f"FFmpeg video render failed:\n{f.read()[-1200:]}")
    print(f"   [INFO] Rendered {total_quadros} frames in {time.time() - inicio_render:.0f}s -> {saida}")


def montar_linha_tempo(segmentos, n_itens):
    linha_tempo, t = [], 0.0
    for i, (_, duracao, palavras) in enumerate(segmentos):
        if i == 0:
            tipo, indice = "gancho", None
        elif i <= n_itens:
            tipo, indice = "produto", i - 1
        else:
            tipo, indice = "cta", None
        linha_tempo.append({"tipo": tipo, "indice": indice, "inicio": t, "fim": t + duracao, "palavras": palavras})
        t += duracao
    linha_tempo[-1]["fim"] += TAIL_SECONDS
    return linha_tempo, t + TAIL_SECONDS


def eventos_sonoros(linha_tempo):
    eventos = [(0.0, "glitch")]
    for seg in linha_tempo:
        eventos.append((max(0.0, seg["inicio"] - 0.12), "whoosh"))
        if seg["tipo"] == "produto":
            eventos.append((seg["inicio"] + T_REVELACAO, "ding"))
            eventos.append((seg["inicio"] + T_REVELACAO, "glitch"))
    return eventos


# ==========================================
# 11. INSTAGRAM PUBLISHING
# ==========================================
def publicar_reels(caminho, legenda):
    if not im.IG_ACCESS_TOKEN:
        return False, "IG_ACCESS_TOKEN not configured"
    ig_id = im.descobrir_ig_user_id(im.IG_ACCESS_TOKEN)
    if not ig_id:
        return False, "IG_USER_ID could not be resolved"
    media_url = im.upload_midia_publica_temporaria(caminho)
    if not media_url:
        return False, "Failed to host the video at a public URL"

    hosts = ["https://graph.facebook.com/v21.0", "https://graph.instagram.com/v21.0"]
    if im.IG_ACCESS_TOKEN.startswith("IG"):
        hosts.reverse()
    payload = {
        "media_type": "REELS",
        "video_url": media_url,
        "caption": legenda,
        "share_to_feed": "true",
        "thumb_offset": "700",
        "access_token": im.IG_ACCESS_TOKEN,
    }
    creation_id, base_api, erros = None, "", []
    for host in hosts:
        try:
            resp = requests.post(f"{host}/{ig_id}/media", data=payload, timeout=60).json()
        except Exception as e:
            erros.append(f"{host}: {e}")
            continue
        if isinstance(resp, dict) and resp.get("id"):
            creation_id, base_api = resp["id"], host
            break
        erros.append(f"{host}: {resp.get('error', {}).get('message', resp) if isinstance(resp, dict) else resp}")
    if not creation_id:
        return False, "Container creation failed: " + " | ".join(erros)

    print(f"   [INFO] Reels container created ({creation_id}). Waiting for Meta processing...")
    for _ in range(60):
        time.sleep(5)
        try:
            status = requests.get(f"{base_api}/{creation_id}",
                                  params={"fields": "status_code,status", "access_token": im.IG_ACCESS_TOKEN},
                                  timeout=20).json()
        except Exception:
            continue
        codigo = status.get("status_code", "")
        if codigo == "FINISHED":
            break
        if codigo == "ERROR":
            return False, f"Meta rejected the video: {status}"
    else:
        return False, "Meta processing timeout"

    pub = requests.post(f"{base_api}/{ig_id}/media_publish",
                        data={"creation_id": creation_id, "access_token": im.IG_ACCESS_TOKEN}, timeout=60).json()
    if pub.get("id"):
        return True, pub["id"]
    return False, pub.get("error", {}).get("message", str(pub))


# ==========================================
# 12. MAIN FLOW
# ==========================================
def executar_reels_diario():
    print("[INFO] Daily Reels engine started.")
    ws = aba_reels()
    postou_hoje, linhas_usadas = ler_historico(ws)
    if postou_hoje and not FORCAR and not DRY_RUN:
        print("[INFO] A Reels was already published today. Use REELS_FORCE=1 to publish again.")
        return

    candidatos = coletar_candidatos(linhas_usadas)
    print(f"[INFO] {len(candidatos)} eligible deals found.")
    candidatos.sort(key=lambda c: (c["nota"], c["desconto"]), reverse=True)
    candidatos = candidatos[:30]
    avaliar_apelo(candidatos)
    itens = escolher_itens(candidatos)
    if len(itens) < 2:
        msg = f"[WARN] Only {len(itens)} high-appeal deals available today. Reels skipped."
        print(msg)
        notificar_admin("Reels diário não publicado: não há pelo menos 2 ofertas com apelo suficiente hoje.")
        return

    shutil.rmtree(DIR_TMP, ignore_errors=True)
    os.makedirs(DIR_TMP, exist_ok=True)

    roteiro = gerar_roteiro(itens)
    falas = falas_finais(roteiro, itens)
    for f in falas:
        print(f"   [SCRIPT] {f}")

    segmentos, voz = gerar_vozes(falas)
    voz_wav = os.path.join(DIR_TMP, "voz.wav")
    concatenar_vozes(segmentos, voz_wav)
    linha_tempo, duracao = montar_linha_tempo(segmentos, len(itens))

    audio_final = os.path.join(DIR_TMP, "audio_final.m4a")
    mixar_audio(voz_wav, eventos_sonoros(linha_tempo), duracao, audio_final)

    renderizador = Renderizador(itens, linha_tempo, roteiro["texto_gancho"], duracao)
    renderizar_video(renderizador, audio_final, duracao, ARQUIVO_SAIDA)
    legenda = montar_legenda(roteiro, itens, voz)

    if DRY_RUN:
        print(f"[SUCCESS] Dry run finished: {ARQUIVO_SAIDA} ({duracao:.1f}s)\n\n{legenda}")
        return

    ok, detalhe = publicar_reels(ARQUIVO_SAIDA, legenda)
    nomes = " | ".join(f"{it['nome_curto']} ({it['preco_novo']})" for it in itens)
    if ok:
        agora = agora_brt()
        ws.append_row([agora.strftime("%Y-%m-%d"), str(int(time.time())),
                       ",".join(str(it["linha"]) for it in itens), nomes, str(detalhe), voz])
        print(f"[SUCCESS] Reels published (ID: {detalhe}).")
        notificar_admin(f"Reels diário publicado no Instagram!\n\n{nomes}\nDuração: {duracao:.0f}s | Voz: {voz}\nID: {detalhe}")
    else:
        print(f"[ERROR] Reels publishing failed: {detalhe}")
        notificar_admin(f"Falha ao publicar o Reels diário:\n{detalhe}")


if __name__ == "__main__":
    executar_reels_diario()
