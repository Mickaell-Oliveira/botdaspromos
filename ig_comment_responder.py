"""
Instagram Comment-to-DM Responder
=================================
Polls comments on Reels published in the last 7 days and sends an official
Meta Graph API v22.0 Private Reply DM containing the Amazon affiliate link
plus a Telegram bonus invite whenever a user asks for the link.

Usage:
    python ig_comment_responder.py [--dry-run] [--days 7]
"""
import argparse
import os
import re
import time

import gspread
import requests
from google.oauth2.service_account import Credentials

API_VERSION = "v22.0"
GATILHOS_COMENTARIO = (
    "link", "quero", "manda", "envia", "preco", "preço",
    "onde", "cade", "cadê", "eu quero", "promo", "oferta"
)


def carregar_env_local(caminho=".env"):
    """Load key=value pairs from a local .env file without overwriting existing env vars."""
    if not os.path.exists(caminho):
        return
    try:
        with open(caminho, "r", encoding="utf-8") as f:
            for linha_raw in f:
                linha = linha_raw.strip()
                if not linha or linha.startswith("#") or "=" not in linha:
                    continue
                chave, valor = linha.split("=", 1)
                chave = chave.strip()
                if chave.startswith("export "):
                    chave = chave[7:].strip()
                valor = valor.strip().strip('"').strip("'")
                if chave and valor:
                    os.environ.setdefault(chave, valor)
    except OSError as e:
        print(f"[WARN] Could not read {caminho}: {e}")


def comentario_pede_link(texto):
    """Return True if a comment requests the product link or price."""
    if not texto:
        return False
    t = re.sub(r"\s+", " ", str(texto).strip().lower())
    return any(g in t for g in GATILHOS_COMENTARIO)


def conectar_planilha():
    nome = (os.getenv("NOME_DA_PLANILHA") or "BugdasPromos").strip()
    escopos = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    google_creds = (os.getenv("GOOGLE_CREDENTIALS") or "").strip()
    if google_creds:
        import json
        creds = Credentials.from_service_account_info(json.loads(google_creds), scopes=escopos)
    elif os.path.exists("credentials.json"):
        creds = Credentials.from_service_account_file("credentials.json", scopes=escopos)
    else:
        raise FileNotFoundError("Google credentials not found (GOOGLE_CREDENTIALS or credentials.json).")
    return gspread.authorize(creds).open(nome)


def obter_aba_dm(ss):
    try:
        return ss.worksheet("DM_Enviados")
    except gspread.exceptions.WorksheetNotFound:
        ws = ss.add_worksheet(title="DM_Enviados", rows=2000, cols=5)
        ws.append_row(["Comment_ID", "Media_ID", "Username", "Timestamp", "Status"])
        return ws


def resolver_contexto_meta(token, ig_user_id_env=""):
    """Resolve (ig_user_id, own_username, page_id, page_token) via Graph API v22.0."""
    ig_id = ig_user_id_env
    own_username = ""
    page_id = ""
    page_token = token

    if not token.startswith("IG"):
        try:
            r = requests.get(
                f"https://graph.facebook.com/{API_VERSION}/me/accounts",
                params={
                    "fields": "id,name,access_token,instagram_business_account{id,username}",
                    "access_token": token,
                },
                timeout=15,
            ).json()
            for page in r.get("data", []):
                ig_acc = page.get("instagram_business_account", {})
                if ig_acc.get("id"):
                    if not ig_id or str(ig_acc["id"]) == str(ig_id):
                        ig_id = str(ig_acc["id"])
                        own_username = str(ig_acc.get("username") or "").lower()
                        page_id = str(page.get("id") or "")
                        if page.get("access_token"):
                            page_token = str(page["access_token"])
                        break
        except Exception as e:
            print(f"[WARN] Failed to inspect /me/accounts: {e}")

    if not ig_id:
        try:
            host = "graph.instagram.com" if token.startswith("IG") else "graph.facebook.com"
            r_me = requests.get(
                f"https://{host}/{API_VERSION}/me",
                params={"fields": "id,user_id,username", "access_token": token},
                timeout=15,
            ).json()
            ig_id = str(r_me.get("user_id") or r_me.get("id") or "")
            own_username = str(r_me.get("username") or "").lower()
        except Exception as e:
            print(f"[WARN] Failed to resolve IG_USER_ID from /me: {e}")

    if ig_id and not own_username:
        try:
            host = "graph.instagram.com" if token.startswith("IG") else "graph.facebook.com"
            r_u = requests.get(
                f"https://{host}/{API_VERSION}/{ig_id}",
                params={"fields": "username", "access_token": token},
                timeout=15,
            ).json()
            own_username = str(r_u.get("username") or "").lower()
        except Exception:
            pass

    return ig_id, own_username, page_id, page_token


