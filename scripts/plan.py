import argparse
import hashlib
import json
import os
import re
import subprocess
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from download_openwrt import download as download_file


METADATA_ERRORS = (OSError, HTTPException, subprocess.SubprocessError, KeyError, ValueError)


def api(path, *, accept=None, missing=False):
    command = ["gh", "api", path]
    if accept:
        command += ["-H", f"Accept: {accept}"]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
    if result.returncode:
        if missing and "HTTP 404" in result.stderr:
            return None
        raise RuntimeError(result.stderr.strip())
    return result.stdout if accept else json.loads(result.stdout)


def download(url):
    request = Request(url, headers={"User-Agent": "smartdns-openwrt-build"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=60) as response:
                return response.read().decode("utf-8")
        except (OSError, HTTPException) as error:
            if attempt == 2 or (
                isinstance(error, HTTPError) and 400 <= error.code < 500 and error.code not in (408, 429)
            ):
                raise
            sleep(2 ** (attempt + 1))


def source_makefile(repo, commit):
    return api(
        f"repos/pymumu/{repo}/contents/Makefile?ref={commit}",
        accept="application/vnd.github.raw+json",
    )


def make_value(makefile, name):
    match = re.search(rf"^{re.escape(name)}\s*:?=\s*([^\s#]+)", makefile, re.MULTILINE)
    if not match:
        raise ValueError(f"Missing {name} in upstream Makefile")
    return match.group(1)


def upstream_core():
    releases = api("repos/pymumu/smartdns/releases?per_page=30")
    tags = {
        release["tag_name"].removeprefix("Release"): release["tag_name"]
        for release in releases
        if not release["draft"]
        and not release["prerelease"]
        and re.fullmatch(r"Release[0-9]+(?:\.[0-9]+)*", release["tag_name"])
    }
    commits = api("repos/pymumu/openwrt-smartdns/commits?path=Makefile&per_page=30")
    core_commits = {}
    recipes = {}
    for commit in commits:
        makefile = source_makefile("openwrt-smartdns", commit["sha"])
        version = make_value(makefile, "PKG_VERSION")
        if version not in tags or version in recipes:
            continue
        if version not in core_commits:
            core_commits[version] = api(f"repos/pymumu/smartdns/commits/{tags[version]}")["sha"]
        if core_commits[version] == make_value(makefile, "PKG_SOURCE_VERSION"):
            recipes[version] = (tags[version], core_commits[version], commit["sha"], makefile)
            if version == max(tags, key=version_key):
                break
    if recipes:
        return recipes[max(recipes, key=version_key)]
    raise RuntimeError("No author packaging recipe matches a published SmartDNS tag")


def version_key(version):
    return tuple(int(part) for part in version.split("."))


def manifest(repository):
    release = api(f"repos/{repository}/releases/latest", missing=True)
    if release is None:
        return {"source": {}, "builds": {}, "release_tag": None}
    for asset in release["assets"]:
        if asset["name"] == "manifest.json":
            current = json.loads(download(f'{asset["browser_download_url"]}?id={asset["id"]}'))
            return {**current, "release_tag": release["tag_name"]}
    raise ValueError(f'{release["tag_name"]} has no manifest.json')


def package_revision(previous, version, upstream, identity):
    if previous.get("version") != version:
        return upstream
    return max(upstream, previous["revision"] + (previous["identity"] != identity))


def sources(tag, core_commit, recipe_commit, makefile, previous):
    core_recipe = re.sub(r"^SMARTDNS_WEBUI_.*\n", "", makefile, flags=re.MULTILINE)
    core_id = hashlib.sha256(core_recipe.encode()).hexdigest()
    core_version = make_value(makefile, "PKG_VERSION")
    core_release = int(make_value(makefile, "PKG_RELEASE"))
    webui_commit = make_value(makefile, "SMARTDNS_WEBUI_SOURCE_VERSION")

    luci_commit = api("repos/pymumu/luci-app-smartdns/commits/master")["sha"]
    luci_makefile = source_makefile("luci-app-smartdns", luci_commit)
    luci_version = make_value(luci_makefile, "PKG_VERSION")
    luci_release = int(make_value(luci_makefile, "PKG_RELEASE"))
    return {
        "tag": tag,
        "recipe": recipe_commit,
        "core": {
            "commit": core_commit,
            "identity": core_id,
            "version": core_version,
            "revision": package_revision(previous.get("core", {}), core_version, core_release, core_id),
        },
        "ui": {
            "webui": webui_commit,
            "identity": recipe_commit,
            "version": core_version,
            "revision": package_revision(previous.get("ui", {}), core_version, core_release, recipe_commit),
        },
        "luci": {
            "commit": luci_commit,
            "identity": luci_commit,
            "po_version_prefix": "100.",
            "version": luci_version,
            "revision": package_revision(previous.get("luci", {}), luci_version, luci_release, luci_commit),
        },
    }


def openwrt_release():
    version = json.loads(download("https://downloads.openwrt.org/.versions.json"))["stable_version"]
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or version_key(version) < (25, 12, 0):
        raise ValueError(f"OpenWrt returned an unsupported stable version: {version}")
    return version


def sdk_metadata(version, target, previous=None):
    section = "snapshots" if version == "snapshot" else f"releases/{version}"
    url = f'https://downloads.openwrt.org/{section}/targets/{target["target"]}/'
    version_info = download(f"{url}version.buildinfo")
    feeds_info = download(f"{url}feeds.buildinfo")
    revision = version_info.strip()
    feed_lines = [line for line in feeds_info.splitlines() if re.match(r"src-git (?:packages|luci) ", line)]
    if {line.split()[1] for line in feed_lines} != {"packages", "luci"}:
        raise ValueError(f"OpenWrt SDK feed revisions are missing at {url}")
    feeds = "\n".join(feed_lines) + "\n"
    if previous and previous["revision"] == revision and previous["feeds"] == feeds:
        return previous

    profiles = download(f"{url}profiles.json")
    profile = json.loads(profiles)
    if profile["arch_packages"] != target["arch"]:
        raise ValueError(f"Unexpected package architecture for {target['target']}")
    metadata = {
        "profiles.json": profiles,
        "feeds.buildinfo": feeds_info,
        "version.buildinfo": version_info,
    }
    checksums = {}
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "sha256sums"
        download_file(f"{url}sha256sums", path)
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                match = re.fullmatch(r"([0-9a-f]{64})\s+\*?(\S+)", line.rstrip("\n"))
                if match and (match[2] in metadata or re.fullmatch(r"openwrt-sdk-\S+\.Linux-x86_64\.tar\.zst", match[2])):
                    checksums[match[2]] = match[1]
    archives = checksums.keys() - metadata.keys()
    if len(archives) != 1:
        raise ValueError(f"Expected one OpenWrt SDK archive in {url}")
    archive, = archives
    if revision != profile["version_code"] or any(
        name in checksums and hashlib.sha256(content.encode()).hexdigest() != checksums[name]
        for name, content in metadata.items()
    ):
        raise ValueError(f"OpenWrt SDK metadata is being updated at {url}")
    return {
        "url": url + archive,
        "sha256": checksums[archive],
        "revision": revision,
        "feeds": feeds,
    }


def discover(repository, target_file, channel, force, *, luci_only=False):
    previous = manifest(repository)
    pending = []
    try:
        tag, core_commit, recipe_commit, recipe = upstream_core()
        source = sources(tag, core_commit, recipe_commit, recipe, previous["source"])
        if previous["source"] and version_key(source["core"]["version"]) < version_key(previous["source"]["core"]["version"]):
            raise ValueError("The matched upstream release is older than the published release")
    except (RuntimeError, *METADATA_ERRORS) as error:
        if not previous["source"]:
            raise
        source = previous["source"]
        pending.append(f"upstream source discovery: {error}")
    tag = source["tag"]
    current_builds = previous["builds"] if previous["source"].get("tag") == tag else {}
    targets = json.loads(target_file.read_text(encoding="utf-8"))
    if luci_only:
        # Both LuCI APKs are noarch, so one SDK suffices.
        targets = targets[:1]
        channels = ("release",) if channel == "release" else ("snapshot",)
        component_names = ("luci",)
    else:
        channels = ("release", "snapshot") if not current_builds or channel == "all" else (channel,)
        component_names = ("core", "luci", "ui")

    matrix = []
    required = {}
    for selected in channels:
        try:
            version = openwrt_release() if selected == "release" else "snapshot"
        except METADATA_ERRORS as error:
            pending.append(f"{selected} SDK discovery: {error}")
            continue
        required[version] = [f'{version}/{target["arch"]}' for target in targets]
        for target in targets:
            key = f'{version}/{target["arch"]}'
            existing = current_builds.get(key, {})
            components = [
                name for name in component_names
                if force or existing.get("source", {}).get(name) != source[name]
            ]
            try:
                sdk = sdk_metadata(version, target, None if components else existing.get("sdk"))
            except METADATA_ERRORS as error:
                pending.append(f"{key}: {error}")
                continue
            if existing.get("sdk") != sdk:
                components = list(component_names)
            if components:
                build_id = f'{version}-{target["arch"]}'
                fingerprint = hashlib.sha256(json.dumps([sdk, source, components], sort_keys=True).encode()).hexdigest()[:16]
                matrix.append({
                    **target,
                    "id": build_id,
                    "artifact": f"openwrt-{build_id}-{fingerprint}",
                    "version": version,
                    "sdk": sdk,
                    "components": components,
                })
    return {"source": source, "previous": previous, "matrix": matrix, "required": required, "pending": pending}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--channel", choices=("all", "release", "snapshot"), default="all")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--luci-only", action="store_true")
    parser.add_argument("--output", type=Path, default=Path("plan.json"))
    args = parser.parse_args()
    plan = discover(args.repository, Path("targets.json"), args.channel, args.force, luci_only=args.luci_only)
    tracked = Path("published.json")
    recorded = json.loads(tracked.read_text(encoding="utf-8")) if tracked.exists() else {}
    release_tag = plan["previous"]["release_tag"]
    reconcile = bool(release_tag and release_tag != recorded.get("tag") and not args.luci_only)
    args.output.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    print(f'{plan["source"]["tag"]}: {len(plan["matrix"])} SDK builds')
    for message in plan["pending"]:
        print(f"Deferred {message}")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as stream:
            print(f'### SmartDNS {plan["source"]["tag"]}\n\nSDK builds queued: {len(plan["matrix"])}', file=stream)
            for message in plan["pending"]:
                print(f"\n- Deferred {message}", file=stream)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a", encoding="utf-8") as stream:
            print(f'build={str(bool(plan["matrix"])).lower()}', file=stream)
            print(f'matrix={json.dumps({"include": plan["matrix"]}, separators=(",", ":"))}', file=stream)
            print(f'source={json.dumps(plan["source"], separators=(",", ":"))}', file=stream)
            print(f"reconcile={str(reconcile).lower()}", file=stream)


if __name__ == "__main__":
    main()
