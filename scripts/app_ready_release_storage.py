"""Content-addressed App-Ready assets, outside Git object history.

The legacy top-level manifest and its existing ZIPs stay frozen after cutover.
Updated clients use releaseManifest; old clients retain their last valid data.
Preview manifests are accepted only while their legacy generation still matches.
"""
from __future__ import annotations

import argparse
import base64
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parent))
from github_storage_api import GithubStorageApi

MANIFEST = Path("data/statmaker/app_ready/update_manifest.json")
IDS = {"app_ready_stats_bundle", "app_ready_betting_bundle"}
BUNDLE = re.compile(r"app_ready_(?:stats|betting)_bundle-([a-f0-9]{64})\.zip\Z")
CDN_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com", "github-releases.githubusercontent.com"}


def load_policy(root):
    value = json.loads((Path(root) / "config/app_ready_storage_policy.json").read_text())
    if value.get("schemaVersion") != 1 or value.get("mode") not in {"legacy", "releases"}:
        raise ValueError("Invalid storage policy")
    if value.get("repository") != "Velliouras/StatMaker-Data":
        raise ValueError("Unapproved storage repository")
    return value


def effective_manifest(document, preview=False):
    state = document.get("releaseStorage") or {}
    candidate = document.get("releaseManifest")
    if state.get("mode") == "active":
        if not isinstance(candidate, dict):
            raise ValueError("Active release manifest is missing")
        return candidate
    if preview and state.get("mode") == "preview" and isinstance(candidate, dict):
        if candidate.get("sourceLegacyContentVersion") == document.get("contentVersion"):
            return candidate
    return document


def validate_manifest(document, policy):
    if document.get("schemaVersion") != 1 or document.get("profile") != "app_ready":
        raise ValueError("Wrong App-Ready manifest contract")
    artifacts = document.get("artifacts")
    if not isinstance(artifacts, list) or len(artifacts) != 2 or {a.get("id") for a in artifacts} != IDS:
        raise ValueError("Exactly two App-Ready bundles are required")
    for item in artifacts:
        name = Path(str(item.get("path") or "")).name
        match = BUNDLE.fullmatch(name)
        if not match or str(item["path"]) != "data/statmaker/app_ready/" + name or match[1] != item.get("sha256"):
            raise ValueError("Unsafe or non-content-addressed bundle path")
        if not isinstance(item.get("bytes"), int) or not 0 < item["bytes"] <= policy["maxBundleBytes"]:
            raise ValueError("Invalid bundle size")
        if not trusted_asset_url(item.get("url", ""), policy):
            raise ValueError("Untrusted App-Ready asset URL")
    return document


def trusted_asset_url(url, policy, redirect=False):
    try:
        p = urlparse(url)
        port = p.port
    except (ValueError, TypeError):
        return False
    if p.scheme != "https" or p.username or p.password or p.fragment or port not in {None, 443}:
        return False
    if redirect and p.hostname in CDN_HOSTS:
        return True
    if p.query or "%" in p.path or "/../" in p.path:
        return False
    raw = "https://raw.githubusercontent.com/" + policy["repository"] + "/main/data/statmaker/app_ready/"
    if url == raw + p.path.rsplit("/", 1)[-1] and BUNDLE.fullmatch(p.path.rsplit("/", 1)[-1]):
        return True
    for tag in {policy["releaseTag"], policy["previewReleaseTag"]}:
        prefix = "/" + policy["repository"] + "/releases/download/" + tag + "/"
        if p.hostname == "github.com" and p.path.startswith(prefix) and BUNDLE.fullmatch(p.path[len(prefix):]):
            return True
    return False


class AssetRedirects(HTTPRedirectHandler):
    def __init__(self, policy):
        self.policy = policy
    def redirect_request(self, request, fp, code, message, headers, new_url):
        if not trusted_asset_url(new_url, self.policy, redirect=True):
            raise ValueError("Untrusted release asset redirect")
        redirected = super().redirect_request(request, fp, code, message, headers, new_url)
        if redirected is not None:
            redirected.remove_header("Authorization")
        return redirected


