#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/cloud"
if ! command -v uv >/dev/null 2>&1; then
  printf '%s\n' '請先安裝 uv，再打開新的終端機。' 'https://docs.astral.sh/uv/getting-started/installation/' >&2
  exit 127
fi

case "${1:-}" in
  connect|setup)
    if ! command -v gcloud >/dev/null 2>&1; then
      echo '請先安裝 Google Cloud CLI。https://cloud.google.com/sdk/docs/install' >&2
      exit 127
    fi
    if [[ $# == 1 ]]; then
      if [[ ! -t 0 ]]; then
        echo "請在終端機執行，或傳入 ./cloud.sh $1 PROJECT_ID ACCOUNT" >&2
        exit 2
      fi
      printf '%s\n' '查登入帳號可用 gcloud auth list，查本機專案設定可用 gcloud config configurations list。'
      read -r -p 'Google 帳號（電子郵件）> ' account
      read -r -p '專案 ID（不要填顯示名稱或專案編號）> ' project
      if [[ -z "$account" || -z "$project" ]]; then
        echo '需要同時指定帳號與專案 ID，未變更任何雲端資源。' >&2
        exit 2
      fi
      if [[ "$1" == setup ]]; then
        read -r -p "將以 $account 在 $project 建立可能計費的資源。輸入 yes 才會部署 > " reply
        [[ "$reply" == yes ]] || { echo '取消部署。'; exit 0; }
      fi
      set -- "$1" "$project" "$account"
    fi
    ;;
esac
mkdir -p .state
exec uv run --no-project --python 3.12 --with-requirements requirements-runtime.txt python -u stage.py "$@"
