#!/bin/sh
set -eu

usage() {
    printf '%s\n' '사용법: ./install.sh [codex|claude]  (기본값 codex)'
}

if [ "$#" -gt 1 ]; then
    usage >&2
    exit 2
fi
cli=${1-codex}
case "$cli" in
    codex|claude) ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
esac

CDPATH='' cd -P -- "$(dirname -- "$0")"
if [ ! -r install.md ] || [ ! -s install.md ]; then
    printf '%s\n' '설치 지침 install.md를 읽을 수 없습니다. 배포 파일을 확인하세요.' >&2
    exit 1
fi
if ! command -v "$cli" >/dev/null 2>&1; then
    printf '%s\n' "$cli 명령을 찾지 못했습니다. CLI 설치와 PATH를 확인하세요." >&2
    exit 127
fi

exec "$cli" "저장소 루트의 install.md를 먼저 끝까지 읽고 이 컴퓨터에 설치해 줘. $cli CLI로 환경 조사부터 구현과 검증까지 진행해 줘. 독해는 먼저 나와 출처를 확정하고, 선택한 출처에서 이 컴퓨터로 직접 첫 수집과 분류를 실행한 뒤 설치 중에 출제 후보까지 확인해 줘. 다른 사람의 기사 DB나 원문을 가져오지 마."
