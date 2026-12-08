#!/bin/sh
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
FIX=$HERE/fixtures
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

mkdir -p "$work/bin" "$work/bin-no-openwiz" "$work/remote" "$work/runtime" \
  "$work/home-cwd/.openwiz/usage" "$work/plain-cwd" \
  "$work/installed/skills/launch-fleet/scripts/carried" \
  "$work/installed/skills/launch-fleet/scripts/github-app" \
  "$work/installed/skills/to-tickets" \
  "$work/installed/skills/setup/scripts"

cp "$HERE/loop.sh" "$HERE/fleet.sh" "$HERE/records.py" "$HERE/budget.py" \
  "$work/installed/skills/launch-fleet/scripts/"
cp "$HERE/carried/alarm.py" "$work/installed/skills/launch-fleet/scripts/carried/"
cp "$HERE/github-app/agent-token.py" "$work/installed/skills/launch-fleet/scripts/github-app/"
cp "$HERE/../../to-tickets/revision.sh" "$HERE/../../to-tickets/check-links.sh" \
  "$work/installed/skills/to-tickets/"
cp "$HERE/../../setup/scripts/settings.py" "$work/installed/skills/setup/scripts/"

printf '%s\n' 'import base64, json, sys' \
  'data = json.load(open(sys.argv[1]))["files"]["docs/agents/fleet.md"].encode()' \
  'text = base64.b64encode(data).decode()' \
  'body = "".join(text[n:n + 60] + "\n" for n in range(0, len(text), 60))' \
  'print(json.dumps({"type": "file", "encoding": "base64", "size": len(data), "content": body}))' \
  > "$work/contents.py"

printf '#!/bin/sh\nif [ $# = 2 ] && [ "$1" = api ] && [ "$2" = repos/synthetic-owner/synthetic-repo/contents/docs/agents/fleet.md ]; then\n  exec "%s" -I "%s" "%s"\nfi\nexec "%s" -I -S "%s" "$@"\n' \
  "$(command -v python3)" "$work/contents.py" "$work/world.json" \
  "$(command -v python3)" "$FIX/gh.py" > "$work/bin/gh"
chmod +x "$work/bin/gh"
cp "$work/bin/gh" "$work/bin-no-openwiz/gh"

cat > "$work/bin/openwiz" <<EOF
#!/bin/sh
printf '%s\n' "\$*" >> "$work/openwiz.log"
printf 'GH=%s GITHUB=%s KEY=%s\n' "\${GH_TOKEN:-unset}" "\${GITHUB_TOKEN:-unset}" "\${OPENWIZ_GITHUB_APP_KEY:-unset}" >> "$work/openwiz-env.log"
mode=\${FAKE_OPENWIZ_MODE:-ok}
case "\$mode" in
  ok)
    echo "SYNTHETIC_USAGE_STDOUT_MUST_NOT_LEAK"
    printf '{"lane":"local:claude:work","checked_at":"2026-11-01T12:00:00Z","status":"signed-in","used_percent":35}\n' >> ".openwiz/usage/history.v1.jsonl"
    exit 0 ;;
  refuse)
    echo "SYNTHETIC_REFUSE_SECRET_SENTINEL" >&2
    exit 5 ;;
  fail)
    echo "SYNTHETIC_FAIL_STDOUT_SENTINEL"
    echo "SYNTHETIC_FAIL_STDERR_SENTINEL" >&2
    exit 1 ;;
  hang)
    printf '%s\n' "\$\$" > "$work/hang.pid"
    sleep 60
    exit 0 ;;
esac
EOF
chmod +x "$work/bin/openwiz"

export PATH="$work/bin:$PATH" GH_REPO=synthetic-owner/synthetic-repo
export FAKE_GH_REMOTE="$work/remote" FAKE_GH_WORLD="$work/world.json" FAKE_GH_LOG="$work/gh.log"
export LAUNCH_FLEET_HOME="$work/home" LAUNCH_FLEET_CACHE="$work/cache"
export LAUNCH_FLEET_NOW=1793534400 TMPDIR="$work/runtime"
unset GH_TOKEN GITHUB_TOKEN OPENWIZ_GITHUB_APP_KEY FLEET_SPEC LAUNCH_FLEET_REVISION

