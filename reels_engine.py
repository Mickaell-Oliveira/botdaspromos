"""
Reels Engine
============
Generates and publishes one vertical Reels per day (1080x1920) featuring the
most desirable deals of the day, using a high-retention editorial format:

- Split screen: dark studio animated product cards on top, scene-synced
  non-looping background clips below.
- Word-by-word pill captions synced with fast studio narration (ElevenLabs
  Flash v2.5 with timestamps, edge-tts fallback).
- Price count-down animation with specular highlight, visual -XX% OFF slam badge
  (percentage shown visually, never spoken aloud), and custom grid-safe cover.

Environment flags:
    REELS_FORCE=1    Publish even if a Reels was already published today.
    REELS_DRY_RUN=1  Render video and cover locally without publishing.
"""
import base64
import datetime
import glob
import json
import math
import os
import random
import re
import shutil
import subprocess
import time
from io import BytesIO

import gspread
import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import insta_manager as im

# ==========================================
# 1. CONFIGURATION
# ==========================================
W, H = 1080, 1920
FPS = 30
SPLIT = 1120                 # Top studio panel height
LAYER_H = 1480               # Rendered RGBA overlay height (panel + caption zone)
CAPTION_Y = 1285             # Caption vertical center
TAIL_SECONDS = 0.35          # Hold time on final frame

DIR_ASSETS = "assets"
DIR_TMP = "reels_tmp"
ARQUIVO_SAIDA = "reels_diario.mp4"
CAPA_SAIDA = "capa_reels.jpg"

VOZ_EDGE = (os.getenv("EDGE_TTS_VOICE") or "pt-BR-AntonioNeural").strip()
ELEVEN_MODELS = ["eleven_flash_v2_5", "eleven_multilingual_v2"]
try:
    ELEVEN_SPEED = max(0.7, min(1.2, float(os.getenv("ELEVENLABS_SPEED") or "1.16")))
except ValueError:
    ELEVEN_SPEED = 1.16
REELS_VOICE_ID = (os.getenv("REELS_VOICE_ID") or os.getenv("ELEVENLABS_VOICE_ID") or "").strip()
DEFAULT_REELS_VOICE_ID = "36rVQA1AOIPwpA3Hg1tC"  # Matheus - Young/Energetic PT-BR

MAX_CARACTERES_ROTEIRO = 340
JANELA_RECENTE_HORAS = 30
LINHAS_ANALISADAS = 150
DIAS_SEM_REPETIR = 7
NOTA_MINIMA_APELO = 7
MAX_ITENS = 3

T_INICIO_CONTAGEM = 0.22     # Product scene: price count-down start (s)
T_REVELACAO = 0.78           # Product scene: final price & badge reveal (s)
SPEED_BG = 1.00              # Natural playback speed for single background video

FORCAR = os.getenv("REELS_FORCE", "0").strip() == "1"
DRY_RUN = os.getenv("REELS_DRY_RUN", "0").strip() == "1"
REELS_MODE = (os.getenv("REELS_MODE") or "auto").strip().lower()
SKIP_LIVE_CHECK = os.getenv("REELS_SKIP_LIVE_CHECK", "0").strip() == "1"

# Studio dark palette
FUNDO_TOPO_1 = (9, 14, 30)
FUNDO_TOPO_2 = (18, 30, 68)
CIANO_DESTAQUE = (0, 212, 255, 255)
AMARELO = (255, 210, 0, 255)
BRANCO = (255, 255, 255, 255)
PRETO = (0, 0, 0, 255)
VERMELHO = (235, 35, 65, 255)
AZUL_ESCURO = (10, 18, 42)
AZUL_MARCA = (24, 54, 145)

TERMOS_NICHO_PRINCIPAL = [
    "placa de video", "placa de vídeo", "rtx ", "rx 6", "rx 7", "rx 9", "ryzen", "intel core",
    "ssd nvme", "memoria ram", "memória ram", "placa mae", "placa-mãe", "gabinete gamer",
    "fonte 650w", "fonte 750w", "water cooler", "monitor gamer", "144hz", "165hz", "180hz", "240hz",
    "notebook gamer", "teclado mecanico", "teclado mecânico", "mouse gamer", "headset gamer",
    "microfone", "fifine", "hyperx", "razer", "logitech", "redragon", "attack shark",
    "dualsense", "ps5", "playstation 5", "xbox", "nintendo switch", "steam deck",
    "alexa", "echo dot", "echo show", "echo pop", "fire tv", "robo aspirador", "robô aspirador",
    "aspirador robô", "fechadura digital", "camera wi-fi", "câmera wi-fi", "lampada smart",
    "lâmpada smart", "tomada smart", "ar condicionado", "ar-condicionado", "split inverter",
    "smart tv", "projetor"
]

TERMOS_ALTO_DESEJO = [
    "iphone", "apple", "airpods", "ipad", "macbook", "galaxy", "samsung", "xiaomi", "redmi", "poco",
    "jbl", "sony", "playstation", "ps5", "dualsense", "xbox", "nintendo", "switch", "echo", "alexa",
    "kindle", "fire tv", "smartwatch", "smart watch", "fone", "headset", "earbuds", "caixa de som",
    "soundbar", "smart tv", "monitor gamer", "notebook", "air fryer", "fritadeira", "robo aspirador",
    "robô aspirador", "aspirador robô", "nespresso", "dolce gusto", "cafeteira", "perfume", "lego",
    "nike", "adidas", "garmin", "gopro", "camera", "câmera", "drone", "projetor", "teclado mecânico",
    "teclado mecanico", "mouse gamer", "dyson", "secador", "chapinha", "barbeador", "mi band",
    "amazfit", "stanley", "tablet", "console", "gamer", "logitech", "philips walita", "wap", "electrolux",
    "soundcore", "anker", "ninja", "acer", "lenovo"
]
TERMOS_BAIXO_APELO = [
    "mesa", "escrivaninha", "cadeira de escritorio", "cadeira de escritório", "capa de cadeira",
    "capas de cadeira", "cozinha completa", "guarda-roupa", "armario de cozinha", "armário de cozinha",
    "estante", "prateleira", "gaveteiro", "organizador", "suporte", "armario", "armário", "rack",
    "tapete", "cortina", "furadeira", "parafusadeira", "chave de", "alicate", "ferramenta",
    "balde", "vassoura", "rodo", "lixeira", "varal", "cabide", "travesseiro", "lencol", "lençol",
    "toalha", "pote", "refil", "cartucho", "toner", "impressora", "colchao", "colchão",
    "fechadura", "mangueira", "jogo de cama"
]

# ==========================================
# 2. GENERAL HELPERS
# ==========================================
_cache_fontes = {}


def fonte(tamanho, estilo="display"):
    """Load display font (Anton) or clean UI bold font (Montserrat-ExtraBold)."""
    chave = (tamanho, estilo)
    if chave in _cache_fontes:
        return _cache_fontes[chave]

    if estilo == "ui":
        candidatos = [
            os.path.join(DIR_ASSETS, "fonts", "Montserrat-ExtraBold.ttf"),
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
        ]
    else:
        candidatos = [
            os.path.join(DIR_ASSETS, "fonts", "Anton-Regular.ttf"),
            "C:/Windows/Fonts/impact.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
        ]

    f = None
    for caminho in candidatos:
        if os.path.exists(caminho):
            f = ImageFont.truetype(caminho, tamanho)
            break
    if f is None:
        f = im.carregar_fonte(tamanho, True)
    _cache_fontes[chave] = f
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
                time.sleep(2)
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


