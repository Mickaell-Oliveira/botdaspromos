import os
import re
import json
import time
import subprocess
from io import BytesIO
import requests
import gspread
from google.oauth2.service_account import Credentials
from google import genai
from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageEnhance

# ==========================================
# 1. CONFIGURAÇÕES GERAIS
# ==========================================
GEMINI_API_KEY = (os.getenv('GEMINI_API_KEY') or '').strip()
NOME_DA_PLANILHA = (os.getenv('NOME_DA_PLANILHA') or 'BugdasPromos').strip()
TELEGRAM_TOKEN = (os.getenv('TELEGRAM_TOKEN') or '').strip()
ADMIN_CHAT_ID = (os.getenv('ADMIN_CHAT_ID') or '5096433671').strip()
IG_ACCESS_TOKEN = (os.getenv('IG_ACCESS_TOKEN') or '').strip()
IG_USER_ID = (os.getenv('IG_USER_ID') or '').strip()
ELEVENLABS_API_KEY = (os.getenv('ELEVENLABS_API_KEY') or '').strip()
ELEVENLABS_VOICE_ID = (os.getenv('ELEVENLABS_VOICE_ID') or 'ycxdm1PRMs962FxyyuJ0').strip()
DESCONTO_MINIMO_PCT = 20.0
PRECO_MINIMO_INSTA = 80.0
INTERVALO_MINIMO_FEED_HORAS = 4.0     # Intervalo mínimo (4h) entre posts no Feed para distribuir ao longo do dia
MAX_POSTS_FEED_DIA = 0                # Feed focado no Reels diario; ofertas em foto vao apenas para os Stories
INTERVALO_MINIMO_STORY_MINUTOS = 25   # Intervalo mínimo entre envios no Instagram para não postar várias seguidas

TERMOS_BLOQUEADOS_INSTA = [
    'pilha', 'bateria cr', 'cr2032', 'aa ', 'aaa ', 'cartela', 'papel higienico', 'papel higiênico',
    'sabonete', 'shampoo', 'condicionador', 'desodorante', 'creme dental', 'pasta de dente',
    'escova de dente', 'fio dental', 'absorvente', 'fralda', 'lenço umedecido', 'lenco umedecido',
    'detergente', 'sabao', 'sabão', 'amaciante', 'desinfetante', 'agua sanitaria', 'água sanitária',
    'esponja', 'pano de prato', 'saco de lixo', 'ração', 'racao', 'petisco', 'areia higienica',
    'cabo usb', 'pelicula', 'película', 'capinha', 'adaptador', 'lampada', 'lâmpada', 'fita isolante',
    'extensao', 'extensão', 'filtro de linha', 'tomada', 'parafuso', 'prego', 'cola ', 'caderno',
    'caneta', 'lapis', 'lápis', 'borracha', 'papel sulfite', 'cueca', 'calcinha', 'meia ', 'meias ',
    'biscoito', 'bolacha', 'chocolate', 'cafe ', 'café ', 'azeite', 'leite', 'macarrao', 'macarrão',
    'arroz', 'feijao', 'feijão', 'suplemento', 'vitamina',
    'cortina', 'capa de cadeira', 'capas de cadeira', 'cozinha completa', 'guarda-roupa',
    'armario', 'armário', 'escrivaninha', 'mesa de escritorio', 'mesa de escritório', 'estante',
    'prateleira', 'tapete', 'jogo de cama', 'lencol', 'lençol', 'travesseiro', 'toalha'
]

PISOS_CATEGORIA_PRECO = [
    (["ar condicionado", "ar-condicionado", "split inverter"], 1100.0),
    (["geladeira", "refrigerador", "freezer", "lava e seca", "lava-loucas", "lava louças"], 1100.0),
    (["cozinha completa", "guarda-roupa", "armario de cozinha", "armário de cozinha", "sofa ", "sofá "], 900.0),
    (["lavadora de roupas", "maquina de lavar", "máquina de lavar", "fogao 4 bocas", "fogão 4 bocas", "fogao 5 bocas", "fogão 5 bocas"], 700.0),
    (["smart tv", "televisao", "televisão", "tv 50", "tv 55", "tv 65", "tv 43", "tv 32"], 650.0),
    (["notebook", "macbook", "playstation 5", "ps5", "xbox series", "nintendo switch"], 1200.0),
    (["iphone", "galaxy s2", "galaxy s3", "smartphone", "celular"], 550.0),
    (["placa de video", "placa de vídeo", "rtx ", "rx 6", "rx 7"], 700.0),
    (["micro-ondas", "microondas", "forno eletrico", "forno elétrico"], 280.0),
    (["air fryer", "fritadeira", "aspirador robo", "aspirador robô", "monitor"], 180.0),
]

TERMOS_ACESSORIO_OU_PECA = [
    "controle", "capa", "suporte", "filtro", "defletor", "peca", "peça", "cabo",
    "mangueira", "sensor", "placa fonte", "capacitor", "adesivo", "pelicula", "película",
    "protetor", "bolsa", "estojo", "case", "fonte carregador", "pilha", "bateria"
]

def validar_coerencia_produto_preco(titulo, preco_novo_val):
    if not titulo or preco_novo_val <= 0:
        return False, "Sem título ou preço"
    t_lower = str(titulo).lower()
    eh_acessorio = any(termo in t_lower for termo in TERMOS_ACESSORIO_OU_PECA)
    if not eh_acessorio:
        for palavras_cat, piso_minimo in PISOS_CATEGORIA_PRECO:
            if any(p in t_lower for p in palavras_cat):
                if preco_novo_val < piso_minimo:
                    return False, f"Preço inverossímil para a categoria (R$ {preco_novo_val:.2f} < R$ {piso_minimo:.0f})"
    return True, "OK"

def produto_elegivel_vitrine_insta(titulo, preco_novo_val):
    if not preco_novo_val or preco_novo_val < PRECO_MINIMO_INSTA:
        return False, f"Ticket abaixo de R$ {PRECO_MINIMO_INSTA:.0f}"
    ok_coerencia, motivo_coerencia = validar_coerencia_produto_preco(titulo, preco_novo_val)
    if not ok_coerencia:
        return False, motivo_coerencia
    t_lower = str(titulo).lower()
    for termo in TERMOS_BLOQUEADOS_INSTA:
        if termo in t_lower:
            return False, f"Categoria consumível/básica ({termo.strip()})"
    return True, "OK"

cliente_gemini = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else genai.Client()
HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0.0.0'}

# ==========================================
# 2. CONEXÃO COM GOOGLE SHEETS
# ==========================================
escopos = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive"
]

google_creds = (os.getenv("GOOGLE_CREDENTIALS") or "").strip()
if google_creds:
    credenciais = Credentials.from_service_account_info(json.loads(google_creds), scopes=escopos)
elif os.path.exists("credentials.json"):
    credenciais = Credentials.from_service_account_file("credentials.json", scopes=escopos)
else:
    raise FileNotFoundError("Credenciais do Google não encontradas! Defina a variável GOOGLE_CREDENTIALS ou mantenha o arquivo credentials.json.")

cliente_sheets = gspread.authorize(credenciais)
planilha = cliente_sheets.open(NOME_DA_PLANILHA).sheet1

COL_PRODUTO = 1
COL_PRECO_ANTIGO = 2
COL_PRECO_NOVO = 3
COL_STATUS_TG = 6
COL_CUPOM = 7
COL_CONDICAO = 8
COL_POSTAR_INSTA = 9
COL_FORMATO_INSTA = 10
COL_STATUS_INSTA = 11
COL_LEGENDA_INSTA = 12

CUPONS_INVALIDOS = {
    'NENHUM', 'VAZIO', 'SEM CUPOM', 'NAO', 'NÃO', 'NONE', 'NULL',
    'PRIME', 'NO APP', 'APP', 'PIX', 'NO PIX'
}

# ==========================================
# 3. VALIDAÇÃO DE PREÇO, DESIGN E VÍDEO
# ==========================================
def carregar_fonte(tamanho, negrito=True):
    caminhos = []
    if negrito:
        caminhos.append(os.path.join("assets", "fonts", "Montserrat-ExtraBold.ttf"))
        caminhos.append(os.path.join("assets", "fonts", "Anton-Regular.ttf"))
    caminhos.extend([
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if negrito else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf" if negrito else "C:/Windows/Fonts/arial.ttf"
    ])
    for caminho in caminhos:
        if os.path.exists(caminho):
            return ImageFont.truetype(caminho, tamanho)
    return ImageFont.load_default()

def quebrar_texto(texto, fonte, largura_max, draw):
    palavras = texto.split()
    linhas = []
    linha_atual = ""
    for p in palavras:
        teste = f"{linha_atual} {p}".strip()
        bbox = draw.textbbox((0, 0), teste, font=fonte)
        if (bbox[2] - bbox[0]) <= largura_max:
            linha_atual = teste
        else:
            if linha_atual:
                linhas.append(linha_atual)
            linha_atual = p
    if linha_atual:
        linhas.append(linha_atual)
    return linhas[:3]

def preco_para_float(valor_str):
    if not valor_str:
        return 0.0
    s = str(valor_str).replace("R$", "").replace(" ", "").strip()
    s = re.sub(r'[^\d.,]', '', s)
    if not s:
        return 0.0
    if ',' in s and '.' in s:
        s = s.replace('.', '').replace(',', '.')
    elif ',' in s:
        s = s.replace(',', '.')
    elif '.' in s:
        partes = s.split('.')
        if len(partes[-1]) == 3 and len(partes) > 1:
            s = s.replace('.', '')
    elif s.isdigit() and len(s) >= 3:
        # Normalizacao de centavos para valores numericos da planilha
        s = s[:-2] + "." + s[-2:]
    try:
        return float(s)
    except ValueError:
        return 0.0