jq --argjson now "$LAUNCH_FLEET_NOW" '.observed_at = $now | .budgets[] |= (.reset_at = ($now + 3600))' \
  "$HERE/carried/healthy.json" > "$work/observation.json"
export LAUNCH_FLEET_OVERLOAD_INPUT="$work/observation.json"
export LAUNCH_FLEET_OVERLOAD_STATE="$work/pause.json"

git -C "$work/remote" init -q
printf 'one\n' > "$work/remote/version"
git -C "$work/remote" add version
git -C "$work/remote" -c user.name=synthetic -c user.email=synthetic@example.invalid commit -qm one

jq '(.issues[] | select(.number == 12)) |= (.state = "CLOSED" | .comments += [
  {id: 1202, at: "2026-11-01T11:05:00Z", body: "launch-fleet: archived"}])
  | .pulls += [(.pulls[0] | .number = 22 | .closes = [12] | .mergedAt = "2026-11-01T11:00:00Z"
    | .files = [{filename: "src/store/store.rs", status: "modified"}])]' "$FIX/check.json" > "$work/world.json"
sh "$FIX/revision.sh" 10 > "$work/revision"
fingerprint=$(sha256sum < "$work/revision" | cut -d' ' -f1)
jq --arg fp "$fingerprint" '(.issues[].comments[]?.body) |= gsub("@@FP@@"; $fp)' \
  "$work/world.json" > "$work/approved.json"
mv "$work/approved.json" "$work/world.json"
cp "$work/world.json" "$work/world-off.json"
jq '.files["docs/agents/fleet.md"] |= (sub("\\| App \\| Synthetic, for the factory \\|\n"; "") + "| App identity | on |\n")' \
  "$work/world-off.json" > "$work/world-on.json"

printf '{"schema":"openwiz.settings.v1","version":1}\n' > "$work/home-cwd/.openwiz/settings.json"
printf '{"lane":"local:claude:work","checked_at":"2026-11-01T11:55:00Z","status":"signed-in","used_percent":20}\n' \
  > "$work/home-cwd/.openwiz/usage/history.v1.jsonl"
printf 'start #13: W3: widget page (spec #10)\n' > "$work/want"

direct_loop="$work/installed/skills/launch-fleet/scripts/loop.sh"

reset_logs() {
  rm -rf "$work/cache"
  : > "$work/openwiz.log"
  : > "$work/openwiz-env.log"
}

reset_logs
(cd "$work/home-cwd" && sh "$direct_loop" > "$work/out" 2> "$work/err")
cmp "$work/want" "$work/out"
[ "$(wc -l < "$work/openwiz.log" | tr -d ' ')" = 1 ]
[ "$(cat "$work/openwiz.log")" = "usage --record" ]
[ "$(cat "$work/openwiz-env.log")" = "GH=unset GITHUB=unset KEY=unset" ]
[ "$(wc -l < "$work/home-cwd/.openwiz/usage/history.v1.jsonl" | tr -d ' ')" = 2 ]
grep -q '"used_percent":20' "$work/home-cwd/.openwiz/usage/history.v1.jsonl"
grep -q '"used_percent":35' "$work/home-cwd/.openwiz/usage/history.v1.jsonl"
! grep -q 'SYNTHETIC_USAGE_STDOUT_MUST_NOT_LEAK' "$work/out" "$work/err"
echo 'ok   direct home tick calls openwiz usage --record once and preserves existing history'

reset_logs
sh "$direct_loop" --bundle synthetic-owner/synthetic-repo > "$work/bundle-loop.sh"
sh -n "$work/bundle-loop.sh"
[ ! -s "$work/openwiz.log" ]
(cd "$work/home-cwd" && sh "$work/bundle-loop.sh" > "$work/out" 2> "$work/err")
cmp "$work/want" "$work/out"
[ "$(wc -l < "$work/openwiz.log" | tr -d ' ')" = 1 ]
[ "$(cat "$work/openwiz.log")" = "usage --record" ]
echo 'ok   bundled home tick calls openwiz usage --record once and bundle generation calls it zero times'

