"""
Instagram Insights Analytics CLI
================================
Fetches profile overview, recent media performance, and Meta Graph API v22.0
insights (Reels vs Feed breakdown, top/bottom posts, and diagnostics).

Usage:
    python ig_insights.py [--limit 20] [--out insights_report.json] [--markdown insights_report.md] [--demo]
"""
import argparse
import datetime
import json
import os
import sys
import time

import requests

API_VERSION = "v22.0"


def carregar_env_local(caminho=".env"):
    """Load key=value pairs from a local .env file into os.environ without overwriting existing vars."""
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


def hosts_para_token(token):
    if token.startswith("IG"):
        return [f"https://graph.instagram.com/{API_VERSION}", f"https://graph.facebook.com/{API_VERSION}"]
    return [f"https://graph.facebook.com/{API_VERSION}", f"https://graph.instagram.com/{API_VERSION}"]


def graph_get(path, token, params=None, hosts=None):
    """Query Meta Graph API across candidate hosts, returning (data_dict, host_used, error_msg)."""
    hosts_list = hosts or hosts_para_token(token)
    erros = []
    for host in hosts_list:
        req_params = dict(params or {})
        req_params["access_token"] = token
        try:
            resp = requests.get(f"{host}/{path.lstrip('/')}", params=req_params, timeout=20)
            dados = resp.json()
        except Exception as e:
            erros.append(f"{host}: {e}")
            continue

        if isinstance(dados, dict) and "error" not in dados:
            return dados, host, None

        err_obj = dados.get("error", {}) if isinstance(dados, dict) else {}
        msg = err_obj.get("message", str(dados))
        erros.append(f"{host}: {msg}")
    return None, None, " | ".join(erros)


def resolver_ig_user_id(token, ig_user_id_env=""):
    """Resolve IG Business/Creator User ID from env or via Graph API /me endpoints."""
    if ig_user_id_env:
        return ig_user_id_env, hosts_para_token(token)[0]

    hosts = hosts_para_token(token)
    if not token.startswith("IG"):
        dados, host, _ = graph_get(
            "me/accounts",
            token,
            params={"fields": "instagram_business_account{id,username}"},
            hosts=hosts,
        )
        if dados:
            for page in dados.get("data", []):
                ig_acc = page.get("instagram_business_account", {})
                if ig_acc.get("id"):
                    return str(ig_acc["id"]), host

    dados_me, host_me, _ = graph_get(
        "me",
        token,
        params={"fields": "id,user_id,username"},
        hosts=hosts,
    )
    if dados_me and (dados_me.get("user_id") or dados_me.get("id")):
        return str(dados_me.get("user_id") or dados_me.get("id")), host_me
    return "", hosts[0]


def extrair_metricas_resposta(dados):
    """Convert Graph API insights payload into a flat {metric_name: value} dictionary."""
    resultado = {}
    if not isinstance(dados, dict):
        return resultado
    for item in dados.get("data", []):
        nome = item.get("name")
        valores = item.get("values") or []
        if nome and valores:
            val = valores[0].get("value")
            if isinstance(val, (int, float)):
                resultado[nome] = val
    return resultado


def buscar_insights_midia(media_id, media_product_type, token, host_preferido):
    """Fetch v22.0 unified insights for a single media object with graceful per-metric fallback."""
    hosts = [host_preferido] + [h for h in hosts_para_token(token) if h != host_preferido]
    is_reels = str(media_product_type or "").upper() == "REELS"

    conjuntos = []
    if is_reels:
        conjuntos.append("views,reach,saved,shares,likes,comments,ig_reels_avg_watch_time,ig_reels_video_view_total_time")
    conjuntos.append("views,reach,saved,shares")

    for metric_str in conjuntos:
        dados, _, _ = graph_get(f"{media_id}/insights", token, params={"metric": metric_str}, hosts=hosts)
        metricas = extrair_metricas_resposta(dados)
        if metricas:
            return metricas

    metricas_ind = {}
    for metrica in ("views", "reach", "saved", "shares"):
        dados, _, _ = graph_get(f"{media_id}/insights", token, params={"metric": metrica}, hosts=hosts)
        metricas_ind.update(extrair_metricas_resposta(dados))
    return metricas_ind


