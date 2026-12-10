"""Diagnóstico do gateway LLM: lista modelos e testa o chat com LLM_MODEL."""
import os
import httpx
import config  # carrega o .env

base = config.require("LLM_BASE_URL").rstrip("/")
h = {"Authorization": f"Bearer {config.require('LLM_API_KEY')}"}
r = httpx.get(f"{base}/models", headers=h, timeout=30)
print("models:", r.status_code)
if r.status_code == 200:
    ids = sorted(m["id"] for m in r.json().get("data", []))
    print(len(ids), "modelos; flash:", ", ".join(i for i in ids if "flash" in i and "tts" not in i))
else:
    print(r.text[:500])
for model in [config.require("LLM_MODEL"), *config.LLM_FALLBACK_MODELS]:
    r = httpx.post(f"{base}/chat/completions", headers=h, timeout=60,
                   json={"model": model, "messages": [{"role": "user", "content": "diga ok"}]})
    print("chat", model, r.status_code, r.text[:300].replace("\n", " "))