def montar_mensagem_dm(produtos_info, canal_tg):
    linhas = ["Oi! Aqui está o link oficial da Amazon que você pediu:", ""]
    for item in produtos_info:
        nome = item["produto"]
        preco = item["preco"]
        link = item["link"]
        if preco:
            linhas.append(f"• {nome} ({preco})")
        else:
            linhas.append(f"• {nome}")
        linhas.append(link)
        linhas.append("")

    tg_handle = canal_tg.lstrip("@").strip() or "OBugdasPromos"
    linhas.append(f"Quer receber ofertas relâmpago antes de todo mundo? Entra no Telegram: https://t.me/{tg_handle}")
    return "\n".join(linhas)[:990]


def enviar_private_reply(page_id, ig_id, page_token, ig_token, comment_id, texto_dm):
    """Send 1 Private Reply DM linked to comment_id via Meta Graph API v22.0."""
    destinos = []
    if page_id:
        destinos.append((f"https://graph.facebook.com/{API_VERSION}/{page_id}/messages", page_token))
    if ig_id:
        host = "graph.instagram.com" if ig_token.startswith("IG") else "graph.facebook.com"
        destinos.append((f"https://{host}/{API_VERSION}/{ig_id}/messages", ig_token))

    erros = []
    for url, tok in destinos:
        payload = {
            "recipient": {"comment_id": comment_id},
            "message": {"text": texto_dm},
            "access_token": tok,
        }
        try:
            resp = requests.post(url, json=payload, timeout=20).json()
        except Exception as e:
            erros.append(str(e))
            continue
        if isinstance(resp, dict) and (resp.get("message_id") or resp.get("recipient_id")):
            return True, str(resp.get("message_id") or "sent"), False
        err = resp.get("error", {}) if isinstance(resp, dict) else {}
        code = err.get("code")
        msg = err.get("message", str(resp))
        if code in (10, 200, 190):
            return False, f"Permission/token issue ({code}): {msg}", True
        erros.append(f"({code}) {msg}")
    return False, " | ".join(erros), False


def responder_comentario_publico(comment_id, token):
    host = "graph.instagram.com" if token.startswith("IG") else "graph.facebook.com"
    try:
        requests.post(
            f"https://{host}/{API_VERSION}/{comment_id}/replies",
            data={"message": "Mandei o link no seu Direct! Confere lá.", "access_token": token},
            timeout=15,
        )
    except Exception:
        pass