def coletar_dados_reais(limit):
    """Collect profile info, media list, and per-post insights from Meta Graph API v22.0."""
    token = (os.getenv("IG_ACCESS_TOKEN") or "").strip()
    if not token:
        raise RuntimeError(
            "IG_ACCESS_TOKEN not found. Copy .env.example to .env and configure IG_ACCESS_TOKEN, or run with --demo."
        )

    ig_id, host = resolver_ig_user_id(token, (os.getenv("IG_USER_ID") or "").strip())
    if not ig_id:
        raise RuntimeError("Could not resolve IG_USER_ID from environment or Graph API /me.")

    hosts = [host] + [h for h in hosts_para_token(token) if h != host]
    print(f"[INFO] Querying Instagram profile via Graph API {API_VERSION}...")
    perfil, host_ativo, err_perfil = graph_get(
        ig_id,
        token,
        params={"fields": "username,name,biography,followers_count,follows_count,media_count"},
        hosts=hosts,
    )
    if not perfil:
        raise RuntimeError(f"Failed to fetch profile overview: {err_perfil}")

    hosts = [host_ativo] + [h for h in hosts if h != host_ativo]
    print(f"[INFO] Fetching up to {limit} recent media posts...")
    midias_resp, _, err_midias = graph_get(
        f"{ig_id}/media",
        token,
        params={
            "fields": "id,caption,media_type,media_product_type,timestamp,permalink,like_count,comments_count",
            "limit": limit,
        },
        hosts=hosts,
    )
    if not midias_resp:
        raise RuntimeError(f"Failed to fetch media list: {err_midias}")

    posts_raw = midias_resp.get("data", [])
    posts_enriquecidos = []
    for idx, m in enumerate(posts_raw, 1):
        m_prod = str(m.get("media_product_type") or m.get("media_type") or "FEED").upper()
        formato = "REELS" if m_prod == "REELS" else "FEED"
        metricas = buscar_insights_midia(m["id"], m_prod, token, host_ativo)

        likes = int(metricas.get("likes", m.get("like_count", 0)) or 0)
        comments = int(metricas.get("comments", m.get("comments_count", 0)) or 0)
        views = int(metricas.get("views", 0) or 0)
        reach = int(metricas.get("reach", 0) or 0)
        saved = int(metricas.get("saved", 0) or 0)
        shares = int(metricas.get("shares", 0) or 0)
        avg_watch_ms = metricas.get("ig_reels_avg_watch_time")
        total_watch_ms = metricas.get("ig_reels_video_view_total_time")

        posts_enriquecidos.append({
            "id": m.get("id", ""),
            "data": str(m.get("timestamp", ""))[:10],
            "timestamp": m.get("timestamp", ""),
            "formato": formato,
            "media_type": m.get("media_type", ""),
            "permalink": m.get("permalink", ""),
            "caption": str(m.get("caption") or "").replace("\n", " ").strip(),
            "views": views,
            "reach": reach,
            "likes": likes,
            "comments": comments,
            "saved": saved,
            "shares": shares,
            "avg_watch_s": round(avg_watch_ms / 1000.0, 2) if isinstance(avg_watch_ms, (int, float)) else None,
            "total_watch_s": round(total_watch_ms / 1000.0, 2) if isinstance(total_watch_ms, (int, float)) else None,
        })
        if idx % 10 == 0:
            print(f"[INFO] Processed {idx}/{len(posts_raw)} posts...")
        time.sleep(0.1)

    return perfil, posts_enriquecidos


