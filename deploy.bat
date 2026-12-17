@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ==================================================
echo   SyncInk Radio - Signed Release Deployment
echo ==================================================

set "VERSION=%~1"
set "COMMIT_MSG=%~2"

if "%VERSION%"=="" (
    set /p "VERSION=Enter release tag (for example v2.6.1): "
)

if "%VERSION%"=="" (
    echo [Error] Release tag cannot be empty.
    exit /b 1
)

rem 1. Validate semantic tag format, clean key setup (outside repo), and absence of tracked secrets
python -c "import os, re, subprocess, sys, shutil; ver = sys.argv[1].strip(); git_bin = shutil.which('git') or 'git'; assert re.match(r'^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$', ver), f'Invalid version tag: {ver} (use e.g. v2.6.1)'; repo = os.path.realpath(os.getcwd()); fmt = subprocess.run([git_bin, 'config', '--get', 'gpg.format'], capture_output=True, text=True).stdout.strip(); key = subprocess.run([git_bin, 'config', '--get', 'user.signingkey'], capture_output=True, text=True).stdout.strip(); assert fmt == 'ssh', 'Git gpg.format must be set to ssh (run: git config --global gpg.format ssh)'; assert key, 'Git user.signingkey is not set (run: git config --global user.signingkey ~/.ssh/syncink_release_signing.pub)'; key_path = os.path.expanduser(key); key_real = os.path.realpath(key_path) if os.path.exists(key_path) else ''; assert key_real and os.path.isfile(key_real), f'Signing public key file not found: {key}'; assert os.path.commonpath([repo, key_real]) != repo, 'Refusing: signing key must NOT live inside the repository folder.'; assert subprocess.run([git_bin, 'rev-parse', '-q', '--verify', f'refs/tags/{ver}'], capture_output=True).returncode != 0, f'Tag {ver} already exists locally.'; print(f'[Check] Release tag {ver} and external SSH key verified.')" "%VERSION%"
if errorlevel 1 (
    echo [Error] Pre-flight check failed. Aborting release.
    exit /b 1
)

rem 2. Check remote tags so we never overwrite or collide with existing tags
git fetch --tags origin >nul 2>&1
git ls-remote --tags origin "refs/tags/%VERSION%" | findstr /r "refs/tags/%VERSION%$" >nul 2>&1
if not errorlevel 1 (
    echo [Error] Release tag %VERSION% already exists on origin!
    exit /b 1
)

rem 3. Check branch before committing
for /f "delims=" %%B in ('git rev-parse --abbrev-ref HEAD') do set "CUR_BRANCH=%%B"
if not "%CUR_BRANCH%"=="main" (
    echo [Warning] Current branch is "%CUR_BRANCH%" instead of "main".
    set /p "CONFIRM_BRANCH=Continue releasing from %CUR_BRANCH%? [y/N]: "
    if /i not "!CONFIRM_BRANCH!"=="y" exit /b 1
)

rem 4. Run full verification suite before staging or tagging
where node >nul 2>&1
if not errorlevel 1 (
    echo [Step 1/4] Checking JavaScript syntax...
    node --check static\app.js
    if errorlevel 1 (
        echo [Error] static\app.js syntax check failed!
        exit /b 1
    )
)

echo [Step 2/4] Running full test suite...
python -m unittest discover -s tests -v
if errorlevel 1 (
    echo [Error] Unit tests failed! Aborting commit and tag.
    exit /b 1
)

rem 5. Check for changes and commit safely (never staging .env, tokens, DBs, or backups)
git status --porcelain > "%TEMP%\syncink_git_status.tmp"
for %%A in ("%TEMP%\syncink_git_status.tmp") do set "STATUS_SIZE=%%~zA"
del "%TEMP%\syncink_git_status.tmp" >nul 2>&1