def digest_file(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_file(path, item):
    return Path(path).is_file() and Path(path).stat().st_size == item["bytes"] and digest_file(path) == item["sha256"]


def download_verified(url, target, item, policy, token=None):
    api_asset = re.fullmatch(r"https://api\.github\.com/repos/" + re.escape(policy["repository"]) + r"/releases/assets/[0-9]+", url)
    if not trusted_asset_url(url, policy) and not (token and api_asset):
        raise ValueError("Untrusted bundle source")
    headers = {"User-Agent": "StatMaker-Storage", "Accept": "application/octet-stream"}
    if token:
        if not api_asset:
            raise ValueError("Credentials may only be sent to the approved GitHub asset API")
        headers["Authorization"] = "Bearer " + token
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".download")
    try:
        with build_opener(AssetRedirects(policy)).open(Request(url, headers=headers), timeout=60) as response, temporary.open("wb") as output:
            size = 0
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > item["bytes"]:
                    raise ValueError("Release download exceeds declared size")
                output.write(chunk)
        if not verify_file(temporary, item):
            raise ValueError("Release download size or SHA-256 mismatch")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def release_for_tag(api, policy, tag, create_draft=False, notes=""):
    path = f"/repos/{policy['repository']}/releases"
    release_name = 'StatMaker data assets - UAT' if tag == policy['previewReleaseTag'] else 'StatMaker data assets'
    try:
        result = api.json("GET", path + "/tags/" + quote(tag, safe=""))
    except HTTPError as error:
        if error.code != 404:
            raise
        result = next((r for r in api.pages(path) if r["tag_name"] == tag), None)
        if result is None:
            # Recover only our uniquely identified UAT draft when an edit
            # exposes an untagged-* placeholder until publication.
            drafts = [r for r in api.pages(path)
                      if r.get('draft') and r.get('name') == release_name
                      and 'Internal storage validation record.' in (r.get('body') or '')]
            if len(drafts) > 1:
                raise ValueError('Ambiguous UAT storage drafts; refusing another release')
            result = drafts[0] if drafts else None
        if result is None:
            if not create_draft:
                raise error
            result = api.json("POST", path, {"tag_name": tag, "target_commitish": "main", "name": release_name,
                              "body": notes, "draft": True, "prerelease": True, "make_latest": "false"})
    if result.get("immutable"):
        raise ValueError("Rolling data release must allow verified asset retention")
    return result


def ensure_asset(api, release, policy, item, source):
    name = Path(item["path"]).name
    assets = api.pages(f"/repos/{policy['repository']}/releases/{release['id']}/assets")
    existing = next((a for a in assets if a["name"] == name), None)
    if existing is not None:
        if existing.get("state") != "uploaded" or existing.get("size") != item["bytes"]:
            raise ValueError("Existing content-addressed asset conflicts with the expected bundle")
        if existing.get("digest") != "sha256:" + item["sha256"]:
            with tempfile.TemporaryDirectory() as temporary:
                download_verified(existing["url"], Path(temporary) / name, item, policy, api.token)
        return existing
    if not verify_file(source, item):
        raise ValueError("Local bundle differs from its manifest")
    upload = urlparse(release["upload_url"].split("{", 1)[0] + "?" + urlencode({"name": name}))
    expected_upload = f"/repos/{policy['repository']}/releases/{release['id']}/assets"
    if upload.hostname != "uploads.github.com" or upload.scheme != "https" or upload.username or upload.path != expected_upload or upload.port not in {None, 443}:
        raise ValueError("Untrusted release upload URL")
    connection = http.client.HTTPSConnection(upload.hostname, timeout=120)
    try:
        connection.putrequest("POST", upload.path + "?" + upload.query)
        for key, value in {"Authorization": "Bearer " + api.token, "Accept": "application/vnd.github+json", "User-Agent": "StatMaker-Storage",
                           "Content-Type": "application/zip", "Content-Length": str(item["bytes"])}.items():
            connection.putheader(key, value)
        connection.endheaders()
        with Path(source).open("rb") as body:
            for block in iter(lambda: body.read(1024 * 1024), b""):
                connection.send(block)
        response = connection.getresponse()
        payload = response.read()
        if response.status != 201:
            raise RuntimeError(f"GitHub asset upload HTTP {response.status}")
        asset = json.loads(payload)
    finally:
        connection.close()
    if asset.get("size") != item["bytes"] or asset.get("digest") not in {None, "sha256:" + item["sha256"]}:
        raise ValueError("Uploaded asset integrity metadata mismatch")
    if asset.get("digest") is None:
        with tempfile.TemporaryDirectory() as temporary:
            download_verified(asset["url"], Path(temporary) / name, item, policy, api.token)
    return asset