def dados_demo():
    """Return realistic mock profile and post metrics for offline verification."""
    perfil = {
        "username": "_bugdaspromos",
        "name": "bug das promos",
        "biography": "O robô que encontra erros de preço antes das lojas apagarem.\nCupons secretos e ofertas absurdas todos os dias.\nEntre no Telegram",
        "followers_count": 12,
        "follows_count": 12,
        "media_count": 48,
    }
    posts = [
        {"id": "101", "data": "2026-11-22", "formato": "REELS", "caption": "A Amazon derrubou o preço da Air Fryer Oster! Links no Telegram da bio.", "views": 185, "reach": 162, "likes": 11, "comments": 1, "saved": 6, "shares": 4, "avg_watch_s": 9.4},
        {"id": "102", "data": "2026-11-21", "formato": "REELS", "caption": "3 achados absurdos que encontrei hoje na Amazon Brasil. Corre pro grupo!", "views": 94, "reach": 85, "likes": 5, "comments": 0, "saved": 3, "shares": 2, "avg_watch_s": 7.1},
        {"id": "103", "data": "2026-11-21", "formato": "REELS", "caption": "ERRO DE PREÇO? Monitor Gamer e Smart TV com queda real hoje.", "views": 24, "reach": 21, "likes": 2, "comments": 0, "saved": 1, "shares": 0, "avg_watch_s": 4.8},
        {"id": "104", "data": "2026-11-20", "formato": "FEED", "caption": "Notebook Acer Aspire Go 15 Core i7 caiu hoje na Amazon!", "views": 19, "reach": 14, "likes": 2, "comments": 0, "saved": 1, "shares": 0, "avg_watch_s": None},
        {"id": "105", "data": "2026-11-20", "formato": "FEED", "caption": "Fritadeira Air Fryer Oven 12L Oster 3 em 1 na oferta.", "views": 15, "reach": 11, "likes": 1, "comments": 0, "saved": 0, "shares": 0, "avg_watch_s": None},
        {"id": "106", "data": "2026-11-19", "formato": "FEED", "caption": "Monitor Gamer Acer Nitro KG270 27 FHD 144Hz 1ms.", "views": 22, "reach": 16, "likes": 2, "comments": 1, "saved": 2, "shares": 1, "avg_watch_s": None},
        {"id": "107", "data": "2026-11-19", "formato": "FEED", "caption": "PRIMROSE Cortinas de veludo de poliester na promoção.", "views": 7, "reach": 5, "likes": 0, "comments": 0, "saved": 0, "shares": 0, "avg_watch_s": None},
        {"id": "108", "data": "2026-11-18", "formato": "FEED", "caption": "Capas de Cadeira Conjunto de 6 Brancas em oferta.", "views": 6, "reach": 5, "likes": 0, "comments": 0, "saved": 0, "shares": 0, "avg_watch_s": None},
    ]
    return perfil, posts


def agregar_por_formato(posts, formato):
    grupo = [p for p in posts if p["formato"] == formato]
    n = len(grupo)
    if n == 0:
        return None
    soma_eng = sum(p["likes"] + p["comments"] + p["saved"] + p["shares"] for p in grupo)
    soma_reach = sum(p["reach"] for p in grupo)
    tempos = [p["avg_watch_s"] for p in grupo if p.get("avg_watch_s") is not None]
    return {
        "formato": formato,
        "count": n,
        "avg_views": round(sum(p["views"] for p in grupo) / n, 1),
        "avg_reach": round(soma_reach / n, 1),
        "avg_likes": round(sum(p["likes"] for p in grupo) / n, 1),
        "avg_saves": round(sum(p["saved"] for p in grupo) / n, 1),
        "avg_shares": round(sum(p["shares"] for p in grupo) / n, 1),
        "eng_rate_pct": round((soma_eng / max(soma_reach, 1)) * 100.0, 2),
        "avg_watch_s": round(sum(tempos) / len(tempos), 2) if tempos else None,
    }


