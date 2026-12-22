#!/usr/bin/env bash
# Put the lite Appy's voice service on the Mac mini and (re)start it under launchd.
# Run on the workstation, in Appy's folder: appy_voice/deploy/deploy.sh
#
# Needs: `ssh macmini` working, MEMORY_URL in .env (the voice listens on the same address), and
# Kokoro's two files here. The first run makes the service's key and adds LITE_VOICE_URL and
# LITE_VOICE_TOKEN to .env. It touches nothing of the memory service.
set -euo pipefail

ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../.." && pwd)"
HOST="${APPY_MAC_HOST:-macmini}"
PORT=8766
cd "$ROOT"
[[ -f .env ]] || { echo "deploy: no .env in $ROOT: run it in the folder Appy runs from" >&2; exit 1; }

setting() { { grep -E "^$1=" .env || true; } | tail -1 | cut -d= -f2- | sed -E "s/^([\"'])(.*)\1$/\2/"; }
model="$(setting KOKORO_MODEL)"; voices="$(setting KOKORO_VOICES)"
model="${model:-kokoro-v1.0.onnx}"; voices="${voices:-voices-v1.0.bin}"
for f in "$model" "$voices"; do
    [[ -f "$f" ]] || { echo "deploy: $f isn't here" >&2; exit 1; }
done
address="$(setting MEMORY_URL | sed -E 's#^https?://##; s#[:/].*$##')"
[[ -n "$address" ]] || { echo "deploy: MEMORY_URL isn't set in .env, so the Mac's address is unknown" >&2; exit 1; }

url="$(setting LITE_VOICE_URL)"; token="$(setting LITE_VOICE_TOKEN)"
if [[ -z "$token" ]]; then
    token="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
    printf '\n# The lite Appy'"'"'s voice on the Mac mini (made by appy_voice/deploy/deploy.sh)\nLITE_VOICE_TOKEN=%s\n' "$token" >> .env
    echo "deploy: made a key, added LITE_VOICE_TOKEN to .env"
fi
if [[ -z "$url" ]]; then
    url="http://$address:$PORT"
    printf 'LITE_VOICE_URL=%s\n' "$url" >> .env
    echo "deploy: added LITE_VOICE_URL to .env"
fi

echo "deploy: copying code and voice files to $HOST:~/appy-voice (about 350 MB the first time)"
ssh "$HOST" 'mkdir -p ~/appy-voice/tests'
rsync -a --delete --exclude __pycache__ appy_voice/ "$HOST":appy-voice/appy_voice/
rsync -a tests/__init__.py tests/test_voice_service.py "$HOST":appy-voice/tests/
rsync -aL "$model" "$HOST":appy-voice/kokoro.onnx
rsync -aL "$voices" "$HOST":appy-voice/voices.bin
# over stdin, so the key is never in a command line
printf 'LITE_VOICE_TOKEN=%s\nVOICE_HOST=%s\nVOICE_PORT=%s\nKOKORO_MODEL=kokoro.onnx\nKOKORO_VOICES=voices.bin\n' \
    "$token" "$address" "$PORT" | ssh "$HOST" 'umask 077; cat > ~/appy-voice/.env.new && mv ~/appy-voice/.env.new ~/appy-voice/.env'

echo "deploy: venv, deps and tests on $HOST"
ssh "$HOST" 'bash -s' <<'REMOTE'
set -euo pipefail
cd ~/appy-voice
# Kokoro needs a newer Python than macOS's own 3.9
if [[ ! -x .venv/bin/python ]]; then
    py=""
    for p in /opt/homebrew/bin/python3.1[0-9] "$(command -v python3 || true)"; do
        if [[ -x "$p" ]] && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then py="$p"; fi
    done
    [[ -n "$py" ]] || { echo "deploy: no Python 3.10 or newer on the Mac (brew install python)" >&2; exit 1; }
    "$py" -m venv .venv
fi
.venv/bin/python -m pip install -q --disable-pip-version-check -r appy_voice/requirements.txt httpx
.venv/bin/python -m unittest tests.test_voice_service 2>&1 | tail -3
plist=~/Library/LaunchAgents/local.appy.voice.plist
mkdir -p ~/Library/LaunchAgents
cp appy_voice/deploy/local.appy.voice.plist "$plist"
job="gui/$(id -u)/local.appy.voice"
launchctl bootout "$job" 2>/dev/null || true
# bootout returns before the old job is gone; bootstrapping too soon fails with error 5
for _ in $(seq 1 20); do launchctl print "$job" >/dev/null 2>&1 || break; sleep 0.5; done
launchctl bootstrap "gui/$(id -u)" "$plist"
echo "deploy: service (re)started; log at ~/appy-voice/service.log"
REMOTE

# One real sentence, not played: the voice loads for it and leaves a minute later
for _ in $(seq 1 20); do
    if bytes=$(printf 'header = "Authorization: Bearer %s"\n' "$token" | curl -fsS -m 30 -K - \
        -H 'Content-Type: application/json' -d '{"text": "Evening, sir."}' \
        -o /dev/null -w '%{size_download}' "$url/speak" 2>/dev/null) && (( bytes > 10000 )); then
        echo "deploy: OK, he can speak at $url"
        exit 0
    fi
    sleep 0.5
done
echo "deploy: no voice from $url (see ~/appy-voice/service.log on the Mac)" >&2
exit 1
