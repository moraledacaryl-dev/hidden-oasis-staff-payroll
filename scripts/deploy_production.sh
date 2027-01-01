#!/usr/bin/env bash
set -euo pipefail

APP_ROOT="${APP_ROOT:-/root/repos/hidden-oasis-staff-payroll}"
APP_ENV="${APP_ENV:-/etc/hiddenoasis/staff-payroll.env}"
API_SERVICE="${API_SERVICE:-staff-payroll-api.service}"
WEB_SERVICE="${WEB_SERVICE:-staff-payroll-web.service}"
WORKER_SERVICE="${WORKER_SERVICE:-hiddenoasis-staff-integration-worker.service}"
API_HEALTH_URL="${API_HEALTH_URL:-http://127.0.0.1:8001/health}"
WEB_HEALTH_URL="${WEB_HEALTH_URL:-http://127.0.0.1:3001/login}"
RUNTIME_BASE="${RUNTIME_BASE:-/opt/hiddenoasis/staff-payroll}"
RELEASES_DIR="$RUNTIME_BASE/releases"
CURRENT_LINK="$RUNTIME_BASE/current"
SERVICE_USER="${SERVICE_USER:-staff-payroll}"
SERVICE_GROUP="${SERVICE_GROUP:-staff-payroll}"
DEPLOY_STATE_FILE="${DEPLOY_STATE_FILE:-/var/lib/hiddenoasis/staff-payroll/deployed-sha}"
SOURCE_VENV="${SOURCE_VENV:-$APP_ROOT/.venv-api}"
SOURCE_PYTHON="$SOURCE_VENV/bin/python"
SOURCE_PIP="$SOURCE_VENV/bin/pip"
NPM_AUDIT_ATTEMPTS="${NPM_AUDIT_ATTEMPTS:-3}"
NPM_AUDIT_RETRY_DELAY_SECONDS="${NPM_AUDIT_RETRY_DELAY_SECONDS:-3}"

cd "$APP_ROOT"
CURRENT_COMMIT="$(git --no-replace-objects rev-parse HEAD)"
RELEASE_DIR="$RELEASES_DIR/$CURRENT_COMMIT"

fail() {
  echo "Fatal: $*" >&2
  exit 1
}

run_npm_audit_with_retry() {
  local attempt=1
  while (( attempt <= NPM_AUDIT_ATTEMPTS )); do
    echo "Running npm audit (attempt $attempt/$NPM_AUDIT_ATTEMPTS): npm audit $*"
    if npm audit "$@"; then
      return 0
    fi
    if (( attempt == NPM_AUDIT_ATTEMPTS )); then
      echo "npm audit failed after $NPM_AUDIT_ATTEMPTS attempts; refusing deployment." >&2
      return 1
    fi
    echo "npm audit attempt $attempt failed; retrying in ${NPM_AUDIT_RETRY_DELAY_SECONDS}s..." >&2
    sleep "$NPM_AUDIT_RETRY_DELAY_SECONDS"
    attempt=$((attempt + 1))
  done
  return 1
}

listener_pid() {
  local port="$1"
  ss -ltnp "sport = :$port" 2>/dev/null \
    | sed -n 's/.*pid=\([0-9][0-9]*\).*/\1/p' \
    | head -n 1
}

verify_listener_owner() {
  local service="$1" port="$2" main_pid listen_pid
  main_pid="$(systemctl show "$service" -p MainPID --value)"
  listen_pid="$(listener_pid "$port")"
  [[ -n "$main_pid" && "$main_pid" != "0" ]] \
    || fail "$service has no live MainPID"
  [[ -n "$listen_pid" ]] \
    || fail "nothing is listening on 127.0.0.1:$port"
  [[ "$main_pid" == "$listen_pid" ]] \
    || fail "$service MainPID $main_pid does not own port $port (listener PID $listen_pid)"
  echo "OK listener ownership: $service PID $main_pid -> 127.0.0.1:$port"
}