def gerar_diagnostico(perfil, posts, resumo_reels, resumo_feed):
    achados = []
    bio = str(perfil.get("biography") or "")
    linhas_bio = len([l for l in bio.splitlines() if l.strip()])
    if len(bio) > 125 or linhas_bio > 2:
        achados.append(
            f"Bio has {len(bio)} chars across {linhas_bio} lines (truncates behind '... mais' on mobile). Trim to 2 short lines (<115 chars)."
        )

    if resumo_reels and resumo_feed:
        if resumo_feed["avg_reach"] > 0:
            mult = resumo_reels["avg_reach"] / resumo_feed["avg_reach"]
            achados.append(
                f"Reels reach is {mult:.1f}x higher than Feed ({resumo_reels['avg_reach']} vs {resumo_feed['avg_reach']} avg reach)."
            )
        else:
            achados.append(
                f"Reels avg reach ({resumo_reels['avg_reach']}) vs Feed avg reach ({resumo_feed['avg_reach']})."
            )
    elif resumo_reels:
        achados.append(f"Only Reels analyzed ({resumo_reels['count']} posts, {resumo_reels['avg_views']} avg views).")

    if resumo_reels and resumo_reels["avg_watch_s"] is not None:
        if resumo_reels["avg_watch_s"] < 7.0:
            achados.append(
                f"Low Reels avg watch time ({resumo_reels['avg_watch_s']}s). Shorten total duration, speed up voice, and improve 0-2s visual hook."
            )
        else:
            achados.append(f"Healthy Reels avg watch time ({resumo_reels['avg_watch_s']}s).")

    total_reach = sum(p["reach"] for p in posts)
    total_saves = sum(p["saved"] for p in posts)
    total_shares = sum(p["shares"] for p in posts)
    if total_reach > 0:
        save_rate = (total_saves / total_reach) * 100.0
        share_rate = (total_shares / total_reach) * 100.0
        if save_rate < 1.5:
            achados.append(f"Low save rate ({save_rate:.2f}%). Prioritize high-desire deals and explicit save/share CTAs.")
        else:
            achados.append(f"Strong save rate ({save_rate:.2f}%) and share rate ({share_rate:.2f}%).")
    return achados


def analisar(perfil, posts, modo_demo=False):
    resumo_reels = agregar_por_formato(posts, "REELS")
    resumo_feed = agregar_por_formato(posts, "FEED")
    ordenados = sorted(posts, key=lambda p: (p["views"], p["reach"], p["likes"]), reverse=True)
    top5 = ordenados[:5]
    bottom3 = list(reversed(ordenados[-3:])) if len(ordenados) >= 3 else list(reversed(ordenados))
    diagnosticos = gerar_diagnostico(perfil, posts, resumo_reels, resumo_feed)
    return {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "demo": modo_demo,
        "profile": {
            "username": perfil.get("username", ""),
            "name": perfil.get("name", ""),
            "biography": perfil.get("biography", ""),
            "followers_count": perfil.get("followers_count", 0),
            "follows_count": perfil.get("follows_count", 0),
            "media_count": perfil.get("media_count", 0),
        },
        "summary_by_format": [r for r in (resumo_reels, resumo_feed) if r],
        "top_5_posts": top5,
        "bottom_3_posts": bottom3,
        "diagnostics": diagnosticos,
        "posts": posts,
    }


