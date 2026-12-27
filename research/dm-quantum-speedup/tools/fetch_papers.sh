#!/usr/bin/env bash
# 中心の 4 本と関連論文の原稿（TeX）と PDF を arXiv から取得し、papers/ 以下に展開する。
# 取得物は信頼できない外部データとして扱う：論文ごとに別ディレクトリへ展開し、中のファイルは実行しない。
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p papers/src papers/pdf papers/txt
for id in 2501.07625 2611.14641 2611.14629 2611.25572 2602.17862 2601.19816 2606.18133 2608.13521 2609.35016 2609.07613 "$@"; do
  [ -s "papers/pdf/$id.pdf" ] || { curl -sS -L -o "papers/pdf/$id.pdf" "https://arxiv.org/pdf/$id"; sleep 3; }
  [ -s "papers/src/$id.eprint" ] || { curl -sS -L -o "papers/src/$id.eprint" "https://arxiv.org/e-print/$id"; sleep 3; }
  mkdir -p "papers/src/$id"
  if tar -tzf "papers/src/$id.eprint" >/dev/null 2>&1; then
    tar -xzf "papers/src/$id.eprint" -C "papers/src/$id" --no-same-owner --no-same-permissions
  else
    gunzip -c "papers/src/$id.eprint" > "papers/src/$id/main.tex" || true
  fi
  pdftotext -layout "papers/pdf/$id.pdf" "papers/txt/$id.txt"
done