# Only the protected caller supplies independent reviewed pins, never APP_ENV.
readonly CURRENT_COMMIT RELEASE_DIR RUNTIME_BASE APP_ROOT APP_ENV SOURCE_VENV SOURCE_PYTHON SOURCE_PIP
readonly STAFF_APPROVED_COMMIT="${STAFF_APPROVED_COMMIT:?approved Staff commit required}"
readonly STAFF_APPROVED_TREE="${STAFF_APPROVED_TREE:?approved Staff tree required}"
[[ "$CURRENT_COMMIT" == "$STAFF_APPROVED_COMMIT" &&
   "$(git --no-replace-objects rev-parse HEAD^{tree})" == "$STAFF_APPROVED_TREE" ]] \
  || fail "checkout differs from approved release"
[[ ! -e "$RELEASE_DIR" && ! -L "$RELEASE_DIR" ]] || fail "release path already exists"

echo "Deploying Hidden Oasis Staff Payroll"
echo "Source checkout: $APP_ROOT"
echo "Runtime base: $RUNTIME_BASE"
echo "Current commit: $CURRENT_COMMIT"

[[ "$(id -u)" == "0" ]] || fail "deployment must run as root"
id "$SERVICE_USER" >/dev/null 2>&1 \
  || fail "service user $SERVICE_USER does not exist; run scripts/prepare_nonroot_runtime.sh first"
getent group "$SERVICE_GROUP" >/dev/null 2>&1 \
  || fail "service group $SERVICE_GROUP does not exist"
[[ -z "$(git status --porcelain)" ]] \
  || fail "working tree is dirty; refusing production deployment"
[[ -f "$APP_ENV" ]] || fail "env file not found at $APP_ENV"
[[ -x "$APP_ROOT/scripts/activate_staged_release.sh" || -f "$APP_ROOT/scripts/activate_staged_release.sh" ]] \
  || fail "safe staged activator is missing"
[[ -f "$APP_ROOT/deployment/$WEB_SERVICE" ]] \
  || fail "canonical web unit missing from deployment/$WEB_SERVICE"