def to_release_manifest(api, release, policy, document, root):
    result = copy.deepcopy(validate_manifest(document, policy))
    for item in result["artifacts"]:
        local = Path(root) / item["path"]
        if not verify_file(local, item):
            download_verified(item["url"], local, item, policy)
        asset = ensure_asset(api, release, policy, item, local)
        # Draft assets receive temporary /untagged-* browser URLs. Keep the
        # final approved tag URL in the candidate, and verify drafts via the
        # authenticated asset API until the notes are reviewed and published.
        item["url"] = (f"https://github.com/{policy['repository']}/releases/download/{release['tag_name']}/" + Path(item['path']).name
                       if release.get('draft') else asset['browser_download_url'])
        if not trusted_asset_url(item["url"], policy):
            raise ValueError("GitHub returned an unexpected release URL")
    result["storageTransport"] = "github-releases-v1"
    return result


def context_path(root):
    key = hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:16]
    return Path(os.getenv("RUNNER_TEMP", tempfile.gettempdir())) / ("statmaker-release-storage-" + key + ".json")


def read_effective_manifest(root, hydrate_ids=()):
    """Read current metadata without flattening or modifying its Git manifest."""
    root = Path(root).resolve()
    document = json.loads((root / MANIFEST).read_text())
    result = copy.deepcopy(effective_manifest(document))
    if (document.get('releaseStorage') or {}).get('mode') == 'active':
        policy = load_policy(root)
        validate_manifest(result, policy)
        for item in result['artifacts']:
            if item['id'] in hydrate_ids and not verify_file(root / item['path'], item):
                download_verified(item['url'], root / item['path'], item, policy)
    return result


def activate_production(root, api, expected_version):
    """Publish verified assets, then atomically switch policy and manifest."""
    root = Path(root).resolve()
    policy = load_policy(root)
    base = f"/repos/{policy['repository']}"
    def content(path, ref='main'):
        row = api.json('GET', base + '/contents/' + str(path) + '?ref=' + ref)
        return json.loads(base64.b64decode(row['content']))
    original = content(MANIFEST)
    if (original.get('releaseStorage') or {}).get('mode') == 'active':
        current_policy = content('config/app_ready_storage_policy.json')
        if current_policy['mode'] != 'releases':
            raise ValueError('Production manifest and storage policy disagree')
        for item in validate_manifest(effective_manifest(original), policy)['artifacts']:
            with tempfile.TemporaryDirectory() as temp:
                download_verified(item['url'], Path(temp) / Path(item['path']).name, item, policy)
        print(json.dumps({'status':'already-active','contentVersion':effective_manifest(original)['contentVersion']}))
        return
    if not expected_version or original['contentVersion'] != expected_version:
        raise ValueError('Production generation changed before cutover; review the current generation')
    legacy = {k:v for k,v in original.items() if k not in {'releaseManifest','releasePreviousManifest','releaseStorage'}}
    validate_manifest(legacy, policy)
    notes = (root / 'docs/storage-production-validation.md').read_text()
    release = release_for_tag(api, policy, policy['releaseTag'], create_draft=True, notes=notes)
    fields = {'tag_name':policy['releaseTag'],'target_commitish':'main','name':'StatMaker data assets',
              'body':notes,'draft':bool(release.get('draft')),'prerelease':True,'make_latest':'false'}
    if any(release.get(k) != fields[k] for k in ['tag_name','body','name','prerelease']):
        release = api.json('PATCH',base + '/releases/' + str(release['id']),fields)
    candidate = to_release_manifest(api, release, policy, legacy, root)
    for item in candidate['artifacts']:
        asset = next(a for a in api.pages(base + '/releases/' + str(release['id']) + '/assets') if a['name']==Path(item['path']).name)
        with tempfile.TemporaryDirectory() as temp:
            download_verified(asset['url'],Path(temp)/asset['name'],item,policy,api.token)
    if release.get('draft'):
        release = api.json('PATCH',base + '/releases/' + str(release['id']),{**fields,'draft':False})
    if release.get('immutable'):
        raise ValueError('Production storage release must support bounded asset retention')
    for item in candidate['artifacts']:
        with tempfile.TemporaryDirectory() as temp:
            download_verified(item['url'],Path(temp)/Path(item['path']).name,item,policy)
    for attempt in range(4):
        head = api.json('GET',base + '/git/ref/heads/main')['object']['sha']
        commit = api.json('GET',base + '/git/commits/' + head)
        outer = content(MANIFEST,head)
        current_policy = content('config/app_ready_storage_policy.json',head)
        if (outer.get('releaseStorage') or {}).get('mode') == 'active':
            if current_policy['mode'] != 'releases':
                raise ValueError('Concurrent cutover left inconsistent policy')
            return
        if outer['contentVersion'] != expected_version:
            raise ValueError('Newer production generation exists; refusing stale cutover')
        if current_policy['mode'] != 'legacy':
            raise ValueError('Unexpected production storage policy during cutover')
        files = api.json('GET',base + '/contents/' + str(MANIFEST.parent) + '?ref=' + head)
        pinned = [r['path'] for r in files if r.get('type')=='file' and BUNDLE.fullmatch(r['name'])]
        if not {a['path'] for a in legacy['artifacts']}.issubset(pinned):
            raise ValueError('Frozen legacy bundles must remain available')
        outer['releasePreviousManifest'] = legacy
        outer['releaseManifest'] = candidate
        outer['releaseStorage'] = {'schemaVersion':1,'mode':'active','tag':policy['releaseTag'],'legacyPaths':pinned}
        current_policy['mode'] = 'releases'
        entries = [{'path':str(path),'mode':'100644','type':'blob','content':json.dumps(value,ensure_ascii=False,indent=2)+'\n'}
                   for path,value in [(MANIFEST,outer),('config/app_ready_storage_policy.json',current_policy)]]
        tree = api.json('POST',base + '/git/trees',{'base_tree':commit['tree']['sha'],'tree':entries})
        new = api.json('POST',base + '/git/commits',{'message':'Activate verified App-Ready Release storage [skip ci]',
                       'tree':tree['sha'],'parents':[head]})
        try:
            api.json('PATCH',base + '/git/refs/heads/main',{'sha':new['sha'],'force':False})
            print(json.dumps({'status':'active','commit':new['sha'],'releaseUrl':release['html_url'],
                              'anonymousDownloadVerified':True,'legacyBundlesPreserved':len(pinned),
                              'contentVersion':candidate['contentVersion']}))
            return
        except HTTPError as error:
            if error.code not in {409,422} or attempt == 3:
                raise
    raise RuntimeError('Cutover could not publish after bounded concurrent-update retries')


