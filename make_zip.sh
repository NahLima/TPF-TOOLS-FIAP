#!/usr/bin/env bash
# Monta grupoNN_quantum_commerce.zip só com arquivos versionados ou não ignorados pelo git
# (nunca .env, .data/, venv/, logs). Uso: ./make_zip.sh 07
set -euo pipefail
cd "$(dirname "$0")"
NN="${1:?informe o número do grupo, ex.: ./make_zip.sh 07}"
OUT="grupo${NN}_quantum_commerce.zip"

FILES=$(git ls-files --cached --others --exclude-standard | grep -vE '^(make_zip\.sh|\.gitignore)$' \
        | while read -r f; do [ -e "$f" ] && echo "$f"; done)

# Barreira de segurança: nada de .env nem coisa com cara de chave
if echo "$FILES" | grep -qE '(^|/)\.env$'; then echo "ERRO: .env na lista" >&2; exit 1; fi
if echo "$FILES" | xargs grep -lIE '(sk-[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30,}|xox[bp]-[0-9A-Za-z-]+|LLM_API_KEY=[^ <]+$)' 2>/dev/null; then
  echo "ERRO: possível chave nos arquivos acima" >&2; exit 1
fi
for need in 01_desenho/fluxo.mmd 01_desenho/contract.md 01_desenho/policy_matrix.md \
            04_python/graph.py 04_python/grafo.mmd README.md; do
  echo "$FILES" | grep -qx "$need" || echo "aviso: falta $need" >&2
done
for need in 02_n8n 03_dify slide_resumo.pptx; do
  echo "$FILES" | grep -q "^$need" || echo "aviso: falta $need (pendente)" >&2
done

rm -f "$OUT"
echo "$FILES" | zip -q "$OUT" -@
echo "$OUT: $(echo "$FILES" | wc -l | tr -d ' ') arquivos"