def render_texto(linhas, f, cor=BRANCO, stroke=8, espaco=8, max_w=None, max_h=None, cores=None):
    linhas = [l for l in linhas if l]
    if not linhas:
        return Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    caixas = [_draw_dummy.textbbox((0, 0), l, font=f, stroke_width=stroke) for l in linhas]
    larg = max(b[2] - b[0] for b in caixas)
    alt = sum(b[3] - b[1] for b in caixas) + espaco * (len(linhas) - 1)
    img = Image.new("RGBA", (larg + 8, alt + 8), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    y = 4
    for i, (linha, b) in enumerate(zip(linhas, caixas)):
        x = (larg - (b[2] - b[0])) / 2 + 4
        if stroke > 0:
            d.text((x - b[0], y - b[1]), linha, font=f, fill=cores[i] if cores else cor,
                   stroke_width=stroke, stroke_fill=PRETO)
        else:
            d.text((x - b[0], y - b[1]), linha, font=f, fill=cores[i] if cores else cor)
        y += (b[3] - b[1]) + espaco
    if max_w and img.width > max_w:
        r = max_w / img.width
        img = img.resize((max_w, max(1, int(img.height * r))), Image.LANCZOS)
    if max_h and img.height > max_h:
        r = max_h / img.height
        img = img.resize((max(1, int(img.width * r)), max_h), Image.LANCZOS)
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


def spotlight_radial(larg, alt, cx, cy, raio, cor_rgb=(35, 110, 240), alpha_max=105):
    """Precomputes a smooth radial studio spotlight texture."""
    glow = Image.new("RGBA", (larg, alt), (0, 0, 0, 0))
    d = ImageDraw.Draw(glow)
    d.ellipse([(cx - raio, cy - raio), (cx + raio, cy + raio)], fill=cor_rgb + (alpha_max,))
    return glow.filter(ImageFilter.GaussianBlur(radius=max(30, raio // 3)))


def textura_estudiotopo(larg, alt):
    """Creates sleek dark-studio background with radial spotlight and bottom feather."""
    canvas = gradiente(larg, alt, FUNDO_TOPO_1, FUNDO_TOPO_2)
    glow = spotlight_radial(larg, alt, larg // 2, int(alt * 0.38), 380, cor_rgb=(38, 120, 255), alpha_max=115)
    canvas.alpha_composite(glow)
    d = ImageDraw.Draw(canvas)
    for y in range(0, alt, 72):
        d.line([(0, y), (larg, y)], fill=(255, 255, 255, 7), width=1)
    for x in range(0, larg, 72):
        d.line([(x, 0), (x, alt)], fill=(255, 255, 255, 7), width=1)
    # Soft feather shadow right before the bottom split seam
    feather_h = 84
    feather = Image.new("RGBA", (larg, feather_h), (0, 0, 0, 0))
    df = ImageDraw.Draw(feather)
    for row in range(feather_h):
        a = int(160 * (row / float(feather_h)) ** 1.6)
        df.line([(0, row), (larg, row)], fill=(5, 8, 18, a))
    canvas.alpha_composite(feather, (0, alt - feather_h))
    return canvas


def baixar_imagem_produto(url):
    try:
        if os.path.exists(str(url)):
            img = Image.open(url).convert("RGBA")
        else:
            resp = requests.get(url, headers=im.HEADERS, timeout=12)
            if resp.status_code != 200:
                return None
            img = Image.open(BytesIO(resp.content)).convert("RGBA")
        if img.width < 150 or img.height < 150:
            return None
        if "media-amazon.com" not in str(url) and "images-amazon.com" not in str(url) and not os.path.exists(str(url)):
            img = img.crop((0, int(img.height * 0.15), img.width, img.height))
        fundo = Image.new("RGBA", img.size, (255, 255, 255, 255))
        fundo.alpha_composite(img)
        return fundo.convert("RGB")
    except Exception as e:
        print(f"   [WARN] Failed to load product image: {e}")
        return None


def cartao_produto(img_prod, larg=720, alt=500, raio=36):
    margem = 36
    canvas = Image.new("RGBA", (larg + margem * 2, alt + margem * 2), (0, 0, 0, 0))
    sombra = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(sombra).rounded_rectangle(
        [(margem, margem + 14), (margem + larg, margem + alt + 14)], radius=raio, fill=(0, 0, 0, 165))
    canvas.alpha_composite(sombra.filter(ImageFilter.GaussianBlur(18)))
    ImageDraw.Draw(canvas).rounded_rectangle(
        [(margem, margem), (margem + larg, margem + alt)], radius=raio, fill=BRANCO,
        outline=(230, 236, 250, 255), width=3)
    foto = img_prod.copy()
    foto.thumbnail((larg - 64, alt - 56), Image.LANCZOS)
    canvas.paste(foto, (margem + (larg - foto.width) // 2, margem + (alt - foto.height) // 2))
    return canvas


def miniatura(img_prod, lado=246):
    canvas = Image.new("RGBA", (lado, lado), (0, 0, 0, 0))
    ImageDraw.Draw(canvas).rounded_rectangle([(0, 0), (lado - 1, lado - 1)], radius=30, fill=BRANCO,
                                             outline=AMARELO, width=6)
    foto = img_prod.copy()
    foto.thumbnail((lado - 38, lado - 38), Image.LANCZOS)
    canvas.paste(foto, ((lado - foto.width) // 2, (lado - foto.height) // 2))
    return canvas


def selo_texto(texto, f, cor_fundo, cor_texto, pad_x=30, pad_y=14, raio=24, borda=None):
    b = _draw_dummy.textbbox((0, 0), texto, font=f)
    larg, alt = b[2] - b[0] + pad_x * 2, b[3] - b[1] + pad_y * 2
    img = Image.new("RGBA", (larg, alt), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([(0, 0), (larg - 1, alt - 1)], radius=raio, fill=cor_fundo,
                        outline=borda, width=3 if borda else 0)
    d.text((pad_x - b[0], pad_y - b[1]), texto, font=f, fill=cor_texto)
    return img


def icone_telegram(lado=210):
    img = Image.new("RGBA", (lado, lado), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([(0, 0), (lado - 1, lado - 1)], fill=(42, 171, 238, 255), outline=BRANCO, width=8)
    s = lado / 230.0
    aviao = [(52, 118), (176, 66), (150, 172), (118, 146), (98, 168), (100, 136), (152, 92), (90, 128)]
    d.polygon([(x * s, y * s) for x, y in aviao], fill=BRANCO)
    return img


def icone_comentario(lado=210):
    img = Image.new("RGBA", (lado, lado), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([(0, 0), (lado - 1, lado - 1)], fill=(0, 175, 255, 255), outline=BRANCO, width=8)
    s = lado / 210.0
    d.rounded_rectangle([(46 * s, 54 * s), (164 * s, 134 * s)], radius=int(26 * s), fill=BRANCO)
    d.polygon([(72 * s, 130 * s), (98 * s, 130 * s), (64 * s, 162 * s)], fill=BRANCO)
    for dx in (80, 105, 130):
        r = 8 * s
        d.ellipse([(dx * s - r, 94 * s - r), (dx * s + r, 94 * s + r)], fill=(12, 24, 62, 255))
    return img


def carregar_mascote_limpo(max_lado=230):
    caminho_mascote = os.path.join(DIR_ASSETS, "mascote.png")
    if not os.path.exists(caminho_mascote):
        return None
    m = Image.open(caminho_mascote).convert("RGBA")
    bbox_m = m.getbbox()
    if bbox_m:
        m = m.crop(bbox_m)
    m.thumbnail((max_lado, max_lado), Image.LANCZOS)
    return m


def seta_cima(larg=116, alt=130):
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
# 5. DEAL SELECTION (desirability first, two-pass fallback)
# ==========================================
def nota_heuristica(produto, preco):
    t = produto.lower()
    nota = 5
    if any(k in t for k in TERMOS_NICHO_PRINCIPAL):
        nota += 4
    elif any(k in t for k in TERMOS_ALTO_DESEJO):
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
            "link": str(linha.get("Link", "")).strip(),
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
    """Asks Gemini for a 0-10 scroll-stopping desirability score prioritizing Gamer/Tech/Smart/Climate."""
    if not candidatos:
        return
    lista = "\n".join(
        f"{i} | {c['produto']} | {c['preco_novo']} | {c['desconto']:.0f}% OFF" for i, c in enumerate(candidatos)
    )
    prompt = (
        "Você é curador de uma página de achados Tech, Gamer e Casa Inteligente da Amazon no Instagram.\n"
        "Dê uma nota de 0 a 10 para o 'fator uau' de cada produto em um Reels:\n"
        "Notas máximas (9-10): PC Gamer e hardware (placa de vídeo RTX/RX, Ryzen, SSD NVMe, memória RAM, monitor gamer 144Hz+, "
        "notebook gamer), periféricos desejados (mouse/teclado mecânico, headset, controle PS5/Xbox), casa inteligente "
        "(Echo/Alexa, robô aspirador, fechadura digital, Smart TV) e ar-condicionado split inverter.\n"
        "Notas altas (7-8): eletrônicos e eletroportáteis fortes (JBL, Sony, Apple, Samsung, Xiaomi, Air Fryer, cafeteira).\n"
        "Notas baixas (0-4): móveis e itens de casa comuns (mesa, cadeira, capa de cadeira, cortina, estante, cozinha completa), "
        "ferramentas simples, peças, organizadores e produtos sem marca.\n"
        "Desconto alto NÃO compensa produto sem apelo.\n"
        "Para cada item, retorne também 'categoria' (uma palavra) e 'nome_curto' (2 a 4 palavras com marca e tipo).\n\n"
        f"Itens (id | produto | preço | desconto):\n{lista}\n\n"
        'Retorne APENAS JSON no formato: {"itens": [{"id": 0, "nota": 9, "categoria": "gpu", "nome_curto": "RTX 4060 Galax"}]}'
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


def verificar_preco_ao_vivo_item(item):
    """Verify Amazon live price and stock right before rendering a Reel. Returns False if expired/out-of-stock."""
    if SKIP_LIVE_CHECK:
        return True
    link = item.get("link", "")
    if not link or not link.startswith("http"):
        return True
    try:
        r_link = requests.get(link, headers=im.HEADERS, allow_redirects=True, timeout=10)
        url_final = r_link.url or link
        m_asin = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})", url_final)
        if not m_asin:
            return True
        resp = requests.get(f"https://www.amazon.com.br/dp/{m_asin.group(1)}", headers=im.HEADERS, timeout=10)
        if resp.status_code != 200:
            return True

        soup = BeautifulSoup(resp.text, "html.parser")
        elem_indisp = soup.select_one("#outOfStock, #availability")
        if elem_indisp:
            txt_disp = elem_indisp.get_text(" ", strip=True).lower()
            if any(p in txt_disp for p in ("indisponível", "indisponivel", "não disponível", "nao disponivel", "sem estoque")):
                print(f"   [VALIDATION] Reels skipped ({item['nome_curto']}): out of stock on Amazon.")
                return False

        elem_preco = soup.select_one(
            ".priceToPay .a-offscreen, .apexPriceToPay .a-offscreen, "
            "#corePriceDisplay_desktop_feature_div .a-price .a-offscreen, "
            "#corePrice_feature_div .a-price .a-offscreen, "
            "#priceblock_ourprice, #priceblock_dealprice"
        )
        if not elem_preco:
            return True

        live_price = im.preco_para_float(elem_preco.get_text(strip=True))
        if live_price <= 0:
            return True

        if not item.get("cupom") and live_price > item["preco_novo_f"] * 1.02:
            print(f"   [VALIDATION] Reels skipped ({item['nome_curto']}): live price rose ({item['preco_novo']} -> R$ {live_price:.2f}).")
            return False

        if live_price < item["preco_novo_f"]:
            item["preco_novo_f"] = live_price
            item["preco_novo"] = im.formatar_preco(live_price)
            p_ant_f = im.preco_para_float(item.get("preco_antigo", ""))
            if p_ant_f > live_price:
                item["desconto"] = ((p_ant_f - live_price) / p_ant_f) * 100.0
        return True
    except Exception:
        return True


def escolher_itens(candidatos, max_itens=MAX_ITENS):
    total = max(1, len(candidatos))
    for c in candidatos:
        bonus_recencia = 10.0 if c["recente"] else 7.0 * (1 - c["ordem_recencia"] / total)
        c["score"] = (
            c["nota"] * 10
            + min(c["desconto"], 70) * 0.6
            + min(math.log10(max(c["preco_novo_f"], 1)), 3.5) * 4
            + bonus_recencia
        )

    ordenados = sorted(candidatos, key=lambda x: x["score"], reverse=True)
    escolhidos, categorias, linhas_escolhidas = [], set(), set()

    for nota_min in (NOTA_MINIMA_APELO, max(6, NOTA_MINIMA_APELO - 1)):
        for c in ordenados:
            if c["linha"] in linhas_escolhidas or c["nota"] < nota_min:
                continue
            if any(k in c["produto"].lower() for k in TERMOS_BAIXO_APELO):
                continue
            cat = c["categoria"] or c["nome_curto"].split()[0].lower()
            if cat in categorias:
                continue
            if not verificar_preco_ao_vivo_item(c):
                continue
            img = baixar_imagem_produto(c["url_img"])
            if img is None:
                continue
            c["img"] = img
            escolhidos.append(c)
            categorias.add(cat)
            linhas_escolhidas.add(c["linha"])
            print(f"   [INFO] Selected (min={nota_min}): {c['nome_curto']} | {c['preco_novo']} | nota {c['nota']:.0f} | score {c['score']:.0f}")
            if len(escolhidos) >= max_itens:
                return escolhidos
    return escolhidos


# ==========================================
# 6. SCRIPT & EDITORIAL COPY (Gemini)
# ==========================================
def preco_para_fala_rapida(preco_formatado):
    """Convert 'R$ 479,90' into natural fast PT-BR speech ('479 e 90') and 'R$ 1.549,00' -> '1549 reais'."""
    val_float = im.preco_para_float(preco_formatado)
    if val_float <= 0:
        return str(preco_formatado or "")
    total_centavos = int(round(val_float * 100))
    reais = total_centavos // 100
    centavos = total_centavos % 100
    if centavos == 0:
        return f"{reais} reais"
    if centavos < 10:
        return f"{reais} reais e {centavos} centavos"
    return f"{reais} e {centavos}"


def roteiro_padrao(itens):
    falas = []
    for it in itens:
        if it["preco_antigo"]:
            falas.append(f"{it['nome_curto']} caiu de {{PRECO_ANTIGO}} pra {{PRECO_NOVO}}!")
        else:
            falas.append(f"{it['nome_curto']} tá só {{PRECO_NOVO}} hoje!")
    if len(itens) == 1:
        it = itens[0]
        return {
            "texto_gancho": random.choice(["PREÇO DERRUBADO", "ACHADO DE HOJE", "OLHA ESSE PREÇO"]),
            "fala_gancho": random.choice([
                "Esse achado acabou de despencar na Amazon.",
                "Olha o preço que achei na Amazon.",
                "Se você procura isso, para tudo agora.",
            ]),
            "falas_itens": falas,
            "fala_cta": "Comenta LINK aqui que eu te mando no Direct!",
            "legenda_abertura": f"{it['nome_curto']} caiu para {it['preco_novo']} na Amazon! Comenta LINK que eu te envio.",
            "hashtags": ["#achadinhos", "#amazonbrasil", "#techbrasil", "#setupgamer"],
        }
    return {
        "texto_gancho": random.choice(["3 ACHADOS ABSURDOS", "PREÇOS DERRUBADOS", "ERRO NA AMAZON?"]),
        "fala_gancho": random.choice([
            "A Amazon derrubou esses preços agora.",
            "Olha o que achei barato hoje.",
            "Três preços que não fazem sentido.",
        ]),
        "falas_itens": falas,
        "fala_cta": "Comenta LINK aqui que eu te mando no Direct!",
        "legenda_abertura": "Três ofertas que despencaram de preço hoje! Comenta LINK que te envio.",
        "hashtags": ["#achadinhos", "#amazonbrasil", "#promocao", "#ofertasdodia"],
    }


def _sanitizar_sem_porcentagem(texto):
    """Strip accidental percentage mentions from spoken narration lines."""
    t = re.sub(r"\bcom\s+\d+\s*(?:%|por\s*cento)\s*(?:de\s*desconto|off)?\b", "", texto, flags=re.IGNORECASE)
    t = re.sub(r"\b(?:caiu|baixou)\s+\d+\s*(?:%|por\s*cento)\b", "despencou", t, flags=re.IGNORECASE)
    t = re.sub(r"\d+\s*(?:%|por\s*cento)\s*(?:de\s*desconto|off)?", "", t, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", t).strip()


def gerar_roteiro(itens):
    n = len(itens)
    linhas_itens = []
    for k, it in enumerate(itens, 1):
        info = f"{k}. {it['nome_curto']} | de {it['preco_antigo'] or '-'} por {it['preco_novo']}"
        if it["cupom"]:
            info += f" | cupom {it['cupom']}"
        linhas_itens.append(info)

    alvo_seg = "11 a 14 segundos" if n == 1 else "15 a 18 segundos"
    max_palavras_item = 15 if n == 1 else 11
    prompt = (
        "Você escreve roteiros curtos para o Instagram Reels da página 'Bug das Promos' (achados Tech, Gamer e Casa Inteligente da Amazon).\n"
        "Tom: natural, rápido, urgente e conversacional em português do Brasil (sem soar robótico).\n"
        f"Crie um roteiro enxuto para um vídeo de {alvo_seg} com {n} achado(s) de hoje:\n"
        + "\n".join(linhas_itens) + "\n\n"
        "REGRAS OBRIGATÓRIAS DE FALA (ÁUDIO):\n"
        "- fala_gancho: até 7 palavras, gancho direto e humano.\n"
        "- texto_gancho: versão curta para a tela/capa, 2 a 4 palavras impactantes (ex: 'PREÇO DERRUBADO' ou '3 ACHADOS ABSURDOS').\n"
        f"- falas_itens: lista com exatamente {n} frase(s) curta(s) (até {max_palavras_item} palavras cada), na mesma ordem.\n"
        "  * PROIBIDO falar porcentagem de desconto ('%', 'por cento', 'off', 'de desconto') na fala! O desconto aparece na tela.\n"
        "  * Quando houver preço antigo, use os marcadores {PRECO_ANTIGO} e {PRECO_NOVO} (ex: 'Monitor Acer caiu de {PRECO_ANTIGO} pra {PRECO_NOVO}!').\n"
        "  * Se não houver preço antigo, use apenas {PRECO_NOVO}.\n"
        "- fala_cta: até 10 palavras pedindo para comentar 'LINK' para receber o link oficial no Direct.\n"
        "- Proibido emojis nas falas.\n\n"
        "REGRAS DA LEGENDA (TEXTO):\n"
        "- legenda_abertura: 1 frase chamativa com no máximo 115 caracteres (antes do 'ver mais'), natural, sem jargão de IA, máximo 2 emojis.\n"
        "- hashtags: lista com exatamente 4 ou 5 hashtags relevantes (mistura de amplas e nicho).\n\n"
        "Retorne APENAS JSON válido com as chaves: texto_gancho, fala_gancho, falas_itens, fala_cta, legenda_abertura, hashtags."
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
    if len(roteiro["legenda_abertura"]) > 120:
        roteiro["legenda_abertura"] = roteiro["legenda_abertura"][:117].rsplit(" ", 1)[0] + "..."

    falas = dados.get("falas_itens")
    if isinstance(falas, list) and len(falas) == n:
        roteiro["falas_itens"] = [
            _sanitizar_sem_porcentagem(str(f).strip()) or base["falas_itens"][i]
            for i, f in enumerate(falas)
        ]
    roteiro["fala_gancho"] = _sanitizar_sem_porcentagem(roteiro["fala_gancho"]) or base["fala_gancho"]

    if isinstance(dados.get("hashtags"), list) and dados["hashtags"]:
        roteiro["hashtags"] = dados["hashtags"][:5]

    tamanho = len(roteiro["fala_gancho"]) + len(roteiro["fala_cta"]) + sum(len(f) for f in roteiro["falas_itens"])
    if tamanho > MAX_CARACTERES_ROTEIRO:
        print(f"   [WARN] Script too long ({tamanho} chars): using compact template item lines.")
        roteiro["falas_itens"] = base["falas_itens"]
    return roteiro


def falas_finais(roteiro, itens):
    """Replace price markers with natural spoken values and ensure zero percentages in speech."""
    falas = [_sanitizar_sem_porcentagem(roteiro["fala_gancho"])]
    for fala, it in zip(roteiro["falas_itens"], itens):
        fala_limpa = _sanitizar_sem_porcentagem(fala)
        novo_falado = preco_para_fala_rapida(it["preco_novo"])
        antigo_falado = preco_para_fala_rapida(it["preco_antigo"]) if it.get("preco_antigo") else ""

        if "{PRECO_ANTIGO}" in fala_limpa:
            if antigo_falado:
                fala_limpa = fala_limpa.replace("{PRECO_ANTIGO}", antigo_falado)
            else:
                fala_limpa = re.sub(r"\bde\s*\{PRECO_ANTIGO\}\s*(?:pra|para|por)?", "", fala_limpa, flags=re.IGNORECASE)

        if "{PRECO_NOVO}" in fala_limpa:
            fala_limpa = fala_limpa.replace("{PRECO_NOVO}", novo_falado)
        elif "{PRECO}" in fala_limpa:
            fala_limpa = fala_limpa.replace("{PRECO}", novo_falado)
        else:
            fala_limpa = f"{fala_limpa.rstrip('.!')} por {novo_falado}!"

        fala_limpa = _sanitizar_sem_porcentagem(fala_limpa)
        falas.append(re.sub(r"\s+", " ", fala_limpa).strip())

    falas.append(_sanitizar_sem_porcentagem(roteiro["fala_cta"]))
    return [re.sub(r"[\"*_#]", "", f) for f in falas]


def montar_legenda(roteiro, itens, voz):
    linhas = [roteiro["legenda_abertura"], ""]
    for k, it in enumerate(itens, 1):
        if it["preco_antigo"]:
            linha = f"{k}. {it['nome_curto']}: de {it['preco_antigo']} por {it['preco_novo']}"
        else:
            linha = f"{k}. {it['nome_curto']}: {it['preco_novo']}"
        if it["desconto"] >= 1:
            linha += f" (-{it['desconto']:.0f}% OFF)"
        if it["cupom"]:
            linha += f" | Cupom {it['cupom']}"
        linhas.append(linha)

    hashtags = []
    for tag in roteiro.get("hashtags", [])[:5]:
        tag_limpa = re.sub(r"[^\wÀ-ÿ]", "", str(tag))
        if tag_limpa:
            hashtags.append(f"#{tag_limpa}")

    linhas += [
        "",
        "Comenta LINK que eu te envio o link oficial da Amazon no Direct!",
        "Quer receber ofertas relâmpago antes? Entra no grupo do Telegram na bio.",
        "",
        " ".join(hashtags[:5]),
    ]
    if voz == "elevenlabs":
        linhas += ["", "Voz: ElevenLabs."]
    return "\n".join(linhas)[:2150]


# ==========================================
# 7. VOICE (ElevenLabs Flash v2.5 + edge-tts fallback + studio polish)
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


def _chamar_elevenlabs(texto, destino_mp3, voice_id, model_id):
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/with-timestamps"
    payload = {
        "text": texto,
        "model_id": model_id,
        "voice_settings": {
            "stability": 0.50,
            "similarity_boost": 0.80,
            "style": 0.20,
            "use_speaker_boost": True,
            "speed": ELEVEN_SPEED,
        },
    }
    if model_id == "eleven_flash_v2_5":
        payload["language_code"] = "pt"

    headers = {"xi-api-key": im.ELEVENLABS_API_KEY, "Content-Type": "application/json"}
    resp = requests.post(url, json=payload, headers=headers, params={"output_format": "mp3_44100_128"}, timeout=60)
    if resp.status_code != 200:
        print(f"   [WARN] ElevenLabs ({model_id}, voice={voice_id[:8]}..., status={resp.status_code}): {resp.text[:140]}")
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
        ["edge-tts", "--voice", VOZ_EDGE, "--rate=+20%", "--text", texto, "--write-media", destino_mp3],
        check=True, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )


def estimar_palavras(texto, duracao):
    palavras = texto.split()
    if not palavras:
        return []
    pesos = [len(p) + 2 for p in palavras]
    total = float(sum(pesos))
    util = max(0.25, duracao - 0.08)
    t = 0.04
    saida = []
    for p, w in zip(palavras, pesos):
        d = util * w / total
        saida.append((t, t + d, p))
        t += d
    return saida


def _polir_audio_segmento(mp3_in, wav_out):
    """Apply vocal EQ/compression, trim ONLY trailing silence (keeps t=0 word sync), and normalize."""
    filtro = (
        "highpass=f=85,equalizer=f=2800:t=q:w=1.2:g=2.5,"
        "acompressor=threshold=-16dB:ratio=3:attack=5:release=60,"
        "areverse,silenceremove=start_periods=1:start_silence=0.03:start_threshold=-40dB,areverse,"
        "apad=pad_dur=0.06,loudnorm=I=-14:TP=-1.5:LRA=9"
    )
    executar(["ffmpeg", "-y", "-i", mp3_in, "-af", filtro, "-ar", "44100", "-ac", "2", wav_out])


def gerar_vozes(falas):
    """Return ([(wav_path, duration, words)], voice_name), locking onto one consistent voice/model."""
    if im.ELEVENLABS_API_KEY:
        vozes_cand = []
        for v in (REELS_VOICE_ID, DEFAULT_REELS_VOICE_ID, im.ELEVENLABS_VOICE_ID):
            if v and v not in vozes_cand:
                vozes_cand.append(v)

        cfg_ativa = None
        for v_id in vozes_cand:
            for mod in ELEVEN_MODELS:
                try:
                    mp3_0 = os.path.join(DIR_TMP, "voz_0.mp3")
                    wav_0 = os.path.join(DIR_TMP, "voz_0.wav")
                    palavras_0 = _chamar_elevenlabs(falas[0], mp3_0, v_id, mod)
                    if palavras_0 is None:
                        continue
                    _polir_audio_segmento(mp3_0, wav_0)
                    dur_0 = duracao_midia(wav_0)
                    if dur_0 <= 0.15:
                        continue
                    if not palavras_0:
                        palavras_0 = estimar_palavras(falas[0], max(0.2, dur_0 - 0.06))
                    cfg_ativa = (v_id, mod)
                    segmentos = [(wav_0, dur_0, palavras_0)]
                    break
                except Exception as e:
                    print(f"   [WARN] ElevenLabs setup failed ({v_id[:8]}, {mod}): {e}")
            if cfg_ativa:
                break

        if cfg_ativa:
            v_id, mod = cfg_ativa
            try:
                for i, fala in enumerate(falas[1:], 1):
                    mp3 = os.path.join(DIR_TMP, f"voz_{i}.mp3")
                    wav = os.path.join(DIR_TMP, f"voz_{i}.wav")
                    palavras = _chamar_elevenlabs(fala, mp3, v_id, mod)
                    if palavras is None:
                        raise RuntimeError(f"ElevenLabs failed mid-script at segment {i}")
                    _polir_audio_segmento(mp3, wav)
                    dur = duracao_midia(wav)
                    if dur <= 0.15:
                        raise RuntimeError(f"Empty audio at segment {i}")
                    if not palavras:
                        palavras = estimar_palavras(fala, max(0.2, dur - 0.06))
                    segmentos.append((wav, dur, palavras))
                print(f"   [INFO] Narration generated with elevenlabs ({mod}, speed={ELEVEN_SPEED:.2f}, {len(falas)} segments).")
                return segmentos, "elevenlabs"
            except Exception as e:
                print(f"   [WARN] ElevenLabs interrupted, falling back to edge-tts: {e}")

    try:
        segmentos = []
        for i, fala in enumerate(falas):
            mp3 = os.path.join(DIR_TMP, f"voz_{i}.mp3")
            wav = os.path.join(DIR_TMP, f"voz_{i}.wav")
            tts_edge(fala, mp3)
            _polir_audio_segmento(mp3, wav)
            dur = duracao_midia(wav)
            if dur <= 0.15:
                raise RuntimeError(f"Empty edge-tts audio for segment {i}")
            palavras = estimar_palavras(fala, max(0.2, dur - 0.06))
            segmentos.append((wav, dur, palavras))
        print(f"   [INFO] Narration generated with edge-tts ({VOZ_EDGE}, {len(falas)} segments).")
        return segmentos, "edge"
    except Exception as e:
        raise RuntimeError(f"No TTS engine available: {e}")


def concatenar_vozes(segmentos, destino):
    lista = os.path.join(DIR_TMP, "vozes.txt")
    with open(lista, "w", encoding="utf-8") as f:
        for wav, _, _ in segmentos:
            f.write(f"file '{os.path.abspath(wav).replace(os.sep, '/')}'\n")
    executar(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lista, "-c:a", "pcm_s16le", destino])


# ==========================================
# 8. AUDIO MIX (voice + optional music + soft studio SFX)
# ==========================================
def garantir_efeitos():
    efeitos = {}
    receitas = {
        "whoosh": ("anoisesrc=d=0.28:c=pink:a=0.45",
                   "bandpass=f=900:w=1200,afade=t=in:d=0.10,afade=t=out:st=0.14:d=0.14"),
        "pop": ("aevalsrc=0.45*sin(2*PI*587*t)*exp(-14*t)+0.30*sin(2*PI*880*t)*exp(-18*t):d=0.28:s=44100",
                "volume=0.8"),
        "impact": ("aevalsrc=0.55*sin(2*PI*(130-80*t)*t)*exp(-18*t):d=0.22:s=44100",
                   "lowpass=f=240,volume=0.85"),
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
        filtros.append(f"[{proximo}:a]volume=0.09,atrim=0:{duracao_total:.3f},afade=t=out:st={max(0, duracao_total - 1):.3f}:d=1[mus]")
        rotulos.append("[mus]")
        proximo += 1

    volumes = {"whoosh": 0.38, "pop": 0.42, "impact": 0.45}
    for n, (instante, tipo) in enumerate(eventos):
        if tipo not in efeitos:
            continue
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
# 9. FRAME RENDERER & DEDICATED REELS COVER
# ==========================================
class Renderizador:
    def __init__(self, itens, linha_tempo, texto_gancho, duracao_total, fullscreen=False):
        self.itens = itens
        self.segs = linha_tempo
        self.total = duracao_total
        self.n = len(itens)
        self.caption_y = 1525 if fullscreen else CAPTION_Y
        self.canvas_h = H if fullscreen else LAYER_H
        self.topo_h = H if fullscreen else SPLIT

        self.f_gancho = fonte(136, "display")
        self.f_sub = fonte(46, "ui")
        self.f_nome = fonte(62, "ui")
        self.f_antigo = fonte(52, "ui")
        self.f_novo = fonte(134, "display")
        self.f_badge = fonte(66, "display")
        self.f_rank = fonte(34, "ui")
        self.f_pequena = fonte(36, "ui")
        self.f_legenda = fonte(84, "display")
        self.f_cta1 = fonte(66, "ui")
        self.f_cta2 = fonte(118, "display")

        self.fundo_topo = textura_estudiotopo(W, self.topo_h)

        linhas_gancho = quebrar_linhas(texto_gancho.upper(), self.f_gancho, 940, 3)
        self.img_gancho = render_texto(linhas_gancho, self.f_gancho, BRANCO, stroke=9, max_w=960, max_h=245)
        self.img_sub_gancho = selo_texto(
            f"TOP {self.n} DE HOJE", self.f_sub, AMARELO, (12, 18, 40, 255), pad_x=34, pad_y=14, raio=28
        )
        self.img_marca = selo_texto(
            "BUG DAS PROMOS", self.f_pequena, (255, 255, 255, 235), AZUL_MARCA + (255,), pad_x=28, pad_y=12, raio=24
        )

        self.cartoes = [cartao_produto(it["img"]) for it in itens]
        self.miniaturas = [miniatura(it["img"]) for it in itens]
        self.pils_rank = [
            selo_texto(f"ACHADO {k + 1} DE {self.n}", self.f_rank, (18, 32, 76, 230), CIANO_DESTAQUE,
                       pad_x=26, pad_y=12, raio=22, borda=(0, 212, 255, 130))
            for k in range(self.n)
        ]
        self.nomes = [
            render_texto(quebrar_linhas(it["nome_curto"].upper(), self.f_nome, 950, 2),
                         self.f_nome, BRANCO, stroke=5, espaco=6, max_w=970)
            for it in itens
        ]
        self.antigos = [
            render_texto([f"DE {it['preco_antigo']}"], self.f_antigo, (195, 208, 240, 255), stroke=4)
            if it["preco_antigo"] else None
            for it in itens
        ]
        self.badges = []
        for it in itens:
            texto = f"-{it['desconto']:.0f}% OFF" if it["desconto"] >= 1 else "CUPOM"
            selo = selo_texto(texto, self.f_badge, VERMELHO, BRANCO, pad_x=28, pad_y=14, raio=24, borda=(255, 255, 255, 220))
            self.badges.append(selo.rotate(-8, expand=True, resample=Image.BICUBIC))

        self.valores = [(im.preco_para_float(it["preco_antigo"]), it["preco_novo_f"]) for it in itens]
        self._cache_precos = {}

        self.img_cta1 = render_texto(["QUER O LINK?"], self.f_cta1, BRANCO, stroke=6, max_w=980)
        self.img_cta2 = render_texto(["COMENTE 'LINK'"], self.f_cta2, AMARELO, stroke=8, max_w=980)
        self.img_cta3 = selo_texto("QUE EU MANDO NO DIRECT!", fonte(40, "ui"), AMARELO, (12, 18, 40, 255), pad_x=30, pad_y=14, raio=28)
        self.img_comentario = icone_comentario()
        self.img_seta = seta_cima()
        self.mascote = carregar_mascote_limpo(230)

        self.blocos_legenda = self._montar_blocos_legenda()
        self._cache_legenda = {}

    # ---------- modern pill captions ----------
    def _montar_blocos_legenda(self):
        blocos = []
        for seg in self.segs:
            atual = []
            for (t0, _, palavra) in seg["palavras"]:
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
        f = self.f_legenda
        caixas = [_draw_dummy.textbbox((0, 0), p, font=f) for p in palavras]
        espaco = 26
        pad_x, pad_y = 32, 16
        pil_pad_x, pil_pad_y = 16, 8

        larg_palavras = sum((b[2] - b[0]) + (pil_pad_x * 2 if i == indice_palavra else 0) for i, b in enumerate(caixas))
        larg_total = larg_palavras + espaco * (len(palavras) - 1) + pad_x * 2
        alt_texto = max(b[3] - b[1] for b in caixas)
        alt_total = alt_texto + pad_y * 2 + pil_pad_y * 2

        img = Image.new("RGBA", (larg_total, alt_total), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([(0, 0), (larg_total - 1, alt_total - 1)], radius=26,
                            fill=(8, 12, 26, 208), outline=(255, 255, 255, 45), width=2)

        x = pad_x
        y_texto_base = pad_y + pil_pad_y
        for i, (p, b) in enumerate(zip(palavras, caixas)):
            pw = b[2] - b[0]
            ph = b[3] - b[1]
            if i == indice_palavra:
                px0, py0 = x, y_texto_base - pil_pad_y
                px1, py1 = x + pw + pil_pad_x * 2, y_texto_base + ph + pil_pad_y
                d.rounded_rectangle([(px0, py0), (px1, py1)], radius=16, fill=AMARELO)
                d.text((x + pil_pad_x - b[0], y_texto_base - b[1]), p, font=f, fill=(10, 15, 30, 255))
                x = px1 + espaco
            else:
                d.text((x - b[0], y_texto_base - b[1]), p, font=f, fill=BRANCO)
                x += pw + espaco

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
                escala = 1.12 - 0.12 * ease_out((t - bloco["inicio"]) / 0.08)
                compor_centro(camada, img, W / 2, self.caption_y, escala)
                return

    # ---------- progress bar & price pill ----------
    def _desenhar_barra_topo(self, d, t):
        total_segs = len(self.segs)
        x_ini, x_fim = 56, W - 56
        gap = 12
        larg_seg = (x_fim - x_ini - gap * (total_segs - 1)) / total_segs
        y0, y1 = 44, 52
        for idx, seg in enumerate(self.segs):
            sx0 = x_ini + idx * (larg_seg + gap)
            sx1 = sx0 + larg_seg
            d.rounded_rectangle([(sx0, y0), (sx1, y1)], radius=4, fill=(255, 255, 255, 55))
            if t >= seg["fim"]:
                d.rounded_rectangle([(sx0, y0), (sx1, y1)], radius=4, fill=AMARELO)
            elif t > seg["inicio"]:
                frac = (t - seg["inicio"]) / max(0.05, seg["fim"] - seg["inicio"])
                d.rounded_rectangle([(sx0, y0), (sx0 + max(8, larg_seg * frac), y1)], radius=4, fill=AMARELO)

    def _pill_preco(self, texto_preco, brilho_t=0.0):
        chave = (texto_preco, int(round(brilho_t * 15)))
        if chave in self._cache_precos:
            return self._cache_precos[chave]

        img_txt = render_texto([texto_preco], self.f_novo, AMARELO, stroke=8, max_w=820)
        pad_x, pad_y = 46, 20
        pw, ph = img_txt.width + pad_x * 2, img_txt.height + pad_y * 2
        box = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        d = ImageDraw.Draw(box)
        d.rounded_rectangle([(0, 0), (pw - 1, ph - 1)], radius=32, fill=(11, 20, 48, 235),
                            outline=AMARELO, width=5)

        if 0.02 < brilho_t < 0.98:
            sheen = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
            ds = ImageDraw.Draw(sheen)
            sx = -120 + (pw + 240) * brilho_t
            ds.polygon([(sx, 0), (sx + 80, 0), (sx + 20, ph), (sx - 60, ph)], fill=(255, 255, 255, 55))
            mask = Image.new("L", (pw, ph), 0)
            ImageDraw.Draw(mask).rounded_rectangle([(0, 0), (pw - 1, ph - 1)], radius=32, fill=255)
            sheen.putalpha(Image.composite(sheen.split()[3], Image.new("L", (pw, ph), 0), mask))
            box.alpha_composite(sheen)

        compor_centro(box, img_txt, pw / 2, ph / 2)
        if len(self._cache_precos) < 120:
            self._cache_precos[chave] = box
        return box

    # ---------- scenes ----------
    def _cena_gancho(self, topo, u):
        # Strictly spaced vertically inside 1080x1120 so zero overlap occurs in second 1
        compor_centro(topo, self.img_marca, W / 2, 195)
        escala = 1.35 - 0.35 * ease_out(u / 0.20)
        compor_centro(topo, self.img_gancho, W / 2, 425, escala)
        if u > 0.14:
            compor_centro(topo, self.img_sub_gancho, W / 2, 645, ease_back((u - 0.14) / 0.22))
        centros = [205, 540, 875] if self.n == 3 else [345, 735]
        for k, mini in enumerate(self.miniaturas[:len(centros)]):
            inicio = 0.22 + 0.14 * k
            if u > inicio:
                compor_centro(topo, mini, centros[k], 895, ease_back((u - inicio) / 0.22))

    def _cena_produto(self, topo, u, dur, k):
        compor(topo, self.pils_rank[k], 56, 86)

        direcao = 1 if k % 2 == 0 else -1
        deslocamento = (1 - ease_out(u / 0.26)) * (W * 0.85) * direcao
        zoom = 1.0 + 0.08 * min(1.0, u / max(dur, 0.1))
        flutuacao = 7.0 * math.sin(u * 4.5)
        compor_centro(topo, self.cartoes[k], W / 2 + deslocamento, 405 + flutuacao, zoom)

        subida = (1 - ease_out(u / 0.28)) * 45
        compor_centro(topo, self.nomes[k], W / 2, 718 + subida)

        antigo_f, novo_f = self.valores[k]
        if self.antigos[k] is not None and u > 0.15:
            img_ant = self.antigos[k]
            cx, cy = W / 2, 825
            compor_centro(topo, img_ant, cx, cy)
            progresso = ease_out((u - 0.22) / 0.20)
            if progresso > 0:
                x0 = cx - img_ant.width / 2 - 8
                x1 = x0 + (img_ant.width + 16) * progresso
                ImageDraw.Draw(topo).line([(x0, cy + 2), (x1, cy + 2)], fill=VERMELHO, width=7)

        if u >= T_INICIO_CONTAGEM:
            if antigo_f > novo_f > 0 and u < T_REVELACAO:
                p = ease_out((u - T_INICIO_CONTAGEM) / (T_REVELACAO - T_INICIO_CONTAGEM))
                valor = antigo_f - (antigo_f - novo_f) * p
            else:
                valor = novo_f
            brilho_t = max(0.0, min(1.0, (u - T_REVELACAO - 0.05) / 0.55)) if u >= T_REVELACAO else 0.0
            pill = self._pill_preco(fmt_brl(valor), brilho_t)
            escala = 1.0 + 0.14 * (1 - ease_out((u - T_REVELACAO) / 0.24)) if u >= T_REVELACAO else 1.0
            compor_centro(topo, pill, W / 2, 955, escala)

        if u >= T_REVELACAO:
            entrada_badge = ease_back((u - T_REVELACAO) / 0.22)
            pulso_badge = 1.0 + 0.04 * math.sin((u - T_REVELACAO) * 8.0)
            compor_centro(topo, self.badges[k], 865, 178, entrada_badge * pulso_badge)

    def _cena_cta(self, topo, u):
        compor_centro(topo, self.img_cta1, W / 2, 235, ease_back(u / 0.22))
        if u > 0.12:
            compor_centro(topo, self.img_cta2, W / 2, 355, ease_back((u - 0.12) / 0.22))
        pulso = 1.0 + 0.06 * math.sin(u * 7.5)
        compor_centro(topo, self.img_comentario, W / 2, 595, pulso if u > 0.25 else ease_back(u / 0.25))
        salto = 16 * math.sin(u * 9.0)
        compor_centro(topo, self.img_seta, W / 2, 800 + salto)
        compor_centro(topo, self.img_cta3, W / 2, 955)
        if self.mascote is not None:
            entrada = (1 - ease_out(u / 0.35)) * 340
            compor(topo, self.mascote, W - self.mascote.width - 18 + entrada, SPLIT - self.mascote.height - 46)

    # ---------- frame ----------
    def _segmento(self, t):
        for i, seg in enumerate(self.segs):
            if t < seg["fim"]:
                return i, seg
        return len(self.segs) - 1, self.segs[-1]

    def quadro(self, t):
        camada = Image.new("RGBA", (W, self.canvas_h), (0, 0, 0, 0))
        topo = self.fundo_topo.copy()

        i, seg = self._segmento(t)
        u = t - seg["inicio"]
        dur = seg["fim"] - seg["inicio"]
        if seg["tipo"] == "gancho":
            self._cena_gancho(topo, u)
        elif seg["tipo"] == "produto":
            self._cena_produto(topo, u, dur, seg["indice"])
        else:
            self._cena_cta(topo, u)

        if i > 0 and u < 0.09:
            flash = Image.new("RGBA", topo.size, (255, 255, 255, int(115 * (1 - u / 0.09))))
            topo.alpha_composite(flash)

        camada.paste(topo, (0, 0))
        d = ImageDraw.Draw(camada)
        d.rectangle([(0, SPLIT - 5), (W, SPLIT)], fill=AMARELO)
        self._desenhar_barra_topo(d, t)
        self._desenhar_legenda(camada, t)
        return camada


class RenderizadorSingle(Renderizador):
    """Full-screen 1080x1920 studio renderer for high-desire single-product Reels (no gameplay split)."""

    def __init__(self, itens, linha_tempo, texto_gancho, duracao_total):
        super().__init__(itens, linha_tempo, texto_gancho, duracao_total, fullscreen=True)
        self.cartao_hero = cartao_produto(itens[0]["img"], larg=860, alt=580, raio=40)
        self.cartao_hook = cartao_produto(itens[0]["img"], larg=740, alt=500, raio=36)
        self.tag_nicho = selo_texto(
            "ACHADO TECH & GAMER", fonte(34, "ui"), (18, 32, 76, 235), CIANO_DESTAQUE,
            pad_x=28, pad_y=12, raio=22, borda=(0, 212, 255, 140)
        )
        self.img_cta_sub = selo_texto(
            "ou grupo do Telegram na bio", fonte(34, "ui"), (18, 32, 76, 230), BRANCO,
            pad_x=26, pad_y=11, raio=20, borda=(255, 255, 255, 90)
        )

    def _cena_gancho(self, topo, u):
        compor_centro(topo, self.img_marca, W / 2, 215)
        escala = 1.32 - 0.32 * ease_out(u / 0.22)
        compor_centro(topo, self.img_gancho, W / 2, 435, escala)
        zoom_card = 0.86 + 0.14 * ease_out(u / 0.30) + 0.04 * min(1.0, u / 2.0)
        compor_centro(topo, self.cartao_hook, W / 2, 935, zoom_card)

    def _cena_produto(self, topo, u, dur, k):
        compor_centro(topo, self.tag_nicho, W / 2, 170)

        zoom = 1.0 + 0.07 * min(1.0, u / max(dur, 0.1))
        flutuacao = 8.0 * math.sin(u * 4.2)
        deslocamento = (1 - ease_out(u / 0.26)) * 220
        compor_centro(topo, self.cartao_hero, W / 2 + deslocamento, 565 + flutuacao, zoom)

        subida = (1 - ease_out(u / 0.28)) * 40
        compor_centro(topo, self.nomes[0], W / 2, 965 + subida)

        antigo_f, novo_f = self.valores[0]
        if self.antigos[0] is not None and u > 0.14:
            img_ant = self.antigos[0]
            cx, cy = W / 2, 1082
            compor_centro(topo, img_ant, cx, cy)
            progresso = ease_out((u - 0.20) / 0.20)
            if progresso > 0:
                x0 = cx - img_ant.width / 2 - 8
                x1 = x0 + (img_ant.width + 16) * progresso
                ImageDraw.Draw(topo).line([(x0, cy + 2), (x1, cy + 2)], fill=VERMELHO, width=7)

        if u >= T_INICIO_CONTAGEM:
            if antigo_f > novo_f > 0 and u < T_REVELACAO:
                p = ease_out((u - T_INICIO_CONTAGEM) / (T_REVELACAO - T_INICIO_CONTAGEM))
                valor = antigo_f - (antigo_f - novo_f) * p
            else:
                valor = novo_f
            brilho_t = max(0.0, min(1.0, (u - T_REVELACAO - 0.05) / 0.55)) if u >= T_REVELACAO else 0.0
            pill = self._pill_preco(fmt_brl(valor), brilho_t)
            escala = 1.0 + 0.14 * (1 - ease_out((u - T_REVELACAO) / 0.24)) if u >= T_REVELACAO else 1.0
            compor_centro(topo, pill, W / 2, 1225, escala)

        if u >= T_REVELACAO:
            entrada_badge = ease_back((u - T_REVELACAO) / 0.22)
            pulso_badge = 1.0 + 0.04 * math.sin((u - T_REVELACAO) * 8.0)
            compor_centro(topo, self.badges[0], 860, 295, entrada_badge * pulso_badge)

    def _cena_cta(self, topo, u):
        compor_centro(topo, self.img_cta1, W / 2, 325, ease_back(u / 0.22))
        if u > 0.12:
            compor_centro(topo, self.img_cta2, W / 2, 485, ease_back((u - 0.12) / 0.22))
        pulso = 1.0 + 0.06 * math.sin(u * 7.5)
        compor_centro(topo, self.img_comentario, W / 2, 770, pulso if u > 0.25 else ease_back(u / 0.25))
        compor_centro(topo, self.img_cta3, W / 2, 1020)
        compor_centro(topo, self.img_cta_sub, W / 2, 1140)
        if self.mascote is not None:
            entrada = (1 - ease_out(u / 0.35)) * 320
            compor(topo, self.mascote, W - self.mascote.width - 28 + entrada, 1185)

    def quadro(self, t):
        tela = self.fundo_topo.copy()
        i, seg = self._segmento(t)
        u = t - seg["inicio"]
        dur = seg["fim"] - seg["inicio"]
        if seg["tipo"] == "gancho":
            self._cena_gancho(tela, u)
        elif seg["tipo"] == "produto":
            self._cena_produto(tela, u, dur, seg["indice"])
        else:
            self._cena_cta(tela, u)

        if i > 0 and u < 0.09:
            flash = Image.new("RGBA", tela.size, (255, 255, 255, int(105 * (1 - u / 0.09))))
            tela.alpha_composite(flash)

        d = ImageDraw.Draw(tela)
        self._desenhar_barra_topo(d, t)
        self._desenhar_legenda(tela, t)
        return tela


def gerar_capa_reels(itens, texto_gancho, caminho_saida=CAPA_SAIDA):
    """Render a dedicated 1080x1920 Reels cover whose visuals sit inside the 1080x1080 center grid-safe zone."""
    img = textura_estudiotopo(W, H).convert("RGBA")

    d = ImageDraw.Draw(img)
    d.line([(60, 420), (W - 60, 420)], fill=(255, 255, 255, 28), width=2)
    d.line([(60, 1500), (W - 60, 1500)], fill=(255, 255, 255, 28), width=2)

    f_tag = fonte(34, "ui")
    selo_marca = selo_texto("BUG DAS PROMOS", f_tag, BRANCO, AZUL_MARCA + (255,), pad_x=28, pad_y=12, raio=22)
    tag_dir = "OFERTA DO DIA" if len(itens) == 1 else "TOP ACHADOS"
    selo_reels = selo_texto(tag_dir, f_tag, VERMELHO, BRANCO, pad_x=26, pad_y=12, raio=22)
    gap_topo = 18
    total_w_topo = selo_marca.width + gap_topo + selo_reels.width
    x_ini_topo = (W - total_w_topo) // 2
    compor(img, selo_marca, x_ini_topo, 456)
    compor(img, selo_reels, x_ini_topo + selo_marca.width + gap_topo, 456)

    f_tit = fonte(116 if len(itens) == 1 else 126, "display")
    linhas_tit = quebrar_linhas(texto_gancho.upper(), f_tit, 920, 2)
    img_tit = render_texto(linhas_tit, f_tit, BRANCO, stroke=8, espaco=8, max_w=940, max_h=205)
    compor_centro(img, img_tit, W / 2, 625)

    n = len(itens)
    if n == 1:
        it = itens[0]
        card_w, card_h = 540, 430
        card = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 0))
        dc = ImageDraw.Draw(card)
        dc.rounded_rectangle([(0, 0), (card_w - 1, card_h - 1)], radius=32, fill=BRANCO,
                             outline=(225, 232, 248, 255), width=4)
        foto = it["img"].copy()
        foto.thumbnail((card_w - 60, 280), Image.LANCZOS)
        card.paste(foto, ((card_w - foto.width) // 2, 24 + (280 - foto.height) // 2))
        dc.rounded_rectangle([(16, card_h - 110), (card_w - 16, card_h - 14)], radius=22, fill=(14, 24, 58, 255))
        img_p = render_texto([it["preco_novo"]], fonte(72, "display"), AMARELO, stroke=0, max_w=card_w - 64)
        compor_centro(card, img_p, card_w / 2, card_h - 62)
        compor_centro(img, card, W / 2, 995)

        badge_txt = f"-{it['desconto']:.0f}% OFF" if it["desconto"] >= 1 else "CUPOM"
        selo_off = selo_texto(badge_txt, fonte(44, "display"), VERMELHO, BRANCO, pad_x=22, pad_y=10, raio=20, borda=BRANCO)
        compor_centro(img, selo_off, W / 2 + card_w / 2 - 44, 790)
    else:
        card_w, card_h = 304, 410
        centros_x = [194, 540, 886] if n >= 3 else [355, 725]
        f_preco_capa = fonte(52, "display")
        f_off_capa = fonte(34, "display")

        for it, cx in zip(itens[:len(centros_x)], centros_x):
            card = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 0))
            dc = ImageDraw.Draw(card)
            dc.rounded_rectangle([(0, 0), (card_w - 1, card_h - 1)], radius=28, fill=BRANCO,
                                 outline=(225, 232, 248, 255), width=3)
            foto = it["img"].copy()
            foto.thumbnail((card_w - 36, 260), Image.LANCZOS)
            card.paste(foto, ((card_w - foto.width) // 2, 26 + (260 - foto.height) // 2))

            dc.rounded_rectangle([(12, card_h - 102), (card_w - 12, card_h - 12)], radius=20, fill=(14, 24, 58, 255))
            img_p = render_texto([it["preco_novo"]], f_preco_capa, AMARELO, stroke=0, max_w=card_w - 44)
            compor_centro(card, img_p, card_w / 2, card_h - 57)

            compor_centro(img, card, cx, 1008)

            badge_txt = f"-{it['desconto']:.0f}%" if it["desconto"] >= 1 else "CUPOM"
            selo_off = selo_texto(badge_txt, f_off_capa, VERMELHO, BRANCO, pad_x=18, pad_y=8, raio=16, borda=BRANCO)
            compor_centro(img, selo_off, cx + card_w / 2 - 42, 814)

    f_cta = fonte(62, "display")
    cta_capa = selo_texto("COMENTE 'LINK'", f_cta, AMARELO, (10, 16, 40, 255), pad_x=56, pad_y=18, raio=34)
    compor_centro(img, cta_capa, W / 2, 1345)

    img.convert("RGB").save(caminho_saida, quality=94)
    return caminho_saida


# ==========================================
# 10. VIDEO ASSEMBLY (single rotating background per Reel)
# ==========================================
def construir_fundo_por_cenas(linha_tempo):
    """Build one continuous 1080x(H-SPLIT) background track using a single daily-rotated clip."""
    videos = sorted(glob.glob(os.path.join(DIR_ASSETS, "bg", "*.mp4")))
    if not videos:
        print("   [WARN] No background video in assets/bg: using solid dark studio background.")
        return None

    alt_fundo = H - SPLIT
    dia = agora_brt().toordinal()
    clip = videos[dia % len(videos)]
    dur_clip = duracao_midia(clip) or 8.0
    dur_total = (linha_tempo[-1]["fim"] - linha_tempo[0]["inicio"]) + 0.10
    bg_sync = os.path.join(DIR_TMP, "bg_sync.mp4")

    if dur_clip >= dur_total * SPEED_BG + 0.10:
        vf = (
            f"setpts=PTS/{SPEED_BG:.3f},"
            f"scale={W}:{alt_fundo}:force_original_aspect_ratio=increase,"
            f"crop={W}:{alt_fundo},setsar=1,fps={FPS},format=yuv420p"
        )
        executar([
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", clip, "-t", f"{dur_total:.3f}",
            "-vf", vf, "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-r", str(FPS),
            bg_sync
        ])
        modo = "single-pass"
    else:
        # Smooth ping-pong boomerang avoids hard jump cuts when the clip is shorter than the Reel
        vf = (
            f"setpts=PTS/{SPEED_BG:.3f},"
            f"scale={W}:{alt_fundo}:force_original_aspect_ratio=increase,"
            f"crop={W}:{alt_fundo},setsar=1,fps={FPS},format=yuv420p,"
            f"split[a][b];[b]reverse[br];[a][br]concat=n=2:v=1:a=0,loop=-1:size=3000"
        )
        executar([
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", clip, "-vf", vf, "-t", f"{dur_total:.3f}",
            "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-r", str(FPS),
            bg_sync
        ])
        modo = "boomerang"

    print(f"   [INFO] Background video: {os.path.basename(clip)} ({modo}, {dur_total:.2f}s)")
    return bg_sync


def renderizar_video(renderizador, bg_sync, audio, duracao, saida):
    total_quadros = int(math.ceil(duracao * FPS))
    dur_video = total_quadros / FPS
    alt_fundo = H - SPLIT

    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W}x{LAYER_H}", "-r", str(FPS), "-i", "-"]
    if bg_sync and os.path.exists(bg_sync):
        cmd += ["-i", bg_sync]
    else:
        cmd += ["-f", "lavfi", "-i", f"color=c=0x090e1e:s={W}x{alt_fundo}:r={FPS}"]
    cmd += ["-i", audio]

    filtro = (
        f"color=c=black:s={W}x{H}:r={FPS}[base];"
        f"[1:v]setpts=PTS-STARTPTS,scale={W}:{alt_fundo}:force_original_aspect_ratio=increase,"
        f"crop={W}:{alt_fundo},setsar=1,fps={FPS}[bg];"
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


def renderizar_video_fullscreen(renderizador, audio, duracao, saida):
    """Pipe 1080x1920 RGBA studio frames straight to FFmpeg (used for single-product mode)."""
    total_quadros = int(math.ceil(duracao * FPS))
    dur_video = total_quadros / FPS
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
        "-i", audio,
        "-vf", "format=yuv420p",
        "-map", "0:v", "-map", "1:a",
        "-t", f"{dur_video:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-profile:v", "high", "-r", str(FPS), "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart", saida,
    ]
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
            raise RuntimeError(f"FFmpeg fullscreen render failed:\n{f.read()[-1200:]}")
    print(f"   [INFO] Rendered {total_quadros} fullscreen frames in {time.time() - inicio_render:.0f}s -> {saida}")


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
    eventos = [(0.0, "impact")]
    for i, seg in enumerate(linha_tempo):
        if i > 0:
            eventos.append((max(0.0, seg["inicio"] - 0.10), "whoosh"))
        if seg["tipo"] == "produto":
            eventos.append((seg["inicio"] + T_REVELACAO, "pop"))
    return eventos


# ==========================================
# 11. INSTAGRAM PUBLISHING
# ==========================================
def publicar_reels(caminho, legenda, caminho_capa=None):
    if not im.IG_ACCESS_TOKEN:
        return False, "IG_ACCESS_TOKEN not configured"
    ig_id = im.descobrir_ig_user_id(im.IG_ACCESS_TOKEN)
    if not ig_id:
        return False, "IG_USER_ID could not be resolved"
    media_url = im.upload_midia_publica_temporaria(caminho)
    if not media_url:
        return False, "Failed to host the video at a public URL"

    cover_url = None
    if caminho_capa and os.path.exists(caminho_capa):
        cover_url = im.upload_midia_publica_temporaria(caminho_capa)

    hosts = ["https://graph.facebook.com/v22.0", "https://graph.instagram.com/v22.0"]
    if im.IG_ACCESS_TOKEN.startswith("IG"):
        hosts.reverse()

    payload = {
        "media_type": "REELS",
        "video_url": media_url,
        "caption": legenda,
        "share_to_feed": "true",
        "access_token": im.IG_ACCESS_TOKEN,
    }
    if cover_url:
        payload["cover_url"] = cover_url
    else:
        payload["thumb_offset"] = "1000"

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

    try:
        pub = requests.post(f"{base_api}/{ig_id}/media_publish",
                            data={"creation_id": creation_id, "access_token": im.IG_ACCESS_TOKEN}, timeout=60).json()
        if pub.get("id"):
            return True, pub["id"]
        return False, pub.get("error", {}).get("message", str(pub))
    finally:
        im.limpar_uploads_temporarios_telegram()


# ==========================================
# 12. MAIN FLOW
# ==========================================
def executar_reels_diario():
    modo_ativo = REELS_MODE
    if modo_ativo == "auto":
        modo_ativo = "single" if (agora_brt().toordinal() % 2 == 0) else "top3"
    if modo_ativo not in ("single", "top3"):
        modo_ativo = "single"

    max_itens_modo = 1 if modo_ativo == "single" else MAX_ITENS
    min_itens_modo = 1 if modo_ativo == "single" else 2
    print(f"[INFO] Daily Reels engine started (mode={modo_ativo}).")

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
    itens = escolher_itens(candidatos, max_itens=max_itens_modo)
    if len(itens) < min_itens_modo:
        msg = f"[WARN] Only {len(itens)} high-appeal live-verified deals available today. Reels skipped."
        print(msg)
        notificar_admin("Reels diario nao publicado: poucas ofertas ativas com alto apelo hoje.")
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

    if modo_ativo == "single":
        renderizador = RenderizadorSingle(itens, linha_tempo, roteiro["texto_gancho"], duracao)
        renderizar_video_fullscreen(renderizador, audio_final, duracao, ARQUIVO_SAIDA)
    else:
        bg_sync = construir_fundo_por_cenas(linha_tempo)
        renderizador = Renderizador(itens, linha_tempo, roteiro["texto_gancho"], duracao)
        renderizar_video(renderizador, bg_sync, audio_final, duracao, ARQUIVO_SAIDA)

    gerar_capa_reels(itens, roteiro["texto_gancho"], CAPA_SAIDA)
    legenda = montar_legenda(roteiro, itens, voz)

    if DRY_RUN:
        print(f"[SUCCESS] Dry run finished: {ARQUIVO_SAIDA} + {CAPA_SAIDA} ({duracao:.1f}s)\n\n{legenda}")
        return

    ok, detalhe = publicar_reels(ARQUIVO_SAIDA, legenda, caminho_capa=CAPA_SAIDA)
    nomes = " | ".join(f"{it['nome_curto']} ({it['preco_novo']})" for it in itens)
    if ok:
        agora = agora_brt()
        ws.append_row([agora.strftime("%Y-%m-%d"), str(int(time.time())),
                       ",".join(str(it["linha"]) for it in itens), nomes, str(detalhe), voz])
        print(f"[SUCCESS] Reels published (ID: {detalhe}).")
        notificar_admin(f"Reels diario publicado no Instagram!\n\n{nomes}\nDuracao: {duracao:.0f}s | Voz: {voz}\nID: {detalhe}")
    else:
        print(f"[ERROR] Reels publishing failed: {detalhe}")
        notificar_admin(f"Falha ao publicar o Reels diario:\n{detalhe}")


if __name__ == "__main__":
    executar_reels_diario()