def limpar_cupom(cupom_raw):
    if not cupom_raw:
        return ""
    c = str(cupom_raw).strip().upper()
    if c in CUPONS_INVALIDOS or len(c) < 3 or len(c) > 25:
        return ""
    for concorrente in ['ML', 'MELI', 'SHOPEE', 'MAGALU', 'ALI', 'KABUM']:
        if concorrente in c:
            return ""
    return c

def validar_oferta_para_publicacao(preco_antigo_raw, preco_novo_raw, cupom_raw):
    """Retorna (valida: bool, resumo: str, desconto_pct: float, cupom_limpo: str)."""
    p_antigo = preco_para_float(preco_antigo_raw)
    p_novo = preco_para_float(preco_novo_raw)
    cupom = limpar_cupom(cupom_raw)

    if p_novo <= 0:
        return False, "Preço promocional inválido", 0.0, ""

    desconto_pct = 0.0
    if p_antigo > p_novo:
        desconto_pct = ((p_antigo - p_novo) / p_antigo) * 100.0
        if desconto_pct >= 88.0:
            return False, f"Desconto irreal ({desconto_pct:.0f}%)", desconto_pct, cupom

    if desconto_pct >= DESCONTO_MINIMO_PCT:
        return True, f"🔥 {desconto_pct:.0f}% OFF", desconto_pct, cupom
    if cupom:
        return True, f"🎟️ Cupom {cupom}", desconto_pct, cupom

    return False, f"Desconto abaixo de {DESCONTO_MINIMO_PCT:.0f}% ({desconto_pct:.1f}%) e sem cupom válido", desconto_pct, ""

def formatar_preco(valor):
    """Garante R$, separador de milhar e centavos corretos."""
    val_float = preco_para_float(valor)
    if val_float <= 0:
        return ""
    inteiro = int(val_float)
    centavos = int(round((val_float - inteiro) * 100))
    inteiro_fmt = f"{inteiro:,}".replace(",", ".")
    return f"R$ {inteiro_fmt},{centavos:02d}"

def preco_para_fala(preco_formatado):
    """Converte 'R$ 1.749,90' em '1749 reais e 90 centavos' para pronúncia limpa no TTS."""
    val_float = preco_para_float(preco_formatado)
    if val_float <= 0:
        return preco_formatado
    reais = int(val_float)
    centavos = int(round((val_float - reais) * 100))
    if centavos > 0:
        return f"{reais} reais e {centavos} centavos"
    return f"{reais} reais"

def carregar_imagem_produto(url_img):
    """Carrega e higieniza imagem do produto a partir de URL HTTP ou caminho local."""
    try:
        if url_img and os.path.exists(str(url_img)):
            prod_img = Image.open(str(url_img)).convert("RGBA")
        else:
            resp = requests.get(url_img, headers=HEADERS, timeout=10)
            if resp.status_code != 200:
                return None
            prod_img = Image.open(BytesIO(resp.content)).convert("RGBA")
            larg_img, alt_img = prod_img.size
            if "media-amazon.com" not in str(url_img) and "images-amazon.com" not in str(url_img):
                prod_img = prod_img.crop((0, int(alt_img * 0.15), larg_img, alt_img))

        fundo_branco = Image.new("RGBA", prod_img.size, "WHITE")
        fundo_branco.paste(prod_img, (0, 0), prod_img)
        return fundo_branco.convert("RGB")
    except Exception as e:
        print(f"[WARN] Falha ao renderizar imagem do produto: {e}")
        return None