def semantic_manifest(document):
    value = copy.deepcopy(document)
    for key in ["contentVersion", "generatedAt", "sourceLegacyContentVersion", "storageTransport", "releaseStorage", "releaseManifest", "releasePreviousManifest"]:
        value.pop(key, None)
    value["artifacts"] = sorted(({k: a[k] for k in ["id", "sha256", "bytes"]} for a in value["artifacts"]), key=lambda a: a["id"])
    metadata = value.get("metadata", {})
    for key in list(metadata):
        if "generatedat" in key.lower() or "checkedat" in key.lower():
            metadata.pop(key)
    for key in ["mainManifestRaw", "uefaManifestRaw"]:
        if metadata.get(key):
            source = json.loads(metadata[key])
            source.pop("generatedAt", None)
            source.pop("generatedAtUTC", None)
            for artifact in source.get("artifacts", []):
                artifact.pop("generatedAt", None)
            metadata[key] = source
    return value


def prepare_workspace(root, fresh=False):
    root = Path(root).resolve()
    policy = load_policy(root)
    if policy["mode"] != "releases":
        return False
    original_raw = (root / MANIFEST).read_text()
    document = json.loads(original_raw)
    path = context_path(root)
    if not fresh and path.exists() and "releaseStorage" not in document:
        state = json.loads(path.read_text())
        if not state.get("finalized"):
            return True
    state = {"original": document, "originalRaw": original_raw, "before": copy.deepcopy(effective_manifest(document)), "finalized": False}
    state["before"].pop("releaseManifest", None)
    state["before"].pop("releasePreviousManifest", None)
    state["before"].pop("releaseStorage", None)
    validate_manifest(state["before"], policy)
    recorded = (document.get("releaseStorage") or {}).get("legacyPaths")
    if recorded is None:
        names = subprocess.check_output(["git", "ls-files", "data/statmaker/app_ready/*.zip"], cwd=root, text=True).splitlines()
        recorded = [n for n in names if BUNDLE.fullmatch(Path(n).name)]
    state["legacyPaths"] = recorded
    path.write_text(json.dumps(state))
    for item in state["before"]["artifacts"]:
        target = root / item["path"]
        if not verify_file(target, item):
            download_verified(item["url"], target, item, policy)
    (root / MANIFEST).write_text(json.dumps(state["before"], ensure_ascii=False, indent=2) + "\n")
    return True


