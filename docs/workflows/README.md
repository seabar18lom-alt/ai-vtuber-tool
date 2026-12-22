# GitHub Actions 워크플로 원본

Pickle GitHub App 토큰에는 `workflows` 파일 푸시 권한이 없어 `.github/workflows/build-windows-exe.yml`을
리포지토리에서 직접 커밋할 수 없습니다.

GitHub 웹에서 `.github/workflows/build-windows-exe.yml` 새 파일을 만들고 이 폴더의
`build-windows-exe.yml` 내용을 그대로 붙여넣은 뒤 Commit 하면 Actions 탭에 워크플로가 등록됩니다.
