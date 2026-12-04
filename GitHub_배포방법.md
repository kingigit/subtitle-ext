# GitHub로 exe 만들어 배포하기

이 폴더를 GitHub에 올리면 GitHub가 Windows 환경에서 exe를 자동으로 만들어 줍니다.
내 컴퓨터에 Python을 설치할 필요가 없습니다.

## 1. 저장소 만들기 (처음 한 번만)

1. https://github.com 에 로그인합니다. 계정이 없으면 가입하세요.
2. 오른쪽 위 **+** → **New repository** 를 누릅니다.
3. Repository name에 예를 들어 `hardsub-extractor` 를 입력합니다.
4. **Public** 을 고르고 **Create repository** 를 누릅니다.
   - Public으로 해야 링크만 받은 사람도 프로그램을 내려받을 수 있고, 자동 빌드도 무료입니다.
   - Private으로 하면 무료 빌드 시간에 한도가 있고(Windows는 2배로 차감), 받는 사람도 저장소 접근 권한이 있어야 합니다.

## 2. 파일 올리기

1. 새 저장소 화면에서 **uploading an existing file** 링크를 누릅니다.
2. 압축을 푼 폴더 **안의 내용 전부**를 끌어다 놓습니다. `.github` 폴더도 꼭 포함해야 합니다.
   - Mac에서는 `.github` 폴더가 숨겨져 보이지 않으면 Finder에서 `Cmd + Shift + .` 을 누르세요.
3. 아래쪽 **Commit changes** 를 누릅니다.
4. 저장소 첫 화면에 `.github` 폴더가 보이는지 확인하세요.
   안 보이면 **Add file → Create new file** 을 눌러 파일 이름에
   `.github/workflows/build-windows.yml` 을 입력하고, 같은 이름의 파일 내용을 붙여 넣은 뒤 저장하세요.

## 3. 시험 빌드

1. 저장소 위쪽 **Actions** 탭 → 안내가 나오면 워크플로를 사용하도록 허용합니다.
2. 왼쪽 **Build Windows EXE** → 오른쪽 **Run workflow** → **Run workflow** 를 누릅니다.
3. 20~40분 정도 걸립니다. 초록색 체크가 뜨면 성공입니다.
4. 해당 실행 기록을 눌러 아래쪽 **Artifacts** 의 `HardsubExtractor-windows` 를 내려받아 직접 실행해 보세요.
   (Artifacts는 로그인한 사람만 받을 수 있고 30일 뒤 지워지니, 배포는 아래 4번으로 하세요.)

빨간 X가 뜨면 실패입니다. 실행 기록에서 빨간 단계를 펼친 뒤 로그를 복사해서 Claude에게 보내 주세요.

## 4. 배포 (여러 사람에게 나눠 주기)

1. 저장소 오른쪽 **Releases → Create a new release** 를 누릅니다.
2. **Choose a tag** 에 `v1.0` 을 입력하고 **Create new tag** 를 누릅니다.
3. 제목(예: `자막 추출기 v1.0`)을 입력하고 **Publish release** 를 누릅니다.
4. 자동 빌드가 끝나면(20~40분) 릴리스에 `HardsubExtractor-windows.zip` 이 붙습니다.
5. 사람들에게는 아래 링크를 주면 됩니다. 항상 최신 버전 페이지로 연결됩니다.
   `https://github.com/내아이디/hardsub-extractor/releases/latest`

받는 사람은 zip 압축을 풀고 `HardsubExtractor.exe` 를 실행하면 됩니다(설명은 zip 안의 README.txt).

## 5. 업데이트

- 유튜브 다운로드가 막혔을 때: 아무것도 고치지 않아도 됩니다. 새 릴리스(`v1.1` 등)를 발행하면
  빌드할 때 최신 yt-dlp가 자동으로 들어가서 대부분 해결됩니다.
- 프로그램을 고쳤을 때: 바뀐 `hardsub_extractor.py` 를 저장소에 다시 올리고(같은 이름으로 업로드하면 덮어씀)
  새 릴리스를 발행하세요.