load_production_environment() {
  set -a
  source "$APP_ENV"
  set +a
  export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
  [[ "${STAFF_PAYROLL_ENV:-}" == production ]] || fail "production environment required"
  [[ "${STAFF_PAYROLL_DB_PATH:-}" == /var/lib/hiddenoasis/staff-payroll/* ]] \
    || fail "STAFF_PAYROLL_DB_PATH must use the canonical external state path"
  [[ "${STAFF_UPLOAD_DIR:-}" == /var/lib/hiddenoasis/staff-payroll/* ]] \
    || fail "STAFF_UPLOAD_DIR must use the canonical external state path"
  [[ "${STAFF_PAYROLL_BACKUP_DIR:-}" == /var/backups/hidden-oasis-staff-payroll/runtime* ]] \
    || fail "STAFF_PAYROLL_BACKUP_DIR must use the canonical backup path"
}

# Use real environment only inside the narrow backup, preflight and activation
# subshells. Never inherit production secrets/financial paths into unit tests,
# dependency installs, npm lifecycle scripts or builds.
echo "Checking free disk space before deployment writes..."
(load_production_environment; APP_ROOT="$APP_ROOT" RUNTIME_BASE="$RUNTIME_BASE" python3 "$APP_ROOT/scripts/check_predeploy_disk_space.py")

if [[ ! -x "$SOURCE_PYTHON" ]]; then
  echo "Creating source validation virtual environment..."
  python3 -m venv "$SOURCE_VENV"
fi

echo "Installing source API dependencies (including test-only validation dependencies)..."
"$SOURCE_PYTHON" -m pip install --upgrade pip
"$SOURCE_PIP" install -r requirements-test.txt
"$SOURCE_PIP" check

echo "Creating pre-deploy database backup..."
(
  load_production_environment
  [[ -n "${STAFF_PAYROLL_BACKUP_KEY//[[:space:]]/}" ]] || fail "encrypted backups required"
  "$SOURCE_PYTHON" scripts/backup_database.py --deploy-verified
  "$SOURCE_PYTHON" scripts/backup_package.py --deploy-verified | python3 -I -c '
import json, sys
result = json.load(sys.stdin)
if not result["encrypted"] or not result["bytes"] or result["missing_attachment_paths"] or not result.get("verified"):
    sys.exit("Encrypted database and upload package incomplete")
'
)

echo "Running source validation..."
"$SOURCE_PYTHON" -m compileall -q api core scripts tests
VALIDATION_ROOT="$(mktemp -d "$APP_ROOT/.validation.XXXXXXXX")"
chmod 0700 "$VALIDATION_ROOT"
mkdir -m 0700 "$VALIDATION_ROOT/tmp" "$VALIDATION_ROOT/uploads" "$VALIDATION_ROOT/backups"
# Pass only fictional paths and an allowlisted environment. The approval pins
# and real backup key, DB, URLs, tokens, and uploads are absent from the tests.
env -i PATH="$PATH" HOME="$VALIDATION_ROOT" TMPDIR="$VALIDATION_ROOT/tmp" \
  APP_ROOT="$APP_ROOT" STAFF_PAYROLL_ENV=test \
  STAFF_PAYROLL_DB_PATH="$VALIDATION_ROOT/fixture.sqlite" \
  STAFF_UPLOAD_DIR="$VALIDATION_ROOT/uploads" STAFF_PAYROLL_BACKUP_DIR="$VALIDATION_ROOT/backups" \
  PYTHONDONTWRITEBYTECODE=1 \
  "$SOURCE_PYTHON" -W error::UserWarning -m unittest discover -v
# Only remove the generated fictional validation directory, never release or backup paths.
[[ "$VALIDATION_ROOT" == "$APP_ROOT"/.validation.* && ! -L "$VALIDATION_ROOT" ]] || fail "unsafe validation directory"
rm -rf -- "$VALIDATION_ROOT"
(load_production_environment; "$SOURCE_PYTHON" scripts/production_preflight.py --rehearse-pending-v8)
if "$SOURCE_PYTHON" -m pip_audit --version >/dev/null 2>&1; then
  "$SOURCE_PYTHON" -m pip_audit
fi

cd apps/web
npm ci
# Only production dependencies are a deployment security gate. The full audit
# remains visible for remediation tracking, but dev-only tooling advisories
# (currently braces via ESLint -> fast-glob -> micromatch) cannot prevent a
# release when the deployed dependency graph passes the high-severity gate.
# See docs/DEPLOYMENT_NPM_AUDIT_POLICY.md for the risk and review criteria.
run_npm_audit_with_retry --omit=dev --audit-level=high
echo "Running informational full npm audit (including dev tooling)..."
if ! npm audit --audit-level=high; then
  echo "WARNING: full npm audit reported development-tooling advisories; production dependency audit passed." >&2
fi
npm run lint
npm run typecheck
rm -rf .next
npm run build
test -f .next/standalone/server.js
mkdir -p .next/standalone/.next
rm -rf .next/standalone/.next/static .next/standalone/public
cp -a .next/static .next/standalone/.next/static
if [[ -d public ]]; then
  cp -a public .next/standalone/public
fi
cd "$APP_ROOT"

# Build solely from committed inputs. The helper never activates or replaces a stage.
build_tracked_release() (
  umask 027
  echo "Staging immutable runtime release: $RELEASE_DIR"
  python3 -I scripts/stage_tracked_release.py prepare "$RUNTIME_BASE" "$CURRENT_COMMIT" "$STAFF_APPROVED_TREE"
  mkdir -p "$RELEASE_DIR/data"

  python3 -m venv --copies "$RELEASE_DIR/.venv-api"
  # venv copies script template modes independently of umask. Lock down the
  # fresh environment before executing pip. Still verify every built entry.
  chmod -R go-w "$RELEASE_DIR/.venv-api/bin"
  "$RELEASE_DIR/.venv-api/bin/python" -m pip install --upgrade pip
  "$RELEASE_DIR/.venv-api/bin/pip" install -r "$RELEASE_DIR/requirements-api.txt"
  "$RELEASE_DIR/.venv-api/bin/pip" check

  cd "$RELEASE_DIR/apps/web"
  npm ci
  npm run build
  test -f .next/standalone/server.js
  mkdir -p .next/standalone/.next .next/cache
  rm -rf .next/standalone/.next/static .next/standalone/public
  cp -a .next/static .next/standalone/.next/static
  if [[ -d public ]]; then
    cp -a public .next/standalone/public
  fi
  cd "$APP_ROOT"

  python3 -I scripts/stage_tracked_release.py verify "$RUNTIME_BASE" "$CURRENT_COMMIT" "$STAFF_APPROVED_TREE"
)
build_tracked_release

chown -R root:"$SERVICE_GROUP" "$RELEASE_DIR"
chmod -R o-rwx "$RELEASE_DIR"
chmod 0750 "$RELEASE_DIR/data"
chown -R "$SERVICE_USER":"$SERVICE_GROUP" "$RELEASE_DIR/apps/web/.next/cache"
chmod 0700 "$RELEASE_DIR/apps/web/.next/cache"

[[ -f "$RELEASE_DIR/apps/web/.next/standalone/server.js" ]] \
  || fail "staged standalone Next server is missing"

for directory in "$RELEASE_DIR" "$RELEASE_DIR/api" "$RELEASE_DIR/core" \
    "$RELEASE_DIR/apps/web/.next/standalone" "$RELEASE_DIR/apps/web/.next/standalone/.next/static" \
    "$RELEASE_DIR/apps/web/.next/cache"; do
  sudo -n -u "$SERVICE_USER" test -x "$directory" || fail "staged runtime service traversal denied"
done
for file in "$RELEASE_DIR/api/staff_published_portal.py" "$RELEASE_DIR/apps/web/.next/standalone/server.js"; do
  sudo -n -u "$SERVICE_USER" test -r "$file" || fail "staged runtime service read denied"
done
sudo -n -u "$SERVICE_USER" test -x "$RELEASE_DIR/.venv-api/bin/python" || fail "staged Python execute denied"
[[ "$(git rev-parse HEAD)" == "$STAFF_APPROVED_COMMIT" ]] || fail "checkout changed before activation"

# The staged activator is the single authority for production cutover. It owns
# runtime quiescence, web restart fencing, current-symlink mutation, systemd
# unit installation, listener ownership checks, rollback, and deployed-sha.
echo "Activating staged release through canonical safe activator..."
(load_production_environment; bash "$APP_ROOT/scripts/activate_staged_release.sh")

echo "Running post-activation acceptance checks..."
[[ "$(readlink -f "$CURRENT_LINK")" == "$RELEASE_DIR" ]] \
  || fail "current release does not match $CURRENT_COMMIT"
[[ -f "$DEPLOY_STATE_FILE" ]] \
  || fail "deployment state marker is missing"
[[ "$(cat "$DEPLOY_STATE_FILE")" == "$CURRENT_COMMIT" ]] \
  || fail "deployment state marker does not match $CURRENT_COMMIT"

systemctl is-active --quiet "$API_SERVICE" || fail "$API_SERVICE is not active"
systemctl is-active --quiet "$WEB_SERVICE" || fail "$WEB_SERVICE is not active"
systemctl is-active --quiet "$WORKER_SERVICE" || fail "$WORKER_SERVICE is not active"

verify_listener_owner "$API_SERVICE" 8001
verify_listener_owner "$WEB_SERVICE" 3001

[[ "$(systemctl show "$API_SERVICE" -p User --value)" == "$SERVICE_USER" ]] \
  || fail "$API_SERVICE is not running as $SERVICE_USER"
[[ "$(systemctl show "$WEB_SERVICE" -p User --value)" == "$SERVICE_USER" ]] \
  || fail "$WEB_SERVICE is not running as $SERVICE_USER"
[[ "$(systemctl show "$WORKER_SERVICE" -p User --value)" == "$SERVICE_USER" ]] \
  || fail "$WORKER_SERVICE is not running as $SERVICE_USER"
[[ "$(systemctl show "$WEB_SERVICE" -p ExecStart --value)" == *".next/standalone/server.js"* ]] \
  || fail "$WEB_SERVICE is not using the standalone server"

curl -fsS "$API_HEALTH_URL" >/dev/null
curl -fsS "$WEB_HEALTH_URL" >/dev/null

if journalctl -u "$WORKER_SERVICE" --since '-2 minutes' -p warning --no-pager \
  | grep -qv '^-- No entries --$'; then
  journalctl -u "$WORKER_SERVICE" --since '-2 minutes' -p warning --no-pager >&2
  fail "recent worker warning-level journal entries detected"
fi

echo "Deployment completed successfully through canonical staged activator."
