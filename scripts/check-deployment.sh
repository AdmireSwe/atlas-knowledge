#!/usr/bin/env bash
# Exercise clean installation and recovery in two isolated production Compose projects.
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")/.."
scratch=$(mktemp -d)
run_id=$(python3 -c 'from uuid import uuid4; print(uuid4().hex)')
source_project="atlas-install-$run_id"
restore_project="atlas-restore-$run_id"
export COMPOSE_PROJECT_NAME="$source_project" ATLAS_STATE_DIR="$scratch/source"
compose=(docker compose -f deployment/production.yaml)
if [[ -n ${ATLAS_BUILD_CA_FILE:-} ]]; then compose+=(-f deployment/build-ca.yaml); fi
cleanup() {
    COMPOSE_PROJECT_NAME="$source_project" ATLAS_STATE_DIR="$scratch/source" "${compose[@]}" down -v
    COMPOSE_PROJECT_NAME="$restore_project" ATLAS_STATE_DIR="$scratch/target" "${compose[@]}" down -v
    rm -rf -- "$scratch"
}
trap cleanup EXIT
python3 deployment/init.py "$scratch/source"
# Reuse the archived access policy only. The new database receives distinct passwords.
python3 deployment/init.py "$scratch/target"
python3 - "$scratch" <<'PYTHON'
import hashlib
import json
import secrets
import sys
from pathlib import Path