def formatar_markdown(relatorio):
    p = relatorio["profile"]
    bio = str(p.get("biography") or "")
    linhas_bio = len([l for l in bio.splitlines() if l.strip()])
    linhas = [
        f"# Instagram Insights Report (@{p.get('username') or 'unknown'})",
        "",
        f"Generated at: `{relatorio['generated_at']}`" + (" *(DEMO DATA)*" if relatorio.get("demo") else ""),
        "",
        "## Profile Summary",
        f"- **Handle:** @{p.get('username', '')}",
        f"- **Name:** {p.get('name', '')}",
        f"- **Followers:** {p.get('followers_count', 0)} | **Following:** {p.get('follows_count', 0)} | **Media Count:** {p.get('media_count', 0)}",
        f"- **Bio Length:** {len(bio)} chars, {linhas_bio} lines",
        "",
        "## Format Comparison (Reels vs Feed)",
        "| Format | Posts | Avg Views | Avg Reach | Avg Likes | Avg Saves | Avg Shares | Eng Rate (%) | Avg Watch (s) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in relatorio["summary_by_format"]:
        watch = f"{r['avg_watch_s']:.2f}s" if r["avg_watch_s"] is not None else "-"
        linhas.append(
            f"| {r['formato']} | {r['count']} | {r['avg_views']} | {r['avg_reach']} | "
            f"{r['avg_likes']} | {r['avg_saves']} | {r['avg_shares']} | {r['eng_rate_pct']}% | {watch} |"
        )

    def _bloco_posts(titulo, lista):
        out = ["", f"## {titulo}", "| Date | Format | Views | Reach | Likes | Saves | Shares | Caption |", "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |"]
        for item in lista:
            cap = item["caption"][:55].replace("|", "/")
            if len(item["caption"]) > 55:
                cap += "..."
            out.append(
                f"| {item['data']} | {item['formato']} | {item['views']} | {item['reach']} | "
                f"{item['likes']} | {item['saved']} | {item['shares']} | {cap} |"
            )
        return out

    linhas += _bloco_posts("Top 5 Posts", relatorio["top_5_posts"])
    linhas += _bloco_posts("Bottom 3 Posts", relatorio["bottom_3_posts"])
    linhas += ["", "## Automated Diagnostics"]
    for d in relatorio["diagnostics"]:
        linhas.append(f"- {d}")
    return "\n".join(linhas) + "\n"


def imprimir_relatorio_cli(relatorio):
    p = relatorio["profile"]
    bio = str(p.get("biography") or "")
    linhas_bio = len([l for l in bio.splitlines() if l.strip()])
    tag_demo = " [DEMO]" if relatorio.get("demo") else ""
    print(f"\n=== INSTAGRAM INSIGHTS REPORT{tag_demo} ===")
    print(f"Profile: @{p.get('username', '')} ({p.get('name', '')})")
    print(f"Followers: {p.get('followers_count', 0)} | Following: {p.get('follows_count', 0)} | Posts: {p.get('media_count', 0)}")
    print(f"Bio: {len(bio)} chars ({linhas_bio} lines)")

    print("\n--- REELS vs FEED ---")
    header = f"{'FORMAT':<8} {'COUNT':>5} {'VIEWS':>8} {'REACH':>8} {'LIKES':>7} {'SAVES':>7} {'SHARES':>7} {'ENG%':>7} {'WATCH(s)':>9}"
    print(header)
    print("-" * len(header))
    for r in relatorio["summary_by_format"]:
        watch = f"{r['avg_watch_s']:.2f}" if r["avg_watch_s"] is not None else "-"
        print(
            f"{r['formato']:<8} {r['count']:>5} {r['avg_views']:>8.1f} {r['avg_reach']:>8.1f} "
            f"{r['avg_likes']:>7.1f} {r['avg_saves']:>7.1f} {r['avg_shares']:>7.1f} {r['eng_rate_pct']:>6.2f}% {watch:>9}"
        )

    def _print_lista(titulo, lista):
        print(f"\n--- {titulo} ---")
        for item in lista:
            cap = (item["caption"][:52] + "...") if len(item["caption"]) > 55 else item["caption"]
            print(
                f"{item['data']} | {item['formato']:<5} | V:{item['views']:>4} R:{item['reach']:>4} "
                f"L:{item['likes']:>3} Sv:{item['saved']:>3} Sh:{item['shares']:>3} | {cap}"
            )

    _print_lista("TOP 5 POSTS", relatorio["top_5_posts"])
    _print_lista("BOTTOM 3 POSTS", relatorio["bottom_3_posts"])

    print("\n--- DIAGNOSTICS ---")
    for d in relatorio["diagnostics"]:
        print(f"[INFO] {d}")
    print("")


def main():
    parser = argparse.ArgumentParser(description="Fetch Instagram Graph API v22.0 profile and media insights.")
    parser.add_argument("--limit", type=int, default=20, help="Number of recent posts to analyze (default: 20, max: 50).")
    parser.add_argument("--out", type=str, default="", help="Optional path to save raw JSON report.")
    parser.add_argument("--markdown", type=str, default="", help="Optional path to save formatted Markdown report.")
    parser.add_argument("--demo", action="store_true", help="Run with local mock data without requiring Meta API credentials.")
    args = parser.parse_args()

    limit = max(1, min(50, args.limit))
    carregar_env_local(".env")

    try:
        if args.demo:
            print("[INFO] Running in --demo mode with sample metrics.")
            perfil, posts = dados_demo()
        else:
            perfil, posts = coletar_dados_reais(limit)
    except Exception as e:
        print(f"[ERROR] {e}")
        sys.exit(1)

    relatorio = analisar(perfil, posts, modo_demo=args.demo)
    imprimir_relatorio_cli(relatorio)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(relatorio, f, indent=2, ensure_ascii=False)
        print(f"[SUCCESS] JSON report saved to {args.out}")

    if args.markdown:
        md = formatar_markdown(relatorio)
        with open(args.markdown, "w", encoding="utf-8") as f:
            f.write(md)
        print(f"[SUCCESS] Markdown report saved to {args.markdown}")


if __name__ == "__main__":
    main()
