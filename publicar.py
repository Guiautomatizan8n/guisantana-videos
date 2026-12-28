"""Robô de publicação da @guisantana.ia (roda no GitHub Actions, sem Metricool).

Lê agenda/*.json, publica o que está na hora pela API oficial do Instagram e anota em
estado.json. Só usa a biblioteca padrão do Python.

  python publicar.py            publica (precisa de IG_TOKEN)
  python publicar.py --testar   só confere o acesso, não publica nada
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

IG_ID = "17841469420585817"            # número da conta @guisantana.ia
PERFIL = "guisantana.ia"               # trava: nunca publica em outra conta
BRT = timezone(timedelta(hours=-3))
ESPERA_MAX = timedelta(minutes=45)     # aguarda itens que vencem dentro desse prazo
ATRASO_MAX = timedelta(minutes=110)    # passou disso, o horário é dado como perdido
TENTATIVAS = 3
RAIZ = Path(__file__).resolve().parent


class ErroAPI(Exception):
    pass


def base():
    """Token "IG..." usa graph.instagram.com; os demais (login da Meta, "EAA...") usam graph.facebook.com."""
    host = "instagram" if os.environ["IG_TOKEN"].startswith("IG") else "facebook"
    return f"https://graph.{host}.com/v27.0"


def api(metodo, caminho, **params):
    dados = json.dumps(params).encode() if metodo == "POST" else None
    url = f"{base()}/{caminho}"
    if metodo == "GET" and params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, data=dados, method=metodo, headers={
        "Authorization": "Bearer " + os.environ["IG_TOKEN"], "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise ErroAPI(f"HTTP {e.code}: {e.read().decode(errors='replace')[:400]}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise ErroAPI(f"rede: {e}") from None


def conta():
    eu = api("GET", IG_ID, fields="username")
    if eu.get("username") != PERFIL:
        sys.exit(f"ERRO: o token é de @{eu.get('username')}, não de @{PERFIL}. Nada foi publicado.")
    return IG_ID


def link_direto(url):
    """O link do release redireciona; a Meta não garante seguir, então mandamos o final."""
    with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=60) as r:
        return r.geturl()


def carregar_agenda():
    itens = []
    for arq in sorted((RAIZ / "agenda").glob("*.json")):
        itens += json.loads(arq.read_text(encoding="utf-8"))
    for i in itens:
        i["quando"] = datetime.fromisoformat(i["horario"]).replace(tzinfo=BRT)
    return sorted(itens, key=lambda i: i["quando"])


def ler_estado():
    arq = RAIZ / "estado.json"
    return json.loads(arq.read_text(encoding="utf-8")) if arq.exists() else {}


def salvar(estado, msg):
    (RAIZ / "estado.json").write_text(json.dumps(estado, ensure_ascii=False, indent=1) + "\n",
                                      encoding="utf-8")
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    git = lambda *a: subprocess.run(["git", *a], cwd=RAIZ, check=True)
    git("add", "estado.json")
    git("commit", "-q", "-m", msg)
    for n in range(4):
        try:
            git("pull", "-q", "--rebase")
            git("push", "-q")
            return
        except subprocess.CalledProcessError:
            time.sleep(5 * (n + 1))
    raise RuntimeError("não consegui gravar o estado; parando para não duplicar posts")


def criar_container(uid, item):
    p = {"video_url": link_direto(item["video"]), "is_ai_generated": True}
    if item["tipo"] == "REEL":
        p.update(media_type="REELS", caption=item["legenda"], share_to_feed=True)
        if item.get("capa"):
            p["cover_url"] = link_direto(item["capa"])
        else:
            p["thumb_offset"] = item.get("capa_ms", 5000)
    else:
        p.update(media_type="STORIES")
    return api("POST", f"{uid}/media", **p)["id"]


def esperar_pronto(container):
    for _ in range(40):
        s = api("GET", container, fields="status_code,status")
        if s["status_code"] != "IN_PROGRESS":
            return s["status_code"], s.get("status", "")
        time.sleep(15)
    return "IN_PROGRESS", "processamento demorou mais de 10 min"


def publicar(uid, item, estado):
    """O container é gravado ANTES de publicar. Se a execução cair no meio, a próxima
    consulta o mesmo container e descobre se já saiu, em vez de publicar de novo."""
    reg = estado.setdefault(item["id"], {"tentativas": 0})
    if not reg.get("container"):
        reg["tentativas"] += 1
        reg["container"] = criar_container(uid, item)
        reg["status"] = "publicando"
        salvar(estado, f"publicando {item['id']}")
    codigo, detalhe = esperar_pronto(reg["container"])
    if codigo == "FINISHED":
        reg["media_id"] = api("POST", f"{uid}/media_publish", creation_id=reg["container"])["id"]
        codigo = "PUBLISHED"
    if codigo == "PUBLISHED":
        reg.update(status="publicado", em=datetime.now(BRT).isoformat(timespec="seconds"))
        reg.pop("erro", None)
        salvar(estado, f"publicado {item['id']}")
        print("OK", item["id"])
        return
    if codigo in ("ERROR", "EXPIRED"):
        reg.pop("container")
    raise ErroAPI(f"{codigo}: {detalhe}")


def pendentes(agenda, estado, agora):
    return [i for i in agenda if i["quando"] <= agora + ESPERA_MAX
            and estado.get(i["id"], {}).get("status") not in ("publicado", "erro", "perdido")]


def main():
    if not os.environ.get("IG_TOKEN"):
        print("::warning::IG_TOKEN ainda não configurado; nada a fazer.")
        return 0 if "--testar" not in sys.argv else 1
    if "--testar" in sys.argv:
        uid = conta()
        print(f"Acesso OK: @{PERFIL}. Uso do limite:",
              api("GET", f"{uid}/content_publishing_limit", fields="quota_usage,config"))
        return 0
    estado, falhas, uid = ler_estado(), 0, None
    while True:
        fila = pendentes(carregar_agenda(), estado, datetime.now(BRT))
        if not fila:
            break
        item = fila[0]
        if datetime.now(BRT) - item["quando"] > ATRASO_MAX:
            estado.setdefault(item["id"], {}).update(status="perdido")
            salvar(estado, f"perdido {item['id']}")
            print(f"::error::{item['id']} perdeu o horário")
            falhas += 1
            continue
        uid = uid or conta()
        espera = (item["quando"] - datetime.now(BRT)).total_seconds()
        if espera > 0:
            print(f"aguardando {espera:.0f}s para {item['id']}", flush=True)
            time.sleep(espera)
        try:
            publicar(uid, item, estado)
        except (ErroAPI, OSError) as e:
            reg = estado.setdefault(item["id"], {"tentativas": 0})
            reg["falhas"] = reg.get("falhas", 0) + 1
            reg["erro"] = str(e)[:400]
            if reg["falhas"] >= TENTATIVAS:
                reg["status"] = "erro"
                falhas += 1
            salvar(estado, f"falha {item['id']}")
            print(f"::error::{item['id']}: {e}", flush=True)
            time.sleep(30)
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