if "%STATUS_SIZE%" NEQ "0" (
    if "%COMMIT_MSG%"=="" (
        set /p "COMMIT_MSG=Enter commit message for %VERSION%: "
    )
    if "!COMMIT_MSG!"=="" (
        echo [Error] Commit message is required when changes exist.
        exit /b 1
    )

    git add --all
    rem Explicitly guard sensitive paths in case gitignore rules change
    git reset -q HEAD -- .env .env.* *.db *.db-* *.sqlite* *.bak *.key *.pem data\backups data\autoplay_preferences.json data\bot.pid data\update.lock data\updater_state.json data\restart_notice.json >nul 2>&1

    python -c "import os, re, subprocess, shutil; git_bin = shutil.which('git') or 'git'; files = subprocess.run([git_bin, 'diff', '--cached', '--name-only'], capture_output=True, text=True, check=True).stdout.splitlines(); bad = [f for f in files if re.match(r'(?i)^(\.env(?!\.example$)|.*cookie.*|.*token.*)', os.path.basename(f)) or re.search(r'(?i)(\.db(-wal|-shm)?|\.sqlite\d*|\.bak|\.pem|\.key)$', f) or f.replace('\\','/').startswith('data/backups/') or f.replace('\\','/') == 'data/autoplay_preferences.json']; assert not bad, f'Blocked sensitive staged files: {bad}'; print(f'[Check] Verified {len(files)} staged file(s) contain no secrets/DBs/backups.')"
    if errorlevel 1 (
        git reset -q HEAD
        echo [Error] Sensitive files detected in staging area. Staged changes reset.
        exit /b 1
    )

    git diff --cached --quiet
    if not errorlevel 1 (
        echo [Info] No non-ignored changes remain to commit; tagging current HEAD.
    ) else (
        echo [Step 3/4] Committing changes (you may be prompted for your SSH key passphrase)...
        git commit -m "!COMMIT_MSG!"
        if errorlevel 1 (
            echo [Error] Git commit failed!
            exit /b 1
        )
    )
) else (
    echo [Step 3/4] Working tree clean; creating signed release tag on current HEAD...
)

rem 6. Create SSH-signed annotated release tag (Git asks natively for SSH passphrase)
echo [Step 4/4] Creating signed tag %VERSION% (enter your SSH key passphrase if prompted)...
git tag -s "%VERSION%" -m "SyncInk Radio release %VERSION%"
if errorlevel 1 (
    echo [Error] Failed to create signed tag %VERSION%!
    exit /b 1
)

rem Verify signature against configured user.signingkey before pushing
python -c "import os, subprocess, tempfile, shutil, sys; git_bin = shutil.which('git') or 'git'; ssh_kg = shutil.which('ssh-keygen') or r'C:\Windows\System32\OpenSSH\ssh-keygen.exe'; key = os.path.expanduser(subprocess.run([git_bin, 'config', '--get', 'user.signingkey'], capture_output=True, text=True).stdout.strip()); pub_line = ' '.join(open(key, 'r', encoding='utf-8').read().strip().split()[:2]); fd, p = tempfile.mkstemp(prefix='verify_', text=True); os.write(fd, f'syncink-release {pub_line}\n'.encode()); os.close(fd); r = subprocess.run([git_bin, '-c', 'gpg.format=ssh', '-c', f'gpg.ssh.program={ssh_kg}', '-c', f'gpg.ssh.allowedSignersFile={p}', 'verify-tag', sys.argv[1]], capture_output=True, text=True); os.remove(p); assert r.returncode == 0 and 'good \"git\" signature for syncink-release' in (r.stdout + r.stderr).lower(), r.stderr; print('[Check] Local SSH tag signature verified successfully.')" "%VERSION%"
if errorlevel 1 (
    echo [Error] Local signature verification failed for %VERSION%! Removing unverified tag.
    git tag -d "%VERSION%" >nul 2>&1
    exit /b 1
)

rem 7. Push branch and signed tag to GitHub
echo [Push] Pushing "%CUR_BRANCH%" and signed tag "%VERSION%" to origin...
git push origin "%CUR_BRANCH%"
if errorlevel 1 (
    echo [Error] Failed to push branch %CUR_BRANCH% to origin!
    exit /b 1
)

git push origin "%VERSION%"
if errorlevel 1 (
    echo [Error] Failed to push tag %VERSION% to origin!
    exit /b 1
)

echo ==================================================
echo   Successfully deployed %VERSION% to GitHub!
echo ==================================================
endlocal