def desenhar_arte_clean(produto, preco_antigo, preco_novo, cupom, url_img, formato="FOTO", desconto_pct=0.0, caminho_saida="post_insta.jpg"):
    """Renderiza card editorial clean (alta conversão e grade organizada) em 1080x1080 ou 1080x1920."""
    largura = 1080
    altura = 1080 if formato == "FOTO" else 1920
    offset_y = 0 if formato == "FOTO" else 260

    cor_fundo = (243, 246, 252) if formato == "FOTO" else (13, 24, 62)
    img = Image.new("RGB", (largura, altura), color=cor_fundo)
    if formato != "FOTO":
        # Cartão central clean dentro do Story vertical mantendo margens seguras do app
        draw_bg = ImageDraw.Draw(img)
        draw_bg.rounded_rectangle([(32, offset_y), (largura - 32, offset_y + 1360)], radius=40, fill=(243, 246, 252))

    draw = ImageDraw.Draw(img)
    x_ini = 0 if formato == "FOTO" else 32
    x_fim = largura if formato == "FOTO" else (largura - 32)
    y_hdr = offset_y

    # 1. Barra superior azul marinho
    draw.rectangle([(x_ini + 24 if formato != "FOTO" else 0, y_hdr), (x_fim - 24 if formato != "FOTO" else largura, y_hdr + 112)], fill=(13, 24, 62))
    if formato != "FOTO":
        draw.rounded_rectangle([(x_ini, y_hdr), (x_fim, y_hdr + 112)], radius=36, fill=(13, 24, 62))
        draw.rectangle([(x_ini, y_hdr + 56), (x_fim, y_hdr + 112)], fill=(13, 24, 62))

    x_brand = x_ini + 56
    caminho_mascote = os.path.join("assets", "mascote.png")
    if os.path.exists(caminho_mascote):
        try:
            masc = Image.open(caminho_mascote).convert("RGBA").resize((74, 74), Image.Resampling.LANCZOS)
            mask = Image.new("L", (74, 74), 0)
            ImageDraw.Draw(mask).ellipse([(0, 0), (73, 73)], fill=255)
            img.paste(masc, (x_brand, y_hdr + 19), mask)
            x_brand += 92
        except Exception:
            pass

    f_marca = carregar_fonte(32, True)
    draw.text((x_brand, y_hdr + 38), "BUG DAS PROMOS", fill=(255, 255, 255), font=f_marca)

    f_tag = carregar_fonte(22, True)
    txt_tag = "ACHADO VERIFICADO"
    b_tag = draw.textbbox((0, 0), txt_tag, font=f_tag)
    w_tag = (b_tag[2] - b_tag[0]) + 32
    x_tag2 = x_fim - 48
    x_tag1 = x_tag2 - w_tag
    draw.rounded_rectangle([(x_tag1, y_hdr + 32), (x_tag2, y_hdr + 80)], radius=22, fill=(255, 210, 0))
    draw.text((x_tag1 + 16, y_hdr + 44), txt_tag, fill=(13, 24, 62), font=f_tag)

    # 2. Quadro branco elevado do produto
    card_x1, card_x2 = x_ini + 76, x_fim - 76
    card_y1 = y_hdr + 144
    card_h = 460 if formato == "FOTO" else 560
    card_y2 = card_y1 + card_h

    sombra = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(sombra).rounded_rectangle([(card_x1, card_y1 + 10), (card_x2, card_y2 + 10)], radius=34, fill=(13, 24, 62, 32))
    sombra = sombra.filter(ImageFilter.GaussianBlur(14))
    img_rgba = img.convert("RGBA")
    img_rgba.alpha_composite(sombra)
    img = img_rgba.convert("RGB")
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle([(card_x1, card_y1), (card_x2, card_y2)], radius=34, fill=(255, 255, 255), outline=(218, 226, 242), width=3)

    prod_img = carregar_imagem_produto(url_img)
    if prod_img is not None:
        prod_img.thumbnail(((card_x2 - card_x1) - 80, card_h - 60), Image.Resampling.LANCZOS)
        px = card_x1 + ((card_x2 - card_x1) - prod_img.width) // 2
        py = card_y1 + (card_h - prod_img.height) // 2
        img.paste(prod_img, (px, py))

    # Badge de desconto ou cupom no canto superior direito do quadro
    texto_badge = f"-{desconto_pct:.0f}% OFF" if desconto_pct >= DESCONTO_MINIMO_PCT else (f"CUPOM: {cupom}" if cupom else "OFERTA")
    cor_badge = (235, 35, 65) if desconto_pct >= DESCONTO_MINIMO_PCT else (18, 54, 155)
    f_badge = carregar_fonte(28, True)
    bb_b = draw.textbbox((0, 0), texto_badge, font=f_badge)
    bw = (bb_b[2] - bb_b[0]) + 38
    bh = 52
    bx2 = card_x2 - 22
    bx1 = bx2 - bw
    by1 = card_y1 + 22
    draw.rounded_rectangle([(bx1, by1), (bx2, by1 + bh)], radius=20, fill=cor_badge)
    draw.text((bx1 + 19, by1 + (bh - (bb_b[3] - bb_b[1])) // 2 - bb_b[1]), texto_badge, fill=(255, 255, 255), font=f_badge)

    # 3. Nome do Produto
    y_txt = card_y2 + 34
    f_prod = carregar_fonte(34, True)
    linhas_prod = quebrar_texto(produto, f_prod, (card_x2 - card_x1) - 20, draw)[:2]
    for linha in linhas_prod:
        bb_l = draw.textbbox((0, 0), linha, font=f_prod)
        lx = (largura - (bb_l[2] - bb_l[0])) / 2
        draw.text((lx, y_txt), linha, fill=(16, 26, 58), font=f_prod)
        y_txt += 44

    y_txt += 12 if len(linhas_prod) == 2 else 30

    # 4. Preço Antigo riscado
    if preco_antigo:
        f_ant = carregar_fonte(34, True)
        txt_ant = f"De {preco_antigo}"
        bb_ant = draw.textbbox((0, 0), txt_ant, font=f_ant)
        w_ant = bb_ant[2] - bb_ant[0]
        h_ant = bb_ant[3] - bb_ant[1]
        ax = (largura - w_ant) / 2
        draw.text((ax, y_txt), txt_ant, fill=(115, 128, 158), font=f_ant)
        my = y_txt + h_ant / 2 + bb_ant[1] + 4
        draw.line([(ax - 8, my), (ax + w_ant + 8, my)], fill=(230, 40, 65), width=4)
        y_txt += 48

    # 5. Preço Novo em pill amarela de alto contraste (auto-ajustável)
    tam_preco = 74
    f_por = carregar_fonte(36, True)
    while tam_preco > 46:
        f_novo = carregar_fonte(tam_preco, True)
        bb_por = draw.textbbox((0, 0), "POR ", font=f_por)
        bb_val = draw.textbbox((0, 0), preco_novo, font=f_novo)
        larg_tot = (bb_por[2] - bb_por[0]) + (bb_val[2] - bb_val[0])
        if larg_tot <= 780:
            break
        tam_preco -= 4

    bb_por = draw.textbbox((0, 0), "POR ", font=f_por)
    bb_val = draw.textbbox((0, 0), preco_novo, font=f_novo)
    larg_tot = (bb_por[2] - bb_por[0]) + (bb_val[2] - bb_val[0])
    alt_val = bb_val[3] - bb_val[1]
    pill_w = larg_tot + 88
    pill_h = alt_val + 44
    px1 = (largura - pill_w) / 2
    py1 = y_txt + 4
    draw.rounded_rectangle([(px1, py1), (px1 + pill_w, py1 + pill_h)], radius=26, fill=(255, 210, 0), outline=(13, 24, 62), width=4)
    tx = px1 + 44
    ty_val = py1 + (pill_h - alt_val) / 2 - bb_val[1]
    ty_por = ty_val + (alt_val - (bb_por[3] - bb_por[1])) * 0.72
    draw.text((tx, ty_por), "POR ", fill=(13, 24, 62), font=f_por)
    draw.text((tx + (bb_por[2] - bb_por[0]), ty_val), preco_novo, fill=(13, 24, 62), font=f_novo)

    y_cta = (altura - 92) if formato == "FOTO" else (y_hdr + 1235)
    f_cta = carregar_fonte(24, True)
    txt_cta = f"CUPOM {cupom.upper()}  |  LINK NO TELEGRAM DA BIO" if cupom else "ACESSE OS LINKS NO TELEGRAM (LINK NA BIO)"
    bb_c = draw.textbbox((0, 0), txt_cta, font=f_cta)
    cw = max(720, (bb_c[2] - bb_c[0]) + 64)
    cx1 = (largura - cw) / 2
    draw.rounded_rectangle([(cx1, y_cta), (cx1 + cw, y_cta + 56)], radius=28, fill=(13, 24, 62))
    draw.text(((largura - (bb_c[2] - bb_c[0])) / 2, y_cta + (56 - (bb_c[3] - bb_c[1])) / 2 - bb_c[1]), txt_cta, fill=(255, 255, 255), font=f_cta)

    img.save(caminho_saida, quality=95)
    return caminho_saida

def desenhar_arte(produto, preco_antigo, preco_novo, cupom, url_img, formato="FOTO", desconto_pct=0.0, caminho_saida="post_insta.jpg", estilo="auto"):
    usar_clean = (
        estilo == "clean"
        or (estilo == "auto" and formato == "FOTO" and (sum(ord(c) for c in str(produto)) % 3 != 0))
    )
    if usar_clean:
        return desenhar_arte_clean(
            produto, preco_antigo, preco_novo, cupom, url_img,
            formato=formato, desconto_pct=desconto_pct, caminho_saida=caminho_saida
        )

    largura = 1080
    altura = 1080 if formato == "FOTO" else 1920

    caminho_template = "FotoIG.jpg"
    if os.path.exists(caminho_template):
        template_base = Image.open(caminho_template).convert("RGB").resize((1080, 1080), Image.Resampling.LANCZOS)
        if formato == "FOTO":
            img = template_base
            offset_y_template = 0
        else:
            # Para STORY e VIDEO (1080x1920 - 9:16), cria fundo preenchido com o próprio template desfocado e escurecido,
            # colando a arte 1080x1080 centralizada sem espremer nem distorcer a imagem
            fundo_vertical = Image.open(caminho_template).convert("RGB").resize((1920, 1920), Image.Resampling.LANCZOS)
            fundo_vertical = fundo_vertical.crop((420, 0, 1500, 1920))
            fundo_vertical = fundo_vertical.filter(ImageFilter.GaussianBlur(radius=28))
            fundo_vertical = ImageEnhance.Brightness(fundo_vertical).enhance(0.55)
            img = fundo_vertical
            offset_y_template = 420
            img.paste(template_base, (0, offset_y_template))

        draw = ImageDraw.Draw(img)

        # 1. Foto do Produto dentro do quadro branco (margem segura da insignia '%' do mascote)
        area_prod_x1 = 415
        area_prod_x2 = 785
        area_prod_y1 = offset_y_template + 345
        area_prod_y2 = offset_y_template + 592
        larg_max_prod = area_prod_x2 - area_prod_x1
        alt_max_prod = area_prod_y2 - area_prod_y1

        prod_img = carregar_imagem_produto(url_img)
        if prod_img is not None:
            prod_img.thumbnail((larg_max_prod, alt_max_prod), Image.Resampling.LANCZOS)
            px = area_prod_x1 + (larg_max_prod - prod_img.width) // 2
            py = area_prod_y1 + (alt_max_prod - prod_img.height) // 2
            img.paste(prod_img, (px, py))

        # 2. Nome do Produto na base interna do quadro branco sem invadir o mascote
        f_prod = carregar_fonte(23, True)
        linhas_prod = quebrar_texto(produto, f_prod, 360, draw)[:2]
        y_prod = offset_y_template + (622 if len(linhas_prod) == 1 else 605)
        for linha in linhas_prod:
            bbox = draw.textbbox((0, 0), linha, font=f_prod)
            x_linha = area_prod_x1 + (larg_max_prod - (bbox[2] - bbox[0])) / 2
            draw.text((x_linha, y_prod), linha, fill=(20, 35, 90), font=f_prod)
            y_prod += 32

        # 3. Preco Antigo: alinhamento e centralizacao na area demarcada
        val_antigo_num = preco_antigo.replace("R$", "").strip() if preco_antigo else ""
        if val_antigo_num:
            f_antigo = carregar_fonte(38, True)
            bbox_ant = draw.textbbox((0, 0), val_antigo_num, font=f_antigo)
            larg_ant = bbox_ant[2] - bbox_ant[0]
            x_ant = max(412, 420 + (135 - larg_ant) / 2)
            y_ant = offset_y_template + 822
            draw.text((x_ant + 2, y_ant + 2), val_antigo_num, fill=(10, 25, 80), font=f_antigo)
            draw.text((x_ant, y_ant), val_antigo_num, fill=(255, 230, 230), font=f_antigo)
            meio_y = y_ant + (bbox_ant[3] - bbox_ant[1]) / 2 + 5
            draw.line([(x_ant - 5, meio_y), (x_ant + larg_ant + 5, meio_y)], fill=(255, 70, 70), width=4)

        # 4. Preço Novo em destaque acima da barra amarela ao lado de "POR: R$" (com trava anti-vazamento)
        val_novo_num = preco_novo.replace("R$", "").strip()
        x_novo = 626
        tamanho_fonte_novo = 78
        while tamanho_fonte_novo > 44:
            f_novo = carregar_fonte(tamanho_fonte_novo, True)
            bbox_novo = draw.textbbox((0, 0), val_novo_num, font=f_novo)
            larg_novo = bbox_novo[2] - bbox_novo[0]
            if x_novo + larg_novo <= 1042:
                break
            tamanho_fonte_novo -= 4

        f_novo = carregar_fonte(tamanho_fonte_novo, True)
        bbox_novo = draw.textbbox((0, 0), val_novo_num, font=f_novo)
        larg_novo = bbox_novo[2] - bbox_novo[0]
        y_novo = offset_y_template + int(884 + (78 - tamanho_fonte_novo) * 0.55)

        # Estende a barra amarela original do template (Y=970..992) com limite seguro da borda direita
        x_fim_preco = min(1050, int(x_novo + larg_novo + 12))
        if x_fim_preco > 825:
            larg_extensao = max(1, min(1050 - 810 - 20, x_fim_preco - 810))
            fatia_meio = template_base.crop((700, 970, 760, 992)).resize((larg_extensao, 22), Image.Resampling.LANCZOS)
            ponta_direita = template_base.crop((825, 970, 845, 992))
            img.paste(fatia_meio, (810, offset_y_template + 970))
            img.paste(ponta_direita, (810 + larg_extensao, offset_y_template + 970))
            draw = ImageDraw.Draw(img)

        # Sombra escura para dar o mesmo efeito 3D do template
        draw.text((x_novo + 4, y_novo + 4), val_novo_num, fill=(10, 25, 80), font=f_novo)
        draw.text((x_novo, y_novo), val_novo_num, fill=(255, 205, 0), font=f_novo)

        # 5. Badge de Cupom ou % OFF no canto superior direito do quadro branco
        texto_badge = f"CUPOM: {cupom.upper()}" if cupom else (f"-{desconto_pct:.0f}% OFF" if desconto_pct >= DESCONTO_MINIMO_PCT else "")
        if texto_badge:
            f_badge = carregar_fonte(24, True)
            bbox_b = draw.textbbox((0, 0), texto_badge, font=f_badge)
            larg_b = (bbox_b[2] - bbox_b[0]) + 36
            x_b2 = 778
            x_b1 = x_b2 - larg_b
            y_b1 = offset_y_template + 328
            y_b2 = y_b1 + 44
            draw.rounded_rectangle([(x_b1, y_b1), (x_b2, y_b2)], radius=18, fill=(230, 30, 50))
            draw.text((x_b1 + 18, y_b1 + 9), texto_badge, fill=(255, 255, 255), font=f_badge)

        img.save(caminho_saida, quality=95)
        return caminho_saida

    img = Image.new('RGB', (largura, altura), color=(30, 70, 190))
    draw = ImageDraw.Draw(img)

    offset_y = 60 if formato == "FOTO" else 220

    # 1. Topo: Selo "BUG DAS PROMOS"
    draw.rounded_rectangle([(80, offset_y), (440, offset_y + 70)], radius=35, fill=(255, 255, 255))
    f_selo = carregar_fonte(28, True)
    draw.text((110, offset_y + 18), "BUG DAS PROMOS", fill=(30, 70, 190), font=f_selo)

    f_semana = carregar_fonte(32, True if desconto_pct >= DESCONTO_MINIMO_PCT else False)
    subtitulo_topo = f"🔥 {desconto_pct:.0f}% DE DESCONTO" if desconto_pct >= DESCONTO_MINIMO_PCT else "oferta exclusiva"
    draw.text((460, offset_y + 15), subtitulo_topo, fill=(255, 200, 50) if desconto_pct >= DESCONTO_MINIMO_PCT else (255, 255, 255), font=f_semana)

    # 2. Quadro Branco Central para a Imagem
    caixa_y1 = offset_y + 110
    altura_caixa = 480 if formato == "FOTO" else 650
    caixa_y2 = caixa_y1 + altura_caixa
    draw.rounded_rectangle([(140, caixa_y1), (940, caixa_y2)], radius=40, fill=(255, 255, 255))

    try:
        resp = requests.get(url_img, headers=HEADERS, timeout=10)
        if resp.status_code == 200:
            prod_img = Image.open(BytesIO(resp.content)).convert("RGBA")
            larg_img, alt_img = prod_img.size
            if "media-amazon.com" not in str(url_img) and "images-amazon.com" not in str(url_img):
                prod_img = prod_img.crop((0, int(alt_img * 0.15), larg_img, alt_img))

            fundo_branco = Image.new("RGBA", prod_img.size, "WHITE")
            fundo_branco.paste(prod_img, (0, 0), prod_img)
            prod_img = fundo_branco.convert("RGB")

            prod_img.thumbnail((760, altura_caixa - 40), Image.Resampling.LANCZOS)
            px = (largura - prod_img.width) // 2
            py = caixa_y1 + (altura_caixa - prod_img.height) // 2
            img.paste(prod_img, (px, py))
    except Exception as e:
        print(f"[WARN] Falha ao renderizar imagem do produto: {e}")

    # 3. Nome do Produto
    y_texto = caixa_y2 + 45
    f_prod = carregar_fonte(36, False)
    linhas = quebrar_texto(produto, f_prod, 900, draw)
    for linha in linhas:
        bbox = draw.textbbox((0, 0), linha, font=f_prod)
        draw.text(((largura - (bbox[2] - bbox[0])) / 2, y_texto), linha, fill=(255, 255, 255), font=f_prod)
        y_texto += 45

    y_texto += 25

    # 4. Preço Antigo
    if preco_antigo:
        f_antigo = carregar_fonte(45, False)
        txt_antigo = f"de {preco_antigo}"
        bbox = draw.textbbox((0, 0), txt_antigo, font=f_antigo)
        x_ant = (largura - (bbox[2] - bbox[0])) / 2
        draw.text((x_ant, y_texto), txt_antigo, fill=(200, 210, 255), font=f_antigo)
        meio_y = y_texto + (bbox[3] - bbox[1]) / 2 + 5
        draw.line([(x_ant - 10, meio_y), (x_ant + (bbox[2] - bbox[0]) + 10, meio_y)], fill=(255, 255, 255), width=4)
        y_texto += 60

    # 5. Preço Novo Gigante e Laranja
    f_novo_menor = carregar_fonte(50, True)
    f_novo_maior = carregar_fonte(95, True)

    txt_por = "por "
    bbox_por = draw.textbbox((0, 0), txt_por, font=f_novo_menor)
    bbox_preco = draw.textbbox((0, 0), preco_novo, font=f_novo_maior)

    largura_total_preco = (bbox_por[2] - bbox_por[0]) + (bbox_preco[2] - bbox_preco[0])
    x_inicial_preco = (largura - largura_total_preco) / 2

    draw.text((x_inicial_preco, y_texto + 35), txt_por, fill=(255, 170, 50), font=f_novo_menor)
    draw.text((x_inicial_preco + (bbox_por[2] - bbox_por[0]), y_texto), preco_novo, fill=(255, 170, 50), font=f_novo_maior)
    y_texto += 120

    # 6. Cupom
    if cupom:
        f_cupom = carregar_fonte(30, True)
        txt_cupom = f"CUPOM: {cupom.upper()}"
        bbox = draw.textbbox((0, 0), txt_cupom, font=f_cupom)
        draw.text(((largura - (bbox[2] - bbox[0])) / 2, y_texto), txt_cupom, fill=(255, 255, 255), font=f_cupom)

    # 7. Rodapé (Foco no Telegram)
    rodape_y = altura - (70 if formato == "FOTO" else 200)
    f_cta = carregar_fonte(26, True)
    txt_cta = "🔗 ACESSE O GRUPO DO TELEGRAM NA BIO!"
    bbox = draw.textbbox((0, 0), txt_cta, font=f_cta)
    draw.text(((largura - (bbox[2] - bbox[0])) / 2, rodape_y), txt_cta, fill=(200, 210, 255), font=f_cta)

    img.save(caminho_saida, quality=95)
    return caminho_saida

def gerar_audio_narracao(texto_narracao, caminho_audio="locucao.mp3"):
    """
    Gera a narração com a voz escolhida do ElevenLabs (Otto / Robô Intimidating)
    com fallback automático para edge-tts caso a cota do ElevenLabs acabe.
    """
    texto_limpo = texto_narracao.replace('"', '').replace("'", "").replace("\n", " ").strip()

    # 1. Tenta gerar via ElevenLabs com a voz do Otto
    if ELEVENLABS_API_KEY:
        try:
            url_el = f"https://api.elevenlabs.io/v1/text-to-speech/{ELEVENLABS_VOICE_ID}"
            headers_el = {
                "Accept": "audio/mpeg",
                "Content-Type": "application/json",
                "xi-api-key": ELEVENLABS_API_KEY
            }
            payload_el = {
                "text": texto_limpo,
                "model_id": "eleven_multilingual_v2",
                "voice_settings": {
                    "stability": 0.55,
                    "similarity_boost": 0.85,
                    "style": 0.35,
                    "use_speaker_boost": True
                }
            }
            resp = requests.post(url_el, json=payload_el, headers=headers_el, timeout=30)
            if resp.status_code == 200 and len(resp.content) > 1000:
                with open(caminho_audio, "wb") as f:
                    f.write(resp.content)
                print("   [INFO] Audio gerado via ElevenLabs (Voz: Otto)!")
                return caminho_audio
            else:
                print(f"   [WARN] ElevenLabs ({resp.status_code}): {resp.text[:120]} — usando fallback...")
        except Exception as e:
            print(f"   [WARN] Falha no servico ElevenLabs: {e} — usando fallback...")

    # 2. Fallback: Edge-TTS neural
    try:
        subprocess.run([
            "edge-tts", "--voice", "pt-BR-FabioNeural",
            "--text", texto_limpo, "--write-media", caminho_audio
        ], check=True, timeout=30)
        return caminho_audio
    except Exception as e:
        print(f"   [WARN] Fallback TTS: ({e}), gerando áudio silencioso...")
        subprocess.run([
            "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-t", "7", "-q:a", "9", "-acodec", "libmp3lame", caminho_audio
        ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return caminho_audio

def gerar_reels_mp4(produto, preco_antigo, preco_novo, cupom, url_img, texto_narracao, desconto_pct=0.0):
    caminho_img = "frame_reels.jpg"
    caminho_audio = "locucao.mp3"
    caminho_video = "reels_final.mp4"

    desenhar_arte(produto, preco_antigo, preco_novo, cupom, url_img, formato="VIDEO", desconto_pct=desconto_pct, caminho_saida=caminho_img)

    texto_para_fala = texto_narracao
    if preco_novo and preco_novo in texto_para_fala:
        texto_para_fala = texto_para_fala.replace(preco_novo, preco_para_fala(preco_novo))

    gerar_audio_narracao(texto_para_fala, caminho_audio)

    subprocess.run([
        "ffmpeg", "-y", "-loop", "1", "-framerate", "30", "-i", caminho_img, "-i", caminho_audio,
        "-vf", "zoompan=z='min(zoom+0.0006,1.12)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=900:s=1080x1920:fps=30",
        "-c:v", "libx264", "-tune", "stillimage", "-c:a", "aac", "-b:a", "192k",
        "-pix_fmt", "yuv420p", "-shortest", caminho_video
    ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    return caminho_video

# ==========================================
# 4. TEXTOS COM IA E ENVIO PARA APROVAÇÃO
# ==========================================
MODELOS_GEMINI = ['gemini-3.8-flash-lite', 'gemini-3.8-flash']
MODELOS_INDISPONIVEIS = set()

def criar_textos_insta(produto, preco_antigo, preco_novo, cupom, condicao, instrucao_extra="", desconto_pct=0.0):
    obs = f"\nATENÇÃO - O DONO PEDIU ESTA ALTERAÇÃO: {instrucao_extra}" if instrucao_extra else ""
    preco_fala = preco_para_fala(preco_novo)
    prompt = f"""
    Você escreve copies diretas e naturais para a página de ofertas 'Bug das Promos' no Instagram.
    Produto: {produto}
    Preço Antigo: {preco_antigo}
    Preço Promoção: {preco_novo} ({desconto_pct:.0f}% OFF)
    Preço por extenso: {preco_fala}
    Cupom: {cupom} | Condição: {condicao}{obs}

    Regras para "legenda":
    - Primeira linha (até 115 caracteres, antes do '... mais') DEVE ser um gancho específico com preço ou queda real, sem parecer texto genérico de IA.
    - Máximo de 3 emojis na legenda inteira.
    - Inclua uma chamada curta pedindo para salvar o post ou mandar para quem precisa, e oriente clicar no link da BIO para entrar no grupo do Telegram.
    - NUNCA mencione envio de link por Direct, NUNCA peça para comentar palavra-chave e NUNCA coloque URL direta.
    - Finalize com 4 ou 5 hashtags misturando tags médias e de nicho em português.

    Regras para "narracao":
    - Máximo 16 palavras, natural e ágil, citando produto e preço ({preco_fala}) SEM falar porcentagem de desconto, chamando para o Telegram no link da bio.

    Retorne APENAS um JSON válido com estas 2 chaves:
    {{
        "legenda": "...",
        "narracao": "..."
    }}
    """
    for modelo in MODELOS_GEMINI:
        if modelo in MODELOS_INDISPONIVEIS:
            continue
        try:
            resp = cliente_gemini.models.generate_content(
                model=modelo,
                contents=prompt,
                config={'response_mime_type': 'application/json'}
            )
            return json.loads(resp.text.strip().replace('```json', '').replace('```', '').strip())
        except Exception:
            MODELOS_INDISPONIVEIS.add(modelo)
            continue

    bloco_de = f"De: {preco_antigo} -> " if preco_antigo else ""
    bloco_cupom = f"Cupom: {cupom}\n" if cupom else ""
    tag_off = f" ({desconto_pct:.0f}% OFF)" if desconto_pct >= DESCONTO_MINIMO_PCT else ""
    return {
        "legenda": f"{produto} caiu para {preco_novo}{tag_off} na Amazon!\n\n{bloco_de}Por: {preco_novo} {condicao}\n{bloco_cupom}\nSalva esse post para acompanhar o preço e entra no nosso grupo do Telegram pelo link da bio antes que acabe.\n\n#achadinhos #amazonbrasil #ofertasdodia #descontos",
        "narracao": f"{produto} caiu pra {preco_fala} hoje! Os links estão no Telegram, link na bio."
    }

def enviar_para_aprovacao_admin(indice_linha, formato, caminho_midia, legenda, resumo_val):
    teclado = {
        "inline_keyboard": [
            [
                {"text": "✅ Aprovar (Pronto)", "callback_data": f"aprovar_{indice_linha}"},
                {"text": "❌ Descartar", "callback_data": f"rejeitar_{indice_linha}"}
            ]
        ]
    }
    texto_msg = f"🎨 PRÉVIA INSTAGRAM (Linha {indice_linha}) | {formato} | {resumo_val}\n\n📝 Legenda:\n{legenda}\n\n💡 Para editar, clique em RESPONDER (Reply) a esta mensagem!"
    endpoint = "sendPhoto" if formato == "FOTO" else "sendVideo"
    campo = "photo" if formato == "FOTO" else "video"

    with open(caminho_midia, "rb") as f:
        resp = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{endpoint}",
            data={"chat_id": ADMIN_CHAT_ID, "caption": texto_msg[:1024], "reply_markup": json.dumps(teclado)},
            files={campo: f}
        ).json()
        return resp.get("result", {}).get("message_id")

# ==========================================
# 5. PUBLICAÇÃO NA API OFICIAL DA META (INSTAGRAM GRAPH API)
# ==========================================
def obter_url_midia_telegram(msg_telegram, formato):
    """
    Recupera a URL temporária direta do arquivo já enviado ao Telegram na prévia,
    permitindo que a API da Meta baixe a Foto ou Reels diretamente sem recriar do zero.
    """
    try:
        if not msg_telegram:
            return None
        file_id = None
        if formato == "VIDEO" and "video" in msg_telegram:
            file_id = msg_telegram["video"].get("file_id")
        elif "photo" in msg_telegram and msg_telegram["photo"]:
            file_id = msg_telegram["photo"][-1].get("file_id")

        if not file_id:
            return None

        r = requests.get(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getFile?file_id={file_id}", timeout=10).json()
        file_path = r.get("result", {}).get("file_path")
        if file_path:
            return f"https://api.telegram.org/file/bot{TELEGRAM_TOKEN}/{file_path}"
    except Exception as e:
        print(f"[WARN] Falha ao recuperar midia: {e}")
    return None

_ultimas_msgs_upload_tg = []

def limpar_uploads_temporarios_telegram():
    """Apaga mensagens temporarias usadas como hospedagem de midia no chat do admin."""
    if not TELEGRAM_TOKEN or not ADMIN_CHAT_ID or not _ultimas_msgs_upload_tg:
        return
    while _ultimas_msgs_upload_tg:
        msg_id = _ultimas_msgs_upload_tg.pop(0)
        try:
            requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/deleteMessage",
                data={"chat_id": ADMIN_CHAT_ID, "message_id": msg_id},
                timeout=8
            )
        except Exception:
            pass

def upload_midia_publica_temporaria(caminho_arquivo):
    """
    Faz upload temporário do arquivo local para gerar uma URL pública direta
    com Content-Type image/jpeg ou video/mp4 nativo aceito pela Graph API da Meta.
    """
    eh_video = str(caminho_arquivo).lower().endswith(".mp4")
    mime_type = "video/mp4" if eh_video else "image/jpeg"
    nome_arq = os.path.basename(caminho_arquivo)

    # 1. Host primário: Litterbox / Catbox (arquivos duram 1h, sem delete imediato e com Content-Type nativo)
    try:
        with open(caminho_arquivo, "rb") as f:
            r = requests.post(
                "https://litterbox.catbox.moe/resources/internals/api.php",
                data={"reqtype": "fileupload", "time": "1h"},
                files={"fileToUpload": (nome_arq, f, mime_type)},
                headers=HEADERS,
                timeout=30
            )
            if r.status_code == 200 and r.text.strip().startswith("http"):
                url_gerada = r.text.strip()
                print(f"   [INFO] Midia hospedada temporariamente (Litterbox): {url_gerada}")
                return url_gerada
    except Exception as e:
        print(f"   [WARN] Servico Litterbox: {e}")

    # 2. Fallback: Uguu.se (serve image/jpeg direto sem redirecionamento)
    try:
        with open(caminho_arquivo, "rb") as f:
            r = requests.post(
                "https://uguu.se/upload",
                files={"files[]": (nome_arq, f, mime_type)},
                headers=HEADERS,
                timeout=30
            ).json()
            files_list = r.get("files", [])
            if files_list and files_list[0].get("url"):
                url_gerada = files_list[0]["url"]
                print(f"   [INFO] Midia hospedada temporariamente (Uguu): {url_gerada}")
                return url_gerada
    except Exception as e:
        print(f"   [WARN] Servico Uguu: {e}")

    # 2.5 Fallback: tmpfiles.org (gera link direto /dl/ antes de recorrer ao Telegram CDN)
    try:
        with open(caminho_arquivo, "rb") as f:
            r = requests.post(
                "https://tmpfiles.org/api/v1/upload",
                files={"file": (nome_arq, f, mime_type)},
                headers=HEADERS,
                timeout=30
            ).json()
            url_tmp = r.get("data", {}).get("url", "")
            if url_tmp.startswith("http"):
                url_gerada = url_tmp.replace("tmpfiles.org/", "tmpfiles.org/dl/", 1)
                print(f"   [INFO] Midia hospedada temporariamente (Tmpfiles): {url_gerada}")
                return url_gerada
    except Exception as e:
        print(f"   [WARN] Servico Tmpfiles: {e}")

    # 3. Fallback: CDN Oficial do Telegram (mensagem silenciosa e removida apos publicacao)
    if TELEGRAM_TOKEN and ADMIN_CHAT_ID:
        try:
            endpoint = "sendVideo" if eh_video else "sendPhoto"
            campo = "video" if eh_video else "photo"
            with open(caminho_arquivo, "rb") as f:
                resp = requests.post(
                    f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{endpoint}",
                    data={"chat_id": ADMIN_CHAT_ID, "disable_notification": "true"},
                    files={campo: (nome_arq, f, mime_type)},
                    timeout=30
                ).json()
            msg_res = resp.get("result", {})
            if msg_res.get("message_id"):
                _ultimas_msgs_upload_tg.append(msg_res["message_id"])
            file_id = None
            if eh_video and "video" in msg_res:
                file_id = msg_res["video"].get("file_id")
            elif "photo" in msg_res and msg_res["photo"]:
                file_id = msg_res["photo"][-1].get("file_id")

            if file_id:
                r_file = requests.get(
                    f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getFile?file_id={file_id}",
                    timeout=10
                ).json()
                file_path = r_file.get("result", {}).get("file_path")
                if file_path:
                    url_gerada = f"https://api.telegram.org/file/bot{TELEGRAM_TOKEN}/{file_path}"
                    print(f"   [INFO] Midia hospedada via Telegram CDN: {url_gerada}")
                    return url_gerada
        except Exception as e:
            print(f"   [WARN] Telegram CDN: {e}")

    return None

def descobrir_ig_user_id(token):
    """
    Se IG_USER_ID não estiver configurado nos Secrets, tenta descobrir automaticamente
    a conta Instagram Business vinculada ao Token (via /me ou /me/accounts).
    """
    if IG_USER_ID:
        return IG_USER_ID
    try:
        # 1. Tenta via Facebook Login for Business (/me/accounts -> instagram_business_account)
        r = requests.get(
            "https://graph.facebook.com/v21.0/me/accounts",
            params={"fields": "instagram_business_account{id,username}", "access_token": token},
            timeout=10
        ).json()
        for page in r.get("data", []):
            ig_acc = page.get("instagram_business_account", {})
            if ig_acc.get("id"):
                return str(ig_acc["id"])

        # 2. Tenta via Instagram API with Instagram Login (graph.instagram.com/me)
        r_ig = requests.get(
            "https://graph.instagram.com/v21.0/me",
            params={"fields": "id,user_id,username", "access_token": token},
            timeout=10
        ).json()
        if r_ig.get("user_id") or r_ig.get("id"):
            return str(r_ig.get("user_id") or r_ig.get("id"))
    except Exception as e:
        print(f"[WARN] Falha ao resolver IG_USER_ID: {e}")
    return ""

def publicar_linha_no_instagram(linha_idx, msg_telegram=None):
    """
    Publica a Foto ou Reels aprovado diretamente no Instagram via Graph API oficial da Meta.
    """
    if not IG_ACCESS_TOKEN:
        return False, "Variável IG_ACCESS_TOKEN ainda não configurada nos Secrets do GitHub."

    ig_id = descobrir_ig_user_id(IG_ACCESS_TOKEN)
    if not ig_id:
        return False, "Não foi possível identificar o IG_USER_ID. Adicione IG_USER_ID nos Secrets do GitHub."

    try:
        vals = planilha.row_values(linha_idx)
        produto = vals[0] if len(vals) > 0 else ""
        preco_antigo = formatar_preco(vals[1] if len(vals) > 1 else "")
        preco_novo = formatar_preco(vals[2] if len(vals) > 2 else "")
        url_img = vals[4] if len(vals) > 4 else ""
        cupom = limpar_cupom(vals[6] if len(vals) > 6 else "")
        condicao = vals[7] if len(vals) > 7 else ""
        formato = (vals[9] if len(vals) > 9 else "FOTO").strip().upper()
        legenda = vals[11] if len(vals) > 11 else ""

        _, _, desconto_pct, _ = validar_oferta_para_publicacao(preco_antigo, preco_novo, cupom)

        if not legenda:
            textos = criar_textos_insta(produto, preco_antigo, preco_novo, cupom, condicao, desconto_pct=desconto_pct)
            legenda = textos["legenda"]

        # 1. Obtém URL pública da mídia (direto do arquivo da prévia no Telegram ou regerando)
        media_url = obter_url_midia_telegram(msg_telegram, formato)
        if not media_url:
            if formato == "VIDEO":
                textos = criar_textos_insta(produto, preco_antigo, preco_novo, cupom, condicao, desconto_pct=desconto_pct)
                caminho = gerar_reels_mp4(produto, preco_antigo, preco_novo, cupom, url_img, textos["narracao"], desconto_pct=desconto_pct)
            else:
                caminho = desenhar_arte(produto, preco_antigo, preco_novo, cupom, url_img, formato="FOTO", desconto_pct=desconto_pct)
            media_url = upload_midia_publica_temporaria(caminho)

        if not media_url:
            return False, "Falha ao gerar URL pública da mídia para envio à Meta."

        # Detecta o host da API conforme o tipo de token e tenta o alternativo se necessário
        hosts_api = [
            "https://graph.facebook.com/v21.0",
            "https://graph.instagram.com/v21.0"
        ] if not IG_ACCESS_TOKEN.startswith("IG") else [
            "https://graph.instagram.com/v21.0",
            "https://graph.facebook.com/v21.0"
        ]

        # 2. Cria o Container de Mídia na Meta
        payload_container = {
            "caption": legenda,
            "access_token": IG_ACCESS_TOKEN
        }
        if formato == "VIDEO":
            payload_container["media_type"] = "REELS"
            payload_container["video_url"] = media_url
            payload_container["share_to_feed"] = "true"
        else:
            payload_container["image_url"] = media_url

        r_cont = None
        base_api = ""
        erros_detalhados = []
        for host in hosts_api:
            resp_raw = requests.post(f"{host}/{ig_id}/media", data=payload_container, timeout=30)
            try:
                resp = resp_raw.json()
            except Exception:
                resp = {"raw": resp_raw.text}

            if isinstance(resp, dict) and "id" in resp:
                r_cont = resp
                base_api = host
                break
            else:
                msg_err = resp.get("error", {}).get("message") if isinstance(resp, dict) and "error" in resp else str(resp)
                erros_detalhados.append(f"{host}: {msg_err}")

        if not r_cont or "id" not in r_cont:
            detalhe_str = " | ".join(erros_detalhados) if erros_detalhados else "Nenhuma resposta da Meta"
            return False, f"Erro ao criar container na Meta: {detalhe_str}"

        creation_id = r_cont["id"]
        print(f"   [INFO] Container Instagram criado ({creation_id}). Aguardando processamento...")

        # 3. Aguarda o processamento do container (especialmente para Reels/Vídeos)
        for _ in range(12):
            time.sleep(5)
            r_status = requests.get(
                f"{base_api}/{creation_id}",
                params={"fields": "status_code,status", "access_token": IG_ACCESS_TOKEN},
                timeout=15
            ).json()
            status_code = r_status.get("status_code", "")
            if status_code == "FINISHED" or (formato == "FOTO" and not status_code):
                break
            if status_code == "ERROR":
                return False, f"A Meta rejeitou o processamento da mídia: {r_status}"

        # 4. Publica efetivamente no Feed/Reels
        r_pub = requests.post(
            f"{base_api}/{ig_id}/media_publish",
            data={"creation_id": creation_id, "access_token": IG_ACCESS_TOKEN},
            timeout=30
        ).json()

        if "id" in r_pub:
            return True, r_pub["id"]
        else:
            erro_pub = r_pub.get("error", {}).get("message", str(r_pub))
            return False, f"Erro ao publicar container: {erro_pub}"

    except Exception as e:
        return False, str(e)
    finally:
        limpar_uploads_temporarios_telegram()

def publicar_story_no_instagram(produto, preco_antigo, preco_novo, cupom, url_img, desconto_pct=0.0):
    """
    Publica uma oferta nos Stories do Instagram (formato 9:16 vertical).
    Ideal para dar vazão a todas as ofertas postadas no Telegram sem poluir nem canibalizar o Feed.
    """
    if not IG_ACCESS_TOKEN:
        return False, "Sem IG_ACCESS_TOKEN configurado"

    ig_id = descobrir_ig_user_id(IG_ACCESS_TOKEN)
    if not ig_id:
        return False, "Sem IG_USER_ID identificado"

    try:
        caminho_story = f"story_{int(time.time())}.jpg"
        desenhar_arte(
            produto, preco_antigo, preco_novo, cupom, url_img,
            formato="STORY", desconto_pct=desconto_pct, caminho_saida=caminho_story
        )
        media_url = upload_midia_publica_temporaria(caminho_story)
        if not media_url:
            return False, "Falha no upload da mídia do Story"

        hosts_api = [
            "https://graph.facebook.com/v21.0",
            "https://graph.instagram.com/v21.0"
        ] if not IG_ACCESS_TOKEN.startswith("IG") else [
            "https://graph.instagram.com/v21.0",
            "https://graph.facebook.com/v21.0"
        ]

        payload_story = {
            "media_type": "STORIES",
            "image_url": media_url,
            "access_token": IG_ACCESS_TOKEN
        }

        r_cont = None
        base_api = ""
        erros_detalhados = []
        for host in hosts_api:
            resp_raw = requests.post(f"{host}/{ig_id}/media", data=payload_story, timeout=30)
            try:
                resp = resp_raw.json()
            except Exception:
                resp = {"raw": resp_raw.text}

            if isinstance(resp, dict) and "id" in resp:
                r_cont = resp
                base_api = host
                break
            else:
                msg_err = resp.get("error", {}).get("message") if isinstance(resp, dict) and "error" in resp else str(resp)
                erros_detalhados.append(f"{host}: {msg_err}")

        if not r_cont or "id" not in r_cont:
            detalhe_str = " | ".join(erros_detalhados) if erros_detalhados else "Nenhuma resposta da Meta"
            return False, f"Erro ao criar container de Story: {detalhe_str}"

        creation_id = r_cont["id"]
        time.sleep(3)

        r_pub = requests.post(
            f"{base_api}/{ig_id}/media_publish",
            data={"creation_id": creation_id, "access_token": IG_ACCESS_TOKEN},
            timeout=30
        ).json()

        if "id" in r_pub:
            print(f"   [SUCCESS] Story publicado no Instagram (ID: {r_pub['id']})")
            return True, r_pub["id"]
        else:
            return False, r_pub.get("error", {}).get("message", str(r_pub))
    except Exception as e:
        return False, str(e)
    finally:
        limpar_uploads_temporarios_telegram()

def verificar_janelas_instagram(registros):
    """
    Calcula o estado de distribuição do Instagram:
    - Feed: máximo de MAX_POSTS_FEED_DIA (3) por dia (fuso BRT) e intervalo mínimo de INTERVALO_MINIMO_FEED_HORAS (4h) entre posts.
    - Geral/Stories: intervalo mínimo de INTERVALO_MINIMO_STORY_MINUTOS (25 min) entre envios para não subir várias promoções seguidas.
    """
    agora = time.time()
    dia_brt_atual = int((agora - 3 * 3600) // 86400)
    ts_feed = []
    ts_todos = []

    for l in registros:
        st = str(l.get('Status_Insta', '')).strip().lower()
        for m in re.finditer(r'publicado em (\d+)', st):
            t = int(m.group(1))
            ts_feed.append(t)
            ts_todos.append(t)
        for m in re.finditer(r'story (?:publicado )?em (\d+)', st):
            t = int(m.group(1))
            ts_todos.append(t)

    ultimo_feed = max(ts_feed, default=0)
    ultimo_envio = max(ts_todos, default=0)
    posts_feed_hoje = sum(1 for t in ts_feed if int((t - 3 * 3600) // 86400) == dia_brt_atual)

    horas_desde_feed = (agora - ultimo_feed) / 3600.0 if ultimo_feed else 999.0
    minutos_desde_envio = (agora - ultimo_envio) / 60.0 if ultimo_envio else 999.0

    pode_feed = (posts_feed_hoje < MAX_POSTS_FEED_DIA) and (horas_desde_feed >= INTERVALO_MINIMO_FEED_HORAS)
    pode_story = minutos_desde_envio >= INTERVALO_MINIMO_STORY_MINUTOS

    return {
        "pode_feed": pode_feed,
        "pode_story": pode_story,
        "posts_feed_hoje": posts_feed_hoje,
        "horas_desde_feed": horas_desde_feed,
        "minutos_desde_envio": minutos_desde_envio,
    }

# ==========================================
# 6. LEITURA DE CLIQUES E PEDIDOS DE EDIÇÃO
# ==========================================
def responder_callback(cb_id, texto="Comando registrado!"):
    try:
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/answerCallbackQuery",
            json={"callback_query_id": cb_id, "text": texto},
            timeout=5
        )
    except Exception:
        pass

def atualizar_botoes_mensagem(cb, texto_status):
    try:
        if "message" in cb:
            chat_id = cb["message"]["chat"]["id"]
            msg_id = cb["message"]["message_id"]
            requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/editMessageReplyMarkup",
                json={
                    "chat_id": chat_id,
                    "message_id": msg_id,
                    "reply_markup": {
                        "inline_keyboard": [[
                            {"text": texto_status, "callback_data": "noop"}
                        ]]
                    }
                },
                timeout=5
            )
    except Exception:
        pass

def interpretar_e_aplicar_sugestao_admin(linha_idx, texto_sugestao):
    try:
        linha_atual = planilha.row_values(linha_idx)
        prod_atual = linha_atual[0] if len(linha_atual) > 0 else ""
        antigo_atual = linha_atual[1] if len(linha_atual) > 1 else ""
        novo_atual = linha_atual[2] if len(linha_atual) > 2 else ""
        cupom_atual = linha_atual[6] if len(linha_atual) > 6 else ""

        prompt = f"""
        O administrador do canal de ofertas pediu uma alteração nesta oferta (Linha {linha_idx}):
        Mensagem do Admin: "{texto_sugestao}"

        Dados atuais da oferta na planilha:
        - Produto: {prod_atual}
        - Preço Antigo: {antigo_atual}
        - Preço Novo: {novo_atual}
        - Cupom: {cupom_atual}

        Retorne APENAS um JSON válido com os campos que devem ser alterados (ou null se não for para alterar):
        {{
            "novo_produto": "Novo nome limpo do produto ou null",
            "novo_preco_antigo": "Novo preco antigo formatado ou null (apenas números e vírgula, ex: 149,90)",
            "novo_preco_novo": "Novo preco promocional formatado ou null (apenas números e vírgula, ex: 99,90)",
            "novo_cupom": "Novo cupom ou null",
            "descartar": false,
            "resumo_mudancas": "Uma frase curta e objetiva em português confirmando o que foi alterado"
        }}
        """
        dados = None
        for modelo in MODELOS_GEMINI:
            if modelo in MODELOS_INDISPONIVEIS:
                continue
            try:
                resp = cliente_gemini.models.generate_content(
                    model=modelo,
                    contents=prompt,
                    config={'response_mime_type': 'application/json'}
                )
                dados = json.loads(resp.text.strip().replace('```json', '').replace('```', '').strip())
                break
            except Exception:
                MODELOS_INDISPONIVEIS.add(modelo)
                continue

        if not dados:
            txt_l = texto_sugestao.lower()
            dados = {
                "novo_produto": None,
                "novo_preco_antigo": None,
                "novo_preco_novo": None,
                "novo_cupom": None,
                "descartar": any(p in txt_l for p in ["descart", "rejeit", "apaga", "exclui", "remove"]),
                "resumo_mudancas": f"Ajuste aplicado via comando: {texto_sugestao}"
            }
            m_preco = re.search(r'(\d{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2})', texto_sugestao)
            if m_preco:
                if "antigo" in txt_l:
                    dados["novo_preco_antigo"] = m_preco.group(1)
                else:
                    dados["novo_preco_novo"] = m_preco.group(1)
            m_cupom = re.search(r'cupom\s+([A-Z0-9]{3,20})', texto_sugestao, re.IGNORECASE)
            if m_cupom:
                dados["novo_cupom"] = m_cupom.group(1).upper()

        if dados.get("descartar"):
            planilha.update_cell(linha_idx, COL_STATUS_TG, "Descartado")
            planilha.update_cell(linha_idx, COL_STATUS_INSTA, "Descartado")
            requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
                data={"chat_id": ADMIN_CHAT_ID, "text": f"❌ Linha {linha_idx} descartada conforme seu pedido!"}
            )
            return

        mudou = False
        if dados.get("novo_produto"):
            planilha.update_cell(linha_idx, COL_PRODUTO, str(dados["novo_produto"]).strip())
            mudou = True
        if dados.get("novo_preco_antigo"):
            planilha.update_cell(linha_idx, COL_PRECO_ANTIGO, str(dados["novo_preco_antigo"]).strip())
            mudou = True
        if dados.get("novo_preco_novo"):
            planilha.update_cell(linha_idx, COL_PRECO_NOVO, str(dados["novo_preco_novo"]).strip())
            mudou = True
        if dados.get("novo_cupom") is not None:
            planilha.update_cell(linha_idx, COL_CUPOM, str(dados["novo_cupom"]).strip().upper())
            mudou = True

        planilha.update_cell(linha_idx, COL_STATUS_TG, "")
        planilha.update_cell(linha_idx, COL_STATUS_INSTA, "Aguardando Geracao")

        msg_feedback = dados.get("resumo_mudancas") or "Valores atualizados na planilha."
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            data={"chat_id": ADMIN_CHAT_ID, "text": f"✏️ Linha {linha_idx} atualizada!\n{msg_feedback}\n\n🔄 As prévias serão recriadas automaticamente com os novos dados."}
        )
    except Exception as e:
        print(f"[ERROR] Falha ao interpretar comando do administrador: {e}")
        planilha.update_cell(linha_idx, COL_STATUS_INSTA, f"Regerar|{texto_sugestao}")
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            data={"chat_id": ADMIN_CHAT_ID, "text": f"🔄 Pedido registrado para refazer a Linha {linha_idx}..."}
        )

def verificar_respostas_do_admin():
    try:
        updates = requests.get(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates", timeout=10).json().get("result", [])
        maior_id = 0
        for up in updates:
            maior_id = max(maior_id, up["update_id"])
            if "callback_query" in up:
                cb = up["callback_query"]
                data = str(cb.get("data", "")).strip()
                cb_id = cb.get("id")

                match_linha = re.search(r'(\d+)$', data)
                if not match_linha:
                    responder_callback(cb_id, "Comando concluído")
                    continue
                linha = int(match_linha.group(1))

                if "aprovar_tg" in data:
                    responder_callback(cb_id, "🚀 Aprovado para o canal!")
                    atualizar_botoes_mensagem(cb, "✅ PUBLICADO NO CANAL")
                    planilha.update_cell(linha, COL_STATUS_TG, "Aprovado")
                    requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage", data={"chat_id": ADMIN_CHAT_ID, "text": f"✅ Linha {linha} APROVADA para o Canal do Telegram!"})
                elif "rejeitar_tg" in data:
                    responder_callback(cb_id, "❌ Descartado do canal!")
                    atualizar_botoes_mensagem(cb, "❌ DESCARTADO DO CANAL")
                    planilha.update_cell(linha, COL_STATUS_TG, "Descartado")
                    requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage", data={"chat_id": ADMIN_CHAT_ID, "text": f"❌ Linha {linha} DESCARTADA do Canal!"})
                elif "aprovar" in data:
                    responder_callback(cb_id, "✅ Aprovado! Publicando no Instagram...")
                    atualizar_botoes_mensagem(cb, "⏳ PUBLICANDO NO INSTAGRAM...")
                    planilha.update_cell(linha, COL_STATUS_INSTA, "Aprovado")
                    sucesso_ig, detalhe_ig = publicar_linha_no_instagram(linha, cb.get("message"))
                    if sucesso_ig:
                        atualizar_botoes_mensagem(cb, "✅ PUBLICADO NO INSTAGRAM")
                        planilha.update_cell(linha, COL_STATUS_INSTA, "Publicado")
                        requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage", data={"chat_id": ADMIN_CHAT_ID, "text": f"🎉 Linha {linha} PUBLICADA com sucesso no Instagram! (ID: {detalhe_ig})"})
                    else:
                        requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage", data={"chat_id": ADMIN_CHAT_ID, "text": f"⚠️ Linha {linha} aprovada, mas houve um aviso ao publicar na API do Instagram:\n{detalhe_ig}"})
                elif "rejeitar" in data:
                    responder_callback(cb_id, "❌ Descartado do Instagram!")
                    atualizar_botoes_mensagem(cb, "❌ DESCARTADO DO INSTAGRAM")
                    planilha.update_cell(linha, COL_STATUS_INSTA, "Descartado")
                    requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage", data={"chat_id": ADMIN_CHAT_ID, "text": f"❌ Linha {linha} (Instagram) DESCARTADA!"})

            elif "message" in up and "reply_to_message" in up["message"]:
                msg = up["message"]
                caption_original = msg["reply_to_message"].get("caption", "") or msg["reply_to_message"].get("text", "")
                match = re.search(r"Linha\s*(\d+)", caption_original)
                if match and msg.get("text"):
                    linha = int(match.group(1))
                    print(f"[INFO] Instrucao recebida para Linha {linha}: {msg['text']}")
                    interpretar_e_aplicar_sugestao_admin(linha, msg['text'])

        if maior_id > 0:
            requests.get(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates?offset={maior_id + 1}", timeout=5)
    except Exception as e:
        print(f"[WARN] Falha ao consultar respostas do administrador: {e}")

# ==========================================
# 6. FLUXO PRINCIPAL
# ==========================================
def processar_fila_instagram():
    verificar_respostas_do_admin()
    print("[INFO] Verificando fila de publicacao do Instagram...")
    registros = planilha.get_all_records(numericise_ignore=['all'])
    estado_insta = verificar_janelas_instagram(registros)
    gerados = 0
    publicou_neste_ciclo = False

    # Percorre da linha mais recente (final da planilha) para a mais antiga, garantindo sempre ofertas frescas
    itens_planilha = list(enumerate(registros, start=2))

    # Expurgo de status legados expirados para manter a vitrine do Feed atualizada
    agora_limpeza = time.time()
    for indice_l, linha_l in itens_planilha:
        st_l = str(linha_l.get('Status_Insta', '')).strip()
        if "aguardando janela feed" in st_l.lower():
            m_ts = re.search(r'(\d{10})', st_l)
            ts_item = int(m_ts.group(1)) if m_ts else 0
            if (agora_limpeza - ts_item) > 7200:
                novo_st = f"Story Publicado em {ts_item}" if ts_item else "Story Publicado"
                planilha.update_cell(indice_l, COL_STATUS_INSTA, novo_st)
                linha_l['Status_Insta'] = novo_st

    for indice, linha in reversed(itens_planilha):
        postar_insta = str(linha.get('Postar_Insta', '')).upper()
        status = str(linha.get('Status_Insta', '')).strip()

        # 1. Linhas aprovadas manualmente pelo Admin (ex: Vídeos/Reels)
        if status == "Aprovado" and IG_ACCESS_TOKEN:
            if not estado_insta["pode_feed"]:
                if estado_insta["posts_feed_hoje"] >= MAX_POSTS_FEED_DIA:
                    print(f"   [INFO] Limite diario atingido ({estado_insta['posts_feed_hoje']}/{MAX_POSTS_FEED_DIA} posts no Feed hoje). Linha {indice} aguarda próximo ciclo.")
                else:
                    espera_min = max(1, int((INTERVALO_MINIMO_FEED_HORAS - estado_insta["horas_desde_feed"]) * 60))
                    print(f"   [INFO] Controle de cadencia de Feed: Último post foi há {estado_insta['horas_desde_feed']:.1f}h. Aguardando {espera_min} min (intervalo de {INTERVALO_MINIMO_FEED_HORAS:.0f}h).")
                continue

            print(f"[INFO] Publicando Linha {indice} aprovada no Feed do Instagram...")
            ok_ig, msg_ig = publicar_linha_no_instagram(indice)
            if ok_ig:
                agora_ts = int(time.time())
                planilha.update_cell(indice, COL_STATUS_INSTA, f"Publicado em {agora_ts}")
                print(f"   [SUCCESS] Linha {indice} publicada no Feed do Instagram (ID: {msg_ig})!")
                publicou_neste_ciclo = True
                break
            else:
                print(f"   [ERROR] Falha ao publicar Linha {indice}: {msg_ig}")
            continue

        if (postar_insta == "SIM" and status in ["", "Aguardando Geracao"]) or status.startswith("Regerar"):
            produto = str(linha.get('Produto', '')).strip()
            if not produto:
                continue

            # Valida se a oferta cumpre a regra de >= 20% OFF ou Cupom válido
            valida, resumo_val, desconto_pct, cupom_limpo = validar_oferta_para_publicacao(
                linha.get('Preco_Antigo', ''),
                linha.get('Preco_Novo', ''),
                linha.get('Cupom', '')
            )

            if not valida:
                print(f"[INFO] Linha {indice} ({produto}) descartada do Instagram: {resumo_val}")
                planilha.update_cell(indice, COL_STATUS_INSTA, f"Descartado: {resumo_val}")
                continue

            # Trava de Curadoria da Vitrine do Instagram (>= R$ 80,00 e sem consumíveis/miudezas)
            preco_novo_float = preco_para_float(linha.get('Preco_Novo', ''))
            elegivel_vitrine, motivo_vitrine = produto_elegivel_vitrine_insta(produto, preco_novo_float)
            if not elegivel_vitrine and not status.startswith("Regerar"):
                print(f"[INFO] Linha {indice} ({produto}) ignorada na vitrine do Instagram: {motivo_vitrine}")
                planilha.update_cell(indice, COL_POSTAR_INSTA, "NAO")
                planilha.update_cell(indice, COL_STATUS_INSTA, f"Ignorado: {motivo_vitrine}")
                continue

            preco_antigo = formatar_preco(str(linha.get('Preco_Antigo', '')))
            preco_novo = formatar_preco(str(linha.get('Preco_Novo', '')))
            condicao = str(linha.get('Condicao', ''))
            url_img = str(linha.get('Imagem_URL', ''))
            formato_linha = str(linha.get('Formato_Insta', 'FOTO')).strip().upper()
            inst_extra = status.split("|")[1] if "|" in status else ""

            # ----------------------------------------------------
            # CASO A: VÍDEO (REELS) -> Envia para Aprovação do Admin
            # ----------------------------------------------------
            if formato_linha == "VIDEO":
                try:
                    print(f"[INFO] Gerando criativo de video (Reels) da Linha {indice}: {produto} ({resumo_val})")
                    textos = criar_textos_insta(produto, preco_antigo, preco_novo, cupom_limpo, condicao, inst_extra, desconto_pct=desconto_pct)
                    legenda = textos['legenda']

                    caminho_midia = gerar_reels_mp4(produto, preco_antigo, preco_novo, cupom_limpo, url_img, textos['narracao'], desconto_pct=desconto_pct)
                    msg_id = enviar_para_aprovacao_admin(indice, "VIDEO", caminho_midia, legenda, resumo_val)
                    if msg_id:
                        planilha.update_cell(indice, COL_STATUS_INSTA, "Em Aprovacao")
                        planilha.update_cell(indice, COL_LEGENDA_INSTA, legenda)
                        gerados += 1
                        print(f"   [INFO] Previa de video enviada ao administrador para aprovação (msg_id={msg_id})!")
                    if gerados >= 1:
                        break
                except Exception as e:
                    print(f"[ERROR] Falha ao gerar video da Linha {indice}: {e}")
                continue

            # ----------------------------------------------------
            # CASO B: FOTO -> Publicação Automática Espaçada (Sem fila acumulativa)
            # ----------------------------------------------------
            if not estado_insta["pode_story"]:
                espera_st = max(1, int(INTERVALO_MINIMO_STORY_MINUTOS - estado_insta["minutos_desde_envio"]))
                print(f"   [INFO] Rate-limiting Instagram: Último envio foi há {estado_insta['minutos_desde_envio']:.0f} min. Aguardando {espera_st} min para não postar promoções seguidas.")
                break

            try:
                agora_ts = int(time.time())
                print(f"[INFO] Publicando Linha {indice} automaticamente nos Stories do Instagram (9:16)...")
                ok_st, msg_st = publicar_story_no_instagram(
                    produto, preco_antigo, preco_novo, cupom_limpo, url_img, desconto_pct=desconto_pct
                )
                if ok_st:
                    print(f"   [SUCCESS] Story publicado no Instagram (ID: {msg_st})")
                else:
                    print(f"   [INFO] Retorno Story: {msg_st}")

                if estado_insta["pode_feed"] and IG_ACCESS_TOKEN:
                    print(f"[INFO] Publicando Linha {indice} automaticamente no Feed do Instagram ({estado_insta['posts_feed_hoje'] + 1}/{MAX_POSTS_FEED_DIA} hoje)...")
                    sucesso_feed, detalhe_feed = publicar_linha_no_instagram(indice)
                    if sucesso_feed:
                        planilha.update_cell(indice, COL_STATUS_INSTA, f"Publicado em {agora_ts}")
                        print(f"   [SUCCESS] Linha {indice} publicada no Feed do Instagram ! (ID: {detalhe_feed})")
                    else:
                        print(f"   [ERROR] Falha ao publicar no Feed da Linha {indice}: {detalhe_feed}")
                        if ok_st:
                            planilha.update_cell(indice, COL_STATUS_INSTA, f"Story Publicado em {agora_ts}")
                else:
                    if not IG_ACCESS_TOKEN:
                        print("   [WARN] IG_ACCESS_TOKEN nao configurado para postagem no Feed.")
                    else:
                        motivo_espera = (
                            f"limite diário {estado_insta['posts_feed_hoje']}/{MAX_POSTS_FEED_DIA} atingido"
                            if estado_insta["posts_feed_hoje"] >= MAX_POSTS_FEED_DIA
                            else f"último Feed há {estado_insta['horas_desde_feed']:.1f}h (mín. {INTERVALO_MINIMO_FEED_HORAS:.0f}h)"
                        )
                        print(f"   [SUCCESS] Story publicado ({motivo_espera}). Linha finalizada apenas no Story para não acumular fila antiga no Feed.")
                        planilha.update_cell(indice, COL_STATUS_INSTA, f"Story Publicado em {agora_ts}")

                publicou_neste_ciclo = True
                break
            except Exception as e:
                print(f"[ERROR] Falha no processamento da Linha {indice}: {e}")

    # Fallback de Frescor (máx. 2 horas): Se a janela do Feed (4h) estiver aberta e não entrou oferta inédita neste minuto,
    # pode promover apenas o Story mais recente das últimas 2 horas (nunca ofertas antigas)
    if not publicou_neste_ciclo and estado_insta["pode_feed"] and IG_ACCESS_TOKEN:
        agora_ts = int(time.time())
        for indice, linha in reversed(itens_planilha):
            st = str(linha.get('Status_Insta', '')).strip()
            m_st = re.search(r'story (?:publicado )?em (\d+)', st.lower())
            if m_st:
                ts_story = int(m_st.group(1))
                if (agora_ts - ts_story) <= 7200:  # Máximo 2 horas de idade
                    produto_nome = str(linha.get('Produto', '')).strip()
                    preco_n = formatar_preco(str(linha.get('Preco_Novo', '')))
                    print(f"[INFO] Janela de Feed disponivel: promovendo oferta recente (<2h) da Linha {indice} ({produto_nome})...")
                    ok_ig, msg_ig = publicar_linha_no_instagram(indice)
                    if ok_ig:
                        planilha.update_cell(indice, COL_STATUS_INSTA, f"Publicado em {agora_ts}")
                        print(f"   [SUCCESS] Linha {indice} publicada no Feed do Instagram ! (ID: {msg_ig})")
                    break

if __name__ == "__main__":
    processar_fila_instagram()