cp "$work/home-cwd/.openwiz/usage/history.v1.jsonl" "$work/history.before"
for mode in refuse fail; do
  reset_logs
  (cd "$work/home-cwd" && FAKE_OPENWIZ_MODE="$mode" sh "$direct_loop" > "$work/out" 2> "$work/err")
  cmp "$work/want" "$work/out"
  [ "$(wc -l < "$work/openwiz.log" | tr -d ' ')" = 1 ]
  [ "$(cat "$work/openwiz.log")" = "usage --record" ]
  cmp "$work/history.before" "$work/home-cwd/.openwiz/usage/history.v1.jsonl"
  grep -qxF 'loop.sh: usage record failed; continuing tick' "$work/err"
  ! grep -q 'SENTINEL' "$work/out" "$work/err"
done
reset_logs
(cd "$work/home-cwd" && FAKE_OPENWIZ_MODE=ok sh "$direct_loop" > "$work/out" 2> "$work/err")
cmp "$work/want" "$work/out"
[ "$(wc -l < "$work/home-cwd/.openwiz/usage/history.v1.jsonl" | tr -d ' ')" = 4 ]
echo 'ok   refusal and read failure keep history unchanged, let tick continue, and retry succeeds'

reset_logs
rm -f "$work/hang.pid"
(cd "$work/home-cwd" && FAKE_OPENWIZ_MODE=hang LAUNCH_FLEET_USAGE_TIMEOUT=1 sh "$direct_loop" > "$work/out" 2> "$work/err")
cmp "$work/want" "$work/out"
[ -s "$work/hang.pid" ]
! kill -0 "$(cat "$work/hang.pid")" 2> /dev/null
grep -qxF 'loop.sh: usage record failed; continuing tick' "$work/err"
echo 'ok   hung openwiz usage --record times out, reaps child, and tick continues'

mkdir -m 700 "$work/token-private"
cp "$work/world-on.json" "$work/world.json"
reset_logs
(cd "$work/home-cwd" && \
  OPENWIZ_TOKEN_SERVICE="$FIX/token_service.py" OPENWIZ_TOKEN_SERVICE_ROUTE=local \
  OPENWIZ_AGENT_TOKEN_DIR="$work/token-private" FAKE_SERVICE_LOG="$work/service.log" \
  sh "$direct_loop" > "$work/out" 2> "$work/err")
cp "$work/world-off.json" "$work/world.json"
cmp "$work/want" "$work/out"
[ "$(wc -l < "$work/openwiz.log" | tr -d ' ')" = 1 ]
[ "$(cat "$work/openwiz.log")" = "usage --record" ]
[ "$(cat "$work/openwiz-env.log")" = "GH=unset GITHUB=unset KEY=unset" ]
echo 'ok   token-service re-entry calls openwiz usage --record once and never passes installation GH_TOKEN'

reset_logs
(cd "$work/home-cwd" && FLEET_SPEC=10 sh "$direct_loop" > "$work/out" 2> "$work/err")
cmp "$work/want" "$work/out"
[ ! -s "$work/openwiz.log" ]
echo 'ok   spec wake (FLEET_SPEC) does not invoke openwiz usage --record'

reset_logs
(cd "$work/plain-cwd" && sh "$direct_loop" > "$work/out" 2> "$work/err")
cmp "$work/want" "$work/out"
[ ! -s "$work/openwiz.log" ]
echo 'ok   non-home checkout without .openwiz/settings.json makes zero openwiz calls'

reset_logs
(cd "$work/home-cwd" && PATH="$work/bin-no-openwiz:/usr/bin:/bin" sh "$direct_loop" > "$work/out" 2> "$work/err")
cmp "$work/want" "$work/out"
[ ! -s "$work/openwiz.log" ]
echo 'ok   missing openwiz binary on PATH lets home tick continue cleanly'