def executar(dry_run=False, dias=7):
    carregar_env_local(".env")
    token = (os.getenv("IG_ACCESS_TOKEN") or "").strip()
    if not token:
        print("[WARN] IG_ACCESS_TOKEN not configured. Skipping comment responder.")
        return

    ig_id, own_username, page_id, page_token = resolver_contexto_meta(
        token, (os.getenv("IG_USER_ID") or "").strip()
    )
    if not ig_id:
        print("[WARN] Could not resolve IG_USER_ID. Skipping comment responder.")
        return

    ss = conectar_planilha()
    try:
        ws_reels = ss.worksheet("Reels")
    except gspread.exceptions.WorksheetNotFound:
        print("[INFO] Worksheet 'Reels' not found yet. Nothing to answer.")
        return

    ws_dm = obter_aba_dm(ss)
    ja_respondidos = {str(r[0]).strip() for r in ws_dm.get_all_values()[1:] if r and r[0]}

    registros_main = ss.sheet1.get_all_records(numericise_ignore=["all"])
    limite_ts = time.time() - dias * 86400
    reels_recentes = []
    for row in ws_reels.get_all_values()[1:]:
        if len(row) < 5:
            continue
        ts = int(row[1]) if str(row[1]).isdigit() else 0
        media_id = str(row[4]).strip()
        if ts < limite_ts or not media_id.isdigit():
            continue
        linhas_idx = [int(x.strip()) for x in str(row[2]).split(",") if x.strip().isdigit()]
        produtos_info = []
        for l_idx in linhas_idx:
            pos = l_idx - 2
            if 0 <= pos < len(registros_main):
                reg = registros_main[pos]
                link = str(reg.get("Link", "")).strip()
                if link.startswith("http"):
                    produtos_info.append({
                        "produto": str(reg.get("Produto", "")).strip(),
                        "preco": str(reg.get("Preco_Novo", "")).strip(),
                        "link": link,
                    })
        if produtos_info:
            reels_recentes.append((media_id, produtos_info))

    if not reels_recentes:
        print("[INFO] No recent Reels with links found in the last 7 days.")
        return

    canal_tg = (os.getenv("TELEGRAM_CHAT_ID") or "@OBugdasPromos").strip()
    host = "graph.instagram.com" if token.startswith("IG") else "graph.facebook.com"
    enviados = 0

    for media_id, produtos_info in reels_recentes:
        try:
            r_comm = requests.get(
                f"https://{host}/{API_VERSION}/{media_id}/comments",
                params={"fields": "id,text,username,timestamp", "access_token": token},
                timeout=15,
            ).json()
        except Exception as e:
            print(f"[WARN] Failed to fetch comments for media {media_id}: {e}")
            continue

        if "error" in r_comm:
            err = r_comm["error"]
            print(f"[WARN] Meta comments API error ({err.get('code')}): {err.get('message')}")
            if err.get("code") in (10, 200):
                print("[WARN] Enable 'instagram_manage_comments' and 'instagram_manage_messages' on your Meta System User token.")
                return
            continue

        texto_dm = montar_mensagem_dm(produtos_info, canal_tg)
        for c in r_comm.get("data", []):
            cid = str(c.get("id", "")).strip()
            user = str(c.get("username", "")).strip()
            texto = str(c.get("text", "")).strip()
            if not cid or cid in ja_respondidos:
                continue
            if own_username and user.lower() == own_username:
                continue
            if not comentario_pede_link(texto):
                continue

            if dry_run:
                print(f"[DRY-RUN] Would reply DM to @{user} (comment {cid}) on media {media_id}")
                ja_respondidos.add(cid)
                continue

            ok, detalhe, fatal_perm = enviar_private_reply(page_id, ig_id, page_token, token, cid, texto_dm)
            if ok:
                responder_comentario_publico(cid, token)
                ws_dm.append_row([cid, media_id, user, str(int(time.time())), f"sent:{detalhe}"])
                ja_respondidos.add(cid)
                enviados += 1
                print(f"[SUCCESS] Private reply sent to @{user} (comment {cid}).")
                time.sleep(1.0)
            else:
                print(f"[WARN] Could not send DM to @{user} (comment {cid}): {detalhe}")
                if fatal_perm:
                    print("[WARN] Ensure 'instagram_manage_messages' and 'pages_messaging' are granted on the Meta token.")
                    return

    print(f"[INFO] Comment responder finished. Total DMs sent: {enviados}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Send Amazon affiliate links via Instagram Private Reply DMs.")
    parser.add_argument("--dry-run", action="store_true", help="Log matching comments without sending DMs.")
    parser.add_argument("--days", type=int, default=7, help="Look back N days of published Reels (default: 7).")
    args = parser.parse_args()
    executar(dry_run=args.dry_run, dias=max(1, args.days))
