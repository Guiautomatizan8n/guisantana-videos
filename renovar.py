"""Renova o token do Instagram (vale 60 dias) e grava o novo nos Secrets do repositório."""
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

if not os.environ.get("IG_TOKEN"):
    print("::warning::IG_TOKEN ainda não configurado; nada a renovar.")
    sys.exit(0)
if not os.environ["IG_TOKEN"].startswith("IG"):
    print("Token de login da Meta: não usa esta renovação. Confira a validade no painel do app.")
    sys.exit(0)
if not os.environ.get("GH_TOKEN"):
    sys.exit("::error::Falta o secret PAT_SECRETS; sem ele o token do Instagram vence em 60 dias.")
q = urllib.parse.urlencode({"grant_type": "ig_refresh_token", "access_token": os.environ["IG_TOKEN"]})
try:
    with urllib.request.urlopen(f"https://graph.instagram.com/refresh_access_token?{q}", timeout=60) as r:
        d = json.load(r)
except urllib.error.HTTPError as e:
    sys.exit(f"::error::Renovação recusada: HTTP {e.code} {e.read().decode(errors='replace')[:300]}")
print(f"::add-mask::{d['access_token']}")
subprocess.run(["gh", "secret", "set", "IG_TOKEN", "--repo", os.environ["GITHUB_REPOSITORY"]],
               input=d["access_token"], text=True, check=True)
print(f"Token renovado por mais {d['expires_in'] // 86400} dias.")
