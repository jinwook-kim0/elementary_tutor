# Elementary Tutor 설치 지침

저장소 루트에서 `./install.sh` 또는 `./install.sh codex`를 실행하면 [Codex CLI](https://developers.openai.com/codex/cli/reference/)가, `./install.sh claude`를 실행하면 [Claude Code](https://code.claude.com/docs/en/cli-reference)가 이 지침으로 대화를 시작합니다. 다른 도구에서도 이 파일을 읽고 설치해 달라고 요청할 수 있습니다. 설치 중에는 `install.sh`를 다시 호출하지 마세요.

## 설치를 맡은 AI에게

이 문서를 읽고 환경 조사부터 설치, 필요한 수정, 실행과 검증까지 진행하세요. 아래 내용은 이 앱을 개발한 가정에서 **Codex CLI 기준**으로 실제 사용하는 구성입니다. 선택한 CLI와 설치할 컴퓨터에 맞게 같은 기능을 구현하세요. 독해 글을 수집하거나 수집 일정을 활성화하기 전에 반드시 4절에서 사용자와 출처를 확정하세요.

1. 먼저 저장소와 실행 환경을 조사하세요. 운영체제, 실행 계정, Python과 Codex CLI, 기존 서비스와 데이터, 접속할 네트워크, 프린터와 연동 가능한 서비스를 직접 확인하세요. 문서와 코드가 다르면 해당 버전의 코드를 기준으로 하세요.
2. 현재 구성으로 가능한 일과 이 환경에서 결정이 필요한 일을 짧게 설명하세요. 직접 확인할 수 없는 사용 목적과 선호만 물어보세요. 기기가 검색되지 않더라도 사용자가 다른 곳에서 쓰고 있을 수 있습니다.
3. 기존 방식이 맞으면 재사용하세요. 맞지 않으면 **현장에서 가능한 대안을 직접 찾아** 사용자에게 추천하고 이유를 설명하세요. 사용자가 선택한 방식에 필요한 설정과 코드 수정을 직접 하고 검증하세요. 연동 하나가 보류돼도 독립적으로 가능한 설치는 계속하세요.
4. 사용자가 동의한 범위에서 작업하세요. 실제 인쇄, 외부 메시지 발송, 네트워크 공개 범위 변경, 유료 호출은 진행 전에 범위를 확인하세요. 비밀번호와 토큰은 사용자에게 로컬에서 입력하도록 안내하고 대화, 로그, Git에 남기지 마세요.

## 1. 기존 설치와 학습 기록 확인

- `README.md`와 관련 소스를 확인하세요. `git status`로 사용자 변경을 구분하고, 배포본에 `static/`, `instruction_defaults/`, `instruction_protocol/`, Python 모듈, 채점 스키마가 들어 있는지 확인하세요.
- `data/students/<학생>/`에 프로필, 직접 편집한 지침, 과목별 학습 기록과 Codex 세션 ID가 있습니다. 기사 자료와 일부 연동 설정은 `data/`에 함께 있습니다. 세션을 이어 쓰려면 서비스 계정의 Codex 실행 환경과 세션 기록도 보존하세요.
- 기존 서버는 시작 시 기록을 이전하고 대기 중인 인쇄와 알림을 재개할 수 있습니다. 재설치라면 진행 중인 작업을 확인하고, 쓰기를 멈춘 상태에서 `data/` 전체와 현재 설정을 백업하고 복구 가능 여부를 확인하세요. 같은 데이터로 두 서버를 동시에 실행하지 마세요.

## 2. 실행 환경 준비

현재 서버는 Linux에서 Python 3.10으로 `tutor.py`를 실행합니다. Python 표준 HTTP 서버가 `static/`도 제공합니다. 설치할 컴퓨터의 운영체제와 패키지 관리 방식에 맞춰 독립된 Python 환경을 준비하세요. 아래 명령의 `python`은 이 환경의 인터프리터를 가리킵니다.

- `tutor.py`는 [Python 3.13에서 제거된 cgi](https://docs.python.org/3/library/cgi.html)를, 세션과 데이터 잠금은 [Unix용 fcntl](https://docs.python.org/3/library/fcntl.html)을 사용합니다. 현 코드에는 Python 3.10~3.12가 적합합니다. 다른 환경에서는 파일 잠금, 모델 목록 조회에 쓰는 프로세스 통신, SQLite, `Asia/Seoul` 시간대까지 확인하세요.
- 아래는 호환되는 Python으로 만든 가상환경에서 저장소 루트를 기준으로 실행하는 명령입니다. 기존 `.deps/`가 있으면 가상환경보다 먼저 로드될 수 있으니 실제 모듈 경로도 확인하세요.

```sh
python -m pip install -r requirements.txt
python -m pip check
python -c "import PIL, pillow_heif, reportlab, zxingcpp, tutor, reading_tutor"
```

- 한글 PDF는 `tutor.py`의 `FONT_PATH`와 `reading_tutor.py`의 `worksheet_pdf`에서 `/usr/share/fonts/truetype/nanum/` 아래 `NanumGothic.ttf`와 `NanumGothicBold.ttf`를 참조합니다. 실제 글꼴과 경로에 맞추고 두 종류의 PDF를 확인하세요.

### 학습에 사용할 CLI 연결

스크립트는 설치 대화를 시작합니다. 저장소의 앱은 여전히 Codex를 호출하므로 **선택한 CLI가 실제 채점에도 쓰이도록** 연결하세요. 사용자가 설치용과 학습용 도구를 따로 지정했다면 그 선택을 따르세요.

- **웹 서버 실행 계정**으로 선택한 CLI의 버전과 로그인 상태를 확인하세요. Codex에서는 `codex --version`과 `codex login status`를 사용합니다. 서비스 시작 시에도 같은 실행 파일, 홈 디렉터리, 인증 정보를 사용할 수 있어야 합니다.
- `tutor_codex.py`는 `codex exec`와 `resume`으로 이미지와 지침을 전달하고 구조화된 결과와 세션 ID를 받습니다. `model_catalog.py`는 `codex app-server`로 모델 목록을 조회합니다.
- `model_catalog.py`가 조회한 사용 가능 모델을 확인하세요. 기본값은 `gpt-6.2-sol`, `medium`이며 `TUTOR_CODEX_MODEL`과 `TUTOR_CODEX_EFFORT`, 학생 및 과목별 설정으로 변경할 수 있습니다. QR로 방향을 알 수 없을 때 `photo_uploads.py`가 별도로 호출하는 `gpt-6.2-sol`, `low`도 확인하세요.
- **Claude Code 등 다른 CLI를 선택했다면** 설치된 버전의 기능을 확인하고 공통 호출부와 모델 설정을 직접 수정하세요. 사진 입력, 응답 형식 검증, 도구 권한 제한, 학생·과목별 대화 재개와 별도 기사 분류 세션을 유지하세요. 기존 세션 ID는 도구별로 분리해 보존하세요. 서버 실행 모드, 화면과 예약 작업까지 점검하고 선택한 CLI만으로 채점과 후속 대화가 가능한지 확인하세요.

## 3. 접속 주소와 상시 실행

현재는 `elementary-tutor.service`로 사용자 systemd 서비스를 실행하고, 가족이 내부망과 VPN에서 휴대폰으로 접속합니다. 이 앱에는 로그인이나 학생·보호자 간 접근 제어가 없습니다. 실제 서비스를 시작하기 전에 아래 연동 설정과 대기 중인 작업을 확인하세요.

- 어느 기기에서 접속할지 확인하고 필요한 범위에서만 서버를 열어 주세요. `--host` 기본값은 `0.0.0.0`입니다. 저장소의 방화벽 규칙, IP, 서비스 경로와 계정은 기존 가정의 값입니다. 그대로 적용하거나 인터넷에 직접 공개하지 마세요.
- `--host`와 `--port`는 서버가 요청을 받는 주소입니다. `TUTOR_BASE_URL`은 학생 휴대폰에서 열 수 있는 주소로 명시하세요. 생략하면 `worksheet_qr.py`의 기존 집 주소가 QR에 들어갑니다. 독해 CLI의 `--base-url` 또는 `TUTOR_READING_BASE_URL`, 보호자 알림 주소도 실제 접속 환경과 맞추세요.
- 정상 실행 명령은 `python tutor.py serve --host <바인딩 주소> --port <포트> --mode codex`입니다. 현재 포트는 `8765`입니다. 사용자가 원하는 가동 시간에 맞춰 시작과 재시작을 구성하고 작업 디렉터리, Python 경로, `PATH`, 환경 변수가 재시작 후에도 유지되는지 확인하세요.

## 4. 현장에서 연결할 기능

### 프린터

현재는 복습 문제가 생기면 `tutor.py`의 `publish`가 PDF를 만들고, 루트에 `printer.json`이 있으면 자동 인쇄를 예약합니다. `submit_pdf_to_printer`는 `destination`에 적힌 큐로 `lp`를 실행합니다. **저장소에 이미 개발자의 프린터 설정이 포함돼 있습니다.**

사용할 프린터가 있는지, 서버 계정에서 접근할 수 있는지 확인하세요. 사용자가 자동 인쇄를 원하면 실제 큐에 맞추세요. 프린터가 없거나 기존 방식으로 출력할 수 없다면 학습지를 어떻게 사용하고 싶은지 묻고, 그 환경에 맞는 방법을 제안해 적용하세요. 첫 채점 전에 예제 설정으로 인쇄가 예약되지 않는지 확인하세요. PDF 생성과 실제 출력 성공은 구분해서 검증하세요.

### 보호자 알림

현재는 알림을 켠 학생의 문제집·복습 채점과 독해 첫 사진 채점이 끝나면 MQTT로 결과를 발행합니다. Home Assistant 자동화가 정답 수, 전체 문항 수, 짧은 코멘트와 결과 링크를 보호자 휴대폰에 보냅니다.

- `grading_notifications.py`의 `origin_for`는 `data/mqtt-notify.conf`, `data/mqtt-notify.json`의 `result_origin`, 학생별 `notify` 설정을 확인합니다. `result_origin`에는 경로 없이 접속 주소와 포트를 넣으세요. 학생 알림은 `/result/<학생>`에서 설정합니다.
- `send`는 [`mosquitto_pub`](https://mosquitto.org/man/mosquitto_pub-1.html)의 `-o`로 접속 설정을 읽어 `elementary_tutor/<학생>/graded`에 발행합니다. `home-assistant-notification.yaml`의 학생 ID와 알림 수신 기기는 실제 값으로 맞추세요.
- 알림을 원하는지, 누가 평소 어떤 서비스로 받을 수 있는지 확인하세요. 현재 방식이 적합하지 않다면 사용 환경에 맞는 방식을 제안하세요. Telegram 같은 외부 서비스는 선택에 따라 설치 현장에서 연동 코드를 작성해야 합니다.
- 다른 경로를 구현할 때는 `send`와 함께 **알림 생성 여부를 결정하는 `origin_for`**도 살피세요. MQTT 설정이 없어도 선택한 경로가 작동해야 합니다. `tutor.py`와 `reading_submission.py` 양쪽에서 학생별 수신 설정, 결과 링크, 재시도와 중복 방지를 확인하세요. 가상 데이터로 먼저 시험하고, 실제 수신과 휴대폰에서 링크가 열리는지 따로 확인하세요.

### 독해 자료 출처를 먼저 결정하기

**각 설치자가 개인 학습에 쓸 글을 자신의 컴퓨터에서 직접 수집합니다.** 개발자나 다른 사용자의 기사 DB, 원문, 백업을 가져오지 마세요. `data/`는 Git에서 제외되어 있습니다. 별도로 배포 파일을 만들 때도 DB, 원문, 학습지와 백업이 포함되지 않도록 `data/` 전체를 제외하세요.

설치된 버전의 `reading_sources.py`에서 `SOURCES`와 기존 설정을 확인하세요. 현재 후보는 [어린이동아](https://kids.donga.com/)와 [토끼풀신문](https://www.tokipul.net/)입니다. 사용자에게 실제 후보 목록과 함께 다음 사항을 설명하고 **답을 기다리세요**.

> 설치 중에 선택한 출처의 RSS와 최신 기사 목록에서 글을 직접 수집합니다. 원문은 이 컴퓨터에 저장하고, 분류와 출제를 위해 본문을 선택한 AI 서비스에 보냅니다. 어떤 출처를 사용할까요? 빼고 싶은 곳이나 추가할 사이트·피드 주소가 있나요?

- 답변 전에는 시험 수집과 자동 수집 등록을 보류하고 다른 설치 작업을 진행하세요. 사용자가 선택한 출처만 수집·분류·신규 출제에 쓰도록 설정하세요. 현재 `python reading_sources.py`와 `python reading_classifier.py --collect` 모두 `SOURCES` 전체를 순회합니다.
- 새 출처는 이용 조건과 제공 방식을 확인한 뒤 목록 탐색, 본문·문단 추출, 출처 표시와 중복 방지를 구현하세요. 허용된 범위에서 소량으로 검증하세요. `--tokipul-archive`는 전체 목록 수집용이며 현재 `SOURCES[1]`에 의존하므로 출처 변경 시 확인하세요. 전체 수집은 별도 요청이 있을 때만 실행하세요.
- 출처를 제외하면 기존 DB에서 가져오는 `reading_classifier.py`의 분류 대상과 `reading_tutor.py`의 출제 후보도 확인하세요. 지난 학습지의 출처명과 기록은 유지하세요. 저장된 원문과 DB 행까지 삭제하는 일은 범위를 별도로 확인한 뒤 진행하세요.

### 설치 중 첫 수집과 분류 실행

출처가 확정되면 **설치 중에 다음 순서로 실행**하세요. 첫 수집을 예약 작업에 맡기면 설치 직후에는 출제할 글이 없습니다. 사용자가 수집을 보류하거나 모든 출처를 제외하면 독해 자료 준비가 보류됐음을 알리세요.

1. 선택한 출처만 활성화했는지 확인한 뒤 `python reading_sources.py`를 실행하세요. 처음에는 로컬 DB와 Markdown 원문이 생성됩니다. 다시 설치할 때는 본인의 기존 자료를 유지하고 새 글만 수집하세요.
2. 출처별 신규·기존 건수와 오류를 확인하세요. `data/reading.sqlite3`의 `articles.markdown_path`는 `data/` 기준입니다. 실제로 파일이 존재하고 본문과 문단이 정상인지 확인하세요. 빈 DB만 생성됐다면 피드와 파싱 오류를 확인하고 다시 시도하세요.
3. `python reading_classifier.py --limit 4`로 미분류 글부터 분류하세요. 첫 실행에서 이미 수집했으므로 여기서는 `--collect`를 붙이지 않습니다. `--limit`은 한 번에 분류할 글의 상한입니다.
4. `reading_tutor.py`의 `candidate_articles` 기준으로 사용 가능 판정, 난이도, 최소 문단 수, 학생별 기출 여부를 확인하세요. 학생 등록 전이면 `student_profile.py`의 독해 기본값을 사용하세요. 후보가 없으면 동의한 사용량 안에서 미분류 글을 더 분류하세요. 자료가 소진되면 사용자와 출처나 수집 범위를 다시 정하세요.
5. 출처별 수집 건수, 분류 건수, 출제 후보 수를 사용자에게 알려 주세요. 해당 학생에게 맞는 후보가 한 편 이상 있어야 독해 자료 준비가 완료됩니다. 후보 확인만으로 학생의 실제 학습지를 발행하거나 인쇄하지 마세요.

### 이후 새 글 수집과 아침 학습지

- 현재 `elementary-reading-classify.timer`가 한국 시각 자정에 `elementary-reading-classify.service`를 통해 `python reading_classifier.py --collect`를 실행합니다. 자동 수집을 원하면 첫 수집 때 확정한 출처에 한해 새 글을 수집하고 학생과 분리된 세션으로 분류하도록 설정하세요. 원문은 `data/reading-articles/`에 Markdown으로, 분류와 경로는 `data/reading.sqlite3`에 저장합니다.
- `python reading_tutor.py issue <학생> --base-url <접속 주소>`는 실제 발행 기록을 남기므로 시험용 학생과 구분하세요.

### Home Assistant 아침 인쇄 설정

자동 인쇄를 원하는 경우에만 진행하세요. [자동화 템플릿](home-assistant-reading-print.yaml)은 평일 오전 9시에 실행하며, 호출 스크립트가 한국 공휴일을 제외합니다.

1. 학습 서버의 `data/reading-print-student`에 등록된 학생 아이디 한 개를 한 줄로 저장하세요. 예를 들어 학습 주소가 `/sample/독해`라면 파일 내용은 `sample`입니다. 기존 설치를 업데이트할 때도 이 파일을 확인하세요. 서버는 요청마다 이 값을 읽으며, 대상이 없거나 잘못되면 인쇄하지 않습니다.
2. HA에 자동화와 호출 스크립트가 이미 있다면 기존 ID와 이름을 유지하고 중복 추가하지 마세요. 신규 설치라면 [호출 스크립트](home_assistant_reading_print.py)를 HA의 `/config/elementary_tutor_reading_print.py`로 복사하고, 복사본의 요청 주소를 HA에서 접근할 수 있는 학습 서버의 `/internal/reading/daily-print`로 맞추세요. HA의 Python에서 `holidays`를 사용할 수 있는지 확인하세요.
3. HA의 `/config/.elementary_tutor_reading_print_token`과 학습 서버의 `data/reading-print-token`에는 동일한 비밀값을 설정하세요. 기존 값을 보존하고 접근 권한을 제한하세요.
4. HA의 `configuration.yaml`에 아래 항목을 병합하세요. 기존 `shell_command`가 있다면 그 아래에 명령만 추가하세요.

```yaml
shell_command:
  elementary_tutor_reading_print: "python3 /config/elementary_tutor_reading_print.py"
```

5. 템플릿의 목록 항목을 HA의 `automations.yaml`에 추가하거나, `!include_dir_merge_list`로 불러오는 자동화 폴더에 파일로 복사하세요. 사용자가 원하는 시각과 요일을 맞추고 HA 설정을 검증한 뒤 적용하세요. 이 방식에서는 이후 HA에 복사한 파일이 동작합니다. 학생만 변경할 때는 서버의 `data/reading-print-student`만 바꾸세요.
6. HA에서 호출 스크립트의 `--check-date YYYY-MM-DD`로 평일과 휴일 판단을 인쇄 없이 시험하세요. 실제 발행과 인쇄는 사용자와 합의한 범위에서 확인하세요.

## 5. 실행 검증과 인계

1. 운영 데이터, 인증 파일, `printer.json`을 제외한 임시 복사본에서 아래처럼 점검하세요. 포트는 비어 있는 것을 쓰세요. `manual`은 화면 확인용이며 인쇄·알림 등 모든 부수 효과를 차단하지는 않습니다.

```sh
python -m unittest discover -s tests -v
python tutor.py serve --host 127.0.0.1 --port 18765 --mode manual
```

2. `/sample`에서 시험 학생을 등록하고 `/sample/수학`, `/sample/국어`, `/sample/독해`, `/result/sample`과 재시작 후 기록을 확인하세요. JPEG·HEIC 처리, 한글 PDF와 QR 목적지도 확인하세요.
3. 서비스 계정에서 자동 채점 모드(현재 `--mode codex`)로 실행하세요. 동의받은 시험 자료로 사진 제출, 채점, 결과 조회와 후속 대화까지 확인하세요. 선택한 연동은 각각 최종 결과까지 검증하세요. 확인할 수 없는 단계와 이유를 남기세요.
4. 사용자에게 학생 등록 주소 `/<학생 아이디>`와 보호자 주소 `/result/<학생 아이디>`, 실행·중지·재시작 방법, 로그와 백업 위치를 알려 주세요. 이 컴퓨터에서 바꾼 파일과 이유, 검증한 기능, 보류한 항목을 구분하고 업데이트 때 유지할 설정을 기록하세요.
5. 다음부터는 [업데이트 지침](update.md)에 따라 `./update.sh` 또는 `./update.sh claude`로 업데이트할 수 있다고 알려 주세요. 설치한 커밋이나 배포 버전을 `data/instruction-updates/`에 기록하세요. ZIP 설치이거나 설치 과정에서 `instruction_defaults/`를 수정했다면 다음 비교를 위해 원래 배포본의 기본 지침과 설치 후 사용한 기본 지침도 이곳에 구분해 보관하세요.