def finalize_workspace(root, api=None):
    root = Path(root).resolve()
    policy = load_policy(root)
    if policy["mode"] != "releases":
        return False
    path = context_path(root)
    if not path.exists():
        raise ValueError("Release workspace was not prepared")
    state = json.loads(path.read_text())
    candidate = json.loads((root / MANIFEST).read_text())
    if state.get("finalized") and candidate.get("releaseStorage", {}).get("mode") == "active":
        return True
    api = api or GithubStorageApi()
    release = release_for_tag(api, policy, policy["releaseTag"])
    if release.get("draft"):
        raise ValueError("Production storage release must be reviewed and published before cutover")
    unchanged = semantic_manifest(candidate) == semantic_manifest(state["before"]) and state["original"].get("releaseStorage", {}).get("mode") == "active"
    if unchanged:
        outer = state["original"]
    else:
        candidate = to_release_manifest(api, release, policy, candidate, root)
        outer = copy.deepcopy(state["original"])
        outer["releasePreviousManifest"] = state["before"]
        outer["releaseManifest"] = candidate
        outer["releaseStorage"] = {"schemaVersion": 1, "mode": "active", "tag": policy["releaseTag"], "legacyPaths": state["legacyPaths"]}
    for name in state["legacyPaths"]:
        if name != "data/statmaker/app_ready/" + Path(name).name or not BUNDLE.fullmatch(Path(name).name):
            raise ValueError("Invalid frozen legacy bundle path")
        target = root / name
        if not target.exists():
            with target.open("wb") as output:
                subprocess.run(["git", "show", "HEAD:" + name], cwd=root, stdout=output, check=True)
    keep = {Path(p).name for p in state["legacyPaths"]}
    for bundle in (root / MANIFEST.parent).glob("app_ready_*_bundle-*.zip"):
        if bundle.name not in keep:
            bundle.unlink()
    (root / MANIFEST).write_text(state["originalRaw"] if unchanged else json.dumps(outer, ensure_ascii=False, indent=2) + "\n")
    if unchanged:
        status_path = MANIFEST.parent / 'publish_status.json'
        old_status = subprocess.run(['git', 'show', 'HEAD:' + str(status_path)], cwd=root, capture_output=True)
        if old_status.returncode == 0:
            (root / status_path).write_bytes(old_status.stdout)
    state["finalized"] = True
    path.write_text(json.dumps(state))
    return True


