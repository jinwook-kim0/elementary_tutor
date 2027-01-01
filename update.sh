#!/bin/sh
set -eu

usage() {
    printf '%s\n' '사용법: ./update.sh [codex|claude]  (기본값 Codex)'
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
if [ ! -r update.md ] || [ ! -s update.md ]; then
    printf '%s\n' '업데이트 지침 update.md를 읽을 수 없습니다. 배포 파일을 확인하세요.' >&2
    exit 1
fi
if ! command -v "$cli" >/dev/null 2>&1; then
    printf '%s\n' "$cli 명령을 찾지 못했습니다. CLI 설치와 PATH를 확인하세요." >&2
    exit 127
fi

exec "$cli" "저장소 루트의 update.md를 먼저 끝까지 읽고 이 설치를 업데이트해 줘. git pull 전에 이전 기본 지침과 학생별·과목별 지침을 비교하고 새 버전의 변경을 요약해 줘. 개인 설정을 유지할 수 있는 작업은 알아서 진행하고, 지침이 충돌하거나 판단이 필요한 부분만 추천안과 함께 물어본 뒤 내 답을 반영해 줘. 적용 후 결과까지 검증해 줘."
