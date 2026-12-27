# Elementary Tutor

초등학생이 종이 문제집을 풀고, 아이폰으로 찍어 올린 뒤, 채점과 피드백을 받는 가정용 학습 웹앱입니다. Codex CLI가 학생별 학습 세션을 이어서 사용합니다.

[GitHub Sponsors에서 후원하기](https://github.com/sponsors/jinwook-kim0)

## 학습 화면

실제 학습 기록에서 각 과목의 피드백 화면을 발췌했습니다.

| 수학 · 단계별 풀이 | 읽기 · 요약 피드백 | 국어 · 문맥 단서 |
| --- | --- | --- |
| <img src="docs/screenshots/math-feedback.png" alt="대분수와 단계별 풀이가 표시된 수학 채점 화면" width="280"> | <img src="docs/screenshots/reading-feedback.png" alt="요약문과 수정 피드백이 표시된 읽기 화면" width="280"> | <img src="docs/screenshots/korean-feedback.png" alt="문장 속 단서를 짚어 주는 국어 오답 해설 화면" width="280"> |

## 학습 흐름

- **수학** · 사진으로 채점하고, 확인할 수 있는 풀이를 따라가며 어디서 잘못됐는지 설명합니다. 복습 문제가 생기면 PDF로 만들고 연결된 프린터로 보냅니다.
- **국어** · 문제와 보기, 지문이 담긴 사진으로 채점합니다. 오답 해설은 문맥에서 어디를 다시 읽어야 하는지 짚고, 필요하면 새 문장이나 지문으로 복습 문제를 만듭니다.
- **읽기** · 분류해 둔 글에서 지문을 골라 객관식 두 문항과 요약 한 문항으로 학습지를 만듭니다. 학습지 QR로 제출 화면을 열고, 사진 피드백을 읽은 뒤 요약을 고쳐 씁니다.
- **보호자 기록** · `/result/<학생>`에서 과목별 기록을 확인합니다. 과목별로 Codex 모델과 추론 수준을 고를 수 있습니다.

## 프로젝트 구성

| 파일 | 역할 |
| --- | --- |
| [tutor.py](tutor.py) · [static/](static/) | 사진 업로드, 학습 화면, 채점 기록, 복습 인쇄 |
| [instructions.md](instructions.md) · [korean_instructions.md](korean_instructions.md) | 수학·국어 채점 지침 |
| [reading_sources.py](reading_sources.py) · [reading_classifier.py](reading_classifier.py) | 읽기 자료 수집과 분류 |
| [reading_tutor.py](reading_tutor.py) · [reading_submission.py](reading_submission.py) | 읽기 학습지 발행과 요약 평가 |

Python과 Codex CLI를 사용하는 개인 학습 프로젝트입니다. 가정에서 쓰는 프린터, Home Assistant, 방화벽, 서버 일정은 로컬 환경에 맞춰 설정합니다. 학습 데이터와 인증 파일은 `data/`에 저장하며, 저장소에는 위의 화면 예시만 포함합니다.