def preview(root, api, publish=False):
    root = Path(root).resolve()
    policy = load_policy(root)
    target = f"/repos/{policy['repository']}/contents/{MANIFEST.as_posix()}"
    if publish:
        # A reviewed UAT branch can be older than the moving production feed.
        # Preview current production data, never its historical branch snapshot.
        current = api.json("GET", target + "?ref=main")
        document = json.loads(base64.b64decode(current["content"]))
    else:
        document = json.loads((root / MANIFEST).read_text())
    if (document.get("releaseStorage") or {}).get("mode") == "active":
        raise ValueError("An active production Release feed cannot be replaced by a UAT preview")
    legacy = {k: v for k, v in document.items() if k not in {"releaseManifest", "releasePreviousManifest", "releaseStorage"}}
    notes = (root / "docs/storage-uat-validation.md").read_text()
    release = release_for_tag(api, policy, policy["previewReleaseTag"], create_draft=True, notes=notes)
    expected_release = {"tag_name": policy['previewReleaseTag'], "target_commitish": "main",
                        "body": notes, "name": "StatMaker data assets - UAT", "draft": bool(release.get('draft')),
                        "prerelease": True, "make_latest": "false"}
    if any(release.get(k) != expected_release[k] for k in ['tag_name','body','name','prerelease']):
        release = api.json("PATCH", f"/repos/{policy['repository']}/releases/{release['id']}",
                           expected_release)
    candidate = to_release_manifest(api, release, policy, legacy, root)
    candidate["sourceLegacyContentVersion"] = legacy["contentVersion"]
    for item in candidate["artifacts"]:
        asset = next(a for a in api.pages(f"/repos/{policy['repository']}/releases/{release['id']}/assets") if a["name"] == Path(item["path"]).name)
        with tempfile.TemporaryDirectory() as temporary:
            download_verified(asset["url"], Path(temporary) / asset["name"], item, policy, api.token)
    if publish and release.get("draft"):
        release = api.json("PATCH", f"/repos/{policy['repository']}/releases/{release['id']}", {**expected_release, "draft": False})
    if publish:
        for item in candidate["artifacts"]:
            with tempfile.TemporaryDirectory() as temporary:
                download_verified(item["url"], Path(temporary) / Path(item["path"]).name, item, policy)
        for attempt in range(3):
            current = api.json("GET", target + "?ref=main")
            outer = json.loads(base64.b64decode(current["content"]))
            if (outer.get("releaseStorage") or {}).get("mode") == "active":
                raise ValueError("Production Release storage was activated while verifying the UAT preview")
            if outer["contentVersion"] != legacy["contentVersion"]:
                raise ValueError("Newer production generation exists; retry UAT preview from current main")
            if outer.get("releaseManifest") == candidate and outer.get("releaseStorage", {}).get("mode") == "preview":
                break
            if isinstance(outer.get("releaseManifest"), dict):
                outer["releasePreviousManifest"] = outer["releaseManifest"]
            outer["releaseManifest"] = candidate
            outer["releaseStorage"] = {"schemaVersion": 1, "mode": "preview", "tag": policy["previewReleaseTag"]}
            try:
                api.json("PUT", target, {"branch": "main", "sha": current["sha"], "message": "Publish backward-compatible UAT storage preview [skip ci]",
                    "content": base64.b64encode((json.dumps(outer, ensure_ascii=False, indent=2) + "\n").encode()).decode()})
                break
            except HTTPError as error:
                if error.code != 409 or attempt == 2:
                    raise
    print(json.dumps({"releaseUrl": release["html_url"], "draft": release["draft"], "anonymousDownloadVerified": publish,
                      "sourceContentVersion": legacy["contentVersion"], "assets": [{"id": a["id"], "sha256": a["sha256"], "bytes": a["bytes"]} for a in candidate["artifacts"]]}))


def prune_assets(api, policy, document, now=None):
    now = now or datetime.now(timezone.utc)
    active = effective_manifest(document, preview=True)
    previous = document.get("releasePreviousManifest") or {}
    keep = {a["url"] for m in [active, previous] for a in m.get("artifacts", [])}
    removed = []
    cutoff = now - timedelta(hours=policy["downloadGraceHours"])
    for tag in {policy["releaseTag"], policy["previewReleaseTag"]}:
        try:
            release = release_for_tag(api, policy, tag)
        except HTTPError as error:
            if error.code == 404:
                continue
            raise
        if release.get("draft"):
            continue
        for asset in api.pages(f"/repos/{policy['repository']}/releases/{release['id']}/assets"):
            if not BUNDLE.fullmatch(asset["name"]) or asset["browser_download_url"] in keep:
                continue
            if datetime.fromisoformat(asset["created_at"].replace("Z", "+00:00")) > cutoff:
                continue
            api.json("DELETE", f"/repos/{policy['repository']}/releases/assets/{asset['id']}")
            removed.append(asset["name"])
    return removed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["prepare", "finalize", "preview", "prune", "activate"])
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--publish-reviewed-preview", action="store_true")
    parser.add_argument("--fresh", action="store_true", help="Discard a saved workspace context after git reset")
    parser.add_argument('--activate-reviewed-production', action='store_true')
    parser.add_argument('--expected-legacy-version')
    args = parser.parse_args()
    if args.command == "prepare":
        print("RELEASE_STORAGE_PREPARED", prepare_workspace(args.root, fresh=args.fresh))
    elif args.command == "finalize":
        print("RELEASE_STORAGE_FINALIZED", finalize_workspace(args.root))
    elif args.command == "preview":
        preview(args.root, GithubStorageApi(), args.publish_reviewed_preview)
    elif args.command == 'activate':
        if not args.activate_reviewed_production:
            parser.error('Production cutover requires explicit reviewed activation')
        activate_production(args.root, GithubStorageApi(), args.expected_legacy_version)
    else:
        policy = load_policy(args.root)
        api = GithubStorageApi()
        current = api.json("GET", f"/repos/{policy['repository']}/contents/{MANIFEST.as_posix()}?ref=main")
        document = json.loads(base64.b64decode(current["content"]))
        print("RELEASE_RETENTION_REMOVED", len(prune_assets(api, policy, document)))


if __name__ == "__main__":
    main()