scratch = Path(sys.argv[1])
policy = scratch / "source/config/access.json"
data = json.loads(policy.read_bytes())
token = secrets.token_urlsafe(32)
(scratch / "reader.token").write_text(token)
data["credentials"].append({
    "principal": "recovery-reader",
    "role": "reader",
    "sha256": hashlib.sha256(token.encode()).hexdigest(),
    "grants": [{"workspace_id": "example", "collection_id": "manuals"}],
})
replacement = policy.with_suffix(".new")
replacement.write_text(json.dumps(data))
replacement.chmod(0o444)
replacement.replace(policy)
PYTHON
cp --remove-destination "$scratch/source/config/access.json" "$scratch/target/config/access.json"
cp "$scratch/source/bootstrap.token" "$scratch/target/bootstrap.token"
chmod 444 "$scratch/target/config/access.json"
"${compose[@]}" config --quiet
"${compose[@]}" build db api web
start() {
    # RootlessKit's zero-port allocator can collide with unrelated host listeners.
    ATLAS_WEB_PORT=$(python3 -c 'import socket
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    print(sock.getsockname()[1])')
    export ATLAS_WEB_PORT
    "${compose[@]}" up -d --no-build --wait --wait-timeout 180
    address=$("${compose[@]}" port web 8080)
    [[ "$address" == 127.0.0.1:* ]]
    url="http://$address"
}
probe() {
    python3 deployment/recovery_probe.py "$url" "$ATLAS_STATE_DIR" "$scratch/evidence" "$1"
}
console_probe() {
    python3 - "$url" "$ATLAS_STATE_DIR/bootstrap.token" "$scratch/reader.token" "$1" <<'PYTHON'
import json
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import ProxyHandler, Request, build_opener

origin, admin_file, reader_file, step = sys.argv[1:]
client = build_opener(ProxyHandler({}))
admin = Path(admin_file).read_text().strip()
reader = Path(reader_file).read_text().strip()

def request(route, token=None, update=None, expected=200):
    headers = {"Authorization": "Bearer " + token} if token else {}
    payload = None
    if update is not None:
        payload = json.dumps(update).encode()
        headers["Content-Type"] = "application/json"
    req = Request(origin + route, payload, headers, method="PUT" if payload else "GET")
    try:
        response = client.open(req, timeout=15)
    except HTTPError as error:
        response = error
    with response:
        assert response.status == expected, (route, response.status, expected)
        assert response.headers["Cache-Control"] == "no-store", route
        return json.load(response)

class Bundles(HTMLParser):
    def __init__(self):
        super().__init__()
        self.assets = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "script" and values.get("type") == "module":
            self.assets["script"] = values["src"]
        if tag == "link" and values.get("rel") == "stylesheet":
            self.assets["style"] = values["href"]

with client.open(origin + "/", timeout=15) as page:
    html = page.read().decode()
    assert "ATLAS Knowledge" in html and "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    bundles = Bundles()
    bundles.feed(html)
    assert set(bundles.assets) == {"script", "style"}
for kind, path in bundles.assets.items():
    assert path.startswith("/assets/")
    with client.open(urljoin(origin, path), timeout=15) as asset:
        mime = asset.headers.get_content_type()
        assert mime in ({"text/javascript", "application/javascript"} if kind == "script" else {"text/css"})
        assert asset.read(100).strip(), (kind, path)

settings = "/api/v1/workspaces/example/settings"
metrics = "/api/v1/admin/metrics"
if step == "seed":
    for route, name in (("/api/v1/workspaces/example", "Recovery library"),
                        ("/api/v1/workspaces/example/collections/manuals", "Field manuals")):
        assert request(route, admin, {"name": name})["name"] == name
    initial = request(settings, admin)
    assert initial["revision"] == 0
    request(settings, admin, {"expected_revision": 0, "defaults": {**initial["defaults"], "limit": 17}})
view = request("/api/v1/session", reader)
workspace, = view["workspaces"]
assert view["role"] == "reader" and not workspace["can_write"] and not workspace["can_admin"]
assert workspace["name"] == "Recovery library" and workspace["collections"] == [{"id": "manuals", "name": "Field manuals"}]
saved = request(settings, reader)
assert saved["revision"] == 1 and saved["defaults"]["limit"] == 17
update = {"expected_revision": 1, "defaults": {**saved["defaults"], "limit": 19}}
request(settings, reader, update, expected=403)
request(metrics, expected=401)
request(metrics, reader, expected=403)
assert request(metrics, admin)["active_requests"] >= 1
if step == "restored":
    changed = request(settings, admin, update)
    assert changed["revision"] == 2 and changed["defaults"]["limit"] == 19
print(f"{step}: verified deployed web assets, workspace configuration and protected metrics.")
PYTHON
}
verify_roles() {
    "${compose[@]}" exec -T db psql -X -U postgres -d atlas -v ON_ERROR_STOP=1 <<'SQL'
SELECT current_setting('server_version') AS postgresql, extversion AS pgvector
FROM pg_extension WHERE extname='vector';
DO $$
DECLARE
    relation text;
BEGIN
    IF has_table_privilege('atlas_api','atlas_schema_migration','INSERT')
       OR has_table_privilege('atlas_api','atlas_evaluation_run','INSERT')
       OR NOT has_table_privilege('atlas_evaluator','atlas_evaluation_run','INSERT')
       OR has_table_privilege('atlas_evaluator','atlas_evaluation_run','UPDATE') THEN
        RAISE EXCEPTION 'Unexpected database role permissions';
    END IF;
    FOREACH relation IN ARRAY ARRAY['atlas_workspace_label','atlas_collection_label','atlas_workspace_defaults'] LOOP
        IF has_table_privilege('atlas_evaluator', relation, 'INSERT,DELETE')
           OR has_any_column_privilege('atlas_evaluator', relation, 'UPDATE')
           OR has_table_privilege('atlas_api', relation, 'DELETE') THEN
            RAISE EXCEPTION 'Unexpected management permissions on %', relation;
        END IF;
    END LOOP;
END $$;
BEGIN;
SET LOCAL ROLE atlas_evaluator;
SELECT 1 FROM atlas_document FOR SHARE;
ROLLBACK;
SQL
}
start
probe seed
console_probe seed
verify_roles
"${compose[@]}" down
start
probe restarted
console_probe restarted
deployment/backup.sh "$scratch/backup.dump"
probe after_backup
# Nonempty targets must never be overwritten, even with API and web stopped.
"${compose[@]}" stop web api
if deployment/restore.sh "$scratch/backup.dump"; then
    echo "Restore unexpectedly accepted a populated destination." >&2; exit 1
fi
export COMPOSE_PROJECT_NAME="$restore_project" ATLAS_STATE_DIR="$scratch/target"
# Keep the custom-format TOC but remove data at the end of the stream. Any partial
# schema or rows would prevent the subsequent restore into this same destination.
python3 -c 'from pathlib import Path
import sys
archive = Path(sys.argv[1]).read_bytes()
Path(sys.argv[2]).write_bytes(archive[:-128])' "$scratch/backup.dump" "$scratch/damaged.dump"
if deployment/restore.sh "$scratch/damaged.dump"; then
    echo "Restore unexpectedly accepted a damaged archive." >&2; exit 1
fi
deployment/restore.sh "$scratch/backup.dump"
start
probe restored
console_probe restored
verify_roles
echo "Verified clean install, independent database credentials, migrations, restart and restore."
